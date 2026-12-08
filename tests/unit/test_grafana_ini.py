"""The seeded Grafana configuration keeps anonymous access off (#653)."""

import configparser
from pathlib import Path

GRAFANA_INI_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "configs/grafana/config/grafana.ini.example"
)


def _grafana_ini() -> configparser.ConfigParser:
    # interpolation=None: grafana.ini uses %(...)s references Grafana itself
    # resolves, which ConfigParser would try to expand.
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(GRAFANA_INI_EXAMPLE)
    return parser


def test_anonymous_access_is_off():
    """With it on, anyone who reaches nginx reads every dashboard, the Loki
    logs behind them and the alert rules without logging in."""
    parser = _grafana_ini()
    assert parser.has_section("auth.anonymous")
    assert parser.getboolean("auth.anonymous", "enabled") is False
