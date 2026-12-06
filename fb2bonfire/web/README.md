# fb2bonfire web: Facebook export → Bonfire import zip

A small web page around `../fb_to_bonfire.py`. You pick your Facebook
"Download your information" zip, type the handle of a **new** Bonfire profile, and get
`bonfire_archive.zip` (and a 3-post `trial_archive.zip`) to upload yourself in
Bonfire › Settings › Import › **Archive of another account (ZIP)**.

* It **never** signs in to Bonfire, calls its API, or imports anything. Profile Check only
  makes public **https** GETs: WebFinger for a handle
  (`https://host/.well-known/webfinger?resource=acct:name@host`), or the ActivityPub document
  for a pasted actor URL / profile page. A pasted `http://` address is rewritten to `https://`
  before the request. Plain http to the Bonfire host is not used.
* Unofficial; not made by or affiliated with Bonfire or Meta/Facebook.
* **A static HTML page can't do this.** The conversion (unzipping, JSON, photo/video
  re-encoding) runs in Python on the server, so you need to run `app.py`. Your web
  server only forwards requests to it (reverse proxy).

## Requirements

* Python **3.9+**, standard library only. Tested with Python 3.13.
* Optional, recommended: **Pillow** (`pip install pillow`; `pillow-heif` too for HEIC) to convert
  HEIC/AVIF photos and shrink photos over the image limit, and **ffmpeg/ffprobe** to shrink videos
  over the video limit. Without them the page still works and lists the files Bonfire would refuse.
  The page footer/limits line says which are missing.
* Disk: about **3× the export size** free in the data folder (upload + unzipped copy + result).
  The unzipped copy is removed when the conversion ends; uploads are removed after conversion;
  results are removed after 24 h (`--keep-hours`) or with the page's *Delete* button.

## Files

```
fb2bonfire/
  fb_to_bonfire.py          the converter (also a CLI; the page runs it)
  web/app.py                the web app (serves the page + runs conversions)
  web/index.html            the page (no external CSS/JS/fonts)
  web/deploy/               nginx, Apache, Caddy and systemd examples
```
Keep `web/` inside the `fb2bonfire` folder: `app.py` loads `../fb_to_bonfire.py`.

## Run it on your computer

```bash
cd fb2bonfire/web
python3 app.py
# open http://127.0.0.1:8765/
```

Options:

| Option | Default | What it does |
|---|---|---|
| `--host` | `127.0.0.1` | address to listen on. Keep it local when behind a proxy. |
| `--port` | `8765` | |
| `--data-dir` | `web/data` | uploads and results (env `FB2BONFIRE_DATA`) |
| `--max-upload-mb` | `10000` | largest upload accepted (env `FB2BONFIRE_MAX_UPLOAD_MB`) |
| `--local-dir DIR` | off | a server folder whose `.zip` files the page offers, so big exports don't have to be uploaded through the browser (env `FB2BONFIRE_LOCAL_DIR`). Only `.zip` files directly in that folder can be chosen; they are never deleted. |
| `--keep-hours` | `24` | delete uploads/results older than this |

Password (recommended on a public server): set `FB2BONFIRE_PASSWORD` (and optionally
`FB2BONFIRE_USER`, default `fb2bonfire`) and the app asks for HTTP Basic auth. Or protect the
location in your web server instead. Use HTTPS either way: the export holds your private data.

## Put it on your web server

Run `app.py` as a service on `127.0.0.1:8765`, then forward a path or subdomain to it.
The page builds API URLs from its own directory, so it works at `/` or under a sub-path
like `/fb2bonfire/` **or** `/fb2bonfire` without a trailing slash. `app.py` also accepts
`/your-prefix/api/...` if the proxy does not strip the prefix. If Check says `Not found`
or HTTP 404, the request never reached `app.py` (static `index.html`, or a proxy that
is not forwarding `/api/`). Serving only the HTML file cannot Check or convert.

**1.0.2:** Upload connections may stay open for 2 hours (multi-GB zips). If
`FB2BONFIRE_DEFAULT_URL` is an https URL, the handle and actor fields suggest that host.
The full zip the page builds is oldest-first (converter 2.3.0); the trial is still the 3 newest posts.

**1.0.1:** Actor URL has its own Check (https). Handle Check is https-only. Fixes Check
404 when the page is at a sub-path without a trailing slash, or the proxy keeps the prefix.

1. Copy the `fb2bonfire` folder to the server, e.g. `/opt/fb2bonfire`.
2. Service: copy `deploy/fb2bonfire-web.service` to `/etc/systemd/system/`, edit the user,
   paths and password, then
   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now fb2bonfire-web
   ```
   (Or just `nohup python3 /opt/fb2bonfire/web/app.py &`, or run it in `tmux`.)
3. Proxy, one of:
   * **nginx**: `deploy/nginx.conf`. Important: `client_max_body_size` (default 1 MB in nginx!),
     `proxy_request_buffering off`, and long timeouts.
   * **Apache**: `deploy/apache.conf` (needs `mod_proxy`, `mod_proxy_http`; `LimitRequestBody 0`).
   * **Caddy**: `deploy/Caddyfile`.

**CGI / PHP-only shared hosting won't work well**: a conversion of a big export runs for
minutes and uploads are gigabytes; CGI scripts are killed after a short time. Use the reverse
proxy setup, or run the page on your own computer, or use the CLI (`../README.md`).

## Using the page

1. **Your Facebook export**: choose the zip (or all parts, if Facebook split it), or pick one
   from the server folder.
2. **Bonfire profile**: type the new profile's handle, e.g. `newprofile@b.example.org`, and
   press *Check*. If the profile doesn't exist yet you'll see
   "… does not exist … Create the profile in Bonfire first". Nothing is filled in by default.
   If the WebFinger check can't reach your server, paste the actor URL under
   "Or paste the profile's actor URL instead".
3. **Options**: Public (default) or Private (Bonfire 1.1+); a 3-post trial zip (on by default,
   with its own ids so the trial never blocks the full import). *Advanced*: image/video limits
   (match `UPLOAD_LIMIT_IMAGES`/`UPLOAD_LIMIT_VIDEOS`, default 5/20 MB) and the id namespace.
4. **Convert**: shows upload %, then progress, then a plain-language report (posts, posts with
   media, YouTube links fixed, skipped Facebook items and why, media problems) and download
   buttons for `bonfire_archive.zip`, `trial_archive.zip` and `report.json`.
5. In Bonfire, signed in as that profile: Settings › Import › *Archive of another account (ZIP)*:
   the trial first, then `bonfire_archive.zip`.

One conversion runs at a time; others wait. Jobs live in memory: if the app restarts, links
to earlier results stop working (files are still cleaned up after `--keep-hours`).

## Limits

* Upload size: `--max-upload-mb` (10 GB default) **and** your proxy's limit. Browsers can upload
  multi-GB files, but a dropped connection means starting over; use `--local-dir` for big exports.
* Bonfire's import page accepts zips up to **500 MB**. If `bonfire_archive.zip` is bigger, Bonfire
  refuses it; split by using the CLI (`--only-with-media`, or several runs) or raise that limit on
  the server. The page doesn't split archives.
* Facebook "HTML" format exports are not supported; choose JSON.
* What's imported/skipped is the same as the CLI (see `../README.md`, "Known limitations").
