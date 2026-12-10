"""`make recreate SERVICE=<name>` recreates one service the way `make start` runs compose.

`make start` runs `up --no-recreate`, so a changed .env value (a memory
limit, a port) never reaches a running container. The target recreates just
that one, with make's own compose files, pins, project name and profile,
which a compose command typed by hand lacks. The unit tier runs in a
container without make, so these tests read its recipe, expand the make
variables it uses, and run it with sh, where compose and
scripts/arm-health-restart.sh are stand ins that record their calls.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
FILES = "--file docker-compose.yml --file docker-compose.routes/sonarr-vpn.yml"


def _recipe() -> list[str]:
    """The recipe of recreate, one command per sh make starts."""
    lines = MAKEFILE.read_text().splitlines()
    start = lines.index("recreate:")
    recipe = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line[1:])
    # One sh per recipe line, as make runs them; a line ending in a backslash
    # continues onto the next.
    commands, current = [], ""
    for line in recipe:
        current += line.removeprefix("@") if not current else line
        if current.endswith("\\"):
            current = current[:-1] + "\n"
            continue
        commands.append(current)
        current = ""
    return commands


def _stub(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run(
    tmp_path: Path,
    service: str,
    *,
    enabled: str = "gluetun\nsonarr\ncalibre",
    arm: str = "on",
    arm_status: int = 0,
) -> tuple[int, list[str], str]:
    """Runs the recipe for SERVICE=service: its status, the calls the stand
    ins saw, and what it printed to stdout and stderr."""
    log = tmp_path / "log"
    log.touch()
    (tmp_path / "scripts").mkdir(exist_ok=True)
    _stub(
        tmp_path / "scripts/arm-health-restart.sh",
        f'echo "arm $*" >>"{log}"\nexit {arm_status}',
    )
    _stub(
        tmp_path / "compose",
        f'echo "compose $*" >>"{log}"\n'
        f'case "$*" in *"config --services") printf "{enabled}\\n" ;; esac',
    )
    status, output = 0, ""
    for command in _recipe():
        script = (
            command.replace("$(COMPOSE)", str(tmp_path / "compose"))
            .replace("$(STOP_COMPOSE_FILES)", FILES)
            .replace("$(RUNTIME)", "podman")
            .replace("$(VPN_PROVIDER)", "gluetun")
            .replace("$(or gluetun,gluetun)", "gluetun")
            .replace("$(ARM_HEALTH_RESTART)", arm)
            .replace("$$", "$")
        )
        assert "$(" not in script, f"a make variable left unexpanded: {script}"
        result = subprocess.run(  # noqa: S603 - sh with the recipe, in tmp_path
            ["sh", "-c", script],  # noqa: S607
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "SERVICE": service},
        )
        output += result.stdout + result.stderr
        if result.returncode != 0:
            status = result.returncode
            break
    return status, log.read_text().splitlines(), output


def test_the_target_is_phony() -> None:
    assert any(
        "recreate" in line.split()[1:]
        for line in MAKEFILE.read_text().splitlines()
        if line.startswith(".PHONY:")
    )


def test_one_service_is_recreated_the_way_make_start_runs_compose(
    tmp_path: Path,
) -> None:
    status, calls, output = _run(tmp_path, "calibre")
    assert status == 0, output
    assert calls == [
        f"compose {FILES} --profile enabled config --services",
        "arm --off calibre",
        f"compose {FILES} --profile enabled up --detach --force-recreate --no-deps calibre",
        "arm calibre",
    ]


def test_without_health_restart_it_says_how_to_set_it(tmp_path: Path) -> None:
    status, calls, output = _run(tmp_path, "calibre", arm="off")
    assert status == 0
    assert "arm calibre" not in calls
    assert "make arm_health_restart sets it" in output


def test_a_health_restart_that_fails_is_only_a_warning(tmp_path: Path) -> None:
    status, _, output = _run(tmp_path, "calibre", arm_status=1)
    assert status == 0
    assert "could not be taken off calibre" in output
    assert "WARNING: restart on health failure is not set on calibre" in output


@pytest.mark.parametrize("service", ["", "calibre; touch pwned", "Calibre", "a b"])
def test_a_missing_or_malformed_name_is_refused(tmp_path: Path, service: str) -> None:
    status, calls, output = _run(tmp_path, service)
    assert status == 1
    assert calls == []
    assert "Usage: make recreate SERVICE=<service>" in output
    assert not (tmp_path / "pwned").exists()


def test_the_vpn_container_is_refused(tmp_path: Path) -> None:
    status, calls, output = _run(tmp_path, "gluetun")
    assert status == 1
    assert calls == []
    assert "run 'make down' then 'make start' instead" in output


@pytest.mark.parametrize("service", ["jellyfin", "calibre-web"])
def test_a_service_not_enabled_is_refused(tmp_path: Path, service: str) -> None:
    """A disabled profile or a typo, matched as a whole name."""
    status, calls, output = _run(tmp_path, service)
    assert status == 1
    assert calls == [f"compose {FILES} --profile enabled config --services"]
    assert f"ERROR: {service} is not an enabled service of this stack" in output
