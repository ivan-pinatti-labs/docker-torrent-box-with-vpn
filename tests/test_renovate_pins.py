"""Static checks that every pinned container image is actually watched.

A pin and a watched pin look identical in `versions.env` (`.env.example`, at the
time). Twelve pins sat there with no `# renovate:` annotation above them, so
nothing bumped them and they froze, several for more than a year, while the
file still read as fully pinned. Nothing in the repository said so, which is
the only reason it lasted. These tests make that state fail on the pull
request that introduces it.

Three ways a pin goes quiet without looking wrong, one test each. No
annotation at all, so Renovate never sees the variable. An annotation the
customManager's regex cannot parse, which reads as watched to a person and is
invisible to the bot. A `packageRules` entry naming a package no annotation
declares: one rule listed five observability images by bare repository name
while the annotations are registry-qualified, so it matched zero of its five
members, and another named `ghcr.io/tprasadtp/protonwire`, which this
repository has never pulled.

A fourth way needs no mistake at all: an annotated image from a registry
other than Docker Hub, which the seven day window holds forever because
Renovate reads a release date from Docker Hub alone. Those have to be on the
list in docs/MANUAL_IMAGE_RELEASES.md that is released by hand, and a test checks
that each one is.

Marked `prerequisites` rather than carrying a marker of its own, so
`make test_prerequisites` picks it up. That target is what the `Prerequisite
Checks` job in .github/workflows/pull-request-validation.yml runs, so these
gate every pull request without waiting on the integration suite, which is the
point: an unwatched pin is a review-time mistake, not a runtime failure.

No containers and no stack state, so they need no stack either:
    make test_prerequisites
"""

import re
import sys
from pathlib import Path

import json5
import pytest
import yaml

from conftest import REPO_ROOT

pytestmark = pytest.mark.prerequisites

# The committed file every image pin lives in, and nothing else. PYTHON_VERSION
# and STORAGE_CIFS_VERSION are named exactly like image pins and are not images
# (one feeds actions/setup-python, the other is an SMB protocol level), which is
# why they stay in .env.example and out of this file.
VERSIONS_FILE = REPO_ROOT / "versions.env"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
RENOVATE_CONFIG = REPO_ROOT / ".github" / "renovate.json5"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
MAKEFILE = REPO_ROOT / "Makefile"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
RELEASES_RUNBOOK = REPO_ROOT / "docs" / "MANUAL_IMAGE_RELEASES.md"
HELD_TABLE_HEADING = "## Held images"

# Tags deliberately left on a channel rather than a version. There is no
# version here for Renovate to bump, so an annotation would only produce
# lookup failures on the dashboard. Every entry has to keep earning its place:
# test_exemption_still_covers_something fails when one names a variable
# versions.env no longer defines.
FLOATING = {
    "NGINX_VERSION": "stable-alpine is a channel tag, not a version",
    "PLEX_VERSION": (
        "not in the default stack (PLEX_PROFILE=disabled); latest is also a "
        "channel tag with no digest to pin anyway"
    ),
}

# Annotated pins that must not carry a digest, each with the reason, and each
# backed by a `pinDigests: false` rule in renovate.json5. The case that has
# come up is a variable used both as the tag of a locally built wrapper image
# and as the BASE_VERSION build arg the wrapper's Dockerfile pulls its base
# with. A reference carrying both a tag and a digest cannot name a locally
# built image: `podman build -t probe:1.0@sha256:0000...` exits 125 with
# "Docker references with both a tag and digest are currently not supported".
#
# Empty now. LAZYLIBRARIAN_VERSION (2026-09-03) and MYLAR_VERSION (#106) both
# came off by splitting the two uses: each wrapper's own image is tagged
# `local` in docker-compose-servarr.yml, leaving the variable to name only the
# base, which can then carry a digest.
NO_DIGEST: dict[str, str] = {}

# Pins with no service in any compose file, so there is no image reference to
# check an annotation's depName against. Kept as an explicit exemption rather
# than skipped silently, so the day a service appears the omission surfaces.
NO_SERVICE = {
    "JACKETT_VERSION": (
        "legacy app, kept for existing setups; no service block in any compose "
        "file, only a commented port mapping in docker-compose-vpn.yml"
    ),
}

# Volumes mounted from here mark a service as running patched code.
PATCH_MOUNT_PREFIX = "./patches/"

# The two locally built wrappers. Their compose `image:` names a tag this
# repository builds, not something a registry serves, so the image an
# annotation has to describe is the wrapper's base instead.
LOCAL_BUILD_DOCKERFILES = {
    "LAZYLIBRARIAN_VERSION": "build/lazylibrarian/Dockerfile",
    "MYLAR_VERSION": "build/mylar/Dockerfile",
}

# `#?` on both patterns is load-bearing. The notifiarr service in
# docker-compose-servarr.yml is commented out in full, and NOTIFIARR_VERSION
# still rots exactly like a live pin: a commented service is one uncomment away
# from running, and the pin it comes back with is whatever was frozen here.
IMAGE_LINE = re.compile(r"^\s*#?\s*image:\s*(?P<ref>\S+):\$\{(?P<var>[A-Z0-9_]+)\}\s*$")
BUILD_ARG_LINE = re.compile(r"^\s*#?\s*BASE_VERSION:\s*\$\{(?P<var>[A-Z0-9_]+)\}\s*$")

# The FROM that consumes BASE_VERSION, not the first FROM in the file.
# build/lazylibrarian/Dockerfile is multi stage and its first stage pulls
# docker.io/linuxserver/mods, so taking the first FROM would compare an
# annotation against the wrong image entirely.
FROM_BASE_VERSION = re.compile(r"^FROM\s+(?P<ref>\S+):\$\{BASE_VERSION\}", re.MULTILINE)

# Any `# renovate:` comment declaring a depName, wherever it sits and whatever
# else it carries. Deliberately looser than the customManager regexes: this is
# what a reader would call an annotation, and comparing it against what the
# config can actually parse is the whole of
# test_renovate_regex_matches_every_annotation.
ANNOTATION = re.compile(r"#\s*renovate:.*?\bdepName=(\S+)")
# The image a Dockerfile FROM names literally, without its tag or digest; one
# built from a variable (`${BASE_VERSION}` and the like) names nothing here.
FROM_IMAGE = re.compile(
    r"^FROM\s+(?:--\S+\s+)*([^\s:@$]+(?:/[^\s:@$]+)*)(?::[^\s@$]+)?(?:@\S+)?(?:\s|$)",
    re.MULTILINE,
)

DIGEST_SUFFIX = re.compile(r"@sha256:[0-9a-f]{64}$")


def _versions_block() -> list[str]:
    """Every line of versions.env, which holds the image pins and nothing else."""
    return VERSIONS_FILE.read_text().splitlines()


def _pins() -> dict[str, str]:
    """Every `<NAME>_VERSION=<value>` in the versions block, by variable name.

    The `_VERSION` suffix rather than every assignment in the block, so a
    variable dropped in here that is not a version does not start demanding an
    annotation it has no use for.
    """
    pins = {}
    for line in _versions_block():
        match = re.match(r"^(?P<var>[A-Z0-9_]+_VERSION)=(?P<value>.*)$", line)
        if match:
            pins[match["var"]] = match["value"].strip()
    return pins


def _annotations() -> dict[str, str]:
    """depName declared on the line directly above each pin, by variable name.

    Directly above, not anywhere nearby: the customManager's regex requires the
    annotation and the assignment to be adjacent lines, so an annotation with a
    blank line or a stray comment between them is one Renovate cannot use.
    """
    annotations = {}
    block = _versions_block()
    for index, line in enumerate(block):
        match = re.match(r"^(?P<var>[A-Z0-9_]+_VERSION)=", line)
        if not match or index == 0:
            continue
        declared = ANNOTATION.search(block[index - 1])
        if declared:
            annotations[match["var"]] = declared.group(1)
    return annotations


def _compose_files() -> list[Path]:
    """Every compose file, including the per-service VPN route overrides.

    The route files carry no `image:` today. They are read anyway because they
    are compose files that could grow one, and a pin is only unwatched once.
    """
    return sorted(REPO_ROOT.glob("docker-compose*.yml")) + sorted(
        (REPO_ROOT / "docker-compose.routes").glob("*.yml")
    )


def _compose_image_refs() -> dict[str, str]:
    """Variable name to the image repository a compose file interpolates it into."""
    refs = {}
    for path in _compose_files():
        for line in path.read_text().splitlines():
            match = IMAGE_LINE.match(line)
            if match:
                refs[match["var"]] = match["ref"]
    return refs


def _compose_build_args() -> set[str]:
    """Variables passed to a build as BASE_VERSION."""
    found = set()
    for path in _compose_files():
        for line in path.read_text().splitlines():
            match = BUILD_ARG_LINE.match(line)
            if match:
                found.add(match["var"])
    return found


def _watched_candidates() -> list[str]:
    """Every variable that names a container image version.

    The union of what the compose files interpolate and what the versions block
    pins, not either one alone. A compose file is the authority on what the
    stack pulls, but JACKETT_VERSION shows why that is not enough: no compose
    file carries a service for it, the pin ships to every clone regardless, and
    a compose-only sweep would call it watched by never looking at it at all.
    """
    return sorted(
        _compose_image_refs() | dict.fromkeys(_compose_build_args()) | _pins()
    )


def _canonical_image(image: str) -> str:
    """Collapse the two spellings of a Docker Hub official image into one.

    `docker.io/alpine` and `docker.io/library/alpine` are the same repository
    and both spellings are in use here (`docker.io/nginx` in the proxy compose
    file, `docker.io/library/python` in the observability one), so comparing
    them literally would fail on a difference that does not exist.
    """
    parts = image.split("/")
    if len(parts) == 2 and parts[0] == "docker.io":
        return f"docker.io/library/{parts[1]}"
    return image


def _dockerfile_base(variable: str) -> str:
    """The repository a locally built wrapper's Dockerfile pulls its base from."""
    path = REPO_ROOT / LOCAL_BUILD_DOCKERFILES[variable]
    match = FROM_BASE_VERSION.search(path.read_text())
    assert match, f"no `FROM <image>:${{BASE_VERSION}}` line in {path}"
    return match["ref"]


def _renovate_config() -> dict:
    """The parsed .github/renovate.json5.

    json5 rather than stripping comments by hand: the config carries `//`
    inside a string value (the $schema URL), so a naive stripper eats the rest
    of that line and corrupts the document it is trying to read.
    """
    return json5.loads(RENOVATE_CONFIG.read_text())


def _manager_matches(pattern: str, filename: str) -> bool:
    """Whether one managerFilePatterns entry selects a file.

    Renovate accepts both a `/regex/` and a bare glob here. Only the regex form
    is used in this repository, so the glob case falls back to a literal
    comparison rather than pulling in a glob engine to translate a form nothing
    writes.
    """
    if pattern.startswith("/") and pattern.endswith("/"):
        return re.search(pattern[1:-1], filename) is not None
    return pattern == filename


def _env_manager() -> dict:
    """The customManagers entry that reads versions.env."""
    managers = [
        manager
        for manager in _renovate_config()["customManagers"]
        if any(
            _manager_matches(pattern, VERSIONS_FILE.name)
            for pattern in manager["managerFilePatterns"]
        )
    ]
    assert len(managers) == 1, (
        f"expected exactly one customManager reading {VERSIONS_FILE.name}, "
        f"found {len(managers)}"
    )
    return managers[0]


def _to_python_regex(pattern: str) -> str:
    """Rewrite a RE2 named group into Python's spelling of the same thing.

    Renovate's patterns are RE2 flavoured, where a named group is
    `(?<name>...)`; Python's `re` spells it `(?P<name>...)` and rejects the
    other form outright. That rename is the only edit this pattern needs, so
    what the test runs is the config's own regex character for character apart
    from three group names. It is also safe against the one thing that could
    make the rename wrong: a lookbehind is `(?<=` or `(?<!`, and renaming
    either produces an invalid pattern that raises rather than quietly meaning
    something else.
    """
    return pattern.replace("(?<", "(?P<")


def _package_rule_names() -> list[str]:
    """Every literal package name any packageRules entry matches on.

    Renovate also accepts patterns here (`/regex/`, a `*` glob, a leading `!`
    for a negation), which name nothing on their own and are skipped: only a
    literal claims a specific dependency exists.
    """
    names = set()
    for rule in _renovate_config().get("packageRules", []):
        for name in rule.get("matchPackageNames", []):
            if name.startswith(("/", "!")) or "*" in name:
                continue
            names.add(name)
    return sorted(names)


# The Python requirements Renovate's pip managers update, where a package is
# named by its pin (`pytest==9.2.0`) rather than by an annotation: the
# integration file pip_requirements reads, and the `.in` files pip-compile
# reads (their locks also list transitive packages, which nothing updates).
PIP_REQUIREMENTS = [
    REPO_ROOT / "tests" / "requirements.txt",
    REPO_ROOT / "tests" / "unit" / "requirements.in",
    REPO_ROOT / "scripts" / "requirements.in",
]
PIP_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*==", re.MULTILINE)


def _annotated_dependency_names() -> set[str]:
    """Every depName any `# renovate:` annotation in the repository declares,
    every image a build/ Dockerfile's FROM names literally, and every package
    a requirement file pins."""
    sources = [
        VERSIONS_FILE,
        PRE_COMMIT_CONFIG,
        MAKEFILE,
        *sorted(WORKFLOWS.glob("*.yml")),
        *sorted((REPO_ROOT / "build").glob("*/Dockerfile")),
    ]
    declared = set()
    for path in sources:
        declared.update(ANNOTATION.findall(path.read_text()))
    # An image a build/ FROM names literally, which Renovate's Dockerfile
    # manager finds without an annotation.
    for path in sorted((REPO_ROOT / "build").glob("*/Dockerfile")):
        declared.update(FROM_IMAGE.findall(path.read_text()))
    for path in PIP_REQUIREMENTS:
        declared.update(PIP_PIN.findall(path.read_text()))
    return declared


def test_annotated_dependency_names_accepts_unannotated_from(tmp_path, monkeypatch):
    """A build/ FROM with no annotation above it still declares its image,
    and one built from a variable declares nothing."""
    dockerfile = tmp_path / "build" / "example" / "Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    dockerfile.write_text(
        "FROM docker.io/example/unannotated:1.0 AS base\nFROM ${BASE_IMAGE}\n"
    )
    monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
    names = _annotated_dependency_names()
    assert "docker.io/example/unannotated" in names
    assert not [name for name in names if "$" in name]


def test_versions_block_holds_pins():
    """Guard the parametrized lists below against silently collecting nothing."""
    assert len(_pins()) > 20, f"only {len(_pins())} pins found in {VERSIONS_FILE.name}"
    assert len(_annotations()) > 10, "almost nothing in versions.env is annotated"
    assert len(_compose_image_refs()) > 20, "almost no compose image lines matched"


@pytest.mark.parametrize("variable", _watched_candidates())
def test_image_pin_is_watched(variable):
    """Every image version variable needs a `# renovate:` annotation above it."""
    if variable in FLOATING:
        pytest.skip(f"deliberately floating: {FLOATING[variable]}")
    pins = _pins()
    assert variable in pins, (
        f"{variable} is interpolated by a compose file but no pin defines it "
        f"in {VERSIONS_FILE.name}"
    )
    assert variable in _annotations(), (
        f"{variable} carries no `# renovate: depName=<image>` comment on the "
        f"line directly above it in {VERSIONS_FILE.name}, so Renovate cannot see "
        f"it and the pin stays frozen at {pins[variable]} forever. Add the "
        f"annotation naming the registry-qualified image the compose file "
        f"pulls, or add {variable} to FLOATING in this file if the tag is meant "
        f"to track a channel."
    )


@pytest.mark.parametrize("variable", sorted(_annotations()))
def test_watched_pin_carries_digest(variable):
    """A watched pin needs a digest, or a republished tag changes what runs."""
    if variable in NO_DIGEST:
        pytest.skip(f"digest exempt: {NO_DIGEST[variable]}")
    value = _pins()[variable]
    assert DIGEST_SUFFIX.search(value), (
        f"{variable}={value} has no `@sha256:<digest>` suffix, so the tag alone "
        f"decides what runs and a republished tag changes it with no pull "
        f"request saying so. Renovate's pinDigests adds one on the next bump; "
        f"add {variable} to NO_DIGEST with a reason if it genuinely cannot "
        f"carry a digest."
    )


@pytest.mark.parametrize(
    ("collection", "variable"),
    [("FLOATING", name) for name in sorted(FLOATING)]
    + [("NO_DIGEST", name) for name in sorted(NO_DIGEST)]
    + [("NO_SERVICE", name) for name in sorted(NO_SERVICE)],
)
def test_exemption_still_covers_something(collection, variable):
    """An exemption naming a pin that no longer exists has to fail, not pass.

    A stale entry is worse than no entry: it reads as a considered decision
    while covering nothing, and it would go on covering nothing if the variable
    came back under a different name.
    """
    assert variable in _pins(), (
        f"{collection} names {variable}, which {VERSIONS_FILE.name} no longer "
        f"defines. Drop the entry from {collection} in "
        f"this file."
    )


def test_renovate_regex_matches_every_annotation():
    """Renovate's own regex has to capture every annotation a reader can see.

    This is the check for an annotation that looks right and parses to nothing.
    The regex demands `# renovate: depName=` with nothing in between, so an
    annotation that leads with `datasource=` is read by a person as watched and
    by Renovate as a comment, with no error anywhere to say so.
    """
    text = VERSIONS_FILE.read_text()
    captured = set()
    for pattern in _env_manager()["matchStrings"]:
        captured.update(
            match.group("depName")
            for match in re.finditer(_to_python_regex(pattern), text)
        )
    declared = set(ANNOTATION.findall(text))
    assert captured == declared, (
        f"the customManager regex in {RENOVATE_CONFIG.name} does not capture "
        f"every annotation in {VERSIONS_FILE.name}. Annotated but not captured, "
        f"so watched by nobody: {sorted(declared - captured)}. Captured but not "
        f"annotated, so the regex is reading something else: "
        f"{sorted(captured - declared)}."
    )


def _version(text: str) -> tuple[int, ...]:
    """Major and minor of a pin, so a pre-release such as 9.2.1rc1 reads as 9.2."""
    return tuple(int(part) for part in re.findall(r"\d+", text)[:2])


@pytest.mark.parametrize(
    "path",
    [
        REPO_ROOT / "tests" / "requirements.txt",
        REPO_ROOT / "tests" / "unit" / "requirements.in",
        REPO_ROOT / "tests" / "unit" / "requirements.txt",
    ],
    ids=lambda path: path.relative_to(REPO_ROOT).as_posix(),
)
def test_pytest_9_2_comes_with_xdist_3_9(path):
    """pytest 9.2 with pytest-xdist older than 3.9 ignores every xdist_group
    mark under --dist loadgroup, so the rotation tier's same app cases spread
    across workers again (#446). pytest-xdist 3.9.0 carries the fix
    (pytest-dev/pytest-xdist#1388). Renovate groups both packages, but a
    revert or a hand edit can still split them. The lock is read too, since it
    is what the unit tier installs. Each package must be pinned once, so a
    second, marker qualified pin cannot hide the one that applies."""
    found = re.findall(
        r"^(pytest|pytest-xdist)\s*==\s*([^\s;\\]+)", path.read_text(), re.MULTILINE
    )
    names = [name for name, _ in found]
    assert sorted(names) == ["pytest", "pytest-xdist"], (
        f"{path.name} pins {names}, not pytest and pytest-xdist once each"
    )
    pins = dict(found)
    if _version(pins["pytest"]) >= (9, 2):
        assert _version(pins["pytest-xdist"]) >= (3, 9), (
            f"{path.name} pins pytest {pins['pytest']} with pytest-xdist "
            f"{pins['pytest-xdist']}"
        )


def test_unit_tier_pins_pytest_and_xdist_like_the_suite():
    """tests/unit/test_xdist_groups.py measures the grouping hook under the
    unit tier's pytest and pytest-xdist, which only says something about the
    rotation tier while the integration suite pins the same pair."""
    pins = {
        path.relative_to(REPO_ROOT).as_posix(): tuple(
            re.findall(
                r"^(?:pytest|pytest-xdist)\s*==\s*([^\s;\\]+)",
                path.read_text(),
                re.MULTILINE,
            )
        )
        for path in (
            REPO_ROOT / "tests" / "requirements.txt",
            REPO_ROOT / "tests" / "unit" / "requirements.in",
            REPO_ROOT / "tests" / "unit" / "requirements.txt",
        )
    }
    assert len(set(pins.values())) == 1, pins


@pytest.mark.parametrize("package", _package_rule_names())
def test_package_rule_names_a_real_dependency(package):
    """A packageRules entry has to name a package some annotation declares, or
    a Python requirement pins.

    A name that matches nothing costs nothing to write and silently disables
    whatever the rule was for. The observability group listed five images by
    bare repository name while the annotations are registry-qualified, so it
    matched 0 of its 5 members and quietly stopped grouping anything; another
    rule named ghcr.io/tprasadtp/protonwire, which this repository has never
    pulled.
    """
    assert package in _annotated_dependency_names(), (
        f"packageRules in {RENOVATE_CONFIG.name} matches on {package!r}, which "
        f"no `# renovate:` annotation declares in {VERSIONS_FILE.name}, "
        f"{PRE_COMMIT_CONFIG.name}, {MAKEFILE.name} or .github/workflows/, and "
        f"no Python requirement pins ({', '.join(str(p.relative_to(REPO_ROOT)) for p in PIP_REQUIREMENTS)}). "
        f"The rule therefore applies to nothing. depName is the authority: match on "
        f"the exact string the pin's own annotation carries, registry and all, or "
        f"the package name a requirement pins."
    )


@pytest.mark.parametrize("variable", sorted(_annotations()))
def test_annotation_names_the_image_the_stack_pulls(variable):
    """An annotation has to describe the image the compose file actually pulls.

    A depName that resolves in a registry but is not what runs here produces
    pull requests bumping a version this stack never uses, and they look
    entirely ordinary.
    """
    declared_name = _annotations()[variable]
    refs = _compose_image_refs()
    if variable in NO_SERVICE:
        assert variable not in refs, (
            f"NO_SERVICE claims {variable} has no service, but a compose file "
            f"pulls {refs.get(variable)} with it. Drop the NO_SERVICE entry so "
            f"the annotation is checked against that image."
        )
        pytest.skip(f"no compose service: {NO_SERVICE[variable]}")
    if variable in LOCAL_BUILD_DOCKERFILES:
        expected = _dockerfile_base(variable)
        source = LOCAL_BUILD_DOCKERFILES[variable]
    else:
        assert variable in refs, (
            f"{variable} is annotated but no compose file interpolates it into "
            f"an `image:` line. Add the service, or record it in NO_SERVICE "
            f"with the reason."
        )
        expected = refs[variable]
        source = "the compose `image:` line"
    assert _canonical_image(declared_name) == _canonical_image(expected), (
        f"{variable} is annotated `depName={declared_name}` but {source} names "
        f"{expected}, so Renovate is watching the wrong image. Point the "
        f"annotation at {expected}."
    )


def _image_annotations_outside_docker_hub() -> list[str]:
    """Every annotated image the stack pulls from a registry other than Docker Hub.

    Renovate reads a release date from Docker Hub alone, so the seven day
    window holds an update for any other registry indefinitely, and the only
    sign is an entry on the Dependency Dashboard. The images are the pins in
    versions.env and the stages the wrappers under build/ are built from. A
    first path segment with a dot in it is a registry host; `docker.io` is
    Docker Hub spelled out.
    """
    sources = [VERSIONS_FILE, *sorted((REPO_ROOT / "build").glob("*/Dockerfile"))]
    names = set()
    for path in sources:
        for name in ANNOTATION.findall(path.read_text()):
            host = name.split("/", 1)[0]
            if "." in host and host != "docker.io":
                names.add(name)
    return sorted(names)


def _held_images() -> set[str]:
    """The Image column of the runbook's "Held images" table.

    The table rows only, not the whole page: the procedure and the release log
    name these images too, and a mention there is not a place the release
    procedure starts from.
    """
    text = RELEASES_RUNBOOK.read_text()
    start = text.index(HELD_TABLE_HEADING)
    end = text.find("\n## ", start + len(HELD_TABLE_HEADING))
    table = text[start : end if end != -1 else len(text)]
    images = set()
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) > 1 and cells[1].startswith("`") and cells[1].endswith("`"):
            images.add(cells[1].strip("`"))
    return images


@pytest.mark.parametrize("image", _image_annotations_outside_docker_hub())
def test_image_outside_docker_hub_is_documented(image):
    """An image the window cannot age has to be on the list released by hand.

    Before this list existed, every image from another registry sat frozen for
    two months with nothing red anywhere (issue #321). The list is where the
    manual release procedure starts, so an image missing from it is one nobody
    will ever release.
    """
    assert image in _held_images(), (
        f"{image} comes from a registry Renovate reads no release date from, so "
        f"its updates are held indefinitely. Pull it from Docker Hub if its own "
        f"publisher pushes the same artifact there, or add it to the "
        f'"{HELD_TABLE_HEADING[3:]}" table in docs/{RELEASES_RUNBOOK.name}.'
    )


def test_only_kcov_latest_skips_the_release_age_window():
    """timestamp-optional is granted to the kcov `latest` pin and nothing wider.

    An undated digest with timestamp-optional is offered, and merged, with no
    seven day window at all. docs/HARDENING.md allows that for the
    organization's own images and, by the maintainer's decision, for the kcov
    coverage image pinned as `latest`. A third party rule that grants it more
    widely, to another package, another file or a versioned kcov tag, fails
    here.
    """
    third_party = [
        rule
        for rule in _renovate_config().get("packageRules", [])
        if rule.get("minimumReleaseAgeBehaviour") == "timestamp-optional"
        and not all(
            name.startswith("ghcr.io/ivan-pinatti-labs/")
            for name in rule.get("matchPackageNames", [""])
        )
    ]
    assert len(third_party) == 1, (
        f"expected one third party timestamp-optional rule (kcov), found "
        f"{len(third_party)}"
    )
    rule = third_party[0]
    assert rule.get("matchPackageNames") == ["docker.io/kcov/kcov"]
    assert rule.get("matchFileNames") == ["Makefile"]
    assert rule.get("matchCurrentValue") == "latest"


def test_held_images_never_merge_unattended():
    """The rule that lets Renovate merge on its own leaves out every held image.

    A held image is released by hand for one digest whose registry date was
    checked. A Renovate pull request for it, opened from the dashboard
    checkbox, carries whatever digest is newest at the time, so it must not
    reach bot-auto-merge.yml's approval or GitHub's auto-merge before someone
    compares the two. Leaving the image out of the rule keeps the `automerge`
    label, and with it both of those, off that pull request.
    """
    automerge_rules = [
        rule
        for rule in _renovate_config().get("packageRules", [])
        if rule.get("automerge") is True and "automerge" in rule.get("addLabels", [])
    ]
    assert len(automerge_rules) == 1, (
        f"expected one rule that sets automerge and adds its label, found {len(automerge_rules)}"
    )
    excluded = {
        name[1:]
        for name in automerge_rules[0].get("matchPackageNames", [])
        if name.startswith("!")
    }
    held = _held_images()
    assert excluded == held, (
        f"the automerge rule in {RENOVATE_CONFIG.name} leaves out {sorted(excluded)}, but "
        f"docs/{RELEASES_RUNBOOK.name} holds {sorted(held)}. Keep the negated "
        f"matchPackageNames equal to the held table."
    )
    # A group is one pull request, labelled from all its members: a held image
    # forced into one beside an image that carries the label would be approved
    # with it. So no group names a held image at all.
    grouped = {
        name: rule["groupName"]
        for rule in _renovate_config().get("packageRules", [])
        if "groupName" in rule
        for name in rule.get("matchPackageNames", [])
        if name in held
    }
    assert not grouped, (
        f"{RENOVATE_CONFIG.name} puts held images in groups: {grouped}. Keep each "
        f"held image on a branch of its own."
    )
    # A group over docker images that names no package takes every image it
    # does not leave out (all of them, with no matchPackageNames at all), so
    # it has to leave out every held image.
    for rule in _renovate_config().get("packageRules", []):
        names = rule.get("matchPackageNames", [])
        if (
            "groupName" in rule
            and "docker" in rule.get("matchDatasources", [])
            and all(n.startswith("!") for n in names)
        ):
            missing = held - {name[1:] for name in names}
            assert not missing, (
                f"the {rule['groupName']!r} group in {RENOVATE_CONFIG.name} takes every "
                f"package it does not leave out, and leaves out none of {sorted(missing)}"
            )


def _rule(group: str) -> dict:
    [rule] = [
        rule
        for rule in _renovate_config().get("packageRules", [])
        if rule.get("groupName") == group
    ]
    return rule


def test_arr_suite_leaves_majors_alone():
    """A major of one arr image opens on its own, not inside the arr suite
    group, so it neither waits on nor holds the other images' updates."""
    types = _rule("arr suite").get("matchUpdateTypes", [])
    assert {"patch", "minor", "digest"} <= set(types), (
        f"the arr suite group in {RENOVATE_CONFIG.name} takes only {types}"
    )
    assert "major" not in types, (
        f"the arr suite group in {RENOVATE_CONFIG.name} takes majors again"
    )


def test_digests_then_majors_open_before_the_rest():
    """Majors outrank the default priority (0), and the docker digests group,
    the bulk of the volume in one pull request, outranks the majors."""
    rules = _renovate_config().get("packageRules", [])
    [major] = [
        rule
        for rule in rules
        if rule.get("matchUpdateTypes") == ["major"] and "prPriority" in rule
    ]
    assert set(major) == {"matchUpdateTypes", "prPriority"}, (
        f"the majors priority rule in {RENOVATE_CONFIG.name} matches on more than "
        f"the update type, so some majors miss it: {sorted(major)}"
    )
    digests = _rule("docker digests")
    assert major["prPriority"] > 0
    assert digests.get("prPriority", 0) > major["prPriority"]
    # Last, so it takes digests out of the groups above it (later rules win).
    assert rules[-1].get("groupName") == "docker digests", (
        f"the docker digests group is no longer the last rule in {RENOVATE_CONFIG.name}"
    )


def test_digest_group_leaves_out_pins_pin_only_refuses():
    """The docker digests group leaves out every image pinned under build/.

    The Pin Only lane accepts digest changes only in the files
    .github/pin-only.yml lists, and build/*/Dockerfile is not one of them. A
    group pull request touching one is never approved, which would hold every
    other digest in it too.
    """
    group = _rule("docker digests")
    left_out = {
        name[1:] for name in group.get("matchPackageNames", []) if name.startswith("!")
    }
    # Annotated pins, and any image a FROM names literally, which Renovate's
    # own Dockerfile manager finds without an annotation.
    pinned = set()
    for path in sorted((REPO_ROOT / "build").glob("*/Dockerfile")):
        text = path.read_text()
        pinned.update(ANNOTATION.findall(text))
        pinned.update(FROM_IMAGE.findall(text))
    assert pinned, "found no pin under build/, so this test checks nothing"
    assert pinned <= left_out, (
        f"the docker digests group takes {sorted(pinned - left_out)}, pinned under build/, "
        f"which the Pin Only lane refuses"
    )


def _negated_names() -> list[str]:
    """Every name a packageRules entry leaves out with a leading `!`."""
    return sorted(
        {
            name[1:]
            for rule in _renovate_config().get("packageRules", [])
            for name in rule.get("matchPackageNames", [])
            if name.startswith("!") and "*" not in name and not name.startswith("!/")
        }
    )


@pytest.mark.parametrize("package", _negated_names())
def test_negated_package_names_a_real_dependency(package):
    """A name left out has to be a real dependency too: a typo there leaves
    nothing out, so the image it meant lands in the rule after all."""
    assert package in _annotated_dependency_names(), (
        f"packageRules in {RENOVATE_CONFIG.name} leaves out {package!r}, which no "
        f"`# renovate:` annotation declares, so it leaves out nothing"
    )


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that tolerates Compose's own YAML tags.

    The per service override files under docker-compose.routes/ write
    `networks: !reset []`, and `!reset` and `!override` are Compose's, not
    YAML's, so SafeLoader refuses the document outright. Reading them as None is
    enough here, because this module only asks which service mounts a patch and
    a tagged value never answers that. tests/test_compose_config.py never hit
    this: it reads only the top level compose files.
    """


_ComposeLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _load_compose(path: Path):
    """Parse one compose file with the loader above.

    The loader is driven directly rather than through `yaml.load(...,
    Loader=_ComposeLoader)`, which is the same thing: bandit's B506 fires on any
    `yaml.load` call whatever loader it is handed, and a suppression would read
    as "we know this is unsafe" when the loader is a SafeLoader subclass.
    """
    loader = _ComposeLoader(path.read_text())
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _patched_service_variables() -> dict[str, str]:
    """Image version variable to service name, for services running a patch.

    Parsed as YAML rather than scanned line by line, unlike the helpers above,
    because a patch mount only matters together with the `image:` line in the
    same service block and a line scan cannot tell which service a volume
    belongs to. The compose files lean on anchors and `<<` merge keys, which
    the loader resolves the same way safe_load would.
    """
    patched = {}
    for path in _compose_files():
        document = _load_compose(path) or {}
        for name, service in (document.get("services") or {}).items():
            if not isinstance(service, dict):
                continue
            volumes = service.get("volumes") or []
            mounts = [volume for volume in volumes if isinstance(volume, str)]
            if not any(mount.startswith(PATCH_MOUNT_PREFIX) for mount in mounts):
                continue
            match = re.search(r"\$\{([A-Z0-9_]+)\}", str(service.get("image", "")))
            assert match, f"service {name} mounts a patch but pins no image variable"
            patched[match.group(1)] = name
    return patched


def _held_dependency_names() -> set[str]:
    """Packages some packageRules entry switches off with `enabled: false`."""
    held = set()
    for rule in _renovate_config().get("packageRules", []):
        if rule.get("enabled") is False:
            held.update(rule.get("matchPackageNames", []))
    return held


def _digest_exempt_dependency_names() -> set[str]:
    """Packages some packageRules entry holds out of pinDigests."""
    exempt = set()
    for rule in _renovate_config().get("packageRules", []):
        if rule.get("pinDigests") is False:
            exempt.update(rule.get("matchPackageNames", []))
    return exempt


def test_patched_services_were_found():
    """Guard the parametrize below: an empty sweep would pass every case."""
    assert len(_patched_service_variables()) >= 1, (
        f"only {len(_patched_service_variables())} services mount a patch, and "
        f"one does: sabnzbd. lazylibrarian and jdownloader2 dropped theirs on "
        f"2026-09-02 once the fixes reached their images (#109, #107), and mylar "
        f"with #106; if this count falls further, check that was deliberate "
        f"rather than a mount going missing"
    )


@pytest.mark.parametrize("variable", sorted(_patched_service_variables()))
def test_patched_image_is_held_at_a_fixed_version(variable):
    """A service running patched code needs its image held, not bumped.

    A patch shadows one file inside the image and nothing here can tell whether
    the shadowing copy still matches the file it replaces, so an unattended bump
    pairs patched old source with new upstream code and the result starts,
    reports healthy and passes the suite while being subtly wrong. Holding the
    pin is the decision; the alternative is re-deriving every patch against
    every release, forever. Dropping the patch is what unfreezes the pin, and
    An issue labelled `upstream-blocked` tracks each patch for exactly that.
    """
    service = _patched_service_variables()[variable]
    declared = _annotations().get(variable)
    assert declared, (
        f"{service} mounts a file from {PATCH_MOUNT_PREFIX}, and {variable} "
        f"carries no `# renovate:` annotation, so there is no depName to hold. "
        f"Annotate the pin first."
    )
    assert declared in _held_dependency_names(), (
        f"{service} runs a file bind mounted from {PATCH_MOUNT_PREFIX}, but "
        f"{declared} is not held in {RENOVATE_CONFIG.name}, so Renovate will "
        f"bump the image out from under the patch. Add it to the "
        f"`enabled: false` rule there, or drop the patch."
    )


@pytest.mark.parametrize("variable", sorted(NO_DIGEST))
def test_digest_exemption_is_backed_by_the_config(variable):
    """A pin this file excuses from a digest needs pinDigests off in the config.

    The two halves have to agree or the exemption is worse than useless. This
    file skipping the digest check only records that the pin is allowed to have
    none; `pinDigests` is on globally, so without a rule turning it off for the
    same package Renovate opens a pinDigest pull request adding one anyway, and
    that pull request is what breaks the wrapper build. Exactly that update was
    already pending for lazylibrarian before the rule existed.
    """
    declared = _annotations().get(variable)
    assert declared, (
        f"NO_DIGEST names {variable}, which carries no `# renovate:` annotation, "
        f"so there is no depName to hold pinDigests off for."
    )
    assert declared in _digest_exempt_dependency_names(), (
        f"{variable} is in NO_DIGEST, but {declared} has no `pinDigests: false` "
        f"rule in {RENOVATE_CONFIG.name}, so Renovate will add the digest this "
        f"file excuses it from. Add the package to that rule, or drop the "
        f"exemption."
    )


def test_env_example_carries_no_image_pins():
    """The pins live in versions.env alone, never again in .env.example.

    .env is a copy of .env.example made once at setup and never refreshed, and
    a pin in .env overrides versions.env. A pin back in .env.example would
    therefore be copied into every new deployment's .env and freeze it there,
    which is the failure versions.env exists to end.
    """
    pinned = set(_pins())
    in_template = [
        line.split("=", 1)[0]
        for line in ENV_EXAMPLE.read_text().splitlines()
        if line.split("=", 1)[0] in pinned
    ]
    assert not in_template, (
        f"{ENV_EXAMPLE.name} sets {', '.join(in_template)}, which "
        f"{VERSIONS_FILE.name} pins. Keep image versions in {VERSIONS_FILE.name} only."
    )


# Tags that were offered, or could have been, in place of a real release, each
# from the image's own `skopeo list-tags`. The tag shapes in renovate.json5
# must keep refusing every one of them.
KNOWN_DECOYS = [
    ("docker.io/linuxserver/mylar3", "3ea9b997-ls249"),  # PR #457
    ("docker.io/linuxserver/mylar3", "2021.10.01"),
    ("docker.io/linuxserver/mylar3", "5.9.5"),
    ("docker.io/linuxserver/qbittorrent", "20.04.1"),  # PR #137
    ("docker.io/linuxserver/qbittorrent", "14.3.9"),
    ("docker.io/linuxserver/lidarr", "8.1.2135"),
    ("docker.io/linuxserver/lazylibrarian", "latest"),
    ("docker.io/linuxserver/lazylibrarian", "version-4e8f22d9"),
    ("docker.io/linuxserver/lazylibrarian", "amd64-4e8f22d9-ls405"),
    ("docker.io/linuxserver/jellyfin", "2021.12.16"),
    ("docker.io/linuxserver/calibre-web", "2021.12.16"),
    ("docker.io/linuxserver/calibre-web", "5.33.2"),
    ("docker.io/linuxserver/nzbget", "2021.11.25"),
    # The plain version tags LinuxServer pushes again with every build (#700),
    # and builds of another line.
    ("docker.io/linuxserver/qbittorrent", "5.3.1"),
    ("docker.io/linuxserver/qbittorrent", "5.3.1-libtorrentv1"),
    ("docker.io/linuxserver/qbittorrent", "libtorrentv1-5.3.1_v1.2.20-ls149"),
    ("docker.io/linuxserver/sonarr", "4.0.20"),
    ("docker.io/linuxserver/bazarr", "v1.6.3"),
    ("docker.io/linuxserver/nzbget", "26.2.20260821"),
    # From before sonarr's build counter restarted, older than ls3 to ls9.
    *[("docker.io/linuxserver/sonarr", f"4.0.20.3014-ls{n}") for n in range(325, 330)],
]


def _allowed_versions(package: str) -> str | None:
    """The allowedVersions Renovate applies to one package.

    The last matching rule's, since a later packageRules entry overrides an
    earlier one for the same setting.
    """
    allowed = None
    for rule in _renovate_config().get("packageRules", []):
        if package in rule.get("matchPackageNames", []) and "allowedVersions" in rule:
            allowed = rule["allowedVersions"]
    return allowed


def _tag_shape(package: str) -> re.Pattern:
    allowed = _allowed_versions(package)
    assert allowed and allowed.startswith("/") and allowed.endswith("/"), (
        f"{package} has no tag shape in {RENOVATE_CONFIG.name} (an allowedVersions "
        f"`/regex/`; it has {allowed!r}), so Renovate offers it any tag that "
        f"orders above the pin, including another branch's or an old one's."
    )
    return re.compile(allowed[1:-1])


@pytest.mark.parametrize("variable", sorted(_annotations()))
def test_pin_has_a_tag_shape_its_own_tag_matches(variable):
    """Every pin limits Renovate to tags shaped like its own.

    A shape its own tag does not match would refuse every release, which
    freezes the pin as quietly as no annotation does.
    """
    package = _annotations()[variable]
    tag = _pins()[variable].split("@", 1)[0]
    assert _tag_shape(package).fullmatch(tag), (
        f"{variable}={tag} does not match the tag shape {package} has in "
        f"{RENOVATE_CONFIG.name}, so Renovate would offer it nothing."
    )


# Pins that follow one alias and move by digest only, so no newer tag exists.
FIXED_ALIASES = {"WHISPARR_VERSION": "v3"}


@pytest.mark.parametrize("variable", sorted(_annotations()))
def test_tag_shape_admits_the_next_release(variable):
    """A shape has to admit a newer tag, not only the pin's own.

    The pin's tag with each number after the first moved on in turn: a minor,
    a patch, a rebuild. The first number is left alone, since a shape may cap
    it on purpose to shut out a decoy line above the real one. A known decoy
    is stepped over: the release after it is the one that has to pass.
    """
    package = _annotations()[variable]
    tag = _pins()[variable].split("@", 1)[0]
    if variable in FIXED_ALIASES:
        assert tag == FIXED_ALIASES[variable], f"{variable} no longer follows an alias"
        pytest.skip(f"{package} follows the {tag} alias")
    shape = _tag_shape(package)
    decoys = {t for p, t in KNOWN_DECOYS if p == package}
    for number in list(re.finditer(r"\d+", tag))[1:]:
        step = 1
        while True:
            newer = f"{tag[: number.start()]}{int(number.group()) + step}{tag[number.end() :]}"
            if newer not in decoys:
                break
            step += 1
        assert shape.fullmatch(newer), (
            f"the tag shape {package} has in {RENOVATE_CONFIG.name} refuses "
            f"{newer}, a release after {variable}={tag}, so the pin would not move."
        )


def test_tag_shapes_name_their_packages_literally():
    """A shape is only checked here for the packages a rule names outright.

    A rule matching by pattern, glob, negation or datasource could set
    allowedVersions over a pin's shape without `_allowed_versions` seeing it,
    and the decoy test would then pass while Renovate offers the decoy.
    """
    for rule in _renovate_config().get("packageRules", []):
        if "allowedVersions" not in rule:
            continue
        names = rule.get("matchPackageNames", [])
        assert names, f"an allowedVersions rule names no package: {rule}"
        indirect = [n for n in names if n.startswith(("/", "!")) or "*" in n]
        assert not indirect, (
            f"an allowedVersions rule matches by pattern ({indirect}); name each "
            f"package literally so the tag shape tests see it."
        )
        # Another selector would narrow when the rule applies, so the shape the
        # tests read might not be the one Renovate uses.
        selectors = sorted(
            k for k in rule if k.startswith("match") and k != "matchPackageNames"
        )
        assert not selectors, (
            f"an allowedVersions rule also selects on {selectors}; a tag shape "
            f"rule names its packages and nothing else."
        )


@pytest.mark.parametrize(("package", "tag"), KNOWN_DECOYS)
def test_known_decoy_is_refused(package, tag):
    assert not _tag_shape(package).fullmatch(tag), (
        f"{tag} is a decoy in {package}'s tag history, and its tag shape in "
        f"{RENOVATE_CONFIG.name} lets Renovate offer it."
    )


# Real releases a shape once refused: each must keep being admitted.
KNOWN_RELEASES = [
    ("docker.io/linuxserver/jellyfin", "12.0ubu2604-ls48"),  # two numbers since 12
    ("docker.io/linuxserver/jellyfin", "12.4ubu2604-ls63"),
]


@pytest.mark.parametrize(("package", "tag"), KNOWN_RELEASES)
def test_known_release_is_admitted(package, tag):
    assert _tag_shape(package).fullmatch(tag), (
        f"{tag} is a real release of {package}, and its tag shape in "
        f"{RENOVATE_CONFIG.name} refuses it, so Renovate never offers it."
    )


def test_lazylibrarian_build_bump_is_a_patch_update():
    """A newer LazyLibrarian build is a patch update, not a major one.

    The composite tag is ordered by its `ls` number alone, captured as
    `patch` by the inline `versioning=regex:` annotation. Captured as `major`,
    or with no regex at all, every build would match no automerge rule and
    wait for a person, which the tag shape tests above would not notice.
    Renovate's regex versioning reads a group that is not captured as 0.
    """
    block = _versions_block()
    index = next(
        i for i, line in enumerate(block) if line.startswith("LAZYLIBRARIAN_VERSION=")
    )
    declared = re.search(r"\bversioning=regex:(\S+)", block[index - 1])
    assert declared, "LAZYLIBRARIAN_VERSION carries no versioning=regex: annotation"
    scheme = re.compile(_to_python_regex(declared.group(1)))

    def release(tag: str) -> tuple[int, int, int]:
        groups = scheme.fullmatch(tag).groupdict()
        return tuple(int(groups.get(name) or 0) for name in ("major", "minor", "patch"))

    # Fixed tags rather than the live pin, so the test still holds once
    # Renovate moves the pin. The pin's own tag must parse, or nothing orders.
    assert scheme.fullmatch(_pins()["LAZYLIBRARIAN_VERSION"].split("@", 1)[0])
    current = release("649e8201-ls394")
    newer = release("4e8f22d9-ls405")
    assert newer[:2] == current[:2], "a newer build is not a patch update"
    assert newer[2] > current[2], "a newer build does not order above the pin"


# LinuxServer pins that are not on a build tag, each for a reason of its own:
# lazylibrarian's composite tag has a regex of its own, mylar3 and wireguard
# tags carry the `ls` number already and order under their own versioning.
LINUXSERVER_OWN_VERSIONING = {
    "docker.io/linuxserver/lazylibrarian",
    "docker.io/linuxserver/mylar3",
    "docker.io/linuxserver/wireguard",
}


def _build_tag_schemes() -> dict[str, str]:
    """The regex versioning packageRules give each LinuxServer image, by
    package, the last rule naming it winning as it does in Renovate."""
    schemes = {}
    for rule in _renovate_config().get("packageRules", []):
        scheme = rule.get("versioning", "")
        if scheme.startswith("regex:"):
            for name in rule.get("matchPackageNames", []):
                if name.startswith("docker.io/linuxserver/"):
                    schemes[name] = scheme[len("regex:") :]
    return schemes


def _build_release(package: str, tag: str) -> tuple[int, ...]:
    """A build tag as Renovate's regex versioning orders it.

    Renovate reads major, minor and patch (0 when not captured), then
    `build` when captured, then `revision` only after a `build`: a
    `revision` without one is dropped. Compared, the shorter release is
    padded with 0, which the five numbers returned here do the same.
    """
    scheme = re.compile(_to_python_regex(_build_tag_schemes()[package]))
    match = scheme.fullmatch(tag)
    assert match, f"{tag} is not a build tag the versioning of {package} reads"
    groups = match.groupdict()
    release = [int(groups.get(name) or 0) for name in ("major", "minor", "patch")]
    if groups.get("build"):
        release.append(int(groups["build"]))
        if groups.get("revision"):
            release.append(int(groups["revision"]))
    return tuple(release + [0] * (5 - len(release)))


def _build_tag_pins() -> dict[str, str]:
    """The build tag of every pin under one of those rules, by package."""
    schemes = _build_tag_schemes()
    return {
        package: _pins()[variable].split("@", 1)[0]
        for variable, package in _annotations().items()
        if package in schemes
    }


def test_every_linuxserver_pin_is_on_a_build_tag():
    """A LinuxServer image pinned by its plain version tag never leaves the
    release age window (#700), since every rebuild pushes that tag again."""
    linuxserver = {
        package
        for package in _annotations().values()
        if package.startswith("docker.io/linuxserver/")
        and package not in LINUXSERVER_OWN_VERSIONING
    }
    assert linuxserver == set(_build_tag_schemes())


@pytest.mark.parametrize(("package", "tag"), sorted(_build_tag_pins().items()))
def test_a_rebuild_orders_above_the_pin(package, tag):
    """The pin's tag with its `ls` number moved on, the next build of the
    same version, is newer and changes nothing above `patch`, so it merges
    unattended like a patch. A counter Renovate drops would make every
    build of one version compare equal, and no rebuild would be offered."""
    number = list(re.finditer(r"\d+", tag))[-1]
    rebuild = f"{tag[: number.start()]}{int(number.group()) + 1}"
    before, after = _build_release(package, tag), _build_release(package, rebuild)
    assert after > before, f"{rebuild} does not order above {tag}"
    assert after[:2] == before[:2], f"{tag} to {rebuild} is not a patch update"


@pytest.mark.parametrize(
    ("package", "current", "newer"),
    [
        ("qbittorrent", "5.3.0_v2.1.3-ls489", "5.3.1_v2.1.3-ls490"),
        ("calibre", "v9.19.0-ls436", "v9.20.0-ls436"),  # one ls number, two versions
        ("sonarr", "4.0.20.3014-ls8", "4.0.21.3020-ls10"),
        ("radarr", "6.4.4.10685-ls327", "7.0.3.10918-ls328"),
        ("nzbget", "v24.8-ls196", "v26.3-ls276"),
        ("jellyfin", "10.11.11ubu2404-ls42", "10.11.11ubu2604-ls43"),  # a new base
        ("jellyfin", "10.11.11ubu2604-ls47", "12.0ubu2604-ls48"),  # two numbers
    ],
)
def test_a_new_build_orders_above_the_pin(package, current, newer):
    package = f"docker.io/linuxserver/{package}"
    assert _build_release(package, newer) > _build_release(package, current)


def test_sonarr_shape_refuses_only_the_old_run():
    """sonarr 4.0.20.3014 refuses `ls325` to `ls329`, the run from before
    its counter restarted, and takes every other build of that version, so
    the pin keeps moving past `ls99` (`test_tag_shape_admits_the_next_release`
    checks only the build after the pin of the day)."""
    shape = _tag_shape("docker.io/linuxserver/sonarr")
    for n in range(1, 1200):
        tag = f"4.0.20.3014-ls{n}"
        assert bool(shape.fullmatch(tag)) is not (325 <= n <= 329), tag
