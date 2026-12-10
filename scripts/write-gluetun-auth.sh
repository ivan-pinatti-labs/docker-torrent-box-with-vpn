#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
set -euo pipefail

# Usage: ./scripts/write-gluetun-auth.sh [--rotate]
#
# Keeps gluetun's control server private (#667). Without an auth file gluetun
# serves its read routes to anyone who can reach port 8000, and warns on every
# call that this default goes away. With one, every route not named in it
# answers 401. Two clients use it, each with a key of its own:
#
# - qbittorrent_exporter reads GET /v1/portforward for the forwarded port
#   metric. It reads its key from qbittorrent_exporter/api_key on every scrape.
# - nginx serves the read routes at /gluetun/v1/... (docs/APP_LINKS.md). It
#   sends its key from nginx/gluetun.conf, a proxy_set_header line its
#   /gluetun/ location includes.
#
# Everything lives under $CONFIG_FOLDER/gluetun/auth/ (CONFIG_FOLDER read from
# .env the way compose reads it), which gluetun sees as /gluetun/auth/: its
# default HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH is /gluetun/auth/config.toml.
# The two api_key files are what the rest is built from: each is written once
# with a random key when missing, or anew with --rotate, and config.toml and
# the nginx header are rebuilt from them every run. Roles of your own go in
# extra-roles.toml beside them, which config.toml takes in as written.
# gluetun reads config.toml only when it starts, so a changed one takes effect
# at its next restart; nginx reads its header on a reload; the exporter reads
# its key each scrape.
#
# config.toml is held back while a client's container predates the folder it
# reads its key from: `make start` reuses containers, so gluetun would start
# demanding a key that client cannot send. The run says which to recreate.
#
# Mode 644 throughout, the same as every other secret here: rootless podman
# maps the host user to root in the containers, and the exporter runs as
# another user that has to read its key.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
cd "$SCRIPT_DIR/.."

case "$#:${1:-}" in
0:) rotate=0 ;;
1:--rotate) rotate=1 ;;
*)
  echo "Usage: $0 [--rotate]" >&2
  exit 1
  ;;
esac

# shellcheck source=scripts/lib/dotenv.sh
. scripts/lib/dotenv.sh
CONFIG_FOLDER="$(dotenv_lookup CONFIG_FOLDER .env)"
CONTAINER_PREFIX="$(dotenv_lookup CONTAINER_PREFIX .env)"
readonly CONFIG_FOLDER CONTAINER_PREFIX
readonly RUNTIME="${RUNTIME:-podman}"

readonly AUTH_DIR="$CONFIG_FOLDER/gluetun/auth"
readonly EXPORTER_KEY="$AUTH_DIR/qbittorrent_exporter/api_key"
readonly NGINX_KEY="$AUTH_DIR/nginx/api_key"
readonly CONFIG_TOML="$AUTH_DIR/config.toml"
readonly EXTRA_ROLES="$AUTH_DIR/extra-roles.toml"
readonly NGINX_HEADER="$AUTH_DIR/nginx/gluetun.conf"
readonly MARK="# Written by scripts/write-gluetun-auth.sh"

# Whether a client's container exists without the folder its key is mounted
# from. Args: service mount_destination
predates_its_key() {
  local mounts format='{{range .Mounts}}{{.Destination}} {{end}}'
  mounts="$("$RUNTIME" container inspect -f "$format" "$CONTAINER_PREFIX$1" 2>/dev/null)" || return 1
  [[ " $mounts " != *" $2 "* ]]
}

stale=()
if predates_its_key nginx /etc/nginx/gluetun-auth; then
  stale+=(nginx)
fi
if predates_its_key qbittorrent_exporter /run/gluetun-auth; then
  stale+=(qbittorrent_exporter)
fi
# Exit 3, not 1: nothing was written, which the rotation tells apart from a
# write that failed partway.
if [[ "$rotate" -eq 1 && ${#stale[@]} -gt 0 ]]; then
  echo "ERROR: ${stale[*]} predates gluetun's keys and could not send a new one; recreate it first (docs/VPN_PROVIDERS.md)." >&2
  exit 3
fi

umask 022
mkdir -p "$AUTH_DIR/qbittorrent_exporter" "$AUTH_DIR/nginx"

# 48 letters and digits. All of it is read before any of it is cut, so no
# command in the pipe is closed early (pipefail would see that as a failure).
new_key() {
  local raw
  raw="$(head -c 64 /dev/urandom | base64 -w0 | tr -dc 'A-Za-z0-9')"
  printf '%s' "${raw:0:48}"
}

# Writes <content> to <path> unless it already holds exactly that, through a
# temporary file of its own in the same folder, so a reader never sees half
# of it and two runs never share one. Prints what it wrote.
# Args: path content label
write_file() {
  local path="$1" content="$2" label="$3" tmp
  if [[ -f "$path" && "$(cat "$path")" == "$content" ]]; then
    return 0
  fi
  tmp="$(mktemp "$path.XXXXXX")"
  printf '%s\n' "$content" >"$tmp"
  chmod 644 "$tmp"
  mv -f "$tmp" "$path"
  echo "[gluetun] Wrote $label to $path."
}

# Args: path label
ensure_key() {
  local path="$1" label="$2"
  if [[ "$rotate" -eq 1 || ! -s "$path" ]]; then
    write_file "$path" "$(new_key)" "$label"
  fi
}

ensure_key "$EXPORTER_KEY" "a new key for qbittorrent_exporter"
ensure_key "$NGINX_KEY" "a new key for nginx"
exporter_key="$(tr -d '\n' <"$EXPORTER_KEY")"
nginx_key="$(tr -d '\n' <"$NGINX_KEY")"

# The header is harmless before gluetun asks for it, so it is always written.
header="$MARK; included by nginx's /gluetun/ location."
header+=$'\n'"proxy_set_header X-API-Key \"$nginx_key\";"
write_file "$NGINX_HEADER" "$header" "nginx's control server header"

if [[ ${#stale[@]} -gt 0 ]]; then
  echo "[gluetun] Its control server does not take a key yet: ${stale[*]} was created before"
  echo "[gluetun] it had one to send. Run 'make down' then 'make start' once (docs/VPN_PROVIDERS.md)."
  exit 0
fi

# An auth file this script did not write is kept, and its roles stay in force
# as the extra roles, unless there are extra roles already.
if [[ -f "$CONFIG_TOML" && "$(head -n 1 "$CONFIG_TOML")" != "$MARK"* ]]; then
  cp -p "$CONFIG_TOML" "$CONFIG_TOML.bak"
  echo "[gluetun] Kept the auth file already at $CONFIG_TOML as $CONFIG_TOML.bak."
  if [[ ! -e "$EXTRA_ROLES" ]]; then
    cp -p "$CONFIG_TOML" "$EXTRA_ROLES"
    echo "[gluetun] Its roles carry on from $EXTRA_ROLES (docs/VPN_PROVIDERS.md)."
  fi
fi

# One [[roles]] table of config.toml. Built a line at a time, here and above:
# kcov never sees the later lines of a multi line string run
# (docs/TESTING.md). Args: name routes key
role() {
  printf '[[roles]]\nname = "%s"\nroutes = [%s]\nauth = "apikey"\napikey = "%s"' "$1" "$2" "$3"
}

config="$MARK from the api_key files beside it;"
config+=$'\n'"# edit those and extra-roles.toml, not this. Every route not named here answers 401 (#667)."
config+=$'\n\n'"$(role qbittorrent_exporter '"GET /v1/portforward"' "$exporter_key")"
config+=$'\n\n'"$(role nginx '"GET /v1/vpn/status", "GET /v1/portforward", "GET /v1/publicip/ip"' "$nginx_key")"
if [[ -f "$EXTRA_ROLES" ]]; then
  config+=$'\n\n'"$(cat "$EXTRA_ROLES")"
fi
write_file "$CONFIG_TOML" "$config" "gluetun's control server roles"

# A running gluetun keeps the roles it started with, and `make start` does not
# restart it: while config.toml is newer than gluetun's start, every start
# says so, not only the one that changed it. The rotation restarts gluetun
# itself, so only a start says this.
state="$("$RUNTIME" container inspect -f '{{.State.Running}} {{json .State.StartedAt}}' "${CONTAINER_PREFIX}gluetun" 2>/dev/null || true)"
if [[ "$rotate" -eq 0 && "$state" == "true "* ]]; then
  # In nanoseconds: `make start` writes config.toml and starts gluetun within
  # the same second, so whole seconds cannot tell which came first.
  started="$(date -d "$(tr -d '"' <<<"${state#true }")" +%s%N)"
  written="$(stat -c %.9Y "$CONFIG_TOML")"
  if [[ "${written/./}" -gt "$started" ]]; then
    echo "[gluetun] It is still running on its previous roles. Run 'make rotate_api_keys SERVICE=gluetun'"
    echo "[gluetun] to restart it and everything in its network onto new keys (docs/ROTATION.md)."
  fi
fi
