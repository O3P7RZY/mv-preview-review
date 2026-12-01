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


def duration(path):
    command = shutil.which("ffmpeg")
    if not command:
        raise ValueError("自动安排视频或音频需要 FFmpeg，也可以在时间线 JSON 中指定出场长度。")
    args = [command, "-nostdin", "-hide_banner", "-i", str(path)]
    process = subprocess.run(args, capture_output=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    match = re.search(rb"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", process.stderr)
    if not match:
        raise ValueError(f"无法读取媒体时长：{path.name}")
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
        length = 3 if kind == "image" else duration(path)
        start = 0 if kind == "audio" else time
        name = path.relative_to(root).as_posix()
        counts[name] = counts.get(name, 0) + 1
        layer = {"id": "asset-" + hash_id(name, str(counts[name])),
                 "kind": kind, "src": name, "start": start, "end": start + length}
        if kind != "audio":
            time = round(start + length, 6)
        layers.append(layer)
    return {"schema": 1, "width": width, "height": height, "fps": fps, "layers": layers}


def validate_manifest(root, raw):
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
        low = number(item.get("start", 0), f"{key} 起点", 0, 86400)
        high = number(item.get("end"), f"{key} 终点", low, 86400)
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
            path = path_inside(root, item.get("src"))
            if path.suffix.lower() not in SUPPORTED[kind]:
                raise ValueError(f"文件格式与图层类型不一致：{path.name}")
            layer["src"] = path.relative_to(root).as_posix()
        if kind in ("audio", "video"):
            layer["in"] = number(item.get("in", 0), f"{key} 素材入点", 0, 86400)
            layer["volume"] = number(item.get("volume", 1), f"{key} 音量", 0, 1)
            layer["rate"] = number(item.get("rate", 1), f"{key} 速度", 0.25, 4)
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
    length = number(raw.get("duration", length), "时间线长度", length, 86400)
    return {"schema": 1, "width": width, "height": height, "fps": fps, "duration": length, "layers": layers}


def read_manifest(project):
    file = Path(project["manifest"])
    root = Path(project["root"])
    manifest = json.loads(file.read_text(encoding="utf-8-sig"))
    return validate_manifest(root, manifest)


def manifest_revision(project):
    # Track in-place asset changes too, so a new image from an agent triggers a redraw.
    path = Path(project["manifest"])
    revision = stamp(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return hash_id(revision)
    root = Path(project["root"])
    parts = [revision]
    layers = data.get("layers", []) if isinstance(data, dict) else []
    for layer in layers if isinstance(layers, list) else []:
        if not isinstance(layer, dict) or not layer.get("src"):
            continue
        try:
            media = path_inside(root, layer["src"])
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
