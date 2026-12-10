"""Unit tests for scripts/migrate-configs.py.

REPO_ROOT is pointed at tmp_path, so the checkout's own configs are never
read or written.
"""

import os
import stat
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

# A file seeded before either added setting.
BEFORE_BOTH = "VPN_SERVICE_PROVIDER=protonvpn\nSERVER_COUNTRIES=Netherlands\n"  # pragma: allowlist secret
LOG_OFF = "HTTP_CONTROL_SERVER_LOG=off\n"
# The tests below that are about HEALTH_TARGET_ADDRESSES start from a file
# where it is the only one missing.
SEEDED = BEFORE_BOTH + LOG_OFF
DEFAULT = "HEALTH_TARGET_ADDRESSES=1.1.1.1:443,8.8.8.8:443\n"
EXAMPLE = Path(__file__).resolve().parents[2] / "configs/gluetun/.env.example"


@pytest.fixture
def migrate(load_script, tmp_path, monkeypatch):
    module = load_script("migrate-configs.py")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("CONFIG_FOLDER", raising=False)
    monkeypatch.delenv("GLUETUN_HEALTH_TARGET_ADDRESSES", raising=False)
    monkeypatch.delenv("MIGRATE_CONFIG_FOLDER", raising=False)
    monkeypatch.delenv("MIGRATE_GLUETUN_HEALTH_TARGET_ADDRESSES", raising=False)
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
    assert text.endswith(DEFAULT)
    [backup] = backups(gluetun_env)
    assert backup.read_text() == SEEDED
    # The backup is as private as the file, from the moment it exists.
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(gluetun_env.stat().st_mode) == 0o600
    assert "added HEALTH_TARGET_ADDRESSES" in capsys.readouterr().out


@pytest.mark.parametrize(
    "line",
    [
        "HEALTH_TARGET_ADDRESSES=9.9.9.9:443",
        "export HEALTH_TARGET_ADDRESSES=9.9.9.9:443",
        "  HEALTH_TARGET_ADDRESSES = 9.9.9.9:443",
        "HEALTH_TARGET_ADDRESSES: 9.9.9.9:443",
        'HEALTH_TARGET_ADDRESSES="9.9.9.9:443"',
    ],
)
def test_keeps_a_value_already_set(migrate, gluetun_env, line, capsys):
    gluetun_env.write_text(SEEDED + line + "\n")
    assert migrate.main([]) == 0
    assert gluetun_env.read_text() == SEEDED + line + "\n"
    assert backups(gluetun_env) == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "line",
    [
        "# HEALTH_TARGET_ADDRESSES=9.9.9.9:443",
        "HEALTH_TARGET_ADDRESSES=",
        'HEALTH_TARGET_ADDRESSES=""',
    ],
)
def test_a_comment_or_an_empty_value_is_no_value(migrate, gluetun_env, line):
    # gluetun reads an empty value as unset, and uses its DNS based default.
    gluetun_env.write_text(SEEDED + line + "\n")
    migrate.main([])
    assert gluetun_env.read_text().endswith(DEFAULT)


def test_the_last_assignment_decides(migrate, gluetun_env):
    gluetun_env.write_text(
        SEEDED + "HEALTH_TARGET_ADDRESSES=9.9.9.9:443\nHEALTH_TARGET_ADDRESSES=\n"
    )
    migrate.main([])
    assert gluetun_env.read_text().endswith(DEFAULT)


def test_carries_over_the_value_an_earlier_release_read_from_dotenv(
    migrate, gluetun_env, monkeypatch
):
    monkeypatch.setenv("GLUETUN_HEALTH_TARGET_ADDRESSES", "9.9.9.9:443")
    migrate.main([])
    assert gluetun_env.read_text().endswith("HEALTH_TARGET_ADDRESSES=9.9.9.9:443\n")


def test_follows_config_folder(migrate, tmp_path, monkeypatch):
    elsewhere = tmp_path / "srv/configs/gluetun/.env"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text(SEEDED)
    monkeypatch.setenv("CONFIG_FOLDER", str(tmp_path / "srv/configs"))
    migrate.main([])
    assert elsewhere.read_text().endswith(DEFAULT)


def test_a_relative_config_folder_is_the_checkouts(migrate, gluetun_env, monkeypatch):
    monkeypatch.setenv("CONFIG_FOLDER", "./configs")
    migrate.main([])
    assert gluetun_env.read_text().endswith(DEFAULT)


def test_writes_through_a_symlink(migrate, tmp_path):
    managed = tmp_path / "managed.env"
    managed.write_text(SEEDED)
    link = tmp_path / "configs/gluetun/.env"
    link.parent.mkdir(parents=True)
    link.symlink_to(managed)
    migrate.main([])
    assert link.is_symlink()
    assert managed.read_text().endswith(DEFAULT)
    [backup] = backups(link)
    assert backup.read_text() == SEEDED


def test_runs_once(migrate, gluetun_env, capsys):
    migrate.main([])
    once = gluetun_env.read_text()
    capsys.readouterr()
    migrate.main([])
    assert gluetun_env.read_text() == once
    assert len(backups(gluetun_env)) == 1
    assert capsys.readouterr().out == ""


def test_ends_an_unterminated_last_line_first(migrate, gluetun_env):
    gluetun_env.write_text("SERVER_COUNTRIES=Netherlands")
    migrate.main([])
    assert gluetun_env.read_text().startswith(
        "SERVER_COUNTRIES=Netherlands\n\n### HEALTH CHECK\n"
    )


def test_an_empty_file_gains_the_settings(migrate, gluetun_env):
    gluetun_env.write_text("")
    migrate.main([])
    lines = gluetun_env.read_text().splitlines()
    assert DEFAULT.strip() in lines
    assert LOG_OFF.strip() in lines


def test_check_changes_nothing(migrate, gluetun_env, capsys):
    assert migrate.main(["--check"]) == 0
    assert gluetun_env.read_text() == SEEDED
    assert backups(gluetun_env) == []
    assert "lacks HEALTH_TARGET_ADDRESSES" in capsys.readouterr().out


def test_check_is_quiet_when_nothing_is_missing(migrate, gluetun_env, capsys):
    gluetun_env.write_text(SEEDED + "HEALTH_TARGET_ADDRESSES=9.9.9.9:443\n")
    assert migrate.main(["--check"]) == 0
    assert capsys.readouterr().out == ""


def test_leaves_an_install_without_the_file_alone(migrate, tmp_path, capsys):
    # Not bootstrapped yet: seeding copies the example, which has the line.
    assert migrate.main([]) == 0
    assert not (tmp_path / "configs").exists()
    assert capsys.readouterr().out == ""


def test_a_failed_write_leaves_the_file_whole(migrate, gluetun_env, monkeypatch):
    real = os.replace

    def broken(source, destination):
        if Path(destination) == gluetun_env:
            raise OSError("disk full")
        real(source, destination)

    monkeypatch.setattr(migrate.os, "replace", broken)
    with pytest.raises(OSError):
        migrate.main([])
    assert gluetun_env.read_text() == SEEDED
    # No temporary file left behind; the backup, made first, stays.
    left = [p.name for p in gluetun_env.parent.iterdir() if ".backup." not in p.name]
    assert left == [".env"]


def test_the_appended_values_are_the_examples(migrate):
    """What it appends is the example's own setting, so the two cannot drift."""
    assert [(added.service, added.name) for added in migrate.ADDED] == [
        ("gluetun", "HEALTH_TARGET_ADDRESSES"),
        ("gluetun", "HTTP_CONTROL_SERVER_LOG"),
    ]
    for added in migrate.ADDED:
        assert added.lines()[-1] in EXAMPLE.read_text().splitlines()


LOG_ADDED = (
    "\n### CONTROL SERVER LOG\n"
    "# Added by scripts/migrate-configs.py (make start, make update); see\n"
    "# configs/gluetun/.env.example for why (#667).\n" + LOG_OFF
)


def test_a_file_seeded_before_the_log_setting_gains_it(migrate, gluetun_env, capsys):
    """An install seeded between #607 and #667 has the health targets only."""
    gluetun_env.write_text(BEFORE_BOTH + DEFAULT)
    migrate.main([])
    assert gluetun_env.read_text() == BEFORE_BOTH + DEFAULT + LOG_ADDED
    assert "added HTTP_CONTROL_SERVER_LOG;" in capsys.readouterr().out


def test_a_file_seeded_before_both_gains_both_in_one_write(
    migrate, gluetun_env, capsys
):
    gluetun_env.write_text(BEFORE_BOTH)
    migrate.main([])
    text = gluetun_env.read_text()
    assert text.index(DEFAULT) < text.index(LOG_OFF)
    assert text.endswith(LOG_OFF)
    [backup] = backups(gluetun_env)
    assert backup.read_text() == BEFORE_BOTH
    assert (
        "added HEALTH_TARGET_ADDRESSES, HTTP_CONTROL_SERVER_LOG;"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "line", ["HTTP_CONTROL_SERVER_LOG=on", "HTTP_CONTROL_SERVER_LOG=off"]
)
def test_a_log_setting_already_there_is_kept(migrate, gluetun_env, line, capsys):
    gluetun_env.write_text(BEFORE_BOTH + DEFAULT + line + "\n")
    migrate.main([])
    assert gluetun_env.read_text() == BEFORE_BOTH + DEFAULT + line + "\n"
    assert backups(gluetun_env) == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("root", "kept"),
    [
        ("HTTP_CONTROL_SERVER_LOG=on\n", True),
        ("export HTTP_CONTROL_SERVER_LOG=off\n", True),
        ("HTTP_CONTROL_SERVER_LOG=\n", False),
        ("# HTTP_CONTROL_SERVER_LOG=on\n", False),
    ],
)
def test_a_value_in_the_root_env_is_not_overridden(
    migrate, gluetun_env, tmp_path, root, kept
):
    """gluetun reads the root .env before its own, so an append would win."""
    (tmp_path / ".env").write_text(root)
    gluetun_env.write_text(BEFORE_BOTH + DEFAULT)
    migrate.main([])
    text = gluetun_env.read_text()
    assert (text == BEFORE_BOTH + DEFAULT) is kept
    assert text.endswith(DEFAULT if kept else LOG_ADDED)


def test_an_empty_value_in_its_own_file_beats_the_root_env(
    migrate, gluetun_env, tmp_path
):
    """Its own file is read second, so its empty value is what gluetun gets,
    and the root's value does not stop the append that fills it."""
    (tmp_path / ".env").write_text("HEALTH_TARGET_ADDRESSES=9.9.9.9:443\n")
    gluetun_env.write_text(SEEDED + "HEALTH_TARGET_ADDRESSES=\n")
    migrate.main([])
    assert gluetun_env.read_text().endswith(DEFAULT)


def test_check_names_every_missing_setting(migrate, gluetun_env, capsys):
    gluetun_env.write_text(BEFORE_BOTH)
    assert migrate.main(["--check"]) == 0
    assert gluetun_env.read_text() == BEFORE_BOTH
    assert (
        "lacks HEALTH_TARGET_ADDRESSES, HTTP_CONTROL_SERVER_LOG;"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "line",
    [
        'HEALTH_TARGET_ADDRESSES="" # use the default',
        "HEALTH_TARGET_ADDRESSES= # unset",
    ],
)
def test_a_comment_after_an_empty_value_is_no_value(migrate, gluetun_env, line):
    gluetun_env.write_text(SEEDED + line + "\n")
    migrate.main([])
    assert gluetun_env.read_text().endswith(DEFAULT)


def test_an_unclosed_quote_is_read_to_the_end(migrate, gluetun_env):
    gluetun_env.write_text(SEEDED + 'HEALTH_TARGET_ADDRESSES="9.9.9.9:443\n')
    migrate.main([])
    assert backups(gluetun_env) == []


def test_a_quoted_config_folder(migrate, gluetun_env, monkeypatch):
    monkeypatch.setenv("CONFIG_FOLDER", "'./configs'")
    migrate.main([])
    assert gluetun_env.read_text().endswith(DEFAULT)


def test_owner_only_where_the_group_cannot_be_kept(migrate, gluetun_env, monkeypatch):
    os.chmod(gluetun_env, 0o640)

    def refused(*args):
        raise PermissionError("not a member")

    monkeypatch.setattr(migrate.os, "chown", refused)
    migrate.main([])
    [backup] = backups(gluetun_env)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(gluetun_env.stat().st_mode) == 0o600


def test_keeps_the_group_and_its_mode(migrate, gluetun_env):
    os.chmod(gluetun_env, 0o640)
    group = gluetun_env.stat().st_gid
    migrate.main([])
    assert gluetun_env.stat().st_gid == group
    assert stat.S_IMODE(gluetun_env.stat().st_mode) == 0o640


@pytest.mark.parametrize("names", [["system.posix_acl_access"], OSError("unsupported")])
def test_owner_only_for_a_file_with_an_acl(migrate, gluetun_env, monkeypatch, names):
    # The group bits of a file with an ACL are its mask, not the group's.
    os.chmod(gluetun_env, 0o640)

    def listxattr(path):
        if isinstance(names, Exception):
            raise names
        return names

    monkeypatch.setattr(migrate.os, "listxattr", listxattr)
    migrate.main([])
    assert stat.S_IMODE(gluetun_env.stat().st_mode) == 0o600


def test_the_makefiles_names_come_first(migrate, tmp_path, monkeypatch):
    # The Makefile passes MIGRATE_<name>; a plain <name> is for a run by hand.
    elsewhere = tmp_path / "srv/gluetun/.env"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text(SEEDED)
    monkeypatch.setenv("CONFIG_FOLDER", "nowhere")
    monkeypatch.setenv("MIGRATE_CONFIG_FOLDER", str(tmp_path / "srv"))
    monkeypatch.setenv("GLUETUN_HEALTH_TARGET_ADDRESSES", "1.0.0.1:443")
    monkeypatch.setenv("MIGRATE_GLUETUN_HEALTH_TARGET_ADDRESSES", "9.9.9.9:443")
    migrate.main([])
    assert elsewhere.read_text().endswith("HEALTH_TARGET_ADDRESSES=9.9.9.9:443\n")


def test_a_host_without_listxattr_gets_owner_only(migrate, gluetun_env, monkeypatch):
    os.chmod(gluetun_env, 0o640)
    monkeypatch.delattr(migrate.os, "listxattr", raising=False)
    migrate.main([])
    assert stat.S_IMODE(gluetun_env.stat().st_mode) == 0o600


def test_a_backup_already_there_is_kept(migrate, gluetun_env, monkeypatch):
    # A second run in the same second finds the first one's backup name taken.
    monkeypatch.setattr(migrate.time, "strftime", lambda _: "STAMP")
    taken = gluetun_env.with_name(".env.backup.STAMP")
    taken.write_text("the first run's backup\n")
    migrate.main([])
    assert taken.read_text() == "the first run's backup\n"
    assert gluetun_env.with_name(".env.backup.STAMP-1").read_text() == SEEDED


def test_runs_out_of_backup_names_without_touching_the_file(
    migrate, gluetun_env, monkeypatch
):
    def taken(*args, **kwargs):
        raise FileExistsError

    monkeypatch.setattr(migrate.os, "link", taken)
    with pytest.raises(FileExistsError):
        migrate.main([])
    assert gluetun_env.read_text() == SEEDED
    assert [p.name for p in gluetun_env.parent.iterdir()] == [".env"]
