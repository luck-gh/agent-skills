"""`new-skills` 通用 skill 验证与自有工具回归测试."""

from __future__ import annotations

import importlib.util
import contextlib
import io
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def write_skill(root: Path, name: str = "sample-skill") -> Path:
    skill = root / name
    (skill / "agents").mkdir(parents=True)
    (skill / "references").mkdir()
    (skill / "scripts").mkdir()
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Test skill.\n---\n\n"
        "# Test\n\n[Rules](references/rules.md), [check](scripts/check.py), "
        "and example `[Text](target)`.\n",
        encoding="utf-8",
    )
    (skill / "references" / "rules.md").write_text("# Rules\n", encoding="utf-8")
    (skill / "scripts" / "check.py").write_text("VALUE = 1\n", encoding="utf-8")
    (skill / "agents" / "openai.yaml").write_text(
        "interface:\n"
        '  display_name: "Sample"\n'
        '  short_description: "Validate a standalone sample skill"\n'
        f'  default_prompt: "Use ${name} for this sample."\n',
        encoding="utf-8",
    )
    return skill


class SkillValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validator = load(SKILL_ROOT / "scripts" / "validate_skill.py", "local_validator")

    def test_valid_skill_and_optional_settings_contract(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            skill = write_skill(Path(temporary))
            (skill / "settings.example.json").write_text(
                '{\n  "root": "D:/example"\n}\n', encoding="utf-8"
            )
            (skill / ".gitignore").write_text("/settings.json\n", encoding="utf-8")
            payload = self.validator.validate_skills([str(skill)])
        self.assertEqual("ok", payload["status"], payload["issues"])
        self.assertEqual([], payload["issues"])

    def test_project_skill_create_and_edit_ignore_global_settings(self) -> None:
        """显式项目实体可原地验收,相邻全局设置与同名系统实体保持原样."""
        with tempfile.TemporaryDirectory(prefix="project-skill-") as temporary:
            root = Path(temporary)
            global_root = root / "system-skills"
            usage = root / "discovery"
            usage.mkdir()
            system_skill = write_skill(global_root)
            settings = root / "lifecycle" / "settings.json"
            settings.parent.mkdir()
            settings.write_text(json.dumps({
                "physical_root": str(global_root), "usage_root": str(usage),
            }, indent=2) + "\n", encoding="utf-8")
            protected = {
                path: path.read_bytes()
                for path in [settings, *system_skill.rglob("*")] if path.is_file()
            }
            project_skill = write_skill(root / "project" / "skills")
            readme = project_skill / "README.md"
            readme.write_text("# Usage\n[Entry](SKILL.md)\n", encoding="utf-8")
            sentinel = project_skill / "user-notes.txt"
            sentinel.write_bytes(b"existing user work\n")
            for edit in (False, True):
                if edit:
                    with (project_skill / "SKILL.md").open("a", encoding="utf-8") as output:
                        output.write("\nReport missing input before analysis.\n")
                payload = self.validator.validate_skills([str(project_skill)])
                self.assertEqual("ok", payload["status"], payload["issues"])
                self.assertEqual(b"existing user work\n", sentinel.read_bytes())
                self.assertEqual([], list(usage.iterdir()))
                self.assertEqual(protected, {path: path.read_bytes() for path in protected})

    def test_project_input_is_explicit_and_skill_runs_after_isolated_copy(self) -> None:
        """项目文件通过参数输入,复制后的 Skill 无需父目录实现或内嵌项目事实."""
        with tempfile.TemporaryDirectory(prefix="project-input-") as temporary:
            root = Path(temporary)
            skill = write_skill(root / "project" / "skills")
            script = skill / "scripts" / "check.py"
            script.write_text(
                '"""读取显式传入的日志,用于隔离输入契约验收."""\n'
                "import sys\nfrom pathlib import Path\n"
                "print(Path(sys.argv[1]).read_text(encoding='utf-8').strip())\n",
                encoding="utf-8",
            )
            source = root / "project" / "build.log"
            source.write_text("fixture build fact\n", encoding="utf-8")
            isolated = root / "standalone" / skill.name
            shutil.copytree(skill, isolated)
            self.assertEqual([], self.validator.validate_skill(isolated))
            self.assertFalse(any(
                b"fixture build fact" in path.read_bytes()
                for path in isolated.rglob("*") if path.is_file()
            ))
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-B",
                 str(isolated / "scripts" / "check.py"), str(source)],
                cwd=isolated, capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual((0, "fixture build fact"),
                             (result.returncode, result.stdout.strip()), result.stderr)

    def test_frontmatter_links_and_openai_metadata_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            skill = write_skill(Path(temporary))
            (skill / "SKILL.md").write_text(
                "---\nname: wrong-name\ndescription: Test skill.\n---\n\n"
                "[Missing](references/missing.md)\n",
                encoding="utf-8",
            )
            (skill / "agents" / "openai.yaml").write_text(
                "interface:\n  display_name: Sample\n  short_description: Sample\n"
                "  default_prompt: Missing invocation.\n",
                encoding="utf-8",
            )
            codes = {
                item["code"] for item in self.validator.validate_skill(skill)
            }
        self.assertTrue(
            {
                "skill-name-mismatch",
                "missing-resource",
                "invalid-openai-prompt",
            }.issubset(codes)
        )

    def test_readme_links_are_checked_but_do_not_declare_runtime_resources(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-readme-") as temporary:
            skill = write_skill(Path(temporary))
            readme = skill / "README.md"
            readme.write_text("# Usage\n[Entry](SKILL.md)\n", encoding="utf-8")
            self.assertEqual([], self.validator.validate_skill(skill))
            readme.write_text(
                "# Usage\n[Missing](missing.md)\n[Outside](../outside.md)\n"
                "[Extra](references/extra.md)\n", encoding="utf-8"
            )
            (skill / "references" / "extra.md").write_text("# Extra\n", encoding="utf-8")
            issues = self.validator.validate_skill(skill)
            self.assertTrue({"missing-resource", "resource-escape", "undeclared-resource"}.issubset(
                {issue["code"] for issue in issues}
            ))
            self.assertEqual("README.md", next(
                issue["path"] for issue in issues if issue["code"] == "missing-resource"
            ))

    def test_all_agent_yaml_is_parsed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            skill = write_skill(Path(temporary))
            (skill / "agents" / "runtime.yml").write_text(
                "runtime: [\n", encoding="utf-8"
            )
            issues = self.validator.validate_skill(skill)
        self.assertIn(
            ("agents/runtime.yml", "invalid-yaml"),
            {(item["path"], item["code"]) for item in issues},
        )

    def test_openai_icons_are_resolved_from_skill_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            skill = write_skill(Path(temporary))
            (skill / "assets").mkdir()
            (skill / "assets" / "small.svg").write_text("<svg/>\n", encoding="utf-8")
            (skill / "assets" / "large.svg").write_text("<svg/>\n", encoding="utf-8")
            metadata = (
                "interface:\n"
                '  display_name: "Sample"\n'
                '  short_description: "Validate a standalone sample skill"\n'
                '  default_prompt: "Use $sample-skill for this sample."\n'
                '  icon_small: "./assets/small.svg"\n'
                '  icon_large: "./assets/large.svg"\n'
            )
            (skill / "agents" / "openai.yaml").write_text(metadata, encoding="utf-8")
            valid_issues = self.validator.validate_skill(skill)
            (skill / "assets" / "large.svg").unlink()
            missing_issues = self.validator.validate_skill(skill)
        self.assertEqual([], valid_issues)
        self.assertIn(
            ("agents/openai.yaml", "missing-resource", "missing resource: assets/large.svg"),
            {
                (item["path"], item["code"], item["message"])
                for item in missing_issues
            },
        )

    def test_references_and_public_scripts_require_direct_markdown_links(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            root = Path(temporary)
            skill = write_skill(root)
            (skill / "references" / "extra.md").write_text(
                "# Extra\n", encoding="utf-8"
            )
            (skill / "scripts" / "extra.py").write_text(
                "VALUE = 2\n", encoding="utf-8"
            )
            issues = self.validator.validate_skill(skill)
            commands_only = write_skill(root, "commands-only")
            (commands_only / "SKILL.md").write_text(
                "---\nname: commands-only\ndescription: Test skill.\n---\n\n"
                "# Test\n\n[Rules](references/rules.md).\n\n"
                "`python -X utf8 -B scripts/check.py --json target`\n\n"
                "```text\npython scripts/check.py --json target\n```\n",
                encoding="utf-8",
            )
            command_issues = self.validator.validate_skill(commands_only)
            linked = write_skill(root, "linked-script")
            (linked / "SKILL.md").write_text(
                "---\nname: linked-script\ndescription: Test skill.\n---\n\n"
                "# Test\n\n[Rules](references/rules.md).\n\n"
                "Run [the validator](scripts/check.py) with the required arguments.\n\n"
                "```text\npython scripts/check.py --json target\n```\n",
                encoding="utf-8",
            )
            linked_issues = self.validator.validate_skill(linked)
        undeclared = {
            item["path"]
            for item in issues
            if item["code"] == "undeclared-resource"
        }
        self.assertEqual(
            {"references/extra.md", "scripts/extra.py"},
            undeclared,
        )
        self.assertIn(
            ("scripts/check.py", "undeclared-resource"),
            {(item["path"], item["code"]) for item in command_issues},
        )
        self.assertEqual([], linked_issues)

    def test_duplicate_skill_names_from_distinct_directories_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            root = Path(temporary)
            first = write_skill(root / "first", "same-skill")
            second = write_skill(root / "second", "same-skill")
            with self.assertRaisesRegex(
                self.validator.ValidationInputError,
                "duplicate physical skill name",
            ):
                self.validator.validate_skills([str(first), str(second)])

    def test_settings_are_pretty_ignored_and_schema_bounded(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            skill = write_skill(Path(temporary))
            (skill / "settings.example.json").write_text(
                '{"root":"D:/example"}', encoding="utf-8"
            )
            (skill / "settings.json").write_text(
                '{\n  "other": "D:/local"\n}\n', encoding="utf-8"
            )
            codes = {
                item["code"] for item in self.validator.validate_skill(skill)
            }
        self.assertEqual(
            {"invalid-settings-json", "settings-not-ignored", "unknown-settings-field"},
            codes,
        )

    def test_private_values_stay_in_settings_and_do_not_appear_in_errors(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-privacy-") as temporary:
            skill = write_skill(Path(temporary))
            marker = "synthetic-customer"
            actual = {"root": "E:" + "/workspace/" + marker, "env": {"APP_HOST": marker}}
            sample = {"root": "<project-root>", "env": {"APP_HOST": "<host>"}}
            (skill / ".gitignore").write_text("/settings.json\n", encoding="utf-8")
            local = skill / "settings.json"
            local.write_text(json.dumps(actual, indent=2) + "\n", encoding="utf-8")
            before = local.read_bytes()
            example = skill / "settings.example.json"
            for field in actual:
                example.write_text(json.dumps({**sample, field: actual[field]}, indent=2) + "\n", encoding="utf-8")
                issues = self.validator.validate_skill(skill)
                self.assertTrue(any(i["path"] == example.name for i in issues))
                self.assertNotIn(marker, json.dumps(issues))
            example.write_text(json.dumps(sample, indent=2) + "\n", encoding="utf-8")
            self.assertEqual([], self.validator.validate_skill(skill))
            self.assertEqual(before, local.read_bytes())
            (skill / ".gitignore").write_text("/settings.json\n!/settings.json\n", encoding="utf-8")
            self.assertIn("settings-not-ignored", {i["code"] for i in self.validator.validate_skill(skill)})

    def test_creation_checks_examples_code_metadata_and_env_without_echoing_values(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-privacy-") as temporary:
            skill = write_skill(Path(temporary))
            readme = skill / "README.md"
            readme.write_text("Use $env:APP_TOKEN, " + "export APP_HOST=" + "'${HOST}' or <host>.\n"
                              "Use assets/icon.svg. Regex " + r"\\u0000-\\u001f\\u007f", encoding="utf-8")
            self.assertEqual([], self.validator.validate_skill(skill))
            marker = "synthetic-private"
            for relative, data in (
                ("SKILL.md", "E:" + "\\Workspace\\" + marker),
                ("README.md", "$env:APP_HOST" + " = '" + marker + "'"),
                ("agents/openai.yaml", "/Users/" + marker + "/work"),
                ("references/rules.md", "export CLIENT_NAME=" + marker),
                ("scripts/check.py", "os.environ['APP_HOST']" + " = '" + marker + "'"),
                (".env.local", marker),
                ("settings.json.bak", marker),
            ):
                with self.subTest(relative=relative):
                    path = skill / relative
                    before = path.read_bytes() if path.exists() else None
                    path.write_text(data, encoding="utf-8")
                    issues = self.validator.validate_skill(skill)
                    self.assertTrue(any(i["path"] == relative and i["code"] in
                                        {"private-content", "local-only-file"} for i in issues), issues)
                    self.assertNotIn(marker, json.dumps(issues))
                    if before is None:
                        path.unlink()
                    else:
                        path.write_bytes(before)

    def test_runtime_python_is_compiled_without_execution_or_dev_dependency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            skill = write_skill(Path(temporary))
            (skill / "scripts" / "check.py").write_text(
                'TARGET = "_dev"\nif True print("never")\n', encoding="utf-8"
            )
            codes = {
                item["code"] for item in self.validator.validate_skill(skill)
            }
        self.assertEqual({"external-runtime-dependency", "python-syntax-error"}, codes)

    def test_parent_path_literal_is_a_hidden_runtime_dependency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="skill-validator-") as temporary:
            root = Path(temporary)
            skill = write_skill(root)
            (skill / "scripts" / "check.py").write_text(
                'raise RuntimeError("must not execute")\nTARGET = "../sibling/tool.py"\n',
                encoding="utf-8",
            )
            codes = {
                item["code"] for item in self.validator.validate_skill(skill)
            }
            safe = write_skill(root, "path-validator")
            (safe / "scripts" / "check.py").write_text(
                'FORBIDDEN_SEGMENTS = {"_dev", ".."}\n',
                encoding="utf-8",
            )
            safe_codes = {
                item["code"] for item in self.validator.validate_skill(safe)
            }
        self.assertEqual({"external-runtime-dependency"}, codes)
        self.assertEqual(set(), safe_codes)

    def test_new_skills_validates_after_isolated_copy(self) -> None:
        with tempfile.TemporaryDirectory(prefix="new-skills-isolated-") as temporary:
            isolated = Path(temporary) / "new-skills"
            shutil.copytree(
                SKILL_ROOT,
                isolated,
                ignore=shutil.ignore_patterns("settings.json", "__pycache__", "*.pyc"),
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    str(isolated / "scripts" / "validate_skill.py"),
                    "--json",
                    str(isolated),
                ],
                cwd=temporary,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            payload = json.loads(result.stdout)
            dependency = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    "-c",
                    "import importlib.metadata as m; print(m.version('PyYAML'))",
                ],
                cwd=temporary,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertTrue((isolated / "settings.example.json").is_file())
            self.assertTrue((isolated / ".gitignore").is_file())
            self.assertFalse((isolated / "settings.json").exists())
            self.assertFalse(any(isolated.rglob("*.pyc")))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual((0, "6.0.2"), (dependency.returncode, dependency.stdout.strip()))
        self.assertEqual(("ok", []), (payload["status"], payload["issues"]), payload)


class NewSkillsToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.entry = load(SKILL_ROOT / "scripts" / "ensure_skill_entry.py", "local_entry")
        cls.style = load(SKILL_ROOT / "scripts" / "check_content_style.py", "local_style")

    def test_entry_inspection_is_read_only_and_creation_is_no_clobber(self) -> None:
        with tempfile.TemporaryDirectory(prefix="entry-tool-") as temporary:
            root = Path(temporary)
            physical = root / "entry-skill"
            entries = root / "entries"
            physical.mkdir()
            entries.mkdir()
            entry = entries / "entry-skill"
            self.assertEqual("absent", self.entry.probe_entry(physical, entry).kind)
            entry.mkdir()
            (entry / "sentinel").write_text("external", encoding="utf-8")
            with self.assertRaisesRegex(self.entry.CheckError, "entry conflict"):
                self.entry.inspect(physical, entry)
            self.assertEqual("external", (entry / "sentinel").read_text(encoding="utf-8"))
        with mock.patch.object(self.entry.os, "symlink") as symlink:
            physical, entry = Path("/physical"), Path("/entries/skill")
            self.entry.create_and_publish_posix_entry(physical, entry)
        symlink.assert_called_once_with(str(physical), str(entry), target_is_directory=True)

    def test_system_install_inspect_and_authorized_creation_dispatch(self) -> None:
        """系统级显式目标继续走 inspect/ensure,仅模拟创建原语,不建立真实链接."""
        with tempfile.TemporaryDirectory(prefix="system-entry-") as temporary:
            root = Path(temporary)
            physical = write_skill(root / "system-skills")
            usage = root / "discovery"
            usage.mkdir()
            entry = usage / physical.name
            arguments = ["--physical-dir", str(physical), "--entry-dir", str(entry)]
            with mock.patch.object(self.entry, "create_entry", return_value="simulated") as create:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(0, self.entry.main(["inspect", *arguments]))
                    create.assert_not_called()
                    self.assertEqual(0, self.entry.main(["ensure", *arguments, "--authorized"]))
                create.assert_called_once_with(physical.resolve(), entry)
            self.assertFalse(entry.exists())

    def test_personal_entry_creation_and_reuse(self) -> None:
        """隔离目录内实建一个入口,确认两种检查结果与回读内容."""
        with tempfile.TemporaryDirectory(prefix="personal-entry-") as temporary:
            root = Path(temporary)
            physical = write_skill(root / "source")
            entry = root / "usage" / physical.name
            entry.parent.mkdir()
            arguments = ["--physical-dir", str(physical), "--entry-dir", str(entry)]
            with contextlib.redirect_stdout(io.StringIO()) as before:
                self.assertEqual(0, self.entry.main(["inspect", *arguments]))
            self.assertIn("entry is absent", before.getvalue())
            self.assertEqual([], list(entry.parent.iterdir()))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, self.entry.main(["ensure", *arguments, "--authorized"]))
            identity = entry.lstat()
            self.assertTrue(entry.is_junction() if sys.platform == "win32" else entry.is_symlink())
            self.assertEqual(physical.resolve(strict=True), entry.resolve(strict=True))
            with contextlib.redirect_stdout(io.StringIO()) as after:
                self.assertEqual(0, self.entry.main(["inspect", *arguments]))
            self.assertRegex(after.getvalue(), r"exact-(junction|symlink)")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, self.entry.main(["ensure", *arguments, "--authorized"]))
            self.assertEqual(identity.st_ino, entry.lstat().st_ino)
            for relative in ("SKILL.md", "agents/openai.yaml"):
                self.assertEqual((physical / relative).read_bytes(), (entry / relative).read_bytes())

    def test_inaccessible_paths_are_not_absent(self) -> None:
        """拒绝访问不能被报告为可新建的空位."""
        physical = Path("source/sample-skill")
        entry = Path("usage/sample-skill")
        with mock.patch.object(self.entry.os, "lstat", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                self.entry.probe_entry(physical, entry)
            with self.assertRaises(PermissionError):
                self.entry._physical_directory(physical)

    def test_project_entry_without_promotion_authorization_cannot_be_created(self) -> None:
        """工具授权门拒绝无 --authorized 的调用,不模拟 Agent 的作用域决策."""
        with tempfile.TemporaryDirectory(prefix="project-no-promotion-") as temporary:
            root = Path(temporary)
            physical = write_skill(root / "project" / "skills")
            usage = root / "discovery"
            usage.mkdir()
            before = {path: path.read_bytes() for path in physical.rglob("*") if path.is_file()}
            with mock.patch.object(self.entry, "create_entry") as create:
                with contextlib.redirect_stderr(io.StringIO()) as errors:
                    result = self.entry.main([
                        "ensure", "--physical-dir", str(physical),
                        "--entry-dir", str(usage / physical.name),
                    ])
                self.assertEqual(2, result)
                self.assertIn("ensure requires --authorized", errors.getvalue())
                create.assert_not_called()
            self.assertEqual([], list(usage.iterdir()))
            self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_discovery_rejects_symlink_physical_dir_before_resolve_or_create(self) -> None:
        fake_info = mock.Mock(st_mode=stat.S_IFLNK, st_file_attributes=0)
        self._assert_linked_physical_dir_fails_closed(fake_info)

    def test_discovery_rejects_reparse_physical_dir_before_resolve_or_create(self) -> None:
        fake_info = mock.Mock(st_mode=stat.S_IFDIR, st_file_attributes=self.entry.REPARSE_POINT)
        self._assert_linked_physical_dir_fails_closed(fake_info)

    def _assert_linked_physical_dir_fails_closed(self, fake_info) -> None:
        physical = Path("entry-skill")
        entry = Path("entries") / "entry-skill"
        for action, authorized in (("inspect", False), ("ensure", True)):
            arguments = [
                action,
                "--physical-dir",
                str(physical),
                "--entry-dir",
                str(entry),
            ]
            if authorized:
                arguments.append("--authorized")
            with mock.patch.object(self.entry.os, "lstat", return_value=fake_info), mock.patch.object(
                self.entry.Path,
                "resolve",
                side_effect=AssertionError("resolve must not run"),
            ), mock.patch.object(
                self.entry,
                "create_entry",
                side_effect=AssertionError("entry must not be created"),
            ), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(2, self.entry.main(arguments))
            self.assertFalse(entry.exists())

    def test_content_style_reports_locations_and_respects_exclusions(self) -> None:
        with tempfile.TemporaryDirectory(prefix="style-") as temporary:
            root = Path(temporary)
            failing = write_skill(root, "failing-skill")
            (failing / "SKILL.md").write_text(
                "---\nname: failing-skill\ndescription: Test skill.\n---\n\n# Test\n中文，正文.\n",
                encoding="utf-8",
            )
            payload = self.style.check_skills([str(failing)])
            self.assertEqual("，", payload["violations"][0]["offending_character"])
            passing = write_skill(root, "passing-skill")
            (passing / "SKILL.md").write_text(
                "---\nname: passing-skill\ndescription: Test skill.\n---\n\n# Test\n"
                "中文,正文.\n`inline，code`\n> 外部引用，原文\n"
                "```text\n代码，示例\n```\n",
                encoding="utf-8",
            )
            payload = self.style.check_skills([str(passing)])
            self.assertEqual([], payload["violations"])

    def test_content_style_scans_agent_metadata(self) -> None:
        with tempfile.TemporaryDirectory(prefix="style-agent-") as temporary:
            skill = write_skill(Path(temporary), "metadata-skill")
            (skill / "agents" / "runtime.yml").write_text(
                'interface:\n  display_name: "界面，文本"\n', encoding="utf-8"
            )
            payload = self.style.check_skills([str(skill)])
        self.assertEqual("agents/runtime.yml", payload["violations"][0]["relative_path"])

    def test_content_style_checks_readme_without_changing_examples(self) -> None:
        with tempfile.TemporaryDirectory(prefix="style-readme-") as temporary:
            skill = write_skill(Path(temporary))
            readme = skill / "README.md"
            original = "# 使用\n正文，说明.\n```text\n用户，示例\n```\n> 原文，引用\n"
            readme.write_text(original, encoding="utf-8")
            payload = self.style.check_skills([str(skill)])
            self.assertEqual(1, len(payload["violations"]))
            self.assertEqual("README.md", payload["violations"][0]["relative_path"])
            self.assertEqual(original, readme.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
