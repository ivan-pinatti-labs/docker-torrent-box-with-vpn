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
