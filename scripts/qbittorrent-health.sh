#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# qBittorrent's healthcheck (docker-compose-torrent.yml), run in its own
# container. It fails when the WebUI does not answer, as before, and also
# while qBittorrent reports itself disconnected from the BitTorrent network:
# behind a VPN that works, a qBittorrent left disconnected after gluetun
# restarted the VPN otherwise looks healthy for days (#608). The healthcheck's
# retries (5, a minute apart) turn that into unhealthy after about five
# minutes, and a reconnect in between starts them over. Connected and
# firewalled both count as connected, as the qBittorrent Disconnected alert
# counts them.
#
# The connection state needs a login, with the qBittorrent secrets compose
# mounts at /run/secrets, passed to curl through pipes, never written to
# disk. qBittorrent bans an address after a few failed logins, and the port
# forward script logs in from the same one, so once a login is refused no
# other is tried until the secrets change; the check then rests on the WebUI
# alone. That note is kept in a directory only root can write, since the
# probe runs as root and qBittorrent's own process could otherwise plant one.
#
# Each request gets a short budget, so the four fit the healthcheck timeout.
#
# Usage: qbittorrent-health.sh <WebUI base URL, https://host:port>
set -o nounset
set -o pipefail

base="${1:?usage: qbittorrent-health.sh <WebUI base URL>}"
secrets="${QBITTORRENT_SECRETS_DIR:-/run/secrets}"
state="${QBITTORRENT_HEALTH_STATE:-/run/qbittorrent-health}"
budget="${QBITTORRENT_HEALTH_REQUEST_SECONDS:-6}"
refused="${state}/login-refused"

request() {
  curl --silent --insecure --max-time "${budget}" "$@"
}

if ! request --fail --output /dev/null "${base}/"; then
  echo "WebUI not answering at ${base}"
  exit 1
fi

for secret in qbittorrent_username qbittorrent_password; do
  if [[ ! -r "${secrets}/${secret}" ]]; then
    echo "${secrets}/${secret} not readable; checking only the WebUI"
    exit 0
  fi
done

# A directory a non root process can have made or replaced is not used.
mkdir -p -m 700 "${state}" 2>/dev/null
if [[ -L "${state}" || ! -d "${state}" || "$(stat -c %u "${state}")" != "$(id -u)" ]]; then
  echo "${state} is not a directory this check owns; checking only the WebUI"
  exit 0
fi

# Which secrets the last refused login used: none is tried again until they change.
fingerprint="$({
  cat "${secrets}/qbittorrent_username"
  printf '\0'
  cat "${secrets}/qbittorrent_password"
} | sha256sum | cut -d ' ' -f 1)"
if [[ -f "${refused}" && ! -L "${refused}" && "$(head -n 1 "${refused}")" == "${fingerprint}" ]]; then
  exit 0
fi

jar="$(mktemp)"
trap 'rm -f "${jar}"' EXIT
# The first line of each secret, without its newline, so a hand edited file
# with a trailing newline logs in as well.
finished=0
code="$(request --cookie-jar "${jar}" --output /dev/null --write-out '%{http_code}' --data-urlencode "username@"<(head -n 1 "${secrets}/qbittorrent_username" | tr -d '\n') --data-urlencode "password@"<(head -n 1 "${secrets}/qbittorrent_password" | tr -d '\n') "${base}/api/v2/auth/login")" || finished=$?
# qBittorrent 5.2.2 and later answer a good login with 204 and no body; every
# version sets the session cookie (SID, or QBT_SID_<port> from 5.2.2). Only an
# answer curl received whole counts: a status line followed by a timeout is
# no refusal. 403 is a banned address, which expires, so it is not kept.
if [[ "${finished}" -eq 0 && "${code}" == 2* ]] && grep -q 'SID' "${jar}"; then
  rm -f "${refused}"
elif [[ "${finished}" -eq 0 && ("${code}" == 200 || "${code}" == 401) ]]; then
  # 200 with no session is a wrong password before 5.2.2, 401 one after; a
  # 204 with no session (a cookie jar that could not be written) is neither.
  echo "${fingerprint}" >"${refused}"
  echo "qBittorrent refused the health check's login; checking only the WebUI until the secrets change"
  exit 0
else
  echo "qBittorrent's login gave no session (HTTP ${code}, curl exit ${finished}); checking only the WebUI this time"
  exit 0
fi

status="$(request --cookie "${jar}" "${base}/api/v2/transfer/info" | sed -n 's/.*"connection_status":"\([^"]*\)".*/\1/p')"
request --cookie "${jar}" --data '' --output /dev/null "${base}/api/v2/auth/logout"

case "${status}" in
connected | firewalled) exit 0 ;;
disconnected)
  echo "qBittorrent reports itself disconnected from the BitTorrent network"
  exit 1
  ;;
*)
  # The WebUI answered, so this is not an outage.
  echo "qBittorrent's connection state could not be read (got '${status}')"
  exit 0
  ;;
esac
