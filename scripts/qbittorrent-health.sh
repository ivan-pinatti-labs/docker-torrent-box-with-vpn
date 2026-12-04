#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# qBittorrent's healthcheck (docker-compose-torrent.yml), run in its own
# container. Unhealthy when the WebUI does not answer, as before, and also
# when qBittorrent has reported itself disconnected from the BitTorrent
# network for longer than the grace period: behind a VPN that works, a
# qBittorrent left disconnected after gluetun restarted the VPN otherwise
# looks healthy for days (#608). Connected and firewalled both count as
# connected, as the qBittorrent Disconnected alert counts them.
#
# The connection state needs a login, with the qBittorrent secrets compose
# mounts at /run/secrets. A refused login is not retried for half an hour:
# qBittorrent bans an address after a few failed logins, and the port forward
# script logs in from the same one. The check then rests on the WebUI alone.
#
# Usage: qbittorrent-health.sh <WebUI base URL, https://host:port>
set -o nounset
set -o pipefail

base="${1:?usage: qbittorrent-health.sh <WebUI base URL>}"
secrets="${QBITTORRENT_SECRETS_DIR:-/run/secrets}"
state="${QBITTORRENT_HEALTH_STATE:-/tmp/qbittorrent-health}"
grace="${QBITTORRENT_DISCONNECTED_GRACE:-300}"
pause=1800
mkdir -p "${state}"
since="${state}/disconnected-since"
refused="${state}/login-refused-at"
now="$(date +%s)"

if ! curl --silent --fail --insecure --max-time 8 --output /dev/null "${base}/"; then
  echo "WebUI not answering at ${base}"
  exit 1
fi

# The time the file holds, or none.
recorded() {
  [[ -f "$1" ]] && head -n 1 "$1"
}

if [[ -n "$(recorded "${refused}")" ]] && ((now - $(recorded "${refused}") < pause)); then
  exit 0
fi

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
# The first line of each secret, without its newline, so a hand edited file
# with a trailing newline logs in as well.
head -n 1 "${secrets}/qbittorrent_username" | tr -d '\n' >"${work}/username"
head -n 1 "${secrets}/qbittorrent_password" | tr -d '\n' >"${work}/password"
answer="$(curl --silent --insecure --max-time 8 --cookie-jar "${work}/jar" \
  --data-urlencode "username@${work}/username" --data-urlencode "password@${work}/password" \
  "${base}/api/v2/auth/login")"
if [[ "${answer}" != "Ok." ]]; then
  echo "${now}" >"${refused}"
  echo "qBittorrent refused the health check's login; checking only the WebUI for ${pause}s"
  exit 0
fi
rm -f "${refused}"
status="$(curl --silent --insecure --max-time 8 --cookie "${work}/jar" "${base}/api/v2/transfer/info" |
  jq --raw-output '.connection_status // empty' 2>/dev/null)"
curl --silent --insecure --max-time 8 --cookie "${work}/jar" --data '' "${base}/api/v2/auth/logout" >/dev/null

case "${status}" in
connected | firewalled)
  rm -f "${since}"
  exit 0
  ;;
disconnected)
  [[ -n "$(recorded "${since}")" ]] || echo "${now}" >"${since}"
  age=$((now - $(recorded "${since}")))
  if ((age >= grace)); then
    echo "qBittorrent has been disconnected from the BitTorrent network for ${age}s"
    exit 1
  fi
  exit 0
  ;;
*)
  # No answer to read: the WebUI answered, so this is not an outage.
  echo "qBittorrent's connection state could not be read (got '${status}')"
  exit 0
  ;;
esac
