from contextlib import redirect_stdout
import io
import json
import os
from unittest.mock import patch
import unittest

from tools.ops import altare_combined_handoff as handoff


class CombinedHandoffTest(unittest.TestCase):
    def setUp(self):
        self.core = {
            "AMORA_POSTGRES_DSN": "postgresql://fixture:private-dsn@example.invalid:15432/amora",
            "AMORA_SECRET_LOCAL_API_TOKEN": "synthetic-admin-token-" * 3,
            "AMORA_MESSAGING_SERVICE_TOKEN": "synthetic-messaging-token-" * 3,
            "AMORA_STAGING_EXPECTED_HOST": "example.invalid",
            "AMORA_STAGING_EXPECTED_PORT": "15432",
            "AMORA_STAGING_EXPECTED_DATABASE": "amora",
            "AMORA_DISCORD_DM_AUDIO": "1",
            "AMORA_DISCORD_DM_FISH_S3_PILOT": "true",
            "AMORA_DISCORD_DM_STICKER_VISION": "1",
            "AMORA_DISCORD_EARLY_DETAIL_SECTION": "1",
            "GROQ_API_KEY": "synthetic-core-provider",
        }
        self.discord = {
            "DISCORD_BOT_TOKEN": "synthetic-bot-token",
            "AMORA_MESSAGING_SERVICE_TOKEN": self.core["AMORA_MESSAGING_SERVICE_TOKEN"],
            "AMORA_DISCORD_DM_AUDIO": "1",
            "AMORA_DISCORD_DM_AUDIO_OWNER_ID": "111111111111111111",
            "AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID": "222222222222222222",
            "AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED": "1",
            "AMORA_DISCORD_OWNER_VOICE": "1",
        }
        self.target = {"app_uuid": handoff.APP_UUID, "team_uuid": handoff.TEAM_UUID}

    def prepare(self, **opts):
        return handoff.prepare_combined(
            json.dumps(self.core), json.dumps(self.discord), **(self.target | opts),
        )

    def test_destination_pinned_to_exact_identity_and_origin(self):
        for key in ("app_uuid", "team_uuid"):
            with self.subTest(key=key):
                with self.assertRaisesRegex(handoff.EnvHandoffError, "DESTINATION_NOT_VERIFIED"):
                    self.prepare(**{key: "00000000-0000-0000-0000-000000000000"})
        origin = "https://amora-fixture.go.altare.global"
        with self.assertRaisesRegex(handoff.EnvHandoffError, "ORIGIN_NOT_PINNED"):
            self.prepare(public_origin=origin)
        self.assertEqual(
            self.prepare(public_origin=origin, verified_public_origin=origin)
            .core_candidate["AMORA_PUBLIC_ORIGINS"], origin,
        )
        for invalid in (
            "http://amora-fixture.go.altare.global",
            "https://amora-fixture.go.altare.global/",
            "https://amora-fixture.go.altare.global:443",
            "https://amora-fixture.go.altare.global.evil.invalid",
            "https://amora-fixture.go.altare.global@evil.invalid",
            "https://amora-fixture.go.altare.global?bad=1",
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(handoff.EnvHandoffError, "ORIGIN_NOT_CANONICAL"):
                    self.prepare(public_origin=invalid, verified_public_origin=invalid)

    def test_smoke_uses_no_credentials_or_production_backend(self):
        plan = self.prepare()
        self.assertEqual(plan.core_candidate["AMORA_HOST"], "127.0.0.1")
        self.assertEqual(plan.core_candidate["AMORA_PUBLIC_ORIGINS"], "https://localhost")
        self.assertEqual(plan.smoke["AMORA_STORAGE_BACKEND"], "sqlite")
        self.assertEqual(plan.smoke["AMORA_BUNDLE_MODE"], "staging")
        self.assertEqual(plan.smoke["AMORA_MODE"], "local")
        self.assertEqual(plan.smoke["AMORA_HOST"], "127.0.0.1")
        self.assertNotIn("DISCORD_BOT_TOKEN", plan.core_candidate)
        self.assertNotIn("DISCORD_BOT_TOKEN", plan.smoke)
        self.assertNotIn("AMORA_POSTGRES_DSN", plan.smoke)
        self.assertNotIn("AMORA_SECRET_LOCAL_API_TOKEN", plan.smoke)
        self.assertNotIn("GROQ_API_KEY", plan.smoke)
        self.assertNotIn("AMORA_BUNDLE_DISCORD_ACTIVATION", plan.smoke)
        self.assertNotIn("AMORA_PG_PRODUCTION_APPROVAL", plan.core_candidate)

    def test_only_reviewed_worker_features_and_no_old_host_settings(self):
        rejected = {
            "NORTHFLANK_API_TOKEN": "do-not-copy",
            "NF_BACKUP_API_TOKEN": "do-not-copy",
            "AMORA_PCS4_NF_TOKEN": "do-not-copy",
            "ALTARE_TOKEN": "do-not-copy",
            "AMORA_CORE_URL": "https://old.northflank.invalid",
            "AMORA_BUNDLE_DISCORD_ACTIVATION": "do-not-copy",
            "AMORA_PG_PRODUCTION_APPROVAL": "do-not-copy",
            "AMORA_PG_STAGING_APPROVAL": "do-not-copy",
            "AMORA_POSTGRES_CA_PEM": "do-not-copy",
            "AMORA_WEB_SCREENSHOT_BROWSER_TOKEN": "do-not-copy",
            "AMORA_WEB_SCREENSHOT_BROWSER_URL": "https://old.northflank.invalid",
            "AMORA_WEB_BROWSER_TOKEN": "do-not-copy",
            "AMORA_DISCORD_UNVERIFIED_MODE": "do-not-copy",
            "AMORA_IMAGE_ENV_PRIVATE_KEY": "do-not-copy",
            "LD_PRELOAD": "do-not-copy",
        }
        self.core.update(rejected)
        self.core["DISCORD_BOT_TOKEN"] = "must-not-copy-to-core"
        self.discord.update(rejected | {"GROQ_API_KEY": "do-not-copy"})
        p = self.prepare()
        self.assertTrue(p.core_candidate.keys().isdisjoint(rejected))
        self.assertTrue(p.discord_candidate.keys().isdisjoint(rejected))
        self.assertNotIn("GROQ_API_KEY", p.discord_candidate)
        self.assertNotIn("DISCORD_BOT_TOKEN", p.core_candidate)
        self.assertEqual(p.discord_candidate["AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED"], "1")
        self.assertEqual(p.discord_candidate["AMORA_DISCORD_DM_AUDIO_OWNER_ID"], "111111111111111111")
        self.assertEqual(p.core_candidate["AMORA_DISCORD_DM_FISH_S3_PILOT"], "true")
        self.assertEqual(p.core_candidate["AMORA_DISCORD_DM_STICKER_VISION"], "1")
        self.assertEqual(p.core_candidate["AMORA_DISCORD_EARLY_DETAIL_SECTION"], "1")
        self.assertIn("AMORA_DISCORD_DM_AUDIO_OWNER_ID", p.discord_features_present)
        self.assertIn("AMORA_DISCORD_REALTIME", p.discord_features_missing)
        core_only = repr(p)
        self.assertNotIn("synthetic-bot-token", core_only)
        self.assertNotIn("private-dsn", core_only)

    def test_reject_shared_token_or_feature_conflict(self):
        self.discord["AMORA_MESSAGING_SERVICE_TOKEN"] = "not-the-other-" * 3
        with self.assertRaisesRegex(handoff.EnvHandoffError, "SHARED_TOKEN_MISMATCH"):
            self.prepare()
        self.discord["AMORA_MESSAGING_SERVICE_TOKEN"] = self.core["AMORA_MESSAGING_SERVICE_TOKEN"]
        self.discord["AMORA_DISCORD_DM_AUDIO"] = "0"
        with self.assertRaisesRegex(handoff.EnvHandoffError, "SHARED_FEATURE_CONFIG_MISMATCH"):
            self.prepare()

    def test_missing_pins_names_only_and_mismatch_rejected(self):
        self.core.pop("AMORA_STAGING_EXPECTED_PORT")
        self.assertEqual(self.prepare().aiven_pins_missing, ("AMORA_STAGING_EXPECTED_PORT",))
        self.core["AMORA_STAGING_EXPECTED_PORT"] = "12345"
        with self.assertRaisesRegex(handoff.EnvHandoffError, "AIVEN_PIN_MISMATCH"):
            self.prepare()

    def test_duplicate_json_rejected(self):
        with self.assertRaisesRegex(handoff.EnvHandoffError, "DUPLICATE_JSON_KEY"):
            handoff.prepare_combined(
                '{"nested":{"key":"one","key":"two"}}', json.dumps(self.discord), **self.target,
            )

    def test_cli_only_prints_reviewed_names_not_values(self):
        with patch.dict(os.environ, {
            "AMORA_CORE_BUNDLE": json.dumps(self.core),
            "AMORA_DISCORD_BUNDLE": json.dumps(self.discord),
        }, clear=True), redirect_stdout(io.StringIO()) as out:
            status = handoff.main([
                "--app-uuid", handoff.APP_UUID, "--team-uuid", handoff.TEAM_UUID,
            ])
        self.assertEqual(status, 0)
        printed = out.getvalue()
        self.assertIn("AUDIT_PASS_NO_CONFIG_APPLIED", printed)
        for value in (*self.discord.values(), *self.core.values()):
            if value in {"1", "true"}:
                continue
            self.assertNotIn(value, printed)
        self.assertNotIn(handoff.APP_UUID, printed)
        self.assertNotIn(handoff.TEAM_UUID, printed)


if __name__ == "__main__":
    unittest.main()
