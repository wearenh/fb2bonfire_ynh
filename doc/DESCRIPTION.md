fb2bonfire turns a Facebook "Download your information" zip (JSON format) into a zip you import yourself in Bonfire: Settings > Import > "Archive of another account (ZIP)".

The page never signs in to Bonfire, never calls its import API, and never uploads the result. Profile Check is a public https request only (WebFinger, or the ActivityPub document for an actor URL). An `http://` address is rewritten to `https://` before that request.

What you get:

- `bonfire_archive.zip`: posts plus photos and videos, for Bonfire 1.1+. `outbox.json` is at the root of the zip.
- `trial_archive.zip`: the 3 newest posts, with their own ids, so a trial never uses up the ids of the full import.
- Post ids are on `https://facebook-import.invalid`, not on your Bonfire host. Bonfire skips an id it already has.

The full archive lists posts oldest first. The trial is still the newest posts. Bonfire queues one import job per post, in file order, and can run several of those jobs at once, so finish order is not guaranteed. Each post keeps its Facebook date. See the README section "What oldest-first does and does not guarantee".

Photos that Bonfire would refuse (AVIF, HEIC, or over the image limit) are converted to JPEG with Pillow and pillow-heif, in a virtualenv. Videos over the limit are re-encoded with ffmpeg. This is the same converter that imported 356 posts and 181 media files on Bonfire 1.1.0 (359/359, 0 issues).

Unofficial. Not made by or affiliated with Bonfire or Meta.
