import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path

from library import VIDEO, hash_id, stamp
from review_store import json_text


IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
AUDIO = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac"}
SUPPORTED = {"image": IMAGES, "video": VIDEO, "audio": AUDIO}
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
MANAGED_SOURCE = "@media/"
MAX_TIMELINE = 86400


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} 需要在 {low} 至 {high} 之间。")
    return value


def path_inside(root, value):
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ValueError("素材路径无效。")
    file = (root / value).resolve(strict=True)
    if not file.is_relative_to(root) or not file.is_file():
        raise ValueError(f"素材需要放在选定目录内：{value}")
    return file


def media_directory(project):
    return Path(project["manifest"]).parent / "media"


def source_path(root, value, managed=None):
    if isinstance(value, str) and value.startswith(MANAGED_SOURCE):
        name = value.removeprefix(MANAGED_SOURCE)
        if managed is not None and re.fullmatch(r"[0-9a-f]{20}\.[a-z0-9]{2,5}", name):
            return path_inside(managed.resolve(), name)
    return path_inside(root, value)


def layer_path(project, layer):
    return source_path(Path(project["root"]).resolve(), layer["src"], media_directory(project))


def validate_beats(value):
    if value is None:
        return {"bpm": None, "offset": 0, "markers": []}
    if not isinstance(value, dict):
        raise ValueError("节拍设置格式无效。")
    bpm = value.get("bpm")
    if bpm is not None:
        bpm = number(bpm, "BPM", 20, 400)
    offset = number(value.get("offset", 0), "节拍起点", 0, MAX_TIMELINE)
    markers = value.get("markers", [])
    if not isinstance(markers, list) or len(markers) > 5000:
        raise ValueError("最多保存 5,000 个卡点。")
    return {"bpm": bpm, "offset": offset,
            "markers": sorted({round(number(at, "卡点时间", 0, MAX_TIMELINE), 6) for at in markers})}


def duration(path, kind=None):
    command = shutil.which("ffmpeg")
    if not command:
        raise ValueError("自动安排视频或音频需要 FFmpeg，也可以在时间线 JSON 中指定出场长度。")
    args = [command, "-nostdin", "-hide_banner", "-protocol_whitelist", "file,pipe", "-i", str(path)]
    try:
        process = subprocess.run(args, capture_output=True, timeout=15,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"读取媒体时长超时：{path.name}") from error
    match = re.search(rb"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", process.stderr)
    if not match:
        raise ValueError(f"无法读取媒体时长：{path.name}")
    if kind in ("audio", "video"):
        stream_type = b": Audio:" if kind == "audio" else b": Video:"
        if not any(b"Stream #" in line and stream_type in line and b"(attached pic)" not in line
                   for line in process.stderr.splitlines()):
            label = "音轨" if kind == "audio" else "视频流"
            raise ValueError(f"素材中没有可用的{label}：{path.name}")
    hour, minute, second = map(float, match.groups())
    return 3600 * hour + 60 * minute + second


def auto_timeline(root, files, fps, width, height):
    if not files:
        entries = sorted(root.iterdir(), key=lambda path: path.name.casefold())
        files = [path.name for path in entries if path.is_file() and path.suffix.lower() in VIDEO | IMAGES]
    if not files:
        raise ValueError("选定文件夹中没有可预览的图片或视频。可填写具体的素材路径。")
    if len(files) > 250:
        raise ValueError("请从该目录选出最多 250 个素材文件，并按想要的顺序填写路径。")
    time = 0
    layers = []
    counts = {}
    for value in files:
        path = path_inside(root, value)
        extension = path.suffix.lower()
        kind = next((kind for kind, extensions in SUPPORTED.items() if extension in extensions), None)
        if kind is None:
            raise ValueError(f"暂不支持此素材格式：{path.name}")
        length = 3 if kind == "image" else duration(path, kind)
        start = 0 if kind == "audio" else time
        name = path.relative_to(root).as_posix()
        counts[name] = counts.get(name, 0) + 1
        layer = {"id": "asset-" + hash_id(name, str(counts[name])),
                 "kind": kind, "src": name, "start": start, "end": start + length}
        if kind != "audio":
            time = round(start + length, 6)
        layers.append(layer)
    return {"schema": 1, "width": width, "height": height, "fps": fps, "layers": layers}


def validate_manifest(root, raw, *, managed=None):
    if not isinstance(raw, dict) or raw.get("schema", 1) != 1:
        raise ValueError("时间线需要使用 schema 1。")
    width = int(number(raw.get("width", 1920), "画面宽度", 160, 4096))
    height = int(number(raw.get("height", 1080), "画面高度", 160, 4096))
    fps = number(raw.get("fps", 30), "帧率", 1, 120)
    if not isinstance(raw.get("layers"), list) or not 1 <= len(raw["layers"]) <= 1500:
        raise ValueError("时间线需要 1 至 1500 个图层。")
    ids = set()
    length = 0
    layers = []
    for item in raw["layers"]:
        if not isinstance(item, dict):
            raise ValueError("图层需要是对象。")
        key, kind = item.get("id"), item.get("kind")
        if not isinstance(key, str) or not SAFE_ID.fullmatch(key) or key in ids:
            raise ValueError(f"图层 ID 无效或重复：{key}")
        ids.add(key)
        if kind not in ("image", "video", "audio", "text"):
            raise ValueError(f"图层类型无效：{key}")
        low = number(item.get("start", 0), f"{key} 起点", 0, MAX_TIMELINE)
        high = number(item.get("end"), f"{key} 终点", low, MAX_TIMELINE)
        if high <= low:
            raise ValueError(f"终点需要大于起点：{key}")
        label = item.get("name", "")
        if not isinstance(label, str) or len(label) > 240:
            raise ValueError(f"图层名称无效：{key}")
        layer = {"id": key, "kind": kind, "start": low, "end": high, "name": label}
        if kind == "text":
            text = item.get("text")
            if not isinstance(text, str) or len(text) > 4000:
                raise ValueError(f"图层文字无效：{key}")
            layer.update(text=text, x=number(item.get("x", width / 2), f"{key} X", -8192, 8192),
                         y=number(item.get("y", height * 0.85), f"{key} Y", -8192, 8192),
                         size=number(item.get("size", min(width, height) * 0.05), f"{key} 字号", 8, 1000))
            color = item.get("color", "#ffffff")
            if not isinstance(color, str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", color):
                raise ValueError(f"文字颜色需要是 #RRGGBB：{key}")
            layer["color"] = color
        else:
            raw_source = item.get("src")
            path = source_path(root, raw_source, managed)
            if path.suffix.lower() not in SUPPORTED[kind]:
                raise ValueError(f"文件格式与图层类型不一致：{path.name}")
            if managed is not None and path.is_relative_to(managed.resolve()):
                layer["src"] = MANAGED_SOURCE + path.name
            else:
                layer["src"] = path.relative_to(root).as_posix()
        if kind in ("audio", "video"):
            layer["in"] = number(item.get("in", 0), f"{key} 素材入点", 0, MAX_TIMELINE)
            layer["volume"] = number(item.get("volume", 1), f"{key} 音量", 0, 1)
            layer["rate"] = number(item.get("rate", 1), f"{key} 速度", 0.25, 4)
            clip_length = high - low
            envelope_offset = number(item.get("envelopeOffset", 0), f"{key} 淡变起点", 0, MAX_TIMELINE)
            envelope_length = number(item.get("envelopeLength", clip_length), f"{key} 淡变总长",
                                     max(0, envelope_offset + clip_length - 1e-6), MAX_TIMELINE)
            if envelope_offset or "envelopeLength" in item:
                layer.update(envelopeOffset=envelope_offset, envelopeLength=envelope_length)
            for field, label in (("fadeIn", "淡入"), ("fadeOut", "淡出")):
                if field in item:
                    layer[field] = number(item[field], f"{key} {label}", 0, envelope_length + 1e-6)
            if kind == "audio" and {"loops", "loopLength", "loopPhase"} & item.keys():
                loops = number(item.get("loops", 1), f"{key} 循环次数", 1, 100)
                if int(loops) != loops:
                    raise ValueError("循环次数必须为整数。")
                period = number(item.get("loopLength", clip_length / loops), f"{key} 单次长度", 0.001, MAX_TIMELINE)
                phase = number(item.get("loopPhase", 0), f"{key} 循环偏移", 0, period)
                if phase >= period:
                    raise ValueError("循环偏移必须小于单次长度。")
                layer.update(loops=int(loops), loopLength=period, loopPhase=phase)
        if kind in ("image", "video"):
            for k, default, a, b in [("x", width / 2, -8192, 8192), ("y", height / 2, -8192, 8192),
                                     ("width", width, 1, 8192), ("height", height, 1, 8192),
                                     ("opacity", 1, 0, 1)]:
                layer[k] = number(item.get(k, default), f"{key} {k}", a, b)
            if item.get("fit", "contain") not in ("contain", "cover"):
                raise ValueError(f"{key} fit 请选择 contain 或 cover。")
            layer["fit"] = item.get("fit", "contain")
        length = max(high, length)
        layers.append(layer)
    length = number(raw.get("duration", length), "时间线长度", length, MAX_TIMELINE)
    manifest = {"schema": 1, "width": width, "height": height, "fps": fps, "duration": length, "layers": layers}
    if "beats" in raw:
        manifest["beats"] = validate_beats(raw["beats"])
    return manifest


def read_manifest(project):
    file = Path(project["manifest"])
    root = Path(project["root"]).resolve()
    manifest = json.loads(file.read_text(encoding="utf-8-sig"))
    return validate_manifest(root, manifest, managed=media_directory(project))


def manifest_revision(project):
    # Track in-place asset changes too, so a new image from an agent triggers a redraw.
    path = Path(project["manifest"])
    revision = stamp(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return hash_id(revision)
    parts = [revision]
    layers = data.get("layers", []) if isinstance(data, dict) else []
    for layer in layers if isinstance(layers, list) else []:
        if not isinstance(layer, dict) or not layer.get("src"):
            continue
        try:
            media = layer_path(project, layer)
            parts.append(os.path.normcase(str(media)) + stamp(media))
        except (ValueError, OSError):
            parts.append(str(layer["src"]) + "=missing")
    return hash_id(*parts)


def save_manifest(store, file, raw):
    file.parent.mkdir(parents=True, exist_ok=True)
    store.atomic_bytes(file, (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def create_project(library, name, folder, files, fps, width, height, raw=None, identifier=None):
    name = name.strip()
    if not 1 <= len(name) <= 100:
        raise ValueError("工程名称需要 1 至 100 个字。")
    root = Path(folder).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("请选择素材文件夹。")
    identifier = identifier or "video-" + hash_id(name, str(root))[:12]
    if not SAFE_ID.fullmatch(identifier) or library.project(identifier):
        raise ValueError("工程 ID 格式无效或已经存在。")
    manifest = validate_manifest(root, raw if raw is not None else auto_timeline(root, files, fps, width, height))
    file = library.store.directory / "projects" / identifier / "timeline.json"
    project = {"id": identifier, "name": name, "root": str(root), "manifest": str(file),
               "fps": manifest["fps"], "watch": []}
    save_manifest(library.store, file, manifest)
    library.store.add_project(project)
    return project
