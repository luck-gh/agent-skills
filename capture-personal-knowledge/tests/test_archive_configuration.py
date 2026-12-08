"""用隔离目录验证归档配置和笔记配置的职责分离, 不访问用户资料库."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("archive_collection_validation", ROOT / "src/validate_collections.py")
validation = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = validation
spec.loader.exec_module(validation)


class ArchiveConfigurationTests(unittest.TestCase):
    def test_archive_roots_are_distinct_and_read_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            materials = root / "materials"
            tools = root / "tools"
            materials.mkdir()
            tools.mkdir()
            before = sorted(root.rglob('*'))
            checked = validation.validate_archive_roots({"materials": str(materials), "tools": str(tools)})
            self.assertEqual({"materials", "tools"}, set(checked))
            self.assertEqual(before, sorted(root.rglob('*')))

    def test_selected_kind_does_not_probe_unrelated_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / "tools"
            tools.mkdir()
            absent = root / "offline-materials"
            roots = {"materials": str(absent), "tools": str(tools)}
            self.assertEqual({"tools": str(tools)}, validation.validate_archive_roots(roots, kind="tools"))
            with self.assertRaises(validation.CollectionConfigurationError) as caught:
                validation.validate_archive_roots(roots, kind="materials")
            self.assertEqual("archive_roots", caught.exception.payload["variable"])
            self.assertFalse(absent.exists())

    def test_note_scope_is_preserved_with_offline_archive_roots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "notes").mkdir()
            values = {"collections": [{"id": "notes", "root": str(root),
                "scope": {"include": ["notes"], "exclude": []}, "format_profile": "plain-v1"}],
                "archive_roots": {"materials": str(root / "offline-materials"), "tools": str(root / "offline-tools")}}
            checked = validation.validate_variables(values)
            self.assertEqual(("notes",), checked[0].include)
            self.assertFalse((root / "offline-materials").exists())

    def test_note_only_configuration_remains_a_supported_route(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "notes").mkdir()
            values = {"collections": [{"id": "notes", "root": str(root),
                "scope": {"include": ["notes"], "exclude": []}, "format_profile": "plain-v1"}]}
            self.assertEqual("notes", validation.validate_variables(values)[0].id)

    def test_invalid_archive_fields_are_explicit_errors(self):
        with tempfile.TemporaryDirectory() as temporary:
            roots = {"materials": str(Path(temporary) / 'materials'), "tools": str(Path(temporary) / 'tools')}
            cases = [None, {}, {"tools": roots['tools']}, {**roots, 'extra': 'unexpected'},
                     {**roots, 'tools': 'relative-path'}, {**roots, 'tools': roots['materials']},
                     {**roots, 'tools': str(Path(temporary) / '..' / 'escape')}]
            for case in cases:
                with self.subTest(case=case), self.assertRaises(validation.CollectionConfigurationError) as caught:
                    validation.validate_archive_roots(case, check_locations=False)
                self.assertEqual('archive_roots', caught.exception.payload['variable'])

    def test_selected_archive_root_rejects_reparse_point(self):
        with tempfile.TemporaryDirectory() as temporary:
            roots = {"materials": str(Path(temporary) / 'materials'), "tools": str(Path(temporary) / 'tools')}
            Path(roots['tools']).mkdir()
            with patch.object(validation, '_is_reparse', return_value=True):
                with self.assertRaises(validation.CollectionConfigurationError):
                    validation.validate_archive_roots(roots, kind='tools')

    def test_cli_checks_roots_without_echoing_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            roots = {"materials": str(Path(temporary) / 'materials'), "tools": str(Path(temporary) / 'tools')}
            Path(roots['tools']).mkdir()
            result = subprocess.run([sys.executable, '-X', 'utf8', '-B',
                str(ROOT / 'scripts/validate_archive_roots.py'), '--json', '--kind', 'tools'],
                input=json.dumps({'archive_roots': roots}), text=True, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual({'status': 'ok', 'archive_kinds_checked': ['tools']}, json.loads(result.stdout))
            self.assertNotIn(temporary, result.stdout)

    def test_cli_rejects_duplicate_json_keys_and_extra_fields(self):
        for raw in ['{"archive_roots":{},"archive_roots":{}}', '{"archive_roots":{},"other":true}']:
            result = subprocess.run([sys.executable, '-X', 'utf8', '-B',
                str(ROOT / 'scripts/validate_archive_roots.py'), '--json'],
                input=raw, text=True, capture_output=True)
            self.assertEqual(11, result.returncode)
            self.assertEqual('invalid_archive_roots', json.loads(result.stdout)['error'])


if __name__ == '__main__':
    unittest.main()
