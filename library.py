import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from functools import lru_cache
from pathlib import Path, PurePosixPath


VIDEO = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
SOUNDS = {".wav", ".flac", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
SOURCE = {".html", ".js", ".mjs", ".css", ".json", ".png", ".jpg", ".jpeg", ".webp", ".gif",
          ".bmp", ".ttf", ".otf", ".woff", ".woff2", ".svg", ".bin"} | SOUNDS
EXCLUDED = (".part.", ".partial.", ".tmp.", ".writing.", ".rendering.")
_AUDIO_CACHE_LOCKS = tuple(threading.Lock() for _ in range(32))
_AUDIO_RATE = 48000
_FLAC_SAMPLE_MASK = (1 << 36) - 1


def clean_path_input(value):
    if not isinstance(value, str):
        return ""
    text = value.strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


def _ffmpeg_works(executable):
    if not executable:
        return False
    try:
        result = subprocess.run([executable, "-version"], capture_output=True, timeout=5,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@lru_cache(maxsize=4)
def _resolve_ffmpeg(path_env, override):
    candidates = []
    if override:
        candidates.append(override)
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(which)
    names = ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg",)
    for directory in path_env.split(os.pathsep):
        if not directory:
            continue
        for name in names:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate):
                candidates.append(candidate)
    seen = set()
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key in seen:
            continue
        seen.add(key)
        if _ffmpeg_works(candidate):
            return candidate
    try:
        import imageio_ffmpeg
        fallback = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        fallback = None
    if fallback and _ffmpeg_works(fallback):
        return fallback
    return None


def find_ffmpeg():
    return _resolve_ffmpeg(os.environ.get("PATH", ""), os.environ.get("MV_PREVIEW_FFMPEG", "").strip())


def stamp(path):
    info = path.stat()
    return f"{info.st_mtime_ns:x}-{info.st_size:x}"


def hash_id(*parts):
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:20]


def mime(path):
    return {".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
            ".webp": "image/webp", ".otf": "font/otf", ".ttf": "font/ttf",
            ".m4v": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo",
            ".wav": "audio/wav", ".flac": "audio/flac", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}.get(
        Path(path).suffix.lower(), mimetypes.guess_type(str(path))[0] or "application/octet-stream")


def source_revision(project):
    root = Path(project["root"])
    work = root / project["entry"]
    files = []
    for folder in [work, work / "src", work / "lib", work / "assets", work / "assets_2x", work / "fonts"]:
        if folder.is_dir():
            files.extend(path for path in folder.iterdir() if path.is_file() and path.suffix.lower() in SOURCE)
    files.extend(root / path for path in project.get("assetOverrides", {}).values())
    if root.is_dir():
        files.extend(path for path in root.iterdir() if path.is_file() and path.suffix.lower() in SOUNDS)
    if project.get("archive"):
        files.append(root / project["archive"])
    parts = []
    for path in sorted(set(files)):
        try:
            parts.append(f"{path.relative_to(root)}={stamp(path)}")
        except FileNotFoundError:
            continue
    return hash_id(*parts)


def build_clip(path, label=None, start=None, note="", published=False):
    raw_path = clean_path_input(path) if isinstance(path, str) else path
    if not raw_path:
        raise ValueError("请选择本地视频文件。")
    path = Path(raw_path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in VIDEO:
        raise ValueError("请选择受支持的视频文件（MP4、MOV、WebM、M4V、MKV 或 AVI）。")
    info = path.stat()
    if not info.st_size:
        raise ValueError("视频文件大小为零。")
    fingerprint = f"{info.st_mtime_ns:x}-{info.st_size:x}"
    return {"id": "c-" + hash_id(os.path.normcase(str(path)), fingerprint), "path": str(path),
            "name": label or path.stem, "file": path.name, "stamp": fingerprint,
            "modified": info.st_mtime, "bytes": info.st_size, "start": start,
            "note": note, "published": published}


class Library:
    def __init__(self, configuration, store):
        self.fixed = json.loads(configuration.read_text(encoding="utf-8-sig"))
        self.store = store
        self.lock = threading.Lock()
        self.observed = {}
        self.previous = {}
        self.last_scan = {}
        self.archives = {}
        self.started = time.time()

    def projects(self):
        installed = [project for project in self.fixed if (Path(project["root"]) / project["entry"] / "MV渲染器.html").is_file()]
        return installed + self.store.projects()

    def project(self, identifier):
        return next((project for project in self.projects() if project["id"] == identifier), None)

    def watches(self, project):
        return list(dict.fromkeys(project["watch"] + self.store.watches(project["id"])))

    def audio_options(self, project):
        root = Path(project["root"]).resolve()
        locations = [root]
        if project.get("entry"):
            work = root / project["entry"]
            locations.extend([work, work / "audio", work / "assets" / "audio"])
        locations.extend(root / name for name in project.get("audioFolders", []))
        paths = set()
        for location in locations:
            try:
                for path in location.iterdir():
                    if path.suffix.lower() in SOUNDS and path.is_file() and path.resolve().is_relative_to(root):
                        paths.add(str(path.resolve()))
            except OSError:
                continue
        return sorted(paths, key=lambda path: (Path(path).suffix not in (".wav", ".flac"), path.casefold()))

    def soundtrack(self, project, declared=None, automatic=False):
        choice = {"mode": "auto"} if automatic else self.store.audio_choice(project["id"])
        if choice["mode"] == "mute":
            return None
        if choice["mode"] == "file":
            return Path(choice["path"]), None
        if declared:
            try:
                return self.source(project, declared)
            except FileNotFoundError:
                pass
        choices = self.audio_options(project)
        if not choices:
            return None
        basename = Path(declared).name.casefold() if declared else ""
        matching = next((value for value in choices if Path(value).name.casefold() == basename), None)
        preferred = [value for value in choices if re.search(r"配乐|主题曲|soundtrack|music|master|完整歌曲|^audio\.", Path(value).name, re.I)]
        if matching or len(preferred) == 1 or len(choices) == 1:
            return Path(matching or (preferred[0] if preferred else choices[0])), None
        return None

    def scan(self, project, force=False):
        identifier = project["id"]
        checked_at = time.monotonic()
        with self.lock:
            if not force and checked_at - self.last_scan.get(identifier, 0) < 0.8:
                return self.previous[identifier]
            old = self.previous.get(identifier)
            published = {}
            for clip in self.store.publications(identifier):
                try:
                    if stamp(Path(clip["path"])) == clip["stamp"]:
                        published[clip["id"]] = clip
                except OSError:
                    continue
            first_seen = {}
            stable = {}
            prior_seen = self.observed.get(identifier, {})
            for folder in self.watches(project):
                try:
                    entries = list(Path(folder).iterdir())
                except OSError:
                    continue
                for path in entries:
                    if path.suffix.lower() not in VIDEO or path.name.startswith("."):
                        continue
                    if any(part in path.name.lower() for part in EXCLUDED):
                        continue
                    try:
                        clip = build_clip(path)
                    except (OSError, ValueError):
                        continue
                    key = clip["id"]
                    first_seen[key] = prior_seen.get(key, checked_at)
                    if (old is None and clip["modified"] < self.started - 4) or checked_at - first_seen[key] >= 1.5:
                        stable[key] = clip
            if project.get("manifest"):
                from composition import manifest_revision

                raw_revision = manifest_revision(project)
            else:
                raw_revision = source_revision(project) if project.get("entry") else None
            source_key = "source:" + str(raw_revision)
            first_seen[source_key] = prior_seen.get(source_key, checked_at)
            revision = raw_revision if old is None or checked_at - first_seen[source_key] >= 1.5 else old["source"]
            current = {"source": revision,
                       "clips": sorted({**stable, **published}.values(), key=lambda clip: clip["modified"], reverse=True)}
            self.observed[identifier] = first_seen
            self.last_scan[identifier] = checked_at
            self.previous[identifier] = current
            if old is not None:
                if revision != old["source"]:
                    self.store.record_version(identifier, {"mode": "timeline", "sourceVersion": revision})
                old_keys = {clip["id"] for clip in old["clips"]}
                for clip in stable.values():
                    if clip["id"] not in old_keys and clip["id"] not in published:
                        self.store.record_version(identifier, {"mode": "video", **clip})
            return current

    def clip(self, project, identifier):
        return next((clip for clip in self.scan(project)["clips"] if clip["id"] == identifier), None)

    def source(self, project, request_path):
        root = Path(project["root"]).resolve()
        relative = PurePosixPath(request_path)
        if relative.is_absolute() or any(":" in part or "\\" in part or part in ("..", ".git")
                                        for part in relative.parts):
            raise FileNotFoundError
        if relative.suffix.lower() not in SOURCE:
            raise FileNotFoundError
        key = relative.as_posix()
        alias = project["alias"]
        override = project.get("assetOverrides", {}).get(key)
        candidates = []
        if override:
            candidates.append(root / override)
        if relative.parts[0] == alias:
            candidates.append(root / project["entry"] / Path(*relative.parts[1:]))
        candidates.append(root / Path(*relative.parts))
        for path in candidates:
            resolved = path.resolve()
            if resolved.is_relative_to(root) and resolved.is_file():
                return resolved, None
        if project.get("archive"):
            archive = (root / project["archive"]).resolve()
            if archive.is_relative_to(root) and archive.is_file():
                member = project.get("archivePrefix", "") + key
                with self.lock:
                    revision = stamp(archive)
                    archive_key = (archive, revision)
                    bundle = self.archives.get(archive_key)
                    if bundle is None:
                        bundle = self.archives[archive_key] = zipfile.ZipFile(archive)
                    try:
                        entry = bundle.getinfo(member)
                    except KeyError:
                        raise FileNotFoundError(key) from None
                if entry.file_size <= 90 * 1024 * 1024:
                    return Path(key), bundle.read(entry)
        raise FileNotFoundError(key)


def _flac_streaminfo(header):
    if len(header) != 26 or header[:4] != b"fLaC" or header[4] & 0x7f or header[5:8] != b"\x00\x00\x22":
        return None
    return int.from_bytes(header[18:26], "big")


def seekable_flac(path, source=None):
    if source is None:
        with path.open("rb") as stream:
            header = stream.read(26)
    else:
        header = source[:26]
    info = _flac_streaminfo(header)
    return info is not None and bool(info & _FLAC_SAMPLE_MASK)


def decoded_audio(store, path, source):
    tool = find_ffmpeg()
    if not tool:
        raise ValueError("此音频需要 FFmpeg 转为浏览器可读格式。")
    fingerprint = None
    if source is None:
        fingerprint = stamp(path)
        identity = hash_id("seekable-flac-v2", str(path), fingerprint)
    else:
        identity = hash_id("seekable-flac-v2", hashlib.sha256(source).hexdigest())
    destination = store.directory / "cache" / "audio" / (identity + ".flac")
    lock = _AUDIO_CACHE_LOCKS[hash(destination) % len(_AUDIO_CACHE_LOCKS)]
    with lock:
        if destination.is_file():
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".decode-") as directory:
            work = Path(directory)
            original = path
            if source is not None:
                original = work / ("source" + path.suffix)
                original.write_bytes(source)
            converted = work / "audio.flac"
            command = [tool, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                       "-progress", "pipe:2", "-nostats", "-i", str(original), "-map", "0:a:0",
                       "-af", f"aresample={_AUDIO_RATE},asetpts=N/SR/TB", "-c:a", "flac", "-compression_level", "4",
                       "-f", "flac", "pipe:1"]
            with converted.open("w+b") as output:
                try:
                    result = subprocess.run(command, stdout=output, stderr=subprocess.PIPE, timeout=80,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except subprocess.TimeoutExpired:
                    raise ValueError("转换音频超时。") from None
                output.seek(0)
                info = _flac_streaminfo(output.read(26))
                times = re.findall(rb"^out_time_us=(\d+)\r?$", result.stderr, re.MULTILINE)
                # With timestamps rebuilt from sample indexes at 48 kHz, one microsecond of
                # progress rounding cannot change the recovered integer sample count.
                samples = (int(times[-1]) * _AUDIO_RATE + 500_000) // 1_000_000 if times else 0
                if result.returncode or info is None or not 1 <= samples <= _FLAC_SAMPLE_MASK:
                    raise ValueError("音频解码失败，无法生成可定位的预览音轨。")
                output.seek(18)
                output.write(((info & ~_FLAC_SAMPLE_MASK) | samples).to_bytes(8, "big"))
            if fingerprint is not None and stamp(path) != fingerprint:
                raise ValueError("音频文件在转换期间发生变化，请重新播放。")
            os.replace(converted, destination)
    return destination


@lru_cache(maxsize=32)
def frame_index(path, fingerprint):
    tool = find_ffmpeg()
    if not tool:
        raise ValueError("系统找不到 FFmpeg。播放可用，逐帧需要 FFmpeg。")
    # With stream copy, framecrc gives the packet presentation timestamps without decoding the full clip.
    # Sorting the PTS puts MP4/H.264 B-frames back in display order.
    args = [tool, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
            "-map", "0:v:0", "-c", "copy", "-f", "framecrc", "-"]
    try:
        result = subprocess.run(args, capture_output=True, check=False, timeout=120,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ValueError("建立视频帧索引超时。") from None
    if result.returncode:
        raise ValueError("FFmpeg 读取视频失败，请检查文件是否写完或能正常播放。")
    numerator, denominator = 1, 1000
    starts = {}
    for line in result.stdout.decode("ascii", errors="replace").splitlines():
        if match := re.fullmatch(r"#tb 0:\s*(\d+)/(\d+)", line):
            numerator, denominator = map(int, match.groups())
        elif line.startswith("0,"):
            fields = line.split(",")
            try:
                point, duration = int(fields[2]), int(fields[3])
            except (ValueError, IndexError):
                continue
            if point >= 0:
                starts[point] = max(starts.get(point, 0), duration)
    if not starts:
        raise ValueError("视频没有可用的显示时间戳。")
    ordered = sorted(starts)
    scale = numerator / denominator
    steps = sorted(b - a for a, b in zip(ordered, ordered[1:]))
    typical = steps[len(steps) // 2] if steps else max(1, starts[ordered[0]])
    variable = bool(steps and (steps[-1] - steps[0]) > max(1, typical * 0.005))
    return {"timebase": [numerator, denominator], "pts": ordered,
            "end": (ordered[-1] + max(1, starts[ordered[-1]] or typical)) * scale,
            "fps": round(1 / (typical * scale), 3), "variable": variable}


@lru_cache(maxsize=8)
def still_frame(path, fingerprint, index):
    frames = frame_index(path, fingerprint)
    if not 0 <= index < len(frames["pts"]):
        raise FileNotFoundError
    numerator, denominator = frames["timebase"]
    time = frames["pts"][index] * numerator / denominator
    seek = max(0, time - min(0.00001, numerator / denominator / 4))
    tool = find_ffmpeg()
    if not tool:
        raise ValueError("系统找不到 FFmpeg，无法解码当前帧。")
    command = [tool, "-nostdin", "-hide_banner", "-loglevel", "error",
               "-ss", f"{seek:.8f}", "-i", path, "-map", "0:v:0", "-an", "-frames:v", "1",
               "-c:v", "png", "-f", "image2pipe", "pipe:1"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=40,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ValueError("当前帧解码超时。") from None
    if result.returncode or not result.stdout.startswith(b"\x89PNG"):
        raise ValueError("无法解码当前帧。")
    return result.stdout
