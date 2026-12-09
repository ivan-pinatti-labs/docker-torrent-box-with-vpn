"""Integration tests for scripts/wire-connections.sh.

These run the wiring script against the live stack, then verify via each
app's own live API that the expected DownloadClients/Applications entries
exist with the right host/port/category. Marked `wiring` and excluded from
the default `make test` run because they create real, persistent state.

Unlike the rotation tests, there is no restore-after-test: a wired connection
is meant to stay, not act as a temporary probe value.

The Jellyfin and qBittorrent cases at the bottom are additionally marked
`wiring_readonly`: they only read the wiring back, so they skip the script
run and CI does run them. See pytest.ini and the Makefile's comment on suite_ci.

App ports are not published to the host, so all API calls run curl inside the
target container (see conftest.container_http), matching how the wiring
script itself talks to the apps.

Run explicitly with:
    pytest -m wiring tests/test_wire_connections.py
"""

import json
import os
import subprocess
import time
from datetime import UTC

import pytest
import requests
import urllib3

from conftest import (
    CLEANUPARR_ARR_NAMES,
    ENV,
    REPO_ROOT,
    base_url,
    cleanuparr_api,
    cleanuparr_connection,
    cleanuparr_failed_import_patterns,
    cleanuparr_instance_test,
    cleanuparr_qbittorrent_test,
    container_http,
    container_name,
    is_enabled,
    qbittorrent_preferences,
    read_secret,
    skip_if_not_running,
    switched_off,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

pytestmark = pytest.mark.wiring

TIMEOUT = 30
SCRIPT = REPO_ROOT / "scripts" / "wire-connections.sh"

# app: (scheme, port_var, api_version, sabnzbd_category)
ARR_APPS = {
    "lidarr": ("https", "LIDARR_HTTPS_PORT", "v1", "music"),
    "radarr": ("https", "RADARR_HTTPS_PORT", "v3", "movies"),
    "sonarr": ("http", "SONARR_HTTP_PORT", "v3", "tv"),
    "whisparr": ("https", "WHISPARR_HTTPS_PORT", "v3", "mature"),
}

PROWLARR_APPLICATIONS = [
    "LazyLibrarian",
    "Lidarr",
    "Mylar",
    "Radarr",
    "Sonarr",
    "Whisparr",
]


def _env(key: str) -> str:
    val = ENV.get(key)
    assert val, f"{key} not set in .env"
    return val


def _api_key(app: str) -> str:
    import xml.etree.ElementTree as ET

    path = REPO_ROOT / f"configs/{app}/config/config.xml"
    tree = ET.parse(path)
    elem = tree.find("ApiKey")
    assert elem is not None and elem.text
    return elem.text


def _download_clients(app: str, running_containers: dict) -> list[dict]:
    skip_if_not_running(app, running_containers)
    scheme, port_var, api_ver, _ = ARR_APPS[app]
    port = _env(port_var)
    status, body = container_http(
        container_name(app),
        f"{scheme}://127.0.0.1:{port}/{app}/api/{api_ver}/downloadclient",
        headers={"X-Api-Key": _api_key(app)},
        timeout=TIMEOUT,
    )
    assert status == 200, f"[{app}] GET downloadclient failed: {status} {body[:200]}"
    import json

    return json.loads(body)


def _field(client: dict, name: str) -> object:
    for f in client["fields"]:
        if f["name"] == name:
            return f["value"]
    raise KeyError(name)


def _assert_sabnzbd_address(label: str, client: dict) -> None:
    """The client is on one of the two addresses SABnzbd answers (#300).

    Its HTTP port without TLS, which is what the script creates, or its
    HTTPS port with TLS, which the script leaves alone. Never a port with
    the other one's useSsl, which the app's own save time test rejects.
    """
    assert _field(client, "host") == _env("GLUETUN_SERVICES_IP")
    address = (_field(client, "port"), _field(client, "useSsl"))
    working = {
        (int(_env("SABNZBD_HTTP_PORT")), False),
        (int(_env("SABNZBD_HTTPS_PORT")), True),
    }
    assert address in working, (
        f"[{label}] SABnzbd client is on port {address[0]} with useSsl "
        f"{address[1]}, not one of {sorted(working)}"
    )


@pytest.fixture(scope="module", autouse=True)
def run_wire_connections(request):
    """Run the wiring script once for the whole module (it's idempotent).

    Skipped when every selected test in this module is wiring_readonly. Those
    only read back wiring that already exists, so running the script buys them
    nothing and would cost minutes of real writes against live apps. That is
    what lets CI run the read-only subset in its fast tier, off the back of its
    own `make wire_connections` step, without pulling in the serial tier this
    module otherwise belongs to (see the Makefile's own comment on suite_ci).
    """
    selected = [item for item in request.session.items if item.path == request.path]
    if selected and all(
        item.get_closest_marker("wiring_readonly") for item in selected
    ):
        return None

    result = subprocess.run(  # nosec B603 - fixed path, no user input
        [str(SCRIPT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, (
        f"wire-connections.sh failed:\nSTDOUT:\n{result.stdout}\n"
        f"STDERR:\n{result.stderr}"
    )
    return result


@pytest.mark.wiring_readonly
@pytest.mark.parametrize(
    ("profile", "off"),
    [(None, False), ("", False), ("enabled", False), ("disabled", True)],
)
def test_switched_off_follows_the_script(monkeypatch, profile, off):
    """Only an explicit `disabled` switches a client off, as the script reads
    it: an omitted profile is the enabled default, so its client is wired."""
    import conftest

    env = {"SONARR_PROFILE": "enabled"}
    if profile is not None:
        env["QBITTORRENT_PROFILE"] = profile
    monkeypatch.setattr(conftest, "ENV", env)
    assert switched_off("qbittorrent") is off


@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_qbittorrent_client_wired(app, running_containers):
    if not is_enabled(app):
        pytest.skip(f"service '{app}' profile is disabled")
    if switched_off("qbittorrent"):
        pytest.skip("qBittorrent is switched off, so no client is wired (#656)")
    clients = _download_clients(app, running_containers)
    matches = [c for c in clients if c["implementation"] == "QBittorrent"]
    assert len(matches) == 1, (
        f"[{app}] expected exactly one QBittorrent client, found {len(matches)}"
    )
    client = matches[0]
    assert client["enable"] is True
    assert _field(client, "host") == _env("GLUETUN_SERVICES_IP")
    assert _field(client, "port") == int(_env("QBITTORRENT_HTTPS_PORT"))
    assert _field(client, "useSsl") is True
    # qBittorrent's own categories.json uses each app's bare name.
    category_field = next(
        f["name"]
        for f in client["fields"]
        if f["name"].endswith("Category") and "Imported" not in f["name"]
    )
    assert _field(client, category_field) == app


@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_sabnzbd_client_wired(app, running_containers):
    if not is_enabled(app):
        pytest.skip(f"service '{app}' profile is disabled")
    if switched_off("sabnzbd"):
        pytest.skip("SABnzbd is switched off, so no client is wired (#656)")
    _, _, _, expected_category = ARR_APPS[app]
    clients = _download_clients(app, running_containers)
    matches = [c for c in clients if c["implementation"] == "Sabnzbd"]
    assert len(matches) == 1, (
        f"[{app}] expected exactly one Sabnzbd client, found {len(matches)}"
    )
    client = matches[0]
    assert client["enable"] is True
    _assert_sabnzbd_address(app, client)
    category_field = next(
        f["name"]
        for f in client["fields"]
        if f["name"].endswith("Category") and "Imported" not in f["name"]
    )
    assert _field(client, category_field) == expected_category


def _prowlarr_download_clients(running_containers) -> list[dict]:
    skip_if_not_running("prowlarr", running_containers)
    port = _env("PROWLARR_HTTPS_PORT")
    status, body = container_http(
        container_name("prowlarr"),
        f"https://127.0.0.1:{port}/prowlarr/api/v1/downloadclient",
        headers={"X-Api-Key": _api_key("prowlarr")},
        timeout=TIMEOUT,
    )
    assert status == 200, f"[prowlarr] GET downloadclient failed: {status} {body[:200]}"
    import json

    return json.loads(body)


def test_prowlarr_qbittorrent_client_wired(running_containers):
    """Prowlarr's own Interactive Search grab button needs a download client.

    Independent of the arr apps' own qBittorrent clients (test_wire_
    connections.py wires those separately): this is what Prowlarr itself
    uses.
    """
    if not is_enabled("prowlarr"):
        pytest.skip("service 'prowlarr' profile is disabled")
    if switched_off("qbittorrent"):
        pytest.skip("qBittorrent is switched off, so no client is wired (#656)")
    clients = _prowlarr_download_clients(running_containers)
    matches = [c for c in clients if c["implementation"] == "QBittorrent"]
    assert len(matches) == 1, (
        f"[prowlarr] expected exactly one QBittorrent client, found {len(matches)}"
    )
    client = matches[0]
    assert client["enable"] is True
    assert _field(client, "host") == _env("GLUETUN_SERVICES_IP")
    assert _field(client, "port") == int(_env("QBITTORRENT_HTTPS_PORT"))
    assert _field(client, "useSsl") is True


def test_prowlarr_sabnzbd_client_wired(running_containers):
    if not is_enabled("prowlarr"):
        pytest.skip("service 'prowlarr' profile is disabled")
    if switched_off("sabnzbd"):
        pytest.skip("SABnzbd is switched off, so no client is wired (#656)")
    clients = _prowlarr_download_clients(running_containers)
    matches = [c for c in clients if c["implementation"] == "Sabnzbd"]
    assert len(matches) == 1, (
        f"[prowlarr] expected exactly one Sabnzbd client, found {len(matches)}"
    )
    client = matches[0]
    assert client["enable"] is True
    _assert_sabnzbd_address("prowlarr", client)


def test_prowlarr_flaresolverr_indexer_proxy_wired(running_containers):
    """FlareSolverr is available to select as an Indexer Proxy.

    This only asserts the proxy exists to choose from; Prowlarr never
    assigns it to an indexer automatically (see docs/CONNECTIONS.md), so
    there's nothing further to assert here.
    """
    if not is_enabled("prowlarr"):
        pytest.skip("service 'prowlarr' profile is disabled")
    if not is_enabled("flaresolverr"):
        pytest.skip("service 'flaresolverr' profile is disabled")
    skip_if_not_running("prowlarr", running_containers)
    port = _env("PROWLARR_HTTPS_PORT")
    status, body = container_http(
        container_name("prowlarr"),
        f"https://127.0.0.1:{port}/prowlarr/api/v1/indexerproxy",
        headers={"X-Api-Key": _api_key("prowlarr")},
        timeout=TIMEOUT,
    )
    assert status == 200, f"GET indexerproxy failed: {status} {body[:200]}"
    import json

    proxies = json.loads(body)
    matches = [p for p in proxies if p["implementation"] == "FlareSolverr"]
    assert len(matches) == 1, (
        f"expected exactly one FlareSolverr indexer proxy, found {len(matches)}"
    )
    assert (
        _field(matches[0], "host")
        == f"http://flaresolverr:{_env('FLARESOLVERR_HTTP_PORT')}"
    )

    status, body = container_http(
        container_name("prowlarr"),
        f"https://127.0.0.1:{port}/prowlarr/api/v1/tag",
        headers={"X-Api-Key": _api_key("prowlarr")},
        timeout=TIMEOUT,
    )
    assert status == 200, f"GET tag failed: {status} {body[:200]}"
    tags = json.loads(body)
    flaresolverr_tag = next((t for t in tags if t["label"] == "flaresolverr"), None)
    assert flaresolverr_tag is not None, "no 'flaresolverr' tag exists in Prowlarr"
    assert flaresolverr_tag["id"] in matches[0]["tags"], (
        "FlareSolverr indexer proxy is not tagged 'flaresolverr'"
    )


@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_arr_host_prereqs_wired(app, running_containers):
    """CertificateValidation relaxed and an initial WebUI login exists."""
    if not is_enabled(app):
        pytest.skip(f"service '{app}' profile is disabled")
    skip_if_not_running(app, running_containers)
    scheme, port_var, api_ver, _ = ARR_APPS[app]
    port = _env(port_var)
    status, body = container_http(
        container_name(app),
        f"{scheme}://127.0.0.1:{port}/{app}/api/{api_ver}/config/host",
        headers={"X-Api-Key": _api_key(app)},
        timeout=TIMEOUT,
    )
    assert status == 200, f"[{app}] GET config/host failed: {status} {body[:200]}"
    import json

    host_config = json.loads(body)
    assert host_config["username"] == app
    assert host_config["certificateValidation"] == "disabledForLocalAddresses"


def test_prowlarr_applications_wired(running_containers):
    if not is_enabled("prowlarr"):
        pytest.skip("service 'prowlarr' profile is disabled")
    skip_if_not_running("prowlarr", running_containers)
    port = _env("PROWLARR_HTTPS_PORT")
    status, body = container_http(
        container_name("prowlarr"),
        f"https://127.0.0.1:{port}/prowlarr/api/v1/applications",
        headers={"X-Api-Key": _api_key("prowlarr")},
        timeout=TIMEOUT,
    )
    assert status == 200, f"GET applications failed: {status} {body[:200]}"
    import json

    applications = json.loads(body)
    names = {a["name"] for a in applications}
    # LazyLibrarian/Mylar aren't Servarr apps and have no profile_var in
    # conftest's SERVICES, so their enabled check goes straight to .env.
    expected = {
        name
        for name in PROWLARR_APPLICATIONS
        if ENV.get(f"{name.upper()}_PROFILE", "disabled").lower() == "enabled"
    }
    missing = expected - names
    assert not missing, f"Prowlarr missing applications: {missing}"


def test_prowlarr_indexer_wired(running_containers):
    """Prowlarr ends up with at least one indexer.

    A real bootstrap left Prowlarr with zero indexers because
    wire_prowlarr_apps died on the first application registration under
    `set -e`, taking the indexer (registered after them) down with it.
    """
    if not is_enabled("prowlarr"):
        pytest.skip("service 'prowlarr' profile is disabled")
    skip_if_not_running("prowlarr", running_containers)
    port = _env("PROWLARR_HTTPS_PORT")
    status, body = container_http(
        container_name("prowlarr"),
        f"https://127.0.0.1:{port}/prowlarr/api/v1/indexer",
        headers={"X-Api-Key": _api_key("prowlarr")},
        timeout=TIMEOUT,
    )
    assert status == 200, f"GET indexer failed: {status} {body[:200]}"
    import json

    indexers = json.loads(body)
    assert indexers, "Prowlarr has no indexers at all"


@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_prowlarr_indexers_propagated_to_arr_app(app, running_containers):
    """Prowlarr's indexer actually reached each arr app.

    Registering the Applications in Prowlarr is only half the chain; the
    indexer still has to be pushed into each app. That push silently failed
    in a real bootstrap: Prowlarr had put the indexer into a failure backoff
    (Internet Archive's advancedsearch API intermittently times out), so it
    answered each arr app's capability probe with 429, the app rejected the
    indexer with 400, and nothing retried. The user-visible symptom was "no
    indexers in the arr apps" while Prowlarr itself looked fine, which is
    exactly what this asserts against.
    """
    if not is_enabled(app) or not is_enabled("prowlarr"):
        pytest.skip("service profile is disabled")
    if app == "whisparr":
        pytest.skip(
            "Whisparr's Application entry only syncs indexers matching its "
            "syncCategories (6000-series, adult content only). The seeded "
            "default indexer, Internet Archive, doesn't serve that category "
            "(confirmed live via its own capabilities.categories), so zero "
            "synced indexers is structurally correct here, not a wiring "
            "failure. See wire-connections.sh's sync_prowlarr_indexers()."
        )
    skip_if_not_running(app, running_containers)
    scheme, port_var, api_ver, _ = ARR_APPS[app]
    port = _env(port_var)
    import json
    from datetime import datetime

    prowlarr_port = _env("PROWLARR_HTTPS_PORT")

    # A single point-in-time check raced Internet Archive's own backoff
    # cycling on and off, confirmed live: the same app had indexers on one
    # run and not on the next, and indexerstatus showed a backoff that had
    # only just cleared (or not yet been recorded) at the exact moment of
    # a failing check. wire-connections.sh's own sync_prowlarr_indexers()
    # already budgets ~345s (a backoff-clear wait plus 3 sync attempts)
    # for this same reason; this retries across a comparable window,
    # re-fetching both the indexer list and the backoff state fresh each
    # time rather than trusting either snapshot alone.
    indexers: list = []
    backoff_status = ""
    for attempt in range(4):
        status, body = container_http(
            container_name(app),
            f"{scheme}://127.0.0.1:{port}/{app}/api/{api_ver}/indexer",
            headers={"X-Api-Key": _api_key(app)},
            timeout=TIMEOUT,
        )
        assert status == 200, f"[{app}] GET indexer failed: {status} {body[:200]}"
        indexers = json.loads(body)
        if indexers:
            break

        status, body = container_http(
            container_name("prowlarr"),
            f"https://127.0.0.1:{prowlarr_port}/prowlarr/api/v1/indexerstatus",
            headers={"X-Api-Key": _api_key("prowlarr")},
            timeout=TIMEOUT,
        )
        backoff_status = ""
        if status == 200:
            for entry in json.loads(body):
                disabled_till = entry.get("disabledTill")
                most_recent_failure = entry.get("mostRecentFailure")
                if disabled_till:
                    until = datetime.fromisoformat(disabled_till.replace("Z", "+00:00"))
                    if until > datetime.now(UTC):
                        backoff_status = (
                            f"an active failure backoff until {disabled_till}"
                        )
                        break
                if most_recent_failure:
                    since = datetime.fromisoformat(
                        most_recent_failure.replace("Z", "+00:00")
                    )
                    if (datetime.now(UTC) - since).total_seconds() < 1800:
                        backoff_status = (
                            f"a failure as recently as {most_recent_failure}"
                        )
                        break
        if attempt < 3:
            time.sleep(90)

    if not indexers and backoff_status:
        pytest.skip(
            f"[{app}] has no indexers, but Prowlarr's own indexerstatus "
            f"shows {backoff_status}: Internet Archive's own API, not "
            "this stack's wiring. Re-run once that clears."
        )
    assert indexers, (
        f"[{app}] has no indexers: Prowlarr's Application sync never landed. "
        "Check Prowlarr's log for 429/backoff and the app's log for "
        "'Invalid Request' on POST .../indexer"
    )


def test_wiring_is_idempotent(running_containers):
    """Re-running the script must not create duplicate entries."""
    result = subprocess.run(  # nosec B603 - fixed path, no user input
        [str(SCRIPT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, (
        f"second wire-connections.sh run failed:\nSTDOUT:\n{result.stdout}\n"
        f"STDERR:\n{result.stderr}"
    )
    for app in ARR_APPS:
        if not is_enabled(app):
            continue
        clients = _download_clients(app, running_containers)
        # A client of a switched off service is not wired (#656).
        implementations = [
            impl
            for impl, service in (
                ("QBittorrent", "qbittorrent"),
                ("Sabnzbd", "sabnzbd"),
            )
            if is_enabled(service)
        ]
        for implementation in implementations:
            matches = [c for c in clients if c["implementation"] == implementation]
            assert len(matches) == 1, (
                f"[{app}] expected exactly one {implementation} client after "
                f"re-running, found {len(matches)}"
            )
    # cleanuparr_connection refuses a second entry of the same name.
    if is_enabled("cleanuparr") and "cleanuparr" in running_containers:
        if not switched_off("qbittorrent"):
            assert cleanuparr_connection(
                "configuration/download_client", "clients", "qBittorrent"
            )
        for app, name in CLEANUPARR_ARR_NAMES.items():
            if is_enabled(app):
                assert cleanuparr_connection(f"configuration/{app}", "instances", name)


def _put_download_client(app: str, client: dict) -> tuple[int, str]:
    scheme, port_var, api_ver, _ = ARR_APPS[app]
    return container_http(
        container_name(app),
        f"{scheme}://127.0.0.1:{_env(port_var)}/{app}/api/{api_ver}"
        f"/downloadclient/{client['id']}",
        headers={"X-Api-Key": _api_key(app), "Content-Type": "application/json"},
        method="PUT",
        data=json.dumps(client),
        timeout=60,
    )


def _with_address(client: dict, port: int, use_ssl: bool) -> dict:
    client = json.loads(json.dumps(client))
    for f in client["fields"]:
        if f["name"] == "port":
            f["value"] = port
        elif f["name"] == "useSsl":
            f["value"] = use_ssl
    return client


def test_sabnzbd_client_on_its_https_port_is_kept(running_containers):
    """A working client on SABnzbd's HTTPS port is not moved (#300).

    The script used to move it to the HTTP port with useSsl still on, which
    the app's save time test rejects, so every run warned and the summary
    listed the app as having no download client. Sonarr's client is moved to
    the HTTPS port here, the script is run again, and the client is put back
    on the HTTP port afterwards whatever happened.
    """
    app = "sonarr"
    if not is_enabled(app) or not is_enabled("sabnzbd"):
        pytest.skip("sonarr or sabnzbd profile is disabled")
    skip_if_not_running("sabnzbd", running_containers)
    (original,) = [
        c
        for c in _download_clients(app, running_containers)
        if c["implementation"] == "Sabnzbd"
    ]
    https_port = int(_env("SABNZBD_HTTPS_PORT"))
    try:
        status, body = _put_download_client(
            app, _with_address(original, https_port, True)
        )
        assert status in (200, 202), (
            f"[{app}] SABnzbd on its HTTPS port was refused: {status} {body[:300]}"
        )
        result = subprocess.run(  # nosec B603 - fixed path, no user input
            [str(SCRIPT)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=900,
        )
        assert result.returncode == 0, (
            f"wire-connections.sh failed:\nSTDOUT:\n{result.stdout}\n"
            f"STDERR:\n{result.stderr}"
        )
        assert f"[{app}] SABnzbd download client already exists, skipping." in (
            result.stdout
        ), result.stdout
        assert f"[{app}] WARNING" not in result.stdout, result.stdout
        (client,) = [
            c
            for c in _download_clients(app, running_containers)
            if c["implementation"] == "Sabnzbd"
        ]
        assert (_field(client, "port"), _field(client, "useSsl")) == (
            https_port,
            True,
        )
    finally:
        status, body = _put_download_client(app, original)
        assert status in (200, 202), (
            f"[{app}] could not put SABnzbd back: {status} {body[:300]}"
        )


# ---------------------------------------------------------------------------
# Jellyfin connections
#
# Without these nothing tells Jellyfin to rescan after an import, so a
# finished download stays invisible until Jellyfin's own scheduled scan. The
# connection is an *arr "Connection" of type MediaBrowser, which is their name
# for Emby/Jellyfin.
#
# All of these are wiring_readonly: they read the connection back and exercise
# the app's own Test action, which reports reachability without writing
# anything. Nothing here restarts a container or creates persistent state, so
# unlike the rest of this module they are cheap and stable enough for CI.
# ---------------------------------------------------------------------------


def _notifications(app: str, running_containers: dict) -> list[dict]:
    skip_if_not_running(app, running_containers)
    scheme, port_var, api_ver, _ = ARR_APPS[app]
    status, body = container_http(
        container_name(app),
        f"{scheme}://127.0.0.1:{_env(port_var)}/{app}/api/{api_ver}/notification",
        headers={"X-Api-Key": _api_key(app)},
        timeout=TIMEOUT,
    )
    assert status == 200, f"[{app}] GET notification failed: {status} {body[:200]}"
    return json.loads(body)


def _supports_jellyfin(app: str, running_containers: dict) -> bool:
    """Whether the app offers a MediaBrowser implementation at all."""
    skip_if_not_running(app, running_containers)
    scheme, port_var, api_ver, _ = ARR_APPS[app]
    status, body = container_http(
        container_name(app),
        f"{scheme}://127.0.0.1:{_env(port_var)}/{app}/api/{api_ver}/notification/schema",
        headers={"X-Api-Key": _api_key(app)},
        timeout=TIMEOUT,
    )
    assert status == 200, f"[{app}] GET notification/schema failed: {status}"
    return any(s.get("implementation") == "MediaBrowser" for s in json.loads(body))


def _jellyfin_connection(app: str, running_containers: dict) -> dict | None:
    matches = [
        n
        for n in _notifications(app, running_containers)
        if n["implementation"] == "MediaBrowser"
    ]
    assert len(matches) <= 1, f"[{app}] expected at most one Jellyfin connection"
    return matches[0] if matches else None


@pytest.mark.wiring_readonly
@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_jellyfin_connection_matches_what_the_app_supports(app, running_containers):
    """Wired exactly when the app offers MediaBrowser, and not otherwise.

    Written as an equivalence rather than a hardcoded app list so it stays
    correct if upstream adds or drops support (Readarr, before it left the
    stack, did not offer it).
    """
    if not is_enabled(app):
        pytest.skip(f"service '{app}' profile is disabled")
    if not is_enabled("jellyfin"):
        pytest.skip("jellyfin profile is disabled")
    supported = _supports_jellyfin(app, running_containers)
    wired = _jellyfin_connection(app, running_containers) is not None
    assert wired == supported, (
        f"[{app}] supports MediaBrowser={supported} but wired={wired}"
    )


@pytest.mark.wiring_readonly
@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_jellyfin_connection_points_at_a_reachable_jellyfin(app, running_containers):
    """Jellyfin is on the media network and the *arr apps are not, so the
    connection has to reach the port Jellyfin publishes on the host. The
    address is probed at wiring time rather than assumed, so assert the
    result is usable.

    In the nested runner, also that it is LAN_IP, which tests/ci-suite.sh sets to the runner's own
    address. wire-connections.sh falls back to host.containers.internal,
    which from inside the runner can name the machine running it, so a
    Jellyfin published there by a stack outside this one would answer the
    probe and every check below would pass against the wrong stack. CI did
    exactly that while its runner also ran a stack of its own."""
    if not is_enabled(app) or not is_enabled("jellyfin"):
        pytest.skip("app or jellyfin profile is disabled")
    connection = _jellyfin_connection(app, running_containers)
    if connection is None:
        pytest.skip(f"{app} does not support Jellyfin connections")

    host = _field(connection, "host")
    port = _field(connection, "port")
    assert host, f"[{app}] Jellyfin connection has no host"
    # Only in the nested runner, where tests/ci-suite.sh sets LAN_IP: run
    # directly against a deployment, host.containers.internal is a legitimate
    # answer while .env still carries the placeholder LAN_IP.
    if os.environ.get("NESTED_RUNNER") == "1":
        assert host == _env("LAN_IP"), (
            f"[{app}] Jellyfin connection points at {host}, not at this stack's "
            f"own LAN_IP {_env('LAN_IP')}, so it may reach a Jellyfin outside "
            "the stack under test"
        )
    assert port == int(_env("JELLYFIN_HTTP_PORT"))
    assert _field(connection, "urlBase") == _env("JELLYFIN_BASE_URL")
    assert _field(connection, "updateLibrary") is True, (
        f"[{app}] updateLibrary is off, so Jellyfin would never be told to rescan"
    )

    status, _ = container_http(
        container_name(app),
        f"http://{host}:{port}{_env('JELLYFIN_BASE_URL')}/System/Info/Public",
        timeout=TIMEOUT,
    )
    assert status == 200, (
        f"[{app}] Jellyfin is not reachable at {host}:{port} from inside the container"
    )


@pytest.mark.wiring_readonly
@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_jellyfin_connection_has_library_update_triggers(app, running_containers):
    """A connection with no triggers is wired and useless.

    The apps do not agree on the names: Sonarr and Radarr have onDownload,
    Lidarr has onReleaseImport instead, and newer versions add
    onImportComplete. Require at least one of them plus the rename trigger.
    """
    if not is_enabled(app) or not is_enabled("jellyfin"):
        pytest.skip("app or jellyfin profile is disabled")
    connection = _jellyfin_connection(app, running_containers)
    if connection is None:
        pytest.skip(f"{app} does not support Jellyfin connections")

    import_triggers = ("onDownload", "onImportComplete", "onReleaseImport")
    enabled = [t for t in import_triggers if connection.get(t)]
    assert enabled, (
        f"[{app}] no import trigger enabled ({import_triggers}); Jellyfin would "
        "never be told about a finished download"
    )
    assert connection.get("onUpgrade"), f"[{app}] onUpgrade is off"
    assert connection.get("onRename"), f"[{app}] onRename is off"


@pytest.mark.wiring_readonly
@pytest.mark.parametrize("app", sorted(ARR_APPS))
def test_jellyfin_connection_passes_the_apps_own_test(app, running_containers):
    """The check the Test button in the UI performs.

    Asserting the row exists only proves something was written; this proves
    the app can actually talk to Jellyfin with the key and address it stored.
    """
    if not is_enabled(app) or not is_enabled("jellyfin"):
        pytest.skip("app or jellyfin profile is disabled")
    connection = _jellyfin_connection(app, running_containers)
    if connection is None:
        pytest.skip(f"{app} does not support Jellyfin connections")

    scheme, port_var, api_ver, _ = ARR_APPS[app]
    status, body = container_http(
        container_name(app),
        f"{scheme}://127.0.0.1:{_env(port_var)}/{app}/api/{api_ver}/notification/test",
        headers={"X-Api-Key": _api_key(app), "Content-Type": "application/json"},
        method="POST",
        data=json.dumps(connection),
        timeout=60,
    )
    assert status in (200, 202), (
        f"[{app}] Jellyfin connection failed its own Test: {status} {body[:300]}"
    )


# ---------------------------------------------------------------------------
# qBittorrent reverse proxy trust
#
# wire-connections.sh turns qBittorrent's reverse proxy support on with
# nginx's services address as the only trusted proxy, so the client address
# its login ban and its log see is the browser's rather than nginx's. Read
# back over its own API, so this is wiring_readonly too.
# ---------------------------------------------------------------------------


@pytest.mark.wiring_readonly
def test_qbittorrent_trusts_only_nginx(running_containers):
    """Reverse proxy support is on, and nginx is the one proxy it trusts."""
    if not is_enabled("qbittorrent"):
        pytest.skip("qbittorrent profile is disabled")
    skip_if_not_running("qbittorrent", running_containers)

    preferences = qbittorrent_preferences(TIMEOUT)
    assert preferences.get("web_ui_reverse_proxy_enabled") is True, (
        "qBittorrent's reverse proxy support is off, so it sees every client as nginx"
    )
    assert preferences.get("web_ui_reverse_proxies_list") == _env(
        "NGINX_SERVICES_IP"
    ), (
        f"qBittorrent trusts {preferences.get('web_ui_reverse_proxies_list')!r}, "
        f"not nginx alone ({_env('NGINX_SERVICES_IP')})"
    )


# ---------------------------------------------------------------------------
# qBittorrent's login
#
# Every client logs in. Readarr's address was the one exception (#411) until
# Readarr left the stack (#545). nginx overwrites X-Forwarded-For, so no
# browser can claim another address through it. Read only, so wiring_readonly.
# ---------------------------------------------------------------------------


def _skip_unless_qbittorrent(running_containers) -> None:
    if not is_enabled("qbittorrent"):
        pytest.skip("qbittorrent profile is disabled")
    skip_if_not_running("qbittorrent", running_containers)


def _qbittorrent_version_url() -> str:
    """An endpoint qBittorrent answers 403 to without a session."""
    return (
        f"https://{_env('GLUETUN_SERVICES_IP')}:{_env('QBITTORRENT_HTTPS_PORT')}"
        "/api/v2/app/version"
    )


@pytest.mark.wiring_readonly
def test_qbittorrent_lets_nothing_in_without_a_login(running_containers):
    """No subnet skips the login, and neither does localhost."""
    _skip_unless_qbittorrent(running_containers)
    preferences = qbittorrent_preferences(TIMEOUT)

    assert preferences.get("bypass_auth_subnet_whitelist_enabled") is False, (
        "qBittorrent lets "
        f"{preferences.get('bypass_auth_subnet_whitelist')!r} in without a login"
    )
    assert preferences.get("bypass_local_auth") is False, (
        "qBittorrent lets localhost in without a login"
    )


@pytest.mark.wiring_readonly
def test_services_containers_need_a_login(running_containers):
    """Every Servarr app on services gets 403 from qBittorrent without a session."""
    _skip_unless_qbittorrent(running_containers)
    apps = [
        app
        for app in ("sonarr", "radarr", "lidarr", "whisparr", "prowlarr")
        if is_enabled(app) and app in running_containers
    ]
    if not apps:
        pytest.skip("no Servarr app is running")
    for app in apps:
        status, body = container_http(
            container_name(app), _qbittorrent_version_url(), timeout=TIMEOUT
        )
        assert status == 403, (
            f"qBittorrent let {app} in without a login: {status} {body[:200]}"
        )


@pytest.mark.wiring_readonly
@pytest.mark.parametrize("claimed", [None, "GLUETUN_SERVICES_IP", "NGINX_SERVICES_IP"])
def test_nginx_does_not_let_a_browser_claim_an_address(claimed, running_containers):
    """Through nginx, with no session, qBittorrent answers 403 whatever the header.

    nginx sets X-Forwarded-For to the real client rather than appending to the
    one the browser sent, so a browser claiming gluetun's address, or nginx's,
    is still a browser.
    """
    _skip_unless_qbittorrent(running_containers)
    skip_if_not_running("nginx", running_containers)
    headers = {}
    if claimed:
        headers["X-Forwarded-For"] = _env(claimed)
    response = requests.get(
        f"{base_url(https=True)}/qbittorrent/api/v2/app/version",
        headers=headers,
        verify=False,  # nosec B501 - the stack's own self-signed certificate
        timeout=TIMEOUT,
    )
    assert response.status_code == 403, (
        f"X-Forwarded-For {headers.get('X-Forwarded-For')!r} through nginx got "
        f"{response.status_code} {response.text[:200]!r}"
    )


# ---------------------------------------------------------------------------
# Cleanuparr (#398)
# ---------------------------------------------------------------------------


def _skip_unless_cleanuparr(running_containers) -> None:
    if not is_enabled("cleanuparr"):
        pytest.skip("cleanuparr profile is disabled")
    skip_if_not_running("cleanuparr", running_containers)


@pytest.mark.wiring_readonly
def test_cleanuparr_key_is_saved(running_containers):
    """The key wire-connections.sh saved is the one Cleanuparr accepts."""
    _skip_unless_cleanuparr(running_containers)
    status, body = cleanuparr_api("account")
    assert status == 200, f"Cleanuparr refused the saved key: {status} {body[:200]}"


@pytest.mark.wiring_readonly
def test_cleanuparr_accepts_the_stacks_certificate(running_containers):
    _skip_unless_cleanuparr(running_containers)
    status, body = cleanuparr_api("configuration/general")
    assert status == 200, f"GET configuration/general failed: {status} {body[:200]}"
    general = json.loads(body)
    assert general["httpCertificateValidation"] == "DisabledForLocalAddresses"


@pytest.mark.wiring_readonly
def test_cleanuparr_qbittorrent_passes_its_own_test(running_containers):
    """Logged in, on gluetun's services address, with the password it stores."""
    _skip_unless_cleanuparr(running_containers)
    if switched_off("qbittorrent"):
        pytest.skip("qBittorrent is switched off, so no client is wired (#656)")
    client = cleanuparr_connection(
        "configuration/download_client", "clients", "qBittorrent"
    )
    assert client is not None, "Cleanuparr has no qBittorrent download client"
    host = f"https://{_env('GLUETUN_SERVICES_IP')}:{_env('QBITTORRENT_HTTPS_PORT')}"
    assert client["host"].rstrip("/") == host
    assert client["username"] == "qbittorrent"
    status, body = cleanuparr_qbittorrent_test(client)
    assert status == 200, f"Cleanuparr cannot reach qBittorrent: {status} {body[:300]}"


@pytest.mark.wiring_readonly
@pytest.mark.parametrize("app", sorted(CLEANUPARR_ARR_NAMES))
def test_cleanuparr_arr_instance_passes_its_own_test(app, running_containers):
    """One instance per enabled arr app, reaching it with the key it stores."""
    _skip_unless_cleanuparr(running_containers)
    if not is_enabled(app):
        pytest.skip(f"{app} profile is disabled")
    skip_if_not_running(app, running_containers)
    instance = cleanuparr_connection(
        f"configuration/{app}", "instances", CLEANUPARR_ARR_NAMES[app]
    )
    assert instance is not None, f"Cleanuparr has no {app} instance"
    status, body = cleanuparr_instance_test(app, instance)
    assert status == 200, f"Cleanuparr cannot reach {app}: {status} {body[:300]}"


@pytest.mark.wiring_readonly
def test_cleanuparr_queue_cleaner_strikes_the_excluded_types(running_containers):
    """Three strikes on a failed import naming an excluded extension, and on an
    errored download (#654).

    The stalled and metadata strikes stay at Cleanuparr's defaults, which are
    off, and so does the Malware Blocker: qBittorrent's excluded file names
    already keep those files off disk.
    """
    _skip_unless_cleanuparr(running_containers)
    status, body = cleanuparr_api("configuration/queue_cleaner")
    assert status == 200, (
        f"GET configuration/queue_cleaner failed: {status} {body[:200]}"
    )
    queue_cleaner = json.loads(body)
    failed_import = queue_cleaner["failedImport"]

    assert queue_cleaner["enabled"] is True
    assert failed_import["maxStrikes"] >= 3
    assert failed_import["patternMode"] == "Include"
    assert set(cleanuparr_failed_import_patterns()) <= set(failed_import["patterns"])
    assert queue_cleaner["downloadingMetadataMaxStrikes"] == 0
    # Errored downloads are struck, so a torrent stopped by a write error is
    # resumed (#654).
    assert queue_cleaner["errored"]["maxStrikes"] >= 3

    status, body = cleanuparr_api("configuration/malware_blocker")
    assert status == 200, (
        f"GET configuration/malware_blocker failed: {status} {body[:200]}"
    )
    assert json.loads(body)["enabled"] is False


# Jellyfin's plugin repository and Kodi Sync Queue (#527).
JELLYFIN_PLUGIN_REPOSITORY = "https://repo.jellyfin.org/files/plugin/manifest.json"
KODI_SYNC_QUEUE = "771e19d653854cafb35c28a0e865cf63"  # pragma: allowlist secret


def _jellyfin_api(path: str, running_containers: dict) -> list:
    """GET a Jellyfin API path as the key wire-connections.sh saved."""
    if not is_enabled("jellyfin"):
        pytest.skip("jellyfin profile is disabled")
    skip_if_not_running("jellyfin", running_containers)
    key = read_secret("jellyfin", "api_key.txt") or ""
    base = ENV.get("JELLYFIN_BASE_URL", "/jellyfin")
    status, body = container_http(
        container_name("jellyfin"),
        f"http://127.0.0.1:8096{base}/{path}",
        headers={"Authorization": f'MediaBrowser Token="{key}"'},
        timeout=TIMEOUT,
    )
    assert status == 200, f"[jellyfin] GET {path} failed: {status} {body[:200]}"
    return json.loads(body)


@pytest.mark.wiring_readonly
def test_jellyfin_has_the_official_plugin_repository(running_containers):
    """A migrated instance can have none, which empties the plugin catalog."""
    repositories = _jellyfin_api("Repositories", running_containers)
    official = [r for r in repositories if r["Url"] == JELLYFIN_PLUGIN_REPOSITORY]
    assert official, f"no {JELLYFIN_PLUGIN_REPOSITORY} in {repositories}"
    assert all(r["Enabled"] for r in official)
    assert all(r["Url"] == r["Url"].strip() for r in repositories)


@pytest.mark.wiring_readonly
def test_jellyfin_kodi_sync_queue_is_active(running_containers):
    """The Jellyfin for Kodi add-on asks it at start for what changed.

    Installing it needs the official repository, so a stack whose Jellyfin
    cannot reach it is skipped rather than failed; the shell tests cover the
    install itself.
    """
    plugins = _jellyfin_api("Plugins", running_containers)
    installed = any(
        p["Id"].replace("-", "").lower() == KODI_SYNC_QUEUE for p in plugins
    )
    if not installed:
        reach, _ = container_http(
            container_name("jellyfin"),
            JELLYFIN_PLUGIN_REPOSITORY,
            extra_args=["-o", "/dev/null"],
            timeout=TIMEOUT,
        )
        if reach != 200:
            pytest.skip(f"Jellyfin cannot reach {JELLYFIN_PLUGIN_REPOSITORY} ({reach})")
    statuses = [
        p["Status"]
        for p in plugins
        if p["Id"].replace("-", "").lower() == KODI_SYNC_QUEUE
    ]
    assert "Active" in statuses, f"Kodi Sync Queue is {statuses or 'not installed'}"


@pytest.mark.wiring_readonly
def test_jellyfin_libraries_write_no_metadata(running_containers):
    """The Servarr apps are the only NFO writers (#528): every library has an
    empty saver list (not null, which falls back to the Nfo saver) and saves
    no artwork into the media folders."""
    libraries = _jellyfin_api("Library/VirtualFolders", running_containers)
    assert isinstance(libraries, list), (
        f"[jellyfin] VirtualFolders is not a list: {str(libraries)[:200]}"
    )
    # A library listed without options is one the wiring leaves alone.
    writing = [
        library["Name"]
        for library in libraries
        if isinstance(options := library.get("LibraryOptions"), dict)
        and (
            options.get("MetadataSavers") != []
            or options.get("SaveLocalMetadata") is not False
        )
    ]
    assert not writing, f"libraries that still write metadata: {writing}"
