from pathlib import Path
import runpy

import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/ci/impact_shadow.py"))["plan"]


@pytest.fixture
def sources():
    return {
        "core/amora/cognition/budget.py": "def budget(): pass",
        "core/amora/cognition/adapter.py": "from .budget import budget",
        "core/amora/messaging/service.py": "from amora.cognition.adapter import budget",
        "tests/test_direct.py": "from amora.cognition.budget import budget",
        "tests/test_transitive.py": "from amora.messaging.service import budget",
        "tests/test_helper.py": "from test_direct import budget",
        "tests/test_unrelated.py": "import math",
    }


def test_transitive_static_dependencies_are_selected(sources):
    result = plan(["core/amora/cognition/budget.py"], sources)
    assert result["mode"] == "shadow"
    assert result["selected"] == ["tests/test_direct.py", "tests/test_helper.py", "tests/test_transitive.py"]
    assert result["provisional_exclusions"] == ["tests/test_unrelated.py"]


@pytest.mark.parametrize("changes", [
    [], ["pyproject.toml"], ["core/amora/cognition/deleted.py"],
    ["core/amora/messaging/models.py"], ["tests/conftest.py"],
    [".github/workflows/core-tests.yml"], ["workers/discord/worker.mjs"],
])
def test_unknown_shared_or_deleted_changes_select_all(sources, changes):
    result = plan(changes, sources)
    assert result["mode"] == "full"
    assert len(result["selected"]) == 4
    assert not result["provisional_exclusions"]


def test_documentation_selection_remains_advisory(sources):
    result = plan(["docs/engineering/example.md"], sources)
    assert result["mode"] == "documentation"
    assert not result["selected"]


def test_parse_failure_falls_back_to_full(sources):
    sources["tests/test_unrelated.py"] = "invalid syntax!"
    assert plan(["core/amora/cognition/budget.py"], sources)["mode"] == "full"


def test_no_known_consumer_falls_back_to_full(sources):
    sources["core/amora/cognition/unused.py"] = "pass"
    assert plan(["core/amora/cognition/unused.py"], sources)["mode"] == "full"
