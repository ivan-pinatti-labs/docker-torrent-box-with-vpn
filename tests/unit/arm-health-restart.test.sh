#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Tests for scripts/arm-health-restart.sh. Every line of the script has to run
# in one of them: `make coverage` runs this file under kcov and fails below
# 100%.
#
# The script runs through a symlink in a scratch repository, so the .env it
# reads and the folder name it falls back to are the test's own. podman is a
# stub keeping one file per running container under c/, named by its ID and
# holding <compose project>|<compose service>|<action>|<health>: the action
# on a failed health check, `none` until set, empty for a container with no
# health check, or `gone` for one that disappears between `ps` and
# `inspect`. `ps` lists the IDs whose project and service match its label
# filters. `update --help` lists --health-on-failure unless the file
# old-podman exists, and then the long help when long-help exists. `update`
# refuses an ID listed under refuse/. sleep is a stub too: it turns every
# container listed under heals/ healthy. Every call is logged.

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
__repo="${__scratch}/checkout"
# The Makefile and the rotation scripts pass these; a test sets its own.
unset RUNTIME VPN_PROVIDER COMPOSE_PROJECT_NAME ARM_HEALTH_TIMEOUT

mkdir -p "${__bin}" "${__bare}" "${__repo}/scripts"
ln -s "${__script}" "${__repo}/scripts/arm-health-restart.sh"
ln -s "$(dirname "${__script}")/lib" "${__repo}/scripts/lib"
for tool in awk basename cat dirname grep head sed tr; do
  ln -s "$(command -v "${tool}")" "${__bin}/${tool}"
done
ln -s "$(command -v grep)" "${__bare}/grep"
cat >"${__bin}/podman" <<STUB
#!${__bash}
state='${__state}'
echo "podman \$*" >>"\${state}/log"
field() { IFS='|' read -r -a f <"\${state}/c/\${1}"; echo "\${f[\${2}]}"; }
if [[ "\${1}" == ps ]]; then
  [[ ! -e "\${state}/ps-fails" ]] || { echo "Error: cannot connect to Podman" >&2; exit 125; }
  all=0 project= service=
  for arg in "\$@"; do
    case "\${arg}" in
    --all) all=1 ;;
    label=com.docker.compose.project=*) project="\${arg#label=com.docker.compose.project=}" ;;
    label=com.docker.compose.service=*) service="\${arg#label=com.docker.compose.service=}" ;;
    esac
  done
  for file in "\${state}"/c/*; do
    [[ -e "\${file}" ]] || continue
    id="\${file##*/}"
    [[ "\${all}" -eq 1 || ! -e "\${state}/stopped/\${id}" ]] || continue
    [[ "\$(field "\${id}" 0)" == "\${project}" && "\$(field "\${id}" 1)" == "\${service}" ]] && echo "\${id}"
  done
  exit 0
fi
case "\${1} \${2}" in
"update --help")
  [[ -e "\${state}/old-podman" ]] || echo "      --health-on-failure string   action to take once the container turns unhealthy"
  echo "      --memory string              Memory limit"
  # Far more than a pipe holds, after the flag, as a long help could be.
  [[ ! -e "\${state}/long-help" ]] || head -c 300000 /dev/zero | tr '\\0' x
  ;;
"container inspect")
  id="\${5}"
  action="\$(field "\${id}" 2)"
  [[ "\${action}" != gone ]] || { echo "Error: no such container \${id}" >&2; exit 125; }
  [[ -z "\${action}" ]] || echo "\${action}|\$(field "\${id}" 3)"
  ;;
update\ --health-on-failure=*)
  id="\${3}"
  if [[ -e "\${state}/refuse/\${id}" ]]; then
    echo "Error: cannot update \${id}" >&2
    exit 125
  fi
  IFS='|' read -r -a f <"\${state}/c/\${id}"
  f[2]="\${2#--health-on-failure=}"
  (IFS='|'; echo "\${f[*]}") >"\${state}/c/\${id}"
  ;;
*) exit 1 ;;
esac
STUB
cat >"${__bin}/sleep" <<STUB
#!${__bash}
state='${__state}'
echo "sleep \$*" >>"\${state}/log"
for marker in "\${state}"/heals/*; do
  [[ -e "\${marker}" ]] || continue
  id="\${marker##*/}"
  IFS='|' read -r -a f <"\${state}/c/\${id}"
  f[3]=healthy
  (IFS='|'; echo "\${f[*]}") >"\${state}/c/\${id}"
  rm "\${marker}"
done
STUB
chmod +x "${__bin}/podman" "${__bin}/sleep"

# Resets the stub's state, and the checkout's .env to name the project
# `stack`. Arguments are <service>=<action>[:<health>][@<project>], health
# `healthy` and project `stack` when left out; the container's ID is
# id-<service>-<project>.
fresh() {
  rm -rf "${__state}"
  mkdir -p "${__state}/c" "${__state}/refuse" "${__state}/heals" "${__state}/stopped"
  echo 'COMPOSE_PROJECT_NAME="stack"' >"${__repo}/.env"
  : >"${__state}/log"
  local spec service rest action health project
  for spec in "$@"; do
    service="${spec%%=*}"
    rest="${spec#*=}"
    project=stack
    if [[ "${rest}" == *@* ]]; then
      project="${rest#*@}"
      rest="${rest%@*}"
    fi
    health=healthy
    if [[ "${rest}" == *:* ]]; then
      health="${rest#*:}"
      rest="${rest%:*}"
    fi
    action="${rest}"
    printf '%s|%s|%s|%s\n' "${project}" "${service}" "${action}" "${health}" >"${__state}/c/id-${service}-${project}"
  done
}

run() {
  __status=0
  PATH="${__bin}" "${__bash}" "${__repo}/scripts/arm-health-restart.sh" "$@" \
    </dev/null >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
}

# Where check and refute look: out, err, log (the stubs' calls), or a
# container's file by its ID.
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
# and every text is in that file.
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
ARM_HEALTH_TIMEOUT=soon run qbittorrent
check "a timeout that is no number is refused" 2 err "ARM_HEALTH_TIMEOUT must be a whole number of seconds, got 'soon'"
refute "before any podman call" log "podman"

fresh qbittorrent=none
RUNTIME=docker run qbittorrent
check "docker has no such setting" 0 out "docker has none, so nothing restarts an unhealthy container"
refute "docker never calls podman" log "podman"

fresh qbittorrent=none
run qbittorrent
check "podman on PATH is the runtime when none is given" 0 id-qbittorrent-stack "|restart|"

fresh qbittorrent=none
__status=0
PATH="${__bare}" "${__bash}" "${__script}" qbittorrent \
  </dev/null >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
check "without podman the runtime is docker" 0 out "docker has none"

fresh qbittorrent=none
touch "${__state}/old-podman"
RUNTIME=podman run qbittorrent
check "a podman that cannot update it says so" 0 out "this podman cannot set it on a running container"
check "and leaves the container as it is" 0 id-qbittorrent-stack "|none|"
refute "and never tries" log "update --health-on-failure"

fresh qbittorrent=none
touch "${__state}/long-help"
RUNTIME=podman run qbittorrent
check "a help text longer than a pipe still finds the flag" 0 id-qbittorrent-stack "|restart|"

fresh qbittorrent=none calibre=none cron_log_rotator= homepage=restart gluetun=none
RUNTIME=podman run qbittorrent calibre cron_log_rotator homepage gluetun missing
check "a healthy container with a health check gets restart" 0 id-qbittorrent-stack "|restart|"
check "every one of them" 0 id-calibre-stack "|restart|"
check "named by service in one line" 0 out "Restart on health failure set on: qbittorrent calibre"
check "updated by ID, not by name" 0 log "podman update --health-on-failure=restart id-qbittorrent-stack"
refute "one with no health check is left alone" log "update --health-on-failure=restart id-cron_log_rotator-stack"
refute "one that already has it is left alone" log "update --health-on-failure=restart id-homepage-stack"
refute "gluetun is left alone" log "service=gluetun"
check "and keeps no action" 0 id-gluetun-stack "|none|"
refute "a service with no container is no error" err "missing"
refute "nothing was waited for" log "sleep"

fresh wireguard=none gluetun=none
VPN_PROVIDER=wireguard RUNTIME=podman run wireguard gluetun
refute "the VPN container is the one VPN_PROVIDER names" log "service=wireguard"
check "so gluetun under another provider is an ordinary service" 0 id-gluetun-stack "|restart|"

fresh homepage=restart
RUNTIME=podman run homepage
check "nothing to set is quiet" 0 out
refute "and prints no list" out "set on:"

fresh qbittorrent=gone calibre=none
RUNTIME=podman run qbittorrent calibre
check "a container podman cannot inspect is an error" 1 err \
  "WARNING: podman failed to change restart on health failure for: qbittorrent"
refute "without an update" log "update --health-on-failure=restart id-qbittorrent-stack"
check "after the others are set" 1 id-calibre-stack "|restart|"

fresh qbittorrent=none
touch "${__state}/ps-fails"
RUNTIME=podman run qbittorrent
check "a podman that cannot list the containers is an error" 1 err \
  "WARNING: podman failed to change restart on health failure for: qbittorrent"

fresh qbittorrent=none calibre=none
touch "${__state}/refuse/id-qbittorrent-stack"
RUNTIME=podman run qbittorrent calibre
check "a refusal is an error" 1 err "WARNING: podman failed to change restart on health failure for: qbittorrent"
check "after the others are set" 1 id-calibre-stack "|restart|"

fresh lidarr=none:starting qbittorrent=none
touch "${__state}/heals/id-lidarr-stack"
RUNTIME=podman run lidarr qbittorrent
check "one still starting is waited for" 0 out \
  "Waiting up to 300s for 1 container(s) to turn healthy before setting restart on health failure..."
check "and set once healthy" 0 id-lidarr-stack "|restart|"
check "the healthy one without waiting" 0 out "Restart on health failure set on: qbittorrent lidarr"
check "five seconds a poll" 0 log "sleep 5"

fresh lidarr=none:starting qbittorrent=none:unhealthy calibre=none
ARM_HEALTH_TIMEOUT=10 RUNTIME=podman run lidarr qbittorrent calibre
check "one still starting at the end is a warning" 1 err \
  "WARNING: still starting after 10s, so restart on health failure is not set on: lidarr"
check "and keeps no action" 1 id-lidarr-stack "|none|"
check "one still unhealthy at the end is set all the same" 1 id-qbittorrent-stack "|restart|"
check "the healthy one at once" 1 out "Restart on health failure set on: calibre qbittorrent"
if [[ "$(grep --count '^sleep 5$' "${__state}/log")" -ne 2 ]]; then
  fail "a timeout of 10s polls twice"
else
  echo "ok a timeout of 10s polls twice"
fi

fresh lidarr=none:starting qbittorrent=none:unhealthy
ARM_HEALTH_TIMEOUT=0 RUNTIME=podman run lidarr qbittorrent
check "a timeout of 0 looks once" 1 err "still starting after 0s"
check "setting an unhealthy one at once" 1 id-qbittorrent-stack "|restart|"
refute "and never waits" log "sleep"

fresh lidarr=none:unhealthy
ARM_HEALTH_TIMEOUT=08 RUNTIME=podman run lidarr
check "a timeout with a leading zero is decimal" 0 out "Waiting up to 8s"
if [[ "$(grep --count '^sleep 5$' "${__state}/log")" -ne 2 ]]; then
  fail "and 08 polls twice"
else
  echo "ok and 08 polls twice"
fi

fresh qbittorrent=restart:starting calibre=restart homepage=none cron_log_rotator= gluetun=restart
touch "${__state}/stopped/id-calibre-stack"
RUNTIME=podman run --off qbittorrent calibre homepage cron_log_rotator gluetun
check "--off takes it off a container still starting, without waiting" 0 id-qbittorrent-stack "|none|"
check "and off a stopped one" 0 id-calibre-stack "|none|"
check "listing every container, stopped too" 0 log "podman ps --all --filter"
check "and says which" 0 out "Restart on health failure taken off: qbittorrent calibre"
refute "one without it is left alone" log "update --health-on-failure=none id-homepage-stack"
refute "never waiting" log "sleep"
check "gluetun stays as it is" 0 id-gluetun-stack "|restart|"

fresh
RUNTIME=podman run --off
check "--off with no service is a usage error" 2 err "usage: arm-health-restart.sh [--off]"

fresh qbittorrent=none@other calibre=none
RUNTIME=podman run qbittorrent calibre
refute "a container of another compose project is left alone" log "update --health-on-failure=restart id-qbittorrent-other"
check "while this project's is set" 0 id-calibre-stack "|restart|"

fresh qbittorrent=none@exported
COMPOSE_PROJECT_NAME=exported RUNTIME=podman run qbittorrent
check "COMPOSE_PROJECT_NAME wins over .env" 0 id-qbittorrent-exported "|restart|"

fresh qbittorrent=none@stack calibre=none@old
printf '%s\n' 'COMPOSE_PROJECT_NAME=old' "COMPOSE_PROJECT_NAME='stack' # the current one" >"${__repo}/.env"
RUNTIME=podman run qbittorrent calibre
check ".env's last assignment names the project, as compose reads it" 0 id-qbittorrent-stack "|restart|"
refute "and the project of an earlier one is left alone" log "update --health-on-failure=restart id-calibre-old"

fresh qbittorrent=none@checkout
echo "COMPOSE_PROJECT_NAME=" >"${__repo}/.env"
RUNTIME=podman run qbittorrent
check "an empty project in .env falls back to the folder name" 0 id-qbittorrent-checkout "|restart|"

fresh qbittorrent=none@checkout
echo "CONTAINER_PREFIX=" >"${__repo}/.env"
RUNTIME=podman run qbittorrent
check "an .env without the project falls back to the folder name" 0 id-qbittorrent-checkout "|restart|"

fresh qbittorrent=none@checkout
rm "${__repo}/.env"
RUNTIME=podman run qbittorrent
check "and so does no .env" 0 id-qbittorrent-checkout "|restart|"

if [[ "${__failures}" -gt 0 ]]; then
  echo "${__failures} failed" >&2
  exit 1
fi
