"""Recyclarr on the running stack: its server, its key, and a full sync.

Recyclarr 9 runs a server; `recyclarr sync` inside the container hands the
sync to it over its API, authenticated with the key from the
recyclarr_api_key compose secret.
"""

import time

import pytest

from conftest import container_name, is_enabled, read_secret, skip_if_not_running

pytestmark = pytest.mark.recyclarr

TIMEOUT = 120  # recyclarr clones TRaSH-Guides; allow time for the network round-trip


def _ready_container(docker_client, running_containers):
    """The Recyclarr container once its server answers, polled because a
    first start fetches the guide resources before the server listens."""
    if not is_enabled("recyclarr"):
        pytest.skip("recyclarr profile is disabled")
    skip_if_not_running("recyclarr", running_containers)
    container = docker_client.containers.get(container_name("recyclarr"))
    deadline = time.monotonic() + TIMEOUT
    while True:
        exit_code, output = container.exec_run(
            [
                "wget",
                "-Y",
                "off",
                "-T",
                "10",
                "-q",
                "-O",
                "-",
                "http://127.0.0.1:7983/readyz",
            ],
            demux=False,
        )
        if exit_code == 0:
            return container
        if time.monotonic() > deadline:
            decoded = output.decode("utf-8", errors="replace") if output else ""
            pytest.fail(f"recyclarr /readyz failed (exit {exit_code}):\n{decoded}")
        time.sleep(3)


def test_recyclarr_key_is_long_enough():
    """The server refuses to start on a key shorter than 32 characters."""
    if not is_enabled("recyclarr"):
        pytest.skip("recyclarr profile is disabled")
    key = read_secret("recyclarr", "api_key.txt")
    assert key is not None, (
        "configs/recyclarr/secrets/api_key.txt is missing (make start writes it)"
    )
    assert len(key) >= 32


def test_recyclarr_server_ready(docker_client, running_containers):
    """The management port reports ready once the guide resources are in."""
    _ready_container(docker_client, running_containers)


def test_recyclarr_sync(docker_client, running_containers):
    """recyclarr sync must exit 0 and not report any errors."""
    container = _ready_container(docker_client, running_containers)
    exit_code, output = container.exec_run(
        ["recyclarr", "sync"],
        stdout=True,
        stderr=True,
        demux=False,
    )
    decoded = output.decode("utf-8", errors="replace") if output else ""

    assert exit_code == 0, f"recyclarr sync failed (exit {exit_code}):\n{decoded}"
