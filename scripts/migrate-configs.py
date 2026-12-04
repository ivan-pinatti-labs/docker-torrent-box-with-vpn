#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""Add settings a service's .env.example gained since its live copy was seeded.

A service's configs/<service>/.env is copied from its .env.example once, at
bootstrap, and never again, so a setting added to the example later reaches
new installs only. Each setting listed in ADDED is appended to the live file
when that file exists and sets no value for it; a value already there, set by
hand or by an earlier run, stays as it is. The live file is copied to
<file>.backup.<timestamp> before it changes.

Usage: scripts/migrate-configs.py [--check]

--check reports what would change and changes nothing, and says nothing when
nothing would. `make start` runs it that way; `make migrate_configs` and
`make update` run it for real.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

SETTING_LINE = re.compile(r"^\s*(?:export\s+)?(?P<name>[A-Z0-9_]+)\s*=")

# (live file, setting, the lines appended when it is missing). The lines are
# the ones the file's .env.example carries for it, comment included.
ADDED = [
    (
        "configs/gluetun/.env",
        "HEALTH_TARGET_ADDRESSES",
        [
            "",
            "### HEALTH CHECK",
            "# Added by `make update` (scripts/migrate-configs.py); see",
            "# configs/gluetun/.env.example for why (#607).",
            "HEALTH_TARGET_ADDRESSES=1.1.1.1:443,8.8.8.8:443",
        ],
    ),
]


def sets(lines: list[str], name: str) -> bool:
    """Whether lines assign name, the way compose's env_file reads them."""
    return any((m := SETTING_LINE.match(line)) and m["name"] == name for line in lines)


def write_atomically(path: Path, text: str) -> None:
    """Replace path with text, keeping its mode, never leaving it half written."""
    mode = path.stat().st_mode & 0o7777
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

    missing: dict[Path, list[tuple[str, list[str]]]] = {}
    for relative, name, added in ADDED:
        path = REPO_ROOT / relative
        if path.is_file() and not sets(path.read_text().splitlines(), name):
            missing.setdefault(path, []).append((name, added))

    if not missing:
        # `make start` runs --check on every start: quiet unless it has news.
        if not args.check:
            print("No service .env is missing a setting its .env.example added.")
        return 0

    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    for path, entries in missing.items():
        relative = path.relative_to(REPO_ROOT)
        names = ", ".join(name for name, _ in entries)
        if args.check:
            print(f"{relative} would gain {names}. Run 'make migrate_configs' to add it.")
            continue
        text = path.read_text()
        if text and not text.endswith("\n"):
            text += "\n"
        text += "".join(line + "\n" for _, added in entries for line in added)
        backup = path.with_name(f"{path.name}.backup.{stamp}")
        shutil.copy2(path, backup)
        write_atomically(path, text)
        print(f"{relative}: added {names}; the previous file is at {backup.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
