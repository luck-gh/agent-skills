"""`new-skills` 更新检查,覆盖保护和回滚行为回归测试."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from pathlib import Path
from unittest import mock
from urllib.error import URLError


SKILL_ROOT = Path(__file__).resolve().parents[1]


def load_updater():
    path = SKILL_ROOT / "scripts" / "manage_updates.py"
    spec = importlib.util.spec_from_file_location("manage_updates_tested", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class Response:
    def __init__(self, payload: dict[str, object]) -> None:
        self.data = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self) -> bytes:
        return self.data


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.updater = load_updater()

    def setUp(self) -> None:
        # 测试只允许访问临时用户的安装记录.
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": ""}))

    def _skill(self, root: Path, name: str, text: str, *, settings: bytes | None = None) -> Path:
        skill = root / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(text, encoding="utf-8")
        if settings is not None:
            (skill / "settings.json").write_bytes(settings)
        return skill

    def _manifest(self, root: Path, names: list[str], snapshot: str = "snapshot-2") -> dict[str, object]:
        return {
            "schema_version": 1,
            "repository": "luck-gh/agent-skills",
            "snapshot_id": snapshot,
            "skills": {
                name: {
                    "path": name,
                    "content_sha256": self.updater.content_hash(root / name),
                    "files": [],
                }
                for name in names
            },
        }

    @staticmethod
    def _locks(*names: str) -> dict[str, object]:
        return {
            name: {
                "sourceType": "github",
                "source": "luck-gh/agent-skills",
                "skillPath": f"{name}/SKILL.md",
            }
            for name in names
        }

    def _public_fixture(self, base: Path):
        physical = base / ".agents" / "skills"
        physical.mkdir(parents=True)
        self._skill(physical, "alpha", "installed")
        self._write_lock(physical, self._locks("alpha"))
        manifest = self._manifest(physical, ["alpha"])
        opener = mock.Mock(side_effect=lambda *_args, **_kwargs: Response(manifest))
        manager = self.updater.UpdateManager(
            SKILL_ROOT, state_file=base / "state.json", manifest_opener=opener,
        )
        return manager, physical, manifest, opener

    @staticmethod
    def _write_lock(physical: Path, entries: dict[str, object]) -> None:
        lock_path = physical.parent / ".skill-lock.json"
        lock_path.write_text(json.dumps({"version": 3, "skills": entries}), encoding="utf-8")

    def _check(self, manager, physical, *, usage=None, force=False, automatic=False):
        with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent), mock.patch.object(
            self.updater, "load_settings", return_value=(physical, usage or physical)
        ), mock.patch.object(self.updater, "_git_root", return_value=None):
            return manager.check(force=force, automatic=automatic)

    def test_ttl_preserves_result_and_refreshes_at_exactly_24_hours(self) -> None:
        now = datetime(2026, 8, 27, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            manager.now = lambda: now
            initial = self._check(manager, physical)
            self.assertFalse(initial["cached"])
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            manager.now = lambda: now + timedelta(hours=24) - timedelta(microseconds=1)
            cached = self._check(manager, physical)
            self.assertTrue(cached["cached"])
            self.assertEqual(initial["checked_at"], cached["checked_at"])
            self.assertEqual(initial["updates"], cached["updates"])
            self.assertEqual(1, opener.call_count)
            manager.now = lambda: now + timedelta(hours=24)
            fresh = self._check(manager, physical)
            self.assertFalse(fresh["cached"])
            self.assertEqual(["alpha"], fresh["updates"])
            self.assertEqual("ask", fresh["notification"])
            again = self._check(manager, physical)
            self.assertTrue(again["cached"])
            self.assertEqual(["alpha"], again["updates"])
            self.assertEqual("none", again["notification"])
            self.assertFalse(self._check(manager, physical, force=True)["cached"])
            self.assertEqual(3, opener.call_count)

    def test_content_hash_orders_relative_posix_strings(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            root = Path(temporary)
            (root / "a").mkdir()
            for name in ("a/note.md", "a.md", "Z.md"):
                (root / name).write_bytes(name.encode("ascii"))
            # 规范顺序是 Z.md, a.md, a/note.md. 每个文件的内容是其相对路径字节.
            self.assertEqual(
                "ae5e69e8d22df27a83f7a235942f9f6dff7cea9a2e998410545b3ed2ea002a63",
                self.updater.content_hash(root),
            )

    def test_content_hash_ignores_local_runtime_directories(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            skill = self._skill(Path(temporary), "alpha", "stable")
            baseline = self.updater.content_hash(skill)
            local = skill / "tools" / "local"
            local.mkdir(parents=True)
            (local / "state.json").write_text("local\n", encoding="utf-8")
            output = skill / "test-output"
            output.mkdir()
            (output / "result.json").write_text("generated\n", encoding="utf-8")
            self.assertEqual(baseline, self.updater.content_hash(skill))

    def test_automatic_cache_does_not_run_git_hash_lock_network_or_write_state(self) -> None:
        for mode in ("public", "git"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
                manager, physical, _manifest, opener = self._public_fixture(Path(temporary))
                now = datetime(2026, 11, 6, tzinfo=timezone.utc)
                manager.now = lambda: now
                first = self._check(manager, physical)
                if mode == "git":
                    state = self.updater.load_state(manager.state_file)
                    state["cache_context"]["mode"] = "git"
                    state["check_result"] = {
                        "schema_version": 1, "mode": "git", "status": "update_available",
                        "update_id": "remote", "dirty": False, "changed_paths": ["alpha/SKILL.md"],
                    }
                    self.updater.save_state(manager.state_file, state)
                before = manager.state_file.read_bytes()
                opener.reset_mock()
                opener.side_effect = AssertionError("cached checks must not use the network")
                with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent), \
                    mock.patch.object(self.updater, "load_settings", return_value=(physical, physical)), \
                    mock.patch.object(self.updater, "_state_lock", side_effect=AssertionError("no writer lock")), \
                    mock.patch.object(self.updater, "_git_root", side_effect=AssertionError("no Git discovery")), \
                    mock.patch.object(manager, "_context", side_effect=AssertionError("no content context")), \
                    mock.patch.object(self.updater, "_lock_entries", side_effect=AssertionError("no installer lock")), \
                    mock.patch.object(self.updater, "content_hash", side_effect=AssertionError("no content hash")), \
                    mock.patch.object(self.updater, "save_state", side_effect=AssertionError("no state write")):
                    cached = manager.check(automatic=True)
                self.assertEqual({"schema_version", "status", "cached", "checked_at", "next_check_at", "notification"}, set(cached))
                self.assertTrue(cached["cached"])
                self.assertEqual("none", cached["notification"])
                self.assertEqual(first["checked_at"], cached["checked_at"])
                self.assertEqual("2026-11-07T00:00:00Z", cached["next_check_at"])
                self.assertEqual(before, manager.state_file.read_bytes())
                opener.assert_not_called()

    def test_autocheck_ttl_starts_on_success_and_concurrent_checks_never_notify_twice(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            now = datetime(2026, 11, 6, tzinfo=timezone.utc)
            manager.now = lambda: now
            self._check(manager, physical, automatic=True)
            now += timedelta(hours=24)
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64

            def during_fetch(*_args, **_kwargs):
                nonlocal now
                self.assertEqual(2, opener.call_count, "overlapping checks must not fetch twice")
                other = self._check(manager, physical, automatic=True)
                self.assertEqual("busy", other["status"])
                self.assertEqual("none", other["notification"])
                self.assertNotIn("next_check_at", other)
                now += timedelta(seconds=12)
                return Response(manifest)

            opener.side_effect = during_fetch
            result = self._check(manager, physical, automatic=True)
            self.assertEqual("ask", result["notification"])
            self.assertEqual("2026-11-07T00:00:12Z", result["checked_at"])
            self.assertEqual("2026-11-08T00:00:12Z", result["next_check_at"])
            now += timedelta(hours=24, seconds=-1)
            self.assertEqual("none", self._check(manager, physical, automatic=True)["notification"])
            self.assertEqual(2, opener.call_count)

    def test_state_writers_refuse_overlapping_changes_and_release_after_failure(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))

            def during_fetch(*_args, **_kwargs):
                with self.assertRaisesRegex(self.updater.UpdateError, "busy"):
                    manager.preference("check-only", authorized=True)
                with self.assertRaisesRegex(self.updater.UpdateError, "busy"):
                    manager.apply("id", authorized=True, skills=("alpha",))
                with self.assertRaisesRegex(self.updater.UpdateError, "busy"):
                    manager.retire("alpha", "beta", "id", authorized=True)
                with self.assertRaisesRegex(self.updater.UpdateError, "busy"):
                    self._check(manager, physical, force=True)
                raise IncompleteRead(b"{")

            opener.side_effect = during_fetch
            failed = self._check(manager, physical, automatic=True)
            self.assertEqual("error", failed["status"])
            self.assertTrue(failed["non_blocking"])
            self.assertNotIn("next_check_at", failed)
            manager.preference("check-only", authorized=True)
            opener.side_effect = lambda *_args, **_kwargs: Response(manifest)
            retry = self._check(manager, physical, automatic=True)
            self.assertFalse(retry["cached"])
            self.assertEqual("check-only", retry["update_preference"])

    def test_automatic_cli_defers_to_the_other_process_without_creating_a_success(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            script = base / "scripts" / "manage_updates.py"
            script.parent.mkdir()
            shutil.copyfile(SKILL_ROOT / "scripts" / script.name, script)
            # 独立进程只使用样例目录.故意不提供 settings,即使互斥失效也不会联网.
            user = {key: temporary for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "XDG_STATE_HOME")}
            with mock.patch.dict(os.environ, user):
                state = self.updater.state_path()
                with self.updater._state_lock(state):
                    other = subprocess.run(
                        [sys.executable, "-I", "-S", "-B", str(script), "check", "--automatic", "--json"],
                        cwd=base, capture_output=True, encoding="utf-8", timeout=10, check=True,
                    )
                result = json.loads(other.stdout)
                self.assertEqual("busy", result["status"])
                self.assertEqual("none", result["notification"])
                self.assertNotIn("next_check_at", result)
                self.assertFalse(state.exists())

    def test_automatic_expiry_and_force_refresh_and_return_decision_without_hashes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            now = datetime(2026, 11, 6, tzinfo=timezone.utc)
            manager.now = lambda: now
            first = self._check(manager, physical, automatic=True)
            self.assertFalse(first["cached"])
            self.assertNotIn("current_hashes", first)
            self.assertEqual("2026-11-07T00:00:00Z", first["next_check_at"])
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            manager.now = lambda: now + timedelta(hours=24)
            fresh = self._check(manager, physical, automatic=True)
            self.assertFalse(fresh["cached"])
            self.assertEqual(["alpha"], fresh["updates"])
            self.assertEqual("ask", fresh["notification"])
            self.assertEqual("2026-11-08T00:00:00Z", fresh["next_check_at"])
            self.assertNotIn("current_hashes", fresh)
            self.assertIn("current_hashes", self.updater.load_state(manager.state_file)["check_result"])
            self.assertFalse(self._check(manager, physical, force=True, automatic=True)["cached"])
            self.assertEqual(3, opener.call_count)

    def test_full_check_reads_one_installer_record_and_hashes_each_managed_skill_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, _opener = self._public_fixture(Path(temporary))
            self._skill(physical, "other", "unrelated")
            entries = self._locks("alpha", "other")
            entries["other"]["source"] = "another/repository"
            self._write_lock(physical, entries)
            with mock.patch.object(self.updater, "_lock_entries", wraps=self.updater._lock_entries) as records, \
                mock.patch.object(self.updater, "content_hash", wraps=self.updater.content_hash) as hashes:
                self.assertEqual("up_to_date", self._check(manager, physical, automatic=True)["status"])
            records.assert_called_once_with()
            hashes.assert_called_once_with(physical / "alpha")

    def test_automatic_settings_root_changes_invalidate_cache(self) -> None:
        for changed in ("physical", "usage"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
                base = Path(temporary)
                manager, physical, _manifest, opener = self._public_fixture(base / "first")
                self._check(manager, physical, automatic=True)
                if changed == "physical":
                    physical = base / "second" / ".agents" / "skills"
                    self._skill(physical, "alpha", "installed")
                    usage = physical
                else:
                    usage = base / "usage"
                    usage.mkdir()
                result = self._check(manager, physical, usage=usage, automatic=True)
                self.assertFalse(result["cached"])
                self.assertEqual(2, opener.call_count)
                state = self.updater.load_state(manager.state_file)
                self.assertEqual(str(physical), state["installation_root"])
                self.assertEqual(str(usage), state["cache_context"]["usage_root"])

    def test_automatic_missing_future_or_invalid_check_time_never_uses_cache(self) -> None:
        for checked_at in (None, "2026-11-07T00:00:00Z", "invalid"):
            with self.subTest(checked_at=checked_at), tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
                manager, physical, _manifest, opener = self._public_fixture(Path(temporary))
                manager.now = lambda: datetime(2026, 11, 6, tzinfo=timezone.utc)
                self._check(manager, physical)
                state = self.updater.load_state(manager.state_file)
                state["last_check_at"] = checked_at
                self.updater.save_state(manager.state_file, state)
                if checked_at == "invalid":
                    with self.assertRaisesRegex(self.updater.UpdateError, "last_check_at"):
                        self._check(manager, physical, automatic=True)
                    self.assertEqual(1, opener.call_count)
                else:
                    self.assertFalse(self._check(manager, physical, automatic=True)["cached"])
                    self.assertEqual(2, opener.call_count)

    def test_automatic_cached_snapshot_does_not_bypass_apply_content_protection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, _opener = self._public_fixture(Path(temporary))
            self._check(manager, physical, automatic=True)
            (physical / "alpha" / "SKILL.md").write_text("local edit", encoding="utf-8")
            cached = self._check(manager, physical, automatic=True)
            self.assertTrue(cached["cached"])
            with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent), mock.patch.object(
                self.updater, "_run", side_effect=AssertionError("local changes must not install")
            ):
                with self.assertRaisesRegex(self.updater.UpdateError, "not eligible for update: alpha"):
                    manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))

    def test_automatic_cli_dispatch_and_network_error_have_no_cache_deadline(self) -> None:
        with mock.patch.object(self.updater.UpdateManager, "check", return_value={"status": "up_to_date"}) as check, \
            mock.patch("builtins.print"):
            self.assertEqual(0, self.updater.main(["check", "--automatic", "--json"]))
        check.assert_called_once_with(force=False, automatic=True)
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, opener = self._public_fixture(Path(temporary))
            opener.side_effect = URLError("offline")
            result = self._check(manager, physical, automatic=True)
            self.assertEqual("error", result["status"])
            self.assertNotIn("next_check_at", result)
            self.assertFalse(result["cached"])

    def test_apply_cli_reports_io_failure_as_json(self) -> None:
        args = ["apply", "--expected-update-id", "snapshot-2", "--skill", "alpha", "--authorized", "--json"]
        with mock.patch.object(self.updater.UpdateManager, "apply", side_effect=OSError("lock write failed")), \
            mock.patch("builtins.print") as output:
            self.assertEqual(1, self.updater.main(args))
        result = json.loads(output.call_args.args[0])
        self.assertEqual("error", result["status"])
        self.assertEqual("lock write failed", result["error"])

    def test_network_failure_is_recorded_and_non_blocking(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            opener.side_effect = URLError("offline")
            payload = self._check(manager, physical)
            self.assertEqual("error", payload["status"])
            self.assertTrue(payload["non_blocking"])
            saved = self.updater.load_state(manager.state_file)
            self.assertIn("offline", saved["failure_summary"])
            self.assertIsNone(saved["last_check_at"])
            opener.side_effect = lambda *_args, **_kwargs: Response(manifest)
            recovered = self._check(manager, physical)
            self.assertEqual("up_to_date", recovered["status"])
            self.assertFalse(recovered["cached"])
            self.assertEqual(2, opener.call_count)

    def test_failed_forced_check_does_not_extend_previous_success_or_hide_retry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            first = self._check(manager, physical)
            opener.side_effect = URLError("offline")
            self.assertEqual("error", self._check(manager, physical, force=True)["status"])
            state = self.updater.load_state(manager.state_file)
            self.assertEqual(first["checked_at"], state["last_check_at"])
            self.assertIsNone(state["check_result"])
            opener.side_effect = lambda *_args, **_kwargs: Response(manifest)
            self.assertFalse(self._check(manager, physical)["cached"])
            self.assertEqual(3, opener.call_count)

    def test_real_cli_source_path_only(self) -> None:
        entry = self._locks("alpha")["alpha"]
        self.assertTrue(self.updater._source_is_public(entry, "alpha"))
        for path in ("alpha", "other/alpha/SKILL.md", "alpha/SKILL.md/", "../alpha/SKILL.md"):
            self.assertFalse(self.updater._source_is_public({**entry, "skillPath": path}, "alpha"))
        self.assertFalse(self.updater._source_is_public({**entry, "source": "other/repo"}, "alpha"))

    def test_xdg_installer_lock_has_exclusive_precedence(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, _manifest, _opener = self._public_fixture(base)
            xdg = base / "other state"
            lock_path = xdg / "skills" / ".skill-lock.json"
            lock_path.parent.mkdir(parents=True)
            self.assertEqual("up_to_date", self._check(manager, physical, automatic=True)["status"])
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(xdg)}):
                changed = self._check(manager, physical, automatic=True)
                self.assertFalse(changed["cached"])
                self.assertEqual(["alpha"], changed["unmanaged"])
                shutil.copyfile(physical.parent / ".skill-lock.json", lock_path)
                self._write_lock(physical, {})
                result = self._check(manager, physical, force=True)
                self.assertEqual("up_to_date", result["status"])
                self.assertEqual(result["current_hashes"], self.updater.load_state(manager.state_file)["installation_baselines"])
                self.assertIn("alpha", result["current_hashes"])
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "relative"}):
                self.assertIn("XDG_STATE_HOME", self._check(manager, physical, force=True)["error"])

    def test_xdg_rollback_and_retirement_only_change_the_active_cli_record(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            xdg = base / "xdg"
            active = xdg / "skills" / ".skill-lock.json"
            active.parent.mkdir(parents=True)
            manager, physical, _state, default, manifest = self._retire_fixture(base)
            original = default.read_bytes()
            active.write_bytes(original)
            default.write_bytes(b"untouched")
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(xdg)}):
                self._retire(manager, physical)
                self.assertNotIn("retired-skill", json.loads(active.read_bytes())["skills"])
                self.assertEqual(b"untouched", default.read_bytes())
                before = active.read_bytes()
                manifest["skills"]["replacement-skill"]["content_sha256"] = "a" * 64

                def fail_install(*_args, **_kwargs):
                    active.write_bytes(b"interrupted")
                    raise OSError("interrupted install")

                with mock.patch.object(self.updater.Path, "home", return_value=base), \
                    mock.patch.object(self.updater, "_run", side_effect=fail_install), \
                    self.assertRaisesRegex(OSError, "interrupted install"):
                    manager._apply_public(physical, manifest["snapshot_id"], ("replacement-skill",))
                self.assertEqual(before, active.read_bytes())
                self.assertEqual(b"untouched", default.read_bytes())

    def test_public_root_does_not_discover_parent_git_or_require_git(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, _manifest, opener = self._public_fixture(base)
            (base / ".git").mkdir()
            with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                self.updater, "load_settings", return_value=(physical, physical)
            ), mock.patch.object(self.updater, "_run", side_effect=AssertionError("must not invoke Git")):
                self.assertEqual("public", manager.check(automatic=True)["mode"])
            opener.assert_called_once()

    def test_git_root_must_match_configured_installation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, _manifest, opener = self._public_fixture(base)
            (physical / ".git").mkdir()
            with mock.patch.object(self.updater, "load_settings", return_value=(physical, physical)), mock.patch.object(
                self.updater, "_run"
            ) as run, mock.patch.object(self.updater, "git_check", side_effect=AssertionError("unexpected fetch")):
                for code, root in ((0, base), (1, "")):
                    run.return_value = subprocess.CompletedProcess([], code, str(root), "not a repository")
                    self.assertEqual("error", manager.check(force=True)["status"])
                run.return_value = subprocess.CompletedProcess([], 0, str(physical), "")
                self.assertEqual(physical, self.updater._git_root(physical))
            opener.assert_not_called()

    def test_declining_update_keeps_checks_and_never_runs_installer(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            first = self._check(manager, physical)
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            with mock.patch.object(self.updater, "_run", side_effect=AssertionError("must not install")):
                preference = manager.preference("check-only", authorized=True)
                manager.now = lambda: self.updater._parse_time(first["checked_at"]) + timedelta(hours=24)
                result = self._check(manager, physical)
            self.assertEqual("check-only", preference["update_preference"])
            self.assertEqual("update_available", result["status"])
            self.assertEqual("report", result["notification"])
            self.assertEqual(2, opener.call_count)
            self.assertEqual("installed", (physical / "alpha" / "SKILL.md").read_text(encoding="utf-8"))
            manager.preference("ask", authorized=True)
            self.assertEqual("ask", self._check(manager, physical, force=True)["notification"])

    def test_preference_requires_authorization_and_cli_dispatches(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, _physical, _manifest, _opener = self._public_fixture(Path(temporary))
            with self.assertRaisesRegex(self.updater.UpdateError, "authorized"):
                manager.preference("check-only", authorized=False)
            self.assertFalse(manager.state_file.exists())
            with self.assertRaisesRegex(self.updater.UpdateError, "mode"):
                manager.preference("later", authorized=True)
        with mock.patch.object(self.updater.UpdateManager, "preference", return_value={"status": "preference_saved"}) as preference, mock.patch("builtins.print"):
            self.assertEqual(0, self.updater.main(["preference", "--mode", "check-only", "--authorized", "--json"]))
        preference.assert_called_once_with("check-only", authorized=True)

    def test_installation_changes_invalidate_cache_and_keep_valid_same_root_baselines(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, opener = self._public_fixture(Path(temporary))
            self._check(manager, physical)
            baseline = self.updater.load_state(manager.state_file)["installation_baselines"]["alpha"]
            self._write_lock(physical, self._locks("alpha", "other"))
            self.assertFalse(self._check(manager, physical)["cached"])
            usage = Path(temporary) / "usage"
            usage.mkdir()
            self.assertFalse(self._check(manager, physical, usage=usage)["cached"])
            (physical / "alpha" / "SKILL.md").write_text("locally changed", encoding="utf-8")
            changed = self._check(manager, physical, usage=usage)
            self.assertFalse(changed["cached"])
            self.assertEqual("attention", changed["status"])
            self.assertEqual("report", changed["notification"])
            self.assertEqual(baseline, self.updater.load_state(manager.state_file)["installation_baselines"]["alpha"])
            self.assertEqual(4, opener.call_count)

    def test_noncanonical_install_is_rejected_before_network(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, opener = self._public_fixture(Path(temporary))
            custom = Path(temporary) / "custom"
            custom.mkdir()
            with mock.patch.object(self.updater, "load_settings", return_value=(custom, custom)), mock.patch.object(
                self.updater, "_git_root", return_value=None
            ), mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent):
                result = manager.check()
            self.assertEqual("error", result["status"])
            self.assertIn("canonical", result["error"])
            opener.assert_not_called()

    def test_damaged_state_is_reported_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, _opener = self._public_fixture(Path(temporary))
            manager.state_file.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(self.updater.UpdateError, "cannot be read"):
                self._check(manager, physical)
            self.assertEqual("{", manager.state_file.read_text(encoding="utf-8"))
            with mock.patch.object(self.updater, "state_path", return_value=manager.state_file), mock.patch("builtins.print") as output:
                self.assertEqual(1, self.updater.main(["check", "--json"]))
            error = json.loads(output.call_args.args[0])
            self.assertEqual("error", error["status"])
            self.assertTrue(error["non_blocking"])
            self.assertEqual("report", error["notification"])
            self.assertNotIn("next_check_at", error)

    def test_check_cli_returns_json_when_state_location_is_unavailable(self) -> None:
        with mock.patch.object(self.updater, "state_path", side_effect=self.updater.UpdateError("state unavailable")), \
            mock.patch("builtins.print") as output:
            self.assertEqual(1, self.updater.main(["check", "--automatic", "--json"]))
        self.assertTrue(json.loads(output.call_args.args[0])["non_blocking"])

    def test_state_location_must_not_be_relative_to_the_current_project(self) -> None:
        field = "LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME"
        with mock.patch.dict(os.environ, {field: "relative"}), self.assertRaisesRegex(self.updater.UpdateError, field):
            self.updater.state_path()

    def test_bad_manifest_cannot_be_cached_as_up_to_date(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, opener = self._public_fixture(Path(temporary))
            for change in ({"skills": {}}, {"snapshot_id": " "}, {"repository": "other/repo"}):
                with self.subTest(change=change):
                    opener.side_effect = lambda *_args, **_kwargs: Response({**manifest, **change})
                    result = self._check(manager, physical, automatic=True)
                    self.assertEqual("error", result["status"])
                    self.assertNotIn("next_check_at", result)
                    self.assertIsNone(self.updater.load_state(manager.state_file)["last_check_at"])
            opener.side_effect = lambda *_args, **_kwargs: Response(manifest)
            self.assertFalse(self._check(manager, physical, automatic=True)["cached"])

    def test_cached_result_shape_and_installer_lock_fail_explicitly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, _opener = self._public_fixture(Path(temporary))
            self._check(manager, physical)
            state = self.updater.load_state(manager.state_file)
            version = state["check_result"].pop("schema_version")
            self.updater.save_state(manager.state_file, state)
            with self.assertRaisesRegex(self.updater.UpdateError, "schema_version"):
                self._check(manager, physical, automatic=True)
            state["check_result"]["schema_version"] = version
            del state["check_result"]["updates"]
            self.updater.save_state(manager.state_file, state)
            with self.assertRaisesRegex(self.updater.UpdateError, "change lists"):
                self.updater.load_state(manager.state_file)
            lock_path = physical.parent / ".skill-lock.json"
            lock_path.write_text("{", encoding="utf-8")
            with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent):
                with self.assertRaisesRegex(self.updater.UpdateError, "installer lock"):
                    self.updater._lock_entries()

    def test_distinct_installation_does_not_reuse_other_roots_baseline(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, manifest, _opener = self._public_fixture(base / "first")
            self._check(manager, physical)
            second = base / "second" / ".agents" / "skills"
            self._skill(second, "alpha", "installed")
            self._write_lock(second, self._locks("alpha"))
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            manager.preference("check-only", authorized=True)
            result = self._check(manager, second)
            self.assertEqual("installation baseline is missing", result["blocked"]["alpha"])
            self.assertEqual("check-only", result["update_preference"])
            self.assertFalse(result["cached"])

    def test_unbound_baseline_requires_current_content_reverification(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, _opener = self._public_fixture(Path(temporary))
            state = self.updater._empty_state()
            state["installation_baselines"]["alpha"] = self.updater.content_hash(physical / "alpha")
            self.updater.save_state(manager.state_file, state)
            original = manifest["skills"]["alpha"]["content_sha256"]
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            result = self._check(manager, physical)
            self.assertEqual("installation baseline is missing", result["blocked"]["alpha"])
            self.assertEqual({}, self.updater.load_state(manager.state_file)["installation_baselines"])
            manifest["skills"]["alpha"]["content_sha256"] = original
            self.assertEqual("up_to_date", self._check(manager, physical, force=True)["status"])
            self.assertEqual(original, self.updater.load_state(manager.state_file)["installation_baselines"]["alpha"])

    def test_failed_check_of_another_installation_preserves_the_verified_baseline(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, original, manifest, opener = self._public_fixture(base / "first")
            self._check(manager, original)
            before = self.updater.load_state(manager.state_file)
            _, other, _, _ = self._public_fixture(base / "second")
            with mock.patch.object(self.updater, "fetch_manifest", side_effect=self.updater.UpdateError("offline")):
                self.assertEqual("error", self._check(manager, other)["status"])
            after = self.updater.load_state(manager.state_file)
            self.assertIsNone(after["check_result"])
            for field in ("installation_root", "installation_baselines", "public_snapshot_id"):
                self.assertEqual(before[field], after[field])
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            self.assertEqual(["alpha"], self._check(manager, original)["updates"])
            self.assertEqual(2, opener.call_count)

    def test_git_cache_tracks_local_identity_and_never_prompts_for_dirty_worktree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            root = Path(temporary)
            manager = self.updater.UpdateManager(SKILL_ROOT, state_file=root / "state.json")
            values = {
                ("rev-parse", "HEAD"): "local", ("branch", "--show-current"): "main",
                ("rev-parse", "--abbrev-ref", "@{upstream}"): "origin/main",
                ("remote", "-v"): "origin https://example.com/repo.git",
                ("status", "--porcelain=v1"): "",
            }
            result = {"schema_version": 1, "mode": "git", "status": "update_available", "update_id": "remote", "dirty": False, "changed_paths": ["alpha/SKILL.md"]}
            with mock.patch.object(self.updater, "load_settings", return_value=(root, root)), mock.patch.object(
                self.updater, "_git_root", return_value=root
            ), mock.patch.object(self.updater, "_git_value", side_effect=lambda _root, *args: values[args]), mock.patch.object(
                self.updater, "git_check", side_effect=lambda _root: dict(result)
            ) as check:
                self.assertEqual("ask", manager.check()["notification"])
                self.assertTrue(manager.check()["cached"])
                for arguments, value in (
                    (("rev-parse", "HEAD"), "new-head"),
                    (("remote", "-v"), "origin https://example.com/other.git"),
                    (("branch", "--show-current"), "other-branch"),
                    (("rev-parse", "--abbrev-ref", "@{upstream}"), "origin/other-branch"),
                ):
                    values[arguments] = value
                    self.assertFalse(manager.check()["cached"])
                values[("status", "--porcelain=v1")] = "?? private-local-name.txt"
                result["dirty"] = True
                dirty = manager.check()
                self.assertEqual("report", dirty["notification"])
                self.assertEqual(6, check.call_count)
            self.assertNotIn("https://example.com", manager.state_file.read_text(encoding="utf-8"))
            self.assertNotIn("private-local-name", manager.state_file.read_text(encoding="utf-8"))

    def test_blocked_apply_rejects_selection_without_invoking_installer(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, manifest, _opener = self._public_fixture(Path(temporary))
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent), mock.patch.object(
                self.updater, "_run", side_effect=AssertionError("blocked update must not install")
            ):
                with self.assertRaisesRegex(self.updater.UpdateError, "not eligible for update: alpha"):
                    manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))

    def test_fresh_install_then_new_release_then_explicit_apply(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, manifest, opener = self._public_fixture(base)
            initial = self._check(manager, physical)
            latest = self._skill(base / "latest", "alpha", "new-release")
            manifest["snapshot_id"] = "snapshot-3"
            manifest["skills"]["alpha"]["content_sha256"] = self.updater.content_hash(latest)
            manager.now = lambda: self.updater._parse_time(initial["checked_at"]) + timedelta(hours=24)
            pending = self._check(manager, physical)
            self.assertEqual("ask", pending["notification"])
            manager.preference("check-only", authorized=True)
            commands = []
            def install(command, **_kwargs):
                commands.append(command)
                if command[0] in {"npx", "npx.cmd"}:
                    (physical / "alpha" / "SKILL.md").write_text("new-release", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")
            with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent), mock.patch.object(
                self.updater, "load_settings", return_value=(physical, physical)
            ), mock.patch.object(self.updater, "_git_root", return_value=None), mock.patch.object(self.updater, "_run", side_effect=install):
                with self.assertRaisesRegex(self.updater.UpdateError, "authorized"):
                    manager.apply(pending["update_id"], authorized=False, skills=("alpha",))
                self.assertEqual([], commands)
                updated = manager.apply(pending["update_id"], authorized=True, skills=("alpha",))
            self.assertEqual("updated", updated["status"])
            installer = commands[0]
            self.assertEqual("universal", installer[installer.index("--agent") + 1])
            self.assertEqual(1, installer.count("--agent"))
            self.assertIsNone(self.updater.load_state(manager.state_file)["check_result"])
            after = self._check(manager, physical)
            self.assertEqual("up_to_date", after["status"])
            self.assertFalse(after["cached"])
            self.assertEqual("check-only", after["update_preference"])
            self.assertEqual(4, opener.call_count)

    def test_successful_git_apply_invalidates_cache(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            manager, physical, _manifest, _opener = self._public_fixture(Path(temporary))
            self._check(manager, physical)
            with mock.patch.object(self.updater, "load_settings", return_value=(physical, physical)), mock.patch.object(
                self.updater, "_git_root", return_value=physical
            ), mock.patch.object(manager, "_apply_git", return_value={"status": "updated"}):
                with self.assertRaisesRegex(self.updater.UpdateError, "--repository"):
                    manager.apply("remote", authorized=True, skills=("alpha",))
                self.assertEqual("updated", manager.apply("remote", authorized=True, repository=True)["status"])
            self.assertIsNone(self.updater.load_state(manager.state_file)["check_result"])

    def test_public_apply_limits_installer_lock_and_baselines_to_authorized_names(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, manifest, _opener = self._public_fixture(base)
            beta = self._skill(physical, "beta", "old-beta")
            gamma = self._skill(physical, "gamma", "current-gamma")
            manifest["skills"]["beta"] = self._manifest(physical, ["beta"])["skills"]["beta"]
            entries = self._locks("alpha", "beta", "gamma")
            self._write_lock(physical, entries)
            lock_path = physical.parent / ".skill-lock.json"
            self._check(manager, physical)
            before_lock = lock_path.read_bytes()
            before_state = manager.state_file.read_bytes()
            latest = base / "latest"
            for name in ("alpha", "beta"):
                self._skill(latest, name, f"new-{name}")
            manifest["skills"].update(self._manifest(latest, ["alpha", "beta"])["skills"])
            manifest["skills"].update(self._manifest(physical, ["gamma"])["skills"])
            commands = []
            installed_entries = entries

            def install(command, **_kwargs):
                commands.append(command)
                if command[0] in {"npx", "npx.cmd"}:
                    (physical / "alpha" / "SKILL.md").write_text("new-alpha", encoding="utf-8")
                    self._write_lock(physical, installed_entries)
                return subprocess.CompletedProcess(command, 0, "", "")

            with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                self.updater, "load_settings", return_value=(physical, physical)
            ), mock.patch.object(self.updater, "_git_root", return_value=None), mock.patch.object(
                self.updater, "_run", side_effect=install
            ):
                for skills in ((), ("alpha", "alpha"), ("alpha", "missing"), ("gamma",)):
                    with self.subTest(skills=skills), self.assertRaises(self.updater.UpdateError):
                        manager.apply(manifest["snapshot_id"], authorized=True, skills=skills)
                with self.assertRaises(self.updater.UpdateError):
                    manager.apply(manifest["snapshot_id"], authorized=True, repository=True)
                self.assertEqual([], commands)
                self.assertEqual(before_state, manager.state_file.read_bytes())
                changed_source = {**entries["alpha"], "source": "other/repository"}
                for installed_entries, reason in (
                    (self._locks("alpha"), "outside the authorized selection"),
                    (self._locks("beta", "gamma"), "no matching public installer lock record: alpha"),
                    ({**entries, "alpha": changed_source}, "no matching public installer lock record: alpha"),
                ):
                    with self.subTest(reason=reason), self.assertRaisesRegex(self.updater.UpdateError, reason):
                        manager.apply(manifest["snapshot_id"], authorized=True, skills=("alpha",))
                    self.assertEqual(before_lock, lock_path.read_bytes())
                    self.assertEqual(before_state, manager.state_file.read_bytes())
                    self.assertEqual("installed", (physical / "alpha" / "SKILL.md").read_text(encoding="utf-8"))
                installed_entries = entries
                commands.clear()
                updated = manager.apply(manifest["snapshot_id"], authorized=True, skills=("alpha",))
            self.assertEqual(["alpha"], updated["updated"])
            self.assertEqual(["beta"], updated["updates"])
            self.assertEqual(["--skill", "alpha"], commands[0][-2:])
            self.assertEqual(1, commands[0].count("--skill"))
            self.assertEqual("old-beta", (beta / "SKILL.md").read_text(encoding="utf-8"))
            self.assertEqual("current-gamma", (gamma / "SKILL.md").read_text(encoding="utf-8"))
            self.assertEqual(before_lock, lock_path.read_bytes())
            self.assertEqual(
                {"alpha": self.updater.content_hash(latest / "alpha"), "beta": self.updater.content_hash(beta)},
                self.updater.load_state(manager.state_file)["installation_baselines"],
            )

    def test_public_check_updates_only_clean_managed_installs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            installed = base / "installed"
            latest = base / "latest"
            installed.mkdir()
            latest.mkdir()
            alpha = self._skill(installed, "alpha", "old")
            beta = self._skill(installed, "beta", "locally changed")
            self._skill(installed, "unmanaged", "old")
            self._skill(latest, "alpha", "new")
            self._skill(latest, "beta", "remote")
            self._skill(latest, "new-skill", "new")
            self._skill(latest, "unmanaged", "remote")
            state = self.updater._empty_state()
            state["installation_baselines"] = {
                "alpha": self.updater.content_hash(alpha),
                "beta": "0" * 64,
                "retired": "1" * 64,
            }
            result = self.updater.public_check(
                installed,
                self._manifest(latest, ["alpha", "beta", "new-skill", "unmanaged"]),
                state,
                local_hashes=self.updater.public_hashes(installed, self._locks("alpha", "beta")),
            )
            self.assertEqual(["alpha"], result["updates"])
            self.assertEqual(["new-skill"], result["available"])
            self.assertEqual(["retired"], result["retired"])
            self.assertEqual("local content differs from the installation baseline", result["blocked"]["beta"])
            self.assertEqual(["unmanaged"], result["unmanaged"])

    def test_missing_baseline_blocks_overwrite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            installed = base / "installed"
            latest = base / "latest"
            installed.mkdir()
            latest.mkdir()
            self._skill(installed, "alpha", "old")
            self._skill(latest, "alpha", "new")
            result = self.updater.public_check(
                installed,
                self._manifest(latest, ["alpha"]),
                self.updater._empty_state(),
                local_hashes=self.updater.public_hashes(installed, self._locks("alpha")),
            )
            self.assertEqual([], result["updates"])
            self.assertEqual("installation baseline is missing", result["blocked"]["alpha"])

    def test_public_apply_restores_settings_and_marks_self_update(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            fake_home = Path(temporary)
            physical = fake_home / ".agents" / "skills"
            latest = fake_home / "latest"
            physical.mkdir(parents=True)
            latest.mkdir()
            original_settings = b'{\n  "physical_root": "x",\n  "usage_root": "y"\n}\n'
            old = self._skill(physical, "new-skills", "old", settings=original_settings)
            self._skill(latest, "new-skills", "new")
            manifest = self._manifest(latest, ["new-skills"])
            state_file = fake_home / "state.json"
            state = self.updater._empty_state()
            state["installation_baselines"] = {"new-skills": self.updater.content_hash(old)}
            state["installation_root"] = str(physical)
            state["update_preference"] = "check-only"
            self.updater.save_state(state_file, state)
            self._write_lock(physical, self._locks("new-skills"))
            manager = self.updater.UpdateManager(
                SKILL_ROOT,
                state_file=state_file,
                manifest_opener=lambda *_args, **_kwargs: Response(manifest),
            )

            def fake_run(command, **_kwargs):
                if command[0] in {"npx", "npx.cmd"}:
                    (physical / "new-skills" / "SKILL.md").write_text("new", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")

            with mock.patch.object(self.updater.Path, "home", return_value=fake_home), mock.patch.object(
                self.updater, "_run", side_effect=fake_run
            ):
                result = manager._apply_public(physical, "snapshot-2", ("new-skills",))
            self.assertEqual("updated", result["status"])
            self.assertTrue(result["restart_required"])
            self.assertEqual(original_settings, (physical / "new-skills" / "settings.json").read_bytes())
            saved = self.updater.load_state(state_file)
            self.assertEqual(manifest["skills"]["new-skills"]["content_sha256"], saved["installation_baselines"]["new-skills"])
            self.assertEqual("check-only", saved["update_preference"])
            self.assertIsNone(saved["check_result"])

    def test_public_apply_failure_restores_original_directory(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            fake_home = Path(temporary)
            physical = fake_home / ".agents" / "skills"
            latest = fake_home / "latest"
            physical.mkdir(parents=True)
            latest.mkdir()
            old = self._skill(physical, "alpha", "old")
            self._skill(latest, "alpha", "new")
            manifest = self._manifest(latest, ["alpha"])
            state_file = fake_home / "state.json"
            state = self.updater._empty_state()
            state["installation_baselines"] = {"alpha": self.updater.content_hash(old)}
            state["installation_root"] = str(physical)
            self.updater.save_state(state_file, state)
            self._write_lock(physical, self._locks("alpha"))
            manager = self.updater.UpdateManager(
                SKILL_ROOT,
                state_file=state_file,
                manifest_opener=lambda *_args, **_kwargs: Response(manifest),
            )

            def fail_after_mutation(command, **_kwargs):
                if command[0] in {"npx", "npx.cmd"}:
                    (physical / "alpha" / "SKILL.md").write_text("partial", encoding="utf-8")
                    return subprocess.CompletedProcess(command, 1, "", "failed")
                return subprocess.CompletedProcess(command, 0, "", "")

            with mock.patch.object(self.updater.Path, "home", return_value=fake_home), mock.patch.object(
                self.updater, "_run", side_effect=fail_after_mutation
            ):
                with self.assertRaises(self.updater.UpdateError):
                    manager._apply_public(physical, "snapshot-2", ("alpha",))
            self.assertEqual("old", (physical / "alpha" / "SKILL.md").read_text(encoding="utf-8"))

    def test_public_apply_rolls_back_installer_and_state_write_os_errors(self) -> None:
        for stage in ("installer", "state write"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
                base = Path(temporary)
                manager, physical, manifest, _opener = self._public_fixture(base)
                self._check(manager, physical)
                before_state = manager.state_file.read_bytes()
                lock_path = physical.parent / ".skill-lock.json"
                before_lock = lock_path.read_bytes()
                latest = self._skill(base / "latest", "alpha", "new")
                manifest["skills"]["alpha"]["content_sha256"] = self.updater.content_hash(latest)

                def install(command, **_kwargs):
                    if command[0] in {"npx", "npx.cmd"}:
                        (physical / "alpha" / "SKILL.md").write_text("new", encoding="utf-8")
                        records = self._locks("alpha")
                        records["alpha"]["installedAt"] = "new"
                        self._write_lock(physical, records)
                        if stage == "installer":
                            raise OSError(stage)
                    return subprocess.CompletedProcess(command, 0, "", "")

                with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                    self.updater, "_run", side_effect=install
                ), mock.patch.object(self.updater.os, "replace", side_effect=OSError("state write")) as replace:
                    with self.assertRaisesRegex(OSError, stage):
                        manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))
                    self.assertEqual(int(stage == "state write"), replace.call_count)
                self.assertEqual("installed", (physical / "alpha" / "SKILL.md").read_text(encoding="utf-8"))
                self.assertEqual(before_lock, lock_path.read_bytes())
                self.assertEqual(before_state, manager.state_file.read_bytes())
                self.assertEqual([], list(base.glob("update-state-*.tmp")))

    def test_public_apply_preserves_local_runtime_directories_and_rolls_back_conflicts(self) -> None:
        for conflict in (False, True):
            with self.subTest(conflict=conflict), tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
                base = Path(temporary)
                manager, physical, manifest, _opener = self._public_fixture(base)
                local_files = {
                    Path("tools/local/environment.json"): b'{"runtime":"retained"}',
                    Path("test-output/result.json"): b'{"result":"retained"}',
                }
                for relative, data in local_files.items():
                    path = physical / "alpha" / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                self._check(manager, physical)
                before_state = manager.state_file.read_bytes()
                latest = self._skill(base / "latest", "alpha", "new")
                manifest["skills"]["alpha"]["content_sha256"] = self.updater.content_hash(latest)
                def install(command, **_kwargs):
                    if command[0] in {"npx", "npx.cmd"}:
                        target = physical / "alpha"
                        shutil.rmtree(target)
                        shutil.copytree(latest, target)
                        if conflict:
                            destination = target / "tools" / "local"
                            destination.mkdir(parents=True)
                            (destination / "unexpected.json").write_text("{}", encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0, "", "")
                with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                    self.updater, "_run", side_effect=install
                ):
                    if conflict:
                        with self.assertRaisesRegex(self.updater.UpdateError, "conflicts with local runtime"):
                            manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))
                    else:
                        self.assertEqual("updated", manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))["status"])
                for relative, data in local_files.items():
                    self.assertEqual(data, (physical / "alpha" / relative).read_bytes())
                self.assertEqual("installed" if conflict else "new", (physical / "alpha" / "SKILL.md").read_text(encoding="utf-8"))
                if conflict:
                    self.assertEqual(before_state, manager.state_file.read_bytes())
                    self.assertFalse((physical / "alpha" / "tools" / "local" / "unexpected.json").exists())

    def test_apply_blocks_unpreserved_local_data_before_starting_the_installer(self) -> None:
        for relative in ("references/settings.json", "tests/test-output/result", ".git/config", "nested/.git"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
                base = Path(temporary)
                manager, physical, manifest, _ = self._public_fixture(base)
                self._check(manager, physical)
                local = physical / "alpha" / relative
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_bytes(b"local changes")
                manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
                with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                    self.updater, "_run", side_effect=AssertionError("installer must not start")
                ):
                    with self.assertRaisesRegex(self.updater.UpdateError, "not eligible|Git metadata"):
                        manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))
                self.assertEqual(b"local changes", local.read_bytes())

    def test_public_apply_rejects_local_reparse_point_before_installing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            base = Path(temporary)
            manager, physical, manifest, _opener = self._public_fixture(base)
            local = physical / "alpha" / "tools" / "local"
            local.mkdir(parents=True)
            self._check(manager, physical)
            manifest["skills"]["alpha"]["content_sha256"] = "a" * 64
            with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                self.updater, "_is_reparse", side_effect=lambda path: path == local
            ), mock.patch.object(self.updater, "_run", side_effect=AssertionError("must not install")):
                with self.assertRaisesRegex(self.updater.UpdateError, "linked local installation"):
                    manager._apply_public(physical, manifest["snapshot_id"], ("alpha",))

    def test_git_check_relations_and_dirty_state(self) -> None:
        root = Path("C:/repo")

        def values(_root, *arguments):
            mapping = {
                ("branch", "--show-current"): "master",
                ("rev-parse", "--abbrev-ref", "@{upstream}"): "origin/master",
                ("rev-parse", "HEAD"): "local",
                ("rev-parse", "origin/master"): "remote",
                ("diff", "--name-only", "local..remote"): "new-skills/SKILL.md",
                ("status", "--porcelain=v1"): " M local.txt",
            }
            return mapping[arguments]

        def runs(command, **_kwargs):
            if "merge-base" in command and command[-2:] == ["local", "remote"]:
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 1, "", "")

        with mock.patch.object(self.updater, "_git_fetch"), \
            mock.patch.object(self.updater, "_git_value", side_effect=values), \
            mock.patch.object(self.updater, "_run", side_effect=runs):
            result = self.updater.git_check(root)
        self.assertEqual("update_available", result["status"])
        self.assertTrue(result["dirty"])
        self.assertEqual(["new-skills/SKILL.md"], result["changed_paths"])

    def test_git_comparison_error_is_not_cached_as_diverged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            root = Path(temporary)
            manager = self.updater.UpdateManager(SKILL_ROOT, state_file=root / "state.json")

            def value(_root, *args):
                return "upstream" if args == ("rev-parse", "main") else "main"

            with mock.patch.object(self.updater, "load_settings", return_value=(root, root)), \
                mock.patch.object(self.updater, "_git_root", return_value=root), \
                mock.patch.object(self.updater, "_git_value", side_effect=value), \
                mock.patch.object(self.updater, "_git_fetch") as fetch, \
                mock.patch.object(self.updater, "_run", side_effect=[
                    subprocess.CompletedProcess([], code) for code in (128, 1, 1)
                ]):
                failed = manager.check(automatic=True)
                self.assertEqual("error", failed["status"])
                self.assertNotIn("next_check_at", failed)
                self.assertEqual("diverged", manager.check(automatic=True)["status"])
                self.assertEqual(2, fetch.call_count)

    def test_git_fetch_does_not_prompt_leak_remote_or_cache_network_failure(self) -> None:
        with tempfile.TemporaryDirectory(prefix="update-test-") as temporary:
            root = Path(temporary)
            manager = self.updater.UpdateManager(SKILL_ROOT, state_file=root / "state.json")
            with mock.patch.object(self.updater, "load_settings", return_value=(root, root)), \
                mock.patch.object(self.updater, "_git_root", return_value=root), \
                mock.patch.object(self.updater, "_git_value", return_value="main"), \
                mock.patch.object(subprocess, "run", side_effect=[
                    subprocess.TimeoutExpired("git", 15),
                    subprocess.CompletedProcess([], 128, "", "failed for https://user:private-value@example.invalid"),
                ]) as run:
                for reason in ("timed out", "failed"):
                    result = manager.check(automatic=True)
                    self.assertIn(reason, result["error"])
                    self.assertTrue(result["non_blocking"])
                    self.assertNotIn("next_check_at", result)
                    self.assertNotIn("private-value", manager.state_file.read_text(encoding="utf-8"))
                    self.assertNotIn("private-value", result["error"])
            self.assertEqual(2, run.call_count)
            self.assertIn("credential.interactive=false", run.call_args.args[0])
            self.assertEqual("0", run.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"])
            self.assertEqual(subprocess.DEVNULL, run.call_args.kwargs["stdin"])
            self.assertEqual(15, run.call_args.kwargs["timeout"])

    def test_git_apply_rejects_dirty_or_diverged(self) -> None:
        manager = object.__new__(self.updater.UpdateManager)
        for status in ("diverged", "ahead"):
            with mock.patch.object(
                self.updater,
                "git_check",
                return_value={"update_id": "id", "dirty": False, "status": status},
            ):
                with self.assertRaises(self.updater.UpdateError):
                    manager._apply_git(Path("C:/repo"), "id")
        with mock.patch.object(
            self.updater,
            "git_check",
            return_value={"update_id": "id", "dirty": True, "status": "update_available"},
        ):
            with self.assertRaises(self.updater.UpdateError):
                manager._apply_git(Path("C:/repo"), "id")

    def test_git_apply_pins_fetched_commit_and_checks_head(self) -> None:
        manager = object.__new__(self.updater.UpdateManager)
        root = Path("C:/repo")
        status = {"update_id": "id", "dirty": False, "status": "update_available"}
        with mock.patch.object(self.updater, "git_check", return_value=status), mock.patch.object(
            self.updater, "_run", return_value=subprocess.CompletedProcess([], 0)
        ) as run, mock.patch.object(self.updater, "_git_value", return_value="id") as value:
            with self.assertRaisesRegex(self.updater.UpdateError, "upstream changed"):
                manager._apply_git(root, "stale")
            run.assert_not_called()
            self.assertEqual("updated", manager._apply_git(root, "id")["status"])
            run.assert_called_once_with(["git", "-C", str(root), "merge", "--ff-only", "--no-overwrite-ignore", "id"])
            value.assert_called_once_with(root, "rev-parse", "HEAD")
            value.return_value = "unexpected"
            with self.assertRaisesRegex(self.updater.UpdateError, "HEAD does not match"):
                manager._apply_git(root, "id")

    def _retire_fixture(self, base: Path):
        physical = base / ".agents" / "skills"
        physical.mkdir(parents=True)
        replacement = self._skill(physical, "replacement-skill", "replacement", settings=b'{"local":true}\n')
        state_file = base / "state.json"
        state = self.updater._empty_state()
        state.update({"last_check_at": "2026-10-05T00:00:00Z", "extension": {"keep": [1, 2]}})
        state["installation_root"] = str(physical)
        state["installation_baselines"] = {
            "retired-skill": "a" * 64,
            "replacement-skill": self.updater.content_hash(replacement),
            "other": "b" * 64,
        }
        self.updater.save_state(state_file, state)
        lock_path = base / ".agents" / ".skill-lock.json"
        lock = {"version": 3, "skills": self._locks("retired-skill", "replacement-skill"), "lastSelectedAgents": ["codex"], "extension": {"keep": True}}
        lock["skills"]["other"] = {"source": "another/repository", "custom": [3]}
        self.updater.save_state(lock_path, lock)
        manifest = self._manifest(physical, ["replacement-skill"])
        manager = self.updater.UpdateManager(SKILL_ROOT, state_file=state_file, manifest_opener=lambda *_args, **_kwargs: Response(manifest))
        return manager, physical, state_file, lock_path, manifest

    def _retire(self, manager, physical, **kwargs):
        arguments = {"old_skill": "retired-skill", "replacement_skill": "replacement-skill", "expected_update_id": "snapshot-2", "authorized": True}
        arguments.update(kwargs)
        with mock.patch.object(self.updater.Path, "home", return_value=physical.parent.parent), mock.patch.object(
            self.updater, "load_settings", return_value=(physical, physical)
        ), mock.patch.object(self.updater, "_run", side_effect=AssertionError("retire must not run Git or an installer")):
            return manager.retire(**arguments)

    def test_retire_preserves_unrelated_metadata_and_content_then_repeats_without_writes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            original_state = json.loads(state_file.read_text(encoding="utf-8"))
            original_lock = json.loads(lock_path.read_text(encoding="utf-8"))
            replacement_before = {path.name: path.read_bytes() for path in (physical / "replacement-skill").iterdir()}
            result = self._retire(manager, physical)
            self.assertEqual("retired", result["status"])
            del original_state["installation_baselines"]["retired-skill"]
            del original_lock["skills"]["retired-skill"]
            self.assertEqual(original_state, json.loads(state_file.read_text(encoding="utf-8")))
            self.assertEqual(original_lock, json.loads(lock_path.read_text(encoding="utf-8")))
            self.assertEqual(replacement_before, {path.name: path.read_bytes() for path in (physical / "replacement-skill").iterdir()})
            before = (state_file.read_bytes(), lock_path.read_bytes())
            with mock.patch.object(self.updater, "save_state", side_effect=AssertionError("repeat must not write")):
                self.assertEqual("no_changes", self._retire(manager, physical)["status"])
            self.assertEqual(before, (state_file.read_bytes(), lock_path.read_bytes()))

    def test_retire_requires_authorization_and_explicit_distinct_valid_names(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, _state_file, _lock_path, _manifest = self._retire_fixture(Path(temporary))
            with mock.patch.object(self.updater, "fetch_manifest", side_effect=AssertionError("invalid request must not fetch")):
                for arguments in (
                    {"authorized": False}, {"old_skill": "../retired-skill"},
                    {"replacement_skill": "Replacement"}, {"old_skill": ""},
                    {"old_skill": "replacement-skill"}, {"replacement_skill": "a" * 65},
                ):
                    with self.subTest(arguments=arguments), self.assertRaises(self.updater.UpdateError):
                        self._retire(manager, physical, **arguments)

    def test_retire_invalidates_the_cached_check_result(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, state_file, _lock_path, manifest = self._retire_fixture(Path(temporary))
            state = self.updater.load_state(state_file)
            state["cache_context"] = {"mode": "public", "physical_root": str(physical), "usage_root": str(physical)}
            state["check_result"] = self.updater.public_check(
                physical, manifest, state, local_hashes=self.updater.public_hashes(physical, self._locks("replacement-skill"))
            )
            self.updater.save_state(state_file, state)
            self.assertEqual("retired", self._retire(manager, physical)["status"])
            self.assertIsNone(self.updater.load_state(state_file)["check_result"])

    def test_retire_rejects_existing_old_directory_broken_link_and_unknown_absence(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            before = (state_file.read_bytes(), lock_path.read_bytes())
            old = physical / "retired-skill"
            old.mkdir()
            with self.assertRaisesRegex(self.updater.UpdateError, "still exists"):
                self._retire(manager, physical)
            old.rmdir()
            real_lstat = self.updater.Path.lstat
            for failure in (PermissionError("denied"), None):
                def lstat(path, *, _failure=failure):
                    if path == old:
                        if _failure is not None:
                            raise _failure
                        # A broken link has lstat metadata even though is_dir/exists are false.
                        return mock.Mock(st_mode=0o120777)
                    return real_lstat(path)
                with self.subTest(failure=failure), mock.patch.object(self.updater.Path, "lstat", lstat):
                    with self.assertRaises(self.updater.UpdateError):
                        self._retire(manager, physical)
            self.assertEqual(before, (state_file.read_bytes(), lock_path.read_bytes()))

    def test_retire_rejects_an_old_usage_entry_and_noncanonical_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            base = Path(temporary)
            manager, physical, _state_file, _lock_path, _manifest = self._retire_fixture(base)
            usage = base / "usage"
            usage.mkdir()
            (usage / "retired-skill").write_text("conflicting entry", encoding="utf-8")
            with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                self.updater, "load_settings", return_value=(physical, usage)
            ):
                with self.assertRaisesRegex(self.updater.UpdateError, "still exists"):
                    manager.retire("retired-skill", "replacement-skill", "snapshot-2", authorized=True)
            with mock.patch.object(self.updater.Path, "home", return_value=base), mock.patch.object(
                self.updater, "load_settings", return_value=(usage, usage)
            ):
                with self.assertRaisesRegex(self.updater.UpdateError, "canonical"):
                    manager.retire("retired-skill", "replacement-skill", "snapshot-2", authorized=True)

    def test_retire_rejects_changed_snapshot_membership_sources_or_baselines(self) -> None:
        mutations = ("snapshot", "old_present", "new_missing", "new_source", "old_source", "new_baseline", "old_baseline", "unbound_state", "local_change", "new_link")
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
                manager, physical, state_file, lock_path, manifest = self._retire_fixture(Path(temporary))
                state = json.loads(state_file.read_text(encoding="utf-8"))
                lock = json.loads(lock_path.read_text(encoding="utf-8"))
                if mutation == "snapshot":
                    manifest["snapshot_id"] = "snapshot-3"
                elif mutation == "old_present":
                    manifest["skills"]["retired-skill"] = {"path": "retired-skill", "content_sha256": "a" * 64}
                elif mutation == "new_missing":
                    manifest["skills"].clear()
                elif mutation in {"new_source", "old_source"}:
                    name = "replacement-skill" if mutation == "new_source" else "retired-skill"
                    lock["skills"][name]["source"] = "another/repository"
                    self.updater.save_state(lock_path, lock)
                elif mutation in {"new_baseline", "old_baseline"}:
                    name = "replacement-skill" if mutation == "new_baseline" else "retired-skill"
                    del state["installation_baselines"][name]
                    self.updater.save_state(state_file, state)
                elif mutation == "unbound_state":
                    del state["installation_root"]
                    self.updater.save_state(state_file, state)
                elif mutation == "local_change":
                    (physical / "replacement-skill" / "SKILL.md").write_text("local edits", encoding="utf-8")
                before = (state_file.read_bytes(), lock_path.read_bytes())
                with mock.patch.object(self.updater, "_is_reparse", wraps=self.updater._is_reparse) as reparse:
                    if mutation == "new_link":
                        reparse.side_effect = lambda path: path == physical / "replacement-skill"
                    with self.assertRaises(self.updater.UpdateError):
                        self._retire(manager, physical)
                self.assertEqual(before, (state_file.read_bytes(), lock_path.read_bytes()))

    def test_retire_rejects_unreadable_or_invalid_metadata_instead_of_using_empty_records(self) -> None:
        for target, payload in (("lock", b"{"), ("lock", b'{"version":2,"skills":{}}'), ("state", b"{"), ("state", b'{"schema_version":1,"installation_baselines":[]}')):
            with self.subTest(target=target, payload=payload), tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
                manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
                (lock_path if target == "lock" else state_file).write_bytes(payload)
                with mock.patch.object(self.updater, "save_state", side_effect=AssertionError("invalid metadata must not write")):
                    with self.assertRaises(self.updater.UpdateError):
                        self._retire(manager, physical)
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, _state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            real_read = self.updater.Path.read_text
            def read(path, *args, **kwargs):
                if path == lock_path:
                    raise PermissionError("denied")
                return real_read(path, *args, **kwargs)
            with mock.patch.object(self.updater.Path, "read_text", read):
                with self.assertRaisesRegex(self.updater.UpdateError, "cannot be read"):
                    self._retire(manager, physical)

    def test_retire_with_already_removed_old_lock_only_updates_the_state(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, _state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            del lock["skills"]["retired-skill"]
            self.updater.save_state(lock_path, lock)
            before = lock_path.read_bytes()
            self.assertEqual("retired", self._retire(manager, physical)["status"])
            self.assertEqual(before, lock_path.read_bytes())

    def test_retire_repeat_still_verifies_the_replacement(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            self._retire(manager, physical)
            before = (state_file.read_bytes(), lock_path.read_bytes())
            (physical / "replacement-skill" / "SKILL.md").write_text("local edits after retirement", encoding="utf-8")
            with self.assertRaisesRegex(self.updater.UpdateError, "must match"):
                self._retire(manager, physical)
            self.assertEqual(before, (state_file.read_bytes(), lock_path.read_bytes()))

    def test_retire_restores_lock_and_state_when_state_write_fails_before_or_after_replace(self) -> None:
        for after_replace in (False, True):
            with self.subTest(after_replace=after_replace), tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
                manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
                before = (json.loads(state_file.read_text(encoding="utf-8")), json.loads(lock_path.read_text(encoding="utf-8")))
                real_save = self.updater.save_state
                failed = False
                def save(path, payload):
                    nonlocal failed
                    if path == state_file and not failed:
                        failed = True
                        if after_replace:
                            real_save(path, payload)
                        raise OSError("write failed")
                    real_save(path, payload)
                with mock.patch.object(self.updater, "save_state", side_effect=save):
                    with self.assertRaisesRegex(self.updater.UpdateError, "original records restored"):
                        self._retire(manager, physical)
                self.assertEqual(before, (json.loads(state_file.read_text(encoding="utf-8")), json.loads(lock_path.read_text(encoding="utf-8"))))

    def test_retire_reports_unknown_when_lock_restoration_cannot_be_verified(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            real_save = self.updater.save_state
            def save(path, payload):
                if path == state_file or (path == lock_path and "retired-skill" in payload["skills"]):
                    raise OSError("write denied")
                real_save(path, payload)
            with mock.patch.object(self.updater, "save_state", side_effect=save):
                with self.assertRaisesRegex(self.updater.UpdateError, "retirement_metadata_state_unknown"):
                    self._retire(manager, physical)

    def test_retire_does_not_overwrite_unexpected_metadata_during_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retire-test-") as temporary:
            manager, physical, state_file, lock_path, _manifest = self._retire_fixture(Path(temporary))
            state_before = state_file.read_bytes()
            real_save = self.updater.save_state
            unexpected = None
            def save(path, payload):
                nonlocal unexpected
                unexpected = {**payload, "unexpected_writer": True}
                real_save(path, unexpected)
                raise OSError("write outcome uncertain")
            with mock.patch.object(self.updater, "save_state", side_effect=save) as writer:
                with self.assertRaisesRegex(self.updater.UpdateError, "retirement_metadata_state_unknown"):
                    self._retire(manager, physical)
            self.assertEqual(1, writer.call_count)
            self.assertEqual(unexpected, json.loads(lock_path.read_text(encoding="utf-8")))
            self.assertEqual(state_before, state_file.read_bytes())

    def test_retire_cli_requires_explicit_names_snapshot_and_authorization(self) -> None:
        parser = self.updater._parser()
        args = parser.parse_args(["retire", "--old-skill", "retired-skill", "--replacement-skill", "replacement-skill", "--expected-update-id", "snapshot-2", "--authorized", "--json"])
        self.assertEqual("retire", args.command)
        self.assertTrue(args.authorized)
        with mock.patch.object(self.updater.UpdateManager, "retire", return_value={"status": "retired"}) as retire, mock.patch("builtins.print"):
            self.assertEqual(0, self.updater.main(["retire", "--old-skill", "retired-skill", "--replacement-skill", "replacement-skill", "--expected-update-id", "snapshot-2", "--authorized", "--json"]))
        retire.assert_called_once_with("retired-skill", "replacement-skill", "snapshot-2", authorized=True)


if __name__ == "__main__":
    unittest.main()
