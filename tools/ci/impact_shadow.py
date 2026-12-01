"""Advisory-only impact planner; never skips required CI or promotion gates."""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict, deque
import json
from pathlib import Path
import subprocess


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode("utf-8")


def module(path):
    parts = Path(path).with_suffix("").parts
    if parts and parts[0] == "core":
        parts = parts[1:]
    elif parts and parts[0] == "tests":
        parts = parts[1:]
    else:
        return None
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def dependencies(path, source):
    name = module(path)
    if not name:
        return set()
    result = set()
    package = name if path.endswith("/__init__.py") else name.rpartition(".")[0]
    for node in ast.walk(ast.parse(source, filename=path)):
        if isinstance(node, ast.Import):
            result.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                if node.level > len(parts):
                    continue
                prefix = ".".join(parts[:len(parts)-node.level+1] + ([prefix] if prefix else []))
            if prefix:
                result.add(prefix)
                result.update(prefix + "." + alias.name for alias in node.names if alias.name != "*")
    return result


def plan(changes, sources):
    """Unknown inputs or incomplete graph always suggest full regression.

    A static import graph is not proof of complete dynamic dependencies.
    All exclusions are provisional until shadow coverage is certified.
    """
    changes = sorted(set(changes))
    tests = sorted(p for p in sources if p.startswith("tests/") and Path(p).name.startswith("test_") and p.endswith(".py"))
    def full(reason):
        return {"mode": "full", "reason": reason, "selected": tests, "provisional_exclusions": []}
    if not tests:
        return full("test_inventory_missing")
    if not changes:
        return full("empty_diff_requires_verified_base")
    if all(p.startswith("docs/") and p.endswith(".md") for p in changes):
        return {"mode": "documentation", "reason": "documentation_only",
                "selected": [], "provisional_exclusions": tests}
    for path in changes:
        if (path not in sources or not path.endswith(".py")
                or not path.startswith(("core/amora/cognition/", "core/amora/messaging/", "tests/"))
                or Path(path).name in {"__init__.py", "conftest.py", "models.py"}):
            return full("unmapped_shared_or_deleted_path")
    reverse = defaultdict(set)
    try:
        for path, source in sources.items():
            own = module(path)
            if own:
                for dep in dependencies(path, source):
                    reverse[dep].add(own)
    except (SyntaxError, ValueError, TypeError):
        return full("incomplete_dependency_graph")
    affected = {module(p) for p in changes}
    queue = deque(sorted(affected))
    while queue:
        item = queue.popleft()
        for dependent in sorted(reverse[item]):
            if dependent not in affected:
                affected.add(dependent)
                queue.append(dependent)
    selected = [p for p in tests if module(p) in affected]
    if not selected:
        return full("no_known_test_consumer")
    return {"mode": "shadow", "reason": "static_transitive_imports_only",
            "selected": selected, "provisional_exclusions": sorted(set(tests)-set(selected))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Previously certified compatible base SHA")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    root = args.root.resolve()
    base = git(root, "rev-parse", "--verify", args.base + "^{commit}").strip()
    head = git(root, "rev-parse", "--verify", args.head + "^{commit}").strip()
    changes = git(root, "diff", "--no-renames", "--name-only", "-z", base, head, "--").split("\0")
    changes = [p for p in changes if p]
    files = git(root, "ls-tree", "-r", "--name-only", "-z", head).split("\0")
    sources = {p: git(root, "show", head + ":" + p) for p in files
               if p.endswith(".py") and p.startswith(("core/", "tests/"))}
    result = plan(changes, sources)
    print(json.dumps({"base": base, "head": head, "changes": sorted(changes),
                      "advisory_only": True, **result}, sort_keys=True))


if __name__ == "__main__":
    main()
