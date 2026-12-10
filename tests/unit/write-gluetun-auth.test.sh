#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Tests for scripts/write-gluetun-auth.sh. Every line of the script has to run
# in one of them: `make coverage` runs this file under kcov and fails below
# 100%. Each case writes into a scratch config folder of its own.

set -o errexit
set -o pipefail
set -o nounset

__script="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/write-gluetun-auth.sh"
__scratch="$(mktemp -d)"
trap 'rm -rf "${__scratch}"' EXIT
__failures=0
__configs="${__scratch}/configs"
__auth="${__configs}/gluetun/auth"

run() {
  __status=0
  bash "${__script}" "$@" >"${__scratch}/out" 2>"${__scratch}/err" || __status=$?
}

fail() {
  echo "FAIL ${1}" >&2
  echo "--- out" >&2
  cat "${__scratch}/out" >&2
  echo "--- err" >&2
  cat "${__scratch}/err" >&2
  __failures=$((__failures + 1))
}

# check <name> <expected exit> <file> <text>...: the run exited as expected
# and every text is in the file (out, err, or a path under the auth folder).
check() {
  local name="${1}" want="${2}" path text
  case "${3}" in
  out | err) path="${__scratch}/${3}" ;;
  *) path="${__auth}/${3}" ;;
  esac
  shift 3
  if [[ "${__status}" -ne "${want}" ]]; then
    fail "${name}: exit ${__status}, wanted ${want}"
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

refute() {
  if grep --quiet --fixed-strings -- "${3}" "${__scratch}/${2}"; then
    fail "${1}: '${3}' found in ${2}"
  else
    echo "ok ${1}"
  fi
}

key_of() { cat "${__auth}/${1}/api_key"; }

run
check "refuses to run without a config folder" 1 err "Usage: "

run --rotate
check "refuses --rotate alone" 1 err "Usage: "

# A first start: both keys written, and everything built from them.
run "${__configs}"
exporter="$(key_of qbittorrent_exporter)"
nginx="$(key_of nginx)"
check "writes both keys" 0 out \
  "Wrote a new key for qbittorrent_exporter" "Wrote a new key for nginx" \
  "Wrote gluetun's control server roles" "Wrote nginx's control server header"
if [[ ! "${exporter}" =~ ^[A-Za-z0-9]{48}$ || ! "${nginx}" =~ ^[A-Za-z0-9]{48}$ ]]; then
  fail "the keys are 48 letters and digits: '${exporter}' '${nginx}'"
fi
if [[ "${exporter}" == "${nginx}" ]]; then
  fail "each client has a key of its own"
fi
check "gives the exporter the forwarded port only" 0 config.toml \
  'name = "qbittorrent_exporter"' 'routes = ["GET /v1/portforward"]' "apikey = \"${exporter}\""
check "gives nginx the three read routes" 0 config.toml \
  'name = "nginx"' 'routes = ["GET /v1/vpn/status", "GET /v1/portforward", "GET /v1/publicip/ip"]' \
  "apikey = \"${nginx}\""
check "nginx sends its own key" 0 nginx/gluetun.conf "proxy_set_header X-API-Key \"${nginx}\";"
check "says what an older install has to recreate" 0 out "nginx and qbittorrent_exporter recreated once"
for file in qbittorrent_exporter/api_key nginx/api_key config.toml nginx/gluetun.conf; do
  if [[ "$(stat -c %a "${__auth}/${file}")" != 644 ]]; then
    fail "${file} is mode 644, which the containers' own users can read"
  fi
done

# Every later start: nothing changes, nothing is said.
run "${__configs}"
check "a later start keeps both keys" 0 qbittorrent_exporter/api_key "${exporter}"
check "and nginx's" 0 nginx/api_key "${nginx}"
refute "writes nothing when nothing changed" out "Wrote"
refute "and leaves out the notice" out "recreated once"

# A key emptied by hand is written again, and only that one.
: >"${__auth}/nginx/api_key"
run "${__configs}"
check "rewrites an empty key" 0 out "Wrote a new key for nginx" "Wrote nginx's control server header"
refute "keeps the other one" out "Wrote a new key for qbittorrent_exporter"
check "the exporter's key is kept" 0 config.toml "apikey = \"${exporter}\""

# --rotate: both new, and the files built from them follow.
nginx="$(key_of nginx)"
run --rotate "${__configs}"
check "rotates both keys" 0 out "Wrote a new key for qbittorrent_exporter" "Wrote a new key for nginx"
if [[ "$(key_of qbittorrent_exporter)" == "${exporter}" || "$(key_of nginx)" == "${nginx}" ]]; then
  fail "--rotate changes both keys"
fi
check "the roles take the new keys" 0 config.toml \
  "apikey = \"$(key_of qbittorrent_exporter)\"" "apikey = \"$(key_of nginx)\""
check "and so does nginx's header" 0 nginx/gluetun.conf "\"$(key_of nginx)\""
if grep --quiet --fixed-strings "${exporter}" "${__auth}/config.toml"; then
  fail "the old exporter key is gone from the roles"
fi

if [[ "${__failures}" -gt 0 ]]; then
  echo "${__failures} failed" >&2
  exit 1
fi
