import hashlib
import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from beat_analysis import analyze_audio as analyze_audio
from composition import (MANAGED_SOURCE, MAX_TIMELINE, SUPPORTED, duration, layer_path,
                         media_directory, number, save_manifest, validate_beats, validate_manifest)
from library import hash_id, stamp


class TimelineConflict(ValueError):
    pass


def manifest_file(project):
    if not project.get("manifest"):
        raise ValueError("请在素材时间线工程中使用此功能。")
    return Path(project["manifest"])


def timeline_state(project):
    payload = manifest_file(project).read_bytes()
    root = Path(project["root"]).resolve()
    manifest = validate_manifest(root, json.loads(payload.decode("utf-8-sig")),
                                 managed=media_directory(project))
    return {"manifest": manifest, "revision": hashlib.sha256(payload).hexdigest()}


def _time(value):
    return round(value, 9)


def _period(layer):
    return layer.get("loopLength", (layer["end"] - layer["start"]) / layer.get("loops", 1))


def _split(layer, at):
    left = {**layer, "end": at}
    right = {**layer, "id": layer["kind"] + "-" + uuid.uuid4().hex[:16], "start": at}
    if layer["kind"] in ("audio", "video"):
        elapsed = at - layer["start"]
        if layer["kind"] == "audio" and (layer.get("loops", 1) > 1 or layer.get("loopPhase", 0)):
            period = _period(layer)
            phase = _time((elapsed + layer.get("loopPhase", 0)) % period)
            right["loopPhase"] = 0 if phase >= period - 1e-8 else phase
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


def _copy_input(project, root, supplied):
    if supplied.is_relative_to(root):
        return supplied.relative_to(root).as_posix()
    destination = media_directory(project)
    version = stamp(supplied)
    name = hash_id(os.path.normcase(str(supplied)), version) + supplied.suffix.lower()
    final = destination / name
    if not final.is_file():
        destination.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(prefix=".media-", dir=destination)
        os.close(handle)
        temp = Path(temp_name)
        try:
            shutil.copyfile(supplied, temp)
            if stamp(supplied) != version:
                raise TimelineConflict("素材在复制期间被更新，请重新添加。")
            os.replace(temp, final)
        finally:
            temp.unlink(missing_ok=True)
    return MANAGED_SOURCE + name


def _add(manifest, project, body):
    kind = body.get("kind")
    if kind not in ("audio", "video"):
        raise ValueError("请选择音频或视频素材。")
    root = Path(project["root"]).resolve()
    supplied = body.get("path")
    if not isinstance(supplied, str) or not supplied.strip():
        raise ValueError("请选择素材文件。")
    supplied = (root / Path(supplied.strip()).expanduser()).resolve(strict=True)
    if not supplied.is_file() or supplied.suffix.lower() not in SUPPORTED[kind]:
        raise ValueError("文件格式与音频或视频类型不符。")
    at = _time(number(body.get("at", 0), "添加位置", 0, MAX_TIMELINE))
    mode = body.get("mode", "overlay")
    if mode not in ("insert", "overlay") or (kind == "audio" and mode == "insert"):
        raise ValueError("请选择有效的插入方式。")
    if mode == "insert" and at > manifest["duration"]:
        raise ValueError("顺延插入需要定位在现有时间线内。")
    length = duration(supplied, kind)
    if length < 0.001 or at + length > MAX_TIMELINE:
        raise ValueError("素材时长无效或时间线超过 24 小时。")
    if mode == "insert" and manifest["duration"] + length > MAX_TIMELINE:
        raise ValueError("顺延插入后时间线超过 24 小时。")
    if len(manifest["layers"]) >= 1500 or (mode == "insert" and
            len(manifest["layers"]) + sum(layer["start"] < at < layer["end"] for layer in manifest["layers"]) >= 1500):
        raise ValueError("时间线包含的图层过多。")
    source = _copy_input(project, root, supplied)
    clip = {"id": kind + "-" + uuid.uuid4().hex[:16], "kind": kind, "src": source,
            "name": supplied.name[:240], "start": at, "end": _time(at + length)}
    if mode == "insert":
        duplicates = _ripple(manifest, at, length, clip)
        return clip["id"], duplicates, (at, length)
    manifest["layers"].append(clip)
    manifest["duration"] = max(manifest["duration"], clip["end"])
    return clip["id"], {}, None


def _update(clip, project, fields):
    allowed = {"start", "end", "in", "rate", "volume", "fadeIn", "fadeOut"}
    if clip["kind"] == "audio":
        allowed.update(("loops", "loopLength"))
    if not isinstance(fields, dict) or fields.keys() - allowed:
        raise ValueError("片段设置包含无效字段。")
    updated = {**clip, **fields}
    start = number(updated["start"], "片段起点", 0, MAX_TIMELINE)
    end = number(updated["end"], "片段终点", 0, MAX_TIMELINE)
    old_length = clip["end"] - clip["start"]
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
        if loops == 1:
            updated.pop("loops", None)
            updated.pop("loopLength", None)
            updated.pop("loopPhase", None)
        else:
            updated.update(loops=int(loops), loopLength=period,
                           loopPhase=0 if settings_changed else updated.get("loopPhase", 0))
    length = end - start
    if length < 0.001 or end > MAX_TIMELINE:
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
    if clip["kind"] == "audio":
        period = updated.get("loopLength", length)
        consumed = (period if updated.get("loops", 1) > 1 else length) * rate
        if seek + consumed > duration(layer_path(project, clip)) + 0.025:
            raise ValueError("素材入点与单次片段长度超出音频时长。")
        if updated.get("loops", 1) > 1 and length + updated.get("loopPhase", 0) > period * updated["loops"] + 1e-6:
            raise ValueError("片段长度超出设定的循环次数。")
    elif seek + length * rate > duration(layer_path(project, clip)) + 0.025:
        raise ValueError("素材入点与片段长度超出视频时长。")
    return updated


def _resize_after_edit(manifest, old_layer_end):
    layer_end = max(layer["end"] for layer in manifest["layers"])
    if manifest["duration"] <= old_layer_end + 1e-7:
        manifest["duration"] = layer_end
    else:
        manifest["duration"] = max(manifest["duration"], layer_end)


def _rewrite_edits(patches, clones, remove, ripple):
    result = dict(patches)
    if remove:
        result.pop("item:" + remove, None)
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


def edit_timeline(library, project, body):
    if not isinstance(body, dict):
        raise ValueError("时间线请求格式无效。")
    file = manifest_file(project)
    with library.lock:
        current = timeline_state(project)
        expected = body.get("revision")
        if expected is not None and expected != current["revision"]:
            raise TimelineConflict("时间线已被更新，请刷新工程后重试。")
        manifest = current["manifest"]
        op = body.get("op")
        selected = body.get("id")
        clones = {}
        ripple = remove = None
        before = None
        if op == "add":
            selected, clones, ripple = _add(manifest, project, body)
        elif op == "beats":
            fields = body.get("beats", body)
            manifest["beats"] = validate_beats(fields)
            selected = None
        elif op in ("update", "split", "remove"):
            layers = manifest["layers"]
            index = next((i for i, layer in enumerate(layers) if layer["id"] == selected), None)
            if index is None:
                raise ValueError("找不到该时间线片段。")
            clip = layers[index]
            before = clip
            old_layer_end = max(layer["end"] for layer in layers)
            if op == "remove":
                if len(layers) <= 1:
                    raise ValueError("请至少保留一段素材或一个图层。")
                layers.pop(index)
                remove, selected = selected, None
                _resize_after_edit(manifest, old_layer_end)
            elif clip["kind"] not in ("audio", "video"):
                raise ValueError("请选择音频或视频片段。")
            elif op == "update":
                layers[index] = _update(clip, project, body.get("fields"))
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
        details = {"mode": "timeline-edit", "op": op, "layerId": selected or remove, "path": str(file)}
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
        edits = library.store.commit_timeline_edit(
            project["id"], details, lambda patches: _rewrite_edits(patches, clones, remove, ripple),
            lambda: save_manifest(library.store, file, normalized),
        )
        return {**timeline_state(project), "selected": selected, "edits": edits}
