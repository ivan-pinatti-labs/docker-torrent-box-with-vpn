"""Port reachability: TCP connect, HTTP→HTTPS redirect, nginx proxy path checks.

Architecture note: app services are not exposed directly on the host unless
explicitly published. Servarr services are proxied through nginx whether they
run directly on app networks or through Gluetun route overrides.
"""

import socket
import subprocess  # nosec B404 - podman CLI, see _reload_nginx
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree  # nosec B405 - parses this checkout's own config.xml

import pytest
import requests
import urllib3

from conftest import (
    ENV,
    REPO_ROOT,
    SERVICES,
    container_http,
    container_name,
    env,
    is_enabled,
    nginx_map,
    port,
    skip_if_not_running,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

pytestmark = pytest.mark.connectivity

HOST = env("DOMAIN", "localhost")
CONNECT_TIMEOUT = 5
NGINX_HTTPS_PORT = int(env("NGINX_HTTPS_PORT", "443"))


def tcp_connect(host: str, p: int, timeout: float = CONNECT_TIMEOUT) -> bool:
    try:
        with socket.create_connection((host, p), timeout=timeout):
            return True
    except OSError:
        return False


# Services with ports exposed directly on the host.
DIRECT_PORT_SERVICES = ["jellyfin"]

# Enabled services that should have a proxy path through nginx.
PROXY_SERVICES = [name for name, cfg in SERVICES.items() if cfg.get("proxy_path")]


@pytest.mark.parametrize("service_name", DIRECT_PORT_SERVICES)
def test_http_port_reachable(service_name, running_containers):
    """Direct HTTP port check, only for services not in the VPN network namespace."""
    if not is_enabled(service_name):
        pytest.skip(f"{service_name} profile is disabled")
    skip_if_not_running(service_name, running_containers)
    p = port(service_name, "http")
    if not p:
        pytest.skip(f"{service_name} has no HTTP port configured")
    assert tcp_connect(HOST, p), (
        f"TCP connect to {HOST}:{p} ({service_name} HTTP) failed"
    )


@pytest.mark.parametrize("service_name", DIRECT_PORT_SERVICES)
def test_https_port_reachable(service_name, running_containers):
    """Direct HTTPS port check, only for services not in the VPN network namespace."""
    if not is_enabled(service_name):
        pytest.skip(f"{service_name} profile is disabled")
    skip_if_not_running(service_name, running_containers)
    p = port(service_name, "https")
    if not p:
        pytest.skip(f"{service_name} has no HTTPS port configured")
    assert tcp_connect(HOST, p), (
        f"TCP connect to {HOST}:{p} ({service_name} HTTPS) failed"
    )


@pytest.mark.parametrize("service_name", PROXY_SERVICES)
def test_service_reachable_via_proxy(service_name, running_containers):
    """Proxied services must respond through the nginx reverse proxy.

    A 502/503/504 means nginx is up but the backend is unreachable; anything
    else (200, 301, 302, 401, 403) means the service is running and nginx can
    reach it.
    """
    if not is_enabled(service_name):
        pytest.skip(f"{service_name} profile is disabled")
    skip_if_not_running(service_name, running_containers)
    skip_if_not_running("nginx", running_containers)
    if not tcp_connect(HOST, NGINX_HTTPS_PORT):
        pytest.skip("nginx HTTPS port is not reachable")

    proxy_path = SERVICES[service_name].get("proxy_path", f"/{service_name}")
    url = f"https://{HOST}:{NGINX_HTTPS_PORT}{proxy_path}/"
    try:
        resp = requests.get(
            url, allow_redirects=True, verify=False, timeout=CONNECT_TIMEOUT
        )
    except requests.exceptions.ReadTimeout:
        pytest.skip(
            f"{service_name} proxy path {proxy_path} timed out (service may be busy)"
        )
    assert resp.status_code not in (502, 503, 504), (
        f"{service_name} backend unreachable via nginx proxy {url}: "
        f"HTTP {resp.status_code}"
    )


def test_nginx_http_to_https_redirect(running_containers):
    """Port 80 must redirect to HTTPS."""
    skip_if_not_running("nginx", running_containers)
    p = int(env("NGINX_HTTP_PORT", "80"))
    if not tcp_connect(HOST, p):
        pytest.skip(f"Nginx HTTP port {p} is not reachable")
    resp = requests.get(
        f"http://{HOST}:{p}/",
        allow_redirects=False,
        timeout=CONNECT_TIMEOUT,
        verify=False,
    )
    assert resp.status_code in (301, 302), (
        f"Expected redirect from HTTP port {p}, got {resp.status_code}"
    )
    location = resp.headers.get("Location", "")
    assert location.startswith("https://"), (
        f"Redirect location '{location}' does not point to HTTPS"
    )


def test_nginx_https_reachable(running_containers):
    """HTTPS port must accept TCP connections."""
    skip_if_not_running("nginx", running_containers)
    assert tcp_connect(HOST, NGINX_HTTPS_PORT), (
        f"TCP connect to {HOST}:{NGINX_HTTPS_PORT} (nginx HTTPS) failed"
    )


def test_jellyfin_proxy_domain_reachable(running_containers):
    """Optional Jellyfin domain virtual host must reach the backend when enabled."""
    if not is_enabled("jellyfin"):
        pytest.skip("jellyfin profile is disabled")
    proxy_domain = env("JELLYFIN_PROXY_DOMAIN", "jellyfin.invalid")
    if proxy_domain in ("", "jellyfin.invalid"):
        pytest.skip("JELLYFIN_PROXY_DOMAIN is not configured")
    skip_if_not_running("jellyfin", running_containers)
    skip_if_not_running("nginx", running_containers)
    if not tcp_connect(HOST, NGINX_HTTPS_PORT):
        pytest.skip("nginx HTTPS port is not reachable")

    url = f"https://{HOST}:{NGINX_HTTPS_PORT}/"
    resp = requests.get(
        url,
        headers={"Host": proxy_domain},
        allow_redirects=True,
        verify=False,
        timeout=CONNECT_TIMEOUT,
    )
    assert resp.status_code not in (502, 503, 504), (
        f"jellyfin domain backend unreachable via nginx proxy {proxy_domain}: "
        f"HTTP {resp.status_code}"
    )


def test_jellyfin_serves_its_web_root(running_containers):
    """The API docs stylesheet comes from the web root ASPNETCORE_WEBROOT names.

    It returns 404 when Jellyfin looks for its web root under the s6 service
    directory instead (#538).
    """
    if not is_enabled("jellyfin"):
        pytest.skip("jellyfin profile is disabled")
    skip_if_not_running("jellyfin", running_containers)

    # The BaseUrl Jellyfin serves under is the one persisted in its
    # network.xml, which can differ from .env in either direction (an empty
    # one from before JELLYFIN_BASE_URL existed survives a restart, and so
    # does /jellyfin after .env moves to root access without
    # `make configure_jellyfin_network`), so try the configured prefix, the
    # default and the root. Under the wrong prefix the stylesheet answers 404
    # or 302, never 200.
    # ENV rather than env(): an empty JELLYFIN_BASE_URL (root access, see
    # .env.example) is a real setting, and env() would replace it.
    configured = ENV.get("JELLYFIN_BASE_URL", "/jellyfin")
    statuses = {}
    for base in dict.fromkeys([configured, "/jellyfin", ""]):
        status, _ = container_http(
            container_name("jellyfin"),
            f"http://127.0.0.1:8096{base}/api-docs/swagger/custom.css",
        )
        statuses[base or "/"] = status
    assert 200 in statuses.values(), (
        f"Jellyfin API docs stylesheet not served, HTTP status by prefix: {statuses}"
    )


# The Servarr apps behind nginx, each trusting nginx's addresses through
# <APP>__SERVER__TRUSTEDNETWORKS (docker-compose-servarr.yml).
SERVARR_APPS = ["lidarr", "prowlarr", "radarr", "sonarr", "whisparr"]


def _requires_forms_login(service_name: str) -> bool:
    """Whether the app sends an anonymous request to its login page.

    Read from the app's own config.xml, which every config.xml.example seeds as
    Forms with authentication Enabled. Any other combination (no login, Basic,
    or DisabledForLocalAddresses, where nginx's private address counts as
    local) can legitimately answer without a redirect.
    """
    path = REPO_ROOT / "configs" / service_name / "config" / "config.xml"
    if not path.exists():
        return False
    root = ElementTree.parse(path).getroot()  # nosec B314 - this checkout's own file
    return (root.findtext("AuthenticationMethod") or "").lower() == "forms" and (
        root.findtext("AuthenticationRequired") or ""
    ).lower() == "enabled"


@pytest.mark.parametrize("service_name", SERVARR_APPS)
def test_servarr_redirect_keeps_the_original_scheme_and_port(
    service_name, running_containers
):
    """A Servarr app's own redirect must lead back to nginx as the browser saw it.

    Since Sonarr 4.0.20 the Servarr apps read X-Forwarded-Proto and -Host only
    from a trusted network. Without nginx in that list they answered the
    unauthenticated /<app>/ with `http://localhost/<app>/login`, which drops
    both https and nginx's port, so a browser on any port but 80 never reached
    the login page. An absolute redirect has to name nginx's own scheme and
    host:port; a relative one is fine as it stands.
    """
    if not is_enabled(service_name):
        pytest.skip(f"{service_name} profile is disabled")
    skip_if_not_running(service_name, running_containers)
    skip_if_not_running("nginx", running_containers)
    if not tcp_connect(HOST, NGINX_HTTPS_PORT):
        pytest.skip("nginx HTTPS port is not reachable")

    proxy_path = SERVICES[service_name].get("proxy_path", f"/{service_name}")
    resp = requests.get(
        f"https://{HOST}:{NGINX_HTTPS_PORT}{proxy_path}/",
        allow_redirects=False,
        verify=False,
        timeout=CONNECT_TIMEOUT,
    )
    if _requires_forms_login(service_name):
        assert resp.is_redirect, (
            f"{service_name} requires a login but answered {resp.status_code}, "
            "not a redirect to its login page"
        )
    elif not resp.is_redirect:
        pytest.skip(f"{service_name} does not require a forms login here")
    # requests leaves the default port out of Host, and nginx forwards Host as
    # it arrived, so on 443 the app sees, and names, the bare host.
    expected = HOST if NGINX_HTTPS_PORT == 443 else f"{HOST}:{NGINX_HTTPS_PORT}"
    location = urlsplit(resp.headers["Location"])
    if location.scheme or location.netloc:
        assert (location.scheme, location.netloc) == ("https", expected), (
            f"{service_name} redirected to {resp.headers['Location']}, not back to "
            f"https://{expected}: it is not trusting nginx's forwarded headers"
        )


# ---------------------------------------------------------------------------
# Error pages for an app that is switched off or not answering (#415)
# ---------------------------------------------------------------------------

NGINX_GENERATED = REPO_ROOT / "configs/nginx/generated"


def _nginx(path: str, method: str = "GET", headers=None) -> requests.Response:
    return requests.request(
        method,
        f"https://{HOST}:{NGINX_HTTPS_PORT}{path}",
        headers=headers,
        allow_redirects=False,
        verify=False,  # nosec B501 - the stack's own self-signed certificate
        timeout=CONNECT_TIMEOUT,
    )


def _reload_nginx() -> None:
    subprocess.run(  # nosec B603 B607 - fixed arguments, no user input
        ["podman", "exec", container_name("nginx"), "nginx", "-s", "reload"],
        check=True,
        capture_output=True,
        timeout=30,
    )
    # A reload starts new workers and lets the old ones finish; give them a
    # moment, so the next request is answered with the new configuration.
    time.sleep(2)


def test_nginx_hides_its_version(running_containers):
    skip_if_not_running("nginx", running_containers)
    response = _nginx("/stub_status")
    assert response.headers.get("Server") == "nginx"


def test_make_start_wrote_the_disabled_apps(running_containers):
    """`make start` lists every path of the template, each 0 or 1."""
    skip_if_not_running("nginx", running_containers)
    listing = (NGINX_GENERATED / "disabled-apps.conf").read_text()
    entries = [line for line in listing.splitlines() if line and line[0] != "#"]
    assert entries[0] in ("default 0;", "default 1;")
    assert any(line.startswith("~^/nzbhydra2(") for line in entries)
    assert all(line.endswith((" 0;", " 1;")) for line in entries)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_nginx_names_a_disabled_app(method, running_containers):
    """A path whose app is switched off answers 503 with a page saying so.

    CI enables every app nginx proxies, so this adds a disabled path of its
    own beside the list `make start` writes, a path no app serves and no other
    test asks for, reloads nginx, and takes the probe out again afterwards. A
    POST, such as a login form, gets the same page. Each case has a probe of
    its own, since pytest-xdist can run them at once.
    """
    skip_if_not_running("nginx", running_containers)
    name = f"_disabled_probe_{method.lower()}"
    probe = NGINX_GENERATED / f"zz-test{name}.conf"
    probe.write_text(f"~^/{name}(?:[/?]|$) 1;\n")
    try:
        _reload_nginx()
        response = _nginx(f"/{name}/login", method)
    finally:
        probe.unlink()
        _reload_nginx()

    assert response.status_code == 503
    # The probe matches no app of its own, so the page names Homepage's.
    assert "<h1>Homepage is disabled</h1>" in response.text
    assert "<code>HOMEPAGE_PROFILE=enabled</code>" in response.text


APP_PROXY_DOMAIN = env("APP_PROXY_DOMAIN", "invalid")
APP_HOST_NAMES = {
    host.replace("${APP_PROXY_DOMAIN}", APP_PROXY_DOMAIN): path
    for host, path in nginx_map("app_proxy_path").items()
    if host != "default"
}


@pytest.mark.parametrize("host", sorted(APP_HOST_NAMES))
def test_nginx_sends_an_app_host_name_to_its_path(host, running_containers):
    """<app>.${APP_PROXY_DOMAIN}/ answers 302 to the app's path (#413).

    Sent as a Host header to nginx's own address, so nothing has to resolve
    it. Ahead of the disabled check, so it holds whichever apps are enabled.
    """
    if APP_PROXY_DOMAIN in ("", "invalid"):
        pytest.skip("APP_PROXY_DOMAIN is not configured")
    skip_if_not_running("nginx", running_containers)
    response = _nginx("/", headers={"Host": f"{host}:{NGINX_HTTPS_PORT}"})
    assert response.status_code == 302
    assert response.headers["Location"] == (
        f"https://{host}:{NGINX_HTTPS_PORT}{APP_HOST_NAMES[host]}"
    )


def test_nginx_proxies_the_korsync_host_name_to_korsync(running_containers):
    """korsync.${APP_PROXY_DOMAIN} is KOReader Sync's server address (#418).

    KOReader calls its paths under that address and follows no redirect, so
    they answer from korsync itself, and the path address keeps working.
    """
    if APP_PROXY_DOMAIN in ("", "invalid"):
        pytest.skip("APP_PROXY_DOMAIN is not configured")
    if env("KORSYNC_PROFILE", "disabled").lower() != "enabled":
        pytest.skip("korsync profile is disabled")
    skip_if_not_running("korsync", running_containers)
    skip_if_not_running("nginx", running_containers)
    host = {"Host": f"korsync.{APP_PROXY_DOMAIN}:{NGINX_HTTPS_PORT}"}
    assert _nginx("/health", headers=host).status_code == 200
    # A login with no credentials gets korsync's answer, the same as through
    # the path address, not a redirect to Homepage.
    auth = _nginx("/users/auth", headers=host)
    assert auth.status_code != 302
    assert auth.status_code == _nginx("/korsync/users/auth").status_code
    assert _nginx("/korsync/health").status_code == 200


def test_nginx_leaves_the_shared_host_name_on_homepage(running_containers):
    skip_if_not_running("nginx", running_containers)
    response = _nginx("/")
    location = response.headers.get("Location", "")
    assert not location.endswith(tuple(APP_HOST_NAMES.values())), location
    # Homepage answers it, unless `make start` listed Homepage as disabled.
    listing = (NGINX_GENERATED / "disabled-apps.conf").read_text()
    if "default 0;" in listing.splitlines():
        assert response.status_code not in (502, 503, 504), response.status_code


def test_nginx_keeps_its_error_pages_internal(running_containers):
    skip_if_not_running("nginx", running_containers)
    assert _nginx("/_errors/disabled.html").status_code == 404
