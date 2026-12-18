# SPDX-License-Identifier: Apache-2.0
# Copyright 2022 Ivan Pinatti
# GNU Make reads the whole file for rules before giving up on a missing
# include, so this rule lets *any* make target auto-create .env and
# certs/cert.conf from their .example on a fresh clone, instead of every
# invocation dying with "No rule to make target '.env'" before bootstrap ever
# runs. Deliberately no .example prerequisite here: with one, make compares
# mtimes and reruns seed-configs.sh (interactive skip/diff/replace prompt)
# whenever .example is newer than the live file, e.g. after a git pull, even
# though the live file already exists. Without a prerequisite, make only
# runs the recipe when the live file is missing outright; seed-configs.sh
# still checks for its .example itself and errors if that's absent.
# This is bare plumbing only: detecting UID/GID/TIMEZONE is a visible part of
# `make bootstrap` itself (see its recipe below), not a side effect of
# whichever target happens to run first, including check_requirements.
.env:
	@./scripts/seed-configs.sh .env

certs/cert.conf:
	@./scripts/seed-configs.sh certs/cert.conf

# versions.env before .env, so a pin .env still sets wins: that is how a
# deliberate hold works (see the header of versions.env).
include versions.env .env certs/cert.conf

# Every image pin versions.env names, exported so compose sees the value make
# resolved. Compose takes the environment over .env, and podman-compose reads
# a single --env-file, so the environment is the one channel both compose
# implementations read from two files. Guarded, because a bare `export` with
# nothing after it exports every variable make knows.
VERSION_VARS := $(shell sed -n 's/^\([A-Z0-9_]*_VERSION\)=.*/\1/p' versions.env)
$(if $(VERSION_VARS),$(eval export $(VERSION_VARS)))

JELLYFIN_BASE_URL ?= /jellyfin
JELLYFIN_KNOWN_PROXY ?= $(NGINX_MEDIA_IP)

# The apps subnet, nginx's two trusted addresses,
# Cleanuparr's settings and the app host name domain arrived after most .env files were seeded, and
# seed-configs.sh never rewrites an existing .env. A .env without them takes
# .env.example's values instead of handing `network create --subnet`, an
# `ipv4_address:` or Cleanuparr's `user:` an empty string. Exported so
# compose, check-network-subnets.sh and wire-connections.sh see the same
# values.
env_example_default = $(shell grep -m1 '^$(1)=' .env.example | cut -d= -f2-)
APPS_SUBNET ?= $(call env_example_default,APPS_SUBNET)
APPS_DYNAMIC_IP_RANGE ?= $(call env_example_default,APPS_DYNAMIC_IP_RANGE)
NGINX_APPS_IP ?= $(call env_example_default,NGINX_APPS_IP)
NGINX_SERVICES_IP ?= $(call env_example_default,NGINX_SERVICES_IP)
CLEANUPARR_UID ?= $(call env_example_default,CLEANUPARR_UID)
CLEANUPARR_GID ?= $(call env_example_default,CLEANUPARR_GID)
CLEANUPARR_PROFILE ?= $(call env_example_default,CLEANUPARR_PROFILE)
CLEANUPARR_HTTP_PORT ?= $(call env_example_default,CLEANUPARR_HTTP_PORT)
APP_PROXY_DOMAIN ?= $(call env_example_default,APP_PROXY_DOMAIN)
# cron_calibre_checker's settings (#578), off by default.
CRON_CALIBRE_CHECKER_UID ?= $(call env_example_default,CRON_CALIBRE_CHECKER_UID)
CRON_CALIBRE_CHECKER_GID ?= $(call env_example_default,CRON_CALIBRE_CHECKER_GID)
CRON_CALIBRE_CHECKER_PROFILE ?= $(call env_example_default,CRON_CALIBRE_CHECKER_PROFILE)
CRON_CALIBRE_CHECKER_CPUS ?= $(call env_example_default,CRON_CALIBRE_CHECKER_CPUS)
CRON_CALIBRE_CHECKER_MEMORY ?= $(call env_example_default,CRON_CALIBRE_CHECKER_MEMORY)
CALIBRE_CHECK_INTERVAL_SECONDS ?= $(call env_example_default,CALIBRE_CHECK_INTERVAL_SECONDS)
CALIBRE_CHECK_URL ?= $(call env_example_default,CALIBRE_CHECK_URL)
# log_rotator's settings were renamed CRON_LOG_ROTATOR_* (#577); until
# `make migrate_versions` (run by `make update`) moves an older .env's values
# across, the new names take the old name's value, then .env.example's, so a
# rotator turned off under the old name stays off.
unquote = $(patsubst "%",%,$(patsubst '%',%,$(strip $(1))))
CRON_LOG_ROTATOR_UID ?= $(or $(LOG_ROTATOR_UID),$(call env_example_default,CRON_LOG_ROTATOR_UID))
CRON_LOG_ROTATOR_GID ?= $(or $(LOG_ROTATOR_GID),$(call env_example_default,CRON_LOG_ROTATOR_GID))
CRON_LOG_ROTATOR_PROFILE ?= $(or $(LOG_ROTATOR_PROFILE),$(call env_example_default,CRON_LOG_ROTATOR_PROFILE))
CRON_LOG_ROTATOR_CPUS ?= $(or $(LOG_ROTATOR_CPUS),$(call env_example_default,CRON_LOG_ROTATOR_CPUS))
CRON_LOG_ROTATOR_MEMORY ?= $(or $(LOG_ROTATOR_MEMORY),$(call env_example_default,CRON_LOG_ROTATOR_MEMORY))
# Exported, so compose takes these over .env and does not strip quotes from
# them the way it does when it reads .env itself: strip them here.
$(foreach v,UID GID PROFILE CPUS MEMORY,$(eval CRON_LOG_ROTATOR_$(v) := $$(call unquote,$$(CRON_LOG_ROTATOR_$(v)))))
# A pin .env still sets under the old name wins over versions.env, as any pin
# in .env does until migrate_versions clears or keeps it, unless .env also
# sets the new name, which then wins as it will after the migration.
ifneq ($(LOG_ROTATOR_VERSION),)
ifeq ($(shell grep -qE '^[[:space:]]*(export[[:space:]]+)?CRON_LOG_ROTATOR_VERSION[[:space:]]*=' .env 2>/dev/null && echo set),)
CRON_LOG_ROTATOR_VERSION := $(LOG_ROTATOR_VERSION)
endif
endif
export APPS_SUBNET APPS_DYNAMIC_IP_RANGE NGINX_APPS_IP NGINX_SERVICES_IP \
	CLEANUPARR_UID CLEANUPARR_GID CLEANUPARR_PROFILE CLEANUPARR_HTTP_PORT APP_PROXY_DOMAIN \
	CRON_LOG_ROTATOR_UID CRON_LOG_ROTATOR_GID CRON_LOG_ROTATOR_PROFILE CRON_LOG_ROTATOR_CPUS \
	CRON_LOG_ROTATOR_MEMORY \
	CRON_CALIBRE_CHECKER_UID CRON_CALIBRE_CHECKER_GID CRON_CALIBRE_CHECKER_PROFILE \
	CRON_CALIBRE_CHECKER_CPUS CRON_CALIBRE_CHECKER_MEMORY CALIBRE_CHECK_INTERVAL_SECONDS \
	CALIBRE_CHECK_URL
# scripts/migrate-configs.py reads these from its environment. Exported, not
# written into the recipe, so a .env value is never parsed as shell, and
# under names of their own: compose reads CONFIG_FOLDER from .env itself,
# unquoting it, and an exported CONFIG_FOLDER would win with its quotes.
export MIGRATE_CONFIG_FOLDER := $(CONFIG_FOLDER)
export MIGRATE_GLUETUN_HEALTH_TARGET_ADDRESSES := $(GLUETUN_HEALTH_TARGET_ADDRESSES)

# CONTAINER_RUNTIME can be set in .env to 'podman' or 'docker'.
# If not set, auto-detect: Podman takes priority when available.
CONTAINER_RUNTIME ?= $(shell command -v podman >/dev/null 2>&1 && echo podman || echo docker)

ifeq ($(CONTAINER_RUNTIME),podman)
	RUNTIME := podman
	COMPOSE  := $(shell command -v podman-compose >/dev/null 2>&1 && echo podman-compose || echo "podman compose")
else
	RUNTIME := docker
	COMPOSE  := docker compose
endif

comma := ,
empty :=
space := $(empty) $(empty)

VPN_ON ?=
VPN_ON_LIST := $(strip $(subst $(comma),$(space),$(VPN_ON)))
VPN_ROUTE_SERVICES := bazarr flaresolverr lazylibrarian lidarr mylar prowlarr radarr recyclarr sonarr whisparr
VPN_VALID_TOKENS := servarr $(VPN_ROUTE_SERVICES)
# Services that left the stack. An older .env may still route one through the
# VPN, and refusing it would stop every target, `make update` included, so it
# is ignored with a warning instead (#545).
VPN_RETIRED_TOKENS := readarr
VPN_RETIRED_IN_USE := $(filter $(VPN_RETIRED_TOKENS),$(VPN_ON_LIST))
ifneq ($(VPN_RETIRED_IN_USE),)
$(warning VPN_ON names [$(VPN_RETIRED_IN_USE)], no longer part of this stack; ignored. Remove it from VPN_ON in .env.)
endif
VPN_UNKNOWN_TOKENS := $(filter-out $(VPN_VALID_TOKENS) $(VPN_RETIRED_TOKENS),$(VPN_ON_LIST))
ifneq ($(VPN_UNKNOWN_TOKENS),)
$(error Unknown VPN_ON service(s) [$(VPN_UNKNOWN_TOKENS)]. Valid values are [$(VPN_VALID_TOKENS)])
endif
# $(call vpn_route_files,<services>): the route files a VPN_ON list selects.
vpn_route_files = $(if $(filter servarr,$(1)),docker-compose.routes/servarr-vpn.yml,$(foreach service,$(VPN_ROUTE_SERVICES),$(if $(filter $(service),$(1)),docker-compose.routes/$(service)-vpn.yml)))
VPN_ROUTE_FILES := $(call vpn_route_files,$(VPN_ON_LIST))
# Whether ROUTE_FILES was set (command line, environment or .env) before the
# default below, which an equal value cannot tell afterwards.
ROUTE_FILES_SET := $(filter-out undefined,$(origin ROUTE_FILES))
ROUTE_FILES ?= $(VPN_ROUTE_FILES)
COMPOSE_FILES := --file docker-compose.yml $(foreach route_file,$(ROUTE_FILES),--file $(route_file))
COMPOSE_PROJECT_NAME ?= $(notdir $(CURDIR))
# Exported, not just defined. The four shared networks are named
# ${COMPOSE_PROJECT_NAME}_<name> in both this file and the compose files, and
# compose only sees the value if it reaches the environment: a checkout whose
# .env does not set it would otherwise have make create `<dir>_apps` while
# compose looked up the fallback name, and `external: true` turns that
# mismatch into "network not found" rather than anything self-explanatory.
export COMPOSE_PROJECT_NAME
PODMAN_DOWN_TIMEOUT ?= 60

# How long scripts/assert-stack-started.sh waits for every enabled service to
# appear before calling the start failed. It polls alongside `compose up` rather
# than after it, so this bounds the stack, not the known hang in that command.
STACK_START_TIMEOUT ?= 300
export STACK_START_TIMEOUT

# Remembers the VPN_ON used by the last successful `make start`, so down/stop/restart
# match a running stack even when VPN_ON isn't repeated on the command line. An
# explicit VPN_ON on the command line always wins over the remembered value.
VPN_STATE_FILE := .vpn_on.state
LAST_VPN_ON := $(shell cat $(VPN_STATE_FILE) 2>/dev/null)
ifeq ($(origin VPN_ON),command line)
STOP_VPN_ON := $(VPN_ON)
else
STOP_VPN_ON := $(if $(LAST_VPN_ON),$(LAST_VPN_ON),$(VPN_ON))
endif
STOP_VPN_ON_LIST := $(strip $(subst $(comma),$(space),$(STOP_VPN_ON)))
STOP_ROUTE_FILES := $(call vpn_route_files,$(STOP_VPN_ON_LIST))
STOP_COMPOSE_FILES := --file docker-compose.yml $(foreach route_file,$(STOP_ROUTE_FILES),--file $(route_file))

# One .PHONY per line, not a backslash continuation. checkmake reads only
# the first physical line of a .PHONY declaration and silently drops the
# rest, so a continuation makes it report restore-full, stop and test as
# undeclared when they are right here. Upstream: checkmake#280, fix open
# as checkmake#281. That fix reaches us only once it merges, checkmake
# releases it, and pre-commit-checklists moves its own checkmake pin to
# that release. Until then this form is load bearing. make treats the two
# forms identically.
.PHONY: all backup backup-configs backup-full backup-schedule bootstrap bootstrap_tests build_images calibre_library calibre_checker_secret recyclarr_api_key_secret recyclarr_url_bases clean clean_all check_requirements seed_all seed_flaresolverr_chromedriver
.PHONY: configure_jellyfin_network configure_jdownloader2_api
.PHONY: detect_secrets_create_baseline down enable_test_profiles generate_certificate
.PHONY: arm_health_restart heal_vpn_dependents
.PHONY: rotate_all rotate_api_keys rotate_certificate rotate_passwords wire_connections
.PHONY: disk_status korsync_users permissions_check permissions_repair permissions_smoke permissions_host_smoke prune_cache rotate_nginx_logs
.PHONY: storage_mount storage_unmount storage_status storage_install_boot storage_uninstall_boot storage_guard podman_userns_guard
.PHONY: install_requirements pull_docker_images pre_commit
.PHONY: restore-configs restore-full
.PHONY: gluetun_auth nginx_disabled_apps recreate restart sanity_fast sanity_full start start_library start_observability
.PHONY: stop stop_all update update_containers update-schedule update_pre_commit migrate_versions migrate_configs test test_ci test_nested test_extended test_prerequisites
.PHONY: test_bootstrap test_no_rotate_passwords nested_only suite_ci suite_full suite_no_rotate_passwords suite_prerequisites suite_rinse
.PHONY: suite_marker test_marker
.PHONY: coverage print-shell-scripts cross-review

BACKUP_DIR ?= backup
# Simply expanded, not ?=. The three archive names below each expand this,
# and a recursively expanded $(shell date) re-runs date on every expansion,
# so a run that straddles a second boundary gets two different timestamps in
# one backup. := runs date once. A command line override
# (make backup BACKUP_TIMESTAMP=...) still wins, same as before; only an
# environment variable of the same name no longer does.
BACKUP_TIMESTAMP := $(shell date +%Y-%m-%d-%H%M%S)
CONFIG_BACKUP_ARCHIVE := $(BACKUP_DIR)/configs-$(BACKUP_TIMESTAMP).tar.gz
FULL_BACKUP_ARCHIVE := $(BACKUP_DIR)/full-$(BACKUP_TIMESTAMP).tar.gz
RESTORE_SAFETY_ARCHIVE := $(BACKUP_DIR)/pre-restore-$(BACKUP_TIMESTAMP).tar.gz

# These patterns are unanchored, so a bare name matches that directory at ANY
# depth, not just at the top level. There is deliberately no `--exclude=data`
# here: every tar below archives `.env certs configs`, so the top-level media
# `data/` is never a candidate in the first place, and the pattern could only
# ever match nested ones. It silently excluded configs/jellyfin/config/data
# (Jellyfin's whole database: users, API keys, library) and configs/korsync/data
# from every backup this repo has ever taken, which was discovered the worst
# possible way, when a restore could not put them back. `cache` and `logs`
# below are unanchored on purpose: dropping those at any depth is intended.
#
# Comments have to live here rather than beside the flag they describe: the
# list below is one backslash-continued logical line, so a `#` among the flags
# would comment out every exclude after it and silently shrink this list.
#
# By the same token, a name here only earns its place if it can appear *under*
# `.env`, `certs` or `configs`. An exclude for a top-level directory does
# nothing, because a top-level directory is never handed to tar to begin with.
COMMON_BACKUP_EXCLUDES := \
	--exclude=.git \
	--exclude=.codex \
	--exclude=.pytest_cache \
	--exclude=.ruff_cache \
	--exclude='*.log' \
	--exclude='*.log.*' \
	--exclude='*.pid' \
	--exclude=cache \
	--exclude=logs \
	--exclude=node_modules \
	--exclude=storage \
	--exclude=tests \
	--exclude='configs/*/config/.aspnet' \
	--exclude='configs/*/config/asp' \
	--exclude='configs/*/config/logs' \
	--exclude='configs/*/config/*/logs'

# The only paths tar is allowed to silently omit. All are container-owned
# runtime state that the host user genuinely cannot read and that no restore
# needs: calibre's PulseAudio runtime directory, its cache, and jdownloader2's
# generated webauth-htpasswd. Anything else going missing means the archive is
# not what it claims to be.
BACKUP_SKIPPABLE := (/\.config/pulse|/\.cache/|webauth-htpasswd)

# Runs one archive creation and refuses to call a partial result a success.
# --ignore-failed-read is what stops a single unreadable container-owned file
# from aborting the whole run, but it also makes tar exit 0 after omitting
# things, so the exit code alone cannot be trusted. This reads back what tar
# reported skipping and fails on anything outside BACKUP_SKIPPABLE, which is
# the difference between tolerating a pulse socket and quietly dropping a
# database. LC_ALL=C because those diagnostics are what gets matched: under a
# localized tar the English pattern finds nothing, every skip reads as clean,
# and the check silently stops checking. Args: 1 archive path, 2 exclude flags.
define create_archive_checked
	@errlog="$$(mktemp)"; \
	LC_ALL=C tar --create --gzip --warning=no-file-ignored --ignore-failed-read \
		--file "$(1)" $(2) .env certs configs 2>"$$errlog"; \
	status=$$?; \
	cat "$$errlog" >&2; \
	unexpected="$$(grep -E 'Cannot (open|stat|read)' "$$errlog" \
		| grep -vE '$(BACKUP_SKIPPABLE)' || true)"; \
	rm -f "$$errlog"; \
	if [ "$$status" -ne 0 ]; then exit "$$status"; fi; \
	if [ -n "$$unexpected" ]; then \
		echo "ERROR: $(1) omitted files that are not known-skippable:"; \
		echo "$$unexpected"; \
		echo "Refusing to report an incomplete archive as complete."; \
		exit 1; \
	fi
endef

# Post-condition on the finished archive, complementing the check above: that
# one watches what tar reported, this one checks what actually landed. A tree
# absent entirely is broken beyond argument, and for restore-configs this is
# the last thing standing between a bad safety archive and the `rm -rf`.
define verify_archive_complete
	@for required in .env certs configs; do \
		tar --list --gzip --file "$(1)" 2>/dev/null \
			| grep -qE "^$$required(/|$$)" || { \
			echo "ERROR: $(1) is missing '$$required'."; \
			echo "The archive is incomplete and will not be treated as usable."; \
			exit 1; \
		}; \
	done
endef

CONFIG_BACKUP_EXCLUDES := $(COMMON_BACKUP_EXCLUDES) \
	--exclude='*.db-shm' \
	--exclude='*.db-wal' \
	--exclude='*.json.bak' \
	--exclude='*.sqlite-shm' \
	--exclude='*.sqlite-wal' \
	--exclude='configs/*/config.bak' \
	--exclude='configs/*/config.v*.bak' \
	--exclude='configs/*/config/Backups' \
	--exclude='configs/*/config/MediaCover' \
	--exclude='configs/*/config/Sentry' \
	--exclude='configs/*/config/logs.db' \
	--exclude='configs/jellyfin/cache' \
	--exclude='configs/jellyfin/config/cache' \
	--exclude='configs/jellyfin/config/metadata' \
	--exclude='configs/recyclarr/config/resources/*/git'

all: generate_certificate pull_docker_images start

# configs/flaresolverr/config/chromedriver is bind-mounted as a specific file
# (not the whole directory: see docker-compose-servarr.yml) so a working
# binary survives container recreation instead of being re-downloaded and
# re-patched every time. On a fresh clone this path doesn't exist, which
# breaks in two different ways depending what's there:
#   - missing entirely: podman auto-vivifies a directory at the mount point,
#     which fails the mount at container start.
#   - present but empty: FlareSolverr's own utils.py checks only
#     `os.path.exists("/app/chromedriver")` to decide whether it's already
#     running the image's pre-baked driver, so it never re-downloads; it
#     just tries to exec the empty file and crashes with "Exec format error".
# The only fix is to seed a real binary before first start. It has to be the
# image's own bundled chromedriver: that's the exact build FlareSolverr's
# undetected_chromedriver patches in place on first successful run (verified
# by extracting /app/chromedriver from the pinned image and comparing it
# against an already-working install: same file, pre-patch).
#
# It also has to match the Chromium bundled in that image, so it goes stale on
# every FlareSolverr update: v3.5.2's Chromium 152 cannot start under the
# ChromeDriver 142 seeded from v3.4.6, and the container crash-loops (#383).
# chromedriver.image beside it records the image reference (tag and digest)
# it came from, and a different FLARESOLVERR_VERSION re-extracts it. `make
# start` (and so `make update`) runs this ahead of permissions_repair, which
# hands the new file to the FlareSolverr user: undetected_chromedriver patches
# it in place and fails with "Permission denied" otherwise. A disabled
# profile skips all of it, since its container never mounts the file and an
# image it cannot pull must not stop `make start`; enabling it later seeds on
# the next start. The new binary goes to a per-run temporary file beside the
# old one and is moved over it, and the record is written only after the move,
# so a failed extraction or install leaves the old binary and its record.
FLARESOLVERR_CHROMEDRIVER := configs/flaresolverr/config/chromedriver
seed_flaresolverr_chromedriver:
	@if [ "$(FLARESOLVERR_PROFILE)" != "enabled" ]; then exit 0; fi; \
	mkdir -p configs/flaresolverr/config; \
	if [ ! -s $(FLARESOLVERR_CHROMEDRIVER) ] \
		|| [ "$$(cat $(FLARESOLVERR_CHROMEDRIVER).image 2>/dev/null)" != "$(FLARESOLVERR_VERSION)" ]; then \
		echo "[$(FLARESOLVERR_CHROMEDRIVER)] Extracting from flaresolverr:$(FLARESOLVERR_VERSION)..."; \
		new=$$(mktemp $(FLARESOLVERR_CHROMEDRIVER).XXXXXX) || exit 1; \
		if ! $(RUNTIME) run --rm --entrypoint cat "docker.io/flaresolverr/flaresolverr:$(FLARESOLVERR_VERSION)" /app/chromedriver \
			>"$$new" || [ ! -s "$$new" ]; then \
			rm -f "$$new"; \
			echo "ERROR: could not extract /app/chromedriver from flaresolverr:$(FLARESOLVERR_VERSION)"; \
			exit 1; \
		fi; \
		chmod 755 "$$new" \
			&& mv -f "$$new" $(FLARESOLVERR_CHROMEDRIVER) \
			&& printf '%s\n' "$(FLARESOLVERR_VERSION)" >$(FLARESOLVERR_CHROMEDRIVER).image \
			|| { rm -f "$$new"; echo "ERROR: could not install the new chromedriver"; exit 1; }; \
		echo "[$(FLARESOLVERR_CHROMEDRIVER)] Seeded from the flaresolverr image."; \
	fi

# Keeps the Calibre library's metadata.db in configs/calibre/library-db rather
# than on data/, which can be a CIFS share that SQLite cannot write (#402).
# `make start` (and so `make update`, which runs it with the stack down) runs
# this ahead of permissions_repair, so an install from before that change has
# its database moved before either app opens it, and the repair then hands the
# moved file to the calibre user. The script refuses while calibre or
# calibre-web runs. A disabled pair of profiles skips it; enabling one later
# seeds or moves on the next start.
calibre_library:
	@if [ "$(CALIBRE_PROFILE)" != "enabled" ] && [ "$(CALIBREWEB_PROFILE)" != "enabled" ]; then exit 0; fi; \
	RUNTIME=$(RUNTIME) ./scripts/seed-calibre-library.sh

# Split out of bootstrap so anything that needs a fully seeded tree without
# the rest of bootstrap's own steps (VPN credential prompts, certificate
# generation, starting the stack) can depend on just this. CI's own
# integration job is the reason this exists: it calls make start directly
# rather than make bootstrap, and without this, every app whose compose
# service references a secrets.yml/.env.secrets file that's normally seeded
# here fails outright the moment that file doesn't exist yet.
#
# configs/gluetun/.env is deliberately absent from the seed-configs.sh list
# below, unlike every other app's config: seed-gluetun-secret.sh already
# seeds it earlier in bootstrap's own recipe, since a Proton VPN setup needs
# to edit it right away. Seeding it again later would hit seed-configs.sh's
# already-exists prompt on every single bootstrap run.
seed_all: seed_flaresolverr_chromedriver
	@echo "Remapping directory ownership into the container user namespace..."
	@echo "  (rootless Podman: host uid maps to uid=0 inside containers;"
	@echo "   app processes run as service-specific non-root UIDs)"
	@mkdir -p \
		configs/audiobookshelf/metadata/backups \
		configs/flaresolverr/config \
		data/media \
		configs/calibre/library-db \
		data/media/calibre-library \
		data/recycle \
		data/torrents/blackhole \
		data/torrents \
		data/usenet/blackhole \
		storage/loki/data \
		storage/prometheus/data \
		storage/grafana/data
	@touch data/torrents/blackhole/.gitkeep data/usenet/blackhole/.gitkeep
	@RUNTIME=$(RUNTIME) ./scripts/seed-calibre-library.sh
	@./scripts/seed-secrets.sh configs/grafana
	@./scripts/seed-secrets.sh configs/qbittorrent
	@./scripts/seed-secrets.sh configs/qbittorrent_exporter
	@./scripts/seed-secrets.sh configs/homepage
	@./scripts/seed-secrets.sh configs/calibre
	@./scripts/seed-secrets.sh configs/nzbget
	@./scripts/seed-secrets.sh configs/sabnzbd
	@./scripts/seed-secrets.sh configs/jdownloader2
	@./scripts/seed-secrets.sh configs/sonarr
	@./scripts/seed-secrets.sh configs/radarr
	@./scripts/seed-secrets.sh configs/bazarr
	@./scripts/seed-secrets.sh configs/prowlarr
	@./scripts/seed-secrets.sh configs/lidarr
	@./scripts/seed-secrets.sh configs/whisparr
	@./scripts/seed-secrets.sh configs/mylar
	@./scripts/seed-secrets.sh configs/jellyfin
	@./scripts/seed-secrets.sh configs/audiobookshelf
	@./scripts/seed-secrets.sh configs/calibre-web
	@./scripts/seed-secrets.sh configs/cleanuparr
	@./scripts/seed-configs.sh configs/grafana/.env
	@./scripts/seed-configs.sh configs/grafana/config/grafana.ini
	@./scripts/seed-configs.sh configs/sonarr/config/config.xml
	@./scripts/seed-configs.sh configs/radarr/config/config.xml
	@./scripts/seed-configs.sh configs/lidarr/config/config.xml
	@./scripts/seed-configs.sh configs/prowlarr/config/config.xml
	@./scripts/seed-configs.sh configs/whisparr/config/config.xml
	@./scripts/seed-configs.sh configs/jellyfin/config/network.xml
	@./scripts/seed-configs.sh configs/lazylibrarian/config/config.ini
	@./scripts/seed-configs.sh configs/mylar/config/mylar/config.ini
	@./scripts/seed-configs.sh configs/jackett/config/Jackett/ServerConfig.json
	@./scripts/seed-configs.sh configs/nzbhydra2/config/nzbhydra.yml
	@./scripts/seed-configs.sh configs/qbittorrent/config/qBittorrent/qBittorrent.conf
	@./scripts/seed-configs.sh configs/calibre-web/config/client_secrets.json
	@./scripts/seed-configs.sh configs/notifiarr/.env
	@./scripts/seed-configs.sh configs/sabnzbd/config/sabnzbd.ini
	@./scripts/seed-configs.sh configs/bazarr/config/config/config.yaml
	@./scripts/seed-configs.sh configs/calibre/config/.config/calibre/gui.json
	@./scripts/seed-configs.sh configs/calibre/config/.config/calibre/gui.py.json
	@./scripts/seed-configs.sh configs/calibre/config/.config/calibre/global.py.json
	@./scripts/seed-configs.sh configs/calibre/config/.config/calibre/dynamic.pickle.json
	@./scripts/seed-configs.sh configs/calibre/config/.config/calibre/server-config.txt
	@./scripts/seed-configs.sh configs/recyclarr/config/recyclarr.yml
	@./scripts/seed-configs.sh configs/recyclarr/config/secrets.yml
	@./scripts/permissions.py repair --runtime $(RUNTIME) --recursive

bootstrap: seed_flaresolverr_chromedriver
	@echo "Detecting UID/GID/TIMEZONE for .env..."
	@./scripts/detect-system-values.sh .env
	@echo "Checking Gluetun VPN credentials..."
	@./scripts/seed-gluetun-secret.sh
	@./scripts/seed-nginx-ports.sh
	@$(MAKE) --no-print-directory seed_all
	@if [ -f "$(CERTIFICATES_FOLDER)/server.pfx" ]; then \
		echo "Certificate already exists at $(CERTIFICATES_FOLDER)/server.pfx, skipping generation (keeps a custom certificate you supplied yourself)."; \
	else \
		echo "Generating the self-signed certificate..."; \
		$(MAKE) --no-print-directory generate_certificate; \
	fi
	@echo "Building custom images (LazyLibrarian, Mylar)..."
	@$(MAKE) --no-print-directory build_images
	@echo "Starting the stack for the first time..."
	@$(MAKE) --no-print-directory start
	@echo "Waiting for Gluetun to establish the VPN connection..."
	@# Its health server (9999), not the control server, which takes a key
	@# (#667): healthy means the tunnel is up and passes gluetun's own checks.
	@elapsed=0; status=""; \
	while [ "$$elapsed" -lt 90 ]; do \
		status="$$($(COMPOSE) $(COMPOSE_FILES) --profile enabled exec -T gluetun wget -q -O /dev/null http://127.0.0.1:9999/ 2>/dev/null && echo healthy)"; \
		[ -n "$$status" ] && break; \
		sleep 5; elapsed=$$((elapsed + 5)); \
	done; \
	if [ -z "$$status" ]; then \
		echo "ERROR: Gluetun did not report a running VPN connection after 90s."; \
		echo "This usually means the WireGuard key in configs/gluetun/.secret is wrong,"; \
		echo "or the provider/server settings in configs/gluetun/.env don't match your"; \
		echo "account. Check 'podman logs $(CONTAINER_PREFIX)gluetun' for the exact reason, fix"; \
		echo "configs/gluetun/.env or .secret, then re-run 'make bootstrap'."; \
		exit 1; \
	fi
	@echo "Gluetun VPN connection established."
	@echo "Applying Jellyfin network settings now that it has generated its config..."
	@$(MAKE) --no-print-directory configure_jellyfin_network
	@echo "Opening jDownloader2's API to Mylar now that it has generated its config..."
	@$(MAKE) --no-print-directory configure_jdownloader2_api
	@# A fresh install sets up every optional default once; wire-connections.sh
	@# records each, so one removed later stays removed (#611).
	@touch configs/.seeded-defaults || echo "WARNING: could not create configs/.seeded-defaults; wire_connections says what that means."
	@echo "Wiring app-to-app connections..."
	@$(MAKE) --no-print-directory wire_connections
	@echo "Rotating every seeded API key and password..."
	@$(MAKE) --no-print-directory rotate_all
	@echo "Bootstrap complete: the stack is running, wired, and every credential"
	@echo "has been rotated away from its seeded default. See docs/CONNECTIONS.md"
	@echo "for what was wired, and docs/ROTATION.md to rotate again later."
	@if [ "$(NGINX_PROFILE)" = "enabled" ] && [ "$(HOMEPAGE_PROFILE)" = "enabled" ]; then \
		echo ""; \
		https_port="$$(grep -m1 '^NGINX_HTTPS_PORT=' .env | cut -d= -f2-)"; \
		if [ "$$https_port" = "443" ]; then \
			echo "Open https://$(DOMAIN)/ for the dashboard with links to every app."; \
		else \
			echo "Open https://$(DOMAIN):$$https_port/ for the dashboard with links to every app."; \
		fi; \
	fi

# `backup` is an alias for `backup-configs`: the lean archive is the right
# default for routine backups. Both restore through the same `restore-configs`
# target (`restore-full` is just an alias for it too); a full backup is only
# worth the extra size if you actually need the things it keeps that the lean
# one strips: Jellyfin's metadata library and Recyclarr's cloned git repos.
# Caches are not among them. --exclude=cache in COMMON_BACKUP_EXCLUDES is
# unanchored, so both modes drop every directory named cache wherever it sits.
# *arr MediaCover artwork and scheduled backups are no longer among them: both
# now live under data/ (MEDIA_COVERS_FOLDER and APP_BACKUPS_FOLDER), so neither
# mode archives them. The excludes below are kept for setups predating that
# move. See docs/STORAGE.md.
backup: backup-configs

backup-configs:
	@echo "Config backup (lean): .env, certs, configs, minus logs, caches, and artwork."
	@echo "For everything the lean backup strips, run: make backup-full"
	@mkdir -p "$(BACKUP_DIR)"
	$(call create_archive_checked,$(CONFIG_BACKUP_ARCHIVE),$(CONFIG_BACKUP_EXCLUDES))
	$(call verify_archive_complete,$(CONFIG_BACKUP_ARCHIVE))
	@echo "Done: $(CONFIG_BACKUP_ARCHIVE) ($$(du -h "$(CONFIG_BACKUP_ARCHIVE)" | cut -f1))"

backup-full:
	@echo "Config backup (full): .env, certs, configs, keeping Jellyfin metadata"
	@echo "and Recyclarr's cloned git repos that backup-configs strips."
	@mkdir -p "$(BACKUP_DIR)"
	$(call create_archive_checked,$(FULL_BACKUP_ARCHIVE),$(COMMON_BACKUP_EXCLUDES))
	$(call verify_archive_complete,$(FULL_BACKUP_ARCHIVE))
	@echo "Done: $(FULL_BACKUP_ARCHIVE) ($$(du -h "$(FULL_BACKUP_ARCHIVE)" | cut -f1))"

# Installs a cron entry that runs `make backup` on a schedule (default:
# daily at 03:00). Prompts for frequency and time in a real terminal;
# see scripts/schedule-backup.sh for the non-interactive fallback.
backup-schedule:
	@./scripts/schedule-backup.sh

restore-configs:
	@if [ -z "$(BACKUP)" ]; then echo "ERROR: BACKUP=/path/to/archive.tar.gz is required"; exit 1; fi
	@if [ ! -f "$(BACKUP)" ]; then echo "ERROR: backup archive not found: $(BACKUP)"; exit 1; fi
	@echo "Creating pre-restore safety backup at $(RESTORE_SAFETY_ARCHIVE)..."
	@mkdir -p "$(BACKUP_DIR)"
	# Same excludes as backup-full: without them this archives every cache and
	# artwork directory, which is what makes it minutes slower than the backup
	# targets it is meant to mirror. create_archive_checked tolerates only the
	# container-owned runtime files in BACKUP_SKIPPABLE and fails on anything
	# else, which matters most here: everything below this line is destructive.
	$(call create_archive_checked,$(RESTORE_SAFETY_ARCHIVE),$(COMMON_BACKUP_EXCLUDES))
	$(call verify_archive_complete,$(RESTORE_SAFETY_ARCHIVE))
	@echo "Restoring $(BACKUP)..."
	@rm -rf .env certs configs
	@tar --extract --gzip --file "$(BACKUP)" --directory .
	@echo ".OK!"

restore-full: restore-configs

clean:
	@echo "Stopping and removing containers (if they are running)..."
	@$(COMPOSE) $(COMPOSE_FILES) --profile enabled down

	@echo "Reverting git files to original"
	@sudo git clean -fdx

	@echo -n "Cleaning Certs folders........."
	@cd certs && find . ! -name '.gitignore' -type f -exec sudo rm -f {} + && cd ..
	@echo ".OK!"

	@echo -n "Cleaning Download folders........."
	@for dir in data/downloads data/torrents data/usenet; do \
		[ -d "$$dir" ] && find "$$dir" ! -name '.gitkeep' -type f -exec sudo rm -f {} + ; \
	done
	@echo ".OK!"

clean_all: clean
	@echo -n "Cleaning Media folders........."
	@[ -d data/media ] && find data/media -path data/media/calibre-library -prune -o \
		! -name '.gitkeep' -type f -exec sudo rm -f {} +
	@echo ".OK!"

check_requirements:
	make --version
	@echo
	@(command -v podman && podman --version) || docker --version
	@echo
	@(command -v podman-compose && podman-compose --version) || docker compose version
	@echo
	yq --version
	@# The scripts are written for mikefarah/yq v4. Debian's and Ubuntu's yq
	@# package is kislyuk/yq, a jq wrapper that prints JSON unless told
	@# otherwise, so an in-place edit can rewrite a YAML config as JSON (#373).
	@# Measured: mikefarah v4 says "yq (https://github.com/mikefarah/yq/)
	@# version v4.44.3", v3 "yq version 3.4.1", kislyuk "yq 3.4.3".
	@yq --version 2>&1 | grep -Eq 'mikefarah/yq/?\) version v4\.' || { \
		echo "ERROR: yq must be mikefarah/yq v4 (https://github.com/mikefarah/yq#install)."; \
		echo "  The Debian/Ubuntu yq package is kislyuk/yq, which these scripts cannot use."; \
		exit 1; \
	}
	@echo
	xmlstarlet --version
	@echo
	uname --kernel-release
	@echo
	@modinfo wireguard 2>/dev/null || lsmod | grep wireguard || echo "WARNING: WireGuard module not loaded"

detect_secrets_create_baseline:
	@echo -n "Creating detect-secrets baseline file........."
	@detect-secrets scan > .secrets.baseline
	@echo ".OK!"

down:
	@echo "Stopping containers (if they are running)..."
	@if [ "$(RUNTIME)" = "podman" ]; then \
		PODMAN_DOWN_TIMEOUT=$(PODMAN_DOWN_TIMEOUT) ./scripts/podman-down.sh; \
	else \
		$(COMPOSE) $(STOP_COMPOSE_FILES) --profile enabled down --timeout 60; \
	fi
	@rm -f $(VPN_STATE_FILE)

# configs/jellyfin/config/network.xml is seeded from network.xml.example
# like every other app's config now (confirmed live: Jellyfin preserves a
# pre-seeded network.xml byte for byte on its genuine first boot instead of
# overwriting it), with BaseUrl/EnableHttps/CertificatePath/KnownProxies
# already set to their .env.example-matching defaults, and
# CertificatePassword patched by generate_certificate before the stack ever
# starts, exactly like Lidarr/Prowlarr/Radarr/Sonarr/Whisparr. This
# target is now only needed to correct drift from a non-default
# JELLYFIN_BASE_URL or NGINX_MEDIA_IP; bootstrap still calls it automatically
# after `make start` as an idempotent safety net, and it's a clean no-op
# when nothing has drifted.
#
# EnableHttps/CertificatePath: without them, the compose file's own
# JELLYFIN_HTTPS_PORT publish (8920) would sit completely unused -- direct
# LAN access to Jellyfin (distinct from nginx's already-HTTPS /jellyfin/
# proxy path) would be plaintext-only with an exposed-but-dead encrypted
# port next to it. RequireHttps deliberately stays false and
# JELLYFIN_PublishedServerUrl (in docker-compose-media-library.yml)
# deliberately stays http://: some Jellyfin client apps, smart TVs
# especially, handle a self-signed/custom-CA certificate poorly, so forcing
# HTTPS-only could break direct playback on real devices. This only makes
# the encrypted port actually usable alongside the existing plaintext one,
# not exclusive.
configure_jellyfin_network:
	@echo "Configuring Jellyfin network settings..."
	@if [ "$(RUNTIME)" = "podman" ]; then runner="podman unshare"; else runner=""; fi; \
	$$runner xmlstarlet --quiet ed --inplace \
		--update '/NetworkConfiguration/BaseUrl' --value "$(JELLYFIN_BASE_URL)" \
		--delete '/NetworkConfiguration/KnownProxies/string' \
		--subnode '/NetworkConfiguration/KnownProxies' --type elem --name string --value "$(JELLYFIN_KNOWN_PROXY)" \
		--update '/NetworkConfiguration/CertificatePassword' --value "${CERT_PASSWORD}" \
		--update '/NetworkConfiguration/CertificatePath' --value "/certs/server.pfx" \
		--update '/NetworkConfiguration/EnableHttps' --value "true" \
		"configs/jellyfin/config/network.xml"

# jDownloader2 restricts its REST API and its older /jd namespace (the one
# Mylar's connection test needs) to loopback by default, and disables the
# /jd namespace outright until deprecatedapienabled is turned on. This
# can't be seeded the way Jellyfin's network.xml is: the base image only
# populates /config/cfg with its full set of default files if that
# directory does not already exist yet
# (`[ -d /config/cfg ] || cp -rv /defaults/cfg /config/cfg` in its own
# 55-jdownloader2.sh init script), so pre-seeding even one file there stops
# every other default file, including one read on every boot, from ever
# being created, and jDownloader2 crash-loops forever. This has to run
# after jDownloader2's own first boot instead, against the file it just
# generated itself. See docs/JDOWNLOADER2.md.
#
# The wait is 180s. It was 60s, and the file usually lands near the end of
# that on a CI runner: the nightly bootstrap leg spent 58 to 69s on this whole
# step on three nights, then ran out of the 60s on 2026-10-19 with no pin
# changed (#324). On timeout the container's state and log say whether
# jDownloader2 is slow or broken, which the old message could not.
configure_jdownloader2_api:
	@if [ "$(JDOWNLOADER2_PROFILE)" != "enabled" ]; then \
		echo "jDownloader2 is disabled in .env, skipping its API configuration."; \
		exit 0; \
	fi; \
	echo "Configuring jDownloader2's API access..."; \
	target="configs/jdownloader2/config/cfg/org.jdownloader.api.RemoteAPIConfig.json"; \
	elapsed=0; \
	while [ ! -f "$$target" ] && [ "$$elapsed" -lt 180 ]; do \
		sleep 2; elapsed=$$((elapsed + 2)); \
	done; \
	if [ ! -f "$$target" ]; then \
		echo "ERROR: $$target was not created after 180s; jDownloader2 may have failed to start."; \
		echo "--- jdownloader2 state ---"; \
		$(RUNTIME) inspect $(CONTAINER_PREFIX)jdownloader2 \
			--format 'status={{.State.Status}} restarts={{.RestartCount}} exitcode={{.State.ExitCode}}' \
			2>/dev/null || echo "(jdownloader2 could not be inspected; it may never have been created)"; \
		echo "--- jdownloader2 log, last 40 lines ---"; \
		$(RUNTIME) logs --tail 40 $(CONTAINER_PREFIX)jdownloader2 2>&1 || echo "(no logs available)"; \
		exit 1; \
	fi; \
	$(COMPOSE) $(COMPOSE_FILES) --profile enabled stop jdownloader2; \
	if [ "$(RUNTIME)" = "podman" ]; then runner="podman unshare"; else runner=""; fi; \
	$$runner sh -c "jq -c '.externinterfaceenabled = true | .externinterfacelocalhostonly = false | .deprecatedapienabled = true | .deprecatedapilocalhostonly = false | .deprecatedapiport = 3128' '$$target' > '$$target.tmp' && mv '$$target.tmp' '$$target'"; \
	$(COMPOSE) $(COMPOSE_FILES) --profile enabled start jdownloader2

# Patches the certificate password into one app's config and reports what
# actually happened. These lines used to be `<edit>; echo OK!`, where the `;`
# printed OK whatever the edit did: confirmed live, a missing
# configs/nzbhydra2/config/nzbhydra.yml printed xmlstarlet's own "no such file"
# error and then "OK!" on the very next line, so the run claimed to have set a
# password it had not set.
#
# A config that simply is not there yet is reported as skipped rather than
# failing the target, because that is a legitimate state: a disabled profile
# never gets seeded, and `make bootstrap` calls this before every app has a
# live config. An edit that genuinely fails still stops the run.
define patch_cert_xml
	@printf '%-14s' "$(1)..."; \
	if [ ! -f "$(2)" ]; then \
		echo "skipped (no config yet)"; \
	elif xmlstarlet --quiet ed --inplace --update '$(3)' --value "${CERT_PASSWORD}" "$(2)"; then \
		echo "OK!"; \
	else \
		echo "FAILED"; \
		exit 1; \
	fi
endef

define patch_cert_nzbhydra
	@printf '%-14s' "$(1)..."; \
	if [ ! -f "$(2)" ]; then \
		echo "skipped (no config yet)"; \
	elif sslKey="${CERT_PASSWORD}" yq -i '(.main.sslKeyStorePassword) = strenv(sslKey)' "$(2)"; then \
		echo "OK!"; \
	else \
		echo "FAILED"; \
		exit 1; \
	fi
endef

generate_certificate:
	@if [ "$(LAN_IP)" = "192.168.1.x" ]; then \
		echo "ERROR: LAN_IP in .env is still the example placeholder (192.168.1.x)."; \
		echo "OpenSSL rejects it as an invalid IP address in the certificate's"; \
		echo "subjectAltName. Set LAN_IP to your host's real LAN address in .env,"; \
		echo "then re-run 'make generate_certificate'."; \
		exit 1; \
	fi
	@echo -n "Generating self-signed certificate..."
	@openssl req -new -newkey rsa:4096 -days 3650 -nodes -x509 \
		-subj "/C=${CERT_COUNTRY}/ST=${CERT_STATE}/L=${CERT_CITY}/O=${CERT_ORGANIZATION}/OU=${CERT_OU}/CN=${CERT_FQDN}" \
		-addext "subjectAltName = DNS:${CERT_FQDN}, DNS:${JELLYFIN_PROXY_DOMAIN}, DNS:*.${APP_PROXY_DOMAIN}, DNS:localhost, IP:127.0.0.1, IP:${LAN_IP}, IP:${GLUETUN_SERVICES_IP}, IP:${GLUETUN_OBSERVABILITY_IP}" \
		-keyout certs/server.key -out certs/server.crt
	@openssl pkcs12 -export -out ${CERTIFICATES_FOLDER}/server.pfx -inkey ${CERTIFICATES_FOLDER}/server.key -in ${CERTIFICATES_FOLDER}/server.crt -password pass:${CERT_PASSWORD}
	# openssl writes server.key and server.pfx as 600 regardless of umask,
	# since both contain private key material. Many services here read them
	# as a container UID that isn't the owner, so all three must be 644 (see
	# the "Use your own certificate" note in the README); without this,
	# whichever service's crypto stack cares about read access fails at
	# startup with an opaque low-level I/O error rather than "permission
	# denied", e.g. Sonarr's ValidateSslCertificate: "BIO routines::system lib".
	@chmod 644 certs/server.key certs/server.crt certs/server.pfx
	@echo Hash for the certificate is...
	@openssl x509 -noout -fingerprint -sha256 -inform pem -in ${CERTIFICATES_FOLDER}/server.crt
	@echo Updating certificate password in Apps configs...
	$(call patch_cert_xml,Lidarr,configs/lidarr/config/config.xml,/Config/SslCertPassword)
	$(call patch_cert_xml,Prowlarr,configs/prowlarr/config/config.xml,/Config/SslCertPassword)
	$(call patch_cert_xml,Radarr,configs/radarr/config/config.xml,/Config/SslCertPassword)
	$(call patch_cert_xml,Sonarr,configs/sonarr/config/config.xml,/Config/SslCertPassword)
	$(call patch_cert_xml,Whisparr,configs/whisparr/config/config.xml,/Config/SslCertPassword)
	$(call patch_cert_xml,Jellyfin,configs/jellyfin/config/network.xml,/NetworkConfiguration/CertificatePassword)
	$(call patch_cert_nzbhydra,NZBHydra,configs/nzbhydra2/config/nzbhydra.yml)

rotate_certificate:
	@./scripts/rotate-certificate.sh

install_requirements:
	@echo "Installing requirements..."
	@echo "Recommended: Podman (rootless, daemonless, more secure than Docker)"
	@echo "  Fedora/RHEL:  sudo dnf install podman podman-compose xmlstarlet wireguard-tools"
	@echo "  Debian/Ubuntu: sudo apt install podman podman-compose xmlstarlet wireguard"
	@echo ""
	@echo "Alternative: Docker"
	@echo "  sudo apt install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker-ce-rootless-extras xmlstarlet wireguard"
	@echo ""
	@echo "yq: https://github.com/mikefarah/yq#install"
	@echo "  (not the Debian/Ubuntu yq package: that is kislyuk/yq, a different tool)"

pre_commit:
	@echo "Running pre-commit checks..."
	@pre-commit run --all-files

disk_status:
	@./scripts/disk-status.sh

# External storage (see docs/STORAGE.md). All settings come from .env's
# ### EXTERNAL STORAGE block; these are inert while STORAGE_REMOTE is empty.
storage_mount:
	@./scripts/storage-mount.sh mount

storage_unmount:
	@./scripts/storage-mount.sh unmount

storage_status:
	@./scripts/storage-mount.sh status

storage_install_boot:
	@./scripts/storage-mount.sh install-boot

storage_uninstall_boot:
	@./scripts/storage-mount.sh uninstall-boot

korsync_users:
	@./scripts/korsync-users.sh $(ARGS)

permissions_check:
	@./scripts/permissions.py check --runtime $(RUNTIME)

permissions_repair:
	@./scripts/permissions.py repair --runtime $(RUNTIME) --recursive

permissions_smoke:
	@./scripts/permissions.py smoke --runtime $(RUNTIME)

permissions_host_smoke:
	@./scripts/permissions.py host-smoke --runtime $(RUNTIME)

rotate_nginx_logs:
	@./scripts/rotate-nginx-logs.sh

prune_cache:
	@./scripts/prune-nginx-cache.sh

sanity_fast:
	@echo "Running fast sanity checks..."
	@pre-commit run --all-files

sanity_full: sanity_fast
	@echo "Running full push checks (history secret scan, checkov, trivy, links)..."
	@SKIP=all-files-sweep pre-commit run --all-files --hook-stage pre-push

build_images:
	@echo "Building custom container images..."
	@$(COMPOSE) $(COMPOSE_FILES) --profile enabled build lazylibrarian mylar

pull_docker_images:
	@echo "Pulling container images..."
	@$(COMPOSE) $(COMPOSE_FILES) --profile enabled pull

# Blocks until gluetun is actually up, and says why when it never gets there.
# Both halves of the condition matter: a stopped container keeps reporting the
# health status it had when it stopped, so matching on health alone passes
# instantly against an exited gluetun (confirmed live: status=exited with
# health=healthy). Everything using network_mode: container:gluetun would then
# be started against a namespace that no longer exists.
# The bare timeout only ever printed "did not become healthy in time", which
# says nothing about whether the endpoint was unreachable, the key was rejected,
# or the container had already exited. Diagnosing one CI occurrence meant
# diffing two whole runs line by line to notice gluetun took 5s on the run that
# worked and gave up at 120s on the one that did not. The state line and the
# tail of gluetun's own log answer that in place.
# Waits on gluetun's own health endpoint as well as the container's health
# status, and treats either as ready.
#
# Podman runs healthchecks from transient systemd timers, and where that
# plumbing is unavailable the status simply stays "starting" forever. CI hit
# exactly that: gluetun's log showed the tunnel up and the public IP fetched
# about a second after start, while podman still reported health=starting two
# minutes later. Waiting only on the container status turns a working gateway
# into a failed build.
#
# The probe is the same request the compose healthcheck makes, run directly,
# so this is not a weaker check. It just does not depend on whether anything
# scheduled it.
define wait_for_gluetun
	@echo "Waiting for VPN gateway to be healthy (up to 180s)..."
	@timeout 180 sh -c 'until $(RUNTIME) inspect $(CONTAINER_PREFIX)gluetun --format "{{.State.Running}} {{.State.Health.Status}}" 2>/dev/null | grep -qx "true healthy" \
		|| { $(RUNTIME) inspect $(CONTAINER_PREFIX)gluetun --format "{{.State.Running}}" 2>/dev/null | grep -qx true \
			&& $(RUNTIME) exec $(CONTAINER_PREFIX)gluetun wget -q -O /dev/null http://127.0.0.1:9999/ 2>/dev/null; }; do sleep 5; done' || { \
		echo "ERROR: gluetun did not become healthy in time"; \
		echo "--- gluetun state ---"; \
		$(RUNTIME) inspect $(CONTAINER_PREFIX)gluetun \
			--format 'status={{.State.Status}} health={{.State.Health.Status}} exitcode={{.State.ExitCode}}' \
			2>/dev/null || echo "(gluetun could not be inspected; it may never have been created)"; \
		echo "--- gluetun log, last 40 lines ---"; \
		$(RUNTIME) logs --tail 40 $(CONTAINER_PREFIX)gluetun 2>&1 || echo "(no logs available)"; \
		if $(RUNTIME) inspect $(CONTAINER_PREFIX)vpn_mock >/dev/null 2>&1; then \
			$(call vpn_mock_diagnostics); \
		fi; \
		exit 1; \
	}
endef

# Sets podman's restart on health failure on the containers of the compose
# files in $(1) (#608): scripts/arm-health-restart.sh says which and why; it
# waits for each to turn healthy first. Only a warning when podman fails or
# one never leaves its start: the stack is up by then, and a failed start
# here would stop `make update` before it wires the connections.
# ARM_HEALTH_RESTART=off leaves it to a later `make arm_health_restart`, for
# a caller with a time limit of its own on `make start` (tests/ci-suite.sh).
ARM_HEALTH_RESTART ?= on
define arm_health_restart_now
RUNTIME=$(RUNTIME) VPN_PROVIDER=$(VPN_PROVIDER) \
	./scripts/arm-health-restart.sh $$($(COMPOSE) $(1) --profile enabled config --services 2>/dev/null) || \
	echo "WARNING: restart on health failure is not set on every container; an unhealthy one stays as it is until restarted by hand."
endef
define arm_health_restart
if [ "$(ARM_HEALTH_RESTART)" = off ]; then \
	echo "Restart on health failure: not set now (ARM_HEALTH_RESTART=off); make arm_health_restart sets it."; \
else \
	$(call arm_health_restart_now,$(1)); \
fi
endef

# Takes it off again before the containers of $(1) start: a container keeps
# it through a stop and a start, and a slow cold start could otherwise be
# restarted before it is up. arm_health_restart sets it once they are.
define disarm_health_restart
RUNTIME=$(RUNTIME) VPN_PROVIDER=$(VPN_PROVIDER) \
	./scripts/arm-health-restart.sh --off $$($(COMPOSE) $(1) --profile enabled config --services 2>/dev/null) || \
	echo "WARNING: restart on health failure could not be taken off every container before the start."
endef

arm_health_restart: ## Set podman's restart on health failure on every healthy container (make start does)
	@$(call arm_health_restart_now,$(COMPOSE_FILES))

# Blocks until vpn_mock's wg0 is up, bringing it up by hand when the image's
# own attempt failed. On GitHub's ubuntu-26.04 runners (kernel 7.0) the
# image's first `wg-quick up` dies on "/usr/bin/readlink: Permission denied"
# and the image then leaves the tunnel down for the life of the container, so
# gluetun connects to nothing (#370). The same readlink runs fine in that
# container moments later (measured: unconfined, no LSM, same seccomp), so
# running wg-quick again is enough, as long as it goes through bash: started
# through its own shebang, wg-quick fails the same way every time, while
# `bash /usr/bin/wg-quick` brings the tunnel up (measured on the same runner).
# Bounded at 60s, and a failure says so.
#
# The same runners also leave vpn_mock with no default route (only its two
# subnets and the peer), while gluetun, on the same wan network, gets one. The
# tunnel then handshakes and carries gluetun's traffic, which vpn_mock has
# nowhere to send. Adding the wan gateway as its default route restores what
# netavark gives it on 24.04.
VPN_MOCK_WG_CONF := /config/wg_confs/wg0.conf

# Starts vpn_mock when its profile is enabled, and waits on its tunnel only
# when gluetun dials it: seed-vpn-mock.sh points gluetun's
# WIREGUARD_ENDPOINT_IP at VPN_MOCK_IP, while a real key leaves gluetun on its
# own provider and vpn_mock's tunnel irrelevant. The match allows the forms
# Compose's env_file accepts (spaces around =, a quoted value).
define start_vpn_mock
	if [ "$(VPN_MOCK_PROFILE)" = "enabled" ]; then \
		echo "Starting the local mock VPN endpoint gluetun dials..."; \
		$(COMPOSE) $(COMPOSE_FILES) --profile enabled up --detach --no-recreate vpn_mock; \
		if grep -qE "^[[:space:]]*WIREGUARD_ENDPOINT_IP[[:space:]]*=[[:space:]]*[\"']?$(subst .,\.,$(VPN_MOCK_IP))[\"']?[[:space:]]*$$" $(CONFIG_FOLDER)/gluetun/.env 2>/dev/null; then \
			$(call ensure_vpn_mock_tunnel); \
		else \
			echo "gluetun does not dial vpn_mock (a real VPN key is in place); not waiting on its tunnel."; \
		fi; \
	fi
endef

define ensure_vpn_mock_tunnel
	echo "Waiting for the mock VPN tunnel (up to 60s)..."; \
	tunnel_up=false; \
	for _ in $$(seq 30); do \
		if $(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock wg show wg0 >/dev/null 2>&1; then tunnel_up=true; break; fi; \
		if $(RUNTIME) logs $(CONTAINER_PREFIX)vpn_mock 2>&1 | grep -q "All tunnels are now down"; then \
			echo "vpn_mock left its tunnel down; bringing it up by hand..."; \
			$(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock bash /usr/bin/wg-quick up $(VPN_MOCK_WG_CONF) || true; \
		fi; \
		sleep 2; \
	done; \
	if $(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock wg show wg0 >/dev/null 2>&1; then tunnel_up=true; fi; \
	if [ "$$tunnel_up" != true ]; then \
		echo "ERROR: vpn_mock's tunnel did not come up in 60s"; \
		$(call vpn_mock_diagnostics); \
		exit 1; \
	fi; \
	if ! $(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock ip -4 route show default | grep -q .; then \
		wan_gateway=$$($(RUNTIME) network inspect $(COMPOSE_PROJECT_NAME)_wan --format '{{range .Subnets}}{{.Gateway}}{{end}}'); \
		echo "vpn_mock has no default route; adding one via the wan gateway $$wan_gateway..."; \
		$(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock ip -4 route add default via "$$wan_gateway"; \
	fi
endef

# The other end of the tunnel, when vpn_mock is it. On GitHub's ubuntu-26.04
# runners gluetun completes its WireGuard setup and then gets no traffic
# through (#370), and gluetun's own log cannot say whether the handshake,
# forwarding or NAT inside vpn_mock is what failed.
define vpn_mock_diagnostics
	echo "--- kernel: $$(uname -r) ---"; \
	echo "--- vpn_mock log, last 40 lines ---"; \
	$(RUNTIME) logs --tail 40 $(CONTAINER_PREFIX)vpn_mock 2>&1 || true; \
	echo "--- vpn_mock wg show ---"; \
	$(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock wg show 2>&1 || true; \
	echo "--- vpn_mock addresses, routes and firewall ---"; \
	$(RUNTIME) exec $(CONTAINER_PREFIX)vpn_mock sh -c 'ip -d -br link; ip -br addr; ip route; sysctl net.ipv4.ip_forward; iptables -S; iptables -t nat -S; nft list ruleset' 2>&1 || true; \
	if $(RUNTIME) inspect $(CONTAINER_PREFIX)gluetun --format "{{.State.Running}}" 2>/dev/null | grep -qx true; then \
		echo "--- gluetun addresses and routes ---"; \
		$(RUNTIME) exec $(CONTAINER_PREFIX)gluetun sh -c 'ip -br link; ip -br addr; ip route; ip rule' 2>&1 || true; \
	fi
endef

# podman-compose restarts every service concurrently with no dependency ordering
# (see transfer_service_status() in podman_compose.py), so services using
# network_mode: container:gluetun would race gluetun's own restart and could be
# left attached to its old, torn down network namespace. Restart gluetun first,
# wait for it to be healthy again, then restart everything else.
restart:
	@$(call disarm_health_restart,$(STOP_COMPOSE_FILES))
	@echo "Restarting VPN gateway..."
	@$(COMPOSE) $(STOP_COMPOSE_FILES) --profile enabled restart gluetun
	$(call wait_for_gluetun)
	@echo "Restarting remaining containers..."
	@services=$$($(COMPOSE) $(STOP_COMPOSE_FILES) --profile enabled config --services 2>/dev/null | grep -vx gluetun); \
	$(COMPOSE) $(STOP_COMPOSE_FILES) --profile enabled restart $$services
	@$(call arm_health_restart,$(STOP_COMPOSE_FILES))

# Recreates the container of one service, SERVICE=<name>, so a changed .env
# value (a memory limit, a port, a mount) reaches it: `make start` runs
# `up --no-recreate` and keeps a running container as it was. compose runs
# here the way `make start` runs it, which a compose command typed by hand
# does not (docs/MAKE_COMMANDS.md): the same compose files, the image pins
# make exports, COMPOSE_PROJECT_NAME and the enabled profile, after the same
# guards and file steps `make start` runs first. Those run only once the
# name is valid, through a sub make so `make -j` cannot start them early.
#
# It never changes routing. The route files are those `make start` used:
# ROUTE_FILES where that is set (command line, environment or .env, even to
# the default), else those of the VPN_ON the stack was started with: the one
# `make start` saved, an empty one included, and the one given now only when
# none was saved. A VPN_ON on the command line that differs from it is
# refused, and a VPN_ON changed in .env is named in a warning: a route
# change moves a service's network alias to gluetun, which only `make down`
# then `make start` recreates with it. --no-deps: that one container.
#
# Refused: gluetun, since every container in its network namespace would be
# left without a network, and vpn_mock, whose tunnel `make start` brings up
# and routes by hand; `make down` then `make start` recreates them with the
# rest. compose can report success for a container that did not start, so
# the service's container is inspected by name, last (after the health
# action below, which can wait minutes), and must be running and carry this
# project's compose label (another checkout may hold the name).
# Under Podman a recreated container loses restart on health failure, so it
# is taken off first and set again afterwards, as `make start` does, whether
# or not the recreate went through: a failed one leaves the old container,
# which gets it back. SERVICE is read from the environment (make exports a
# command line variable to its recipes), never spliced into the shell.
RECREATE_STARTED_VPN_ON := $(if $(wildcard $(VPN_STATE_FILE)),$(LAST_VPN_ON),$(VPN_ON))
RECREATE_STARTED_LIST := $(strip $(subst $(comma),$(space),$(RECREATE_STARTED_VPN_ON)))
RECREATE_VPN_ON_DIFFERS := $(strip $(filter-out $(VPN_ON_LIST),$(RECREATE_STARTED_LIST)) $(filter-out $(RECREATE_STARTED_LIST),$(VPN_ON_LIST)))
RECREATE_VPN_ON_CHANGED := $(if $(filter command line,$(origin VPN_ON)),$(RECREATE_VPN_ON_DIFFERS))
RECREATE_VPN_ON_DRIFT := $(if $(filter command line,$(origin VPN_ON)),,$(RECREATE_VPN_ON_DIFFERS))
RECREATE_COMPOSE_FILES := $(if $(ROUTE_FILES_SET),$(COMPOSE_FILES),--file docker-compose.yml $(foreach route_file,$(call vpn_route_files,$(RECREATE_STARTED_LIST)),--file $(route_file)))
RECREATE_STEPS := storage_guard podman_userns_guard seed_flaresolverr_chromedriver calibre_library calibre_checker_secret recyclarr_api_key_secret recyclarr_url_bases permissions_repair gluetun_auth nginx_disabled_apps homepage_services
recreate:
	@case "$$SERVICE" in \
		'' | *[!a-z0-9_-]*) echo "Usage: make recreate SERVICE=<service> (a compose service name, such as calibre)" >&2; exit 1 ;; \
		gluetun | vpn_mock | $(or $(VPN_PROVIDER),gluetun)) echo "ERROR: $$SERVICE is not recreated on its own: the containers that reach the VPN through it would be left without a network. Run 'make down' then 'make start' instead." >&2; exit 1 ;; \
	esac; \
	if [ -n "$(RECREATE_VPN_ON_CHANGED)" ]; then \
		echo "ERROR: VPN_ON=$(VPN_ON) differs from the one the stack was started with ($(or $(RECREATE_STARTED_VPN_ON),none)), and a route change takes 'make down' then 'make start VPN_ON=$(VPN_ON)'." >&2; exit 1; \
	fi
	@$(MAKE) --no-print-directory $(RECREATE_STEPS)
	@if ! services="$$($(COMPOSE) $(RECREATE_COMPOSE_FILES) --profile enabled config --services)"; then \
		echo "ERROR: compose could not read the stack's configuration (above)." >&2; exit 1; \
	fi; \
	if ! printf '%s\n' "$$services" | grep -qxF -- "$$SERVICE"; then \
		echo "ERROR: $$SERVICE is not an enabled service of this stack: check the name, and its profile in .env." >&2; exit 1; \
	fi
	@if [ -n "$(RECREATE_VPN_ON_DRIFT)" ]; then \
		echo "WARNING: VPN_ON in .env ($(or $(VPN_ON),none)) differs from the one the stack was started with ($(or $(RECREATE_STARTED_VPN_ON),none)), which this recreate keeps. 'make down' then 'make start' applies the new one."; \
	fi
	@if [ "$(RUNTIME)" = podman ]; then \
		RUNTIME=$(RUNTIME) VPN_PROVIDER=$(VPN_PROVIDER) ./scripts/arm-health-restart.sh --off "$$SERVICE" || \
			echo "WARNING: restart on health failure could not be taken off $$SERVICE before it is recreated."; \
	fi; \
	status=0; \
	$(COMPOSE) $(RECREATE_COMPOSE_FILES) --profile enabled up --detach --force-recreate --no-deps "$$SERVICE" || status=$$?; \
	if [ "$(RUNTIME)" != podman ]; then \
		:; \
	elif [ "$(ARM_HEALTH_RESTART)" = off ]; then \
		echo "Restart on health failure: not set now (ARM_HEALTH_RESTART=off); make arm_health_restart sets it."; \
	else \
		RUNTIME=$(RUNTIME) VPN_PROVIDER=$(VPN_PROVIDER) ./scripts/arm-health-restart.sh "$$SERVICE" || \
			echo "WARNING: restart on health failure is not set on $$SERVICE; an unhealthy one stays as it is until restarted by hand."; \
	fi; \
	if [ "$$status" -eq 0 ] && [ "$$($(RUNTIME) container inspect -f '{{.State.Running}} {{index .Config.Labels "com.docker.compose.project"}}' "$(CONTAINER_PREFIX)$$SERVICE" 2>/dev/null)" != "true $(COMPOSE_PROJECT_NAME)" ]; then \
		echo "ERROR: $(CONTAINER_PREFIX)$$SERVICE is not running after the recreate; see '$(RUNTIME) logs $(CONTAINER_PREFIX)$$SERVICE'." >&2; \
		status=1; \
	fi; \
	exit "$$status"

# gluetun's own `restart: unless-stopped` policy can also fire it back up on
# its own (lost WireGuard handshake, OOM kill, etc.) outside of `make
# restart` entirely. `depends_on: restart: true` in the compose files is
# meant to cover exactly this, but podman-compose (checked through 1.6.0,
# the latest release) only ever reads the `condition` key and silently
# ignores `restart`, so nothing actually restarts these containers when that
# happens. Detect and fix it after the fact: any container sharing gluetun's
# network namespace whose StartedAt predates gluetun's current StartedAt has
# a stale namespace and gets restarted.
# Service names, not container names: heal_vpn_dependents prefixes each one
# with CONTAINER_PREFIX itself, so this list stays readable and stays valid
# whatever a checkout sets.
VPN_DEPENDENT_CONTAINERS := qbittorrent jdownloader2 sabnzbd

heal_vpn_dependents:
	@if [ "$$($(RUNTIME) inspect $(CONTAINER_PREFIX)gluetun --format '{{.State.Running}}' 2>/dev/null)" != "true" ]; then \
		echo "gluetun is not running, nothing to heal."; \
		exit 0; \
	fi; \
	gluetun_started=$$($(RUNTIME) inspect $(CONTAINER_PREFIX)gluetun --format '{{json .State.StartedAt}}' | tr -d '"'); \
	gluetun_epoch=$$(date -d "$$gluetun_started" +%s); \
	stale=""; \
	for c in $(VPN_DEPENDENT_CONTAINERS); do \
		container="$(CONTAINER_PREFIX)$$c"; \
		if [ "$$($(RUNTIME) inspect $$container --format '{{.State.Running}}' 2>/dev/null)" != "true" ]; then \
			continue; \
		fi; \
		c_started=$$($(RUNTIME) inspect $$container --format '{{json .State.StartedAt}}' | tr -d '"'); \
		c_epoch=$$(date -d "$$c_started" +%s); \
		if [ "$$c_epoch" -lt "$$gluetun_epoch" ]; then \
			stale="$$stale $$container"; \
		fi; \
	done; \
	if [ -n "$$stale" ]; then \
		echo "Restarting containers stale relative to gluetun:$$stale"; \
		$(RUNTIME) restart $$stale; \
	else \
		echo "All VPN-namespace-sharing containers are already fresh."; \
	fi

# Rotate API keys and login passwords. Pass SERVICE=<name> to limit the scope,
# e.g. `make rotate_passwords SERVICE=sonarr`. Defaults to all services.
rotate_all:
	@./scripts/rotate-all.sh $(or $(SERVICE),all)

rotate_api_keys:
	@./scripts/rotate-api-keys.sh $(or $(SERVICE),all)

rotate_passwords:
	@./scripts/rotate-passwords.sh $(or $(SERVICE),all)

# Wires qBittorrent/SABnzbd into Sonarr/Radarr/Lidarr/Whisparr as
# download clients, and those apps (plus LazyLibrarian/Mylar) into Prowlarr
# as Applications, all through each app's own live API. Idempotent: safe to
# re-run any time, including after a rotation. See docs/CONNECTIONS.md for
# what this covers and what's already wired without it.
wire_connections:
	@./scripts/wire-connections.sh

# Applies .env.tests' profile overrides on top of .env and, if no real VPN
# key is present yet, seeds the local mock WireGuard endpoint so gluetun
# doesn't need one. See docs/VPN_MOCK.md. Never run this against a real
# deployment: it changes which profiles are enabled and, like bootstrap
# itself, is meant for a disposable clone.
enable_test_profiles:
	@./scripts/enable-test-profiles.sh

# Enables every profile with real pytest coverage, bootstraps from scratch,
# and runs the full suite plus rinse_and_repeat: `make bootstrap_tests`. One
# command for the validation this session's own manual walkthrough did by hand
# before finding three bugs that had never been exercised (see
# docs/VPN_MOCK.md, docs/CONNECTIONS.md). It runs in the nested test runner
# like every other test target (see "Where the suite runs" below), so the
# bootstrap, and the credentials it rotates, belong to a throwaway stack and
# never to this checkout.
bootstrap_tests:
	$(call nested_suite,bootstrap suite_full suite_rinse)

# Refuses to start when external storage is configured but not mounted. The
# fstab entry uses nofail so a NAS that is down cannot hold up boot, which
# means the stack can otherwise come up against an empty data/ and the
# downloaders will happily write into the directory underneath the mountpoint.
# See docs/STORAGE.md.
storage_guard:
	@./scripts/storage-mount.sh status >/dev/null 2>&1 || { \
		remote="$$(grep -m1 '^STORAGE_REMOTE=' .env | cut -d= -f2- | tr -d '"')"; \
		if [ -n "$$remote" ]; then \
			echo "ERROR: STORAGE_REMOTE is set ($$remote) but the share is not mounted."; \
			echo "Run 'make storage_mount' first, or clear STORAGE_REMOTE to use local disk."; \
			exit 1; \
		fi; \
	}

# podman_exporter and podman_limits_exporter set userns_mode, and podman-compose
# runs every service in a pod unless told not to (--in-pod false). podman before
# 5.8.0 refuses a container with its own user namespace in a pod when it creates
# it, "Error: --userns and --pod cannot be set together", so make start used to
# fail on those two containers alone, after everything else was up (#399, #127).
# 5.8.0 replaced that CLI check (podman#26848) with one in libpod that refuses
# only a pod with an infra container, and podman-compose's pod has none
# (--infra=false). Refusing here, before anything starts, names the ways out.
# Only podman-compose makes the pod: the "podman compose" fallback runs
# docker-compose, which does not. See docs/PODMAN.md.
podman_userns_guard:
	@[ "$(RUNTIME)" = podman ] || exit 0; \
	[ "$(PODMAN_EXPORTER_PROFILE)" = enabled ] || [ "$(PODMAN_LIMITS_EXPORTER_PROFILE)" = enabled ] || exit 0; \
	case "$(COMPOSE)" in podman-compose*) ;; *) exit 0 ;; esac; \
	case "$(COMPOSE)" in *"--in-pod false"* | *"--in-pod=false"*) exit 0 ;; esac; \
	version="$$(podman version --format '{{.Client.Version}}' 2>/dev/null || true)"; \
	major="$${version%%.*}"; minor="$${version#*.}"; minor="$${minor%%.*}"; \
	case "$$major.$$minor" in *[!0-9.]* | .* | *.) exit 0 ;; esac; \
	if [ "$$major" -gt 5 ] || { [ "$$major" -eq 5 ] && [ "$$minor" -ge 8 ]; }; then exit 0; fi; \
	echo "ERROR: podman $$version cannot create podman_exporter or podman_limits_exporter in a pod."; \
	echo "Both set userns_mode, and podman before 5.8.0 refuses that inside a pod with"; \
	echo "'Error: --userns and --pod cannot be set together'. Any one of these fixes it:"; \
	echo "  - upgrade podman to 5.8.0 or later;"; \
	echo "  - run the stack without a pod: make start \"COMPOSE=podman-compose --in-pod false\","; \
	echo "    with the same COMPOSE= on stop, restart and every other target that runs compose;"; \
	echo "  - set PODMAN_EXPORTER_PROFILE=disabled and PODMAN_LIMITS_EXPORTER_PROFILE=disabled in .env."; \
	echo "See docs/PODMAN.md."; \
	exit 1

# The keys to gluetun's control server and the files built from them (#667):
# gluetun's auth file, the header nginx sends and the exporter's key. A key is
# written once, when missing; the rest is rebuilt from the keys on every start.
# The script reads CONFIG_FOLDER from .env itself, as compose does, quotes and
# all. See scripts/write-gluetun-auth.sh.
gluetun_auth:
	@RUNTIME="$(RUNTIME)" ./scripts/write-gluetun-auth.sh

# nginx's list of disabled apps, for its "app is disabled" page (#415), from
# .env's profiles. Every start target depends on it, since each one starts
# apps from those profiles. `up --no-recreate` leaves a running nginx as it
# is, so it is reloaded here to read the new list; a stopped one reads it at
# start. After gluetun_auth, even under `make -j`, so that reload reads a new
# gluetun header too.
nginx_disabled_apps: gluetun_auth
	@./scripts/generate-nginx-disabled-apps.py
	@if [ "$$($(RUNTIME) container inspect -f '{{.State.Running}}' $(CONTAINER_PREFIX)nginx 2>/dev/null)" = true ]; then \
		$(RUNTIME) exec $(CONTAINER_PREFIX)nginx nginx -s reload >/dev/null 2>&1 \
			|| echo "WARNING: nginx refused to reload and kept its previous configuration; see '$(RUNTIME) logs $(CONTAINER_PREFIX)nginx'."; \
	fi

# Homepage's services.yaml, from its template and .env's profiles, which
# `make start` writes in its recipe. A recreate runs it too, so a template
# change pulled with an image bump (Jellyfin 12's widget needs `version: 2`)
# reaches the dashboard after `make recreate SERVICE=jellyfin` as well;
# Homepage reads the file again without a restart of its own. After
# permissions_repair, even under `make -j`, which sets the config folder's
# modes and ACLs while it runs and could refuse the write midway. A failure
# is a warning, not the end of the recreate: the generator reads .env alone,
# so a setting given only in the shell, which compose would take, stops it,
# and the dashboard is no reason to skip recreating a container.
.PHONY: homepage_services
homepage_services: permissions_repair
	@echo "Generating Homepage's services.yaml for the currently enabled profiles..."
	@./scripts/generate-homepage-services.py || \
		echo "WARNING: Homepage's services.yaml was not regenerated (above). Unless writing it failed, the dashboard keeps its previous one until 'make start'."

# log_rotator was renamed cron_log_rotator (#577). Compose no longer knows the
# old container, so it would keep rotating the same logs beside the new one.
# Only this project's: matched by its compose project label as well as by name.
.PHONY: remove_legacy_log_rotator
remove_legacy_log_rotator:
	@legacy="$$($(RUNTIME) ps -a -q --filter label=com.docker.compose.project=$(COMPOSE_PROJECT_NAME) --filter 'name=^$(CONTAINER_PREFIX)log_rotator$$')" \
		|| { echo "ERROR: could not list containers to check for a leftover $(CONTAINER_PREFIX)log_rotator."; exit 1; }; \
	if [ -n "$$legacy" ]; then \
		echo "Removing $(CONTAINER_PREFIX)log_rotator, now cron_log_rotator..."; \
		$(RUNTIME) rm -f $$legacy >/dev/null; \
	fi

start: storage_guard podman_userns_guard seed_flaresolverr_chromedriver calibre_library calibre_checker_secret recyclarr_api_key_secret recyclarr_url_bases permissions_repair gluetun_auth nginx_disabled_apps remove_legacy_log_rotator
	@# Says so when .env still carries pins that override versions.env, the
	@# reason a deployment that pulled would otherwise keep its old images.
	@./scripts/migrate-versions.py --check
	@# Adds a setting a seeded configs/<service>/.env lacks that its example
	@# gained, so a pull and a start get it without `make update` (#607).
	@./scripts/migrate-configs.py
	@echo "Generating Homepage's services.yaml for the currently enabled profiles..."
	@./scripts/generate-homepage-services.py
	@if [ "$(RUNTIME)" = "podman" ]; then \
		stopping=$$(podman ps -a --format "{{.ID}} {{.State}}" | awk '/stopping/{print $$1}'); \
		if [ -n "$$stopping" ]; then \
			echo "Force-killing containers stuck in stopping state..."; \
			echo "$$stopping" | xargs podman kill 2>/dev/null || true; \
		fi \
	fi
	@echo "Ensuring required networks exist..."
	@./scripts/check-network-subnets.sh
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_apps || $(RUNTIME) network create --subnet ${APPS_SUBNET} --ip-range ${APPS_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_apps
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_services || $(RUNTIME) network create --internal --subnet ${SERVICES_SUBNET} --ip-range ${SERVICES_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_services
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_media || $(RUNTIME) network create --subnet ${MEDIA_SUBNET} --ip-range ${MEDIA_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_media
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_observability || $(RUNTIME) network create --internal --subnet ${OBSERVABILITY_SUBNET} $(COMPOSE_PROJECT_NAME)_observability
	@$(call disarm_health_restart,$(COMPOSE_FILES))
	@echo "Starting VPN gateway..."
	# vpn_mock has to be up before gluetun, not alongside everything else.
	# When VPN_MOCK_PROFILE is enabled, vpn_mock IS the WireGuard endpoint
	# gluetun dials (docs/VPN_MOCK.md), and gluetun's healthcheck only passes
	# once that tunnel carries traffic. wait_for_gluetun below then blocks on
	# exactly that for 180s, while vpn_mock would only start in the "all
	# containers" pass underneath it. From a fully stopped stack that is a
	# deadlock: confirmed live, gluetun sat in a restart loop logging
	# "dial tcp4: lookup github.com: i/o timeout" until the wait timed out and
	# the whole target failed, and starting vpn_mock by hand made gluetun
	# healthy within 10s with nothing else changed. It went unnoticed because
	# seed-vpn-mock.sh leaves vpn_mock running, so the first bootstrap after
	# seeding works and only a later down/up cycle exposes it.
	@$(call start_vpn_mock)
	@$(COMPOSE) $(COMPOSE_FILES) --profile enabled up --detach --no-recreate gluetun
	$(call wait_for_gluetun)
	@echo "Starting all containers..."
	# Run in the background and judged by what is running, not by whether it
	# returned. podman-compose answers neither question on its own: it returns 0
	# when every container failed to create, and intermittently never returns when
	# they all succeeded. Polling alongside it means a start costs what the stack
	# actually needs rather than the full bound on the hang, and the assert stops
	# early once the process is gone since nothing more will appear then.
	@set -e; \
	$(COMPOSE) $(COMPOSE_FILES) --profile enabled up --detach --no-recreate & \
	up_pid=$$!; \
	trap 'kill $$up_pid 2>/dev/null || true' EXIT; \
	COMPOSE_UP_PID=$$up_pid ./scripts/assert-stack-started.sh $(COMPOSE_FILES)
	@$(call arm_health_restart,$(COMPOSE_FILES))
	@echo "$(VPN_ON)" > $(VPN_STATE_FILE)

# The password of cron_calibre_checker's read-only content server account
# (#578): random, written once when missing, so an install that only ever
# runs `make start` gets one too. The compose secret needs the file to exist;
# scripts/wire-connections.sh creates the account with it. Mode 644, as every
# secret here (scripts/seed-secrets.sh says why).
CALIBRE_CHECKER_PASSWORD_FILE := configs/calibre/secrets/checker_password.txt
calibre_checker_secret:
	@[ -s $(CALIBRE_CHECKER_PASSWORD_FILE) ] || { \
		umask 022; head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 >$(CALIBRE_CHECKER_PASSWORD_FILE); \
		echo "Wrote a random password for the Calibre checker's account to $(CALIBRE_CHECKER_PASSWORD_FILE)."; }
	@chmod 644 $(CALIBRE_CHECKER_PASSWORD_FILE)

# The key Recyclarr 9's server requires on its API (at least 32 characters),
# random and written once when missing, as the Calibre checker's password
# above, and mode 644 whatever wrote it, since the container's own user reads
# it. Only the server and its own CLI, in the same container, read it.
RECYCLARR_API_KEY_FILE := configs/recyclarr/secrets/api_key.txt
recyclarr_api_key_secret:
	@[ -s $(RECYCLARR_API_KEY_FILE) ] || { \
		mkdir -p $(dir $(RECYCLARR_API_KEY_FILE)); \
		umask 022; head -c 96 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 48 >$(RECYCLARR_API_KEY_FILE); \
		echo "Wrote a random key for Recyclarr's server to $(RECYCLARR_API_KEY_FILE)."; }
	@chmod 644 $(RECYCLARR_API_KEY_FILE)
	@[ "$(RECYCLARR_PROFILE)" = disabled ] || \
		[ "$$(tr -d '\n' <$(RECYCLARR_API_KEY_FILE) | wc -c)" -ge 32 ] || { \
		echo "ERROR: $(RECYCLARR_API_KEY_FILE) holds fewer than 32 characters, which Recyclarr's server refuses."; \
		echo "Write a longer key into it, or delete it so 'make start' writes a random one."; \
		exit 1; }
	@! grep -qsE '^[[:space:]]*(export[[:space:]]+)?CRON_SCHEDULE[[:space:]]*=' $(CONFIG_FOLDER)/recyclarr/.env || \
		echo "WARNING: $(CONFIG_FOLDER)/recyclarr/.env sets CRON_SCHEDULE, which Recyclarr 9 ignores (it syncs daily at midnight). Move the schedule to server.schedule.cron in $(CONFIG_FOLDER)/recyclarr/config/settings.yml."

# Sonarr and Radarr serve under a URL base (/sonarr, /radarr) and redirect a
# request without it, which Recyclarr 8 followed and Recyclarr 9 fails on.
# A secrets.yml seeded before Recyclarr 9 holds the old URLs; the default
# ones get their URL base here, and any other is left as it is.
RECYCLARR_SECRETS_FILE := $(CONFIG_FOLDER)/recyclarr/config/secrets.yml
recyclarr_url_bases:
	@[ ! -f $(RECYCLARR_SECRETS_FILE) ] || \
		! grep -qE '^(sonarr_url: http://sonarr:8989|radarr_url: https://radarr:7879)/?[[:space:]]*$$' $(RECYCLARR_SECRETS_FILE) || { \
		sed -i -E 's#^(sonarr_url: http://sonarr:8989)/?[[:space:]]*$$#\1/sonarr#; s#^(radarr_url: https://radarr:7879)/?[[:space:]]*$$#\1/radarr#' $(RECYCLARR_SECRETS_FILE) || { \
			echo "ERROR: could not add the Sonarr and Radarr URL bases to $(RECYCLARR_SECRETS_FILE)."; exit 1; }; \
		echo "Added the Sonarr and Radarr URL bases to $(RECYCLARR_SECRETS_FILE), which Recyclarr 9 needs."; }

start_library: storage_guard calibre_library calibre_checker_secret recyclarr_api_key_secret recyclarr_url_bases permissions_repair gluetun_auth nginx_disabled_apps
	@echo "Starting Media Library containers..."
	@./scripts/check-network-subnets.sh
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_apps || $(RUNTIME) network create --subnet ${APPS_SUBNET} --ip-range ${APPS_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_apps
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_services || $(RUNTIME) network create --internal --subnet ${SERVICES_SUBNET} --ip-range ${SERVICES_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_services
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_media || $(RUNTIME) network create --subnet ${MEDIA_SUBNET} --ip-range ${MEDIA_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_media
	# cron_calibre_checker is scraped there (#578).
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_observability || $(RUNTIME) network create --internal --subnet ${OBSERVABILITY_SUBNET} $(COMPOSE_PROJECT_NAME)_observability
	@$(call disarm_health_restart,--file docker-compose.yml --file docker-compose-media-library.yml)
	@$(COMPOSE) --file docker-compose.yml --file docker-compose-media-library.yml --profile enabled up --detach --no-recreate
	@$(call arm_health_restart,--file docker-compose.yml --file docker-compose-media-library.yml)

start_observability: storage_guard podman_userns_guard permissions_repair gluetun_auth nginx_disabled_apps remove_legacy_log_rotator
	@echo "Starting Observability containers..."
	@./scripts/check-network-subnets.sh
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_apps || $(RUNTIME) network create --subnet ${APPS_SUBNET} --ip-range ${APPS_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_apps
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_services || $(RUNTIME) network create --internal --subnet ${SERVICES_SUBNET} --ip-range ${SERVICES_DYNAMIC_IP_RANGE} $(COMPOSE_PROJECT_NAME)_services
	@$(RUNTIME) network exists $(COMPOSE_PROJECT_NAME)_observability || $(RUNTIME) network create --internal --subnet ${OBSERVABILITY_SUBNET} $(COMPOSE_PROJECT_NAME)_observability
	@$(call disarm_health_restart,--file docker-compose-observability.yml)
	@$(COMPOSE) --file docker-compose-observability.yml --profile enabled up --detach
	@$(call arm_health_restart,--file docker-compose-observability.yml)

stop: stop_all

stop_all: remove_legacy_log_rotator
	@echo "Stopping containers (if they are running)..."
	@$(COMPOSE) $(STOP_COMPOSE_FILES) --profile enabled stop

# The whole update routine, stopping at the first step that fails: refuse a
# dirty or diverged tree, down, backup-full, fast forward, migrate_versions,
# migrate_configs, pull images, start, wire. Prints the old and new commit, the images that
# moved, the backup and how to roll back. See scripts/update.sh and
# docs/MAKE_COMMANDS.md, "Updating".
update:
	@RUNTIME="$(RUNTIME)" MAKE="$(MAKE)" ./scripts/update.sh

# What update_containers used to do (stop, pull, up) skipped the backup, the
# git pull and the wiring, so it is the full routine now.
update_containers: update

# Installs a weekly cron entry running `make update`, logging to
# logs/update.log. Off unless run; ARGS=--remove takes it out again.
update-schedule:
	@./scripts/schedule-update.sh $(ARGS)

# Clears the image pins an older .env still carries, so versions.env applies,
# keeping any marked as a deliberate hold. Backs .env up first. See
# scripts/migrate-versions.py.
migrate_versions:
	@./scripts/migrate-versions.py

# Adds the settings a service's .env.example gained since its live copy was
# seeded, keeping any value already set. Backs each changed file up first.
# See scripts/migrate-configs.py.
migrate_configs:
	@./scripts/migrate-configs.py

update_pre_commit:
	@echo "Updating pre-commit hooks..."
	@pre-commit autoupdate

# Where the suite runs. Never against this host's engine and never with this
# host's Python: every target below streams the files git would commit into
# a throwaway container of the podman-nested image (a rootless podman inside
# podman, from devcontainer-airlock), which stands its own stack up in its own
# storage and runs pytest there. A deployment running on this machine is
# invisible to it, and nothing it starts outlives it. docs/TESTING.md, "Where
# the suite runs", has the reasoning; tests/ci-suite.sh has the steps, which
# are exactly what integration-tests.yml runs, since that workflow calls
# `make test_nested` too.
#
# The run flags are the image's documented ones (devcontainer-airlock's
# docs/IMAGES.md, "The nested test runner"), plus two devices the stack
# itself needs passed on: /dev/kmsg for cadvisor, and /dev/null standing in
# for a GPU render node, because Jellyfin maps JELLYFIN_DRI_DEVICE and a
# container inside a container cannot be handed the /dev/dri directory.
#
# No --user: the image starts as container root so its init can hand the
# nested engine a cgroup subtree where the host delegates one, then drops to
# the podman account before the command runs, and prints one line saying
# whether nested cgroups are on (devcontainer-airlock's docs/IMAGES.md,
# "Cgroups for the nested containers"). With them on, podman stats has data
# and the stack's *_CPUS and *_MEMORY limits are enforced inside the runner.
# `--user podman` would still work, with them off. A `podman exec` into the
# running container is root by default, so it needs `--user podman` to reach
# the nested engine; nothing here execs into it.
#
# NESTED_MEMORY caps the whole stack (8g fits the full test profile set);
# set it empty where the outer engine cannot apply a cgroup limit.
# NESTED_LABEL is the outer container's SELinux label. An SELinux host passes
# the TUN device on to gluetun under container_engine_t only with
# devcontainer-airlock's host/selinux policy module installed, and that module
# does not cover /dev/kmsg, which cadvisor reads and container_engine_t cannot
# even stat. Such a host sets NESTED_LABEL=disable for the full profile set
# (tests/ci-suite.sh stops early and says so otherwise). Where SELinux is off
# the option does nothing.
# NESTED_STORAGE is the named volume holding the nested images, kept between
# runs so they are not pulled again; `podman volume rm` it to reclaim the
# space. NESTED_REGISTRY_SECRET names a podman secret holding a registry
# auth file for the nested pulls (CI's Docker Hub login).
# SUITE_DISABLE_PROFILES switches *_PROFILE variables off after the test
# profiles are applied, for a reduced stack on a machine short of memory.
#
# The container is named and removed with `podman rm -v` on the way out as
# well as by --rm: a killed client can leave the container running, and the
# image declares anonymous volumes that only -v removes.
#
# renovate: datasource=docker depName=ghcr.io/ivan-pinatti-labs/airlock-podman-nested
NESTED_IMAGE ?= ghcr.io/ivan-pinatti-labs/airlock-podman-nested:latest@sha256:982dbc2c081c62f6fff6b4c65c311bf78107cc15eb061b0650030dde67ce00df
NESTED_RUNTIME ?= podman
NESTED_MEMORY ?= 8g
NESTED_LABEL ?= type:container_engine_t
NESTED_STORAGE ?= $(COMPOSE_PROJECT_NAME)-nested-storage
NESTED_NAME ?= $(COMPOSE_PROJECT_NAME)-nested
NESTED_DRI_DEVICE ?= /dev/dri/card0
NESTED_REGISTRY_SECRET ?=
SUITE_DISABLE_PROFILES ?=

# Runs tests/ci-suite.sh $(1) in the nested runner. The tree is unpacked into
# a fresh git repository, so the hygiene tests that ask git what is tracked
# and ignored see exactly what was committed.
define nested_suite
	@set -u; out="$$(mktemp -d)"; name="$(NESTED_NAME)"; \
	trap '$(NESTED_RUNTIME) rm -v --force --time 10 "$$name" >/dev/null 2>&1; rm -rf "$$out"' EXIT; \
	trap 'exit 130' INT TERM; \
	$(coverage_sources); \
	$(NESTED_RUNTIME) run <"$$out/src.tar" --rm --interactive --name "$$name" \
		--device /dev/fuse --device /dev/net/tun --device /dev/kmsg \
		--device /dev/null:$(NESTED_DRI_DEVICE) \
		--security-opt label=$(NESTED_LABEL) --security-opt unmask=ALL \
		$(if $(NESTED_MEMORY),--memory $(NESTED_MEMORY) --memory-swap $(NESTED_MEMORY)) \
		-v "$(NESTED_STORAGE):/home/podman/.local/share/containers" \
		$(if $(NESTED_REGISTRY_SECRET),--secret $(NESTED_REGISTRY_SECRET)$(comma)target=registry-auth.json$(comma)uid=1000$(comma)mode=0400 \
			--env REGISTRY_AUTH_FILE=/run/secrets/registry-auth.json) \
		$(if $(GITHUB_ACTIONS),--env GITHUB_ACTIONS=true) \
		--env NESTED_RUNNER=1 \
		--env SUITE_PROJECT="$(COMPOSE_PROJECT_NAME)" \
		--env JELLYFIN_DRI_DEVICE="$(NESTED_DRI_DEVICE)" \
		--env SUITE_DISABLE_PROFILES="$(SUITE_DISABLE_PROFILES)" \
		--env PYTEST_ARGS="$(PYTEST_ARGS)" --env MARKER="$(MARKER)" \
		"$(NESTED_IMAGE)" bash -c 'set -e; mkdir "$$HOME/work"; cd "$$HOME/work"; \
			tar -x --no-same-owner; git init -q; git add -A; \
			exec tests/ci-suite.sh $(1)'
endef

# The suite_* targets are the tiers themselves, run by tests/ci-suite.sh
# inside the runner against the stack it stood up, and refused anywhere else.
nested_only:
	@if [ "$${NESTED_RUNNER:-}" != 1 ]; then \
		echo "ERROR: this tier runs inside the nested test runner only."; \
		echo "Run make test_nested, make test or make test_prerequisites instead."; \
		exit 1; \
	fi

PYTEST := python3 -m pytest

# Three passes instead of one invocation: most of this suite's runtime is
# concentrated in a small number of tests that mutate shared, live
# container state (rotation, wiring, killswitch), which cannot be run
# concurrently with each other; everything else is read-only and safe to
# parallelize with pytest-xdist. rotation_isolated is the subset of
# rotation/pw_rotation safe to run in parallel with itself: the
# password-rotation cases only ever touch their own container and their
# own Prowlarr Application row, and the api-key cases' shared homepage
# restart is retried against podman's transient "container state improper"
# error precisely because parallel invocations race on it (see pytest.ini
# and conftest.py's restart_container()). It gets its own parallel pass
# too, separate from the read-only tier since it still needs the live
# stack. rinse_and_repeat is excluded here entirely; see suite_rinse.
suite_full: nested_only
	@$(PYTEST) -n auto -m "not rotation and not pw_rotation and not wiring and not killswitch and not rinse_and_repeat" $(PYTEST_ARGS)
	@$(PYTEST) -n 4 --dist loadgroup -m "rotation_isolated" $(PYTEST_ARGS)
	@$(PYTEST) -m "(rotation or pw_rotation or wiring or killswitch) and not rotation_isolated" $(PYTEST_ARGS)

# The serial (rotation or pw_rotation or wiring or killswitch) tier
# suite_full runs last genuinely needs a real app restart to complete and
# report healthy within its own wait budget, over and over, for dozens of
# apps in a row. Confirmed live: that's reliable on a real bench's own
# hardware (two full clean runs, zero failures each), but not on a
# GitHub-hosted runner's shared, more constrained resources, where the
# same restarts intermittently overrun the exact same wait budgets and
# retry counts that are already tuned for exactly this kind of transient
# "container state improper" race (see this file's own comment on
# rotation_isolated above). CI runs this instead of suite_full; make test
# and make bootstrap_tests still run the full thing.
#
# wiring_readonly is the exception to that wiring exclusion: it only reads the
# wiring back and runs each app's own Test action, so it neither restarts a
# container nor writes anything, and the module's autouse fixture skips
# re-running wire-connections.sh when that is the whole selection. It does need
# the wiring to already exist, which tests/ci-suite.sh's `make wire_connections`
# step (and make bootstrap) does. Serial rather than -n auto: it is a
# handful of HTTP calls, so a worker pool costs more to start than it saves.
suite_ci: nested_only
	@$(PYTEST) -n auto -m "not rotation and not pw_rotation and not wiring and not killswitch and not rinse_and_repeat" $(PYTEST_ARGS)
	@$(PYTEST) -n 4 --dist loadgroup -m "rotation_isolated" $(PYTEST_ARGS)
	@$(PYTEST) -m "wiring_readonly" $(PYTEST_ARGS)

suite_prerequisites: nested_only
	@$(PYTEST) -m prerequisites $(PYTEST_ARGS)

suite_no_rotate_passwords: nested_only
	@$(PYTEST) -m "not pw_rotation" $(PYTEST_ARGS)

# rinse_and_repeat (stop/start and down/start cycles against the whole
# stack) is the single most expensive marker by far and, unlike
# rotation/wiring/killswitch, isn't testing a specific credential or
# connection: it's a lifecycle-stability check best run deliberately
# (before a release, after touching bootstrap/compose) rather than on
# every `make test`.
suite_rinse: nested_only
	@$(PYTEST) -m "rinse_and_repeat" $(PYTEST_ARGS)

# One marker expression in a single pytest pass, for when one marker is the
# point (`make test_marker MARKER=security`). PYTEST_ARGS="-m ..." cannot do
# this through the tiers above: each tier is its own pytest call with its own
# -m, and pytest keeps only the last -m it is given.
suite_marker: nested_only
	@if [ -z "$(MARKER)" ]; then echo "ERROR: set MARKER, for example MARKER=security"; exit 1; fi
	@$(PYTEST) -m "$(MARKER)" $(PYTEST_ARGS)

# The entry points, each a fresh nested stack. The prerequisites tier needs no
# stack, only the runner's tools and the committed tree. What the host needs
# to run a deployment is `make check_requirements`, which stays here.
test_prerequisites: ## Run the pre-flight and repository checks in the nested runner (no stack)
	$(call nested_suite,none suite_prerequisites)

test_nested: ## Stand a nested stack up and run the CI tiers; what integration-tests.yml runs
	$(call nested_suite,stack suite_ci)

# The CI tiers under the name integration-tests.yml used before it called
# test_nested. `/run-tests` always runs the default branch's copy of that
# workflow, so a pull request that changes the workflow is tested by the old
# copy, which still calls this name.
test_ci: test_nested

test: ## Stand a nested stack up and run the full suite
	$(call nested_suite,stack suite_full)

test_no_rotate_passwords: ## Stand a nested stack up and run the full suite except password rotation
	$(call nested_suite,stack suite_no_rotate_passwords)

test_extended: ## Stand a nested stack up and run the full suite plus rinse-and-repeat lifecycle cycles
	$(call nested_suite,stack suite_full suite_rinse)

# `make bootstrap` from scratch, which rotates every credential on the way,
# then the CI tiers against what it built: the part of bootstrap_tests that
# fits one CI job's budget, run nightly by nightly-tests.yml. The full suite
# and rinse_and_repeat on a bootstrapped stack stay with bootstrap_tests.
test_bootstrap: ## Bootstrap a nested stack from scratch and run the CI tiers
	$(call nested_suite,bootstrap suite_ci)

test_marker: ## Stand a nested stack up and run one marker expression, MARKER=<expression>
	@if [ -z "$(MARKER)" ]; then echo "ERROR: set MARKER, for example MARKER=security"; exit 1; fi
	$(call nested_suite,stack suite_marker)

# Coverage of the code this repository writes, held at 100%: every Python file
# in scripts/ (lines and branches, .coveragerc) under coverage.py, every shell
# script, found as COVERAGE_SHELL_SCRIPTS (lines; kcov reports no branches for bash)
# under kcov, and the JavaScript in COVERAGE_JS_SOURCES (lines, branches and
# functions) under node's own test runner. All three run the container free
# unit tier in tests/unit, never the stack. Writes the reports SonarQube Cloud
# reads, $(COVERAGE_DIR)/coverage.xml, $(COVERAGE_DIR)/shell.xml and
# $(COVERAGE_DIR)/lcov.info, and fails if any language is under 100%. .github/workflows/sonarqube.yml runs this,
# and so does the `coverage` pre-push hook. See docs/TESTING.md, "The unit
# tier".
#
# The tools run in containers that cannot see this checkout. The files git
# would commit (tracked, plus new ones not ignored) go in on standard input as
# a tar stream, so neither .env nor anything under configs/ or data/ that git
# ignores ever reaches them, and the only host path either container gets is an
# empty scratch directory for its report. Nothing else is mounted: no home
# directory, no SSH agent, no token, and no environment variable is passed in.
# Every container drops every capability; the kcov and node ones also get no
# network and a read only root filesystem. The Python container needs the network for its pip install,
# which is hash locked (tests/unit/requirements.txt). The images are pinned by
# digest, and Renovate moves the digests.
#
# The scratch directory comes from mktemp, so it lands in TMPDIR. In a
# devcontainer-airlock workbench run this as `l2 --engine --net -- make
# coverage`: the engine can only mount paths under the TMPDIR it sets.
#
# Every report is written before any verdict is given, so CI can still hand
# SonarQube the report of a run that falls short. A step that fails inside a
# container does not stop the ones after it either, so such a run still prints
# every line it is missing (`coverage xml` alone would exit 2 below
# fail_under and end the Python run before `coverage report` named them).
#
# COVERAGE_SHELL_SCRIPTS is every shell script this repository writes, found
# rather than listed, and each is held at 100%: it needs a
# tests/unit/<name>.test.sh that reaches every line of it, with every external
# command it drives (podman, docker, make, curl and the rest) replaced by a
# stub on PATH. See docs/TESTING.md, "The unit tier". The definition is below
# the images.
COVERAGE_DIR ?= coverage
COVERAGE_RUNTIME ?= $(if $(CONTAINER_HOST),podman-remote,podman)
# renovate: datasource=docker depName=docker.io/library/python
COVERAGE_PYTHON_IMAGE ?= docker.io/library/python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
# renovate: datasource=docker depName=docker.io/kcov/kcov
COVERAGE_KCOV_IMAGE ?= docker.io/kcov/kcov:latest@sha256:328f4a26c7332eeb9939c43183115d53335f1e0062a2b5b0cf0333f3e1970d41
# renovate: datasource=docker depName=docker.io/library/node
COVERAGE_NODE_IMAGE ?= docker.io/library/node:24-trixie@sha256:a9ccfa0a937cdfbe4d6ffe4ed62802b88bdb2fcaf3d4ab7ac300e6d3f006c70d
# How a shell script is found: a file git would commit (tracked, plus new ones
# not ignored; a path deleted in the working tree is dropped before awk opens
# it) whose name ends in .sh or .bash, or whose first line is a shebang running
# sh, bash or dash (any interpreter path, env with or without options). Nothing
# under tests/ counts, since those are the tests rather than the code under
# test. tests/unit/test_shell_discovery.py checks this rule and keeps it here.
#
# SHELL_EXCLUDE is shell that is not ours to cover, the same paths the
# shellcheck hook in .pre-commit-config.yaml leaves alone:
#   configs/lidarr/custom-cont-init.d/scripts_init.bash is the upstream
#     arr-scripts installer snippet, run verbatim inside the Lidarr container.
#   patches/sabnzbd/svc-sabnzbd/run is the linuxserver SABnzbd service file,
#     vendored with one change (patches/README.md). Its with-contenv shebang
#     keeps the rule from finding it today; listed so it stays out if that
#     shebang ever changes.
# SHELL_EXTRA is shell that neither its name nor a shebang identifies (a
# dotfile such as .bashrc). There is none.
SHELL_EXCLUDE := \
	configs/lidarr/custom-cont-init.d/scripts_init.bash \
	patches/sabnzbd/svc-sabnzbd/run
SHELL_EXTRA :=
# A script name outside [A-Za-z0-9._/+-] would reach the recipes as shell text
# (a committed `x;id;#.sh` would run `id`), so discovery marks it UNSAFE: and
# make stops here instead.
_shell_safe = $(if $(filter UNSAFE:,$(1)),$(error a shell script name holds a character outside A-Za-z0-9._/+-; rename it),$(1))
COVERAGE_SHELL_SCRIPTS := $(call _shell_safe,$(sort $(filter-out $(SHELL_EXCLUDE),$(shell \
	git ls-files -z --cached --others --exclude-standard 2>/dev/null \
	| xargs -0 sh -c 'for f do if [ -f "$$f" ]; then printf "./%s\0" "$$f"; fi; done' sh \
	| xargs -0 awk 'FNR == 1 { if (FILENAME ~ /^\.\/tests\//) { nextfile } if (FILENAME ~ /\.(sh|bash)$$/ || $$0 ~ /^#![[:space:]]*([^[:space:]]*\/)?(env[[:space:]]+(-[^[:space:]]+[[:space:]]+)*)?(ba|da)?sh([[:space:]]|$$)/) print (FILENAME ~ /^[A-Za-z0-9._\/+-]+$$/ ? substr(FILENAME, 3) : "UNSAFE:"); nextfile }' 2>/dev/null \
	| grep -v '^tests/')) $(SHELL_EXTRA)))
# The JavaScript this repository writes, each tested by a tests/unit/*.test.js.
COVERAGE_JS_SOURCES := configs/homepage/config/custom.js

# Builds $$out/src.tar: the files git would commit (tracked, plus new ones
# not ignored), minus any deleted in the working tree, each step checked,
# so the containers never measure a partial tree.
coverage_sources := git ls-files -z --cached --others --exclude-standard --deduplicate \
		>"$$out/all" || exit 1; \
	xargs -0 sh -c 'for f do if [ -e "$$f" ] || [ -L "$$f" ]; then printf "%s\0" "$$f"; fi; done' sh \
		<"$$out/all" >"$$out/list" || exit 1; \
	tar --create --owner=0 --group=0 --numeric-owner --null --files-from="$$out/list" --file="$$out/src.tar" || exit 1
coverage_unpack := set -e; mkdir /tmp/w; tar -x --no-same-owner -C /tmp/w; cd /tmp/w
coverage_locked := --cap-drop=ALL --security-opt no-new-privileges
coverage_sealed := $(coverage_locked) --network=none --read-only --tmpfs /tmp

# Prints the shell scripts `make coverage` measures, one per line.
print-shell-scripts:
	@printf '%s\n' $(COVERAGE_SHELL_SCRIPTS)

coverage:
	@set -u; out="$$(mktemp -d)"; trap 'rm -rf "$$out"' EXIT; \
	$(coverage_sources); \
	mkdir "$$out/python" "$$out/shell" "$$out/js"; py=0; sh=0; js=0; \
	$(COVERAGE_RUNTIME) run <"$$out/src.tar" --rm --interactive $(coverage_locked) \
		-v "$$out/python:/out:rw,Z" "$(COVERAGE_PYTHON_IMAGE)" sh -c '$(coverage_unpack); \
			pip install --quiet --disable-pip-version-check --root-user-action=ignore \
				--require-hashes --only-binary=:all: -r tests/unit/requirements.txt; \
			status=0; \
			coverage run -m pytest tests/unit --confcutdir=tests/unit -p no:cacheprovider -q || status=1; \
			coverage xml -q --fail-under=0 -o /out/coverage.xml || status=1; \
			coverage report || status=1; \
			exit $$status' || py=$$?; \
	$(COVERAGE_RUNTIME) run <"$$out/src.tar" --rm --interactive $(coverage_sealed) \
		-v "$$out/shell:/out:rw,Z" "$(COVERAGE_KCOV_IMAGE)" sh -c '$(coverage_unpack); \
			status=0; \
			kcov --include-path=$(subst $(space),$(comma),$(addprefix /tmp/w/,$(COVERAGE_SHELL_SCRIPTS))) \
				/out/kcov tests/unit/run-shell-tests.sh $(COVERAGE_SHELL_SCRIPTS) || status=1; \
			python3 scripts/convert-kcov-coverage.py /tmp/w /out/kcov/run-shell-tests.sh.*/cobertura.xml \
				/out/shell.xml $(COVERAGE_SHELL_SCRIPTS) || status=1; \
			exit $$status' || sh=$$?; \
	$(COVERAGE_RUNTIME) run <"$$out/src.tar" --rm --interactive $(coverage_sealed) \
		-v "$$out/js:/out:rw,Z" "$(COVERAGE_NODE_IMAGE)" sh -c '$(coverage_unpack); \
			status=0; node --test --experimental-test-coverage \
				$(addprefix --test-coverage-include=,$(COVERAGE_JS_SOURCES)) \
				--test-coverage-lines=100 --test-coverage-branches=100 \
				--test-coverage-functions=100 \
				--test-reporter=spec --test-reporter-destination=stdout \
				--test-reporter=lcov --test-reporter-destination=/tmp/lcov.info \
				"tests/unit/*.test.js" || status=$$?; \
			if [ -f /tmp/lcov.info ]; then \
				sed "s|^SF:/tmp/w/|SF:|" /tmp/lcov.info > /out/lcov.info || status=1; \
				for f in $(COVERAGE_JS_SOURCES); do \
					grep -qx "SF:$$f" /out/lcov.info || { echo "$$f: not in the report, so no test ran it"; status=1; }; \
				done; \
			else echo "node wrote no lcov report; see its error above"; status=1; fi; \
			exit $$status' || js=$$?; \
	mkdir -p "$(COVERAGE_DIR)" && rm -f "$(COVERAGE_DIR)/coverage.xml" "$(COVERAGE_DIR)/shell.xml" "$(COVERAGE_DIR)/lcov.info" || exit 1; \
	for report in "$$out/python/coverage.xml" "$$out/shell/shell.xml" "$$out/js/lcov.info"; do \
		if [ -f "$$report" ]; then cp "$$report" "$(COVERAGE_DIR)"/ || exit 1; fi; \
	done; \
	test "$$py" -eq 0 && test "$$sh" -eq 0 && test "$$js" -eq 0 && \
		test -s "$(COVERAGE_DIR)/coverage.xml" && test -s "$(COVERAGE_DIR)/shell.xml" && test -s "$(COVERAGE_DIR)/lcov.info"

# The workbench targets (make claude, make codex, make unlock and the rest)
# come from a devcontainer-airlock clone, by default the one next to this
# repository's main clone. Run them from a worktree: the main clone holds the
# stack's data, and devcontainer-airlock refuses it as a workspace
# (.devcontainer/README.md, "Worktrees only").
WORKBENCH_HOME ?= $(abspath $(dir $(shell git rev-parse --path-format=absolute --git-common-dir 2>/dev/null))../devcontainer-airlock)
-include $(WORKBENCH_HOME)/host/workbench.mk

.PHONY: workbench-help
ifeq ($(wildcard $(WORKBENCH_HOME)/host/workbench.mk),)
workbench-help:
	@printf '%s\n' \
		'Workbench: no devcontainer-airlock clone at $(WORKBENCH_HOME).' \
		'  Clone ivan-pinatti-labs/devcontainer-airlock there, or set WORKBENCH_HOME,' \
		'  for make claude, make codex, make unlock and the rest (.devcontainer/README.md).'
endif

# The cross-review hook from pre-commit-checklists, which the manual stage
# alone runs. It runs where the reviewer CLIs and their logins are, or in L2
# through the airlock's review broker (`l2 --review -- make cross-review`).
# --all-files keeps pre-commit from setting unstaged changes aside, so the
# hook can refuse a dirty tree.
cross-review:
	pre-commit run cross-review --hook-stage manual --all-files
