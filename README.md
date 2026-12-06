# fb2bonfire for YunoHost

A small private page that turns a Facebook "Download your information" zip into a zip you import yourself in Bonfire: **Settings > Import > "Archive of another account (ZIP)"**.

The converter is `fb2bonfire/fb_to_bonfire.py` (2.3.0). The page is `fb2bonfire/web/` (1.0.2). This repository packages both as a [YunoHost](https://yunohost.org) app. It is unofficial, and not made by Bonfire or Meta.

## Install

On the YunoHost server, as root:

```bash
yunohost app install https://github.com/wearenh/fb2bonfire_ynh
```

YunoHost rejects an install URL when the branch name contains a slash, so a `/tree/cursor/...` URL does not install this branch. Clone it and install the directory:

```bash
git clone -b cursor/yunohost-fb2bonfire-75b0 https://github.com/wearenh/fb2bonfire_ynh.git /tmp/fb2bonfire_ynh
sudo yunohost app install /tmp/fb2bonfire_ynh
```

The install asks for a domain, a path (default `/fb2bonfire`), who may open the page (default: all YunoHost users, not visitors), the maximum upload size (default 10000 decimal MB, about 10 GB), how many hours to keep results (default 24), and an optional Bonfire URL used only as a hint on the page.

## Use it

1. In Facebook: Settings > Download your information > format **JSON**, include Posts.
2. Create an empty Bonfire profile. Open this page, signed in to YunoHost. Enter `name@your.bonfire.host` and press Check. Check is a public https request only. The page never signs in to Bonfire and never imports anything.
3. Convert, then download `trial_archive.zip` and `bonfire_archive.zip`.
4. In Bonfire, signed in as that profile: Settings > Import > **Archive of another account (ZIP)**. Import the trial first (tick Content). If it looks right, import the full zip.

Bonfire's import page accepts zips up to 500 MB unless that limit is raised on the Bonfire server. This page does not split archives.

Pillow and pillow-heif (in a virtualenv) convert AVIF/HEIC and shrink large photos. ffmpeg re-encodes videos that are over Bonfire's limit. The same converter imported 356 posts and 181 media files on Bonfire 1.1.0 (359/359, 0 issues).

The command-line tool is documented in [`fb2bonfire/README.md`](fb2bonfire/README.md).

## What oldest-first does and does not guarantee

The full `outbox.json` (and the copy inside `bonfire_archive.zip`) lists posts **oldest first**, by the `published` date. That date is the Facebook backdated date when the export has one, otherwise the post timestamp. Posts that share that instant stay in Facebook's order.

The trial is still the **3 newest** posts, with a photo and a video swapped in when the export has them, listed newest-first, and with their own ids so a trial never blocks the full import.

Bonfire 1.1 walks `orderedItems` in order and queues one import job per post (`Bonfire.Federate.ActivityPub.Import.OutboxOps.outbox_job/2`, then `Bonfire.Common.Import.enqueue_many/5`). Those jobs share one Oban priority. Bonfire's own comment on that queue says Oban runs several jobs at once, so the oldest posts are queued first and are not guaranteed to finish first. Each post keeps its Facebook `published` date, which is what a chronological view should use. Object ids are ULIDs whose time prefix is that same date. A view that sorts by when the database row was inserted can show a newer post before an older one has landed.

## Privacy

A Facebook export is private personal data.

- The page is not public. The default permission is logged-in YunoHost users. Choose admins at install time, or change it later in the app's permission. Visitors are refused.
- Uploads and results are stored in `/home/yunohost.app/<app>` (mode 700, app user only), never in the web root. nginx only reverse-proxies to `127.0.0.1`.
- The upload is deleted when conversion finishes. The unzipped copy is deleted then too. Results are deleted after the retention time, or with Delete on the page.
- The service listens on localhost only. The port is not opened in the firewall. A shell on the server can still reach that port.
- YunoHost backups include the data directory. If a result has not expired, the backup contains the Facebook archive. Treat backup files as private. Uninstalling the app deletes the data directory.
- No Facebook export and no secrets are in this git repository.

## Why a YunoHost app, not a Bonfire extension

A Bonfire extension would be the better home for this, and it is not realistic to ship as this task. Extensions are Elixir packages compiled into the Bonfire release. Enabling one means a flavour config change and a rebuild (`just rel-build` ignores local extensions; `just rel-build-with-clones` includes them). There is no admin switch that drops an extension into a release that was already built. The existing importer reads an ActivityPub `outbox.json`, not a Facebook zip. The proven piece is this Python program, Pillow, pillow-heif, and ffmpeg.

Wrapping that program is what this app does. What a later Bonfire extension would take is written in [`doc/BONFIRE_EXTENSION.md`](doc/BONFIRE_EXTENSION.md).

## Develop

```bash
python3 -m unittest discover -s fb2bonfire/tests -v
```

Python 3.9 or newer. The tests use the standard library. Pillow is optional and is not required for the tests.

## License

The source archive this was packaged from had no license statement. This repository is [GPL-3.0-only](LICENSE).
