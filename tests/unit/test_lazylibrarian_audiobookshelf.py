"""Unit tests for scripts/lazylibrarian-audiobookshelf.py, LazyLibrarian's
custom notifier that asks Audiobookshelf to scan for a new audiobook (#549).

The script's opener is replaced with a stand in that answers from a table and
records each request, so nothing reaches a network.
"""

# cspell:words Fodd
import http.client
import io
import json
import urllib.error

import pytest

pytestmark = pytest.mark.unit

URL = "http://audiobookshelf-http:13378"
LIBRARIES = {
    "libraries": [
        {"id": "lib-books", "mediaType": "book"},
        {"id": "lib/odd", "mediaType": "book"},
        {"id": "lib-pods", "mediaType": "podcast"},
    ]
}
ADDED = ["Event", "Added to Library", "AuxInfo", "AudioBook", "BookName", "Dune"]


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


@pytest.fixture
def notifier(load_script, tmp_path, monkeypatch):
    module = load_script("lazylibrarian-audiobookshelf.py")
    key = tmp_path / "api_key"
    key.write_text("abs-key\n")
    monkeypatch.setenv("AUDIOBOOKSHELF_URL", URL + "/")
    monkeypatch.setenv("AUDIOBOOKSHELF_API_KEY_FILE", str(key))
    module.calls = []
    module.answers = {"GET /api/libraries": json.dumps(LIBRARIES).encode()}

    def urlopen(request, timeout):
        assert timeout == module.TIMEOUT
        line = f"{request.get_method()} {request.full_url.removeprefix(URL)}"
        module.calls.append((line, request.get_header("Authorization")))
        answer = module.answers.get(line, b"OK")
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    monkeypatch.setattr(module.OPENER, "open", urlopen)
    return module


def test_an_added_audiobook_scans_every_book_library(notifier, capsys):
    assert notifier.main(ADDED) == 0
    assert [line for line, _ in notifier.calls] == [
        "GET /api/libraries",
        "POST /api/libraries/lib-books/scan",
        "POST /api/libraries/lib%2Fodd/scan",
    ]
    assert {auth for _, auth in notifier.calls} == {"Bearer abs-key"}
    assert (
        "asked Audiobookshelf to scan 2 of 2 book libraries for Dune"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["Event", "Added to Library", "AuxInfo", "eBook"],
        ["Event", "Started Download", "AuxInfo", "AudioBook"],
        ["Event", "Added to Library"],
        [],
    ],
)
def test_anything_else_is_left_alone(notifier, argv):
    assert notifier.main(argv) == 0
    assert notifier.calls == []


def test_the_test_button_only_lists(notifier, capsys):
    assert notifier.main(["Event", "Test", "AuxInfo", "eBook"]) == 0
    assert [line for line, _ in notifier.calls] == ["GET /api/libraries"]
    assert "Audiobookshelf answers, with 2 book libraries" in capsys.readouterr().out


def test_a_lowercase_type_counts(notifier):
    assert notifier.main(["Event", "Added to Library", "AuxInfo", "audiobook"]) == 0
    assert len(notifier.calls) == 3


def test_no_url_is_said(notifier, monkeypatch, capsys):
    monkeypatch.delenv("AUDIOBOOKSHELF_URL")
    assert notifier.main(ADDED) == 1
    assert "AUDIOBOOKSHELF_URL is not set" in capsys.readouterr().err


def test_no_key_is_said(notifier, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AUDIOBOOKSHELF_API_KEY_FILE", str(tmp_path / "missing"))
    assert notifier.main(ADDED) == 1
    assert "could not read Audiobookshelf's API key" in capsys.readouterr().err
    assert notifier.calls == []


@pytest.mark.parametrize(
    "answer",
    [
        urllib.error.URLError("unreachable"),
        TimeoutError("timed out"),
        b"not json",
        b'{"libraries": [{"mediaType": "book"}]}',
        b'{"libraries": 5}',
        b"[]",
    ],
)
def test_an_unusable_answer_fails(notifier, capsys, answer):
    notifier.answers["GET /api/libraries"] = answer
    assert notifier.main(ADDED) == 1
    assert "could not ask Audiobookshelf to scan" in capsys.readouterr().err


def test_a_failed_scan_fails(notifier, capsys):
    notifier.answers["POST /api/libraries/lib-books/scan"] = urllib.error.HTTPError(
        URL, 403, "Forbidden", {}, None
    )
    assert notifier.main(ADDED) == 1
    out, err = capsys.readouterr()
    assert "could not ask Audiobookshelf to scan library lib-books" in err
    # The next library is still asked.
    assert "POST /api/libraries/lib%2Fodd/scan" in [line for line, _ in notifier.calls]
    assert "asked Audiobookshelf to scan 1 of 2 book libraries" in out


def test_the_default_key_file_is_the_compose_secret(load_script, monkeypatch):
    module = load_script("lazylibrarian-audiobookshelf.py")
    monkeypatch.setenv("AUDIOBOOKSHELF_URL", URL)
    monkeypatch.delenv("AUDIOBOOKSHELF_API_KEY_FILE", raising=False)
    opened = []
    monkeypatch.setattr(
        "builtins.open",
        lambda path, **_: opened.append(path) or (_ for _ in ()).throw(OSError()),
    )
    assert module.main(ADDED) == 1
    assert opened == ["/run/secrets/audiobookshelf_api_key"]


def test_a_reply_cut_short_leaves_the_next_library_asked(notifier, capsys):
    notifier.answers["POST /api/libraries/lib-books/scan"] = http.client.IncompleteRead(
        b"O", 1
    )
    assert notifier.main(ADDED) == 1
    assert "POST /api/libraries/lib%2Fodd/scan" in [line for line, _ in notifier.calls]


def test_no_proxy_ever_carries_the_key(load_script, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:3128")
    module = load_script("lazylibrarian-audiobookshelf.py")
    handlers = [
        h
        for h in module.OPENER.handlers
        if isinstance(h, module.urllib.request.ProxyHandler)
    ]
    # An empty ProxyHandler takes the place of the default one, which reads
    # the environment; it has nothing to handle, so the opener keeps none.
    assert not any(h.proxies for h in handlers)


@pytest.mark.parametrize("answer", [b'{"status": "ok"}', b'{"libraries": {}}'])
def test_an_answer_with_no_library_list_fails(notifier, capsys, answer):
    notifier.answers["GET /api/libraries"] = answer
    assert notifier.main(["Event", "Test"]) == 1
    assert "could not ask Audiobookshelf to scan" in capsys.readouterr().err


def test_no_redirect_is_followed(load_script):
    module = load_script("lazylibrarian-audiobookshelf.py")
    handler = module.NoRedirect()
    assert (
        handler.redirect_request(None, None, 302, "Found", {}, "http://elsewhere/")
        is None
    )
    assert any(isinstance(h, module.NoRedirect) for h in module.OPENER.handlers)
