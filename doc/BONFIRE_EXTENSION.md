# A future Bonfire extension

Brian would rather this lived inside Bonfire as an extension. That is a reasonable end state. It is not a practical thing to ship in this repository, and this note is what it would actually take. No pull request was opened on Bonfire.

## What an extension is

A Bonfire extension is an Elixir Mix package. The official way to start one is, from a bonfire-app checkout:

```bash
just mix bonfire.gen.extension bonfire_facebook
```

That creates `extensions/bonfire_facebook`. You enable it locally with a line in `config/current_flavour/deps.path`:

```text
bonfire_facebook = "extensions/bonfire_facebook"
```

Upstream inclusion is a line in `config/deps.git` (repository and branch). A production build does not pick up a local extension unless you build with it: `just rel-build` ignores `./extensions/`, and `just rel-build-with-clones` includes them. The Docker release image is the same choice (`just rel-build` vs `just rel-build-with-clones`). There is no admin-panel switch that installs an arbitrary third-party extension into a release that was already built. A YunoHost Bonfire install would need a custom release that was compiled with this extension in its flavour deps.

Sources: [Create a new extension](https://docs.bonfirenetworks.org/create-a-new-extension.html), [What is a Bonfire extension](https://docs.bonfirenetworks.org/extensions-overview.html), [Hosting guide](https://docs.bonfirenetworks.org/deploy.html) (custom Docker and bare-metal builds).

## Where it would hook in

Bonfire 1.1 already imports an ActivityPub archive. `Bonfire.Federate.ActivityPub.Import.OutboxOps` reads `orderedItems` and `Bonfire.Common.Import.enqueue_many/5` queues one Oban job per activity on the `:import` queue. That path wants `outbox.json` plus media, which is what `fb_to_bonfire.py` already writes. It does not read a Facebook export.

The extension point for a new kind of archive is `Bonfire.Common.ImportModule`: a module that declares `import_source/0` (for example `:facebook`), `stage/1` (look at the zip and say what it holds), and `materialize/3` (turn the picked items into jobs). `Bonfire.Common.Import` discovers those modules. A Facebook source would:

1. Accept the Facebook zip in the existing import staging directory (Bonfire already deletes staged imports after its archive retention).
2. Produce the same `outbox.json` and media this converter produces, credited to the signed-in profile's actor URL.
3. Hand those activities to the existing outbox importer, so media still goes through `Bonfire.Files.ap_receive_local_attachment/3`.

The settings page can stay the one Bonfire already has (Settings > Import), with a new source, instead of a second website.

## Why that is not this task

The part that is proven in production is the Python converter: Facebook JSON (including mojibake, places without coordinates, YouTube link rewrite, deterministic ids on `https://facebook-import.invalid`), Pillow and pillow-heif for AVIF/HEIC, ffmpeg for video, and `check_zip` for the media types Bonfire accepts. 356 posts, 181 media files, 359/359 imported, 0 issues, on Bonfire 1.1.0.

None of that is Elixir. Two ways to reuse it:

- Shell out to `fb_to_bonfire.py` from the extension. The Bonfire release then needs Python 3, a virtualenv with Pillow and pillow-heif, and ffmpeg. The YunoHost Bonfire package would have to grow those dependencies, and a release build would have to include them. The extension is a thin `ImportModule` plus the upload UI. The tests of this repository still apply.
- Port the converter to Elixir and call libvips or ImageMagick, with ffmpeg still a system binary. That rewrites the code that has already been checked against a real import, including the id scheme Bonfire uses to skip duplicates.

Either way, the result is not installable with `yunohost app install` of this repo. It is a custom Bonfire build, reviewed as an Elixir project, and only then a change to whatever packages Bonfire. This task does not rebuild Bonfire and does not open an upstream pull request.

## What to keep if someone builds it later

- Ids stay on a non-local origin (`https://facebook-import.invalid`). Ids on the Bonfire host fail import. The same post, profile, and id namespace must keep the same ids, because Bonfire skips an id it already has and then attaches no media.
- Trial posts need a different id namespace, or the trial consumes the real ids.
- Profile lookup, if it remains, stays on https.
- AVIF/HEIC still have to become JPEG. Bonfire's image types are png, apng, jpeg, gif, svg, webp.
- The full `orderedItems` list should stay oldest-first. The importer enqueues in that order. It still will not finish in that order: every post job is inserted at the same Oban priority, and the import worker runs several jobs at once (see `outbox_job/2` in `bonfire_federate_activitypub`). The Facebook date has to stay on `published`.
- Do not put the Facebook zip in a web-accessible directory. Bonfire's staging dir is the right place, and it is already cleaned up.

Until that extension exists, the YunoHost app in this repository runs the converter that already works, behind the YunoHost permission, with the data directory outside the web root.
