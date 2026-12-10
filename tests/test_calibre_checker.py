"""cron_calibre_checker on the running stack (#578).

tests/unit/test_calibre_checker.py covers the check against a fake content
server; this checks the service as composed: it reaches Calibre's content
server with the stack's own secret, finds the seeded library sound, and
Prometheus scrapes the result.
"""

import time

import pytest
import requests
import urllib3

from conftest import (
    base_url,
    calibre_content_url,
    container_http,
    container_name,
    is_enabled,
    read_secret,
    skip_if_not_running_fresh,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

pytestmark = pytest.mark.observability

TIMEOUT = 10
# Fixed: configs/prometheus/prometheus.yml scrapes it there.
PORT = 9890


def _metrics() -> dict[str, float]:
    """The checker's metrics, or none while it does not answer (a restart)."""
    status, body = container_http(
        container_name("cron_calibre_checker"),
        f"http://127.0.0.1:{PORT}/metrics",
        timeout=TIMEOUT,
    )
    if status != 200:
        return {}
    return {
        name: float(value)
        for name, _, value in (
            line.partition(" ")
            for line in body.splitlines()
            if line and not line.startswith("#")
        )
    }


@pytest.fixture(scope="module")
def checker(docker_client):
    if not is_enabled("cron_calibre_checker"):
        pytest.skip("cron_calibre_checker profile is disabled")
    if not is_enabled("calibre"):
        pytest.skip("calibre profile is disabled, nothing to check")
    skip_if_not_running_fresh(docker_client, "cron_calibre_checker")
    # Calibre boots in up to 300s or more (README, Known Issues #6), and the
    # checker retries every CALIBRE_CHECK_RETRY_SECONDS until it answers.
    skip_if_not_running_fresh(docker_client, "calibre", timeout=300)
    deadline = time.time() + 600
    metrics = {}
    while time.time() < deadline:
        metrics = _metrics()
        if metrics.get("calibre_checker_last_run_success") == 1:
            return metrics
        time.sleep(15)
    # A content server an install turned off in Calibre never answers the
    # checker either; fail only when the server does answer, at the URL the
    # checker uses (under the prefix, #621).
    url = calibre_content_url("/ajax/library-info")
    password = read_secret("calibre", "password.txt") or ""
    status, _ = container_http(
        container_name("calibre"),
        url,
        # --anyauth: over plain HTTP the server asks for Digest, not Basic.
        extra_args=["--anyauth", "--noproxy", "*", "-u", f"calibre:{password}"],
        timeout=TIMEOUT,
    )
    # Only no answer at all is a server that is off. Any HTTP status is a
    # server that answers: a 401 refuses the stack's own password, a 404 does
    # not serve the prefix the checker asks under; both are faults to report.
    if status == 0:
        pytest.skip(f"Calibre content server unreachable at {url}")
    pytest.fail(f"the checker never finished a check (probe HTTP {status}): {metrics}")


def test_the_seeded_library_has_no_broken_entries(checker):
    assert checker["calibre_checker_broken_entries"] == 0
    assert checker["calibre_checker_last_run_timestamp_seconds"] > 0


def test_prometheus_scrapes_the_checker(checker):
    if not is_enabled("prometheus"):
        pytest.skip("prometheus profile is disabled")
    url = base_url(https=True) + "/admin/prometheus/api/v1/query"
    # Until it holds the 1 the fixture saw: Prometheus may still have the 0
    # from a scrape before the check finished.
    deadline = time.time() + 120
    result = []
    while time.time() < deadline:
        response = requests.get(
            url,
            params={"query": 'calibre_checker_last_run_success{job="calibre_checker"}'},
            verify=False,
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        result = response.json()["data"]["result"]
        if result and float(result[0]["value"][1]) == 1:
            return
        time.sleep(15)
    pytest.fail(f"Prometheus never scraped a finished check: {result}")


def test_the_checker_account_is_read_only(docker_client):
    """wire-connections.sh makes it read-only and reads the flag back; this
    checks the flag in Calibre's own user database once more (#578)."""
    if not is_enabled("calibre"):
        pytest.skip("calibre profile is disabled")
    skip_if_not_running_fresh(docker_client, "calibre", timeout=300)
    result = docker_client.containers.get(container_name("calibre")).exec_run(
        [
            "calibre-server",
            "--userdb",
            "/config/.config/calibre/server-users.sqlite",
            "--manage-users",
            "--",
            "readonly",
            "calibre_checker",
            "show",
        ]
    )
    assert result.exit_code == 0, result.output.decode(errors="replace")
    assert result.output.decode().strip() == "set"
