"""投稿回归. 用临时 Git 树和模拟 GitHub 验证选稿,授权,PR 与未完成投稿恢复."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "contribute.py"
SPEC = importlib.util.spec_from_file_location("skill_contribution", SCRIPT)
contribute = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(contribute)
ERROR = contribute.ContributionError
REPO = contribute.REPOSITORY
ACCOUNT = "sample-author"
FORK = ACCOUNT + "/" + REPO.split("/")[1]


def skill_text(name, body="# Example"):
    return f"---\nname: {name}\ndescription: A worked example.\n---\n\n{body}\n"


class ContributionModeTests(unittest.TestCase):
    def mode(self, *args, expected=0):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(expected, contribute.main(["mode", *args]))
        return json.loads(output.getvalue())

    def test_choice_is_local_and_an_unanswered_prompt_writes_nothing(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            os, "environ", {"LOCALAPPDATA": root, "XDG_STATE_HOME": root}
        ), mock.patch.object(subprocess, "run", side_effect=AssertionError("unexpected external command")):
            self.assertEqual({"mode": "undecided", "prompt": "是否加入贡献模式？贡献模式可使用 GitHub 同步 skills"},
                             self.mode())
            self.assertEqual([], list(Path(root).iterdir()))
            for choice in ("disabled", "enabled", "disabled"):
                self.assertEqual({"mode": choice}, self.mode("--set", choice))
                self.assertEqual({"mode": choice}, self.mode())
            folder = Path(root) / "new-skills"
            self.assertEqual(["contribution-mode"], [p.name for p in folder.iterdir()])
            (folder / "contribution-mode").write_text("unexpected", encoding="utf-8")
            self.assertIn("invalid contribution mode", self.mode(expected=1)["error"])

    def test_relative_state_directory_cannot_write_into_a_project(self):
        with mock.patch.object(os, "environ", {"LOCALAPPDATA": ".", "XDG_STATE_HOME": "."}):
            self.assertIn("absolute", self.mode("--set", "enabled", expected=1)["error"])

    def test_gh_setup_guidance_only_for_missing_cli_or_authentication(self):
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError()):
            with self.assertRaisesRegex(ERROR, "https://cli.github.com/"):
                contribute.github("user")
        for code in (4, 1):
            response = subprocess.CompletedProcess([], code, b"", b"confidential (HTTP 403)")
            with mock.patch.object(subprocess, "run", return_value=response), self.assertRaises(ERROR) as exc:
                contribute.github("user")
            self.assertEqual(code == 4, "gh auth login" in str(exc.exception))
            self.assertNotIn("confidential", str(exc.exception))


class ContributionTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
             "-c", f"core.hooksPath={self.temp / 'no-hooks'}", *args],
            cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout.strip()

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "-q", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="skill-contribution-")))
        self.repo = self.temp / "base"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", f"https://github.com/{REPO}.git")
        self.original = self.repo / "example-skill"
        self.original.mkdir()
        (self.original / "SKILL.md").write_text(skill_text("example-skill"), encoding="utf-8")
        (self.original / "README.md").write_text("original\n", encoding="utf-8")
        (self.original / "old.txt").write_text("old\n", encoding="utf-8")
        (self.repo / "README.md").write_text("root\n", encoding="utf-8")
        self.base = self.commit()
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.local = self.temp / "local files" / "example-skill"
        self.local.mkdir(parents=True)
        (self.local / "README.md").write_bytes("新的说明.\n".encode())
        self.new = self.temp / "new-example"
        self.new.mkdir()
        (self.new / "SKILL.md").write_text(skill_text("new-example"), encoding="utf-8")
        (self.new / "README.md").write_text("sample", encoding="utf-8")

    def args(self, kind="update", *files):
        form = ["--base", str(self.repo), "--skill-dir", str(self.local if kind == "update" else self.new),
                "--kind", kind, "--account", ACCOUNT, "--summary", "改进示例", "--scenario", "演示用法",
                "--validation", "Checked one input and expected output.", "--dependencies", "无"]
        return form + list(files or ("--file", "README.md"))

    def preview(self, *args):
        return contribute.preview(contribute.parser().parse_args(["preview", *self.args(*args)]))

    def test_offline_preview_uses_only_explicit_files_and_public_objects(self):
        (self.local / "settings.json").write_text("unrelated", encoding="utf-8")
        (self.original / "README.md").write_text("uncommitted", encoding="utf-8")
        self.git("add", "example-skill/README.md")
        status = self.git("status", "--porcelain")
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPT), "preview", *self.args()],
            text=True, encoding="utf-8", capture_output=True, check=True,
        )
        plan = json.loads(result.stdout)
        self.assertEqual("preview", plan["status"])
        self.assertEqual(self.base, plan["base"])
        self.assertEqual({"README.md": "modify"}, plan["files"])
        self.assertIn("-original", plan["diff"])
        self.assertIn("+新的说明.", plan["diff"])
        self.assertNotIn("unrelated", result.stdout)
        self.assertNotIn("uncommitted", result.stdout)
        self.assertNotIn(str(self.temp), result.stdout)
        self.assertEqual(status, self.git("status", "--porcelain"))
        self.assertEqual(plan, {"status": "preview", **self.preview()[0]})

    def test_selected_additions_and_deletions_only(self):
        (self.local / "notes.md").write_bytes(b"new")
        plan, changes = self.preview("update", "--delete", "old.txt", "--file", "notes.md")
        self.assertEqual({"notes.md": "add", "old.txt": "delete"}, plan["files"])
        self.assertEqual("new", changes[0]["content"])
        self.assertIsNone(changes[1]["sha"])
        self.assertEqual("example-skill/old.txt", changes[1]["path"])
        with self.assertRaisesRegex(ERROR, "nonempty README"):
            self.preview("update", "--delete", "README.md")

    def test_offline_preview_needs_no_account_and_lists_empty_files(self):
        (self.local / "empty.txt").write_bytes(b"")
        (self.local / "a.txt").write_bytes(b"example")
        args = self.args("update", "--file", "a.txt", "--file", "empty.txt", "--delete", "old.txt")
        index = args.index("--account")
        del args[index:index + 2]
        plan, _ = contribute.preview(contribute.parser().parse_args(["preview", *args]))
        self.assertIsNone(plan["account"])
        self.assertEqual({"a.txt": "add", "empty.txt": "add", "old.txt": "delete"}, plan["files"])
        self.assertIn("+example\n\\ No newline at end of file\n--- a/", plan["diff"])

    def test_base_subdirectory_cannot_hide_a_collision(self):
        self.new = self.local
        with self.assertRaisesRegex(ERROR, "occupied"):
            self.preview("new", "--file", "README.md", "--base", str(self.original))
        self.assertEqual(self.preview()[0], self.preview("update", "--file", "README.md", "--base", str(self.original))[0])

    def test_skill_filename_is_case_sensitive_on_every_platform(self):
        with self.assertRaisesRegex(ERROR, "exact case"):
            contribute.validate_candidate("example", {"skill.md": ("100644", b"bad case")})

    def test_new_skill_must_be_complete_and_noncolliding(self):
        items = ["--file", "README.md", "--file", "SKILL.md"]
        plan, changes = self.preview("new", *items)
        self.assertEqual("new", plan["kind"])
        self.assertEqual(["new-example/README.md", "new-example/SKILL.md"], [c["path"] for c in changes])
        (self.new / "SKILL.md").write_text(skill_text("new-example", "[rules](references/rules.md)"), encoding="utf-8")
        with self.assertRaisesRegex(ERROR, "validate_skill"):
            self.preview("new", *items)
        (self.new / "references").mkdir()
        (self.new / "references" / "rules.md").write_text("test", encoding="utf-8")
        self.preview("new", *items, "--file", "references/rules.md")
        self.local, self.new = self.new, self.local
        for kind in ("new", "update"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ERROR, "occupied or missing"):
                self.preview(kind, *items)

    def test_protects_files_paths_and_metadata(self):
        for path in (".env", ".env.local", "example.env", ".git/config", "settings.json", "Settings.JSON",
                     "settings.json.bak", "assets/config.local.json", "tools/local/data",
                     "cache/../file", "out:stream", "test-output/result", "keys.pfx", "dir\\file",
                     "/abs", "C:/secret", "file.", "CON.txt", "README.md\n", "a//b"):
            with self.subTest(path=path), self.assertRaisesRegex(ERROR, "unsafe"):
                self.preview("update", "--file", path)
        with self.assertRaisesRegex(ERROR, "unique"):
            self.preview("update", "--file", "README.md", "--delete", "readme.MD")
        with self.assertRaisesRegex(ERROR, "possible secret"):
            self.preview("update", "--file", "README.md", "--scenario", "ghp_" + "X" * 30)
        with self.assertRaisesRegex(ERROR, "public repository"):
            self.git("remote", "set-url", "origin", "https://example.invalid/other")
            self.preview()

    def test_rejects_hard_links_and_symbolic_parents(self):
        path = self.local / "README.md"
        os.link(path, self.temp / "private.txt")
        with self.assertRaisesRegex(ERROR, "unshared"):
            self.preview()
        link = self.local / "outside"
        try:
            link.symlink_to(self.new, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi
            _winapi.CreateJunction(str(self.new), str(link))
        with self.assertRaisesRegex(ERROR, "linked path"):
            self.preview("update", "--file", "outside/README.md")

    def test_sensitive_content_not_echoed(self):
        home = "C:" + r"\Users" + r"\Example User\file.txt"
        for secret in ("ghp_" + "A" * 30, "password = " + "'sample-value'", "/home/" + "example/data",
                       "api_key=" + "private-value", home, json.dumps({"file": home}), "file\0binary"):
            (self.local / "README.md").write_bytes(secret.encode())
            with self.assertRaisesRegex(ERROR, "possible secret") as exc:
                self.preview()
            self.assertNotIn(secret, str(exc.exception))

    def test_private_assignments_and_paths_stop_before_upload_even_in_pr_text(self):
        marker = "synthetic-private"
        for value in ("Q:" + r"\Workspace" + "\\" + marker, json.dumps({"root": "E:" + "/Shared/" + marker}),
                      "\\\\" + "server\\share\\" + marker, "export APP_HOST=" + marker,
                      "$env:DEVICE_ID = " + marker, "setx DEVICE_ID " + marker,
                      json.dumps({"API_TOKEN": marker})):
            with self.subTest(kind=value[:3]), mock.patch.object(contribute, "github") as api:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    rc = contribute.main(["submit", *self.args(), "--validation", value,
                                          "--expected-id", "old", "--authorized"])
                self.assertEqual(1, rc)
                self.assertIn("possible secret", output.getvalue())
                self.assertNotIn(marker, output.getvalue())
                api.assert_not_called()

    def test_share_only_configuration_template_and_ignore_rule(self):
        marker = "synthetic-private"
        (self.new / "settings.json").write_text(marker, encoding="utf-8")
        (self.new / ".env").write_text(marker, encoding="utf-8")
        (self.new / ".gitignore").write_text("/settings.json\n", encoding="utf-8")
        sample = self.new / "settings.example.json"
        args = ("new", "--file", "SKILL.md", "--file", "README.md", "--file", ".gitignore",
                "--file", sample.name)
        sample.write_text(json.dumps({"env": {"APP_HOST": marker}}, indent=2) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ERROR, "private-example-value") as caught:
            self.preview(*args)
        self.assertNotIn(marker, str(caught.exception))
        sample.write_text(json.dumps({"env": {"APP_HOST": "<host>"}}, indent=2) + "\n", encoding="utf-8")
        plan, changes = self.preview(*args)
        self.assertEqual(set(plan["files"]), {"SKILL.md", "README.md", ".gitignore", sample.name})
        self.assertNotIn(marker, json.dumps([plan, changes]))

    def test_failed_style_or_python_blocks_submit_before_network(self):
        for filename, content in [("README.md", "中文。"), ("tests/test_bad.py", "def !bad")]:
            path = self.local / filename
            path.parent.mkdir(exist_ok=True)
            path.write_text(content, encoding="utf-8")
            with self.subTest(filename=filename), mock.patch.object(contribute, "github") as api:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = contribute.main(["submit", *self.args("update", "--file", filename),
                                            "--authorized", "--expected-id", "old"])
                self.assertEqual(1, code)
                self.assertIn("check_content_style" if filename == "README.md" else "invalid Python", output.getvalue())
                api.assert_not_called()

    def test_preview_drift_and_no_authorization_do_not_call_github(self):
        plan, changes = self.preview()
        with mock.patch.object(contribute, "github") as api:
            with self.assertRaises(ERROR):
                contribute.publish(plan, changes, plan["id"], False, self.repo)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                contribute.parser().parse_args(["submit", *self.args(), "--expected-id", plan["id"]])
            (self.local / "README.md").write_text("different\n", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = contribute.main(["submit", *self.args(), "--authorized", "--expected-id", plan["id"]])
            self.assertEqual(1, code)
            self.assertIn("preview changed", output.getvalue())
            api.assert_not_called()

    def test_pr_uses_commit_and_never_executes_candidate_code(self):
        target = self.repo / self.new.name
        target.mkdir()
        for p in self.new.iterdir():
            (target / p.name).write_bytes(p.read_bytes())
        (target / "tests").mkdir()
        (target / "tests" / "test_sample.py").write_text("raise RuntimeError('do not execute')\n", encoding="utf-8")
        self.commit()
        (target / "SKILL.md").write_text("ignored local edit", encoding="utf-8")
        checked = contribute.check_pr(self.repo, self.base)
        self.assertEqual("new", checked["kind"])
        self.assertEqual("new-example", checked["skill"])

    def test_pr_rejects_mixed_and_unsafe_changes(self):
        (self.original / "README.md").write_text("edit", encoding="utf-8")
        self.commit()
        self.assertEqual("update", contribute.check_pr(self.repo, self.base)["kind"])
        (self.original / "settings.json").write_text("{}", encoding="utf-8")
        self.commit()
        with self.assertRaisesRegex(ERROR, "unsafe"):
            contribute.check_pr(self.repo, self.base)
        (self.repo / "README.md").write_text("other", encoding="utf-8")
        self.commit()
        with self.assertRaisesRegex(ERROR, "one Skill"):
            contribute.check_pr(self.repo, self.base)

    def test_repository_documentation_is_not_a_skill(self):
        (self.repo / "README.md").write_text("standalone doc change", encoding="utf-8")
        self.commit()
        self.assertEqual("documentation_only", contribute.check_pr(self.repo, self.base)["status"])

    def test_documentation_pr_rejects_links_and_sensitive_content(self):
        # 用 Git 文件模式构造链接,覆盖没有创建符号链接权限的 Windows.
        blob = self.git("rev-parse", "HEAD:README.md")
        self.git("update-index", "--add", "--cacheinfo", f"120000,{blob},docs/link.md")
        self.git("commit", "-q", "-m", "linked document")
        with self.assertRaisesRegex(ERROR, "regular documentation file"):
            contribute.check_pr(self.repo, self.base)
        (self.repo / "README.md").write_text("/home/" + "sample/data", encoding="utf-8")
        self.commit()
        with self.assertRaisesRegex(ERROR, "possible secret"):
            contribute.check_pr(self.repo, self.base)

    def test_fork_create_submit_and_repeat_without_writes(self):
        plan, changes = self.preview("new", "--file", "SKILL.md", "--file", "README.md")
        server = GitHubFixture(self.repo, self.base, has_fork=False)
        with mock.patch.object(contribute, "github", server), mock.patch.object(contribute.time, "sleep"):
            result = contribute.publish(plan, changes, plan["id"], True, self.repo)
            self.assertEqual("submitted", result["status"])
            self.assertEqual("main", server.pull["base"]["ref"])
            self.assertEqual([f"repos/{REPO}/forks", f"repos/{FORK}/git/trees", f"repos/{FORK}/git/commits",
                              f"repos/{FORK}/git/refs", f"repos/{REPO}/pulls"], [ep for ep, _ in server.writes])
            self.assertEqual(changes, server.writes[1][1]["tree"])
            self.assertEqual("base-tree", server.writes[1][1]["base_tree"])
            self.assertEqual([self.base], server.writes[2][1]["parents"])
            self.assertEqual(f"123+{ACCOUNT}@users.noreply.github.com", server.writes[2][1]["author"]["email"])
            self.assertEqual(f"refs/heads/{plan['branch']}", server.writes[3][1]["ref"])
            self.assertFalse(server.writes[4][1]["maintainer_can_modify"])
            self.assertNotIn(str(self.temp), json.dumps(server.writes))
            repeated = contribute.publish(plan, changes, plan["id"], True, self.repo)
            self.assertEqual("existing", repeated["status"])
            self.assertEqual(result["url"], repeated["url"])
            server.pull["state"] = "closed"
            self.assertEqual("closed", contribute.publish(plan, changes, plan["id"], True, self.repo)["state"])
            self.assertEqual(5, len(server.writes))
            server.entries["other/file.txt"] = ("100644", "b" * 40)
            with self.assertRaisesRegex(ERROR, "files differ"):
                contribute.publish(plan, changes, plan["id"], True, self.repo)
            self.assertEqual(5, len(server.writes))

    def test_binary_asset_is_bound_to_the_preview_and_only_sent_after_approval(self):
        payload = b"\x89PNG\r\n\x1a\n\x00fixture"
        (self.local / "assets").mkdir()
        path = self.local / "assets" / "sample.png"
        path.write_bytes(payload)
        args = ("update", "--file", "assets/sample.png")
        plan, changes = self.preview(*args)
        self.assertEqual({"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
                         plan["assets"]["assets/sample.png"])
        encoded = base64.b64encode(payload).decode("ascii")
        self.assertNotIn(encoded, json.dumps(plan))
        server = GitHubFixture(self.repo, self.base)
        with mock.patch.object(contribute, "github", server):
            path.write_bytes(payload + b"changed")
            with self.assertRaisesRegex(ERROR, "preview changed"):
                contribute.publish(*self.preview(*args), plan["id"], True, self.repo)
            self.assertEqual([], server.writes)
            path.write_bytes(payload)
            result = contribute.publish(plan, changes, plan["id"], True, self.repo)
            self.assertEqual("submitted", result["status"])
            self.assertEqual({"encoding": "base64", "content": encoded}, server.writes[0][1])
            self.assertNotIn("base64", server.writes[1][1]["tree"][0])
            self.assertEqual("existing", contribute.publish(plan, changes, plan["id"], True, self.repo)["status"])
        path.write_bytes(payload + b" ghp_" + b"X" * 30)
        with self.assertRaisesRegex(ERROR, "possible secret"):
            self.preview(*args)

    def test_interrupted_after_branch_creation_can_resume_without_overwriting(self):
        plan, changes = self.preview()
        server = GitHubFixture(self.repo, self.base)
        server.fail_pull = True
        with mock.patch.object(contribute, "github", server):
            with self.assertRaisesRegex(ERROR, "interrupted"):
                contribute.publish(plan, changes, plan["id"], True, self.repo)
            self.assertIsNotNone(server.commit)
            server.fail_pull = False
            result = contribute.publish(plan, changes, plan["id"], True, self.repo)
        self.assertEqual("submitted", result["status"])
        self.assertEqual(1, sum(ep.endswith("/refs") for ep, _ in server.writes))
        self.assertEqual(1, sum(ep.endswith("/commits") for ep, _ in server.writes))

    def test_foreign_account_fork_and_stale_base_are_rejected(self):
        plan, changes = self.preview()
        for attr, value in (("login", "other"), ("parent", "another/repo"), ("main", "b" * 40)):
            server = GitHubFixture(self.repo, self.base)
            setattr(server, attr, value)
            with self.subTest(attr=attr), mock.patch.object(contribute, "github", server):
                with self.assertRaises(ERROR):
                    contribute.publish(plan, changes, plan["id"], True, self.repo)
                self.assertEqual([], server.writes)

    def test_existing_branch_with_different_commit_is_not_updated(self):
        plan, changes = self.preview()
        server = GitHubFixture(self.repo, self.base)
        server.commit = {"tree": {"sha": "tree"}, "parents": [{"sha": self.base}], "message": plan["title"]}
        with mock.patch.object(contribute, "github", server), self.assertRaisesRegex(ERROR, "conflict"):
            contribute.publish(plan, changes, plan["id"], True, self.repo)
        self.assertIsNone(server.pull)
        self.assertEqual([], server.writes)

    def test_new_commit_must_match_the_approved_tree_before_creating_a_ref(self):
        plan, changes = self.preview()
        server = GitHubFixture(self.repo, self.base)
        server.entries["unexpected.txt"] = ("100644", "0" * 40)
        with mock.patch.object(contribute, "github", server), self.assertRaisesRegex(ERROR, "files differ"):
            contribute.publish(plan, changes, plan["id"], True, self.repo)
        self.assertEqual([f"repos/{FORK}/git/trees", f"repos/{FORK}/git/commits"], [e for e, _ in server.writes])
        self.assertIsNone(server.pull)


    def test_gh_sends_body_via_stdin_and_does_not_echo_remote_errors(self):
        for body in (b"null", b"malformed", b"[]"):
            response = subprocess.CompletedProcess([], 0, body, b"")
            with mock.patch.object(subprocess, "run", return_value=response), self.assertRaises(ERROR):
                contribute.github("repos/example", missing_ok=True)
        response = subprocess.CompletedProcess([], 0, b'{"ok":true}', b"")
        with mock.patch.object(subprocess, "run", return_value=response) as run:
            self.assertTrue(contribute.github("repos/example", {"body": "sample text"})["ok"])
            self.assertEqual(["gh", "api", "--hostname", "github.com", "--method", "POST",
                              "repos/example", "--input", "-"], run.call_args.args[0])
            self.assertEqual({"body": "sample text"}, json.loads(run.call_args.kwargs["input"]))
        response = subprocess.CompletedProcess([], 1, b"do-not-echo", b"secret data (HTTP 403)")
        with mock.patch.object(subprocess, "run", return_value=response):
            with self.assertRaises(ERROR) as exc:
                contribute.github("repos/example", missing_ok=True)
        self.assertNotIn("secret", str(exc.exception))
        self.assertNotIn("do-not-echo", str(exc.exception))


class GitHubFixture:
    """模拟 GitHub API 的公开 fork,单分支提交和 PR. 不调用网络或真实凭据."""

    def __init__(self, repo, base, has_fork=True):
        self.repo = repo
        self.entries = contribute.file_index(repo, base)
        self.main = base
        self.login = ACCOUNT
        self.parent = REPO
        self.has_fork = has_fork
        self.fail_pull = False
        self.writes = []
        self.commit = None
        self.pull = None

    def __call__(self, endpoint, payload=None, *, missing_ok=False):
        if payload is not None:
            self.writes.append((endpoint, payload))
        upstream, fork = f"repos/{REPO}", f"repos/{FORK}"
        if endpoint == "user":
            return {"login": self.login, "id": 123}
        if endpoint.startswith(upstream + "/pulls?"):
            return [] if self.pull is None else [self.pull]
        if endpoint == upstream + "/git/ref/heads/main":
            return {"object": {"sha": self.main}}
        if endpoint.startswith(upstream + "/git/commits/"):
            return {"tree": {"sha": "base-tree"}}
        if endpoint == upstream + "/forks":
            self.has_fork = True
            return {"full_name": FORK}
        if endpoint == fork:
            if not self.has_fork and missing_ok:
                return None
            return {"full_name": FORK, "parent": {"full_name": self.parent}, "fork": True, "private": False}
        if endpoint == fork + "/git/blobs":
            data = base64.b64decode(payload["content"])
            return {"sha": contribute.git(self.repo, "hash-object", "--stdin", data=data).decode().strip()}
        if endpoint == fork + "/git/trees/tree?recursive=1":
            return {"truncated": False, "tree": [
                {"path": p, "mode": mode, "sha": sha, "type": "blob"} for p, (mode, sha) in self.entries.items()
            ]}
        if endpoint == fork + "/git/trees":
            for item in payload["tree"]:
                if "content" in item:
                    oid = contribute.git(self.repo, "hash-object", "--stdin", data=item["content"].encode())
                    self.entries[item["path"]] = (item["mode"], oid.decode().strip())
                elif item["sha"] is not None:
                    self.entries[item["path"]] = (item["mode"], item["sha"])
                else:
                    del self.entries[item["path"]]
            return {"sha": "tree"}
        if endpoint == fork + "/git/commits":
            self.commit = {"message": payload["message"], "parents": [{"sha": payload["parents"][0]}],
                           "tree": {"sha": payload["tree"]}}
            return {"sha": "commit"}
        if endpoint == fork + "/git/refs":
            return {"ref": payload["ref"]}
        if endpoint.startswith(fork + "/git/ref/heads/"):
            if missing_ok and self.commit is None:
                return None
            return {"object": {"sha": "commit"}}
        if endpoint == fork + "/git/commits/commit":
            return self.commit
        if endpoint == upstream + "/pulls":
            if self.fail_pull:
                raise ERROR("interrupted")
            self.pull = {"state": "open", "html_url": "https://example.invalid/pull/1",
                         "head": {"sha": "commit", "ref": payload["head"].split(":")[1], "repo": {"full_name": FORK}},
                         "base": {"repo": {"full_name": REPO}, "ref": payload["base"]}}
            return self.pull
        raise AssertionError(endpoint)


if __name__ == "__main__":
    unittest.main()
