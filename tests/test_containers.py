"""Container health: all enabled services must be running with no restart loops."""

import os
import shutil
import subprocess
import time
import uuid

import pytest

from conftest import (
    REPO_ROOT,
    SERVICES,
    container_name,
    env,
    skip_if_disabled,
    skip_if_not_running,
    wait_for_healthy,
)

pytestmark = pytest.mark.containers


@pytest.mark.parametrize("service_name", list(SERVICES.keys()))
def test_container_running(service_name, running_containers):
    skip_if_disabled(service_name)
    skip_if_not_running(service_name, running_containers)
    container = running_containers[service_name]
    assert container.status == "running", (
        f"Container '{service_name}' status is '{container.status}', expected 'running'"
    )


@pytest.mark.parametrize("service_name", list(SERVICES.keys()))
def test_container_healthy(service_name, running_containers):
    skip_if_disabled(service_name)
    skip_if_not_running(service_name, running_containers)
    container = running_containers[service_name]
    container.reload()
    health = container.attrs.get("State", {}).get("Health")
    # `is None` alone isn't enough: confirmed live in CI, podman there
    # reports Health as an empty-but-present object with a blank Status
    # for a container with no healthcheck defined at all (recyclarr then), not
    # a missing/null Health key the way this repo's own podman does
    # locally. Either shape means the same thing: nothing to check here.
    if not health or not health.get("Status"):
        pytest.skip(f"Container '{service_name}' has no healthcheck defined")
    status = health.get("Status")
    if status != "healthy":
        # A container can still be inside its healthcheck start_period right
        # after a mass restart (e.g. `make test`), so give it a chance to
        # finish coming up before treating this as a real failure.
        wait_for_healthy(service_name)
        container.reload()
        health = container.attrs.get("State", {}).get("Health")
        if not health or not health.get("Status"):
            pytest.skip(f"Container '{service_name}' has no healthcheck defined")
        status = health.get("Status")
    # health.get('Log', [{}]) is not enough on its own: podman reports an
    # explicit Log: null, not a missing key, for a container whose
    # healthcheck genuinely hasn't produced a result yet, and dict.get's
    # default only applies to a missing key, not a present one whose value
    # is None.
    last_log = (health.get("Log") or [{}])[-1].get("Output", "")
    assert status == "healthy", (
        f"Container '{service_name}' health is '{status}' (last log: {last_log})"
    )


@pytest.mark.parametrize("service_name", list(SERVICES.keys()))
def test_no_restart_loop(service_name, running_containers):
    skip_if_disabled(service_name)
    skip_if_not_running(service_name, running_containers)
    container = running_containers[service_name]
    restart_count = container.attrs.get("RestartCount", 0)
    assert restart_count <= 2, (
        f"Container '{service_name}' has restarted {restart_count} times, possible crash loop"
    )


def _podman_updates_health_on_failure() -> bool:
    """Whether this podman can set restart on health failure on a running container."""
    if shutil.which("podman") is None:
        return False
    result = subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
        ["podman", "update", "--help"], capture_output=True, text=True, check=False
    )
    return "--health-on-failure" in result.stdout


def _health_on_failure_action(name: str) -> str:
    """A container's action on a failed health check, empty without a health check."""
    result = subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
        [
            "podman",
            "container",
            "inspect",
            "--format",
            "{{if .Config.Healthcheck}}{{.Config.HealthcheckOnFailureAction}}{{end}}",
            name,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


needs_health_on_failure = pytest.mark.skipif(
    not _podman_updates_health_on_failure(),
    reason="this podman cannot set restart on health failure on a running container",
)


@needs_health_on_failure
@pytest.mark.parametrize("service_name", list(SERVICES.keys()))
def test_unhealthy_container_gets_restarted(service_name, running_containers):
    """podman restarts a container that turns unhealthy (#608).

    `make start` sets it on every container with a health check, through
    scripts/arm-health-restart.sh.
    """
    skip_if_disabled(service_name)
    skip_if_not_running(service_name, running_containers)
    action = _health_on_failure_action(container_name(service_name))
    if not action:
        pytest.skip(f"Container '{service_name}' has no healthcheck defined")
    assert action == "restart", (
        f"Container '{service_name}' acts on a failed health check with '{action}', expected 'restart'"
    )


@needs_health_on_failure
def test_vpn_container_is_not_restarted_on_health_failure(running_containers):
    """Gluetun keeps no action on a failed health check.

    It restarts its own VPN, and restarting the container would leave the
    containers sharing its network namespace without a network.
    """
    vpn_provider = env("VPN_PROVIDER", "gluetun")
    skip_if_not_running(vpn_provider, running_containers)
    assert _health_on_failure_action(container_name(vpn_provider)) == "none"


def _restart_count(name: str) -> str:
    return subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
        ["podman", "container", "inspect", "--format", "{{.RestartCount}}", name],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


@needs_health_on_failure
def test_a_failed_health_check_restarts_the_container(running_containers):
    """The action takes effect: a container the script armed gets restarted.

    A throwaway container from the VPN image (alpine, so it has `sleep`,
    `test` and `touch`, and it is already pulled), with no network, labeled
    as service `sleeper` of a compose project of its own. Its health check
    passes until /arm-probe-fail exists, so the script, which waits for a
    container to turn healthy, arms it; the file then makes every check fail.
    Whatever
    schedules health checks here (systemd's timers on a host, the nested
    image's ticker in CI) runs them, and podman restarts the container.
    Skipped where nothing runs them, which the probe never turning healthy
    shows.
    """
    vpn_provider = env("VPN_PROVIDER", "gluetun")
    skip_if_not_running(vpn_provider, running_containers)
    image = subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
        [
            "podman",
            "container",
            "inspect",
            "--format",
            "{{.ImageName}}",
            container_name(vpn_provider),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    project = f"arm-probe-{uuid.uuid4().hex[:8]}"
    name = f"{project}-sleeper"
    subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
        [
            "podman",
            "run",
            "--detach",
            "--name",
            name,
            "--network",
            "none",
            "--label",
            f"com.docker.compose.project={project}",
            "--label",
            "com.docker.compose.service=sleeper",
            "--health-cmd",
            "test ! -e /arm-probe-fail",
            "--health-interval",
            "5s",
            "--health-retries",
            "1",
            "--entrypoint",
            "sleep",
            image,
            "600",
        ],
        capture_output=True,
        check=True,
    )
    try:
        armed = subprocess.run(  # nosec B603 - the repository's own script, fixed arguments
            [str(REPO_ROOT / "scripts" / "arm-health-restart.sh"), "sleeper"],
            cwd=REPO_ROOT,
            env={
                **os.environ,
                "RUNTIME": "podman",
                "COMPOSE_PROJECT_NAME": project,
                "ARM_HEALTH_TIMEOUT": "90",
            },
            capture_output=True,
            text=True,
            check=False,
        )
        if armed.returncode != 0 and "WARNING: still starting after" in armed.stderr:
            pytest.skip(
                "nothing runs health checks here: the probe never turned healthy"
            )
        assert armed.returncode == 0, armed.stderr
        assert _health_on_failure_action(name) == "restart"
        subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
            ["podman", "exec", name, "touch", "/arm-probe-fail"],
            capture_output=True,
            check=True,
        )
        restarts = _restart_count(name)
        deadline = time.time() + 120
        while restarts in ("", "0") and time.time() < deadline:
            time.sleep(5)
            restarts = _restart_count(name)
        assert restarts not in ("", "0"), (
            f"'{name}' failed its health checks for 120s and was never restarted"
        )
    finally:
        subprocess.run(  # nosec B607 - podman is a trusted, fixed CLI in this stack
            ["podman", "rm", "--force", name], capture_output=True, check=False
        )


def test_vpn_container_running(running_containers):
    """VPN container must be running when its profile is enabled."""
    vpn_provider = env("VPN_PROVIDER", "gluetun")
    vpn_profile = f"{vpn_provider.upper()}_PROFILE"
    if env(vpn_profile, "disabled").lower() != "enabled":
        pytest.skip(f"{vpn_profile} is not enabled")
    skip_if_not_running(vpn_provider, running_containers)
    container = running_containers[vpn_provider]
    assert container.status == "running"
