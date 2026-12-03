"""Unit tests for scripts/migrate-versions.py.

The script's .env and versions.env are pointed at tmp_path, so the checkout's
own files are never read or written.
"""

import os
import stat

import pytest

pytestmark = pytest.mark.unit

VERSIONS = """\
# renovate: depName=docker.io/linuxserver/sonarr
SONARR_VERSION=4.0.20@sha256:aaaa
# renovate: depName=docker.io/linuxserver/bazarr
BAZARR_VERSION=1.6.1@sha256:bbbb
NGINX_VERSION=stable-alpine
"""

# An .env seeded from the old .env.example: settings, then the pins block.
OLD_ENV = """\
UNRELATED_SETTING=kept
PYTHON_VERSION=3.14
### VERSIONS
# renovate: depName=docker.io/linuxserver/sonarr
SONARR_VERSION=4.0.19@sha256:cccc
# hold: waiting on a plugin
BAZARR_VERSION=1.5.6@sha256:dddd
NGINX_VERSION=stable-alpine
RETIRED_VERSION=1.0
"""


@pytest.fixture
def migrate(load_script, tmp_path, monkeypatch):
    module = load_script("migrate-versions.py")
    monkeypatch.setattr(module, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(module, "VERSIONS_FILE", tmp_path / "versions.env")
    (tmp_path / "versions.env").write_text(VERSIONS)
    return module


def test_clears_stale_and_unchanged_pins_and_keeps_holds(migrate, tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text(OLD_ENV)
    env.chmod(0o600)

    assert migrate.main([]) == 0

    assert env.read_text() == (
        "UNRELATED_SETTING=kept\n"
        "PYTHON_VERSION=3.14\n"
        "### VERSIONS\n"
        "# hold: waiting on a plugin\n"
        "BAZARR_VERSION=1.5.6@sha256:dddd\n"
        "RETIRED_VERSION=1.0\n"
    )
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    backups = list(tmp_path.glob(".env.backup.*"))
    assert len(backups) == 1
    assert backups[0].read_text() == OLD_ENV
    out = capsys.readouterr().out
    assert "Cleared 2 image pin(s) from .env" in out
    assert "SONARR_VERSION: 4.0.19, removed, versions.env has 4.0.20" in out
    assert "BAZARR_VERSION: 1.5.6, held (versions.env has 1.6.1)" in out
    assert "NGINX_VERSION: stable-alpine, removed, same as versions.env" in out
    assert f"The previous .env is at {backups[0].name}." in out


def test_a_second_run_finds_only_the_hold(migrate, tmp_path, capsys):
    (tmp_path / ".env").write_text(OLD_ENV)
    migrate.main([])
    capsys.readouterr()

    assert migrate.main([]) == 0

    out = capsys.readouterr().out
    assert ".env holds 1 image pin(s) back on purpose:" in out
    assert len(list(tmp_path.glob(".env.backup.*"))) == 1


def test_check_reports_and_changes_nothing(migrate, tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text(OLD_ENV)

    assert migrate.main(["--check"]) == 0

    assert env.read_text() == OLD_ENV
    assert not list(tmp_path.glob(".env.backup.*"))
    out = capsys.readouterr().out
    assert "NOTICE: .env still pins 2 image(s), which override versions.env:" in out
    assert "SONARR_VERSION: 4.0.19, would remove, versions.env has 4.0.20" in out
    assert "Run 'make migrate_versions'" in out


def test_check_is_silent_without_pins(migrate, tmp_path, capsys):
    (tmp_path / ".env").write_text("UNRELATED_SETTING=kept\n")

    assert migrate.main(["--check"]) == 0

    assert capsys.readouterr().out == ""


def test_says_so_when_there_is_nothing_to_migrate(migrate, tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("UNRELATED_SETTING=kept")

    assert migrate.main([]) == 0

    assert env.read_text() == "UNRELATED_SETTING=kept"
    assert "carries no image pins" in capsys.readouterr().out


def test_keeps_a_missing_final_newline_missing(migrate, tmp_path):
    env = tmp_path / ".env"
    env.write_text("SONARR_VERSION=4.0.19\nUNRELATED_SETTING=kept")

    migrate.main([])

    assert env.read_text() == "UNRELATED_SETTING=kept"


def test_a_pin_on_the_first_line_has_nothing_above_it(migrate, tmp_path):
    env = tmp_path / ".env"
    env.write_text("SONARR_VERSION=4.0.19\n")

    migrate.main([])

    assert env.read_text() == ""


def test_an_empty_pin_reads_as_empty(migrate, tmp_path, capsys):
    (tmp_path / ".env").write_text("SONARR_VERSION=\n")

    migrate.main([])

    assert "SONARR_VERSION: (empty), removed" in capsys.readouterr().out


def test_names_a_digest_only_change(migrate, tmp_path, capsys):
    (tmp_path / ".env").write_text("SONARR_VERSION=4.0.20@sha256:eeee\n")

    migrate.main([])

    assert (
        "SONARR_VERSION: 4.0.20, removed, versions.env pins that tag to another digest"
        in capsys.readouterr().out
    )


def test_no_env_yet(migrate, capsys):
    assert migrate.main([]) == 0

    assert "No .env yet" in capsys.readouterr().out


def test_refuses_without_versions_env(migrate, tmp_path, capsys):
    (tmp_path / "versions.env").unlink()

    assert migrate.main([]) == 1

    assert "versions.env not found" in capsys.readouterr().err


def test_a_failed_write_leaves_env_and_no_temporary_file(
    migrate, tmp_path, monkeypatch
):
    env = tmp_path / ".env"
    env.write_text(OLD_ENV)

    def refuse(*_):
        raise OSError("disk full")

    monkeypatch.setattr(migrate.os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        migrate.main([])

    assert env.read_text() == OLD_ENV
    leftovers = [name for name in os.listdir(tmp_path) if name.startswith(".env.")]
    assert [name for name in leftovers if not name.startswith(".env.backup.")] == []


# log_rotator became cron_log_rotator (#577): an .env seeded before it.
RENAMED_ENV = """\
UNRELATED_SETTING=kept
LOG_ROTATOR_UID=2000
LOG_ROTATOR_PROFILE=disabled
LOG_ROTATOR_MEMORY=32mb
CRON_LOG_ROTATOR_MEMORY=48mb
"""


def test_renames_old_setting_names_keeping_their_values(migrate, tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text(RENAMED_ENV)

    assert migrate.main([]) == 0

    assert env.read_text() == (
        "UNRELATED_SETTING=kept\n"
        "CRON_LOG_ROTATOR_UID=2000\n"
        "CRON_LOG_ROTATOR_PROFILE=disabled\n"
        # The new name was already set, so the old line is dropped.
        "CRON_LOG_ROTATOR_MEMORY=48mb\n"
    )
    assert len(list(tmp_path.glob(".env.backup.*"))) == 1
    out = capsys.readouterr().out
    assert "LOG_ROTATOR_UID: renamed to CRON_LOG_ROTATOR_UID" in out
    assert "LOG_ROTATOR_MEMORY: renamed to CRON_LOG_ROTATOR_MEMORY" in out
    assert "Cleared" not in out


def test_check_reports_a_rename_and_changes_nothing(migrate, tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text(RENAMED_ENV)

    assert migrate.main(["--check"]) == 0

    assert env.read_text() == RENAMED_ENV
    assert not list(tmp_path.glob(".env.backup.*"))
    out = capsys.readouterr().out
    assert "LOG_ROTATOR_PROFILE: would rename to CRON_LOG_ROTATOR_PROFILE" in out
    assert "Run 'make migrate_versions' to rename them" in out


def test_a_renamed_pin_is_then_cleared_like_any_other(migrate, tmp_path, capsys):
    (tmp_path / "versions.env").write_text(
        VERSIONS + "CRON_LOG_ROTATOR_VERSION=3.24@sha256:eeee\n"
    )
    env = tmp_path / ".env"
    env.write_text("LOG_ROTATOR_VERSION=3.22@sha256:ffff\n")

    assert migrate.main([]) == 0

    assert env.read_text() == ""
    out = capsys.readouterr().out
    assert "LOG_ROTATOR_VERSION: renamed to CRON_LOG_ROTATOR_VERSION" in out
    assert "CRON_LOG_ROTATOR_VERSION: 3.22, removed, versions.env has 3.24" in out


def test_the_last_assignment_of_an_old_name_wins(migrate, tmp_path):
    """make, compose and dotenv.sh all take the last line; so does the rename."""
    env = tmp_path / ".env"
    env.write_text(
        "LOG_ROTATOR_PROFILE=enabled\n"
        "UNRELATED_SETTING=kept\n"
        "LOG_ROTATOR_PROFILE=disabled\n"
    )

    assert migrate.main([]) == 0

    assert (
        env.read_text()
        == (
            "UNRELATED_SETTING=kept\nCRON_LOG_ROTATOR_PROFILE=disabled\n"  # pragma: allowlist secret
        )
    )


def test_an_exported_or_spaced_old_name_is_renamed(migrate, tmp_path):
    env = tmp_path / ".env"
    env.write_text("export LOG_ROTATOR_UID=2000\nLOG_ROTATOR_GID = 2001\n")

    assert migrate.main([]) == 0

    assert env.read_text() == "CRON_LOG_ROTATOR_UID=2000\nCRON_LOG_ROTATOR_GID=2001\n"


def test_a_dropped_old_pin_takes_its_hold_comment_along(migrate, tmp_path, capsys):
    """Left behind, the hold would sit above the next pin and keep it."""
    (tmp_path / "versions.env").write_text(
        VERSIONS + "CRON_LOG_ROTATOR_VERSION=3.24@sha256:eeee\n"
    )
    env = tmp_path / ".env"
    env.write_text(
        "CRON_LOG_ROTATOR_VERSION=3.23@sha256:9999\n"
        "# hold: testing\n"
        "LOG_ROTATOR_VERSION=3.22@sha256:ffff\n"
        "SONARR_VERSION=4.0.19@sha256:cccc\n"
    )

    assert migrate.main([]) == 0

    assert env.read_text() == ""
    out = capsys.readouterr().out
    assert "SONARR_VERSION: 4.0.19, removed" in out


def test_an_indented_old_name_counts_as_its_last_assignment(migrate, tmp_path):
    env = tmp_path / ".env"
    env.write_text("LOG_ROTATOR_PROFILE=enabled\n  LOG_ROTATOR_PROFILE=disabled\n")

    assert migrate.main([]) == 0

    assert env.read_text() == "CRON_LOG_ROTATOR_PROFILE=disabled\n"


def test_a_reference_to_an_old_name_follows_the_rename(migrate, tmp_path):
    env = tmp_path / ".env"
    env.write_text("LOG_ROTATOR_UID=1504\nLOG_ROTATOR_GID=${LOG_ROTATOR_UID}\n")

    assert migrate.main([]) == 0

    assert env.read_text() == (
        "CRON_LOG_ROTATOR_UID=1504\nCRON_LOG_ROTATOR_GID=${CRON_LOG_ROTATOR_UID}\n"
    )


@pytest.mark.parametrize(
    "expression",
    ["${%s}", "$%s", "${%s:-1504}", "${%s-1504}", "${%s:?unset}", "${%s:+1504}"],
)
def test_a_reference_keeps_its_braces_and_operators(migrate, tmp_path, expression):
    env = tmp_path / ".env"
    env.write_text(
        f"LOG_ROTATOR_UID=1504\nLOG_ROTATOR_GID={expression % 'LOG_ROTATOR_UID'}\n"
    )

    assert migrate.main([]) == 0

    assert env.read_text() == (
        f"CRON_LOG_ROTATOR_UID=1504\nCRON_LOG_ROTATOR_GID={expression % 'CRON_LOG_ROTATOR_UID'}\n"
    )


def test_an_old_name_the_new_one_refers_to_stays(migrate, tmp_path, capsys):
    """Renamed, CRON_LOG_ROTATOR_UID=${LOG_ROTATOR_UID} would refer to itself."""
    env = tmp_path / ".env"
    text = "LOG_ROTATOR_UID=1504\nCRON_LOG_ROTATOR_UID=${LOG_ROTATOR_UID}\nUNRELATED_SETTING=kept\n"
    env.write_text(text)

    assert migrate.main([]) == 0
    assert env.read_text() == text
    assert migrate.main(["--check"]) == 0
    assert "would rename" not in capsys.readouterr().out


def test_an_unreferenced_old_name_is_dropped_when_the_new_one_is_set(migrate, tmp_path):
    env = tmp_path / ".env"
    env.write_text("LOG_ROTATOR_UID=1504\nCRON_LOG_ROTATOR_UID=2000\n")

    assert migrate.main([]) == 0

    assert env.read_text() == "CRON_LOG_ROTATOR_UID=2000\n"
