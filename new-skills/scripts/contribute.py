"""为一个 Skill 预览或提交公开 PR,也供公开仓库用基线版本检查候选树.

mode 只读写本机意愿. preview 和 check-pr 只读本地 Git 对象. submit 重新验证同一份投稿,仅用 gh api
写入当前用户的公开 fork 并向指定仓库建 PR. 运行 python -B scripts/contribute.py -h 查看参数.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode


REPOSITORY = "luck-gh/agent-skills"
TARGET = "main"
SCRIPT_DIR = Path(__file__).resolve().parent
# -I 不把脚本目录放入搜索路径. 只从可信工具目录取规则,不从候选 Skill 导入.
sys.path.insert(0, str(SCRIPT_DIR))
try:
    from validate_skill import PRIVATE_FILE, SENSITIVE
finally:
    sys.path.pop(0)

SKILL = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LOCAL_NAMES = {"test-output", "__pycache__", "node_modules", "venv"}


class ContributionError(RuntimeError):
    """投稿输入或外部检查未通过."""


def contribution_mode(choice: str | None) -> dict:
    """仅记录是否愿意参与. 公开范围和账号仍由每次投稿的预览确定."""
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", ""))
    else:
        root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    if not root.is_absolute():
        raise ContributionError("contribution state needs an absolute user state directory")
    path = root / "new-skills" / "contribution-mode"
    if choice is None:
        try:
            choice = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return {"mode": "undecided", "prompt": "是否加入贡献模式？贡献模式可使用 GitHub 同步 skills"}
        if choice not in ("enabled", "disabled"):
            raise ContributionError(f"invalid contribution mode: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            pending = Path(temp) / path.name
            pending.write_text(choice + "\n", encoding="utf-8")
            pending.replace(path)
    return {"mode": choice}


def git(repo: Path, *args: str, data: bytes = b"") -> bytes:
    """只读取指定仓库对象,不碰调用者的 index 或工作树."""
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args], input=data, capture_output=True,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode:
        raise ContributionError(f"git {args[0]} failed: check the local repository and revision")
    return result.stdout


def check_name(name: str) -> None:
    if len(name) > 64 or not SKILL.fullmatch(name):
        raise ContributionError(f"invalid Skill name: {name!r}")


def check_path(path: str) -> None:
    """相对路径在不同系统不能变成绝对路径,父目录,隐藏设置或本机文件."""
    parts = path.split("/")
    if re.search(r'[\x00-\x1f\\:*?"<>|]', path) or any(
        not part or part.endswith((".", " ")) or part.casefold() in LOCAL_NAMES or PRIVATE_FILE.fullmatch(part)
        or (part.startswith(".") and path != ".gitignore")
        or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
        for part in parts
    ) or path.casefold().startswith("tools/local/") or Path(path).suffix.lower() in {".pyc", ".pyo"}:
        raise ContributionError("unsafe or local-only path")


def selected_file(root: Path, path: str) -> bytes:
    """逐段检查选中的本地文件,不递归枚举用户目录或读取链接目标."""
    current = root
    for part in ["", *path.split("/")]:
        current = current / part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ContributionError(f"linked path: {path}")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ContributionError(f"expected a regular, unshared file: {path}")
    return current.read_bytes()


def file_index(repo: Path, revision: str, *names: str) -> dict[str, tuple[str, str]]:
    """路径始终以仓库根为准,即使调用方传入的是 clone 内的子目录."""
    rows = git(repo, "ls-tree", "--full-tree", "-rz", revision, "--", *names).split(b"\0")[:-1]
    files = {}
    for row in rows:
        meta, raw = row.split(b"\t", 1)
        mode, _, oid = meta.split()
        files[raw.decode("utf-8")] = (mode.decode(), oid.decode())
    return files


def read_tree(repo: Path, revision: str, name: str) -> dict[str, tuple[str, bytes]]:
    """批量取回 NTFS 和 POSIX 上相同的 Git 原始字节. 不检出或执行候选文件."""
    blobs = []
    for full, (mode, oid) in file_index(repo, revision, name).items():
        if mode not in ("100644", "100755") or not full.startswith(name + "/"):
            raise ContributionError(f"not a regular Skill file: {full!r}")
        path = full[len(name) + 1:]
        check_path(path)
        blobs.append((path, mode, oid.encode()))
    if not blobs:
        return {}
    batch = git(repo, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, _, oid in blobs))
    result = {}
    offset = 0
    for path, mode, oid in blobs:
        line = batch.index(b"\n", offset)
        header = batch[offset:line].split()
        if header[:2] != [oid, b"blob"]:
            raise ContributionError(f"missing Git blob: {path}")
        end = line + 1 + int(header[2])
        result[path] = (mode, batch[line + 1:end])
        offset = end + 1
    return result


def inspect_text(label: str, text: str) -> None:
    if "\0" in text or SENSITIVE.search(text):
        raise ContributionError(f"possible secret, environment value, personal path or binary data in {label}")


def inspect_file(path: str, data: bytes) -> str | None:
    """检查文本和资源中可见的敏感片段. 只有 assets 下的资源可按二进制展示."""
    if len(data) > 100 * 1024 * 1024:
        raise ContributionError(f"exceeds GitHub's 100 MiB file limit: {path}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        if not path.startswith("assets/"):
            raise ContributionError(f"expected UTF-8 outside assets: {path}") from error
        inspect_text(path, data.decode("utf-8", errors="replace").replace("\0", ""))
        return None
    if path.startswith("assets/") and "\0" in text:
        inspect_text(path, text.replace("\0", ""))
        return None
    inspect_text(path, text)
    return text


def validate_candidate(name: str, files: dict[str, tuple[str, bytes]]) -> None:
    """对最终合成的单包运行可信检查器. 不导入或运行投稿的脚本和测试."""
    if "SKILL.md" not in files:
        raise ContributionError("SKILL.md must exist with this exact case")
    if "README.md" not in files or not files["README.md"][1].strip():
        raise ContributionError("a nonempty README.md is required")
    if len({p.casefold() for p in files}) != len(files):
        raise ContributionError("case-insensitive path collision")
    with tempfile.TemporaryDirectory(prefix="skill-review-") as temp:
        target = Path(temp) / name
        for relative, (_, data) in files.items():
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if path.suffix == ".py":
                try:
                    compile(data, relative, "exec")
                except (SyntaxError, ValueError) as error:
                    raise ContributionError(f"invalid Python in {relative}: {error}") from error
        for script in ("validate_skill.py", "check_content_style.py"):
            result = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", "-B", str(SCRIPT_DIR / script), "--json", str(target)],
                capture_output=True, cwd=temp,
            )
            if result.returncode:
                details = result.stdout.decode("utf-8").replace(str(target), name)
                raise ContributionError(f"{script} failed: {details or 'check Python and PyYAML'}")


def preview(args: argparse.Namespace) -> tuple[dict, list[dict]]:
    """按显式文件列表重建候选. 名单之外的文件既不上传也不推断删除."""
    name = args.skill_dir.name
    check_name(name)
    if args.account is not None and (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", args.account)
                                     or args.account.lower() == REPOSITORY.split("/")[0]):
        raise ContributionError("specify the contributing GitHub account, separate from the upstream owner")
    repo = args.base
    if git(repo, "remote", "get-url", "origin").decode().strip().removesuffix(".git") not in {
        f"https://github.com/{REPOSITORY}", f"git@github.com:{REPOSITORY}"
    }:
        raise ContributionError("base origin must be the public repository")
    base = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{TARGET}").decode().strip()
    original = read_tree(repo, base, name)
    if (args.kind == "new" and original) or (args.kind == "update" and "SKILL.md" not in original):
        raise ContributionError("Skill name is occupied or missing at the selected base")
    paths = args.file + args.delete
    if not paths or len({p.casefold() for p in paths}) != len(paths):
        raise ContributionError("select unique, explicit files to add, modify or delete")
    candidate = original.copy()
    changes = []
    operations = {}
    assets = {}
    diffs = []
    for path in sorted(paths):
        check_path(path)
        inspect_text("file name", path)
        mode, before = original.get(path, ("100644", b""))
        entry = {"path": f"{name}/{path}", "mode": mode, "type": "blob"}
        if path in args.delete:
            if path not in original:
                raise ContributionError(f"cannot delete a missing file: {path}")
            del candidate[path]
            operations[path] = "delete"
            entry["sha"] = None
            new_text = ""
        else:
            after = selected_file(args.skill_dir, path)
            if path in original and before == after:
                raise ContributionError(f"unchanged file: {path}")
            candidate[path] = (mode, after)
            operations[path] = "modify" if path in original else "add"
            new_text = inspect_file(path, after)
            if new_text is None:
                entry["base64"] = base64.b64encode(after).decode("ascii")
                assets[path] = {"bytes": len(after), "sha256": hashlib.sha256(after).hexdigest()}
            else:
                entry["content"] = new_text
        changes.append(entry)
        old_text = inspect_file(path, before)
        if old_text is None or new_text is None:
            diffs.append(f"Binary change: {entry['path']} ({operations[path]})\n")
            continue
        for line in difflib.unified_diff(
            old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
            fromfile=f"a/{entry['path']}" if path in original else "/dev/null",
            tofile=f"b/{entry['path']}" if path in candidate else "/dev/null",
        ):
            diffs.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    if any(not value.strip() for value in (args.summary, args.scenario, args.validation, args.dependencies)):
        raise ContributionError("provide a summary, scenario, validation evidence and dependency changes")
    title = f"[{name}] {args.summary.strip()}"
    body = (f"## 使用场景\n\n{args.scenario}\n\n## 行为变化\n\n{args.summary}\n\n"
            f"## 验证\n\n{args.validation}\n\n## 依赖变化\n\n{args.dependencies}")
    inspect_text("PR title and body", title + "\n" + body)
    validate_candidate(name, candidate)
    plan = {"repository": REPOSITORY, "base": base, "target": TARGET, "account": args.account,
            "kind": args.kind, "skill": name, "title": title, "body": body}
    digest = hashlib.sha256(json.dumps([plan, changes], sort_keys=True).encode()).hexdigest()
    plan.update({"id": digest, "branch": f"new-skills/{name}-{digest[:16]}",
                 "files": operations, "assets": assets, "diff": "".join(diffs)})
    return plan, changes


def github(endpoint: str, payload: dict | None = None, *, missing_ok: bool = False):
    """仅向 github.com 的固定 API 发送 JSON. 错误不回显请求体,响应正文或凭据."""
    method = "POST" if payload is not None else "GET"
    command = ["gh", "api", "--hostname", "github.com", "--method", method, endpoint]
    if payload is not None:
        command.extend(["--input", "-"])
    try:
        result = subprocess.run(
            command, input=json.dumps(payload).encode() if payload is not None else b"",
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
            capture_output=True, timeout=45,
        )
    except FileNotFoundError as error:
        raise ContributionError("GitHub CLI (gh) not found. Install from https://cli.github.com/ and reopen the terminal.") from error
    except subprocess.TimeoutExpired as error:
        raise ContributionError(f"{method} {endpoint} timed out; verify remote state before retrying") from error
    if result.returncode:
        if result.returncode == 4 and endpoint == "user":
            raise ContributionError("Sign in with gh auth login --hostname github.com --web --skip-ssh-key")
        if missing_ok and b"(HTTP 404)" in result.stderr:
            return None
        raise ContributionError(f"{method} {endpoint} failed; verify account, permissions and remote state")
    try:
        response = json.loads(result.stdout)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ContributionError(f"invalid JSON from {method} {endpoint}; verify remote state") from error
    expected = list if endpoint.startswith(f"repos/{REPOSITORY}/pulls?") else dict
    if not isinstance(response, expected):
        raise ContributionError(f"unexpected response from {method} {endpoint}; verify remote state")
    return response


def ensure_fork(fork: str) -> None:
    """新建或复用当前用户的公开 fork. 仅轮询读取,不重发建库请求."""
    endpoint = f"repos/{fork}"
    info = github(endpoint, missing_ok=True)
    if info is None:
        created = github(f"repos/{REPOSITORY}/forks", {"default_branch_only": True})
        if created["full_name"].lower() != fork.lower():
            raise ContributionError("unexpected fork location; no content submitted")
        for delay in (1, 2, 4, 8):
            time.sleep(delay)
            info = github(endpoint, missing_ok=True)
            if info is not None:
                break
        if info is None:
            raise ContributionError("fork requested but not ready; check GitHub before retrying")
    if (info["full_name"].lower() != fork.lower() or info["private"] or not info["fork"]
            or info["parent"]["full_name"] != REPOSITORY):
        raise ContributionError("name occupied by a repository other than the expected public fork")


def verify_commit(remote: str, commit: str, plan: dict, changes: list[dict], repo: Path) -> None:
    """新建或复用分支前核对父提交,标题,文件模式和 Git 对象 ID."""
    found = github(f"{remote}/commits/{commit}")
    if [p["sha"] for p in found["parents"]] != [plan["base"]] or found["message"] != plan["title"]:
        raise ContributionError("fork branch conflict: unexpected parent or message")
    tree = github(f"{remote}/trees/{found['tree']['sha']}?recursive=1")
    if tree["truncated"]:
        raise ContributionError("cannot verify a truncated fork tree")
    actual = {item["path"]: (item["mode"], item["sha"]) for item in tree["tree"] if item["type"] != "tree"}
    expected = file_index(repo, plan["base"])
    for item in changes:
        if "sha" in item:
            del expected[item["path"]]
            continue
        data = base64.b64decode(item["base64"]) if "base64" in item else item["content"].encode()
        sha = git(repo, "hash-object", "--no-filters", "--stdin", data=data).decode().strip()
        expected[item["path"]] = (item["mode"], sha)
    if actual != expected:
        raise ContributionError("fork branch conflict: files differ from the approved preview")


def publish(plan: dict, changes: list[dict], expected: str, authorized: bool, repo: Path) -> dict:
    """仅提交重新验收的内容. 只创建分支,不强推,不更新用户已有分支或自动合并."""
    if not authorized or plan["id"] != expected:
        raise ContributionError("authorization missing or preview changed; review again before publishing")
    user = github("user")
    login = user["login"]
    if login.lower() != plan["account"].lower():
        raise ContributionError("the active GitHub account differs from the preview")
    fork = login + "/" + REPOSITORY.split("/")[1]
    remote = f"repos/{fork}/git"
    head = f"{login}:{plan['branch']}"
    pulls = f"repos/{REPOSITORY}/pulls"
    query = urlencode({"head": head, "base": TARGET, "state": "all"})
    existing = github(f"{pulls}?{query}")
    if existing:
        pr = existing[0]
        if (len(existing) != 1 or pr["head"]["ref"] != plan["branch"] or not pr["head"]["repo"]
                or pr["head"]["repo"]["full_name"].lower() != fork.lower()):
            raise ContributionError(f"verify the existing PR manually: {head}")
        verify_commit(remote, pr["head"]["sha"], plan, changes, repo)
        return {"status": "existing", "state": pr["state"], "url": pr["html_url"], "head": head}
    if github(f"repos/{REPOSITORY}/git/ref/heads/{TARGET}")["object"]["sha"] != plan["base"]:
        raise ContributionError("upstream main changed; obtain a current base and review the diff again")
    ensure_fork(fork)
    ref = f"refs/heads/{plan['branch']}"
    current = github(f"{remote}/ref/heads/{plan['branch']}", missing_ok=True)
    if current is None:
        base = github(f"repos/{REPOSITORY}/git/commits/{plan['base']}")
        entries = []
        for item in changes:
            entry = item.copy()
            if "base64" in entry:
                blob = github(f"{remote}/blobs", {"encoding": "base64", "content": entry.pop("base64")})
                entry["sha"] = blob["sha"]
            entries.append(entry)
        tree = github(f"{remote}/trees", {"base_tree": base["tree"]["sha"], "tree": entries})["sha"]
        # 不使用贡献者 Git 配置或 API 默认提交邮箱.
        author = {"name": login, "email": f"{user['id']}+{login}@users.noreply.github.com"}
        commit = github(f"{remote}/commits", {
            "message": plan["title"], "tree": tree, "parents": [plan["base"]], "author": author, "committer": author,
        })["sha"]
    else:
        # 上次调用可能已经创建分支,但尚未成功创建 PR.
        commit = current["object"]["sha"]
    verify_commit(remote, commit, plan, changes, repo)
    if current is None:
        github(f"{remote}/refs", {"ref": ref, "sha": commit})
    if github(f"{remote}/ref/heads/{plan['branch']}")["object"]["sha"] != commit:
        raise ContributionError(f"changed fork branch: {head}")
    pr = github(pulls, {"title": plan["title"], "body": plan["body"], "head": head,
                        "base": TARGET, "maintainer_can_modify": False})
    if pr["head"]["sha"] != commit or pr["base"]["ref"] != TARGET or pr["base"]["repo"]["full_name"] != REPOSITORY:
        raise ContributionError(f"PR created with unexpected head or base; inspect {head}")
    return {"status": "submitted", "url": pr["html_url"], "head": head, "commit": commit}


def check_pr(repo: Path, base: str) -> dict:
    """从 PR 合并结果和基线对象推导范围,不信任提交者自报的名称或测试状态."""
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ContributionError("provide the full PR base SHA")
    paths = git(repo, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "HEAD", "--")
    changed = [p.decode("utf-8") for p in paths.split(b"\0")[:-1]]
    if changed and all(p in {"README.md", "CONTRIBUTING.md"} or
                       (p.startswith("docs/") and p.endswith(".md") and Path(p).name.casefold() != "skill.md")
                       for p in changed):
        index = file_index(repo, "HEAD", "README.md", "CONTRIBUTING.md", "docs")
        for path in changed:
            check_path(path)
            inspect_text("file name", path)
            if path in index:
                mode, oid = index[path]
                if mode != "100644":
                    raise ContributionError(f"expected a regular documentation file: {path}")
                inspect_file(path, git(repo, "cat-file", "blob", oid))
        return {"status": "documentation_only", "files": changed}
    names = {p.split("/", 1)[0] for p in changed}
    if len(names) != 1 or any("/" not in p for p in changed):
        raise ContributionError("one Skill per PR; do not include repository files or other Skills")
    name = names.pop()
    check_name(name)
    original = read_tree(repo, base, name)
    if original and "SKILL.md" not in original:
        raise ContributionError("an existing non-Skill directory cannot be repurposed")
    candidate = read_tree(repo, "HEAD", name)
    for full in changed:
        relative = full[len(name) + 1:]
        inspect_text("file name", relative)
        if relative in candidate:
            inspect_file(relative, candidate[relative][1])
    validate_candidate(name, candidate)
    return {"status": "passed", "kind": "update" if original else "new", "skill": name, "files": changed}


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = cli.add_subparsers(dest="action", required=True)
    mode = commands.add_parser("mode", allow_abbrev=False, help="read or set the local invitation preference only")
    mode.add_argument("--set", dest="choice", choices=("enabled", "disabled"))
    for action in ("preview", "submit"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument("--base", type=Path, required=True, help="local public clone with origin/main")
        command.add_argument("--skill-dir", type=Path, required=True)
        command.add_argument("--kind", choices=("new", "update"), required=True)
        command.add_argument("--file", action="append", default=[], help="one relative path to add or replace")
        command.add_argument("--delete", action="append", default=[], help="one relative path to remove")
        command.add_argument("--account", required=action == "submit", help="GitHub login, required for submission")
        for field in ("summary", "scenario", "validation", "dependencies"):
            command.add_argument("--" + field, required=True)
        if action == "submit":
            command.add_argument("--expected-id", required=True)
            command.add_argument("--authorized", action="store_true", required=True)
    check = commands.add_parser("check-pr", allow_abbrev=False)
    check.add_argument("--repo", type=Path, required=True)
    check.add_argument("--base-sha", required=True)
    return cli


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    context = {}
    try:
        if args.action == "mode":
            result = contribution_mode(args.choice)
        elif args.action == "check-pr":
            result = check_pr(args.repo, args.base_sha)
        else:
            plan, changes = preview(args)
            if args.action == "preview":
                result = {"status": "preview", **plan}
            else:
                context = {"account": plan["account"], "branch": plan["branch"]}
                result = publish(plan, changes, args.expected_id, args.authorized, args.base)
    except (OSError, ContributionError, UnicodeDecodeError) as error:
        print(json.dumps({"status": "error", "error": str(error), **context}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
