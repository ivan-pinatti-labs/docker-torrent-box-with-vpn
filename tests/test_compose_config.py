import configparser
import http.server
import ipaddress
import os
import re
import shlex
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest
import yaml
from dotenv import dotenv_values

from conftest import (
    NGINX_TEMPLATE,
    NOT_IN_SERVICES,
    QBITTORRENT_DISK_IO,
    QBITTORRENT_EXCLUDED_FILE_NAMES,
    QBITTORRENT_QUEUE_CAPS,
    QBITTORRENT_QUEUEING,
    QBITTORRENT_TRACKER_LIST,
    QBITTORRENT_WEBTORRENT_STUN,
    SERVICES,
    cleanuparr_failed_import_patterns,
    nginx_map,
    queue_caps_leave_room,
)

REPO_ROOT = Path(__file__).parent.parent


def test_calibre_memory_default_leaves_headroom_for_large_exports():
    """CALIBRE_MEMORY defaults to 2gb, and a revert to 1gb must fail a test.

    The export in #621 was killed at the old 1gb default and peaked near
    1.33 GB before finishing cleanly under 2gb, so the seeded default is
    what gives a default install the headroom the issue asked for.
    """
    assert _env_example("CALIBRE_MEMORY") == "2gb"
    compose = yaml.safe_load(
        (REPO_ROOT / "docker-compose-media-library.yml").read_text()
    )
    assert (
        compose["services"]["calibre"]["deploy"]["resources"]["limits"]["memory"]
        == "${CALIBRE_MEMORY}"
    )


def test_audiobookshelf_mounts_full_metadata_tree():
    compose = yaml.safe_load(
        (REPO_ROOT / "docker-compose-media-library.yml").read_text()
    )
    volumes = compose["services"]["audiobookshelf"]["volumes"]

    assert "${CONFIG_FOLDER}/audiobookshelf/metadata:/metadata:z" in volumes


@pytest.mark.parametrize("service", ["calibre", "calibre-web"])
def test_calibre_database_is_kept_off_data(service):
    """Both apps open metadata.db from local storage, never from /data.

    /data can be a CIFS share, and SMB refuses the lock upgrade every SQLite
    commit needs, so a database there could be read but never written (#402).
    """
    compose = yaml.safe_load(
        (REPO_ROOT / "docker-compose-media-library.yml").read_text()
    )
    definition = compose["services"][service]

    assert (
        definition["environment"]["CALIBRE_OVERRIDE_DATABASE_PATH"]
        == "/calibre-db/metadata.db"
    )
    assert "${CONFIG_FOLDER}/calibre/library-db:/calibre-db:z" in definition["volumes"]


def test_calibre_healthcheck_probes_the_content_server():
    """The desktop page outlives the calibre program, the content server does not.

    nginx and Selkies serve the desktop page from processes of their own, so a container
    whose calibre program was killed still reported healthy while the content
    server was gone and every /calibre_content/ request behind it answered 502
    (#621). The second probe is gated on gui.py.json starting the server with
    the GUI (autolaunch_server true): server-config.txt is seeded on every
    install, so it says nothing about whether the server runs, and an install
    with the server off is judged on the desktop page alone.
    """
    compose = yaml.safe_load(
        (REPO_ROOT / "docker-compose-media-library.yml").read_text()
    )
    test = compose["services"]["calibre"]["healthcheck"]["test"]

    assert "${CALIBRE_DESKTOP_HTTP_PORT}" in test
    assert "${CALIBRE_GUI_WEB_HTTP_PORT}" in test
    assert (
        "! grep -Eq '\"autolaunch_server\"[[:space:]]*:[[:space:]]*true' "
        "/config/.config/calibre/gui.py.json" in test
    )


DESKTOP_URL = "http://127.0.0.1:8080/"
CONTENT_SERVER_URL = "http://127.0.0.1:8081/"
AUTOLAUNCH_TRUE = '{\n  "autolaunch_server": true\n}\n'
AUTOLAUNCH_TRUE_COMPACT = '{"autolaunch_server":true}'
AUTOLAUNCH_FALSE = '{\n  "autolaunch_server": false\n}\n'


def _render_calibre_healthcheck(
    tmp_path, gui_py_json, desktop_port=8080, content_port=8081
):
    """Return the health check ready to run, its config path inside `tmp_path`.

    The ports take the values from `.env.example` (or the ports the caller
    serves), and `gui.py.json` is placed where the check reads it, so the
    command can run as the container runs it.
    """
    compose = yaml.safe_load(
        (REPO_ROOT / "docker-compose-media-library.yml").read_text()
    )
    test = compose["services"]["calibre"]["healthcheck"]["test"]
    test = test.replace("${CALIBRE_DESKTOP_HTTP_PORT}", str(desktop_port))
    test = test.replace("${CALIBRE_GUI_WEB_HTTP_PORT}", str(content_port))
    gui_path = tmp_path / "gui.py.json"
    # Quoted, so a temporary folder with a space in its path stays one word.
    test = test.replace(
        "/config/.config/calibre/gui.py.json", shlex.quote(str(gui_path))
    )
    if gui_py_json is not None:
        gui_path.write_text(gui_py_json)
    return test


def _run_calibre_healthcheck(tmp_path, test, answering=None, extra_env=None):
    """Run the health check with real `curl`, or a stub answering given URLs.

    With `answering=None` the command runs with the real curl, so its HTTP
    semantics are exercised: any answer, a 401 included, exits 0 (the check
    deliberately carries no `--fail`, see the comment above the compose
    test), a failed connection exits non-zero. With a set, every URL in it
    makes the stub exit 0, and any other URL (or a dead port) exits 1, which
    pins the conditional execution without needing a server.
    """
    env = dict(os.environ)
    env.update(extra_env or {})
    if answering is not None:
        stub_dir = tmp_path / "bin"
        stub_dir.mkdir(exist_ok=True)
        cases = "".join(f"{url}) exit 0;; " for url in answering)
        (stub_dir / "curl").write_text(
            '#!/bin/sh\nurl=\nfor arg in "$@"; do\n'
            '  case "$arg" in http*) url="$arg";; esac\ndone\n'
            f'case "$url" in {cases}*) exit 1;; esac\n'
        )
        (stub_dir / "curl").chmod(0o755)
        env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
    return subprocess.run(["bash", "-c", test], env=env, capture_output=True).returncode


def _http_server(status):
    """Serve `status` for every GET on an ephemeral loopback port."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _dead_socket():
    """A loopback socket bound but not listening.

    A connection to its port is refused, and while the caller keeps it open
    no other process (a parallel test worker) can bind that port and answer.
    """
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


def _curl_status(port):
    """The HTTP status a real curl gets from a loopback port, 000 if none."""
    result = subprocess.run(
        [
            "curl",
            "--noproxy",
            "*",
            "--silent",
            "--output",
            os.devnull,
            "--write-out",
            "%{http_code}",
            f"http://127.0.0.1:{port}/",
        ],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.mark.parametrize(
    "gui_py_json, answering, expected_exit",
    [
        pytest.param(
            None,
            {DESKTOP_URL},
            0,
            id="no-gui-config-desktop-only",
        ),
        pytest.param(
            AUTOLAUNCH_FALSE,
            {DESKTOP_URL},
            0,
            id="server-off-desktop-only",
        ),
        pytest.param(
            AUTOLAUNCH_TRUE,
            {DESKTOP_URL, CONTENT_SERVER_URL},
            0,
            id="server-on-both-answering",
        ),
        pytest.param(
            AUTOLAUNCH_TRUE,
            {DESKTOP_URL},
            1,
            id="server-on-content-server-dead",
        ),
        pytest.param(
            AUTOLAUNCH_TRUE,
            {CONTENT_SERVER_URL},
            1,
            id="desktop-dead",
        ),
        pytest.param(
            AUTOLAUNCH_TRUE_COMPACT,
            {DESKTOP_URL, CONTENT_SERVER_URL},
            0,
            id="compact-gui-config-still-gates",
        ),
    ],
)
def test_calibre_healthcheck_evaluates_as_the_container_runs_it(
    tmp_path, gui_py_json, answering, expected_exit
):
    """The rendered command, not just its text, decides health.

    Covers the review of #642: a desktop that answers keeps an install with
    the server off healthy even though its config file exists, a dead content
    server on an install that starts it turns the container unhealthy, and a
    dead desktop page does too whatever the server does.
    """
    test = _render_calibre_healthcheck(tmp_path, gui_py_json)

    exit_code = _run_calibre_healthcheck(tmp_path, test, answering)

    assert exit_code == expected_exit


@pytest.mark.skipif(shutil.which("curl") is None, reason="needs real curl")
@pytest.mark.parametrize(
    "desktop_status, content_status, expected_exit",
    [
        pytest.param(401, 401, 0, id="both-behind-authentication"),
        pytest.param(200, 401, 0, id="desktop-open-content-authenticated"),
        pytest.param(401, None, 1, id="content-server-gone"),
        pytest.param(None, 401, 1, id="desktop-gone"),
    ],
)
def test_calibre_healthcheck_takes_a_401_answer_as_alive(
    tmp_path, desktop_status, content_status, expected_exit
):
    """Real curl runs the probes the way the container runs them.

    Covers the review of #642: the probes deliberately carry no `--fail`, so
    any HTTP answer (a 401 included) still proves the process is serving:
    that is what the desktop page answers with web authentication on, and
    what the content server answers on an install that started it with its
    password authentication, the default (`--fail` would turn every such
    healthy install unhealthy, a health check having no credentials to
    authenticate with). Only a failed connection fails the check. The test
    uses the real curl against local servers, so adding `--fail` to either
    probe fails it.
    """
    desktop = None if desktop_status is None else _http_server(desktop_status)
    content = None if content_status is None else _http_server(content_status)
    dead = _dead_socket()
    try:
        for server, status in ((desktop, desktop_status), (content, content_status)):
            if server is not None:
                assert _curl_status(server.server_address[1]) == str(status)
        dead_port = dead.getsockname()[1]
        test = _render_calibre_healthcheck(
            tmp_path,
            AUTOLAUNCH_TRUE,
            desktop_port=(desktop.server_address[1] if desktop else dead_port),
            content_port=(content.server_address[1] if content else dead_port),
        )

        exit_code = _run_calibre_healthcheck(tmp_path, test)

        assert exit_code == expected_exit
    finally:
        dead.close()
        if desktop:
            desktop.shutdown()
        if content:
            content.shutdown()


@pytest.mark.skipif(shutil.which("curl") is None, reason="needs real curl")
@pytest.mark.parametrize("dead_probe", ["desktop", "content"])
def test_calibre_healthcheck_ignores_a_proxy_in_the_environment(tmp_path, dead_probe):
    """A proxy's own answer for a dead loopback port does not count as alive.

    Podman can hand the host's proxy variables to a container. Without
    `--noproxy`, curl would ask the proxy for the dead port and take its 403
    as an answer, so the check would pass with nothing listening. Each probe
    gets its own case, so dropping `--noproxy` from either one fails a test.
    """
    alive = _http_server(401)
    proxy = _http_server(403)
    dead = _dead_socket()
    try:
        ports = {"desktop": alive.server_address[1], "content": alive.server_address[1]}
        ports[dead_probe] = dead.getsockname()[1]
        test = _render_calibre_healthcheck(
            tmp_path,
            AUTOLAUNCH_TRUE,
            desktop_port=ports["desktop"],
            content_port=ports["content"],
        )
        proxy_url = f"http://127.0.0.1:{proxy.server_address[1]}"
        env = {
            "http_proxy": proxy_url,
            "HTTP_PROXY": proxy_url,
            "no_proxy": "",
            "NO_PROXY": "",
        }

        assert _run_calibre_healthcheck(tmp_path, test, extra_env=env) == 1
    finally:
        dead.close()
        alive.shutdown()
        proxy.shutdown()


def test_jellyfin_finds_its_web_root():
    """Jellyfin is pointed at the web root the image ships.

    Without it ASP.NET looks under the s6 service directory, warns about a
    missing WebRootPath at every start, and the API docs stylesheet returns
    404 (#538).
    """
    compose = yaml.safe_load(
        (REPO_ROOT / "docker-compose-media-library.yml").read_text()
    )
    environment = compose["services"]["jellyfin"]["environment"]

    assert environment["ASPNETCORE_WEBROOT"] == "/usr/lib/jellyfin/bin/wwwroot"


# These read services.yaml.template, not the runtime-generated
# services.yaml: the generated file is filtered down to whatever profiles
# are actually enabled (scripts/generate-homepage-services.py), and
# Whisparr/NZBHydra2/Grafana/cAdvisor all ship disabled by default
# (.env.example), so a filtered-file assertion about one of them fails on
# any environment using those defaults, including a genuinely fresh
# bootstrap. The template carries every entry unconditionally, which is
# what these are actually checking: the widget definition itself, not
# which profiles happen to be on in a given deployment.


def test_homepage_whisparr_uses_radarr_widget():
    services = yaml.safe_load(
        (REPO_ROOT / "configs/homepage/config/services.yaml.template").read_text()
    )
    servarr_group = next(group["Servarr"] for group in services if "Servarr" in group)
    whisparr = next(
        service["Whisparr"] for service in servarr_group if "Whisparr" in service
    )

    assert whisparr["widget"]["type"] == "radarr"


def test_homepage_jellyfin_widget_calls_the_version_2_api():
    # Jellyfin 12 answers 404 on the emby/ paths version 1 of the widget calls.
    services = yaml.safe_load(
        (REPO_ROOT / "configs/homepage/config/services.yaml.template").read_text()
    )
    media_group = next(
        group["Media & Library"] for group in services if "Media & Library" in group
    )
    jellyfin = next(
        service["Jellyfin"] for service in media_group if "Jellyfin" in service
    )

    assert jellyfin["widget"]["type"] == "jellyfin"
    assert jellyfin["widget"]["version"] == 2


def test_homepage_calibreweb_widget_and_cadvisor_link():
    services = yaml.safe_load(
        (REPO_ROOT / "configs/homepage/config/services.yaml.template").read_text()
    )
    media_group = next(
        group["Media & Library"] for group in services if "Media & Library" in group
    )
    calibre_web = next(
        service["Calibre Web"] for service in media_group if "Calibre Web" in service
    )
    observability_group = next(
        group["Observability"] for group in services if "Observability" in group
    )
    cadvisor = next(
        service["cAdvisor"] for service in observability_group if "cAdvisor" in service
    )

    assert calibre_web["widget"]["type"] == "calibreweb"
    assert cadvisor["href"] == "/admin/cadvisor/containers/"


def test_homepage_footer_shows_version():
    settings = yaml.safe_load(
        (REPO_ROOT / "configs/homepage/config/settings.yaml").read_text()
    )

    assert settings["hideVersion"] is False


def test_homepage_group_and_media_ordering():
    # See the comment above test_homepage_whisparr_uses_radarr_widget: reads
    # the template, not the profile-filtered generated file.
    services = yaml.safe_load(
        (REPO_ROOT / "configs/homepage/config/services.yaml.template").read_text()
    )
    group_names = [next(iter(group)) for group in services]
    indexers_downloaders = next(
        group["Indexers & Downloaders"]
        for group in services
        if "Indexers & Downloaders" in group
    )
    media_group = next(
        group["Media & Library"] for group in services if "Media & Library" in group
    )

    assert "Indexers" not in group_names
    assert "Downloads" not in group_names
    assert [next(iter(service)) for service in indexers_downloaders] == [
        "qBittorrent",
        "SABnzbd",
        "Prowlarr",
        "NZBHydra2",
        "JDownloader2",
    ]

    media_services = [next(iter(service)) for service in media_group]
    assert media_services.index("Calibre Web") < media_services.index("Calibre")


def test_homepage_observability_widgets():
    # See the comment above test_homepage_whisparr_uses_radarr_widget: reads
    # the template, not the profile-filtered generated file.
    services = yaml.safe_load(
        (REPO_ROOT / "configs/homepage/config/services.yaml.template").read_text()
    )
    observability_group = next(
        group["Observability"] for group in services if "Observability" in group
    )
    grafana = next(
        service["Grafana"] for service in observability_group if "Grafana" in service
    )
    prometheus = next(
        service["Prometheus"]
        for service in observability_group
        if "Prometheus" in service
    )

    assert grafana["widget"] == {
        "type": "grafana",
        "url": "http://grafana:3000/admin/grafana",
        "version": 2,
        "alerts": "grafana",
        "headers": {
            "Authorization": "{{HOMEPAGE_FILE_GRAFANA_AUTH}}",
        },
    }
    assert prometheus["widget"] == {
        "type": "prometheus",
        "url": "http://prometheus:9090/admin/prometheus",
    }


@pytest.mark.parametrize(
    ("key", "expected"), [(key, value) for key, _, value in QBITTORRENT_QUEUEING]
)
def test_qbittorrent_seed_queueing(key, expected):
    """The seed holds the queue settings test_qbittorrent_queueing reads live.

    Interpolation is off because the seed's scheduler times hold a bare `%`.
    """
    text = (
        REPO_ROOT / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
    ).read_text()
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    # qBittorrent's keys are case sensitive; configparser lowercases by default.
    parser.optionxform = str
    parser.read_string(text)

    assert parser.get("BitTorrent", key) == str(expected).lower()


def test_qbittorrent_seed_keeps_its_log_in_1_mb_files():
    """#669: the default month in 1 MB files, not 65 KB ones, as
    wire-connections.sh sets on an install that still has the default. The
    month stays, since Loki is off by default."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(
        (
            REPO_ROOT
            / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
        ).read_text()
    )
    assert dict(parser["Application"]) == {
        "FileLogger\\Age": "1",
        "FileLogger\\AgeType": "1",  # months
        "FileLogger\\MaxSizeBytes": "1048576",
    }
    wire = (REPO_ROOT / "scripts/wire-connections.sh").read_text()
    assert 'json={"file_log_max_size":1024}' in wire


def test_qbittorrent_seed_queue_caps_leave_room():
    """The total cap counts slow torrents, so it sits above the download and
    upload caps together: a few dead downloads no longer hold every slot,
    though enough of them at once still can (#516)."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    # qBittorrent's keys are case sensitive; configparser lowercases by default.
    parser.optionxform = str
    parser.read_string(
        (
            REPO_ROOT
            / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
        ).read_text()
    )
    caps = {
        key: parser.getint("BitTorrent", key) for key, _, _ in QBITTORRENT_QUEUE_CAPS
    }
    assert caps == {key: value for key, _, value in QBITTORRENT_QUEUE_CAPS}
    assert queue_caps_leave_room(
        caps["Session\\MaxActiveDownloads"],
        caps["Session\\MaxActiveUploads"],
        caps["Session\\MaxActiveTorrents"],
    )


@pytest.mark.parametrize(
    ("downloads", "uploads", "total", "expected"),
    [
        (5, 10, 25, True),
        (5, 10, 15, False),  # equal to the two together: the #516 deadlock
        (5, 5, 10, False),  # the caps the seed used to ship
        (5, 10, -1, True),  # unlimited total
        (-1, 10, 25, False),  # unlimited downloads under a finite total
        (5, -1, 25, False),  # unlimited uploads under a finite total
        (-1, -1, -1, True),
    ],
)
def test_queue_caps_leave_room(downloads, uploads, total, expected):
    """-1 is qBittorrent's no limit, which a plain sum gets wrong."""
    assert queue_caps_leave_room(downloads, uploads, total) is expected


@pytest.mark.parametrize(
    ("key", "expected"), [(key, value) for key, _, value in QBITTORRENT_TRACKER_LIST]
)
def test_qbittorrent_seed_adds_the_tracker_list(key, expected):
    """The seed turns on the TrackersList feed docs/APP_LINKS.md describes (#515)."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    # qBittorrent's keys are case sensitive; configparser lowercases by default.
    parser.optionxform = str
    parser.read_string(
        (
            REPO_ROOT
            / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
        ).read_text()
    )

    value = str(expected).lower() if isinstance(expected, bool) else expected
    assert parser.get("BitTorrent", key) == value


def test_qbittorrent_seed_sets_no_webtorrent_stun_server():
    """No STUN server, so WebTorrent connections make no STUN lookups (#606)."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(
        (
            REPO_ROOT
            / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
        ).read_text()
    )
    key, _, value = QBITTORRENT_WEBTORRENT_STUN
    assert parser.get("BitTorrent", key) == value


def test_qbittorrent_seed_writes_with_pread_pwrite():
    """The seed pins libtorrent's disk IO to pread/pwrite (#643)."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(
        (
            REPO_ROOT
            / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
        ).read_text()
    )
    key, value, _, _ = QBITTORRENT_DISK_IO
    assert parser.get("BitTorrent", key) == value


def test_qbittorrent_seed_excludes_executables():
    """The seed turns qBittorrent's excluded file names on, with the list (#125).

    The list does nothing without the switch, which sits in [BitTorrent]
    itself rather than under Session\\ like the list.
    """
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read_string(
        (
            REPO_ROOT
            / "configs/qbittorrent/config/qBittorrent/qBittorrent.conf.example"
        ).read_text()
    )

    assert parser.get("BitTorrent", "ExcludedFileNamesEnabled") == "true"
    assert (
        parser.get("BitTorrent", "Session\\ExcludedFileNames").split(", ")
        == QBITTORRENT_EXCLUDED_FILE_NAMES
    )


def test_cleanuparr_strikes_what_qbittorrent_excludes():
    """Cleanuparr's patterns are the excluded extensions, less two.

    .com and .js also turn up in legitimate status messages, in release titles
    and URLs and as part of .json, so striking on them would remove downloads
    that are fine.
    """
    excluded = {name.removeprefix("*") for name in QBITTORRENT_EXCLUDED_FILE_NAMES}

    assert set(cleanuparr_failed_import_patterns()) == excluded - {".com", ".js"}


def test_cleanuparr_runs_locked_down():
    """Its own user, no capabilities, nothing writable but /config (#398)."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-servarr.yml").read_text())
    service = compose["services"]["cleanuparr"]

    assert service["profiles"] == ["${CLEANUPARR_PROFILE}"]
    assert service["user"] == "${CLEANUPARR_UID}:${CLEANUPARR_GID}"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["volumes"] == [
        "/etc/localtime:/etc/localtime:ro",
        "${CONFIG_FOLDER}/cleanuparr/config:/config:z",
    ]


def test_cleanuparr_has_a_writable_home():
    """Its user has no passwd entry, and .NET's certificate validation needs a
    home directory once a chain ends at a trusted root (#513)."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-servarr.yml").read_text())
    service = compose["services"]["cleanuparr"]

    # The root filesystem is read only, so HOME is the persistent /config
    # mount rather than a path in the image...
    assert service["environment"]["HOME"] == "/config"
    assert "${CONFIG_FOLDER}/cleanuparr/config:/config:z" in service["volumes"]
    # ...which the Cleanuparr user owns on the host.
    paths = yaml.safe_load((REPO_ROOT / "permissions.yml").read_text())["paths"]
    (entry,) = [p for p in paths if p["path"] == "configs/cleanuparr/config"]
    assert entry["owner"] == "cleanuparr"


def test_cleanuparr_serves_under_its_base_path():
    """nginx proxies /cleanuparr/ unchanged, so the app serves under it."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-servarr.yml").read_text())
    service = compose["services"]["cleanuparr"]

    assert service["environment"]["BASE_PATH"] == "/cleanuparr"
    assert "/cleanuparr/health" in service["healthcheck"]["test"]
    assert service["networks"] == {
        "apps": {"aliases": ["cleanuparr-http"]},
        "services": {},
    }


def test_nginx_refuses_the_cleanuparr_setup():
    """Nobody but the wiring may create Cleanuparr's first account.

    Its setup endpoints answer anyone until an account exists, and the
    wiring reaches them from inside the container, never through nginx.
    """
    template = (REPO_ROOT / "configs/nginx/templates/default.conf.template").read_text()
    # Case-insensitive: Cleanuparr routes /api/auth/SETUP/ the same way.
    assert (
        "  location ~* ^/cleanuparr/api/auth/setup(?:/|$) {\n    return 403;\n  }"
        in template
    )


def test_nginx_variables_hash_fits_every_upstream():
    """One `set` per upstream outgrew nginx's default, which warns on reload."""
    assert (
        "variables_hash_max_size 2048;"
        in (REPO_ROOT / "configs/nginx/nginx.conf").read_text()
    )


def test_mylar_seed_torznab_disabled_ddl_enabled():
    text = (REPO_ROOT / "configs/mylar/config/mylar/config.ini.example").read_text()
    parser = configparser.ConfigParser(strict=False)
    parser.read_string(text)

    assert parser.get("Torznab", "enable_torznab") == "False", (
        "enable_torznab should stay off: extra_torznabs ships empty"
    )
    assert parser.get("DDL", "enable_ddl") == "True"


def test_mylar_seed_has_no_nzbhydra2():
    text = (REPO_ROOT / "configs/mylar/config/mylar/config.ini.example").read_text()
    assert "nzbhydra2" not in text.lower(), (
        "Mylar's seed should not reference nzbhydra2: NZBHYDRA2_PROFILE is "
        "disabled by default, so a seeded entry points at a container that "
        "never starts"
    )


def test_lazylibrarian_seed_has_no_nzbhydra2():
    text = (REPO_ROOT / "configs/lazylibrarian/config/config.ini.example").read_text()
    assert "nzbhydra2" not in text.lower(), (
        "LazyLibrarian's seed should not reference nzbhydra2: NZBHYDRA2_PROFILE "
        "is disabled by default, so a seeded entry points at a container that "
        "never starts"
    )
    assert "[Newznab_0]" not in text
    assert "[Torznab_0]" not in text


def _calibre_server_seed(name: str) -> list[str]:
    """Every value the seeded server-config.txt gives `name`, in Calibre's
    "name value" format, comments and blank lines aside."""
    seed = (
        REPO_ROOT / "configs/calibre/config/.config/calibre/server-config.txt.example"
    )
    values = []
    for line in seed.read_text().splitlines():
        fields = line.split(None, 1)
        if fields and not fields[0].startswith("#") and fields[0] == name:
            values.append(fields[1].strip() if len(fields) == 2 else "")
    return values


def test_lazylibrarian_seed_points_at_the_content_server_port():
    """The seed points LazyLibrarian at Calibre's content server.

    `make bootstrap` copies config.ini.example to the live config, whose
    `calibre_server` then reaches the content server on the port
    `CALIBRE_GUI_WEB_HTTP_PORT` names in `.env.example`, the same port the
    health check probes and the nginx upstream forwards to. Calibre's own
    seeded server-config.txt sets the port the content server actually
    listens on, so it has to agree too. A drift between any of them (the seed
    on another port) would break imports on a default checkout while every
    other consumer still agrees.
    """
    port = _env_example("CALIBRE_GUI_WEB_HTTP_PORT")
    parser = configparser.ConfigParser(strict=False)
    parser.read_string(
        (REPO_ROOT / "configs/lazylibrarian/config/config.ini.example").read_text()
    )
    assert (
        parser.get("CALIBRE", "calibre_server")
        == f"http://calibre-http:{port}/calibre_content"
    )
    assert _calibre_server_seed("port") == [port]


def test_calibre_content_server_answers_under_the_prefix_its_clients_use():
    """Calibre's seed sets the URL prefix everything in front of it uses.

    nginx forwards /calibre_content/ to the content server with the path
    unchanged, and LazyLibrarian's seed and cron_calibre_checker's default
    URL both carry /calibre_content, so a content server seeded without that
    prefix answered 404 to all of them (#621).
    """
    port = _env_example("CALIBRE_GUI_WEB_HTTP_PORT")
    assert _calibre_server_seed("url_prefix") == ["/calibre_content"]
    assert (
        _env_example("CALIBRE_CHECK_URL")
        == f"http://calibre-http:{port}/calibre_content"
    )
    location = (
        NGINX_TEMPLATE.read_text()
        .split("location /calibre_content/ {", 1)[1]
        .split("}", 1)[0]
    )
    directives = [line.split() for line in location.splitlines() if line.strip()]
    # A proxy_pass to a variable with no path passes the request URI as is.
    assert ["proxy_pass", "$calibre_content_upstream;"] in directives
    assert not [d for d in directives if d[0] == "rewrite"]


def test_calibre_content_takes_a_book_upload():
    """Uploads to the content server pass nginx (#678).

    With no client_max_body_size in the location, nginx's 1 MB default
    refused any upload over 1 MB (most EPUBs, and most PDFs and comics)
    with a 413 before Calibre saw it. The limit is raised there only, so
    the rest of the server keeps its own.
    """
    template = NGINX_TEMPLATE.read_text()
    # The block ends at the first line holding only its closing brace.
    location = template.split("location /calibre_content/ {\n", 1)[1].split(
        "\n  }\n", 1
    )[0]
    directives = {
        words[0]: words[1:]
        for words in (line.split() for line in location.splitlines())
        if words and not words[0].startswith("#")
    }
    assert directives["client_max_body_size"] == ["256M;"]
    # Streamed to Calibre, which checks the login, rather than spooled to
    # the proxy's disk first, so unauthenticated uploads cannot fill it.
    assert directives["proxy_request_buffering"] == ["off;"]
    # Calibre replies once the book is added, after the server's 180 s.
    assert directives["proxy_read_timeout"] == ["600s;"]
    # Nothing else raises a limit: not the http block, and in the template
    # only Jellyfin's own 20M (its location, and its own server) besides
    # this one. Each is listed with the server and location it sits in.
    nginx_conf = (REPO_ROOT / "configs/nginx/nginx.conf").read_text()
    assert "client_max_body_size" not in nginx_conf
    limits, server, where = [], "", None
    for line in template.splitlines():
        words = line.split()
        if line.startswith("server {"):
            server, where = "", None
        elif words[:1] == ["server_name"]:
            server = words[1].rstrip(";")
        elif line.startswith("  location "):
            where = words[1]
        elif line == "  }":
            where = None
        elif words[:1] == ["client_max_body_size"]:
            limits.append((server, where, words[1]))
    assert limits == [
        # The main HTTPS server, which names no server_name of its own.
        ("", "/jellyfin/", "20M;"),
        ("", "/calibre_content/", "256M;"),
        ("${JELLYFIN_PROXY_DOMAIN}", None, "20M;"),
    ]


def test_lazylibrarian_seed_generic_provider_hosts_blanked():
    """KAT/TPB/TDL/SLSK are LazyLibrarian's own hardcoded provider defaults.

    They render in the UI regardless of whether config.ini mentions them at
    all (lazylibrarian/configdefs.py), pointing at a piracy site or a
    Soulseek daemon nothing in this stack runs. Explicitly seeding a blank
    host overrides LazyLibrarian's own default with an empty one, confirmed
    live via the rendered Settings page.
    """
    text = (REPO_ROOT / "configs/lazylibrarian/config/config.ini.example").read_text()
    parser = configparser.ConfigParser(strict=False)
    parser.read_string(text)

    for section, key in (
        ("KAT", "KAT_HOST"),
        ("TPB", "TPB_HOST"),
        ("TDL", "TDL_HOST"),
        ("SLSK", "SLSK_HOST"),
    ):
        assert parser.get(section, key) == "", f"[{section}] {key} should be blank"


def _env_example(key: str) -> str:
    for line in (REPO_ROOT / ".env.example").read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1]
    raise AssertionError(f"{key} is not in .env.example")


@pytest.mark.parametrize(
    ("seed", "section", "key", "template"),
    [
        (
            "configs/mylar/config/mylar/config.ini.example",
            "SABnzbd",
            "sab_host",
            "https://{ip}:{sab}/sabnzbd",
        ),
        (
            "configs/mylar/config/mylar/config.ini.example",
            "qBittorrent",
            "qbittorrent_host",
            "https://{ip}:{qbt}",
        ),
        (
            "configs/mylar/config/mylar/config.ini.example",
            "DDL",
            "jd2_url",
            "http://{ip}:3128",
        ),
        (
            "configs/lazylibrarian/config/config.ini.example",
            "SABNZBD",
            "sab_host",
            "https://{ip}",
        ),
        (
            "configs/lazylibrarian/config/config.ini.example",
            "SABNZBD",
            "sab_port",
            "{sab}",
        ),
        (
            "configs/lazylibrarian/config/config.ini.example",
            "QBITTORRENT",
            "qbittorrent_host",
            "https://{ip}",
        ),
        (
            "configs/lazylibrarian/config/config.ini.example",
            "QBITTORRENT",
            "qbittorrent_port",
            "{qbt}",
        ),
    ],
)
def test_download_client_seeds_match_env_example(seed, section, key, template):
    """The seeded addresses are the ones wire-connections.sh would write.

    ensure_ini_client_addresses rewrites these from GLUETUN_SERVICES_IP and
    the HTTPS ports, restarting the app to do it, so a seed that drifted from
    .env.example would cost every default checkout a restart on every wiring
    run, and a wrong address costs Mylar minutes on every start (#379).
    """
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read_string((REPO_ROOT / seed).read_text())
    expected = template.format(
        ip=_env_example("GLUETUN_SERVICES_IP"),
        sab=_env_example("SABNZBD_HTTPS_PORT"),
        qbt=_env_example("QBITTORRENT_HTTPS_PORT"),
    )

    assert parser.get(section, key) == expected


def test_bazarr_seed_listens_on_all_interfaces():
    config = yaml.safe_load(
        (REPO_ROOT / "configs/bazarr/config/config/config.yaml.example").read_text()
    )
    assert config["general"]["ip"] == "0.0.0.0", (  # nosec B104 - asserting a config value, not binding a socket
        "Bazarr's own listen address should not be hardcoded to another "
        "service's IP (this was previously set to Gluetun's fixed address, "
        "which Bazarr's container never actually holds)"
    )


def test_sabnzbd_seed_has_prowlarr_category():
    """Prowlarr's own SABnzbd download client needs this category to exist.

    SABnzbd validates its category strictly (unlike qBittorrent, which
    creates an empty one silently) and 400s creating a download client with
    one that doesn't already exist there, confirmed live.
    """
    text = (REPO_ROOT / "configs/sabnzbd/config/sabnzbd.ini.example").read_text()
    assert "[[prowlarr]]" in text


def test_nginx_scopes_mylar_and_lazylibrarian_cookies():
    """Each app's session cookie is scoped to its own URL prefix.

    Mylar and LazyLibrarian are both cherrypy apps that default to a
    session cookie literally named session_id, scoped to Path=/. Without
    the rewrite, a browser holds only one such cookie for the whole domain,
    so visiting one app overwrites the other's session; confirmed live,
    it evicted Mylar's session on the very next request after logging into
    LazyLibrarian in the same cookie jar.
    """
    template = (REPO_ROOT / "configs/nginx/templates/default.conf.template").read_text()

    for app in ("mylar", "lazylibrarian"):
        start = template.index(f"location /{app}/ {{")
        end = template.index("\n  }", start)
        block = template[start:end]
        assert f"proxy_cookie_path            / /{app}/;" in block, (
            f"/{app}/ location is missing its proxy_cookie_path rewrite"
        )


@pytest.mark.parametrize("app", ["qbittorrent", "sabnzbd", "cleanuparr"])
def test_nginx_overwrites_forwarded_for_to_downloaders(app):
    """nginx sends the real client as X-Forwarded-For, never the browser's.

    qBittorrent trusts nginx and takes the client from that header, for its
    failed login bans among other things. Appending to what the browser sent
    would let any browser name any address through nginx (#411).
    Cleanuparr trusts no forwarded header, and gets the same header anyway.
    """
    template = (REPO_ROOT / "configs/nginx/templates/default.conf.template").read_text()
    start = template.index(f"location /{app}/ {{")
    end = template.index("\n  }", start)
    block = template[start:end]

    assert "proxy_set_header            X-Forwarded-For $remote_addr;" in block
    assert "$proxy_add_x_forwarded_for" not in block


def test_env_tests_moves_every_network_address():
    """.env.tests moves every subnet, range and fixed address .env.example sets.

    The integration suite runs on subnets of its own, so an address left at
    .env.example's value sits outside its network there.
    """
    pattern = re.compile(r"^([A-Z_]+_(?:IP|SUBNET|IP_RANGE))=(.*)$", re.MULTILINE)
    example = dict(pattern.findall((REPO_ROOT / ".env.example").read_text()))
    tests = dict(pattern.findall((REPO_ROOT / ".env.tests").read_text()))
    example.pop("LAN_IP")

    unmoved = sorted(
        key for key, value in example.items() if tests.get(key, value) == value
    )
    assert not unmoved, f".env.tests keeps .env.example's value for {unmoved}"


def test_readarr_is_retired():
    """Readarr left the stack (#545): no service, route, setting or login bypass.

    Its retired upstream could not log in to qBittorrent 5.2 and later, which
    is what qBittorrent's only login bypass existed for (#411).
    """
    for path in sorted(REPO_ROOT.glob("docker-compose*.yml")) + sorted(
        (REPO_ROOT / "docker-compose.routes").glob("*.yml")
    ):
        compose = yaml.load(path.read_text(), Loader=_ComposeLoader) or {}  # nosec B506 - SafeLoader subclass
        assert "readarr" not in (compose.get("services") or {}), path.name
        assert not any(
            "readarr" in str(item) for item in compose.get("include") or []
        ), path.name
    example = (REPO_ROOT / ".env.example").read_text()
    assert not re.search(r"^READARR_", example, re.MULTILINE)
    wiring = (REPO_ROOT / "scripts/wire-connections.sh").read_text()
    assert "bypass_auth_subnet_whitelist" not in wiring


def test_gluetun_logs_in_to_set_the_qbittorrent_port():
    """gluetun's up command logs in, since qBittorrent lets nothing skip it (#419).

    The command is set in the compose file so it overrides the one a seeded
    configs/gluetun/.env still carries from before.
    """
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-vpn.yml").read_text())
    gluetun = compose["services"]["gluetun"]

    assert gluetun["environment"]["VPN_PORT_FORWARDING_UP_COMMAND"] == (
        "/bin/sh /scripts/qbittorrent-port-forward.sh {{PORTS}}"
    )
    assert gluetun["secrets"] == ["qbittorrent_username", "qbittorrent_password"]
    assert (
        "./scripts/qbittorrent-port-forward.sh:/scripts/qbittorrent-port-forward.sh:ro,z"
        in gluetun["volumes"]
    )
    # The same copy the torrent file declares: this file comes last, and its
    # declaration is the one qBittorrent's healthcheck reads them through.
    torrent = yaml.safe_load((REPO_ROOT / "docker-compose-torrent.yml").read_text())
    torrent_copy = {name: torrent["secrets"][name] for name in compose["secrets"]}
    assert (
        compose["secrets"]
        == torrent_copy
        == {
            "qbittorrent_username": {
                "file": "./configs/qbittorrent/secrets/username.txt",
                "x-podman.relabel": "z",
            },
            "qbittorrent_password": {
                "file": "./configs/qbittorrent/secrets/password.txt",
                "x-podman.relabel": "z",
            },
        }
    )
    example = (REPO_ROOT / "configs/gluetun/.env.example").read_text()
    assert "\nVPN_PORT_FORWARDING_UP_COMMAND=" not in example


def test_gluetun_health_check_needs_no_dns():
    """gluetun restarts the VPN on a failed health check, and a target given
    by name is looked up first: a slow lookup after a reconnect restarted the
    VPN every 6 seconds (#607). Every target is an IPv4 address and a port
    (gluetun dials them over tcp4), seeded in configs/gluetun/.env, where a
    VPN that blocks them sets its own: nothing in compose overrides it."""
    example = dotenv_values(REPO_ROOT / "configs/gluetun/.env.example")
    targets = example["HEALTH_TARGET_ADDRESSES"]
    for target in targets.split(","):
        host, port = target.rsplit(":", 1)
        assert isinstance(ipaddress.ip_address(host), ipaddress.IPv4Address)
        assert port == "443"
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-vpn.yml").read_text())
    assert (
        "HEALTH_TARGET_ADDRESSES" not in compose["services"]["gluetun"]["environment"]
    )
    # make update adds the same line to an install seeded before it.
    migrate = (REPO_ROOT / "scripts/migrate-configs.py").read_text()
    assert f'"{targets}"' in migrate


# The services given longer than the default ten seconds between SIGTERM and
# SIGKILL. docs/CONTAINER_LIMITS.md, "Shutdown grace periods", says why each
# needs it and which ways of stopping the stack honour it.
STOP_GRACE_PERIODS = [
    ("docker-compose-nzb.yml", "nzbhydra2", "120s"),
    ("docker-compose-observability.yml", "alloy", "30s"),
    ("docker-compose-observability.yml", "prometheus", "30s"),
]


@pytest.mark.parametrize(("compose_file", "service", "grace"), STOP_GRACE_PERIODS)
def test_stop_grace_period(compose_file, service, grace):
    """Read from the compose file, not the running container.

    podman-compose 1.6.0, the latest release, passes stop_grace_period as `-t`
    to its own stop, restart and down, which is what `make stop_all` and
    `make restart` use, but does not give it to `podman create`, so the
    container's own StopTimeout stays at podman's ten seconds. The compose
    file is the one place the setting is guaranteed to be.
    """
    compose = yaml.safe_load((REPO_ROOT / compose_file).read_text())
    assert compose["services"][service].get("stop_grace_period") == grace


# The error pages for an app that is switched off or not answering (#415).
def _main_https_locations() -> list[str]:
    """Every live `location` path of the HTTPS server Homepage is served from."""
    text = NGINX_TEMPLATE.read_text()
    start = text.index("## Homepage")
    end = text.index("server_name ${JELLYFIN_PROXY_DOMAIN};")
    return re.findall(r"^  location (?:= |\^~ )?(\S+) \{", text[start:end], re.M)


def _keys_matching(path: str) -> list[str]:
    """The $app_profile keys whose regex matches a request for `path`."""
    return [
        key
        for key in nginx_map("app_profile")
        if key != "default" and re.search(key.removeprefix("~"), path)
    ]


def test_nginx_names_the_app_and_profile_of_the_same_paths():
    names, profiles = nginx_map("app_name"), nginx_map("app_profile")
    assert names.keys() == profiles.keys()
    assert names["default"] == "Homepage"
    assert profiles["default"] == "HOMEPAGE_PROFILE"


def test_nginx_maps_every_proxied_path_to_one_app():
    """Each location, and a request under it, matches exactly one key.

    `location /` is the default (Homepage), and the error pages' own location
    is internal. A path matching no key would be named as Homepage, and one
    matching two would take whichever comes first.
    """
    locations = [
        path for path in _main_https_locations() if path not in ("/", "/_errors/")
    ]
    assert "/nzbhydra2/" in locations
    for path in locations:
        # /stub_status is an exact location, with nothing under it.
        under = [] if path == "/stub_status" else [path.rstrip("/") + "/login?next=1"]
        for request in (path, *under):
            assert len(_keys_matching(request)) == 1, (request, _keys_matching(request))
    # A longer app name sharing a prefix is its own app.
    assert _keys_matching("/calibre_web/") == ["~^/calibre_web(?:[/?]|$)"]
    assert _keys_matching("/sonarr_extra/") == []


def test_nginx_maps_only_real_profiles():
    example = dotenv_values(REPO_ROOT / ".env.example")
    for profile in nginx_map("app_profile").values():
        assert profile == "" or profile in example, profile


def test_nginx_serves_the_error_pages_with_their_status():
    text = NGINX_TEMPLATE.read_text()
    assert "include /etc/nginx/generated/*.conf;" in text
    assert "if ($app_refused) {\n    return 503;\n  }" in text
    assert "error_page 503     /_errors/disabled.html;" in text
    assert "error_page 502 504 /_errors/unavailable.html;" in text
    # Off, so an app's own error statuses reach the browser unchanged.
    assert not re.search(r"^\s*proxy_intercept_errors\s", text, re.M)
    for page, words in (
        ("disabled", "is disabled"),
        ("unavailable", "is not answering"),
    ):
        html = (REPO_ROOT / f"configs/nginx/errors/{page}.html").read_text()
        assert f'<!--# echo var="app_name" --> {words}' in html
        assert '<!--# echo var="app_profile" -->' in html
        # The head both share is written once (configs/nginx/errors/head.html).
        assert '<!--# include file="head.html" -->' in html


def test_nginx_mounts_the_error_pages_and_the_disabled_list():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-proxy.yml").read_text())
    volumes = compose["services"]["nginx"]["volumes"]
    assert "${CONFIG_FOLDER}/nginx/errors:/etc/nginx/errors:ro,z" in volumes
    assert "${CONFIG_FOLDER}/nginx/generated:/etc/nginx/generated:ro,z" in volumes
    # Tracked, so the directory exists for the mount in every clone.
    assert (REPO_ROOT / "configs/nginx/generated/.gitignore").is_file()


def test_nginx_hides_its_version():
    assert "server_tokens off;" in (REPO_ROOT / "configs/nginx/nginx.conf").read_text()


# One host name per app (#413).
def test_nginx_app_host_names_open_a_location_of_their_own():
    hosts = nginx_map("app_proxy_path")
    assert hosts.pop("default") == ""
    locations = _main_https_locations()
    assert "sonarr.${APP_PROXY_DOMAIN}" in hosts
    for host, path in hosts.items():
        name = host.removesuffix(".${APP_PROXY_DOMAIN}")
        # A host name label: no `_`, which a host name cannot hold.
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name), host
        assert path in locations, (host, path)
        # The location's name, `_` as `-`, an /admin/ app by its bare name.
        assert path.removeprefix("/admin").strip("/").replace("_", "-") == name
    # Jellyfin has JELLYFIN_PROXY_DOMAIN instead.
    assert "/jellyfin/" not in hosts.values()


def test_nginx_redirects_only_the_root_of_an_app_host_name():
    redirects = nginx_map("app_proxy_redirect")
    assert redirects.pop("default") == ""
    ((key, target),) = redirects.items()
    # nginx's named group, in Python's spelling.
    pattern = re.compile(key.removeprefix("~").replace("(?<", "(?P<"))
    match = pattern.search("/sonarr/:/")
    assert match and match.group(target.removeprefix("$")) == "/sonarr/"
    assert not pattern.search(":/")  # any other host
    assert not pattern.search("/sonarr/:/sonarr/")  # the app's own paths
    assert not pattern.search("/sonarr/:/login")


def test_nginx_redirects_an_app_host_name_before_refusing_a_disabled_app():
    """A disabled Homepage does not answer for an app's host name."""
    text = NGINX_TEMPLATE.read_text()
    redirect = (
        "if ($app_proxy_redirect) {\n"
        "    return 302 $scheme://$http_host$app_proxy_redirect;\n"
        "  }"
    )
    assert redirect in text
    assert text.index(redirect) < text.index("if ($app_refused) {")


# KOReader Sync at the root of a host name of its own (#418).
def _nginx_block(text: str, opening: str) -> str:
    """The block that `opening` starts, up to its closing brace at its indent."""
    start = text.index(opening)
    indent = opening[: len(opening) - len(opening.lstrip())]
    return text[start : text.index(f"\n{indent}}}\n", start) + len(indent) + 2]


def test_nginx_proxies_the_korsync_host_name_like_its_path():
    text = NGINX_TEMPLATE.read_text()
    server = _nginx_block(text[text.rindex("\nserver {") + 1 :], "server {")
    assert "server_name korsync.${APP_PROXY_DOMAIN};" in server
    assert "listen ${NGINX_HTTPS_PORT} ssl;" in server
    location = _nginx_block(server, "  location / {")
    path_location = _nginx_block(text, "  location /korsync/ {")
    # The same upstream, headers and logs as /korsync/, without the rewrite
    # that strips the path, and no redirect (KOReader does not follow one).
    assert location.replace("location / {", "location /korsync/ {") == (
        path_location.replace(
            "    rewrite                     ^/korsync(/.*)$ $1 break;\n", ""
        )
    )
    upstream = re.search(r"^  set \$korsync_upstream +(\S+);$", text, re.M)
    assert f"  set $korsync_upstream {upstream.group(1)};" in server
    assert "return" not in server
    # Its own server block, so not one of #413's redirects.
    assert "korsync.${APP_PROXY_DOMAIN}" not in nginx_map("app_proxy_path")


def test_app_proxy_domain_defaults_to_a_name_that_never_resolves():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose-proxy.yml").read_text())
    environment = compose["services"]["nginx"]["environment"]
    assert environment["APP_PROXY_DOMAIN"] == "${APP_PROXY_DOMAIN:-invalid}"
    assert _env_example("APP_PROXY_DOMAIN") == "invalid"
    tests = dotenv_values(REPO_ROOT / ".env.tests")
    assert tests["APP_PROXY_DOMAIN"] == "apps.test"


class _ComposeLoader(yaml.SafeLoader):
    """Accepts Compose's own merge tags. A custom route file at the root, which
    the glob below reads too, clears a service's networks with `!reset []`."""


_ComposeLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _compose_profiles(root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """Every compose service in the stack, with the profiles it declares.

    A route file only overrides parts of a service it names, so it adds the
    name but never replaces the profiles another file declared.
    """
    services = {}
    for path in sorted(root.glob("docker-compose*.yml")):
        compose = yaml.load(path.read_text(), Loader=_ComposeLoader)  # nosec B506 - SafeLoader subclass
        for name, definition in (compose.get("services") or {}).items():
            services.setdefault(name, [])
            if "profiles" in (definition or {}):
                services[name] = definition["profiles"]
    return services


def test_every_compose_service_is_registered_or_excused():
    """SERVICES parametrizes the containers tier, so a service missing from it
    is never checked for running, healthy or crash looping. Seventeen went
    unnoticed that way, korsync among them, which Renovate bumps on its own
    (#122). A new service goes into SERVICES, or into NOT_IN_SERVICES with
    what covers it instead.
    """
    compose = set(_compose_profiles())
    assert not SERVICES.keys() & NOT_IN_SERVICES.keys()
    assert all(reason.strip() for reason in NOT_IN_SERVICES.values())
    assert sorted(compose - SERVICES.keys() - NOT_IN_SERVICES.keys()) == []
    assert sorted((SERVICES.keys() | NOT_IN_SERVICES.keys()) - compose) == []


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_registered_profile_is_the_one_compose_reads(service):
    """is_enabled reads profile_var, so a wrong name skips the service as
    disabled, quietly, in every tier."""
    profile_var = SERVICES[service]["profile_var"]
    assert _compose_profiles()[service] == [f"${{{profile_var}}}"]


def test_compose_profiles_survive_a_route_file(tmp_path):
    """A custom route file at the root uses `!reset []` and names a service
    without its profiles; neither may break or blank the registry guard.
    It sorts after the stack's own files, so it is read last."""
    (tmp_path / "docker-compose-apps.yml").write_text(
        "services:\n  radarr:\n    profiles: ['${RADARR_PROFILE}']\n"
    )
    (tmp_path / "docker-compose-custom-vpn.yml").write_text(
        "services:\n"
        "  radarr:\n    network_mode: container:gluetun\n    networks: !reset []\n"
        "  gluetun:\n    networks:\n      services:\n        aliases: [radarr]\n"
    )
    assert _compose_profiles(tmp_path) == {
        "radarr": ["${RADARR_PROFILE}"],
        "gluetun": [],
    }


def test_lazylibrarian_seed_folders():
    """The seed looks where the clients finish and imports into Calibre (#554)."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(
        (REPO_ROOT / "configs/lazylibrarian/config/config.ini.example").read_text()
    )
    assert parser.get("GENERAL", "ebook_dir") == "/data/media/calibre-library"
    assert parser.get("GENERAL", "download_dir").split(",") == [
        "/data/downloads",
        "/data/torrents/ebooks",
        "/data/usenet/complete/ebooks",
    ]
