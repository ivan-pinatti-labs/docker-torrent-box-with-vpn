import configparser
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path

import docker
import pytest
import yaml
from dotenv import dotenv_values

# A hook, registered by being a name in this module. It keeps the
# rotation_isolated cases for one app on one xdist worker; see its module.
# cspell:words itemcollected
from xdist_groups import pytest_itemcollected  # noqa: F401

# live_db() is shared with the scripts that read a database while its app
# runs; see scripts/live_db.py for why nothing opens the live file. Tests
# import it from here.
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from live_db import live_db  # noqa: E402, F401

REPO_ROOT = Path(__file__).parent.parent
# The image pins live in versions.env, and one .env sets wins, the way the
# Makefile reads them (see the header of versions.env).
ENV = {
    **dotenv_values(REPO_ROOT / "versions.env"),
    **dotenv_values(REPO_ROOT / ".env"),
}

# Which checkout's containers this suite is allowed to see, derived the way the
# Makefile derives it: COMPOSE_PROJECT_NAME when .env sets one, otherwise the
# directory name. Without this the suite reaches every container on the host,
# and two checkouts running at once means the tests silently operate on whichever
# one happens to own the name they looked up. Confirmed live: with a deployment
# up and this checkout's containers prefixed, `pytest -m containers` reported 57
# passed against the *deployment's* containers, and the rotation tier restarts
# what it finds.
COMPOSE_PROJECT = ENV.get("COMPOSE_PROJECT_NAME") or REPO_ROOT.name

# Prepended to every container_name in the compose files, empty for a normal
# deployment. Service names are unprefixed, so tests and the SERVICES registry
# keep naming services and this is the only place that knows the difference.
CONTAINER_PREFIX = ENV.get("CONTAINER_PREFIX") or ""


def container_name(service: str) -> str:
    """The real container name for a service in this checkout."""
    return f"{CONTAINER_PREFIX}{service}"


def read_secret(owner: str, name: str):
    """Read a value delivered to containers via compose `secrets:`.

    These files are written without a trailing newline, but strip anyway so a
    hand-edited file does not silently produce a credential with \\n appended.
    """
    path = REPO_ROOT / "configs" / owner / "secrets" / name
    return path.read_text().strip() if path.exists() else None


def calibre_content_url(path: str) -> str:
    """`path` on Calibre's content server, from inside its container: on
    CALIBRE_GUI_WEB_HTTP_PORT, under the url_prefix its live server-config.txt
    sets (/calibre_content since #621), read as scripts/rotate-passwords.sh
    reads it."""
    config = REPO_ROOT / "configs/calibre/config/.config/calibre/server-config.txt"
    prefix = ""
    if config.exists():
        for line in config.read_text().splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] == "url_prefix":
                prefix = fields[1].rstrip("/")
    if prefix and not prefix.startswith("/"):
        prefix = "/" + prefix
    port = int(ENV.get("CALIBRE_GUI_WEB_HTTP_PORT", "8081"))
    return f"http://127.0.0.1:{port}{prefix}{path}"


# Service registry: each entry drives parametrize across all test layers.
# api_key_source:
# ("xml", rel_path, tag) | ("yaml", rel_path, *keys) |
# ("ini", rel_path, section, key) | None
SERVICES = {
    "sonarr": {
        "profile_var": "SONARR_PROFILE",
        "http_port_var": "SONARR_HTTP_PORT",
        "https_port_var": "SONARR_HTTPS_PORT",
        "proxy_path": "/sonarr",
        "api_health_path": "/sonarr/api/v3/health",
        "api_key_source": ("xml", "configs/sonarr/config/config.xml", "ApiKey"),
        "password_var": "SONARR_PASSWORD",  # pragma: allowlist secret
    },
    "radarr": {
        "profile_var": "RADARR_PROFILE",
        "http_port_var": "RADARR_HTTP_PORT",
        "https_port_var": "RADARR_HTTPS_PORT",
        "proxy_path": "/radarr",
        "api_health_path": "/radarr/api/v3/health",
        "api_key_source": ("xml", "configs/radarr/config/config.xml", "ApiKey"),
        "password_var": "RADARR_PASSWORD",  # pragma: allowlist secret
    },
    "prowlarr": {
        "profile_var": "PROWLARR_PROFILE",
        "http_port_var": "PROWLARR_HTTP_PORT",
        "https_port_var": "PROWLARR_HTTPS_PORT",
        "proxy_path": "/prowlarr",
        "api_health_path": "/prowlarr/api/v1/health",
        "api_key_source": ("xml", "configs/prowlarr/config/config.xml", "ApiKey"),
        "password_var": "PROWLARR_PASSWORD",  # pragma: allowlist secret
    },
    "bazarr": {
        "profile_var": "BAZARR_PROFILE",
        "http_port_var": "BAZARR_HTTP_PORT",
        "proxy_path": "/bazarr",
        "api_health_path": "/bazarr/api/system/health",
        "api_key_source": (
            "yaml",
            "configs/bazarr/config/config/config.yaml",
            "auth",
            "apikey",
        ),
        "password_var": "BAZARR_PASSWORD",  # pragma: allowlist secret
    },
    "qbittorrent": {
        "profile_var": "QBITTORRENT_PROFILE",
        "http_port_var": "QBITTORRENT_HTTP_PORT",
        "https_port_var": "QBITTORRENT_HTTPS_PORT",
        "proxy_path": "/qbittorrent",
        "api_health_path": None,  # /api/v2/app/version requires authentication in qBittorrent v5+
        "api_key_source": None,
        "password_var": "QBITTORRENT_PASSWORD",  # pragma: allowlist secret
        "username": "qbittorrent",
    },
    "nzbget": {
        "profile_var": "NZBGET_PROFILE",
        "http_port_var": "NZBGET_HTTP_PORT",
        "https_port_var": "NZBGET_HTTPS_PORT",
        "proxy_path": "/nzbget",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": "NZBGET_PASSWORD",  # pragma: allowlist secret
        "username": "nzbget",
    },
    "sabnzbd": {
        "profile_var": "SABNZBD_PROFILE",
        "http_port_var": "SABNZBD_HTTP_PORT",
        "https_port_var": "SABNZBD_HTTPS_PORT",
        "proxy_path": "/sabnzbd",
        "api_health_path": "/sabnzbd/api",
        "api_key_source": (
            "ini",
            "configs/sabnzbd/config/sabnzbd.ini",
            "misc",
            "api_key",
        ),
        "password_var": "SABNZBD_PASSWORD",  # pragma: allowlist secret
        "username": "sabnzbd",
    },
    "jellyfin": {
        "profile_var": "JELLYFIN_PROFILE",
        "http_port_var": "JELLYFIN_HTTP_PORT",
        "https_port_var": "JELLYFIN_HTTPS_PORT",
        "proxy_path": "/jellyfin",
        "api_health_path": "/health",
        # Jellyfin is not proxied through nginx; use its direct port for API tests
        "api_base_url_override": "http://localhost:{JELLYFIN_HTTP_PORT}",
        "api_key_source": None,
        "password_var": None,
    },
    "flaresolverr": {
        "profile_var": "FLARESOLVERR_PROFILE",
        "http_port_var": "FLARESOLVERR_HTTP_PORT",
        "proxy_path": "/flaresolverr",
        # nginx strips /flaresolverr/ prefix (trailing slash on proxy_pass), so / reaches the root
        "api_health_path": "/flaresolverr/",
        "api_key_source": None,
        "password_var": None,
    },
    "lidarr": {
        "profile_var": "LIDARR_PROFILE",
        "http_port_var": "LIDARR_HTTP_PORT",
        "https_port_var": "LIDARR_HTTPS_PORT",
        "proxy_path": "/lidarr",
        "api_health_path": "/lidarr/api/v1/health",
        "api_key_source": ("xml", "configs/lidarr/config/config.xml", "ApiKey"),
        "password_var": "LIDARR_PASSWORD",  # pragma: allowlist secret
    },
    "whisparr": {
        "profile_var": "WHISPARR_PROFILE",
        "http_port_var": "WHISPARR_HTTP_PORT",
        "https_port_var": "WHISPARR_HTTPS_PORT",
        "proxy_path": "/whisparr",
        "api_health_path": "/whisparr/api/v3/health",
        "api_key_source": ("xml", "configs/whisparr/config/config.xml", "ApiKey"),
        "password_var": "WHISPARR_PASSWORD",  # pragma: allowlist secret
    },
    "recyclarr": {
        "profile_var": "RECYCLARR_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    # Its health endpoint is the one route it answers without a key, and it
    # moves under BASE_PATH with the rest.
    "cleanuparr": {
        "profile_var": "CLEANUPARR_PROFILE",
        "http_port_var": "CLEANUPARR_HTTP_PORT",
        "proxy_path": "/cleanuparr",
        "api_health_path": "/cleanuparr/health",
        "api_key_source": None,
        "password_var": None,
    },
    # From here to the observability stack, and the exporters and collectors
    # after it, entries carry only their profile: what they get is the
    # containers tier (running, healthy, no restart loop), which their compose
    # healthchecks give meaning to. Their own behaviour is tested elsewhere
    # (test_mylar.py, test_jdownloader2.py, test_homepage.py, the korsync cases
    # in test_connectivity.py) or not at all, but an image bump that leaves one
    # crash looping or unhealthy fails here (#122).
    "lazylibrarian": {
        "profile_var": "LAZYLIBRARIAN_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "mylar": {
        "profile_var": "MYLAR_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "nzbhydra2": {
        "profile_var": "NZBHYDRA2_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "jdownloader2": {
        "profile_var": "JDOWNLOADER2_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "audiobookshelf": {
        "profile_var": "AUDIOBOOKSHELF_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "calibre": {
        "profile_var": "CALIBRE_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "calibre-web": {
        "profile_var": "CALIBREWEB_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "korsync": {
        "profile_var": "KORSYNC_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    # tests/test_calibre_checker.py covers its check and metrics (#578).
    "cron_calibre_checker": {
        "profile_var": "CRON_CALIBRE_CHECKER_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "homepage": {
        "profile_var": "HOMEPAGE_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    # Observability stack
    "grafana": {
        "profile_var": "GRAFANA_PROFILE",
        "proxy_path": "/admin/grafana",
        "api_health_path": "/admin/grafana/api/health",
        "api_key_source": None,
        "password_var": None,
    },
    "prometheus": {
        "profile_var": "PROMETHEUS_PROFILE",
        "proxy_path": "/admin/prometheus",
        "api_health_path": "/admin/prometheus/api/v1/query?query=up",
        "api_key_source": None,
        "password_var": None,
    },
    "node_exporter": {
        "profile_var": "NODE_EXPORTER_PROFILE",
        "proxy_path": "/admin/node_exporter",
        "api_health_path": "/admin/node_exporter/metrics",
        "api_key_source": None,
        "password_var": None,
    },
    "podman_exporter": {
        "profile_var": "PODMAN_EXPORTER_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    # The image here is a bare interpreter and scripts/podman-limits-exporter.py
    # is the application, so this entry exists to give this repository's own code
    # container-level coverage: a Python bump changes the interpreter under it.
    # Deliberately absent from HARDENED_SERVICES in test_security.py, for the
    # same reason podman_exporter is: userns_mode plus label=disable, so it runs
    # as 0:0 with no dropped capabilities.
    "podman_limits_exporter": {
        "profile_var": "PODMAN_LIMITS_EXPORTER_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "qbittorrent_exporter": {
        "profile_var": "QBITTORRENT_EXPORTER_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "sabnzbd_exporter": {
        "profile_var": "SABNZBD_EXPORTER_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "nginx_exporter": {
        "profile_var": "NGINX_EXPORTER_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "cadvisor": {
        "profile_var": "CADVISOR_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "alloy": {
        "profile_var": "ALLOY_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    "loki": {
        "profile_var": "LOKI_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
    # The one service with no compose healthcheck, so it gets the running and
    # restart loop checks only.
    "cron_log_rotator": {
        "profile_var": "CRON_LOG_ROTATOR_PROFILE",
        "api_health_path": None,
        "api_key_source": None,
        "password_var": None,
    },
}

# Compose services deliberately left out of SERVICES, each covered another
# way, so an entry would duplicate rather than close a gap (#122).
# test_compose_config.py fails for a compose service in neither.
NOT_IN_SERVICES = {
    "gluetun": "the vpn and killswitch tiers, and test_vpn_container_running",
    "vpn_mock": "the killswitch tier, whose tunnel ends at it in CI",
    "nginx": "every proxy_path case, which reaches its service through it",
}

# Services that run in the Gluetun network namespace by default.
VPN_NETWORKED = {
    "qbittorrent",
    "nzbget",
    "sabnzbd",
}


# Health messages that mean a download client is unreachable, which is a core
# function of this stack, as opposed to everything else these endpoints report,
# which is largely environmental (no indexers, no usenet provider, no real
# trackers configured) and stays a warning instead. Keep this list short:
# turning every health message into a failure would make the health tier
# useless in a test environment shaped like that.
DOWNLOAD_CLIENT_UNREACHABLE_SUBSTRINGS = (
    # The exact failure #124 was filed over: a stale GLUETUN_SERVICES_IP left
    # every arr unable to reach qBittorrent, and the test only warned about it.
    "unable to communicate with qbittorrent",
    # SABnzbd has the identical failure shape as qBittorrent, see #112.
    "unable to communicate with sabnzbd",
)


def is_download_client_unreachable(message) -> bool:
    """True when a servarr health message means a download client cannot be reached.

    Everything else these endpoints report keeps warning rather than failing,
    see test_arr_health_response_empty in test_services.py. A message that is
    not a string, or missing entirely, is not a match rather than an error:
    a malformed health payload should warn like any other unrecognized shape,
    not blow up the whole tier.
    """
    if not isinstance(message, str):
        return False
    lowered = message.lower()
    return any(
        substring in lowered for substring in DOWNLOAD_CLIENT_UNREACHABLE_SUBSTRINGS
    )


def classify_arr_health_response(data: list) -> tuple[list, list]:
    """Split a servarr health endpoint's response into (failures, warn_only).

    `data` is the JSON list a health endpoint returns, each item normally a
    dict with at least a `message` key. This is the actual classification
    behind test_arr_health_response_empty, pulled out so it can be exercised
    directly against a fabricated response instead of only through
    is_download_client_unreachable. An item that is not a dict, or a dict with
    no `message`, is malformed rather than a failure signal, so it goes to
    warn_only unclassified instead of being stringified and matched against
    the fail list, which could false positive on an unrelated message.
    """
    failures = []
    warn_only = []
    for item in data:
        if not isinstance(item, dict) or "message" not in item:
            warn_only.append(str(item))
            continue
        message = item["message"]
        if is_download_client_unreachable(message):
            failures.append(message)
        else:
            warn_only.append(message)
    return failures, warn_only


def env(key: str, default: str = "") -> str:
    return ENV.get(key, default) or default


def is_enabled(service_name: str) -> bool:
    cfg = SERVICES.get(service_name, {})
    pvar = cfg.get("profile_var")
    return env(pvar, "disabled").lower() == "enabled"


def switched_off(service_name: str) -> bool:
    """Whether scripts/wire-connections.sh treats a download client's service
    as off: only an explicit `disabled` in .env, a missing profile being the
    enabled default of .env.example (#656)."""
    pvar = SERVICES[service_name]["profile_var"]
    return ENV.get(pvar) == "disabled"


def enabled_services():
    return [name for name in SERVICES if is_enabled(name)]


def port(service_name: str, kind: str = "http") -> int:
    key = "http_port_var" if kind == "http" else "https_port_var"
    var = SERVICES[service_name].get(key)
    return int(env(var, "0")) if var else 0


def base_url(https: bool = True) -> str:
    domain = env("DOMAIN", "localhost")
    scheme = "https" if https else "http"
    # `make bootstrap`'s port prompt (see the Makefile) offers standard
    # 80/443 or alternates when those are already taken; a non-interactive
    # bootstrap (no TTY for the prompt) picks the alternates. Omitting the
    # port here always assumed 443/80, so every test built on this silently
    # broke with "Connection refused" against any bootstrap that didn't end
    # up on the standard ports, confirmed live: NGINX_HTTPS_PORT=8443 here,
    # not 443, and every base_url()-based test failed the same way.
    nginx_port = int(env("NGINX_HTTPS_PORT" if https else "NGINX_HTTP_PORT", "0"))
    default_port = 443 if https else 80
    if nginx_port and nginx_port != default_port:
        return f"{scheme}://{domain}:{nginx_port}"
    return f"{scheme}://{domain}"


def service_base_url(service_name: str) -> str:
    """Return the base URL for a service's API calls.

    Services that are not proxied through nginx (e.g. jellyfin) specify an
    api_base_url_override that uses their direct port. Port variable names in
    the override are resolved from ENV.
    """
    override = SERVICES[service_name].get("api_base_url_override")
    if override:
        # Resolve {VAR_NAME} placeholders from ENV
        import re

        def _resolve(m):
            return env(m.group(1), m.group(1))

        return re.sub(r"\{([A-Z0-9_]+)\}", _resolve, override)
    return base_url(https=True)


GRAFANA_INI = "configs/grafana/config/grafana.ini"


def grafana_admin_credentials():
    """Return Grafana's admin (user, password) as Grafana itself reads them.

    Not `ADMIN_USER`/`ADMIN_PASSWORD`: those name no Grafana setting and are
    not defined in `.env.example` at all, so a caller reading them with an
    "admin"/"admin" fallback is really sending the upstream default password
    to a Grafana that does not use it. `docker-compose-observability.yml`
    leaves `GF_SECURITY_ADMIN_USER` and `GF_SECURITY_ADMIN_PASSWORD`
    commented out, and Grafana's `env_file` entries hold only SMTP settings,
    so `grafana.ini` is the one place the admin credentials come from.

    Read from the live file rather than hardcoded because
    `rotate-passwords.sh` rotates `admin_password` there; the committed
    `.example` is the fallback for a checkout that has not been seeded yet,
    which is what `scripts/seed-configs.sh` produces the live file from.

    Getting this wrong fails silently rather than loudly, which is why it is
    read in one place here. The seed keeps `[auth.anonymous]` off (#653), so
    wrong Basic Auth credentials get a 401; an install that turned anonymous
    access back on answers them with HTTP 200 and an anonymous body instead,
    which is why callers check `buildInfo.hideVersion` rather than the status.
    """
    for rel in (GRAFANA_INI, GRAFANA_INI + ".example"):
        path = REPO_ROOT / rel
        if not path.exists():
            continue
        # interpolation=None because a password is an opaque string, not a
        # template. ConfigParser's default BasicInterpolation treats `%` as
        # a reference and raises InterpolationSyntaxError on a lone one, so a
        # password containing `%` would crash every Grafana test with an
        # error naming configparser rather than the password. rotate-passwords.sh
        # cannot currently emit one (its charset is A-Za-z0-9!@^*()_~-) but
        # grafana.ini is hand-editable and `%` is an unremarkable thing to put
        # in a password.
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(path)
        user = parser.get("security", "admin_user", fallback="")
        password = parser.get("security", "admin_password", fallback="")
        if user and password:
            return user, password
    return "", ""


def read_api_key(service_name: str):
    src = SERVICES[service_name].get("api_key_source")
    if src is None:
        return None
    kind = src[0]
    if kind == "xml":
        _, rel_path, tag = src
        path = REPO_ROOT / rel_path
        if not path.exists():
            return None
        tree = ET.parse(path)
        elem = tree.find(tag)
        return elem.text if elem is not None else None
    if kind == "yaml":
        rel_path = src[1]
        keys = src[2:]
        path = REPO_ROOT / rel_path
        if not path.exists():
            return None
        with open(path) as f:
            data = yaml.safe_load(f)
        for k in keys:
            if not isinstance(data, dict):
                return None
            data = data.get(k)
        return data if isinstance(data, str) else None
    if kind == "ini":
        _, rel_path, section, key = src
        path = REPO_ROOT / rel_path
        if not path.exists():
            return None
        if rel_path.endswith("sabnzbd.ini"):
            for line in path.read_text().splitlines():
                if line.strip().startswith(f"{key} ="):
                    return line.split("=", 1)[1].strip()
        parser = configparser.ConfigParser()
        parser.read(path)
        return parser.get(section, key, fallback=None)
    return None


@pytest.fixture(scope="session")
def docker_client():
    uid = os.getuid()
    if shutil.which("podman"):
        sock = f"unix:///run/user/{uid}/podman/podman.sock"
        return docker.DockerClient(base_url=sock)
    return docker.from_env()


@pytest.fixture(scope="session")
def running_containers(docker_client):
    """This checkout's running containers, keyed by service name.

    Filtered by the compose project label rather than listing everything on the
    host, so a second checkout's containers are invisible here even when they are
    running. Keyed by the `com.docker.compose.service` label rather than the
    container name, so a CONTAINER_PREFIX never reaches the callers or the
    SERVICES registry; the objects still carry their real prefixed names, which is
    what exec and restart need.
    """
    # Deliberately not wrapped in a try/except that returns {}. An empty list is
    # a legitimate answer, meaning nothing from this project is running, and
    # every test then skips itself for a stated reason. A raised exception is a
    # different thing: the podman socket is gone, or the filter is malformed, and
    # swallowing it produces exactly the same empty inventory as a stopped stack.
    # The whole suite would then skip and report green while having tested
    # nothing, which is the failure mode this file has already been bitten by
    # twice. Let it raise: a collection error is loud and an all-skipped pass is
    # not.
    found = docker_client.containers.list(
        filters={"label": f"com.docker.compose.project={COMPOSE_PROJECT}"}
    )
    keyed = {}
    for c in found:
        service = (c.labels or {}).get("com.docker.compose.service")
        keyed[service or c.name] = c
    return keyed


def container_running(name: str, running_containers: dict) -> bool:
    return name in running_containers


def skip_if_not_running(name: str, running_containers: dict):
    if not container_running(name, running_containers):
        pytest.skip(f"container '{name}' is not running")


def fresh_container(docker_client, name: str):
    """Re-fetch a container by name instead of reusing a cached object.

    The session-scoped `running_containers` fixture snapshots container
    objects once. If an earlier test in the same run stops/recreates a
    container (rotation, rinse-and-repeat), that container gets a new ID and
    the cached object's exec_run() calls 404 against the old one.
    """
    return docker_client.containers.get(container_name(name))


def skip_if_not_running_fresh(docker_client, name: str, timeout: int = 60):
    """Like skip_if_not_running, but polls live instead of trusting the
    session-scoped snapshot.

    `running_containers` is captured once per pytest invocation (one of the
    several separate processes `make test` runs), at whichever moment the
    first test that needs it runs. A container with unusually slow or
    variable startup can still be short of "running" at that instant and
    fully up moments later, silently skipping every test gated on it for
    the rest of that invocation. Confirmed live: Calibre (README's Known
    Issues #6 documents 90s-300s+ starts, sometimes cycling through several
    s6-triggered relaunches) skipped its own password rotation test in
    every run this session even though the rotation itself, once it
    actually gets to run, already tolerates exactly this slowness with its
    own 600s login retry.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if docker_client.containers.get(container_name(name)).status == "running":
                return
        except docker.errors.NotFound:
            pass
        time.sleep(5)
    pytest.skip(f"container '{name}' is not running")


def skip_if_disabled(name: str):
    if not is_enabled(name):
        pytest.skip(f"service '{name}' profile is disabled")


# ---------------------------------------------------------------------------
# In-container HTTP helpers
#
# App ports are not published to the host (access goes through nginx only), so
# API calls in tests run curl inside the target container against its own
# loopback address, exactly like the rotation scripts do.
# ---------------------------------------------------------------------------


def container_http(
    container: str,
    url: str,
    *,
    headers: dict | None = None,
    method: str | None = None,
    data: str | None = None,
    extra_args: list | None = None,
    timeout: int = 30,
) -> tuple[int, str]:
    """Run curl inside a container; return (status_code, body)."""
    cmd = [
        "podman",
        "exec",
        "-i",
        container,
        "curl",
        "-sk",
        "--max-time",
        str(timeout),
        "-w",
        "\n%{http_code}",
    ]
    if method:
        cmd += ["-X", method]
    for key, value in (headers or {}).items():
        cmd += ["-H", f"{key}: {value}"]
    if data is not None:
        cmd += ["-d", "@-"]
    cmd += extra_args or []
    cmd.append(url)
    result = subprocess.run(
        cmd, input=data, capture_output=True, text=True, timeout=timeout + 30
    )
    if result.returncode != 0:
        return 0, result.stderr
    body, _, status = result.stdout.rpartition("\n")
    return int(status or 0), body


# qBittorrent's torrent queue, as qBittorrent.conf.example seeds it: each
# setting's [BitTorrent] key in qBittorrent.conf, its name in the WebUI API's
# app/preferences, and the value both should hold. Slow torrents do not count
# toward the download and upload limits, so a stalled torrent does not hold a
# download or upload slot that a live one could use, and that only applies
# with the queue itself on. They still count toward the total (below).
#
# The three thresholds that decide what counts as slow are pinned rather than
# left to qBittorrent's defaults (#126), so a release that changes a default
# does not change them here unannounced. The upload rate and the timer sit at
# those defaults (2 KiB/s, 60 seconds, unchanged through 5.3.0). The download
# rate is 200 KiB/s, not the default 2 (#643): at 2, torrents trickling at 30
# to 110 KiB/s counted as active and held all five download slots, so healthy
# ones stayed queued. At 200 they keep downloading, but stop counting once the
# timer runs out.
#
# The slow torrent exemption covers the download and upload caps only. The
# total cap is libtorrent's active_limit, which counts slow torrents too, so
# with it no higher than the other two together (10 against 5 and 5) a few
# dead downloads (no seeders, or stuck fetching metadata) and the seeds held
# every slot: healthy downloads stayed queued and nothing seeded (#516).
QBITTORRENT_QUEUEING = [
    ("Session\\QueueingSystemEnabled", "queueing_enabled", True),
    ("Session\\IgnoreSlowTorrentsForQueueing", "dont_count_slow_torrents", True),
    ("Session\\SlowTorrentsDownloadRate", "slow_torrent_dl_rate_threshold", 200),
    ("Session\\SlowTorrentsUploadRate", "slow_torrent_ul_rate_threshold", 2),
    ("Session\\SlowTorrentsInactivityTimer", "slow_torrent_inactive_timer", 60),
]

# How libtorrent writes to disk (#643), as (seed key, seed value, WebUI
# preference, its value there): the seed names the mode, app/preferences gives
# its number. qBittorrent's default lets libtorrent pick, which on Linux with
# libtorrent 2.1 is pread/pwrite already; the pin keeps it there, since an
# install found in the POSIX compliant mode, which wrote block by block, hung
# for seconds at a time over a network share. The live test reads the pin, so
# it fails on an install seeded before it until the mode is set in the WebUI.
QBITTORRENT_DISK_IO = ("Session\\DiskIOType", "PreadPwrite", "disk_io_type", 4)

# The caps, same shape. The seed holds these values exactly; a running
# qBittorrent only has to keep the total above the other two together, since
# the README tells an install to tune them in the WebUI.
QBITTORRENT_QUEUE_CAPS = [
    ("Session\\MaxActiveDownloads", "max_active_downloads", 5),
    ("Session\\MaxActiveUploads", "max_active_uploads", 10),
    ("Session\\MaxActiveTorrents", "max_active_torrents", 25),
]


def queue_caps_leave_room(downloads: int, uploads: int, total: int) -> bool:
    """Whether the total cap leaves room above the download and upload caps.

    qBittorrent takes -1 (any negative) for no limit. An unlimited total
    always leaves room; a finite total cannot sit above an unlimited download
    or upload cap.
    """
    if total < 0:
        return True
    if downloads < 0 or uploads < 0:
        return False
    return total > downloads + uploads


# TrackersList's qBittorrent feed, which qBittorrent.conf.example turns on
# (#515): qBittorrent fetches the list and appends its trackers to torrents
# added afterwards, except those it already knows are private (a private
# .torrent file; a magnet link carries no such flag). Same shape as
# QBITTORRENT_QUEUEING, with the keys as qBittorrent 5.1 and later spell them.
# The URL alone does nothing with the switch off, which still looks
# configured in the WebUI.
QBITTORRENT_TRACKER_LIST = [
    ("Session\\AddTrackersFromURLEnabled", "add_trackers_from_url_enabled", True),
    (
        "Session\\AdditionalTrackersURL",
        "add_trackers_url",
        "https://cf.trackerslist.com/best.txt",
    ),
]

# The feed adds a WebTorrent tracker, and since qBittorrent 5.3 each
# WebTorrent connection looks its STUN server up again, with no cache, so DNS
# queries through gluetun grow with the torrents (#606). The seed sets no STUN
# server: the offers still go out, without the lookups. As (seed key, WebUI
# preference, value).
QBITTORRENT_WEBTORRENT_STUN = (
    "Session\\WebTorrentSTUNServer",
    "webtorrent_stun_server",
    "",
)


# The file names qBittorrent.conf.example tells qBittorrent never to write
# (#125): Windows executables, installers, shortcuts and script types. The
# seed holds them as `Session\ExcludedFileNames`, comma separated, and the
# WebUI API as `excluded_file_names`, one per line.
QBITTORRENT_EXCLUDED_FILE_NAMES = [
    "*.exe",
    "*.scr",
    "*.bat",
    "*.cmd",
    "*.com",
    "*.pif",
    "*.msi",
    "*.lnk",
    "*.vbs",
    "*.js",
    "*.ps1",
]


def cleanuparr_failed_import_patterns() -> list[str]:
    """CLEANUPARR_FAILED_IMPORT_PATTERNS, as scripts/wire-connections.sh sets it."""
    text = (REPO_ROOT / "scripts" / "wire-connections.sh").read_text()
    match = re.search(
        r"^readonly CLEANUPARR_FAILED_IMPORT_PATTERNS='(.*)'$", text, re.MULTILINE
    )
    assert match, "CLEANUPARR_FAILED_IMPORT_PATTERNS is not in wire-connections.sh"
    return json.loads(match.group(1))


NGINX_TEMPLATE = REPO_ROOT / "configs/nginx/templates/default.conf.template"


def nginx_map(name: str) -> dict[str, str]:
    """A `map <source> $<name>` of the nginx template, key to value, quotes dropped."""
    block = re.search(
        rf"^map \S+ \${name} \{{\n(.*?)^\}}",
        NGINX_TEMPLATE.read_text(),
        re.M | re.S,
    )
    assert block, f"no ${name} map in {NGINX_TEMPLATE.name}"
    entries = {}
    for line in block.group(1).splitlines():
        key, value = line.split(None, 1)
        entries[key.strip('"')] = value.rstrip(";").strip('"')
    return entries


# What Cleanuparr calls each arr app it holds an instance of, which is also
# the instance's name, and what its API answers in place of a stored password
# or key. Sent back in a connection test, the placeholder tests the stored one.
CLEANUPARR_ARR_NAMES = {
    "lidarr": "Lidarr",
    "radarr": "Radarr",
    "sonarr": "Sonarr",
    "whisparr": "Whisparr",
}
CLEANUPARR_PLACEHOLDER = "••••••••"


def cleanuparr_api(
    path: str, *, method: str | None = None, body=None, key: str | None = None
) -> tuple[int, str]:
    """One request to Cleanuparr's API, from inside its container.

    As the key wire-connections.sh saved, unless another is given.
    """
    port = ENV.get("CLEANUPARR_HTTP_PORT") or dotenv_values(
        REPO_ROOT / ".env.example"
    ).get("CLEANUPARR_HTTP_PORT")
    if key is None:
        key = read_secret("cleanuparr", "api_key.txt") or ""
    return container_http(
        container_name("cleanuparr"),
        f"http://127.0.0.1:{port}/cleanuparr/api/{path}",
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
        method=method,
        data=None if body is None else json.dumps(body),
        timeout=60,
    )


def cleanuparr_connection(list_path: str, list_key: str, name: str) -> dict | None:
    """The download client or arr instance Cleanuparr holds by that name."""
    status, body = cleanuparr_api(list_path)
    assert status == 200, f"GET {list_path} failed: {status} {body[:200]}"
    matches = [entry for entry in json.loads(body)[list_key] if entry["name"] == name]
    assert len(matches) <= 1, f"Cleanuparr holds {len(matches)} entries named {name}"
    return matches[0] if matches else None


def cleanuparr_qbittorrent_test(client: dict) -> tuple[int, str]:
    """Cleanuparr's own connection test of its qBittorrent client, as stored."""
    return cleanuparr_api(
        "configuration/download_client/test",
        method="POST",
        body={**client, "password": CLEANUPARR_PLACEHOLDER, "clientId": client["id"]},
    )


def cleanuparr_instance_test(app: str, instance: dict) -> tuple[int, str]:
    """Cleanuparr's own connection test of an arr instance, as stored."""
    return cleanuparr_api(
        f"configuration/{app}/instances/test",
        method="POST",
        body={
            **instance,
            "apiKey": CLEANUPARR_PLACEHOLDER,
            "instanceId": instance["id"],
        },
    )


def qbittorrent_preferences(timeout: int = 30) -> dict:
    """qBittorrent's live preferences, read over its own API.

    The live values, not qBittorrent.conf: qBittorrent writes its in memory
    state over that file on shutdown, so the API is what it is actually
    running with. The cookie jar gets a path of its own per call, since the
    callers run in parallel under pytest-xdist and a shared path inside the
    container would let one call read another's session.
    """
    container = container_name("qbittorrent")
    services_ip = ENV.get("GLUETUN_SERVICES_IP")
    https_port = ENV.get("QBITTORRENT_HTTPS_PORT")
    assert services_ip, "GLUETUN_SERVICES_IP not set in .env"
    assert https_port, "QBITTORRENT_HTTPS_PORT not set in .env"
    base = f"https://{services_ip}:{https_port}/api/v2"
    jar = f"/tmp/qbt_test_cookies_{uuid.uuid4().hex}.txt"  # nosec B108 - a path inside the container
    try:
        status, _ = container_http(
            container,
            f"{base}/auth/login",
            extra_args=[
                "-c",
                jar,
                "--data-urlencode",
                f"username={read_secret('qbittorrent', 'username.txt')}",
                "--data-urlencode",
                f"password={read_secret('qbittorrent', 'password.txt')}",
            ],
            timeout=timeout,
        )
        assert 200 <= status < 300, f"qBittorrent login failed: {status}"
        status, body = container_http(
            container,
            f"{base}/app/preferences",
            extra_args=["-b", jar],
            timeout=timeout,
        )
        assert status == 200, f"GET app/preferences failed: {status} {body[:200]}"
    finally:
        subprocess.run(  # nosec B603 B607 - fixed arguments, no user input
            ["podman", "exec", container, "rm", "-f", jar], check=False
        )
    return json.loads(body)


# ---------------------------------------------------------------------------
# Homepage widget integration checks
#
# Homepage resolves HOMEPAGE_VAR_* credentials only at container creation and
# proxies every widget through /api/services/proxy. Probing that proxy
# exercises the full chain: env loaded, credential valid, upstream reachable.
# One probe per widget type, using an endpoint from the widget's allowlist,
# and one per endpoint for a widget whose dashboard tile needs two (Jellyfin).
# ---------------------------------------------------------------------------

HOMEPAGE_WIDGET_PROBES = [
    # (service key for profile check, homepage group, service name, endpoint)
    ("sonarr", "Servarr", "Sonarr", "queue"),
    ("radarr", "Servarr", "Radarr", "queue/status"),
    ("lidarr", "Servarr", "Lidarr", "queue/status"),
    ("whisparr", "Servarr", "Whisparr", "queue/status"),
    ("mylar", "Servarr", "Mylar", "series"),
    ("bazarr", "Servarr", "Bazarr", "episodes"),
    ("prowlarr", "Indexers & Downloaders", "Prowlarr", "indexerstats"),
    ("sabnzbd", "Indexers & Downloaders", "SABnzbd", "queue"),
    ("qbittorrent", "Indexers & Downloaders", "qBittorrent", "torrents"),
    # The widget's version 2 endpoints (Jellyfin 12), as the dashboard calls
    # them: the sessions, and the counts its blocks show.
    ("jellyfin", "Media & Library", "Jellyfin", "SessionsV2"),
    ("jellyfin", "Media & Library", "Jellyfin", "CountV2"),
    ("audiobookshelf", "Media & Library", "Audiobookshelf", "libraries"),
    ("calibreweb", "Media & Library", "Calibre Web", "stats"),
    ("grafana", "Observability", "Grafana", "stats"),
    ("prometheus", "Observability", "Prometheus", "targets"),
]


def homepage_http(url: str, timeout: int = 30) -> tuple[int, str]:
    """Fetch a URL from inside the homepage container (it only ships wget).

    Writes to a freshly-`mktemp`'d path, not a fixed one: pytest-xdist runs
    multiple test workers concurrently, and a fixed path let two overlapping
    calls race on the same file inside the container, one worker's `cat`
    reading a response body that belonged to a different worker's request
    entirely. Confirmed live: Sonarr's own widget probe returned an error
    body whose URL pointed at Calibre Web's endpoint.
    """
    script = (
        "tmp=$(mktemp); "
        f'code=$(wget -q -O "$tmp" -S "{url}" 2>&1 '
        "| grep -m1 \"HTTP/\" | awk '{print $2}'); "
        'echo "$code"; cat "$tmp" 2>/dev/null; rm -f "$tmp"'
    )
    result = subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
        ["podman", "exec", "homepage", "sh", "-c", script],
        capture_output=True,
        text=True,
        timeout=timeout + 30,
    )
    first, _, rest = result.stdout.partition("\n")
    try:
        return int(first.strip()), rest
    except ValueError:
        return 0, result.stdout


def homepage_widget_failures(only_services: set | None = None) -> list[str]:
    """Probe homepage widget proxies; return a list of failure descriptions."""
    from urllib.parse import quote

    failures = []
    for svc, group, service, endpoint in HOMEPAGE_WIDGET_PROBES:
        if only_services is not None and svc not in only_services:
            continue
        if svc in SERVICES and not is_enabled(svc):
            continue
        url = (
            "http://127.0.0.1:3000/api/services/proxy"
            f"?group={quote(group)}&service={quote(service)}"
            f"&endpoint={quote(endpoint, safe='')}"
        )
        status, body = homepage_http(url)
        if status != 200:
            failures.append(f"{service} ({endpoint}): HTTP {status} {body[:100]}")
        elif body.lstrip().startswith('{"error"'):
            # Homepage wraps upstream failures (bad credentials, unparsable
            # responses) in a 200 with an error envelope.
            failures.append(f"{service} ({endpoint}): widget error {body[:100]}")
    return failures


def recreate_container(name: str, timeout: int = 180):
    """Force-recreate a compose service container so it reloads env files."""
    subprocess.run(  # nosec B607 - podman-compose is a trusted, fixed CLI in this stack
        [
            "podman-compose",
            "--file",
            "docker-compose.yml",
            "--profile",
            "enabled",
            "up",
            "-d",
            "--force-recreate",
            name,
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        timeout=timeout,
    )
    # The recreated container lost podman's restart on health failure, which
    # every scripted recreate sets again (#608), as this does. The script
    # waits for the container to turn healthy first; one that does not stays
    # without it, which test_unhealthy_container_gets_restarted then reports,
    # so a caller here is not failed for it, nor for a wait that outlasts this
    # one (an ARM_HEALTH_TIMEOUT above 360s in the environment).
    try:
        subprocess.run(  # nosec B603 - the repository's own script, fixed arguments
            [str(REPO_ROOT / "scripts" / "arm-health-restart.sh"), name],
            cwd=REPO_ROOT,
            env={**os.environ, "RUNTIME": "podman"},
            check=False,
            capture_output=True,
            timeout=360,
        )
    except subprocess.TimeoutExpired:
        warnings.warn(
            f"restart on health failure not set on {name} within 360s",
            stacklevel=2,
        )


def wait_for_homepage_ready(timeout: int = 90) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, _ = homepage_http("http://127.0.0.1:3000/api/healthcheck")
        if status == 200:
            return True
        time.sleep(3)
    return False


def restart_container(name: str, retries: int = 6, delay: int = 5):
    """Restart a container, retrying on podman's transient state race.

    Parallel test workers can each restart a shared container (e.g. homepage)
    around the same time; podman refuses a restart while another one is still
    mid-transition ("container state improper") instead of queuing it, so a
    single attempt is not reliable under xdist.
    """
    last_error = None
    for _ in range(retries):
        try:
            subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
                ["podman", "restart", container_name(name)],
                check=True,
                capture_output=True,
            )
            return
        except subprocess.CalledProcessError as exc:
            last_error = exc
            time.sleep(delay)
    raise last_error


def wait_for_healthy(service: str, timeout: int = 120) -> bool:
    """Poll podman health status until healthy or timeout.

    Takes the service's name and inspects its container by its own name,
    CONTAINER_PREFIX included, which a bare name is not under a prefix.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
            [
                "podman",
                "inspect",
                container_name(service),
                "--format",
                "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
            ],
            capture_output=True,
            text=True,
        )
        status = result.stdout.strip()
        if status in ("healthy", "running"):
            return True
        time.sleep(3)
    return False
