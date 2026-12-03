import json
import math
import os
import re
import shutil
import subprocess
import wave
from functools import lru_cache
from pathlib import Path

from library import VIDEO, build_clip, clean_path_input, find_ffmpeg, hash_id, stamp
from review_store import json_text


IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
AUDIO = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac"}
SUPPORTED = {"image": IMAGES, "video": VIDEO, "audio": AUDIO}
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
MANAGED_SOURCE = "@media/"
MAX_TIMELINE = 86400
FOLDER_TIMELINE_CANDIDATES = (
    "mv_preview_timeline.json",
    "timeline.json",
    ".mv-preview/timeline.json",
)
GENERIC_FOLDER_NAMES = {"output", "out", "dist", "build", "render", "renders", "export", "exports"}


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} 需要在 {low} 至 {high} 之间。")
    return value


def path_inside(root, value):
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ValueError("素材路径无效。")
    normalized = value if value.startswith("\\\\") else value.replace("\\", "/")
    file = (root / normalized).resolve(strict=True)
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


def _probe_media_stderr(path, missing_message="自动安排视频或音频需要 FFmpeg，也可以在时间线 JSON 中指定出场长度。"):
    command = find_ffmpeg()
    if not command:
        raise ValueError(missing_message)
    args = [command, "-nostdin", "-hide_banner", "-protocol_whitelist", "file,pipe", "-i", str(path)]
    try:
        process = subprocess.run(args, capture_output=True, timeout=15,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"读取媒体信息超时：{path.name}") from error
    return process.stderr


def duration(path, kind=None):
    path = Path(path)
    return _cached_duration(path, kind, stamp(path))


@lru_cache(maxsize=256)
def _cached_duration(path, kind, _version):
    if kind == "audio" and path.suffix.lower() == ".wav":
        # FFmpeg's human-readable Duration line rounds to centiseconds.
        try:
            with wave.open(str(path), "rb") as audio:
                return audio.getnframes() / audio.getframerate()
        except (EOFError, wave.Error):
            pass
    stderr = _probe_media_stderr(path)
    match = re.search(rb"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if not match:
        raise ValueError(f"无法读取媒体时长：{path.name}")
    if kind in ("audio", "video"):
        stream_type = b": Audio:" if kind == "audio" else b": Video:"
        if not any(b"Stream #" in line and stream_type in line and b"(attached pic)" not in line
                   for line in stderr.splitlines()):
            label = "音轨" if kind == "audio" else "视频流"
            raise ValueError(f"素材中没有可用的{label}：{path.name}")
    hour, minute, second = map(float, match.groups())
    return 3600 * hour + 60 * minute + second


def probe_video(path):
    path = Path(path)
    stderr = _probe_media_stderr(
        path,
        missing_message="直接建立剪辑工程需要 FFmpeg 读取视频时长与分辨率；也可改选「独立视频逐帧审片」直接打开。",
    )
    match = re.search(rb"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if not match:
        raise ValueError(f"无法读取视频时长：{path.name}")
    hour, minute, second = map(float, match.groups())
    length = round(3600 * hour + 60 * minute + second, 6)
    if not 0.001 <= length <= MAX_TIMELINE:
        raise ValueError(f"视频时长无效或超过 24 小时：{path.name}")
    lines = stderr.decode("utf-8", errors="replace").splitlines()
    video_index = next(
        (idx for idx, line in enumerate(lines)
         if "Stream #" in line and ": Video:" in line and "(attached pic)" not in line),
        None,
    )
    if video_index is None:
        raise ValueError(f"素材中没有可用的视频流：{path.name}")
    stream_line = lines[video_index]
    details = stream_line.split(": Video:", 1)[1]
    width = height = None
    for token in details.split(","):
        size = re.match(r"\s*(\d{2,5})x(\d{2,5})(?:\s+\[.*)?\s*\Z", token)
        if size:
            w, h = int(size.group(1)), int(size.group(2))
            if w >= 64 and h >= 64:
                width, height = w, h
                break
    rotation = 0.0
    for follow in lines[video_index + 1:]:
        if "Stream #" in follow or (follow and not follow[0].isspace()):
            break
        rot = re.search(r"displaymatrix:\s*rotation of\s*([+-]?\d+(?:\.\d+)?)", follow, re.I)
        if not rot:
            rot = re.search(r"\brotate\s*:\s*([+-]?\d+)", follow, re.I)
        if rot:
            rotation = float(rot.group(1))
            break
    if width and height and round(abs(rotation)) % 180 == 90:
        width, height = height, width
    if not width or not height:
        width, height = 1920, 1080
    elif max(width, height) > 4096:
        scale = 4096 / max(width, height)
        width = max(160, int(round(width * scale / 2)) * 2)
        height = max(160, int(round(height * scale / 2)) * 2)
    else:
        width = max(160, min(4096, width))
        height = max(160, min(4096, height))
    fps_match = re.search(r"(\d+(?:\.\d+)?)\s+fps\b", details) or re.search(r"(\d+(?:\.\d+)?)\s+tbr\b", details)
    fps = float(fps_match.group(1)) if fps_match else 30.0
    if not 1 <= fps <= 120:
        fps = 30.0
    fps = int(round(fps)) if abs(fps - round(fps)) < 1e-4 else round(fps, 3)
    return {"duration": length, "width": width, "height": height, "fps": fps}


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
        cleaned = clean_path_input(value)
        path = path_inside(root, cleaned)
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
            if "sourceDuration" in item:
                layer["sourceDuration"] = number(item["sourceDuration"], f"{key} 素材时长", 0.001, math.inf)
            clip_length = high - low
            envelope_offset = number(item.get("envelopeOffset", 0), f"{key} 淡变起点", 0, MAX_TIMELINE)
            envelope_length = number(item.get("envelopeLength", clip_length), f"{key} 淡变总长",
                                     max(0, envelope_offset + clip_length - 1e-6), MAX_TIMELINE)
            if envelope_offset or "envelopeLength" in item:
                layer.update(envelopeOffset=envelope_offset, envelopeLength=envelope_length)
            for field, label in (("fadeIn", "淡入"), ("fadeOut", "淡出")):
                if field in item:
                    layer[field] = number(item[field], f"{key} {label}", 0, envelope_length + 1e-6)
            if kind == "audio" and {"loops", "loopLength", "loopPhase", "loopOffset"} & item.keys():
                loops = number(item.get("loops", 1), f"{key} 循环次数", 1, 100)
                if int(loops) != loops:
                    raise ValueError("循环次数必须为整数。")
                period = number(item.get("loopLength", clip_length / loops), f"{key} 单次长度", 0.001, MAX_TIMELINE)
                phase = number(item.get("loopPhase", 0), f"{key} 循环偏移", 0, period)
                if phase >= period:
                    raise ValueError("循环偏移必须小于单次长度。")
                layer.update(loops=int(loops), loopLength=period, loopPhase=phase)
                if "loopOffset" in item:
                    offset = number(item["loopOffset"], f"{key} 循环窗口偏移", 0, MAX_TIMELINE * 100)
                    if min((offset - phase) % period, (phase - offset) % period) > 1e-7:
                        raise ValueError("循环窗口偏移与素材播放位置不一致。")
                    layer["loopOffset"] = offset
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


def unique_project_id(library, prefix, *parts):
    base = f"{prefix}-{hash_id(*parts)[:12]}"
    if not library.project(base):
        return base
    for index in range(2, 1000):
        candidate = f"{base}-{index}"
        if len(candidate) <= 64 and not library.project(candidate):
            return candidate
    raise ValueError("同名工程过多，请换一个工程名称。")


def suggested_folder_name(root):
    name = root.name.strip()
    # "output", "output_v2", "renders-3" … describe the folder's role, not the project.
    generic = re.sub(r"[\s_-]*v?\d+\Z", "", name, flags=re.I).casefold()
    if generic in GENERIC_FOLDER_NAMES and root.parent.name.strip():
        return root.parent.name.strip()[:100]
    return (name or str(root))[:100]


def _manifest_summary(manifest):
    counts = {"video": 0, "audio": 0, "image": 0, "text": 0}
    for layer in manifest.get("layers", []):
        kind = layer.get("kind")
        if kind in counts:
            counts[kind] += 1
    parts = []
    for kind, unit in (("video", "段视频"), ("image", "张图片"), ("text", "条字幕"), ("audio", "条音频")):
        if counts[kind]:
            parts.append(f"{counts[kind]} {unit}")
    beats = manifest.get("beats") or {}
    has_beats = bool(beats.get("bpm") or beats.get("markers"))
    if has_beats:
        parts.append("含节拍")
    return counts, " · ".join(parts) or f"{len(manifest.get('layers', []))} 个图层", has_beats


def find_folder_timeline(root):
    first_error = None
    for relative in FOLDER_TIMELINE_CANDIDATES:
        candidate = (root / relative).resolve()
        try:
            if not candidate.is_relative_to(root) or not candidate.is_file():
                continue
            raw = json.loads(candidate.read_text(encoding="utf-8-sig"))
            manifest = validate_manifest(root, raw)
            return relative, manifest, None
        except (OSError, ValueError) as exc:
            if first_error is None:
                first_error = (relative, str(exc))
    return None, None, first_error


def inspect_folder(folder):
    cleaned = clean_path_input(folder)
    if not cleaned:
        return {"state": "empty"}
    try:
        root = Path(cleaned).expanduser().resolve(strict=True)
    except OSError:
        return {"state": "error", "error": "找不到该文件夹，请检查路径是否正确。"}
    if not root.is_dir():
        return {"state": "error", "error": "所选路径不是文件夹，请选择工程文件夹或素材文件夹。"}
    media_counts = {"video": 0, "image": 0, "audio": 0}
    try:
        for entry in root.iterdir():
            if not entry.is_file():
                continue
            ext = entry.suffix.lower()
            if ext in VIDEO:
                media_counts["video"] += 1
            elif ext in IMAGES:
                media_counts["image"] += 1
            elif ext in AUDIO:
                media_counts["audio"] += 1
    except OSError as exc:
        return {"state": "error", "error": f"无法读取文件夹内容：{exc}"}
    suggested = suggested_folder_name(root)
    relative, manifest, error = find_folder_timeline(root)
    if manifest is not None:
        counts, summary, has_beats = _manifest_summary(manifest)
        return {
            "state": "timeline",
            "folder": str(root),
            "timelineFile": relative,
            "suggestedName": suggested,
            "width": manifest["width"],
            "height": manifest["height"],
            "fps": manifest["fps"],
            "duration": manifest["duration"],
            "layerCount": len(manifest["layers"]),
            "counts": counts,
            "summary": summary,
            "hasBeats": has_beats,
            "mediaCounts": media_counts,
        }
    if error is not None:
        return {
            "state": "error",
            "folder": str(root),
            "timelineFile": error[0],
            "suggestedName": suggested,
            "error": f"检测到 {error[0]}，但时间线校验未通过：{error[1]}",
            "mediaCounts": media_counts,
        }
    parts = []
    for kind, unit in (("video", "个视频"), ("image", "张图片"), ("audio", "个音频")):
        if media_counts[kind]:
            parts.append(f"{media_counts[kind]} {unit}")
    summary = " · ".join(parts)
    return {
        "state": "media",
        "folder": str(root),
        "suggestedName": suggested,
        "mediaCounts": media_counts,
        "summary": summary,
    }


def create_project(library, name, folder, files, fps, width, height, raw=None, identifier=None,
                   use_detected_timeline=True):
    cleaned_folder = clean_path_input(folder) if isinstance(folder, str) else folder
    if not cleaned_folder:
        raise ValueError("请选择工程文件夹或素材文件夹。")
    root = Path(cleaned_folder).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("请选择工程文件夹或素材文件夹。")
    name = (name or "").strip() or suggested_folder_name(root)
    if not 1 <= len(name) <= 100:
        raise ValueError("工程名称需要 1 至 100 个字。")
    if identifier is not None:
        if not SAFE_ID.fullmatch(identifier) or library.project(identifier):
            raise ValueError("工程 ID 格式无效或已经存在。")
    else:
        identifier = unique_project_id(library, "video", name, str(root))
    clean_files = [clean_path_input(item) for item in (files or []) if clean_path_input(item)]
    if raw is not None:
        manifest = validate_manifest(root, raw)
    elif not clean_files and use_detected_timeline:
        relative, detected, error = find_folder_timeline(root)
        if detected is not None:
            manifest = detected
        elif error is not None:
            raise ValueError(f"检测到工程时间线 {error[0]}，但校验未通过：{error[1]}")
        else:
            manifest = validate_manifest(root, auto_timeline(root, clean_files, fps, width, height))
    else:
        manifest = validate_manifest(root, auto_timeline(root, clean_files, fps, width, height))
    file = library.store.directory / "projects" / identifier / "timeline.json"
    project = {"id": identifier, "name": name, "root": str(root), "manifest": str(file),
               "fps": manifest["fps"], "watch": []}
    save_manifest(library.store, file, manifest)
    library.store.add_project(project)
    return project


def import_video_project(library, video_path, name="", mode="timeline", identifier=None):
    if mode not in ("timeline", "standalone"):
        raise ValueError("请选择有效的打开方式（timeline 或 standalone）。")
    cleaned = clean_path_input(video_path) if isinstance(video_path, str) else str(video_path)
    if not cleaned:
        raise ValueError("请先选择或粘贴本地视频文件路径。")
    clip = build_clip(cleaned, published=True)
    source = Path(clip["path"])
    project_name = (name or "").strip() or source.stem[:100] or source.name[:100]
    if not 1 <= len(project_name) <= 100:
        raise ValueError("工程名称需要 1 至 100 个字。")
    if mode == "timeline":
        media = probe_video(source)
        manifest = {
            "schema": 1,
            "width": media["width"],
            "height": media["height"],
            "fps": media["fps"],
            "duration": media["duration"],
            "layers": [{
                "id": "base-video",
                "name": source.stem[:240],
                "kind": "video",
                "src": source.name,
                "start": 0,
                "end": media["duration"],
            }],
        }
        with library.lock:
            project = create_project(library, project_name, source.parent, [], None, None, None,
                                     raw=manifest, identifier=identifier, use_detected_timeline=False)
        return {**project, "mode": "timeline", "media": {"path": str(source), **media}}
    media = None
    try:
        media = probe_video(source)
    except ValueError:
        media = None
    fps = media["fps"] if media else 30
    with library.lock:
        if identifier is not None:
            if not SAFE_ID.fullmatch(identifier) or library.project(identifier):
                raise ValueError("工程 ID 格式无效或已经存在。")
            project_id = identifier
        else:
            project_id = unique_project_id(library, "clip", project_name, str(source))
        project = {"id": project_id, "name": project_name, "root": str(source.parent),
                   "fps": fps, "watch": []}
        library.store.add_project(project)
        library.store.publish(project_id, clip)
    return {**project, "mode": "standalone", "clip": clip, "media": {"path": str(source), **(media or {})}}
