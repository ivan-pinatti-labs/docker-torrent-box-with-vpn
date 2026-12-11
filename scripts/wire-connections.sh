#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
set -euo pipefail

# Usage: ./scripts/wire-connections.sh
#
# Wires the app-to-app connections that can only exist through each app's own
# live API: qBittorrent and SABnzbd as download clients inside Sonarr, Radarr,
# Lidarr, and Whisparr, and those apps (plus LazyLibrarian and Mylar)
# registered as Applications in Prowlarr, if it's enabled. Prowlarr also gets
# Internet Archive added as its one default indexer, a legal public source
# (a nonprofit digital library) whose categories actually cover what the arr
# apps search for (Movies/TV/Audio/Books/PC), so the Applications above have
# something real to sync to and Prowlarr's search actually returns results
# out of the box. Along the way it
# also creates each arr app's initial WebUI login (the placeholder
# username/password the README's login table documents) and relaxes
# CertificateValidation for internal addresses, since download client
# creation needs both and nothing else in this stack sets them up.
#
# qBittorrent is also told to trust nginx's services address, and nothing
# else, as its reverse proxy (see ensure_qbittorrent_reverse_proxy), and to
# keep its month of file log in 1 MB files, not 65 KB ones, while it still
# has the default (see ensure_qbittorrent_log_retention).
#
# Cleanuparr gets its login and API key, qBittorrent and every enabled arr
# app as connections, and its queue cleaner set to clear the downloads
# qBittorrent's excluded file names leave stuck in the arr queues (see
# wire_cleanuparr).
#
# It also attempts the first-run setup that Jellyfin, Audiobookshelf,
# Calibre's content server, and Calibre-Web each need before they have any
# usable account at all (see the "First-run setup" section below), since
# scripts/rotate-*.sh can't rotate a credential that doesn't exist yet. This
# reliably succeeds for three of the four; Jellyfin's is unreliable for
# reasons not fully understood (see that function's own comment) and often
# needs a one-time manual visit to its web UI instead.
#
# These specifically cannot be seeded from a template the way most of this
# stack's config is: they live in each arr app's SQLite database
# (DownloadClients / Applications tables), which is deliberately never
# tracked or pre-populated (see docs/HARDENING.md). Two related connections
# are NOT handled here because they already work out of the box:
#   - Bazarr's Sonarr/Radarr connections: configs/bazarr/config/config/
#     config.yaml.example already ships ip/port/base_url/ssl plus the same
#     placeholder API key sonarr/radarr's own config.xml.example uses, so
#     they match by construction.
#   - Mylar/LazyLibrarian's qBittorrent/SABnzbd connections, and Mylar's
#     jDownloader2 one: their config.ini.example files are pre-filled the
#     same way, since both apps are configured from a flat file rather than
#     a database. The one thing done for them here is moving those addresses
#     when GLUETUN_SERVICES_IP is not .env.example's
#     (ensure_ini_client_addresses).
# See docs/CONNECTIONS.md for the full picture.
#
# Idempotent: every creation is preceded by a check for an existing entry, so
# re-running this after `make start` again, or after rotating credentials, is
# always safe and just confirms everything is still wired.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
readonly REPO_ROOT
cd "$REPO_ROOT"

# Read a variable from .env, else the environment, else .env.example (see
# dotenv_lookup).
# shellcheck source=scripts/lib/dotenv.sh
. scripts/lib/dotenv.sh
env_value() { dotenv_lookup "$1" .env; }

# An image pin: the one .env holds back on purpose if there is one, else the
# committed one in versions.env (see its header).
pin_value() { dotenv_get "$1" .env versions.env || true; }

# Container names carry CONTAINER_PREFIX, which is empty for a deployment and
# set in a second checkout's .env so its containers do not collide with the
# deployment's on podman's global container namespace. Service names stay
# unprefixed everywhere else in this script, and this is resolved at the point
# podman is invoked and nowhere else, so no caller can prefix something twice.
CONTAINER_PREFIX="$(env_value CONTAINER_PREFIX)"
cname() { printf '%s%s' "$CONTAINER_PREFIX" "$1"; }

LAN_IP="$(env_value LAN_IP)"
GLUETUN_SERVICES_IP="$(env_value GLUETUN_SERVICES_IP)"
QBITTORRENT_HTTPS_PORT="$(env_value QBITTORRENT_HTTPS_PORT)"
SABNZBD_HTTP_PORT="$(env_value SABNZBD_HTTP_PORT)"
SABNZBD_HTTPS_PORT="$(env_value SABNZBD_HTTPS_PORT)"
SONARR_HTTP_PORT="$(env_value SONARR_HTTP_PORT)"
SONARR_HTTPS_PORT="$(env_value SONARR_HTTPS_PORT)"
RADARR_HTTPS_PORT="$(env_value RADARR_HTTPS_PORT)"
LIDARR_HTTPS_PORT="$(env_value LIDARR_HTTPS_PORT)"
WHISPARR_HTTPS_PORT="$(env_value WHISPARR_HTTPS_PORT)"
PROWLARR_HTTPS_PORT="$(env_value PROWLARR_HTTPS_PORT)"
LAZYLIBRARIAN_HTTP_PORT="$(env_value LAZYLIBRARIAN_HTTP_PORT)"
MYLAR_HTTPS_PORT="$(env_value MYLAR_HTTPS_PORT)"
JELLYFIN_HTTP_PORT="$(env_value JELLYFIN_HTTP_PORT)"
JELLYFIN_BASE_URL="$(env_value JELLYFIN_BASE_URL)"
AUDIOBOOKSHELF_HTTP_PORT="$(env_value AUDIOBOOKSHELF_HTTP_PORT)"
CALIBREWEB_VERSION="$(pin_value CALIBREWEB_VERSION)"
FLARESOLVERR_HTTP_PORT="$(env_value FLARESOLVERR_HTTP_PORT)"
# nginx's address on services, the only reverse proxy qBittorrent trusts.
# wire_qbittorrent skips when it is set but empty.
NGINX_SERVICES_IP="$(env_value NGINX_SERVICES_IP)"
readonly NGINX_SERVICES_IP
CLEANUPARR_HTTP_PORT="$(env_value CLEANUPARR_HTTP_PORT)"
readonly LAN_IP GLUETUN_SERVICES_IP QBITTORRENT_HTTPS_PORT SABNZBD_HTTP_PORT \
  SABNZBD_HTTPS_PORT SONARR_HTTP_PORT SONARR_HTTPS_PORT RADARR_HTTPS_PORT LIDARR_HTTPS_PORT \
  WHISPARR_HTTPS_PORT PROWLARR_HTTPS_PORT LAZYLIBRARIAN_HTTP_PORT MYLAR_HTTPS_PORT \
  JELLYFIN_BASE_URL CALIBREWEB_VERSION \
  JELLYFIN_HTTP_PORT AUDIOBOOKSHELF_HTTP_PORT FLARESOLVERR_HTTP_PORT CLEANUPARR_HTTP_PORT

readonly SONARR_XML="configs/sonarr/config/config.xml"
readonly RADARR_XML="configs/radarr/config/config.xml"
readonly LIDARR_XML="configs/lidarr/config/config.xml"
readonly WHISPARR_XML="configs/whisparr/config/config.xml"
readonly PROWLARR_XML="configs/prowlarr/config/config.xml"
readonly LAZYLIBRARIAN_INI="configs/lazylibrarian/config/config.ini"
readonly MYLAR_INI="configs/mylar/config/mylar/config.ini"
readonly MYLAR_DB="configs/mylar/config/mylar/mylar.db"

readonly QBITTORRENT_USERNAME_FILE="configs/qbittorrent/secrets/username.txt"
readonly QBITTORRENT_PASSWORD_FILE="configs/qbittorrent/secrets/password.txt" # pragma: allowlist secret
readonly SABNZBD_API_KEY_FILE="configs/sabnzbd/secrets/api_key.txt"           # pragma: allowlist secret

readonly JELLYFIN_API_KEY_FILE="configs/jellyfin/secrets/api_key.txt" # pragma: allowlist secret
# What bootstrap seeds the file above from, a key Jellyfin never issued.
readonly JELLYFIN_API_KEY_PLACEHOLDER_FILE="configs/jellyfin/secrets/api_key.txt.example" # pragma: allowlist secret
readonly AUDIOBOOKSHELF_API_KEY_FILE="configs/audiobookshelf/secrets/api_key.txt"         # pragma: allowlist secret
# The optional defaults this script has set up, one key a line (#611).
# Wiring the stack needs (download clients, Prowlarr applications, keys) is
# repaired on every run; a default seeded for convenience is created once,
# recorded here, and never again, so one a user removed stays removed.
# Removing its line seeds it again on the next run. make bootstrap starts the
# file empty.
readonly SEEDED_DEFAULTS_FILE="configs/.seeded-defaults"
# Every optional default, by the key it is recorded under.
readonly OPTIONAL_DEFAULTS=(prowlarr.indexer.internetarchive)
# Set when that ledger could not be made (see adopt_seeded_defaults).
SEEDED_DEFAULTS_UNKNOWN=0
readonly CLEANUPARR_API="http://127.0.0.1:${CLEANUPARR_HTTP_PORT}/cleanuparr/api"
readonly CLEANUPARR_USERNAME="cleanuparr"
readonly CLEANUPARR_PASSWORD_FILE="configs/cleanuparr/secrets/password.txt" # pragma: allowlist secret
readonly CLEANUPARR_API_KEY_FILE="configs/cleanuparr/secrets/api_key.txt"   # pragma: allowlist secret
# What Cleanuparr's API answers in place of a stored password or key. Sent
# back in a connection test, it tests the stored one.
readonly CLEANUPARR_PLACEHOLDER="••••••••"
# The status message substrings the queue cleaner strikes a failed import on:
# the extensions qBittorrent's excluded file names hold
# (qBittorrent.conf.example, #125), less .com and .js, which also turn up in
# legitimate messages (release titles and URLs, .json). See
# docs/CONNECTIONS.md, "Cleanuparr".
readonly CLEANUPARR_FAILED_IMPORT_PATTERNS='[".exe", ".scr", ".bat", ".cmd", ".pif", ".msi", ".lnk", ".vbs", ".ps1"]'
readonly CALIBRE_USERS_DB_CONTAINER_PATH="/config/.config/calibre/server-users.sqlite"
readonly CALIBRE_PASSWORD_FILE="configs/calibre/secrets/password.txt" # pragma: allowlist secret
readonly CALIBREWEB_DB="configs/calibre-web/config/app.db"
readonly CALIBRE_CONTENT_SERVER_USER="calibre"
# cron_calibre_checker's read-only account, and its password (#578).
readonly CALIBRE_CHECKER_USER="calibre_checker"
readonly CALIBRE_CHECKER_PASSWORD_FILE="configs/calibre/secrets/checker_password.txt" # pragma: allowlist secret
readonly CALIBRE_LIBRARY_DIR="/data/media/calibre-library"
# Where metadata.db lives in both calibre containers (#402).
readonly CALIBRE_DB_DIR="/calibre-db"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

get_xml_apikey() {
  grep -oPm1 '(?<=<ApiKey>)[^<]+' "$1"
}

get_ini_apikey() {
  grep -oPm1 '(?<=^api_key = ).*' "$1"
}

# Run curl inside the target app's own container, hitting its own loopback
# address directly. Apps aren't published to the host on the current bridge
# network. Mirrors scripts/rotate-api-keys.sh's container_curl().
container_curl() {
  local container_name="$1"
  shift
  podman exec "$(cname "$container_name")" curl "$@"
}

# Podman's default stop timeout is 10 seconds. The servarr apps shut down
# cleanly well inside that when idle (measured: sonarr 3s, prowlarr 3s,
# lazylibrarian 5s), but during bootstrap they can be mid-request when the
# stop lands, and Prowlarr's indexer queries alone can block for up to 100s
# against a slow tracker. When that happens podman escalates to SIGKILL, and
# these apps keep their state in SQLite, which is exactly the "killed
# mid-write" corruption this repo warns about elsewhere. A generous timeout
# is free when they are idle and only spends time when it is preventing that.
#
# Mylar is deliberately exempt: its s6 init never forwards SIGTERM to the app
# (measured: it burns the entire timeout, 45s against a 45s limit, where the
# others take 3-5s), so it is always SIGKILLed regardless. Waiting longer for
# it would add minutes to every bootstrap and change nothing.
readonly STOP_TIMEOUT=60
readonly STOP_TIMEOUT_EXEMPT=(mylar)

stop_container() {
  local c exempt=() normal=() pids=() pid status=0
  for c in "$@"; do
    if [[ " ${STOP_TIMEOUT_EXEMPT[*]} " == *" ${c} "* ]]; then
      exempt+=("$(cname "$c")")
    else
      normal+=("$(cname "$c")")
    fi
  done
  # Both batches run concurrently so an exempt container waiting out its
  # timeout never serializes behind the others. Each PID is waited on in
  # turn: a bare `wait` returns 0 however its jobs exited, and `wait` given
  # several PIDs returns only the last one's status, so either turned a
  # failed `podman stop` into success and let the caller edit a config or
  # database the app still had open (#405).
  if [[ ${#normal[@]} -gt 0 ]]; then
    podman stop --time "$STOP_TIMEOUT" "${normal[@]}" >/dev/null &
    pids+=("$!")
  fi
  if [[ ${#exempt[@]} -gt 0 ]]; then
    podman stop "${exempt[@]}" >/dev/null &
    pids+=("$!")
  fi
  for pid in "${pids[@]}"; do
    wait "$pid" || status=$?
  done
  return "$status"
}

# Lets the host write an app's SQLite database, which the app must already be
# stopped for. The host reaches the app's files through the default ACL
# permissions.yml gives every config directory, but a file the app creates
# itself, such as its -wal and -shm or the rollback -journal a killed app
# leaves behind, gets an ACL mask from the app's own 0644, which leaves the
# host read only on it. SQLite then refuses the write with "attempt to write
# a readonly database". Restores the host's rwx on the database and on
# whichever of those files are there. Args: db_path
host_writable_db() {
  local file
  for file in "$1" "$1-wal" "$1-shm" "$1-journal"; do
    if [[ -e "$file" ]]; then
      # A filesystem without ACLs, which permissions.py leaves alone, has none
      # to restore; the write then says for itself whether it can go ahead.
      podman unshare setfacl -m u:0:rwx,m::rwx "$file" 2>/dev/null || true
    fi
  done
}

# Retry a command every 5 seconds until it succeeds or timeout (in seconds).
# Apps can still be warming up right after `make start`. Prints a heartbeat
# every 30s so a long wait (Jellyfin's Startup/User retry alone can run up
# to 180s) doesn't sit silent with no sign anything is happening.
# Args: timeout label command...
retry() {
  local timeout="$1" label="$2"
  shift 2
  # Counted in wall clock time ($SECONDS), not in sleeps, so a command that
  # itself takes long cannot stretch the timeout.
  local start=$SECONDS elapsed=0 beat=30
  until "$@" >/dev/null 2>&1; do
    sleep 5
    elapsed=$((SECONDS - start))
    if [[ $elapsed -ge $timeout ]]; then
      return 1
    fi
    if [[ $elapsed -ge $beat ]]; then
      echo "${label} ...still waiting (${beat}s/${timeout}s)"
      beat=$((beat + 30))
    fi
  done
}

# Whether an optional default is recorded in SEEDED_DEFAULTS_FILE.
seeded() {
  [[ -f "$SEEDED_DEFAULTS_FILE" ]] && grep -qxF -- "$1" "$SEEDED_DEFAULTS_FILE"
}

# seed_once <label> <key> <command>...: sets up the optional default <key>
# with <command> unless it is recorded, and records it once <command>
# succeeds; a failure is left unrecorded, so the next run tries again. Jobs
# run at once append whole short lines, which O_APPEND keeps apart.
# record_seeded <key>: appends the key to the ledger. One edited by hand may
# end without a newline; the key then starts a line of its own rather than
# joining the last one, in the same one write.
record_seeded() {
  local start=""
  [[ ! -s "$SEEDED_DEFAULTS_FILE" || -z "$(tail -c 1 "$SEEDED_DEFAULTS_FILE" 2>/dev/null)" ]] || start=$'\n'
  printf '%s%s\n' "$start" "$1" 2>/dev/null >>"$SEEDED_DEFAULTS_FILE"
}

seed_once() {
  local label="$1" key="$2" found=0
  shift 2
  # An install from before the ledger that could not record its defaults:
  # which were removed by hand is unknown, so none is set up.
  [[ "$SEEDED_DEFAULTS_UNKNOWN" -eq 0 ]] || return 0
  seeded "$key" || found=$?
  if [[ "$found" -eq 0 ]]; then
    echo "${label} ${key} was set up before and is not set up again; remove its line from ${SEEDED_DEFAULTS_FILE} to have it set up again."
    return 0
  elif [[ "$found" -ne 1 ]]; then
    # grep could not read it: unknown is not "not recorded", or a default
    # removed by hand would come back.
    echo "${label} WARNING: could not read ${SEEDED_DEFAULTS_FILE}, so ${key} is not set up."
    return 0
  fi
  # Checked before the setup, not only after: a default set up and then not
  # recorded would come back once removed by hand.
  if [[ -e "$SEEDED_DEFAULTS_FILE" && ! -f "$SEEDED_DEFAULTS_FILE" ]] || ! { : >>"$SEEDED_DEFAULTS_FILE"; } 2>/dev/null; then
    echo "${label} WARNING: cannot write ${SEEDED_DEFAULTS_FILE}, so ${key} is not set up."
    return 0
  fi
  "$@" || return 1
  # Writable a moment ago, so only a full disk or the like fails here.
  record_seeded "$key" || { echo "${label} WARNING: could not record ${key} in ${SEEDED_DEFAULTS_FILE}; if it is removed by hand, the next run sets it up again." && return 1; }
}

# An install from before the ledger has no SEEDED_DEFAULTS_FILE: its optional
# defaults were set up on its earlier runs, and one missing now was removed
# by hand, so every one is recorded and none set up again. Runs before the
# background jobs. make bootstrap makes the file first, so a fresh install
# sets them all up.
adopt_seeded_defaults() {
  [[ -e "$SEEDED_DEFAULTS_FILE" ]] && return 0
  # A failure here must not stop the wiring the stack needs; with no ledger,
  # seed_once finds nothing recorded, so it is said loudly.
  # Through a temporary file, so a write cut short (a full disk) never leaves
  # a ledger that reads as "nothing recorded" on the next run.
  if ! { printf '%s\n' "${OPTIONAL_DEFAULTS[@]}" 2>/dev/null >"${SEEDED_DEFAULTS_FILE}.new" &&
    mv "${SEEDED_DEFAULTS_FILE}.new" "$SEEDED_DEFAULTS_FILE"; }; then
    # Best effort: in a folder it cannot write, the leftover stays, and the
    # wiring still has to go on.
    rm -f "${SEEDED_DEFAULTS_FILE}.new" 2>/dev/null || true
    echo "[defaults] WARNING: could not create ${SEEDED_DEFAULTS_FILE}, so no optional default is set up this run."
    SEEDED_DEFAULTS_UNKNOWN=1
    return 0
  fi
  echo "[defaults] Recorded the optional defaults this install already had set up (${OPTIONAL_DEFAULTS[*]}) in ${SEEDED_DEFAULTS_FILE}; none is set up again, so one removed by hand stays removed."
}

# Every unit below (one app's first-run setup, one arr app's download client
# wiring, Prowlarr's application registrations) touches its own container and
# its own config/database, with no dependency on any other unit's result, so
# they all run as background jobs instead of one after another. That matters
# because several of them poll for up to 180s while an app is still warming
# up: run sequentially, worst case adds up (Jellyfin alone can burn 360s);
# run in parallel, the whole batch takes as long as its single slowest job.
# Output streams live rather than being captured and printed after the job
# finishes: every echo in these functions already prefixes its own app name
# (e.g. "[Jellyfin] ..."), so interleaved lines from concurrent jobs stay
# attributable, and a slow job (Calibre-Web, Jellyfin) no longer looks like
# nothing is happening for minutes at a time.
declare -A JOB_PID

start_job() {
  local name="$1"
  shift
  "$@" &
  JOB_PID["$name"]=$!
}

wait_job() {
  local name="$1"
  wait "${JOB_PID[$name]}"
}

# ---------------------------------------------------------------------------
# First-run setup
#
# Four apps in this stack ship with no usable account at all until a human
# completes their own first-run setup wizard once: Jellyfin, Audiobookshelf,
# Calibre's content server, and Calibre-Web. Nothing else in this project's
# bootstrap flow creates that initial account, so their credentials were
# previously stuck skipping rotation forever (see docs/ROTATION.md). Each
# one is driven here through its own documented first-run API (Jellyfin,
# Audiobookshelf), a documented non-interactive CLI flag (Calibre's content
# server), or a direct one-time database write while stopped, matching the
# project's existing stop-edit-start convention (Calibre-Web, which has no
# API or env var for this), using the same placeholder
# username = password = app name convention already used everywhere else.
# ---------------------------------------------------------------------------

# Once BaseUrl is configured, every route Jellyfin serves moves under that
# prefix; a request to the bare host:port doesn't 404 (curl --fail treats
# that as success), it 302s to the web UI instead, confirmed live to
# silently break every later call in this function (empty body where JSON
# was expected) after a prior run already set BaseUrl. Sets
# JELLYFIN_DETECTED_BASE_URL as a side effect since retry() only checks
# exit status, not output.
detect_jellyfin_base_url() {
  # 8096 rather than JELLYFIN_HTTP_PORT, deliberately. This curl runs inside
  # the jellyfin container, and docker-compose-media-library.yml publishes the
  # service as `${JELLYFIN_HTTP_PORT}:8096`, so that variable is the HOST side
  # of the mapping while the server itself always listens on 8096. The two
  # coincide with .env.example's default and the bug stays invisible; change
  # the published port, which .env exists to allow, and this dialled a port
  # nothing listens on. Confirmed live with JELLYFIN_HTTP_PORT=18096: inside
  # the container 18096 is refused and 8096 answers 200, so first-run setup
  # burned the full 180s retry and was skipped on every single start.
  # jellyfin_host_for is the opposite case and correctly keeps the variable:
  # it runs inside an arr container, reaching Jellyfin across the host, where
  # the published port is exactly what it must use.
  local host_url="http://127.0.0.1:8096"
  local info
  # `jq -e '.StartupWizardCompleted'` looked right but isn't: jq -e's exit
  # status reflects the truthiness of the printed value, not whether the key
  # exists, so it reports failure on a genuinely fresh instance where the
  # value is a real, valid `false`. Confirmed live: this made
  # detect_jellyfin_base_url report "not reachable" for the full 180s retry
  # against a perfectly reachable, freshly booted Jellyfin, so first-run
  # setup (and the BaseUrl fix) never even started. `has(...)` only checks
  # the key is present, regardless of its value.
  info=$(container_curl jellyfin -s --max-time 10 "${host_url}/System/Info/Public" 2>/dev/null)
  if echo "$info" | jq -e 'has("StartupWizardCompleted")' >/dev/null 2>&1; then
    JELLYFIN_DETECTED_BASE_URL="$host_url"
    return 0
  fi
  info=$(container_curl jellyfin -s --max-time 10 "${host_url}${JELLYFIN_BASE_URL}/System/Info/Public" 2>/dev/null)
  if echo "$info" | jq -e 'has("StartupWizardCompleted")' >/dev/null 2>&1; then
    JELLYFIN_DETECTED_BASE_URL="${host_url}${JELLYFIN_BASE_URL}"
    return 0
  fi
  return 1
}

ensure_jellyfin_setup() {
  if ! podman container exists "$(cname jellyfin)" 2>/dev/null; then
    echo "[Jellyfin] Container doesn't exist, skipping."
    return 0
  fi

  local JELLYFIN_DETECTED_BASE_URL=""
  if ! retry 180 "[Jellyfin]" detect_jellyfin_base_url; then
    echo "[Jellyfin] Not reachable, skipping."
    return 0
  fi
  local base_url="$JELLYFIN_DETECTED_BASE_URL"
  if [[ "$(container_curl jellyfin -sS --fail "${base_url}/System/Info/Public" | jq -r '.StartupWizardCompleted')" == "true" ]]; then
    echo "[Jellyfin] Setup wizard already completed, skipping."
    ensure_jellyfin_homepage_wiring "$base_url"
    ensure_jellyfin_plugins_and_savers
    return
  fi

  echo "[Jellyfin] Completing first-run setup wizard..."
  container_curl jellyfin -sS --fail -X POST -H "Content-Type: application/json" \
    -d '{"UICulture":"en-US","MetadataCountryCode":"US","PreferredMetadataLanguage":"en"}' \
    "${base_url}/Startup/Configuration" >/dev/null

  # UpdateStartupUser() (POST /Startup/User) updates Jellyfin's own
  # lazily-created default user (internally named "abc") by calling
  # _userManager.Users.First(), which throws "Sequence contains no
  # elements" until something has already triggered that lazy creation.
  # A plain GET /Startup/User is exactly that trigger: confirmed live that
  # it 401s pre-wizard the same as GET /Users, but afterward the very next
  # POST /Startup/User reliably returns 204 instead of 500. This is what
  # was previously documented here as unreliable even after 10 minutes of
  # retrying the POST alone; the actual fix was never retrying the POST at
  # all but calling this GET first.
  container_curl jellyfin -s -o /dev/null "${base_url}/Startup/User"

  if ! retry 180 "[Jellyfin]" container_curl jellyfin -s --fail -X POST -H "Content-Type: application/json" \
    -d '{"Name":"jellyfin","Password":"jellyfin"}' "${base_url}/Startup/User"; then # pragma: allowlist secret
    echo "[Jellyfin] Startup/User did not succeed after 180s, skipping the rest of setup."
    echo "[Jellyfin] This step is unreliable; visit http://localhost:${JELLYFIN_HTTP_PORT}/"
    echo "[Jellyfin] once in a browser to complete it, then re-run 'make wire_connections'."
    return 0
  fi

  container_curl jellyfin -sS --fail -X POST -H "Content-Type: application/json" \
    -d '{"EnableRemoteAccess":false,"EnableAutomaticPortMapping":false}' \
    "${base_url}/Startup/RemoteAccess" >/dev/null
  container_curl jellyfin -sS --fail -X POST "${base_url}/Startup/Complete" >/dev/null

  ensure_jellyfin_homepage_wiring "$base_url"
  ensure_jellyfin_plugins_and_savers
  echo "[Jellyfin] Done."
}

# Both run whatever the other did, and the job fails when either did.
ensure_jellyfin_plugins_and_savers() {
  local failed=0
  ensure_jellyfin_plugins || failed=1
  ensure_jellyfin_metadata_savers || failed=1
  return "$failed"
}

# Both of these only ever ran once, right after first-run setup completed:
# the API key Homepage's widget needs, and nginx's BaseUrl requirement (see
# that block's own comment below). Gating them behind "wizard not yet
# completed" means neither can ever self-heal on a later run if it silently
# failed the one time it ran, which is exactly what happened live: after
# repeated Jellyfin resets during testing, the API key file was left empty
# with the wizard already marked complete, so Homepage's widget kept
# getting HTTP 401 with an empty api_key forever, with nothing to fix it
# short of wiping Jellyfin's whole config again. Called both right after
# first-run setup and on every later run too, via the "setup wizard already
# completed" branch above, so both stay correct no matter what state a
# given Jellyfin instance was already in.
ensure_jellyfin_homepage_wiring() {
  local base_url="$1"
  local token
  # `|| true`: a rejected login (a 401, which --fail turns into an error) has
  # to reach the skip below. Without it `set -e` ended this background job
  # right here, so the note below never printed.
  # The Authorization header, not the legacy X-Emby one: Jellyfin 12 turns
  # EnableLegacyAuthorization off and answers the legacy header with 400,
  # while 10.11 accepts either (#537). tests/test_prerequisites.py keeps the
  # legacy headers out of scripts/.
  token=$(container_curl jellyfin -sS --fail -X POST -H "Content-Type: application/json" -H 'Authorization: MediaBrowser Client="wire-connections", Device="bootstrap", DeviceId="bootstrap", Version="1.0.0"' -d '{"Username":"jellyfin","Pw":"jellyfin"}' "${base_url}/Users/AuthenticateByName" 2>/dev/null | jq -r '.AccessToken // empty') || true
  if [[ -z "$token" ]]; then
    echo "[Jellyfin] Could not authenticate as the placeholder user, skipping API key/BaseUrl check."
    return 0
  fi

  # A non-empty file isn't proof of a real key: bootstrap seeds this file
  # from api_key.txt.example (a placeholder Jellyfin has never issued and
  # never will validate), so checking for content alone treats that
  # placeholder as already done and skips creating a real one forever,
  # confirmed live. Checking it against Jellyfin's own live key list is the
  # only way to tell a real, working key from a leftover placeholder.
  local existing_keys current_key
  existing_keys=$(container_curl jellyfin -sS --fail -H "Authorization: MediaBrowser Token=\"${token}\"" "${base_url}/Auth/Keys" | jq -r '.Items[].AccessToken')
  current_key=$(cat "$JELLYFIN_API_KEY_FILE" 2>/dev/null || true)
  if ! grep -qxF "$current_key" <<<"$existing_keys"; then
    echo "[Jellyfin] Creating initial API key..."
    container_curl jellyfin -sS --fail -X POST -H "Authorization: MediaBrowser Token=\"${token}\"" \
      "${base_url}/Auth/Keys?App=homepage" >/dev/null
    local api_key
    api_key=$(container_curl jellyfin -sS --fail -H "Authorization: MediaBrowser Token=\"${token}\"" "${base_url}/Auth/Keys" | jq -r '.Items | sort_by(.DateCreated) | last.AccessToken')
    printf '%s' "$api_key" >"$JELLYFIN_API_KEY_FILE"
    chmod 644 "$JELLYFIN_API_KEY_FILE"
  fi

  # nginx's /jellyfin/ location proxies the request URI through unchanged
  # (no rewrite), so it only works if Jellyfin itself has been told its own
  # BaseUrl is /jellyfin; nothing before this ever configured that
  # (Jellyfin has no env var for it, only its Network Configuration API or
  # a direct network.xml write), so every request under that prefix 404'd,
  # confirmed live down to the exact reported URL. BaseUrl only takes
  # effect after a restart.
  local network_config
  network_config=$(container_curl jellyfin -sS --fail -H "Authorization: MediaBrowser Token=\"${token}\"" "${base_url}/System/Configuration/network")
  if [[ "$(echo "$network_config" | jq -r '.BaseUrl')" != "$JELLYFIN_BASE_URL" ]]; then
    echo "[Jellyfin] Setting BaseUrl to ${JELLYFIN_BASE_URL}..."
    local updated_network_config
    updated_network_config=$(echo "$network_config" | jq --arg baseUrl "$JELLYFIN_BASE_URL" '.BaseUrl = $baseUrl')
    container_curl jellyfin -sS --fail -X POST -H "Authorization: MediaBrowser Token=\"${token}\"" \
      -H "Content-Type: application/json" -d "$updated_network_config" \
      "${base_url}/System/Configuration/network" >/dev/null
    podman restart "$(cname jellyfin)" >/dev/null
  fi
}

# Jellyfin's official plugin repository, and the plugins installed from it
# (#527). Kodi Sync Queue is what the Jellyfin for Kodi add-on asks at start
# for everything changed since its last sync; without it Kodi only hears of
# changes over a websocket while it runs, and the add-on turns its own setting
# off after warning once. A migrated instance can have no repository at all,
# which leaves the plugin catalog empty. Installed from the repository rather
# than shipped, so each Jellyfin version gets the build for its own ABI.
readonly JELLYFIN_PLUGIN_REPOSITORY_NAME="Jellyfin Stable"
readonly JELLYFIN_PLUGIN_REPOSITORY_URL="https://repo.jellyfin.org/files/plugin/manifest.json"
# Where the official repository used to be; an instance from before the move
# still lists it, and is moved to the URL above rather than given a second
# copy of every package.
readonly JELLYFIN_PLUGIN_REPOSITORY_LEGACY_URL="https://repo.jellyfin.org/releases/plugin/manifest-stable.json"
# <name>|<GUID>, as the repository's manifest lists them.
readonly JELLYFIN_PLUGINS=("Kodi Sync Queue|771e19d6-5385-4caf-b35c-28a0e865cf63")

# The repository list with every URL trimmed (one pasted into the dashboard
# keeps a leading space), the legacy official URL moved to the current one
# (one entry kept when both were listed), and the official repository present
# and enabled. Other repositories are left as they are.
jellyfin_repositories_jq() {
  cat <<'JQ'
map(.Url |= ((. // "") | gsub("^\\s+|\\s+$"; "") | if . == $legacy then $url else . end)) |
reduce .[] as $r ([]; if $r.Url == $url and any(.[]; .Url == $url) then . else . + [$r] end) |
if any(.[]; .Url == $url) then
  map(if .Url == $url then .Enabled = true else . end)
else
  . + [{Name: $name, Url: $url, Enabled: true}]
end
JQ
}

# The state of the /Plugins entry for a GUID, as "<Status> <Version>", or a
# blank line when there is none. Jellyfin writes GUIDs without dashes. After
# an update it lists the old version as Superseded next to the new one, so an
# Active or Restart entry wins, then any but Superseded and Deleted.
jellyfin_plugin_jq() {
  cat <<'JQ'
[.[] | select((.Id | ascii_downcase | gsub("-"; "")) == $id)] |
(map(select(.Status == "Active" or .Status == "Restart"))
  + map(select(.Status != "Superseded" and .Status != "Deleted")) + .) |
(.[0] // {}) | "\(.Status // "") \(.Version // "")"
JQ
}

# jellyfin_plugin_state <plugins JSON> <id without dashes>
jellyfin_plugin_state() {
  jq -r --arg id "$2" "$(jellyfin_plugin_jq)" <<<"$1"
}

# Runs after ensure_jellyfin_homepage_wiring, as the API key it saves: an API
# key carries admin rights, and unlike the placeholder login it survives a
# password rotation. Restarts Jellyfin only when a plugin was installed or
# enabled, since it loads plugins at start only, and fails the job (named in
# the summary at the end) when a plugin is Malfunctioned or NotSupported, or
# still not Active afterwards.
ensure_jellyfin_plugins() {
  local key auth base_url repositories wanted plugins status version name guid id entry
  local restart=0 failed=0
  key=$(cat "$JELLYFIN_API_KEY_FILE" 2>/dev/null || true)
  auth="Authorization: MediaBrowser Token=\"${key}\""
  # The wiring above can have just restarted Jellyfin onto its BaseUrl.
  local JELLYFIN_DETECTED_BASE_URL=""
  if ! retry 180 "[Jellyfin]" detect_jellyfin_base_url; then
    echo "[Jellyfin] Not reachable, skipping plugins."
    return 0
  fi
  base_url="$JELLYFIN_DETECTED_BASE_URL"
  # The status apart from the body, so a refused key (401) is told from a
  # Jellyfin that failed to answer.
  local response code
  response=$(container_curl jellyfin -sS --max-time 60 -w '\n%{http_code}' -H "$auth" "${base_url}/Repositories" 2>/dev/null) || response=$'\n000'
  code="${response##*$'\n'}"
  repositories="${response%$'\n'*}"
  if [[ "$code" == 401 || "$code" == 403 ]]; then
    echo "[Jellyfin] It did not accept the API key in ${JELLYFIN_API_KEY_FILE}, skipping plugins."
    echo "[Jellyfin] Save a key from Dashboard > API Keys there, then re-run 'make wire_connections'."
    return 0
  elif [[ "$code" != 200 ]]; then
    echo "[Jellyfin] ERROR: could not read its plugin repositories (HTTP ${code})."
    return 1
  fi

  local program
  program=$(jellyfin_repositories_jq)
  wanted=$(jq -c --arg name "$JELLYFIN_PLUGIN_REPOSITORY_NAME" --arg url "$JELLYFIN_PLUGIN_REPOSITORY_URL" --arg legacy "$JELLYFIN_PLUGIN_REPOSITORY_LEGACY_URL" "$program" <<<"$repositories")
  if [[ "$(jq -c . <<<"$repositories")" != "$wanted" ]]; then
    echo "[Jellyfin] Setting the plugin repositories (${JELLYFIN_PLUGIN_REPOSITORY_NAME} added or enabled, URLs trimmed)..."
    if ! container_curl jellyfin -sS --fail --max-time 60 -X POST -H "$auth" -H "Content-Type: application/json" \
      -d "$wanted" "${base_url}/Repositories" >/dev/null; then
      echo "[Jellyfin] ERROR: could not save the plugin repositories."
      return 1
    fi
  fi

  if ! plugins=$(container_curl jellyfin -sS --fail --max-time 60 -H "$auth" "${base_url}/Plugins"); then
    echo "[Jellyfin] ERROR: could not list its plugins."
    return 1
  fi
  for entry in "${JELLYFIN_PLUGINS[@]}"; do
    name="${entry%%|*}"
    guid="${entry#*|}"
    id="${guid//-/}"
    read -r status version <<<"$(jellyfin_plugin_state "$plugins" "$id")"
    case "$status" in
    Active) continue ;;
    Restart) restart=1 ;;
    Disabled)
      echo "[Jellyfin] Enabling ${name}..."
      if ! container_curl jellyfin -sS --fail --max-time 60 -X POST -H "$auth" "${base_url}/Plugins/${id}/${version}/Enable" >/dev/null; then
        echo "[Jellyfin] ERROR: could not enable ${name} ${version}."
        failed=1
        continue
      fi
      restart=1
      ;;
    Malfunctioned | NotSupported)
      echo "[Jellyfin] ERROR: ${name} ${version} is ${status}. Check Dashboard > Plugins; a Jellyfin upgrade may need a build the repository does not offer yet."
      failed=1
      ;;
    *)
      echo "[Jellyfin] Installing ${name} from ${JELLYFIN_PLUGIN_REPOSITORY_NAME}..."
      # Jellyfin answers 404 when the repository has no build of it for this
      # version, or could not be reached (no internet).
      if ! container_curl jellyfin -sS --fail --max-time 60 -X POST -H "$auth" \
        "${base_url}/Packages/Installed/${name// /%20}?assemblyGuid=${guid}&repositoryUrl=${JELLYFIN_PLUGIN_REPOSITORY_URL}" >/dev/null; then
        echo "[Jellyfin] ERROR: ${JELLYFIN_PLUGIN_REPOSITORY_NAME} offers no ${name} build for this Jellyfin, or could not be reached."
        failed=1
        continue
      fi
      # The install downloads in the background; restarting before it
      # lands would lose it.
      if ! retry 120 "[Jellyfin]" jellyfin_plugin_downloaded "$base_url" "$auth" "$id"; then
        echo "[Jellyfin] ERROR: ${name} did not finish installing within 120s."
        failed=1
        continue
      fi
      restart=1
      ;;
    esac
  done
  if [[ "$restart" -eq 0 ]]; then
    return "$failed"
  fi

  echo "[Jellyfin] Restarting to load the new plugins..."
  podman restart "$(cname jellyfin)" >/dev/null
  JELLYFIN_DETECTED_BASE_URL=""
  if ! retry 180 "[Jellyfin]" detect_jellyfin_base_url; then
    echo "[Jellyfin] ERROR: not reachable after the restart, plugins unchecked."
    return 1
  fi
  base_url="$JELLYFIN_DETECTED_BASE_URL"
  if ! plugins=$(container_curl jellyfin -sS --fail --max-time 60 -H "$auth" "${base_url}/Plugins"); then
    echo "[Jellyfin] ERROR: could not list its plugins after the restart."
    return 1
  fi
  for entry in "${JELLYFIN_PLUGINS[@]}"; do
    name="${entry%%|*}"
    id="${entry#*|}"
    read -r status version <<<"$(jellyfin_plugin_state "$plugins" "${id//-/}")"
    if [[ "$status" != "Active" ]]; then
      echo "[Jellyfin] ERROR: ${name} is ${status:-missing} after the restart, not Active."
      failed=1
    fi
  done
  return "$failed"
}

# True once /Plugins lists the plugin as Restart (or Active), which is when
# its download landed. An old Superseded entry does not count. Each poll gets
# 5 seconds: retry counts only its own sleeps, so a poll that hung for long
# would stretch the 120 second wait far past CI's budget for the wiring.
jellyfin_plugin_downloaded() {
  local plugins status version
  plugins=$(container_curl jellyfin -sS --fail --max-time 5 -H "$2" "${1}/Plugins") || return 1
  read -r status version <<<"$(jellyfin_plugin_state "$plugins" "$3")"
  [[ "$status" == "Restart" || "$status" == "Active" ]]
}

# The ids of the libraries that have a metadata saver on, or no saver list at
# all (which falls back to Jellyfin's defaults, the Nfo saver among them), or
# save artwork into the media folders. One without an options object is left
# out: posting just the two fields would reset all its other options.
jellyfin_metadata_savers_jq() {
  cat <<'JQ'
.[] | select(.LibraryOptions | type == "object") |
select(.LibraryOptions.MetadataSavers != [] or .LibraryOptions.SaveLocalMetadata != false) | .ItemId
JQ
}

# One library's own LibraryOptions with only those two changed, as posted.
jellyfin_library_options_jq() {
  cat <<'JQ'
.[] | select(.ItemId == $id) |
{Id: .ItemId, LibraryOptions: (.LibraryOptions | .MetadataSavers = [] | .SaveLocalMetadata = false)}
JQ
}

# The Servarr apps write the NFO files (their Kodi/Emby metadata), so
# Jellyfin's savers are turned off in every library and it only reads them
# (#528). Two writers on one file churn: a Servarr rename rewrites the NFO,
# Jellyfin's real-time monitor refreshes, and its Nfo saver writes the file
# back in its own format, dropping the URLs Radarr appends after </movie>.
# Runs on every run, since libraries are added in the dashboard after
# bootstrap, as the API key ensure_jellyfin_homepage_wiring saves. No restart.
ensure_jellyfin_metadata_savers() {
  local key auth base_url response code libraries program ids id name options failed=0
  key=$(cat "$JELLYFIN_API_KEY_FILE" 2>/dev/null || true)
  auth="Authorization: MediaBrowser Token=\"${key}\""
  # The wiring or the plugins above can have just restarted Jellyfin.
  local JELLYFIN_DETECTED_BASE_URL=""
  if ! retry 180 "[Jellyfin]" detect_jellyfin_base_url; then
    echo "[Jellyfin] Not reachable, skipping its metadata savers."
    return 0
  fi
  base_url="$JELLYFIN_DETECTED_BASE_URL"
  # The status apart from the body, so a refused key (401) is told from a
  # Jellyfin that failed to answer.
  response=$(container_curl jellyfin -sS --max-time 60 -w '\n%{http_code}' -H "$auth" "${base_url}/Library/VirtualFolders" 2>/dev/null) || response=$'\n000'
  code="${response##*$'\n'}"
  libraries="${response%$'\n'*}"
  if [[ "$code" == 401 || "$code" == 403 ]]; then
    echo "[Jellyfin] It did not accept the API key in ${JELLYFIN_API_KEY_FILE}, skipping its metadata savers."
    echo "[Jellyfin] Save a key from Dashboard > API Keys there, then re-run 'make wire_connections'."
    return 0
  elif [[ "$code" != 200 ]]; then
    echo "[Jellyfin] ERROR: could not list its libraries (HTTP ${code})."
    return 1
  fi
  # By id, which is a GUID: a library's name can hold anything.
  # A list, not just anything jq reads: {} or an empty body has no libraries
  # to walk, and would pass as none needing a change.
  program=$(jellyfin_metadata_savers_jq)
  if ! jq -e 'type == "array"' <<<"$libraries" >/dev/null 2>&1 || ! ids=$(jq -r "$program" <<<"$libraries" 2>/dev/null); then
    echo "[Jellyfin] ERROR: could not read its library list."
    return 1
  fi
  program=$(jellyfin_library_options_jq)
  for id in $ids; do
    name=$(jq -r --arg id "$id" '.[] | select(.ItemId == $id) | .Name' <<<"$libraries")
    options=$(jq -c --arg id "$id" "$program" <<<"$libraries")
    echo "[Jellyfin] Turning off the metadata savers of library '${name}'..."
    if ! container_curl jellyfin -sS --fail --max-time 60 -X POST -H "$auth" -H "Content-Type: application/json" \
      -d "$options" "${base_url}/Library/VirtualFolders/LibraryOptions" >/dev/null; then
      echo "[Jellyfin] ERROR: could not save the options of library '${name}'."
      failed=1
    fi
  done
  return "$failed"
}

# Audiobookshelf's own image ships no curl, only wget (verified directly),
# so this talks to it the same way scripts/rotate-passwords.sh's
# homepage_http() talks to Homepage for the same reason.
ensure_audiobookshelf_setup() {
  if ! podman container exists "$(cname audiobookshelf)" 2>/dev/null; then
    echo "[Audiobookshelf] Container doesn't exist, skipping."
    return 0
  fi

  local base_url="http://127.0.0.1:${AUDIOBOOKSHELF_HTTP_PORT}"
  if ! retry 180 "[Audiobookshelf]" podman exec "$(cname audiobookshelf)" wget -qO- "${base_url}/status"; then
    echo "[Audiobookshelf] Not reachable, skipping."
    return 0
  fi
  local status
  status=$(podman exec "$(cname audiobookshelf)" wget -qO- "${base_url}/status")
  if [[ "$(echo "$status" | jq -r '.isInit')" != "true" ]]; then
    echo "[Audiobookshelf] Creating initial root user..."
    local init_payload='{"newRoot":{"username":"root","password":"audiobookshelf"}}' # pragma: allowlist secret
    podman exec "$(cname audiobookshelf)" wget -qO- --header='Content-Type: application/json' \
      --post-data="$init_payload" "${base_url}/init" >/dev/null
  fi

  ensure_audiobookshelf_api_key "$base_url"
  ensure_audiobookshelf_scan_schedules "$base_url" || true
  echo "[Audiobookshelf] Done."
}

# A nightly scan of every book library with none of its own, set up once per
# library (seed_once), as a safety net for books put in by hand: on a network
# share its folder watcher sees nothing (#549). Libraries are made in its
# dashboard, so this looks on every run for ones it has not seen.
readonly AUDIOBOOKSHELF_SCAN_CRON="0 4 * * *"

# PATCH, which the image's wget cannot send, goes through its node.
audiobookshelf_patch_js() {
  cat <<'JS'
const [url, key, body] = process.argv.slice(1);
fetch(url, {method: "PATCH", headers: {Authorization: `Bearer ${key}`, "Content-Type": "application/json"}, body})
  .then((r) => process.exit(r.ok ? 0 : 1), () => process.exit(1));
JS
}

set_audiobookshelf_scan_schedule() {
  local base_url="$1" key="$2" id="$3"
  podman exec "$(cname audiobookshelf)" node -e "$(audiobookshelf_patch_js)" \
    "${base_url}/api/libraries/${id}" "$key" \
    "$(jq -cn --arg cron "$AUDIOBOOKSHELF_SCAN_CRON" '{settings: {autoScanCronExpression: $cron}}')"
}

# Prints the API key this script made, or fails when there is none: an
# empty file, or still the "changeme" bootstrap seeds from its example
# (left so when the root password was rotated before a key was made).
audiobookshelf_key() {
  local key
  key=$(head -n 1 "$AUDIOBOOKSHELF_API_KEY_FILE" 2>/dev/null) || true
  [[ -n "$key" && "$key" != "$(head -n 1 "${AUDIOBOOKSHELF_API_KEY_FILE}.example" 2>/dev/null)" ]] || return 1
  printf '%s\n' "$key"
}

ensure_audiobookshelf_scan_schedules() {
  local base_url="$1" key libraries ids id
  if ! key=$(audiobookshelf_key); then
    echo "[Audiobookshelf] No API key yet, so no library scan schedule is set."
    return 0
  fi
  local auth="Authorization: Bearer ${key}"
  local program='.libraries[] | select(.mediaType == "book" and ((.settings.autoScanCronExpression // "") == "")) | .id'
  libraries=$(podman exec "$(cname audiobookshelf)" wget -qO- --header="$auth" "${base_url}/api/libraries" 2>/dev/null) || libraries=""
  if [[ -z "$libraries" ]] || ! ids=$(jq -r "$program" <<<"$libraries" 2>/dev/null); then
    echo "[Audiobookshelf] WARNING: could not list its libraries, so no scan schedule is set."
    return 1
  fi
  while IFS= read -r id; do
    [[ -n "$id" ]] || continue
    # Ids are UUIDs; anything else is not put in a URL.
    [[ "$id" =~ ^[A-Za-z0-9-]+$ ]] || continue
    seed_once "[Audiobookshelf]" "audiobookshelf.library.${id}.scan" \
      set_audiobookshelf_scan_schedule "$base_url" "$key" "$id" ||
      echo "[Audiobookshelf] WARNING: could not set a nightly scan on library ${id}."
  done <<<"$ids"
}

# Homepage's widget uses a real, non-expiring API key (Audiobookshelf's own
# Settings > API Keys feature, POST /api/api-keys with no expiresIn), not
# the short-lived JWT /login returns, per rotate-passwords.sh's own comment
# that "Homepage talks to it with a JWT API token, not the password, so no
# consumer cascade is needed", a comment that assumed this key already got
# created somewhere, but nothing ever did. bootstrap seeds this file from
# api_key.txt.example ("changeme"), which is not a key Audiobookshelf will
# ever accept, so the widget silently ran on a placeholder forever,
# confirmed live. Only attempts this with the placeholder root/audiobookshelf
# login: if that's been rotated since, this can't authenticate and skips
# with a note, matching ensure_jellyfin_homepage_wiring's same fallback.
ensure_audiobookshelf_api_key() {
  local base_url="$1"
  local login_response token
  local login_payload='{"username":"root","password":"audiobookshelf"}' # pragma: allowlist secret
  # `|| true`: a rejected login (wget exits non zero on a 401) has to reach
  # the skip below rather than end this background job under `set -e`.
  login_response=$(podman exec "$(cname audiobookshelf)" wget -qO- --header='Content-Type: application/json' --post-data="$login_payload" "${base_url}/login" 2>/dev/null) || true
  token=$(echo "$login_response" | jq -r '.user.token // empty')
  if [[ -z "$token" ]]; then
    echo "[Audiobookshelf] Could not authenticate as the placeholder root user, skipping API key check."
    return 0
  fi

  # GET /api/api-keys only ever returns each key's id/metadata, never the
  # secret value again after creation, so there's no way to compare the
  # file's content directly the way ensure_jellyfin_homepage_wiring does; a
  # name unique to this script is enough to tell "already made one" from
  # "never made one, or it's still the seeded placeholder".
  if podman exec "$(cname audiobookshelf)" wget -qO- --header="Authorization: Bearer ${token}" \
    "${base_url}/api/api-keys" | jq -e '.apiKeys[] | select(.name == "wire-connections")' >/dev/null 2>&1; then
    return 0
  fi

  echo "[Audiobookshelf] Creating initial API key..."
  local user_id
  user_id=$(echo "$login_response" | jq -r '.user.id')
  local key_response
  key_response=$(podman exec "$(cname audiobookshelf)" wget -qO- --header="Authorization: Bearer ${token}" --header='Content-Type: application/json' --post-data="$(jq -n --arg userId "$user_id" '{name: "wire-connections", userId: $userId, isActive: true}')" "${base_url}/api/api-keys")
  local api_key
  api_key=$(echo "$key_response" | jq -r '.apiKey.apiKey')
  printf '%s' "$api_key" >"$AUDIOBOOKSHELF_API_KEY_FILE"
  chmod 644 "$AUDIOBOOKSHELF_API_KEY_FILE"
}

# calibre-server --manage-users is a real, non-interactive CLI command
# (verified directly), unlike the desktop GUI/noVNC login, which is already
# usable from its own committed secret file.
ensure_calibre_content_server_user() {
  if ! podman container exists "$(cname calibre)" 2>/dev/null; then
    echo "[Calibre] Container doesn't exist, skipping."
    return 0
  fi
  if podman exec "$(cname calibre)" calibre-server --userdb "$CALIBRE_USERS_DB_CONTAINER_PATH" \
    --manage-users -- list 2>/dev/null | grep -qx "$CALIBRE_CONTENT_SERVER_USER"; then
    echo "[Calibre] Content server user already exists, skipping."
    return 0
  fi

  echo "[Calibre] Creating content server user..."
  local password
  password=$(cat "$CALIBRE_PASSWORD_FILE")
  podman exec "$(cname calibre)" calibre-server --userdb "$CALIBRE_USERS_DB_CONTAINER_PATH" \
    --manage-users -- add "$CALIBRE_CONTENT_SERVER_USER" "$password" >/dev/null
  echo "[Calibre] Done."
}

# A read-only content server account for cron_calibre_checker (#578), apart
# from the read-write ones the apps use. Its password is the random one
# `make start` writes to CALIBRE_CHECKER_PASSWORD_FILE when there is none,
# set again on every run so the file and the account cannot drift apart.
# calibre-server's `add` makes a writable account unless told otherwise, so
# the flag is set on an existing account too, and read back.
ensure_calibre_checker_user() {
  # The account above has already said so when there is no container.
  if ! podman container exists "$(cname calibre)" 2>/dev/null; then
    return 0
  fi
  if [[ ! -s "$CALIBRE_CHECKER_PASSWORD_FILE" ]]; then
    echo "[Calibre] No ${CALIBRE_CHECKER_PASSWORD_FILE} yet ('make start' writes it), skipping the checker's account."
    return 0
  fi
  local manage=(podman exec "$(cname calibre)" calibre-server --userdb "$CALIBRE_USERS_DB_CONTAINER_PATH" --manage-users --)
  local password users
  password=$(cat "$CALIBRE_CHECKER_PASSWORD_FILE")
  # Each step checked: this runs under `||` in ensure_calibre_server_users,
  # where errexit is off, so a failure would otherwise go unseen.
  if ! users=$("${manage[@]}" list 2>/dev/null); then
    echo "[Calibre] ERROR: could not list the content server accounts."
    return 1
  fi
  if grep -qx "$CALIBRE_CHECKER_USER" <<<"$users"; then
    if ! "${manage[@]}" chpass "$CALIBRE_CHECKER_USER" "$password" >/dev/null; then
      echo "[Calibre] ERROR: could not set the checker's password."
      return 1
    fi
  else
    echo "[Calibre] Creating the checker's read-only content server account..."
    if ! "${manage[@]}" add --readonly "$CALIBRE_CHECKER_USER" "$password" >/dev/null; then
      echo "[Calibre] ERROR: could not create the checker's account."
      return 1
    fi
  fi
  # Set even on a new account, then read back: the show below is the proof.
  "${manage[@]}" readonly "$CALIBRE_CHECKER_USER" set >/dev/null || true
  if [[ "$("${manage[@]}" readonly "$CALIBRE_CHECKER_USER" show)" != "set" ]]; then
    echo "[Calibre] ERROR: the checker's account '${CALIBRE_CHECKER_USER}' is not read-only."
    return 1
  fi
}

# Both accounts, the second whatever the first did; the job fails when either does.
ensure_calibre_server_users() {
  local failed=0
  ensure_calibre_content_server_user || failed=1
  ensure_calibre_checker_user || failed=1
  return "$failed"
}

# Calibre-Web has no API, env var, or config file for this (confirmed by
# inspecting its image and GitHub wiki directly): only its own admin UI at
# /admin/dbconfig, which every request redirects to until config_calibre_dir
# is set. Writes straight to app.db's settings row while stopped, matching
# this project's established stop-edit-start convention.
#
# The library is split (#402): config_calibre_dir is the folder holding
# metadata.db, on local storage, and config_calibre_split_dir the books under
# /data, which can be a CIFS share SQLite cannot write. An app.db configured
# before that, with config_calibre_dir pointing at the books, counts as not
# configured, so the next run moves it over.
#
# This deliberately only sets the library settings. Also setting
# config_certfile/config_keyfile (Calibre-Web repurposes its single
# config_port for HTTPS once those are set, rather than adding a second
# port) reproducibly wiped the entire `user` table on the very next start,
# including the built-in "Guest" row, in live testing; the mechanism
# wasn't identified in the time available, so this stays off rather than
# risk it. See docs/ROTATION.md: Calibre-Web is only ever configured for
# plain HTTP here, and its default admin user keeps the image's own
# hardcoded username ("admin"), not this project's usual per-app placeholder.
#
# The reads below, made while Calibre-Web may be running, go through a copy
# (scripts/live_db.py). Opening app.db itself before Calibre-Web has created
# it would create an empty one, and Calibre-Web then never seeds its users
# (see ensure_calibre_web_users).
calibre_web_db_ready() {
  python3 - <<PYEOF
import sys
sys.path.insert(0, "scripts")
from live_db import live_db
# Ready means a settings table with the split library columns, which
# Calibre-Web adds to an older app.db when it starts.
try:
    with live_db('$CALIBREWEB_DB') as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(settings)")}
except FileNotFoundError:
    columns = set()
sys.exit(0 if {"config_calibre_dir", "config_calibre_split", "config_calibre_split_dir"} <= columns else 1)
PYEOF
}

calibre_web_user_count() {
  python3 - <<PYEOF
import sys
sys.path.insert(0, "scripts")
from live_db import live_db
with live_db('$CALIBREWEB_DB') as conn:
    row = conn.execute("SELECT COUNT(*) FROM user").fetchone()
print(row[0] if row else 0)
PYEOF
}

# Calibre-Web's own init_db() (cps/ub.py) only seeds the default admin and
# Guest rows when app.db does not already exist as a file; if one exists
# (even schema-only, zero rows), it takes the migrate-and-clean branch
# instead and never seeds anything, on this run or any future one. An
# app.db in exactly that state was confirmed live. This script was one way
# into it: calibre_web_db_ready() used to poll with a plain
# sqlite3.connect(), which creates an empty app.db when Calibre-Web has not
# made one yet (#334). Another may be the "universal-calibre" mod's package
# install outlasting a liveness probe mid-init_db(), between the schema DDL
# and the two INSERT+commit calls that follow it. Either way the state is
# otherwise permanent: no amount of
# restarting or waiting fixes it, since the file already exists. Repairs it
# by asking Calibre-Web's own code for a real default row set (same image,
# scratch path, so the exact column defaults/hashing match what a genuine
# first boot would have produced) and copying those rows into the real
# app.db in place of whatever (typically nothing) is there now.
fresh_calibre_web_db_py() {
  cat <<'PY'
import sys
sys.path.insert(0, '/app/calibre-web')
from cps import ub
ub.init_db('/scratch/fresh_app.db')
PY
}

ensure_calibre_web_users() {
  if [[ "$(calibre_web_user_count)" -gt 0 ]]; then
    return 0
  fi
  echo "[Calibre-Web] app.db has no users (never seeded or lost mid-init), repairing..."
  local scratch
  scratch=$(mktemp -d)
  podman run --rm -v "${scratch}:/scratch:z" --entrypoint python3 "docker.io/linuxserver/calibre-web:${CALIBREWEB_VERSION}" -c "$(fresh_calibre_web_db_py)" >/dev/null
  host_writable_db "$CALIBREWEB_DB"
  python3 - <<PYEOF
import sqlite3
fresh = sqlite3.connect('${scratch}/fresh_app.db')
cols = [r[1] for r in fresh.execute("PRAGMA table_info(user)")]
rows = fresh.execute(f"SELECT {','.join(cols)} FROM user ORDER BY id").fetchall()
fresh.close()

conn = sqlite3.connect('$CALIBREWEB_DB')
conn.execute("DELETE FROM user")
placeholders = ','.join('?' for _ in cols)
conn.executemany(f"INSERT INTO user ({','.join(cols)}) VALUES ({placeholders})", rows)
conn.commit()
conn.close()
PYEOF
  rm -rf "$scratch"
  echo "[Calibre-Web] Restored the default admin/Guest users."
}

calibre_web_configured() {
  python3 - <<PYEOF
import sys
sys.path.insert(0, "scripts")
from live_db import live_db
with live_db('$CALIBREWEB_DB') as conn:
    row = conn.execute(
        'SELECT config_calibre_dir, config_calibre_split, config_calibre_split_dir FROM settings WHERE id = 1'
    ).fetchone()
print('yes' if row == ('$CALIBRE_DB_DIR', 1, '$CALIBRE_LIBRARY_DIR') else 'no')
PYEOF
}

ensure_calibre_web_setup() {
  if ! podman container exists "$(cname calibre-web)" 2>/dev/null; then
    echo "[Calibre-Web] Container doesn't exist, skipping."
    return 0
  fi
  # app.db's own schema (created by Calibre-Web itself on first boot) may
  # not exist yet the moment the container is created, especially since it
  # reinstalls its Calibre mod on every start.
  if ! retry 180 "[Calibre-Web]" calibre_web_db_ready; then
    echo "[Calibre-Web] app.db not initialized yet after 180s, skipping."
    return 0
  fi

  local configured
  configured=$(calibre_web_configured)
  if [[ "$configured" == "yes" && "$(calibre_web_user_count)" -gt 0 ]]; then
    echo "[Calibre-Web] Already configured, skipping."
    return 0
  fi

  echo "[Calibre-Web] Configuring library path..."
  stop_container calibre-web
  # app.db was just created live by the container under its own remapped
  # UID; the one-time `permissions.py repair` earlier in bootstrap ran
  # before this file existed, so it isn't host-writable yet without this.
  ./scripts/permissions.py repair --runtime podman --recursive >/dev/null 2>&1 || true
  ensure_calibre_web_users
  host_writable_db "$CALIBREWEB_DB"
  python3 - <<PYEOF
import sqlite3
conn = sqlite3.connect('$CALIBREWEB_DB')
conn.execute(
    "UPDATE settings SET config_calibre_dir = ?, config_calibre_split = 1, config_calibre_split_dir = ? WHERE id = 1",
    ('$CALIBRE_DB_DIR', '$CALIBRE_LIBRARY_DIR'),
)
conn.commit()
conn.close()
PYEOF
  podman start "$(cname calibre-web)" >/dev/null
  echo "[Calibre-Web] Done."
}

# Homepage's Mylar widget (gethomepage's own bundled component.jsx, verified
# directly) unconditionally calls three Mylar API commands and shows an
# error badge if any of them fails; one, seriesjsonListing, does
# `SELECT ... FROM comics` and returns Mylar's own success:false "no data
# returned" whenever that table is empty, which it always is on a fresh
# bootstrap, since nothing has added a comic yet. There's no Homepage config
# to skip that call. Mylar's own addComic API requires a real Comic Vine
# lookup (network access, a real series ID), which doesn't fit a synthetic,
# zero-legal-risk placeholder, so this inserts one directly into mylar.db
# instead, following this project's stop-edit-start convention for a
# running app's database. Status stays "Paused" so Mylar never actually
# searches or downloads anything for it.
#
# The restart below has to be waited out, not just fired. Mylar's own
# unpatched mylar/__init__.py runs a synchronous, timeout-less SABnzbd
# connectivity check (sabnzbd.py's sab_versioncheck, which calls
# webserve.py's SABtest) on its main thread, before it ever calls
# webstart.initialize() to open its HTTPS port. Confirmed live: when that
# connect attempt does not fail fast, Mylar's own log shows the SABtest
# warning landing well over a minute after the "Remapping the sorting"
# line that precedes it, and nothing answers on MYLAR_HTTPS_PORT until
# after that. This function's own restart is the last synchronous step of
# bootstrap, immediately before the test suite starts, so without a wait
# here, Homepage's Mylar widget test starts its own, much shorter, retry
# budget on a container whose webserver has not opened its port yet, and
# reports a 500 (issue #130). Every other widget's backing container had
# that same startup delay behind it long before the test suite ever ran.
#
# The count is read while Mylar runs, so from a copy (scripts/live_db.py).
mylar_comic_count() {
  python3 - <<PYEOF
import sys
sys.path.insert(0, "scripts")
from live_db import live_db
with live_db('$MYLAR_DB') as conn:
    print(conn.execute("SELECT COUNT(*) FROM comics").fetchone()[0])
PYEOF
}

ensure_mylar_placeholder_comic() {
  if ! podman container exists "$(cname mylar)" 2>/dev/null; then
    echo "[Mylar] Container doesn't exist, skipping."
    return 0
  fi
  local count
  count=$(mylar_comic_count)
  if [[ "$count" -gt 0 ]]; then
    echo "[Mylar] Already has comics, skipping placeholder."
    return 0
  fi

  echo "[Mylar] Adding a placeholder comic so its Homepage widget has data..."
  stop_container mylar
  host_writable_db "$MYLAR_DB"
  python3 - <<PYEOF
import sqlite3
from datetime import date

conn = sqlite3.connect('$MYLAR_DB')
conn.execute(
    "INSERT INTO comics (ComicID, ComicName, ComicYear, DateAdded, Status, Have, Total, ComicPublisher) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    (
        "0000000",
        "Example Series (placeholder, not a real comic)",
        str(date.today().year),
        str(date.today()),
        "Paused",
        0,
        0,
        "wire-connections.sh placeholder",
    ),
)
conn.commit()
conn.close()
PYEOF
  podman start "$(cname mylar)" >/dev/null
  # Same status codes the container's own healthcheck accepts (see the
  # mylar service's healthcheck in docker-compose-servarr.yml), so "ready"
  # here means the same thing it means everywhere else in this stack, and
  # a 401 (WebUI auth enabled) does not read as unready the way plain
  # curl --fail would treat it. 420s, not the healthcheck's own shorter
  # window: confirmed live, mylar.SABtest makes two of those timeout-less
  # connection attempts back to back on startup (an HTTPS one, then an
  # HTTP fallback once the first fails), each taking a full OS connect
  # timeout on its own, well over two minutes apiece, so the pair alone
  # can burn upward of four and a half minutes before Mylar ever calls
  # webstart.initialize() to open its HTTPS port. --max-time bounds each
  # attempt on its own: this probe is checking for exactly the kind of
  # connection that never completes, so an unbounded curl could block past
  # the 420s budget below instead of retrying within it.
  # `timeout 15`, not just curl's own --max-time 10, wraps the whole
  # `podman exec`: --max-time only bounds curl itself once it starts, and
  # podman exec establishing that connection is a step this probe cannot
  # otherwise put a bound on.
  mylar_answering() {
    local status
    status=$(timeout 15 podman exec "$(cname mylar)" curl -sk --max-time 10 -o /dev/null -w '%{http_code}' "https://127.0.0.1:${MYLAR_HTTPS_PORT}/mylar/") || return 1
    [[ "$status" == "200" || "$status" == "303" || "$status" == "401" ]]
  }
  # A hand rolled wait rather than the shared `retry` above: that helper
  # counts only its own 5s sleeps toward the timeout, not the time an
  # attempt itself takes, which is fine for the rest of this file's
  # sub-second checks but not here, where a single attempt is deliberately
  # allowed to take up to 10s. Counting elapsed wall clock time instead
  # keeps the 420s figure in the comment above an actual bound rather than
  # a lower one.
  local start=$SECONDS elapsed
  until mylar_answering; do
    elapsed=$((SECONDS - start))
    if ((elapsed >= 420)); then
      echo "[Mylar] WARNING: did not answer within 420s of restarting; its Homepage widget may still fail."
      break
    fi
    sleep 5
    elapsed=$((SECONDS - start))
    if ((elapsed % 30 < 5)); then
      echo "[Mylar] ...still waiting (${elapsed}s/420s)"
    fi
  done
  echo "[Mylar] Done."
}

# Mylar and LazyLibrarian read their qBittorrent and SABnzbd addresses from
# config.ini, and both config.ini.example files ship .env.example's
# GLUETUN_SERVICES_IP (172.28.0.10). A checkout whose services subnet
# differs, .env.tests' 172.25.0.0/24 for one, otherwise leaves both apps
# pointed at an address nothing answers on. Mylar pays for that on every
# start, not only when it downloads: the startup SABnzbd check described
# above connects with no timeout, twice, and a connection to an address on
# none of its networks leaves through its default route and is never
# answered. Measured on ubuntu-26.04 runners: about 135s per attempt, so
# Mylar answered 270s after each restart and password rotation's 180s
# validation failed (#379). This is the correction ensure_qbittorrent_client
# gives the arr apps when GLUETUN_SERVICES_IP moves, applied to the flat
# file. Only keys the file already has are compared, and nothing restarts
# when they all match. A running app is stopped for the edit and started
# again, since both write their config back on shutdown and would put the
# old address back; a stopped one is only edited.
# Args: service display_name ini key=value...
ensure_ini_client_addresses() {
  local service="$1" display_name="$2" ini="$3"
  shift 3
  [[ -f "$ini" ]] || return 0
  local pair key value current stale=()
  for pair in "$@"; do
    key="${pair%%=*}" value="${pair#*=}"
    grep -q "^${key} = " "$ini" || continue
    current=$(awk -v key="$key" '$1 == key && $2 == "=" { print $3; exit }' "$ini")
    [[ "$current" == "$value" ]] || stale+=("$pair")
  done
  if [[ ${#stale[@]} -eq 0 ]]; then
    echo "[${display_name}] Download client addresses already match GLUETUN_SERVICES_IP, skipping."
    return 0
  fi

  echo "[${display_name}] Download client addresses stale, correcting to ${GLUETUN_SERVICES_IP}..."
  local running=false
  if podman container inspect -f '{{.State.Running}}' "$(cname "$service")" 2>/dev/null | grep -q '^true$'; then
    running=true
    stop_container "$service"
  fi
  # A failed edit still restarts the app, then fails the step.
  local status=0
  for pair in "${stale[@]}"; do
    key="${pair%%=*}" value="${pair#*=}"
    sed -i "s|^${key} = .*|${key} = ${value}|" "$ini" || {
      status=$?
      break
    }
    echo "[${display_name}]   ${key} = ${value}"
  done
  if [[ "$running" == true ]]; then
    podman start "$(cname "$service")" >/dev/null
  fi
  if [[ "$status" -ne 0 ]]; then
    echo "[${display_name}] WARNING: could not edit ${ini} (exit ${status})."
    return 1
  fi
  echo "[${display_name}] Updated."
}

# LazyLibrarian's settings that config.ini is seeded with once, and that a
# deployment seeded before they changed gets here. A running LazyLibrarian is
# stopped for the edit and started again, once for all of them, like
# ensure_ini_client_addresses, since it writes its config back on shutdown.
#
# - audiobook_type (#547): before it snatches a release LazyLibrarian compares
#   the torrent's file list with it, and turns down one whose files are all of
#   a type the list lacks ("has no AudioBook files (m4a)"), so that book stays
#   Wanted. These are the formats audiobook releases come in that
#   Audiobookshelf, which reads data/media/audiobooks, plays.
# - download_dir (#554): the folders its post-processing looks in, so the ones
#   qBittorrent's lazylibrarian category and SABnzbd's ebooks category finish
#   in, beside its own direct downloads.
# - ebook_dir (#554): with the Calibre import on, LazyLibrarian looks for the
#   imported book under it, so it is the Calibre library; under the old
#   default, every import reached Calibre and was then marked Failed.
#
# The lists gain what they lack, appended after what they have, and lose
# nothing; a key the file does not have is left to LazyLibrarian, except
# audiobook_type, which is added under [GENERAL]. ebook_dir only moves while it
# is still the old default and the Calibre import is on.
readonly LAZYLIBRARIAN_AUDIOBOOK_TYPES=(m4b m4a mp3 flac opus ogg aac)
readonly LAZYLIBRARIAN_DOWNLOAD_DIRS=(/data/downloads /data/torrents/ebooks /data/usenet/complete/ebooks)

# Reads or rewrites those settings in config.ini's [GENERAL] section, the only
# one LazyLibrarian reads them from, with the same ConfigParser LazyLibrarian
# reads and writes the file with, so its rules for case, delimiters,
# indentation and continuation lines apply here too. `check` prints one line
# per setting that would change, and `write` changes them and prints each
# resulting `key = value` line. Like LazyLibrarian's own save on shutdown,
# `write` writes the whole file back in ConfigParser's layout. Both exit 3,
# and change nothing, when the file has no [GENERAL] section.
# Args: check|write ini audiobook_types download_dirs (each space separated)
lazylibrarian_settings() {
  python3 - "$@" <<'PYEOF'
import configparser
import os
import sys
import tempfile

mode, path = sys.argv[1], sys.argv[2]
types, dirs = sys.argv[3].split(), sys.argv[4].split()
OLD_EBOOK_DIR, CALIBRE_LIBRARY = "/data/media/ebooks", "/data/media/calibre-library"
config = configparser.ConfigParser(interpolation=None)
try:
    with open(path, encoding="utf-8") as handle:
        config.read_file(handle)
except configparser.MissingSectionHeaderError:
    sys.exit(3)
if not config.has_section("GENERAL"):
    sys.exit(3)


def merged(key, wanted, lower, separator):
    current = config.get("GENERAL", key, fallback="")
    have = [v.strip().lower() if lower else v.strip() for v in current.split(",") if v.strip()]
    missing = [v for v in wanted if v not in have]
    return missing, separator.join(have + missing)


changes = {}
missing, value = merged("audiobook_type", types, True, ", ")
if missing:
    changes["audiobook_type"] = (f"audiobook types {' '.join(missing)}", value)
if config.has_option("GENERAL", "download_dir"):
    # LazyLibrarian splits this one on bare commas, so none get spaces.
    missing, value = merged("download_dir", dirs, False, ",")
    if missing:
        changes["download_dir"] = (f"download folders {' '.join(missing)}", value)
calibre_import = config.get("CALIBRE", "imp_calibre_ebook", fallback="").strip().lower()
if config.get("GENERAL", "ebook_dir", fallback="").strip() == OLD_EBOOK_DIR and calibre_import in (
    "1",
    "true",
    "yes",
    "on",
):
    changes["ebook_dir"] = (f"ebook folder {CALIBRE_LIBRARY}", CALIBRE_LIBRARY)
if mode == "check":
    for what, _ in changes.values():
        print(what)
    sys.exit(0)
for key, (_, value) in changes.items():
    config.set("GENERAL", key, value)
# Written beside the file and moved over it, so a failed write leaves the
# original whole.
with tempfile.NamedTemporaryFile(
    "w", encoding="utf-8", dir=os.path.dirname(path) or ".", prefix=".config.ini.", delete=False
) as handle:
    temp = handle.name
try:
    with open(temp, "w", encoding="utf-8") as handle:
        config.write(handle)
    os.chmod(temp, os.stat(path).st_mode & 0o7777)
    os.replace(temp, path)
except BaseException:
    os.unlink(temp)
    raise
for key, (_, value) in changes.items():
    print(f"{key} = {value}")
PYEOF
}

# LazyLibrarian's custom notifier, pointed at the script compose mounts
# (scripts/lazylibrarian-audiobookshelf.py), so an audiobook it adds is
# scanned into Audiobookshelf at once rather than at the next scan (#549).
# Set up once (seed_once): turned off by hand, it stays off.
# cspell:words ondownload getboolean
readonly LAZYLIBRARIAN_NOTIFIER="/scripts/lazylibrarian-audiobookshelf.py"

# Reads or writes [Custom] in config.ini with ConfigParser, as
# lazylibrarian_settings does [GENERAL]. `check` exits 0 when the notifier
# is already this script and on, 5 when it can be set, 4 when the custom
# notifier runs another script (left alone), 3 when the file has no
# sections yet. `write` sets use_custom, custom_notify_ondownload and
# custom_script, writing the file whole.
# Args: check|write ini script
lazylibrarian_notifier() {
  python3 - "$@" <<'PYEOF'
import configparser
import os
import sys
import tempfile

mode, path, script = sys.argv[1], sys.argv[2], sys.argv[3]
config = configparser.ConfigParser(interpolation=None)
try:
    with open(path, encoding="utf-8") as handle:
        config.read_file(handle)
except configparser.MissingSectionHeaderError:
    sys.exit(3)
if not config.has_section("GENERAL"):
    sys.exit(3)
current = config.get("Custom", "custom_script", fallback="").strip()
# getboolean, as LazyLibrarian reads them: a value it cannot read fails here.
on = config.getboolean("Custom", "use_custom", fallback=False)
notify = config.getboolean("Custom", "custom_notify_ondownload", fallback=False)
if current and current != script:
    sys.exit(4)
if mode == "check":
    sys.exit(0 if current == script and on and notify else 5)
if not config.has_section("Custom"):
    config.add_section("Custom")
config.set("Custom", "use_custom", "1")
config.set("Custom", "custom_notify_ondownload", "1")
config.set("Custom", "custom_script", script)
with tempfile.NamedTemporaryFile(
    "w", encoding="utf-8", dir=os.path.dirname(path) or ".", prefix=".config.ini.", delete=False
) as handle:
    temp = handle.name
try:
    with open(temp, "w", encoding="utf-8") as handle:
        config.write(handle)
    os.chmod(temp, os.stat(path).st_mode & 0o7777)
    os.replace(temp, path)
except BaseException:
    os.unlink(temp)
    raise
PYEOF
}

# Points LazyLibrarian's custom notifier at the script; run through
# seed_once, so it returns 0 only once the notifier is set (or found set).
ensure_lazylibrarian_notifier() {
  local ini="$LAZYLIBRARIAN_INI" status=0
  lazylibrarian_notifier check "$ini" "$LAZYLIBRARIAN_NOTIFIER" || status=$?
  # 0: set meanwhile. 4: another script, left as it is and not recorded, so
  # the notifier is set up once that one is cleared.
  case "$status" in
  4)
    echo "[LazyLibrarian] Its custom notifier runs another script, so the Audiobookshelf one is not set; it stays as it is."
    return 1
    ;;
  3)
    echo "[LazyLibrarian] config.ini has no settings yet, so its Audiobookshelf notifier waits for the next run."
    return 1
    ;;
  0 | 5)
    [[ "$status" -ne 0 ]] || return 0
    echo "[LazyLibrarian] Pointing its custom notifier at Audiobookshelf..."
    ;;
  *)
    echo "[LazyLibrarian] WARNING: could not read its notifier settings (exit ${status})."
    return 1
    ;;
  esac
  # Each step checked by hand: seed_once runs this under `||`, where
  # errexit is off. A LazyLibrarian that would not stop would write its own
  # config over the edit on shutdown, so nothing is written then.
  local running=false
  if podman container inspect -f '{{.State.Running}}' "$(cname lazylibrarian)" 2>/dev/null | grep -q '^true$'; then
    running=true
    if ! stop_container lazylibrarian; then
      echo "[LazyLibrarian] WARNING: could not stop it, so its notifier is not set."
      return 1
    fi
  fi
  status=0
  lazylibrarian_notifier write "$ini" "$LAZYLIBRARIAN_NOTIFIER" || status=$?
  if [[ "$running" == true ]] && ! podman start "$(cname lazylibrarian)" >/dev/null; then
    echo "[LazyLibrarian] WARNING: could not start it again after editing its notifier settings; make start starts it."
    return 1
  fi
  if [[ "$status" -ne 0 ]]; then
    echo "[LazyLibrarian] WARNING: could not write its notifier settings (exit ${status})."
    return 1
  fi
}

# Only with both apps there: with no Audiobookshelf, nothing to tell. One
# already set is recorded without a word, so a later run neither sets it up
# again once turned off nor says so on every run.
readonly LAZYLIBRARIAN_NOTIFIER_KEY="lazylibrarian.notifier.audiobookshelf"
wire_lazylibrarian_notifier() {
  [[ -f "$LAZYLIBRARIAN_INI" ]] || return 0
  # A container left behind after the profile was turned off counts as off.
  [[ "$(env_value AUDIOBOOKSHELF_PROFILE)" != disabled ]] || return 0
  podman container exists "$(cname audiobookshelf)" 2>/dev/null || return 0
  if lazylibrarian_notifier check "$LAZYLIBRARIAN_INI" "$LAZYLIBRARIAN_NOTIFIER" 2>/dev/null; then
    [[ "$SEEDED_DEFAULTS_UNKNOWN" -ne 0 ]] || seeded "$LAZYLIBRARIAN_NOTIFIER_KEY" ||
      record_seeded "$LAZYLIBRARIAN_NOTIFIER_KEY" ||
      echo "[LazyLibrarian] WARNING: could not record ${LAZYLIBRARIAN_NOTIFIER_KEY} in ${SEEDED_DEFAULTS_FILE}; if the notifier is turned off, the next run may set it up again."
    return 0
  fi
  # With only the placeholder key (one never made, the root password
  # rotated first), the notifier would be refused: it waits for a real key.
  if ! audiobookshelf_key >/dev/null; then
    echo "[LazyLibrarian] Audiobookshelf has no API key yet, so its notifier waits for one."
    return 0
  fi
  # A container made before the script was mounted (make start keeps
  # existing ones) would run a notifier it cannot find: it waits until the
  # container is made again.
  if podman container exists "$(cname lazylibrarian)" 2>/dev/null &&
    ! podman container inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' "$(cname lazylibrarian)" 2>/dev/null |
    grep -qw -- "$LAZYLIBRARIAN_NOTIFIER"; then
    echo "[LazyLibrarian] Its container has no ${LAZYLIBRARIAN_NOTIFIER} yet, so its Audiobookshelf notifier waits until the container is made again (make update)."
    return 0
  fi
  seed_once "[LazyLibrarian]" "$LAZYLIBRARIAN_NOTIFIER_KEY" ensure_lazylibrarian_notifier || true
}

ensure_lazylibrarian_settings() {
  local ini="$LAZYLIBRARIAN_INI"
  [[ -f "$ini" ]] || return 0
  local pending status=0
  pending=$(lazylibrarian_settings check "$ini" "${LAZYLIBRARIAN_AUDIOBOOK_TYPES[*]}" "${LAZYLIBRARIAN_DOWNLOAD_DIRS[*]}") || status=$?
  if [[ "$status" -eq 3 ]]; then
    echo "[LazyLibrarian] config.ini has no [GENERAL] section yet, leaving its settings to LazyLibrarian."
    return 0
  elif [[ "$status" -ne 0 ]]; then
    echo "[LazyLibrarian] WARNING: could not read its settings (exit ${status})."
    return 1
  fi
  if [[ -z "$pending" ]]; then
    echo "[LazyLibrarian] Audiobook types, download folders and ebook folder already set, skipping."
    return 0
  fi

  local item
  while IFS= read -r item; do
    echo "[LazyLibrarian] Adding ${item}..."
  done <<<"$pending"
  local running=false lines
  if podman container inspect -f '{{.State.Running}}' "$(cname lazylibrarian)" 2>/dev/null | grep -q '^true$'; then
    running=true
    stop_container lazylibrarian
  fi
  # Read again once it is stopped: LazyLibrarian rewrites the file on
  # shutdown. A failed edit still restarts it, then fails the step.
  status=0
  lines=$(lazylibrarian_settings write "$ini" "${LAZYLIBRARIAN_AUDIOBOOK_TYPES[*]}" "${LAZYLIBRARIAN_DOWNLOAD_DIRS[*]}") || status=$?
  if [[ "$running" == true ]]; then
    podman start "$(cname lazylibrarian)" >/dev/null
  fi
  if [[ "$status" -ne 0 ]]; then
    echo "[LazyLibrarian] WARNING: could not write its settings (exit ${status})."
    return 1
  fi
  while IFS= read -r item; do
    echo "[LazyLibrarian]   ${item}"
  done <<<"$lines"
}

# ---------------------------------------------------------------------------
# Arr app host prerequisites
#
# Two things block every download client POST below until they're in place,
# and both live in config/host rather than config.xml (config.xml only holds
# the small set of bootstrap settings the app needs before its database is
# available):
#   - CertificateValidation defaults to "enabled", which rejects this stack's
#     self-signed cert on qBittorrent/SABnzbd's internal addresses.
#   - AuthenticationMethod=Forms requires a non-empty username/password
#     before config/host accepts ANY update, including one that only touches
#     CertificateValidation (FluentValidation validates the whole object).
#     Nothing else in this stack creates that initial WebUI login, so it's
#     done here using the same per-app placeholder credential (username =
#     password = app name) the README's login table already documents.
# ---------------------------------------------------------------------------

# Args: app_name container scheme port api_ver api_key
ensure_arr_host_prereqs() {
  local app_name="$1" container="$2" scheme="$3" port="$4" api_ver="$5" api_key="$6"
  local base_url="${scheme}://127.0.0.1:${port}/${app_name}/api/${api_ver}/config/host"

  # Done means both halves are in place, not just a username. Whisparr 3.6
  # creates its own login on first start ('whisparr', with a random password it
  # logs once), so a username alone no longer says this ran. This step always
  # sets the two together, so certificateValidation still at its default means
  # it never has, whatever login the app made for itself.
  local current username validation
  current=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "$base_url")
  username=$(echo "$current" | jq -r '.username')
  validation=$(echo "$current" | jq -r '.certificateValidation')
  if [[ "$username" != "" && "$validation" == "disabledForLocalAddresses" ]]; then
    echo "[$app_name] WebUI login already set up, skipping."
    return 0
  fi

  echo "[$app_name] Setting up initial WebUI login and relaxing certificate validation for internal addresses..."
  local id updated
  id=$(echo "$current" | jq -r '.id')
  updated=$(echo "$current" | jq --arg cred "$app_name" '.username = $cred | .password = $cred | .passwordConfirmation = $cred | .certificateValidation = "disabledForLocalAddresses"')

  container_curl "$container" -sk --fail -X PUT \
    -H "X-Api-Key: ${api_key}" -H "Content-Type: application/json" \
    -d "$updated" "${base_url}/${id}" >/dev/null # pragma: allowlist secret
  echo "[$app_name] Done."
}

# ---------------------------------------------------------------------------
# Download clients (Sonarr/Radarr/Lidarr/Whisparr -> qBittorrent/SABnzbd)
#
# Rather than hand-building the fields array, this fetches the app's own
# /downloadclient/schema for the implementation, which already carries every
# field at its sensible default, and only overrides the handful of fields
# that are actually connection-specific. The category is always passed
# explicitly rather than trusted from either implementation's schema
# default: qBittorrent's own categories.json uses each app's bare name
# (radarr, sonarr, ...), but e.g. Sonarr's own qBittorrent schema defaults
# tvCategory to "tv-sonarr" instead of "sonarr": qBittorrent doesn't
# validate the category on creation, it just silently auto-creates an empty
# one, which would silently break the pre-configured save-path layout.
# SABnzbd's genre-based categories (tv, movies, ebooks, ...) are unrelated
# to qBittorrent's app-named ones, so each caller passes both explicitly.
# ---------------------------------------------------------------------------

# The jq programs the download client, Jellyfin connection and Prowlarr
# application payloads are built with. Each is a quoted here document in a
# function of its own rather than a multi line quoted argument, which kcov
# would count as shell lines that never run.

# Points an existing download client's host, port and useSsl fields at new
# values. The three move together: a port changed on its own can leave TLS
# on against a plain port, which the app's save time test rejects (#300).
client_address_jq() {
  cat <<'JQ'
.fields |= map(
  if .name == "host" then .value = $host
  elif .name == "port" then .value = ($port | tonumber)
  elif .name == "useSsl" then .value = $ssl
  else . end)
JQ
}

qbittorrent_client_jq() {
  cat <<'JQ'
.name = "QBittorrent" | .enable = true |
.fields |= map(
  if .name == "host" then .value = $host
  elif .name == "port" then .value = ($port | tonumber)
  elif .name == "useSsl" then .value = true
  elif .name == "username" then .value = $username
  elif .name == "password" then .value = $password
  elif (.name | test("Category$")) and ((.name | test("Imported")) | not) then .value = $category
  else . end)
JQ
}

sabnzbd_client_jq() {
  cat <<'JQ'
.name = "SABnzbd" | .enable = true |
.fields |= map(
  if .name == "host" then .value = $host
  elif .name == "port" then .value = ($port | tonumber)
  elif .name == "useSsl" then .value = false
  elif .name == "urlBase" then .value = $urlBase
  elif .name == "apiKey" then .value = $apiKey
  elif (.name | test("Category$")) and ((.name | test("Imported")) | not) then .value = $category
  else . end)
JQ
}

# Args: app_name container scheme port api_ver api_key category
ensure_qbittorrent_client() {
  local app_name="$1" container="$2" scheme="$3" port="$4" api_ver="$5" api_key="$6" category="$7"
  local base_url="${scheme}://127.0.0.1:${port}/${app_name}/api/${api_ver}/downloadclient"

  local existing
  existing=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "$base_url" | jq 'map(select(.implementation == "QBittorrent")) | first')
  if [[ -n "$existing" && "$existing" != "null" ]]; then
    # Found is not the same as correct: the host, and the port since it is
    # set from config at creation the same way, can drift out from under an
    # already wired client whenever GLUETUN_SERVICES_IP changes, for example
    # a subnet change or a second checkout whose gateway differs (issue
    # #112). Reconciling only when a stored value differs, rather than
    # unconditionally, keeps a rerun quiet when nothing changed. The update
    # payload is built from $existing itself, not the schema used for
    # creation, so username and password stay exactly what the client
    # already has instead of being read from files and resupplied here.
    # qBittorrent's WebUI serves TLS only, so useSsl is part of the address
    # and is corrected with it (#300).
    local existing_host existing_port existing_ssl
    existing_host=$(jq -r '.fields[] | select(.name == "host") | .value' <<<"$existing")
    existing_port=$(jq -r '.fields[] | select(.name == "port") | .value' <<<"$existing")
    existing_ssl=$(jq 'any(.fields[]; .name == "useSsl" and .value == true)' <<<"$existing")
    if [[ "$existing_host" == "$GLUETUN_SERVICES_IP" && "$existing_port" == "$QBITTORRENT_HTTPS_PORT" && "$existing_ssl" == true ]]; then
      echo "[$app_name] qBittorrent download client already exists, skipping."
      return 0
    fi

    local id payload
    id=$(jq -r '.id' <<<"$existing")
    echo "[$app_name] qBittorrent download client stale (${existing_host}:${existing_port}, useSsl ${existing_ssl}), correcting to ${GLUETUN_SERVICES_IP}:${QBITTORRENT_HTTPS_PORT}, useSsl true..."
    payload=$(jq --arg host "$GLUETUN_SERVICES_IP" --arg port "$QBITTORRENT_HTTPS_PORT" --argjson ssl true "$(client_address_jq)" <<<"$existing")

    local response
    if ! response=$(send_arr_connection "$container" PUT "${base_url}/${id}" "$api_key" "$payload"); then
      echo "[$app_name] WARNING: failed to update qBittorrent download client: ${response:0:300}"
      return 1
    fi
    echo "[$app_name] Updated."
    return 0
  fi

  local username password
  username=$(cat "$QBITTORRENT_USERNAME_FILE")
  password=$(cat "$QBITTORRENT_PASSWORD_FILE")
  echo "[$app_name] Creating qBittorrent download client..."
  local schema
  schema=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "${base_url}/schema" | jq 'map(select(.implementation == "QBittorrent")) | first')

  local payload
  payload=$(echo "$schema" | jq --arg host "$GLUETUN_SERVICES_IP" --arg port "$QBITTORRENT_HTTPS_PORT" --arg username "$username" --arg password "$password" --arg category "$category" "$(qbittorrent_client_jq)")

  # Caught explicitly rather than left to this script's set -e: a caller
  # that isolates a failure here with `cmd || warn` does not actually
  # protect the commands *inside* this function (a documented bash errexit
  # gotcha: set -e stops applying to everything on the left of a && / || /
  # if, including nested subshells), so an unhandled failure here would
  # otherwise fall through to the unconditional "Created." line below
  # despite nothing having been created.
  local response
  if ! response=$(send_arr_connection "$container" POST "$base_url" "$api_key" "$payload"); then # pragma: allowlist secret
    echo "[$app_name] WARNING: failed to create qBittorrent download client: ${response:0:300}"
    return 1
  fi
  echo "[$app_name] Created."
}

# qBittorrent's WebUI is reached through nginx, which connects from its fixed
# services address. With reverse proxy support off, qBittorrent sees every
# browser as nginx: its five failed logins ban (WebUI\BanDuration) lands on
# nginx's address and locks everyone out for an hour, and its own log names
# nginx as the client of every request. Turning support on with nginx as the
# only trusted proxy makes it read the real client from X-Forwarded-For, and
# from nobody else. Set through the live API rather than qBittorrent.conf,
# which qBittorrent rewrites on shutdown, and from .env rather than the
# .example, whose addresses are fixed at seed time (#121).
# Args: base_url jar preferences
ensure_qbittorrent_reverse_proxy() {
  local base_url="$1" jar="$2" preferences="$3"
  if echo "$preferences" | jq -e --arg ip "$NGINX_SERVICES_IP" \
    '.web_ui_reverse_proxy_enabled == true and .web_ui_reverse_proxies_list == $ip' >/dev/null; then
    echo "[qBittorrent] Already trusts only nginx (${NGINX_SERVICES_IP}) as its reverse proxy, skipping."
    return 0
  fi
  echo "[qBittorrent] Trusting only nginx (${NGINX_SERVICES_IP}) as its reverse proxy..."
  if ! container_curl qbittorrent -sk --fail -b "$jar" -o /dev/null \
    --data-urlencode "json={\"web_ui_reverse_proxy_enabled\":true,\"web_ui_reverse_proxies_list\":\"${NGINX_SERVICES_IP}\"}" \
    "${base_url}/app/setPreferences"; then
    echo "[qBittorrent] WARNING: setPreferences failed, so reverse proxy trust was not applied."
    return 1
  fi
  echo "[qBittorrent] Done."
}

# qBittorrent's default file log is a month of 65 KB files, about 450 of them
# (#669). The seed qBittorrent.conf.example keeps the month in 1 MB files,
# about 32 for the same space; an existing install is given the same here,
# but only while it still has qBittorrent's defaults, backups and deleting
# old logs included, so a retention chosen by hand is kept (one that keeps
# no backups, or never deletes them, as well). The month stays because Loki,
# which would hold the rest, is
# off by default. The API gives the size in KiB. Set through the live API, as
# ensure_qbittorrent_reverse_proxy says.
# Args: base_url jar preferences
ensure_qbittorrent_log_retention() {
  local base_url="$1" jar="$2" preferences="$3"
  if jq -e '.file_log_backup_enabled == true and .file_log_delete_old == true and .file_log_age == 1 and .file_log_age_type == 1 and .file_log_max_size == 1024' <<<"$preferences" >/dev/null; then
    echo "[qBittorrent] Already keeps its log in 1 MB files, skipping."
    return 0
  elif ! jq -e '.file_log_backup_enabled == true and .file_log_delete_old == true and .file_log_age == 1 and .file_log_age_type == 1 and .file_log_max_size == 65' <<<"$preferences" >/dev/null; then
    echo "[qBittorrent] Log retention was set by hand, skipping."
    return 0
  fi
  echo "[qBittorrent] Keeping its month of log in 1 MB files, not 65 KB ones..."
  if ! container_curl qbittorrent -sk --fail -b "$jar" -o /dev/null \
    --data-urlencode 'json={"file_log_max_size":1024}' \
    "${base_url}/app/setPreferences"; then
    echo "[qBittorrent] WARNING: setPreferences failed, so log retention was not set."
    return 1
  fi
  echo "[qBittorrent] Done."
}

# Mylar never removes the torrents it grabs, with any client (it copies or
# hardlinks the comic into data/media/comics), so with qBittorrent's default
# Stop action they would sit in qBittorrent and in data/torrents/comics for
# ever (#550). The mylar category removes them with their files at the share
# limit instead; its ratio and seeding time stay on the global ones. The seed
# categories.json sets this, and categories.json is seeded once, so an
# existing category is given it here, but only while its action is still
# Default: an action chosen by hand is kept. qBittorrent before 5.3 reports no
# share limits for a category, and is left as it is.
# Args: base_url jar
ensure_qbittorrent_mylar_share_action() {
  local base_url="$1" jar="$2" categories action
  if ! categories=$(container_curl qbittorrent -sk --fail -b "$jar" "${base_url}/torrents/categories") ||
    ! action=$(jq -er "$(mylar_share_action_jq)" <<<"$categories" 2>/dev/null); then
    echo "[qBittorrent] WARNING: could not read its categories, so the mylar share limit action was not checked."
    return 1
  fi
  if [[ "$action" == none ]]; then
    echo "[qBittorrent] No mylar category, skipping its share limit action."
    return 0
  elif [[ "$action" == unsupported ]]; then
    echo "[qBittorrent] This qBittorrent sets no share limits per category, skipping mylar's."
    return 0
  elif [[ "$action" != Default ]]; then
    echo "[qBittorrent] The mylar category already acts at its share limit (${action}), skipping."
    return 0
  fi
  # Before 5.3, editCategory rebuilds the category from the fields it is
  # sent, resetting the rest (download path, limits), and ignores
  # shareLimitAction, so it is not sent there at all.
  local version major minor
  if ! version=$(container_curl qbittorrent -sk --fail -b "$jar" "${base_url}/app/version"); then
    echo "[qBittorrent] WARNING: could not read its version, so mylar's share limit action was not set."
    return 1
  fi
  IFS=. read -r major minor _ <<<"${version#v}"
  if [[ ! "$major" =~ ^[0-9]+$ || ! "$minor" =~ ^[0-9]+$ ]] || ((major < 5 || (major == 5 && minor < 3))); then
    echo "[qBittorrent] ${version} cannot set a category's share limit action through its API; mylar's stays Default until qBittorrent is 5.3 or later."
    return 0
  fi
  echo "[qBittorrent] Removing mylar's torrents with their files at the share limit..."
  if ! container_curl qbittorrent -sk --fail -b "$jar" -o /dev/null \
    --data-urlencode "category=mylar" --data-urlencode "shareLimitAction=RemoveWithContent" \
    "${base_url}/torrents/editCategory"; then
    echo "[qBittorrent] WARNING: editCategory failed, so mylar's share limit action was not set."
    return 1
  fi
  # Read back, so a silently ignored edit is not reported as done.
  if ! categories=$(container_curl qbittorrent -sk --fail -b "$jar" "${base_url}/torrents/categories"); then
    echo "[qBittorrent] WARNING: could not read its categories back, so mylar's share limit action is unconfirmed."
    return 1
  fi
  if [[ "$(jq -er "$(mylar_share_action_jq)" <<<"$categories" 2>/dev/null)" != RemoveWithContent ]]; then
    echo "[qBittorrent] WARNING: qBittorrent accepted the edit but mylar's share limit action is still not RemoveWithContent."
    return 1
  fi
  echo "[qBittorrent] Done."
}

# The mylar category's share limit action: "none" without the category and
# "unsupported" when qBittorrent reports no action for it.
mylar_share_action_jq() {
  cat <<'JQ'
if has("mylar") then (.mylar.share_limit_action // "unsupported") else "none" end
JQ
}

# Logs in, reads qBittorrent's preferences, sets reverse proxy trust, log
# retention and mylar's share limit action.
wire_qbittorrent() {
  if ! podman container exists "$(cname qbittorrent)" 2>/dev/null; then
    echo "[qBittorrent] Container doesn't exist, skipping."
    return 0
  fi

  local base_url="https://${GLUETUN_SERVICES_IP}:${QBITTORRENT_HTTPS_PORT}/api/v2"
  # Per run: two wiring runs at once would otherwise share, and remove, one jar.
  local jar="/tmp/qbt_wire_cookies.${BASHPID}.txt"
  local username password preferences status=0
  username=$(<"$QBITTORRENT_USERNAME_FILE")
  password=$(<"$QBITTORRENT_PASSWORD_FILE")
  if ! retry 120 "[qBittorrent]" container_curl qbittorrent -sk --fail -c "$jar" -o /dev/null \
    --data-urlencode "username=${username}" --data-urlencode "password=${password}" "${base_url}/auth/login"; then
    echo "[qBittorrent] Not reachable, skipping reverse proxy trust, log retention and mylar's share limit action."
    return 0
  fi

  # A refused login still answers 200 (see rotate-passwords.sh), so the
  # session is proven by this read succeeding, not by the login's status.
  # Reverse proxy trust needs nginx's address; the rest does not.
  if ! preferences=$(container_curl qbittorrent -sk --fail -b "$jar" "${base_url}/app/preferences"); then
    echo "[qBittorrent] WARNING: could not read its preferences, so reverse proxy trust and log retention were not checked."
    status=1
  else
    if [[ -z "$NGINX_SERVICES_IP" ]]; then
      echo "[qBittorrent] NGINX_SERVICES_IP is not set, skipping reverse proxy trust."
    elif ! ensure_qbittorrent_reverse_proxy "$base_url" "$jar" "$preferences"; then
      status=1
    fi
    ensure_qbittorrent_log_retention "$base_url" "$jar" "$preferences" || status=1
  fi
  ensure_qbittorrent_mylar_share_action "$base_url" "$jar" || status=1
  podman exec "$(cname qbittorrent)" rm -f "$jar"
  return "$status"
}

# Args: app_name container scheme port api_ver api_key category
ensure_sabnzbd_client() {
  local app_name="$1" container="$2" scheme="$3" port="$4" api_ver="$5" api_key="$6" category="$7"
  local base_url="${scheme}://127.0.0.1:${port}/${app_name}/api/${api_ver}/downloadclient"

  local existing
  existing=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "$base_url" | jq 'map(select(.implementation == "Sabnzbd")) | first')
  if [[ -n "$existing" && "$existing" != "null" ]]; then
    # See ensure_qbittorrent_client's matching comment: same drift, same
    # reasoning for reconciling conditionally and for basing the update
    # payload on $existing so its apiKey is preserved rather than reread and
    # resupplied.
    #
    # SABnzbd answers plain HTTP on SABNZBD_HTTP_PORT and TLS on
    # SABNZBD_HTTPS_PORT, so two addresses work: the HTTP port with useSsl
    # off, which is what a client created here gets, and the HTTPS port with
    # useSsl on. A client already on the second is kept there rather than
    # moved, and anything else goes to the first, with useSsl set alongside
    # the port so the update is never TLS against the plain port (#300).
    local existing_host existing_port existing_ssl want_port="$SABNZBD_HTTP_PORT" want_ssl=false
    existing_host=$(jq -r '.fields[] | select(.name == "host") | .value' <<<"$existing")
    existing_port=$(jq -r '.fields[] | select(.name == "port") | .value' <<<"$existing")
    existing_ssl=$(jq 'any(.fields[]; .name == "useSsl" and .value == true)' <<<"$existing")
    if [[ "$existing_port" == "$SABNZBD_HTTPS_PORT" && "$existing_ssl" == true ]]; then
      want_port="$SABNZBD_HTTPS_PORT" want_ssl=true
    fi
    if [[ "$existing_host" == "$GLUETUN_SERVICES_IP" && "$existing_port" == "$want_port" && "$existing_ssl" == "$want_ssl" ]]; then
      echo "[$app_name] SABnzbd download client already exists, skipping."
      return 0
    fi

    echo "[$app_name] SABnzbd download client stale (${existing_host}:${existing_port}, useSsl ${existing_ssl}), correcting to ${GLUETUN_SERVICES_IP}:${want_port}, useSsl ${want_ssl}..."
    local id payload
    id=$(jq -r '.id' <<<"$existing")
    payload=$(jq --arg host "$GLUETUN_SERVICES_IP" --arg port "$want_port" --argjson ssl "$want_ssl" "$(client_address_jq)" <<<"$existing")

    local response
    if ! response=$(send_arr_connection "$container" PUT "${base_url}/${id}" "$api_key" "$payload"); then # pragma: allowlist secret
      echo "[$app_name] WARNING: failed to update SABnzbd download client: ${response:0:300}"
      return 1
    fi
    echo "[$app_name] Updated."
    return 0
  fi

  local sab_api_key
  sab_api_key=$(cat "$SABNZBD_API_KEY_FILE")

  echo "[$app_name] Creating SABnzbd download client..."
  local schema
  schema=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "${base_url}/schema" | jq 'map(select(.implementation == "Sabnzbd")) | first')

  local payload
  payload=$(echo "$schema" | jq --arg host "$GLUETUN_SERVICES_IP" --arg port "$SABNZBD_HTTP_PORT" --arg urlBase "/sabnzbd" --arg apiKey "$sab_api_key" --arg category "$category" "$(sabnzbd_client_jq)")

  # See ensure_qbittorrent_client's matching comment: this is caught
  # explicitly, not left to set -e, since a caller-side `|| warn` cannot
  # protect commands inside this function from set -e's own exit-on-failure
  # semantics being suppressed for everything on the left of that ||.
  local response
  if ! response=$(send_arr_connection "$container" POST "$base_url" "$api_key" "$payload"); then # pragma: allowlist secret
    echo "[$app_name] WARNING: failed to create SABnzbd download client: ${response:0:300}"
    return 1
  fi
  echo "[$app_name] Created."
}

# A download client whose service is switched off (its profile `disabled`)
# is neither created nor rewritten (#656): the next run used to put back one
# deleted or disabled by hand, so each app kept reporting a client it cannot
# reach. An existing one is left as it is, for the operator to delete or
# disable once; removing it here would also hit a client added by hand for
# another instance. A profile missing from .env, or set to another compose
# profile name, counts as on.
# Args: profile_var
download_client_off() {
  local profile
  profile=$(env_value "$1" 2>/dev/null) || profile=enabled
  [[ "$profile" == disabled ]]
}

# ensure_qbittorrent_client or ensure_sabnzbd_client while the service's
# profile is on, nothing once it is off.
# Args: app_name container scheme port api_ver api_key category client
wire_download_client() {
  local client="$8"
  case "$client" in
  qbittorrent)
    if download_client_off QBITTORRENT_PROFILE; then
      echo "[$1] qBittorrent is switched off, so its download client is not wired."
    else
      ensure_qbittorrent_client "${@:1:7}"
    fi
    ;;
  sabnzbd)
    if download_client_off SABNZBD_PROFILE; then
      echo "[$1] SABnzbd is switched off, so its download client is not wired."
    else
      ensure_sabnzbd_client "${@:1:7}"
    fi
    ;;
  esac
}

# ---------------------------------------------------------------------------
# Arr app dispatch: host prereqs plus both download clients for one app.
# curl's -k is harmless against a plain http:// URL (Sonarr's own scheme),
# so every caller can pass it uniformly rather than branching on scheme.
# ---------------------------------------------------------------------------

# Args: app_name container scheme port api_ver qbit_category sab_category
# Finds an address the *arr container can actually reach Jellyfin on.
#
# There is no container-to-container route to try: Jellyfin is on the media
# network and the *arr apps are on apps/services, so the connection has to go
# out to the port Jellyfin publishes on the host. Which address reaches the
# host from inside a container is not something to assume, so probe instead.
#
# LAN_IP first, because that is what a hand-configured install ends up using
# and it keeps working if the host alias is unavailable. Then podman's own
# alias for the host, which is what works when LAN_IP is still the
# .env.example placeholder. (Not in CI: tests/ci-suite.sh sets LAN_IP, since
# inside the nested runner this alias can name the machine running it rather
# than the runner, docs/TESTING.md.) host.docker
# .internal covers RUNTIME=docker.
# Sets JELLYFIN_REACHABLE_HOST as a side effect rather than printing the
# candidate to stdout, the same reasoning as detect_jellyfin_base_url's own
# comment: the caller wraps this in retry(), and retry() only checks exit
# status, not output.
jellyfin_host_for() {
  local container="$1" candidate
  for candidate in "$LAN_IP" host.containers.internal host.docker.internal; do
    [[ -n "$candidate" && "$candidate" != "192.168.1.x" ]] || continue
    if container_curl "$container" -s --fail --max-time 5 \
      "http://${candidate}:${JELLYFIN_HTTP_PORT}${JELLYFIN_BASE_URL}/System/Info/Public" \
      >/dev/null 2>&1; then
      JELLYFIN_REACHABLE_HOST="$candidate"
      return 0
    fi
  done
  return 1
}

# Names of arr apps whose Jellyfin connection did not succeed this run, so
# the end of the run can report them instead of letting a partial result look
# identical to a complete one, matching PROWLARR_FAILED's own reasoning
# above. Filled from wire_arr_jellyfin's status.
JELLYFIN_FAILED=()

# Names of arr apps whose qBittorrent and/or SABnzbd client creation did not
# succeed this run. Kept apart from JELLYFIN_FAILED/ARR_JOB_FAILED for the
# same reason those two are kept apart from each other: folding a download
# client failure into either of those would either bury it under a generic
# "the job stopped early" or misreport it as a Jellyfin problem.
DOWNLOAD_CLIENT_FAILED=()

# Names of arr apps whose job failed somewhere other than a download client
# or the Jellyfin connection, kept apart from the other two so no summary
# claims a cause that is not its own. See wire_arr_app for why the three are
# distinguishable at all.
ARR_JOB_FAILED=()

# The exit status bit wire_arr_app adds to ARR_JOB_STATUS_BASE when a download
# client fails but the job otherwise ran to completion, so the caller can tell
# "this specific step failed" apart from "the job died early from something
# unguarded". The Jellyfin connection had a bit of its own until it moved out
# of wire_arr_app into wire_arr_jellyfin, whose own status says the same. A
# bit rather than the plain JELLYFIN_WIRING_FAILED=90 sentinel this replaced:
# ensure_qbittorrent_client/ensure_sabnzbd_client used to be called as bare
# statements, so under `set -e` a failure there killed this function before
# ensure_jellyfin_connection ever ran. That is exactly the bug
# PROWLARR_FAILED's own comment already describes and guards against for
# wire_prowlarr_apps, just not yet applied here: confirmed live, one app's
# failing qBittorrent client was silently skipping its otherwise-working
# SABnzbd client every time too, not just its Jellyfin connection.
# ARR_JOB_STATUS_BASE=100 sits clear of the shell's own 1 and 2 and the 126
# to 165 range it reserves for "cannot execute", "not found" and fatal
# signals, with headroom above it for every combination of the bits below.
readonly ARR_JOB_STATUS_BASE=100
readonly ARR_JOB_DOWNLOAD_CLIENT_FAILED_BIT=2

jellyfin_connection_jq() {
  cat <<'JQ'
.name = "Emby / Jellyfin" |
.fields |= map(
  if .name == "host" then .value = $host
  elif .name == "port" then .value = ($port | tonumber)
  elif .name == "useSsl" then .value = false
  elif .name == "urlBase" then .value = $url_base
  elif .name == "apiKey" then .value = $key
  elif .name == "updateLibrary" then .value = true
  else . end) |
(if .supportsOnDownload then .onDownload = true else . end) |
(if .supportsOnImportComplete then .onImportComplete = true else . end) |
(if .supportsOnReleaseImport then .onReleaseImport = true else . end) |
(if .supportsOnUpgrade then .onUpgrade = true else . end) |
(if .supportsOnRename then .onRename = true else . end)
JQ
}

# Tells Jellyfin to rescan when an import, upgrade or rename changes the
# library. Without it Jellyfin only notices on its own scheduled scan, so a
# finished download can sit there invisible for hours.
ensure_jellyfin_connection() {
  local app_name="$1" container="$2" scheme="$3" port="$4" api_ver="$5" api_key="$6"
  local base_url="${scheme}://127.0.0.1:${port}/${app_name}/api/${api_ver}/notification"

  if ! podman container exists "$(cname jellyfin)" 2>/dev/null; then
    echo "[$app_name] Jellyfin is not running, skipping its connection."
    return 0
  fi
  # Both API reads below are checked rather than left bare. This function is
  # called in an `||` list, which suspends `set -e` for everything inside it,
  # so an unguarded `existing=$(...)` that failed would carry on with an empty
  # value and return a confident looking skip. That is the very silent success
  # this change exists to remove, so a read that fails is reported as a
  # failure. `set -o pipefail` at the top of this file is what makes the
  # curl half of each pipeline count, not just jq's status.
  local existing
  if ! existing=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "$base_url" | jq 'map(select(.implementation == "MediaBrowser")) | first'); then
    echo "[$app_name] WARNING: could not read its notification list; skipping its Jellyfin connection."
    return 1
  fi

  local schema
  if ! schema=$(container_curl "$container" -sk --fail -H "X-Api-Key: ${api_key}" "${base_url}/schema" | jq 'map(select(.implementation == "MediaBrowser")) | first'); then
    echo "[$app_name] WARNING: could not read its notification schema; skipping its Jellyfin connection."
    return 1
  fi

  # Not every app offers this (Readarr, before it left the stack, had no
  # MediaBrowser implementation at all). Asking rather than assuming keeps
  # the list of apps here honest as upstream changes.
  #
  # Deliberately answered before the reachability retry below, not after. An
  # app that cannot use a Jellyfin connection at all must not sit through a
  # 120s wait for Jellyfin, and must never be reported as having missed a
  # connection it was never going to make: reachability failing returns
  # non-zero, so with the order reversed an unreachable Jellyfin would file
  # such an app under JELLYFIN_FAILED.
  if [[ -z "$schema" || "$schema" == "null" ]]; then
    echo "[$app_name] Does not support Jellyfin connections, skipping."
    return 0
  fi

  # The seeded placeholder is not a key, whatever the file says; see
  # wire_arr_jellyfin for how a run used to store it.
  local jellyfin_key placeholder_key
  jellyfin_key=$(cat "$JELLYFIN_API_KEY_FILE" 2>/dev/null || true)
  placeholder_key=$(cat "$JELLYFIN_API_KEY_PLACEHOLDER_FILE" 2>/dev/null || true)
  if [[ -z "$jellyfin_key" || "$jellyfin_key" == "$placeholder_key" ]]; then
    echo "[$app_name] No Jellyfin API key yet, skipping its connection."
    return 0
  fi

  if [[ -n "$existing" && "$existing" != "null" ]]; then
    ensure_jellyfin_connection_key "$app_name" "$container" "$base_url" "$api_key" "$existing" "$jellyfin_key"
    return
  fi

  # Confirmed live (GitHub Actions runs 32176749677 and 32179005406, both on
  # 2026-08-18): this is the actual failure behind
  # test_jellyfin_connection_matches_what_the_app_supports[lidarr], not the
  # POST below. Both runs logged this exact warning for lidarr and nothing
  # else unusual before it; Jellyfin's own setup had already produced a real
  # API key by that point (the check above already passed), so what was not
  # yet ready was the host path this container reaches Jellyfin through, not
  # Jellyfin itself. jellyfin_host_for previously tried each candidate host
  # exactly once with a 5 second cap each, unlike almost every other
  # first-boot readiness check in this file, which retries for up to 180s.
  # Wrapping it the same way self-heals the race instead of giving up on the
  # first attempt.
  local JELLYFIN_REACHABLE_HOST=""
  if ! retry 120 "[$app_name]" jellyfin_host_for "$container"; then
    echo "[$app_name] WARNING: Jellyfin is running but not reachable from this container; skipping its connection."
    return 1
  fi
  local jellyfin_host="$JELLYFIN_REACHABLE_HOST"

  echo "[$app_name] Creating Jellyfin connection..."

  # Triggers come from the schema rather than a fixed list, because the apps
  # do not agree on them: Sonarr has onDownload, Lidarr has no such thing and
  # uses onReleaseImport, and newer versions add onImportComplete. Asking each
  # app what it supports is the only version-proof way to enable the ones that
  # mean "the library changed on disk".
  local payload
  payload=$(echo "$schema" | jq --arg host "$jellyfin_host" --arg port "$JELLYFIN_HTTP_PORT" --arg url_base "$JELLYFIN_BASE_URL" --arg key "$jellyfin_key" "$(jellyfin_connection_jq)")

  # Same reasoning as ensure_qbittorrent_client: caught here rather than left
  # to set -e, which stops applying inside a function the caller guarded with
  # `|| warn`.
  local response
  if ! response=$(send_arr_connection "$container" POST "$base_url" "$api_key" "$payload"); then
    echo "[$app_name] WARNING: failed to create the Jellyfin connection: ${response:0:300}"
    return 1
  fi
  echo "[$app_name] Created."
}

# An existing connection is kept, unless the key it holds is not Jellyfin's
# current one: the placeholder an earlier run stored before the real key
# existed (see wire_arr_jellyfin), or a key `rotate-api-keys.sh jellyfin`
# has since revoked. Either way Jellyfin answers its rescans with 401 and
# nothing says so, so a re-run of this script is what repairs it.
# Args: app_name container base_url api_key existing_json jellyfin_key
ensure_jellyfin_connection_key() {
  local app_name="$1" container="$2" base_url="$3" api_key="$4" existing="$5" jellyfin_key="$6"
  local stored
  stored=$(stored_jellyfin_key "$app_name")
  # Empty means the database could not be read or held no usable key: leave
  # the connection alone rather than rewrite it on a guess, but say so, since
  # a stale key then stays stale.
  if [[ -z "$stored" ]]; then
    echo "[$app_name] WARNING: could not read the Jellyfin key its connection holds from its database; leaving the connection as it is."
    return 0
  fi
  if [[ "$stored" == "$jellyfin_key" ]]; then
    echo "[$app_name] Jellyfin connection already exists, skipping."
    return 0
  fi

  echo "[$app_name] Jellyfin connection holds a key Jellyfin no longer issues, updating it..."
  local id updated response
  id=$(echo "$existing" | jq -r '.id')
  updated=$(echo "$existing" | jq --arg key "$jellyfin_key" '.fields |= map(if .name == "apiKey" then .value = $key else . end)')
  if ! response=$(send_arr_connection "$container" PUT "${base_url}/${id}" "$api_key" "$updated"); then
    echo "[$app_name] WARNING: failed to update the Jellyfin connection's key: ${response:0:300}"
    return 1
  fi
  echo "[$app_name] Updated."
}

# The Jellyfin key an arr app's connection holds, from its database: the API
# masks every API key field as "********", so it cannot say. Read from a copy
# (scripts/live_db.py): the app may be running, or restarting, and opening
# its live database even read only left Radarr and Lidarr unable to open it
# (#334). Args: app_name
stored_jellyfin_key() {
  local db="configs/$1/config/$1.db"
  [[ "$1" == whisparr ]] && db="configs/whisparr/config/whisparr3.db"
  python3 - "$db" <<'PYEOF'
import json, sqlite3, sys
sys.path.insert(0, "scripts")
from live_db import StillChanging, live_db
try:
    with live_db(sys.argv[1]) as conn:
        row = conn.execute(
            "SELECT Settings FROM Notifications WHERE Implementation = 'MediaBrowser' LIMIT 1"
        ).fetchone()
    # Settings can be NULL, or JSON that is not an object; neither holds a key.
    settings = json.loads(row[0] or "null") if row else None
    if isinstance(settings, dict):
        print(settings.get("apiKey") or "")
except (OSError, StillChanging, sqlite3.Error, ValueError):
    pass
PYEOF
}

# POST or PUT an arr app connection, keeping the app's answer: --fail would
# drop the body, and the body is where the app says why it refused one. The
# warning on 2026-10-08 read "failed to create the Jellyfin connection: "
# and nothing more. Prints the body (or curl's own error); succeeds only on a
# 2xx. Args: container method url api_key payload
send_arr_connection() {
  local container="$1" method="$2" url="$3" api_key="$4" payload="$5" out code
  out=$(container_curl "$container" -sSk -X "$method" -w '\n%{http_code}' -H "X-Api-Key: ${api_key}" -H "Content-Type: application/json" -d "$payload" "$url" 2>&1) || true
  code=${out##*$'\n'}
  printf '%s' "${out%$'\n'*}"
  [[ "$code" == 2?? ]]
}

wire_arr_app() {
  local app_name="$1" container="$2" scheme="$3" port="$4" api_ver="$5"
  local qbit_category="$6" sab_category="$7"
  local xml="configs/${app_name}/config/config.xml"

  if ! podman container exists "$(cname "$container")" 2>/dev/null; then
    echo "[$app_name] Container does not exist, skipping."
    return 0
  fi

  if ! retry 180 "[$app_name]" container_curl "$container" -sk --fail -H "X-Api-Key: $(get_xml_apikey "$xml")" \
    "${scheme}://127.0.0.1:${port}/${app_name}/api/${api_ver}/system/status"; then
    echo "[$app_name] Not reachable, skipping."
    return 0
  fi

  local key
  key=$(get_xml_apikey "$xml")
  ensure_arr_host_prereqs "$app_name" "$container" "$scheme" "$port" "$api_ver" "$key"

  # Not left as bare statements under this script's `set -e`: qBittorrent and
  # SABnzbd are two independent download clients, neither one's success or
  # failure has anything to do with the other. A bare statement would let
  # either one's failure kill this whole function before the unrelated step
  # ever ran, which is exactly what used to happen to one app's SABnzbd
  # client on the back of its failing qBittorrent client, confirmed live.
  # Recorded into a bit in
  # status_bits, not returned immediately, so both can fail independently
  # and still be reported accurately; see ARR_JOB_DOWNLOAD_CLIENT_FAILED_BIT.
  local status_bits=0
  wire_download_client "$app_name" "$container" "$scheme" "$port" "$api_ver" "$key" "$qbit_category" qbittorrent ||
    status_bits=$((status_bits | ARR_JOB_DOWNLOAD_CLIENT_FAILED_BIT))
  wire_download_client "$app_name" "$container" "$scheme" "$port" "$api_ver" "$key" "$sab_category" sabnzbd ||
    status_bits=$((status_bits | ARR_JOB_DOWNLOAD_CLIENT_FAILED_BIT))

  # The Jellyfin connection is not made here but by wire_arr_jellyfin, once
  # this job and Jellyfin's own have both finished; see that function.

  if [[ "$status_bits" -ne 0 ]]; then
    return "$((ARR_JOB_STATUS_BASE + status_bits))"
  fi
  return 0
}

# An arr app's Jellyfin connection, made in a second batch that starts only
# once every job of the first has finished, the Jellyfin job included.
#
# The connection carries Jellyfin's API key, and on a first run it is the
# Jellyfin job that creates that key. Made inside wire_arr_app, concurrently
# with it, an arr job could read the key file before the real key existed and
# store the seeded placeholder: Lidarr and Radarr did exactly that in a CI run
# on 2026-10-08, a second before Jellyfin created its key. Older Servarr
# versions save such a connection anyway, since their connection test only
# sends a notification, which Jellyfin answers with 404, so the stored key is
# silently wrong and every rescan it exists for gets a 401. Sonarr 4.0.20 tests
# the key itself and refused the connection outright. Waiting for the Jellyfin
# job with wait_job is the one ordering that cannot race, and it costs only
# these few requests at the end of the run.
#
# Returns non-zero only when the connection itself failed; an app that is
# absent, unreachable or cannot hold one is skipped, as wire_arr_app already
# reported. Args: app_name container scheme port api_ver
wire_arr_jellyfin() {
  local app_name="$1" container="$2" scheme="$3" port="$4" api_ver="$5"
  local key
  key=$(get_xml_apikey "configs/${app_name}/config/config.xml" 2>/dev/null) || key=""
  if ! podman container exists "$(cname "$container")" 2>/dev/null ||
    ! container_curl "$container" -sk --fail -o /dev/null -H "X-Api-Key: ${key}" \
      "${scheme}://127.0.0.1:${port}/${app_name}/api/${api_ver}/system/status" 2>/dev/null; then
    return 0
  fi
  ensure_jellyfin_connection "$app_name" "$container" "$scheme" "$port" "$api_ver" "$key"
}

# ---------------------------------------------------------------------------
# Prowlarr Applications (Sonarr/Radarr/Lidarr/Whisparr/LazyLibrarian/
# Mylar registered so Prowlarr can push indexer sync to them). Skipped
# entirely if the prowlarr container doesn't exist, matching how
# scripts/rotate-api-keys.sh's update_prowlarr_application() already treats
# a missing entry as a no-op rather than an error.
# ---------------------------------------------------------------------------

# Names of applications whose registration didn't succeed this run, so the
# end of wire_prowlarr_apps can report them instead of letting a partial
# result look identical to a complete one.
PROWLARR_FAILED=()

wire_prowlarr_apps() {
  if ! podman container exists "$(cname prowlarr)" 2>/dev/null; then
    echo "[Prowlarr] Container doesn't exist (PROWLARR_PROFILE=disabled), skipping."
    return 0
  fi
  # Prowlarr runs real SQLite migrations on first boot, including creating
  # and populating its IndexerDefinitionVersions table (confirmed live in
  # its own startup log), which is slower than the other arr apps' first
  # boot and competes with every other container in the stack also doing
  # its own first-boot work at the same time during a real bootstrap. 180s
  # was not always enough in practice: a real run left Prowlarr with zero
  # Applications and zero indexers, recovered cleanly by just re-running
  # this script once Prowlarr had finished starting. 480s gives it real
  # headroom instead of relying on someone noticing and re-running by hand.
  if ! retry 480 "[Prowlarr]" container_curl prowlarr -sk --fail -H "X-Api-Key: $(get_xml_apikey "$PROWLARR_XML")" \
    "https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/system/status"; then
    echo "[Prowlarr] Not reachable after 480s, skipping. Re-run 'make wire_connections'"
    echo "[Prowlarr] once it's up to register its Applications and indexer."
    return 0
  fi

  local prowlarr_key
  prowlarr_key=$(get_xml_apikey "$PROWLARR_XML")

  # Every other arr app gets this from wire_arr_app; Prowlarr itself never
  # went through that dispatch, so without this its own WebUI login was
  # never initialized (username stays empty), which rotate_prowlarr's
  # password-only PUT can't fix on its own since it never sets a username.
  # Confirmed live: password rotation silently "succeeded" but login
  # validation then failed for the full 180s retry, since the real
  # username was still empty, not "prowlarr".
  ensure_arr_host_prereqs prowlarr prowlarr https "$PROWLARR_HTTPS_PORT" v1 "$prowlarr_key"

  # Prowlarr's own Download Clients (used by its "Interactive Search" grab
  # button, independent of the arr apps' own download clients wired by
  # wire_arr_app). Same generic helpers those use: Prowlarr shares the same
  # DownloadClients schema shape as every other Servarr app.
  #
  # Each of these three calls is allowed to fail without aborting the
  # Application registrations and indexer below (the same class of bug
  # ensure_prowlarr_application's own comment already documents and guards
  # against, confirmed live here too: an unhandled SABnzbd 400, it
  # validates its category strictly, unlike qBittorrent, which creates an
  # empty one silently, took out every Application and the indexer for the
  # whole run). That protection has to live *inside* each ensure_* function
  # itself (an explicit `if ! cmd; then return 1; fi` around its one
  # create-or-die step), not in a `cmd || warn` wrapper here: bash disables
  # `set -e` for everything inside a command placed on the left of `||`,
  # including nested subshells, so a wrapper here cannot make a failure
  # inside the function stop where it actually happened.
  wire_download_client prowlarr prowlarr https "$PROWLARR_HTTPS_PORT" v1 "$prowlarr_key" prowlarr qbittorrent || true
  wire_download_client prowlarr prowlarr https "$PROWLARR_HTTPS_PORT" v1 "$prowlarr_key" prowlarr sabnzbd || true

  ensure_prowlarr_indexer_proxy "$prowlarr_key" || true

  # https, not http, despite the port variable's name: LazyLibrarian
  # repurposes its single configured port for HTTPS once https_enabled=True
  # (the shipped default in config.ini.example), the same way Calibre-Web
  # does, rather than adding a second port. nginx's own upstream definition
  # already accounts for this (LAZYLIBRARIAN_UPSTREAM_SCHEME=https paired
  # with LAZYLIBRARIAN_HTTP_PORT); this call didn't, and Prowlarr's POST
  # failed outright when it tried to verify connectivity to the wrong
  # scheme, aborting the rest of this function under set -e, confirmed live
  # by the "Connection reset by peer" a plain http request gets back.
  ensure_prowlarr_application lazylibrarian "LazyLibrarian" "LazyLibrarian" "LazyLibrarianSettings" \
    "https://lazylibrarian:${LAZYLIBRARIAN_HTTP_PORT}/lazylibrarian" \
    "$(get_ini_apikey "$LAZYLIBRARIAN_INI")" "$prowlarr_key"

  ensure_prowlarr_application lidarr "Lidarr" "Lidarr" "LidarrSettings" \
    "https://lidarr:${LIDARR_HTTPS_PORT}/lidarr" "$(get_xml_apikey "$LIDARR_XML")" "$prowlarr_key"

  ensure_prowlarr_application mylar "Mylar" "Mylar" "MylarSettings" \
    "https://mylar:${MYLAR_HTTPS_PORT}/mylar" "$(get_ini_apikey "$MYLAR_INI")" "$prowlarr_key"

  ensure_prowlarr_application radarr "Radarr" "Radarr" "RadarrSettings" \
    "https://radarr:${RADARR_HTTPS_PORT}/radarr" "$(get_xml_apikey "$RADARR_XML")" "$prowlarr_key"

  ensure_prowlarr_application sonarr "Sonarr" "Sonarr" "SonarrSettings" \
    "http://sonarr:${SONARR_HTTP_PORT}/sonarr" "$(get_xml_apikey "$SONARR_XML")" "$prowlarr_key"

  ensure_prowlarr_application whisparr "Whisparr" "Whisparr" "WhisparrSettings" \
    "https://whisparr:${WHISPARR_HTTPS_PORT}/whisparr" "$(get_xml_apikey "$WHISPARR_XML")" "$prowlarr_key" \
    "https://prowlarr:${PROWLARR_HTTPS_PORT}"

  # A fresh Prowlarr has zero indexers, so there's nothing for the
  # Applications above to actually sync until at least one exists. Internet
  # Archive is a public, legal source (a nonprofit digital library; public
  # domain and openly-licensed works only) that Prowlarr's own bundled
  # definition tags with real Movies/TV/Audio/Books/PC categories (verified
  # live against its own /indexer/schema), unlike LinuxTracker (tried first,
  # confirmed live to only carry a PC/ISO category), which Prowlarr's own
  # Application sync silently excludes from every arr app for since none of
  # them search PC/software content: LinuxTracker satisfied "have a legal
  # indexer" but never actually verified any app-to-app connection, since it
  # had nothing in common with what any arr app searches for.
  # A default, set up once (#611): one removed by hand stays removed.
  seed_once "[Prowlarr]" prowlarr.indexer.internetarchive \
    ensure_prowlarr_indexer internetarchive "Internet Archive" "https://archive.org/" "$prowlarr_key" || true
  sync_prowlarr_indexers "$prowlarr_key"

  if [[ ${#PROWLARR_FAILED[@]} -gt 0 ]]; then
    echo "[Prowlarr] WARNING: these applications were NOT registered:"
    local failed
    for failed in "${PROWLARR_FAILED[@]}"; do
      echo "[Prowlarr]   - ${failed}"
    done
    echo "[Prowlarr] Re-run 'make wire_connections' once those apps are up."
  fi
}

# Creates a Prowlarr tag by label, or returns the id of the one that
# already carries that label: POSTing an existing label is idempotent
# (Prowlarr returns the same id rather than a duplicate), confirmed live.
# Args: prowlarr_api_key label
ensure_prowlarr_tag() {
  local prowlarr_api_key="$1" label="$2"
  local payload
  payload=$(jq -n --arg label "$label" '{label: $label}')
  container_curl prowlarr -sk --fail -X POST \
    -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" \
    -d "$payload" "https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/tag" |
    jq -r '.id'
}

# Registers FlareSolverr as a Prowlarr Indexer Proxy, so it's available to
# select on any indexer that needs a Cloudflare bypass. Prowlarr doesn't
# apply a proxy to an indexer on its own; that's still a per-indexer choice
# left to you (Settings > Indexers > <indexer> > Proxy), the same way
# LazyLibrarian's own book sources are ("Book sources" in
# docs/LAZYLIBRARIAN.md): this only makes sure the proxy itself exists to
# choose from. Skipped entirely if FlareSolverr's container doesn't exist
# (FLARESOLVERR_PROFILE=disabled), matching every other ensure_* helper here.
# Args: prowlarr_api_key
ensure_prowlarr_indexer_proxy() {
  local prowlarr_api_key="$1"
  local base_url="https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/indexerproxy"

  if ! podman container exists "$(cname flaresolverr)" 2>/dev/null; then
    echo "[Prowlarr] FlareSolverr container doesn't exist, skipping indexer proxy."
    return 0
  fi

  # Tagged "flaresolverr" so it (and, going forward, anything else tagged
  # the same way) is easy to find/filter on in Prowlarr's own UI. Creating
  # an existing label is idempotent (Prowlarr returns the same id instead
  # of a duplicate, confirmed live), so this always runs, not just on first
  # creation.
  local tag_id
  if ! tag_id=$(ensure_prowlarr_tag "$prowlarr_api_key" "flaresolverr"); then
    echo "[Prowlarr] WARNING: could not create the 'flaresolverr' tag, continuing without it."
    tag_id=""
  fi

  local existing
  existing=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "$base_url" | jq 'map(select(.implementation == "FlareSolverr")) | first')
  if [[ -n "$existing" && "$existing" != "null" ]]; then
    if [[ -n "$tag_id" ]] && ! echo "$existing" | jq -e --argjson t "$tag_id" '.tags | index($t)' >/dev/null; then
      echo "[Prowlarr] FlareSolverr indexer proxy exists but isn't tagged, adding the tag..."
      local retagged
      retagged=$(echo "$existing" | jq --argjson t "$tag_id" '.tags += [$t]')
      local id
      id=$(echo "$existing" | jq -r '.id')
      if ! container_curl prowlarr -sk --fail -X PUT \
        -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" \
        -d "$retagged" "${base_url}/${id}" >/dev/null; then
        echo "[Prowlarr] WARNING: failed to tag the existing FlareSolverr indexer proxy."
      fi
    else
      echo "[Prowlarr] FlareSolverr indexer proxy already exists, skipping."
    fi
    return 0
  fi

  echo "[Prowlarr] Adding FlareSolverr indexer proxy..."
  local schema
  schema=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "${base_url}/schema" | jq 'map(select(.implementation == "FlareSolverr")) | first')

  local payload
  payload=$(echo "$schema" | jq --arg host "http://flaresolverr:${FLARESOLVERR_HTTP_PORT}" --argjson tags "$([[ -n "$tag_id" ]] && echo "[$tag_id]" || echo "[]")" '.name = "FlareSolverr" | .tags = $tags | .fields |= map(if .name == "host" then .value = $host else . end)')

  # See ensure_qbittorrent_client's matching comment on why this is caught
  # explicitly rather than left to a bare --fail.
  local response
  if ! response=$(container_curl prowlarr -sk --fail -X POST -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" -d "$payload" "$base_url" 2>&1); then
    echo "[Prowlarr] WARNING: failed to add FlareSolverr indexer proxy: ${response:0:300}"
    return 1
  fi
  echo "[Prowlarr] FlareSolverr indexer proxy added."
}

# Args: definition_name display_name base_url prowlarr_api_key
ensure_prowlarr_indexer() {
  local definition_name="$1" display_name="$2" base_url="$3" prowlarr_api_key="$4"
  local indexer_url="https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/indexer"

  local existing
  existing=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "$indexer_url" | jq --arg name "$display_name" 'map(select(.name == $name)) | first')
  local created new_id
  if [[ -n "$existing" && "$existing" != "null" ]]; then
    if [[ "$(echo "$existing" | jq '.enable != true')" == "false" ]]; then
      echo "[Prowlarr] Indexer '${display_name}' already exists, skipping."
      return 0
    fi
    # Disabled, and not recorded as set up (seed_once runs this only then):
    # one this script created whose enable below failed, so finish it.
    echo "[Prowlarr] Indexer '${display_name}' exists but is disabled, enabling it..."
    created="$existing"
    new_id=$(echo "$existing" | jq -r '.id // empty')
  else
    echo "[Prowlarr] Adding indexer '${display_name}'..."
    create_prowlarr_indexer
  fi

  if [[ -n "$new_id" ]]; then
    container_curl prowlarr -sk --fail -X PUT \
      -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" \
      -d "$(echo "$created" | jq '.enable = true')" \
      "${indexer_url}/${new_id}?forceSave=true" >/dev/null 2>&1 || true
  fi

  # Judge success by re-querying, not by the POST's status code: Prowlarr can
  # return a validation error for the connectivity test while having already
  # created the record (confirmed live: a POST answered 400 yet the indexer
  # was present with a real id immediately afterwards). Trusting the status
  # code reported a failure for an indexer that actually existed.
  if container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "$indexer_url" |
    jq -e --arg name "$display_name" 'any(.[]; .name == $name and .enable)' >/dev/null 2>&1; then
    echo "[Prowlarr] Added."
  else
    echo "[Prowlarr] Failed to add indexer '${display_name}'."
    PROWLARR_FAILED+=("indexer ${display_name}")
    return 1
  fi
}

# Creates the indexer disabled, for ensure_prowlarr_indexer, setting its
# created and new_id (dynamic scope: they are that function's locals).
create_prowlarr_indexer() {
  local schema
  schema=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "${indexer_url}/schema" | jq --arg def "$definition_name" 'map(select(.definitionName == $def)) | first')

  # Created disabled first, then enabled, and both halves matter.
  #
  # Prowlarr only runs its live connectivity test when the provider being
  # saved is enabled, and forceSave does not skip it on a normal create. That
  # test fans out one heavy query per category and archive.org throttles the
  # burst: measured live, the enabled create sat for exactly 100s and then
  # returned 400 "indexer's server is unavailable", even though a single one
  # of those same queries answers in 0.4s from this very container. Under
  # `set -e` that failure also killed this whole background job before the
  # sync below ever ran, leaving Prowlarr with no indexer at all. Creating
  # disabled skips the test entirely (201 in 0.009s measured) and the
  # follow-up enable with forceSave=true skips it too (202 in 0.012s), so the
  # indexer reliably ends up present and enabled. Whether it exists is a
  # local database write; it should not hinge on a third party's rate limiter.
  local payload
  payload=$(echo "$schema" | jq --arg baseUrl "$base_url" '.appProfileId = 1 | .enable = false | .fields |= (map(select(.name != "baseUrl")) + [{"name": "baseUrl", "value": $baseUrl}])')

  created=$(container_curl prowlarr -sk --fail -X POST -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" -d "$payload" "$indexer_url" 2>/dev/null) || true
  new_id=$(echo "$created" | jq -r '.id // empty' 2>/dev/null)
}

# True when no indexer is currently in Prowlarr's failure backoff. An entry in
# indexerstatus means Prowlarr has temporarily disabled that indexer after
# failed queries, and while that's true it answers the arr apps' capability
# probe with 429.
prowlarr_indexers_healthy() {
  local prowlarr_api_key="$1"
  local count
  count=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/indexerstatus" | jq 'length')
  [[ "$count" == "0" ]]
}

# True when the given arr app already holds at least one indexer.
# Args: app scheme port api_version api_key
arr_has_indexer() {
  local app="$1" scheme="$2" port="$3" api_version="$4" api_key="$5"
  local count
  count=$(container_curl "$app" -sk --fail -H "X-Api-Key: ${api_key}" "${scheme}://127.0.0.1:${port}/${app}/api/${api_version}/indexer" 2>/dev/null | jq 'length' 2>/dev/null)
  [[ -n "$count" && "$count" != "null" && "$count" -gt 0 ]]
}

# Push Prowlarr's indexers into every registered Application, and confirm they
# actually landed.
#
# Prowlarr does sync implicitly when an indexer is added, but that implicit
# sync is not reliable here and silently produced the "no indexers in any arr
# app" symptom: Internet Archive's advancedsearch API is slow and
# intermittently times out, Prowlarr reacts by putting the indexer into a
# failure backoff, and while it's backed off Prowlarr answers the arr apps'
# capability probe (t=caps) with 429. The arr app then rejects the pushed
# indexer with 400 Invalid Request and nothing retries. Confirmed live end to
# end, including Sonarr's own log rejecting it for exactly that reason, and
# the same sync succeeding for all four arr apps once the backoff cleared.
sync_prowlarr_indexers() {
  local prowlarr_api_key="$1"

  # None to sync: the default indexer, set up before, removed by hand (#611)
  # and no other added. Waiting for apps to receive indexers would only warn
  # every run. A default that just failed to set up still gets the warnings.
  if seeded prowlarr.indexer.internetarchive &&
    container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" \
      "https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/indexer" | jq -e 'length == 0' >/dev/null 2>&1; then
    echo "[Prowlarr] No indexers in Prowlarr, nothing to sync to the arr apps."
    return 0
  fi

  if ! retry 300 "[Prowlarr] waiting for indexer failure backoff to clear" \
    prowlarr_indexers_healthy "$prowlarr_api_key"; then
    echo "[Prowlarr] Indexers still in failure backoff; syncing anyway."
  fi

  # Alphabetical, matching this file's dispatch. Fields: app scheme port apiver
  #
  # Whisparr is deliberately absent here, not an oversight. Its Application
  # entry only syncs indexers matching its syncCategories (adult content,
  # 6000-series only), and the seeded default indexer, Internet Archive,
  # doesn't serve that category at all (confirmed live via its own
  # capabilities.categories: 2000/3000/4000/5000/7000/8000, no 6000s). Zero
  # synced indexers is therefore the structurally correct outcome for
  # Whisparr with the default indexer, not a wiring failure, so it can never
  # satisfy this check and would falsely warn on every run. Registration in
  # wire_prowlarr_apps() above is still Whisparr's real success signal; an
  # indexer actually appears once the user adds one that serves that
  # category.
  local targets=("lidarr https ${LIDARR_HTTPS_PORT} v1" "radarr https ${RADARR_HTTPS_PORT} v3" "sonarr http ${SONARR_HTTP_PORT} v3")

  local attempt
  for attempt in 1 2 3; do
    echo "[Prowlarr] Syncing indexers to registered applications (attempt ${attempt})..."
    container_curl prowlarr -sk --fail -X POST \
      -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" \
      -d '{"name":"ApplicationIndexerSync"}' \
      "https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/command" >/dev/null || true
    sleep 15

    local missing=() entry app scheme port api_version xml_var key
    for entry in "${targets[@]}"; do
      read -r app scheme port api_version <<<"$entry"
      podman container exists "$(cname "$app")" 2>/dev/null || continue
      xml_var="$(echo "$app" | tr '[:lower:]' '[:upper:]')_XML"
      key=$(get_xml_apikey "${!xml_var}" 2>/dev/null) || continue
      arr_has_indexer "$app" "$scheme" "$port" "$api_version" "$key" || missing+=("$app")
    done

    if [[ ${#missing[@]} -eq 0 ]]; then
      echo "[Prowlarr] Indexers present in every enabled arr app."
      return 0
    fi
    echo "[Prowlarr] Still missing indexers in: ${missing[*]}"
  done

  echo "[Prowlarr] WARNING: some arr apps still have no indexer (${missing[*]})."
  echo "[Prowlarr] Prowlarr re-syncs on its own schedule; or re-run 'make wire_connections'."
}

prowlarr_application_jq() {
  cat <<'JQ'
.name = $name | .syncLevel = "fullSync" |
.fields |= map(
  if .name == "prowlarrUrl" then .value = $prowlarrUrl
  elif .name == "baseUrl" then .value = $baseUrl
  elif .name == "apiKey" then .value = $apiKey
  else . end)
JQ
}

# Args: container display_name implementation config_contract app_url app_api_key prowlarr_api_key
ensure_prowlarr_application() {
  local container="$1" display_name="$2" implementation="$3" config_contract="$4"
  local app_url="$5" app_api_key="$6"
  local prowlarr_api_key="$7"
  # Every app but Whisparr accepts (and needs, since Prowlarr's own
  # UrlBase is /prowlarr) a urlBase-suffixed prowlarrUrl. Whisparr's own
  # WhisparrV3Proxy application-link validator rejects that suffix
  # outright with "Prowlarr URL is invalid", confirmed live: the exact
  # same payload passes with https://prowlarr:<port> and fails with
  # https://prowlarr:<port>/prowlarr. The URL without a suffix still resolves
  # (Prowlarr 307-redirects bare-root API requests to the prefixed path),
  # and this field is only used for Whisparr's own connectivity sanity
  # check, not for the actual indexer push which Prowlarr always
  # initiates against Whisparr's own baseUrl/apiKey.
  local prowlarr_url_override="${8:-}"
  local base_url="https://127.0.0.1:${PROWLARR_HTTPS_PORT}/prowlarr/api/v1/applications"

  # A disabled app's container doesn't exist, so there's nothing to
  # register and no point asking Prowlarr to test connectivity to a host
  # that isn't there. Every entry in this dispatch runs sequentially in
  # one function, so skipping cleanly here (like every other ensure_*
  # helper in this file already does) matters beyond just this one app:
  # one entry failing outright used to abort every entry after it too,
  # confirmed live when a wrong URL scheme for one app silently prevented
  # every other app from ever being registered.
  if ! podman container exists "$(cname "$container")" 2>/dev/null; then
    echo "[Prowlarr] ${display_name} container doesn't exist, skipping registration."
    return 0
  fi

  local existing
  existing=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "$base_url" | jq --arg name "$display_name" 'map(select(.name == $name)) | first')
  if [[ -n "$existing" && "$existing" != "null" ]]; then
    echo "[Prowlarr] Application '${display_name}' already exists, skipping."
    return 0
  fi

  # Prowlarr validates the POST by actually connecting to the app, so the app
  # has to be up first or the whole registration 400s. The arr apps already
  # get a readiness wait from wire_arr_app, but LazyLibrarian and Mylar are
  # only ever touched here and had none: since wire_connections was
  # parallelized, this function races ahead and reaches them seconds into
  # bootstrap, long before they finish starting. Confirmed live: a real
  # bootstrap 400'd on LazyLibrarian for exactly this reason, while the same
  # registration returns 201 once it's healthy. Probing from inside the
  # prowlarr container tests the same path Prowlarr itself will use; no
  # --fail here on purpose, since any HTTP response (401, 303, ...) proves
  # it's listening, and only a connection-level failure means "not up yet".
  if ! retry 300 "[Prowlarr] waiting for ${display_name}" \
    container_curl prowlarr -sk -o /dev/null --max-time 10 "$app_url"; then
    echo "[Prowlarr] ${display_name} not reachable after 300s, skipping its registration."
    PROWLARR_FAILED+=("$display_name (not reachable)")
    return 0
  fi

  echo "[Prowlarr] Registering application '${display_name}'..."
  local schema
  schema=$(container_curl prowlarr -sk --fail -H "X-Api-Key: ${prowlarr_api_key}" "${base_url}/schema" | jq --arg impl "$implementation" 'map(select(.implementation == $impl)) | first')

  local payload
  payload=$(echo "$schema" | jq --arg name "$display_name" --arg prowlarrUrl "${prowlarr_url_override:-https://prowlarr:${PROWLARR_HTTPS_PORT}/prowlarr}" --arg baseUrl "$app_url" --arg apiKey "$app_api_key" "$(prowlarr_application_jq)")

  # Deliberately not fatal. Every entry in wire_prowlarr_apps runs in one
  # function inside one background job, so under `set -e` a single failing
  # POST used to kill that job outright, silently skipping every remaining
  # app AND the indexer, with the `|| true` on this job's own wait_job call
  # swallowing the failure so nothing in the bootstrap output even hinted at
  # it. (That `|| true` used to live inside wait_job itself; it moved to the
  # call sites when the arr jobs started reporting their Jellyfin status, and
  # the Prowlarr job kept it.) Confirmed live: a real
  # bootstrap printed "Registering application 'LazyLibrarian'..." and then
  # nothing at all, leaving Prowlarr with zero applications and zero
  # indexers. Record the failure, keep going, and surface it in the summary.
  #
  # This POST makes Prowlarr call back into the app to verify the link,
  # which for some apps (confirmed live: Lidarr) includes the app's own
  # HttpClient validating *our* self-signed cert against the bare container
  # hostname ("prowlarr"), which isn't in the cert's SAN list. Fatal only in
  # the split second right after the app's HTTP listener first binds: this
  # app's own reachability retry above only proves the listener answers, not
  # that its TLS/cert subsystem has finished warming up, and every
  # observed failure was Lidarr's very first attempt at an outbound HTTPS
  # connection to "prowlarr" (its own log showed "Now listening" one second
  # before "Certificate validation for prowlarr failed"). Retrying moments
  # later, once the app is no longer freshly started, self-heals: confirmed
  # live, re-running registration by hand right after this same failure
  # succeeded immediately.
  local response attempt
  for attempt in 1 2 3; do
    if response=$(container_curl prowlarr -skS --fail -X POST -H "X-Api-Key: ${prowlarr_api_key}" -H "Content-Type: application/json" -d "$payload" "$base_url" 2>&1); then # pragma: allowlist secret
      echo "[Prowlarr] Registered."
      return 0
    fi
    [[ $attempt -lt 3 ]] && sleep 15
  done
  echo "[Prowlarr] Failed to register '${display_name}': ${response:0:300}"
  PROWLARR_FAILED+=("$display_name")
  return 0
}

# ---------------------------------------------------------------------------
# Cleanuparr (#398): its login and API key, qBittorrent as its download
# client, an instance per arr app, and the queue cleaner striking the
# downloads qBittorrent's excluded file names leave with nothing to import.
# Everything it knows lives in its own database, so all of it goes through
# its API, from inside its own container, where curl is.
# ---------------------------------------------------------------------------

# One request to Cleanuparr's API. Prints the body and succeeds only on a 2xx,
# like send_arr_connection. Args: method path [curl argument...]
cleanuparr_api() {
  local method="$1" path="$2" out code
  shift 2
  out=$(container_curl cleanuparr -sS -X "$method" -w '\n%{http_code}' "$@" "${CLEANUPARR_API}/${path}" 2>&1) || true
  code=${out##*$'\n'}
  printf '%s' "${out%$'\n'*}"
  [[ "$code" == 2?? ]]
}

# The same, as the key wire_cleanuparr saved, with an optional JSON body.
# Args: method path [body]
cleanuparr_keyed() {
  local key
  key=$(cat "$CLEANUPARR_API_KEY_FILE" 2>/dev/null) || key=""
  if [[ $# -gt 2 ]]; then
    cleanuparr_api "$1" "$2" -H "X-Api-Key: ${key}" -H "Content-Type: application/json" -d "$3"
  else
    cleanuparr_api "$1" "$2" -H "X-Api-Key: ${key}"
  fi
}

cleanuparr_credentials() {
  jq -cn --arg username "$CLEANUPARR_USERNAME" --arg password "$(cat "$CLEANUPARR_PASSWORD_FILE")" \
    '{username: $username, password: $password}'
}

# Cleanuparr has no account until the first-run setup makes one, and its setup
# endpoints answer anyone until then, so this runs on the first wiring after
# the container starts. The password is a random one, made here unless the
# file already holds one of the user's own: nginx serves Cleanuparr to anyone
# who reaches it, and `make update` brings it to a deployment without the
# rotation `make bootstrap` ends with, so a password anyone could guess would
# stay. A failed account request is left to the login below to report: it is
# a 409 when an earlier run made the account and stopped before completing
# setup.
ensure_cleanuparr_account() {
  local status
  status=$(cleanuparr_api GET auth/status) || return 1
  if [[ "$(jq -r '.setupCompleted' <<<"$status")" == true ]]; then
    return 0
  fi
  # Only the scripts read it, as the host user, so it is private from the
  # moment it exists, and one of the user's own is made private too.
  # The setup is never sent with an empty password: this runs as a condition,
  # so `set -e` would not stop a failed generation on its own.
  if [[ ! -s "$CLEANUPARR_PASSWORD_FILE" || "$(cat "$CLEANUPARR_PASSWORD_FILE")" == "$CLEANUPARR_USERNAME" ]]; then
    if ! (umask 077 && openssl rand -hex 16 | tr -d '\n' >"$CLEANUPARR_PASSWORD_FILE") || [[ ! -s "$CLEANUPARR_PASSWORD_FILE" ]]; then
      rm -f "$CLEANUPARR_PASSWORD_FILE"
      echo "[Cleanuparr] WARNING: could not generate a password for its login."
      return 1
    fi
  fi
  chmod 600 "$CLEANUPARR_PASSWORD_FILE"
  echo "[Cleanuparr] Creating its login..."
  cleanuparr_api POST auth/setup/account -H "Content-Type: application/json" -d "$(cleanuparr_credentials)" >/dev/null || true
  cleanuparr_api POST auth/setup/complete >/dev/null
}

# The API key, which only a logged in session can read. The key the file
# already holds is current when Cleanuparr accepts it; the file starts as
# the placeholder api_key.txt.example, which it never does.
ensure_cleanuparr_api_key() {
  if cleanuparr_keyed GET account >/dev/null; then
    return 0
  fi
  echo "[Cleanuparr] Saving its API key..."
  local login token key
  if ! login=$(cleanuparr_api POST auth/login -H "Content-Type: application/json" -d "$(cleanuparr_credentials)"); then
    echo "[Cleanuparr] WARNING: could not log in as '${CLEANUPARR_USERNAME}' with ${CLEANUPARR_PASSWORD_FILE}: ${login:0:300}"
    return 1
  fi
  token=$(jq -r '.tokens.accessToken' <<<"$login")
  key=$(cleanuparr_api GET account/api-key -H "Authorization: Bearer ${token}" | jq -r '.apiKey // empty') || key=""
  if [[ -z "$key" ]]; then
    echo "[Cleanuparr] WARNING: logged in, but could not read its API key."
    return 1
  fi
  # No trailing newline, like every other secret file (seed-secrets.sh), and
  # only the scripts read it, as the host user.
  printf '%s' "$key" >"$CLEANUPARR_API_KEY_FILE"
  chmod 600 "$CLEANUPARR_API_KEY_FILE"
}

# qBittorrent's WebUI and the arr apps serve this stack's self-signed
# certificate, so Cleanuparr has to accept it on local addresses, the same
# relaxation the arr apps get (ensure_arr_host_prereqs). PUT replaces the
# whole configuration, so it is sent back as read with that one field set.
ensure_cleanuparr_certificate_validation() {
  local general
  general=$(cleanuparr_keyed GET configuration/general) || return 1
  if [[ "$(jq -r '.httpCertificateValidation' <<<"$general")" == DisabledForLocalAddresses ]]; then
    return 0
  fi
  echo "[Cleanuparr] Accepting self-signed certificates on local addresses..."
  general=$(jq -c '.httpCertificateValidation = "DisabledForLocalAddresses"' <<<"$general")
  local response
  if ! response=$(cleanuparr_keyed PUT configuration/general "$general"); then
    echo "[Cleanuparr] WARNING: could not save its general settings: ${response:0:300}"
    return 1
  fi
}

# One connection, a download client or an arr instance, by name. Cleanuparr
# never returns a stored password or API key, so one that exists at the
# right address is tested with the placeholder, which tests the stored one,
# and is left alone when that passes. Otherwise the connection is tested
# with what the files hold now, then created or updated with it.
# Args: label list_path list_key name address_field address test_path
#       save_path secret_field id_field payload
ensure_cleanuparr_connection() {
  local label="$1" list_path="$2" list_key="$3" name="$4" address_field="$5" address="$6"
  local test_path="$7" save_path="$8" secret_field="$9" id_field="${10}" payload="${11}"
  local list existing method=POST response
  list=$(cleanuparr_keyed GET "$list_path") || return 1
  existing=$(jq --arg key "$list_key" --arg name "$name" '.[$key] | map(select(.name == $name)) | first' <<<"$list")
  if [[ "$existing" != null ]]; then
    local id stored_test
    id=$(jq -r '.id' <<<"$existing")
    stored_test=$(jq -c --arg secret "$secret_field" --arg idField "$id_field" --arg id "$id" --arg placeholder "$CLEANUPARR_PLACEHOLDER" '.[$secret] = $placeholder | .[$idField] = $id' <<<"$payload")
    local stored_address
    stored_address=$(jq -r --arg field "$address_field" '.[$field]' <<<"$existing")
    if [[ "${stored_address%/}" == "${address%/}" ]] && cleanuparr_keyed POST "$test_path" "$stored_test" >/dev/null; then
      echo "[Cleanuparr] ${label} already connected, skipping."
      return 0
    fi
    method=PUT
    save_path="${save_path}/${id}"
  fi
  if ! response=$(cleanuparr_keyed POST "$test_path" "$payload"); then
    echo "[Cleanuparr] WARNING: ${label} failed its connection test: ${response:0:300}"
    return 1
  fi
  echo "[Cleanuparr] Connecting ${label}..."
  if ! response=$(cleanuparr_keyed "$method" "$save_path" "$payload"); then
    echo "[Cleanuparr] WARNING: could not save ${label}: ${response:0:300}"
    return 1
  fi
}

# qBittorrent, as the arr apps reach it: its WebUI on gluetun's services
# address, logged in, since qBittorrent lets nothing in without a login.
ensure_cleanuparr_qbittorrent() {
  local host="https://${GLUETUN_SERVICES_IP}:${QBITTORRENT_HTTPS_PORT}" payload
  payload=$(jq -cn --arg host "$host" --arg username "$(cat "$QBITTORRENT_USERNAME_FILE")" --arg password "$(cat "$QBITTORRENT_PASSWORD_FILE")" '{enabled: true, name: "qBittorrent", typeName: "qBittorrent", host: $host, username: $username, password: $password, urlBase: ""}')
  ensure_cleanuparr_connection "qBittorrent" configuration/download_client clients qBittorrent host "$host" \
    configuration/download_client/test configuration/download_client password clientId "$payload"
}

# The instance this script made for an arr app, found by its name, deleted:
# left in place for an app that is gone, Cleanuparr fails every health check
# trying to reach it. Instances added by hand under other names are kept.
# Args: app name reason
remove_cleanuparr_arr() {
  local app="$1" name="$2" reason="$3" list existing response
  if ! list=$(cleanuparr_keyed GET "configuration/${app}"); then
    echo "[Cleanuparr] WARNING: could not list its ${name} instances: ${list:0:300}"
    return 1
  fi
  existing=$(jq --arg key instances --arg name "$name" '.[$key] | map(select(.name == $name)) | first' <<<"$list")
  if [[ "$existing" == null ]]; then
    return 0
  fi
  echo "[Cleanuparr] Removing ${name}, ${reason}..."
  if ! response=$(cleanuparr_keyed DELETE "configuration/${app}/instances/$(jq -r '.id' <<<"$existing")"); then
    echo "[Cleanuparr] WARNING: could not remove ${name}: ${response:0:300}"
    return 1
  fi
}

# An arr app, over HTTPS by its service name, with the key its config.xml
# holds. Removed when its profile is off. Sonarr too, on its HTTPS port,
# although Prowlarr reaches it over plain HTTP: every app serves the stack's
# certificate, which Cleanuparr accepts on local addresses. Cleanuparr only
# reads the version to tell Whisparr 2 from 3. Args: app name url version
ensure_cleanuparr_arr() {
  local app="$1" name="$2" url="$3" version="$4" payload profile
  # A profile missing from .env counts as on, like everywhere else here. One
  # switched off loses its instance, even with its container left behind; an
  # app that is on but has no container yet is left alone until it has one.
  profile=$(env_value "${app^^}_PROFILE" 2>/dev/null) || profile=enabled
  if [[ "$profile" != enabled ]]; then
    remove_cleanuparr_arr "$app" "$name" "its profile is off"
    return
  fi
  if ! podman container exists "$(cname "$app")" 2>/dev/null; then
    return 0
  fi
  payload=$(jq -cn --arg name "$name" --arg url "$url" --arg apiKey "$(get_xml_apikey "configs/${app}/config/config.xml")" --argjson version "$version" '{enabled: true, name: $name, url: $url, apiKey: $apiKey, version: $version}')
  ensure_cleanuparr_connection "$name" "configuration/${app}" instances "$name" url "$url" \
    "configuration/${app}/instances/test" "configuration/${app}/instances" apiKey instanceId "$payload"
}

cleanuparr_queue_cleaner_jq() {
  cat <<'JQ'
.enabled = true |
.failedImport.patternMode = "Include" |
.failedImport.maxStrikes = ([.failedImport.maxStrikes, 3] | max) |
.failedImport.patterns += ($patterns - .failedImport.patterns) |
if .errored and ((.errored.maxStrikes // 0) < 3) then .errored.maxStrikes = 3 | .errored.deletePrivate = false else . end
JQ
}

# The queue cleaner on, striking a failed import whose status message holds
# one of CLEANUPARR_FAILED_IMPORT_PATTERNS, and removing it after three
# strikes, three of its five minute runs: Cleanuparr's minimum. Raising the
# strikes or adding patterns in its UI survives a rerun; the shipped patterns
# are put back. Errored downloads get three strikes too (#654): qBittorrent
# stops a torrent at its first failed write and never retries it, and each
# strike resumes it, the last one removes it from the arr's queue so it is
# searched again. Turning the rule on sets deletePrivate off with it, so a
# dormant setting does not start removing private torrents; three or more
# strikes set in the UI are left as they are. A Cleanuparr older than its
# errored rule (2.10.11) has no such section and is left without one. The
# stalled and metadata strikes keep Cleanuparr's defaults, which are off, and
# the Malware Blocker stays off: qBittorrent's excluded file names already
# keep those files off disk.
ensure_cleanuparr_queue_cleaner() {
  local current wanted
  current=$(cleanuparr_keyed GET configuration/queue_cleaner) || return 1
  wanted=$(jq -c --argjson patterns "$CLEANUPARR_FAILED_IMPORT_PATTERNS" "$(cleanuparr_queue_cleaner_jq)" <<<"$current")
  if [[ "$(jq -c . <<<"$current")" == "$wanted" ]]; then
    return 0
  fi
  echo "[Cleanuparr] Striking failed imports of the excluded file types..."
  local response
  if ! response=$(cleanuparr_keyed PUT configuration/queue_cleaner "$wanted"); then
    echo "[Cleanuparr] WARNING: could not save the queue cleaner: ${response:0:300}"
    return 1
  fi
}

# Runs in the second batch, once the arr jobs are done, so every app it
# connects to is already up. Returns non-zero when any part failed.
wire_cleanuparr() {
  if ! podman container exists "$(cname cleanuparr)" 2>/dev/null; then
    echo "[Cleanuparr] Container doesn't exist, skipping."
    return 0
  fi
  if ! retry 180 "[Cleanuparr]" container_curl cleanuparr -sf -o /dev/null "http://127.0.0.1:${CLEANUPARR_HTTP_PORT}/cleanuparr/health"; then
    echo "[Cleanuparr] Not reachable, skipping."
    return 0
  fi
  if ! ensure_cleanuparr_account || ! ensure_cleanuparr_api_key; then
    echo "[Cleanuparr] WARNING: no usable login, nothing else was wired."
    return 1
  fi
  local failed=0
  ensure_cleanuparr_certificate_validation || failed=1
  # Not with qBittorrent switched off (#656): its connection test would fail
  # against a service that is not there on every run.
  if download_client_off QBITTORRENT_PROFILE; then
    echo "[Cleanuparr] qBittorrent is switched off, so its download client is not wired."
  else
    ensure_cleanuparr_qbittorrent || failed=1
  fi
  ensure_cleanuparr_arr lidarr Lidarr "https://lidarr:${LIDARR_HTTPS_PORT}/lidarr" 3 || failed=1
  ensure_cleanuparr_arr radarr Radarr "https://radarr:${RADARR_HTTPS_PORT}/radarr" 6 || failed=1
  ensure_cleanuparr_arr sonarr Sonarr "https://sonarr:${SONARR_HTTPS_PORT}/sonarr" 4 || failed=1
  ensure_cleanuparr_arr whisparr Whisparr "https://whisparr:${WHISPARR_HTTPS_PORT}/whisparr" 3 || failed=1
  # Retired from the stack (#545); a deployment that ran it still has one.
  remove_cleanuparr_arr readarr Readarr "retired from the stack" || failed=1
  ensure_cleanuparr_queue_cleaner || failed=1
  if [[ "$failed" -ne 0 ]]; then
    echo "[Cleanuparr] WARNING: not everything was wired, see above. Re-run 'make wire_connections'."
    return 1
  fi
  echo "[Cleanuparr] Done."
}

# ---------------------------------------------------------------------------
# Dispatch: alphabetical by service, matching the convention documented in
# docs/ROTATION.md for the sibling rotation scripts.
# ---------------------------------------------------------------------------

# All ten jobs are launched together, immediately after this one combined
# header, and their output streams live rather than being sorted into
# separate per-section headers: every echo in these functions already
# prefixes its own app name (e.g. "[Jellyfin] ..."), so a single stream of
# self-labeled lines from ten concurrent jobs stays readable without needing
# a fixed section to sort each line under. Waiting on the jobs afterward
# just lets the script exit only once everything is actually done; the
# order below doesn't gate when each job's output appears on screen.
echo "======================================================================"
echo " First-run setup, download client wiring, and Prowlarr registration"
echo " (running concurrently; each line is prefixed with its own app name)"
echo "======================================================================"
# Before the jobs, not among them: these may restart Mylar and LazyLibrarian,
# which wire_prowlarr_apps is about to check connectivity against. 3128 is
# jDownloader2's own API port inside gluetun's namespace, which nothing
# publishes or remaps, so only its address can move.
ensure_ini_client_addresses mylar Mylar "$MYLAR_INI" \
  "sab_host=https://${GLUETUN_SERVICES_IP}:${SABNZBD_HTTPS_PORT}/sabnzbd" \
  "qbittorrent_host=https://${GLUETUN_SERVICES_IP}:${QBITTORRENT_HTTPS_PORT}" \
  "jd2_url=http://${GLUETUN_SERVICES_IP}:3128"
ensure_lazylibrarian_settings
ensure_ini_client_addresses lazylibrarian LazyLibrarian "$LAZYLIBRARIAN_INI" \
  "sab_host=https://${GLUETUN_SERVICES_IP}" "sab_port=${SABNZBD_HTTPS_PORT}" \
  "qbittorrent_host=https://${GLUETUN_SERVICES_IP}" "qbittorrent_port=${QBITTORRENT_HTTPS_PORT}"
adopt_seeded_defaults
start_job audiobookshelf ensure_audiobookshelf_setup
start_job calibre ensure_calibre_server_users
start_job calibre-web ensure_calibre_web_setup
start_job jellyfin ensure_jellyfin_setup
start_job lidarr wire_arr_app lidarr lidarr https "$LIDARR_HTTPS_PORT" v1 lidarr music
start_job radarr wire_arr_app radarr radarr https "$RADARR_HTTPS_PORT" v3 radarr movies
start_job sonarr wire_arr_app sonarr sonarr http "$SONARR_HTTP_PORT" v3 sonarr tv
start_job whisparr wire_arr_app whisparr whisparr https "$WHISPARR_HTTPS_PORT" v3 whisparr mature
start_job prowlarr wire_prowlarr_apps
start_job qbittorrent wire_qbittorrent

# A job that died is named in the summary, like an arr job below, rather than
# swallowed: a failed `podman stop` ends Calibre-Web's before its database is
# written (#405), and nothing else would say so.
SETUP_JOB_FAILED=()
for name in audiobookshelf calibre calibre-web jellyfin prowlarr qbittorrent; do
  setup_status=0
  wait_job "$name" || setup_status=$?
  if [[ "$setup_status" -ne 0 ]]; then
    SETUP_JOB_FAILED+=("$name (exit ${setup_status})")
  fi
done

# Each of these four ran wire_arr_app, which reports whether its own download
# clients succeeded (see ARR_JOB_DOWNLOAD_CLIENT_FAILED_BIT above), so their
# status is worth decoding instead of discarding like the jobs above. Only
# the status wire_arr_app could actually have returned for that
# (ARR_JOB_STATUS_BASE plus the bit, so 102) means the job ran to completion
# and a download client failed; anything else non-zero, including a
# signal-terminated job (bash reports those as 128+signal, e.g. 137 for
# SIGKILL, which is also >= ARR_JOB_STATUS_BASE), is a job that died earlier,
# before it could even report which step, and is recorded separately rather
# than decoded incorrectly into a false download-client failure and left out
# of ARR_JOB_FAILED entirely.
readonly ARR_APPS=(lidarr radarr sonarr whisparr)
for name in "${ARR_APPS[@]}"; do
  arr_status=0
  wait_job "$name" || arr_status=$?
  if [[ "$arr_status" -eq $((ARR_JOB_STATUS_BASE + ARR_JOB_DOWNLOAD_CLIENT_FAILED_BIT)) ]]; then
    DOWNLOAD_CLIENT_FAILED+=("$name")
  elif [[ "$arr_status" -ne 0 ]]; then
    ARR_JOB_FAILED+=("$name (exit ${arr_status})")
  fi
done

# The second batch: every arr app's Jellyfin connection, now that the Jellyfin
# job and the arr jobs have all finished (see wire_arr_jellyfin), and
# Cleanuparr, whose connection tests need those apps up.
start_job cleanuparr wire_cleanuparr
start_job lidarr-jellyfin wire_arr_jellyfin lidarr lidarr https "$LIDARR_HTTPS_PORT" v1
start_job radarr-jellyfin wire_arr_jellyfin radarr radarr https "$RADARR_HTTPS_PORT" v3
start_job sonarr-jellyfin wire_arr_jellyfin sonarr sonarr http "$SONARR_HTTP_PORT" v3
start_job whisparr-jellyfin wire_arr_jellyfin whisparr whisparr https "$WHISPARR_HTTPS_PORT" v3
for name in "${ARR_APPS[@]}"; do
  wait_job "${name}-jellyfin" || JELLYFIN_FAILED+=("$name")
done
# wire_cleanuparr names what failed itself.
wait_job cleanuparr || true

# After every job: Audiobookshelf's job is what makes its first API key on a
# fresh stack, which the notifier waits for, and this may restart
# LazyLibrarian, which Prowlarr's job checks connectivity against. The
# default it sets is set up once, so it follows adopt_seeded_defaults too.
wire_lazylibrarian_notifier

if [[ ${#JELLYFIN_FAILED[@]} -gt 0 ]]; then
  echo "[Jellyfin] WARNING: these apps did NOT get their Jellyfin connection wired:"
  for failed in "${JELLYFIN_FAILED[@]}"; do
    echo "[Jellyfin]   - ${failed}"
  done
  echo "[Jellyfin] Re-run 'make wire_connections' once Jellyfin and the app are both up."
fi

if [[ ${#DOWNLOAD_CLIENT_FAILED[@]} -gt 0 ]]; then
  echo "[arr] WARNING: these apps did NOT get a qBittorrent and/or SABnzbd"
  echo "[arr] download client wired:"
  for failed in "${DOWNLOAD_CLIENT_FAILED[@]}"; do
    echo "[arr]   - ${failed}"
  done
  echo "[arr] Check the output above for the first error each one printed."
fi

if [[ ${#SETUP_JOB_FAILED[@]} -gt 0 ]]; then
  echo "[setup] WARNING: these jobs stopped before they finished:"
  for failed in "${SETUP_JOB_FAILED[@]}"; do
    echo "[setup]   - ${failed}"
  done
  echo "[setup] Check the output above for the first error each one printed."
fi

if [[ ${#ARR_JOB_FAILED[@]} -gt 0 ]]; then
  echo "[arr] WARNING: these apps did not finish wiring, and stopped before"
  echo "[arr] their download clients or Jellyfin connection were even attempted:"
  for failed in "${ARR_JOB_FAILED[@]}"; do
    echo "[arr]   - ${failed}"
  done
  echo "[arr] Check the output above for the first error each one printed."
fi

# Sequential, not part of the parallel batch above: this stops/starts the
# mylar container, which would otherwise race with wire_prowlarr_apps'
# concurrent connectivity check against that same container.
ensure_mylar_placeholder_comic

echo ""
echo "======================================================================"
echo " Done. Bazarr's Sonarr/Radarr connections and Mylar/LazyLibrarian's"
echo " qBittorrent/SABnzbd connections are pre-wired via their .example"
echo " templates; only the latter's addresses are kept in step with"
echo " GLUETUN_SERVICES_IP here. See docs/CONNECTIONS.md."
echo "======================================================================"
