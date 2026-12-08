#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Tests for scripts/arm-health-restart.sh. Every line of the script has to run
# in one of them: `make coverage` runs this file under kcov and fails below
# 100%.
#
# podman is a stub keeping one file per container under c/, holding its
# restart on health failure action, `none` until set, or nothing for a
# container with no health check. `update --help` lists --health-on-failure
# unless the file old-podman exists, and `update` refuses a container listed
# under refuse/. Every call is logged.

set -o errexit
set -o pipefail
set -o nounset

__script="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/arm-health-restart.sh"
__bash="$(command -v bash)"
__scratch="$(mktemp -d)"
trap 'rm -rf "${__scratch}"' EXIT
__failures=0
__bin="${__scratch}/bin"
__bare="${__scratch}/bare"
__state="${__scratch}/state"
# The Makefile and the rotation scripts pass these; a test sets its own.
unset RUNTIME CONTAINER_PREFIX VPN_PROVIDER

mkdir -p "${__bin}" "${__bare}"
ln -s "$(command -v grep)" "${__bin}/grep"
# The stub reads its state with cat; the script itself needs only grep.
ln -s "$(command -v cat)" "${__bin}/cat"
ln -s "$(command -v grep)" "${__bare}/grep"
cat >"${__bin}/podman" <<EOF
#!${__bash}
state='${__state}'
echo "podman \$*" >>"\${state}/log"
case "\${1} \${2}" in
"update --help")
  [[ -e "\${state}/old-podman" ]] || echo "      --health-on-failure string   action to take once the container turns unhealthy"
  echo "      --memory string              Memory limit"
  ;;
"container inspect")
  [[ -f "\${state}/c/\${5}" ]] || { echo "Error: no such container \${5}" >&2; exit 125; }
  cat "\${state}/c/\${5}"
  ;;
update\ --health-on-failure=*)
  if [[ -e "\${state}/refuse/\${3}" ]]; then
    echo "Error: cannot update \${3}" >&2
    exit 125
  fi
  echo "\${2#--health-on-failure=}" >"\${state}/c/\${3}"
  ;;
*) exit 1 ;;
esac
EOF
chmod +x "${__bin}/podman"

# Resets the stub's state. Arguments are <container>=<action>, an empty
# action for a container with no health check.
fresh() {
  rm -rf "${__state}"
  mkdir -p "${__state}/c" "${__state}/refuse"
  : >"${__state}/log"
  local pair
  for pair in "$@"; do
    printf '%s' "${pair#*=}" >"${__state}/c/${pair%%=*}"
  done
}

run() {
  __status=0
  PATH="${__bin}" "${__bash}" "${__script}" "$@" \
    </dev/null >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
}

where() {
  case "${1}" in
  out | err) echo "${__scratch}/${1}" ;;
  log) echo "${__state}/log" ;;
  *) echo "${__state}/c/${1}" ;;
  esac
}

fail() {
  echo "FAIL ${1}" >&2
  echo "--- out" >&2
  cat "${__scratch}/out" >&2
  echo "--- err" >&2
  cat "${__scratch}/err" >&2
  echo "--- log" >&2
  cat "${__state}/log" >&2
  __failures=$((__failures + 1))
}

# check <name> <expected exit> <where> <text>...: the run exited as expected
# and every text is in that file (a container's name reads its action).
check() {
  local name="${1}" want_status="${2}" path text
  path="$(where "${3}")"
  shift 3
  if [[ "${__status}" -ne "${want_status}" ]]; then
    fail "${name}: exit ${__status}, wanted ${want_status}"
    return
  fi
  for text in "$@"; do
    if ! grep --quiet --fixed-strings -- "${text}" "${path}" 2>/dev/null; then
      fail "${name}: '${text}' not in ${path#"${__scratch}"/}"
      return
    fi
  done
  echo "ok ${name}"
}

# refute <name> <where> <text>: the text is not in that file.
refute() {
  local path
  path="$(where "${2}")"
  if grep --quiet --fixed-strings -- "${3}" "${path}" 2>/dev/null; then
    fail "${1}: '${3}' found in ${path#"${__scratch}"/}"
  else
    echo "ok ${1}"
  fi
}

fresh
run
check "no service is a usage error" 2 err "usage: arm-health-restart.sh"

fresh qbittorrent=none
RUNTIME=docker run qbittorrent
check "docker has no such setting" 0 out "docker has none, so nothing restarts an unhealthy container"
refute "docker never calls podman" log "podman"

fresh qbittorrent=none
run qbittorrent
check "podman on PATH is the runtime when none is given" 0 qbittorrent "restart"

fresh qbittorrent=none
__status=0
PATH="${__bare}" "${__bash}" "${__script}" qbittorrent \
  </dev/null >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
check "without podman the runtime is docker" 0 out "docker has none"

fresh qbittorrent=none
touch "${__state}/old-podman"
RUNTIME=podman run qbittorrent
check "a podman that cannot update it says so" 0 out "this podman cannot set it on a running container"
check "and leaves the container as it is" 0 qbittorrent "none"
refute "and never tries" log "update --health-on-failure"

fresh dev-qbittorrent=none dev-calibre=none dev-cron_log_rotator= dev-homepage=restart dev-gluetun=none
CONTAINER_PREFIX=dev- RUNTIME=podman run qbittorrent calibre cron_log_rotator homepage gluetun missing
check "a container with a health check gets restart" 0 dev-qbittorrent "restart"
check "every one of them" 0 dev-calibre "restart"
check "named in one line" 0 out "Restart on health failure set on: dev-qbittorrent dev-calibre"
refute "one with no health check is left alone" log "update --health-on-failure=restart dev-cron_log_rotator"
refute "one that already has it is left alone" log "update --health-on-failure=restart dev-homepage"
refute "gluetun is left alone" log "dev-gluetun"
check "and keeps no action" 0 dev-gluetun "none"
refute "a missing container is no error" err "missing"

fresh wireguard=none gluetun=none
VPN_PROVIDER=wireguard RUNTIME=podman run wireguard gluetun
refute "the VPN container is the one VPN_PROVIDER names" log "update --health-on-failure=restart wireguard"
check "so gluetun under another provider is an ordinary service" 0 gluetun "restart"

fresh homepage=restart
RUNTIME=podman run homepage
check "nothing to set is quiet" 0 out
refute "and prints no list" out "set on:"

fresh qbittorrent=none calibre=none
touch "${__state}/refuse/qbittorrent"
RUNTIME=podman run qbittorrent calibre
check "a refusal is an error" 1 err "WARNING: podman refused restart on health failure for: qbittorrent"
check "after the others are set" 1 calibre "restart"

if [[ "${__failures}" -gt 0 ]]; then
  echo "${__failures} failed" >&2
  exit 1
fi
