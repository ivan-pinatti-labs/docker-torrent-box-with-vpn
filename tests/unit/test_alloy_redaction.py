"""Alloy's redaction rules, applied to sample log lines from every app (#540).

Every source in configs/alloy/config/config.alloy goes through
loki.process "redact" before Loki, whose stage.replace rules swap each
capture group for <redacted>. The rules are read from the file and applied
the way Alloy does, so a change to one cannot silently let a secret through.
Alloy's regular expressions are RE2; these rules use nothing Python's re reads
differently.
"""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
ALLOY = ROOT / "configs/alloy/config/config.alloy"
COMPOSE = ROOT / "docker-compose-observability.yml"
REDACTED = "<redacted>"


def _block(name: str) -> str:
    text = ALLOY.read_text()
    start = text.index(f'loki.process "{name}" {{')
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(f"unterminated block {name}")


def _rules() -> list[re.Pattern]:
    return [
        re.compile(expression)
        for expression in re.findall(r"expression = `([^`]+)`", _block("redact"))
    ]


def _redact(line: str) -> str:
    """stage.replace: each capture group of each match becomes <redacted>."""
    for rule in _rules():

        def swap(match: re.Match) -> str:
            text = match.group(0)
            offset = match.start(0)
            for group in range(len(match.groups()), 0, -1):
                if match.group(group) is None:
                    continue
                start, end = match.start(group) - offset, match.end(group) - offset
                text = text[:start] + REDACTED + text[end:]
            return text

        line = rule.sub(swap, line)
    return line


# (app, line, the secrets in it)
# Fake secrets, built here rather than written out, so the repository's own
# secret scanners have nothing to flag. Each is distinct, to tell which rule
# missed.
HYDRA_KEY = "abc" * 7
CALIBRE_PASSWORD = "pw-" * 4  # pragma: allowlist secret
MYLAR_KEY = "0f" * 10
SONARR_PASSKEY = "1e" * 16
PROWLARR_PASSKEY = "2d" * 16
RADARR_PASSKEY = "3c" * 12
LIDARR_PASS = "4b" * 16
BAZARR_KEY = "5a" * 16
JELLYFIN_TOKEN = "69" * 16
ABS_PASSWORD = "hunter" * 2  # pragma: allowlist secret
ABS_TOKEN = ".".join(part * 8 for part in "abc")
CW_COOKIE = "c" * 20
SAB_PASSWORD = "news" * 3  # pragma: allowlist secret
QBT_PASSWORD = "qbt" * 4  # pragma: allowlist secret

# cspell:disable
# (app, line, the secrets in it)
SECRETS = [
    (
        "nzbhydra2",
        "2026-12-02 15:28:39,681  INFO - Starting NZBHydra main process with command line: "
        f"./core -Xmx256M -DfromWrapper=true -DinternalApiKey={HYDRA_KEY} "
        "-Dfile.encoding=UTF8 --nobrowser --datafolder /config",
        [HYDRA_KEY],
    ),
    (
        "lazylibrarian",
        "2026-12-02 15:30:01,123 DEBUG: Running ['calibredb', 'add', '--with-library', "
        f"'http://calibre:8081/#calibre', '--username', 'calibre', '--password', '{CALIBRE_PASSWORD}', "
        "'/downloads/book.epub'] [calibre.py:88 (POSTPROCESS)]",
        [CALIBRE_PASSWORD],
    ),
    (
        "lazylibrarian",
        f"2026-12-02 15:30:01,123 DEBUG: calibredb add --password={CALIBRE_PASSWORD} "
        "/downloads/book.epub [calibre.py:88 (POSTPROCESS)]",
        [CALIBRE_PASSWORD],
    ),
    (
        "mylar",
        "02-Dec-2026 15:40:00 - INFO    :: mylar.search.412 : SEARCH-QUEUE : Searching "
        f"https://indexer.example/api?t=search&apikey={MYLAR_KEY}&q=batman&cat=7030",
        [MYLAR_KEY],
    ),
    (
        "sonarr",
        "2026-12-02 15:41:00.3|Warn|HttpClient|HTTP Error - Res: HTTP/1.1 [GET] "
        f"https://tracker.example/download.php?id=1234&passkey={SONARR_PASSKEY}: 403.Forbidden",
        [SONARR_PASSKEY],
    ),
    (
        "prowlarr",
        "2026-12-02 15:42:00.1|Error|Torznab|Grab failed for "
        f"https://tracker.example/{PROWLARR_PASSKEY}/announce",
        [PROWLARR_PASSKEY],
    ),
    (
        "radarr",
        f"2026-12-02 15:43:00.0|Debug|Tracker|announce https://tracker.example/announce/{RADARR_PASSKEY}",
        [RADARR_PASSKEY],
    ),
    (
        "lidarr",
        "2026-12-02 15:44:00.0|Trace|HttpClient|Req: [GET] https://tracker.example/rss?uid=9&"
        f"torrent_pass={LIDARR_PASS}",
        [LIDARR_PASS],
    ),
    (
        "bazarr",
        "2026-12-02 15:45:00|DEBUG   |root      |Sonarr request with headers "
        f'{{"X-Api-Key": "{BAZARR_KEY}"}}|',
        [BAZARR_KEY],
    ),
    (
        "bazarr",
        f"2026-12-02 15:45:01|DEBUG   |root      |X-Api-Key: {BAZARR_KEY}|",
        [BAZARR_KEY],
    ),
    (
        "jellyfin",
        "[2026-12-02 15:46:00.000 +00:00] [DBG] [12] Auth: Authorization: MediaBrowser "
        f'Token="{JELLYFIN_TOKEN}"',
        [JELLYFIN_TOKEN],
    ),
    (
        "audiobookshelf",
        '{"timestamp":"2026-12-02 15:47:00.000","source":"Auth.js:12","message":'
        f'"[Auth] login {{\\"username\\":\\"root\\",\\"password\\":\\"{ABS_PASSWORD}\\"}}",'
        '"levelName":"DEBUG","level":1}',
        [ABS_PASSWORD],
    ),
    (
        "audiobookshelf",
        '{"timestamp":"2026-12-02 15:47:01.000","source":"Api.js:5","message":"Bearer '
        f'{ABS_TOKEN}","levelName":"DEBUG","level":1}}',
        [ABS_TOKEN],
    ),
    (
        "calibre-web",
        f"[2026-12-02 15:48:00,000]  DEBUG {{web.py:120}} Request cookie: session={CW_COOKIE}",  # gitleaks:allow
        [CW_COOKIE],
    ),
    (
        "sabnzbd",
        "2026-12-02 15:49:00,000::INFO::[newsserver:200] Connecting to "
        f"nntps://user:{SAB_PASSWORD}@news.example:563",  # pragma: allowlist secret
        [SAB_PASSWORD],
    ),
    (
        "qbittorrent",
        "(N) 2026-12-02T15:50:00 - WebAPI login: https://qbt/api/v2/auth/login?username=admin"
        f"&password={QBT_PASSWORD}",
        [QBT_PASSWORD],
    ),
]


@pytest.mark.parametrize(
    ("app", "line", "secrets"),
    SECRETS,
    ids=[f"{s[0]}-{i}" for i, s in enumerate(SECRETS)],
)
def test_secrets_never_reach_loki(app, line, secrets):
    redacted = _redact(line)
    for secret in secrets:
        assert secret not in redacted, f"{app}: {secret} survived: {redacted}"
    assert REDACTED in redacted


# Lines with nothing secret in them, which must come through unchanged.
CLEAN = [
    "2026-12-02 15:28:40.1|Info|Bootstrap|Starting Sonarr - /app/sonarr/bin/Sonarr - Version 4.0.20.3014",
    "2026-12-02 15:28:40.7|Info|MigrationController|*** Migrating data source=/config/sonarr.db;"
    "cache size=-20000;datetimekind=Utc;journal mode=Wal;pooling=True;version=3;busytimeout=1000 ***",
    "02-Dec-2026 15:28:40 - ERROR   :: mylar.configure.1369 : MainThread : No User Comicvine API key "
    "specified. I will not work very well due to api limits - http://api.comicvine.com/",
    '[2026-12-02 15:28:40.314 +00:00] [INF] [11] Main: Jellyfin version: "10.11.11"',
    "2026-12-02 15:28:43,929 ERROR: Config[HC_KEY]: read_error [configtypes.py:891 (MAIN)]",
    '{"timestamp":"2026-12-02 15:28:39.796","source":"Server.js:223","message":"=== Starting Server ===",'
    '"levelName":"INFO","level":2}',
]


@pytest.mark.parametrize("line", CLEAN)
def test_ordinary_lines_are_left_alone(line):
    assert _redact(line) == line


def test_every_source_goes_through_redaction():
    """Nothing reaches the writer except through loki.process "redact"."""
    text = ALLOY.read_text()
    writers = re.findall(r"forward_to = \[loki\.write\.default\.receiver\]", text)
    assert len(writers) == 1
    assert "loki.write.default.receiver" in _block("redact")
    processes = re.findall(r'loki\.process "([^"]+)"', text)
    for name in processes:
        if name != "redact":
            assert "forward_to = [loki.process.redact.receiver]" in _block(name), name


@pytest.mark.parametrize(
    ("mount", "pattern"),
    [
        ("/arrlogs/sonarr", "/arrlogs/*/*.txt"),
        ("/arrlogs/prowlarr", "/arrlogs/*/*.txt"),
        ("/bazarrlogs", "/bazarrlogs/bazarr.log"),
        ("/lazylibrarianlogs", "/lazylibrarianlogs/lazylibrarian.log"),
        ("/mylarlogs", "/mylarlogs/mylar.log"),
        ("/nzbhydra2logs", "/nzbhydra2logs/{nzbhydra2,wrapper}.log"),
        ("/jellyfinlogs", "/jellyfinlogs/log_*.log"),
        ("/audiobookshelflogs", "/audiobookshelflogs/daily/*.txt"),
        ("/calibreweblogs", "/calibreweblogs/calibre-web.log"),
    ],
)
def test_each_app_log_is_mounted_and_tailed(mount, pattern):
    assert f":{mount}:ro" in COMPOSE.read_text()
    assert f'"{pattern}"' in ALLOY.read_text()


# (process, a line in that app's format as its pinned image writes it, level)
LEVELS = [
    ("servarr", "2026-12-02 15:28:40.1|Info|Bootstrap|Starting Sonarr", "Info"),
    (
        "bazarr",
        "2026-12-02 15:28:44|ERROR   |root      |Error trying to get announcements|",
        "ERROR",
    ),
    (
        "lazylibrarian",
        "2026-12-02 15:28:43,810 INFO: Apprise library installed [startup.py:249 (MAIN)]",
        "INFO",
    ),
    (
        "mylar",
        "02-Dec-2026 15:28:40 - WARNING :: mylar.backup_files.422 : MainThread : x",
        "WARNING",
    ),
    (
        "nzbhydra2",
        "2026-12-02 15:28:40.764  WARN --- [main] org.flywaydb.core.FlywayExecutor : x",
        "WARN",
    ),
    (
        "nzbhydra2",
        "2026-12-02 15:28:39,680  INFO - Determined release type: native",
        "INFO",
    ),
    ("jellyfin", "[2026-12-02 15:28:40.106 +00:00] [INF] [4] Emby.Server: x", "INF"),
    (
        "calibreweb",
        "[2026-12-02 15:28:41,227]  WARN {config_sql.py:365} Log path not valid",
        "WARN",
    ),
]


@pytest.mark.parametrize(("process", "line", "level"), LEVELS)
def test_level_label_is_the_level(process, line, level):
    """Each app's level regex picks the level, not a nearby field."""
    (expression,) = [
        e
        for e in re.findall(r"expression = `([^`]+)`", _block(process))
        if "(?P<level>" in e
    ]
    match = re.search(expression, line)
    assert match and match.group("level") == level


# cspell:enable
