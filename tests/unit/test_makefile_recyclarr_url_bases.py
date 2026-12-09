"""`make recyclarr_url_bases` adds the URL bases Recyclarr 9 needs.

Sonarr and Radarr serve under /sonarr and /radarr and redirect a request
without it. Recyclarr 8 followed that redirect; Recyclarr 9 fails the sync on
it. The recipe adds the URL base to the default URLs of a secrets.yml seeded
before the example carried them, and leaves any other URL alone.

The unit tier runs in a container without make, so these tests read the
recipe from the Makefile, expand the make variables it uses, and run it with
sh in a temporary directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
SECRETS = "configs/recyclarr/config/secrets.yml"  # pragma: allowlist secret
EXAMPLE = REPO_ROOT / (SECRETS + ".example")
OLD = (
    "sonarr_url: http://sonarr:8989\n"
    'sonarr_apikey: "66666666666666666666666666666666"\n'  # pragma: allowlist secret
    "radarr_url: https://radarr:7879\n"
    'radarr_apikey: "11111111111111111111111111111111"\n'  # pragma: allowlist secret
)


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


def _run(tmp_path: Path, content: str | None) -> subprocess.CompletedProcess[str]:
    if content is not None:
        path = tmp_path / SECRETS
        path.parent.mkdir(parents=True)
        path.write_text(content)
    recipe = (
        _recipe("recyclarr_url_bases")
        .replace("$(RECYCLARR_SECRETS_FILE)", SECRETS)
        .replace("$$", "$")
    )
    return subprocess.run(  # nosec B603 B607
        ["sh", "-c", recipe], cwd=tmp_path, capture_output=True, text=True
    )


def _urls(text: str) -> list[str]:
    return [line for line in text.splitlines() if "_url:" in line]


def test_adds_the_url_bases_to_the_old_defaults(tmp_path):
    result = _run(tmp_path, OLD)
    assert result.returncode == 0, result.stderr
    text = (tmp_path / SECRETS).read_text()
    assert _urls(text) == [
        "sonarr_url: http://sonarr:8989/sonarr",
        "radarr_url: https://radarr:7879/radarr",
    ]
    # The keys are left exactly as they were.
    assert text.replace("8989/sonarr", "8989").replace("7879/radarr", "7879") == OLD
    assert "URL bases" in result.stdout


def test_a_trailing_slash_is_replaced_too(tmp_path):
    _run(tmp_path, OLD.replace("8989\n", "8989/\n").replace("7879\n", "7879/\n"))
    assert _urls((tmp_path / SECRETS).read_text()) == [
        "sonarr_url: http://sonarr:8989/sonarr",
        "radarr_url: https://radarr:7879/radarr",
    ]


def test_leaves_a_fixed_or_custom_url_alone(tmp_path):
    content = (
        "sonarr_url: http://sonarr:8989/sonarr\n"
        "radarr_url: https://media.example:7879/movies\n"
    )
    result = _run(tmp_path, content)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / SECRETS).read_text() == content
    assert result.stdout == ""


def test_a_failed_write_fails_the_recipe(tmp_path):
    # sed -i writes a new file beside the old one, so a folder it cannot
    # write to makes it fail, and the recipe must fail with it.
    folder = tmp_path / SECRETS
    folder.parent.mkdir(parents=True)
    folder.write_text(OLD)
    folder.parent.chmod(0o555)
    try:
        result = _run(tmp_path, None)
    finally:
        folder.parent.chmod(0o755)
    if result.returncode == 0 and "8989/sonarr" in folder.read_text():
        pytest.skip("the folder stayed writable (running as root)")
    assert result.returncode != 0
    assert "could not add" in result.stdout
    assert "Added" not in result.stdout
    assert folder.read_text() == OLD


def test_does_nothing_without_a_secrets_file(tmp_path):
    result = _run(tmp_path, None)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / SECRETS).exists()


def test_the_example_already_carries_the_url_bases(tmp_path):
    result = _run(tmp_path, EXAMPLE.read_text())
    assert result.returncode == 0, result.stderr
    assert (tmp_path / SECRETS).read_text() == EXAMPLE.read_text()
    assert "sonarr_url: http://sonarr:8989/sonarr" in EXAMPLE.read_text()
    assert "radarr_url: https://radarr:7879/radarr" in EXAMPLE.read_text()


def test_start_and_start_library_run_it():
    lines = MAKEFILE.read_text().splitlines()
    for target in ("start", "start_library"):
        deps = next(line for line in lines if line.startswith(f"{target}:")).split()
        assert "recyclarr_url_bases" in deps
