"""Keep the provisioned alert rules working under any CONTAINER_PREFIX.

podman_exporter's `name` label is the real container name, which carries
CONTAINER_PREFIX, and Grafana does not interpolate environment variables in
rule queries (measured on 13.0.2: a ${CONTAINER_PREFIX} in a rule's expr is
stored and queried literally). A rule that selects a container by its exact
name therefore sees no data whenever a prefix is set, and with noDataState
Alerting it fires forever, which is what issue #376 reported for Gluetun
Container Down.
"""

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

RULES = (
    Path(__file__).resolve().parents[2]
    / "configs/grafana/config/provisioning/alerting/rules.yaml"
)
# PromQL takes double, single and backtick quoted strings.
EXACT_NAME = re.compile(r"\bname\s*=\s*[\"'`]")


def _rules() -> list[dict]:
    doc = yaml.safe_load(RULES.read_text())
    return [rule for group in doc["groups"] for rule in group["rules"]]


def _exprs(rule: dict) -> list[str]:
    return [
        query["model"]["expr"]
        for query in rule["data"]
        if "expr" in query.get("model", {})
    ]


def test_no_rule_selects_a_container_by_its_exact_name():
    offending = {
        rule["uid"]: expr
        for rule in _rules()
        for expr in _exprs(rule)
        if EXACT_NAME.search(expr)
    }
    assert not offending, (
        "exact name= selectors miss a prefixed container name; match the "
        f"suffix with name=~ instead: {offending}"
    )


def test_no_rule_relies_on_environment_interpolation_in_a_query():
    offending = {
        rule["uid"]: expr for rule in _rules() for expr in _exprs(rule) if "${" in expr
    }
    assert not offending, (
        f"Grafana queries a ${{...}} in a rule's expr literally: {offending}"
    )


def test_gluetun_container_down_matches_any_prefix():
    rule = next(r for r in _rules() if r["uid"] == "gluetun-container-down")
    assert _exprs(rule) == ['podman_container_state{name=~".*gluetun"}']
    # No data still alerts, and says it is about missing data.
    assert rule["noDataState"] == "Alerting"
    description = rule["annotations"]["description"]
    assert "{{ if $labels.name }}" in description
    assert "its state is unknown" in description


def test_the_qbittorrent_connection_rule_is_named_for_qbittorrent():
    # It read qbittorrent_connected but was titled for gluetun, so a
    # qBittorrent stuck disconnected behind a working VPN pointed at gluetun
    # (#609).
    rule = next(r for r in _rules() if r["uid"] == "gluetun-vpn-disconnected")
    # A firewalled qBittorrent is connected, and has a warning of its own.
    # Over 5 minutes, only samples where the exporter reached qBittorrent
    # count (otherwise both gauges read 0 and qBittorrent Down reports it); a
    # whole window unreachable reads as connected. A missing gauge while
    # qBittorrent answers leaves the query empty once the window has no
    # reading left, which NoData reports.
    [expr] = _exprs(rule)
    answered = 'max(max_over_time(qbittorrent_up{job="qbittorrent"}[1m]))'
    assert " ".join(expr.split()) == (
        '(max_over_time((max(qbittorrent_connected{job="qbittorrent"}'
        ' + qbittorrent_firewalled{job="qbittorrent"})'
        ' and on() (max(qbittorrent_up{job="qbittorrent"}) == 1))[5m:5s])'
        f" and on() ({answered} == 1))"
        f" or on() (({answered} < 1) * 0 + 1)"
        ' or on() (max(absent_over_time(qbittorrent_up{job="qbittorrent"}[1m])) * 0 + 1)'
    )
    assert rule["noDataState"] == "NoData"
    assert rule["for"] == "2m"
    assert rule["title"] == "qBittorrent Disconnected"
    assert "gluetun" not in rule["annotations"]["summary"].lower()


def _port_mismatch_rule() -> dict:
    return next(r for r in _rules() if r["uid"] == "qbittorrent-port-mismatch")


def test_port_mismatch_compares_the_listen_port_to_the_forwarded_port():
    rule = _port_mismatch_rule()
    assert _exprs(rule) == [
        'max(qbittorrent_listen_port{job="qbittorrent"} > 0)',
        'max(gluetun_forwarded_port{job="qbittorrent"} > 0)',
    ]
    nodes = {query["refId"]: query["model"] for query in rule["data"]}
    assert nodes[rule["condition"]]["expression"] == "$C != $D"
    assert (nodes["C"]["expression"], nodes["D"]["expression"]) == ("A", "B")
    # Both ports are named in the alert.
    description = rule["annotations"]["description"]
    assert "$values.C.Value" in description
    assert "$values.D.Value" in description


def test_port_mismatch_ignores_a_missing_port():
    # A 0 or a missing series is qBittorrent down or no port forwarded, which
    # qbittorrent-down and gluetun-natpmp-port-lost report. A VPN without port
    # forwarding would otherwise alert forever.
    assert _port_mismatch_rule()["noDataState"] == "OK"


def _script_default(name: str) -> int:
    script = Path(__file__).resolve().parents[2] / "scripts/qbittorrent-port-forward.sh"
    match = re.search(rf'"\$\{{{name}:-(\d+)\}}"', script.read_text())
    assert match, f"no default for {name} in {script}"
    return int(match.group(1))


def test_port_mismatch_outlasts_a_port_forward_retry():
    # The listen port only counts once qBittorrent answers, and the up command
    # applies the forwarded port on its next retry after that. A mismatch
    # shorter than one retry delay plus one evaluation is not a fault.
    group = next(
        g
        for g in yaml.safe_load(RULES.read_text())["groups"]
        if _port_mismatch_rule() in g["rules"]
    )
    interval = re.fullmatch(r"(\d+)m", group["interval"])
    pending = re.fullmatch(r"(\d+)m", _port_mismatch_rule()["for"])
    assert interval and pending, (group["interval"], _port_mismatch_rule()["for"])
    retry = _script_default("QBITTORRENT_PORT_FORWARD_DELAY")
    assert int(pending.group(1)) * 60 > retry + int(interval.group(1)) * 60


def test_port_mismatch_alerts_after_15_minutes():
    # The test above holds the floor; this holds the chosen value, so a return
    # to the old 30m fails here.
    assert _port_mismatch_rule()["for"] == "15m"


def _rule(title: str) -> dict:
    return next(rule for rule in _rules() if rule["title"] == title)


def test_stalled_week_alerts_only_on_downloads():
    """stalledUP is a finished torrent seeding to nobody, which is normal (#519)."""
    (expr,) = _exprs(_rule("Torrent Stalled > 1 Week"))
    # Every selector in the expression, whatever metric it names, and every
    # mention of the metric, so an added `or` branch cannot bring the
    # seeders back. PromQL takes double, single and backtick quotes.
    names = re.findall(r"qbittorrent_torrent_last_activity\s*(\{)?", expr)
    assert names and all(names), "the metric is used without a selector"
    for selector in re.findall(r"\{[^}]*\}", expr):
        states = re.findall(r"\bstate\s*(=~|!~|!=|=)\s*([\"'`])(.*?)\2", selector)
        assert [(op, value) for op, _, value in states] == [("=", "stalledDL")], (
            selector
        )


def test_memory_alert_counts_what_the_kernel_cannot_drop():
    """Page cache fills any limit and is dropped at it, so it is not what
    leads to an OOM kill (#482)."""
    rule = _rule("Container Memory > 80%")
    (expr,) = _exprs(rule)
    numerator, _, denominator = expr.partition("\n/ ")
    assert denominator, expr
    # The footprint first, so `or` keeps it wherever it is reported, and the
    # total usage only for a container it is missing for.
    footprint = numerator.index("sum by (name) (podman_container_mem_footprint_bytes)")
    fallback = numerator.index("or sum by (name)")
    assert footprint < fallback < numerator.index("podman_container_mem_usage_bytes")
    assert "podman_container_mem_limit_bytes" in denominator
    assert "mem_footprint" not in denominator
    assert "cannot drop" in rule["annotations"]["description"]


def test_import_failed_watches_the_arr_queues():
    """Finished downloads stuck before import, per app, from exportarr (#556)."""
    (expr,) = _exprs(_rule("Import Failed > 6 Hours"))
    assert 'download_state=~"importFailed|importBlocked"' in expr
    assert "sum by (url)" in expr
    for app in ("sonarr", "radarr", "lidarr"):
        assert app in expr
    # exportarr has no Whisparr collector.
    assert "whisparr" not in expr


def test_import_failed_is_quiet_without_its_exporter():
    """Until exportarr runs (#442) there is no data, which must not alert."""
    rule = _rule("Import Failed > 6 Hours")
    assert rule["noDataState"] == "OK"
    assert rule["for"] == "6h"


def test_import_failed_notifies_daily():
    policy = yaml.safe_load((RULES.parent / "notification-policy.yaml").read_text())
    routes = policy["policies"][0]["routes"]
    route = next(
        r
        for r in routes
        if 'alertname = "Import Failed > 6 Hours"' in r.get("matchers", [])
    )
    assert route["repeat_interval"] == "24h"


# Downloads that stop moving with no other alert noticing (#514).
STUCK_DOWNLOAD_RULES = (
    "Torrent Not Started > 3 Days",
    "qBittorrent API Slow",
    "Arr Cannot Reach Download Client",
    "Cleanuparr Cannot Reach Apps",
)


def test_not_started_watches_queued_and_metadata_states():
    """Torrent Stalled > 1 Week never sees a torrent that never started."""
    (expr,) = _exprs(_rule("Torrent Not Started > 3 Days"))
    assert 'state=~"queuedDL|metaDL|forcedMetaDL"' in expr
    assert "< time() - 259200" in expr


def test_not_started_survives_a_timed_out_scrape():
    """A timed-out scrape drops the series; reading the last sample keeps the
    alert from resolving and firing again on the next evaluation."""
    (expr,) = _exprs(_rule("Torrent Not Started > 3 Days"))
    assert expr.startswith("last_over_time(")
    assert "[15m])" in expr


def test_not_started_drops_a_torrent_that_moved_on():
    """The 15 minute window still holds the old queued sample of a torrent the
    latest scrape shows downloading."""
    (expr,) = _exprs(_rule("Torrent Not Started > 3 Days"))
    # The same torrent only (not another with its name), over the same window.
    assert "unless ignoring (state) last_over_time(" in expr
    assert 'state!~"queuedDL|metaDL|forcedMetaDL"}[15m])' in expr


def test_api_slow_counts_failed_scrapes():
    rule = _rule("qBittorrent API Slow")
    (expr,) = _exprs(rule)
    assert '(1 - avg_over_time(up{job="qbittorrent"}[30m]))' in expr
    (threshold,) = [q for q in rule["data"] if q["model"].get("type") == "threshold"]
    assert threshold["model"]["conditions"][0]["evaluator"]["params"] == [0.25]
    assert rule["for"] == "15m"


def test_api_slow_ignores_an_exporter_that_never_answers():
    """With its profile off, Prometheus keeps the static target and records up
    0 forever; that, and an exporter that is down, is qBittorrent Down's case."""
    (expr,) = _exprs(_rule("qBittorrent API Slow"))
    assert 'and max_over_time(up{job="qbittorrent"}[30m]) > 0' in expr


def test_arr_rule_names_the_failing_client():
    """The check covers every client an app has, SABnzbd included, and only
    the message says which one failed."""
    (expr,) = _exprs(_rule("Arr Cannot Reach Download Client"))
    assert "max by (url, source, message)" in expr
    rule = _rule("Arr Cannot Reach Download Client")
    assert "$labels.message" in rule["annotations"]["description"]


def test_arr_cannot_reach_download_client_reads_the_download_client_checks():
    (expr,) = _exprs(_rule("Arr Cannot Reach Download Client"))
    assert "_system_health_issues" in expr
    assert 'source=~"DownloadClientCheck|DownloadClientStatusCheck"' in expr
    assert "max_over_time(" in expr
    for app in ("sonarr", "radarr", "lidarr"):
        assert app in expr
    # exportarr has no Readarr or Whisparr collector.
    assert "whisparr" not in expr


def test_cleanuparr_rule_reads_its_log_from_loki():
    """Cleanuparr's health check only covers its web server (#513)."""
    rule = _rule("Cleanuparr Cannot Reach Apps")
    (query,) = [q for q in rule["data"] if q["refId"] == "A"]
    assert query["datasourceUid"] == "loki"
    assert query["model"]["queryType"] == "instant"
    expr = query["model"]["expr"]
    assert '{job="cleanuparr"}' in expr
    for pattern in (
        "is unhealthy",
        "failed to process .* instance",
        "failed to login to",
        "health check failed for",
    ):
        assert pattern in expr
    assert "[20m]" in expr
    assert rule["for"] == "1h"


def test_cleanuparr_rule_tolerates_grafana_without_loki():
    """Loki has a profile of its own; a query error must not email a
    DatasourceError every day."""
    assert _rule("Cleanuparr Cannot Reach Apps")["execErrState"] == "OK"


def test_cleanuparr_log_folder_exists_before_anything_starts():
    """Otherwise, when Alloy starts first, podman creates the mount source as
    the host user, and Cleanuparr does not own the folder it logs to."""
    root = Path(__file__).resolve().parents[2]
    manifest = yaml.safe_load((root / "permissions.yml").read_text())
    entry = next(
        e for e in manifest["paths"] if e["path"] == "configs/cleanuparr/config/logs"
    )
    assert entry["owner"] == "cleanuparr"


def test_alloy_ships_the_log_the_cleanuparr_rule_reads():
    root = Path(__file__).resolve().parents[2]
    alloy = (root / "configs/alloy/config/config.alloy").read_text()
    assert '"/cleanuparrlogs/*.txt"' in alloy
    assert 'job     = "cleanuparr"' in alloy
    compose = yaml.safe_load((root / "docker-compose-observability.yml").read_text())
    assert (
        "${CONFIG_FOLDER}/cleanuparr/config/logs:/cleanuparrlogs:ro"
        in compose["services"]["alloy"]["volumes"]
    )


@pytest.mark.parametrize("title", STUCK_DOWNLOAD_RULES)
def test_stuck_download_rules_are_quiet_without_data(title):
    """No data means no torrents in those states, no exporter yet, or no
    matching log line, and none of these is a fault."""
    assert _rule(title)["noDataState"] == "OK"


@pytest.mark.parametrize("title", STUCK_DOWNLOAD_RULES)
def test_stuck_download_annotations_do_not_read_values(title):
    """With no data Grafana still renders the annotations, and a $values
    reference logs a template error on every evaluation."""
    for text in _rule(title)["annotations"].values():
        assert "$values" not in text


@pytest.mark.parametrize("title", STUCK_DOWNLOAD_RULES)
def test_stuck_download_rules_notify_daily(title):
    policy = yaml.safe_load((RULES.parent / "notification-policy.yaml").read_text())
    routes = policy["policies"][0]["routes"]
    route = next(r for r in routes if f'alertname = "{title}"' in r.get("matchers", []))
    # Short updates, so a new outage is emailed at once; daily reminders.
    assert route["group_interval"] == "5m"
    assert route["repeat_interval"] == "24h"


CONTAINER_HEALTH_RULES = ["Container Unhealthy", "Container Restarting"]


def test_unhealthy_counts_only_running_containers():
    """podman_exporter reports unhealthy as 1 and keeps a stopped container's
    last status (measured on v1.20.0), so a stopped one must not count."""
    rule = _rule("Container Unhealthy")
    expr = " ".join(_exprs(rule)[0].split())
    # The bool comparisons keep a 0 series for a healthy or stopped
    # container, so one that recovers or stops resets its pending period at
    # once. group_left keeps the name label, which on(id) alone would drop,
    # and the ID gives a replacement under the same name its own pending
    # period.
    assert expr == (
        "max by (name, id) ((podman_container_health == bool 1) "
        "* on(id) group_left() (podman_container_state == bool 2))"
    )
    # Long enough for podman's restart on health failure to act first (#608).
    assert rule["for"] == "10m"


def test_restarting_counts_the_restarts_podman_made_itself():
    """Podman's RestartCount, through podman_limits_exporter, counts every
    restart it made on its own and none made by hand. Its rises are summed
    rather than extrapolated, each against the last sample before, so a
    scrape that missed the container loses none; a fall (a restart by hand
    sets it to 0) adds nothing, and only containers still listed count, by
    ID."""
    rule = _rule("Container Restarting")
    expr = " ".join(_exprs(rule)[0].split())
    assert expr == (
        "max by (name) (sum_over_time(clamp_min(podman_container_restarts_total "
        "- last_over_time(podman_container_restarts_total[5m] offset 10s), 0)"
        "[1h:10s]) and on(id) podman_container_restarts_total)"
    )
    threshold = next(q for q in rule["data"] if q["refId"] == "C")
    evaluator = threshold["model"]["conditions"][0]["evaluator"]
    assert evaluator == {"type": "gt", "params": [2]}


@pytest.mark.parametrize("title", CONTAINER_HEALTH_RULES)
def test_container_health_rules_are_quiet_without_podman_exporter(title):
    """Docker, or a stack without podman_exporter, has no health metric."""
    assert _rule(title)["noDataState"] == "OK"


@pytest.mark.parametrize("title", CONTAINER_HEALTH_RULES)
def test_container_health_annotations_name_the_container(title):
    for text in _rule(title)["annotations"].values():
        assert "{{ $labels.name }}" in text
        assert "$values" not in text
