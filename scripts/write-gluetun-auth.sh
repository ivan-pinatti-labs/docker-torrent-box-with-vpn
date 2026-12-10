#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
set -euo pipefail

# Usage: ./scripts/write-gluetun-auth.sh [--rotate] <config-folder>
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
# Everything lives under <config-folder>/gluetun/auth/, which gluetun sees as
# /gluetun/auth/ (its default HTTP_CONTROL_SERVER_AUTH_CONFIG_FILEPATH is
# /gluetun/auth/config.toml). The two api_key files are what the rest is
# built from: each is written once with a random key when missing, or anew
# with --rotate, and config.toml and the nginx header are rewritten from them
# every run. gluetun reads config.toml only when it starts, so a changed one
# takes effect at its next restart; nginx reads its header on a reload; the
# exporter reads its key each scrape.
#
# Mode 644 throughout, the same as every other secret here: rootless podman
# maps the host user to root in the containers, and the exporter runs as
# another user that has to read its key.

rotate=0
if [[ "${1:-}" == "--rotate" ]]; then
  rotate=1
  shift
fi
if [[ $# -ne 1 ]]; then
  echo "Usage: $0 [--rotate] <config-folder>" >&2
  exit 1
fi

readonly AUTH_DIR="$1/gluetun/auth"
readonly EXPORTER_KEY="$AUTH_DIR/qbittorrent_exporter/api_key"
readonly NGINX_KEY="$AUTH_DIR/nginx/api_key"
readonly CONFIG_TOML="$AUTH_DIR/config.toml"
readonly NGINX_HEADER="$AUTH_DIR/nginx/gluetun.conf"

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
# temporary file in the same folder, so a reader never sees half of it.
# Prints what it wrote. Args: path content label
write_file() {
  local path="$1" content="$2" label="$3"
  if [[ -f "$path" && "$(cat "$path")" == "$content" ]]; then
    return 0
  fi
  printf '%s\n' "$content" >"$path.tmp"
  chmod 644 "$path.tmp"
  mv -f "$path.tmp" "$path"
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

had_config=0
[[ ! -f "$CONFIG_TOML" ]] || had_config=1

# One [[roles]] table of config.toml. Built a line at a time, here and below:
# kcov never sees the later lines of a multi line string run
# (docs/TESTING.md). Args: name routes key
role() {
  printf '[[roles]]\nname = "%s"\nroutes = [%s]\nauth = "apikey"\napikey = "%s"' "$1" "$2" "$3"
}

config="# Written by scripts/write-gluetun-auth.sh from the api_key files beside it;"
config+=$'\n'"# edit those, not this. Every route not named here answers 401 (#667)."
config+=$'\n\n'"$(role qbittorrent_exporter '"GET /v1/portforward"' "$exporter_key")"
config+=$'\n\n'"$(role nginx '"GET /v1/vpn/status", "GET /v1/portforward", "GET /v1/publicip/ip"' "$nginx_key")"
write_file "$CONFIG_TOML" "$config" "gluetun's control server roles"

header="# Written by scripts/write-gluetun-auth.sh; included by nginx's /gluetun/ location."
header+=$'\n'"proxy_set_header X-API-Key \"$nginx_key\";"
write_file "$NGINX_HEADER" "$header" "nginx's control server header"

# gluetun mounts all of <config-folder>/gluetun, so it needs only a restart;
# nginx and the exporter mount their own folders, which a container made
# before them lacks, and `make start` does not recreate containers.
if [[ "$had_config" -eq 0 ]]; then
  echo "[gluetun] Its control server takes a key from its next restart on. An install started"
  echo "[gluetun] before this needs nginx and qbittorrent_exporter recreated once to send one (docs/VPN_PROVIDERS.md)."
fi
