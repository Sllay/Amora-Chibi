"""Fresh Aiven snapshot + offline restore. Emits only fixed, non-private codes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import stat
import subprocess
import tempfile
import time
from urllib.parse import unquote, urlsplit

from tools.ops.altare_env_handoff import parse_source

IMAGE = "postgres:18-alpine@sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71"
CA_SHA256 = "5904caf7d99d94ebd81f1cb326d50bbbcc0d05cd1342701b190a4469b517e892"
SCHEMA = "amora_pg_v18_lab"
TABLES = ("schema_migrations", "entities", "events", "memory_records", "fts_doc_tokens")
PARITY_SQL = "SELECT " + ",".join(
    "(SELECT COUNT(*) FROM " + SCHEMA + "." + table + ")" for table in TABLES
)


class Blocked(Exception):
    pass


def target(source: dict[str, str], encoded_ca: str) -> tuple[dict[str, str], bytes]:
    try:
        url = urlsplit(source["AMORA_POSTGRES_DSN"])
        ca = base64.b64decode(encoded_ca, validate=True)
        host, port, database = url.hostname, url.port, unquote(url.path[1:])
        if (url.scheme not in {"postgresql", "postgres"}
                or not host or not host.endswith(".aivencloud.com")
                or host != source["AMORA_STAGING_EXPECTED_HOST"]
                or port != int(source["AMORA_STAGING_EXPECTED_PORT"])
                or database != source["AMORA_STAGING_EXPECTED_DATABASE"]
                or not url.username or not url.password or not database
                or url.fragment or len(ca) > 8192 or b"PRIVATE KEY" in ca
                or not hmac.compare_digest(hashlib.sha256(ca).hexdigest(), CA_SHA256)):
            raise ValueError
        return {"host": host, "port": str(port), "dbname": database,
                "user": unquote(url.username), "password": unquote(url.password)}, ca
    except (KeyError, ValueError, TypeError, UnicodeError, OverflowError):
        raise Blocked("AIVEN_BACKUP_TARGET_OR_CA_INVALID") from None


def run(args, *, timeout=45, env=None, failure="AIVEN_BACKUP_COMMAND_FAILED"):
    try:
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=True, timeout=timeout, env=env).stdout
    except (OSError, subprocess.SubprocessError):
        raise Blocked(failure) from None


def seal(source: Path, sealed: Path, key: bytes) -> None:
    import pyzipper
    def digest(handle):
        h = hashlib.sha256()
        for part in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(part)
        return h.digest()
    with pyzipper.AESZipFile(sealed, "x", compression=pyzipper.ZIP_DEFLATED,
                             encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(key)
        archive.setencryption(pyzipper.WZ_AES, nbits=256)
        archive.write(source, arcname="amora-pg18.dump")
    with pyzipper.AESZipFile(sealed) as archive, source.open("rb") as raw:
        archive.setpassword(key)
        with archive.open("amora-pg18.dump") as opened:
            if not hmac.compare_digest(digest(raw), digest(opened)):
                raise Blocked("AIVEN_BACKUP_ENCRYPTION_PARITY_FAILED")


def backup() -> None:
    import psycopg
    os.umask(0o077)
    userkey = os.environ.get("AMORA_BACKUP_PASSPHRASE", "").encode()
    if len(userkey) < 32:
        raise Blocked("AIVEN_BACKUP_KEY_MISSING")
    pin, cert = target(parse_source(os.environ.get("AMORA_CORE_BUNDLE", "")),
                       os.environ.get("AMORA_ALTARE_AIVEN_CA_B64", ""))
    out = Path(os.environ["RUNNER_TEMP"]) / "amora-cutover-encrypted.zip"
    if out.exists() or out.is_symlink():
        raise Blocked("AIVEN_BACKUP_REFUSE_OVERWRITE")
    # Do not spend the lifetime of the production read-only snapshot pulling an image.
    run(["docker", "pull", IMAGE], timeout=150, failure="AIVEN_BACKUP_PG18_IMAGE_PULL_FAILED")
    restore_name = "amora-pg18-rollback-" + secrets.token_hex(8)
    with tempfile.TemporaryDirectory(prefix="amora-cutover-") as folder:
        root = Path(folder)
        ca = root / "aiven-ca.pem"
        ca.write_bytes(cert)
        raw = root / "amora-pg18.dump"
        # Ignore DSN query options entirely. This client uses only the independently pinned target.
        pg = {"PGHOST": pin["host"], "PGPORT": pin["port"], "PGDATABASE": pin["dbname"],
              "PGUSER": pin["user"], "PGPASSWORD": pin["password"], "PGSSLMODE": "verify-full",
              "PGSSLROOTCERT": "/backup/aiven-ca.pem", "PGCONNECT_TIMEOUT": "8",
              "PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=90000"}
        opts = "-c default_transaction_read_only=on -c statement_timeout=12000"
        # One common PG snapshot for the parity counts and the dump, while production continues.
        with psycopg.connect(**pin, sslmode="verify-full", sslrootcert=str(ca),
                             connect_timeout=8, options=opts) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                cursor.execute("SELECT current_setting('server_version_num'), current_setting('transaction_read_only'), ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
                version, readonly, tls = cursor.fetchone()
                if int(version) // 10000 != 18 or readonly != "on" or not tls:
                    raise Blocked("AIVEN_BACKUP_EXPECTED_TLS_PG18_READONLY")
                cursor.execute(PARITY_SQL)
                counts = tuple(cursor.fetchone())
                if counts[0] != 18 or counts[3] <= 0:
                    raise Blocked("AIVEN_BACKUP_SOURCE_MEMORY_NOT_READY")
                cursor.execute("SELECT pg_export_snapshot()")
                snap = cursor.fetchone()[0]
                run(["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                     "--network", "host", "-v", f"{root}:/backup", *[i for k in pg for i in ("-e", k)],
                     IMAGE, "pg_dump", "--schema=" + SCHEMA, "--format=custom", "--no-owner",
                     "--no-acl", "--snapshot=" + snap, "--file=/backup/amora-pg18.dump"],
                    timeout=110, env={**os.environ, **pg}, failure="AIVEN_BACKUP_PG18_DUMP_FAILED")
        if not raw.is_file() or not 4096 <= raw.stat().st_size <= 300 * 1024**2:
            raise Blocked("AIVEN_BACKUP_UNEXPECTED_ARCHIVE_SIZE")
        try:
            run(["docker", "run", "-d", "--network", "none", "--name", restore_name,
                 "-e", "POSTGRES_USER=amora_ci", "-e", "POSTGRES_PASSWORD=synthetic_only",
                 "-e", "POSTGRES_DB=amora_restore", IMAGE], failure="AIVEN_BACKUP_ISOLATED_PG18_START_FAILED")
            for _ in range(40):
                try:
                    # The image starts a temporary Unix-socket server during initdb.
                    # Wait until PID 1 is the final postgres process, then check readiness.
                    run(["docker", "exec", restore_name, "sh", "-ec",
                         'test "$(cat /proc/1/comm)" = postgres; exec pg_isready -U amora_ci -d amora_restore'],
                        timeout=3)
                    break
                except Blocked:
                    time.sleep(1)
            else:
                raise Blocked("AIVEN_BACKUP_ISOLATED_PG18_NOT_READY")
            run(["docker", "cp", str(raw), restore_name + ":/tmp/staging.dump"],
                failure="AIVEN_BACKUP_ISOLATED_ARCHIVE_COPY_FAILED")
            run(["docker", "exec", restore_name, "pg_restore", "-U", "amora_ci", "-d",
                 "amora_restore", "--no-owner", "--no-acl", "--exit-on-error",
                 "/tmp/staging.dump"], timeout=180, failure="AIVEN_BACKUP_ISOLATED_PG18_RESTORE_FAILED")
            got = run(["docker", "exec", restore_name, "psql", "-XAtq", "-U", "amora_ci",
                       "-d", "amora_restore", "-c", PARITY_SQL],
                      failure="AIVEN_BACKUP_ISOLATED_PARITY_QUERY_FAILED").decode().strip()
            if got != "|".join(str(n) for n in counts):
                raise Blocked("AIVEN_BACKUP_ISOLATED_RESTORE_PARITY_FAILED")
            print("AIVEN_BACKUP_PG18_RESTORE_PARITY_OK", flush=True)
            seal(raw, out, userkey)
            if stat.S_IMODE(out.stat().st_mode) != 0o600:
                raise Blocked("AIVEN_BACKUP_ENCRYPTED_FILE_PERMISSIONS")
            print("AIVEN_BACKUP_ENCRYPTED_HASH_VERIFIED", flush=True)
        finally:
            try:
                run(["docker", "rm", "-f", restore_name], timeout=25)
            except Blocked:
                pass


if __name__ == "__main__":
    try:
        backup()
    except Blocked as error:
        print(str(error), flush=True)
        raise SystemExit(2) from None
    except Exception:
        print("AIVEN_BACKUP_UNEXPECTED_FAILURE", flush=True)
        raise SystemExit(2) from None
