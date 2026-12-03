"""Lyrics and subtitle files: SRT / LRC import as timeline text layers, and SRT export."""
import re
import uuid
from pathlib import Path

from library import clean_path_input

SUBTITLE_PREFIX = "sub-"
SUBTITLE_FILES = {".srt", ".lrc", ".txt"}
MAX_SUBTITLE_BYTES = 2_000_000
_CLOCK = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[,.:](\d{1,3}))?")
_SRT_TIMES = re.compile(r"^\s*(\S+)\s*-->\s*(\S+)")
_LRC_TAG = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_OFFSET = re.compile(r"\[offset:\s*([+-]?\d+)\s*\]", re.I)
# A line that is only a square-bracketed note ("[人声采样]", "【间奏】"), music signs, or a parenthesised section
# name ("（前奏）") is a cue for the editor, not a lyric. Other parenthesised lines such as "（Three、two、one）" are ad-libs and stay.
_NOTE_LINE = re.compile(r"^\s*(?:\[[^\]]*\]|【[^】]*】|[♪♫\s]+|[(（]\s*(?:前奏|间奏|尾奏|伴奏|纯音乐|音乐|过门|副歌|结束|"
                        r"intro|outro|interlude|instrumental|music)[^)）]{0,8}[)）])\s*$", re.I)


def _clock(value):
    match = _CLOCK.fullmatch(value.strip())
    if not match:
        raise ValueError(f"无法识别的字幕时间：{value}")
    hours, minutes, seconds, fraction = match.groups()
    fraction = (fraction or "0").ljust(3, "0")[:3]
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction) / 1000


def parse_srt(text):
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [line.rstrip() for line in block.split("\n")]
        timing = next((index for index, line in enumerate(lines) if "-->" in line), None)
        if timing is None:
            continue
        match = _SRT_TIMES.match(lines[timing])
        if not match:
            continue
        start, end = _clock(match[1]), _clock(match[2])
        body = [re.sub(r"</?[a-zA-Z][^>]*>", "", line) for line in lines[timing + 1:]]   # drop <i>, <font …>
        cues.append((start, end, body))
    return cues


def parse_lrc(text):
    offset = _LRC_OFFSET.search(text)
    shift = int(offset[1]) / 1000 if offset else 0   # LRC offset: positive = lyrics earlier
    stamped = []
    for line in text.split("\n"):
        tags = list(_LRC_TAG.finditer(line))
        if not tags:
            continue
        words = re.sub(r"<\d+:\d+(?:[.:]\d+)?>", "", line[tags[-1].end():]).strip()   # drop word-level <mm:ss.xx>
        for tag in tags:
            minutes, seconds, fraction = tag.groups()
            fraction = (fraction or "0").ljust(3, "0")[:3]
            stamped.append((int(minutes) * 60 + int(seconds) + int(fraction) / 1000 - shift, words))
    stamped.sort(key=lambda item: item[0])
    cues = []
    for index, (start, words) in enumerate(stamped):
        if not words:
            continue   # an empty stamp only marks where the previous line ends
        end = stamped[index + 1][0] if index + 1 < len(stamped) else start + 4
        cues.append((start, min(end, start + 10), [words]))
    return cues


def parse_subtitles(text, name=""):
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    suffix = Path(name).suffix.lower()
    if suffix == ".lrc" or ("-->" not in text and _LRC_TAG.search(text)):
        cues = parse_lrc(text)
    elif "-->" in text:
        cues = parse_srt(text)
    else:
        raise ValueError("没有读到字幕时间。请使用 SRT（00:00:01,000 --> 00:00:03,000）或 LRC（[00:01.00]）格式。")
    return cues


def read_subtitle_file(project, value):
    supplied = clean_path_input(value)
    if not supplied:
        raise ValueError("请选择 SRT 或 LRC 字幕文件。")
    file = (Path(project["root"]).resolve() / Path(supplied).expanduser()).resolve(strict=True)
    if not file.is_file() or file.suffix.lower() not in SUBTITLE_FILES:
        raise ValueError("请选择 SRT、LRC 或 TXT 字幕文件。")
    data = file.read_bytes()
    if len(data) > MAX_SUBTITLE_BYTES:
        raise ValueError("字幕文件超过 2 MB。")
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return data.decode(encoding), file.name
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别字幕文件的文字编码，请另存为 UTF-8。")


def _units(line):
    # Approximate rendered width in ems: CJK and full-width forms are square, Latin is narrower.
    return sum(1.0 if ord(char) >= 0x2E80 else 0.58 for char in line)


def subtitle_layers(text, name, width, height, offset=0, skip_notes=True):
    layers = []
    base = round(min(width, height) * 0.055)
    for start, end, lines in parse_subtitles(text, name):
        lines = [line.strip() for line in lines if line.strip()]
        if skip_notes:
            lines = [line for line in lines if not _NOTE_LINE.match(line)]
        start, end = start + offset, end + offset
        if not lines or end <= 0:
            continue
        start = max(0.0, start)
        if end - start < 0.04:
            continue
        widest = max(_units(line) for line in lines)
        size = max(16, min(base, int(width * 0.9 / max(1, widest))))
        bottom = height * 0.91
        layers.append({
            "id": SUBTITLE_PREFIX + uuid.uuid4().hex[:16], "kind": "text", "name": lines[0][:60],
            "text": "\n".join(lines), "start": round(start, 6), "end": round(end, 6),
            "x": width / 2, "y": round(bottom - (len(lines) - 1) * size * 1.18 / 2 - size / 2, 2),
            "size": size, "color": "#ffffff",
        })
    if not layers:
        raise ValueError("字幕文件里没有可用的字幕行。")
    if len(layers) > 1500:
        raise ValueError("字幕超过 1500 条。")
    return layers


def _stamp(seconds):
    total = max(0, round(seconds * 1000))
    hours, rest = divmod(total, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    whole, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole:02d},{millis:03d}"


def export_srt(manifest, patches):
    """Text layers in time order as SRT, with text edits from the preview applied and hidden layers left out."""
    cues = []
    for layer in manifest["layers"]:
        if layer["kind"] != "text":
            continue
        patch = patches.get("item:" + layer["id"], {})
        if patch.get("hidden"):
            continue
        words = (patch.get("text", layer["text"]) or "").strip()
        if words:
            cues.append((layer["start"], layer["end"], words))
    cues.sort(key=lambda cue: (cue[0], cue[1]))
    return "\n".join(f"{index}\n{_stamp(start)} --> {_stamp(end)}\n{words}\n"
                     for index, (start, end, words) in enumerate(cues, 1))
