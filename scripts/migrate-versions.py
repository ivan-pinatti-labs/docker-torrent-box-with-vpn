#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
"""Clear the image pins an older .env still carries, so versions.env applies.

Image versions used to live in .env, a gitignored copy of .env.example made
once at setup. Renovate bumped .env.example, so every update stopped there and
a deployment pulling main kept running the images its .env named on the day it
was seeded. The pins now live in the committed versions.env, which the
Makefile reads before .env. Any pin left in .env still wins over it, which is
what makes a deliberate hold possible and also what keeps a stale copy alive.

This tells the two apart. A pin in .env with a comment line starting `# hold`
directly above it is a hold and stays. Every other line in .env that sets a
variable versions.env pins is a stale copy and goes, together with the
`# renovate:` annotation directly above it, which only ever meant something in
.env.example. .env is copied to .env.backup.<timestamp> first.

Usage: scripts/migrate-versions.py [--check]

--check reports what would change and changes nothing. `make start` runs it
that way, so a deployment that pulled without migrating is told why its images
did not move. `make migrate_versions` and `make update` run it for real.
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
ENV_FILE = REPO_ROOT / ".env"
VERSIONS_FILE = REPO_ROOT / "versions.env"

PIN_LINE = re.compile(r"^(?P<name>[A-Z0-9_]+_VERSION)=(?P<value>.*)$")
SETTING_LINE = re.compile(r"^\s*(?:export\s+)?(?P<name>[A-Z0-9_]+)\s*=\s*(?P<value>.*)$")
HOLD_LINE = re.compile(r"^#\s*hold\b", re.IGNORECASE)
ANNOTATION_LINE = re.compile(r"^#\s*renovate:")

# Settings renamed in .env.example since a .env was seeded from it: the old
# name's value moves to the new one, so a customized value survives the
# rename. Scheduled services are named cron_<job> (#577).
RENAMED = {
    f"LOG_ROTATOR_{suffix}": f"CRON_LOG_ROTATOR_{suffix}"
    for suffix in ("UID", "GID", "PROFILE", "CPUS", "MEMORY", "VERSION")
}


def rename(env_lines: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """The .env lines with renamed settings moved, and each (old, new) moved.

    Read the way make, compose and scripts/lib/dotenv.sh read .env: an
    optional `export`, spaces around `=`, and the last assignment wins. So
    only an old name's last line becomes the new name, and only when the new
    name is not set anywhere; every other old line is dropped, together with a
    `# hold` or `# renovate:` comment directly above it, which would otherwise
    end up above the next line and be read as that line's. An old name that
    the new one is already set and another line still refers to stays as it
    is: dropped, the reference would point at nothing, and renamed, a line
    like CRON_LOG_ROTATOR_UID=${LOG_ROTATOR_UID} would refer to itself.
    """
    names = [m["name"] if (m := SETTING_LINE.match(line)) else None for line in env_lines]
    last = {name: index for index, name in enumerate(names) if name}
    kept_old = {
        old
        for old, new in RENAMED.items()
        if old in last
        and new in last
        and any(
            names[index] != old and reference_to(old).search(line)
            for index, line in enumerate(env_lines)
        )
    }
    drop: set[int] = set()
    replaced: dict[int, str] = {}
    moved = []
    for index, name in enumerate(names):
        new = RENAMED.get(name or "")
        if new is None or name in kept_old:
            continue
        if index == last[name]:
            moved.append((name, new))
        if index == last[name] and new not in last:
            value = SETTING_LINE.match(env_lines[index])["value"]
            replaced[index] = f"{new}={value}"
            continue
        drop.add(index)
        above = env_lines[index - 1] if index else ""
        if HOLD_LINE.match(above) or ANNOTATION_LINE.match(above):
            drop.add(index - 1)
    lines = [
        replaced.get(index, line) for index, line in enumerate(env_lines) if index not in drop
    ]
    # A value that refers to a renamed old name (LOG_ROTATOR_GID=${LOG_ROTATOR_UID})
    # follows it to the new one, or it would point at a name no longer set.
    # Only the name changes, so ${LOG_ROTATOR_UID:-1504} keeps its default.
    for old, _ in moved:
        lines = [reference_to(old).sub(r"\g<1>" + RENAMED[old], line) for line in lines]
    return lines, moved


def reference_to(name: str) -> re.Pattern:
    """$NAME or ${NAME...}, the name alone as group 2, what precedes it as 1."""
    return re.compile(r"(\$\{?)(" + re.escape(name) + r")(?![A-Za-z0-9_])")


def read_pins(path: Path) -> dict[str, str]:
    """Every `<NAME>_VERSION=<value>` in path, by name."""
    pins = {}
    for line in path.read_text().splitlines():
        match = PIN_LINE.match(line)
        if match:
            pins[match["name"]] = match["value"]
    return pins


def plan(env_lines: list[str], pins: dict[str, str]) -> tuple[list[str], list[tuple[str, str, str]]]:
    """The .env lines to keep, and one (name, value, verdict) per pin found.

    The verdict is "held", "stale" (differs from versions.env) or "same".
    """
    drop: set[int] = set()
    found = []
    for index, line in enumerate(env_lines):
        match = PIN_LINE.match(line)
        if not match or match["name"] not in pins:
            continue
        above = env_lines[index - 1] if index else ""
        if HOLD_LINE.match(above):
            found.append((match["name"], match["value"], "held"))
            continue
        verdict = "same" if match["value"] == pins[match["name"]] else "stale"
        found.append((match["name"], match["value"], verdict))
        drop.add(index)
        if ANNOTATION_LINE.match(above):
            drop.add(index - 1)
    kept = [line for index, line in enumerate(env_lines) if index not in drop]
    return kept, found


def short(value: str) -> str:
    """A pin without its digest, which is too long for a report line."""
    return value.split("@", 1)[0] or "(empty)"


def report(found: list[tuple[str, str, str]], pins: dict[str, str], check: bool) -> None:
    removing = "would remove" if check else "removed"
    for name, value, verdict in found:
        if verdict == "held":
            print(f"  {name}: {short(value)}, held (versions.env has {short(pins[name])})")
        elif verdict == "same":
            print(f"  {name}: {short(value)}, {removing}, same as versions.env")
        elif short(value) == short(pins[name]):
            print(f"  {name}: {short(value)}, {removing}, versions.env pins that tag to another digest")
        else:
            print(f"  {name}: {short(value)}, {removing}, versions.env has {short(pins[name])}")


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

    if not VERSIONS_FILE.is_file():
        print(f"ERROR: {VERSIONS_FILE.name} not found; it is committed, so the checkout is incomplete.", file=sys.stderr)
        return 1
    if not ENV_FILE.is_file():
        print(f"No {ENV_FILE.name} yet, nothing to migrate.")
        return 0

    pins = read_pins(VERSIONS_FILE)
    text = ENV_FILE.read_text()
    renamed_lines, moved = rename(text.splitlines())
    kept, found = plan(renamed_lines, pins)
    removed = [entry for entry in found if entry[2] != "held"]

    if moved:
        verb = "would rename" if args.check else "renamed"
        print(f"{ENV_FILE.name} uses setting names that have changed:")
        for old, new in moved:
            print(f"  {old}: {verb} to {new}")
        if args.check:
            print("Run 'make migrate_versions' to rename them (it backs .env up first).")

    if not removed and (args.check or not moved):
        if found:
            print(f"{ENV_FILE.name} holds {len(found)} image pin(s) back on purpose:")
            report(found, pins, args.check)
        elif not args.check:
            print(f"{ENV_FILE.name} carries no image pins; versions.env applies as committed.")
        return 0

    if args.check:
        print(f"NOTICE: {ENV_FILE.name} still pins {len(removed)} image(s), which override versions.env:")
        report(found, pins, args.check)
        print("Run 'make migrate_versions' to clear them (it backs .env up first), or")
        print("mark one you mean to keep with a '# hold' comment line directly above it.")
        return 0

    backup = ENV_FILE.with_name(f"{ENV_FILE.name}.backup.{time.strftime('%Y-%m-%d-%H%M%S')}")
    shutil.copy2(ENV_FILE, backup)
    new_text = "\n".join(kept)
    if kept and text.endswith("\n"):
        new_text += "\n"
    write_atomically(ENV_FILE, new_text)
    if removed:
        print(f"Cleared {len(removed)} image pin(s) from {ENV_FILE.name}; versions.env applies to them now:")
        report(found, pins, args.check)
    print(f"The previous {ENV_FILE.name} is at {backup.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
