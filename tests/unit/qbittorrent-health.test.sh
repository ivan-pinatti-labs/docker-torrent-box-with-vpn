#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Tests for scripts/qbittorrent-health.sh. Every line of the script has to
# run in one of them: `make coverage` runs this file under kcov and fails
# below 100%.
#
# The script talks to qBittorrent only through curl, so curl is a stub first
# on PATH that plays the WebUI from STUB_* variables and logs each request's
# path. date is a stub too, so the grace period runs on a clock the cases set.

set -o errexit
set -o pipefail
set -o nounset

__script="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/qbittorrent-health.sh"
__scratch="$(mktemp -d)"
trap 'rm -rf "${__scratch}"' EXIT
__failures=0
__bin="${__scratch}/bin"
__secrets="${__scratch}/secrets"
__state="${__scratch}/state"
__requests="${__scratch}/requests"
mkdir -p "${__bin}" "${__secrets}"

# STUB_WEBUI=down fails the WebUI page, STUB_LOGIN is the login's answer
# (Ok. by default), STUB_STATUS the connection_status transfer/info reports
# (STUB_STATUS=none answers with no such field).
cat >"${__bin}/curl" <<'STUB'
#!/usr/bin/env bash
url="" body=""
for arg in "$@"; do
  case "${arg}" in
  https://*) url="${arg}" ;;
  username@*) body="${body}username=$(cat "${arg#username@}")&" ;;
  password@*) body="${body}password=$(cat "${arg#password@}")" ;;
  esac
done
path="${url#https://*:8443}"
echo "${path} ${body}" >>"${STUB_REQUESTS}"
case "${path}" in
/) [[ "${STUB_WEBUI:-up}" == up ]] || exit 22 ;;
/api/v2/auth/login) printf '%s' "${STUB_LOGIN:-Ok.}" ;;
/api/v2/transfer/info)
  if [[ "${STUB_STATUS:-connected}" == none ]]; then
    printf '{"dht_nodes":0}'
  else
    printf '{"connection_status":"%s","dht_nodes":120}' "${STUB_STATUS:-connected}"
  fi
  ;;
esac
STUB
cat >"${__bin}/date" <<'STUB'
#!/usr/bin/env bash
echo "${STUB_NOW:-100000}"
STUB
chmod +x "${__bin}/curl" "${__bin}/date"

# Runs the check with the given extra environment; the state persists from
# one call to the next until fresh() clears it.
check() {
  : >"${__requests}"
  __status=0
  env PATH="${__bin}:${PATH}" STUB_REQUESTS="${__requests}" \
    QBITTORRENT_SECRETS_DIR="${__secrets}" QBITTORRENT_HEALTH_STATE="${__state}" \
    QBITTORRENT_DISCONNECTED_GRACE=300 \
    "$@" bash "${__script}" https://192.0.2.10:8443 >"${__scratch}/out" 2>&1 || __status=$?
}

fresh() {
  rm -rf "${__state}"
  printf 'admin\n' >"${__secrets}/qbittorrent_username"
  printf 'p&ss w+rd\n' >"${__secrets}/qbittorrent_password"
}

result() {
  if [[ "${2}" == yes ]]; then
    echo "ok ${1}"
  else
    echo "FAIL ${1}" >&2
    cat "${__scratch}/out" >&2
    __failures=$((__failures + 1))
  fi
}

said() {
  grep --quiet --fixed-strings -- "${1}" "${__scratch}/out" && echo yes || echo no
}

requests() {
  cut --delimiter=' ' --fields=1 "${__requests}" | paste --serial --delimiters=' '
}

fresh
check
[[ "${__status}" -eq 0 && "$(requests)" == "/ /api/v2/auth/login /api/v2/transfer/info /api/v2/auth/logout" ]] && ok=yes || ok=no
result "is healthy when connected, and logs out" "${ok}"
grep --quiet --fixed-strings "/api/v2/auth/login username=admin&password=p&ss w+rd" "${__requests}" && ok=yes || ok=no
result "logs in with the first line of each secret" "${ok}"

fresh
check STUB_STATUS=firewalled
[[ "${__status}" -eq 0 ]] && ok=yes || ok=no
result "counts firewalled as connected" "${ok}"

fresh
check STUB_WEBUI=down
[[ "${__status}" -eq 1 && "$(requests)" == "/" ]] && ok="$(said "WebUI not answering at https://192.0.2.10:8443")" || ok=no
result "is unhealthy when the WebUI does not answer" "${ok}"

fresh
check STUB_STATUS=disconnected STUB_NOW=100000
first=$__status
check STUB_STATUS=disconnected STUB_NOW=100299
within=$__status
check STUB_STATUS=disconnected STUB_NOW=100300
[[ "${first}" -eq 0 && "${within}" -eq 0 && "${__status}" -eq 1 ]] &&
  ok="$(said "disconnected from the BitTorrent network for 300s")" || ok=no
result "turns unhealthy once disconnected for the whole grace period" "${ok}"

check STUB_STATUS=connected STUB_NOW=100400
check STUB_STATUS=disconnected STUB_NOW=100500
[[ "${__status}" -eq 0 ]] && ok=yes || ok=no
result "starts the grace period over after a connection" "${ok}"

fresh
check STUB_LOGIN=Fails. STUB_NOW=100000
refused=$__status
[[ "${refused}" -eq 0 ]] && ok="$(said "refused the health check's login")" || ok=no
result "falls back to the WebUI when the login is refused" "${ok}"
check STUB_NOW=101799
[[ "${__status}" -eq 0 && "$(requests)" == "/" ]] && ok=yes || ok=no
result "does not log in again for half an hour" "${ok}"
check STUB_NOW=101800
[[ "${__status}" -eq 0 && "$(requests)" == "/ /api/v2/auth/login /api/v2/transfer/info /api/v2/auth/logout" && ! -e "${__state}/login-refused-at" ]] &&
  ok=yes || ok=no
result "logs in again after half an hour, and forgets the refusal" "${ok}"

fresh
check STUB_STATUS=none
[[ "${__status}" -eq 0 ]] && ok="$(said "connection state could not be read (got '')")" || ok=no
result "stays healthy when the state cannot be read" "${ok}"

if [[ "${__failures}" -gt 0 ]]; then
  echo "${__failures} failure(s)" >&2
  exit 1
fi
