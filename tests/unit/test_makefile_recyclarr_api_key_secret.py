"""`make recyclarr_api_key_secret` provides the key Recyclarr 9's server needs.

The recipe writes a random key when the file is missing or empty, leaves an
existing one alone, makes it readable by the container's user, refuses a key
shorter than 32 characters while Recyclarr is on, and warns about a leftover
CRON_SCHEDULE, which Recyclarr 9 ignores.

The unit tier runs in a container without make, so these tests read the
recipe from the Makefile, expand the make variables it uses, and run it with
sh in a temporary directory.
"""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
KEY = "configs/recyclarr/secrets/api_key.txt"  # pragma: allowlist secret


def _recipe(target: str) -> str:
    """The recipe of `target` as make hands it to the shell."""
    lines = MAKEFILE.read_text().splitlines()
    start = lines.index(f"{target}:")
    recipe = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        recipe.append(line[1:].removeprefix("@"))
    return "\n".join(recipe)


def _run(tmp_path: Path, profile: str = "enabled") -> subprocess.CompletedProcess[str]:
    recipe = (
        _recipe("recyclarr_api_key_secret")
        .replace("$(dir $(RECYCLARR_API_KEY_FILE))", str(Path(KEY).parent) + "/")
        .replace("$(RECYCLARR_API_KEY_FILE)", KEY)
        .replace("$(RECYCLARR_PROFILE)", profile)
        .replace("$(CONFIG_FOLDER)", "configs")
        .replace("$$", "$")
    )
    return subprocess.run(  # nosec B603 B607
        ["sh", "-c", recipe], cwd=tmp_path, capture_output=True, text=True
    )


def _key(tmp_path: Path) -> Path:
    return tmp_path / KEY


@pytest.mark.parametrize("existing", [None, ""])
def test_writes_a_random_key_when_missing_or_empty(tmp_path, existing):
    if existing is not None:
        _key(tmp_path).parent.mkdir(parents=True)
        _key(tmp_path).write_text(existing)
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    key = _key(tmp_path).read_text()
    assert len(key) == 48 and key.isalnum()
    assert "Wrote a random key" in result.stdout


def test_keeps_an_existing_key_and_makes_it_readable(tmp_path):
    path = _key(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("k" * 40)
    path.chmod(0o600)
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert path.read_text() == "k" * 40
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_rejects_a_short_key_while_recyclarr_is_on(tmp_path):
    path = _key(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("short\n")
    result = _run(tmp_path)
    assert result.returncode != 0
    assert "fewer than 32 characters" in result.stdout


def test_allows_a_short_key_while_recyclarr_is_off(tmp_path):
    path = _key(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("short")
    assert _run(tmp_path, profile="disabled").returncode == 0


@pytest.mark.parametrize(
    ("line", "warns"),
    [
        ("CRON_SCHEDULE=@daily", True),
        ('export CRON_SCHEDULE="0 5 * * *"', True),
        ("  CRON_SCHEDULE = x", True),
        ("# CRON_SCHEDULE=@daily", False),
        ("TZ=Etc/UTC", False),
    ],
)
def test_warns_about_a_leftover_cron_schedule(tmp_path, line, warns):
    env = tmp_path / "configs/recyclarr/.env"
    env.parent.mkdir(parents=True)
    env.write_text(line + "\n")
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert ("CRON_SCHEDULE, which Recyclarr 9 ignores" in result.stdout) is warns


def test_the_calibre_checker_password_is_made_readable_too(tmp_path):
    # The same repair in calibre_checker_secret, from a file a strict umask
    # left at 600 (a fresh file already gets 644 from the recipe's umask).
    path = (
        tmp_path / "configs/calibre/secrets/checker_password.txt"
    )  # pragma: allowlist secret
    path.parent.mkdir(parents=True)
    path.write_text("p" * 32)
    path.chmod(0o600)
    recipe = _recipe("calibre_checker_secret").replace(
        "$(CALIBRE_CHECKER_PASSWORD_FILE)", str(path.relative_to(tmp_path))
    )
    subprocess.run(["sh", "-c", recipe], cwd=tmp_path, check=True)  # nosec B603 B607
    assert path.read_text() == "p" * 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_start_and_start_library_write_it_first():
    lines = MAKEFILE.read_text().splitlines()
    for target in ("start", "start_library"):
        deps = next(line for line in lines if line.startswith(f"{target}:")).split()
        assert "recyclarr_api_key_secret" in deps
