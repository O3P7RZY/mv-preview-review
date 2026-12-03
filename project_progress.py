import errno
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace


PROGRESS_FILENAME = "mv_project.json"
LOCK_FILENAME = ".mv_project.lock"
UPDATE_STATES = ("doing", "blocked", "review", "done")
TASK_STATES = ("todo", *UPDATE_STATES)
TASK_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
PANEL_FIELDS = {
    "init": ("name",),
    "add": ("id", "title", "segment", "dependsOn"),
    "claim": ("id", "agent"),
    "update": ("id", "agent", "status", "note", "segment", "outputs", "expectedRevision"),
    "release": ("id", "agent", "note", "expectedRevision"),
    "version": ("agent", "label", "path", "note", "expectedRevision"),
}


class ProgressConflict(ValueError):
    pass


def add_progress_parser(commands):
    progress = commands.add_parser("progress", help="查看或更新多 Agent 共享工程进度")
    progress.add_argument("--workspace", required=True, type=Path, help="共享视频工程目录")
    actions = progress.add_subparsers(dest="progress_action", required=True)

    init = actions.add_parser("init", help="初始化共享工程文件")
    init.add_argument("--name", required=True)
    actions.add_parser("show", help="读取当前共享进度")

    add = actions.add_parser("add", help="登记任务")
    add.add_argument("--id", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--segment", help="镜头或时间段，例如 S03 或 00:12–00:18")
    add.add_argument("--depends-on", action="append", default=[], help="前置任务 ID，可重复指定")

    for action, help_text in (("claim", "领取任务"), ("update", "更新已领取的任务"),
                              ("release", "释放未完成的任务")):
        task = actions.add_parser(action, help=help_text)
        task.add_argument("--id", required=True)
        task.add_argument("--agent", required=True, help="本次协作中的稳定参与者名称")
        if action == "update":
            task.add_argument("--status", choices=UPDATE_STATES)
            task.add_argument("--note", help="更新当前交接备注")
            task.add_argument("--segment", help="更新镜头或时间段")
            task.add_argument("--output", action="append", default=[], help="增加工程内产物路径，可重复指定")
        if action == "release":
            task.add_argument("--note", help="留给接手人的交接备注")

    version = actions.add_parser("version", help="登记最新交付版本")
    version.add_argument("--agent", required=True)
    version.add_argument("--label", required=True)
    version.add_argument("--path", required=True, help="相对工程目录的产物路径")
    version.add_argument("--note", default="")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value, name, *, optional=False):
    if not isinstance(value, str) or (not optional and not value.strip()) or "\x00" in value:
        raise ValueError(f"{name}需要有效文本。")
    return value.strip()


def _task_id(value):
    if not isinstance(value, str) or not TASK_ID.fullmatch(value):
        raise ValueError("任务 ID 使用 1 至 64 位小写字母、数字、连字符或下划线，并以字母或数字开头。")
    return value


def _artifact(value):
    value = _text(value, "产物路径")
    path = PurePosixPath(value.replace("\\", "/"))
    if ":" in value or path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("产物路径须相对工程目录，不能使用绝对路径或上级目录。")
    return path.as_posix()


def _string_list(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name}需要是列表。")
    return value


def _validate(snapshot):
    if (not isinstance(snapshot, dict) or type(snapshot.get("schema")) is not int
            or snapshot["schema"] != 1 or type(snapshot.get("revision")) is not int or snapshot["revision"] < 0):
        raise ValueError("工程文件的 schema 或 revision 无效。")
    _text(snapshot.get("name"), "工程名称")
    _text(snapshot.get("updatedAt"), "更新时间")
    tasks = _string_list(snapshot.get("tasks"), "任务")
    task_ids = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("任务记录需要是对象。")
        task_id = _task_id(task.get("id"))
        if task_id in task_ids:
            raise ValueError(f"任务 ID 重复：{task_id}")
        task_ids.add(task_id)
        _text(task.get("title"), "任务标题")
        _text(task.get("segment", ""), "镜头或时间段", optional=True)
        _text(task.get("updatedAt"), "任务更新时间")
        _text(task.get("note"), "任务备注", optional=True)
        if task.get("status") not in TASK_STATES or (task["status"] == "todo") != (task.get("owner") is None):
            raise ValueError(f"任务状态和负责人不一致：{task_id}")
        if task["owner"] is not None:
            _text(task["owner"], "负责人")
        for output in _string_list(task.get("outputs"), "产物"):
            _artifact(output)
        for dependency in _string_list(task.get("dependsOn"), "前置任务"):
            _task_id(dependency)
            if dependency == task_id:
                raise ValueError(f"任务不能依赖自己：{task_id}")
    for task in tasks:
        if any(dependency not in task_ids for dependency in task["dependsOn"]):
            raise ValueError(f"任务有不存在的前置项：{task['id']}")
    version = snapshot["latestVersion"]
    if version is not None:
        if not isinstance(version, dict):
            raise ValueError("最新版本记录需要是对象。")
        _text(version.get("label"), "版本名称")
        _text(version.get("agent"), "发布者")
        _text(version.get("note"), "版本备注", optional=True)
        _text(version.get("updatedAt"), "版本更新时间")
        _artifact(version.get("path"))


def _read(path, *, allow_missing=False):
    try:
        with path.open("r", encoding="utf-8-sig") as stream:
            snapshot = json.load(stream)
        _validate(snapshot)
        return snapshot
    except FileNotFoundError as exc:
        if allow_missing:
            return None
        raise ValueError(f"找不到 {PROGRESS_FILENAME}，请先对共享工程目录运行 progress init。") from exc
    except (ValueError, KeyError) as exc:
        raise ValueError(f"无法读取 {PROGRESS_FILENAME}：{exc}") from exc


@contextmanager
def _writer_lock(path):
    # The lock file stays in place so waiting processes always lock the same file.
    if os.name == "nt":
        import msvcrt

        def acquire(stream):
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

        def release(stream):
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        def acquire(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        def release(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    if path.is_symlink():
        raise ValueError(f"{LOCK_FILENAME} 不能是符号链接。")
    with path.open("a+b") as stream:
        end = time.monotonic() + 10
        while True:
            stream.seek(0)
            try:
                acquire(stream)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= end:
                    raise ProgressConflict("共享工程正在更新，请稍后重试。") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            release(stream)


def _write(path, snapshot):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=".mv_project.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(snapshot, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        end = time.monotonic() + 1
        while True:
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                # A concurrent Windows reader can briefly hold the destination open.
                if os.name != "nt" or time.monotonic() >= end:
                    raise
                time.sleep(0.05)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _require_dependencies(task, tasks):
    pending = [dependency for dependency in task["dependsOn"] if tasks[dependency]["status"] != "done"]
    if pending:
        raise ProgressConflict(f"请先完成前置任务：{', '.join(pending)}")


def _change_task(snapshot, args, now):
    action = args.progress_action
    task_id = _task_id(args.id)
    tasks = {task["id"]: task for task in snapshot["tasks"]}
    task = tasks.get(task_id)
    if action == "add":
        title = _text(args.title, "任务标题")
        segment = _text(getattr(args, "segment", None) or "", "镜头或时间段", optional=True)
        depends_on = list(dict.fromkeys(_task_id(value) for value in args.depends_on))
        if task_id in depends_on or any(dependency not in tasks for dependency in depends_on):
            raise ValueError("前置任务必须已登记，且不能是任务本身。")
        if task is not None:
            if task["title"] == title and task.get("segment", "") == segment and task["dependsOn"] == depends_on:
                return False
            raise ProgressConflict(f"任务 ID 已存在：{task_id}")
        snapshot["tasks"].append({"id": task_id, "title": title, "segment": segment, "owner": None, "status": "todo",
                                  "note": "", "outputs": [], "dependsOn": depends_on, "updatedAt": now})
        return True
    if task is None:
        raise ValueError(f"未找到任务：{task_id}")
    agent = _text(args.agent, "Agent 名称")
    if action == "claim":
        if task["status"] == "done":
            raise ProgressConflict(f"任务已完成：{task_id}")
        if task["owner"] == agent:
            return False
        if task["owner"] is not None:
            raise ProgressConflict(f"任务已由 {task['owner']} 领取。")
        _require_dependencies(task, tasks)
        changes = {"owner": agent, "status": "doing"}
    else:
        if task["owner"] != agent:
            raise ProgressConflict(f"只有该任务的负责人可以更新或释放它：{task_id}")
        if action == "release":
            if task["status"] == "done":
                raise ProgressConflict(f"已完成的任务不能释放：{task_id}")
            changes = {"owner": None, "status": "todo"}
            if getattr(args, "note", None) is not None:
                changes["note"] = _text(args.note, "交接备注", optional=True)
        else:
            segment = getattr(args, "segment", None)
            if args.status is None and args.note is None and segment is None and not args.output:
                raise ValueError("请提供要更新的状态、镜头或时间段、备注或产物路径。")
            changes = {}
            if args.status is not None:
                if args.status not in UPDATE_STATES:
                    raise ValueError("任务状态无效。")
                if args.status in ("doing", "review", "done"):
                    _require_dependencies(task, tasks)
                changes["status"] = args.status
            if segment is not None:
                changes["segment"] = _text(segment, "镜头或时间段", optional=True)
            if args.note is not None:
                changes["note"] = _text(args.note, "任务备注", optional=True)
            if args.output:
                outputs = task["outputs"] + [_artifact(output) for output in args.output]
                changes["outputs"] = list(dict.fromkeys(outputs))
    if all(task.get(key, "" if key == "segment" else None) == value for key, value in changes.items()):
        return False
    task.update(changes, updatedAt=now)
    return True


def _change_version(snapshot, args, now, workspace):
    version = {"label": _text(args.label, "版本名称"), "path": _artifact(args.path),
               "agent": _text(args.agent, "Agent 名称"), "note": _text(args.note, "版本备注", optional=True)}
    previous = snapshot["latestVersion"]
    if previous is not None and all(previous[key] == value for key, value in version.items()):
        return False
    try:
        version_file = (workspace / version["path"]).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("登记版本时需要提供工程目录中已存在的产物文件。") from exc
    if not version_file.is_relative_to(workspace) or not version_file.is_file():
        raise ValueError("版本产物必须是工程目录内的文件。")
    snapshot["latestVersion"] = dict(version, updatedAt=now)
    return True


def _progress_path(workspace):
    workspace = Path(workspace).expanduser().resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError("工程目录必须指向已有的共享工程文件夹。")
    path = workspace / PROGRESS_FILENAME
    if path.is_symlink():
        raise ValueError(f"{PROGRESS_FILENAME} 不能是符号链接。")
    return path


def _run_progress(path, args):
    workspace = path.parent
    action = args.progress_action
    if action == "show":
        return _read(path)
    with _writer_lock(workspace / LOCK_FILENAME):
        now = _now()
        if action == "init":
            name = _text(args.name, "工程名称")
            if path.exists():
                snapshot = _read(path)
                if snapshot["name"] != name:
                    raise ProgressConflict(f"已有共享进度文件，工程名称是 {snapshot['name']}。")
                return snapshot
            snapshot = {"schema": 1, "revision": 0, "name": name, "tasks": [], "latestVersion": None,
                        "updatedAt": now}
            _write(path, snapshot)
            return snapshot
        snapshot = _read(path)
        expected = getattr(args, "expected_revision", None)
        if expected is not None and expected != snapshot["revision"]:
            raise ProgressConflict("协作进度已更新，请刷新后核对当前任务再提交。")
        changed = (_change_version(snapshot, args, now, workspace) if action == "version"
                   else _change_task(snapshot, args, now))
        if changed:
            snapshot.update(revision=snapshot["revision"] + 1, updatedAt=now)
            _write(path, snapshot)
        return snapshot


def run_progress(args):
    return _run_progress(_progress_path(args.workspace), args)


def _panel_args(project, body):
    action = body.get("action")
    if not isinstance(action, str) or action not in PANEL_FIELDS:
        raise ValueError("请选择有效的协作操作。")
    allowed = PANEL_FIELDS[action]
    if set(body) - {"action", *allowed}:
        raise ValueError("当前操作含有不支持的字段。")
    for key in allowed:
        if key not in body:
            continue
        value = body[key]
        if key == "expectedRevision":
            if type(value) is not int or value < 0:
                raise ValueError("协作修订号必须是非负整数。")
        elif key in ("dependsOn", "outputs"):
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"{key} 必须是文本列表。")
        elif not isinstance(value, str):
            raise ValueError(f"{key} 必须是文本。")
    return SimpleNamespace(
        progress_action=action, name=body.get("name", project["name"]), id=body.get("id"), title=body.get("title"),
        segment=body.get("segment"), depends_on=body.get("dependsOn", []), agent=body.get("agent"),
        status=body.get("status"), note=body.get("note", "" if action == "version" else None),
        output=body.get("outputs", []), label=body.get("label"), path=body.get("path"),
        expected_revision=body.get("expectedRevision"),
    )


def progress_panel(project, body=None):
    path = _progress_path(project["root"])
    snapshot = _read(path, allow_missing=True) if body is None else _run_progress(path, _panel_args(project, body))
    return {"workspace": str(path.parent), "progressFile": str(path), "progress": snapshot}
