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
# path and login body.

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
mkdir -p "${__bin}" "${__secrets}" "${__scratch}/tmp"

# STUB_WEBUI=down fails the WebUI page. STUB_LOGIN is the login's HTTP status
# (204, as qBittorrent 5.2.2 and later answer a good one, by default) and
# STUB_SID=no leaves out the session cookie. STUB_STATUS is the
# connection_status transfer/info reports (none: no such field).
cat >"${__bin}/curl" <<'STUB'
#!/usr/bin/env bash
url="" body="" jar="" code=""
for arg in "$@"; do
  case "${arg}" in
  https://*) url="${arg}" ;;
  --cookie-jar) jar=next ;;
  username@*) body="${body}username=$(cat "${arg#username@}")&" ;;
  password@*) body="${body}password=$(cat "${arg#password@}")" ;;
  --write-out) code=next ;;
  *) [[ "${jar}" == next ]] && jar="${arg}" ;;
  esac
done
path="${url#https://*:8443}"
echo "${path} ${body}" >>"${STUB_REQUESTS}"
case "${path}" in
/) [[ "${STUB_WEBUI:-up}" == up ]] || exit 22 ;;
/api/v2/auth/login)
  if [[ "${STUB_LOGIN:-204}" == 2* && "${STUB_SID:-yes}" == yes ]]; then
    printf 'qbt\tFALSE\t/\tTRUE\t0\tQBT_SID_8443\tabc\n' >"${jar}"
  fi
  printf '%s' "${STUB_LOGIN:-204}"
  exit "${STUB_LOGIN_EXIT:-0}"
  ;;
/api/v2/transfer/info)
  if [[ "${STUB_STATUS:-connected}" == none ]]; then
    printf '{"dht_nodes":0}'
  else
    printf '{"connection_status":"%s","dht_nodes":120}' "${STUB_STATUS:-connected}"
  fi
  ;;
esac
STUB
chmod +x "${__bin}/curl"

# Runs the check with the given extra environment; the state persists from
# one call to the next until fresh() clears it.
check() {
  : >"${__requests}"
  __status=0
  env PATH="${__bin}:${PATH}" STUB_REQUESTS="${__requests}" \
    QBITTORRENT_SECRETS_DIR="${__secrets}" QBITTORRENT_HEALTH_STATE="${__state}" TMPDIR="${__scratch}/tmp" \
    "$@" bash "${__script}" https://192.0.2.10:8443 >"${__scratch}/out" 2>&1 || __status=$?
}

fresh() {
  rm -rf "${__state}"
  rm -f "${__secrets}"/*
  printf 'admin\n' >"${__secrets}/qbittorrent_username"
  printf 'p&ss w+rd\n' >"${__secrets}/qbittorrent_password"
  chmod 600 "${__secrets}"/*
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

__all="/ /api/v2/auth/login /api/v2/transfer/info /api/v2/auth/logout"

fresh
check
[[ "${__status}" -eq 0 && "$(requests)" == "${__all}" ]] && ok=yes || ok=no
result "is healthy when connected, and logs out" "${ok}"
grep --quiet --fixed-strings "/api/v2/auth/login username=admin&password=p&ss w+rd" "${__requests}" && ok=yes || ok=no
result "logs in with the first line of each secret" "${ok}"
[[ -z "$(ls -A "${__scratch}/tmp")" ]] && ok=yes || ok=no
result "leaves no copy of the secrets or the session behind" "${ok}"

fresh
check STUB_LOGIN=200
[[ "${__status}" -eq 0 && "$(requests)" == "${__all}" ]] && ok=yes || ok=no
result "takes a qBittorrent before 5.2.2's 200 login" "${ok}"

fresh
check STUB_STATUS=firewalled
[[ "${__status}" -eq 0 ]] && ok=yes || ok=no
result "counts firewalled as connected" "${ok}"

fresh
check STUB_STATUS=disconnected
[[ "${__status}" -eq 1 ]] && ok="$(said "reports itself disconnected")" || ok=no
result "fails while qBittorrent reports itself disconnected" "${ok}"

fresh
check STUB_WEBUI=down
[[ "${__status}" -eq 1 && "$(requests)" == "/" ]] && ok="$(said "WebUI not answering at https://192.0.2.10:8443")" || ok=no
result "fails when the WebUI does not answer" "${ok}"

fresh
check STUB_LOGIN=200 STUB_SID=no
[[ "${__status}" -eq 0 ]] && ok="$(said "refused the health check's login")" || ok=no
result "takes a 200 with no session as a refusal" "${ok}"
check STUB_STATUS=disconnected
[[ "${__status}" -eq 0 && "$(requests)" == "/" ]] && ok=yes || ok=no
result "tries no other login with the same secrets" "${ok}"
printf 'n3w\n' >"${__secrets}/qbittorrent_password"
check
[[ "${__status}" -eq 0 && "$(requests)" == "${__all}" && ! -e "${__state}/login-refused" ]] && ok=yes || ok=no
result "logs in again once the secrets change, and forgets the refusal" "${ok}"

fresh
check STUB_LOGIN=401
[[ "${__status}" -eq 0 && -e "${__state}/login-refused" ]] && ok=yes || ok=no
result "takes a 401 as a refusal" "${ok}"

fresh
check STUB_LOGIN=000
[[ "${__status}" -eq 0 && ! -e "${__state}/login-refused" ]] && ok="$(said "login gave no session (HTTP 000, curl exit 0)")" || ok=no
result "takes a login that did not answer as no refusal" "${ok}"

fresh
check STUB_LOGIN=204 STUB_SID=no
[[ "${__status}" -eq 0 && ! -e "${__state}/login-refused" ]] && ok=yes || ok=no
result "keeps no refusal for a 204 whose session cookie it could not keep" "${ok}"

# The fingerprint keeps the two secrets apart: abc + def is not
# abcd + ef.
fresh
printf 'abc' >"${__secrets}/qbittorrent_username"
printf 'def' >"${__secrets}/qbittorrent_password"
check STUB_LOGIN=401
printf 'abcd' >"${__secrets}/qbittorrent_username"
printf 'ef' >"${__secrets}/qbittorrent_password"
check
[[ "${__status}" -eq 0 && "$(requests)" == "${__all}" ]] && ok=yes || ok=no
result "tells moved characters between the secrets apart" "${ok}"

fresh
check STUB_LOGIN=403
[[ "${__status}" -eq 0 && ! -e "${__state}/login-refused" ]] && ok="$(said "gave no session (HTTP 403")" || ok=no
result "keeps no refusal for a banned address, which expires" "${ok}"

fresh
check STUB_LOGIN=200 STUB_SID=no STUB_LOGIN_EXIT=28
[[ "${__status}" -eq 0 && ! -e "${__state}/login-refused" ]] && ok="$(said "curl exit 28")" || ok=no
result "keeps no refusal for a login that timed out after its status line" "${ok}"

fresh
chmod 000 "${__secrets}/qbittorrent_password"
check
[[ "${__status}" -eq 0 && "$(requests)" == "/" ]] && ok="$(said "qbittorrent_password not readable")" || ok=no
result "sends no login when a secret cannot be read" "${ok}"

fresh
mkdir -p "${__scratch}/elsewhere"
ln -s "${__scratch}/elsewhere" "${__state}"
check
[[ "${__status}" -eq 0 && "$(requests)" == "/" ]] && ok="$(said "is not a directory this check owns")" || ok=no
result "uses no state directory it does not own" "${ok}"
rm -f "${__state}"

fresh
printf 'x\n' >"${__state}"
check
[[ "${__status}" -eq 0 && "$(requests)" == "/" ]] && ok="$(said "is not a directory this check owns")" || ok=no
result "uses no state path that is not a directory" "${ok}"
rm -f "${__state}"

# A directory another user owns: stat answers for that user.
fresh
printf '#!/usr/bin/env bash\necho %s\n' "$(($(id -u) + 1))" >"${__bin}/stat"
chmod +x "${__bin}/stat"
check
rm -f "${__bin}/stat"
[[ "${__status}" -eq 0 && "$(requests)" == "/" ]] && ok="$(said "is not a directory this check owns")" || ok=no
result "uses no state directory another user owns" "${ok}"

# A refusal note planted as a link, naming the current secrets, is ignored.
fresh
check STUB_LOGIN=401
mv "${__state}/login-refused" "${__scratch}/planted"
ln -s "${__scratch}/planted" "${__state}/login-refused"
check
[[ "${__status}" -eq 0 && "$(requests)" == "${__all}" ]] && ok=yes || ok=no
result "ignores a refusal note that is a link, and logs in" "${ok}"

fresh
check STUB_STATUS=none
[[ "${__status}" -eq 0 ]] && ok="$(said "connection state could not be read (got '')")" || ok=no
result "stays healthy when the state cannot be read" "${ok}"

if [[ "${__failures}" -gt 0 ]]; then
  echo "${__failures} failure(s)" >&2
  exit 1
fi
