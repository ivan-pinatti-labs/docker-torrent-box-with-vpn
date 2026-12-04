"""Unit tests for scripts/migrate-configs.py.

REPO_ROOT is pointed at tmp_path, so the checkout's own configs are never
read or written.
"""

import os
import stat

import pytest

pytestmark = pytest.mark.unit

SEEDED = "VPN_SERVICE_PROVIDER=protonvpn\nSERVER_COUNTRIES=Netherlands\n"  # pragma: allowlist secret


@pytest.fixture
def migrate(load_script, tmp_path, monkeypatch):
    module = load_script("migrate-configs.py")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    return module


@pytest.fixture
def gluetun_env(tmp_path):
    path = tmp_path / "configs/gluetun/.env"
    path.parent.mkdir(parents=True)
    path.write_text(SEEDED)
    return path


def backups(path):
    return sorted(path.parent.glob(f"{path.name}.backup.*"))


def test_adds_a_missing_setting_and_backs_the_file_up(migrate, gluetun_env, capsys):
    os.chmod(gluetun_env, 0o600)
    assert migrate.main([]) == 0
    text = gluetun_env.read_text()
    assert text.startswith(SEEDED)
    assert text.endswith("HEALTH_TARGET_ADDRESSES=1.1.1.1:443,8.8.8.8:443\n")
    [backup] = backups(gluetun_env)
    assert backup.read_text() == SEEDED
    assert stat.S_IMODE(gluetun_env.stat().st_mode) == 0o600
    assert (
        "configs/gluetun/.env: added HEALTH_TARGET_ADDRESSES" in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "line",
    [
        "HEALTH_TARGET_ADDRESSES=10.0.0.1:443",
        "export HEALTH_TARGET_ADDRESSES=10.0.0.1:443",
        "  HEALTH_TARGET_ADDRESSES = 10.0.0.1:443",
        "HEALTH_TARGET_ADDRESSES=",
    ],
)
def test_keeps_a_value_already_set(migrate, gluetun_env, line, capsys):
    gluetun_env.write_text(SEEDED + line + "\n")
    assert migrate.main([]) == 0
    assert gluetun_env.read_text() == SEEDED + line + "\n"
    assert backups(gluetun_env) == []
    assert "No service .env is missing" in capsys.readouterr().out


def test_a_commented_line_is_not_a_value(migrate, gluetun_env):
    gluetun_env.write_text(SEEDED + "# HEALTH_TARGET_ADDRESSES=10.0.0.1:443\n")
    migrate.main([])
    assert gluetun_env.read_text().endswith(
        "HEALTH_TARGET_ADDRESSES=1.1.1.1:443,8.8.8.8:443\n"
    )


def test_runs_once(migrate, gluetun_env):
    migrate.main([])
    once = gluetun_env.read_text()
    migrate.main([])
    assert gluetun_env.read_text() == once
    assert len(backups(gluetun_env)) == 1


def test_ends_an_unterminated_last_line_first(migrate, gluetun_env):
    gluetun_env.write_text("SERVER_COUNTRIES=Netherlands")
    migrate.main([])
    assert gluetun_env.read_text().startswith(
        "SERVER_COUNTRIES=Netherlands\n\n### HEALTH CHECK\n"
    )


def test_an_empty_file_gains_the_setting(migrate, gluetun_env):
    gluetun_env.write_text("")
    migrate.main([])
    assert gluetun_env.read_text().endswith(
        "HEALTH_TARGET_ADDRESSES=1.1.1.1:443,8.8.8.8:443\n"
    )


def test_check_changes_nothing(migrate, gluetun_env, capsys):
    assert migrate.main(["--check"]) == 0
    assert gluetun_env.read_text() == SEEDED
    assert backups(gluetun_env) == []
    assert (
        "configs/gluetun/.env would gain HEALTH_TARGET_ADDRESSES"
        in capsys.readouterr().out
    )


def test_leaves_an_install_without_the_file_alone(migrate, tmp_path, capsys):
    # Not bootstrapped yet: seeding copies the example, which has the line.
    assert migrate.main([]) == 0
    assert not (tmp_path / "configs").exists()
    assert "No service .env is missing" in capsys.readouterr().out


def test_a_failed_write_leaves_the_file_whole(migrate, gluetun_env, monkeypatch):
    def broken(source, destination):
        raise OSError("disk full")

    monkeypatch.setattr(migrate.os, "replace", broken)
    with pytest.raises(OSError):
        migrate.main([])
    assert gluetun_env.read_text() == SEEDED
    # No temporary file left behind; the backup, made first, stays.
    left = [p.name for p in gluetun_env.parent.iterdir() if ".backup." not in p.name]
    assert left == [".env"]


def test_the_appended_lines_match_the_example(migrate):
    """What it appends is the example's own setting, so the two cannot drift."""
    example = (
        migrate.Path(__file__).resolve().parents[2] / "configs/gluetun/.env.example"
    ).read_text()
    [(relative, name, added)] = migrate.ADDED
    assert relative == "configs/gluetun/.env"
    assert added[-1] in example.splitlines()
    assert added[-1].startswith(f"{name}=")


def test_check_is_quiet_when_nothing_is_missing(migrate, gluetun_env, capsys):
    gluetun_env.write_text(SEEDED + "HEALTH_TARGET_ADDRESSES=10.0.0.1:443\n")
    assert migrate.main(["--check"]) == 0
    assert capsys.readouterr().out == ""
