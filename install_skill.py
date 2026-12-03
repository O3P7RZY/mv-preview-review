import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


NAME = "mv-preview-review"
APP = Path(__file__).resolve().parent
SOURCE = APP / NAME
ENTRY = APP / "mv_review.py"
LOCATOR = Path("references/local-runtime.json")
FORMAT = "mv-preview-review-local-v1"
SKILL_FILES = (Path("references/timeline.md"), Path("references/collaboration.md"),
               Path("agents/openai.yaml"), Path("SKILL.md"))
PROJECT_ROOTS = {
    "claude": ".claude/skills",
    "agy": ".agents/skills",
    "cursor": ".cursor/skills",
    "dsh": ".agents/skills",
    "codex": ".agents/skills",
}


def user_roots():
    home = Path.home()
    dsh_home = os.environ.get("DSH_HOME", "").strip()
    return {
        "claude": home / ".claude" / "skills",
        "agy": home / ".gemini" / "antigravity-cli" / "skills",
        "cursor": home / ".cursor" / "skills",
        "dsh": (Path(dsh_home).expanduser() if dsh_home else home / ".dsh") / "skills",
        "codex": home / ".agents" / "skills",
    }


def workspace_root(path):
    root = path.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("工作区路径必须是文件夹。")
    return next((folder for folder in (root, *root.parents) if (folder / ".git").exists()), root)


def destinations(args):
    if args.skills_dir is not None:
        if args.project is not None:
            raise ValueError("请在 --project 与 --skills-dir 中选择一种路径。")
        return {args.skills_dir.expanduser().resolve() / NAME: ["自定义"]}
    hosts = list(PROJECT_ROOTS) if "all" in args.host else list(dict.fromkeys(args.host))
    if args.project is not None:
        root = workspace_root(args.project)
        roots = {host: root / PROJECT_ROOTS[host] for host in hosts}
    else:
        roots = user_roots()
    targets = {}
    for host in hosts:
        targets.setdefault(roots[host].resolve() / NAME, []).append(host)
    return targets


def installed_by_us(target):
    if target.resolve() == SOURCE.resolve():
        return
    if not target.exists() and not target.is_symlink():
        return
    if not target.is_dir() or target.resolve() != target:
        raise ValueError(f"同名目录或链接指向其他位置，请选另一个 skills 目录。{target}")
    try:
        value = json.loads((target / LOCATOR).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict) or value.get("format") != FORMAT:
        raise ValueError(f"此处已有独立安装的同名 skill，请选另一个 skills 目录。{target}")


def write_atomic(target, payload):
    if target.is_file() and target.read_bytes() == payload:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    output = tempfile.NamedTemporaryFile(dir=target.parent, prefix=".mv-skill-", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(payload)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def install(target, files):
    if target.resolve() == SOURCE.resolve():
        return "已链接"
    installed_by_us(target)
    reference = str(ENTRY)
    if target.is_relative_to(APP):
        reference = Path(os.path.relpath(ENTRY, target / LOCATOR.parent)).as_posix()
    location = json.dumps({"format": FORMAT, "entry": reference}, ensure_ascii=False, indent=2) + "\n"
    write_atomic(target / LOCATOR, location.encode("utf-8"))
    for name, payload in files.items():
        write_atomic(target / name, payload)
    return "已安装"


def main():
    parser = argparse.ArgumentParser(description="安装 MV 预览交接 skill")
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--host", nargs="+", choices=[*PROJECT_ROOTS, "all"],
                             help="Agent 宿主。默认安装到所选宿主的个人目录。")
    destination.add_argument("--skills-dir", type=Path, help="指定其他宿主的 skills 目录")
    parser.add_argument("--project", type=Path, help="安装到这个工作区的 Agent 目录")
    parser.add_argument("--dry-run", action="store_true", help="显示安装路径")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        targets = destinations(args)
        if not ENTRY.is_file():
            raise FileNotFoundError(f"请从完整预览台目录运行安装程序。缺少 {ENTRY}")
        files = {name: (SOURCE / name).read_bytes() for name in SKILL_FILES}
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    exit_code = 0
    for target, hosts in targets.items():
        description = ", ".join(hosts)
        try:
            result = "安装位置" if args.dry_run else install(target, files)
            print(f"{description}  {result}  {target}")
        except (OSError, ValueError) as error:
            print(f"{description}  {error}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
