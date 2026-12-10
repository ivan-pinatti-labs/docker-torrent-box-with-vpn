#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""Add settings a service's .env.example gained since its live copy was seeded.

A service's $CONFIG_FOLDER/<service>/.env is copied from its .env.example
once, at bootstrap, and never again, so a setting added to the example later
reaches new installs only. Each setting listed in ADDED is appended to the
live file when that file exists and sets no value for it; a value already
there, set by hand or by an earlier run, stays as it is. So does one set in
the root .env, which the service's env_file reads first, while the live file
does not assign the setting at all. Where an earlier
release took the setting from the root .env under another name, a value set
that way is the one carried over. The live file is copied to
<file>.backup.<timestamp> (private, like the file) before it changes, and a
symlinked file is written through its link.

CONFIG_FOLDER and the earlier names come from the environment, each as
MIGRATE_<name>, which the Makefile fills from .env, or as <name> itself.

Usage: scripts/migrate-configs.py [--check]

--check reports what would change and changes nothing. Either way it says
nothing when nothing is missing. `make start`, `make migrate_configs` and
`make update` run it for real. A container takes what it adds when it is next
created: `make update` takes the stack down first, so it is; a `make start`
on a container that already exists keeps it as it is until `make down`.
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
        value = setting(self.earlier) if self.earlier else ""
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
    Added(
        "gluetun",
        "HTTP_CONTROL_SERVER_LOG",
        "off",
        [
            "",
            "### CONTROL SERVER LOG",
            "# Added by scripts/migrate-configs.py (make start, make update); see",
            "# configs/gluetun/.env.example for why (#667).",
        ],
    ),
]


def setting(name: str) -> str:
    """A .env setting as the Makefile passes it (MIGRATE_<name>, a name of its
    own so compose never sees it), else as <name> for a run by hand."""
    return os.environ.get(f"MIGRATE_{name}", os.environ.get(name, "")).strip()


def config_folder() -> Path:
    # make keeps the quotes a .env value may carry (CONFIG_FOLDER='./configs').
    folder = Path(setting("CONFIG_FOLDER").strip("\"'") or "configs")
    return folder if folder.is_absolute() else REPO_ROOT / folder


def assigns(lines: list[str], name: str) -> bool:
    """Whether lines assign name at all, even to an empty value."""
    return any((m := SETTING_LINE.match(line)) and m["name"] == name for line in lines)


def sets(lines: list[str], name: str) -> bool:
    """Whether lines give name a value, the way compose's env_file reads them.
    The last assignment wins, and an empty one is no value: gluetun reads it
    as unset and uses its own default."""
    values = [m["value"] for line in lines if (m := SETTING_LINE.match(line)) and m["name"] == name]
    return bool(values) and unquoted(values[-1]) != ""


def unquoted(value: str) -> str:
    """A value as env_file reads it: inside its quotes, or up to a ` #` comment."""
    value = value.strip()
    if value[:1] in ("'", '"'):
        end = value.find(value[0], 1)
        return value[1:end] if end > 0 else value[1:]
    return "" if value.startswith("#") else value.split(" #", 1)[0].strip()


def has_acl(path: Path) -> bool:
    """Whether path carries a POSIX access ACL (or the check cannot tell)."""
    try:
        return "system.posix_acl_access" in os.listxattr(path)
    except (OSError, AttributeError):  # no listxattr off Linux
        return True


def write_atomically(path: Path, text: str, mode: int, group: int, new: bool = False) -> None:
    """Write path with text, mode and group, never leaving it half written or,
    while it is written, readable beyond its owner. Where the group cannot be
    kept, nobody but the owner gets to read it. With new, an existing path is
    never replaced: FileExistsError instead."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(text)
        try:
            os.chown(temporary, -1, group)
        except OSError:
            mode &= 0o700
        os.chmod(temporary, mode)
        if new:
            # link() refuses an existing name, where replace() would overwrite it.
            os.link(temporary, path)
        else:
            os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    if new:
        os.unlink(temporary)


def write_backup(path: Path, stamp: str, text: str, mode: int, group: int) -> Path:
    """A new <file>.backup.<stamp>[-N] holding text, never one already there:
    two runs in the same second each keep the file as they found it."""
    for attempt in range(1000):
        backup = path.with_name(f"{path.name}.backup.{stamp}" + (f"-{attempt}" if attempt else ""))
        try:
            write_atomically(backup, text, mode, group, new=True)
            return backup
        except FileExistsError:
            continue
    raise FileExistsError(f"no free backup name for {path}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report only, change nothing")
    args = parser.parse_args(argv)

    # gluetun's env_file reads the root .env first and its own file second.
    # Its own file decides once it assigns the name, even to an empty value;
    # until then a value in the root is the one gluetun gets, and an append
    # would override it.
    root = REPO_ROOT / ".env"
    root_lines = root.read_text().splitlines() if root.is_file() else []
    missing: dict[Path, list[Added]] = {}
    for added in ADDED:
        path = config_folder() / added.service / ".env"
        if not path.is_file():
            continue
        lines = path.read_text().splitlines()
        if assigns(lines, added.name):
            needed = not sets(lines, added.name)
        else:
            needed = not sets(root_lines, added.name)
        if needed:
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
        status = target.stat()
        mode, group = status.st_mode & 0o7777, status.st_gid
        # With an ACL, the group bits are its mask, not what the group may
        # read; a new file would not carry the ACL, so it is owner only.
        if has_acl(target):
            mode &= 0o700
        text = original if not original or original.endswith("\n") else original + "\n"
        text += "".join(line + "\n" for added in entries for line in added.lines())
        backup = write_backup(path, stamp, original, mode, group)
        write_atomically(target, text, mode, group)
        print(f"{path}: added {names}; the previous file is at {backup.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
