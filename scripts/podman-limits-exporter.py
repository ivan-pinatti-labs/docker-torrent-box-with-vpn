#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""
Prometheus exporter for per-container resource limits (CPU, PIDs) from the Podman API,
and per-container swap (#459) and memory the kernel cannot drop (#482) from each
container's cgroup, which the Podman API does not report, and the restarts Podman
made on its own (#608).
Exposes podman_container_cpu_limit_vcpus, podman_container_pids_limit,
podman_container_swap_usage_bytes, podman_container_swap_limit_bytes,
podman_container_mem_footprint_bytes and podman_container_restarts_total on
:9889/metrics.
Results are cached for 30s to avoid hammering the Podman socket on every scrape.
"""

import json
import signal
import socket
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SOCK_PATH = "/var/run/podman/podman.sock"
PORT = 9889
CACHE_TTL = 30
# The host's /sys/fs/cgroup, mounted read only. Podman reports each container's
# CgroupPath from that root, under whichever cgroup manager it runs (systemd puts
# it in the user's user@<uid>.service tree, cgroupfs under /user), so the whole
# tree is mounted rather than a path that differs from host to host (#459).
CGROUP_ROOT = Path("/host-cgroup")

_cache: dict = {"body": b"", "ts": 0.0}


def podman_get(path: str) -> object:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(SOCK_PATH)
        s.sendall(f"GET {path} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode())
        buf = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    # Podman answers a container removed since the listing with a 404 and a
    # JSON error body, which must not read as that container's details.
    status_line = head.split(b"\r\n", 1)[0]
    status = status_line.split()
    if len(status) < 2 or not status[1].startswith(b"2"):
        raise OSError(f"Podman API {path}: {status_line.decode(errors='replace')}")
    return json.loads(body)


def cgroup_dir(cgroup_path: str) -> Path | None:
    """The container's cgroup under CGROUP_ROOT, from the CgroupPath Podman
    reports, which is absolute from the host's cgroup root. None when Podman
    reports none, or a path that would step outside the mount."""
    parts = [p for p in cgroup_path.split("/") if p]
    if not parts or ".." in parts:
        return None
    return CGROUP_ROOT.joinpath(*parts)


def read_swap(directory: Path | None) -> tuple[int | None, int | None]:
    """memory.swap.current and memory.swap.max, each None when unreadable;
    the limit is None too when it is "max", which means no limit."""
    if directory is None:
        return None, None
    values = []
    for name in ("memory.swap.current", "memory.swap.max"):
        try:
            text = (directory / name).read_text().strip()
        except OSError:
            values.append(None)
            continue
        values.append(int(text) if text.isdigit() else None)
    return values[0], values[1]


# The memory.stat lines that make up what the kernel can drop: the page cache
# on its file LRU lists and its reclaimable slab caches. Shared memory (tmpfs,
# /dev/shm) sits on the anon lists and mlocked pages on the unevictable one, so
# neither is in these, though both count in the file line.
_DROPPABLE = ("active_file", "inactive_file", "slab_reclaimable")
# Pages on the file lists that cannot be dropped until they are written back,
# which a slow or stalled share (CIFS, NFS) can hold up indefinitely.
_UNWRITTEN = ("file_dirty", "file_writeback")


def _read_droppable(directory: Path) -> int | None:
    try:
        stat = (directory / "memory.stat").read_text()
    except OSError:
        return None
    values = {}
    for line in stat.splitlines():
        key, _, value = line.partition(" ")
        if key in _DROPPABLE + _UNWRITTEN:
            values[key] = value.strip()
    numbers = [values.get(key, "") for key in _DROPPABLE + _UNWRITTEN]
    if not all(number.isdigit() for number in numbers):
        return None
    droppable = sum(int(values[key]) for key in _DROPPABLE)
    return max(droppable - sum(int(values[key]) for key in _UNWRITTEN), 0)


def read_swapcached(directory: Path | None) -> int:
    """memory.stat's swapcached: pages back in RAM whose swap copy is still
    held, so memory.current and memory.swap.current both count them. 0 when
    the line is missing (kernels before it existed) or unreadable."""
    if directory is None:
        return 0
    try:
        stat = (directory / "memory.stat").read_text()
    except OSError:
        return 0
    for line in stat.splitlines():
        key, _, value = line.partition(" ")
        if key == "swapcached" and value.strip().isdigit():
            return int(value.strip())
    return 0


def read_unreclaimable(directory: Path | None) -> int | None:
    """The memory the kernel cannot reclaim without swap: memory.current less
    the page cache and slab it can drop. That leaves anonymous, shared and
    locked memory, file pages not yet written back and the rest of the
    kernel's, which is what an OOM kill
    follows, and leaves out the page cache that
    podman_container_mem_usage_bytes also counts (#482). None when a file or
    a line cannot be read."""
    if directory is None:
        return None
    # The files are read one after another while the cache moves. With
    # memory.stat read on both sides of memory.current, the smaller droppable
    # figure is at most what memory.current held when the cache only grew or
    # only shrank in between, so such a race overstates the result rather
    # than hiding a container near its limit. A cache dropped and refilled
    # between the reads can still understate one sample, which at worst
    # restarts the alert's pending period.
    before = _read_droppable(directory)
    try:
        current = (directory / "memory.current").read_text().strip()
    except OSError:
        return None
    after = _read_droppable(directory)
    if before is None or after is None or not current.isdigit():
        return None
    return max(int(current) - min(before, after), 0)


def build_metrics() -> tuple[bytes, bool]:
    """The metrics body, and whether every running container's details were read.

    A container whose detail lookup fails is left out of this body rather than
    reported with limits of 0, which the gauges use for "unlimited"; the caller
    does not cache an incomplete body, so the next scrape asks again. The
    restart counter covers every container, the limits the running ones.
    """
    # One listing of every container, not only the running ones: a container
    # in a restart loop spends most of its time exited between restarts, so
    # a listing of running containers would drop it from most scrapes, the
    # very container Container Restarting is for. The limits below come from
    # the running ones alone. One listing request rather than a second one for
    # the counter.
    everyone = podman_get("/v4.0.0/libpod/containers/json?all=true")
    containers = [c for c in everyone if c.get("State", "running") == "running"]
    complete = True
    cpu_lines = [
        "# HELP podman_container_cpu_limit_vcpus Configured CPU limit in vCPUs (0 = unlimited).",
        "# TYPE podman_container_cpu_limit_vcpus gauge",
    ]
    pids_lines = [
        "# HELP podman_container_pids_limit Configured pids_limit per container (0 = unlimited or unset).",
        "# TYPE podman_container_pids_limit gauge",
    ]
    swap_lines = [
        "# HELP podman_container_swap_usage_bytes Swap in use, from the container's cgroup.",
        "# TYPE podman_container_swap_usage_bytes gauge",
    ]
    swap_limit_lines = [
        "# HELP podman_container_swap_limit_bytes Swap limit from the container's cgroup (absent when unlimited).",
        "# TYPE podman_container_swap_limit_bytes gauge",
    ]
    footprint_lines = [
        "# HELP podman_container_mem_footprint_bytes Memory the kernel cannot drop, in RAM or swapped out, from the container's cgroup.",
        "# TYPE podman_container_mem_footprint_bytes gauge",
    ]
    # Podman's RestartCount counts the restarts it makes on its own, by the
    # restart policy or on a failed health check, and not a restart, stop or
    # start asked for by hand, which sets it back to 0 (measured on podman
    # 5.7), so maintenance does not count (#608). podman_exporter has no such
    # metric. Labeled by ID too, as podman_exporter's short ID, so a container
    # recreated under the same name is a series of its own.
    restart_lines = [
        "# HELP podman_container_restarts_total Restarts Podman made on its own (restart policy, restart on health failure).",
        "# TYPE podman_container_restarts_total counter",
    ]
    gone = set()
    for c in containers:
        cid = c.get("Id", "")
        names = c.get("Names") or [cid[:12]]
        name = names[0].lstrip("/")
        try:
            detail = podman_get(f"/v4.0.0/libpod/containers/{cid}/json")
            host = detail.get("HostConfig", {})
            nano = host.get("NanoCpus") or 0
            pids = host.get("PidsLimit") or 0
            cgroup_path = detail.get("State", {}).get("CgroupPath") or ""
        except Exception:
            # Gone since the listing, or unreadable: no counter for it either.
            gone.add(cid)
            complete = False
            continue
        if c.get("Restarts") is None and detail.get("RestartCount") is not None:
            # A listing without Restarts: inspect has the same count.
            c["Restarts"] = detail["RestartCount"]
        vcpus = int(nano) / 1_000_000_000
        cpu_lines.append(
            f'podman_container_cpu_limit_vcpus{{name="{name}"}} {vcpus:.4f}'
        )
        pids_lines.append(f'podman_container_pids_limit{{name="{name}"}} {int(pids)}')
        directory = cgroup_dir(cgroup_path)
        used, limit = read_swap(directory)
        if used is not None:
            swap_lines.append(f'podman_container_swap_usage_bytes{{name="{name}"}} {used}')
        if limit is not None:
            swap_limit_lines.append(
                f'podman_container_swap_limit_bytes{{name="{name}"}} {limit}'
            )
        unreclaimable = read_unreclaimable(directory)
        if unreclaimable is not None:
            # Swap counts too: under pressure the kernel swaps memory out rather
            # than dropping it, so a leak can sit below the limit in RAM all the
            # way to an OOM kill. Swap cache is already in the RAM figure, so
            # only the rest of the swap is added. When memory.swap.current
            # cannot be read there is no swap figure to add.
            swapped_out = max((used or 0) - read_swapcached(directory), 0)
            footprint = unreclaimable + swapped_out
            footprint_lines.append(
                f'podman_container_mem_footprint_bytes{{name="{name}"}} {footprint}'
            )
    # The listing's Restarts is RestartCount (measured on podman 5.7, for a
    # running and an exited container).
    for c in everyone:
        cid = c.get("Id", "")
        if c.get("Restarts") is None or cid in gone:
            # No count from the listing nor from inspect, or a container
            # removed since the listing: leave it out rather than report a
            # number, as 0 would hide a restart loop.
            continue
        names = c.get("Names") or [cid[:12]]
        name = names[0].lstrip("/")
        restart_lines.append(
            f'podman_container_restarts_total{{id="{cid[:12]}",name="{name}"}}'
            f" {int(c['Restarts'])}"
        )
    lines = (
        cpu_lines
        + pids_lines
        + swap_lines
        + swap_limit_lines
        + footprint_lines
        + restart_lines
    )
    return ("\n".join(lines) + "\n").encode(), complete


def get_metrics() -> bytes:
    now = time.monotonic()
    if now - _cache["ts"] > CACHE_TTL:
        body, complete = build_metrics()
        if not complete:
            return body
        _cache["body"] = body
        _cache["ts"] = now
    return _cache["body"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def do_GET(self) -> None:
        if self.path != "/metrics":
            self.send_response(404)
            self.end_headers()
            return
        try:
            body = get_metrics()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(exc).encode())


def handle_shutdown(_signum, _frame) -> None:
    raise SystemExit(0)


# A function rather than the body of the `__main__` block below so the unit
# tier can drive it with a stand-in server; see tests/unit/.
def main() -> None:
    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    print(f"Serving on :{PORT}/metrics", flush=True)
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
