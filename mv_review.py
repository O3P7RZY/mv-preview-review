import argparse
import base64
import hashlib
import json
import os
import subprocess
import tempfile
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from composition import (AUDIO, IMAGES, SAFE_ID, create_project, import_video_project, inspect_folder, layer_path,
                         manifest_revision, media_directory, number, read_manifest, save_manifest,
                         suggested_folder_name, validate_manifest)
from library import (SOUNDS, VIDEO, Library, build_clip, clean_path_input, decoded_audio, find_ffmpeg,
                     frame_index, mime, seekable_flac, still_frame)
from project_progress import PROGRESS_FILENAME, ProgressConflict, add_progress_parser, progress_panel, run_progress
from renderer import renderer_response
from review_store import Store, json_text
from subtitles import SUBTITLE_FILES, export_srt
from timeline_edit import TimelineConflict, analyze_audio, edit_timeline, timeline_session_state, timeline_state
from timeline_export import ExportJobs


ROOT = Path(__file__).resolve().parent
STATIC = {"index.html", "editor.css", "editor.js", "composition.html", "composition-player.js",
          "canvas-layers.js", "renderer-bridge.js", "timeline-editor.js", "timeline-editor.css",
          "collaboration-panel.js", "collaboration-panel.css", "studio.css"}
ASSET_ID = re.compile(r"[a-f0-9]{64}\.(?:png|jpe?g|webp)\Z")
CLIP_ID = re.compile(r"c-[a-f0-9]{20}\Z")
MAX_IMAGE = 32 * 1024 * 1024
MAX_UPLOAD = 20 * 1024 ** 3
UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def asset_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    raise ValueError("请选择 PNG、JPG 或 WebP 图片。")


def require_id(value, expression=SAFE_ID):
    if not isinstance(value, str) or not expression.fullmatch(value):
        raise ValueError("标识符格式无效。")
    return value


def validated_fields(store, project, values):
    if values is None:
        return None
    if not isinstance(values, dict):
        raise ValueError("改动需要是对象。")
    clean = {}
    for key, value in values.items():
        if key in ("dx", "dy", "x", "y"):
            clean[key] = number(value, key, -32768, 32768)
        elif key in ("scale", "size", "width", "height"):
            clean[key] = number(value, key, 0.05, 8192 if key != "scale" else 12)
        elif key in ("start", "end"):
            clean[key] = number(value, key, -86400, 86400)
        elif key == "hidden":
            if not isinstance(value, bool):
                raise ValueError("隐藏状态无效。")
            clean[key] = value
        elif key == "text":
            if not isinstance(value, str) or len(value) > 4000:
                raise ValueError("文字最多可填 4000 字。")
            clean[key] = value
        elif key == "replacement":
            if value is None:
                clean[key] = None
                continue
            if not isinstance(value, dict):
                raise ValueError("图片信息无效。")
            name = str(value.get("name", ""))[:240]
            identifier = require_id(value.get("id"), ASSET_ID)
            path = store.directory / "assets" / project / identifier
            if not path.is_file():
                raise ValueError("未找到替换图片，请重新选择。")
            clean[key] = {"id": identifier, "name": name, "path": str(path)}
        else:
            raise ValueError("未知改动字段。")
    return clean


_PICKER_LOCK = threading.Lock()


def local_picker(kind=None):
    with _PICKER_LOCK:
        try:
            import tkinter as tk
            from tkinter import filedialog
        except ImportError as exc:
            raise ValueError("当前 Python 环境无法打开系统文件选择窗口，请直接粘贴完整路径。") from exc
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            try:
                if kind:
                    label, extensions = {"audio": ("音频", SOUNDS), "subtitle": ("字幕", SUBTITLE_FILES)}.get(kind, ("视频", VIDEO))
                    selected = filedialog.askopenfilename(
                        parent=root,
                        title=f"选择本地{label}",
                        filetypes=[(f"{label}文件", tuple("*" + ext for ext in sorted(extensions))),
                                   ("所有文件", "*.*")],
                    )
                else:
                    selected = filedialog.askdirectory(parent=root, mustexist=True, title="选择工程、素材或版本文件夹")
            finally:
                root.destroy()
        except Exception as exc:
            raise ValueError("无法打开系统文件选择窗口，请直接粘贴完整路径。") from exc
        return str(Path(selected)) if selected else ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def __init__(self, *args, library, exports, **kwargs):
        self.library = library
        self.store = library.store
        self.exports = exports
        super().__init__(*args, **kwargs)

    def log_message(self, format, *args):
        return

    def response(self, code, content_type, size, headers=()):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers:
            self.send_header(name, str(value))
        self.end_headers()

    def content(self, data, content_type, code=200):
        self.response(code, content_type, len(data))
        if self.command != "HEAD":
            self.wfile.write(data)

    def json(self, data, code=200):
        self.content(json_text(data).encode("utf-8"), "application/json; charset=utf-8", code)

    def file(self, path):
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            first, last = 0, size - 1
            headers = [("Accept-Ranges", "bytes")]
            request_range = self.headers.get("Range")
            if request_range:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", request_range)
                if match and (match[1] or match[2]):
                    if match[1]:
                        first = int(match[1])
                        last = min(last, int(match[2])) if match[2] else last
                    else:
                        first = max(0, size - int(match[2]))
                else:
                    first = size
                if not first <= last < size:
                    self.response(416, mime(path), 0, headers + [("Content-Range", f"bytes */{size}")])
                    return
                headers.append(("Content-Range", f"bytes {first}-{last}/{size}"))
            remaining = max(0, last - first + 1)
            self.response(206 if request_range else 200, mime(path), remaining, headers)
            if self.command == "HEAD":
                return
            stream.seek(first)
            while remaining:
                chunk = stream.read(min(remaining, 256 * 1024))
                if not chunk:
                    self.close_connection = True
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def body(self, maximum):
        count = int(self.headers.get("Content-Length", "0"))
        if not 0 < count <= maximum:
            self.close_connection = True
            raise ValueError("提交的内容为空或超过大小上限。")
        return self.rfile.read(count)

    def receive_upload(self, folder, query, extensions, keep_name=False):
        """Stream a dropped file to disk (hash-named, so repeated drops reuse one copy)."""
        name = Path(query.get("name", [""])[0]).name
        suffix = Path(name).suffix.lower()
        if suffix not in extensions:
            self.close_connection = True
            raise ValueError("不支持这种文件：" + (name or "未命名"))
        count = int(self.headers.get("Content-Length", "0"))
        if not 0 < count <= MAX_UPLOAD:
            self.close_connection = True
            raise ValueError("文件为空或超过 20 GB。")
        folder.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=".upload-")
        try:
            with os.fdopen(handle, "wb") as output:
                remaining = count
                while remaining:
                    chunk = self.rfile.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        self.close_connection = True
                        raise ValueError("文件上传中断，请重新拖入。")
                    output.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            key = digest.hexdigest()[:20]
            if keep_name:
                stem = UNSAFE_NAME.sub("_", Path(name).stem).strip(" .")[:120] or "video"
                final = folder / key / (stem + suffix)
                final.parent.mkdir(exist_ok=True)
            else:
                final = folder / (key + suffix)
            if final.is_file() and final.stat().st_size == count:
                return final
            os.replace(temporary, final)
            return final
        finally:
            Path(temporary).unlink(missing_ok=True)

    def object(self):
        data = json.loads(self.body(3 * 1024 * 1024))
        if not isinstance(data, dict):
            raise ValueError("提交的内容需要是对象。")
        return data

    def project(self, identifier):
        project = self.library.project(identifier)
        if project is None:
            raise FileNotFoundError
        return project

    def dispatch(self):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected:
            self.close_connection = True
            self.json({"error": "请用预览台提供的本机地址打开。"}, 403)
            return
        parsed = urlsplit(self.path)
        segments = unquote(parsed.path).strip("/").split("/")
        query = parse_qs(parsed.query)
        try:
            if self.command == "POST":
                if self.headers.get("Origin") != "http://" + expected:
                    self.close_connection = True
                    self.json({"error": "来源不匹配。"}, 403)
                    return
                self.post(segments, query)
            else:
                self.get(segments, query)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except FileNotFoundError as exc:
            self.json({"error": "路径不存在或文件已移走。" if len(exc.args) < 2 else f"找不到文件：{exc.filename}"}, 404)
        except (TimelineConflict, ProgressConflict) as exc:
            self.json({"error": str(exc)}, 409)
        except (ValueError, TypeError, OverflowError, sqlite3.IntegrityError, OSError) as exc:
            self.json({"error": str(exc)}, 400)

    do_GET = dispatch
    do_HEAD = dispatch
    do_POST = dispatch

    def get(self, parts, query):
        if parts == ["health"]:
            return self.json({"app": "mv-review", "location": str(ROOT),
                              "entry": str(ROOT / "mv_review.py"),
                              "skill": str(ROOT / "mv-preview-review" / "SKILL.md"),
                              "dataDirectory": str(self.store.directory)})
        if parts == ["__ping"]:
            return self.json({"app": "mv-review"})
        if len(parts) == 1 and (parts[0] in STATIC or not parts[0]):
            return self.file(ROOT / (parts[0] or "index.html"))
        if parts == ["api", "projects"]:
            projects = [{"id": project["id"], "name": project["name"], "fps": project["fps"],
                         "renderer": project.get("alias") if project.get("entry") else None,
                         "composition": bool(project.get("manifest")),
                         "root": project.get("root"), "manifest": project.get("manifest")}
                        for project in self.library.projects()]
            return self.json(projects)
        if parts == ["api", "inspect-folder"]:
            return self.json(inspect_folder(query.get("folder", [""])[0]))
        if len(parts) >= 3 and parts[0] == "api":
            project = self.project(parts[1])
            kind = parts[2]
            if kind == "library":
                return self.json({**self.library.scan(project), "watch": self.library.watches(project)})
            if kind == "state":
                return self.json(self.store.read(project["id"]))
            if kind == "progress" and len(parts) == 3:
                return self.json(progress_panel(project))
            if kind == "audio":
                tracks = self.library.audio_options(project)
                auto = self.library.soundtrack(project, automatic=True) if project.get("manifest") else None
                return self.json({"choice": self.store.audio_choice(project["id"]),
                                  "paths": tracks, "automatic": str(auto[0]) if auto else None})
            if kind == "composition" and project.get("manifest"):
                return self.json(read_manifest(project))
            if kind == "timeline" and project.get("manifest"):
                if len(parts) == 3:
                    session = query.get("clientId", [None])[0]
                    return self.json(self.timeline(project, timeline_session_state(self.library, project, session)))
                if len(parts) == 5 and parts[3] == "waveform":
                    return self.json(analyze_audio(project, require_id(parts[4])))
            if kind == "subtitles.srt" and project.get("manifest"):
                patches = self.store.read(project["id"])["edits"].get("timeline", {})
                data = ("\ufeff" + export_srt(read_manifest(project), patches)).encode("utf-8")
                name = UNSAFE_NAME.sub("_", project["name"]).strip(" .") or "subtitles"
                disposition = "attachment; filename=\"subtitles.srt\"; filename*=UTF-8''" + quote(name + ".srt")
                self.response(200, "application/x-subrip; charset=utf-8", len(data), [("Content-Disposition", disposition)])
                if self.command != "HEAD":
                    self.wfile.write(data)
                return
            if kind == "export" and len(parts) == 4:
                return self.json(self.exports.status(project["id"], parts[3]))
            if kind == "index" and len(parts) == 4:
                clip = self.library.clip(project, parts[3])
                if clip is None:
                    raise FileNotFoundError
                return self.json(frame_index(clip["path"], clip["stamp"]))
            if kind == "frame" and len(parts) == 5:
                clip = self.library.clip(project, parts[3])
                if clip is None:
                    raise FileNotFoundError
                return self.content(still_frame(clip["path"], clip["stamp"], int(parts[4])), "image/png")
        if len(parts) == 3 and parts[0] == "asset":
            project = self.project(parts[1])
            path = self.store.directory / "assets" / project["id"] / require_id(parts[2], ASSET_ID)
            return self.file(path)
        if len(parts) == 3 and parts[0] == "media":
            project = self.project(parts[1])
            clip = self.library.clip(project, parts[2])
            if clip is not None:
                return self.file(Path(clip["path"]))
        if len(parts) == 3 and parts[0] == "material":
            project = self.project(parts[1])
            layer = next((layer for layer in read_manifest(project)["layers"] if layer["id"] == parts[2]), None) if project.get("manifest") else None
            if layer and layer.get("src"):
                return self.file(layer_path(project, layer))
        if len(parts) == 2 and parts[0] == "sound":
            project = self.project(parts[1])
            declared = query.get("declared", [None])[0]
            sound = self.library.soundtrack(project, declared)
            if not sound:
                return self.content(b"", "application/octet-stream", 204)
            file, data = sound
            if file.suffix.lower() not in SOUNDS:
                raise FileNotFoundError
            return self.serve_sound(file, data)
        if len(parts) == 3 and parts[0] == "material-audio":
            project = self.project(parts[1])
            if project.get("manifest"):
                layer = next((item for item in read_manifest(project)["layers"] if item["id"] == parts[2]), None)
                if layer and layer["kind"] == "audio":
                    return self.serve_sound(layer_path(project, layer), None)
        if len(parts) >= 3 and parts[0] in ("source", "source-audio"):
            project = self.project(parts[1])
            if project.get("entry"):
                path, data = self.library.source(project, "/".join(parts[2:]))
                if parts[0] == "source-audio":
                    if path.suffix.lower() not in SOUNDS:
                        raise FileNotFoundError
                    return self.serve_sound(path, data)
                if len(parts) == 4 and parts[2] == project["alias"] and path.name in {
                        "MV渲染器.html", "app.js", "gfx.js", "neon_sub.js", "neon_p5.js"}:
                    raw = data.decode("utf-8-sig") if data is not None else path.read_text(encoding="utf-8-sig")
                    output = renderer_response(path.name, raw)
                    return self.content(output.encode("utf-8"), mime(path))
                if data is not None:
                    return self.content(data, mime(path))
                return self.file(path)
        raise FileNotFoundError

    def serve_sound(self, path, data):
        if (path.suffix.lower() == ".flac" and seekable_flac(path, data)) or not find_ffmpeg():
            return self.content(data, mime(path)) if data is not None else self.file(path)
        return self.file(decoded_audio(self.store, path, data))

    def timeline(self, project, response=None):
        state = timeline_state(project) if response is None else response
        edits = state.get("edits")
        return {**state, "sourceVersion": manifest_revision(project),
                "edits": edits if edits is not None else self.store.read(project["id"])["edits"].get("timeline", {})}

    def post(self, parts, query):
        if parts in (["api", "pick-directory"], ["api", "pick-audio"], ["api", "pick-video"], ["api", "pick-subtitle"]):
            self.object()
            kind = {"pick-audio": "audio", "pick-video": "video", "pick-subtitle": "subtitle"}.get(parts[-1])
            return self.json({"path": local_picker(kind)})
        if parts == ["api", "inspect-folder"]:
            body = self.object()
            return self.json(inspect_folder(body.get("folder", "")))
        if parts == ["api", "projects", "import-video"]:
            body = self.object()
            data = import_video_project(
                self.library,
                body.get("path", ""),
                name=body.get("name", ""),
                mode=body.get("mode", "timeline"),
            )
            return self.json(data)
        if parts == ["api", "create"]:
            body = self.object()
            with self.library.lock:
                data = create_project(
                    self.library, body.get("name", ""), body.get("folder", ""), body.get("files", []),
                    body.get("fps", 30), body.get("width", 1920), body.get("height", 1080),
                    use_detected_timeline=bool(body.get("useTimeline", True)),
                )
            return self.json(data)
        if parts == ["api", "upload-video"]:
            # Dropped video without an open timeline: keep it under data/uploads/<hash>/<original name>.
            return self.json({"path": str(self.receive_upload(self.store.directory / "uploads", query, VIDEO, keep_name=True))})
        if len(parts) == 5 and parts[0] == "api" and parts[2] == "export" and parts[4] in ("cancel", "reveal"):
            project = self.project(parts[1])
            self.object()
            if parts[4] == "cancel":
                return self.json(self.exports.cancel(project["id"], parts[3]))
            reveal(self.exports.result(project["id"], parts[3]))
            return self.json({"ok": True})
        if len(parts) != 3 or parts[0] != "api":
            raise FileNotFoundError
        project = self.project(parts[1])
        identifier = project["id"]
        kind = parts[2]
        if kind == "upload-media":
            if not project.get("manifest"):
                raise ValueError("请先打开可编辑的剪辑时间线。")
            from composition import media_directory
            path = self.receive_upload(media_directory(project), query, VIDEO | AUDIO | IMAGES)
            return self.json({"path": str(path)})
        if kind == "upload":
            data = self.body(MAX_IMAGE)
            path = self.store.save_asset(identifier, data, asset_type(data))
            return self.json({"id": path.name, "path": str(path), "name": query.get("name", [path.name])[0][:240]})
        body = self.object()
        if kind == "progress":
            return self.json(progress_panel(project, body))
        if kind == "timeline" and project.get("manifest"):
            return self.json(self.timeline(project, edit_timeline(self.library, project, body)))
        if kind == "export" and project.get("manifest"):
            return self.json(self.exports.start(project, body), 202)
        if kind == "editable-copy":
            return self.json(editable_copy(self.library, project, body))
        if kind == "audio":
            mode = body.get("mode")
            if mode not in ("auto", "file", "mute"):
                raise ValueError("请选择音频模式。")
            path = None
            if mode == "file":
                supplied = clean_path_input(body.get("path"))
                if not supplied:
                    raise ValueError("请选择本地音频文件。")
                file = Path(supplied).expanduser().resolve(strict=True)
                if not file.is_file() or file.suffix.lower() not in SOUNDS:
                    raise ValueError("请选择 WAV、FLAC、MP3、M4A 等音频文件。")
                if file.suffix.lower() != ".flac" and find_ffmpeg():
                    decoded_audio(self.store, file, None)
                path = str(file)
            choice = {"mode": mode, "path": path}
            self.store.set_audio(identifier, choice)
            return self.json(choice)
        if kind == "watch":
            folder_input = clean_path_input(body.get("folder"))
            if not folder_input:
                raise ValueError("请选择文件夹。")
            folder = Path(folder_input).expanduser().resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("请选择文件夹。")
            self.store.add_watch(identifier, folder)
            return self.json({"path": str(folder)})
        if kind == "edit":
            scope, target = body.get("scope"), body.get("key")
            if scope != "timeline":
                require_id(scope, CLIP_ID)
            if not isinstance(target, str) or not 1 <= len(target) <= 1500:
                raise ValueError("图层标识无效。")
            fields = validated_fields(self.store, identifier, body.get("fields"))
            edited = self.store.edit(identifier, scope, target, fields, body["target"], body["focus"])
            return self.json({"edit": edited})
        if kind in ("focus", "handoff"):
            focus = body.get("focus")
            if not isinstance(focus, dict):
                raise ValueError("交接数据有误。")
            if kind == "handoff" and body.get("image"):
                data = base64.b64decode(body["image"], validate=True)
                if len(data) > 2 * 1024 * 1024 or asset_type(data) != ".jpg":
                    raise ValueError("交接截图格式有误。")
                path = self.store.save_asset(identifier, data, ".jpg", "frames")
                focus = {**focus, "screenshot": str(path)}
            self.store.focus(identifier, focus, handoff=(kind == "handoff"))
            state = self.store.read(identifier)
            if kind == "handoff":
                state.update(progress_location(project))
            return self.json(state)
        raise FileNotFoundError


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def progress_location(project):
    # Handoff and review status point to the shared progress file without embedding its contents.
    file = Path(project["root"]) / PROGRESS_FILENAME
    if file.is_file():
        return {"progressFile": str(file), "progressWorkspace": str(file.parent)}
    return {}


def reveal(path):
    """Show an export in the system file manager (only paths of finished exports reach here)."""
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select," + str(path)], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(Path(path).parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        raise ValueError("无法打开文件夹：" + str(error)) from error


def read_state(library, identifier, after):
    state = library.store.read(identifier, after)
    project = library.project(state["project"])
    if project:
        state["name"] = project["name"]
        state["assetRoot"] = project["root"]
        state["manifest"] = project.get("manifest")
        state["renderer"] = str(Path(project["root"]) / project["entry"] / "MV渲染器.html") if project.get("entry") else None
        state.update(progress_location(project))
    return state


def editable_copy(library, project, body):
    clip = library.clip(project, require_id(body.get("clip"), CLIP_ID))
    if clip is None:
        raise FileNotFoundError
    source = Path(clip["path"]).resolve(strict=True)
    length = number(body.get("duration"), "视频时长", 0.001, 86400)
    manifest = {"width": body.get("width"), "height": body.get("height"), "fps": body.get("fps") or project["fps"],
                "layers": [{"id": "base-video", "name": clip["name"][:240], "kind": "video", "src": source.name,
                            "start": 0, "end": length}]}
    store = library.store
    old = store.read(project["id"])["edits"].get(clip["id"], {})
    overlays = []
    for key, patch in old.items():
        if not key.startswith("overlay:"):
            continue
        target = patch.get("target")
        fields = {name: value for name, value in patch.items() if name != "target"}
        replacement = fields.get("replacement")
        file = None
        if replacement:
            identifier = require_id(replacement["id"], ASSET_ID)
            file = store.directory / "assets" / project["id"] / identifier
            if not file.is_file():
                raise ValueError("无法复制缺失的叠加图片。请重新添加图片或移除该叠加层。")
        overlays.append((key, target, fields, file))
    with library.lock:
        copy = create_project(library, body.get("name", ""), source.parent, [], None, None, None, raw=manifest)
    for key, target, fields, file in overlays:
        if file:
            new = store.save_asset(copy["id"], file.read_bytes(), file.suffix)
            fields["replacement"] = {**fields["replacement"], "id": new.name, "path": str(new)}
        store.edit(copy["id"], "timeline", key, fields, target, {"mode": "timeline", "time": 0})
    choice = store.audio_choice(project["id"])
    if choice["mode"] == "mute" or (choice["mode"] == "file" and clip.get("start") in (None, 0)):
        store.set_audio(copy["id"], choice)
    return copy


def serve(library, port, open_browser):
    handler = partial(Handler, library=library, exports=ExportJobs(library))
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        address = f"http://127.0.0.1:{server.server_port}/"
        print(f"MV 预览台  {address}", flush=True)
        if open_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    parser = argparse.ArgumentParser(description="MV 预览台与 Agent 交接")
    parser.add_argument("--data", type=Path, default=ROOT / "data", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    add_progress_parser(commands)
    run = commands.add_parser("serve")
    run.add_argument("--port", type=int, default=8878)
    run.add_argument("--open", action="store_true")
    commands.add_parser("projects")
    create = commands.add_parser("create")
    create.add_argument("--project")
    create.add_argument("--name")
    create.add_argument("--assets")
    create.add_argument("--video")
    create.add_argument("--mode", choices=("timeline", "standalone"), default="timeline")
    create.add_argument("--no-auto-timeline", action="store_true")
    create.add_argument("--file", action="append", default=[])
    create.add_argument("--timeline", type=Path)
    create.add_argument("--fps", type=float, default=30)
    create.add_argument("--width", type=int, default=1920)
    create.add_argument("--height", type=int, default=1080)
    timeline = commands.add_parser("timeline", help="读取或编辑剪辑时间线")
    timeline.add_argument("--project", required=True)
    timeline.add_argument("--edit-json", type=Path)
    export = commands.add_parser("export", help="渲染剪辑时间线并等待完成")
    export.add_argument("--project", required=True)
    export.add_argument("--format", choices=("mp4", "mov", "webm"), default="mp4")
    export.add_argument("--bitrate", type=int, default=8000)
    export.add_argument("--filename")
    export.add_argument("--start", type=float)
    export.add_argument("--end", type=float)
    export.add_argument("--resolution", choices=("source", "720", "1080", "1440", "2160"), default="source",
                        help="短边像素：720/1080/1440/2160（4K），默认与时间线相同")
    export.add_argument("--fps", default="source", help="输出帧率，默认与时间线相同")
    for name in ("status", "watch"):
        sub = commands.add_parser(name)
        sub.add_argument("--project", required=name == "watch")
        sub.add_argument("--after", type=int, required=name == "watch")
        if name == "watch":
            sub.add_argument("--wait", type=float, default=35)
    publish = commands.add_parser("publish")
    publish.add_argument("--project", required=True)
    files = publish.add_mutually_exclusive_group(required=True)
    files.add_argument("--file")
    files.add_argument("--timeline", type=Path)
    publish.add_argument("--label")
    publish.add_argument("--start", type=float)
    publish.add_argument("--note", default="")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.command == "progress":
            print_json(run_progress(args))
            return 0
        library = Library(ROOT / "projects.json", Store(args.data))
        if args.command == "serve":
            if args.open and args.port:
                url = f"http://127.0.0.1:{args.port}/"
                try:
                    with urllib.request.urlopen(url + "health", timeout=1) as response:
                        meta = json.load(response)
                    if meta.get("app") == "mv-review" and meta.get("location") == str(ROOT):
                        webbrowser.open(url)
                        return 0
                except (OSError, ValueError):
                    pass
            serve(library, args.port, args.open)
        elif args.command == "projects":
            print_json(library.projects())
        elif args.command == "create":
            if args.video:
                if args.assets or args.file or args.timeline:
                    raise ValueError("使用 --video 直接导入单个视频时，无需同时指定 --assets、--file 或 --timeline。")
                print_json(import_video_project(
                    library, args.video, name=args.name or "", mode=args.mode, identifier=args.project
                ))
            else:
                if not args.assets:
                    raise ValueError("请提供 --assets 工程/素材文件夹，或使用 --video 直接导入本地视频。")
                raw = json.loads(args.timeline.read_text(encoding="utf-8-sig")) if args.timeline else None
                folder_input = clean_path_input(args.assets)
                default_name = suggested_folder_name(Path(folder_input).expanduser().resolve()) if folder_input else ""
                print_json(create_project(
                    library, args.name or default_name, args.assets, args.file, args.fps, args.width, args.height,
                    raw=raw, identifier=args.project, use_detected_timeline=not args.no_auto_timeline,
                ))
        else:
            project = library.project(args.project)
            if args.project and project is None:
                raise ValueError("找不到工程，请运行 projects 查看工程 ID。")
            if args.command == "status":
                print_json(read_state(library, args.project, args.after))
            elif args.command == "timeline":
                if not project.get("manifest"):
                    raise ValueError("请先将视频建立为剪辑工程。")
                if args.edit_json:
                    operation = json.loads(args.edit_json.read_text(encoding="utf-8-sig"))
                    print_json(edit_timeline(library, project, operation))
                else:
                    print_json(timeline_state(project))
            elif args.command == "export":
                if not project.get("manifest"):
                    raise ValueError("请先将视频建立为剪辑工程。")
                exports = ExportJobs(library)
                options = {key: getattr(args, key) for key in ("format", "bitrate", "filename", "start", "end", "resolution")
                           if getattr(args, key) is not None}
                if args.fps != "source":
                    options["fps"] = number(float(args.fps), "帧率", 1, 120)
                job = exports.start(project, options)
                while job["status"] in ("queued", "running"):
                    time.sleep(0.4)
                    job = exports.status(project["id"], job["id"])
                print_json(job)
                return int(job["status"] != "completed")
            elif args.command == "watch":
                end = time.monotonic() + number(args.wait, "等待秒数", 0, 55)
                while True:
                    state = read_state(library, args.project, args.after)
                    if state["events"] or time.monotonic() >= end:
                        print_json(state)
                        break
                    time.sleep(min(0.4, max(0, end - time.monotonic())))
            else:
                if args.file:
                    start = number(args.start, "项目时间", -86400, 86400) if args.start is not None else None
                    clip = build_clip(args.file, args.label, start, args.note, published=True)
                    if find_ffmpeg():
                        frame_index(clip["path"], clip["stamp"])
                    library.store.publish(args.project, clip)
                    print_json(clip)
                else:
                    if not project.get("manifest"):
                        raise ValueError("此版使用原生渲染器。可以发布已渲染的视频片段。")
                    raw = json.loads(args.timeline.read_text(encoding="utf-8-sig"))
                    data = validate_manifest(Path(project["root"]), raw, managed=media_directory(project))
                    target = Path(project["manifest"])
                    save_manifest(library.store, target, data)
                    published = {"mode": "timeline", "path": str(target), "label": args.label, "note": args.note}
                    library.store.record_version(args.project, published)
                    print_json(published)
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print_json({"error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
