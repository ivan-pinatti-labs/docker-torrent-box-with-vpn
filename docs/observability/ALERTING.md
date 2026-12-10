# Alerting

Grafana Alerting (Unified Alerting) is used for all notifications. Rules are provisioned from
`configs/grafana/config/provisioning/alerting/rules.yaml` and loaded automatically on container
start. Notifications are delivered by email (AWS SES) and Telegram.

## Alert Rules

Rule groups and their evaluation interval: Container Resource Alerts (1m), Container Health
Alerts (1m), Disk Growth Alerts (5m), SABnzbd Alerts (1m), qBittorrent Alerts (1m),
qBittorrent Slow Checks (1h, for conditions that only change over hours/days), Gluetun Alerts
(1m), Arr Import Alerts (5m), and Cleanuparr Alerts (5m).

| **Rule** | **Condition** | **Pending for** | **Severity** |
| -------- | ------------- | --------------- | ------------ |
| Container CPU > 90% | Per-container CPU averaged over 5 m exceeds 90% of all host cores | 5 m | (default) |
| Container Memory > 80% | Per-container memory the kernel cannot drop, in RAM or swapped out (total usage where it is not reported), vs. configured limit exceeds 80% | 5 m | (default) |
| Container Unhealthy | A running container reports `unhealthy` (needs `podman_exporter`) | 10 m | warning |
| Container Restarting | Podman restarted a container on its own three or more times in the last hour (needs `podman_limits_exporter`) | 0 s | warning |
| Host Disk > 80% | Any real filesystem (excl. rootfs) above 80% used | 10 m | warning |
| Host Disk > 90% | Any real filesystem above 90% used | 5 m | critical |
| node_exporter Down | Prometheus cannot scrape `node_exporter` | 5 m | critical |
| qBittorrent Free Disk < 100 GiB | Free space reported by qBittorrent falls below 100 GiB | 10 m | warning |
| SABnzbd Exporter Down | Prometheus cannot scrape the SABnzbd exporter | 5 m | critical |
| SABnzbd Queue Stalled | Queue has items but download rate stays below 1 KB/s | 15 m | warning |
| qBittorrent Down | qBittorrent exporter cannot reach the WebUI | 5 m | critical |
| qBittorrent Firewalled | qBittorrent reports it cannot accept incoming peer connections | 10 m | warning |
| qBittorrent API Slow | Over a quarter of the exporter's scrapes failed in the last 30 minutes | 15 m | warning |
| Torrent Stalled > 1 Week | A download is stalled now (`stalledDL`) and its last activity was over 7 days ago; a finished torrent seeding with nobody to upload to (`stalledUP`) does not count | 0 s (checked hourly) | warning |
| Torrent Not Started > 3 Days | A torrent is queued (`queuedDL`) or waiting for metadata (`metaDL`, `forcedMetaDL`) with no activity for three days, or since it was added | 0 s (checked hourly) | warning |
| qBittorrent DHT Nodes Low | DHT node count drops below 200 | 0 s (checked hourly) | warning |
| Gluetun Container Down | Gluetun container state is not `running`, or no state is reported for it | 2 m | critical |
| qBittorrent Disconnected | qBittorrent answered its exporter in the last minute, and every sample in the last 5 minutes where it answered reports no BitTorrent network connectivity: the VPN tunnel may be down, or qBittorrent did not reconnect after gluetun restarted the VPN. Quiet while it does not answer (qBittorrent Down covers that), re-checked once it answers again | 2 m, over a 5 minute window | critical |
| Gluetun NAT PMP Port Lost | qBittorrent is firewalled, the forwarded-port lease may have expired | 15 m | warning |
| qBittorrent Port Mismatch | qBittorrent's listen port is not the port gluetun forwards | 15 m | warning |
| Import Failed > 6 Hours | An arr app has a finished download waiting in `importFailed` or `importBlocked` | 6 h | warning |
| Arr Cannot Reach Download Client | Sonarr, Radarr or Lidarr reports a failing download client health check | 30 m | warning |
| Cleanuparr Cannot Reach Apps | Cleanuparr logs failed health checks or connections in every 20 minute window | 1 h | warning |
| Calibre Broken Entries | `cron_calibre_checker` found library entries listing a format whose file is missing (docs/CALIBRE.md, "Broken entries") | 0 s (checked weekly) | warning |
| Calibre Check Failing | `cron_calibre_checker`'s checks keep failing (the content server is down or refused its password), or it has not tried one for an hour past its interval (a hang) | 24 h | warning |
| Calibre Checker Down | Prometheus cannot scrape `cron_calibre_checker` while its container exists (needs `podman_exporter` to see the container) | 30 m | warning |

qBittorrent Disconnected was titled Gluetun VPN Disconnected until #609. A rule's
`alertname` label is its title (and `rulename` is, on the `DatasourceNoData` alert it
raises when its query returns nothing), so a silence, or a notification policy matcher,
on the old title no longer matches: recreate the silence, or change the matcher (a mute
timing attached to that policy keeps its schedule). It also counts a firewalled
qBittorrent as connected since then; qBittorrent Firewalled reports that state.

Container metrics come from `podman_exporter` rather than cAdvisor. In rootless Podman, cAdvisor
only exposes the root cgroup and cannot provide per-container breakdowns. The CPU and memory
queries join `podman_container_*` metrics with `podman_container_info` using
`* on(id) group_left(name)` to produce human-readable container names in alert messages.

Container Memory > 80% counts the memory footprint, `podman_container_mem_footprint_bytes` from
`podman_limits_exporter`: the memory the kernel cannot drop, in RAM or swapped out, which is what
leads to an OOM kill. `podman_container_mem_usage_bytes` also counts active page cache, which fills
whatever limit it is given and which the kernel drops at the limit: Prometheus mapping its TSDB
for a long dashboard range, or Alloy reading logs, held it above 80% with nothing at risk (#482).
Where `podman_limits_exporter` reports no footprint for a container (it is not enabled, it is
restarting, or that cgroup cannot be read), the rule uses the total usage instead, so it keeps
working with `podman_exporter` alone.

qBittorrent Port Mismatch compares `qbittorrent_listen_port` with `gluetun_forwarded_port`,
which the qBittorrent exporter reads from gluetun's control server (`GET /v1/portforward`, with
a key of its own; see [docs/VPN_PROVIDERS.md](../VPN_PROVIDERS.md#control-server-keys)). It
catches a listen port that never followed the forwarded one, which neither qBittorrent
Firewalled nor Gluetun NAT PMP Port Lost sees: qBittorrent stays connected and not firewalled,
only slower (#419). A port of 0 on either side is ignored and no
data is OK, since qBittorrent Down and a VPN without port forwarding are not mismatches. The
listen port only counts once qBittorrent answers, and `scripts/qbittorrent-port-forward.sh`
retries every 10 seconds, so a start that is not faulty clears the mismatch within seconds; the
15 minutes leave ample margin over that.

The `name` label is the real container name, so it carries `CONTAINER_PREFIX`. A rule never
matches a container by its exact name: Gluetun Container Down matches `name=~".*gluetun"`.
Grafana does not interpolate environment variables in rule queries, so `${CONTAINER_PREFIX}`
cannot be used there. With no series at all the rule still alerts (no data means the VPN cannot
be shown to be up), and its description then says the state is unknown rather than down.
The match cannot tell stacks apart, so it assumes one stack per podman user: with two, each
gluetun is its own alert instance, but a running gluetun from the other stack keeps the rule out
of no data when this stack's gluetun container is removed altogether (a stopped one still alerts).
`tests/unit/test_grafana_alert_rules.py` refuses an exact `name="..."` selector.

Import Failed > 6 Hours sums exportarr's `<app>_queue_total` gauge for items whose
`download_state` is `importFailed` or `importBlocked`, per app (`url`), for Sonarr, Radarr
and Lidarr. Such a download finished but could not be imported (no matching edition,
a wrong file type): it holds the only copy of its files and nothing removes it, so the app's
Activity queue needs a manual import or a removal. Six hours leaves room for a retry. The
exporters are #442; until they run the rule has no data, which is OK, so it stays quiet
instead of firing on their absence (#556).

The rule needs one series per `download_state`. exportarr's `main` sends that; its v2.3.0
release sends one series per app instead, whose value is the whole queue and whose labels
are the last queue item's, so there it would miss most blocked imports. Whisparr is not
covered: exportarr has no collector for it.

## Containers that stay unhealthy

A failed health check changes nothing by itself (#608). Under podman, `make start` sets
podman's restart on health failure on every container with a health check except gluetun, once
each is healthy ([PODMAN.md](../PODMAN.md)), so an unhealthy container is restarted. Two rules
catch what that leaves:

- **Container Unhealthy** fires when a running container has reported `unhealthy` for 10
  minutes. A container podman restarts on health failure leaves `unhealthy` at once, so this
  is one nothing restarts: gluetun, which restarts its own VPN instead; a container still
  starting when `make start` stopped waiting (`ARM_HEALTH_TIMEOUT`) or recreated by hand since
  (`make arm_health_restart` sets it); or a podman whose `podman update` cannot set it.
  `podman_exporter` reports health as `-1` (no health check), `0` (healthy), `1` (unhealthy)
  or `2` (starting), and keeps a stopped container's last status, so the rule only counts a
  container whose state is running. Every other container, stopped ones included, reads `0`,
  so one that recovers or stops restarts the 10 minutes at once, and each container is its own
  alert by ID, so a replacement under the same name starts its own 10 minutes.
- **Container Restarting** fires when Podman restarted a container on its own three or more
  times in the last hour, so restarting does not fix it. It reads
  `podman_container_restarts_total` from `podman_limits_exporter`, which is Podman's
  `RestartCount`: the restarts made by the restart policy after an exit or on a failed health
  check, however close together. A `podman restart`, stop or start by hand does not count and
  sets it back to `0` (measured on podman 5.7), so maintenance does not fire it. The rule sums
  the count's rises over the hour, 10 seconds at a time, each against the last sample before:
  it is exact where `increase` would extrapolate past the samples, a scrape that missed the
  container between restarts loses none, and a fall adds nothing. The hour is that of the
  samples, which trail the restarts by up to the exporter's 30 second cache and a scrape. The
  exporter lists every container, running or not, because one in a restart loop is exited
  between restarts most of the time. It counts only containers the exporter still lists, by
  ID, so a container removed or replaced under the same name, such as after `make update`,
  leaves its old restarts behind. Restarts before the exporter first lists a container are
  not counted; one that stops restarting has recovered, and one that goes on is counted from
  then.

Container Unhealthy reads `podman_exporter` and Container Restarting `podman_limits_exporter`,
so each sees no data without its exporter, which is OK: on Docker nothing in the stack reports
container health, as cAdvisor has no health metric. Like Container CPU and Container Memory,
they see every container of the podman user, not only this stack's.

## Downloads that stop moving

Four rules catch downloads that stop with no other alert noticing (#514). Cleanuparr can lose
every app while its container stays healthy (#513), and dead downloads can fill qBittorrent's
active slots (#516) so every newer one stays queued. Torrent Stalled > 1 Week sees neither: it
never looks at queued or metadata states, and a stalled torrent that trades a few bytes now and
then resets its `last_activity`.

- **Torrent Not Started > 3 Days** reads `qbittorrent_torrent_last_activity` for torrents in
  `queuedDL`, `metaDL` or `forcedMetaDL` with no activity for three days. A torrent that was
  never active keeps its `added_on` time there, so it counts from when the torrent was added.
  `last_over_time` over 15 minutes reads the last sample: a timed-out scrape drops the series,
  and an evaluation that saw no data would resolve the alert and fire it again later. A torrent
  seen in any other state in the same 15 minutes is left out, so one that just started does not
  count, even if the scrape after it timed out.
- **qBittorrent API Slow** fires when over a quarter of the exporter's scrapes failed in 30
  minutes, for 15 minutes. A timed-out scrape is `up` 0 while the exporter itself runs, which
  qBittorrent Down does not see. A Cleanuparr run can hold the WebUI for about a minute, under a
  fifth of the scrapes even at one run every 5 minutes, so the rule only fires when qBittorrent
  stays slow. At least one scrape in the window must have worked, so an exporter whose profile is
  off (Prometheus keeps its target) never fires it. `up` cannot tell an exporter that stopped
  for a while from a slow WebUI, so a restart that long counts too.
- **Arr Cannot Reach Download Client** reads each app's own `DownloadClientCheck` and
  `DownloadClientStatusCheck` health issues from exportarr's `<app>_system_health_issues`
  (#442), with `max_over_time` over 15 minutes since exportarr scrapes every 5. The check covers
  every client an app has, SABnzbd included, so the alert carries the app's own message, which
  names it. Until exportarr runs it has no data, which is OK. Readarr and Whisparr have no
  exportarr collector.
- **Cleanuparr Cannot Reach Apps** counts Cleanuparr's log lines for a failed health check,
  login or instance (`is unhealthy`, `failed to process ... instance`, `failed to login to`,
  `health check failed for`) over 20 minutes, from Loki, and alerts after an hour of them. A
  failing run logs several, and 20 minutes covers a run every 15 with room to spare. Alloy ships
  the log ([MONITORING.md](MONITORING.md#loki-and-alloy)). It is the only rule that reads Loki,
  so a query error (Grafana without Loki) counts as OK rather than raising a DatasourceError.

None of their annotations reads `$values`: with no data Grafana still renders them, and logs a
template error on every evaluation.

## Email via AWS SES

SMTP is configured in `configs/grafana/config/grafana.ini` under the `[smtp]` section using
`${VAR}` interpolation. Add the following to `configs/grafana/.env` (excluded from git by its
`.gitignore`):

```dotenv
GRAFANA_SMTP_ENABLED=true
GRAFANA_SMTP_HOST=email-smtp.<region>.amazonaws.com:587
GRAFANA_SMTP_USER=<ses_smtp_username>
GRAFANA_SMTP_PASSWORD=<ses_smtp_password>
GRAFANA_SMTP_FROM_ADDRESS=alerts@yourdomain.com
GRAFANA_ALERT_EMAIL_TO=you@example.com
```

SES SMTP credentials are generated separately from regular IAM access keys. In the AWS Console,
go to SES → SMTP settings → Create SMTP credentials.

## Telegram

Grafana's YAML provisioning re-coerces numeric chat IDs to JSON integers, which the Telegram
integration then rejects. Configure the Telegram contact point once through the Grafana UI instead:

1. Open **Alerting → Contact points → Add contact point**
2. Name it `Telegram`, set type to `Telegram`
3. Set **Bot API Token** (from @BotFather) and **Chat ID** (numeric, from `getUpdates`)
4. Save and test

A fully commented YAML example is in
`configs/grafana/config/provisioning/alerting/contact-points.yaml` for reference. Add your
bot token and chat ID to `configs/grafana/.env`:

```dotenv
GRAFANA_TELEGRAM_TOKEN=<bot_token>
GRAFANA_TELEGRAM_CHAT_ID=<chat_id>
```

To disable Telegram delivery without touching the notification policy, clear
`GRAFANA_TELEGRAM_TOKEN` in `.env` and recreate the container.

## Notification Policy

All alerts route to the Email contact point by default. The Telegram contact point is included
via a child route with `continue: true`, so both channels always fire. Policy is defined in
`configs/grafana/config/provisioning/alerting/notification-policy.yaml`.

Default timing: `group_wait=30s`, `group_interval=5m`, `repeat_interval=4h`. The
"Torrent Stalled > 1 Week" alert overrides this with `group_interval=24h` and
`repeat_interval=24h`, since re-notifying every 4 hours for a condition that only changes
over days would just be noise. "Import Failed > 6 Hours" has the same daily route. The four
rules under [Downloads that stop moving](#downloads-that-stop-moving) repeat daily too
(`repeat_interval=24h`) but keep the default `group_interval=5m`, so a new outage, or a
second torrent joining, is emailed within minutes (30 s for a new group, the next 5 minute update
for an existing one) rather than at the group's next daily update. The three Calibre rules
repeat daily the same way, since a broken entry stays until someone fixes it and the library is
checked weekly.

## Internet Access

Grafana needs to reach the AWS SES SMTP endpoint and Telegram's API. The Grafana service is
attached to both the `observability` network (internal, for Prometheus and Loki) and the `apps`
network (non-internal, outbound internet). This is set in `docker-compose-observability.yml`:

```yaml
networks: ["observability", "apps"]
```

## Reloading Provisioning

After changing only the YAML alerting files (rules, contact points, notification policy), reload
without recreating the container:

```shell
curl -X POST http://<user>:<password>@127.0.0.1/admin/grafana/api/admin/provisioning/alerting/reload
```

After changing `grafana.ini` or `configs/grafana/.env`, the container must be recreated so the
new values are picked up:

```shell
podman stop grafana && podman rm grafana
set -a; . <(grep -hE '^[A-Z0-9_]+_VERSION=' versions.env .env); set +a
podman-compose -f docker-compose-observability.yml --profile enabled up --detach grafana
```
