#!/usr/bin/env python3
"""离线校验玻璃窗口 QA manifest 并计算规范源码哈希;供真实窗口证据验收使用.

This module reads only the manifest or snapshot root explicitly supplied by the
caller. It never discovers a GUI, invokes a project command, accesses evidence
paths, uses the network, or writes to the project.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import ntpath
import os
import stat
import sys
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable


MAX_MANIFEST_BYTES = 1_048_576
MAX_DEPTH = 32
MAX_NODES = 8192
MAX_STRING_LENGTH = 8192
MAX_ARRAY_ITEMS = 4096
MAX_TIMEOUT_MS = 120_000
MAX_SAMPLE_INTERVAL_MS = 5_000
MAX_RETRIES = 5
MAX_TOTAL_ATTEMPTS = 6
MAX_TOTAL_WALL_BUDGET_MS = 300_000
MAX_CLOCK_SKEW_MS = 1_000
CLI_USAGE_EXIT = 64
MAX_SOURCE_ENTRIES = 100_000
MAX_SOURCE_DEPTH = 64
MAX_SOURCE_FILE_BYTES = 512 * 1024 * 1024
MAX_SOURCE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_SOURCE_PATH_BYTES = 4096
MAX_SOURCE_PAYLOAD_BYTES = 64 * 1024 * 1024
HASH_PATTERN_LENGTH = len("sha256:") + 64
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
LIVE_SCENARIOS = (
    "opaque-occlusion", "red-blue-change", "dynamic-content", "app-desktop-boundary",
    "z-order-change", "wallpaper-leak", "owner-lifecycle",
)
DYNAMIC_SCENARIOS = {"red-blue-change", "dynamic-content", "app-desktop-boundary", "z-order-change"}
TestHook = Callable[[str, Path], None]


class ManifestProblem(ValueError):
    def __init__(self, code: str, path: str, message: str):
        super().__init__(message)
        self.code = code
        self.path = path
        self.message = message


class SourceHashProblem(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class CliUsageProblem(ValueError):
    """Raised without retaining argparse input or usage text."""


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        del message
        raise CliUsageProblem

    def exit(self, status: int = 0, message: str | None = None) -> None:
        del message
        if status:
            raise CliUsageProblem
        raise CliUsageProblem


def _fail(code: str, path: str, message: str) -> None:
    raise ManifestProblem(code, path, message)


def _reject_constant(_: str) -> None:
    _fail("json.nonfinite", "$", "Non-finite JSON numbers are forbidden.")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("json.duplicate-key", "$", "A JSON object contains a duplicate key.")
        result[key] = value
    return result


def load_manifest(path: Path) -> Any:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ManifestProblem("io.read", "$", "The supplied manifest cannot be read.") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        _fail("resource.bytes", "$", "The manifest exceeds the 1 MiB hard limit.")
    if raw.startswith(b"\xef\xbb\xbf"):
        _fail("json.bom", "$", "UTF-8 BOM is forbidden.")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ManifestProblem("json.utf8", "$", "The manifest is not strict UTF-8.") from exc
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=float,
            parse_int=int,
        )
    except ManifestProblem:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise ManifestProblem("json.syntax", "$", "The manifest is not valid strict JSON.") from exc
    _check_resources(value)
    return value


def _check_resources(value: Any) -> None:
    nodes = 0

    def visit(item: Any, depth: int, path: str) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_NODES:
            _fail("resource.nodes", path, "The manifest contains too many values.")
        if depth > MAX_DEPTH:
            _fail("resource.depth", path, "The manifest nesting is too deep.")
        if isinstance(item, str):
            if len(item) > MAX_STRING_LENGTH:
                _fail("resource.string", path, "A string exceeds the hard length limit.")
            if _has_control(item):
                _fail("string.control", path, "Control characters are forbidden.")
        elif isinstance(item, list):
            if len(item) > MAX_ARRAY_ITEMS:
                _fail("resource.array", path, "An array exceeds the hard item limit.")
            for index, child in enumerate(item):
                visit(child, depth + 1, f"{path}[{index}]")
        elif isinstance(item, dict):
            if len(item) > MAX_ARRAY_ITEMS:
                _fail("resource.object", path, "An object exceeds the hard member limit.")
            for key, child in item.items():
                visit(key, depth + 1, f"{path}.*key*")
                visit(child, depth + 1, f"{path}.{key}")
        elif isinstance(item, float) and not math.isfinite(item):
            _fail("json.nonfinite", path, "Non-finite JSON numbers are forbidden.")

    visit(value, 0, "$")


def _has_control(value: str) -> bool:
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _obj(value: Any, path: str, required: Iterable[str], optional: Iterable[str] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail("type.object", path, "Expected an object.")
    required_set = set(required)
    allowed = required_set | set(optional)
    unknown = set(value) - allowed
    if unknown:
        _fail("object.unknown-field", path, "The object contains an unknown field.")
    missing = required_set - set(value)
    if missing:
        _fail("object.missing-field", path, "The object is missing a required field.")
    return value


def _string(value: Any, path: str, *, minimum: int = 1, maximum: int = MAX_STRING_LENGTH) -> str:
    if not isinstance(value, str):
        _fail("type.string", path, "Expected a string.")
    if not minimum <= len(value) <= maximum:
        _fail("string.length", path, "String length is outside the allowed range.")
    if _has_control(value):
        _fail("string.control", path, "Control characters are forbidden.")
    return value


def _enum(value: Any, path: str, choices: Iterable[str]) -> str:
    result = _string(value, path)
    if result not in set(choices):
        _fail("value.enum", path, "Value is not in the allowed set.")
    return result


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        _fail("type.boolean", path, "Expected a boolean.")
    return value


def _integer(value: Any, path: str, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        _fail("type.integer", path, "Expected an integer, not a boolean or floating-point value.")
    if not minimum <= value <= maximum:
        _fail("number.range", path, "Integer is outside the immutable hard range.")
    return value


def _array(value: Any, path: str, minimum: int, maximum: int) -> list[Any]:
    if not isinstance(value, list):
        _fail("type.array", path, "Expected an array.")
    if not minimum <= len(value) <= maximum:
        _fail("array.length", path, "Array length is outside the allowed range.")
    return value


def _hash(value: Any, path: str) -> str:
    result = _string(value, path, minimum=HASH_PATTERN_LENGTH, maximum=HASH_PATTERN_LENGTH)
    if not result.startswith("sha256:") or any(c not in "0123456789abcdef" for c in result[7:]):
        _fail("value.sha256", path, "Expected a lowercase sha256 digest.")
    return result


def _label(value: Any, path: str) -> str:
    result = _string(value, path, maximum=64)
    portable = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    if result[0] not in portable or any(c not in portable + "._-" for c in result):
        _fail("value.label", path, "Expected a portable redacted label.")
    return result


def _timestamp(value: Any, path: str) -> dt.datetime:
    result = _string(value, path, maximum=32)
    if not result.endswith("Z"):
        _fail("value.timestamp", path, "Timestamp must be RFC3339 UTC with a Z suffix.")
    try:
        parsed = dt.datetime.fromisoformat(result[:-1] + "+00:00")
    except ValueError as exc:
        raise ManifestProblem("value.timestamp", path, "Timestamp must be RFC3339 UTC.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != dt.timedelta(0):
        _fail("value.timestamp", path, "Timestamp must be UTC.")
    return parsed


def _relative_path(value: Any, path: str) -> PurePosixPath:
    result = _string(value, path, maximum=1024)
    if "\\" in result or result.startswith("/") or (len(result) >= 2 and result[1] == ":"):
        _fail("path.relative-posix", path, "Path must be a redacted relative POSIX path.")
    candidate = PurePosixPath(result)
    if result != candidate.as_posix() or any(part in ("", ".", "..") for part in candidate.parts):
        _fail("path.normalized", path, "Path must be normalized and cannot contain dot segments.")
    return candidate


def _is_descendant(path: PurePosixPath, root: PurePosixPath) -> bool:
    return len(path.parts) > len(root.parts) and path.parts[: len(root.parts)] == root.parts


def _name_version(value: Any, path: str) -> None:
    item = _obj(value, path, ("name", "version"))
    _string(item["name"], f"{path}.name", maximum=100)
    _string(item["version"], f"{path}.version", maximum=100)


def _bounds(value: Any, path: str) -> None:
    item = _obj(value, path, ("x", "y", "width", "height"))
    _integer(item["x"], f"{path}.x", -1_000_000, 1_000_000)
    _integer(item["y"], f"{path}.y", -1_000_000, 1_000_000)
    _integer(item["width"], f"{path}.width", 1, 1_000_000)
    _integer(item["height"], f"{path}.height", 1, 1_000_000)


def _preference_application(value: Any, path: str) -> tuple[bool, bool]:
    item = _obj(value, path, ("active", "applied"))
    active = _boolean(item["active"], f"{path}.active")
    applied = _boolean(item["applied"], f"{path}.applied")
    if active and not applied:
        _fail("accessibility.preference", path, "An active accessibility preference was not applied.")
    return active, applied


def _evidence_list(
    value: Any,
    path: str,
    root: PurePosixPath,
    run_id: str,
    source_hash: str,
    artifact_hash: str,
    allowed_kinds: tuple[str, ...],
) -> tuple[int, list[dt.datetime]]:
    items = _array(value, path, 0, 256)
    seen: set[PurePosixPath] = set()
    captured_times: list[dt.datetime] = []
    for index, raw_item in enumerate(items):
        item_path = f"{path}[{index}]"
        item = _obj(
            raw_item,
            item_path,
            ("path", "sha256", "captured_at", "run_id", "source_hash", "artifact_sha256", "kind"),
            ("started_at",),
        )
        evidence_path = _relative_path(item["path"], f"{item_path}.path")
        if not _is_descendant(evidence_path, root):
            _fail("path.containment", f"{item_path}.path", "Evidence path is outside its declared root.")
        if evidence_path in seen:
            _fail("evidence.duplicate-path", f"{item_path}.path", "Evidence path is duplicated in its collection.")
        seen.add(evidence_path)
        _hash(item["sha256"], f"{item_path}.sha256")
        captured = _timestamp(item["captured_at"], f"{item_path}.captured_at")
        captured_times.append(captured)
        kind = _enum(item["kind"], f"{item_path}.kind", allowed_kinds)
        if kind == "native-window-recording":
            recording_started = _timestamp(item.get("started_at"), f"{item_path}.started_at")
            if recording_started >= captured:
                _fail("evidence.recording-duration", item_path, "A recording needs a positive capture interval.")
            captured_times.append(recording_started)
        elif "started_at" in item:
            _fail("evidence.recording-field", item_path, "Only a recording may declare a capture start.")
        if _string(item["run_id"], f"{item_path}.run_id", maximum=72) != run_id:
            _fail("reference.run-id", f"{item_path}.run_id", "Evidence references a different run.")
        if _hash(item["source_hash"], f"{item_path}.source_hash") != source_hash:
            _fail("reference.source-hash", f"{item_path}.source_hash", "Evidence references a different source hash.")
        if _hash(item["artifact_sha256"], f"{item_path}.artifact_sha256") != artifact_hash:
            _fail("reference.artifact-hash", f"{item_path}.artifact_sha256", "Evidence references a different artifact hash.")
    return len(items), captured_times


def validate_manifest(manifest: Any) -> None:
    top = _obj(
        manifest,
        "$",
        (
            "schema_version", "run_id", "source", "artifact", "command", "process",
            "environment", "capabilities", "scope", "matrix", "accessibility", "stability",
            "evidence", "timestamps", "conclusion", "unverified",
        ),
        ("live_scene",),
    )
    if _string(top["schema_version"], "$.schema_version") != "glass-qa-manifest-v2":
        _fail("value.schema-version", "$.schema_version", "Unsupported schema version.")
    run_id = _string(top["run_id"], "$.run_id", maximum=72)
    if not run_id.startswith("glass-qa-") or not 17 <= len(run_id) <= 72:
        _fail("value.run-id", "$.run_id", "Run id does not match the required portable form.")
    suffix = run_id[len("glass-qa-"):]
    if not suffix[0].isalnum() or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in suffix):
        _fail("value.run-id", "$.run_id", "Run id does not match the required portable form.")

    source = _obj(top["source"], "$.source", ("revision", "dirty", "algorithm", "source_hash"))
    _string(source["revision"], "$.source.revision", maximum=200)
    _boolean(source["dirty"], "$.source.dirty")
    if _string(source["algorithm"], "$.source.algorithm") != "glass-source-tree-v1":
        _fail("value.source-algorithm", "$.source.algorithm", "Unsupported source hash algorithm.")
    source_hash = _hash(source["source_hash"], "$.source.source_hash")

    artifact = _obj(top["artifact"], "$.artifact", ("build_type", "root", "path", "sha256", "built_at"))
    _enum(artifact["build_type"], "$.artifact.build_type", ("debug", "release", "other"))
    artifact_root = _relative_path(artifact["root"], "$.artifact.root")
    artifact_path = _relative_path(artifact["path"], "$.artifact.path")
    if not _is_descendant(artifact_path, artifact_root):
        _fail("path.containment", "$.artifact.path", "Artifact path is outside its declared root.")
    artifact_hash = _hash(artifact["sha256"], "$.artifact.sha256")
    artifact_built = _timestamp(artifact["built_at"], "$.artifact.built_at")

    command = _obj(top["command"], "$.command", ("invocation", "redacted"))
    _string(command["invocation"], "$.command.invocation", maximum=4096)
    if _boolean(command["redacted"], "$.command.redacted") is not True:
        _fail("privacy.command", "$.command.redacted", "Command must be marked as redacted.")

    process = _obj(top["process"], "$.process", ("pid", "parent_pid", "started_at"))
    _integer(process["pid"], "$.process.pid", 1, 2_147_483_647)
    _integer(process["parent_pid"], "$.process.parent_pid", 0, 2_147_483_647)
    process_started = _timestamp(process["started_at"], "$.process.started_at")

    environment = _obj(top["environment"], "$.environment", ("os", "desktop_shell", "displays", "session", "preferences"))
    _name_version(environment["os"], "$.environment.os")
    _name_version(environment["desktop_shell"], "$.environment.desktop_shell")
    displays = _array(environment["displays"], "$.environment.displays", 1, 8)
    display_labels: set[str] = set()
    display_dpis: set[int] = set()
    for index, raw_display in enumerate(displays):
        path = f"$.environment.displays[{index}]"
        display = _obj(raw_display, path, ("label", "bounds", "dpi_percent"))
        label = _label(display["label"], f"{path}.label")
        if label in display_labels:
            _fail("environment.duplicate-display", f"{path}.label", "Display label is duplicated.")
        display_labels.add(label)
        _bounds(display["bounds"], f"{path}.bounds")
        display_dpis.add(_integer(display["dpi_percent"], f"{path}.dpi_percent", 50, 800))
    session = _obj(environment["session"], "$.environment.session", ("kind",))
    _enum(session["kind"], "$.environment.session.kind", ("local", "remote"))
    preferences = _obj(environment["preferences"], "$.environment.preferences", ("theme", "contrast", "transparency", "motion"))
    _enum(preferences["theme"], "$.environment.preferences.theme", ("light", "dark", "system"))
    contrast_pref = _enum(preferences["contrast"], "$.environment.preferences.contrast", ("standard", "high"))
    transparency_pref = _enum(preferences["transparency"], "$.environment.preferences.transparency", ("standard", "reduced"))
    motion_pref = _enum(preferences["motion"], "$.environment.preferences.motion", ("full", "reduced"))

    capabilities = _obj(top["capabilities"], "$.capabilities", ("material", "transparency", "shape"))
    for axis in ("material", "transparency", "shape"):
        path = f"$.capabilities.{axis}"
        capability = _obj(capabilities[axis], path, ("mode", "evidence_level"))
        mode = _string(capability["mode"], f"{path}.mode", maximum=64)
        if not mode[0].isalnum() or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in mode):
            _fail("value.capability", f"{path}.mode", "Capability mode must be lowercase portable text.")
        _enum(capability["evidence_level"], f"{path}.evidence_level", ("runtime-confirmed", "source-confirmed", "static-inference"))
    material_mode = _enum(capabilities["material"]["mode"], "$.capabilities.material.mode", (
        "live-scene-behind", "wallpaper-backed", "in-app", "static-degraded", "explicit-capture", "unavailable",
    ))

    scope = _obj(top["scope"], "$.scope", ("basis", "states", "dpi_percent"))
    if not _string(scope["basis"], "$.scope.basis", maximum=1000).strip():
        _fail("scope.basis", "$.scope.basis", "Scope needs a project or test-environment basis.")
    states = [_label(value, f"$.scope.states[{index}]") for index, value in enumerate(_array(scope["states"], "$.scope.states", 1, 32))]
    dpis = [_integer(value, f"$.scope.dpi_percent[{index}]", 50, 800) for index, value in enumerate(_array(scope["dpi_percent"], "$.scope.dpi_percent", 1, 16))]
    if len(set(states)) != len(states) or len(set(dpis)) != len(dpis):
        _fail("scope.duplicate", "$.scope", "Declared states and DPI values must be unique.")
    if len(states) * len(dpis) > 128 or not display_dpis.issubset(set(dpis)):
        _fail("scope.coverage", "$.scope", "Scope must cover observed display DPI within the matrix size limit.")
    matrix = _array(top["matrix"], "$.matrix", 1, 128)
    covered: set[tuple[str, int]] = set()
    exact_rows: set[tuple[str, int, str]] = set()
    matrix_results: list[str] = []
    for index, raw_row in enumerate(matrix):
        path = f"$.matrix[{index}]"
        row = _obj(raw_row, path, ("state", "dpi_percent", "display_label", "result"))
        state = _enum(row["state"], f"{path}.state", states)
        dpi = _integer(row["dpi_percent"], f"{path}.dpi_percent", 50, 800)
        if dpi not in dpis:
            _fail("value.dpi", f"{path}.dpi_percent", "DPI is not in the declared scope.")
        label = _label(row["display_label"], f"{path}.display_label")
        if label not in display_labels:
            _fail("reference.display", f"{path}.display_label", "Matrix row references an unknown display label.")
        result = _enum(row["result"], f"{path}.result", ("pass", "fail", "incomplete"))
        key = (state, dpi, label)
        if key in exact_rows:
            _fail("matrix.duplicate-row", path, "State/DPI/display row is duplicated.")
        exact_rows.add(key)
        covered.add((state, dpi))
        matrix_results.append(result)
    required_pairs = {(state, dpi) for state in states for dpi in dpis}
    if covered != required_pairs:
        _fail("matrix.coverage", "$.matrix", "The required state/DPI matrix is incomplete.")

    accessibility = _obj(
        top["accessibility"],
        "$.accessibility",
        (
            "standard", "contrast_result", "keyboard_operable", "focus_visible",
            "non_color_cues", "text_scaling_safe", "reduced_motion",
            "reduced_transparency", "high_contrast",
        ),
    )
    if _string(accessibility["standard"], "$.accessibility.standard") != "WCAG 2.2 AA":
        _fail("accessibility.standard", "$.accessibility.standard", "WCAG 2.2 AA is the minimum standard.")
    contrast_result = _enum(accessibility["contrast_result"], "$.accessibility.contrast_result", ("pass", "fail", "not-measured"))
    accessibility_flags = [
        _boolean(accessibility["keyboard_operable"], "$.accessibility.keyboard_operable"),
        _boolean(accessibility["focus_visible"], "$.accessibility.focus_visible"),
        _boolean(accessibility["non_color_cues"], "$.accessibility.non_color_cues"),
        _boolean(accessibility["text_scaling_safe"], "$.accessibility.text_scaling_safe"),
    ]
    motion_active, _ = _preference_application(accessibility["reduced_motion"], "$.accessibility.reduced_motion")
    transparency_active, _ = _preference_application(accessibility["reduced_transparency"], "$.accessibility.reduced_transparency")
    contrast_active, _ = _preference_application(accessibility["high_contrast"], "$.accessibility.high_contrast")
    if motion_active != (motion_pref == "reduced"):
        _fail("reference.preference", "$.accessibility.reduced_motion.active", "Accessibility state disagrees with environment preferences.")
    if transparency_active != (transparency_pref == "reduced"):
        _fail("reference.preference", "$.accessibility.reduced_transparency.active", "Accessibility state disagrees with environment preferences.")
    if contrast_active != (contrast_pref == "high"):
        _fail("reference.preference", "$.accessibility.high_contrast.active", "Accessibility state disagrees with environment preferences.")

    stability = _obj(
        top["stability"],
        "$.stability",
        ("timeout_ms", "sample_interval_ms", "max_retries", "total_attempts", "total_wall_budget_ms", "condition", "attempts", "final_state"),
    )
    timeout = _integer(stability["timeout_ms"], "$.stability.timeout_ms", 1, MAX_TIMEOUT_MS)
    interval = _integer(stability["sample_interval_ms"], "$.stability.sample_interval_ms", 10, MAX_SAMPLE_INTERVAL_MS)
    retries = _integer(stability["max_retries"], "$.stability.max_retries", 0, MAX_RETRIES)
    attempts = _integer(stability["total_attempts"], "$.stability.total_attempts", 1, MAX_TOTAL_ATTEMPTS)
    wall_budget = _integer(stability["total_wall_budget_ms"], "$.stability.total_wall_budget_ms", 1, MAX_TOTAL_WALL_BUDGET_MS)
    if interval > timeout:
        _fail("stability.interval", "$.stability.sample_interval_ms", "Sample interval cannot exceed per-attempt timeout.")
    if attempts != retries + 1:
        _fail("stability.attempts", "$.stability.total_attempts", "Total attempts must equal max retries plus one.")
    if wall_budget < timeout or wall_budget > timeout * attempts:
        _fail("stability.wall-budget", "$.stability.total_wall_budget_ms", "Total wall budget violates the cross-field bounds.")
    _string(stability["condition"], "$.stability.condition", maximum=1000)
    attempt_rows = _array(stability["attempts"], "$.stability.attempts", 1, MAX_TOTAL_ATTEMPTS)
    if len(attempt_rows) > attempts:
        _fail("stability.attempt-count", "$.stability.attempts", "Recorded attempts exceed the declared total-attempt limit.")
    attempt_results: list[str] = []
    attempt_times: list[tuple[dt.datetime, dt.datetime]] = []
    elapsed_values: list[int] = []
    for index, raw_attempt in enumerate(attempt_rows):
        path = f"$.stability.attempts[{index}]"
        attempt = _obj(raw_attempt, path, ("attempt", "started_at", "finished_at", "elapsed_ms", "result"))
        if _integer(attempt["attempt"], f"{path}.attempt", 1, MAX_TOTAL_ATTEMPTS) != index + 1:
            _fail("stability.attempt-order", f"{path}.attempt", "Attempt numbers must be contiguous and one-based.")
        attempt_started = _timestamp(attempt["started_at"], f"{path}.started_at")
        attempt_finished = _timestamp(attempt["finished_at"], f"{path}.finished_at")
        if attempt_finished < attempt_started:
            _fail("stability.attempt-time", f"{path}.finished_at", "Attempt finish time precedes its start time.")
        elapsed = _integer(attempt["elapsed_ms"], f"{path}.elapsed_ms", 0, MAX_TIMEOUT_MS)
        wall_elapsed_ms = (attempt_finished - attempt_started).total_seconds() * 1000
        if elapsed > timeout or wall_elapsed_ms > timeout:
            _fail("stability.attempt-timeout", path, "Attempt duration exceeds the per-attempt timeout.")
        if abs(wall_elapsed_ms - elapsed) > MAX_CLOCK_SKEW_MS:
            _fail("stability.clock-skew", path, "Monotonic and wall-clock attempt durations disagree.")
        if attempt_times and attempt_started < attempt_times[-1][1]:
            _fail("stability.attempt-overlap", f"{path}.started_at", "Attempts must be serial and non-overlapping.")
        attempt_times.append((attempt_started, attempt_finished))
        elapsed_values.append(elapsed)
        attempt_results.append(_enum(attempt["result"], f"{path}.result", ("stable", "timeout", "unknown")))
    if any(result == "stable" for result in attempt_results[:-1]):
        _fail("stability.after-stable", "$.stability.attempts", "No attempt may follow a stable result.")
    if sum(elapsed_values) > wall_budget:
        _fail("stability.elapsed-budget", "$.stability.attempts", "Total monotonic attempt time exceeds the wall budget.")
    attempt_span_ms = (attempt_times[-1][1] - attempt_times[0][0]).total_seconds() * 1000
    if attempt_span_ms > wall_budget:
        _fail("stability.wall-span", "$.stability.attempts", "Attempt wall-clock span exceeds the wall budget.")
    final_state = _obj(stability["final_state"], "$.stability.final_state", ("state", "generation", "bounds"))
    _enum(final_state["state"], "$.stability.final_state.state", states)
    _integer(final_state["generation"], "$.stability.final_state.generation", 0, 2_147_483_647)
    _bounds(final_state["bounds"], "$.stability.final_state.bounds")

    evidence = _obj(top["evidence"], "$.evidence", ("root", "screenshots", "traces", "logs"))
    evidence_root = _relative_path(evidence["root"], "$.evidence.root")
    if _is_descendant(evidence_root, artifact_root) or _is_descendant(artifact_root, evidence_root) or evidence_root == artifact_root:
        _fail("path.roots-overlap", "$.evidence.root", "Artifact and evidence roots must not overlap.")
    evidence_count = 0
    evidence_times: list[dt.datetime] = []
    evidence_by_path: dict[str, dict[str, Any]] = {}
    kinds = {
        "screenshots": ("native-window-still", "native-window-recording"),
        "traces": ("runtime-trace",), "logs": ("diagnostic-log",),
    }
    for collection in ("screenshots", "traces", "logs"):
        collection_count, collection_times = _evidence_list(
            evidence[collection], f"$.evidence.{collection}", evidence_root, run_id, source_hash, artifact_hash, kinds[collection]
        )
        evidence_count += collection_count
        evidence_times.extend(collection_times)
        for item in evidence[collection]:
            if item["path"] in evidence_by_path:
                _fail("evidence.duplicate-path", "$.evidence", "Evidence paths must be unique across collections.")
            evidence_by_path[item["path"]] = item

    timestamps = _obj(top["timestamps"], "$.timestamps", ("run_started_at", "run_finished_at"))
    started = _timestamp(timestamps["run_started_at"], "$.timestamps.run_started_at")
    finished = _timestamp(timestamps["run_finished_at"], "$.timestamps.run_finished_at")
    if finished < started:
        _fail("timestamps.order", "$.timestamps.run_finished_at", "Run finish time precedes start time.")
    if not started <= process_started <= finished:
        _fail("timestamps.process-window", "$.process.started_at", "Process start is outside the run window.")
    if artifact_built > process_started or artifact_built > finished:
        _fail("timestamps.artifact", "$.artifact.built_at", "Artifact completion is after process start or run finish.")
    for index, (attempt_started, attempt_finished) in enumerate(attempt_times):
        if attempt_started < process_started or attempt_started < started or attempt_finished > finished:
            _fail("timestamps.attempt-window", f"$.stability.attempts[{index}]", "Attempt is outside the process/run window.")
    for captured_at in evidence_times:
        if captured_at < process_started or captured_at < attempt_times[-1][1] or captured_at > finished:
            _fail("timestamps.evidence-window", "$.evidence", "Evidence completion is outside the post-attempt process/run window.")

    conclusion = _enum(top["conclusion"], "$.conclusion", ("pass", "fail", "incomplete"))
    live_results: list[str] = []
    if "live_scene" in top:
        live = _obj(top["live_scene"], "$.live_scene", ("window_structure", "backdrop_owner_hwnd", "ui_hwnd", "checks"))
        structure = _enum(live["window_structure"], "$.live_scene.window_structure", ("single-window", "dual-window"))
        handles = []
        for field in ("backdrop_owner_hwnd", "ui_hwnd"):
            handle = _string(live[field], f"$.live_scene.{field}", maximum=18)
            if not handle.startswith("0x") or any(c not in "0123456789abcdefABCDEF" for c in handle[2:]) or len(handle) < 3 or int(handle[2:], 16) == 0:
                _fail("live.hwnd", f"$.live_scene.{field}", "A nonzero hexadecimal HWND is required.")
            handles.append(int(handle[2:], 16))
        if (handles[0] == handles[1]) != (structure == "single-window"):
            _fail("live.owner", "$.live_scene", "Window identities disagree with the ownership structure.")
        seen_scenarios: set[str] = set()
        for index, raw_check in enumerate(_array(live["checks"], "$.live_scene.checks", 1, len(LIVE_SCENARIOS))):
            path = f"$.live_scene.checks[{index}]"
            check = _obj(raw_check, path, ("scenario", "result", "evidence_paths"))
            scenario = _enum(check["scenario"], f"{path}.scenario", LIVE_SCENARIOS)
            if scenario in seen_scenarios:
                _fail("live.duplicate-scenario", path, "Live scene scenario is duplicated.")
            seen_scenarios.add(scenario)
            result = _enum(check["result"], f"{path}.result", ("pass", "fail", "incomplete"))
            live_results.append(result)
            linked = []
            linked_paths: set[str] = set()
            for value in _array(check["evidence_paths"], f"{path}.evidence_paths", 0, 32):
                reference = _relative_path(value, f"{path}.evidence_paths").as_posix()
                if reference not in evidence_by_path or reference in linked_paths:
                    _fail("live.evidence-reference", path, "Live evidence must reference unique items from this run.")
                linked_paths.add(reference)
                linked.append(evidence_by_path[reference])
            if result == "pass":
                visual = [item for item in linked if item["kind"].startswith("native-window-")]
                if scenario == "owner-lifecycle":
                    if not any(item["kind"] == "runtime-trace" for item in linked):
                        _fail("live.owner-evidence", path, "Ownership and cleanup need a linked runtime trace.")
                elif not visual:
                    _fail("live.visual-evidence", path, "A visual scenario requires native-window evidence.")
                if scenario in DYNAMIC_SCENARIOS:
                    distinct_frames = {(item["captured_at"], item["sha256"]) for item in visual if item["kind"] == "native-window-still"}
                    has_sequence = len({time for time, _ in distinct_frames}) >= 2 and len({digest for _, digest in distinct_frames}) >= 2
                    if not has_sequence and not any(item["kind"] == "native-window-recording" for item in visual):
                        _fail("live.dynamic-evidence", path, "A dynamic scenario requires a recording or distinct native frames over time.")
        if conclusion == "pass" and seen_scenarios != set(LIVE_SCENARIOS):
            _fail("live.coverage", "$.live_scene.checks", "All live scene scenarios must be covered.")
    unverified = _array(top["unverified"], "$.unverified", 0, 128)
    for index, item in enumerate(unverified):
        _string(item, f"$.unverified[{index}]", maximum=500)
    if "unknown" in attempt_results and conclusion != "incomplete":
        _fail("conclusion.unknown-attempt", "$.conclusion", "An unknown attempt requires an incomplete conclusion.")
    if "unknown" in attempt_results and not unverified:
        _fail("conclusion.unknown-unverified", "$.unverified", "An unknown attempt requires at least one unverified item.")
    if "unknown" not in attempt_results and "timeout" in attempt_results and conclusion != "fail":
        _fail("conclusion.timeout-attempt", "$.conclusion", "A timed-out attempt requires a fail conclusion.")
    if conclusion == "pass":
        if material_mode != "live-scene-behind" or capabilities["material"]["evidence_level"] != "runtime-confirmed":
            _fail("conclusion.live-material", "$.capabilities.material", "A full pass requires runtime-confirmed live scene-behind material.")
        if "live_scene" not in top or any(result != "pass" for result in live_results):
            _fail("conclusion.live-checks", "$.live_scene", "A full pass requires all linked live scene checks to pass.")
        if any(result != "stable" for result in attempt_results):
            _fail("conclusion.stability", "$.conclusion", "A pass conclusion requires every attempt to be stable.")
        if any(result != "pass" for result in matrix_results):
            _fail("conclusion.matrix", "$.conclusion", "A pass conclusion requires every matrix row to pass.")
        if contrast_result != "pass" or not all(accessibility_flags):
            _fail("conclusion.accessibility", "$.conclusion", "A pass conclusion requires every accessibility baseline to pass.")
        if evidence_count == 0:
            _fail("conclusion.evidence", "$.conclusion", "A pass conclusion requires linked evidence.")
        if unverified:
            _fail("conclusion.unverified", "$.unverified", "A pass conclusion cannot contain unverified items.")


def validate_manifest_file(path: Path) -> None:
    validate_manifest(load_manifest(path))


def _is_reparse(metadata: os.stat_result) -> bool:
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse_flag)


def _fingerprint(metadata: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        stat.S_IFMT(metadata.st_mode),
        metadata.st_size,
        metadata.st_mtime_ns,
    )


def _safe_lstat(path: Path) -> os.stat_result:
    try:
        metadata = path.lstat()
    except (OSError, UnicodeError) as exc:
        raise SourceHashProblem("source.unreadable", "A source entry cannot be read safely.") from exc
    if stat.S_ISLNK(metadata.st_mode) or _is_reparse(metadata):
        raise SourceHashProblem("source.reparse", "A symlink or reparse point is forbidden.")
    return metadata


def _canonical_source_path(relative: os.PathLike[str] | str) -> str:
    try:
        raw = os.fspath(relative)
    except (TypeError, UnicodeError) as exc:
        raise SourceHashProblem("source.path-encoding", "A source path is not valid strict UTF-8.") from exc
    if not isinstance(raw, str):
        raise SourceHashProblem("source.path-encoding", "A source path is not valid strict UTF-8.")
    drive, _ = ntpath.splitdrive(raw)
    if (
        not raw
        or drive
        or raw.startswith(("/", "\\"))
        or "\\" in raw
        or Path(raw).is_absolute()
    ):
        raise SourceHashProblem("source.path", "A source path is not canonical or contained.")
    normalized = unicodedata.normalize("NFC", raw)
    try:
        encoded = normalized.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise SourceHashProblem("source.path-encoding", "A source path is not valid strict UTF-8.") from exc
    if len(encoded) > MAX_SOURCE_PATH_BYTES:
        raise SourceHashProblem("source.limit.path-bytes", "A source path exceeds the immutable UTF-8 byte limit.")
    candidate = PurePosixPath(normalized)
    if (
        not normalized
        or candidate.is_absolute()
        or normalized != candidate.as_posix()
        or any(part in ("", ".", "..") for part in candidate.parts)
        or _has_control(normalized)
    ):
        raise SourceHashProblem("source.path", "A source path is not canonical or contained.")
    return candidate.as_posix()


def compute_source_hash(root: Path, *, _test_hook: TestHook | None = None) -> str:
    """Return glass-source-tree-v1 hash for an explicit snapshot root.

    ``_test_hook`` exists only for deterministic race tests and must not be used by
    production callers.
    """

    root = Path(root)
    root_before = _safe_lstat(root)
    if not stat.S_ISDIR(root_before.st_mode):
        raise SourceHashProblem("source.root", "The supplied source root is not a directory.")

    entries: list[dict[str, Any]] = []
    normalized_seen: set[str] = set()
    folded_seen: set[str] = set()
    total_source_bytes = 0
    canonical_payload_bytes = 2  # []

    def prepare(relative: PurePosixPath) -> str:
        if len(relative.parts) > MAX_SOURCE_DEPTH:
            raise SourceHashProblem("source.limit.depth", "Source nesting exceeds the immutable depth limit.")
        if len(entries) >= MAX_SOURCE_ENTRIES:
            raise SourceHashProblem("source.limit.entries", "Source entry count exceeds the immutable limit.")
        canonical = _canonical_source_path(relative)
        folded = canonical.casefold()
        if canonical in normalized_seen or folded in folded_seen:
            raise SourceHashProblem("source.path-collision", "Canonical source paths collide.")
        normalized_seen.add(canonical)
        folded_seen.add(folded)
        return canonical

    def register(canonical: str, entry_type: str, size: int, content_hash: str) -> None:
        nonlocal canonical_payload_bytes
        if len(entries) >= MAX_SOURCE_ENTRIES:
            raise SourceHashProblem("source.limit.entries", "Source entry count exceeds the immutable limit.")
        entry = {"content_sha256": content_hash, "path": canonical, "size": size, "type": entry_type}
        encoded_entry = json.dumps(
            entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8", errors="strict")
        next_payload_bytes = canonical_payload_bytes + len(encoded_entry) + (1 if entries else 0)
        if next_payload_bytes > MAX_SOURCE_PAYLOAD_BYTES:
            raise SourceHashProblem("source.limit.payload-bytes", "Canonical source payload exceeds the immutable byte limit.")
        entries.append(entry)
        canonical_payload_bytes = next_payload_bytes

    def check_payload_capacity(canonical: str, entry_type: str, size: int, content_hash: str) -> None:
        entry = {"content_sha256": content_hash, "path": canonical, "size": size, "type": entry_type}
        encoded_entry = json.dumps(
            entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8", errors="strict")
        projected = canonical_payload_bytes + len(encoded_entry) + (1 if entries else 0)
        if projected > MAX_SOURCE_PAYLOAD_BYTES:
            raise SourceHashProblem("source.limit.payload-bytes", "Canonical source payload exceeds the immutable byte limit.")

    def check_file_size(size: int) -> None:
        if size < 0 or size > MAX_SOURCE_FILE_BYTES:
            raise SourceHashProblem("source.limit.file-bytes", "A source file exceeds the immutable byte limit.")
        if total_source_bytes + size > MAX_SOURCE_TOTAL_BYTES:
            raise SourceHashProblem("source.limit.total-bytes", "Total source bytes exceed the immutable limit.")

    def iter_children(directory: Path):
        try:
            with os.scandir(directory) as iterator:
                while True:
                    try:
                        yield next(iterator)
                    except StopIteration:
                        break
        except (OSError, UnicodeError) as exc:
            raise SourceHashProblem("source.unreadable", "A source directory cannot be enumerated safely.") from exc

    def walk(directory: Path, relative_directory: PurePosixPath) -> None:
        nonlocal total_source_bytes
        directory_before = _safe_lstat(directory)
        if not stat.S_ISDIR(directory_before.st_mode):
            raise SourceHashProblem("source.race", "A source directory changed during hashing.")
        for child in iter_children(directory):
            child_path = Path(child.path)
            relative = relative_directory / child.name
            if not relative_directory.parts and child.name == ".git":
                before = _safe_lstat(child_path)
                if not stat.S_ISDIR(before.st_mode):
                    raise SourceHashProblem("source.git-metadata", "Root .git metadata is not a safe ordinary directory.")
                after = _safe_lstat(child_path)
                if _fingerprint(before) != _fingerprint(after):
                    raise SourceHashProblem("source.race", "Root .git metadata changed before exclusion.")
                continue
            canonical = prepare(relative)
            before = _safe_lstat(child_path)
            if stat.S_ISDIR(before.st_mode):
                register(canonical, "directory", 0, EMPTY_SHA256)
                walk(child_path, relative)
            elif stat.S_ISREG(before.st_mode):
                check_file_size(before.st_size)
                check_payload_capacity(canonical, "file", before.st_size, "0" * 64)
                flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                try:
                    descriptor = os.open(child_path, flags)
                except (OSError, UnicodeError) as exc:
                    raise SourceHashProblem("source.unreadable", "A source file cannot be opened safely.") from exc
                digest = hashlib.sha256()
                bytes_read = 0
                try:
                    try:
                        opened_before = os.fstat(descriptor)
                    except OSError as exc:
                        raise SourceHashProblem("source.unreadable", "A source file handle cannot be inspected safely.") from exc
                    if not stat.S_ISREG(opened_before.st_mode) or _is_reparse(opened_before):
                        raise SourceHashProblem("source.reparse", "A source file handle is not a safe regular file.")
                    if _fingerprint(before) != _fingerprint(opened_before):
                        raise SourceHashProblem("source.race", "A source file changed before it was opened.")
                    check_file_size(opened_before.st_size)
                    while True:
                        try:
                            chunk = os.read(descriptor, 1024 * 1024)
                        except OSError as exc:
                            raise SourceHashProblem("source.unreadable", "A source file cannot be read safely.") from exc
                        if not chunk:
                            break
                        bytes_read += len(chunk)
                        if bytes_read > MAX_SOURCE_FILE_BYTES:
                            raise SourceHashProblem("source.limit.file-bytes", "A source file exceeds the immutable byte limit.")
                        if total_source_bytes + bytes_read > MAX_SOURCE_TOTAL_BYTES:
                            raise SourceHashProblem("source.limit.total-bytes", "Total source bytes exceed the immutable limit.")
                        digest.update(chunk)
                    if _test_hook is not None:
                        _test_hook("after-file-read", child_path)
                    try:
                        opened_after = os.fstat(descriptor)
                    except OSError as exc:
                        raise SourceHashProblem("source.unreadable", "A source file handle cannot be inspected safely.") from exc
                finally:
                    try:
                        os.close(descriptor)
                    except OSError as exc:
                        raise SourceHashProblem("source.unreadable", "A source file handle cannot be closed safely.") from exc
                after = _safe_lstat(child_path)
                if _fingerprint(opened_before) != _fingerprint(opened_after) or _fingerprint(before) != _fingerprint(after):
                    raise SourceHashProblem("source.race", "A source file changed while it was hashed.")
                if bytes_read != opened_after.st_size:
                    raise SourceHashProblem("source.race", "A source file size changed while it was hashed.")
                total_source_bytes += bytes_read
                register(canonical, "file", opened_after.st_size, digest.hexdigest())
            else:
                raise SourceHashProblem("source.special", "A non-file, non-directory source entry is forbidden.")
        if _test_hook is not None:
            _test_hook("after-directory-scan", directory)
        directory_after = _safe_lstat(directory)
        if _fingerprint(directory_before) != _fingerprint(directory_after):
            raise SourceHashProblem("source.race", "A source directory changed while it was enumerated.")

    walk(root, PurePosixPath())
    root_after = _safe_lstat(root)
    if _fingerprint(root_before) != _fingerprint(root_after):
        raise SourceHashProblem("source.race", "The source root changed while it was hashed.")
    if len(entries) > MAX_SOURCE_ENTRIES or canonical_payload_bytes > MAX_SOURCE_PAYLOAD_BYTES:
        raise SourceHashProblem("source.limit.payload-bytes", "Canonical source payload exceeds an immutable resource limit.")
    entries.sort(key=lambda item: item["path"].encode("utf-8", errors="strict"))
    payload = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8", errors="strict"
    )
    if len(payload) != canonical_payload_bytes or len(payload) > MAX_SOURCE_PAYLOAD_BYTES:
        raise SourceHashProblem("source.limit.payload-bytes", "Canonical source payload exceeds the immutable byte limit.")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _ok_payload(**extra: Any) -> dict[str, Any]:
    return {"ok": True, **extra}


def _error_payload(code: str, path: str, message: str) -> dict[str, Any]:
    return {"ok": False, "errors": [{"code": code, "path": path, "message": message}]}


def _parse_cli(argv: list[str] | None) -> argparse.Namespace:
    parser = SafeArgumentParser(add_help=False, usage=argparse.SUPPRESS)
    subparsers = parser.add_subparsers(dest="action", required=True)
    validate_parser = subparsers.add_parser("validate", add_help=False, usage=argparse.SUPPRESS)
    validate_parser.add_argument("manifest", type=Path)
    hash_parser = subparsers.add_parser("hash-source", add_help=False, usage=argparse.SUPPRESS)
    hash_parser.add_argument("root", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parse_cli(argv)
        if args.action == "validate":
            validate_manifest_file(args.manifest)
            payload = _ok_payload(schema_version="glass-qa-manifest-v2")
        else:
            payload = _ok_payload(algorithm="glass-source-tree-v1", source_hash=compute_source_hash(args.root))
        print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
        return 0
    except CliUsageProblem:
        print(json.dumps(_error_payload("cli.usage_error", "$", "Invalid command arguments."), sort_keys=True, separators=(",", ":")))
        return CLI_USAGE_EXIT
    except ManifestProblem as exc:
        print(json.dumps(_error_payload(exc.code, exc.path, exc.message), sort_keys=True, separators=(",", ":")))
        return 2
    except SourceHashProblem as exc:
        print(json.dumps(_error_payload(exc.code, "$", exc.message), sort_keys=True, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
