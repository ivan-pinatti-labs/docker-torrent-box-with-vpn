"""Alloy's redaction rules, applied to sample log lines from every app (#540).

Every source in configs/alloy/config/config.alloy goes through
loki.process "redact" before Loki, whose stage.replace rules swap each
capture group for <redacted>. The rules are read from the file and applied
the way Alloy does, so a change to one cannot silently let a secret through.
Alloy's regular expressions are RE2; these rules use nothing Python's re reads
differently.
"""

import json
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
    raw = False  # inside a `...` string, whose braces are regex, not blocks
    for i in range(start, len(text)):
        if text[i] == "`":
            raw = not raw
        elif raw:
            continue
        elif text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(f"unterminated block {name}")


def _rules() -> list[tuple[re.Pattern, str]]:
    """Each stage.replace in "redact": its expression and its replace value."""
    stages = re.findall(
        r'stage\.replace \{\s*expression = `([^`]+)`[^\n]*\n\s*replace\s*=\s*"([^"]*)"',
        _block("redact"),
    )
    assert stages, "no stage.replace found in loki.process redact"
    return [(re.compile(expression), replace) for expression, replace in stages]


def _redact(line: str) -> str:
    """stage.replace: each capture group of each match becomes its replace value."""
    for rule, replace in _rules():

        def swap(match: re.Match, replace: str = replace) -> str:
            text = match.group(0)
            offset = match.start(0)
            for group in range(len(match.groups()), 0, -1):
                if match.group(group) is None:
                    continue
                start, end = match.start(group) - offset, match.end(group) - offset
                text = text[:start] + replace + text[end:]
            return text

        line = rule.sub(swap, line)
    return line


def test_every_rule_replaces_with_the_marker():
    """A rule that kept {{ .Value }}, or anything but the marker, would ship
    the secret while the tests below still saw it replaced."""
    rules = _rules()
    assert len(rules) == ALLOY.read_text().count("stage.replace {")
    for rule, replace in rules:
        assert replace == REDACTED, rule.pattern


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
ESCAPED_KEY = "7e" * 16
ESCAPED_PASSKEY = "8f" * 12
ESCAPED_PW_A = "9a" * 8  # pragma: allowlist secret
ESCAPED_PW_B = "b9" * 8  # pragma: allowlist secret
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
    # A JSON log line from a Go or .NET logger, which escape & as \u0026: the
    # key follows a digit there, so a word boundary alone never matched it.
    (
        "json",
        '{"level":"debug","msg":"GET https://indexer.example/api?t=search'
        f'\\u0026apikey={ESCAPED_KEY}\\u0026q=batman"}}',
        [ESCAPED_KEY],
    ),
    (
        "json",
        '{"level":"debug","msg":"GET https://tracker.example/rss?uid=9'
        f'\\u0026passkey={ESCAPED_PASSKEY}"}}',
        [ESCAPED_PASSKEY],
    ),
    # In JSON escaped quotes, and with a JSON escape inside a bare value.
    (
        "json",
        f'{{"msg":"GET /login?user=a\\u0026password=\\"{ESCAPED_PW_A} {ESCAPED_PW_B}\\""}}',
        [ESCAPED_PW_A, ESCAPED_PW_B],
    ),
    (
        "json",
        f'{{"msg":"GET /login?user=a\\u0026password={ESCAPED_PW_A}\\u002B{ESCAPED_PW_B}\\u0026q=x"}}',
        [ESCAPED_PW_A, ESCAPED_PW_B],
    ),
    # .NET's quotes, and a backslash inside a bare value, both JSON escaped.
    (
        "json",
        f'{{"msg":"password=\\u0022{ESCAPED_PW_A} {ESCAPED_PW_B}\\u0022 status=ok"}}',
        [ESCAPED_PW_A, ESCAPED_PW_B],
    ),
    (
        "json",
        f'{{"msg":"options user=a\\u0026password={ESCAPED_PW_A}\\\\{ESCAPED_PW_B}"}}',
        [ESCAPED_PW_A, ESCAPED_PW_B],
    ),
    # An empty .NET quoted value does not hide the next one, an escaped quote
    # inside one does not end it, and an apostrophe stays inside a bare one.
    (
        "json",
        f'{{"msg":"password=\\u0022\\u0022 token=\\u0022{ESCAPED_PW_A}\\u0022"}}',
        [ESCAPED_PW_A],
    ),
    (
        "json",
        f'{{"msg":"password=\\u0022{ESCAPED_PW_A}\\\\\\u0022{ESCAPED_PW_B}\\u0022"}}',
        [ESCAPED_PW_A, ESCAPED_PW_B],
    ),
    (
        "json",
        f'{{"msg":"/login?user=a\\u0026password={ESCAPED_PW_A}\\u0027{ESCAPED_PW_B}\\u0026q=x"}}',
        [ESCAPED_PW_A, ESCAPED_PW_B],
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
    "2026-12-02 15:28:44,000 INFO: Loaded Basic Settings for indexer [config.py:1 (MAIN)]",
    '{"timestamp":"2026-12-02 15:28:39.796","source":"Server.js:223","message":"=== Starting Server ===",'
    '"levelName":"INFO","level":2}',
    # An @ in the query is not a user name and password.
    "GET http://sonarr:8989?contact=a@b",
    "GET http://sonarr:8989#a@b",
]


@pytest.mark.parametrize("line", CLEAN)
def test_ordinary_lines_are_left_alone(line):
    assert _redact(line) == line


def test_every_source_goes_through_redaction():
    """Nothing reaches the writer except through loki.process "redact"."""
    text = ALLOY.read_text()
    # The writer is named once, anywhere, and that once is inside "redact": a
    # second receiver on any list would ship raw copies.
    assert text.count("loki.write.default.receiver") == 1
    assert "loki.write.default.receiver" in _block("redact")
    processes = re.findall(r'loki\.process "([^"]+)"', text)
    for name in processes:
        if name != "redact":
            assert "forward_to = [loki.process.redact.receiver]" in _block(name), name
    # Every file source feeds a loki.process of its own, nothing else.
    for source, targets in re.findall(
        r'loki\.source\.file "([^"]+)" \{.*?forward_to\s*=\s*\[([^\]]*)\]', text, re.S
    ):
        assert targets.strip() == f"loki.process.{source}.receiver", source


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
        ("/cleanuparrlogs", "/cleanuparrlogs/*.txt"),
        ("/jdownloader2logs", "/jdownloader2logs/*/*.log.0"),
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


def _jdownloader2_expression(marker: str) -> str:
    (expression,) = [
        e for e in re.findall(r"`([^`]+)`", _block("jdownloader2")) if marker in e
    ]
    return expression


@pytest.mark.parametrize(
    ("path", "logfile"),
    [
        ("/jdownloader2logs/1765459200000_x/Download.log.0", "Download"),
        ("/jdownloader2logs/1765459200000_x/Captcha@6b2fad11.log.0", "Captcha"),
        ("/jdownloader2logs/1765459200000_x/Host@Some.Plugin.log.0", "Host"),
        (
            "/jdownloader2logs/1765459200000_x/jd.controlling.Watchdog.log.0",
            "jd.controlling.Watchdog",
        ),
    ],
)
def test_jdownloader2_logfile_is_the_logger_without_its_run_suffix(path, logfile):
    """#669: a restart keeps one logfile value per logger."""
    match = re.search(_jdownloader2_expression("(?P<logfile>"), path)
    assert match and match.group("logfile") == logfile


def test_jdownloader2_entries_keep_their_own_time():
    entry = "--ID:52TS:1765459200000-12/11/26 - [jd.Launcher] -> started"
    assert re.search(_jdownloader2_expression(r"TS:\d+-"), entry)
    match = re.search(_jdownloader2_expression("(?P<ts>"), entry)
    assert match and match.group("ts") == "1765459200000"
    assert 'format = "UnixMs"' in _block("jdownloader2")
    # A stack trace line belongs to the entry above it.
    assert not re.search(_jdownloader2_expression(r"TS:\d+-"), "\tat jd.Launcher.main")


def test_jdownloader2_stack_trace_stays_in_entry():
    """The drop and multiline stages as Alloy runs them, in that order: a
    banner goes, and a stack trace joins the entry above it."""
    block = _block("jdownloader2")
    drop = re.search(r"stage\.drop \{\s*expression = `([^`]+)`", block)
    firstline = re.search(r"stage\.multiline \{\s*firstline\s*= `([^`]+)`", block)
    assert (
        drop
        and firstline
        and block.index("stage.drop") < block.index("stage.multiline")
    )
    lines = [
        "--ID:52TS:1765459200000- [jd.Launcher] -> failed",
        "java.io.IOException: refused",
        "\tat jd.Launcher.main(Launcher.java:12)",
        "------------------------Thread: 53:Worker-----------",
        "--ID:53TS:1765459201000- [jd.Worker] -> started",
    ]
    records: list[list[str]] = []
    for line in lines:
        if re.search(drop.group(1), line):
            continue
        if re.search(firstline.group(1), line) or not records:
            records.append([line])
        else:
            records[-1].append(line)
    assert records == [lines[:3], lines[4:]]


def test_jdownloader2_thread_banners_are_dropped():
    drop = _jdownloader2_expression("Thread: ")
    assert re.search(drop, "------------------------Thread: 52:Main-----------")
    assert not re.search(drop, "--ID:52TS:1765459200000- Thread: none")


# Headers, dicts and values the plain samples above do not cover: each line
# holds SECRET once, in a form one of the apps (or its HTTP client) writes.
SECRET = "S3cr" * 6  # pragma: allowlist secret
MORE = [
    # Jellyfin's full Authorization header, the token last.
    'Authorization: [REDACTED:curl-auth-header] Client="Jellyfin Web", Device="Firefox", '
    f'DeviceId="abc", Version="10.11", Token="{SECRET}"',
    f"X-Emby-Token: {SECRET}",
    f"X-MediaBrowser-Token: {SECRET}",
    f"ApiKey: {SECRET}",
    f"GET /api?api-key={SECRET}&q=x",
    # Presigned download URLs, as JDownloader2 logs them (#669).
    f"--ID:52TS:1765459200000- GET https://b.s3.amazonaws.com/f?X-Amz-Signature={SECRET}&X-Amz-Date=1",
    f"Download https://b.s3.amazonaws.com/f?X-Amz-Credential={SECRET}&X-Amz-Expires=600",
    f"https://b.s3.amazonaws.com/f?X-Amz-Security-Token={SECRET}",
    f"https://cdn.example.com/f?Expires=1&Signature={SECRET}&Key-Pair-Id=K",
    f"https://acct.blob.core.windows.net/c/f?sv=2024&sig={SECRET}",
    f'{{"msg":"GET https://acct.blob.core.windows.net/c/f?sv=2024\\u0026sig={SECRET}"}}',
    f"https://storage.googleapis.com/b/f?X-Goog-Credential=k&X-Goog-Signature={SECRET}",
    f"https://storage.googleapis.com/b/f?X-Goog-Credential={SECRET}&X-Goog-Date=1",
    f'<a href="https://b.s3.amazonaws.com/f?X-Amz-Date=1&amp;X-Amz-Signature={SECRET}">',
    f"https://a.blob.core.windows.net/f?sv=1&amp;amp;sig={SECRET}",
    # A JSON logger's escapes inside a base64 signature, at its start and in
    # its middle.
    f'{{"url":"https:\\/\\/a.blob.core.windows.net\\/f?sv=1\\u0026sig=\\/{SECRET}"}}',
    f'{{"url":"https:\\/\\/a.blob.core.windows.net\\/f?sv=1\\u0026sig=ab\\/{SECRET}\\u0026se=2"}}',
    f"Authorization: Token {SECRET}",
    f"Authorization: Basic {SECRET}",
    # Python dict reprs, as Bazarr and LazyLibrarian log them.
    f"headers={{'X-Api-Key': '{SECRET}'}}",
    f"{{'apikey': '{SECRET}', 'host': 'sonarr'}}",
    # Every cookie in the header, not only the first.
    f"Cookie: theme=dark; sessionid={SECRET}",
    # Quoted values, and a password with punctuation in it.
    f'calibredb add --password "{SECRET} and more" /b.epub',
    f"password='{SECRET}'",
    f"password={SECRET};x,y&next=1",
    # Both quote kinds inside the password, escaped by Python's repr.
    f"['calibredb', '--password', '{SECRET}\\'and\"tail', '/b.epub']",
    # A quoted cookie before the session one.
    f'Cookie: theme="dark"; sessionid={SECRET}',
    # pwd and pass as JSON keys.
    f'{{"pwd":"{SECRET}"}}',
    f'{{"pass": "{SECRET}"}}',
    f"-DinternalApiKey={SECRET}",
    f"torrent_pass={SECRET}",
    # A header map, as HTTP clients log one, and a quoted header value.
    f'{{"X-Api-Key":["{SECRET}"],"Accept":["*/*"]}}',
    f'X-Api-Key: "{SECRET}"',
    # Every value of a header list, not only the first.
    f'{{"Cookie":["theme=dark", "session={SECRET}"],"Accept":["*/*"]}}',
    f"{{'Cookie': ['theme=dark', 'session={SECRET}']}}",
    # torrent_pass as a JSON key.
    f'{{"torrent_pass":"{SECRET}"}}',
    # An escaped quote inside a quoted --password.
    f'calibredb add --password "{SECRET}\\"{SECRET}" /b.epub',
]


@pytest.mark.parametrize(
    "line",
    [
        "GET /maps?compass=north&bypass=yes",
        '{"msg":"GET /maps?x=1\\u0026compass=north\\u0026bypass=yes"}',
        "2026-12-02 15:28:44|INFO    |root      |Updated the compass=north setting|",
    ],
)
def test_keys_that_only_end_like_a_secret_are_kept(line):
    assert _redact(line) == line


def test_escaped_quote_inside_nested_json_password():
    """A double quote in a password inside a JSON message is \\\\\\" on disk."""
    inner = json.dumps({"password": SECRET + '"tail'})
    line = json.dumps({"message": f"login {inner}", "levelName": "DEBUG"})
    redacted = _redact(line)
    assert SECRET not in redacted and "tail" not in redacted, redacted
    assert json.loads(redacted)["levelName"] == "DEBUG"


def test_quoted_cookie_inside_json_message():
    line = json.dumps(
        {"message": f'Cookie: theme="dark"; sessionid={SECRET}', "level": 1}
    )
    redacted = _redact(line)
    assert SECRET not in redacted, redacted
    assert json.loads(redacted)["level"] == 1


@pytest.mark.parametrize("line", MORE)
def test_secrets_in_headers_dicts_and_quotes(line):
    redacted = _redact(line)
    assert SECRET not in redacted, redacted


@pytest.mark.parametrize("separator", ["&amp;", "&amp;amp;"])
def test_a_signature_after_an_escaped_html_ampersand(separator):
    """An HTML escaped link in a JSON log line whose logger escapes & as
    \\u0026, so its separator reads \\u0026amp; (#685): the signature goes,
    and the line is still JSON with the link's closing quote."""
    link = f'<a href="https://a.blob.core.windows.net/f?sv=1{separator}sig={SECRET}">'
    line = json.dumps({"msg": link, "level": 1}).replace("&", "\\u0026")
    assert "\\u0026amp;" in line
    redacted = _redact(line)
    assert SECRET not in redacted, redacted
    entry = json.loads(redacted)
    assert entry["level"] == 1
    assert entry["msg"].endswith('">'), entry["msg"]


def test_a_signature_stops_at_an_escaped_apostrophe():
    """A .NET logger escapes an href's single quotes as \\u0027 too: the
    signature ends there, and the rest of the link stays (#685)."""
    link = f"<a href='https://cdn.example/f?Key-Pair-Id=K&amp;Signature={SECRET}'>Download</a>"
    line = json.dumps({"msg": link}).replace("&", "\\u0026").replace("'", "\\u0027")
    redacted = _redact(line)
    assert SECRET not in redacted, redacted
    assert json.loads(redacted)["msg"].endswith("'>Download</a>"), redacted


def test_escaped_json_stays_valid_json():
    """Redacting inside an Audiobookshelf message must not eat its quotes."""
    line = json.dumps(
        {
            "timestamp": "2026-12-02 15:47:00.000",
            "message": f"request {json.dumps({'password': SECRET})} Cookie: a=1; b={SECRET}",
            "levelName": "DEBUG",
        }
    )
    redacted = _redact(line)
    assert SECRET not in redacted
    assert json.loads(redacted)["levelName"] == "DEBUG"


@pytest.mark.parametrize(
    "inner",
    [
        {"torrent_pass": SECRET},
        {"Cookie": ["theme=dark", f"session={SECRET}"]},
    ],
)
def test_escaped_json_keys_and_lists(inner):
    """The same keys and header lists, JSON escaped inside a message."""
    line = json.dumps({"message": f"request {json.dumps(inner)}", "levelName": "DEBUG"})
    redacted = _redact(line)
    assert SECRET not in redacted, redacted
    assert json.loads(redacted)["levelName"] == "DEBUG"


def test_header_list_stays_valid_json():
    """A redacted header list keeps its quotes, so the line still parses."""
    line = json.dumps(
        {"Cookie": ["theme=dark", f"session={SECRET}"], "Accept": ["*/*"]}
    )
    redacted = json.loads(_redact(line))
    assert redacted == {"Cookie": [REDACTED], "Accept": ["*/*"]}


# cspell:enable


@pytest.mark.parametrize(
    ("value", "quote"),
    [
        # Plain, in JSON escaped quotes, and in .NET's.
        ("{a}\\\\{q}", '"'),
        ("{a}\\\\\\\\{q}", '\\"'),
        ("{a}\\\\\\\\{q}", "\\u0022"),
        # Two backslashes before a single quote may be a JSON escaped
        # quote, so a single-quoted value needs four to stop there.
        ("{a}\\\\\\\\{q}", "'"),
    ],
    ids=["plain", "json", "dotnet", "single"],
)
def test_a_value_ending_in_an_escaped_backslash_stops_at_its_quote(value, quote):
    # The backslashes pair up, so the password ends at its own quote and the
    # token after it is matched, and redacted, as a value of its own.
    password = value.format(a=ESCAPED_PW_A, q=quote)
    line = f"password={quote}{password} token={quote}{ESCAPED_PW_B}{quote}"
    redacted = _redact(line)
    assert ESCAPED_PW_A not in redacted
    assert ESCAPED_PW_B not in redacted
    assert f"token={quote}{REDACTED}{quote}" in redacted


@pytest.mark.parametrize(
    "quote",
    ['"', '\\"', "\\u0022"],
    ids=["plain", "json", "dotnet"],
)
def test_a_value_ending_in_one_backslash_hides_no_next_value(quote):
    # One backslash before the quote reads as an escaped quote, so the value
    # runs on to the end of the line rather than stopping at the next key's
    # opening quote and leaving that key's value behind.
    backslash = "\\" if quote == '"' else "\\\\"
    line = f"password={quote}{ESCAPED_PW_A}{backslash}{quote} token={quote}{ESCAPED_PW_B}{quote}"
    redacted = _redact(line)
    assert ESCAPED_PW_A not in redacted
    assert ESCAPED_PW_B not in redacted


@pytest.mark.parametrize(
    "line",
    [
        # A password with an escaped quote in it, then a token in the other
        # kind of quotes holding one of the password's: the last quote on
        # the line is inside the token, so it cannot be where the password
        # ends.
        'password="{a}\\"{a}" token=\'{b}"{b}\'',
        "password='{a}\\'{a}' token=\"{b}'{b}\"",
        # A multiline entry, merged into one: the value runs on past the
        # newline, through the end of the entry.
        'password="{a}\\"{a}\n{b}"',
        "password='{a}\\'{a}\n{b}'",
        # The same, JSON escaped, and in .NET's quotes; the value ends with
        # the JSON string, which leaves the line valid JSON.
        '{{"msg":"password=\\"{a}\\\\\\"{a}\\" token=\'{b}\\"{b}\'"}}',
        '{{"msg":"password=\\u0022{a}\\\\\\u0022{a}\\u0022 token=\'{b}\\u0022{b}\'"}}',
        # A double quote and a comma inside the value do not end it.
        "password='{a}\\'{a}\",{b}'",
    ],
    ids=[
        "plain",
        "mirrored",
        "multiline",
        "multiline-single",
        "json",
        "dotnet",
        "plain-quote-comma",
    ],
)
def test_an_escaped_quote_hides_no_value_after_it(line):
    redacted = _redact(line.format(a=ESCAPED_PW_A, b=ESCAPED_PW_B))
    assert ESCAPED_PW_A not in redacted
    assert ESCAPED_PW_B not in redacted
    if redacted.startswith("{"):
        json.loads(redacted)


@pytest.mark.parametrize(
    "line",
    [
        # JSON mostly leaves single quotes alone, so an escaped one reaches
        # the line as two backslashes and a quote.
        '{{"msg":"password=\'{a}\\\\\'{a}\' token=\\"{b}\'{b}\\""}}',
        '{{"msg":"password=\'{a}\\\\\'{a}\'","detail":"token=\'{b}\'"}}',
        "[\"password='{a}\\\\'{a}'\"]",
        # An escaped backslash and then an escaped quote, JSON escaped: six.
        '{{"msg":"password=\'{a}' + "\\" * 6 + "'{a}'\"}}",
        # In plain text the same two backslashes are an escaped one, and
        # are read the JSON way too, whatever follows.
        "password='{a}\\\\' token=\",{b}\" retry=2",
        '"worker" password=\'{a}\\\\\' token=",{b}" retry=2',
    ],
    ids=["json", "json-next-field", "json-array", "json-six", "plain", "plain-label"],
)
def test_two_backslashes_before_a_single_quote_hide_the_rest(line):
    # Redacted to the end of the entry, which leaves a JSON line unparsable:
    # no later double quote is safely the end of the JSON string.
    redacted = _redact(line.format(a=ESCAPED_PW_A, b=ESCAPED_PW_B))
    assert ESCAPED_PW_A not in redacted
    assert ESCAPED_PW_B not in redacted


def test_an_escaped_value_ends_at_the_next_escaped_ampersand():
    """A bare value runs on through a JSON escape inside it, and stops at the
    escaped & that starts the next parameter, which is kept."""
    line = f'{{"msg":"GET /a?b=1\\u0026apikey={ESCAPED_PW_A}\\u002B{ESCAPED_PW_B}\\u0026q=x"}}'
    assert _redact(line) == '{"msg":"GET /a?b=1\\u0026apikey=<redacted>\\u0026q=x"}'


def test_a_signature_ends_at_the_next_escaped_ampersand():
    """#669: the same for a presigned URL's signature, \\/ and all."""
    line = f'{{"url":"/f?sv=1\\u0026sig=ab\\/{SECRET}\\u0026se=2"}}'
    assert _redact(line) == '{"url":"/f?sv=1\\u0026sig=<redacted>\\u0026se=2"}'
