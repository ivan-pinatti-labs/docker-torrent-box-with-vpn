"""tests/xdist_groups.py keeps one app's rotation cases on one xdist worker.

The integration suite's conftest cannot load here (it imports the Docker SDK
and reads .env), so the hook lives in a module of its own, and these tests run
it as a plugin in a pytest of their own under `-n 4 --dist loadgroup`, the way
the Makefile's suite_ci runs the rotation_isolated tier.

Each case records the xdist_group mark it carries and the worker that ran it.
The mark shows the hook added the right group; the worker shows xdist
honoured it. Both have failed before: a mark added too late was never seen
(#328), and pytest 9.2 with pytest-xdist 3.8.0 ignored every mark (#446).
Each app has four cases, so a group xdist ignores spreads across the four
workers instead of landing on one by chance. pytest-xdist up to 3.8.0 also
appended the group to each node id (`...[sonarr-0]@sonarr-radarr`); 3.9.0 no
longer does, so the ids are not read here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

TESTS_DIR = Path(__file__).resolve().parents[1]

CASES = """
import json
import os

import pytest


def _record(request):
    mark = request.node.get_closest_marker("xdist_group")
    with open(os.environ["XDIST_GROUPS_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps({
            "case": request.node.name,
            "group": mark.args[0] if mark else "",
            "worker": os.environ.get("PYTEST_XDIST_WORKER", ""),
        }) + "\\n")


@pytest.mark.rotation_isolated
@pytest.mark.parametrize("n", range(4))
@pytest.mark.parametrize("app", ["sonarr", "radarr", "lidarr", "whisparr"])
def test_rotation(request, app, n):
    _record(request)


@pytest.mark.parametrize("app", ["sonarr"])
def test_not_isolated(request, app):
    _record(request)


@pytest.mark.rotation_isolated
def test_without_an_app(request):
    _record(request)
"""


@pytest.fixture(scope="module")
def cases(tmp_path_factory) -> list[dict[str, str]]:
    """What each case recorded: its name, its xdist_group and its worker."""
    work = tmp_path_factory.mktemp("xdist")
    (work / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    rotation_isolated: as in the suite\n"
    )
    (work / "test_cases.py").write_text(CASES)
    log = work / "cases.jsonl"
    result = subprocess.run(  # nosec B603 - the unit tier's own pytest, against a scratch file
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "xdist_groups",
            "-n",
            "4",
            "--dist",
            "loadgroup",
            "test_cases.py",
        ],
        cwd=work,
        # Without the outer run's own xdist and pytest settings, so a worker
        # id recorded here can only come from this run's workers.
        env={
            **{
                name: value
                for name, value in os.environ.items()
                if not name.startswith(("PYTEST_XDIST_", "PYTEST_ADDOPTS"))
            },
            "PYTHONPATH": str(TESTS_DIR),
            "XDIST_GROUPS_LOG": str(log),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    found = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(found) == 18, found
    workers = {case["worker"] for case in found}
    assert workers <= {"gw0", "gw1", "gw2", "gw3"}, found
    # More than one worker took cases, so one group per worker below is
    # xdist honouring the groups, not everything running on one worker.
    assert len(workers) > 1, found
    return found


def _rotations(cases: list[dict[str, str]], *apps: str) -> list[dict[str, str]]:
    return [
        case
        for case in cases
        if case["case"].startswith("test_rotation[")
        and case["case"].split("[")[1].split("-")[0] in apps
    ]


def test_sonarr_and_radarr_share_a_group(cases: list[dict[str, str]]) -> None:
    shared = _rotations(cases, "sonarr", "radarr")
    assert {case["group"] for case in shared} == {"sonarr-radarr"}
    assert len({case["worker"] for case in shared}) == 1, shared


@pytest.mark.parametrize("app", ["lidarr", "whisparr"])
def test_every_other_app_is_a_group_of_its_own(
    cases: list[dict[str, str]], app: str
) -> None:
    own = _rotations(cases, app)
    assert {case["group"] for case in own} == {app}
    assert len({case["worker"] for case in own}) == 1, own


def test_only_isolated_cases_with_an_app_are_grouped(
    cases: list[dict[str, str]],
) -> None:
    groups = {case["case"]: case["group"] for case in cases}
    assert groups["test_not_isolated[sonarr]"] == ""
    assert groups["test_without_an_app"] == ""
