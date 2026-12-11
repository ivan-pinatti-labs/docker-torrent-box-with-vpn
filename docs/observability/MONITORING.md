# Monitoring

The observability stack collects container and host metrics with Prometheus, ships logs via
Grafana Alloy to Loki, and surfaces everything in Grafana.

## Services

| Service                | Role                                                                                    | Profile                          |
| ---------------------- | --------------------------------------------------------------------------------------- | -------------------------------- |
| podman_exporter        | Per-container metrics from the Podman socket                                            | `PODMAN_EXPORTER_PROFILE`        |
| podman_limits_exporter | Per-container CPU and PIDs limits, and swap and memory footprint from each cgroup       | `PODMAN_LIMITS_EXPORTER_PROFILE` |
| node_exporter          | Host OS and hardware metrics                                                            | `NODE_EXPORTER_PROFILE`          |
| nginx_exporter         | Nginx stub_status metrics                                                               | `NGINX_EXPORTER_PROFILE`         |
| qbittorrent_exporter   | qBittorrent metrics (free disk, listen port, etc.) and gluetun's forwarded port         | `QBITTORRENT_EXPORTER_PROFILE`   |
| sabnzbd_exporter       | SABnzbd queue, status, and downloader metrics                                           | `SABNZBD_EXPORTER_PROFILE`       |
| cron_calibre_checker   | Calibre library entries whose book file is missing (docs/CALIBRE.md, "Broken entries")  | `CRON_CALIBRE_CHECKER_PROFILE`   |
| cAdvisor               | Root-cgroup metrics (limited under rootless Podman)                                     | `CADVISOR_PROFILE`               |
| Prometheus             | Scrapes and stores time-series data                                                     | `PROMETHEUS_PROFILE`             |
| Alloy                  | Log shipper: tails configured app logs, redacts secrets, forwards to Loki               | `ALLOY_PROFILE`                  |
| Loki                   | Log storage and query backend                                                           | `LOKI_PROFILE`                   |
| Grafana                | Dashboards and alerting UI                                                              | `GRAFANA_PROFILE`                |

> **cAdvisor in rootless Podman:** cAdvisor only exposes the root cgroup (`id="/"`) when running
> under rootless Podman. It cannot provide per-container CPU or memory breakdowns. Use
> `podman_exporter` for per-container metrics and join with `podman_container_info` for
> human-readable names:
>
> ```promql
> rate(podman_container_cpu_seconds_total[5m]) * on(id) group_left(name) podman_container_info
> ```

### Podman limits exporter

`podman_limits_exporter` does not use a published exporter image. It runs
`scripts/podman-limits-exporter.py` inside a stock Python container, with the
script, the rootless Podman socket and the host's `/sys/fs/cgroup` all mounted
read-only. The script queries the libpod API and exposes five gauges and a counter on port
`9889`:

- `podman_container_cpu_limit_vcpus`: configured CPU limit in vCPUs (`0` means unlimited).
- `podman_container_pids_limit`: configured `pids_limit` (`0` means unlimited or unset).
- `podman_container_swap_usage_bytes` and `podman_container_swap_limit_bytes`: swap in
  use and its limit, read from `memory.swap.current` and `memory.swap.max` in the
  container's cgroup (cgroup v2), found from the `CgroupPath` Podman reports. Neither the
  Podman API nor cAdvisor reports swap per container under rootless Podman. The limit is
  absent when unlimited; this stack sets no `memswap_limit`, so it equals the memory
  limit (see [CONTAINER_LIMITS.md](../CONTAINER_LIMITS.md)).
- `podman_container_mem_footprint_bytes`: the memory the kernel cannot drop, from the same
  cgroup: `memory.current` less the page cache on the kernel's file lists (`active_file` and
  `inactive_file`, less `file_dirty` and `file_writeback`, which cannot be dropped until
  written back) and its reclaimable slab (`slab_reclaimable`, all from `memory.stat`), plus
  the swap in use less the swap cache (`swapcached`, pages back in RAM whose swap copy is still
  held, so already counted). That is anonymous, shared (tmpfs, `/dev/shm`) and locked memory,
  file pages not yet written back and the kernel's own, in RAM or swapped out. Unlike
  `podman_container_mem_usage_bytes` it leaves out the page cache, so the Container Memory > 80%
  alert divides it by the limit (#482). Dividing RAM and swap together by the memory limit is
  the alert's own policy: the kernel limits swap separately (`memory.swap.max`) and never counts
  it against `memory.max`, but a container whose footprint nears its memory limit is short of
  memory, wherever the kernel keeps that memory. `memory.stat` is read before and after
  `memory.current` and the smaller cache figure subtracted, so a cache that grows or shrinks
  between the reads overstates the figure rather than hiding a container near its limit. A
  container whose `memory.current` or `memory.stat` cannot be read is left out rather than
  reported as `0`.
- `podman_container_restarts_total`: Podman's `RestartCount`, the restarts it made on its own
  by the restart policy or on a failed health check, and not one by hand, which sets it back to
  `0`. Reported for every container, an exited one too, since a container in a restart loop
  is exited between restarts most of the time; the other series above cover running
  containers only. Labeled by `id` (the short ID, as `podman_exporter` has it) as well as
  `name`, so a container recreated under the same name is a series of its own. The Container
  Restarting alert reads it ([ALERTING.md](ALERTING.md#containers-that-stay-unhealthy)).

The whole cgroup tree is mounted, rather than only the user's own containers, because
the path differs by cgroup manager: systemd puts containers under the user's
`user@<uid>.service`, cgroupfs (as in CI's nested runner) under `/user`. The mount is
read only and the script reads the two swap files, `memory.current` and `memory.stat` of the
containers Podman lists.

Responses are cached for 30 seconds so Prometheus scrapes do not hammer the
Podman socket. A container whose details Podman fails to return is left out of
that scrape, rather than reported with limits of `0` (which reads as unlimited),
and a scrape with such a gap is not cached, so the next one asks again.

## Enabling

Set the following in `.env`:

```dotenv
PODMAN_EXPORTER_PROFILE=enabled
PODMAN_LIMITS_EXPORTER_PROFILE=enabled
NODE_EXPORTER_PROFILE=enabled
NGINX_EXPORTER_PROFILE=enabled
QBITTORRENT_EXPORTER_PROFILE=enabled
SABNZBD_EXPORTER_PROFILE=enabled
CADVISOR_PROFILE=enabled
PROMETHEUS_PROFILE=enabled
ALLOY_PROFILE=enabled
LOKI_PROFILE=enabled
GRAFANA_PROFILE=enabled
```

Then restart the stack:

```shell
make down && make start
```

## Network Architecture

```text
[Browser]
    │ HTTPS (nginx on port 443)
    ▼
nginx ── (apps + observability networks)
    │
    │ observability bridge (internal: true)
    ├──▶ prometheus:9090    /admin/prometheus/
    └──▶ grafana:3000       /admin/grafana/
              ▲                    │ apps network (internet)
              │ scrapes            │ (for SMTP and Telegram alerts)
         cadvisor
         podman_exporter
         podman_limits_exporter
         node_exporter
         nginx_exporter
         qbittorrent_exporter
         sabnzbd_exporter
```

The `observability` bridge is `internal: true`; containers on it cannot route to the internet.
Grafana is also attached to the `apps` network (non-internal) so it can reach AWS SES and Telegram
for alert delivery.

## Accessing the UIs

| Service    | URL                                |
| ---------- | ---------------------------------- |
| Grafana    | `https://<host>/admin/grafana/`    |
| Prometheus | `https://<host>/admin/prometheus/` |

## Prometheus

Scrape config: `configs/prometheus/prometheus.yml`

Active scrape jobs (the `job` name is the Prometheus job label, not the container name):

| Job                      | Endpoint                                         |
| ------------------------ | ------------------------------------------------ |
| `cadvisor`               | `cadvisor:8080/admin/cadvisor/metrics`           |
| `podman`                 | `podman_exporter:9882/metrics`                   |
| `podman_limits_exporter` | `podman_limits_exporter:9889/metrics`            |
| `node_exporter`          | `node_exporter:9100/admin/node_exporter/metrics` |
| `qbittorrent`            | `qbittorrent_exporter:17871/metrics`             |
| `sabnzbd`                | `sabnzbd_exporter:9387/metrics`                  |
| `nginx`                  | `nginx_exporter:9113/metrics`                    |
| `prometheus`             | Self-metrics                                     |

Retention is configured via `PROMETHEUS_RETENTION_TIME` and `PROMETHEUS_RETENTION_SIZE` in `.env`.
Persistent data lives in `storage/prometheus/data/` (gitignored).

## Loki and Alloy

Alloy tails nginx access/error logs from `${LOGS_FOLDER}/nginx/`, SABnzbd application logs
from `configs/sabnzbd/config/logs/`, qBittorrent application logs from
`configs/qbittorrent/config/qBittorrent/logs/`, jDownloader2 application logs from
`configs/jdownloader2/config/logs/`, and Cleanuparr application logs from
`configs/cleanuparr/config/logs/`, then forwards them to Loki. Configuration:
`configs/alloy/config/config.alloy`.

qBittorrent keeps a month of its own log on disk in 1 MB files, about 32 of them, where its
default writes 65 KB files, about 450 for the same month. `qBittorrent.conf.example` seeds the
1 MB size, and `make wire_connections` sets it on an existing install that still has the default,
leaving a retention chosen in qBittorrent's settings alone. The month stays because Loki, which
would hold the rest, is off by default.

jDownloader2 starts a folder of Java logs each time it starts, one file per logger,
`<start>/<logger>.log.0`, and renames older ones `.1`, `.2` before pruning them itself after 2
days. Alloy reads only the live `.log.0` files, skipping `gc/` (the JVM's GC log),
`updatehistory/` and `output.log`, which repeats every logger. Each entry keeps its own time,
from its `--ID:<n>TS:<epoch ms>-` prefix, and a Java stack trace stays in it; the banner lines
between threads are dropped. Entries carry `job="jdownloader2"` and the logger's name as
`logfile`, without the per run `@<suffix>` some loggers add, so `{job="jdownloader2",
logfile="Download"}` finds one logger across restarts. `permissions.yml` creates
`configs/jdownloader2/config/logs` owned by jDownloader2 before anything starts.

Cleanuparr writes one file a day, `cleanuparr-YYYYMMDD.txt`, and gzips the old ones. Alloy reads
only the `.txt` files, keeps a .NET stack trace in the entry above it (`stage.multiline`), takes
each entry's own timestamp (`2026-12-02 13:30:55.166 +00:00`), and labels it with `level` (`INF`,
`WRN`, `ERR`) and `job="cleanuparr"`. The files are mode 0660, owned by Cleanuparr's user, which
Alloy reads with its `DAC_READ_SEARCH` capability, as it does SABnzbd's. The Cleanuparr Cannot
Reach Apps alert reads them ([ALERTING.md](ALERTING.md#downloads-that-stop-moving)).

It also tails the other apps' own logs (#540), so the trail of an import or a failed download
outlives the few megabytes each app keeps on disk (the Servarr apps rotate 1 MB files) and stays
searchable for `LOKI_RETENTION_PERIOD`:

| `job` | File, under `configs/` | Entries spanning lines |
| ----- | ---------------------- | ---------------------- |
| `sonarr`, `radarr`, `lidarr`, `whisparr`, `prowlarr` | `<app>/config/logs/<app>.txt`, and `<app>.debug.txt` or `<app>.trace.txt` when that logging is on (label `logfile`); the rotated `<app>.N.txt` are skipped | .NET exceptions |
| `bazarr` | `bazarr/config/log/bazarr.log` | none, a traceback is kept inside its line |
| `lazylibrarian` | `lazylibrarian/config/log/lazylibrarian.log` | Python tracebacks |
| `mylar` | `mylar/config/mylar/logs/mylar.log` | Python tracebacks |
| `nzbhydra2` | `nzbhydra2/config/logs/nzbhydra2.log` and `wrapper.log` (label `logfile`) | Java stack traces |
| `jellyfin` | `jellyfin/config/log/log_YYYYMMDD.log` | .NET exceptions |
| `audiobookshelf` | `audiobookshelf/metadata/logs/daily/*.txt`, one JSON object a line | none |

Each gets a `level` label from its own format (`Info`, `INFO`, `INF`, as the app writes it), and
keeps a multi-line entry whole, up to 1,000 lines. Only Jellyfin writes an offset with its time,
so its entries keep their own; the others keep the time Alloy read them, within seconds of when
they were written once the files are tailed live. The first time Alloy runs with these sources,
it reads each file already on disk from its start, so those older entries are stored with that
start's time: search by the time in the line itself for anything before it. (Reading from the end
instead, `tail_from_end`, would also skip the first lines of every new daily file, so it is not
used.) Each folder is mounted read only, and `permissions.yml` creates it owned by its app before
anything starts.

Not collected:

- Calibre-Web, which writes its log beside its user database (`app.db`, password hashes
  included). Mounting that folder would give Alloy the hashes too.
- Apps that log only to their container's output (gluetun, Homepage, FlareSolverr, Recyclarr,
  the exporters): that would need the Podman socket in Alloy.

### Secrets are redacted before Loki

Some apps write secrets into their logs: LazyLibrarian at debug level logs the full `calibredb`
command line with `--password`, Mylar logs search URLs with the indexer's API key, NZBHydra2's
wrapper logs its internal API key on every start, and the Servarr apps can log a private tracker's
download URL with its passkey. Every source, the ones above included, goes through one
`loki.process "redact"` before Loki, whose `stage.replace` rules swap the secret itself for
`<redacted>` and keep its name readable:

- `key=value` for `apikey`, `api_key`, `token`, `access_token`, `passkey`, `password`, `pass`
  (`torrent_pass`), `pwd` and `secret`, in a URL, a command line or a config dump;
- the same keys as JSON, also JSON escaped inside a message, plus `X-Api-Key`, `Cookie` and
  `Authorization`, with every value of a header list replaced;
- `X-Api-Key:`, `Cookie:` and `Set-Cookie:` headers, and `Bearer`, `Basic` and MediaBrowser
  tokens;
- `--password <value>`, as a command line or a Python list;
- `user:password@` in a URL;
- a tracker passkey in the path, `/<passkey>/announce` or `/announce/<passkey>`.

`tests/unit/test_alloy_redaction.py` reads the rules from the config and applies them to a sample
line with each kind of secret from each app, and to ordinary lines that must come through
unchanged; a rule added to the config wants a line there. It also checks that nothing reaches
Loki except through the redaction.

Loki stores logs in `storage/loki/data/` (gitignored).
Configuration: `configs/loki/config/loki.yml`.

## Grafana

Credentials: the `admin` user, with the password in `configs/grafana/config/grafana.ini`
(`admin_password` under `[security]`). `make bootstrap` rotates it away from the seeded
default and prints the new one, but only when Grafana is enabled then: it ships disabled,
so a Grafana enabled later still has the published seed password (`changeme`) until
`make rotate_passwords SERVICE=grafana` runs. Run it right after enabling Grafana
(docs/ROTATION.md).

Configuration: `configs/grafana/config/grafana.ini`. Key settings:

- `protocol = http`: Grafana serves plain HTTP; nginx handles TLS termination
- `root_url = %(protocol)s://%(domain)s/admin/grafana/`: required for correct asset paths
  behind the subpath proxy
- `serve_from_sub_path = true`: required for subpath proxy
- `[auth.anonymous] enabled = false`: dashboards, the Loki logs behind them and the alert
  rules need a login (#653). Two endpoints stay open without one: `/api/health`, and
  Grafana's own `/metrics` (its internal counters, nothing read from the stack). A
  dashboard someone shared as a public dashboard, and a dashboard snapshot, also stay
  readable at their links, by design; revoke the share or delete the snapshot in Grafana
  to close them. Homepage's
  Grafana widget sends its own credentials (`HOMEPAGE_FILE_GRAFANA_AUTH`), but its
  Overview dashboard is an iframe the browser loads itself, so it shows Grafana's sign in
  page until that browser has signed in to Grafana once.
  The seed reaches a fresh bootstrap only: an existing install keeps its own `grafana.ini`,
  so set `enabled = false` under `[auth.anonymous]` there and restart Grafana. Until
  then, anyone who reaches nginx can read Grafana.

Provisioning files (datasources, dashboards, alerting) live under
`configs/grafana/config/provisioning/`.

Dashboard queries match containers by suffix (`name=~".*sonarr"`), never by exact name:
podman_exporter's `name` label is the real container name, which carries `CONTAINER_PREFIX`,
and Grafana does not interpolate environment variables in queries. Like the alert rules, this
assumes one stack per podman user; with two, a panel shows both stacks' containers.
`tests/unit/test_grafana_dashboards.py` refuses exact and bare-regex name matchers, and any
container name that no compose file defines.

The Podman Containers dashboard scopes its container queries to the stack's pod through a
`pod` variable, found from the stack's own gluetun container
(`label_values(podman_container_info{name=~".*gluetun"}, pod_name)`). podman-compose names
the pod `pod_<project>`, and the project name is `COMPOSE_PROJECT_NAME` or, by default, the
checkout's directory name, so it cannot be written into the dashboard. Its qBittorrent and
SABnzbd application rows read those apps' own exporters, which this stack's Prometheus
scrapes, so they ignore the `pod` and `container` variables and always show this stack.

The bundled SABnzbd dashboard is provisioned from
`configs/grafana/config/provisioning/dashboards/downloaders/sabnzbd.json`. Alerting includes
SABnzbd exporter-down and stalled-queue rules in
`configs/grafana/config/provisioning/alerting/rules.yaml`.

Persistent data is stored in `storage/grafana/data/` (gitignored).
