"""Unit tests for scripts/calibre-checker.py (#578).

A fake content server stands in for Calibre's: the same ajax paths and /get,
basic authentication, and a 404 for a format whose file is gone, which is
what calibre/srv/content.py answers (format_metadata finds no file, so
NoSuchFormat, so HTTPNotFound).
"""

import base64
import http.server
import json
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

pytestmark = pytest.mark.unit

USER, PASSWORD = "calibre", "fake-password"  # pragma: allowlist secret
WRONG_PASSWORD = "wrong"  # pragma: allowlist secret


class FakeCalibre:
    """Books by id, each {"title", "formats"}; files present unless listed."""

    def __init__(
        self,
        books,
        missing=(),
        deleted=(),
        get_status=None,
        empty=(),
        on_get=None,
        other=None,
    ):
        self.books = books
        # A second shared library, "other", with books of its own.
        self.libraries = {"my lib": books} | ({"other": other} if other else {})
        self.missing = set(missing)  # (book_id, fmt) with no file on disk
        self.deleted = set(deleted)  # found by the search, gone by /ajax/books
        self.get_status = get_status  # a status every /get answers instead
        self.empty = set(empty)  # (book_id, fmt) whose file is 0 bytes
        self.on_get = on_get  # called with (book_id, fmt) after each /get
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                expected = (
                    "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
                )
                if self.headers.get("Authorization") != expected:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="calibre"')
                    self.end_headers()
                    return
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                fake.requests.append((url.path, self.headers.get("Range")))
                parts = [
                    urllib.parse.unquote(p) for p in url.path.strip("/").split("/")
                ]
                if url.path == "/ajax/library-info":
                    return self.json(
                        {
                            "default_library": "my lib",
                            "library_map": {name: name for name in fake.libraries},
                        }
                    )
                if parts[:2] == ["ajax", "search"]:
                    return self.json({"book_ids": sorted(fake.libraries[parts[2]])})
                if parts[:2] == ["ajax", "books"]:
                    books = fake.libraries[parts[2]]
                    ids = [int(i) for i in query["ids"][0].split(",")]
                    return self.json(
                        {str(i): None if i in fake.deleted else books[i] for i in ids}
                    )
                if parts[0] == "get":
                    fmt, book_id, library = parts[1], int(parts[2]), parts[3]
                    assert book_id in fake.libraries[library]
                    if fake.on_get:
                        fake.on_get(book_id, fmt)
                    if fake.get_status:
                        body = b"" if fake.get_status == 206 else b"error"
                        return self.reply(fake.get_status, body)
                    if (book_id, fmt) in fake.missing:
                        return self.reply(404, b"No such format")
                    if (book_id, fmt) in fake.empty:
                        return self.reply(416, b"Range not satisfiable")
                    return self.reply(206, b"x")
                return self.reply(404, b"unknown path")

            def json(self, body):
                self.reply(200, json.dumps(body).encode())

            def reply(self, status, body):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def checker(load_script):
    return load_script("calibre-checker.py")


@pytest.fixture
def calibre():
    servers = []

    def make(*args, **kwargs):
        servers.append(FakeCalibre(*args, **kwargs))
        return servers[-1]

    yield make
    for server in servers:
        server.close()


BOOKS = {
    1: {"title": "Complete", "formats": ["EPUB", "PDF"]},
    2: {"title": "Half Imported", "formats": ["EPUB", "PDF"]},
    3: {"title": "Metadata Only", "formats": []},
    4: {"title": None, "formats": None},
    5: {"title": "Nothing Left", "formats": ["AZW3"]},
}


def test_finds_every_entry_with_a_missing_file(checker, calibre):
    fake = calibre(BOOKS, missing={(2, "PDF"), (5, "AZW3")})
    server = checker.ContentServer(fake.url, USER, PASSWORD)

    result = checker.check(server)

    assert result.books == 5
    assert result.broken == [
        ("my lib", 2, "Half Imported", ["PDF"]),
        ("my lib", 5, "Nothing Left", ["AZW3"]),
    ]
    # One byte of each format, never the whole file.
    gets = [(path, rng) for path, rng in fake.requests if path.startswith("/get/")]
    assert len(gets) == 5
    assert all(rng == "bytes=0-0" for _, rng in gets)


def test_asks_for_books_in_batches_and_skips_one_deleted_meanwhile(
    checker, calibre, monkeypatch
):
    monkeypatch.setattr(checker, "BATCH", 2)
    fake = calibre(BOOKS, missing={(5, "AZW3")}, deleted={5})
    server = checker.ContentServer(fake.url + "/", USER, PASSWORD)

    result = checker.check(server)

    assert result.broken == []
    batches = [path for path, _ in fake.requests if path.startswith("/ajax/books/")]
    assert len(batches) == 3


def test_a_success_with_no_byte_fails_the_check(checker, calibre):
    """A 206 cut short before its byte is not proof the file is there."""
    fake = calibre(BOOKS, get_status=206)

    with pytest.raises(checker.http.client.IncompleteRead):
        checker.check(checker.ContentServer(fake.url, USER, PASSWORD))


def test_a_server_error_on_a_file_fails_the_check(checker, calibre):
    fake = calibre(BOOKS, get_status=500)
    server = checker.ContentServer(fake.url, USER, PASSWORD)

    with pytest.raises(urllib.error.HTTPError):
        checker.check(server)


def test_an_empty_file_is_broken_too(checker, calibre):
    """A 0 byte file has no byte 0 to send: 416, and no reader opens it."""
    fake = calibre(BOOKS, empty={(1, "EPUB")})

    result = checker.check(checker.ContentServer(fake.url, USER, PASSWORD))

    assert result.broken == [("my lib", 1, "Complete", ["EPUB"])]


def test_a_book_or_format_removed_during_the_check_is_not_broken(checker, calibre):
    """Deleting a book in Calibre between the listing and its /get gives a
    404 too; only what the library still lists once asked again counts."""
    books = {k: dict(v) for k, v in BOOKS.items()}

    def remove(book_id, fmt):
        if (book_id, fmt) == (2, "PDF"):
            books[2]["formats"] = ["EPUB"]
        if book_id == 5:
            fake.deleted.add(5)

    fake = calibre(books, missing={(2, "PDF"), (5, "AZW3"), (1, "PDF")}, on_get=remove)

    result = checker.check(checker.ContentServer(fake.url, USER, PASSWORD))

    assert result.broken == [("my lib", 1, "Complete", ["PDF"])]


def test_a_body_cut_short_is_a_failed_check(checker, capsys):
    """Calibre restarting mid-answer: IncompleteRead is not an OSError."""

    def connect():
        raise checker.http.client.IncompleteRead(b"{")

    assert checker.run_once(connect, checker.Metrics()) is False
    assert "check failed:" in capsys.readouterr().out


def test_every_shared_library_is_checked(checker, calibre):
    other = {7: {"title": "Elsewhere", "formats": ["EPUB"]}}
    fake = calibre(BOOKS, missing={(7, "EPUB")}, other=other)

    result = checker.check(checker.ContentServer(fake.url, USER, PASSWORD))

    assert result.books == 6
    assert result.broken == [("other", 7, "Elsewhere", ["EPUB"])]


def test_metrics_wait_for_the_first_check(checker):
    """No count and no verdict before a check ends, but the start time and
    the interval, so a first check that hangs still grows stale."""
    text = checker.Metrics(604800, 1764720000).render()
    assert "calibre_checker_broken_entries" not in text
    assert "calibre_checker_last_run_success" not in text
    assert "calibre_checker_last_run_timestamp_seconds 1764720000\n" in text
    assert "calibre_checker_interval_seconds 604800\n" in text


def test_metrics_after_a_check_and_after_a_failed_one(checker):
    metrics = checker.Metrics(604800)
    metrics.record(checker.Result(books=7, broken=[(2, "x", ["PDF"])]), 1700000000.5)
    text = metrics.render()
    assert "calibre_checker_broken_entries 1\n" in text
    assert "calibre_checker_books_checked 7\n" in text
    assert "calibre_checker_last_run_success 1\n" in text
    assert "calibre_checker_interval_seconds 604800\n" in text
    assert "calibre_checker_last_run_timestamp_seconds 1700000000.5\n" in text
    assert "# TYPE calibre_checker_broken_entries gauge\n" in text

    metrics.record(None, 1700000100)
    text = metrics.render()
    # The last count stays; only the success flag says the latest failed.
    assert "calibre_checker_broken_entries 1\n" in text
    assert "calibre_checker_last_run_success 0\n" in text


def test_timestamp_keeps_whole_seconds(checker):
    lines = checker.gauge("x", "help", 1764720000)
    assert lines[-1] == "x 1764720000"


def test_serves_metrics_and_nothing_else(checker):
    metrics = checker.Metrics()
    metrics.record(checker.Result(books=3), 1764720000)
    server = checker.serve(metrics, 0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(base + "/metrics?x=1") as response:
            body = response.read().decode()
            assert response.headers["Content-Type"].startswith(
                "text/plain; version=0.0.4"
            )
        assert "calibre_checker_broken_entries 0\n" in body
        with pytest.raises(urllib.error.HTTPError) as error:
            opener.open(base + "/")
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_run_once_logs_and_records(checker, calibre, capsys):
    fake = calibre(BOOKS, missing={(2, "PDF"), (2, "EPUB")})
    metrics = checker.Metrics()

    assert (
        checker.run_once(
            lambda: checker.ContentServer(fake.url, USER, PASSWORD), metrics
        )
        is True
    )

    out = capsys.readouterr().out
    assert (
        "[calibre-checker] broken: my lib id 2 'Half Imported', no file for EPUB, PDF\n"
        in out
    )
    assert "[calibre-checker] checked 5 book(s), 1 broken\n" in out
    assert "calibre_checker_broken_entries 1\n" in metrics.render()


def test_run_once_records_a_refused_password_as_a_failed_check(
    checker, calibre, capsys
):
    fake = calibre(BOOKS)
    metrics = checker.Metrics()

    assert (
        checker.run_once(
            lambda: checker.ContentServer(fake.url, USER, "wrong"), metrics
        )
        is False
    )

    assert "[calibre-checker] check failed: HTTP Error 401" in capsys.readouterr().out
    assert "calibre_checker_last_run_success 0\n" in metrics.render()
    assert "calibre_checker_broken_entries" not in metrics.render()


def test_the_stop_flag_waits_until_set(checker):
    stop = checker.Stop()
    started = time.monotonic()
    assert stop.wait(0.05) is False
    assert time.monotonic() - started >= 0.05
    stop.set()
    assert stop.is_set()
    assert stop.wait(3600) is True


class OneShot(threading.Event):
    """A stop that arrives during the first wait, recording how long it was."""

    def __init__(self):
        super().__init__()
        self.waited = []

    def wait(self, timeout=None):
        self.waited.append(timeout)
        self.set()
        return True


def env_for(tmp_path, url, password=PASSWORD):  # pragma: allowlist secret
    (tmp_path / "password").write_text(password + "\n")
    return {
        "CALIBRE_CHECK_URL": url,
        "CALIBRE_CHECK_USER": USER,
        "CALIBRE_CHECK_PASSWORD_FILE": str(tmp_path / "password"),
        "CALIBRE_CHECK_INTERVAL_SECONDS": "3600",
        "CALIBRE_CHECK_RETRY_SECONDS": "5",
        "CALIBRE_CHECKER_METRICS_PORT": "0",
    }


def test_main_checks_then_waits_an_interval(checker, calibre, tmp_path, capsys):
    fake = calibre(BOOKS)
    stop = OneShot()

    assert checker.main(env_for(tmp_path, fake.url), stop) == 0

    assert stop.waited == [3600]
    out = capsys.readouterr().out
    assert f"[calibre-checker] checking {fake.url} every 3600s\n" in out
    assert "[calibre-checker] stopped\n" in out


def test_main_retries_sooner_after_a_failed_check(checker, calibre, tmp_path):
    fake = calibre(BOOKS)
    stop = OneShot()

    assert checker.main(env_for(tmp_path, fake.url, WRONG_PASSWORD), stop) == 0

    assert stop.waited == [10]


class TwoShots(OneShot):
    """Rotates the password during the first wait, stops during the second."""

    def __init__(self, password_file):
        super().__init__()
        self.password_file = password_file

    def wait(self, timeout=None):
        self.waited.append(timeout)
        if len(self.waited) == 1:
            self.password_file.write_text("rotated\n")
        else:
            self.set()
        return True


def test_main_reads_the_password_again_for_every_check(checker, calibre, tmp_path):
    """rotate-passwords.sh changes it in place while the checker runs."""
    fake = calibre(BOOKS)
    env = env_for(tmp_path, fake.url)
    stop = TwoShots(tmp_path / "password")

    assert checker.main(env, stop) == 0

    # The first check passed with the old password, the second was refused
    # with the new one the fake does not know, so it waits a retry.
    assert stop.waited == [3600, 10]


def test_a_password_file_gone_mid_run_is_a_failed_check(checker, tmp_path, capsys):
    missing = tmp_path / "gone"

    def connect():
        return checker.ContentServer("http://127.0.0.1:9", USER, missing.read_text())

    assert checker.run_once(connect, checker.Metrics()) is False
    assert "check failed:" in capsys.readouterr().out


def test_main_needs_the_password(checker, tmp_path, capsys):
    env = {"CALIBRE_CHECK_PASSWORD_FILE": str(tmp_path / "absent")}

    assert checker.main(env, OneShot()) == 1

    assert "cannot read the content server password" in capsys.readouterr().out


def test_main_defaults_and_its_own_stop(checker, monkeypatch, tmp_path):
    """With nothing set, the documented defaults; with no stop given, one
    that the signals set."""
    seen = {}
    stop = OneShot()
    monkeypatch.setenv("CALIBRE_CHECK_PASSWORD_FILE", str(tmp_path / "password"))
    (tmp_path / "password").write_text(PASSWORD)
    monkeypatch.setattr(checker, "new_stop", lambda: stop)
    monkeypatch.setattr(
        checker,
        "serve",
        lambda metrics, port: seen.setdefault("port", port) and Server(),
    )
    monkeypatch.setattr(
        checker,
        "run_once",
        lambda connect, metrics: seen.update(url=connect().url) or True,
    )

    assert checker.main() == 0

    assert seen == {"port": 9890, "url": "http://calibre-http:8081/calibre_content"}
    assert stop.waited == [604800]


class Server:
    def shutdown(self):
        pass

    def server_close(self):
        pass


def test_a_signal_sets_the_stop(checker):
    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        for signum in previous:
            stop = checker.new_stop()
            assert not stop.is_set()
            signal.getsignal(signum)(signum, None)
            assert stop.is_set()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
