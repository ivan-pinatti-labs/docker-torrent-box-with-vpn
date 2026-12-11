# Storage Layout and External Storage

Everything the apps read and write splits into two trees:

| Tree | Contents | Where it belongs |
| ---- | -------- | ---------------- |
| `configs/`, `certs/`, `logs/`, `storage/` | app databases, settings, certificates, observability data | local disk, always |
| `data/` | downloads, media libraries, cover art, app backups | local disk or external storage |

`DATA_FOLDER` in `.env` is the single knob that relocates the second tree.
Every other data path derives from it, so nothing else needs editing:

```shell
DATA_FOLDER=./data
TORRENTS_FOLDER="${DATA_FOLDER}/torrents"
USENET_FOLDER="${DATA_FOLDER}/usenet"
DOWNLOADS_FOLDER="${DATA_FOLDER}/downloads"
MEDIA_COVERS_FOLDER="${DATA_FOLDER}/media/covers"
APP_BACKUPS_FOLDER="${DATA_FOLDER}/backups"
```

## Keep DATA_FOLDER Repository Relative

External storage is mounted **at** `data/` rather than pointed at from
elsewhere: `STORAGE_MOUNTPOINT` defaults to `${DATA_FOLDER}`, and
`scripts/permissions.py` resolves every path in `permissions.yml` against the
repository root, refusing anything that escapes it. That containment check is
deliberate, since the manifest drives recursive `chown` and `setfacl` under
`podman unshare`.

A mount at `data/` keeps those paths inside the repository, so ownership
handling and the external-filesystem detection below both work normally.
Pointing `DATA_FOLDER` at an absolute path outside the repository instead
would leave compose reading from one tree while the permissions manifest
managed another. Symlinking `data/` elsewhere does not work either: the
symlink resolves outside the repository and the manifest run stops with
`refusing path outside repository`.

## The One Share Rule

If `data/` moves onto a network share, it must be **one share, mounted once**.

The *arr apps import by hardlinking from the download directory into the
library, so the file exists in both places while occupying disk once. Hardlinks
cannot cross filesystems, and two mounts are two filesystems even when they
point at the same server, because the kernel compares superblocks rather than
paths. Split `data/torrents` and `data/media` across separate mounts and every
import silently falls back to a full copy.

The cost is not theoretical. On a seeding setup, most of the library is
hardlinked into the download tree, so `du` on either directory alone reports
close to the size of the whole tree. Lose the links and those bytes stop being
shared: the same content can approach twice the disk it occupied before.

To see how much is at stake on a given install, count what is currently
shared:

```shell
find data -type f -links +1 | wc -l
```

## Verifying a Share Before Committing to It

Mount the candidate share somewhere scratch and check four things:

```shell
mkdir -p /mnt/probe/{a,b}

# 1. hardlinks work across subdirectories
touch /mnt/probe/a/hl && ln /mnt/probe/a/hl /mnt/probe/b/hl
stat -c '%h %i %n' /mnt/probe/{a,b}/hl        # want link count 2, same inode

# 2. real server inode numbers, which rsync -H and the apps depend on
findmnt -no OPTIONS -T /mnt/probe | tr ',' '\n' | grep serverino

# 3. atomic rename, how every import finishes
mv /mnt/probe/a/hl /mnt/probe/a/hl2

# 4. SELinux xattr support, to confirm :z has to go
setfattr -n security.selinux -v system_u:object_r:container_file_t:s0 \
  /mnt/probe/a/hl2                            # expect Operation not supported
```

`EXDEV` on step 1 means the tree is split across mounts. `noserverino` on step
2 means the share cannot be used for a hardlinked library.

## CIFS Specifics

`.env` carries the mount settings under `### EXTERNAL STORAGE`. Two of the
options are load bearing and should not be "tidied up":

- **`noperm`** — under rootless Podman the host user maps to uid 0 inside the
  container namespace, so a service running as uid 1101 falls through to
  *other* permissions and gets read-only access to its own downloads. `noperm`
  skips the client-side check and makes the SMB credentials the access
  boundary.
- **`serverino`** — keeps the server's real inode numbers, which is the only
  reason hardlinks are visible to `rsync -H` and to the apps at all.

`nobrl` is deliberately **absent**, so byte-range locks reach the server and
two clients cannot both write one file unseen. That does **not** make the
share safe for SQLite. Every lock SQLite takes works on its own, but its
commit takes a shared lock on a range and then upgrades it to an exclusive
one, and SMB without the Unix extensions cannot convert a lock in place: the
upgrade fails with "permission denied", so a database on the share can be read but never
written again (#402). `nobrl` would hide that by keeping every lock on the
client, for the whole share.

No SQLite database belongs on the share, then. Calibre's library is split for
that reason: the books stay in `data/media/calibre-library`, and its
`metadata.db` lives in `configs/calibre/library-db` on local storage. Calibre
finds it through `CALIBRE_OVERRIDE_DATABASE_PATH`, and Calibre-Web through its
split library settings, which `make wire_connections` writes. `make start`
moves the database of an install from before this out of the library, with
the stack down, and keeps the original beside it as
`metadata.db.on-share-<date>`. Run `make wire_connections` once the stack is
up so Calibre-Web looks for the database there too; `make update` already
does. Each book still has its `metadata.opf` on the
share, and Calibre's "Restore database" rebuilds the catalogue from those.

`make storage_mount` tries that lock upgrade on a freshly mounted share and
warns when it fails, so the next app that keeps a database under `data/` is
caught at mount time rather than as a "corrupted library" dialog later.

### SELinux

CIFS has no `security.selinux` xattr, so Podman's `:z` relabel fails against
it. The label comes from the mount instead, via `STORAGE_SELINUX_CONTEXT`, and
the compose files use `${DATA_VOLUME_FLAGS}` so the per-volume suffix can be
emptied:

```shell
DATA_VOLUME_FLAGS=:z   # local data/
DATA_VOLUME_FLAGS=     # data/ on CIFS
```

### Permissions

CIFS carries no per-file ownership or POSIX ACLs; the mount options fix uid,
gid and mode for the whole tree. `scripts/permissions.py` detects this and
skips `chown`, `chmod` and `setfacl` for any path on such a filesystem, while
still creating the directories and still running the hardlink smoke test. Paths
under `configs/`, `certs/`, `logs/` and `storage/` stay on local disk and keep
the full ownership model.

A mount with the SMB3 POSIX extensions (`posix`, see Case Sensitivity below)
is the exception: it shows the server's modes, and `chmod` reaches the server.

Without that detection `make start` would fail before starting anything, since
it depends on `permissions_repair`.

### Case Sensitivity

<!-- cspell:ignore Lanterna Vidro Torto -->

A share whose filesystem is case-insensitive loses books in Calibre. That
includes the default for SMB datasets on TrueNAS, ZFS
`casesensitivity=insensitive`.

The trigger is a title or author change that only alters case, for example
"A Lanterna De Vidro Torto" to "A Lanterna de Vidro Torto". Over a CIFS mount,
each case spelling of a path reports its own inode number. Calibre asks
`os.path.samefile()` whether the old and new folders are the same, gets "no",
copies the files into the "new" folder (which is the same folder), and then
deletes the old one. The book stays in the catalogue with only `metadata.opf`
on disk. LazyLibrarian and Calibre-Web make such changes routinely when they
tidy up metadata.

`make storage_mount` checks this, on a share it mounts and on one already
mounted, and warns when the share folds case. It probes the root of the
share, so a Calibre library served from a dataset of its own needs the check
below run inside the library as well. To check a share before trusting it:

```shell
d="$(mktemp -d /mnt/probe/.case.XXXXXX)" &&
  touch "$d/a" &&
  ls "$d/A"                 # want "No such file or directory" from ls
rm -rf "${d:?}"
```

The fix is on the server, and only at creation: ZFS sets `casesensitivity`
when a dataset is made, and a clone or `zfs receive` keeps the source's value
without an error. Moving an existing library means a new case-sensitive
dataset and a file-level copy (`rsync -aH`), then a rename so every path stays
the same. Make the copy, or at least a last pass of it, with the stack stopped
(`make stop_all`): a book imported or renamed while `rsync` runs can be in
Calibre's database and missing from the new dataset. Give that last pass
`--delete`, so a folder renamed or removed since the first one does not stay
behind as a duplicate.

A case-sensitive dataset is not enough on its own: tested over a plain SMB
mount, it still lost the book. Mount it with the SMB3 POSIX extensions,
which needs `smb3 unix extensions = yes` in the server's Samba configuration
(on TrueNAS 25.10 an unsupported `smb_options` setting, set through the API).
Without it the mount fails with `EIO`, so it fails closed. The options in
`.env`:

```shell
STORAGE_CIFS_EXTRA_OPTIONS=posix,forceuid,forcegid,noperm,mfsymlinks,serverino,cache=strict,actimeo=120
```

A share that is already mounted keeps its old options, since `make
storage_mount` leaves a mounted share as it is. Remount it with the stack
stopped: `make stop_all`, `make storage_unmount`, `make storage_mount`. The
fstab entry keeps the options it was installed with too, so a share that
mounts at boot also needs `make storage_uninstall_boot` and `make
storage_install_boot`, or the next reboot brings back the plain SMB mount.

`posix` makes the client ignore `uid=` and `gid=` and show the server's owners,
which inside the containers is usually `nobody`; `forceuid` and `forcegid`
bring the configured ones back. The modes come from the server too, so
`STORAGE_CIFS_FILE_MODE` and `STORAGE_CIFS_DIR_MODE` no longer apply.

Three side effects of moving an existing library onto such a mount:

- Names with characters Windows does not allow (`?`, `:`, a trailing dot) were
  stored by the old mount as private-use code points (U+F025, U+F029 and so
  on), which the default `mapposix` translated back. `posix` shows them as they
  are stored, and Samba still mangles such names in directory listings (a name
  like `AU0KI9~U`). Rename them before the switch, and keep Replace Illegal
  Characters on in every *arr app so no new ones appear.
- `chmod` now reaches the server. On a ZFS dataset with NFSv4 ACLs it rewrites
  the `owner@`, `group@` and `everyone@` entries, so turn off Set Permissions
  in the *arr apps, and set `aclmode=passthrough` (with `restricted`, every
  `chmod` fails, and so does Python's `shutil.copy2`).
- The same applies to the copy itself: `rsync` calls `chmod` on every file it
  creates, even with `--no-perms`, so re-apply the folder ACLs afterwards,
  and any ACL set on a single file as well, since `-aH` copies none of them.

NFS avoids the case problem too, but measured 10 to 15% slower on writes in
the same test and listed `.zfs` snapshot folders as empty.

### Never Mount External Storage Directly Under /config

LinuxServer images run `lsiown -R abc:abc /config` on **every** container start.
Mount a share at a path inside `/config` and that walk crosses the network, once
per start, forever. It cannot even converge: the CIFS mount forces a single
`uid=`, so those files always report an owner that is not `abc`, and the filter
`! -user abc` matches the whole set again on the next start.

Confirmed live: Lidarr with its artwork bind mounted at `/config/MediaCover`
never finished starting. The chown sat in uninterruptible sleep against
thousands of files over SMB, and the container went unhealthy.

Mount outside `/config` and put a symlink where the app expects the directory:

```yaml
- ${MEDIA_COVERS_FOLDER}/lidarr:/mediacover${DATA_VOLUME_FLAGS}
- ${APP_BACKUPS_FOLDER}/lidarr:/appbackups${DATA_VOLUME_FLAGS}
```

with `configs/lidarr/config/MediaCover -> /mediacover` and
`configs/lidarr/config/Backups -> /appbackups`.

Those links are declared in `permissions.yml` under `symlinks:` and created by
`scripts/permissions.py repair`, which `make start` already depends on, so a
fresh clone gets them without a manual step. `permissions.py check` reports any
that are missing or pointing somewhere else.

Repair never deletes a directory that has anything in it. On an install that
ran before the move, `configs/<app>/config/MediaCover` is a real directory
holding the existing artwork, and it stops with that path named. Move the
contents onto the mounted tree and remove the empty directory, then re-run:

```shell
mv configs/sonarr/config/MediaCover/* data/media/covers/sonarr/
rmdir configs/sonarr/config/MediaCover
make permissions_repair
```

Without the link the app silently creates that directory itself and writes
there, which is on local disk rather than the data tree, and `make backup`
excludes those paths so nothing flags it. `lsiown`'s `find` runs without
`-L`, so it does not descend into a symlinked directory: it touches one link
instead of the tree behind it. Measured on a test tree, the same walk visited 2
entries via a symlink against 9 for a real directory, and the real case is
thousands. The apps follow the symlink and neither knows the difference.

### Cold Reads and Proxy Timeouts

The first listing of a large library has to stat every item across the network,
and that can outrun nginx's 60s `proxy_read_timeout` while the app itself is
healthy. Lidarr's `/api/v1/artist` took over a minute cold and 2s once the
attribute cache had filled, surfacing in the browser as a 504 and the app's own
"Failed to load" page.

Two settings blunt this: `proxy_read_timeout 180s` on the app locations in
`configs/nginx/templates/default.conf.template`, and a longer `actimeo` in
`STORAGE_CIFS_EXTRA_OPTIONS` so cached metadata survives between visits. The
tradeoff on `actimeo` is that changes made directly on the server take that
long to become visible to the stack, which for a media library is not a
concern.

### Slow Writes

Writes to the share cross the network, so many small ones cost more than a
few large ones, even though the client cache (`cache=strict`) can gather
some of them. Two settings keep the number down.

qBittorrent's seed pins libtorrent's disk IO to pread/pwrite
(`Session\DiskIOType=PreadPwrite`, Options, Advanced, "Disk IO type"), which
is also what the default picks on Linux with libtorrent 2.1. An install found
in the POSIX compliant mode instead (#643) wrote hundreds of blocks of about
16 KiB a second, and qBittorrent hung for seconds at a time, so the WebUI
timed out and the \*arr apps marked it unavailable; switched to pread/pwrite,
the same install wrote a few times a second, a megabyte or more each time.
The seed only reaches new installs; on an existing one, check the setting in
the WebUI, and qBittorrent applies a change on its next start.

On the server, check the `sync` setting of the dataset or volume behind the
share (`zfs get sync` on ZFS, or the NAS's own equivalent). With
`sync=always` every small write waits for the log device; `sync=standard` is
enough for `data/`, since no database lives on the share (see above), and
Samba still flushes whenever a client asks it to, unless the share sets
`strict sync = no`.

## Surviving a Reboot

`make storage_install_boot` appends one `/etc/fstab` entry, after printing the
exact line and requiring you to type `yes`. It backs the file up first and
verifies the result parses.

The options are `_netdev,nofail` plus everything from the `### EXTERNAL
STORAGE` block. `_netdev` orders the mount after the network. `nofail` means
the unit is only *wanted* by `remote-fs.target` and is not ordered before it,
so a NAS that is down cannot hold up boot.

**Not `x-systemd.automount`.** It sounds like the right tool and is the wrong
one here. It leaves an autofs mount at the path until something accesses it,
and autofs reports its source as `systemd-1` rather than the share:

```shell
findmnt -t autofs -o TARGET,SOURCE,FSTYPE
```

Every check in `storage-mount.sh` matches on `--source`, and `findmnt` reads
`/proc/self/mountinfo` without ever touching the path, so it cannot trigger the
automount it is asking about. The result is that `make storage_status` reports
`NOT MOUNTED` and `make start` refuses, on a healthy share, after every reboot
until something happens to touch `data/`. `nofail` already gives the
non-blocking boot that automount was wanted for.

Because the mount is not ordered before boot completes, the stack can still
reach `make start` before the share is up. That is what `storage_guard`
catches, and why it fails closed.

## NFS as an Alternative

NFS preserves real uid/gid and supports ACLs, so `permissions.yml` applies
there exactly as it does on local disk, rather than being skipped the way it is
on CIFS. NFSv4 also supports Kerberos authentication. If the server offers it,
it is worth comparing before committing to SMB.

That does depend on the export cooperating. An export that squashes root, or a
server without NFSACL/NFSv4 ACL support, will reject the `chown` or `setfacl`
and `make permissions_repair` will stop with that error rather than skip it.
That is deliberate: on storage chosen specifically to preserve ownership, a
silent skip would leave the tree with whatever the export decided and no
indication the model had stopped applying.

---

See also: [PERMISSIONS.md](PERMISSIONS.md), [BACKUP.md](BACKUP.md),
[README.md](../README.md)
