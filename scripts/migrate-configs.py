#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""Add settings a service's .env.example gained since its live copy was seeded.

A service's $CONFIG_FOLDER/<service>/.env is copied from its .env.example
once, at bootstrap, and never again, so a setting added to the example later
reaches new installs only. Each setting listed in ADDED is appended to the
live file when that file exists and sets no value for it; a value already
there, set by hand or by an earlier run, stays as it is. Where an earlier
release took the setting from the root .env under another name, a value set
that way is the one carried over. The live file is copied to
<file>.backup.<timestamp> (private, like the file) before it changes, and a
symlinked file is written through its link.

CONFIG_FOLDER and the earlier names come from the environment, which the
Makefile fills from .env.

Usage: scripts/migrate-configs.py [--check]

--check reports what would change and changes nothing. Either way it says
nothing when nothing is missing. `make start`, `make migrate_configs` and
`make update` run it for real; gluetun takes what it adds when its container
is next created, which `make start` and `make update` do after it.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# KEY=value, and the KEY: value form compose's env_file also reads.
SETTING_LINE = re.compile(r"^\s*(?:export\s+)?(?P<name>[A-Z0-9_]+)\s*[=:]\s*(?P<value>.*)$")


class Added:
    """A setting to append to <CONFIG_FOLDER>/<service>/.env when it is missing:
    the example's setting line, with a short comment pointing at the example
    for the reasons (a test holds the value to the example's)."""

    def __init__(self, service: str, name: str, value: str, comment: list[str], earlier: str = ""):
        self.service = service
        self.name = name
        self.value = value
        self.comment = comment
        # The root .env name an earlier release read it from, if any.
        self.earlier = earlier

    def lines(self) -> list[str]:
        value = os.environ.get(self.earlier, "") if self.earlier else ""
        return [*self.comment, f"{self.name}={value or self.value}"]


ADDED = [
    Added(
        "gluetun",
        "HEALTH_TARGET_ADDRESSES",
        "1.1.1.1:443,8.8.8.8:443",
        [
            "",
            "### HEALTH CHECK",
            "# Added by scripts/migrate-configs.py (make start, make update); see",
            "# configs/gluetun/.env.example for why (#607).",
        ],
        earlier="GLUETUN_HEALTH_TARGET_ADDRESSES",
    ),
]


def config_folder() -> Path:
    folder = Path(os.environ.get("CONFIG_FOLDER") or "configs")
    return folder if folder.is_absolute() else REPO_ROOT / folder


def sets(lines: list[str], name: str) -> bool:
    """Whether lines give name a value, the way compose's env_file reads them.
    The last assignment wins, and an empty one is no value: gluetun reads it
    as unset and uses its own default."""
    values = [m["value"] for line in lines if (m := SETTING_LINE.match(line)) and m["name"] == name]
    return bool(values) and values[-1].strip().strip("\"'") != ""


def write_atomically(path: Path, text: str, mode: int) -> None:
    """Write path with text and mode, never leaving it half written or, while
    it is being written, readable beyond its owner."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report only, change nothing")
    args = parser.parse_args(argv)

    missing: dict[Path, list[Added]] = {}
    for added in ADDED:
        path = config_folder() / added.service / ".env"
        if path.is_file() and not sets(path.read_text().splitlines(), added.name):
            missing.setdefault(path, []).append(added)

    if not missing:
        # `make start` runs it on every start: quiet unless it has news.
        return 0

    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    for path, entries in missing.items():
        names = ", ".join(added.name for added in entries)
        if args.check:
            print(f"{path} lacks {names}; 'make migrate_configs' adds what is missing.")
            continue
        # A symlinked .env is changed where it points, and the link stays.
        target = path.resolve()
        original = target.read_text()
        mode = target.stat().st_mode & 0o7777
        text = original if not original or original.endswith("\n") else original + "\n"
        text += "".join(line + "\n" for added in entries for line in added.lines())
        backup = path.with_name(f"{path.name}.backup.{stamp}")
        write_atomically(backup, original, mode)
        write_atomically(target, text, mode)
        print(f"{path}: added {names}; the previous file is at {backup.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
