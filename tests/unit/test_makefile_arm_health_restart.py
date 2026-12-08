"""The Makefile's arm_health_restart and disarm_health_restart defines (#608).

tests/unit/arm-health-restart.test.sh runs the script itself. These tests run
the defines around it: a failure of the script only warns, so `make start`
goes on, and ARM_HEALTH_RESTART=off leaves the script alone.

The unit tier runs in a container without make, so each define is read from
the Makefile, its make references expanded, and run with sh in a temporary
directory. The script and the compose command are stand ins that log their
calls, and the script exits with $ARM_EXIT.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
FILES = "--file docker-compose.yml"
# A make reference, with at most one reference nested in it.
REFERENCE = re.compile(r"\$\(([^()]*(?:\([^()]*\))?[^()]*)\)")


def _defines() -> dict[str, str]:
    """Every `define NAME ... endef` body in the Makefile, by name."""
    defines: dict[str, str] = {}
    name = None
    body: list[str] = []
    for line in MAKEFILE.read_text().splitlines():
        if name is None:
            match = re.match(r"define (\w+)$", line)
            if match:
                name, body = match[1], []
        elif line == "endef":
            defines[name] = "\n".join(body)
            name = None
        else:
            body.append(line)
    return defines


def _expand(text: str, params: dict[str, str], variables: dict[str, str]) -> str:
    """`text` with its make references expanded, `$$` left as NUL.

    `$(call NAME,ARG)` expands NAME's body with ARG as `$(1)`.
    """
    defines = _defines()

    def reference(match: re.Match) -> str:
        inner = match[1]
        if inner.startswith("call "):
            name, _, arg = inner.removeprefix("call ").partition(",")
            return _expand(
                defines[name], {"1": _expand(arg, params, variables)}, variables
            )
        return params[inner] if inner in params else variables[inner]

    previous = None
    text = text.replace("$$", "\0")
    while previous != text:
        previous = text
        text = REFERENCE.sub(reference, text)
    return text


def _run(
    tmp_path: Path, define: str, *, arm_exit: int = 0, setting: str = "on"
) -> tuple[subprocess.CompletedProcess, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "scripts").mkdir()
    log = tmp_path / "log"
    stubs = {
        bin_dir
        / "compose": 'echo "compose $*" >>"$LOG"\nprintf "homepage\\nsonarr\\n"',
        tmp_path / "scripts" / "arm-health-restart.sh": (
            'echo "arm $RUNTIME $VPN_PROVIDER $*" >>"$LOG"\nexit "$ARM_EXIT"'
        ),
    }
    for stub, body in stubs.items():
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    variables = {
        "RUNTIME": "podman",
        "VPN_PROVIDER": "gluetun",
        "COMPOSE": "compose",
        "ARM_HEALTH_RESTART": setting,
    }
    script = _expand(f"$(call {define},{FILES})", {}, variables).replace("\0", "$")
    result = subprocess.run(  # nosec B603 B607 - sh runs the Makefile's own defines against stubs
        ["sh", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "LOG": str(log),
            "ARM_EXIT": str(arm_exit),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_disarm_takes_it_off_every_service_of_the_files(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, "disarm_health_restart")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [
        f"compose {FILES} --profile enabled config --services",
        "arm podman gluetun --off homepage sonarr",
    ]
    assert "WARNING" not in result.stdout


def test_a_failed_disarm_only_warns(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "disarm_health_restart", arm_exit=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "WARNING: restart on health failure could not be taken off every "
        "container before the start." in result.stdout
    )


def test_arm_sets_it_on_every_service_of_the_files(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, "arm_health_restart")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[-1] == "arm podman gluetun homepage sonarr"
    assert "WARNING" not in result.stdout


def test_a_failed_arm_only_warns(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "arm_health_restart", arm_exit=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "WARNING: restart on health failure is not set on every container"
        in result.stdout
    )


def test_arm_health_restart_off_leaves_the_script_alone(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, "arm_health_restart", setting="off")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == []
    assert "not set now (ARM_HEALTH_RESTART=off)" in result.stdout
