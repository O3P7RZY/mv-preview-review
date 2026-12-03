import locale
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from composition import layer_path, number, read_manifest
from library import find_ffmpeg, stamp


SAMPLE_RATE = 48000
VIDEO_FORMATS = {
    "mp4": ("libx264", "aac", ("-preset", "medium", "-movflags", "+faststart")),
    "mov": ("libx264", "aac", ("-preset", "medium", "-movflags", "+faststart")),
    "webm": ("libvpx-vp9", "libopus", ("-deadline", "good", "-cpu-used", "3")),
}
DEMUXERS = {
    ".mp4": "mov", ".mov": "mov", ".m4v": "mov", ".webm": "matroska", ".mkv": "matroska", ".avi": "avi",
    ".wav": "wav", ".flac": "flac", ".mp3": "mp3", ".m4a": "mov", ".aac": "aac",
    ".ogg": "ogg", ".opus": "ogg", ".png": "png_pipe", ".bmp": "bmp_pipe",
    ".jpg": "jpeg_pipe", ".jpeg": "jpeg_pipe", ".webp": "webp_pipe", ".gif": "gif",
}
STREAM_LINE = re.compile(r"^\s*Stream #0:(\d+)(?:\[[^\]]+\])?(?:\([^)]+\))?: (Video|Audio):", re.MULTILINE)
REPLACEMENT_ID = re.compile(r"[a-f0-9]{64}\.(?:png|jpe?g|webp)\Z")
WINDOWS_DEVICE = re.compile(r"(?i)(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\..*)?\Z")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WEBM_DURATION_PLACEHOLDER = "MV-PAD-!"


def seconds(value):
    return f"{value + 0.0:.9f}".rstrip("0").rstrip(".")


def media_input(path):
    demuxer = DEMUXERS.get(path.suffix.lower())
    if not demuxer:
        raise ValueError(f"导出不支持这种素材格式：{path.name}")
    return ["-protocol_whitelist", "file", "-f", demuxer, "-i", str(path)]


def error_text(data):
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


@lru_cache(maxsize=512)
def streams(ffmpeg, path, modified):
    result = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", *media_input(path)],
                            capture_output=True, timeout=20, creationflags=NO_WINDOW)
    media = {}
    for line in error_text(result.stderr).splitlines():
        match = STREAM_LINE.match(line)
        if match and "attached pic" not in line.lower():
            media.setdefault(match[2].lower(), int(match[1]))
    if not media:
        raise ValueError(f"FFmpeg 无法读取素材：{path.name}")
    return media


def replacement_file(store, identifier, replacement):
    name = replacement.get("id", "")
    if not isinstance(name, str) or not REPLACEMENT_ID.fullmatch(name):
        raise ValueError("替换图像标识无效。")
    folder = (store.directory / "assets" / identifier).resolve()
    path = (folder / name).resolve(strict=True)
    if not path.is_relative_to(folder) or not path.is_file():
        raise ValueError("找不到替换图像。")
    return path


def effective_layers(library, project, timeline, state):
    patches = state["edits"].get("timeline", {})
    mode = state["audio"]["mode"]
    for original in timeline["layers"]:
        patch = patches.get("item:" + original["id"], {})
        if patch.get("hidden"):
            continue
        layer = dict(original)
        kind = layer["kind"]
        if kind in ("video", "audio"):
            if kind == "audio" and mode != "auto":
                continue
            if mode != "auto":
                layer["volume"] = 0
            if layer["volume"] > 0:
                layer["sound"] = layer_path(project, layer)
        if kind != "audio":
            scale = patch.get("scale", 1)
            layer["x"] += patch.get("dx", 0)
            layer["y"] += patch.get("dy", 0)
            if kind == "text":
                layer["text"] = patch.get("text", layer["text"])
                layer["size"] *= scale
            else:
                layer["width"] *= scale
                layer["height"] *= scale
                if patch.get("replacement"):
                    layer["picture"] = replacement_file(library.store, project["id"], patch["replacement"])
                    layer["still"] = True
                else:
                    layer["picture"] = layer_path(project, layer)
                    layer["still"] = kind == "image"
        yield layer

    for target, patch in patches.items():
        if not target.startswith("overlay:") or patch.get("hidden"):
            continue
        kind = patch.get("target", {}).get("kind")
        if kind not in ("overlay-text", "overlay-image"):
            continue
        start, end = patch.get("start"), patch.get("end")
        if start is None or end is None or end <= start:
            continue
        layer = {"start": start, "end": end, "x": patch["x"], "y": patch["y"]}
        scale = patch.get("scale", 1)
        if kind == "overlay-text":
            layer.update(kind="text", text=patch.get("text", ""), size=patch["size"] * scale, color="#ffffff")
        elif patch.get("replacement"):
            picture = replacement_file(library.store, project["id"], patch["replacement"])
            layer.update(kind="image", picture=picture, still=True, fit="contain", opacity=1,
                         width=patch["width"] * scale, height=patch["height"] * scale)
        else:
            continue
        yield layer

    visual_only = all(layer["kind"] not in ("video", "audio") for layer in timeline["layers"])
    if mode == "file" or mode == "auto" and visual_only:
        soundtrack = library.soundtrack(project)
        if soundtrack:
            path, _ = soundtrack
            yield {"kind": "audio", "start": 0, "end": timeline["duration"], "in": 0,
                   "rate": 1, "volume": 1, "sound": path}


def preferred_font():
    configured = os.environ.get("MV_PREVIEW_FONT")
    if configured:
        path = Path(configured).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("MV_PREVIEW_FONT 必须指向字体文件。")
        return path
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    options = (
        windows / "msyhbd.ttc", windows / "segoeuib.ttf",
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    )
    return next((path for path in options if path.is_file()), None)


def tempo_filters(rate):
    filters = []
    while rate < 0.5:
        filters.append("atempo=0.5")
        rate *= 2
    while rate > 2:
        filters.append("atempo=2")
        rate /= 2
    if rate != 1:
        filters.append("atempo=" + seconds(rate))
    return filters


def volume_filter(layer):
    volume = layer["volume"]
    fade_in = layer.get("fadeIn", 0)
    fade_out = layer.get("fadeOut", 0)
    if not (fade_in or fade_out):
        return f"volume={seconds(volume)}" if volume != 1 else None
    offset = layer.get("envelopeOffset", 0)
    length = layer.get("envelopeLength", layer["end"] - layer["start"])
    gain = seconds(volume)
    if fade_in:
        gain += f"*min(1,max(0,(t+{seconds(offset)})/{seconds(fade_in)}))"
    if fade_out:
        gain += f"*min(1,max(0,({seconds(length - offset)}-t)/{seconds(fade_out)}))"
    return f"aeval=exprs='val(0)*{gain}|val(1)*{gain}':channel_layout=stereo"


class TimelineGraph:
    def __init__(self, ffmpeg, timeline, start, end, directory):
        self.ffmpeg = ffmpeg
        self.directory = directory
        self.start = start
        self.end = end
        self.length = end - start
        self.fps = Fraction(str(timeline["fps"])).limit_denominator(1001000)
        self.inputs = {}
        self.filters = []
        self.video = "[base]"
        self.audio = ["[silence]"]
        self.font = None
        width, height = timeline["width"], timeline["height"]
        self.filters.append(f"color=c=0x090b0e:s={width}x{height}:r={self.fps}:d={seconds(self.length)},"
                            f"format=rgba{self.video}")
        self.filters.append(f"anullsrc=r={SAMPLE_RATE}:cl=stereo:d={seconds(self.length)}[silence]")

    def input(self, path, kind, required):
        path = path.resolve(strict=True)
        tracks = streams(self.ffmpeg, path, stamp(path))
        if kind not in tracks:
            if required:
                raise ValueError(f"素材中找不到{'视频' if kind == 'video' else '音频'}流：{path.name}")
            return None
        index = self.inputs.setdefault(path, len(self.inputs))
        return f"[{index}:{tracks[kind]}]"

    def label(self):
        return f"[v{len(self.filters)}]"

    def interval(self, layer):
        start, end = layer["start"] - self.start, layer["end"] - self.start
        return f"enable='gte(t,{seconds(start)})*lt(t,{seconds(end)})'"

    def caption(self, layer):
        if not layer["text"]:
            return
        if self.font is None:
            source = preferred_font()
            if source:
                filename = "caption-font" + source.suffix.lower()
                shutil.copyfile(source, self.directory / filename)
                self.font = "fontfile=" + filename
            else:
                self.font = "font=sans-serif"
        lines = layer["text"].split("\n")
        size = max(1, round(layer["size"]))
        if size > 8192:
            raise ValueError("字幕字号过大，请缩小后再导出。")
        for index, line in enumerate(lines):
            if not line:
                continue
            filename = f"caption-{len(self.filters)}.txt"
            (self.directory / filename).write_text(line, encoding="utf-8")
            color = "0x" + layer["color"].lstrip("#")
            center = layer["y"] + (index - (len(lines) - 1) / 2) * layer["size"] * 1.18
            target = self.label()
            self.filters.append(
                f"{self.video}drawtext={self.font}:textfile={filename}:expansion=none:fontcolor={color}:"
                f"fontsize={size}:borderw={max(1, round(size * .0375))}:bordercolor=black@0.88:"
                f"x={seconds(layer['x'])}-tw/2:y={seconds(center)}-th/2:{self.interval(layer)}{target}"
            )
            self.video = target

    def picture(self, layer):
        if not layer["opacity"]:
            return
        stream = self.input(layer["picture"], "video", required=True)
        width, height = max(1, round(layer["width"])), max(1, round(layer["height"]))
        if width > 8192 or height > 8192:
            raise ValueError("图层尺寸过大，请缩小后再导出。")
        filters = []
        if layer["still"]:
            filters.extend(("trim=end_frame=1", "setpts=PTS-STARTPTS"))
        else:
            active_start = max(0, layer["start"] - self.start)
            sample_offset = self.start + math.ceil(active_start * self.fps - 1e-8) / self.fps
            source_in = layer["in"] + (sample_offset - layer["start"]) * layer["rate"]
            source_end = layer["in"] + (min(self.end, layer["end"]) - layer["start"]) * layer["rate"]
            filters.extend((
                "setpts=PTS-STARTPTS",
                f"trim=end={seconds(source_end + 1 / float(self.fps) * layer['rate'])}",
                f"setpts=(PTS-{seconds(source_in)}/TB)/{seconds(layer['rate'])}",
                f"fps=fps={self.fps}:start_time=0:round=up:eof_action=pass",
                f"setpts=PTS+{seconds(sample_offset - self.start)}/TB",
            ))
        filters += ["format=rgba", "scale=w='max(1,round(iw*sar))':h=ih:flags=bicubic", "setsar=1"]
        cover = layer["fit"] == "cover"
        aspect = "increase" if cover else "decrease"
        filters.append(f"scale=w={width}:h={height}:force_original_aspect_ratio={aspect}:flags=bicubic")
        if cover:
            filters.append(f"crop=w={width}:h={height}")
        if layer["opacity"] != 1:
            filters.append(f"colorchannelmixer=aa={seconds(layer['opacity'])}")
        picture = f"[picture{len(self.filters)}]"
        self.filters.append(stream + ",".join(filters) + picture)
        output = self.label()
        self.filters.append(
            f"{self.video}{picture}overlay=x={seconds(layer['x'])}-overlay_w/2:"
            f"y={seconds(layer['y'])}-overlay_h/2:format=auto:eof_action=repeat:"
            f"{self.interval(layer)}{output}"
        )
        self.video = output

    def sound(self, layer):
        if not layer.get("sound"):
            return
        stream = self.input(layer["sound"], "audio", required=layer["kind"] == "audio")
        if stream is None:
            return
        source_in = layer["in"]
        rate = layer["rate"]
        length = layer["end"] - layer["start"]
        loops = layer.get("loops", 1)
        period = layer.get("loopLength") if loops > 1 or layer.get("loopPhase") else None
        phase = layer.get("loopPhase", 0) if period else 0
        span = period or length
        filters = [
            "asetpts=PTS-STARTPTS",
            f"atrim=start={seconds(source_in)}:duration={seconds(span * rate)}",
            "asetpts=PTS-STARTPTS",
            f"aformat=sample_fmts=flt:sample_rates={SAMPLE_RATE}:channel_layouts=stereo",
            *tempo_filters(rate),
        ]
        if period:
            samples = max(1, round(period * SAMPLE_RATE))
            filters += [f"apad=whole_len={samples}", f"atrim=end_sample={samples}",
                        f"aloop=loop=-1:size={samples}", f"atrim=start_sample={round(phase * SAMPLE_RATE)}"]
        filters += [
            f"apad=whole_dur={seconds(length)}",
            f"atrim=duration={seconds(length)}",
            "asetpts=N/SR/TB",
        ]
        gain = volume_filter(layer)
        if gain:
            filters.append(gain)
        initial = max(self.start, layer["start"])
        final = min(self.end, layer["end"])
        filters += [
            f"atrim=start_sample={round((initial - layer['start']) * SAMPLE_RATE)}:"
            f"end_sample={round((final - layer['start']) * SAMPLE_RATE)}",
            "asetpts=N/SR/TB",
            f"adelay={round((initial - self.start) * SAMPLE_RATE)}S:all=1",
        ]
        label = f"[sound{len(self.audio)}]"
        self.filters.append(stream + ",".join(filters) + label)
        self.audio.append(label)

    def add(self, layer):
        if layer["start"] >= self.end or layer["end"] <= self.start:
            return
        if layer["kind"] == "text":
            self.caption(layer)
        if layer.get("picture"):
            self.picture(layer)
        self.sound(layer)

    def command(self, format_name, bitrate, destination):
        count = len(self.audio)
        self.filters.append(
            self.video + "setpts=PTS-STARTPTS,pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p[video]"
        )
        self.filters.append(
            "".join(self.audio) + f"amix=inputs={count}:duration=first:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.98:level=0:latency=1[audio]"
        )
        script = self.directory / "timeline.ffgraph"
        script.write_text(";\n".join(self.filters) + "\n", encoding="utf-8")
        input_args = [arg for path in self.inputs for arg in media_input(path)]
        video, audio, options = VIDEO_FORMATS[format_name]
        return [
            self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-progress", "pipe:2", "-nostats",
            "-filter_complex_threads", "2", *input_args,
            "-filter_complex_script", script.name, "-map", "[video]", "-map", "[audio]",
            "-t", seconds(self.length), "-c:v", video, "-b:v", f"{bitrate}k", *options,
            "-c:a", audio, "-b:a", "192k" if audio == "aac" else "160k",
            "-f", format_name, str(destination),
        ]


def default_output(store):
    configured = os.environ.get("MV_PREVIEW_EXPORT_DIR")
    if configured:
        return Path(configured).expanduser()
    installed = Path(__file__).resolve()
    preferred = Path("E:/output")
    if os.name == "nt" and installed.is_relative_to(preferred):
        return preferred
    return store.directory / "exports"


def filename_stem(value, format_name):
    if not isinstance(value, str) or len(value) > 160:
        raise ValueError("导出文件名需为 1 至 160 个字符。")
    name = value.strip()
    if name.casefold().endswith("." + format_name):
        name = name[:-(len(format_name) + 1)].rstrip()
    if (not name or name.startswith(".") or name.endswith(".") or WINDOWS_DEVICE.fullmatch(name)
            or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', name)):
        raise ValueError("请输入文件名，路径和 Windows 保留字符不可用。")
    return name


def place_output(source, directory, stem, extension):
    for index in range(1, 10000):
        suffix = "" if index == 1 else f" ({index})"
        destination = directory / (stem + suffix + "." + extension)
        try:
            os.link(source, destination)
            return destination
        except FileExistsError:
            continue
        except OSError:
            try:
                output = destination.open("xb")
            except FileExistsError:
                continue
            try:
                with output, source.open("rb") as ready:
                    shutil.copyfileobj(ready, output)
            except OSError:
                destination.unlink(missing_ok=True)
                raise
            return destination
    raise ValueError("同名导出文件过多，请换一个文件名。")


def stream_command(command, format_name):
    options = command[:-1]
    if format_name in ("mp4", "mov"):
        options[options.index("-movflags") + 1] = "+frag_keyframe+empty_moov+default_base_moof"
        options += ["-frag_duration", "1000000"]
    elif format_name == "webm":
        options += ["-metadata", "title=" + WEBM_DURATION_PLACEHOLDER, "-write_crc32", "0"]
    return options + ["pipe:1"]


def set_streamed_webm_duration(output, duration):
    # FFmpeg omits Duration in the WebM Info element on stdout. Reserve its exact
    # byte count with an eight-byte Title, then replace it without moving offsets.
    title = b"\x7b\xa9\x88" + WEBM_DURATION_PLACEHOLDER.encode("ascii")
    millisecond_scale = b"\x2a\xd7\xb1\x83\x0f\x42\x40"
    with output.open("r+b") as media:
        header = media.read(65536)
        offset = header.find(title)
        if offset == -1 or header.find(millisecond_scale, 0, offset) == -1:
            raise ValueError("无法补齐流式 WebM 的时长。请更新 FFmpeg 或选择 MP4。")
        media.seek(offset)
        media.write(b"\x44\x89\x88" + struct.pack(">d", duration * 1000))


class ExportJobs:
    def __init__(self, library, output_directory=None):
        self.library = library
        self.output_directory = Path(output_directory or default_output(library.store)).resolve()
        self.jobs = {}
        self.lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mv-export")

    def start(self, project, body):
        if not project.get("manifest"):
            raise ValueError("请在可编辑的素材时间线中导出。")
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise ValueError("找不到 FFmpeg。请安装后将 ffmpeg 添加到 PATH。")
        format_name = body.get("format", "mp4")
        if not isinstance(format_name, str) or format_name not in VIDEO_FORMATS:
            raise ValueError("请选择 MP4、MOV 或 WebM。")
        bitrate = number(body.get("bitrate", 12000), "视频目标码率 (kbps)", 100, 120000)
        if bitrate != int(bitrate):
            raise ValueError("视频目标码率请填写整数。")
        requested_name = body.get("filename")
        default_name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", project["name"]).strip(" .")
        if not default_name or WINDOWS_DEVICE.fullmatch(default_name):
            default_name = "MV"
        stem = filename_stem(default_name + "_导出" if requested_name is None else requested_name, format_name)
        manifest = read_manifest(project)
        duration = manifest["duration"]
        start = number(body.get("start", 0), "导出起点", 0, duration)
        end = number(body.get("end", duration), "导出终点", start, duration)
        if end - start + 1e-8 < 1 / manifest["fps"]:
            raise ValueError("导出范围至少包含一帧。")
        state = self.library.store.read(project["id"])
        identifier = uuid.uuid4().hex
        job = {"id": identifier, "project": project["id"], "status": "queued", "progress": 0,
               "format": format_name, "bitrate": int(bitrate), "filename": stem + "." + format_name,
               "path": None, "error": None}
        with self.lock:
            if any(item["project"] == project["id"] and item["status"] in ("queued", "running")
                   for item in self.jobs.values()):
                raise ValueError("这个工程已有正在导出的任务。")
            finished = [key for key, item in self.jobs.items() if item["status"] in ("completed", "failed")]
            for expired in finished[:-31]:
                del self.jobs[expired]
            self.jobs[identifier] = job
            result = dict(job)
        self.executor.submit(self._run, job, project, manifest, state, ffmpeg, start, end, stem)
        return result

    def status(self, project_id, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["project"] != project_id:
                raise FileNotFoundError("找不到这个导出任务。")
            return dict(job)

    def result(self, project_id, job_id):
        job = self.status(project_id, job_id)
        if job["status"] != "completed":
            raise ValueError("导出尚未完成。")
        path = Path(job["path"]).resolve(strict=True)
        if path.parent != self.output_directory or not path.is_file():
            raise FileNotFoundError("导出文件已不在原来的位置。")
        return path

    def _update(self, job, **fields):
        with self.lock:
            job.update(fields)

    def _run(self, job, project, manifest, state, ffmpeg, start, end, stem):
        self._update(job, status="running")
        try:
            self.output_directory.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.output_directory, prefix=".mv-render-") as temporary:
                directory = Path(temporary)
                format_name = job["format"]
                rendering = directory / ("video." + format_name)
                graph = TimelineGraph(ffmpeg, manifest, start, end, directory)
                for layer in effective_layers(self.library, project, manifest, state):
                    graph.add(layer)
                command = graph.command(format_name, job["bitrate"], rendering)
                failure = self._encode(command, directory, job, end - start)
                if failure and "permission denied" in failure.casefold() and (
                        str(rendering).casefold() in failure.casefold() or "error opening output" in failure.casefold()):
                    # The Python host can open the destination on some Windows installations
                    # that reject FFmpeg's direct file open. Pass the opened handle to the muxer.
                    self._update(job, progress=0)
                    with rendering.open("wb") as output:
                        fallback = stream_command(command, format_name)
                        failure = self._encode(fallback, directory, job, end - start, stdout=output)
                    if failure is None and format_name == "webm":
                        set_streamed_webm_duration(rendering, end - start)
                if failure is not None:
                    raise ValueError("FFmpeg 导出失败。" + ("\n" + failure if failure else ""))
                if not rendering.is_file() or not rendering.stat().st_size:
                    raise ValueError("FFmpeg 未生成成片。")
                destination = place_output(rendering, self.output_directory, stem, format_name)
            self._update(job, status="completed", progress=100, filename=destination.name, path=str(destination))
        except Exception as exc:
            self._update(job, status="failed", error=str(exc) or exc.__class__.__name__)

    def _encode(self, command, directory, job, duration, stdout=subprocess.DEVNULL):
        errors = deque(maxlen=30)
        progress = 0
        with subprocess.Popen(command, cwd=directory, stdout=stdout, stderr=subprocess.PIPE,
                              creationflags=NO_WINDOW) as process:
            for line in process.stderr:
                key, delimiter, value = line.partition(b"=")
                if key == b"out_time_us" and value.strip().lstrip(b"-").isdigit():
                    percentage = min(99, math.floor(int(value) / 1_000_000 / duration * 100))
                    if percentage > progress:
                        progress = percentage
                        self._update(job, progress=progress)
                elif not delimiter or not re.fullmatch(rb"(?:stream_\d+_\d+_)?[a-z_]+", key):
                    errors.append(line)
            if process.wait():
                return error_text(b"".join(errors)[-6000:]).strip()
        return None
