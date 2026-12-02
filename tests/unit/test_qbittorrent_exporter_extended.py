"""exporter_extended.py's log formatter import on both exporter images.

The script runs on the exporter image's own Python, not this repository's, so
its third-party imports are stubbed here. The exporter image v1.8.0 ships
python-json-logger 4.2.0, where JsonFormatter lives in pythonjsonlogger.json
and pythonjsonlogger.jsonlogger is a deprecated stub. An install can still
hold v1.6.0 in .env, whose python-json-logger 2.0.7 has no
pythonjsonlogger.json, and it mounts the same script (#472).
"""

import importlib.util
import logging
import sys
import types
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "configs/qbittorrent_exporter/exporter_extended.py"
)


class NewFormatter(logging.Formatter):
    """Stands in for pythonjsonlogger.json.JsonFormatter."""


class OldFormatter(logging.Formatter):
    """Stands in for pythonjsonlogger.jsonlogger.JsonFormatter."""


def _stub(monkeypatch, name: str, **attrs) -> None:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


@pytest.fixture
def exporter_deps(monkeypatch):
    """The exporter's imports other than the formatter."""
    _stub(monkeypatch, "prometheus_client", start_http_server=lambda *a: None)
    _stub(
        monkeypatch,
        "prometheus_client.core",
        REGISTRY=object(),
        CounterMetricFamily=object,
        GaugeMetricFamily=object,
    )
    _stub(monkeypatch, "qbittorrentapi", Client=object, TorrentStates=[])
    _stub(monkeypatch, "pythonjsonlogger")
    _stub(monkeypatch, "pythonjsonlogger.jsonlogger", JsonFormatter=OldFormatter)
    # faulthandler.enable() at import time needs a real file descriptor, and
    # pytest's captured stderr may not have one.
    monkeypatch.setattr("faulthandler.enable", lambda *a, **k: None)
    return monkeypatch


def _load():
    spec = importlib.util.spec_from_file_location("exporter_extended", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _formatter_main_builds(module, monkeypatch) -> logging.Formatter:
    """Run main() up to its config check and return the formatter it set."""
    monkeypatch.setattr(
        module, "get_config", lambda: {"log_level": "INFO", "host": "", "port": 0}
    )
    root = logging.getLogger()
    before = list(root.handlers)
    # main() sets the root logger's level; later tests expect the default.
    # setLevel, not the attribute, so the loggers' level cache is cleared too.
    level = root.level
    try:
        with pytest.raises(SystemExit):
            module.main()
    finally:
        root.setLevel(level)
    added = [h for h in root.handlers if h not in before]
    for handler in added:
        root.removeHandler(handler)
    (handler,) = added
    return handler.formatter


def test_v1_8_0_uses_pythonjsonlogger_json(exporter_deps):
    _stub(exporter_deps, "pythonjsonlogger.json", JsonFormatter=NewFormatter)
    module = _load()
    assert module.JsonFormatter is NewFormatter
    assert isinstance(_formatter_main_builds(module, exporter_deps), NewFormatter)


def test_v1_6_0_falls_back_to_jsonlogger(exporter_deps):
    # None in sys.modules makes `import pythonjsonlogger.json` raise ImportError.
    exporter_deps.setitem(sys.modules, "pythonjsonlogger.json", None)
    module = _load()
    assert module.JsonFormatter is OldFormatter
    assert isinstance(_formatter_main_builds(module, exporter_deps), OldFormatter)
