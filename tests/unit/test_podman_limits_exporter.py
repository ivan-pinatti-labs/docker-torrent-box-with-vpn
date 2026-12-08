"""Unit tests for scripts/podman-limits-exporter.py.

The Podman socket is a stand in that answers from a dictionary, and the HTTP
side is served on a loopback port the kernel picks, so nothing here needs
Podman or reaches past this machine.
"""

import http.client
import json
import signal
import threading
from http.server import HTTPServer

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def exporter(load_script):
    return load_script("podman-limits-exporter.py")


class Status:
    """A non-200 answer: the status line and the JSON body Podman sends with it."""

    def __init__(self, line: bytes, body: object):
        self.line, self.body = line, body


class FakeSocket:
    """Answers one HTTP/1.0 request the way the Podman API socket does."""

    responses: dict[str, object] = {}
    connected_to: list[str] = []

    def __init__(self, family, kind):
        self.request = b""
        self.chunks: list[bytes] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, timeout):
        assert timeout == 10

    def connect(self, path):
        self.connected_to.append(path)

    def sendall(self, data):
        self.request = data
        path = data.decode().split()[1]
        answer = self.responses[path]
        if isinstance(answer, Exception):
            raise answer
        status = b"200 OK"
        if isinstance(answer, Status):
            status, answer = answer.line, answer.body
        body = json.dumps(answer).encode()
        reply = (
            b"HTTP/1.0 " + status + b"\r\nContent-Type: application/json\r\n\r\n" + body
        )
        # Split across two reads, as a real socket may deliver it.
        self.chunks = [reply[:20], reply[20:]]

    def recv(self, size):
        return self.chunks.pop(0) if self.chunks else b""


@pytest.fixture
def podman_api(exporter, monkeypatch):
    # Every container, for the restart counter; empty unless a test sets it.
    FakeSocket.responses = {"/v4.0.0/libpod/containers/json?all=true": []}
    FakeSocket.connected_to = []
    monkeypatch.setattr(exporter.socket, "socket", FakeSocket)
    return FakeSocket.responses


def test_podman_get_reads_the_json_body(exporter, podman_api):
    podman_api["/v4.0.0/info"] = {"ok": True}
    assert exporter.podman_get("/v4.0.0/info") == {"ok": True}
    assert FakeSocket.connected_to == [exporter.SOCK_PATH]


def test_podman_get_refuses_an_error_status(exporter, podman_api):
    """A container removed since the listing answers 404 with a JSON body."""
    path = "/v4.0.0/libpod/containers/gone/json"
    podman_api[path] = Status(b"404 Not Found", {"cause": "no such container"})
    with pytest.raises(OSError, match="404 Not Found"):
        exporter.podman_get(path)


def test_podman_get_refuses_a_reply_without_a_status(exporter, monkeypatch):
    class Silent(FakeSocket):
        def sendall(self, data):
            self.chunks = []

    monkeypatch.setattr(exporter.socket, "socket", Silent)
    with pytest.raises(OSError):
        exporter.podman_get("/v4.0.0/info")


def test_build_metrics_leaves_out_a_container_removed_since_the_listing(
    exporter, podman_api
):
    podman_api["/v4.0.0/libpod/containers/json?all=true"] = [
        {"Id": "gone", "Names": ["gone"], "State": "running", "Restarts": 3}
    ]
    podman_api["/v4.0.0/libpod/containers/gone/json"] = Status(
        b"404 Not Found", {"cause": "no such container"}
    )
    body, complete = exporter.build_metrics()
    assert b'name="gone"' not in body
    assert complete is False


def test_build_metrics(exporter, podman_api):
    # One listing of every container: the limits come from the running ones,
    # the restart counter from all of them, one exited between restarts
    # included (#608).
    podman_api["/v4.0.0/libpod/containers/json?all=true"] = [
        {"Id": "aaaa", "Names": ["/sonarr"], "State": "running", "Restarts": 3},
        {"Id": "bbbbbbbbbbbbbbbb", "Names": [], "State": "running", "Restarts": 0},
        {"Id": "cccc", "Names": ["broken"], "State": "running", "Restarts": 0},
        {"Id": "dddd", "Names": ["unlimited"], "State": "running", "Restarts": 0},
        {"Id": "eeee", "Names": ["looping"], "State": "exited", "Restarts": 4},
        # A podman whose listing carries no Restarts reports no counter, not 0,
        # unless inspect has the count.
        {"Id": "ffff", "Names": ["unknown"], "State": "running"},
        {"Id": "gggg", "Names": ["inspected"], "State": "running"},
    ]
    podman_api["/v4.0.0/libpod/containers/gggg/json"] = {"RestartCount": 2}
    podman_api["/v4.0.0/libpod/containers/aaaa/json"] = {
        "HostConfig": {"NanoCpus": 1_500_000_000, "PidsLimit": 512},
    }
    podman_api["/v4.0.0/libpod/containers/ffff/json"] = {}
    podman_api["/v4.0.0/libpod/containers/bbbbbbbbbbbbbbbb/json"] = {
        "HostConfig": {"NanoCpus": 250_000_000, "PidsLimit": 0}
    }
    podman_api["/v4.0.0/libpod/containers/cccc/json"] = OSError("gone")
    podman_api["/v4.0.0/libpod/containers/dddd/json"] = {}
    body, complete = exporter.build_metrics()
    body = body.decode()
    assert body.endswith("\n")
    lines = body.splitlines()
    assert 'podman_container_cpu_limit_vcpus{name="sonarr"} 1.5000' in lines
    assert 'podman_container_cpu_limit_vcpus{name="bbbbbbbbbbbb"} 0.2500' in lines
    assert 'podman_container_cpu_limit_vcpus{name="unlimited"} 0.0000' in lines
    assert 'podman_container_pids_limit{name="sonarr"} 512' in lines
    assert "# TYPE podman_container_pids_limit gauge" in lines
    # Podman's own restarts (#608), 0 when it reports none.
    assert "# TYPE podman_container_restarts_total counter" in lines
    assert 'podman_container_restarts_total{id="aaaa",name="sonarr"} 3' in lines
    assert 'podman_container_restarts_total{id="dddd",name="unlimited"} 0' in lines
    # A container exited between restarts still reports its count, and only
    # the counter: it has no running limits to report.
    assert 'podman_container_restarts_total{id="eeee",name="looping"} 4' in lines
    assert [line for line in lines if 'name="looping"' in line] == [
        'podman_container_restarts_total{id="eeee",name="looping"} 4'
    ]
    # The short ID, as podman_exporter labels it.
    assert (
        'podman_container_restarts_total{id="bbbbbbbbbbbb",name="bbbbbbbbbbbb"} 0'
        in lines
    )
    assert 'podman_container_cpu_limit_vcpus{name="unknown"} 0.0000' in lines
    assert not [line for line in lines if 'restarts_total{id="ffff"' in line]
    assert 'podman_container_restarts_total{id="gggg",name="inspected"} 2' in lines
    # A container whose lookup failed (removed since the listing) gets no
    # counter either.
    assert not [line for line in lines if 'restarts_total{id="cccc"' in line]
    # A failed lookup leaves the container's limits out rather than reporting
    # 0, which the gauges use for "unlimited", and marks the body incomplete.
    assert not [
        line
        for line in lines
        if 'name="broken"' in line and "restarts_total" not in line
    ]
    assert complete is False


def test_build_metrics_is_complete_when_every_lookup_succeeds(exporter, podman_api):
    podman_api["/v4.0.0/libpod/containers/json?all=true"] = [
        {"Id": "aaaa", "Names": ["sonarr"]}
    ]
    podman_api["/v4.0.0/libpod/containers/aaaa/json"] = {}
    _, complete = exporter.build_metrics()
    assert complete is True


USER_SERVICE = "/user.slice/user-1000.slice/user@1000.service"


@pytest.mark.parametrize(
    "path",
    [
        # systemd, as on a desktop host
        f"{USER_SERVICE}/user.slice/libpod-aaaa.scope/container",
        # cgroupfs, as in CI's nested runner
        "/user/3d6eaf152c7d",
    ],
)
def test_cgroup_dir_maps_the_path_under_the_mounted_root(exporter, path):
    expected = exporter.CGROUP_ROOT.joinpath(*path.strip("/").split("/"))
    assert exporter.cgroup_dir(path) == expected


def test_cgroup_dir_refuses_no_path_and_a_way_out(exporter):
    assert exporter.cgroup_dir("") is None
    assert exporter.cgroup_dir("/user/../../etc") is None


def test_read_swap(exporter, tmp_path):
    (tmp_path / "memory.swap.current").write_text("4096\n")
    (tmp_path / "memory.swap.max").write_text("1073741824\n")
    assert exporter.read_swap(tmp_path) == (4096, 1073741824)
    (tmp_path / "memory.swap.max").write_text("max\n")
    assert exporter.read_swap(tmp_path) == (4096, None)
    (tmp_path / "memory.swap.current").unlink()
    assert exporter.read_swap(tmp_path) == (None, None)
    assert exporter.read_swap(None) == (None, None)


def test_build_metrics_reads_swap_from_the_cgroup(
    exporter, podman_api, tmp_path, monkeypatch
):
    monkeypatch.setattr(exporter, "CGROUP_ROOT", tmp_path)
    scope = tmp_path / "user" / "aaaa"
    scope.mkdir(parents=True)
    (scope / "memory.swap.current").write_text("2048\n")
    (scope / "memory.swap.max").write_text("536870912\n")
    podman_api["/v4.0.0/libpod/containers/json?all=true"] = [
        {"Id": "aaaa", "Names": ["sonarr"]},
        {"Id": "bbbb", "Names": ["gone"]},
    ]
    podman_api["/v4.0.0/libpod/containers/aaaa/json"] = {
        "State": {"CgroupPath": "/user/aaaa"}
    }
    # Its cgroup is not there (stopped between the listing and the read).
    podman_api["/v4.0.0/libpod/containers/bbbb/json"] = {
        "State": {"CgroupPath": "/user/bbbb"}
    }
    lines = exporter.build_metrics()[0].decode().splitlines()
    assert 'podman_container_swap_usage_bytes{name="sonarr"} 2048' in lines
    assert 'podman_container_swap_limit_bytes{name="sonarr"} 536870912' in lines
    assert not [line for line in lines if 'name="gone"' in line and "swap" in line]
    assert "# TYPE podman_container_swap_usage_bytes gauge" in lines


MIB = 1024 * 1024

# A Prometheus-like cgroup: 32 MiB anonymous, 8 MiB in /dev/shm, 188 MiB of
# page cache on the file lists (active_file and inactive_file; shmem counts in
# file, but sits on the anon lists), 6 MiB of kernel memory of which 4 MiB is
# reclaimable slab. memory.current is their sum.
MEMORY_STAT = f"""\
anon {32 * MIB}
file {196 * MIB}
kernel {6 * MIB}
shmem {8 * MIB}
slab_reclaimable {4 * MIB}
slab_unreclaimable {1 * MIB}
active_anon {38 * MIB}
inactive_anon {2 * MIB}
active_file {162 * MIB}
inactive_file {26 * MIB}
unevictable 0
file_dirty 0
file_writeback 0
"""
MEMORY_CURRENT = f"{234 * MIB}\n"
# 234 less the 188 of the file lists and the 4 of reclaimable slab.
UNRECLAIMABLE = 42 * MIB


def _cgroup(directory, stat=MEMORY_STAT, current=MEMORY_CURRENT):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "memory.stat").write_text(stat)
    (directory / "memory.current").write_text(current)
    return directory


def test_read_unreclaimable(exporter, tmp_path):
    """Anonymous, shared and kernel memory count; the page cache, which fills
    any limit and is dropped at it, does not (#482)."""
    assert exporter.read_unreclaimable(_cgroup(tmp_path)) == UNRECLAIMABLE


@pytest.mark.parametrize(
    "line",
    [
        f"shmem {60 * MIB}",  # tmpfs and /dev/shm, on the anon lists
        f"unevictable {52 * MIB}",  # mlocked file pages
    ],
)
def test_read_unreclaimable_counts_what_is_off_the_file_lists(exporter, tmp_path, line):
    """52 MiB more in file that the kernel cannot drop: the file lists, which
    are what it can drop, stay as they were, so the figure grows by 52 MiB."""
    key = line.split()[0]
    stat = "\n".join(
        line if row.startswith(key + " ") else row for row in MEMORY_STAT.splitlines()
    ).replace(f"file {196 * MIB}", f"file {248 * MIB}")
    current = f"{286 * MIB}\n"
    assert exporter.read_unreclaimable(_cgroup(tmp_path, stat, current)) == 94 * MIB


@pytest.mark.parametrize(
    "dirty, writeback, expected",
    [
        (30 * MIB, 20 * MIB, 92 * MIB),
        # Read a moment apart, the unwritten pages can exceed the file lists.
        (150 * MIB, 50 * MIB, 234 * MIB),
    ],
)
def test_read_unreclaimable_counts_file_pages_not_yet_written_back(
    exporter, tmp_path, dirty, writeback, expected
):
    """The kernel cannot drop a dirty page or one under writeback until the
    write completes, which a stalled share can hold up indefinitely."""
    stat = MEMORY_STAT.replace("file_dirty 0", f"file_dirty {dirty}").replace(
        "file_writeback 0", f"file_writeback {writeback}"
    )
    assert exporter.read_unreclaimable(_cgroup(tmp_path, stat)) == expected


@pytest.mark.parametrize("droppable", [[188 * MIB, 238 * MIB], [238 * MIB, 188 * MIB]])
def test_read_unreclaimable_takes_the_smaller_droppable_reading(
    exporter, tmp_path, monkeypatch, droppable
):
    """The cache grew or shrank by 50 MiB between the reads: the smaller
    figure is subtracted, so the race overstates the result."""
    readings = iter(droppable)
    monkeypatch.setattr(exporter, "_read_droppable", lambda _directory: next(readings))
    assert exporter.read_unreclaimable(_cgroup(tmp_path)) == 46 * MIB


def test_read_unreclaimable_is_never_negative(exporter, tmp_path):
    current = f"{100 * MIB}\n"
    assert exporter.read_unreclaimable(_cgroup(tmp_path, current=current)) == 0


@pytest.mark.parametrize(
    "missing",
    [
        "active_file",
        "inactive_file",
        "slab_reclaimable",
        "file_dirty",
        "file_writeback",
    ],
)
def test_read_unreclaimable_is_none_without_a_line(exporter, tmp_path, missing):
    stat = "\n".join(
        line for line in MEMORY_STAT.splitlines() if not line.startswith(missing + " ")
    )
    assert exporter.read_unreclaimable(_cgroup(tmp_path, stat)) is None


@pytest.mark.parametrize(
    "stat, current",
    [
        (
            MEMORY_STAT.replace(f"active_file {162 * MIB}", "active_file x"),
            MEMORY_CURRENT,
        ),
        (
            MEMORY_STAT.replace(f"inactive_file {26 * MIB}", "inactive_file"),
            MEMORY_CURRENT,
        ),
        (MEMORY_STAT, "max\n"),
        (MEMORY_STAT, "-1\n"),
        (MEMORY_STAT, ""),
    ],
)
def test_read_unreclaimable_is_none_without_a_number(exporter, tmp_path, stat, current):
    assert exporter.read_unreclaimable(_cgroup(tmp_path, stat, current)) is None


@pytest.mark.parametrize("name", ["memory.stat", "memory.current"])
def test_read_unreclaimable_is_none_without_a_file(exporter, tmp_path, name):
    (_cgroup(tmp_path) / name).unlink()
    assert exporter.read_unreclaimable(tmp_path) is None
    assert exporter.read_unreclaimable(None) is None


def test_read_unreclaimable_is_none_when_the_cgroup_goes_between_reads(
    exporter, tmp_path, monkeypatch
):
    """A container that stops after the first memory.stat read."""
    readings = iter([188 * MIB, None])
    monkeypatch.setattr(exporter, "_read_droppable", lambda _directory: next(readings))
    assert exporter.read_unreclaimable(_cgroup(tmp_path)) is None


@pytest.mark.parametrize(
    "stat, expected",
    [
        ("\n".join(["anon 1", f"swapcached {4 * MIB}", ""]), 4 * MIB),
        ("anon 1\n", 0),  # a kernel without the line
        ("swapcached x\n", 0),
        (None, 0),  # no memory.stat
    ],
)
def test_read_swapcached(exporter, tmp_path, stat, expected):
    if stat is not None:
        (tmp_path / "memory.stat").write_text(stat)
    assert exporter.read_swapcached(tmp_path) == expected
    assert exporter.read_swapcached(None) == 0


def test_build_metrics_reports_the_memory_footprint(
    exporter, podman_api, tmp_path, monkeypatch
):
    """Swapped out memory counts, since a leak the kernel swaps out stays below
    the limit in RAM until the OOM kill. A container whose memory files cannot
    be read is left out rather than reported as 0, so the memory alert falls
    back to its total usage."""
    monkeypatch.setattr(exporter, "CGROUP_ROOT", tmp_path)
    (_cgroup(tmp_path / "user" / "aaaa") / "memory.swap.current").write_text(
        f"{10 * MIB}\n"
    )
    _cgroup(tmp_path / "user" / "dddd")  # no memory.swap.current
    # 4 MiB of the swap is swap cache, already counted in RAM: 6 MiB is added.
    cached = MEMORY_STAT + f"swapcached {4 * MIB}\n"
    (_cgroup(tmp_path / "user" / "eeee", cached) / "memory.swap.current").write_text(
        f"{10 * MIB}\n"
    )
    # Swap cache read a moment after a smaller swap figure adds nothing.
    (_cgroup(tmp_path / "user" / "ffff", cached) / "memory.swap.current").write_text(
        f"{2 * MIB}\n"
    )
    podman_api["/v4.0.0/libpod/containers/json?all=true"] = [
        {"Id": "aaaa", "Names": ["prometheus"]},
        {"Id": "bbbb", "Names": ["gone"]},
        {"Id": "cccc", "Names": ["pathless"]},
        {"Id": "dddd", "Names": ["nginx"]},
        {"Id": "eeee", "Names": ["jellyfin"]},
        {"Id": "ffff", "Names": ["radarr"]},
    ]
    for cid in ("aaaa", "bbbb", "dddd", "eeee", "ffff"):
        podman_api[f"/v4.0.0/libpod/containers/{cid}/json"] = {
            "State": {"CgroupPath": f"/user/{cid}"}
        }
    podman_api["/v4.0.0/libpod/containers/cccc/json"] = {}
    body, complete = exporter.build_metrics()
    lines = body.decode().splitlines()
    footprint = [line for line in lines if line.startswith("podman_container_mem_")]
    assert footprint == [
        f'podman_container_mem_footprint_bytes{{name="prometheus"}} {52 * MIB}',
        f'podman_container_mem_footprint_bytes{{name="nginx"}} {UNRECLAIMABLE}',
        f'podman_container_mem_footprint_bytes{{name="jellyfin"}} {48 * MIB}',
        f'podman_container_mem_footprint_bytes{{name="radarr"}} {UNRECLAIMABLE}',
    ]
    assert "# TYPE podman_container_mem_footprint_bytes gauge" in lines
    # An unreadable cgroup is not a failed Podman lookup.
    assert complete is True


def test_get_metrics_caches_for_the_ttl(exporter, monkeypatch):
    calls = []

    def build():
        calls.append(1)
        return f"body {len(calls)}".encode(), True

    clock = iter([1000.0, 1010.0, 1031.0])
    monkeypatch.setattr(exporter, "build_metrics", build)
    monkeypatch.setattr(exporter.time, "monotonic", lambda: next(clock))
    assert exporter.get_metrics() == b"body 1"
    assert exporter.get_metrics() == b"body 1"
    assert exporter.get_metrics() == b"body 2"


def test_get_metrics_does_not_cache_an_incomplete_body(exporter, monkeypatch):
    """After a failed lookup the next scrape asks Podman again, rather than
    serving the gap for the rest of the TTL."""
    bodies = iter([(b"partial", False), (b"whole", True)])
    clock = iter([2000.0, 2001.0, 2002.0])
    monkeypatch.setattr(exporter, "_cache", {"body": b"", "ts": 0.0})
    monkeypatch.setattr(exporter, "build_metrics", lambda: next(bodies))
    monkeypatch.setattr(exporter.time, "monotonic", lambda: next(clock))
    assert exporter.get_metrics() == b"partial"
    assert exporter.get_metrics() == b"whole"
    assert exporter.get_metrics() == b"whole"


@pytest.fixture
def server(exporter):
    httpd = HTTPServer(("127.0.0.1", 0), exporter.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _get(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def test_handler_serves_metrics(exporter, server, monkeypatch):
    monkeypatch.setattr(exporter, "get_metrics", lambda: b"metric 1\n")
    status, headers, body = _get(server, "/metrics")
    assert status == 200
    assert headers["Content-Type"].startswith("text/plain; version=0.0.4")
    assert headers["Content-Length"] == "9"
    assert body == b"metric 1\n"


def test_handler_refuses_other_paths(server):
    status, _, _ = _get(server, "/")
    assert status == 404


def test_handler_reports_a_failed_scrape(exporter, server, monkeypatch):
    def fail():
        raise RuntimeError("socket missing")

    monkeypatch.setattr(exporter, "get_metrics", fail)
    status, _, body = _get(server, "/metrics")
    assert status == 500
    assert body == b"socket missing"


def test_main_serves_on_the_port_and_exits_cleanly_on_a_signal(
    exporter, monkeypatch, capsys
):
    handlers = {}
    served = []

    class StubServer:
        def __init__(self, address, handler):
            served.append((address, handler))

        def serve_forever(self):
            served.append("serving")

    monkeypatch.setattr(
        exporter.signal, "signal", lambda sig, fn: handlers.update({sig: fn})
    )
    monkeypatch.setattr(exporter, "HTTPServer", StubServer)
    exporter.main()
    # What the exporter binds, asserted rather than bound: it listens on every
    # interface inside its own container on purpose.
    assert served == [(("0.0.0.0", 9889), exporter.Handler), "serving"]  # nosec B104
    assert "Serving on :9889/metrics" in capsys.readouterr().out
    assert handlers.keys() == {signal.SIGINT, signal.SIGTERM}
    with pytest.raises(SystemExit) as exit_info:
        handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert exit_info.value.code == 0
