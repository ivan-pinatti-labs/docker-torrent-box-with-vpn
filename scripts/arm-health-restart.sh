#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Usage: ./scripts/arm-health-restart.sh [--off] <service> [<service> ...]
#
# Sets podman's restart on health failure on the running container of each
# service that has a health check, so a container that turns unhealthy is
# restarted rather than left broken until someone notices, such as a
# qBittorrent left disconnected after a VPN reconnect (#608). `make start`
# and `make restart` run this once the stack is up, with the enabled
# services, `make arm_health_restart` runs it alone, and the rotation scripts
# run it for homepage after they recreate it.
#
# With --off it takes the action off again, from every container of those
# services, running or not, and waits for nothing. `make start` and `make
# restart` do that first: a container keeps the action through a stop and a
# start, and a slow cold start (Lidarr has needed over 120s on a CI runner,
# where a ticker runs every health check every ten seconds) could use up its
# retries and be restarted before it ever came up, and again on every start
# after.
#
# For the same reason a container is set once it is healthy, waiting up to
# ARM_HEALTH_TIMEOUT seconds (300) for the others. At the end of the wait,
# one that is unhealthy is set all the same, since restarting it is what the
# action is for (a qBittorrent already disconnected when this first runs);
# one still starting is left without it and named in a warning.
#
# It is set with `podman update` because compose has no key for it, and
# podman-compose's --podman-run-args would pass the flag to every container,
# where podman refuses it on one with no health check ("cannot set
# on-failure action to restart without a health check"). A recreated
# container loses it: the scripts that recreate one, and `make recreate`, run
# this again, and a recreate by hand ends with `make start`.
#
# Skipped:
# - The VPN container (VPN_PROVIDER, gluetun): it restarts its own VPN, and
#   restarting the container would leave every container that shares its
#   network namespace without a network (see heal_vpn_dependents).
# - Docker, which has no such setting: there nothing restarts an unhealthy
#   container.
# - A podman whose `update` cannot set it (no --health-on-failure): said
#   once, not an error.
# - A service with no container, no health check, or the action already as
#   wanted.
#
# A service's containers are found by their compose project and service
# labels, as assert-stack-started.sh finds them, so a container_name
# override changes nothing and a container of another compose project is
# never touched; each is then inspected and updated by ID. The project is
# COMPOSE_PROJECT_NAME, else the one .env sets, else the checkout's folder
# name, as compose takes it.
#
# Exits 1 when podman failed or refused on a container or one never left
# its start, after handling every other one; the caller decides whether that
# stops it.
set -o nounset
set -o pipefail

want=restart
if [[ "${1:-}" == --off ]]; then
  want=none
  shift
fi
if [[ $# -eq 0 ]]; then
  echo "usage: arm-health-restart.sh [--off] <service> [<service> ...]" >&2
  exit 2
fi

timeout="${ARM_HEALTH_TIMEOUT:-300}"
readonly INTERVAL=5
case "${timeout}" in
'' | *[!0-9]*)
  echo "ERROR: ARM_HEALTH_TIMEOUT must be a whole number of seconds, got '${timeout}'." >&2
  exit 2
  ;;
esac
# Decimal, so 08 is eight seconds and not an invalid octal number.
readonly TIMEOUT=$((10#${timeout}))

runtime="${RUNTIME:-}"
if [[ -z "${runtime}" ]]; then
  if command -v podman >/dev/null 2>&1; then
    runtime=podman
  else
    runtime=docker
  fi
fi

if [[ "${runtime}" != podman ]]; then
  echo "Restart on health failure: ${runtime} has none, so nothing restarts an unhealthy container."
  exit 0
fi

# Read whole before the search: grep --quiet in a pipe stops reading at the
# match, and under pipefail the broken pipe podman then writes into reads as
# no match.
help="$(podman update --help 2>/dev/null)"
if [[ "${help}" != *--health-on-failure* ]]; then
  echo "Restart on health failure: this podman cannot set it on a running container (podman update has no --health-on-failure), so nothing restarts an unhealthy container."
  exit 0
fi

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/dotenv.sh
. "${repo_root}/scripts/lib/dotenv.sh"
# The environment, else .env read as compose reads it (its last assignment
# wins), else the folder name, as compose falls back to.
project="${COMPOSE_PROJECT_NAME:-}"
[[ -n "${project}" ]] || project="$(dotenv_get -n COMPOSE_PROJECT_NAME "${repo_root}/.env")" ||
  project="$(basename "${repo_root}")"
vpn="${VPN_PROVIDER:-gluetun}"
# Taking it off reaches stopped containers too: they keep it until started.
all=()
[[ "${want}" == none ]] && all=(--all)

changed=()
failed=()
# <service>|<container ID>, one per container of this project.
pending=()
for service in "$@"; do
  [[ "${service}" == "${vpn}" ]] && continue
  if ! ids="$(podman ps "${all[@]+"${all[@]}"}" --filter "label=com.docker.compose.project=${project}" \
    --filter "label=com.docker.compose.service=${service}" --format '{{.ID}}')"; then
    failed+=("${service}")
    continue
  fi
  for id in ${ids}; do
    pending+=("${service}|${id}")
  done
done

# set_action <service> <id>: podman update, recording the outcome.
set_action() {
  if podman update --health-on-failure="${want}" "${2}" >/dev/null; then
    changed+=("${1}")
  else
    failed+=("${1}")
  fi
}

elapsed=0
while [[ ${#pending[@]} -gt 0 ]]; do
  waiting=()
  for entry in "${pending[@]}"; do
    service="${entry%%|*}"
    id="${entry#*|}"
    # <action>|<health>, empty when the container has no health check.
    if ! state="$(podman container inspect --format '{{if .Config.Healthcheck}}{{.Config.HealthcheckOnFailureAction}}|{{.State.Health.Status}}{{end}}' "${id}")"; then
      failed+=("${service}")
      continue
    fi
    if [[ -z "${state}" || "${state%%|*}" == "${want}" ]]; then
      continue
    fi
    health="${state#*|}"
    if [[ "${want}" == none || "${health}" == healthy ]]; then
      set_action "${service}" "${id}"
    elif [[ "${health}" == unhealthy ]] && ((elapsed >= TIMEOUT)); then
      set_action "${service}" "${id}"
    else
      waiting+=("${entry}")
    fi
  done
  pending=("${waiting[@]+"${waiting[@]}"}")
  if [[ ${#pending[@]} -eq 0 ]]; then
    break
  fi
  if ((elapsed >= TIMEOUT)); then
    break
  fi
  if ((elapsed == 0)); then
    echo "Waiting up to ${TIMEOUT}s for ${#pending[@]} container(s) to turn healthy before setting restart on health failure..."
  fi
  sleep "${INTERVAL}"
  elapsed=$((elapsed + INTERVAL))
done

if [[ ${#changed[@]} -gt 0 ]]; then
  if [[ "${want}" == restart ]]; then
    echo "Restart on health failure set on: ${changed[*]}"
  else
    echo "Restart on health failure taken off: ${changed[*]}"
  fi
fi
status=0
if [[ ${#pending[@]} -gt 0 ]]; then
  echo "WARNING: still starting after ${TIMEOUT}s, so restart on health failure is not set on: $(printf '%s\n' "${pending[@]%%|*}" | tr '\n' ' ')" >&2
  status=1
fi
if [[ ${#failed[@]} -gt 0 ]]; then
  echo "WARNING: podman failed to change restart on health failure for: ${failed[*]}" >&2
  status=1
fi
exit "${status}"
