#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Tests for scripts/rotate-api-keys.sh. Every line of the script has to run in
# one of them: `make coverage` runs this file under kcov and fails below 100%.
#
# The script runs in a scratch repository against stand ins for podman and
# the rest (tests/unit/stack-stubs.bash). Each app's API answers through the
# podman stub's rules, keyed on the URL its curl asks for, and every call the
# script makes lands in the stub's log, which the checks below read. The new
# keys come from the openssl stub, numbered from 0001ffff..., in the order the
# script asks for them.

set -o errexit
set -o pipefail
set -o nounset

__script_name=rotate-api-keys.sh
# shellcheck source=tests/unit/stack-stubs.bash
source "$(dirname "${BASH_SOURCE[0]}")/stack-stubs.bash"

key() { printf '%04dffffffffffffffffffffffffffff' "${1}"; }

# The summary's row for a service, keys shown by their first four characters.
row() { printf '%-12s  %-12s  %-12s' "${1}" "${2}****" "${3}****"; }

# The validation's line for a service that passed.
ok() { printf '%-14s  OK' "${1}"; }

# arr_xml <app> <ssl> <port> <ssl port> <url base> [<api key>]
arr_xml() {
  local api_key="${6-old-${1}}"
  put "configs/${1}/config/config.xml" <<EOF
<Config>
  <Port>${3}</Port>
  <SslPort>${4}</SslPort>
  <EnableSsl>${2}</EnableSsl>
  <UrlBase>${5}</UrlBase>
  <ApiKey>${api_key}</ApiKey>
</Config>
EOF
}

# indexers_db <path>: an arr app's database with one indexer pointing at
# NZBHydra2 and one that does not.
indexers_db() {
  mkdir -p "$(dirname "${__repo}/${1}")"
  python3 - "${__repo}/${1}" <<'EOF'
import json, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("CREATE TABLE Indexers (Id INTEGER PRIMARY KEY, Settings TEXT)")
conn.execute("INSERT INTO Indexers VALUES (1, ?)", (json.dumps({"baseUrl": "http://nzbhydra2:5076", "apiKey": "0000hydra"}),))  # pragma: allowlist secret
conn.execute("INSERT INTO Indexers VALUES (2, ?)", (json.dumps({"baseUrl": "http://elsewhere", "apiKey": "other"}),))  # pragma: allowlist secret
conn.commit()
EOF
}

db_settings() {
  python3 -c 'import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute("SELECT Settings FROM Indexers WHERE Id = ?", (sys.argv[2],)).fetchone()[0])' "${__repo}/${1}" "${2}"
}

# A complete deployment: every service enabled, every container present, and
# every config file the script edits in place.
deployment() {
  fresh_repo <<'EOF'
CONTAINER_PREFIX=
JELLYFIN_HTTP_PORT=8096
JELLYFIN_BASE_URL=/jellyfin
BAZARR_HTTP_PORT=6767
LAZYLIBRARIAN_HTTP_PORT=5299
SONARR_PROFILE=enabled
RADARR_PROFILE=enabled
LIDARR_PROFILE=enabled
WHISPARR_PROFILE=enabled
PROWLARR_PROFILE=enabled
BAZARR_PROFILE=enabled
LAZYLIBRARIAN_PROFILE=enabled
MYLAR_PROFILE=enabled
NZBHYDRA2_PROFILE=enabled
JELLYFIN_PROFILE=enabled
CLEANUPARR_PROFILE=enabled
CLEANUPARR_HTTP_PORT=11011
CONFIG_FOLDER=./configs
GLUETUN_PROFILE=enabled
EOF
  containers sonarr radarr lidarr whisparr prowlarr bazarr lazylibrarian mylar nzbhydra2 jellyfin homepage cleanuparr
  arr_xml sonarr False 8989 9898 ""
  arr_xml radarr True 7878 7879 /radarr/
  arr_xml lidarr True 8686 8687 lidarr
  arr_xml whisparr True 6969 6970 whisparr
  arr_xml prowlarr True 9696 9697 prowlarr
  put configs/bazarr/config/config/config.yaml '{"auth": {"apikey": "old-bazarr"}, "sonarr": {"apikey": "old-sonarr"}, "radarr": {"apikey": "old-radarr"}}' # pragma: allowlist secret

  put configs/recyclarr/config/secrets.yml '{"sonarr_apikey": "old-sonarr", "radarr_apikey": "old-radarr"}' # pragma: allowlist secret
  put configs/lazylibrarian/config/config.ini <<'EOF'
[General]
api_key = old-lazylibrarian
[Torznab_0]
host = https://prowlarr:9697/prowlarr/1/
api = old-prowlarr
[Newznab_0]
host = http://nzbhydra2:5076
api = 0000hydra
[Newznab_1]
host = http://elsewhere
api = untouched
EOF
  put configs/mylar/config/mylar/config.ini <<'EOF'
[Interface]
api_key = old-mylar
enable_https = True
http_port = 8090
http_root = mylar/
[Newznab]
extra_newznabs = nzbhydra2, http://nzbhydra2:5076/nzbhydra2, 1, 0000hydra, 0
EOF
  put configs/nzbhydra2/config/nzbhydra.yml '{"main": {"apiKey": "{OBF}old", "port": 5076, "ssl": true, "urlBase": "nzbhydra2"}}'
  put configs/jellyfin/secrets/api_key.txt old-jellyfin
  indexers_db configs/sonarr/config/sonarr.db
  indexers_db configs/whisparr/config/whisparr3.db
  # Prowlarr's applications, without one for Mylar.
  rule 'prowlarr curl -sk -H .*/prowlarr/api/v1/applications$' 0 '[
    {"id": 1, "name": "Sonarr", "fields": [{"name": "apiKey", "value": "old-sonarr"}, {"name": "baseUrl", "value": "x"}]},
    {"id": 2, "name": "Radarr", "fields": [{"name": "apiKey", "value": "old-radarr"}]},
    {"id": 3, "name": "Lidarr", "fields": [{"name": "apiKey", "value": "old-lidarr"}]},
    {"id": 5, "name": "Whisparr", "fields": [{"name": "apiKey", "value": "old-whisparr"}]},
    {"id": 6, "name": "LazyLibrarian", "fields": [{"name": "apiKey", "value": "old-lazylibrarian"}]}]'
  # Each arr app's indexers, one pushed by Prowlarr and one added by hand.
  local indexers='[
    {"id": 7, "name": "Archive (Prowlarr)", "fields": [{"name": "baseUrl", "value": "https://prowlarr:9697/prowlarr/1/"}, {"name": "apiKey", "value": "old-prowlarr"}]},
    {"id": 8, "name": "By hand", "fields": [{"name": "baseUrl", "value": "https://elsewhere/"}]},
    {"id": 9, "name": "No fields"}]'
  rule 'curl -sk --fail -H X-Api-Key: \S+ \S+/indexer$' 0 "${indexers}"
  # Each arr app's connections, a Jellyfin one with its key masked the way the
  # API answers.
  rule 'curl -sk --fail --max-time 30 -H X-Api-Key: \S+ \S+/notification$' 0 '[
    {"id": 4, "implementation": "MediaBrowser", "fields": [{"name": "host", "value": "jellyfin"}, {"name": "apiKey", "value": "********"}]},
    {"id": 5, "implementation": "Discord"}]'
  rule '/System/Info/Public$' 0 '{"StartupWizardCompleted": true}'
  rule 'curl -s --fail -H Authorization: MediaBrowser Token="old-jellyfin" \S+/Auth/Keys$' 0 \
    '{"Items": [{"AccessToken": "old-jellyfin", "DateCreated": "1"}, {"AccessToken": "new-jellyfin", "DateCreated": "3"}, {"AccessToken": "other", "DateCreated": "2"}]}'
  rule 'lazylibrarian/api\?cmd=getVersion' 0 '{"Success": true}'
  rule 'mylar curl -sk https://127.0.0.1:8090/mylar/api\?cmd=getVersion' 0 '{"success": true}'
  rule 'nzbhydra2 curl -sk https://127.0.0.1:5076/nzbhydra2/api\?t=caps' 0 '<caps/>'
  # Cleanuparr, wired, with an instance of every arr app but Lidarr. Its
  # answers are the body, then the status curl's -w appends.
  put configs/cleanuparr/secrets/api_key.txt old-cleanuparr
  rule 'cleanuparr curl -sS -X GET .*/cleanuparr/api/configuration/[a-z]+$' 0 $'{"instances": [
    {"id": "sonarr-id", "name": "Sonarr", "url": "https://sonarr:9899/sonarr", "apiKey": "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022", "version": 4},
    {"id": "radarr-id", "name": "Radarr"}, {"id": "whisparr-id", "name": "Whisparr"}]}\n200'
  rule 'cleanuparr curl -sS -X PUT .*/cleanuparr/api/configuration/[a-z]+/instances/[a-z]+-id$' 0 $'{}\n200'
  rule 'cleanuparr curl -sS -X POST .*X-Api-Key: old-cleanuparr .*/cleanuparr/api/account/api-key/regenerate$' 0 \
    $'{"apiKey": "new-cleanuparr"}\n200' # pragma: allowlist secret
  rule 'cleanuparr curl -sS -X GET .*X-Api-Key: new-cleanuparr .*/cleanuparr/api/account$' 0 $'{"username": "cleanuparr"}\n200'
}

# Arguments.
deployment
run
check "refuses to run without a target" 1 err "Usage: "

deployment
run sonarr radarr
check "refuses more than one target" 1 err "Usage: "

deployment
run everything
check "rejects an unknown target" 1 err "Unknown target: everything"

# The whole stack, on a podman that refuses restart on health failure (#608).
deployment
rule '^podman update --help' 0 '      --health-on-failure string'
rule 'compose.service=homepage --format' 0 'homepage-id'
rule '^podman container inspect .* homepage-id$' 0 'none|healthy'
rule '^podman update --health-on-failure=restart' 125 ''
run all
check "all rotates every service" 0 out \
  "$(row sonarr old- 0001)" "$(row radarr old- 0002)" "$(row lidarr old- 0003)" \
  "$(row whisparr old- 0004)" "$(row prowlarr old- 0005)" \
  "$(row bazarr old- 0006)" "$(row lazylibrarian old- 0007)" "$(row mylar old- 0008)" \
  "$(row nzbhydra2 0005 0009)" "$(row jellyfin old- new-)" "$(row cleanuparr old- new-)"
check "all validates every new key" 0 out \
  "$(ok sonarr)" "$(ok radarr)" "$(ok lidarr)" "$(ok whisparr)" "$(ok prowlarr)" \
  "$(ok bazarr)" "$(ok lazylibrarian)" "$(ok mylar)" "$(ok nzbhydra2)" "$(ok jellyfin)" "$(ok cleanuparr)"
check "Cleanuparr's new key is saved" 0 configs/cleanuparr/secrets/api_key.txt new-cleanuparr
if [[ "$(stat -c %a "${__repo}/configs/cleanuparr/secrets/api_key.txt")" != 600 ]]; then
  fail "Cleanuparr's key is readable only by its owner"
fi
check "its regeneration has no deadline" 0 log "cleanuparr curl -sS -X POST -w \n%{http_code} -H X-Api-Key: old-cleanuparr"
check "Cleanuparr's arr instances get the new keys" 0 out \
  "[Cleanuparr] Updating Sonarr's API key..." "[Cleanuparr] Updating Whisparr's API key..." \
  "[Cleanuparr] No Lidarr instance to update, skipping."
check "sent back as read, with the new key" 0 log \
  "{\"id\":\"sonarr-id\",\"name\":\"Sonarr\",\"url\":\"https://sonarr:9899/sonarr\",\"apiKey\":\"$(key 1)\",\"version\":4}" \
  "/cleanuparr/api/configuration/sonarr/instances/sonarr-id"
check "the new ApiKey is in config.xml" 0 configs/sonarr/config/config.xml "<ApiKey>$(key 1)</ApiKey>"
check "the new key is the homepage secret" 0 configs/sonarr/secrets/api_key.txt "$(key 1)"
check "Bazarr learns Sonarr's and Radarr's keys and its own" 0 configs/bazarr/config/config/config.yaml \
  "\"apikey\": \"$(key 1)\"" "\"apikey\": \"$(key 2)\"" "\"apikey\": \"$(key 6)\""
check "recyclarr learns Sonarr's and Radarr's keys" 0 configs/recyclarr/config/secrets.yml \
  "\"sonarr_apikey\": \"$(key 1)\"" "\"radarr_apikey\": \"$(key 2)\""
check "LazyLibrarian gets its own key, Prowlarr's and NZBHydra2's" 0 configs/lazylibrarian/config/config.ini \
  "api_key = $(key 7)" "api = $(key 5)" "api = $(key 9)" "api = untouched"
check "Mylar gets its own key and NZBHydra2's" 0 configs/mylar/config/mylar/config.ini \
  "api_key = $(key 8)" "http://nzbhydra2:5076/nzbhydra2, 1, $(key 9), 0"
check "NZBHydra2's key is written plain" 0 configs/nzbhydra2/config/nzbhydra.yml "\"apiKey\": \"$(key 9)\""
if [[ "$(db_settings configs/sonarr/config/sonarr.db 1)" != *"$(key 9)"* || "$(db_settings configs/whisparr/config/whisparr3.db 2)" != *other* ]]; then
  fail "only the NZBHydra2 indexer row changes"
fi
check "Prowlarr's application for Sonarr gets the new key" 0 log \
  "podman exec prowlarr curl -sk --fail -X PUT -H X-Api-Key: old-prowlarr -H Content-Type: application/json -d {\n  \"id\": 1,\n  \"name\": \"Sonarr\",\n  \"fields\": [\n    {\n      \"name\": \"apiKey\",\n      \"value\": \"$(key 1)\"" \
  "https://127.0.0.1:9697/prowlarr/api/v1/applications/1?forceSave=true"
check "an app without a Prowlarr application is skipped" 0 out "[Prowlarr] No application entry named 'Mylar', skipping."
check "Prowlarr's new key reaches the indexers it pushed" 0 out \
  "[Prowlarr] Updated sonarr's indexer 'Archive (Prowlarr)' with the new API key." \
  "[Prowlarr] Updated LazyLibrarian's Torznab entry with the new API key."
refute "hand added indexers keep their key" out "indexer 'By hand'"
check "the arr apps are reached where their config.xml says" 0 log \
  "http://127.0.0.1:8989/api/v3/health" "https://127.0.0.1:7879/radarr/api/v3/health" \
  "https://127.0.0.1:8687/lidarr/api/v1/health"
check "Mylar is stopped without the long timeout" 0 log "podman stop mylar"
check "the others get the long timeout" 0 log "podman stop --time 60 sonarr"
check "Jellyfin's new key replaces the old one" 0 configs/jellyfin/secrets/api_key.txt new-jellyfin
check "Jellyfin's old key is revoked" 0 log "-X DELETE -H Authorization: MediaBrowser Token=\"new-jellyfin\" http://127.0.0.1:8096/jellyfin/Auth/Keys/old-jellyfin"
check "every arr app's Jellyfin connection gets the new key" 0 out \
  "[Jellyfin] Updated sonarr's Jellyfin connection with the new API key." \
  "[Jellyfin] Updated radarr's Jellyfin connection with the new API key." \
  "[Jellyfin] Updated lidarr's Jellyfin connection with the new API key." \
  "[Jellyfin] Updated whisparr's Jellyfin connection with the new API key."
check "the connection is saved with the new key, where config.xml says the app is" 0 log \
  "podman exec sonarr curl -sk --fail --max-time 30 -X PUT -H X-Api-Key: $(key 1) -H Content-Type: application/json -d {\n  \"id\": 4,\n  \"implementation\": \"MediaBrowser\",\n  \"fields\": [\n    {\n      \"name\": \"host\",\n      \"value\": \"jellyfin\"\n    },\n    {\n      \"name\": \"apiKey\",\n      \"value\": \"new-jellyfin\"" \
  "http://127.0.0.1:8989/api/v3/notification/4?forceSave=true" \
  "https://127.0.0.1:8687/lidarr/api/v1/notification/4?forceSave=true"
put_line="$(grep -n 'sonarr curl -sk --fail --max-time 30 -X PUT .*/notification/4' "${__state}/log" | cut -d: -f1)"
revoke_line="$(grep -n 'Auth/Keys/old-jellyfin' "${__state}/log" | cut -d: -f1)"
if [[ -z "${put_line}" || -z "${revoke_line}" || "${put_line}" -gt "${revoke_line}" ]]; then
  fail "the connections move to the new key before the old one is revoked"
fi
check "homepage is recreated" 0 log "podman-compose --file docker-compose.yml --profile enabled up -d --force-recreate homepage"
check "the recreated homepage gets restart on health failure back" 0 log \
  "podman update --health-on-failure=restart homepage-id"
check "a refusal is only a warning" 0 err \
  "WARNING: restart on health failure is not set on homepage; run make start to set it."
check "permissions are repaired" 0 log "permissions.py repair --runtime podman --recursive"

# Each service on its own.
for service in sonarr radarr lidarr whisparr prowlarr bazarr lazylibrarian mylar nzbhydra2 jellyfin cleanuparr; do
  deployment
  run "${service}"
  check "${service} rotates on its own" 0 out "$(ok "${service}")"
  if [[ "$(grep -c '  OK$' "${__scratch}/out")" -ne 1 ]]; then
    fail "${service} on its own validates only itself"
  fi
done

# Containers prefixed for a second checkout.
deployment
sed -i 's/^CONTAINER_PREFIX=$/CONTAINER_PREFIX=dev-/' "${__repo}/.env"
containers dev-bazarr
run bazarr
check "container names carry CONTAINER_PREFIX" 0 log "podman stop --time 60 dev-bazarr" "podman start dev-bazarr"
refute "no homepage, no recreate" log "podman-compose"

# A .env seeded before CONTAINER_PREFIX existed takes .env.example's (#299).
unset CONTAINER_PREFIX
deployment
sed -i '/^CONTAINER_PREFIX=/d' "${__repo}/.env"
put .env.example "CONTAINER_PREFIX=dev-"
containers dev-bazarr
run bazarr
check "a key .env lacks comes from .env.example" 0 log "podman stop --time 60 dev-bazarr"
containers live-bazarr
CONTAINER_PREFIX=live- run bazarr
check "a value make passes down comes before .env.example's" 0 log "podman stop --time 60 live-bazarr"

# A key in neither file is named, rather than ending the run silently.
rm "${__repo}/.env.example"
run bazarr
check "a key in neither file is named" 1 err "ERROR: CONTAINER_PREFIX is set in neither .env nor .env.example, nor in the environment."

# Profiles and containers.
deployment
sed -i 's/^SONARR_PROFILE=enabled$/SONARR_PROFILE=disabled/' "${__repo}/.env"
containers radarr lidarr whisparr bazarr lazylibrarian mylar nzbhydra2 jellyfin
rule '/System/Info/Public$' 0 '{"StartupWizardCompleted": false}'
run all
check "all skips a disabled service" 0 out "[sonarr] Skipped, SONARR_PROFILE is disabled"
check "all skips a missing container" 0 out "[prowlarr] Skipped, container doesn't exist"
check "no Prowlarr, no application update" 0 out \
  "[Prowlarr] Container doesn't exist, skipping application update for 'Radarr'."
check "Jellyfin waits for its setup wizard" 0 out "[Jellyfin] Setup wizard not completed yet, skipping API key rotation."

run sonarr
check "a disabled service cannot be named" 1 err "ERROR: SONARR_PROFILE is disabled in .env; not rotating sonarr"

run prowlarr
check "a missing container cannot be named" 1 err "ERROR: container 'prowlarr' doesn't exist; not rotating it"

# Prowlarr down: the first wait spends the whole budget, the rest one check.
deployment
rule 'prowlarr curl .*/system/status$' 7 ""
run all
check "a Prowlarr that never answers is skipped" 0 out \
  "[Prowlarr] Didn't come up in time, skipping application update for 'Sonarr'." \
  "[Prowlarr] Didn't come back up with the new key in time, skipping indexer key propagation."
# 24 tries over the first 120s, then one each for Radarr, Lidarr, Whisparr,
# Prowlarr's own propagation, LazyLibrarian and Mylar.
if [[ "$(grep -c 'prowlarr/api/v1/system/status' "${__state}/log")" -ne 30 ]]; then
  fail "only the first wait is a long one: Prowlarr's status asked $(grep -c 'prowlarr/api/v1/system/status' "${__state}/log") times"
fi

# Prowlarr's own rotation, against apps that are missing or not answering.
deployment
containers sonarr radarr lidarr whisparr prowlarr homepage
arr_xml whisparr True 6969 6970 whisparr ""
rule 'radarr curl -sk --fail -H X-Api-Key: \S+ \S+/indexer$' 22 ""
rule 'lidarr curl -sk --fail -X PUT' 22 ""
run prowlarr
check "an indexer that will not take the key is reported" 0 out \
  "[Prowlarr] WARNING: failed to update lidarr's indexer 'Archive (Prowlarr)' with the new API key."
refute "an app without a key is left alone" log "whisparr curl"
refute "LazyLibrarian without a container is left alone" out "LazyLibrarian's Torznab"

# The container disappears between the checks.
deployment
containers sonarr
rule '^podman container exists prowlarr$' 0 "" 1
run prowlarr
check "Prowlarr gone before propagation skips it" 0 out "$(row prowlarr old- 0001)"
refute "and nothing is re-synced" log "ApplicationIndexerSync"

# A container that will not start again.
deployment
rule '^podman start sonarr$' 125 "" 2
rule '^podman stop --time 60 radarr$' 0 ""
run all
check "a start that fails is retried" 0 out "$(row sonarr old- 0001)"
check "a container still running is not started again" 0 out "$(row radarr old- 0002)"
refute "radarr was never down" log "podman start radarr"

deployment
rule '^podman start sonarr$' 125 ""
run sonarr
check "a start that keeps failing is reported" 0 err "ERROR: could not start: sonarr"

# config.xml that does not take the new key.
deployment
touch "${__state}/xmlstarlet-noop"
run radarr
check "an ApiKey that did not change stops the run" 1 err "[Radarr] ERROR: ApiKey did not update as expected in configs/radarr/config/config.xml"
check "and the app is started again" 1 log "podman start radarr"

# Apps that have not finished their first boot, and files not there.
deployment
put configs/lazylibrarian/config/config.ini "[General]"
put configs/mylar/config/mylar/config.ini "[Interface]"
rm "${__repo}/configs/recyclarr/config/secrets.yml"
run all
check "LazyLibrarian without an api_key is skipped" 0 out "[LazyLibrarian] No api_key in config.ini yet (let it finish its first boot), skipping."
check "Mylar without an api_key is skipped" 0 out "[Mylar] No api_key in config.ini yet (let it finish its first boot), skipping."
check "no recyclarr secrets, nothing to update" 0 out "[recyclarr] configs/recyclarr/config/secrets.yml doesn't exist, skipping."

# Jellyfin that does not hand out a new key.
deployment
rule 'Auth/Keys$' 0 '{"Items": [{"AccessToken": "old-jellyfin", "DateCreated": "1"}]}'
run jellyfin
check "no new Jellyfin key is fatal" 1 err "[Jellyfin] ERROR: could not obtain the newly created API key"

# Jellyfin's new key, against arr apps that cannot all take it.
deployment
containers radarr lidarr whisparr jellyfin
arr_xml lidarr True 8686 8687 lidarr ""
rule 'radarr curl -sk --fail --max-time 30 -o /dev/null .*/notification$' 7 ""
rule 'whisparr curl -sk --fail --max-time 30 -X PUT' 22 ""
run jellyfin
check "an arr app that does not answer, list or take the key is reported" 0 out \
  "[Jellyfin] WARNING: radarr did not answer, so its Jellyfin connection still holds the old key." \
  "[Jellyfin] WARNING: whisparr refused the new key, so its Jellyfin connection still holds the old key."
check "and the old key is revoked all the same" 0 log "http://127.0.0.1:8096/jellyfin/Auth/Keys/old-jellyfin"
refute "an arr app without a container is left alone" log "sonarr curl"
check "an arr app without a key is reported" 0 out \
  "[Jellyfin] WARNING: lidarr has no API key in configs/lidarr/config/config.xml, so its Jellyfin connection still holds the old key."
refute "and left alone" log "lidarr curl"

# An arr app that answers but will not list its connections.
deployment
containers sonarr jellyfin
rule 'sonarr curl -sk --fail --max-time 30 -H X-Api-Key: \S+ \S+/notification$' 22 ""
run jellyfin
check "an arr app that does not list its connections is reported" 0 out \
  "[Jellyfin] WARNING: sonarr did not list its connections, so its Jellyfin connection still holds the old key."

# An arr app whose connections hold no Jellyfin one is left alone.
deployment
containers sonarr jellyfin
rule 'sonarr curl -sk --fail --max-time 30 -H X-Api-Key: \S+ \S+/notification$' 0 '[{"id": 5, "implementation": "Discord"}]'
run jellyfin
check "and Jellyfin's rotation completes" 0 out "$(ok jellyfin)"
refute "an app without a Jellyfin connection is left alone" out "Updated sonarr's Jellyfin connection"
refute "and no connection is sent" log "sonarr curl -sk --fail --max-time 30 -X PUT"

# homepage that will not recreate.
deployment
rule '^podman-compose ' 1 ""
run bazarr
check "homepage that will not recreate fails the run" 1 err "ERROR: homepage still would not recreate after retries"

# Cleanuparr refusing its own key, then an instance update.
deployment
rule 'cleanuparr curl -sS -X POST .*/cleanuparr/api/account/api-key/regenerate$' 0 $'{"title": "Unauthorized"}\n401'
run cleanuparr
check "a refused Cleanuparr key stops its rotation" 1 err \
  "ERROR: [Cleanuparr] the key in configs/cleanuparr/secrets/api_key.txt was refused: {\"title\": \"Unauthorized\"}"
check "and the key file is left as it was" 1 configs/cleanuparr/secrets/api_key.txt old-cleanuparr
deployment
rule 'cleanuparr curl -sS -X PUT .*/configuration/radarr/instances/radarr-id$' 0 $'{"title": "refused"}\n500'
run radarr
check "an instance that will not take the key is reported" 0 err \
  "[Cleanuparr] WARNING: could not update Radarr's API key; run 'make wire_connections' to save it."
check "and each update call has a deadline" 0 log "cleanuparr curl -sS -X PUT -w \n%{http_code} --max-time 30 "
deployment
rule 'cleanuparr curl -sS -X GET .*/cleanuparr/api/configuration/radarr$' 0 $'{"title": "Unauthorized"}\n401'
run radarr
check "an instance list Cleanuparr will not give is reported" 0 err \
  "[Cleanuparr] WARNING: could not list its Radarr instances, so their API key was not updated; run 'make wire_connections' to save it."
refute "and nothing is sent" log "cleanuparr curl -sS -X PUT"

# Keys the services do not accept afterwards.
deployment
rule 'lazylibrarian/api\?cmd=getVersion' 0 "Incorrect API key"
rule 'mylar curl -sk https://127.0.0.1:8090/mylar/api\?cmd=getVersion' 0 "Invalid apikey"
rule 'nzbhydra2 curl -sk https://127.0.0.1:5076/nzbhydra2/api\?t=caps' 0 '<error code="100"/>'
put configs/nzbhydra2/config/nzbhydra.yml '{"main": {"apiKey": "{OBF}old", "port": 5076, "urlBase": null}}'
run all
check "keys the services refuse fail validation" 1 err "ERROR: validation failed for: lazylibrarian mylar nzbhydra2"
check "NZBHydra2 without ssl or urlBase is plain http at the root" 1 log "nzbhydra2 curl -sk http://127.0.0.1:5076/api?t=caps"

# A `podman stop` that fails ends the rotation before the file is edited
# under an app still running (#405).
deployment
rule '^podman stop --time 60 bazarr$' 125 ""
run bazarr
check "a failed stop ends the rotation" 125 log "podman stop --time 60 bazarr"
check "before Bazarr's config is edited" 125 configs/bazarr/config/config/config.yaml '"apikey": "old-bazarr"' # pragma: allowlist secret
refute "nor is Bazarr started again" log "podman start bazarr"

# gluetun's control server keys (#667), only when named. Its clients were
# created with their key folders mounted; qBittorrent shares gluetun's network
# by its ID, Sonarr (routed by VPN_ON) by its name, and Radarr does not.
gluetun_clients() {
  containers gluetun nginx qbittorrent sonarr radarr
  rule 'container inspect -f \{\{range .Mounts\}\}' 0 '/etc/nginx/gluetun-auth /run/gluetun-auth '
  rule '^podman ps --format' 0 $'gluetun\nnginx\nqbittorrent\nsonarr\nradarr'
  rule 'inspect -f \{\{.Id\}\} gluetun$' 0 'gluetun-id'
  rule 'NetworkMode\}\} qbittorrent$' 0 'container:gluetun-id'
  rule 'NetworkMode\}\} sonarr$' 0 'container:gluetun'
  rule 'NetworkMode\}\} radarr$' 0 'bridge'
  # gluetun refuses a request without a key.
  rule 'wget -q -O /dev/null http://127.0.0.1:8000/' 1 ''
}
deployment
gluetun_clients
put configs/gluetun/auth/qbittorrent_exporter/api_key old-gluetun
run all
refute "all leaves gluetun's keys alone" log "podman restart gluetun"

run gluetun
exporter="$(cat "${__repo}/configs/gluetun/auth/qbittorrent_exporter/api_key")"
nginx="$(cat "${__repo}/configs/gluetun/auth/nginx/api_key")"
check "gluetun rotates when named" 0 out "$(row gluetun old- "${exporter:0:4}")" "$(ok gluetun)"
check "gluetun restarts to read the new roles, and everything in its network with it" 0 log \
  "podman exec nginx nginx -s reload" "podman restart gluetun" \
  "podman restart qbittorrent" "podman restart sonarr"
refute "a container on its own network is left alone" log "podman restart radarr"
refute "and so is gluetun's own" log "podman restart nginx"
check "both new keys are tried against gluetun" 0 log \
  "podman exec gluetun wget -q -O /dev/null --header X-API-Key: ${exporter} http://127.0.0.1:8000/v1/portforward" \
  "podman exec gluetun wget -q -O /dev/null --header X-API-Key: ${nginx} http://127.0.0.1:8000/v1/vpn/status"
check "nginx sends the new key" 0 configs/gluetun/auth/nginx/gluetun.conf "\"${nginx}\""
reload_line="$(grep -n 'nginx -s reload' "${__state}/log" | cut -d: -f1)"
restart_line="$(grep -n 'podman restart gluetun' "${__state}/log" | cut -d: -f1)"
if [[ -z "${reload_line}" || -z "${restart_line}" || "${reload_line}" -gt "${restart_line}" ]]; then
  fail "nginx takes the new header before gluetun restarts"
fi

# No nginx running, no key before, and a gluetun that does not come back.
deployment
containers gluetun
rule 'wget -q -O /dev/null http://127.0.0.1:9999/$' 1 ""
run gluetun
check "a gluetun that stays unhealthy fails the run" 1 err \
  "ERROR: gluetun did not come back healthy after its restart; see 'podman logs gluetun'"
refute "no nginx, no reload" log "nginx -s reload"

# Its dependents move to the new namespace all the same.
deployment
gluetun_clients
rule 'wget -q -O /dev/null http://127.0.0.1:9999/$' 1 ""
run gluetun
check "an unhealthy gluetun's dependents are restarted before the run fails" 1 log \
  "podman restart qbittorrent" "podman restart sonarr"

# A key that cannot be written: the one already written is put back. mktemp
# fails for nginx's key only, after the exporter's has been replaced.
deployment
gluetun_clients
put configs/gluetun/auth/qbittorrent_exporter/api_key old-gluetun
put configs/gluetun/auth/nginx/api_key old-nginx
printf '#!/usr/bin/env bash\n[[ "$*" == *nginx/api_key.* ]] && exit 1\nexec /usr/bin/mktemp "$@"\n' >"${__bin}/mktemp"
chmod +x "${__bin}/mktemp"
run gluetun
rm "${__bin}/mktemp"
check "a key write that fails puts the old keys back" 1 err \
  "ERROR: the new keys could not all be written, so gluetun's old keys are back in ./configs/gluetun/auth."
check "the exporter's among them" 1 configs/gluetun/auth/qbittorrent_exporter/api_key old-gluetun
refute "and gluetun is left running" log "podman restart gluetun"

# An nginx that will not reload fails validation, though gluetun takes the keys.
deployment
gluetun_clients
rule 'nginx -s reload$' 1 ""
run gluetun
check "an nginx that will not reload fails validation" 1 err \
  "WARNING: nginx refused to reload; /gluetun/ answers 401 until it does." \
  "ERROR: validation failed for: gluetun"

deployment
gluetun_clients
rule 'X-API-Key' 1 ""
run gluetun
check "keys gluetun does not take fail validation" 1 err "ERROR: validation failed for: gluetun"

deployment
gluetun_clients
rule 'wget -q -O /dev/null http://127.0.0.1:8000/' 0 ''
run gluetun
check "a gluetun that answers without a key fails validation" 1 err "ERROR: validation failed for: gluetun"

# A container in gluetun's network that will not restart does not keep the
# next one from it.
deployment
gluetun_clients
rule '^podman restart qbittorrent$' 125 ''
run gluetun
check "a dependent that will not restart is reported" 1 err \
  "ERROR: could not restart qbittorrent, still on gluetun's old network; restart it by hand."
check "after the others are restarted" 1 log "podman restart sonarr"

deployment
gluetun_clients
rule '^podman ps --format' 125 ''
run gluetun
check "a podman that cannot list the containers stops the run" 125 log "podman ps --format"
refute "rather than passing validation" out "$(ok gluetun)"

# A gluetun that will not restart keeps its old keys, so its clients do too.
deployment
gluetun_clients
put configs/gluetun/auth/qbittorrent_exporter/api_key old-gluetun
put configs/gluetun/auth/nginx/api_key old-nginx
rule '^podman restart gluetun$' 125 ""
run gluetun
check "a gluetun that will not restart gets its old keys back" 1 err \
  "ERROR: gluetun would not restart, so gluetun's old keys are back in ./configs/gluetun/auth."
check "the exporter's" 1 configs/gluetun/auth/qbittorrent_exporter/api_key old-gluetun
check "and nginx's, which it reloads again" 1 configs/gluetun/auth/nginx/gluetun.conf '"old-nginx"'
if [[ "$(grep -c 'nginx -s reload' "${__state}/log")" -ne 2 ]]; then
  fail "nginx reloads onto the new header, then back onto the old one"
fi

# A client made before its key folder: nothing is rotated, and no file is
# written, not even a key that was missing.
deployment
containers gluetun nginx
put configs/gluetun/auth/qbittorrent_exporter/api_key old-gluetun
run gluetun
check "a client without its key folder stops the rotation" 1 err \
  "ERROR: nginx predates gluetun's keys and could not send a new one; recreate it first"
refute "before gluetun restarts" log "podman restart gluetun"
refute "with nothing to put back" err "old keys are back"
if [[ -e "${__repo}/configs/gluetun/auth/nginx/api_key" ]]; then
  fail "the missing nginx key is not written by the refused rotation"
fi

deployment
sed -i 's/^GLUETUN_PROFILE=enabled$/GLUETUN_PROFILE=disabled/' "${__repo}/.env"
run gluetun
check "a disabled gluetun cannot be named" 1 err "ERROR: GLUETUN_PROFILE is disabled in .env; not rotating gluetun"

finish
