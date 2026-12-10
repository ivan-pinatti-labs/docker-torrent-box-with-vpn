#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
#
# Tests for scripts/write-gluetun-auth.sh. Every line of the script has to run
# in one of them: `make coverage` runs this file under kcov and fails below
# 100%.
#
# The script runs in a scratch repository against the podman stand in of
# tests/unit/stack-stubs.bash, which models the containers that exist; a
# client counts as created with its key folder once a rule answers its
# mounts.

set -o errexit
set -o pipefail
set -o nounset

__script_name=write-gluetun-auth.sh
# shellcheck source=tests/unit/stack-stubs.bash
source "$(dirname "${BASH_SOURCE[0]}")/stack-stubs.bash"

auth=configs/gluetun/auth
key_of() { cat "${__repo}/${auth}/${1}/api_key"; }

install() {
  fresh_repo <<'EOF'
CONTAINER_PREFIX=
CONFIG_FOLDER=./configs
EOF
}

# Both clients exist, each created with its key folder mounted.
clients_with_keys() {
  containers gluetun nginx qbittorrent_exporter
  rule 'container inspect -f \{\{range .Mounts\}\}' 0 '/etc/nginx/gluetun-auth /run/gluetun-auth '
}

install
run --bogus
check "refuses an unknown argument" 1 err "Usage: "
run --rotate extra
check "refuses more than one" 1 err "Usage: "

# A first start, before any container exists.
install
run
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
check "gives the exporter the forwarded port only" 0 "${auth}/config.toml" \
  'name = "qbittorrent_exporter"' 'routes = ["GET /v1/portforward"]' "apikey = \"${exporter}\""
check "gives nginx the three read routes" 0 "${auth}/config.toml" \
  'name = "nginx"' 'routes = ["GET /v1/vpn/status", "GET /v1/portforward", "GET /v1/publicip/ip"]' \
  "apikey = \"${nginx}\""
check "nginx sends its own key" 0 "${auth}/nginx/gluetun.conf" "proxy_set_header X-API-Key \"${nginx}\";"
for file in qbittorrent_exporter/api_key nginx/api_key config.toml nginx/gluetun.conf; do
  if [[ "$(stat -c %a "${__repo}/${auth}/${file}")" != 644 ]]; then
    fail "${file} is mode 644, which the containers' own users can read"
  fi
done
if [[ -n "$(find "${__repo}/${auth}" -name '*.??????')" ]]; then
  fail "no temporary file is left behind"
fi

# Every later start: nothing changes, nothing is said.
clients_with_keys
run
check "a later start keeps both keys" 0 "${auth}/qbittorrent_exporter/api_key" "${exporter}"
check "and nginx's" 0 "${auth}/nginx/api_key" "${nginx}"
refute "writes nothing when nothing changed" out "Wrote"
rule 'StartedAt\}\} gluetun$' 0 'true "2100-01-01T00:00:00Z"'
run
refute "a gluetun started after its roles needs nothing" out "still running on its previous roles"

# A key emptied by hand is written again, and only that one, under a gluetun
# started before it.
rule 'StartedAt\}\} gluetun$' 0 'true "2000-01-01T00:00:00Z"'
: >"${__repo}/${auth}/nginx/api_key"
run
check "rewrites an empty key" 0 out "Wrote a new key for nginx" "Wrote nginx's control server header"
check "and says the running gluetun needs a restart onto it" 0 out \
  "It is still running on its previous roles. Run 'make rotate_api_keys SERVICE=gluetun'"
refute "keeps the other one" out "Wrote a new key for qbittorrent_exporter"
check "the exporter's key is kept" 0 "${auth}/config.toml" "apikey = \"${exporter}\""
run
refute "a start that changes nothing" out "Wrote"
check "still says so until gluetun restarts" 0 out "It is still running on its previous roles."

# Within one second: which came first is told apart below the second.
touch -d '2050-01-01T12:00:00.900Z' "${__repo}/${auth}/config.toml"
rule 'StartedAt\}\} gluetun$' 0 'true "2050-01-01T12:00:00.100Z"'
run
check "roles written later in gluetun's starting second are newer" 0 out "It is still running on its previous roles."
rule 'StartedAt\}\} gluetun$' 0 'true "2050-01-01T12:00:00.950Z"'
run
refute "and roles written earlier in it are not" out "still running on its previous roles"

# --rotate: both new, and the files built from them follow.
nginx="$(key_of nginx)"
run --rotate
check "rotates both keys" 0 out "Wrote a new key for qbittorrent_exporter" "Wrote a new key for nginx"
refute "leaving gluetun's restart to the rotation" out "still running on its previous roles"
if [[ "$(key_of qbittorrent_exporter)" == "${exporter}" || "$(key_of nginx)" == "${nginx}" ]]; then
  fail "--rotate changes both keys"
fi
check "the roles take the new keys" 0 "${auth}/config.toml" \
  "apikey = \"$(key_of qbittorrent_exporter)\"" "apikey = \"$(key_of nginx)\""
check "and so does nginx's header" 0 "${auth}/nginx/gluetun.conf" "\"$(key_of nginx)\""
refute "the old exporter key is gone from the roles" "${auth}/config.toml" "${exporter}"

# Roles of the operator's own: an auth file found there is kept aside, and
# its roles carry on as the extra roles.
install
put "${auth}/config.toml" $'[[roles]]\nname = "mine"'
run
check "an auth file it did not write is kept aside" 0 "${auth}/config.toml.bak" 'name = "mine"'
check "and the run says where it went" 0 out \
  "Kept the auth file already at ./configs/gluetun/auth/config.toml as" "Its roles carry on from"
check "its roles stay in force" 0 "${auth}/config.toml" 'name = "mine"' 'name = "nginx"'
rm "${__repo}/${auth}/config.toml.bak"
run
refute "its own file is not kept aside" out "Kept the auth file"

# Extra roles already there win over a found auth file's.
install
put "${auth}/config.toml" $'[[roles]]\nname = "mine"'
put "${auth}/extra-roles.toml" $'[[roles]]\nname = "monitoring"\nroutes = ["GET /v1/vpn/status"]'
run
check "extra roles are taken in" 0 "${auth}/config.toml" 'name = "monitoring"' 'name = "nginx"'
refute "and kept as they were" out "Its roles carry on"
refute "the found file's are not" "${auth}/config.toml" 'name = "mine"'

# Clients created before their key folder: the keys and the header are
# written, gluetun's roles are not, and a rotation does nothing.
install
containers gluetun nginx qbittorrent_exporter
run
check "the keys are written for the clients to come" 0 "${auth}/nginx/gluetun.conf" "X-API-Key"
check "and the run says what to recreate" 0 out \
  "does not take a key yet: nginx qbittorrent_exporter was created before" \
  "Run 'make down' then 'make start' once"
if [[ -e "${__repo}/${auth}/config.toml" ]]; then
  fail "gluetun is not given roles its clients cannot meet"
fi
nginx="$(key_of nginx)"
run --rotate
check "a rotation stops before anything changes" 3 err \
  "ERROR: nginx qbittorrent_exporter predates gluetun's keys and could not send a new one"
check "so the keys stay" 3 "${auth}/nginx/api_key" "${nginx}"

# CONFIG_FOLDER and CONTAINER_PREFIX read the way compose reads .env.
fresh_repo <<'EOF'
CONTAINER_PREFIX=dev-
CONFIG_FOLDER='./elsewhere'
EOF
containers dev-nginx
run
check "a quoted CONFIG_FOLDER is the folder compose mounts" 0 elsewhere/gluetun/auth/nginx/api_key ""
check "and container names carry CONTAINER_PREFIX" 0 out "does not take a key yet: nginx was created before"

finish
