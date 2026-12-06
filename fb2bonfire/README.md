# 📘 fb_to_bonfire: Facebook posts → Bonfire

Turns the posts from a Facebook "Download Your Information" export into files that
Bonfire can import into **one** Bonfire profile. The posts keep their original dates.

* `outbox.json`: text-only posts. Works on **Bonfire 1.0.x and 1.1+**.
* `bonfire_archive.zip`: posts **plus photos and videos**. Needs **Bonfire 1.1+**.

You need Python 3.9+ and nothing else. Optional: **Pillow** (`pip install pillow`) to
convert AVIF/HEIC photos and shrink large ones, and **ffmpeg** to shrink videos that
are over Bonfire's upload limit. Without them, the tool tells you which files Bonfire
would refuse.

**Prefer a web page?** `web/` has a small page around this script (pick the zip, type the
handle, download the Bonfire zip). See `web/README.md`.

**2.2.0:** YouTube short links (`youtu.be/ID`, `/shorts/ID`, `/embed/ID`, `m.youtube.com`, `http://`)
in post text are rewritten to `https://www.youtube.com/watch?v=ID`, because Bonfire's link preview
turns `youtu.be/…` into `youtu.be/undefined`. Only `t`, `start`, `list` and `index` are kept from
the query (`feature=share`, `si=…` are dropped). URLs already `https://www.youtube.com/watch?…` are
left exactly as they are. Post ids don't change: they come from the raw Facebook item, not the text.
Tests: `python3 -m unittest discover -s tests`.

**2.3.0:** The full `outbox.json` and `bonfire_archive.zip` list posts **oldest first**
(`published` ascending). `published` is the Facebook backdated date when the export has one,
otherwise the post timestamp. Posts that share that instant stay in the order Facebook wrote
them. The trial (`--trial N`, default sample of 3) is still the **newest** posts, with a photo
and a video swapped in when the export has them, and the trial files stay newest-first.

Bonfire 1.1 walks `orderedItems` in order and queues one import job per post
(`Bonfire.Federate.ActivityPub.Import.OutboxOps.outbox_job/2`, then
`Bonfire.Common.Import.enqueue_many/5`). Those jobs share one Oban priority on the `import`
queue, and Bonfire's own comment on that queue says Oban runs several jobs at once. So this
tool can guarantee the file order and the queue order, and that each post keeps its Facebook
date. It cannot guarantee that the jobs finish oldest-first. A view that sorts by the
`published` date (or by these ids, whose ULID time prefix is that date) shows the original
order once the import has finished. A view that sorts by when the row was inserted can show
a newer post before an older one has landed.

## 1. Get your Facebook export

Facebook > Settings > *Download your information* > choose **JSON** format, media quality
High, and at least "Posts". Unzip it. You need:

* `your_facebook_activity/posts/your_posts__check_ins__photos_and_videos_1.json` (there may be `_2`, `_3`…)
* the `media/` folder next to it (`your_facebook_activity/posts/media/...`)

## 2. Find your Bonfire actor URL

The posts have to be credited to the profile that imports them. Either:

* pass `--handle you@your.bonfire.host`. The tool looks up the URL with one WebFinger request. Or
* pass `--actor <URL>`. To find it, run
  `curl -s "https://your.bonfire.host/.well-known/webfinger?resource=acct:you@your.bonfire.host"`
  and copy the `href` of the `"rel":"self"` link. It looks like `https://your.bonfire.host/pub/person/01ABC…`.

## 3. Run it

```bash
python3 fb_to_bonfire.py \
  --posts your_posts__check_ins__photos_and_videos_1.json \
  --media-dir path/to/posts \
  --handle you@your.bonfire.host \
  --trial 3 \
  --out bonfire-import
```

Or point it at the whole unzipped export (or the export .zip itself):

```bash
python3 fb_to_bonfire.py --facebook-export ~/facebook-yourname --handle you@your.bonfire.host --trial 3
```

`--media-dir` can be the export root, `your_facebook_activity`, or the `posts` folder.
The tool finds the files from the paths Facebook wrote.

Output in `--out`:

| File | For |
|---|---|
| `outbox.json` | Bonfire 1.0.x: "Posts/creations in outbox (JSON)" |
| `bonfire_archive.zip` | Bonfire 1.1+: "Archive of another account (ZIP)" |
| `trial_outbox.json`, `trial_archive.zip` | N posts (`--trial N`) with their own ids, including one with a photo and one with a video when the export has them |
| `report.json` | counts, skipped posts, media that was converted or has problems |

The tool exits with code 1 and prints `PROBLEMS` if anything would not import.

### Options

| Option | What it does |
|---|---|
| `--visibility public` | default, and proven on 1.0.7. Everyone can see the posts. |
| `--visibility private` | posts visible only to you. **Bonfire 1.1+ only**: 1.0.7 rejects them. |
| `--id-namespace NAME` | changes every generated id. See "Importing again". |
| `--trial-namespace NAME` | ids for the trial posts. Default `<id-namespace>-trial`, so a trial never uses up the ids of the real import (2.1.0+). |
| `--trial-only` | with `--trial N`: write only the trial files and `report.json`, not the full outbox/zip (2.1.0+). |
| `--skip-previous OLD_outbox.json` | leaves out posts (same date and text) that are in an outbox you already imported |
| `--only-with-media` | only posts with photos or videos |
| `--no-zip` | only `outbox.json` |
| `--image-max-mb 5`, `--video-max-mb 20` | your instance's `UPLOAD_LIMIT_IMAGES` / `UPLOAD_LIMIT_VIDEOS` (these are the defaults) |
| `--no-convert` | never re-encode media. It only reports what Bonfire would refuse. |
| `--id-origin URL` | origin for the post ids (default `https://facebook-import.invalid`). It must **not** be your Bonfire host. |

## 4. Import in Bonfire

Sign in as the profile you used for `--actor`/`--handle`, then go to **Settings > Import**.

**Bonfire 1.1+ (with media):** choose *Archive of another account (ZIP)* and upload
`trial_archive.zip` first. Bonfire shows what the archive holds, for example
"Content: 3 objects, with 1 media file". Tick **Content** and import. Follow the progress at
`/settings/user/import_status`. If the trial looks right, do the same with
`bonfire_archive.zip`.

**Bonfire 1.0.x (text only):** choose *Posts/creations in outbox (JSON)* and upload
`trial_outbox.json`, then `outbox.json`.

## What Bonfire 1.1.0 does with the zip (checked in the 1.1.0 source)

Checked against bonfire-app tag `v1.1.0` (mix.lock: bonfire_social `a4dd8ab`, bonfire_ui_social
`e9e691a`, bonfire_files `6f4ddf0`):

* Settings > Import > *Archive of another account (ZIP)* stages the zip and offers **Content**
  (`outbox.json`). `outbox.json` must be at the zip root, or in the shallowest folder that has it.
  Every other file counts as media (`Bonfire.Social.Import.Source.Archive`).
* An attachment `url` with no host is looked up as a path inside the zip. The file is attached with
  `Bonfire.Files.ap_receive_local_attachment/3`, **only right after the post is inserted**.
* A post whose id Bonfire already has is not inserted again, so it gets no media. It is boosted
  instead ("You already boosted this."). 1.1.0 can't update a post or add media to it.
* Upload cap in the import page: 500 MB (config only, no env var). Archive limits: `IMPORT_ARCHIVE_LIMIT`
  (MB uncompressed, default 5000) and `IMPORT_ARCHIVE_MAX_ENTRIES` (default 100000).
  Per-file limits: `UPLOAD_LIMIT_IMAGES` (5 MB) and `UPLOAD_LIMIT_VIDEOS` (20 MB). Images can be
  png/apng/jpeg/gif/svg/webp; videos can be mp4/webm/ogg/mov and similar.
* A post with empty `to`/`cc` comes in visible only to the importer (`--visibility private`).
* Deleting a profile does **not** free its username. Bonfire keeps a hash so the handle (or one that looks like it)
  can't be registered again (`Bonfire.Data.Identity.Character`).

## ⚠️ Importing again (duplicates and media)

Bonfire looks every post up by its id first:

* If it **already has that id**, it skips inserting the post, so **no media is attached**.
  It then re-boosts the post, which shows up as "You already boosted this." in the import status.
  Nothing is duplicated, but nothing is updated either. **Bonfire has no update path.**
* If the id is **new**, the post is created again, which **duplicates** a post you imported before.

Ids from this tool are **deterministic**: the same post, profile and `--id-namespace`
always give the same ids. So re-running the tool and importing the same file twice is safe.

**If you already imported the posts as text (for example with 1.0.7) and now want the media:**

1. Remove the text-only copies first. The simplest way is to import into a fresh profile
   (with a new handle: a deleted profile's handle can't be used again), or delete just the posts
   that have media.
2. Import `bonfire_archive.zip` with ids that Bonfire has not seen before. Ids made with a
   different version of this tool, or with a new `--id-namespace` such as `fb2`, are new.
   Don't count on deleted posts' ids being free again.
3. To add only the posts with media and keep the text posts you already have, use
   `--only-with-media --id-namespace fb2`, then delete the old text-only copies of those posts.
4. Or attach the media to the posts that are already there, with no new posts. This needs an
   admin to run a script in the server's console. See `../out-v2-1.1/attach-in-place/README.md`.
   It uses the same Bonfire call as the importer, but it isn't part of the Bonfire UI.

Deleting the profile and making it again does not give you the same handle back (see above).

## Known limitations

* Facebook items with no content are skipped, for example "X shared a post." with a blank
  link, or "X updated his status." with no text. They are listed in `report.json`.
* Friend tags become a "With Name, Name" line, and check-ins become "At Place" (the
  place name only: never addresses or coordinates). Neither is linked to Bonfire profiles.
* Comments, reactions, albums without a post, and Messenger are not imported.
* Bonfire 1.0.x ignores media. Only the 1.1 zip brings photos and videos.
* Bonfire refuses AVIF/HEIC, images over 5 MB and videos over 20 MB by default. The tool
  converts or shrinks those, or you can raise the limits on the server and pass matching
  `--image-max-mb/--video-max-mb`.
* "Local only" (everyone on this instance) cannot be expressed in an import. Use `public`
  or `private` (1.1+), and change a post's boundary afterwards if needed.
* Imported posts are listed in your outbox but are not delivered to followers again.
