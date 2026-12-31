"""Fail-closed, temporary acceptance of one Pillow advisory in the Core audit.

The original pip-audit JSON is retained intact. No advisory is ignored by
pip-audit itself and the Voice Worker and image scans remain independent.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

ADVISORY = "GHSA-rr9w-vmjp-9cg9"
ADVISORY_CVE = "CVE-2026-137940"  # exact alias published by PyPI for this GHSA
PIN = "13.0.0"
EXPIRES = date(2027, 1, 15)
FIX_URL = "https://pypi.org/pypi/Pillow/13.1.0/json"
THIS_FILE = Path("tools/ci/pillow_temporary_exception.py")


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise ValueError(detail)


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_pins(path: Path) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9.+!_-]+)", line)
        require(match is not None, "Expected a complete exact-pin Core lock")
        name, version = match.groups()
        name = normalize(name)
        require(name not in pins, "Duplicate Core lock dependency")
        pins[name] = version
    require(pins.get("pillow") == PIN, "Pillow pin changed: remove/review exception")
    return pins


def contains_imagemath(source: str) -> bool:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "PIL" and any(a.name == "*" for a in node.names):
                return True
        # Check identifiers, import paths/aliases and constant/dynamic import strings.
        for _, value in ast.iter_fields(node):
            if isinstance(value, str) and "imagemath" in value.casefold():
                return True
    return False


def guard_sources(root: Path) -> int:
    count = 0
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        # Tests intentionally mention the prohibited API; the guard itself names it.
        if relative == THIS_FILE or relative.parts[0] == "tests" or any(
            part.startswith(".") or part == "__pycache__" for part in relative.parts
        ):
            continue
        require(not path.is_symlink(), f"Unreviewed Python symlink: {relative}")
        require(not contains_imagemath(path.read_text(encoding="utf-8")),
                f"Prohibited Pillow ImageMath reference: {relative}")
        count += 1
    require(count > 0, "No application Python files scanned")
    return count


def guard_term(today: date) -> None:
    require(today < EXPIRES, "Pillow exception expired; upgrade or review explicitly")


def guard_fixed_release() -> None:
    """A published corrective release immediately closes this exception."""
    try:
        with urlopen(FIX_URL, timeout=15) as response:
            require(response.status == 404,
                    "Pillow 13.1.0 is published: remove exception and upgrade")
    except HTTPError as exc:
        if exc.code != 404:
            raise
    # Other network/TLS/HTTP errors propagate and block this gate.


def same_advisory(vuln: dict) -> bool:
    # pip-audit 2.10.1 prefers the CVE as primary ID when PyPI has both.
    # Accept the exact published pair, or the GHSA itself without an alias;
    # any unrelated ID/alias still fails closed.
    aliases = vuln.get("aliases", [])
    if not isinstance(aliases, list):
        return False
    return (
        vuln.get("id") == ADVISORY and aliases in ([], [ADVISORY_CVE])
        or vuln.get("id") == ADVISORY_CVE and aliases == [ADVISORY]
    )


def check_report(report: dict, pins: dict[str, str], audit_status: int) -> None:
    require(audit_status == 1, "Expected pip-audit finding exit (1); no exception for other exits")
    require(isinstance(report, dict) and isinstance(report.get("dependencies"), list),
            "Invalid pip-audit JSON")
    require(report.get("fixes", []) == [], "Unexpected pip-audit fixes")
    observed = {}
    accepted = 0
    for dependency in report["dependencies"]:
        require(isinstance(dependency, dict), "Invalid dependency record")
        require(isinstance(dependency.get("name"), str)
                and isinstance(dependency.get("version"), str)
                and isinstance(dependency.get("vulns"), list)
                and not dependency.get("skip_reason"),
                "Incomplete/skipped audit dependency")
        name, version = normalize(dependency["name"]), dependency["version"]
        require(name not in observed and pins.get(name) == version,
                "Duplicate, unknown or mismatched audited dependency")
        observed[name] = version
        for vuln in dependency["vulns"]:
            require(isinstance(vuln, dict) and name == "pillow" and version == PIN
                    and same_advisory(vuln)
                    and vuln.get("fix_versions") == [],
                    f"Unapproved vulnerability or available fix in {name}")
            accepted += 1
    require(observed == pins, "Audit did not cover every Core lock dependency")
    require(accepted == 1, "Expected exactly one still-unfixed Pillow advisory")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--audit-status", type=int, required=True)
    args = parser.parse_args()
    guard_term(datetime.now(timezone.utc).date())
    pins = read_pins(args.root / "deploy/python.lock")
    count = guard_sources(args.root)
    check_report(json.loads(args.report.read_text(encoding="utf-8")), pins, args.audit_status)
    guard_fixed_release()
    print(f"Temporary owner-approved exception: {ADVISORY}, Pillow {PIN}; "
          f"{count} source files checked; expires {EXPIRES.isoformat()}. "
          "Raw report retained; no other findings accepted.")


if __name__ == "__main__":
    main()
