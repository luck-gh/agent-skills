#!/usr/bin/env python3
"""只读校验资料和工具归档根目录; 通过 stdin 提交 archive_roots, 不归档或删除文件."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve(strict=True).parents[1] / "src"))
from validate_collections import (  # noqa: E402
    CollectionConfigurationError, MAX_INPUT_BYTES, parse_json, validate_archive_roots,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", required=True)
    parser.add_argument("--kind", choices=("materials", "tools"))
    arguments = parser.parse_args()
    try:
        value = parse_json(sys.stdin.buffer.read(MAX_INPUT_BYTES + 1))
        if not isinstance(value, dict) or set(value) != {"archive_roots"}:
            raise CollectionConfigurationError(11, {
                "status": "invalid_configuration", "error": "invalid_archive_roots",
                "variable": "archive_roots",
            })
        checked = validate_archive_roots(value["archive_roots"], kind=arguments.kind)
    except CollectionConfigurationError as error:
        payload = {**error.payload, "variable": "archive_roots"}
        if payload.get("error") == "invalid_collections":
            payload["error"] = "invalid_archive_roots"
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return error.code
    print(json.dumps({"status": "ok", "archive_kinds_checked": list(checked)}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
