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
# A recreated container loses it, which is why every path that recreates one
# runs this again.
#
# Skipped:
# - The VPN container (VPN_PROVIDER, gluetun): it restarts its own VPN, and
#   restarting the container would leave every container that shares its
#   network namespace without a network (see heal_vpn_dependents).
# - Docker, which has no such setting: there nothing restarts an unhealthy
#   container.
# - A podman whose `update` cannot set it (no --health-on-failure): said
#   once, not an error.
# - A service whose container does not exist, has no health check, or
#   already has it.
# - A container of another compose project: a second checkout whose
#   containers would take the same names never changes this one's.
#
# Containers are named ${CONTAINER_PREFIX}<service>, as heal_vpn_dependents
# names them, and the project is COMPOSE_PROJECT_NAME, else the one .env
# sets, else the checkout's folder name, as compose takes it. Exits 1 when podman refused to set it on a container, after
# trying every other one; the caller decides whether that stops it.
set -o nounset
set -o pipefail

if [[ $# -eq 0 ]]; then
  echo "usage: arm-health-restart.sh <service> [<service> ...]" >&2
  exit 2
fi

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
prefix="${CONTAINER_PREFIX:-}"
vpn="${VPN_PROVIDER:-gluetun}"
armed=()
refused=()
for service in "$@"; do
  [[ "${service}" == "${vpn}" ]] && continue
  container="${prefix}${service}"
  # <project>|<action>, the action empty when the container has no health
  # check; the inspect fails when there is no such container.
  if ! found="$(podman container inspect --format '{{index .Config.Labels "com.docker.compose.project"}}|{{if .Config.Healthcheck}}{{.Config.HealthcheckOnFailureAction}}{{end}}' "${container}" 2>/dev/null)"; then
    continue
  fi
  action="${found##*|}"
  if [[ "${found%|*}" != "${project}" || -z "${action}" || "${action}" == restart ]]; then
    continue
  fi
  if podman update --health-on-failure=restart "${container}" >/dev/null; then
    armed+=("${container}")
  else
    refused+=("${container}")
  fi
done

if [[ ${#armed[@]} -gt 0 ]]; then
  echo "Restart on health failure set on: ${armed[*]}"
fi
if [[ ${#refused[@]} -gt 0 ]]; then
  echo "WARNING: podman refused restart on health failure for: ${refused[*]}" >&2
  exit 1
fi
