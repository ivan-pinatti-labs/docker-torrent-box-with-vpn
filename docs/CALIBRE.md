# Calibre

Calibre is the ebook library manager in this stack. It handles ebooks, audiobooks, and comics
in English and Brazilian Portuguese, and syncs to KOReader via a wireless device connection.

---

## Installed plugins

| Plugin | Purpose |
| --- | --- |
| Goodreads | Book metadata and covers |
| Amazon.com Multiple Countries | Metadata from regional Amazon stores including amazon.com.br |
| ComicVine | Comic metadata and covers (requires API key) |
| Embed Comic Metadata | Writes CBI/CIX metadata into CBZ/CBR files |

---

## Metadata sources

### Source priority

Configure source order in **Preferences > Metadata Download**:

| Content type | Priority order |
| --- | --- |
| Ebooks | Google > Amazon > Goodreads > Open Library |
| Comics | ComicVine > Google > Open Library |

### Brazilian Portuguese books

Sources default to English editions when the language field is blank. Set the language field
before downloading metadata:

1. Select the book and press **E** to open Edit Metadata
2. Set **Language** to `Portuguese (Brazil)`
3. Set the correct Portuguese title (e.g. `A Morte de Ivan Ilitch` instead of `The Death of
   Ivan Ilyich`)
4. Then run Download Metadata

For pt-BR covers and publisher data, enable `amazon.com.br` in the Amazon Multiple Countries
plugin settings. Disable cover download from Goodreads for Portuguese books since it often
returns English edition covers.

### Comics

The ComicVine plugin setting `max_volumes` controls how many matching series it considers.
The default of `2` is too low for common characters like Superman that have many volumes.
The config is at `configs/calibre/config/.config/calibre/plugins/comicvine.json`:

```json
{
  "max_volumes": 20
}
```

When auto-matching still picks the wrong series, use **Switch to manual search** in the
Download Metadata dialog to search and select the exact ComicVine entry.

---

## Updating metadata for existing books

### Single book

Press **E** to open Edit Metadata, then click **Download metadata**.

### Multiple books

Select books, then right-click > Edit metadata > **Download metadata and covers** (Ctrl+D).
Calibre downloads in parallel and shows a review dialog before applying.

### Bulk field edits

To change language, tags, or series across many books at once without re-downloading:
select books, then right-click > Edit metadata > **Edit metadata in bulk** (Ctrl+Shift+E).

---

## Uploading books through the content server

The content server's **Add books** and `calibredb add` through the proxy
(`/calibre_content/`) take a request of up to 256 MB, so a book a little smaller than
that (the request carries more than the file). nginx refuses a larger one with
`413 Request Entity Too Large` (one sent in chunks, with no length up front, when it
gets past the limit, so Calibre may have received the start of it); Calibre's own cap
(`max_request_body_size`, 500 MB by default) is above that. The limit is
`client_max_body_size` in the `/calibre_content/` location of
`configs/nginx/templates/default.conf.template`.

A large book can sit in Calibre's memory more than once while it is added. An install whose
`.env` still has `CALIBRE_MEMORY=1gb`, the default before #621, should raise it to `2gb`
(docs/CONTAINER_LIMITS.md) before uploading large comics.

---

## KOReader wireless sync

KOReader connects to Calibre using the SMART_DEVICE_APP wireless driver. Calibre's general
"Sending books to devices" preference does not apply to this connection. The wireless device
has its own template configured separately.

### Filename template

The filename template for the KOReader wireless connection is stored in
`configs/calibre/config/.config/calibre/device_drivers_SMART_DEVICE_APP.py.json`:

```json
{
  "save_template": "{id}"
}
```

Using `{id}` alone ensures the filename never changes when metadata (title, author) is
updated. A title change with a template like `{title} - {authors}` creates a duplicate on
the device because KOReader treats the new filename as a new book.

To change this via the UI, the KOReader device must be connected wirelessly first. Once it
appears as a connected device, click the device icon in the toolbar and select
**Configure this device**.

### Sending updated metadata to KOReader

After updating metadata in Calibre, re-send the book to push the changes:

1. Connect KOReader to Calibre wirelessly (KOReader: Plugins > Calibre > Connect)
2. Select the book in Calibre
3. Right-click > **Send to device > Send to main memory**

Calibre embeds updated metadata and the cover into the file before sending.

### Duplicate books after a metadata update

If a book was sent before the `{id}` template was set, and the filename changed after a
metadata update, KOReader will show two copies. Delete the old copy from KOReader storage
(long-press > Delete > Delete from storage).

To preserve reading progress from the old copy, connect via USB first and rename the old
`.sdr` folder to match the new filename before deleting the old book file.

---

## Broken entries

An import that fails halfway, or a file renamed or moved outside Calibre, can leave an entry
that lists a format (EPUB, PDF) while its folder holds only `metadata.opf`. LazyLibrarian then
counts the book as owned and Calibre-Web lists it, and the problem only shows when a reader
tries to open it.

The optional `cron_calibre_checker` service finds these. Turn it on with
`CRON_CALIBRE_CHECKER_PROFILE=enabled` in `.env` and `make start`. It checks once at start and
then every `CALIBRE_CHECK_INTERVAL_SECONDS` (a week by default), asking Calibre's content
server for each book's formats the way a reader would, as its own read-only account,
`calibre_checker`, which `make wire_connections` creates with the random password `make start`
writes to `configs/calibre/secrets/checker_password.txt`. It only reads, and never opens
`metadata.db`, so it is safe while Calibre runs. A check that fails (Calibre still starting) is
tried again five minutes later. `CALIBRE_CHECK_URL` defaults to
`http://calibre-http:8081/calibre_content`; with another port or URL prefix set in Calibre,
set it in `.env` to match.

A new install starts the content server with Calibre, on port 8081 with password
authentication, under the URL prefix `/calibre_content` (`server-config.txt`, seeded by
`make bootstrap`). nginx's `/calibre_content/`, LazyLibrarian and `cron_calibre_checker` all
reach it under that prefix. An install from before that has the server off: in Calibre, open
**Preferences > Sharing over the net**, set the port to `8081`, tick **Require username and
password** and **Run server automatically when calibre starts**, and start the server.

The container's health check reads that the same way. It always probes the desktop page,
served by the image's nginx in front of Selkies, processes of their own, and probes the
content server on port 8081 as well when the GUI starts it with itself:
`autolaunch_server` in `gui.py.json`, the setting
**Run server automatically when calibre starts** writes (`server-config.txt` is seeded on
every install, so it says nothing about whether the server runs). An install with the
server off is judged on the desktop page alone. Without the second probe, a container
whose `calibre` program was killed, the content server with it, kept reporting `healthy`
while every request behind `/calibre_content/` answered 502 (#621).

`make bootstrap` copies `server-config.txt` only when it is missing (and asks before replacing
one in a terminal), so an install seeded before #621 has a content server without a prefix,
which answers 404 to every request behind `/calibre_content/`, LazyLibrarian's imports
included. nginx's `/calibre_content/` asks for no login of its own, so first make sure
**Require username and password** is ticked (`auth True` in that file): with it off, the
prefix opens the library to anyone who can reach nginx. Then add the prefix once, either way:

- In Calibre, **Preferences > Sharing over the net > Advanced**, set **Prefix to add to all
  URLs** to `/calibre_content`, then restart the server.
- Or, with the `calibre` container stopped, add the line `url_prefix /calibre_content` to
  `${CONFIG_FOLDER}/calibre/config/.config/calibre/server-config.txt`
  (`configs/calibre/config/.config/calibre/server-config.txt` by default) and start it again.

`cron_calibre_checker` follows `CALIBRE_CHECK_URL`, not the file. A `.env` made before this
change sets it to `http://calibre-http:8081`, which keeps working against a server with no
prefix; once you add the prefix, add it there too (`http://calibre-http:8081/calibre_content`)
and recreate the checker (`make down`, then `make start`). A `.env` that does not set it
takes the new default, which has the prefix, so on an install still without one either add
the prefix or set the old URL in `.env`. `make rotate_all SERVICE=calibre` reads the prefix
from `server-config.txt`, so it probes the server the way it is set either way.

Each check logs its result, with the library, id, title and missing formats of every broken
entry:

```bash
podman logs cron_calibre_checker   # <CONTAINER_PREFIX>cron_calibre_checker with a prefix
```

The count is published to Prometheus (`calibre_checker_broken_entries`), and the
**Calibre Broken Entries** alert fires when it is above 0. **Calibre Check Failing** fires
when checks have kept failing for a day, or, for a checker that hangs, a day after a check
was due (the interval plus an hour). **Calibre Checker Down** fires when the service stops
answering (see [docs/observability/ALERTING.md](observability/ALERTING.md)).

To fix an entry:

1. Remove it in Calibre. It goes to Calibre's trash, so it can be restored.
2. In LazyLibrarian, clear the book's failed download from its history and mark the book
   **Wanted** again.
3. Search for it again.

The alert clears at the next check. To check sooner, restart the service:
`podman restart cron_calibre_checker`, with `CONTAINER_PREFIX` in front of the name when set.

The content server caches what it knows of a file it has served. A file deleted outside
Calibre after the server has sent it can go on being served from that cache, and so pass
the check, until Calibre restarts. An entry whose file never arrived, the failed import
above, has nothing cached and is always found.

Gaps in Calibre's book ids are normal and need no fix: ids are never reused, and folder
names, LazyLibrarian and KOReader depend on them.

---

## Audiobooks

Calibre has no built-in audiobook metadata source. Options:

- **Audible content**: install the Audible plugin to fetch metadata, narrator, and covers.
- **Other sources**: use [beets](https://beets.io) to tag M4B/MP3 files before importing
  into Calibre.

---

See also: [README.md](../README.md), [docs/MAKE_COMMANDS.md](MAKE_COMMANDS.md)
