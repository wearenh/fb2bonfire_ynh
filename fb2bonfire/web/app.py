#!/usr/bin/env python3
"""fb2bonfire web: a small local web page around fb_to_bonfire.py.

It turns a Facebook "Download Your Information" export (JSON, one or more .zip parts)
into bonfire_archive.zip (+ an optional trial_archive.zip) that you then upload yourself
in Bonfire > Settings > Import > "Archive of another account (ZIP)".

It never signs in to, uploads to, or imports into Bonfire. Profile Check only makes
public https GETs: WebFinger for a handle, or the ActivityPub document for a pasted actor URL.

Python 3.9+ standard library only. Run:  python3 app.py   then open http://127.0.0.1:8765/
See README.md in this folder for hosting behind nginx/Apache/Caddy.
"""
from __future__ import annotations

import argparse
import base64
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
CONVERTER = (HERE.parent / "fb_to_bonfire.py").resolve()
sys.path.insert(0, str(CONVERTER.parent))
import fb_to_bonfire as conv  # noqa: E402

WEB_VERSION = "1.0.2"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
DOWNLOADABLE = {"bonfire_archive.zip", "trial_archive.zip", "report.json", "outbox.json"}
CHUNK = 1024 * 1024


class Settings:
    data_dir: Path
    max_upload: int
    local_dir: Path | None
    keep_hours: float
    password: str | None
    user: str


S = Settings()
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
RUN_LOCK = threading.Semaphore(1)  # one conversion at a time; others wait in line


def now() -> float:
    return time.time()


def new_id() -> str:
    return secrets.token_urlsafe(18)


def has_pillow() -> bool:
    return conv.have_pillow()


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


# --------------------------------------------------------------------------- safe unzip

def safe_extract(zpath: Path, dest: Path, job: dict) -> None:
    """Extract a zip without letting names escape dest (zip-slip), skipping symlinks."""
    dest = dest.resolve()
    with zipfile.ZipFile(zpath) as z:
        members = z.infolist()
        total = sum(m.file_size for m in members) or 1
        done = 0
        free = shutil.disk_usage(dest).free
        if total > free - 200 * 1024 * 1024:
            raise RuntimeError(f"Not enough disk space to unzip: needs about {total/1e9:.1f} GB, "
                               f"{free/1e9:.1f} GB free.")
        last = 0.0
        for m in members:
            name = m.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            if (m.external_attr >> 16) & 0o170000 == 0o120000:  # symlink
                continue
            target = (dest / name).resolve()
            if dest not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
            done += m.file_size
            if now() - last > 0.5:
                job["progress"] = f"Unzipping {zpath.name}: {100*done//total}%"
                last = now()


# --------------------------------------------------------------------------- report

def plain_report(rep: dict, exit_code: int) -> dict:
    """Turn report.json into short plain-language lines for the page."""
    out: dict = {"summary": [], "skipped": [], "problems": [], "notes": []}
    s = out["summary"]
    s.append(f"Read {rep.get('facebook_items', 0)} items from the Facebook export.")
    s.append(f"{rep.get('converted', 0)} became Bonfire posts; {rep.get('posts_with_media', 0)} of them have photos or videos.")
    att = rep.get("attachments") or {}
    if att:
        s.append("Attachments: " + ", ".join(f"{n} {'photo' if k == 'Image' else 'video' if k == 'Video' else k.lower()}"
                                             f"{'s' if n != 1 else ''}" for k, n in att.items()) + ".")
    dr = rep.get("date_range")
    if dr:
        s.append(f"Dates kept from Facebook: {dr[0][:10]} to {dr[1][:10]}.")
    if rep.get("order") == "oldest_first":
        s.append("The full archive lists posts oldest first, so the oldest are queued first. "
                 "Bonfire may import several posts at once, so they may not finish in that order. "
                 "Each post keeps its Facebook date.")
    s.append(f"Visibility: {'public (everyone)' if rep.get('visibility') == 'public' else 'private (only the importing profile; Bonfire 1.1+)'}.")
    yt = rep.get("youtube_links_rewritten") or 0
    if yt:
        s.append(f"{yt} YouTube link{'s' if yt != 1 else ''} rewritten to the full youtube.com/watch?v=… form so Bonfire shows the right preview.")
    z = rep.get("zip")
    if z:
        s.append(f"bonfire_archive.zip: {z.get('media_files', 0)} media files, {z.get('bytes', 0)/1e6:.1f} MB.")
        if z.get("bytes", 0) > 500_000_000:
            out["problems"].append("bonfire_archive.zip is over 500 MB, the most Bonfire's import page accepts by default. "
                                   "Raise that limit on the server, or split the import with the command-line tool.")
        ms = z.get("media_stats") or {}
        if ms.get("images_converted"):
            out["notes"].append(f"{ms['images_converted']} photo(s) were converted to JPEG or shrunk to fit Bonfire's image limit.")
        if ms.get("videos_converted"):
            out["notes"].append(f"{ms['videos_converted']} video(s) were re-encoded to fit Bonfire's video limit.")
        for p in z.get("media_problems") or []:
            out["problems"].append(f"Media {Path(p['url']).name}: {p['problem']}. The post is kept without that file.")
        for p in z.get("zip_issues") or []:
            out["problems"].append(f"Zip check: {p}")
    tm = rep.get("trial_media") or {}
    for p in tm.get("media_problems") or []:
        out["problems"].append(f"Trial media {Path(p['url']).name}: {p['problem']}")
    for p in rep.get("trial_zip_issues") or []:
        out["problems"].append(f"Trial zip check: {p}")
    for p in rep.get("shape_issues") or []:
        out["problems"].append(f"Post format: {p}")
    tp = rep.get("trial_posts") or []
    if tp:
        kinds = []
        for t in tp:
            m = t.get("media") or []
            kinds.append(f"{t['published'][:10]} ({', '.join(m).lower() if m else 'text'})")
        out["notes"].append(f"trial_archive.zip has {len(tp)} posts with their own ids "
                            f"(so importing the trial never blocks the real import): " + "; ".join(kinds) + ".")
    sk = rep.get("skipped_titles") or {}
    if sk:
        for title, n in sorted(sk.items(), key=lambda kv: -kv[1]):
            out["skipped"].append(f"{n} × “{title}” (nothing to post: no text, photo, video, link or place)")
    if exit_code not in (0, 1):
        out["problems"].append(f"The converter stopped with exit code {exit_code}.")
    return out


# --------------------------------------------------------------------------- jobs

def run_job(job_id: str) -> None:
    job = JOBS[job_id]
    jdir = Path(job["dir"])
    try:
        job["state"] = "waiting"
        job["progress"] = "Waiting for another conversion to finish…"
        with RUN_LOCK:
            job["state"] = "running"
            export = jdir / "export"
            export.mkdir(exist_ok=True)
            for zp in job["sources"]:
                safe_extract(Path(zp), export, job)
            job["progress"] = "Converting posts…"
            out = jdir / "out"
            cmd = [sys.executable, str(CONVERTER), "--facebook-export", str(export),
                   "--actor", job["actor"], "--visibility", job["visibility"], "--out", str(out),
                   "--image-max-mb", str(job["image_max_mb"]), "--video-max-mb", str(job["video_max_mb"]),
                   "--id-namespace", job["id_namespace"]]
            if job["trial"]:
                cmd += ["--trial", str(job["trial"])]
            env = dict(os.environ, TMPDIR=str(jdir), PYTHONUNBUFFERED="1")
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            assert proc.stdout
            for line in proc.stdout:
                line = line.rstrip().replace(str(jdir) + "/", "").replace(str(jdir), "")
                job["log"].append(line)
                if line.strip() and not line.startswith("  "):
                    job["progress"] = line.strip()
            code = proc.wait()
            job["exit_code"] = code
            shutil.rmtree(export, ignore_errors=True)  # the unzipped copy is not needed any more
            rep_path = out / "report.json"
            if not rep_path.exists():
                raise RuntimeError("The converter did not finish. See the log below.")
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
            if not rep.get("converted"):
                raise RuntimeError("No posts were found. Is this the JSON-format Facebook export with "
                                   "your_posts__check_ins__photos_and_videos_*.json in it?")
            job["report"] = plain_report(rep, code)
            job["files"] = [{"name": n, "bytes": (out / n).stat().st_size}
                            for n in ("bonfire_archive.zip", "trial_archive.zip", "report.json") if (out / n).exists()]
            job["state"] = "done"
            job["progress"] = "Done" + (" (with warnings)" if code else "")
    except Exception as exc:  # noqa: BLE001
        job["state"] = "error"
        job["error"] = str(exc)
        job["progress"] = "Failed"
    finally:
        job["finished"] = now()
        for zp in job.get("uploads_to_delete", []):
            Path(zp).unlink(missing_ok=True)


def cleanup_loop() -> None:
    while True:
        try:
            cutoff = now() - S.keep_hours * 3600
            for sub in ("jobs", "uploads"):
                for p in (S.data_dir / sub).iterdir():
                    if p.stat().st_mtime < cutoff:
                        jid = p.name.split(".")[0]
                        with JOBS_LOCK:
                            j = JOBS.get(jid)
                            if j and j["state"] in ("running", "waiting"):
                                continue
                            JOBS.pop(jid, None)
                        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(600)


def list_local_zips() -> list[dict]:
    if not S.local_dir:
        return []
    return [{"name": p.name, "bytes": p.stat().st_size}
            for p in sorted(S.local_dir.iterdir()) if p.is_file() and p.suffix.lower() == ".zip"]


# --------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "fb2bonfire-web/" + WEB_VERSION
    protocol_version = "HTTP/1.1"
    timeout = 7200  # multi-GB Facebook zips; nginx on YunoHost uses the same budget

    def route_path(self) -> str:
        """Map /prefix/api/... to /api/... so a reverse proxy that does not strip the
        location still reaches Check / convert. Page URL keeps its prefix."""
        path = urlparse(self.path).path
        i = path.find("/api/")
        return path[i:] if i >= 0 else path

    def log_message(self, fmt, *a):  # no query strings, no bodies, no handles in logs
        path = urlparse(self.path).path
        if "/api/job/" in path:
            path = path.split("/api/job/")[0] + "/api/job/…"  # job ids are download keys; keep them out of logs
        sys.stderr.write(f"{self.log_date_time_string()} {self.command} {path} {a[1] if len(a) > 1 else ''}\n")

    # -- helpers
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def fail(self, msg, code=400):
        self.send_json({"error": msg}, code)

    def read_json(self, limit=65536) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("request too large")
        data = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    def authed(self) -> bool:
        if not S.password:
            return True
        h = self.headers.get("Authorization") or ""
        if h.startswith("Basic "):
            try:
                u, _, p = base64.b64decode(h[6:]).decode().partition(":")
                if hmac.compare_digest(u, S.user) and hmac.compare_digest(p, S.password):
                    return True
            except Exception:  # noqa: BLE001
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="fb2bonfire"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    # -- routes
    def do_GET(self):
        if not self.authed():
            return
        path = self.route_path()
        page = urlparse(self.path).path
        last = page.rsplit("/", 1)[-1]
        if "/api/" not in page and (
                path in ("/", "/index.html") or page.endswith("/index.html")
                or page.endswith("/") or (last and "." not in last)):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/config":
            return self.send_json({"version": WEB_VERSION, "converter_version": conv.__version__,
                                   "max_upload_mb": S.max_upload // 1_000_000, "pillow": has_pillow(),
                                   "ffmpeg": has_ffmpeg(), "local_dir_enabled": bool(S.local_dir),
                                   "local_files": list_local_zips(), "keep_hours": S.keep_hours,
                                   "default_bonfire_url": os.environ.get("FB2BONFIRE_DEFAULT_URL") or ""})
        m = re.match(r"^/api/job/([^/]+)$", path)
        if m:
            job = JOBS.get(m.group(1))
            if not job:
                return self.fail("Unknown or expired job.", 404)
            return self.send_json({k: job.get(k) for k in ("state", "progress", "error", "report", "files", "exit_code")}
                                  | {"log": job["log"][-200:], "actor": job["actor"]})
        m = re.match(r"^/api/job/([^/]+)/file/([^/]+)$", path)
        if m:
            job = JOBS.get(m.group(1))
            name = m.group(2)
            if not job or job.get("state") != "done" or name not in DOWNLOADABLE:
                return self.fail("Not found.", 404)
            fp = Path(job["dir"]) / "out" / name
            if not fp.is_file():
                return self.fail("Not found.", 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip" if name.endswith(".zip") else "application/json")
            self.send_header("Content-Length", str(fp.stat().st_size))
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(fp, "rb") as f:
                shutil.copyfileobj(f, self.wfile, CHUNK)
            return
        self.fail("Not found.", 404)

    def do_POST(self):
        if not self.authed():
            return
        path = self.route_path()
        try:
            if path == "/api/upload":
                return self.upload()
            if path == "/api/lookup":
                data = self.read_json()
                actor = str(data.get("actor") or "").strip()
                if actor:
                    return self.send_json(conv.actor_lookup(actor))
                return self.send_json(conv.webfinger_lookup(str(data.get("handle") or "")))
            if path == "/api/convert":
                return self.convert(self.read_json())
            m = re.match(r"^/api/job/([^/]+)/delete$", path)
            if m:
                with JOBS_LOCK:
                    job = JOBS.get(m.group(1))
                    if not job or job["state"] in ("running", "waiting"):
                        return self.fail("Nothing to delete (or still running).", 409)
                    JOBS.pop(m.group(1), None)
                shutil.rmtree(job["dir"], ignore_errors=True)
                return self.send_json({"ok": True})
        except (ValueError, json.JSONDecodeError) as exc:
            return self.fail(f"Bad request: {exc}")
        self.fail("Not found.", 404)

    def upload(self):
        n = self.headers.get("Content-Length")
        if not n:
            return self.fail("Upload needs a Content-Length.", 411)
        n = int(n)
        if n > S.max_upload:
            return self.fail(f"File is larger than this server allows ({S.max_upload//1_000_000} MB). "
                             "Copy it to the server folder instead, or start the app with a bigger --max-upload-mb.", 413)
        free = shutil.disk_usage(S.data_dir).free
        if n * 3 > free:
            return self.fail(f"Not enough disk space: an export of {n/1e9:.1f} GB needs about {3*n/1e9:.1f} GB free "
                             f"(upload + unzipped copy + result), only {free/1e9:.1f} GB free.", 507)
        uid = new_id()
        dst = S.data_dir / "uploads" / f"{uid}.zip"
        left = n
        with open(dst, "wb") as f:
            while left > 0:
                chunk = self.rfile.read(min(CHUNK, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            dst.unlink(missing_ok=True)
            return self.fail("Upload was interrupted.")
        if not zipfile.is_zipfile(dst):
            dst.unlink(missing_ok=True)
            return self.fail("That file is not a .zip. Choose the zip Facebook gave you (JSON format).")
        return self.send_json({"upload_id": uid, "bytes": n})

    def convert(self, d: dict):
        sources, to_delete = [], []
        for uid in d.get("upload_ids") or []:
            if not ID_RE.match(str(uid)) or not (S.data_dir / "uploads" / f"{uid}.zip").is_file():
                return self.fail("An uploaded file has expired. Choose it again.")
            sources.append(str(S.data_dir / "uploads" / f"{uid}.zip"))
            to_delete.append(sources[-1])
        for name in d.get("local_files") or []:
            if not S.local_dir:
                return self.fail("Server folder is not enabled.")
            p = (S.local_dir / str(name)).resolve()
            if p.parent != S.local_dir or not p.is_file() or p.suffix.lower() != ".zip":
                return self.fail(f"Not a zip in the server folder: {name}")
            sources.append(str(p))
        if not sources:
            return self.fail("Choose the Facebook export zip first.")

        actor = conv.force_https_url(str(d.get("actor") or "").strip())
        handle = str(d.get("handle") or "").strip()
        if not actor:
            if not handle:
                return self.fail("Enter the Bonfire handle (name@host) of the NEW profile, or its actor URL.")
            res = conv.webfinger_lookup(handle)
            if not res["ok"]:
                return self.fail(res["message"])
            actor = res["actor"]
        u = urlparse(actor)
        if u.scheme != "https" or not u.netloc or not u.path.strip("/"):
            return self.fail("The actor URL must be an https URL like https://your.host/pub/person/01ABC…")
        vis = d.get("visibility") if d.get("visibility") in ("public", "private") else "public"
        trial = 3 if d.get("trial", True) else 0
        ns = str(d.get("id_namespace") or "fb").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", ns):
            return self.fail("Id namespace: letters, digits, - _ . only.")

        def num(key, default):
            try:
                v = float(d.get(key) or default)
                return v if 0.1 <= v <= 10000 else default
            except (TypeError, ValueError):
                return default

        jid = new_id()
        jdir = S.data_dir / "jobs" / jid
        jdir.mkdir(parents=True)
        job = {"id": jid, "dir": str(jdir), "state": "queued", "progress": "Starting…", "log": [],
               "actor": actor, "visibility": vis, "trial": trial, "id_namespace": ns,
               "image_max_mb": num("image_max_mb", 5), "video_max_mb": num("video_max_mb", 20),
               "sources": sources, "uploads_to_delete": to_delete, "created": now()}
        with JOBS_LOCK:
            JOBS[jid] = job
        threading.Thread(target=run_job, args=(jid,), daemon=True).start()
        return self.send_json({"job_id": jid, "actor": actor})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Small web page: Facebook export zip -> Bonfire import zip.")
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default %(default)s; keep it local behind a proxy)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data-dir", type=Path, default=Path(os.environ.get("FB2BONFIRE_DATA", HERE / "data")),
                    help="where uploads and results are kept (default ./data). Needs ~3x the export size free.")
    ap.add_argument("--max-upload-mb", type=int, default=int(os.environ.get("FB2BONFIRE_MAX_UPLOAD_MB", 10000)),
                    help="largest upload accepted, in MB (default %(default)s)")
    ap.add_argument("--local-dir", type=Path, default=os.environ.get("FB2BONFIRE_LOCAL_DIR"),
                    help="optional server folder whose .zip files the page can use without uploading")
    ap.add_argument("--keep-hours", type=float, default=24, help="delete uploads and results after this many hours (default %(default)s)")
    a = ap.parse_args(argv)
    S.data_dir = a.data_dir.resolve()
    for sub in ("uploads", "jobs"):
        (S.data_dir / sub).mkdir(parents=True, exist_ok=True)
    S.max_upload = a.max_upload_mb * 1_000_000
    S.local_dir = a.local_dir.resolve() if a.local_dir else None
    if S.local_dir and not S.local_dir.is_dir():
        ap.error(f"--local-dir {S.local_dir} is not a folder")
    S.keep_hours = a.keep_hours
    S.password = os.environ.get("FB2BONFIRE_PASSWORD") or None
    S.user = os.environ.get("FB2BONFIRE_USER", "fb2bonfire")
    threading.Thread(target=cleanup_loop, daemon=True).start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"fb2bonfire web {WEB_VERSION} (converter {conv.__version__}) on http://{a.host}:{a.port}/  "
          f"data: {S.data_dir}" + ("  password: on" if S.password else "") +
          (f"  server folder: {S.local_dir}" if S.local_dir else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
