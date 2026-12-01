"""Check the `cross-review` target of the Makefile.

The tests run without make, so they read the Makefile: the recipe has to stay
the manual stage hook over all files, and the target has to stay phony.
"""

from __future__ import annotations

import re
from pathlib import Path

MAKEFILE = Path(__file__).resolve().parents[2] / "Makefile"
TEXT = MAKEFILE.read_text()


def recipe(target):
    """The recipe lines of a target, without the leading tab."""
    head = rf"^{re.escape(target)}:.*\n"
    match = re.search(head + r"((?:\t.*(?:\n|$))*)", TEXT, re.MULTILINE)
    assert match, f"no {target} target"
    return [line[1:] for line in match.group(1).splitlines()]


def test_cross_review_runs_the_manual_hook_over_all_files():
    # The hook runs only in the manual stage, and --all-files keeps
    # pre-commit from setting unstaged changes aside, so the hook can refuse
    # a dirty tree.
    assert recipe("cross-review") == [
        "pre-commit run cross-review --hook-stage manual --all-files"
    ]


def test_cross_review_is_phony():
    phony = re.findall(r"^\.PHONY:(.*)$", TEXT, re.MULTILINE)
    assert any("cross-review" in line.split() for line in phony)
