import base64
from hashlib import sha256
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

# Core CI adds core/, not the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ops import aiven_cutover_rollback as m


class PinTests(unittest.TestCase):
    def setUp(self):
        self.ca = b"demo-only certificate"
        self.pin = {
            "AMORA_POSTGRES_DSN": "postgresql://tester:x@demo.aivencloud.com:1234/demo?host=other.invalid",
            "AMORA_STAGING_EXPECTED_HOST": "demo.aivencloud.com",
            "AMORA_STAGING_EXPECTED_PORT": "1234",
            "AMORA_STAGING_EXPECTED_DATABASE": "demo",
        }

    def test_pin_uses_only_authority_and_not_query_opts(self):
        with patch.object(m, "CA_SHA256", sha256(self.ca).hexdigest()):
            out, pem = m.target(self.pin, base64.b64encode(self.ca).decode())
        self.assertEqual(pem, self.ca)
        self.assertEqual(out["host"], "demo.aivencloud.com")
        self.assertNotIn("options", out)

    def test_missing_independent_pin_fails(self):
        self.pin.pop("AMORA_STAGING_EXPECTED_HOST")
        with patch.object(m, "CA_SHA256", sha256(self.ca).hexdigest()):
            with self.assertRaisesRegex(m.Blocked, "^AIVEN_BACKUP_TARGET_OR_CA_INVALID$"):
                m.target(self.pin, base64.b64encode(self.ca).decode())

    def test_wrong_ca_or_database_fails(self):
        with self.assertRaisesRegex(m.Blocked, "^AIVEN_BACKUP_TARGET_OR_CA_INVALID$"):
            m.target(self.pin, base64.b64encode(self.ca).decode())
        self.pin["AMORA_STAGING_EXPECTED_DATABASE"] = "different"
        with patch.object(m, "CA_SHA256", sha256(self.ca).hexdigest()):
            with self.assertRaisesRegex(m.Blocked, "^AIVEN_BACKUP_TARGET_OR_CA_INVALID$"):
                m.target(self.pin, base64.b64encode(self.ca).decode())

    def test_parity_sql_selects_only_aggregate_counts(self):
        self.assertTrue(m.PARITY_SQL.startswith("SELECT "))
        self.assertEqual(m.PARITY_SQL.count("COUNT(*)"), len(m.TABLES))
        self.assertIn("amora_pg_v18_lab.memory_records", m.PARITY_SQL)
