#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""Find Calibre library entries whose book file is missing (#578).

An import that fails halfway leaves an entry that lists a format (EPUB, PDF)
while its folder holds only metadata.opf. Nothing reports it: LazyLibrarian
marks the book owned, Calibre-Web lists it, and a reader finds out when the
book will not open. This asks Calibre's content server for every book and
each of its formats, the way a reader would, and counts the entries with a
format the server cannot serve.

It only reads, and only through the content server, never metadata.db, so it
is safe while Calibre runs. It runs as the cron_calibre_checker service in
Calibre's own image (no other image to pull), checks once at start and then
every CALIBRE_CHECK_INTERVAL_SECONDS, and serves the result at /metrics for
Prometheus, where a provisioned Grafana alert fires on a broken entry.

A check that fails (Calibre not up yet, a refused password) is tried again
after CALIBRE_CHECK_RETRY_SECONDS rather than a whole interval later, and
leaves the last count in place with calibre_checker_last_run_success at 0.

Settings, from the environment:
    CALIBRE_CHECK_URL              the content server (http://calibre-http:8081/calibre_content)
    CALIBRE_CHECK_USER             its user (calibre, as wire-connections.sh makes)
    CALIBRE_CHECK_PASSWORD_FILE    that user's password (/run/secrets/calibre_password)
    CALIBRE_CHECK_INTERVAL_SECONDS between checks (604800, a week)
    CALIBRE_CHECK_RETRY_SECONDS    after a failed check (300)
    CALIBRE_CHECKER_METRICS_PORT   where /metrics is served (9890, which Prometheus scrapes)
"""

from __future__ import annotations

import http.client
import http.server
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Books asked for per /ajax/books call, which carries their ids in the URL.
BATCH = 100
# Large enough for any library: the content server's search pages otherwise.
ALL_BOOKS = 10**9


class Result:
    """One check: how many books it saw, and each broken one."""

    def __init__(self, books: int = 0, broken: list[tuple[str, int, str, list[str]]] | None = None):
        self.books = books
        self.broken = broken or []


class ContentServer:
    """The few calls the check makes to Calibre's content server."""

    def __init__(self, url: str, user: str, password: str, timeout: float = 60) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout
        passwords = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        passwords.add_password(None, self.url, user, password)
        # Basic or digest, whichever the server asks for. Never a proxy: the
        # content server is on the stack's own network.
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPBasicAuthHandler(passwords),
            urllib.request.HTTPDigestAuthHandler(passwords),
        )

    def json(self, path: str):
        with self.opener.open(self.url + path, timeout=self.timeout) as response:
            return json.load(response)

    def serves(self, fmt: str, book_id: int, library: str) -> bool:
        """Whether the server can send this format of this book.

        The server answers 404 when the format's file is not on disk, the
        same as for a format the book does not have, and 416 for the byte
        asked for when the file is empty, which no reader can open either.
        One byte is asked for, and only one read, so a large book is not
        downloaded. Any other error fails the whole check.
        """
        request = urllib.request.Request(
            f"{self.url}/get/{quote(fmt)}/{book_id}/{quote(library)}",
            headers={"Range": "bytes=0-0"},
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                # A success with no byte is a connection cut short, not a
                # file that is there: the check fails and is tried again.
                if not response.read(1):
                    raise http.client.IncompleteRead(b"")
        except urllib.error.HTTPError as error:
            if error.code in (404, 416):
                return False
            raise
        return True


def quote(part: str) -> str:
    return urllib.parse.quote(part, safe="")


def books(server: ContentServer, library: str, ids: list[int]):
    """(id, metadata) for each id, None for a book deleted meanwhile."""
    for start in range(0, len(ids), BATCH):
        chunk = ids[start : start + BATCH]
        found = server.json(f"/ajax/books/{quote(library)}?ids={','.join(map(str, chunk))}")
        for book_id in chunk:
            yield book_id, found.get(str(book_id))


def check(server: ContentServer) -> Result:
    """Every book in every library the server shares, and the ones with a
    missing file, each as (library, id, title, formats)."""
    result = Result()
    for library in server.json("/ajax/library-info")["library_map"]:
        ids = server.json(f"/ajax/search/{quote(library)}?num={ALL_BOOKS}&query=")["book_ids"]
        result.books += len(ids)
        suspects = []
        for book_id, book in books(server, library, ids):
            book = book or {}
            missing = [
                fmt
                for fmt in book.get("formats") or []
                if not server.serves(fmt, book_id, library)
            ]
            if missing:
                suspects.append((book_id, book.get("title") or "", missing))
        # A book deleted, or a format removed, between the listing and its
        # /get answers 404 too. Only a format the library still lists counts.
        listed = {
            book_id: set((book or {}).get("formats") or [])
            for book_id, book in books(server, library, [s[0] for s in suspects])
        }
        for book_id, title, missing in suspects:
            if still := [fmt for fmt in missing if fmt in listed[book_id]]:
                result.broken.append((library, book_id, title, still))
    return result


class Metrics:
    """The last check's numbers, in Prometheus' text format."""

    def __init__(self, interval: int = 0, started: float = 0.0) -> None:
        self.lock = threading.Lock()
        self.interval = interval
        self.result: Result | None = None
        self.success: int | None = None
        # The start until a check ends, so a first check that hangs still
        # grows stale for the alert.
        self.finished = started

    def record(self, result: Result | None, finished: float) -> None:
        with self.lock:
            if result is not None:
                self.result = result
            self.success = int(result is not None)
            self.finished = finished

    def render(self) -> str:
        with self.lock:
            lines = []
            # Nothing until the first check has ended, so the alert sees no
            # data rather than a count of 0 it never measured.
            if self.result is not None:
                lines += gauge(
                    "calibre_checker_broken_entries",
                    "Library entries with a format the content server cannot serve.",
                    len(self.result.broken),
                )
                lines += gauge(
                    "calibre_checker_books_checked",
                    "Books the last successful check looked at.",
                    self.result.books,
                )
            if self.success is not None:
                lines += gauge(
                    "calibre_checker_last_run_success",
                    "1 when the last check finished, 0 when it failed.",
                    self.success,
                )
            lines += gauge(
                "calibre_checker_last_run_timestamp_seconds",
                "When the last check ended (the start before the first), as a Unix time.",
                self.finished,
            )
            # So an alert can tell a checker that stopped checking (a hang)
            # from one between checks, whatever the interval.
            lines += gauge(
                "calibre_checker_interval_seconds",
                "Time between checks that finish.",
                self.interval,
            )
            return "".join(line + "\n" for line in lines)


def gauge(name: str, help_text: str, value: float) -> list[str]:
    # str(), not :g, which would print a Unix time as 1.7e+09.
    return [f"# HELP {name} {help_text}", f"# TYPE {name} gauge", f"{name} {value}"]


def serve(metrics: Metrics, port: int) -> http.server.ThreadingHTTPServer:
    """Serve /metrics in a thread of its own; the caller shuts it down."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] != "/metrics":
                self.send_error(404)
                return
            body = metrics.render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            """Every scrape would otherwise be a line in the container's log."""

    server = http.server.ThreadingHTTPServer(("", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run_once(connect, metrics: Metrics) -> bool:
    """One check, logged and recorded. Whether it finished.

    connect() makes the ContentServer for this check, reading the password
    afresh: scripts/rotate-passwords.sh changes it while the checker runs.
    """
    try:
        result = check(connect())
    # HTTPException: a body cut short (IncompleteRead) when Calibre restarts
    # mid-answer, which is not an OSError.
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as error:
        log(f"check failed: {error}")
        metrics.record(None, time.time())
        return False
    for library, book_id, title, formats in result.broken:
        log(f"broken: {library} id {book_id} {title!r}, no file for {', '.join(formats)}")
    log(f"checked {result.books} book(s), {len(result.broken)} broken")
    metrics.record(result, time.time())
    return True


def log(message: str) -> None:
    print(f"[calibre-checker] {message}", flush=True)


class Stop:
    """A stop flag a signal handler can set.

    Not threading.Event: its set() takes the lock its wait() holds, so a
    signal landing inside wait() would deadlock the main thread on itself.
    A flag and one second sleeps take no lock, and a signal ends the sleep
    it lands in, so a stop still takes effect at once.
    """

    def __init__(self) -> None:
        self.flag = False

    def set(self) -> None:
        self.flag = True

    def is_set(self) -> bool:
        return self.flag

    def wait(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not self.flag and (left := end - time.monotonic()) > 0:
            time.sleep(min(1.0, left))
        return self.flag


def new_stop() -> Stop:
    """Set by TERM or INT, so a stop that arrives while the checker waits
    ends it at once; one during a check waits for the check."""
    stop = Stop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    return stop


def main(env: dict[str, str] | None = None, stop: Stop | None = None) -> int:
    env = os.environ if env is None else env
    # At least a minute each: 0 would rescan the library nonstop.
    interval = max(60, int(env.get("CALIBRE_CHECK_INTERVAL_SECONDS") or 604800))
    retry = max(10, int(env.get("CALIBRE_CHECK_RETRY_SECONDS") or 300))
    password_file = Path(env.get("CALIBRE_CHECK_PASSWORD_FILE") or "/run/secrets/calibre_password")
    url = env.get("CALIBRE_CHECK_URL") or "http://calibre-http:8081/calibre_content"
    user = env.get("CALIBRE_CHECK_USER") or "calibre"
    # A missing secret is a setup mistake: say so at once rather than as a
    # check that fails every few minutes.
    if not password_file.is_file():
        log(f"cannot read the content server password: no {password_file}")
        return 1

    def connect() -> ContentServer:
        return ContentServer(url, user, password_file.read_text().strip())

    metrics = Metrics(interval, time.time())
    http_server = serve(metrics, int(env.get("CALIBRE_CHECKER_METRICS_PORT") or 9890))
    if stop is None:
        stop = new_stop()
    log(f"checking {url} every {interval}s")
    while not stop.is_set():
        finished = run_once(connect, metrics)
        stop.wait(interval if finished else retry)
    http_server.shutdown()
    http_server.server_close()
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
