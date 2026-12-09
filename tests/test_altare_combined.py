import http.server
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import threading
import time
import unittest

PATH = Path(__file__).resolve().parents[1] / "deploy/altare/combined/supervisor.py"
spec = importlib.util.spec_from_file_location("altare_combined_supervisor", PATH)
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)


def production(**extra):
    return {
        "AMORA_BUNDLE_MODE": "production",
        "AMORA_BUNDLE_DISCORD_ACTIVATION": bundle.ACTIVATE,
        "DISCORD_BOT_TOKEN": "synthetic-worker-credential",
        "AMORA_MESSAGING_SERVICE_TOKEN": "m" * 32,
        **extra,
    }


class BundleTest(unittest.TestCase):
    def test_safe_default_and_activation(self):
        port, core, worker = bundle.prepare({"SERVER_PORT": "9865", "AMORA_MODE": "local"})
        self.assertEqual((port, core["PORT"], worker), (9865, "9865", None))
        for env in (
            {"DISCORD_BOT_TOKEN": "unexpected"},
            {"AMORA_PG_PRODUCTION_APPROVAL": "unexpected"},
            {"AMORA_BUNDLE_DISCORD_ACTIVATION": bundle.ACTIVATE},
            {"AMORA_IMAGE_ENV_PRIVATE_KEY": "unexpected"},
            {"PORT": "0"}, {"PORT": "12.3"},
            production(AMORA_MODE="local"),
            production(AMORA_BUNDLE_DISCORD_ACTIVATION=""),
            production(AMORA_BUNDLE_DISCORD_ACTIVATION="yes"),
            production(DISCORD_BOT_TOKEN=""),
            production(AMORA_MESSAGING_SERVICE_TOKEN="short"),
        ):
            with self.subTest(keys=sorted(env)):
                with self.assertRaises(bundle.ConfigError):
                    bundle.prepare(env)

    def test_only_core_gets_port_admin_database_and_provider_secrets(self):
        _port, core, worker = bundle.prepare(production(
            PORT="8080", SERVER_PORT="8081",
            AMORA_SECRET_LOCAL_API_TOKEN="do-not-pass-to-worker",
            AMORA_POSTGRES_DSN="do-not-pass-to-worker",
            GROQ_API_KEY="do-not-pass-to-worker",
            AMORA_CORE_URL="https://not-used.invalid",
            AMORA_WORKER_HEALTH_PORT="8080",
            AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED="1",
            DISCORD_APPLICATION_ID="111111111111111111",
            AMORA_DISCORD_CLEANUP_RECEIPTS_PATH="/data/synthetic/receipts.sqlite",
            AMORA_DISCORD_POLLINATIONS_KEY="sk_synthetic_worker_only",
            AMORA_DISCORD_POLLINATIONS_OWNER_ID="333333333333333333",
            DISCORD_TEST_GUILD_ID="222222222222222222",
        ))
        for key in ("DISCORD_BOT_TOKEN", "DISCORD_APPLICATION_ID",
                    "AMORA_DISCORD_CLEANUP_RECEIPTS_PATH",
                    "AMORA_DISCORD_POLLINATIONS_KEY", "AMORA_DISCORD_POLLINATIONS_OWNER_ID"):
            self.assertNotIn(key, core)
            self.assertIn(key, worker)
        self.assertEqual(core["DISCORD_TEST_GUILD_ID"], "222222222222222222")
        self.assertEqual(worker["DISCORD_TEST_GUILD_ID"], core["DISCORD_TEST_GUILD_ID"])
        self.assertEqual(worker["AMORA_CORE_URL"], "http://127.0.0.1:8080")
        self.assertEqual(worker["AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED"], "1")
        for key in ("PORT", "SERVER_PORT", "AMORA_WORKER_HEALTH_PORT",
                    "AMORA_POSTGRES_DSN", "AMORA_SECRET_LOCAL_API_TOKEN", "GROQ_API_KEY"):
            self.assertNotIn(key, worker)

    def test_pilot_uses_separate_data_and_minimal_env(self):
        env = production(
            AMORA_HOME="/data/amora", AMORA_RPG_PILOT_ENABLED="1",
            AMORA_DEV_MASTER_KEY="dev-for-core-only",
            BK_PASSCODE="synthetic-passcode-not-for-children",
            AMORA_RPG_PILOT_TABLE_CHILD="1",
            AMORA_SECRET_LOCAL_API_TOKEN="live-admin",
            AMORA_POSTGRES_DSN="live-database",
            AMORA_SECRET_INFERWAY_API_KEY="existing-model",
            AMORA_SECRET_GROQ_API_KEY="unrelated-model",
        )
        self.assertIsNone(bundle.prepare_pilot(env | {"AMORA_RPG_PILOT_ENABLED": "0"}, 8765, "internal"))
        pilot = bundle.prepare_pilot(env, 8765, "internal")
        self.assertEqual(pilot["AMORA_HOME"], "/data/amora-rpg-pilot-v1")
        self.assertEqual(pilot["AMORA_HOST"], "127.0.0.1")
        self.assertEqual(pilot["AMORA_RPG_PILOT_TABLE_CHILD"], "1")
        self.assertEqual(pilot["AMORA_STORAGE_BACKEND"], "sqlite")
        self.assertEqual(pilot["AMORA_SECRET_INFERWAY_API_KEY"], "existing-model")
        self.assertNotIn("AMORA_SECRET_GROQ_API_KEY", pilot)
        with self.assertRaisesRegex(bundle.ConfigError, "RPG_PILOT_PROVIDER_NOT_CONFIGURED"):
            bundle.prepare_pilot(env | {"AMORA_SECRET_INFERWAY_API_KEY": ""}, 8765, "internal")
        self.assertEqual(pilot["AMORA_SECRET_LOCAL_API_TOKEN"], "internal")
        self.assertIn("BK_PASSCODE", bundle.prepare(env)[1])
        self.assertNotIn("BK_PASSCODE", bundle.prepare(env)[2])
        for key in ("AMORA_DEV_MASTER_KEY", "BK_PASSCODE", "AMORA_POSTGRES_DSN",
                    "DISCORD_BOT_TOKEN", "AMORA_MESSAGING_SERVICE_TOKEN"):
            self.assertNotIn(key, pilot)
        for forbidden in ("AMORA_RPG_PILOT_INTERNAL_TOKEN", "AMORA_RPG_PILOT_ENABLED", "AMORA_RPG_PILOT_TABLE_CHILD"):
            for process in bundle.prepare(env)[1:]:
                self.assertNotIn(forbidden, process)
        with self.assertRaises(bundle.ConfigError):
            bundle.prepare_pilot(env, bundle.RPG_PILOT_PORT, "internal")

    def test_ready_requires_success_and_structured_state(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            status, result = 200, b'{"status":"ready","local_extra":true}'

            def log_message(self, *_args):
                pass

            def do_GET(self):
                self.send_response(self.status)
                self.end_headers()
                self.wfile.write(self.result)

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                self.assertTrue(bundle.ready(server.server_port))
                Handler.status = 302
                self.assertFalse(bundle.ready(server.server_port))
                Handler.status, Handler.result = 200, b'{}'
                self.assertFalse(bundle.ready(server.server_port))
            finally:
                server.shutdown()
                worker.join(timeout=2)

    def test_gateway_not_started_when_core_does_not_become_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "gateway"
            worker = (sys.executable, "-c", f"open({str(marker)!r}, 'w').close()")
            result = bundle.supervise(
                production(), core_cmd=(sys.executable, "-c", "import time; time.sleep(30)"),
                discord_cmd=worker, readiness=lambda _port: False,
                stopping=lambda: False, timeout=0.1, interval=0.02,
            )
            self.assertEqual(result, 1)
            self.assertFalse(marker.exists())

    def test_worker_exit_reaps_core_after_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            status = path / "ready"
            terminated = path / "terminated"
            core = textwrap.dedent(f"""
                from pathlib import Path
                import signal, sys, time
                def finish(*_args):
                    Path({str(terminated)!r}).touch()
                    sys.exit(0)
                signal.signal(signal.SIGTERM, finish)
                Path({str(status)!r}).touch()
                time.sleep(30)
            """)
            result = bundle.supervise(
                production(), core_cmd=(sys.executable, "-c", core),
                discord_cmd=(sys.executable, "-c", "raise SystemExit(7)"),
                readiness=lambda _port: status.is_file(),
                stopping=lambda: False, timeout=2, interval=0.05,
            )
            self.assertEqual(result, 1)
            self.assertTrue(terminated.is_file())

    def test_staging_never_starts_a_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "gateway"
            deadline = time.monotonic() + 0.2
            result = bundle.supervise(
                {"PATH": os.environ.get("PATH", "")},
                core_cmd=(sys.executable, "-c", "import time; time.sleep(30)"),
                discord_cmd=(sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"),
                readiness=lambda _port: True, stopping=lambda: time.monotonic() >= deadline,
                interval=0.02,
            )
            self.assertEqual(result, 0)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
