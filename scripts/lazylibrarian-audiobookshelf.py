#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""LazyLibrarian's custom notifier: tells Audiobookshelf an audiobook arrived.

Audiobookshelf sees a new book through its folder watcher or a library scan.
The watcher relies on file system change events, which a network share
mounted as DATA_FOLDER never delivers, so an audiobook LazyLibrarian imports
stays out of Audiobookshelf until someone scans (#549). LazyLibrarian runs
this script on its events (Settings, Notifications, Custom, which `make
wire_connections` points here), passing the event's fields as name and
value pairs: `Event "Added to Library" AuxInfo AudioBook BookName ...`.

On an audiobook added to the library it asks Audiobookshelf to scan each of
its book libraries, which only reads what changed. On LazyLibrarian's Test
button it lists the libraries, so a working setup shows as one. Anything
else it leaves alone. Audiobookshelf is reached on the apps network, with
the API key `make wire_connections` made, bind mounted read only.

Exit status: 0 when done or nothing to do, 1 when Audiobookshelf could not
be asked (LazyLibrarian logs the output either way).
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ADDED = "Added to Library"
TIMEOUT = 10


def fields(argv: list[str]) -> dict[str, str]:
    """The name and value pairs LazyLibrarian passes, as a dict."""
    return dict(zip(argv[0::2], argv[1::2], strict=False))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: urllib would carry the key along to wherever it
    points. A redirect is then an HTTPError, a failed request."""

    def redirect_request(self, *_args, **_kwargs):
        return None


# No proxy, whatever the environment says, and no redirect: the key is
# Audiobookshelf's root user's, and the request goes to a container next
# door, never out.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def ask(url: str, key: str, method: str, path: str) -> bytes:
    request = urllib.request.Request(  # noqa: S310 - the URL is the stack's own, http on the apps network
        url.rstrip("/") + path, method=method, headers={"Authorization": f"Bearer {key}"}
    )
    with OPENER.open(request, timeout=TIMEOUT) as response:
        return response.read()


def book_libraries(url: str, key: str) -> list[str]:
    """The ids of Audiobookshelf's libraries of books (not podcasts)."""
    # An answer with no list of libraries is no answer from Audiobookshelf.
    libraries = json.loads(ask(url, key, "GET", "/api/libraries"))["libraries"]
    if not isinstance(libraries, list):
        raise TypeError("libraries is not a list")
    return [lib["id"] for lib in libraries if lib.get("mediaType") == "book"]


def main(argv: list[str]) -> int:
    event = fields(argv)
    test = event.get("Event") == "Test"
    if not test and (event.get("Event") != ADDED or event.get("AuxInfo", "").lower() != "audiobook"):
        return 0
    url = os.environ.get("AUDIOBOOKSHELF_URL", "")
    key_file = os.environ.get("AUDIOBOOKSHELF_API_KEY_FILE", "/run/secrets/audiobookshelf_api_key")
    if not url:
        print("AUDIOBOOKSHELF_URL is not set, so Audiobookshelf cannot be told", file=sys.stderr)
        return 1
    try:
        with open(key_file, encoding="utf-8") as handle:
            key = handle.readline().strip()
    except OSError as error:
        print(f"could not read Audiobookshelf's API key: {error}", file=sys.stderr)
        return 1
    # urllib's errors are OSErrors, a reply cut short an HTTPException, and a
    # body that is no library list the rest.
    errors = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError)
    try:
        ids = book_libraries(url, key)
    except errors as error:
        print(f"could not ask Audiobookshelf to scan: {error}", file=sys.stderr)
        return 1
    if test:
        print(f"Audiobookshelf answers, with {len(ids)} book libraries")
        return 0
    # Each library on its own: one that fails leaves the others asked.
    failed = 0
    for library in ids:
        try:
            ask(url, key, "POST", f"/api/libraries/{urllib.parse.quote(library, safe='')}/scan")
        except errors as error:
            failed += 1
            print(f"could not ask Audiobookshelf to scan library {library}: {error}", file=sys.stderr)
    print(
        f"asked Audiobookshelf to scan {len(ids) - failed} of {len(ids)} book libraries"
        f" for {event.get('BookName', 'the audiobook')}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
