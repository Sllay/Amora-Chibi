import copy
import importlib.util
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "pillow_temporary_exception", ROOT / "tools/ci/pillow_temporary_exception.py"
)
policy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(policy)


class TemporaryExceptionTests(unittest.TestCase):
    def setUp(self):
        self.pins = {"pillow": "13.0.0", "other": "1.0"}
        self.report = {"dependencies": [
            {"name": "Pillow", "version": "13.0.0", "vulns": [
                {"id": policy.ADVISORY, "fix_versions": []}
            ]},
            {"name": "other", "version": "1.0", "vulns": []},
        ], "fixes": []}

    def test_only_specific_unfixed_advisory(self):
        policy.check_report(self.report, self.pins, 1)
        cases = []
        for replacement in [
            {"id": "GHSA-other", "fix_versions": []},
            {"id": policy.ADVISORY, "fix_versions": ["13.1.0"]},
        ]:
            report = copy.deepcopy(self.report)
            report["dependencies"][0]["vulns"] = [replacement]
            cases.append(report)
        report = copy.deepcopy(self.report)
        report["dependencies"][1]["vulns"] = [{"id": "GHSA-other", "fix_versions": []}]
        cases.append(report)
        report = copy.deepcopy(self.report)
        report["dependencies"][0]["vulns"] *= 2
        cases.append(report)
        report = copy.deepcopy(self.report)
        report["dependencies"][0]["vulns"] = []
        cases.append(report)
        for report in cases:
            with self.subTest(report=report), self.assertRaises(ValueError):
                policy.check_report(report, self.pins, 1)

    def test_pypi_pip_audit_canonical_cve_is_exact_same_advisory(self):
        report = copy.deepcopy(self.report)
        vuln = report["dependencies"][0]["vulns"][0]
        vuln.update(id=policy.ADVISORY_CVE, aliases=[policy.ADVISORY])
        policy.check_report(report, self.pins, 1)
        for wrong in [
            {"id": policy.ADVISORY_CVE, "aliases": []},
            {"id": policy.ADVISORY_CVE, "aliases": [policy.ADVISORY, "GHSA-other"]},
            {"id": "CVE-other", "aliases": [policy.ADVISORY]},
            {"id": policy.ADVISORY, "aliases": ["CVE-other"]},
        ]:
            vuln.update(wrong)
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                policy.check_report(report, self.pins, 1)

    def test_incomplete_unknown_duplicate_skipped_or_wrong_version_fails_closed(self):
        for edit in [
            lambda d: d.pop(),
            lambda d: d.append(copy.deepcopy(d[0])),
            lambda d: d[1].update(name="unknown"),
            lambda d: d[0].update(version="13.1.0"),
            lambda d: d[1].update(skip_reason="unavailable"),
            lambda d: d[1].pop("vulns"),
        ]:
            report = copy.deepcopy(self.report)
            edit(report["dependencies"])
            with self.assertRaises(ValueError):
                policy.check_report(report, self.pins, 1)

    def test_wrong_scanner_status_blocks(self):
        for status in [0, 2, 127]:
            with self.assertRaises(ValueError):
                policy.check_report(self.report, self.pins, status)

    def test_source_guard_blocks_import_alias_attribute_dynamic_string_and_wildcard(self):
        for source in [
            "from PIL import ImageMath as im",
            "import PIL.ImageMath as im",
            "import PIL as p; p.ImageMath.eval('x')",
            "from importlib import import_module; import_module('PIL.ImageMath')",
            "from PIL import *",
            "getattr(PIL, 'ImageMath')",
        ]:
            with self.subTest(source=source):
                self.assertTrue(policy.contains_imagemath(source))
        self.assertFalse(policy.contains_imagemath("from PIL import Image, ImageChops, ImageOps"))

    def test_current_repository_is_guarded(self):
        self.assertGreater(policy.guard_sources(ROOT), 0)

    def test_future_reference_blocks_actual_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "future.py").write_text("from PIL import ImageMath as im")
            with self.assertRaisesRegex(ValueError, "Prohibited"):
                policy.guard_sources(root)

    def test_pin_must_stay_exact(self):
        self.assertEqual(policy.read_pins(ROOT / "deploy/python.lock")["pillow"], policy.PIN)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lock"
            path.write_text("pillow==13.1.0\n")
            with self.assertRaises(ValueError):
                policy.read_pins(path)

    def test_expiration(self):
        policy.guard_term(date(2027, 1, 14))
        with self.assertRaises(ValueError):
            policy.guard_term(date(2027, 1, 15))

    @patch.object(policy, "urlopen")
    def test_pypi_fix_or_network_error_stops_waiver(self, fetch):
        fetch.side_effect = HTTPError(policy.FIX_URL, 404, "not found", None, None)
        policy.guard_fixed_release()
        fetch.side_effect = None
        fetch.return_value.__enter__.return_value.status = 200
        with self.assertRaisesRegex(ValueError, "published"):
            policy.guard_fixed_release()
        fetch.side_effect = HTTPError(policy.FIX_URL, 503, "unavailable", None, None)
        with self.assertRaises(HTTPError):
            policy.guard_fixed_release()


if __name__ == "__main__":
    unittest.main()
