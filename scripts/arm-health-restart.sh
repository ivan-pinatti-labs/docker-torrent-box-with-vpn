#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Usage: ./scripts/arm-health-restart.sh <service> [<service> ...]
#
# Sets podman's restart on health failure on the running container of each
# service that has a health check, so a container that turns unhealthy is
# restarted rather than left broken until someone notices, such as a
# qBittorrent left disconnected after a VPN reconnect (#608). `make start`
# runs this after every `compose up`, with the enabled services, and the
# rotation scripts run it for homepage after they recreate it.
#
# It is set with `podman update` on the running container because compose
# has no key for it, and podman-compose's --podman-run-args would pass the
# flag to every container, where podman refuses it on one with no health
# check ("cannot set on-failure action to restart without a health check").
# A recreated container loses it: the scripts that recreate one run this
# again, and the documented manual recreates end with `make start`.
#
# A container is set only once it is healthy, waiting up to
# ARM_HEALTH_TIMEOUT seconds (300) for the ones still coming up. Set any
# earlier, a slow first start (Lidarr has needed over 120s on a CI runner,
# where a ticker runs every health check every ten seconds) could use up its
# retries and be restarted before it ever came up, and again on every start
# after. One still not healthy at the end keeps no action, and the next
# `make start` sets it.
#
# Skipped:
# - The VPN container (VPN_PROVIDER, gluetun): it restarts its own VPN, and
#   restarting the container would leave every container that shares its
#   network namespace without a network (see heal_vpn_dependents).
# - Docker, which has no such setting: there nothing restarts an unhealthy
#   container.
# - A podman whose `update` cannot set it (no --health-on-failure): said
#   once, not an error.
# - A service with no running container, no health check, or the action
#   already set.
#
# A service's container is found by its compose project and service labels,
# as assert-stack-started.sh finds it, so a container_name override changes
# nothing and a container of another checkout is never touched; it is then
# inspected and updated by ID. The project is COMPOSE_PROJECT_NAME, else the
# one .env sets, else the checkout's folder name, as compose takes it.
#
# Exits 1 when podman refused it on a container or one never turned healthy,
# after handling every other one; the caller decides whether that stops it.
set -o nounset
set -o pipefail

if [[ $# -eq 0 ]]; then
  echo "usage: arm-health-restart.sh <service> [<service> ...]" >&2
  exit 2
fi

readonly TIMEOUT="${ARM_HEALTH_TIMEOUT:-300}"
readonly INTERVAL=5
case "${TIMEOUT}" in
'' | *[!0-9]*)
  echo "ERROR: ARM_HEALTH_TIMEOUT must be a whole number of seconds, got '${TIMEOUT}'." >&2
  exit 2
  ;;
esac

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
project="${COMPOSE_PROJECT_NAME:-}"
if [[ -z "${project}" && -f "${repo_root}/.env" ]]; then
  project="$(sed -n 's/^COMPOSE_PROJECT_NAME=//p' "${repo_root}/.env" | head -1 | tr -d '"')"
fi
[[ -n "${project}" ]] || project="$(basename "${repo_root}")"
vpn="${VPN_PROVIDER:-gluetun}"

# <service>|<container ID>, one per running container of this project.
pending=()
for service in "$@"; do
  [[ "${service}" == "${vpn}" ]] && continue
  # `|| [[ -n ]]` keeps a last line with no newline after it.
  while read -r id || [[ -n "${id}" ]]; do
    [[ -n "${id}" ]] && pending+=("${service}|${id}")
  done < <(podman ps --filter "label=com.docker.compose.project=${project}" \
    --filter "label=com.docker.compose.service=${service}" --format '{{.ID}}' 2>/dev/null)
done

armed=()
refused=()
elapsed=0
while [[ ${#pending[@]} -gt 0 ]]; do
  waiting=()
  for entry in "${pending[@]}"; do
    service="${entry%%|*}"
    id="${entry#*|}"
    # <action>|<health>, empty when the container has no health check; the
    # inspect fails when the container is gone.
    state="$(podman container inspect --format '{{if .Config.Healthcheck}}{{.Config.HealthcheckOnFailureAction}}|{{.State.Health.Status}}{{end}}' "${id}" 2>/dev/null)" || continue
    if [[ -z "${state}" || "${state%%|*}" == restart ]]; then
      continue
    fi
    if [[ "${state#*|}" != healthy ]]; then
      waiting+=("${entry}")
    elif podman update --health-on-failure=restart "${id}" >/dev/null; then
      armed+=("${service}")
    else
      refused+=("${service}")
    fi
  done
  pending=("${waiting[@]+"${waiting[@]}"}")
  if [[ ${#pending[@]} -eq 0 ]] || ((elapsed >= TIMEOUT)); then
    break
  fi
  if ((elapsed == 0)); then
    echo "Waiting up to ${TIMEOUT}s for ${#pending[@]} container(s) to turn healthy before setting restart on health failure..."
  fi
  sleep "${INTERVAL}"
  elapsed=$((elapsed + INTERVAL))
done

if [[ ${#armed[@]} -gt 0 ]]; then
  echo "Restart on health failure set on: ${armed[*]}"
fi
status=0
if [[ ${#pending[@]} -gt 0 ]]; then
  echo "WARNING: not healthy after ${TIMEOUT}s, so restart on health failure is not set on: $(printf '%s\n' "${pending[@]%%|*}" | tr '\n' ' ')" >&2
  status=1
fi
if [[ ${#refused[@]} -gt 0 ]]; then
  echo "WARNING: podman refused restart on health failure for: ${refused[*]}" >&2
  status=1
fi
exit "${status}"
