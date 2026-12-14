"""`make recreate SERVICE=<name>` recreates one service the way `make start` runs compose.

`make start` runs `up --no-recreate`, so a changed .env value (a memory
limit, a port) never reaches a running container. The target recreates just
that one, with make's own compose files, pins, project name and profile,
which a compose command typed by hand lacks. The unit tier runs in a
container without make, so these tests read its recipe, expand the make
variables it uses, and run it with sh, where compose, the container runtime
and scripts/arm-health-restart.sh are stand ins that record their calls.
The make variables that pick its routes and compare VPN_ON are evaluated by
make itself in tests/test_prerequisites.py, which runs where make is.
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


def _rule() -> str:
    """The rule line of recreate: its name and prerequisites."""
    return next(
        line
        for line in MAKEFILE.read_text().splitlines()
        if line.startswith("recreate:")
    )


def _recipe() -> list[str]:
    """The recipe of recreate, one command per sh make starts."""
    lines = MAKEFILE.read_text().splitlines()
    start = lines.index(_rule())
    commands, current = [], ""
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        current += line[1:].removeprefix("@") if not current else line[1:]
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
    config_status: int = 0,
    up_status: int = 0,
    running: bool = True,
    runtime: str = "podman",
    arm: str = "on",
    arm_status: int = 0,
    vpn_on: str = "sonarr",
    started_vpn_on: str = "sonarr",
    vpn_on_changed: str = "",
    vpn_on_drift: str = "",
    steps_status: int = 0,
    owner: str = "proj",
) -> tuple[int, list[str], str]:
    """Runs the recipe for SERVICE=service: its status, the calls the stand
    ins saw, and what it printed to stdout and stderr."""
    log = tmp_path / "log"
    log.touch()
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "bin").mkdir(exist_ok=True)
    _stub(
        tmp_path / "scripts/arm-health-restart.sh",
        f'echo "arm $*" >>"{log}"\nexit {arm_status}',
    )
    _stub(
        tmp_path / "compose",
        f'echo "compose $*" >>"{log}"\n'
        'case "$*" in *"config --services") '
        f'printf "{enabled}\\n"; echo "compose: bad config" >&2; exit {config_status} ;;\n'
        f'*" up "*) exit {up_status} ;; esac',
    )
    _stub(tmp_path / "make", f'echo "make $*" >>"{log}"\nexit {steps_status}')
    _stub(
        tmp_path / "bin" / runtime,
        f'echo "{runtime} $*" >>"{log}"\necho "{str(running).lower()} {owner}"',
    )
    status, output = 0, ""
    for command in _recipe():
        script = (
            command.replace("$(COMPOSE)", str(tmp_path / "compose"))
            .replace("$(MAKE)", str(tmp_path / "make"))
            .replace("$(RECREATE_STEPS)", "steps")
            .replace("$(RECREATE_VPN_ON_CHANGED)", vpn_on_changed)
            .replace("$(RECREATE_VPN_ON_DRIFT)", vpn_on_drift)
            .replace("$(or $(RECREATE_STARTED_VPN_ON),none)", started_vpn_on or "none")
            .replace("$(or $(VPN_ON),none)", vpn_on or "none")
            .replace("$(RECREATE_COMPOSE_FILES)", FILES)
            .replace("$(RUNTIME)", runtime)
            .replace("$(CONTAINER_PREFIX)", "dev-")
            .replace("$(COMPOSE_PROJECT_NAME)", "proj")
            .replace("$(VPN_PROVIDER)", "gluetun")
            .replace("$(or gluetun,gluetun)", "gluetun")
            .replace("$(ARM_HEALTH_RESTART)", arm)
            .replace("$(VPN_ON)", vpn_on)
        )
        # A make variable is $( not preceded by another $; $$( is the shell's.
        assert "$(" not in script.replace("$$", ""), f"left unexpanded: {script}"
        script = script.replace("$$", "$")
        result = subprocess.run(  # noqa: S603 - sh with the recipe, in tmp_path
            ["sh", "-c", script],  # noqa: S607
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "SERVICE": service,
                "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            },
        )
        output += result.stdout + result.stderr
        if result.returncode != 0:
            status = result.returncode
            break
    return status, log.read_text().splitlines(), output


CONFIG = f"compose {FILES} --profile enabled config --services"
UP = f"compose {FILES} --profile enabled up --detach --force-recreate --no-deps calibre"
STEPS = "make --no-print-directory steps"
INSPECT = (
    "podman container inspect -f {{.State.Running}}"
    ' {{index .Config.Labels "com.docker.compose.project"}} dev-calibre'
)


def test_the_target_is_phony() -> None:
    assert any(
        "recreate" in line.split()[1:]
        for line in MAKEFILE.read_text().splitlines()
        if line.startswith(".PHONY:")
    )


@pytest.mark.parametrize(
    "step",
    [
        "storage_guard",
        "podman_userns_guard",
        "seed_flaresolverr_chromedriver",
        "calibre_library",
        "calibre_checker_secret",
        "recyclarr_api_key_secret",
        "recyclarr_url_bases",
        "permissions_repair",
        "gluetun_auth",
        "nginx_disabled_apps",
        "homepage_services",
    ],
)
def test_the_guards_and_files_make_start_needs_run_first(step: str) -> None:
    """An unmounted share refuses it as it refuses `make start`, and a
    recreated container finds the files it mounts."""
    line = next(
        line
        for line in MAKEFILE.read_text().splitlines()
        if line.startswith("RECREATE_STEPS := ")
    )
    assert step in line.split(":=", 1)[1].split()


def test_the_homepage_services_wait_for_the_permission_repair() -> None:
    """Under `make -j` the steps run side by side, and the repair changes the
    config folder's modes while the generator would write into it."""
    assert "homepage_services: permissions_repair" in MAKEFILE.read_text().splitlines()


def _homepage_services_recipe() -> list[str]:
    lines = MAKEFILE.read_text().splitlines()
    start = lines.index("homepage_services: permissions_repair")
    recipe = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line)
    return recipe


def test_the_homepage_services_run_the_generator() -> None:
    """Without it a recreate leaves services.yaml as the last start wrote it."""
    assert any(
        "./scripts/generate-homepage-services.py" in line
        for line in _homepage_services_recipe()
    )


def test_a_failed_generation_warns_rather_than_ending_the_recreate(
    tmp_path: Path,
) -> None:
    """The generator reads .env alone; a setting compose takes from the shell
    would stop it, and the dashboard is no reason to skip the recreate."""
    (tmp_path / "scripts").mkdir()
    _stub(tmp_path / "scripts/generate-homepage-services.py", "exit 1")
    script = "\n".join(
        line.strip().removeprefix("@").removesuffix("\\")
        for line in _homepage_services_recipe()
    ).replace("|| \n", "|| ")
    result = subprocess.run(  # noqa: S603 - sh with the recipe, in tmp_path
        ["sh", "-c", script],  # noqa: S607
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "WARNING: Homepage's services.yaml was not regenerated" in result.stdout


def test_they_are_no_prerequisites_so_a_bad_name_runs_none_of_them() -> None:
    """Prerequisites would run before the recipe checks SERVICE."""
    assert _rule() == "recreate:"


def test_one_service_is_recreated_the_way_make_start_runs_compose(
    tmp_path: Path,
) -> None:
    status, calls, output = _run(tmp_path, "calibre")
    assert status == 0, output
    # Inspected last: setting the health action can wait minutes, and a
    # container that stopped meanwhile must not read as recreated.
    assert calls == [STEPS, CONFIG, "arm --off calibre", UP, "arm calibre", INSPECT]
    assert "WARNING" not in output


def test_a_vpn_on_on_the_command_line_that_changes_routes_is_refused(
    tmp_path: Path,
) -> None:
    status, calls, output = _run(
        tmp_path,
        "calibre",
        vpn_on="radarr",
        started_vpn_on="sonarr",
        vpn_on_changed="radarr sonarr",
    )
    assert status == 1
    assert calls == []
    assert "make down' then 'make start VPN_ON=radarr'" in output


def test_a_failed_step_stops_it_before_compose(tmp_path: Path) -> None:
    status, calls, _ = _run(tmp_path, "calibre", steps_status=2)
    assert status == 2
    assert calls == [STEPS]


def test_a_container_compose_did_not_start_fails(tmp_path: Path) -> None:
    status, calls, output = _run(tmp_path, "calibre", running=False)
    assert status == 1
    assert "ERROR: dev-calibre is not running after the recreate" in output
    assert "arm calibre" in calls, "the health action is set again all the same"


def test_a_container_of_another_project_by_that_name_fails(tmp_path: Path) -> None:
    """Another checkout may hold the name; only this project's counts."""
    status, _, output = _run(tmp_path, "calibre", owner="other")
    assert status == 1
    assert "ERROR: dev-calibre is not running after the recreate" in output


def test_a_failed_recreate_gives_the_old_container_its_health_action_back(
    tmp_path: Path,
) -> None:
    status, calls, _ = _run(tmp_path, "calibre", up_status=3)
    assert status == 3
    assert calls == [STEPS, CONFIG, "arm --off calibre", UP, "arm calibre"]


def test_docker_has_no_health_restart_to_set(tmp_path: Path) -> None:
    status, calls, _ = _run(tmp_path, "calibre", runtime="docker")
    assert status == 0
    assert not [call for call in calls if call.startswith("arm")]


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


def test_a_vpn_on_changed_since_the_start_is_named(tmp_path: Path) -> None:
    status, _, output = _run(
        tmp_path, "calibre", vpn_on="sonarr,radarr", vpn_on_drift="radarr"
    )
    assert status == 0
    assert "WARNING: VPN_ON in .env (sonarr,radarr) differs" in output
    assert "started with (sonarr)" in output


def test_an_empty_saved_vpn_on_reads_as_none(tmp_path: Path) -> None:
    status, _, output = _run(
        tmp_path, "calibre", vpn_on="sonarr", started_vpn_on="", vpn_on_drift="sonarr"
    )
    assert status == 0
    assert "started with (none)" in output


def test_an_empty_current_vpn_on_reads_as_none(tmp_path: Path) -> None:
    status, _, output = _run(
        tmp_path, "calibre", vpn_on="", started_vpn_on="sonarr", vpn_on_drift="sonarr"
    )
    assert status == 0
    assert "WARNING: VPN_ON in .env (none) differs" in output
    assert "started with (sonarr)" in output


@pytest.mark.parametrize("service", ["", "calibre; touch pwned", "Calibre", "a b"])
def test_a_missing_or_malformed_name_is_refused(tmp_path: Path, service: str) -> None:
    status, calls, output = _run(tmp_path, service)
    assert status == 1
    assert calls == []
    assert "Usage: make recreate SERVICE=<service>" in output
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("service", ["gluetun", "vpn_mock"])
def test_the_vpn_containers_are_refused(tmp_path: Path, service: str) -> None:
    status, calls, output = _run(tmp_path, service)
    assert status == 1
    assert calls == []
    assert "Run 'make down' then 'make start' instead" in output


@pytest.mark.parametrize("service", ["jellyfin", "calibre-web"])
def test_a_service_not_enabled_is_refused(tmp_path: Path, service: str) -> None:
    """A disabled profile or a typo, matched as a whole name."""
    status, calls, output = _run(tmp_path, service)
    assert status == 1
    assert calls == [STEPS, CONFIG]
    assert f"ERROR: {service} is not an enabled service of this stack" in output


def test_a_configuration_compose_cannot_read_is_reported_as_such(
    tmp_path: Path,
) -> None:
    status, calls, output = _run(tmp_path, "calibre", config_status=1)
    assert status == 1
    assert calls == [STEPS, CONFIG]
    assert "compose: bad config" in output
    assert "ERROR: compose could not read the stack's configuration" in output
