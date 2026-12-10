"""Pre-flight checks: verify system requirements before starting the stack."""

import base64
import pathlib
import platform
import re
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.prerequisites


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10)


def _version_tuple(version_str: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", version_str)
    return tuple(int(p) for p in parts[:3])


def _detect_runtime() -> str:
    """Pick whichever container runtime is both present and actually usable.

    Prefer podman when it works, matching this project's own Makefile
    default for local development. Some environments, GitHub Actions
    runners in particular, ship a podman CLI binary with no functional
    daemon behind it, so presence alone isn't enough: confirm `podman info`
    actually succeeds before preferring it over docker.
    """
    if shutil.which("podman"):
        try:
            if (
                subprocess.run(
                    ["podman", "info"], capture_output=True, timeout=5
                ).returncode
                == 0
            ):
                return "podman"
        except subprocess.TimeoutExpired, OSError:
            pass
    return "docker"


def test_docker_or_podman_available():
    has_docker = shutil.which("docker") is not None
    has_podman = shutil.which("podman") is not None
    assert has_docker or has_podman, "Neither docker nor podman found in PATH"


def test_docker_version():
    runtime = _detect_runtime()
    result = run([runtime, "--version"])
    assert result.returncode == 0, f"{runtime} --version failed: {result.stderr}"
    ver = _version_tuple(result.stdout)
    if runtime == "docker":
        assert ver >= (26, 0, 0), f"Docker {ver} < 26.0.0 required"
    else:
        assert ver >= (4, 0, 0), f"Podman {ver} < 4.0.0 required"


def _answers(cmd: list[str]) -> bool:
    """True when the command exists and exits 0 within run()'s timeout.

    A missing binary is an answer of no, not an error: a host with podman and
    no docker raises FileNotFoundError from `docker compose version`, which
    used to crash the whole test before podman's own compose was ever asked.
    """
    try:
        return run(cmd).returncode == 0
    except subprocess.TimeoutExpired, OSError:
        return False


def test_compose_available():
    # A slow or missing flavour counts as "this flavour did not answer", not as
    # a hard failure of the whole test, otherwise it aborts the test before
    # the others are ever checked, even when one of them is perfectly usable.
    # Handled at this call site rather than in run() itself: run() is shared
    # by every other probe in this file, and broadening it there would change
    # what a timeout means for all of them, not just this one.
    has_docker_compose_plugin = _answers(["docker", "compose", "version"])
    has_docker_compose_standalone = shutil.which("docker-compose") is not None
    has_podman_compose = shutil.which("podman-compose") is not None
    # podman's own subcommand, which answers only when it finds a provider.
    has_podman_compose_subcommand = _answers(["podman", "compose", "version"])
    assert (
        has_docker_compose_plugin
        or has_docker_compose_standalone
        or has_podman_compose
        or has_podman_compose_subcommand
    ), (
        "No Docker Compose found. Install via: apt install docker-compose-plugin "
        "(or podman-compose for Podman)"
    )


def test_container_daemon_running():
    runtime = _detect_runtime()
    result = run([runtime, "info"])
    assert result.returncode == 0, (
        f"{runtime} daemon is not running or not accessible: {result.stderr}"
    )


def test_linux_kernel_version():
    release = platform.release()
    major, minor = map(int, release.split(".")[:2])
    assert (major, minor) >= (5, 6), (
        f"Kernel {release} is below 5.6 (required for WireGuard in-tree support)"
    )


def test_wireguard_available():
    """WireGuard must be either loaded (lsmod) or available as a loadable module (modinfo)."""
    in_lsmod = "wireguard" in run(["lsmod"]).stdout
    if in_lsmod or pathlib.Path("/sys/module/wireguard").exists():
        return
    # The suite runs in the nested test runner, which shares the host's kernel
    # but not its /lib/modules, so a module that is available and not yet
    # loaded cannot be seen from there. That is a question for the host, which
    # `make check_requirements` asks; here it is a skip rather than a failure.
    if not pathlib.Path("/lib/modules", platform.release()).is_dir():
        pytest.skip(
            "WireGuard is not loaded and this kernel's modules are not visible "
            "here (a container); make check_requirements checks the host"
        )
    # Module built-in to kernel or available but not yet loaded: check with modinfo
    modinfo = run(["modinfo", "wireguard"])
    assert modinfo.returncode == 0, (
        "WireGuard is neither loaded nor available as a kernel module. "
        "Install wireguard or wireguard-dkms, or use a kernel ≥5.6 with CONFIG_WIREGUARD."
    )


def test_make_version():
    result = run(["make", "--version"])
    assert result.returncode == 0, "make not found"
    ver = _version_tuple(result.stdout)
    assert ver >= (4, 0), f"make {ver} < 4.0 required"


def test_yq_version():
    assert shutil.which("yq"), "yq not found in PATH"
    result = run(["yq", "--version"])
    assert result.returncode == 0
    ver = _version_tuple(result.stdout)
    assert ver >= (4, 44), f"yq {ver} < 4.44 required"


def test_xmlstarlet_available():
    assert shutil.which("xmlstarlet"), "xmlstarlet not found in PATH"
    result = run(["xmlstarlet", "--version"])
    assert result.returncode == 0


# --- Repo hygiene: live runtime state must never become committable ---------
#
# configs/*/.gitignore each start with a blanket `*` and then re-include the
# handful of files that belong in git. A stray `!config/<app>.db` negation in
# one of those files silently re-armed every live database for `git add -A`,
# which is how they were committed in the first place. These tests fail if a
# negation like that comes back.

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

# Ignored live files that need no committed seed, because the app writes them
# itself on first run. configs/jellyfin/config/network.xml used to be listed
# here too, but it is seeded from network.xml.example now (see the Makefile),
# so it is held to the seed check like any other curated config.
APP_GENERATED_NO_SEED = {
    "configs/jellyfin/config/config/network.xml",
}

RUNTIME_STATE = [
    "configs/bazarr/config/config/config.yaml",
    "configs/bazarr/config/db/bazarr.db",
    "configs/calibre/config/.config/calibre/gui.json",
    "configs/calibre/config/.config/calibre/gui.py.json",
    "configs/calibre/config/.config/calibre/global.py.json",
    "configs/calibre/config/.config/calibre/dynamic.pickle.json",
    "configs/calibre/config/.config/calibre/server-config.txt",
    "configs/calibre-web/config/app.db",
    "configs/calibre-web/config/client_secrets.json",
    "configs/jellyfin/config/network.xml",
    "configs/jellyfin/config/config/network.xml",
    "configs/jellyfin/config/data/jellyfin.db",
    "configs/korsync/data/koreader-sync.db",
    "configs/lazylibrarian/config/lazylibrarian.db",
    "configs/lidarr/config/lidarr.db",
    "configs/mylar/config/mylar/mylar.db",
    "configs/notifiarr/.env",
    "configs/prowlarr/config/prowlarr.db",
    "configs/qbittorrent/config/qBittorrent/qBittorrent.conf",
    "configs/radarr/config/radarr.db",
    "configs/sabnzbd/config/sabnzbd.ini",
    "configs/sonarr/config/sonarr.db",
    "configs/whisparr/config/whisparr.db",
    "configs/whisparr/config/whisparr2.db",
    "configs/whisparr/config/whisparr3.db",
]


@pytest.mark.parametrize("rel_path", RUNTIME_STATE)
def test_runtime_state_is_gitignored(rel_path):
    """Live databases and app-rewritten configs must be ignored by git.

    --no-index matters: `git check-ignore` stays silent for paths already in
    the index, which would mask a file that is both tracked and ignored.
    """
    result = run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "--no-index", "-q", rel_path]
    )
    assert result.returncode == 0, (
        f"{rel_path} is not gitignored. It holds live state or credentials and "
        f"would be staged by `git add -A`. Check configs/*/.gitignore for a "
        f"`!` negation that re-includes it."
    )


@pytest.mark.parametrize("rel_path", RUNTIME_STATE)
def test_runtime_state_is_not_tracked(rel_path):
    """Nothing in RUNTIME_STATE may be in the index, ignored or not."""
    result = run(["git", "-C", str(REPO_ROOT), "ls-files", "--error-unmatch", rel_path])
    assert result.returncode != 0, (
        f"{rel_path} is tracked in git. Run "
        f"`git rm --cached {rel_path}` (the file stays on disk)."
    )


def test_no_databases_tracked():
    """No SQLite database anywhere in the repo may be tracked."""
    result = run(["git", "-C", str(REPO_ROOT), "ls-files"])
    assert result.returncode == 0
    tracked_dbs = [
        line
        for line in result.stdout.splitlines()
        if line.endswith((".db", ".sqlite", ".sqlite3"))
    ]
    assert not tracked_dbs, f"tracked database files: {tracked_dbs}"


# The legacy Jellyfin header as code sends it: a curl -H (grouped flags too,
# -fsSH) or --header argument, or a quoted name (a Python headers dict).
_LEGACY_JELLYFIN_HEADER = re.compile(
    r"""(-[A-Za-z]*H\s*|--header[\s=]\s*|["'])X-Emby-(Authorization|Token)""",
    re.IGNORECASE,
)


def _strip_comment(line: str) -> str:
    """The line up to its comment: an unquoted # that starts a word.

    A # inside a word (${#arr}, $#) or inside quotes stays, so header text
    there is still scanned. $'...' (ANSI-C quoting) is tracked apart from
    '...', since a backslash escapes a quote inside it.
    """
    quote = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote[-1]:
                quote = None
        elif char == "'" and index > 0 and line[index - 1] == "$":
            quote = "$'"
        elif char in "'\"":
            quote = char
        # A word starts after whitespace or a shell operator (true;# ...).
        elif char == "#" and (index == 0 or line[index - 1] in " \t;&|()<>"):
            return line[:index]
    return line


def _sends_legacy_jellyfin_header(line: str) -> bool:
    return bool(_LEGACY_JELLYFIN_HEADER.search(_strip_comment(line)))


@pytest.mark.parametrize(
    ("line", "sends"),
    [
        ("""curl -H 'X-Emby-Authorization: MediaBrowser x' u""", True),
        ('curl -fsSH "X-Emby-Authorization: MediaBrowser x" "$url"', True),
        ("curl --header=X-Emby-Token:abc u", True),
        ('headers = {"X-Emby-Token": key}', True),
        ("""curl -H 'Authorization: MediaBrowser x' u  # was X-Emby-Token""", False),
        ("# curl -H X-Emby-Authorization: retired", False),
        ("true;# curl -H X-Emby-Authorization: retired", False),
        ("""curl -H 'X-Emby-Token: x' u|#""", True),
        ('  # replaces "X-Emby-Token".', False),
        ("""echo "${#items}" -H 'X-Emby-Token: x'""", True),
        ("""curl -H 'Authorization: MediaBrowser x' u""", False),
        ("""printf '%s' $'a\\' # b'; curl -H 'X-Emby-Token: x' u""", True),
        ("""printf '%s' $'a\\n' # was X-Emby-Token""", False),
    ],
)
def test_legacy_jellyfin_header_matcher(line, sends):
    assert _sends_legacy_jellyfin_header(line) is sends


def test_no_legacy_jellyfin_auth_headers():
    """Scripts authenticate to Jellyfin with the Authorization header.

    Jellyfin 12 turns EnableLegacyAuthorization off and refuses the legacy
    X-Emby-Authorization and X-Emby-Token headers, while 10.11 accepts both
    forms, so a legacy header works on the pinned image and breaks on the
    first 12.x bump (#537). A comment may name them.
    """
    # -z keeps paths exactly as they are; without it git quotes unusual ones.
    result = run(["git", "-C", str(REPO_ROOT), "ls-files", "-z", "scripts", "Makefile"])
    assert result.returncode == 0
    offenders = [
        f"{path}:{number}"
        for path in result.stdout.split("\0")
        if path and (REPO_ROOT / path).is_file()
        for number, line in enumerate(
            (REPO_ROOT / path).read_text(errors="replace").splitlines(), start=1
        )
        if _sends_legacy_jellyfin_header(line)
    ]
    assert not offenders, f"legacy Jellyfin auth header in: {offenders}"


def _seeded_configs() -> list[str]:
    """Live paths that `make bootstrap` seeds via scripts/seed-configs.sh."""
    makefile = (REPO_ROOT / "Makefile").read_text()
    # Anchored to the actual recipe-line form (`@./scripts/seed-configs.sh
    # <path>`), not a bare mention anywhere in the file: a prose comment
    # ("seed-configs.sh only copies when...") previously matched too,
    # producing a bogus "only" parametrize case.
    return re.findall(r"^\t@\./scripts/seed-configs\.sh (\S+)$", makefile, re.MULTILINE)


def test_bootstrap_seeds_something():
    assert _seeded_configs(), "no seed-configs.sh invocations found in the Makefile"


@pytest.mark.parametrize("live_path", _seeded_configs())
def test_seeded_config_has_tracked_example(live_path):
    """Every seeded path needs a committed <path>.example, or bootstrap breaks.

    seed-configs.sh exits non-zero when the .example is missing, so a fresh
    clone would fail at `make bootstrap` rather than at first container start.
    """
    example = f"{live_path}.example"
    assert (REPO_ROOT / example).is_file(), f"{example} does not exist"
    result = run(["git", "-C", str(REPO_ROOT), "ls-files", "--error-unmatch", example])
    assert result.returncode == 0, f"{example} exists but is not tracked by git"


def _needs_seed(rel_path: str) -> bool:
    """Whether a RUNTIME_STATE path is a curated config rather than app output."""
    return (
        not rel_path.endswith((".db", ".sqlite", ".sqlite3"))
        and rel_path not in APP_GENERATED_NO_SEED
    )


# Filtered rather than skipped inside the test. A database the app creates on
# first run, or a file listed in APP_GENERATED_NO_SEED, has nothing to check
# here, and as parametrize cases they only ever reported as skips on every run,
# which reads as coverage missing where there is none to have.
@pytest.mark.parametrize("rel_path", [p for p in RUNTIME_STATE if _needs_seed(p)])
def test_runtime_state_has_seed_when_app_needs_one(rel_path):
    """A live file that is ignored must either be app-generated or have a seed.

    Databases the app creates on first run need no seed, and neither do the
    files in APP_GENERATED_NO_SEED; both are left out of the parametrize list.
    Hand-tuned configs do, otherwise untracking them silently drops settings
    for fresh clones.
    """
    example = REPO_ROOT / f"{rel_path}.example"
    assert example.is_file(), (
        f"{rel_path} is ignored but has no {example.name} seed, so a fresh "
        f"clone loses its curated settings"
    )
    assert rel_path in _seeded_configs(), (
        f"{rel_path}.example exists but `make bootstrap` never copies it into place"
    )


# Homepage's Grafana widget sends a precomputed Basic-auth header rather than a
# password, so two seeded files have to agree about the same credential:
# grafana.ini.example sets Grafana's admin user and password, and
# homepage_auth.txt.example carries base64 of exactly that pair. They disagreed,
# `changeme:changeme` against grafana's own `admin:changeme`, and a fresh clone
# that enabled Grafana got HTTP 403 from the widget. It stayed invisible because
# GRAFANA_PROFILE ships disabled, so generate-homepage-services.py drops the
# Grafana entry and test_homepage_widget_integrations never checks it, and
# because `make bootstrap` rotates both files together and papers over the seed.
# CI seeds without rotating, which is the case that breaks.
GRAFANA_INI_EXAMPLE = "configs/grafana/config/grafana.ini.example"
GRAFANA_HOMEPAGE_AUTH_EXAMPLE = "configs/grafana/secrets/homepage_auth.txt.example"


def _grafana_example_admin() -> tuple[str, str]:
    """The admin user and password grafana.ini.example seeds Grafana with."""
    ini = (REPO_ROOT / GRAFANA_INI_EXAMPLE).read_text()
    found = {}
    for key in ("admin_user", "admin_password"):
        match = re.search(rf"^{key}\s*=\s*(.+)$", ini, re.MULTILINE)
        assert match, f"{GRAFANA_INI_EXAMPLE} declares no {key}"
        found[key] = match.group(1).strip()
    return found["admin_user"], found["admin_password"]


def test_homepage_grafana_auth_seed_matches_grafana_admin():
    """The seeded Basic-auth header has to encode the seeded admin credential."""
    user, password = _grafana_example_admin()
    expected = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    actual = (REPO_ROOT / GRAFANA_HOMEPAGE_AUTH_EXAMPLE).read_text().strip()
    assert actual == expected, (
        f"{GRAFANA_HOMEPAGE_AUTH_EXAMPLE} does not encode "
        f"{GRAFANA_INI_EXAMPLE}'s admin credential, so a clone that seeds "
        f"without rotating gets HTTP 403 from Homepage's Grafana widget. "
        f"Expected {expected!r}, found {actual!r}."
    )


@pytest.mark.parametrize(
    ("vpn_on", "routes", "warns", "fails"),
    [
        ("readarr", "", True, False),
        ("readarr,sonarr", "docker-compose.routes/sonarr-vpn.yml", True, False),
        ("sonarr", "docker-compose.routes/sonarr-vpn.yml", False, False),
        ("bogus", None, False, True),
    ],
)
def test_makefile_ignores_a_retired_vpn_on_service(vpn_on, routes, warns, fails):
    """A retired service in VPN_ON is ignored with a warning, not refused (#545).

    Every target parses VPN_ON first, so refusing a token an older .env still
    carries would stop `make update` too. An unknown token is still refused.
    """
    result = subprocess.run(  # nosec B603 B607 - fixed arguments
        [
            "make",
            "--no-print-directory",
            "--eval",
            "show_routes: ; @echo ROUTES=$(ROUTE_FILES)",
            "show_routes",
            f"VPN_ON={vpn_on}",
        ],
        cwd=pathlib.Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if fails:
        assert result.returncode != 0
        assert "Unknown VPN_ON service(s) [bogus]" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("ROUTES=", 1)[1].split() == routes.split()
    assert ("no longer part of this stack" in result.stderr) is warns


def _recreate_routes(tmp_path, saved, *args, dotenv_vpn_on=None, dotenv_routes=None):
    """What `make recreate` would pass compose and decide about VPN_ON.

    saved is what `make start` left in the VPN_ON state file (None for no
    file). dotenv_vpn_on and dotenv_routes stand for VPN_ON and ROUTE_FILES
    set in .env; args go on the command line.
    """
    state = tmp_path / "vpn_on.state"
    if saved is not None:
        state.write_text(f"{saved}\n")
    show = (
        "show_recreate: ; @echo 'FILES=$(RECREATE_COMPOSE_FILES)"
        "|CHANGED=$(RECREATE_VPN_ON_CHANGED)|DRIFT=$(RECREATE_VPN_ON_DRIFT)"
        "|ROUTES_ORIGIN=$(origin ROUTE_FILES)'"
    )
    # --eval runs before the Makefile is read, so its assignments come from
    # a file as .env's do. VPN_ON needs override, since .env.example sets it
    # and the Makefile's include would undo it; ROUTE_FILES, which .env.example
    # leaves out, must not, since its origin is what is being tested.
    dotenv_args = []
    if dotenv_vpn_on is not None:
        dotenv_args.append(f"--eval=override VPN_ON := {dotenv_vpn_on}")
    if dotenv_routes is not None:
        dotenv_args.append(f"--eval=ROUTE_FILES := {dotenv_routes}")
    result = subprocess.run(  # nosec B603 B607 - fixed arguments
        [
            "make",
            "--no-print-directory",
            *dotenv_args,
            f"--eval={show}",
            "show_recreate",
            f"VPN_STATE_FILE={state}",
            *args,
        ],
        cwd=pathlib.Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    fields = dict(field.split("=", 1) for field in result.stdout.strip().split("|"))
    if dotenv_routes is not None:
        assert fields["ROUTES_ORIGIN"] == "file", (
            "ROUTE_FILES is not set as .env sets it"
        )
    return fields["FILES"].split()[1::2], fields["CHANGED"], fields["DRIFT"]


def test_recreate_keeps_the_routes_the_stack_was_started_with(tmp_path):
    """A VPN_ON changed in .env since `make start` is named, not applied."""
    files, changed, drift = _recreate_routes(tmp_path, "sonarr", dotenv_vpn_on="radarr")
    assert files == ["docker-compose.yml", "docker-compose.routes/sonarr-vpn.yml"]
    assert not changed
    assert drift


def test_recreate_keeps_saved_routes_when_vpn_on_is_cleared_in_dotenv(tmp_path):
    files, changed, drift = _recreate_routes(tmp_path, "sonarr", dotenv_vpn_on="")
    assert files == ["docker-compose.yml", "docker-compose.routes/sonarr-vpn.yml"]
    assert not changed
    assert drift


def test_recreate_keeps_a_saved_empty_vpn_on(tmp_path):
    """Started with no VPN routes: an empty state file is not a missing one."""
    files, changed, drift = _recreate_routes(tmp_path, "", dotenv_vpn_on="sonarr")
    assert files == ["docker-compose.yml"]
    assert not changed
    assert drift


def test_recreate_refuses_a_command_line_vpn_on_against_a_saved_empty_one(tmp_path):
    _, changed, _ = _recreate_routes(tmp_path, "", "VPN_ON=sonarr")
    assert changed


@pytest.mark.parametrize(
    ("saved", "vpn_on", "refused"),
    [
        ("sonarr", "radarr", True),
        ("sonarr,radarr", "radarr,sonarr", False),
        (None, "radarr", False),
    ],
)
def test_recreate_refuses_a_command_line_vpn_on_that_changes_routes(
    tmp_path, saved, vpn_on, refused
):
    """In any order; with no state file the one given is all there is."""
    files, changed, drift = _recreate_routes(tmp_path, saved, f"VPN_ON={vpn_on}")
    assert bool(changed) is refused
    assert not drift
    if saved is None:
        assert files[1:] == ["docker-compose.routes/radarr-vpn.yml"]


RADARR_ROUTES = "docker-compose.routes/radarr-vpn.yml"


def test_recreate_keeps_a_dotenv_route_files_equal_to_the_default(tmp_path):
    """Equal to what VPN_ON in .env gives, it is still the routes `make
    start` used, whatever VPN_ON was saved."""
    files, _, _ = _recreate_routes(
        tmp_path, "sonarr", dotenv_vpn_on="radarr", dotenv_routes=RADARR_ROUTES
    )
    assert files == ["docker-compose.yml", RADARR_ROUTES]


def test_recreate_keeps_a_command_line_route_files(tmp_path):
    files, _, _ = _recreate_routes(tmp_path, "sonarr", f"ROUTE_FILES={RADARR_ROUTES}")
    assert files == ["docker-compose.yml", RADARR_ROUTES]
