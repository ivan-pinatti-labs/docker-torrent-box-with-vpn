# Testing

The pytest suite under `tests/` covers container health, security hardening,
credential rotation, app-to-app wiring, and VPN killswitch behavior. See
[docs/CONTRIBUTING.md](CONTRIBUTING.md) for how it fits into pre-commit, CI,
and pull requests; this page covers the suite itself.

Running it needs only Podman on the host, plus the nested test runner image
the test targets pull on first use. No Python, compose, yq or xmlstarlet on
the host: the suite runs inside that image (see "Where the suite runs").

## Markers and tiers

Every test carries a marker registered in `pytest.ini`, and `make test` runs
them in three passes instead of one invocation:

1. Everything **not** marked `rotation`, `pw_rotation`, `wiring`, `killswitch`,
   or `rinse_and_repeat`, in parallel (`pytest-xdist`, `-n auto`). This is
   the bulk of the suite: container health, connectivity, TLS, auth,
   security hardening, observability, and so on, all read-only or
   self-contained.
2. `rotation_isolated`, in parallel (`-n 4 --dist loadgroup`). A subset of
   the arr-app rotation cases that only ever touch their own container and
   their own Prowlarr Application row. `tests/xdist_groups.py` puts each case
   in an xdist group named after its app, so one app's cases run on one
   worker, one after another, while different apps run at the same time.
   Sonarr and Radarr share the `sonarr-radarr` group, because rotating either
   key rewrites Bazarr's `config.yaml` and Recyclarr's secrets and restarts
   Bazarr. `tests/unit/test_xdist_groups.py` checks the groups xdist actually
   applies.
3. Everything else marked `rotation`, `pw_rotation`, `wiring`, or
   `killswitch` (excluding what tier 2 already covered), serially. These
   touch shared state (Prowlarr's Applications list, Homepage's restart,
   LazyLibrarian's Torznab entries) and can't safely run in parallel with
   each other.

`make test_nested` runs tiers 1 and 2 only (plus the read-only
`wiring_readonly` checks), no tier 3: the serial rotation/
wiring/killswitch tier needs a real app restart to complete and report
healthy within its own wait budget, over and over, for dozens of apps in a
row, and that isn't reliable on a GitHub-hosted runner's shared, more
constrained resources, confirmed live. This is what `integration-tests.yml`'s
own suite job actually runs; it is not a substitute for `make test`
or `make bootstrap_tests` and should not be reached for outside CI.

Tier 3 runs in CI too, split rather than serial. On `/run-tests` the same
workflow starts four more jobs beside the suite, each on a runner of its own
with a nested stack of its own and the same 40 minute budget, each running one
marker expression with `make test_marker`:

| Job | `MARKER` |
| --- | --- |
| Tier (api key rotation) | `rotation and not pw_rotation and not rotation_isolated` |
| Tier (password rotation) | `pw_rotation and not rotation_isolated` |
| Tier (state changing wiring) | `wiring and not wiring_readonly` |
| Tier (killswitch) | `killswitch` |

`rotation_isolated` is already in the suite's own tiers, so neither rotation
shard repeats it. These jobs are reported, not required: they publish nothing
to `Tests Verified`, which keeps meaning what
[docs/MERGE_PIPELINE.md](MERGE_PIPELINE.md) says it means (the CI tiers passed
on this commit). Folding them in would make that context stricter and slower
and hold every unattended dependency merge and every merge queue entry on the
tiers least reliable on a hosted runner. A red tier shows on the pull request
as a failed check of its own, for the maintainer who asked for the run to read.
They do not run on the dependency bot path or in the merge queue.

`.github/workflows/nightly-tests.yml` runs every night against `main` (and on
demand from the Actions tab): the same four tier legs, so what merged
unattended is covered by the next morning, plus `rinse_and_repeat`
(`make test_marker MARKER=rinse_and_repeat`) and `make test_bootstrap`, which
bootstraps a stack from scratch, rotating every credential on the way, and
runs the CI tiers against it. Each leg is its own job with its own stack and
the same 40 minute budget. The whole of `make bootstrap_tests` (bootstrap,
then the full suite and `rinse_and_repeat` on that one stack) does not fit one
job and stays the bench's release bar. Nothing in the nightly is required; a
red night is a failed run and a notification, not a blocked merge.

That suite does not run on a push. It stands the whole stack up and takes
upward of twelve minutes, so a code owner asks for it by commenting
`/run-tests` on the pull request once the change has settled.

The run happens in the workflow that comment triggers
(`.github/workflows/integration-tests.yml`), rather than starting another one,
and publishes its result as a commit status on the pull request's head SHA.
Two earlier designs failed on exactly that point: a `workflow_dispatch` run is
dispatched off `main`, so its check lands on `main`'s head commit while a
required check is judged against the pull request's, and a label applied by a
workflow does nothing at all, because GitHub suppresses runs from events its
own token creates.

The required `Tests Verified` check is therefore a status the workflow
publishes, not a job. It is absent on a head no run has covered, which reads as
waiting and blocks the merge; `pending` from the moment a run is authorized;
and `success` or `failure` once the suite ends. A job gated on a condition
would be *skipped* instead, and branch protection counts a skipped job as
successful, which is the trap this shape avoids.

The exception is a pull request that changes nothing but prose: when the `code`
paths filter reports no runtime files touched, `docs_only_waiver` publishes a
passing status for the same context, since prose cannot break an integration
test. It only ever publishes success, and only on a positive answer from the
filter, so anything unclear leaves the check waiting.

An `issue_comment` workflow always runs the default branch's copy of itself, so
a pull request cannot alter the checks that gate it. The code under test is
checked out explicitly from the merge ref.

That matters more here than under the `pull_request` trigger this replaced,
because a comment triggered workflow holds the full secret set and a write
token where a fork's `pull_request` run holds neither. So the workflow is three
jobs, and the split is the boundary: `gate` decides who may ask and writes the
pending status, `suite` checks the pull request's code out and runs it with a
read-only token, and `publish` writes the result. Only `gate` and `publish` can
write a status, and neither ever sees the code. A secret reaches `suite` only
when the head branch lives in this repository, which takes write access to push
to, and the only secret left there is the Docker Hub login: a fork pulls
anonymously with a retry instead.

The VPN is the credential-free mock (see [docs/VPN_MOCK.md](VPN_MOCK.md)) on
every run, fork or not. There is no real provider credential in CI and there is
not meant to be one. Almost nothing needs one: the `killswitch` tier runs
against the mock (it stops and starts gluetun and asks whether the probe
container can still reach out), and `make test_nested` leaves it out because it
belongs to the serial tier, not because of the VPN. The one test the mock cannot
serve is listed under "What the nested run cannot cover" below.

CI and a bench run the suite the same way, in the nested test runner (see
"Where the suite runs" below), so there is no longer a podman version that
differs between them on purpose. The runner image's own podman, whatever
version it is, only starts the outer container; the stack runs on the podman
inside the image, the same one a bench runs it on. That also retired the
reason CI used to install an older podman: the `ubuntu-latest` image ships a
podman built without systemd support, which cannot schedule container
healthchecks, and the image's health ticker now runs them instead.

`make test_extended` runs `make test` plus a fourth pass: `rinse_and_repeat`
(stop/start and down/start lifecycle cycles), the single most expensive
marker by far and the only one that exercises the whole stack's startup
path rather than one credential or connection. It's kept out of the default
`make test` so day-to-day runs stay fast; run it deliberately before a
release.

`make test_prerequisites` runs only the `prerequisites` marker (pre-flight
checks, no stack needed at all), in the runner like every other target, so
its tool checks describe the runner's tools, which are the ones that stand
the stack up. What a host running a deployment needs is
`make check_requirements`, which runs on the host. `make test_no_rotate_passwords` runs
everything except `pw_rotation`, useful when iterating on something
unrelated to password rotation without paying for its slowest tier.

That marker also carries the static checks, the ones that read files rather
than a running stack, which is why the `Prerequisite Checks` job can run them
on every pull request without standing anything up.
`tests/test_prerequisites.py` holds the pre-flight system requirements and the
repo hygiene checks (live databases stay untracked, every seeded config has a
committed `.example`). `tests/test_renovate_pins.py` holds the dependency pin
checks: every image version variable a compose file interpolates carries a
`# renovate:` annotation unless the tag deliberately floats, every annotated
pin carries a digest unless it cannot hold one, that annotation names the image
the compose file actually pulls, the `customManagers` regex in
`.github/renovate.json5` captures every annotation in `versions.env`, and
every literal `matchPackageNames` entry (not a glob, regex or negation) names a
package some annotation declares or a Python requirement
(`tests/requirements.txt` or a `requirements.in`) pins, and
every service running a file bind mounted out of `patches/` has its image held
at a fixed version. Twelve pins once sat there unannotated and froze, and one
rule matched none of the five images it listed; neither state breaks anything
at runtime, so nothing but a static check can catch either. Its exemptions are explicit
tables in the module (`FLOATING`, `NO_DIGEST`, `NO_SERVICE`) and a stale entry
in one fails rather than quietly covering nothing. See
[docs/DEPENDENCY_UPDATES.md](DEPENDENCY_UPDATES.md) for what the two bots own.

`PYTEST_ARGS="..."` appends extra arguments to whichever pytest invocations
a target runs. Note `make test`/`test_extended` are multiple separate
pytest calls, each with its own `-m` marker filter, and pytest's `-m` is
single-value: passing `PYTEST_ARGS="-m security"` to those targets
overrides each pass's own filter rather than combining with it. Use
`make test_marker MARKER=security` when you want just one marker.

## Why a merge queue is the goal, not selective testing

`main` requires `strict` status checks (#117): a pull request has to be up to
date with the current `main` before it can merge, so every merge puts every
other open pull request behind and each of those needs a rebase and a fresh
suite run to catch back up. That has gotten worse as this stack grew, not
better: the suite now starts 34 services rather than 22, since CI began
applying `.env.tests` and the observability profiles came on, so a rerun costs
more wall clock than it used to. That churn is now gone: `main` is behind a
merge queue and required checks are no longer `strict`, so a merge does not
invalidate the other open pull requests and none of them needs a rebase and a
re-run. See [docs/MERGE_PIPELINE.md](MERGE_PIPELINE.md). This section is kept
because the question recurs, and covers only why a cheaper alternative to a
queue, running fewer tests rather than fewer times, was rejected.

Selective or per-service testing (running only the tests a change plausibly
touches, rather than the whole suite) was considered as a cheaper answer to
the same churn and rejected. Bootstrap, not the tests themselves, is where the
suite's cost actually is: on run 32863340140, standing the stack up was 77% of
the 681 second run and running the tests was 23%. A selective suite would
still pay to stand the stack up and save only the smaller half, for a
correctness question (which tests a change could plausibly affect) that is
itself expensive to answer accurately in a stack this interconnected.

## Full test coverage: `make bootstrap_tests`

`.env.example` ships several profiles disabled by default (an optional
observability stack, a couple of alternate/legacy apps), so a normal
bootstrap never exercises their code paths. `make bootstrap_tests` enables
every profile that has real pytest coverage, bootstraps from scratch, and
runs `test_extended`, including a local, credential-free WireGuard endpoint
(see [docs/VPN_MOCK.md](VPN_MOCK.md)) so qBittorrent, SABnzbd, and
everything wired through them can start and get exercised without a real
VPN provider account:

```shell
make bootstrap_tests
```

The profile overrides it applies come from `.env.tests`, merged onto `.env`
by `scripts/enable-test-profiles.sh`: for each `KEY=value` line in
`.env.tests`, it replaces that key's value in `.env` if the key already
exists there, or appends the line if it doesn't. `.env.tests` itself only
lists the lines that need to differ from `.env.example`'s own defaults.

It changes which profiles are enabled and rewrites every credential, exactly
like plain `make bootstrap` does, but only in the throwaway copy of the tree
inside the nested test runner, so this checkout's `.env` and any deployment on
the same machine are untouched. This is the release-validation command: a
clean `make bootstrap_tests` run with 0 failures is the bar every change in
this repo is held to before release. It stands the whole test profile set up,
so it wants the default `NESTED_MEMORY` (8g) to itself.

## Where the suite runs

Every test target except `make coverage` runs the suite in the nested test
runner, never on the host's engine and never with the host's Python. The
target streams the files git would commit (tracked, plus new ones not
ignored) into a throwaway container of devcontainer-airlock's
`airlock-podman-nested` image as a tar archive, the same way `make coverage`
does, unpacks it into a fresh git repository there, and runs
`tests/ci-suite.sh`, which sets `.env` up, applies the test profiles, seeds,
pulls, builds, starts the stack, waits for it, wires it and runs the tiers.
`integration-tests.yml` runs `make test_nested` itself, so CI and a bench run
exactly the same steps.

The image is rootless podman inside podman. The stack's containers, networks,
volumes and images live in that container's own storage, and nothing in it
talks to this machine's engine, so a deployment running here is invisible to
the suite and nothing the suite starts outlives it. What the host needs is
Podman, and the image, which the first run pulls (it is pinned by digest in
the Makefile as `NESTED_IMAGE`, and Renovate moves the digest). It is not
network isolation from the host: under rootless podman's default networking
the outer container can still reach a service listening on this machine.

The nested stack reaches itself the way a deployment does, through the ports
it publishes on the machine it runs on, which here is the outer container.
`tests/ci-suite.sh` sets `LAN_IP` to that container's own address (found the
way `make bootstrap` finds a host's), and `scripts/wire-connections.sh` tries
`LAN_IP` first when it points the *arr apps at Jellyfin's published port. Its
fallback, `host.containers.internal`, is no good here: in a runner started by
an engine using slirp4netns (the podman on CI's runners) it names the machine
running the runner, so it reaches either nothing or a stack outside the one
under test, and a pass against that stack is a false one.
`test_jellyfin_connection_points_at_a_reachable_jellyfin` therefore requires
every Jellyfin connection to point at `LAN_IP`. The download clients need none
of this: they reach gluetun at its fixed address on the stack's own
`services` network.

The run uses the flags the image documents (devcontainer-airlock's
`docs/IMAGES.md`, "The nested test runner"): `/dev/fuse` and `/dev/net/tun`,
`--security-opt label=type:container_engine_t` and
`--security-opt unmask=ALL`, a memory cap and a named storage volume. There is
no `--user`: the image starts as container root, hands the nested engine a
cgroup subtree where the host delegates one, and drops to its `podman` account
before the suite runs. Its first line of output says which way that went,
`podman-nested: nested cgroups on (...)` or `off (...)`, and
`tests/ci-suite.sh` repeats the answer as its first step. The
stack adds two devices of its own. cadvisor reads `/dev/kmsg`. Jellyfin maps
its GPU device, and a container started inside another container cannot be
handed the `/dev/dri` directory, so the outer container gets `/dev/null` at
`/dev/dri/card0` and the stack's `JELLYFIN_DRI_DEVICE` is set to that node
(see [docs/CONTAINER_LIMITS.md](CONTAINER_LIMITS.md)). Podman schedules
healthchecks with systemd timers and there is no systemd in the image, so its
health ticker runs every container's healthcheck on a ten second tick.

The Makefile's variables, set on the command line:

- `NESTED_MEMORY` (default `8g`) caps the whole nested stack. Leave it empty
  where the outer engine cannot apply a cgroup limit.
- `NESTED_LABEL` (default `type:container_engine_t`). On an SELinux host the
  TUN device reaches gluetun under that domain only with the policy module in
  devcontainer-airlock's `host/selinux`, and `/dev/kmsg`, which cadvisor
  reads, is refused under it either way (that module does not cover it). So
  an SELinux bench running the full profile set sets `NESTED_LABEL=disable`;
  `tests/ci-suite.sh` stops before pulling anything and says so when cadvisor
  is enabled and the device cannot be read. Where SELinux is off, as on CI's
  runners, it does nothing.
- `NESTED_STORAGE` names the volume holding the nested images, kept between
  runs so they are not pulled again. `podman volume rm` it to reclaim the
  space. The container itself goes with `podman rm -v` once the run ends,
  since the image declares anonymous volumes as well.
- `SUITE_DISABLE_PROFILES` lists `*_PROFILE` variables to switch off after the
  test profiles are applied, for a reduced stack on a machine without the
  memory, for example
  `SUITE_DISABLE_PROFILES="GRAFANA_PROFILE LOKI_PROFILE" NESTED_MEMORY=4g`.
- `NESTED_REGISTRY_SECRET` names a podman secret holding a registry auth file
  for the nested pulls, which is how CI's Docker Hub login reaches them.

The `suite_*` targets in the Makefile are the tiers themselves. They refuse to
run anywhere but inside the runner.

## What the nested run cannot cover, and what covers it instead

The aim is to test everything that can be tested, and where an environment
cannot, to isolate, mock or reduce rather than to leave a test that skips
without saying why. These are the known gaps of the nested runs CI makes
(`make test_nested`, the tier jobs and the nightly legs), each with its reason
and what stands in for it.

- **jDownloader2's first boot.** jDownloader2 runs a mandatory self update on
  its first boot, before its `RemoteAPIConfig.json`, and so its API, exists at
  all. Behind the mock VPN that update never completes (it stalls on its own
  "No Connection to the Internet" dialog, confirmed live), so
  `tests/test_jdownloader2.py::test_mylar_reaches_jdownloader2_api` skips
  whenever gluetun points at the mock, which in the nested runner is every run.
  Nothing automated covers it; it runs on a bench whose gluetun holds a real
  provider credential. See [docs/JDOWNLOADER2.md](JDOWNLOADER2.md).
- **Per container limits and statistics without a delegated cgroup.** The
  runner image turns nested cgroups on only when the host hands the outer
  container a cgroup v2 tree of its own (devcontainer-airlock's
  `docs/IMAGES.md`, "Cgroups for the nested containers"). With them on, the
  stack's `*_CPUS` and `*_MEMORY` limits are enforced inside the runner and
  `podman stats` has data, so `test_podman_exporter_cpu_metrics` and
  `test_podman_exporter_memory_metrics` run. A bench running rootless podman
  under systemd gets that by default. A hosted runner does not: its job runs
  in a cgroup owned by root, so every CI job here probes a transient systemd
  scope with `Delegate=yes`, starts the image inside it, and runs the stack
  in that scope only when the image's own line says
  `podman-nested: nested cgroups on`. Otherwise the run goes ahead with
  cgroups off: the limits are accepted and ignored, and the two tests skip,
  reading `podman info` for the controllers and the exporter container's
  `HostConfig.Cgroups` for the mode, never a configuration file. The first
  step of `tests/ci-suite.sh` says which way a run went, and on a runner
  posts it as a notice on the run's summary. The rest of the exporter (scrape
  target up, container names present) is checked either way.
- **nzbget.** Off in CI on purpose: `NZBGET_PROFILE` stays disabled in
  `.env.tests` because its nginx location in
  `configs/nginx/templates/default.conf.template` is commented out as a legacy
  endpoint, so its proxied tests could never pass. SABnzbd is the usenet client
  the stack enables and the suite covers.
- **A real GPU.** A container started inside another container cannot be
  handed the `/dev/dri` directory, so the runner gets `/dev/null` at
  `/dev/dri/card0` and Jellyfin maps that (see "Where the suite runs").
  Jellyfin starts and every test of it runs, but nothing transcodes on
  hardware. That is a bench question with a real render node.
- **WireGuard as a loadable module.** The runner shares the host's kernel but
  not its `/lib/modules`, so `test_wireguard_available` cannot ask `modinfo`
  about a module that is available and not yet loaded, and skips saying so
  when it is not already loaded. `make check_requirements`, which runs on the
  host, asks the host.
- **The bench's full release run.** `make bootstrap_tests` (bootstrap, the
  full suite and `rinse_and_repeat` on one stack) is longer than a CI job's
  budget. CI covers its parts on separate stacks instead: the suite and the
  tier jobs on `/run-tests`, and the tier, rinse and bootstrap legs nightly
  (see "Markers and tiers"). Running the whole thing on one stack before a
  release stays with a bench.

## The unit tier

Everything above tests the stack. `tests/unit` tests the code this repository
writes, as code: the Python in `scripts/`, a growing list of its shell scripts
(in `scripts/`, `.claude/hooks/` and the containers' init hooks under
`configs/`), and the JavaScript Homepage loads, run with every external they
drive replaced by a stand in. No container, no network, no podman or docker,
nothing outside each test's own temporary directory, so it runs anywhere and in
seconds.

```shell
make coverage
```

`make coverage` runs it three times, each in a podman container that sees only
the files git would commit, streamed in as a tar archive (no mount of this
checkout, no `.env`, no credentials):

- The Python run is under coverage.py and has to reach **100% of the lines
  and branches of every Python file in `scripts/`** (`.coveragerc`). A new
  script there is measured from the moment it exists, so it ships with tests.
- The shell run goes through `tests/unit/run-shell-tests.sh` under kcov, which
  runs `tests/unit/<name>.test.sh` for every shell script the repository
  writes, and each has to reach **100% of its lines** (kcov records no
  branches for bash). Nobody lists them: the Makefile finds them as
  `COVERAGE_SHELL_SCRIPTS`, every file git would commit that ends in `.sh` or
  `.bash` or starts with a `sh`, `bash` or `dash` shebang, minus `tests/` and
  the vendored paths in `SHELL_EXCLUDE`, plus any in `SHELL_EXTRA` that
  neither identifies. A new script is measured from the moment it exists, so
  it ships with tests. `make print-shell-scripts` prints the set.
- The JavaScript run goes through `tests/unit/*.test.js` under node's own test
  runner, and every file in the Makefile's `COVERAGE_JS_SOURCES` has to reach
  **100% of its lines, branches and functions**.
  `configs/homepage/config/custom.js` is browser code, so its test installs a
  stand in `document` and `window` as globals and loads the file afresh for
  each case.

It writes `coverage/coverage.xml`, `coverage/shell.xml` and
`coverage/lcov.info`, which SonarQube Cloud reads (`sonar-project.properties`),
and fails when any of the three falls short. The `SonarQube` job runs it on
every pull request, and it is a `pre-push` hook, so run `pre-commit install`
again in an existing clone to pick it up. It needs podman on `PATH`; in a
devcontainer-airlock workbench run it as `l2 --engine --net -- make coverage`.

How the tier keeps out of the integration suite: `pytest.ini`'s
`norecursedirs` stops every integration target from collecting `tests/unit`,
and `--confcutdir=tests/unit` stops the unit tier from loading
`tests/conftest.py`, which imports the Docker SDK and reads `.env`. Every unit
test carries the `unit` marker. A script is loaded by path
(`tests/unit/conftest.py`'s `load_script`), since the hyphenated names cannot
be imported, and driven through its own functions, with podman, the Podman
socket, HTTP and the filesystem it manages swapped for stand ins. A shell test
runs its script as its own `bash` process with stub commands first on `PATH`
and the stub directory as the only other thing there when the script must not
find a real one.

A new shell script needs `tests/unit/<name>.test.sh` (the existing ones show
the pattern) before `make coverage` passes again; vendored shell goes in
`SHELL_EXCLUDE` with a comment saying why. Two things kcov does that are worth knowing: it
counts a `: '...'` block comment as code it never saw run, so write those as
`#` comments, and under kcov a script's `set -x` trace goes to kcov rather than
to standard error. kcov also counts lines it can never see run: every line of
a multi line quoted program handed to awk or another interpreter (use a quoted
here document), the later lines of a command continued with `\`, the first
line of an assignment from a command substitution spread over several lines,
an array literal spread over several, the `done` of a loop or the `)` of a
subshell that carries a redirection (open the file on a descriptor first, or
make the subshell a function), and an empty `case` arm (give it a `:`).
Worse, kcov stops reading a script altogether at a here document opened on
an `if` line (`if python3 - <<EOF; then`), so nothing below it is measured
and the report still reads 100%: run such a here document from a function
the `if` calls. A test that clears the environment with `env -i`
drops the variables kcov traces through, so unset single variables with
`env -u` instead. A prompt guarded by `[[ -t 0 ]]` is driven on a pseudo
terminal with `tests/unit/with-tty.py`.

The scripts that drive the running stack share `tests/unit/stack-stubs.bash`.
Each one runs in a scratch repository against `tests/unit/stack-stub.py`, a
single program standing in for podman, jq, yq and the rest: its podman answers
each app's API from rules the test writes, keyed on the URL asked for, and it
logs every call, so a test checks the requests a real run would make. Its jq
knows only the filters those scripts use, each written out in Python, so a
script that gains a filter needs a line in that table. The integration suite
still runs these scripts for real against the stack.

### Updating the unit tier's dependencies

`tests/unit/requirements.in` carries exact pins, and
`tests/unit/requirements.txt` is a lock compiled from it with every hash,
which `make coverage` installs with `--require-hashes --only-binary=:all:`.
Renovate's `pip-compile` manager bumps both. To change one by hand, edit the
`.in` file and regenerate the lock in a container, from `tests/unit`:

```shell
podman run --rm -v "$PWD:/w:rw,Z" -w /w ghcr.io/astral-sh/uv:python3.14-trixie-slim \
  uv pip compile --generate-hashes --python-version=3.14 --exclude-newer=P7D \
  --output-file=requirements.txt requirements.in
```

That is the command in the lock's own header, which Renovate replays.
`--exclude-newer=P7D` leaves out anything released in the last seven days,
dependencies of dependencies included. Keep pytest, pytest-xdist and pyyaml
equal to their pins in `tests/requirements.txt`, the integration suite's own environment,
which is not a lock and is unchanged.

`scripts/requirements.in` and its lock `scripts/requirements.txt` work the
same way, from `scripts`. They hold the pyyaml and bcrypt that
`tests/ci-suite.sh` installs in the nested test runner before seeding the
stack, since `scripts/permissions.py` and the password hashing in
`scripts/rotate-passwords.sh` run there with that interpreter directly.

#### A security fix younger than seven days

The seven day window also holds back a security release, and Renovate
cannot make an exception: it replays the header's command as written, so its
pull request for a vulnerability alert fails to regenerate the lock and says
so. Update that one package by hand, in the same container and from the
lock's directory, letting it past the window and asking for its newest
release (`--upgrade-package`; without it, uv keeps the version already in the
lock, so a vulnerable dependency of a dependency would not move):

```bash
podman run --rm -v "$PWD:/w:rw,Z" -w /w ghcr.io/astral-sh/uv:python3.14-trixie-slim \
  uv pip compile --generate-hashes --python-version=3.14 --exclude-newer=P7D \
  --exclude-newer-package "<package>=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --upgrade-package "<package>" \
  --output-file=requirements.txt requirements.in
```

Then edit the lock's header back to the standard command above, by hand,
removing `--exclude-newer-package` (uv does not record `--upgrade-package`
there). Left in, the per package date is fixed, so it would hold that
package at today's releases for good. Read the lock's diff before
committing: the other pins are kept as preferences, not guarantees, so uv
moves another package too when the fix needs it, and each such move gets
the same review as the fix. The next Renovate update replays the standard
command once the fix is past the window.

## Adding a test

Register a new marker in `pytest.ini` before using it (an unregistered
marker fails collection under `--strict-markers`-style configs and is easy
to typo). Prefer extending an existing test file's parametrization over
adding a new file when the new case is another instance of an existing
pattern (another app rotating, another indexer wiring); see
`tests/conftest.py` for the shared fixtures (`docker_client`,
`running_containers`, `skip_if_not_running_fresh`, `SERVICES`, and so on)
before writing your own container/HTTP helpers.

A new compose service goes into `SERVICES`, which gives it the containers
tier (running, healthy, no restart loop), or into `NOT_IN_SERVICES` beside
it with what covers it instead. `tests/test_compose_config.py` fails for a
service in neither, and for a `profile_var` that is not the profile compose
reads.

---

See also: [README.md](../README.md), [docs/MERGE_PIPELINE.md](MERGE_PIPELINE.md),
[docs/MAKE_COMMANDS.md](MAKE_COMMANDS.md), [docs/CONTRIBUTING.md](CONTRIBUTING.md)
