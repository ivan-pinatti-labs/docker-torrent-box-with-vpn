"""`make calibre_url_prefix` gives an older Calibre install the URL prefix.

nginx, LazyLibrarian and cron_calibre_checker reach Calibre's content server
under /calibre_content (#621), but server-config.txt is seeded once, so one
seeded before the seed set the prefix has none. The step adds it to such a
file, once, and leaves a prefix already set alone. The unit tier runs in a
container without make, so these tests read the recipe, expand the make
variables it uses, and run it with sh in a temporary directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
SERVER_CONFIG = "configs/calibre/config/.config/calibre/server-config.txt"


def _rule(target: str) -> str:
    """The rule line of `target`: its name and prerequisites."""
    return next(
        line
        for line in MAKEFILE.read_text().splitlines()
        if line.startswith(f"{target}:")
    )


def _recipe() -> str:
    """The recipe of calibre_url_prefix, as make hands it to sh."""
    lines = MAKEFILE.read_text().splitlines()
    start = lines.index(_rule("calibre_url_prefix"))
    recipe = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line[1:].removeprefix("@"))
    return (
        "\n".join(recipe)
        .replace("$(CALIBRE_SERVER_CONFIG)", SERVER_CONFIG)
        .replace("$$", "$")
    )


def _run(tmp_path: Path, content: str | None) -> tuple[str | None, str]:
    """Runs the step on a server-config.txt holding `content` (None: no file);
    the file afterwards, and what the step printed."""
    path = tmp_path / SERVER_CONFIG
    if content is not None:
        path.parent.mkdir(parents=True)
        path.write_text(content)
    result = subprocess.run(  # noqa: S603 - sh with the recipe, in tmp_path
        ["sh", "-c", _recipe()],  # noqa: S607
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    return (path.read_text() if path.exists() else None), result.stdout


@pytest.mark.parametrize("target", ["start", "start_library"])
def test_every_start_target_runs_it_after_the_permission_repair(target: str) -> None:
    """After permissions_repair, which gives the host user write access back."""
    prerequisites = _rule(target).split(":", 1)[1].split()
    assert prerequisites.index("calibre_url_prefix") > prerequisites.index(
        "permissions_repair"
    )


def test_the_step_is_phony() -> None:
    assert any(
        "calibre_url_prefix" in line.split()[1:]
        for line in MAKEFILE.read_text().splitlines()
        if line.startswith(".PHONY:")
    )


@pytest.mark.parametrize(
    "before",
    ["port 8081\nauth True\n", "port 8081\nauth True"],
    ids=["ending in a newline", "without one"],
)
def test_an_install_seeded_without_a_prefix_gets_it(
    tmp_path: Path, before: str
) -> None:
    after, output = _run(tmp_path, before)
    assert after == "port 8081\nauth True\nurl_prefix /calibre_content\n"
    assert "Added url_prefix /calibre_content" in output
    assert _run(tmp_path, None)[0] == after, "a second run adds nothing"


def test_a_prefix_already_set_is_left_alone(tmp_path: Path) -> None:
    before = "port 8081\nurl_prefix /books\n"
    assert _run(tmp_path, before) == (before, "")


def test_no_file_no_change(tmp_path: Path) -> None:
    assert _run(tmp_path, None) == (None, "")


def test_a_file_it_cannot_write_is_named_not_a_failed_start(tmp_path: Path) -> None:
    """A regular file no one can append to, root included (the unit tier
    runs as root, which a mode 444 file does not stop): /proc/version."""
    path = tmp_path / SERVER_CONFIG
    path.parent.mkdir(parents=True)
    path.symlink_to("/proc/version")
    before = Path("/proc/version").read_text()
    after, output = _run(tmp_path, None)
    assert after == before
    assert "WARNING: could not add url_prefix /calibre_content" in output
