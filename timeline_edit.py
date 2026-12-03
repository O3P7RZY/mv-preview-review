import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from beat_analysis import analyze_audio as analyze_audio
from composition import (MANAGED_SOURCE, MAX_TIMELINE, SUPPORTED, duration, layer_path,
                         media_directory, number, validate_beats, validate_manifest)
from subtitles import SUBTITLE_PREFIX, read_subtitle_file, subtitle_layers
from library import clean_path_input, hash_id, stamp


class TimelineConflict(ValueError):
    pass


MIN_CLIP = 0.001
MAX_SESSIONS = 16
MAX_HISTORY = 40
MAX_HISTORY_BYTES = 8 * 1024 * 1024
CLIENT_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}")


@dataclass
class _EditRecord:
    before: bytes
    after: bytes
    patches_before: dict
    patches_after: dict
    selected_before: str | None
    selected_after: str | None
    size: int


@dataclass
class _EditSession:
    revision: str
    undo: list = field(default_factory=list)
    redo: list = field(default_factory=list)
    clipboard: tuple | None = None

    def remember(self, record):
        self.redo.clear()
        self.undo.append(record)
        total = sum(edit.size for edit in self.undo)
        while self.undo and (len(self.undo) > MAX_HISTORY or total > MAX_HISTORY_BYTES):
            total -= self.undo.pop(0).size


def manifest_file(project):
    if not project.get("manifest"):
        raise ValueError("请在素材时间线工程中使用此功能。")
    return Path(project["manifest"])


def _validate_payload(project, payload):
    root = Path(project["root"]).resolve()
    return validate_manifest(root, json.loads(payload.decode("utf-8-sig")), managed=media_directory(project))


def _revision(payload):
    return hashlib.sha256(payload).hexdigest()


def timeline_state(project):
    payload = manifest_file(project).read_bytes()
    return {"manifest": _validate_payload(project, payload), "revision": _revision(payload)}


def _session(library, project, client_id, revision, *, create=False):
    if client_id is None:
        return None
    if not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id):
        raise ValueError("时间线会话 ID 无效。")
    # Library owns both this process-local state and the lock protecting it.
    sessions = getattr(library, "timeline_sessions", None)
    if sessions is None:
        if not create:
            return None
        sessions = library.timeline_sessions = OrderedDict()
    key = (project["id"], str(manifest_file(project)), client_id)
    session = sessions.get(key)
    if session is None:
        if not create:
            return None
        session = sessions[key] = _EditSession(revision)
        if len(sessions) > MAX_SESSIONS:
            sessions.popitem(last=False)
    else:
        sessions.move_to_end(key)
        if session.revision != revision:
            session.revision = revision
            session.undo.clear()
            session.redo.clear()
    return session


def _history_state(session):
    return {"canUndo": bool(session and session.undo), "canRedo": bool(session and session.redo)}


def timeline_session_state(library, project, client_id=None):
    with library.lock:
        status = timeline_state(project)
        session = _session(library, project, client_id, status["revision"])
        return {**status, **_history_state(session)}


def _time(value):
    return round(value, 9)


def _period(layer):
    return layer.get("loopLength", (layer["end"] - layer["start"]) / layer.get("loops", 1))


def _looping(layer):
    return layer["kind"] == "audio" and (layer.get("loops", 1) > 1 or layer.get("loopPhase", 0))


def _loop_offset(layer):
    return layer.get("loopOffset", layer.get("loopPhase", 0))


def _set_loop_offset(layer, offset):
    period = _period(layer)
    offset = _time(offset)
    phase = _time(offset % period)
    layer.update(loopOffset=offset, loopPhase=0 if phase >= period - 1e-8 else phase)


def _split(layer, at):
    left = {**layer, "end": at}
    prefix = "sub" if layer["id"].startswith(SUBTITLE_PREFIX) else layer["kind"]
    right = {**layer, "id": prefix + "-" + uuid.uuid4().hex[:16], "start": at}
    if layer["kind"] in ("audio", "video"):
        elapsed = at - layer["start"]
        if _looping(layer):
            _set_loop_offset(right, _loop_offset(layer) + elapsed)
        else:
            right["in"] = _time(layer["in"] + elapsed * layer["rate"])
            left.pop("loopLength", None)
            right.pop("loopLength", None)
        if layer.get("fadeIn") or layer.get("fadeOut"):
            length = layer.get("envelopeLength", layer["end"] - layer["start"])
            offset = layer.get("envelopeOffset", 0)
            left.update(envelopeOffset=offset, envelopeLength=length)
            right.update(envelopeOffset=_time(offset + elapsed), envelopeLength=length)
    return left, right


def _shift(layer, amount):
    return {**layer, "start": _time(layer["start"] + amount), "end": _time(layer["end"] + amount)}


def _ripple(manifest, at, amount, new_layer):
    layers = []
    clones = {}
    for layer in manifest["layers"]:
        if layer["start"] >= at:
            layers.append(_shift(layer, amount))
        elif layer["end"] > at:
            left, right = _split(layer, at)
            layers.extend((left, _shift(right, amount)))
            clones[layer["id"]] = right["id"]
        else:
            layers.append(layer)
    manifest["layers"] = [*layers, new_layer]
    manifest["duration"] = _time(manifest["duration"] + amount)
    beats = manifest.get("beats")
    if beats:
        beats["markers"] = [_time(point + amount) if point >= at else point for point in beats["markers"]]
        if beats["offset"] >= at:
            beats["offset"] = _time(beats["offset"] + amount)
    return clones


def _copy_input(project, root, supplied, version):
    if stamp(supplied) != version:
        raise TimelineConflict("素材在读取期间被更新，请重新添加。")
    if supplied.is_relative_to(root):
        return supplied.relative_to(root).as_posix()
    destination = media_directory(project)
    if supplied.parent == destination.resolve() and re.fullmatch(r"[0-9a-f]{20}\.[a-z0-9]{2,5}", supplied.name):
        return MANAGED_SOURCE + supplied.name   # already uploaded into this project's media folder
    name = hash_id(os.path.normcase(str(supplied)), version) + supplied.suffix.lower()
    final = destination / name
    source_size = supplied.stat().st_size
    if not final.is_file() or final.stat().st_size != source_size:
        destination.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(prefix=".media-", dir=destination)
        os.close(handle)
        temp = Path(temp_name)
        try:
            shutil.copyfile(supplied, temp)
            if temp.stat().st_size != source_size or stamp(supplied) != version:
                raise TimelineConflict("素材在复制期间被更新，请重新添加。")
            os.replace(temp, final)
        finally:
            temp.unlink(missing_ok=True)
    return MANAGED_SOURCE + name


def _add(manifest, project, body):
    kind = body.get("kind")
    if kind not in ("audio", "video", "image"):
        raise ValueError("请选择音频、视频或图片素材。")
    root = Path(project["root"]).resolve()
    supplied = clean_path_input(body.get("path"))
    if not supplied:
        raise ValueError("请选择素材文件。")
    supplied = (root / Path(supplied).expanduser()).resolve(strict=True)
    if not supplied.is_file() or supplied.suffix.lower() not in SUPPORTED[kind]:
        raise ValueError("文件格式与音频或视频类型不符。")
    at = _time(number(body.get("at", 0), "添加位置", 0, MAX_TIMELINE))
    mode = body.get("mode", "overlay")
    if mode not in ("insert", "overlay") or (kind != "video" and mode == "insert"):
        raise ValueError("请选择有效的插入方式。")
    if mode == "insert" and at > manifest["duration"]:
        raise ValueError("顺延插入需要定位在现有时间线内。")
    version = stamp(supplied)
    length = number(body.get("length", 3), "图片时长", MIN_CLIP, MAX_TIMELINE) if kind == "image" else duration(supplied, kind)
    if length < MIN_CLIP or at + length > MAX_TIMELINE:
        raise ValueError("素材时长无效或时间线超过 24 小时。")
    if mode == "insert" and manifest["duration"] + length > MAX_TIMELINE:
        raise ValueError("顺延插入后时间线超过 24 小时。")
    if len(manifest["layers"]) >= 1500 or (mode == "insert" and
            len(manifest["layers"]) + sum(layer["start"] < at < layer["end"] for layer in manifest["layers"]) >= 1500):
        raise ValueError("时间线包含的图层过多。")
    source = _copy_input(project, root, supplied, version)
    clip = {"id": kind + "-" + uuid.uuid4().hex[:16], "kind": kind, "src": source,
            "name": (clean_path_input(body.get("name")) or supplied.name)[:240], "start": at, "end": _time(at + length)}
    if kind != "image":
        clip["sourceDuration"] = length
    if mode == "insert":
        duplicates = _ripple(manifest, at, length, clip)
        return clip["id"], duplicates, (at, length)
    manifest["layers"].append(clip)
    manifest["duration"] = max(manifest["duration"], clip["end"])
    return clip["id"], {}, None


def _subtitles(manifest, project, body):
    """Import SRT/LRC cues as text layers ("sub-" ids), replace earlier imports, append, or clear them."""
    mode = body.get("mode", "replace")
    if mode not in ("replace", "append", "clear"):
        raise ValueError("请选择替换、追加或清除字幕。")
    previous = [layer["id"] for layer in manifest["layers"] if layer["id"].startswith(SUBTITLE_PREFIX)]
    removed = previous if mode in ("replace", "clear") else []
    kept = [layer for layer in manifest["layers"] if layer["id"] not in set(removed)]
    added = []
    if mode != "clear":
        content = body.get("content")
        if content is None:
            content, name = read_subtitle_file(project, body.get("path"))
        else:
            if not isinstance(content, str) or len(content) > 2_000_000:
                raise ValueError("字幕文件内容无效或超过 2 MB。")
            name = str(body.get("name") or "")
        offset = number(body.get("offset", 0), "字幕偏移", -MAX_TIMELINE, MAX_TIMELINE)
        added = subtitle_layers(content, name, manifest["width"], manifest["height"], offset,
                                skip_notes=body.get("skipNotes", True) is not False)
        if len(kept) + len(added) > 1500:
            raise ValueError("字幕条数加上现有图层超过 1500 个。")
    elif not removed:
        raise ValueError("时间线上没有导入过的字幕。")
    if not kept and not added:
        raise ValueError("请至少保留一段素材或一个图层。")
    old_layer_end = max(layer["end"] for layer in manifest["layers"])
    manifest["layers"] = kept + added
    _resize_after_edit(manifest, old_layer_end)
    return removed, {"mode": mode, "added": len(added), "removed": len(removed)}


def _yield_subtitles(layers, changed):
    """A moved or trimmed lyric line pushes its neighbours aside instead of stacking two lines on screen."""
    if not changed["id"].startswith(SUBTITLE_PREFIX):
        return
    keep = 0.04
    for index, other in enumerate(layers):
        if other["id"] == changed["id"] or not other["id"].startswith(SUBTITLE_PREFIX):
            continue
        if other["start"] < changed["start"] < other["end"] and changed["start"] - other["start"] >= keep:
            layers[index] = {**other, "end": changed["start"]}
        elif changed["start"] <= other["start"] < changed["end"] < other["end"] and other["end"] - changed["end"] >= keep:
            layers[index] = {**other, "start": changed["end"]}


def _update_still(clip, fields):
    # Text and image layers only move or change length on the timeline.
    if not isinstance(fields, dict) or fields.keys() - {"start", "end"}:
        raise ValueError("文字和图片片段只能调整起点和终点。")
    start = number(fields.get("start", clip["start"]), "片段起点", 0, MAX_TIMELINE)
    end = number(fields.get("end", clip["end"]), "片段终点", 0, MAX_TIMELINE)
    if end - start < MIN_CLIP - 1e-8:
        raise ValueError("片段终点必须在起点之后。")
    return {**clip, "start": _time(start), "end": _time(end)}


def _update(clip, project, fields):
    if clip["kind"] not in ("audio", "video"):
        return _update_still(clip, fields)
    allowed = {"start", "end", "in", "rate", "volume", "fadeIn", "fadeOut"}
    if clip["kind"] == "audio":
        allowed.update(("loops", "loopLength"))
    if not isinstance(fields, dict) or fields.keys() - allowed:
        raise ValueError("片段设置包含无效字段。")
    updated = {**clip, **fields}
    start = number(updated["start"], "片段起点", 0, MAX_TIMELINE)
    end = number(updated["end"], "片段终点", 0, MAX_TIMELINE)
    old_length = clip["end"] - clip["start"]
    settings_changed = False
    if clip["kind"] == "audio" and ("loops" in fields or "loopLength" in fields):
        old_loops = clip.get("loops", 1)
        old_period = _period(clip)
        loops = number(updated.get("loops", 1), "循环次数", 1, 100)
        if int(loops) != loops:
            raise ValueError("循环次数必须为整数。")
        period = number(updated.get("loopLength", old_period), "单次循环长度", 0.001, MAX_TIMELINE)
        settings_changed = loops != old_loops or abs(period - old_period) > 1e-7
        if settings_changed and ("end" not in fields or abs(end - clip["end"]) < 1e-7):
            end = _time(start + period * loops)
        if loops == 1 and (settings_changed or not _looping(clip)):
            updated.pop("loops", None)
            updated.pop("loopLength", None)
            updated.pop("loopPhase", None)
            updated.pop("loopOffset", None)
        else:
            updated.update(loops=int(loops), loopLength=period)
            if settings_changed:
                updated["loopPhase"] = 0
                updated.pop("loopOffset", None)
    length = end - start
    if length < MIN_CLIP - 1e-8 or end > MAX_TIMELINE:
        raise ValueError("片段终点必须在起点之后，并且不能超过 24 小时。")
    updated.update(start=_time(start), end=_time(end))
    fades_changed = any(key in fields and fields[key] != clip.get(key, 0) for key in ("fadeIn", "fadeOut"))
    if abs(length - old_length) > 1e-7 or fades_changed:
        updated.pop("envelopeOffset", None)
        updated.pop("envelopeLength", None)
        if not fades_changed:
            for key in ("fadeIn", "fadeOut"):
                if key in updated:
                    updated[key] = min(updated[key], length)
    seek = number(updated["in"], "素材入点", 0, MAX_TIMELINE)
    rate = number(updated["rate"], "素材速度", 0.25, 4)
    if abs(length - old_length) > 1e-7 or settings_changed or seek != clip["in"] or rate != clip["rate"]:
        looping = _looping(updated)
        period = _period(updated)
        consumed = (period if looping else length) * rate
        source_duration = duration(layer_path(project, clip), clip["kind"])
        if seek + consumed > source_duration + 0.025:
            raise ValueError("素材入点与片段长度超出源文件时长。")
        if looping and length + _loop_offset(updated) > period * updated["loops"] + 1e-6:
            raise ValueError("片段长度超出设定的循环次数。")
        updated["sourceDuration"] = source_duration
    return updated


def _trim(clip, project, body):
    edge = body.get("edge")
    if edge not in ("start", "end"):
        raise ValueError("请选择片段的起点或终点。")
    at = number(body.get("at"), "裁剪位置", 0, MAX_TIMELINE)
    start, end = clip["start"], clip["end"]
    if clip["kind"] not in ("audio", "video"):
        if edge == "start":
            start = _time(max(0, min(at, end - MIN_CLIP)))
        else:
            end = _time(min(MAX_TIMELINE, max(at, start + MIN_CLIP)))
        return {**clip, "start": start, "end": end}
    source_in, rate = clip["in"], clip["rate"]
    looping = _looping(clip)
    offset = _loop_offset(clip) if looping else source_in / rate
    updated = dict(clip)
    if edge == "start":
        start = _time(max(0, start - offset, min(at, end - MIN_CLIP)))
        elapsed = start - clip["start"]
        if looping:
            _set_loop_offset(updated, max(0, offset + elapsed))
        else:
            updated["in"] = _time(max(0, source_in + elapsed * rate))
    else:
        if looping:
            last = start + max(end - start, _period(clip) * clip["loops"] - offset)
        else:
            source_duration = duration(layer_path(project, clip), clip["kind"])
            updated["sourceDuration"] = source_duration
            last = start + (source_duration - source_in) / rate
            if at >= end:
                last = max(last, end)
        end = _time(min(MAX_TIMELINE, last, max(at, start + MIN_CLIP)))
    if end - start < MIN_CLIP - 1e-8:
        raise ValueError("素材剩余长度不足以裁剪此片段。")
    updated.update(start=start, end=end)
    if clip.get("fadeIn") or clip.get("fadeOut") or "envelopeLength" in clip:
        length = clip.get("envelopeLength", clip["end"] - clip["start"])
        offset = clip.get("envelopeOffset", 0) + start - clip["start"]
        if offset < 0:
            length -= offset
            offset = 0
        updated.update(envelopeOffset=_time(offset), envelopeLength=_time(max(length, offset + end - start)))
    return updated


def _resize_after_edit(manifest, old_layer_end):
    layer_end = max(layer["end"] for layer in manifest["layers"])
    if manifest["duration"] <= old_layer_end + 1e-7:
        manifest["duration"] = layer_end
    else:
        manifest["duration"] = max(manifest["duration"], layer_end)


def _rewrite_edits(patches, clones, remove, ripple):
    result = dict(patches)
    for removed in ([remove] if isinstance(remove, str) else remove or ()):
        result.pop("item:" + removed, None)
    for old, new in clones.items():
        previous = patches.get("item:" + old)
        if previous:
            key = "item:" + new
            result[key] = {**previous, "target": {**previous.get("target", {}), "key": key}}
    if ripple is None:
        return result
    at, amount = ripple
    for key, patch in patches.items():
        if not key.startswith("overlay:") or not all(isinstance(patch.get(field), (int, float))
                                                      for field in ("start", "end")):
            continue
        if patch["start"] >= at:
            result[key] = _shift(patch, amount)
        elif patch["end"] > at:
            result[key] = {**patch, "end": at}
            new = "overlay:" + str(uuid.uuid4())
            result[new] = _shift({**patch, "start": at, "target": {**patch.get("target", {}), "key": new}}, amount)
    return result


def _copy_clip(clip, patches):
    if clip["kind"] not in ("audio", "video"):
        raise ValueError("请选择要复制或剪切的音频或视频。")
    return uuid.uuid4().hex, clip.copy(), patches.get("item:" + clip["id"])


def _paste(manifest, session, body):
    if not session.clipboard or body.get("clipboard") != session.clipboard[0]:
        raise ValueError("此工程没有可粘贴的片段，请先复制或剪切。")
    _, layer, patch = session.clipboard
    if len(manifest["layers"]) >= 1500:
        raise ValueError("时间线包含的图层过多。")
    at = _time(number(body.get("at"), "粘贴位置", 0, MAX_TIMELINE))
    clip = _shift(layer, at - layer["start"])
    if clip["end"] > MAX_TIMELINE:
        raise ValueError("粘贴后时间线超过 24 小时。")
    clip["id"] = layer["kind"] + "-" + uuid.uuid4().hex[:16]
    manifest["layers"].append(clip)
    manifest["duration"] = max(manifest["duration"], clip["end"])
    if patch is not None:
        patch = {**patch, "target": {**patch.get("target", {}), "key": "item:" + clip["id"],
                                     "start": clip["start"], "end": clip["end"]}}
    return clip["id"], patch


def _commit(library, project, file, before, after, details, rewrite):
    store = library.store
    saved = False

    def save():
        nonlocal saved
        if file.read_bytes() != before:
            raise TimelineConflict("时间线已被更新，请刷新工程后重试。")
        if before != after:
            store.atomic_bytes(file, after)
            saved = True

    try:
        return store.commit_timeline_edit(project["id"], details, rewrite, save)
    except Exception:
        # If the database transaction fails after saving the manifest, roll back
        # our write only while the file still contains the bytes we wrote.
        if saved and file.read_bytes() == after:
            store.atomic_bytes(file, before)
        raise


class _HistoryPatchConflict(TimelineConflict):
    pass


def _restore(library, project, file, original, session, op):
    undo = op == "undo"
    origin, destination = (session.undo, session.redo) if undo else (session.redo, session.undo)
    if not origin:
        raise ValueError("没有可撤销的时间线操作。" if undo else "没有可重做的时间线操作。")
    record = origin[-1]
    expected, target = (record.before, record.after) if not undo else (record.after, record.before)
    patches_from, patches_to = (record.patches_after, record.patches_before) if undo else (record.patches_before, record.patches_after)
    selected = record.selected_before if undo else record.selected_after
    if expected != original:
        raise TimelineConflict("时间线已被更新，当前操作无法撤销或重做。")
    manifest = _validate_payload(project, target)

    def restore_patches(patches):
        updated = patches.copy()
        for key in patches_from:
            if patches.get(key) != patches_from[key]:
                raise _HistoryPatchConflict("相关图层已被再次编辑，撤销记录已刷新。")
            value = patches_to[key]
            if value is None:
                updated.pop(key, None)
            else:
                updated[key] = value
        return updated

    details = {"mode": "timeline-edit", "op": op, "layerId": selected, "path": str(file)}
    try:
        edits = _commit(library, project, file, original, target, details, restore_patches)
    except _HistoryPatchConflict:
        session.undo.clear()
        session.redo.clear()
        raise
    origin.pop()
    destination.append(record)
    session.revision = _revision(target)
    return {"manifest": manifest, "revision": session.revision, "selected": selected,
            "edits": edits, **_history_state(session)}


def edit_timeline(library, project, body):
    if not isinstance(body, dict):
        raise ValueError("时间线请求格式无效。")
    file = manifest_file(project)
    with library.lock:
        original = file.read_bytes()
        revision = _revision(original)
        expected = body.get("revision")
        if expected is not None and expected != revision:
            raise TimelineConflict("时间线已被更新，请刷新工程后重试。")
        session = _session(library, project, body.get("clientId"), revision, create=True)
        op = body.get("op")
        if op in ("copy", "cut", "paste", "undo", "redo") and session is None:
            raise ValueError("请在预览台的时间线中使用此操作。")
        if op in ("undo", "redo"):
            return _restore(library, project, file, original, session, op)
        manifest = _validate_payload(project, original)
        selected = body.get("id")
        selected_before = selected if any(layer["id"] == selected for layer in manifest["layers"]) else None
        clones = {}
        ripple = remove = None
        before = None
        paste_patch = None
        if op == "add":
            selected, clones, ripple = _add(manifest, project, body)
        elif op == "paste":
            selected, paste_patch = _paste(manifest, session, body)
        elif op == "beats":
            fields = body.get("beats", body)
            manifest["beats"] = validate_beats(fields)
            selected = None
        elif op == "subtitles":
            remove, summary = _subtitles(manifest, project, body)
            selected = None
        elif op in ("update", "trim", "split", "remove", "copy", "cut"):
            layers = manifest["layers"]
            index = next((i for i, layer in enumerate(layers) if layer["id"] == selected), None)
            if index is None:
                raise ValueError("找不到该时间线片段。")
            clip = layers[index]
            before = clip
            old_layer_end = max(layer["end"] for layer in layers)
            if op == "copy":
                patches = library.store.read(project["id"])["edits"].get("timeline", {})
                session.clipboard = _copy_clip(clip, patches)
                return {"manifest": manifest, "revision": revision, "selected": selected, "edits": patches,
                        "clipboard": session.clipboard[0], **_history_state(session)}
            if op in ("remove", "cut"):
                if op == "cut" and clip["kind"] not in ("audio", "video"):
                    raise ValueError("请选择要剪切的音频或视频。")
                if len(layers) <= 1:
                    raise ValueError("请至少保留一段素材或一个图层。")
                layers.pop(index)
                remove, selected = selected, None
                _resize_after_edit(manifest, old_layer_end)
            elif op == "copy" and clip["kind"] not in ("audio", "video"):
                raise ValueError("请选择音频或视频片段。")
            elif op == "update":
                layers[index] = _update(clip, project, body.get("fields"))
                _yield_subtitles(layers, layers[index])
                _resize_after_edit(manifest, old_layer_end)
            elif op == "trim":
                layers[index] = _trim(clip, project, body)
                _yield_subtitles(layers, layers[index])
                _resize_after_edit(manifest, old_layer_end)
            else:
                at = _time(number(body.get("at"), "拆分位置", clip["start"], clip["end"]))
                if at - clip["start"] < 0.001 or clip["end"] - at < 0.001:
                    raise ValueError("请在片段内部选择拆分位置。")
                left, right = _split(clip, at)
                layers[index:index + 1] = [left, right]
                clones[left["id"]] = right["id"]
                selected = right["id"]
        else:
            raise ValueError("未知的时间线操作。")
        normalized = validate_manifest(Path(project["root"]).resolve(), manifest,
                                       managed=media_directory(project))
        details = {"mode": "timeline-edit", "op": op, "layerId": selected or (remove if isinstance(remove, str) else None),
                   "path": str(file)}
        if op == "subtitles":
            details["subtitles"] = summary
        if before:
            details["before"] = before
        if clones:
            details["splitLayers"] = clones
        if ripple:
            details["ripple"] = {"at": ripple[0], "seconds": ripple[1]}
        if op == "beats":
            details["beats"] = normalized["beats"]
        if selected:
            details["clip"] = next(layer for layer in normalized["layers"] if layer["id"] == selected)
        saved = (json.dumps(normalized, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        patch_before, patch_after = {}, {}
        cut_clipboard = None

        def rewrite(patches):
            nonlocal cut_clipboard
            if op == "cut":
                cut_clipboard = _copy_clip(before, patches)
            updated = _rewrite_edits(patches, clones, remove, ripple)
            if paste_patch is not None:
                updated["item:" + selected] = paste_patch
            if session is not None:
                for key in patches.keys() | updated.keys():
                    if patches.get(key) != updated.get(key):
                        patch_before[key] = patches.get(key)
                        patch_after[key] = updated.get(key)
            return updated

        edits = _commit(library, project, file, original, saved, details, rewrite)
        new_revision = _revision(saved)
        result = {"manifest": normalized, "revision": new_revision, "selected": selected, "edits": edits}
        if session is not None:
            session.revision = new_revision
            if cut_clipboard is not None:
                session.clipboard = cut_clipboard
                result["clipboard"] = cut_clipboard[0]
            if original != saved or patch_before:
                cost = len(original) + len(saved)
                cost += len(json.dumps((patch_before, patch_after), ensure_ascii=False).encode("utf-8"))
                session.remember(_EditRecord(original, saved, patch_before, patch_after,
                                             selected_before, selected, cost))
        return {**result, **_history_state(session)}
