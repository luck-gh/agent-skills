"""验证跨项目玻璃窗口范围,动态证据和离线安全边界;仅运行隔离 fixture."""

from __future__ import annotations
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
SKILL_ROOT = Path(__file__).resolve().parents[1]
def load_script(module_name: str, relative_path: str):
    path = SKILL_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {relative_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module
qa = load_script("validation_qa_manifest", "src/qa_manifest.py")
HASH_A = "sha256:" + "a" * 64
HASH_B = "sha256:" + "b" * 64
HASH_C = "sha256:" + "c" * 64
def good_manifest() -> dict:
    run_id = "glass-qa-20260801-run1"
    matrix = [
        {"state": state, "dpi_percent": dpi, "display_label": "display-1", "result": "pass"}
        for state in ("main",)
        for dpi in (175,)
    ]
    evidence = {
        "path": "qa-evidence/run1/main-175.mp4",
        "kind": "native-window-recording",
        "started_at": "2026-08-01T01:02:00Z",
        "sha256": HASH_C,
        "captured_at": "2026-08-01T01:02:04Z",
        "run_id": run_id,
        "source_hash": HASH_A,
        "artifact_sha256": HASH_B,
    }
    return {
        "schema_version": "glass-qa-manifest-v2",
        "run_id": run_id,
        "source": {"revision": "worktree-20260801", "dirty": True,
            "algorithm": "glass-source-tree-v1", "source_hash": HASH_A},
        "artifact": {"build_type": "release", "root": "artifacts/run1",
            "path": "artifacts/run1/glass-app.exe", "sha256": HASH_B,
            "built_at": "2026-08-01T01:00:00Z"},
        "command": {"invocation": "build-tool --release <redacted>", "redacted": True},
        "process": {"pid": 1200, "parent_pid": 1100, "started_at": "2026-08-01T01:01:00Z"},
        "environment": {
            "os": {"name": "Windows", "version": "11"},
            "desktop_shell": {"name": "Tauri", "version": "2"},
            "displays": [{"label": "display-1",
                "bounds": {"x": -1920, "y": 0, "width": 1920, "height": 1080},
                "dpi_percent": 175}],
            "session": {"kind": "local"},
            "preferences": {"theme": "dark", "contrast": "standard",
                "transparency": "standard", "motion": "full"},
        },
        "capabilities": {
            "material": {"mode": "live-scene-behind", "evidence_level": "runtime-confirmed"},
            "transparency": {"mode": "per-pixel", "evidence_level": "runtime-confirmed"},
            "shape": {"mode": "custom-region", "evidence_level": "runtime-confirmed"},
        },
        "scope": {"basis": "The fixture app has only main; its test display is 175%.", "states": ["main"], "dpi_percent": [175]},
        "matrix": matrix,
        "accessibility": {"standard": "WCAG 2.2 AA", "contrast_result": "pass",
            "keyboard_operable": True, "focus_visible": True, "non_color_cues": True,
            "text_scaling_safe": True,
            "reduced_motion": {"active": False, "applied": False},
            "reduced_transparency": {"active": False, "applied": False},
            "high_contrast": {"active": False, "applied": False},
        },
        "stability": {
            "timeout_ms": 1000,
            "sample_interval_ms": 100,
            "max_retries": 2,
            "total_attempts": 3,
            "total_wall_budget_ms": 3000,
            "condition": "same state, generation, bounds, and content digest for two samples",
            "attempts": [{"attempt": 1, "started_at": "2026-08-01T01:01:10Z",
                "finished_at": "2026-08-01T01:01:11Z", "elapsed_ms": 1000,
                "result": "stable"}],
            "final_state": {"state": "main", "generation": 3,
                "bounds": {"x": -100, "y": 20, "width": 320, "height": 80}},
        },
        "evidence": {"root": "qa-evidence/run1", "screenshots": [evidence], "traces": [{
            key: value for key, value in {**evidence, "path": "qa-evidence/run1/owner.json", "kind": "runtime-trace"}.items() if key != "started_at"
        }], "logs": []},
        "live_scene": {"window_structure": "single-window", "backdrop_owner_hwnd": "0x1201", "ui_hwnd": "0x1201", "checks": [
            {"scenario": scenario, "result": "pass", "evidence_paths": ["qa-evidence/run1/owner.json" if scenario == "owner-lifecycle" else evidence["path"]]}
            for scenario in qa.LIVE_SCENARIOS
        ]},
        "timestamps": {"run_started_at": "2026-08-01T01:01:00Z",
            "run_finished_at": "2026-08-01T01:03:00Z"},
        "conclusion": "pass",
        "unverified": [],
    }
class GlassQaManifestTests(unittest.TestCase):
    def test_project_scope_must_be_nonempty_complete_and_include_observed_dpi(self) -> None:
        cases = []
        empty = good_manifest()
        empty["scope"]["states"] = []
        cases.append(empty)
        empty_matrix = good_manifest()
        empty_matrix["matrix"] = []
        cases.append(empty_matrix)
        missing = good_manifest()
        missing["scope"]["states"].append("preferences")
        cases.append(missing)
        missing_dpi = good_manifest()
        missing_dpi["scope"]["dpi_percent"].append(200)
        cases.append(missing_dpi)
        observed = good_manifest()
        observed["environment"]["displays"][0]["dpi_percent"] = 200
        cases.append(observed)
        for manifest in cases:
            with self.subTest(scope=manifest["scope"]), self.assertRaises(qa.ManifestProblem):
                qa.validate_manifest(manifest)
        covered = good_manifest()
        covered["scope"]["states"].append("preferences")
        covered["matrix"].append({"state": "preferences", "dpi_percent": 175, "display_label": "display-1", "result": "pass"})
        qa.validate_manifest(covered)

    def test_static_degraded_or_unlinked_evidence_cannot_claim_live_pass(self) -> None:
        cases = []
        static = good_manifest()
        static["capabilities"]["material"]["evidence_level"] = "static-inference"
        cases.append(static)
        for mode in ("wallpaper-backed", "in-app", "static-degraded", "explicit-capture"):
            degraded = good_manifest()
            degraded["capabilities"]["material"]["mode"] = mode
            cases.append(degraded)
        still = good_manifest()
        still["evidence"]["screenshots"][0]["kind"] = "native-window-still"
        del still["evidence"]["screenshots"][0]["started_at"]
        cases.append(still)
        unlinked = good_manifest()
        unlinked["live_scene"]["checks"][0]["evidence_paths"] = ["qa-evidence/run1/missing.png"]
        cases.append(unlinked)
        incomplete = good_manifest()
        incomplete["live_scene"]["checks"].pop()
        cases.append(incomplete)
        owner = good_manifest()
        owner["live_scene"]["window_structure"] = "dual-window"
        cases.append(owner)
        for index, manifest in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(qa.ManifestProblem):
                qa.validate_manifest(manifest)

    def test_distinct_native_frames_can_support_dynamic_checks(self) -> None:
        manifest = good_manifest()
        first = manifest["evidence"]["screenshots"][0]
        first.update({"kind": "native-window-still", "path": "qa-evidence/run1/red.png"})
        del first["started_at"]
        second = {**first, "path": "qa-evidence/run1/blue.png", "captured_at": "2026-08-01T01:02:05Z", "sha256": "sha256:" + "d" * 64}
        manifest["evidence"]["screenshots"].append(second)
        for check in manifest["live_scene"]["checks"]:
            if check["scenario"] != "owner-lifecycle":
                check["evidence_paths"] = [first["path"], second["path"]]
        qa.validate_manifest(manifest)
        second["sha256"] = first["sha256"]
        with self.assertRaises(qa.ManifestProblem):
            qa.validate_manifest(manifest)

    def test_manifest_success_and_schema_constant_parity(self) -> None:
        schema = json.loads(
            (SKILL_ROOT / "references/qa-manifest.schema.json").read_text(encoding="utf-8")
        )
        self.assertFalse(schema["additionalProperties"])
        for name, value in schema["x-glass-source-tree-v1-hard-limits"].items():
            self.assertEqual(value, getattr(qa, name))
        qa.validate_manifest(good_manifest())
    def test_manifest_rejects_path_escape_hash_drift_and_timeout_pass(self) -> None:
        cases = []
        escaped = good_manifest()
        escaped["artifact"]["path"] = "artifacts/run1/../private/app.exe"
        cases.append(escaped)
        drifted = good_manifest()
        drifted["evidence"]["screenshots"][0]["source_hash"] = HASH_C
        cases.append(drifted)
        timed_out = good_manifest()
        timed_out["stability"]["attempts"][0]["result"] = "timeout"
        cases.append(timed_out)
        for index, manifest in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(qa.ManifestProblem):
                qa.validate_manifest(manifest)
    def test_source_hash_is_deterministic_bounded_and_git_metadata_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            roots = (Path(first), Path(second))
            for root, names in zip(roots, (("z.txt", "sub/a.txt"), ("sub/a.txt", "z.txt"))):
                for name in names:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(name.encode("utf-8"))
                (root / ".git").mkdir()
                (root / ".git" / "index").write_bytes(os.urandom(8))
            first_hash = qa.compute_source_hash(roots[0])
            self.assertEqual(first_hash, qa.compute_source_hash(roots[0]))
            self.assertEqual(first_hash, qa.compute_source_hash(roots[1]))
            (roots[0] / ".git" / "index").write_bytes(b"changed")
            self.assertEqual(first_hash, qa.compute_source_hash(roots[0]))
            (roots[0] / "untracked.txt").write_bytes(b"included")
            self.assertNotEqual(first_hash, qa.compute_source_hash(roots[0]))
        for value in ("C:/absolute", "/absolute", "a/../b", "a\\b"):
            with self.subTest(value=value), self.assertRaises(qa.SourceHashProblem):
                qa._canonical_source_path(value)
    def test_cli_success_usage_and_validation_error_are_single_line_and_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "file.txt").write_bytes(b"fixture")
            valid = root / "manifest.json"
            valid.write_text(json.dumps(good_manifest()), encoding="utf-8")
            invocations = (
                (["hash-source", str(root)], 0, True),
                (["validate", str(valid)], 0, True),
                ([], qa.CLI_USAGE_EXIT, False),
            )
            for argv, expected_exit, expected_ok in invocations:
                output, errors = io.StringIO(), io.StringIO()
                with self.subTest(argv=argv[:1]), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    self.assertEqual(expected_exit, qa.main(argv))
                self.assertEqual(1, len(output.getvalue().splitlines()))
                self.assertEqual(expected_ok, json.loads(output.getvalue())["ok"])
                if argv and argv[0] == "validate":
                    self.assertEqual("glass-qa-manifest-v2", json.loads(output.getvalue())["schema_version"])
                self.assertEqual("", errors.getvalue())
            bad = root / "private-name.json"
            bad.write_text('{"secret":"must-not-echo"}', encoding="utf-8")
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(2, qa.main(["validate", str(bad)]))
            self.assertNotIn("must-not-echo", output.getvalue())
            self.assertNotIn("private-name", output.getvalue())
            self.assertEqual("", errors.getvalue())
if __name__ == "__main__":
    unittest.main()
