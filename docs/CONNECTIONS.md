# App-to-App Connections

Most of this stack's config is seeded from `.example` templates at bootstrap,
so apps that read their connection settings from a flat config file already
know about each other on first boot. A handful of connections don't work that
way: they live in an app's own SQLite database, populated only through its
live API, which means nothing can pre-seed them the way a template does. This
document covers what those connections are, how they get created, and what's
already wired without any of this. It also covers the related first-run
setup this script completes for four apps that otherwise ship with no
usable account at all until a human clicks through their own web UI once.

## Quick Reference

| What | Make target | Script |
| ---------------------------------- | ---------------------- | ------------------------------ |
| Download clients, Prowlarr apps, Jellyfin library updates, Cleanuparr | `make wire_connections` | `scripts/wire-connections.sh` |

`make bootstrap` runs this automatically, after the stack's first
`make start` and before it rotates every seeded credential
(`make rotate_all`); wiring has to come first, since some rotations (
qBittorrent's in particular) read the current credential out of a
DownloadClients entry that only exists once wiring has run. Run it again by
hand any time: after enabling an app that was previously disabled, or just to
confirm everything is still wired. Every step checks for an existing entry
first, so re-running is always safe.

## What gets wired

### Download clients (Sonarr, Radarr, Lidarr, Whisparr, Prowlarr → qBittorrent, SABnzbd)

Each of these apps keeps its download clients in a `DownloadClients` SQLite
table, created through `POST /api/<version>/downloadclient`. The script:

- Waits (up to 3 minutes) for the app to answer its own `/system/status`,
  since this only makes sense against a running app, and `make start` doesn't
  wait for individual apps to finish warming up.
- Sets up the app's initial WebUI login (username = password = the app's own
  name, matching the README's login table) and relaxes
  `CertificateValidation` to `DisabledForLocalAddresses`, unless both are
  already in place. A username alone does not count: Whisparr 3.6 creates its
  own `whisparr` login on first start, with a random password it logs once,
  so the step replaces that with the placeholder too, and the README's login
  table holds for Whisparr like every other app. Both are required before
  the app will accept a download client pointed at this stack's self-signed
  cert: `AuthenticationMethod=Forms` makes the app reject any `config/host`
  update, including one that only touches certificate validation, unless a
  WebUI login already exists.
- Wires each client only while its service is on: with `QBITTORRENT_PROFILE`
  or `SABNZBD_PROFILE` set to `disabled`, that client is neither created nor
  rewritten in any of these apps (#656), so one deleted or disabled by hand
  stays that way instead of coming back on the next run. A client wired
  before the service was switched off is left in place: delete or disable it
  once in each app (Settings, Download Clients), or the app keeps reporting
  it as unavailable. The script does not delete it itself, since it cannot
  tell it from one added by hand for another instance. A profile `.env` does
  not name counts as on. With qBittorrent off, Cleanuparr's qBittorrent
  client is not wired either. Mylar's and LazyLibrarian's seeded clients do
  not depend on the profile: their addresses keep following
  `GLUETUN_SERVICES_IP` either way.
- Fetches the app's own `/downloadclient/schema` for the QBittorrent and
  Sabnzbd implementations, which already carries every field at a sensible
  default, and only overrides what's actually connection-specific: host,
  port, credentials, and category. The category is always set explicitly
  rather than trusted from the schema default: qBittorrent's own
  `categories.json` uses each app's bare name (`radarr`, `sonarr`, ...), but
  e.g. Sonarr's own qBittorrent schema defaults to `tv-sonarr` instead of
  `sonarr`: qBittorrent doesn't validate the category on creation, it just
  silently creates an empty one, which would silently break the
  pre-configured save-path layout. SABnzbd's categories are genre-based
  (`tv`, `movies`, `music`, `ebooks`, `mature`) and validates strictly, so an
  unmatched category fails the request outright rather than creating one.
- Posts the client with `enable = true`.
- Leaves a client that already exists alone unless its address is wrong,
  and then corrects host, port and `useSsl` together, since the app tests a
  client before saving it and refuses TLS against a plain port. qBittorrent
  is always its HTTPS port with `useSsl` on. SABnzbd answers on two ports, so
  a client on `SABNZBD_HTTPS_PORT` with `useSsl` on is kept there; any other
  goes to `SABNZBD_HTTP_PORT` with `useSsl` off, as a new one is created.
  When the app refuses a create or an update, the warning carries the reason
  it gave.

Prowlarr gets both clients too, through the same `ensure_qbittorrent_client`/
`ensure_sabnzbd_client` helpers (Prowlarr shares the identical DownloadClients
schema shape with every other Servarr app); this is what puts a working
"Download" button on Prowlarr's own Interactive Search results, independent
of anything the arr apps do with their own clients. The category is set to
the bare string `prowlarr`, matching the same convention as the arr apps,
though Prowlarr itself doesn't use it for anything (it isn't sorting content
into genre folders the way Sonarr/Radarr/etc. are).

**qBittorrent lets nothing in without a login.** Readarr's own address was
the one exception (#411), because its retired upstream could not log in to
qBittorrent 5.2 and later; Readarr left the stack in #545, and with it the
exception. A deployment that ran Readarr keeps the entry until it is removed
by hand (README's Known Issues). nginx still overwrites `X-Forwarded-For` with
the real client for `/qbittorrent/` (and `/sabnzbd/`) instead of appending to
the one the browser sent: qBittorrent trusts nginx as its reverse proxy and
takes the client from that header, for its failed login bans among other
things.

**Mylar's torrents are removed with their files at the share limit.** The
seeded `qBittorrent.conf` stops a torrent at its global share limit, which is
enough for the arr apps and LazyLibrarian, since they remove what qBittorrent
stopped. Mylar never removes its torrents, so with `Stop` they stayed in
qBittorrent and in `data/torrents/comics` for ever (#550). The `mylar`
category's share limit action is `RemoveWithContent`, with its ratio and
seeding time left on the global limits; Mylar's own copy in
`data/media/comics` is a hardlink or a copy, and stays. The seed
`categories.json` sets it, and the script sets it on an existing `mylar`
category through `torrents/editCategory`, only while the category's action is
still `Default`, so an action chosen by hand is kept. It only sends the edit
to qBittorrent 5.3 and later: before that, `editCategory` ignores the action
and resets the category's other settings, so an older qBittorrent is left
alone and the message says so. It reads the category back
afterwards and warns if the action did not change. This runs whether or not
`NGINX_SERVICES_IP` is set, which only reverse proxy trust needs.

### Jellyfin library updates (Sonarr, Radarr, Lidarr, Whisparr → Jellyfin)

Each app gets a Connection of type `MediaBrowser`, which is the \*arr name for
Emby/Jellyfin, created via `POST /api/vN/notification` and named
`Emby / Jellyfin`. `updateLibrary` is on, so Jellyfin is told to rescan as soon
as an import, upgrade or rename changes the library. Without it Jellyfin only
notices on its own scheduled scan, and a finished download can sit there
invisible for hours.

The script asks each app whether it offers a `MediaBrowser` implementation
rather than carrying a hardcoded list, and skips one that does not (Readarr,
before it left the stack, had none), so this stays correct if upstream
changes.

The triggers come from the app's own schema for the same reason. The apps
disagree on them: Sonarr and Radarr have `onDownload`, Lidarr has no such
trigger and uses `onReleaseImport`, and newer versions add `onImportComplete`.
Whichever of those an app advertises is enabled, along with `onUpgrade` and
`onRename`.

The address needs more care than the other connections here. Jellyfin is on the
`media` network while the \*arr apps are on `apps`/`services`, so there is no
container-to-container route and the connection has to reach the port Jellyfin
publishes on the host. Which address gets there from inside a container depends
on the host, so the script probes from the app's own container and uses the
first that answers Jellyfin's `/System/Info/Public`:

1. `LAN_IP` from `.env`, which is what a hand-configured install ends up using
2. `host.containers.internal`, podman's own alias for the host, which is what
   works when `LAN_IP` is still the `.env.example` placeholder
3. `host.docker.internal`, for `RUNTIME=docker`

If none of them answer, the app is skipped with a warning rather than left with
a connection that cannot work.

The connection carries Jellyfin's API key, so it is made only after Jellyfin's
own setup has finished, in a second step at the end of the run: on a first run
that setup is what creates the key. Until 2026-10 the two ran side by side, and
an app could store the seeded placeholder from `api_key.txt.example` before
the real key existed. Older \*arr versions save such a connection anyway, so it
looked wired while every rescan it sent got a 401. A re-run now repairs one: an
existing connection whose stored key is not Jellyfin's current one, the
placeholder or a key `make rotate_all SERVICE=jellyfin` has since revoked, gets
the current key. The apps' API masks the key, so the script reads it from each
app's database. A rotation of Jellyfin's key updates these connections itself
(see [ROTATION.md](ROTATION.md)), so the re-run is only needed for an app the
rotation warned about: one that was down, did not list its connections, or
refused the new key.

To check it by hand, open the app, go to Settings > Connect, click
`Emby / Jellyfin` and press **Test**; it should report success. That is the
same call `tests/test_wire_connections.py` makes. On versions older than
Sonarr 4.0.20 that Test only sends a notification, which Jellyfin answers with
404 whatever the key, so it passes with a wrong key too.

### Jellyfin plugins (Kodi Sync Queue)

The Jellyfin for Kodi add-on hears of library changes over Jellyfin's websocket
while Kodi runs. Kodi Sync Queue is what it asks at start for everything that
changed since its last sync, so media added while Kodi was closed or paused
(Android TV pauses it in the background) shows up shortly after it starts. When
the plugin is missing, the add-on warns once and then turns its own "Enable Kodi
Sync Queue" setting off, so nothing reminds you afterwards (#527).

On every run, as the API key it saved (`configs/jellyfin/secrets/api_key.txt`):

- **Repository.** `GET /Repositories`; the official one
  (`https://repo.jellyfin.org/files/plugin/manifest.json`) is added as
  `Jellyfin Stable` when missing, and enabled when off. Its former URL
  (`https://repo.jellyfin.org/releases/plugin/manifest-stable.json`) is moved to
  the current one rather than kept beside it, which would list every package
  twice. Every URL is trimmed: one pasted into the dashboard keeps a leading
  space. Other repositories are left alone. A migrated instance can have none
  at all, which empties the plugin catalog.
- **Plugins.** `GET /Plugins`, then for each plugin in `JELLYFIN_PLUGINS` (Kodi
  Sync Queue so far): installed from that repository when missing
  (`POST /Packages/Installed/{name}`), and enabled when disabled. After an update
  `/Plugins` lists the old version as `Superseded` beside the new one, so the
  `Active` or `Restart` entry is the one that counts.
- **Restart.** Jellyfin loads plugins at start only, so it is restarted when a
  plugin was installed or enabled, once its download has landed, and when one
  is already waiting for a restart (installed in the dashboard with the restart
  put off). Otherwise nothing restarts.

The Jellyfin job fails, and the run's summary names it, when a plugin is
`Malfunctioned` or `NotSupported`, is not `Active` after the restart, or cannot
be installed: Jellyfin answers 404 when the repository has no build for its
version or cannot be reached (no internet). A key Jellyfin does not accept, such
as on a migrated instance whose admin password is not the placeholder, skips
this step with a note: save a key from Dashboard > API Keys in
`configs/jellyfin/secrets/api_key.txt` and run it again.

The plugin comes from the repository rather than the image or the config folder
because each build targets one Jellyfin ABI (Kodi Sync Queue 15.0.0.0 targets
10.11, 16.0.0.0 targets 12.0), and the repository offers the one matching the
running version. Before a Jellyfin major upgrade, check that it offers a build
for the new version.

In the Kodi add-on's settings, turn **Enable Kodi Sync Queue** back on if it was
switched off while the plugin was missing.

### Jellyfin metadata savers (the Servarr apps write the NFO files)

Radarr, Sonarr and Lidarr write NFO files when their Kodi (XBMC) or Emby
metadata is on, and Jellyfin, which mounts `/data` read-write, would write the
same files when a library has its Nfo saver on. A library with no saver list
at all (`null`, which a fresh library has) falls back to Jellyfin's defaults
and writes them too; only an empty list turns the saver off. Two writers on one
file churn: a Servarr rename rewrites the NFO, Jellyfin's real-time monitor
refreshes, and Jellyfin writes the file back in its own format, without the
TMDb and IMDb URLs Radarr appends after `</movie>` (Jellyfin logs
`Error reading existing nfo` on those). Jellyfin keeps its own metadata, manual
edits included, in its database and serves it over its API, so nothing needs the
files it would write (#528).

On every run, as the API key the script saved: `GET /Library/VirtualFolders`,
then
for each library whose `MetadataSavers` is not `[]` or whose `SaveLocalMetadata`
is not `false`, its own `LibraryOptions` are posted back to
`POST /Library/VirtualFolders/LibraryOptions` with only those two changed, and
the library is named in the output. In the dashboard that is Libraries >
(library): no metadata saver ticked, and "Save artwork into media folders" off.
The NFO reader is untouched, so Jellyfin still reads the Servarr NFOs for
titles and provider IDs. No restart is needed.

A library added in the dashboard starts with Jellyfin's defaults, the Nfo saver
on, so run `make wire_connections` again after adding one, before its first
scan writes over the Servarr NFOs, or clear the savers while creating it. A
library Jellyfin lists without its options is left alone, since posting only
the two fields would reset all its other options.

A library that cannot be saved, or a library list Jellyfin fails to return,
fails the Jellyfin job, which the run's summary names. A key Jellyfin does not
accept skips this step with a note: save a key from Dashboard > API Keys in
`configs/jellyfin/secrets/api_key.txt` and run it again.

### Prowlarr → Indexer Proxy (FlareSolverr)

If both Prowlarr and FlareSolverr are enabled, the script registers
FlareSolverr as an Indexer Proxy via `POST /api/v1/indexerproxy`, using the
same fetch-schema-then-fill-in-the-host pattern as everything else here.
This only makes the proxy available to choose from; Prowlarr does not
automatically apply it to any indexer. Assign it per indexer that actually
needs a Cloudflare bypass, under Settings > Indexers > (the indexer) >
Proxy in Prowlarr's UI.

### Prowlarr → Applications (Sonarr, Radarr, Lidarr, Whisparr, LazyLibrarian, Mylar)

If Prowlarr is enabled (`PROWLARR_PROFILE`), the script registers each of
those apps as an Application via `POST /api/v1/applications`, so Prowlarr can
push indexer sync to them (`syncLevel: fullSync`). Skipped entirely, with a
note, if Prowlarr's container doesn't exist (the same no-op behavior
`scripts/rotate-api-keys.sh`'s `update_prowlarr_application()` already has
for a missing entry).

After registering the applications, the script triggers Prowlarr's
`ApplicationIndexerSync` command and then verifies, through each arr app's
own `GET .../indexer`, that an indexer actually arrived. That verification
step exists because the sync can fail silently: Prowlarr answers an app's
capability probe with 429 while an indexer is in its failure backoff, the
app rejects the pushed indexer with 400, and nothing retries.

**Mylar legitimately ends up with no Prowlarr indexer on a default install,
and that is not a failure.** Prowlarr only pushes an indexer to Mylar when
that indexer advertises category 7030 (Books/Comics), and this stack's
default indexer, Internet Archive, advertises 7000 (Books) but no comics
subcategory. Prowlarr skips it silently: its trace log shows Prowlarr
querying Mylar's `cmd=listProviders` successfully (HTTP 200) and then
logging nothing further for Mylar, while every other application is
processed. LazyLibrarian, which matches on Books, does receive the indexer.
Add any indexer carrying 7030 in Prowlarr and Mylar starts receiving it, no
re-wiring needed.

**Whisparr legitimately ends up with no Prowlarr indexer on a default
install, for the same reason.** Its Application entry only syncs indexers
matching its `syncCategories` (the 6000-series, adult content only), and
Internet Archive's own advertised categories (confirmed live via its
`capabilities.categories`) don't include any of the 6000s. Registration
still succeeds and is the real success signal; `sync_prowlarr_indexers()`
excludes Whisparr from its post-sync indexer-count check for exactly this
reason, and `tests/test_wire_connections.py`'s
`test_prowlarr_indexers_propagated_to_arr_app` skips it too. Add any
indexer carrying a 6000-series category and Whisparr starts receiving it,
no re-wiring needed.

Both Mylar and LazyLibrarian ship a `config.ini.example` that deliberately
defines **no** Prowlarr Torznab entries. Prowlarr populates those itself,
and hand-written placeholder entries actively break it: Prowlarr reconciles
what an application holds against what it defines and tries to remove
entries it does not recognize, which Mylar rejects with
`MylarException Code 460`, aborting the rest of that application's sync. Only
the real NZBHydra2 entry belongs in those seeds.

### Cleanuparr

qBittorrent's excluded file names (see
[HARDENING.md](HARDENING.md#excluded-file-names-in-qbittorrent)) keep an
executable off disk, but a fake release whose only file is
`Some.Show.S01E01.1080p.WEB.H264.exe` then finishes with nothing in it. The
arr app that grabbed it is left with nothing to import: Sonarr holds the item
at `importPending` with `No files found are eligible for import in
.../<name>.exe` and retries every minute, for ever, and nothing blocklists the
release or searches for the episode again. Sonarr's and Radarr's own "Fail
Downloads" options look only at files on disk, so they never fire, and Lidarr
has no such option.

Cleanuparr (`CLEANUPARR_PROFILE`, enabled by default) watches the arr queues.
Its queue cleaner strikes a failed import whose status message holds one of
the patterns below, every five minutes, and after three strikes removes the
download from the arr app and from qBittorrent, blocklists the release and
searches for the same episode, movie, album or book again. Its settings live
in its own database, so `wire_cleanuparr` makes them through its API, at
`/cleanuparr/api` with its own API key:

- **Login and API key**: on the first run it completes Cleanuparr's setup
  with the `cleanuparr` login and a random password it writes to
  `configs/cleanuparr/secrets/password.txt` (one already there is used
  instead), then saves its API key to `configs/cleanuparr/secrets/api_key.txt`.
  Both files are mode 600: only the scripts read them. Its setup endpoints
  answer anyone until setup is complete, which is why this runs on the first
  wiring after the container starts, and why the password is never a
  placeholder: `make update` adds Cleanuparr to a deployment without the
  rotation `make bootstrap` ends with. nginx refuses those setup endpoints, in any case
  (`/cleanuparr/api/auth/setup/`), so nobody who reaches it before the wiring
  runs can create the account first; the wiring calls them from inside the
  container.
- **Certificates**: self-signed certificates are accepted on local addresses
  only (`httpCertificateValidation: DisabledForLocalAddresses`), as the arr
  apps already are, since qBittorrent and the arr apps serve this stack's
  own. Cleanuparr runs as a user with no passwd entry, and once a chain ends
  at a publicly trusted root (qBittorrent behind a Let's Encrypt certificate,
  say) .NET looks for its certificate store under the home directory, so
  `HOME` is set to `/config`, its writable volume. Without it every HTTPS
  call failed with "The home directory of the current user could not be
  determined" while its health check passed (#513).
- **qBittorrent**: its WebUI on gluetun's services address, logged in as
  `qbittorrent`, since qBittorrent lets nothing in without a login.
- **Arr apps**: one instance per enabled app (Sonarr, Radarr, Lidarr,
  Whisparr), over HTTPS by its service name, with the key its
  `config.xml` holds. Sonarr included: Prowlarr reaches it over plain HTTP,
  but it serves HTTPS on `SONARR_HTTPS_PORT` like the others. When an app's
  profile is switched to `disabled`, the next run deletes the instance it
  made for that app (by its name, `Sonarr` say); left in place, Cleanuparr
  fails every health check trying to reach it. A Readarr instance from before
  Readarr was retired (#545) is deleted the same way. Instances added in
  Cleanuparr's UI under other names are left alone.
- **Queue cleaner**: on, failed import strikes `3`, pattern mode `Include`,
  and these patterns:

  ```text
  .exe .scr .bat .cmd .pif .msi .lnk .vbs .ps1
  ```

  They are qBittorrent's excluded extensions less `.com` and `.js`, which
  also turn up in legitimate status messages (release titles and URLs, and
  `.json`). A pattern is a case insensitive substring of the message, so
  `.exe` matches the path the message names.

  Errored downloads get three strikes too (#654). qBittorrent stops a torrent
  at its first failed write (`File error alert`) and never retries it, so
  without this one sits in `error` until someone resumes it by hand. Each
  strike resumes the torrent, and the last removes it from the arr's queue
  so it is searched again. Turning the rule on also turns `deletePrivate` off,
  so private torrents are not removed; a count of three or more set in
  Cleanuparr's UI (Queue Cleaner, Errored Downloads) is left as it is, with
  whatever `deletePrivate` it was given.

  Stalled and metadata strikes keep Cleanuparr's defaults, which are off,
  and so does its Malware Blocker: when every file of a torrent is already
  skipped it reports nothing to block, so with the excluded file names on it
  would never act.

Cleanuparr never returns a stored password or key, so a connection that
exists at the right address is tested with what it stores and left alone
when that passes, and saved again from the files when it does not. To add a
pattern or raise the strikes, change them in Cleanuparr's UI (Queue Cleaner,
Failed Imports): a rerun keeps both, and only puts back a shipped pattern that
was removed. Its dry run (Settings, General) is left as you set it.

A fake packed in a folder (`Show.S01E01/Show.S01E01.exe`) is reported by its
folder path, which holds no extension, so none of these patterns strikes it.
`No files found are eligible for import` would, but also every legitimate
release that ends up with nothing importable, such as a RAR only pack; add it
in the UI if you prefer that trade.

Cleanuparr has no VPN route: the arr apps and qBittorrent it works with are
inside the stack, and like the other direct apps it sits on `apps`, whose
egress is not routed through the VPN. Rotating an arr app's API key or
qBittorrent's password updates Cleanuparr's copy through its API
([ROTATION.md](ROTATION.md)).

## First-run setup

Jellyfin, Audiobookshelf, Calibre's content server, and Calibre-Web all ship
with no usable account at all until their own first-run setup wizard has
been completed once, normally a manual, one-time click-through in a
browser. `scripts/wire-connections.sh` attempts to complete each one
automatically, using the same placeholder username = password = app name
convention as everywhere else, so `scripts/rotate-*.sh` always has an
account to rotate. Three of the four (Audiobookshelf, Calibre's content
server, Calibre-Web) are reliable, verified across repeated fresh-clone
runs. Jellyfin is not: see its entry below.

- **Jellyfin**: drives the same `/Startup/Configuration` → `/Startup/User`
  → `/Startup/RemoteAccess` → `/Startup/Complete` sequence the setup wizard
  itself calls, then creates an API key and writes it to
  `configs/jellyfin/secrets/api_key.txt` (the only record of Jellyfin's
  current key). No media libraries are configured; none are required to
  complete the wizard, and adding them is a real choice left to you.
  **This one is unreliable**: `/Startup/User` only succeeds once Jellyfin's
  own `UserManager` has lazily created its internal placeholder user
  (`InvalidOperationException: Sequence contains no elements` otherwise),
  and in repeated testing against genuinely fresh containers, that never
  happened even after 10 continuous minutes of retrying, with no clear
  trigger identified. When it doesn't complete in the 180s this script
  waits, it skips with a note (the expected outcome, not a rare edge case)
  and prints how to finish it: visit `http://localhost:${JELLYFIN_HTTP_PORT}/`
  once in a browser (which reliably completes the wizard immediately),
  then re-run `make wire_connections` and `make rotate_all SERVICE=jellyfin`.
- **Audiobookshelf**: calls its own documented `POST /init` endpoint to
  create the `root` user.
- **Calibre's content server**: creates its own SQLite user via the
  documented, non-interactive `calibre-server --manage-users -- add`
  command; this is a separate account from the desktop GUI/noVNC login,
  which already works out of the box from its own committed secret file.
- **Calibre-Web**: sets this stack's shared Calibre library directly in
  `app.db` (while stopped), so the container isn't stuck redirecting every
  request to its own `/admin/dbconfig` setup page. The library is split:
  `config_calibre_dir` is `/calibre-db`, which holds `metadata.db` on local
  storage, and `config_calibre_split_dir` the books in
  `/data/media/calibre-library`, since `data/` can be a CIFS share SQLite
  cannot write (see [STORAGE.md](STORAGE.md)). An `app.db` set up before the
  split is set up again on the next run.
  Deliberately does **not** configure Calibre-Web's own HTTPS or rename its
  default user (image default: `admin`); both were tried, and reproducibly
  wiped the entire `user` table (including the built-in "Guest" row) on the
  next start, for a reason not identified in the time available. Calibre-Web
  is therefore only ever reachable here over plain HTTP directly, or through
  nginx's own HTTPS termination.

Every one of these checks first-run state before acting (Jellyfin's
`StartupWizardCompleted`, Audiobookshelf's `isInit`, a `calibre-server
--manage-users -- list` check, Calibre-Web's library settings),
so re-running `make wire_connections` after any of these has already been
set up just confirms it and moves on.

## Defaults set up once

`make wire_connections` runs on every `make update`. What the stack needs
to work (download clients, Prowlarr applications) it sets up whenever
it is missing. A default it seeds only for convenience it sets up once, records in
`configs/.seeded-defaults`, and never sets up again, so a default you remove
by hand stays removed (#611). Today those are:

- Prowlarr's Internet Archive indexer (`prowlarr.indexer.internetarchive`).
- LazyLibrarian's custom notifier, pointed at
  `scripts/lazylibrarian-audiobookshelf.py`
  (`lazylibrarian.notifier.audiobookshelf`), only with Audiobookshelf on: see
  "LazyLibrarian tells Audiobookshelf" below. A custom notifier already
  running another script is left as it is.
- A nightly scan (04:00) on each Audiobookshelf book library that has no
  schedule of its own (`audiobookshelf.library.<id>.scan`), looked for on
  every run, since libraries are made in its dashboard.

How the ledger behaves:

- To have one set up again, delete its line from `configs/.seeded-defaults`
  and run `make wire_connections`.
- `make bootstrap` starts the file empty, so a fresh install sets them all
  up. An install from before the file records the ones it already had
  (the Internet Archive indexer) as set up on its next run and sets none of
  those up, since one missing there was removed by hand; the defaults added
  since are set up once.
- One that failed to set up is not recorded, and the next run tries again.
- With a ledger it cannot read or write, it sets up no default, says so in
  its output, and the rest of the wiring goes on.

## LazyLibrarian tells Audiobookshelf

Audiobookshelf sees a new book through its folder watcher or a library scan.
The watcher relies on file system change events, which a network share
(SMB/CIFS, NFS) mounted as `DATA_FOLDER` never delivers, so an audiobook
LazyLibrarian imports used to stay invisible until someone scanned by hand
(#549). Now:

- LazyLibrarian's custom notifier (Settings, Notifications, Custom) runs
  `scripts/lazylibrarian-audiobookshelf.py`, mounted at `/scripts/` in its
  container. On "Added to Library" for an audiobook it asks Audiobookshelf
  to scan each of its book libraries, which only reads what changed; its
  Test button lists the libraries, so a working setup shows as one.
- It reaches Audiobookshelf at `http://audiobookshelf-http:${AUDIOBOOKSHELF_HTTP_PORT}`
  on the `apps` network, which Audiobookshelf now joins, with the API key
  `make wire_connections` made (`configs/audiobookshelf/secrets/api_key.txt`,
  bind mounted read only at `/run/secrets/audiobookshelf_api_key`, so it sees
  the key as soon as it is written).
- A nightly scan on each book library catches books copied in by hand.
- A LazyLibrarian routed through the VPN (`VPN_ON`) shares gluetun's
  network and its resolver, which knows no container name, so its notifier
  cannot reach Audiobookshelf and logs the error; the nightly scan picks the
  book up instead.

Both are set up once (above). LazyLibrarian logs the script's answer, and a
failure (Audiobookshelf down, a key it refuses) as an error, in its own log.
The notifier waits while LazyLibrarian's container predates the script's
mount (`make start` keeps existing containers): `make update` makes it
again, and the next `make wire_connections` sets the notifier. A custom
notifier running another script is left as it is, and the Audiobookshelf
one is set once that one is cleared. With Audiobookshelf's profile turned off,
or while its key file still holds the bootstrap placeholder, nothing is set.

## What's already wired, and why this script doesn't touch it

- **Bazarr → Sonarr/Radarr**: `configs/bazarr/config/config/config.yaml.example`
  already ships `ip`/`port`/`base_url`/`ssl` filled in, and `apikey` matches
  Sonarr/Radarr's own placeholder key by construction (both derive from the
  same per-app canonical placeholder).
- **Mylar/LazyLibrarian → qBittorrent/SABnzbd, and Mylar → jDownloader2**:
  their `config.ini.example` files are pre-filled the same way, since both
  apps are configured from a flat file rather than a database. The addresses
  in them are `.env.example`'s `GLUETUN_SERVICES_IP`, so a checkout with
  another services subnet (`.env.tests` uses 172.25.0.0/24) would leave both
  apps pointed at an address nothing answers on. The script compares
  `sab_host`, `sab_port`, `qbittorrent_host`, `qbittorrent_port` and Mylar's
  `jd2_url` with `GLUETUN_SERVICES_IP` and the HTTPS ports in `.env`, and
  rewrites the ones that differ, stopping a running
  app for the edit and starting it again (both write their config back on
  shutdown). This matters most for Mylar: on every start it checks SABnzbd
  with no timeout before opening its own port, so a wrong address held each
  restart up for about 270s on CI runners (issue #379).
- **LazyLibrarian's folders** (#554): `download_dir` gains the folders
  qBittorrent's `lazylibrarian` category and SABnzbd's `ebooks` category finish
  in, and `ebook_dir` moves from the old `/data/media/ebooks` to the Calibre
  library while the Calibre import is on, in the same edit as the audiobook
  types below; see [LAZYLIBRARIAN.md](LAZYLIBRARIAN.md#folders).
- **LazyLibrarian's audiobook file types** (#547): before snatching an
  audiobook, LazyLibrarian compares the release's files with `audiobook_type`
  and turns down one whose files are all of a type the list lacks, so the
  book stays Wanted. The seed lists `m4b, m4a, mp3, flac, opus, ogg, aac`, the
  formats audiobook releases come in that Audiobookshelf plays. The script
  appends any of those an existing `config.ini` lacks (one seeded before
  `m4a` was added, say), keeps the types already there and removes none, and
  stops a running LazyLibrarian for the edit, like the addresses above. It
  reads and writes the file with Python's ConfigParser, as LazyLibrarian does,
  so the file comes back in the layout LazyLibrarian's own save gives it.

## Credentials this script sets up

Beyond the connections above, `ensure_arr_host_prereqs()` (used internally by
the download-client wiring) is the only place in this stack that creates an
arr app's initial WebUI login. Nothing else does this today: neither
bootstrap's config seeding (which only touches files, and this setting lives
in the database) nor `scripts/rotate-passwords.sh` (which only *rotates* an
existing login, and aborts if one isn't there yet). The seeded username and
password both equal the app's own name, matching the README's login table;
rotate it like any other seeded credential with `make rotate_passwords
SERVICE=<app>`.

## Troubleshooting

Run `make wire_connections` directly to see per-app output. A line like
`[lidarr] Not reachable, skipping.` means the app's container either doesn't
exist (its `*_PROFILE` is `disabled`) or didn't come up healthy within 3
minutes; nothing else in this document applies until it's addressed
separately. Every other failure surfaces the app's own validation error, if
any: rerun `./scripts/wire-connections.sh` directly (not the `make` wrapper)
to see the full curl output instead of a truncated summary.
