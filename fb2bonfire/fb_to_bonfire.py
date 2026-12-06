#!/usr/bin/env python3
"""fb_to_bonfire.py: turn a Facebook "Download Your Information" posts export into
files Bonfire can import into one Bonfire profile.

Outputs (in --out, default ./bonfire-import):
  outbox.json             Posts only, no media. For Bonfire 1.0.x and later:
                          Settings > Import > "Posts/creations in outbox (JSON)".
  bonfire_archive.zip     outbox.json + the media files. For Bonfire 1.1 and later:
                          Settings > Import > "Archive of another account (ZIP)".
  trial_outbox.json /     Optional (--trial N): a few posts to test first.
  trial_archive.zip
  report.json             Counts, skipped posts, media problems.

Quick start:
  python3 fb_to_bonfire.py --posts your_posts__check_ins__photos_and_videos_1.json \\
      --media-dir posts --handle you@your.bonfire.host --trial 3

  # or, with the actor URL directly (no network):
  python3 fb_to_bonfire.py --posts ... --actor https://your.host/pub/person/01ABC...

  # or point at the unzipped Facebook export folder (or its .zip) and let it find both:
  python3 fb_to_bonfire.py --facebook-export ~/facebook-yourname-2026 --handle you@host

Why the JSON looks the way it does (proven on Bonfire 1.0.7, see README.md):
  * every item is a Create wrapping a Note, to: [as:Public], cc: [], indexable: true,
    with a public interactionPolicy;
  * object/activity ids are on a non-local origin (default https://facebook-import.invalid):
    ids on your own Bonfire host fail ("Failed to insert embedded object");
  * actor / attributedTo is the importing profile's ActivityPub URL;
  * published keeps the original Facebook date.
Ids are deterministic: the same post + the same --id-namespace gives the same ids, so
re-running and re-importing the same file does not create duplicates. Change
--id-namespace to get fresh ids (needed to re-import posts that are already on the
profile, because Bonfire skips objects it already has, and then does not attach media).

2.2.0: YouTube short/mobile/embed links in post text become https://www.youtube.com/watch?v=ID
(Bonfire previews youtu.be links as "youtu.be/undefined"). Ids are unaffected.

2.3.0: the full outbox and bonfire_archive.zip list posts oldest first (by the
published date, which is the Facebook backdated date when the export has one,
otherwise the post timestamp). Posts that share a timestamp stay in Facebook's
order. The trial sample is still the newest posts, listed newest first.
Bonfire queues one import job per orderedItems entry, in that order, but its
import queue runs several jobs at once, so finish order is not guaranteed.
The published date on each post is.

The script never copies place addresses or coordinates (they can hold postal codes),
only place names. It does not upload anything; only --handle makes one WebFinger request.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

__version__ = "2.3.0"

PUBLIC = "https://www.w3.org/ns/activitystreams#Public"
# Reserved TLD; the importer never fetches these IDs (already_fetched: true).
# Do not use the local instance host — see the module docstring.
DEFAULT_ID_ORIGIN = "https://facebook-import.invalid"
ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
URL_RE = re.compile(r"""(?P<url>https?://[^\s<>"'\)\]]+)""", re.IGNORECASE)
# Facebook mention markup that sometimes appears in media descriptions
FB_MENTION_RE = re.compile(r"@\[\d+:\d+:([^\]]+)\]")
HASHTAG_RE = re.compile(r"(?<!\w)#([A-Za-z][A-Za-z0-9_]{1,99})")

# Media types by file extension
MEDIA_TYPES = {
    "jpg": ("Image", "image/jpeg"),
    "jpeg": ("Image", "image/jpeg"),
    "png": ("Image", "image/png"),
    "gif": ("Image", "image/gif"),
    "webp": ("Image", "image/webp"),
    "avif": ("Image", "image/avif"),
    "heic": ("Image", "image/heic"),
    "mp4": ("Video", "video/mp4"),
    "mov": ("Video", "video/quicktime"),
    "webm": ("Video", "video/webm"),
    "m4v": ("Video", "video/mp4"),
}


def fix_mojibake(value: Any) -> Any:
    """Facebook exports often store UTF-8 bytes as Latin-1 (mojibake)."""
    if not isinstance(value, str):
        return value
    try:
        return value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def generate_ulid(dt: datetime) -> str:
    """Crockford-base32 ULID, timestamped so object IDs sort by published date."""
    ts_ms = int(dt.timestamp() * 1000)
    ts_ms = max(0, min(ts_ms, 0xFFFFFFFFFFFF))
    rand = int.from_bytes(os.urandom(10), "big")
    val = (ts_ms << 80) | rand
    chars = []
    for _ in range(26):
        chars.append(ULID_ALPHABET[val & 31])
        val >>= 5
    return "".join(reversed(chars))


def iso_utc(dt: datetime) -> str:
    """ISO-8601 UTC with millisecond precision, matching Bonfire's Create posts."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def from_unix(ts: int | float) -> datetime:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc)


def first_post_text(item: dict) -> str:
    parts = []
    for entry in item.get("data") or []:
        if isinstance(entry, dict):
            text = (entry.get("post") or "").strip()
            if text:
                parts.append(fix_mojibake(text))
    return "\n".join(parts).strip()


def backdated_or_timestamp(item: dict) -> datetime:
    for entry in item.get("data") or []:
        if isinstance(entry, dict) and entry.get("backdated_timestamp"):
            return from_unix(entry["backdated_timestamp"])
    return from_unix(item["timestamp"])


def iter_attachment_data(item: dict):
    for attachment in item.get("attachments") or []:
        if not isinstance(attachment, dict):
            continue
        for entry in attachment.get("data") or []:
            if isinstance(entry, dict):
                yield entry


def collect_urls(item: dict) -> list[str]:
    urls = []
    seen = set()
    for entry in iter_attachment_data(item):
        ctx = entry.get("external_context") or {}
        url = ctx.get("url") if isinstance(ctx, dict) else None
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def collect_places(item: dict) -> list[str]:
    """Place names only — never addresses or coordinates (addresses can hold postal codes)."""
    names = []
    seen = set()
    for entry in iter_attachment_data(item):
        place = entry.get("place")
        if isinstance(place, dict):
            name = fix_mojibake((place.get("name") or "").strip())
            if name and name not in seen:
                seen.add(name)
                names.append(name)
        life = entry.get("life_event")
        if isinstance(life, dict):
            inner = life.get("place")
            if isinstance(inner, dict):
                name = fix_mojibake((inner.get("name") or "").strip())
                if name and name not in seen:
                    seen.add(name)
                    names.append(name)
    return names


def collect_media(item: dict) -> list[dict]:
    media = []
    for entry in iter_attachment_data(item):
        m = entry.get("media")
        if isinstance(m, dict) and m.get("uri"):
            media.append(m)
    return media


def clean_fb_text(text: str) -> str:
    text = fix_mojibake(text)
    text = FB_MENTION_RE.sub(r"\1", text)
    return text.strip()


def collect_extra_texts(item: dict) -> list[str]:
    """Attachment captions, life events, events, group names — not the main post body."""
    extras = []
    for entry in iter_attachment_data(item):
        if entry.get("text"):
            extras.append(clean_fb_text(entry["text"]))
        if entry.get("name") and not isinstance(entry.get("name"), dict):
            extras.append(clean_fb_text(str(entry["name"])))
        ev = entry.get("event")
        if isinstance(ev, dict) and ev.get("name"):
            extras.append(clean_fb_text(ev["name"]))
        life = entry.get("life_event")
        if isinstance(life, dict) and life.get("title"):
            extras.append(clean_fb_text(life["title"]))
    return [t for t in extras if t]


def collect_tag_names(item: dict) -> list[str]:
    names = []
    for tag in item.get("tags") or []:
        if isinstance(tag, dict) and tag.get("name"):
            names.append(fix_mojibake(tag["name"]).strip())
    return [n for n in names if n]


def media_attachments(media_items: list[dict]) -> list[dict]:
    """ActivityStreams attachments. url is the relative path inside the FB zip."""
    out = []
    for m in media_items:
        uri = m["uri"]
        ext = uri.rsplit(".", 1)[-1].lower() if "." in uri else ""
        typ, mime = MEDIA_TYPES.get(ext, ("Document", "application/octet-stream"))
        # Leading slash, as Mastodon archives do — Bonfire's staged_attachment_path
        # trims it when looking up files in a zip.
        url = uri if uri.startswith("/") else "/" + uri
        out.append(
            {
                "mediaType": mime,
                "name": None,
                "type": typ,
                "url": url,
            }
        )
    return out


# --- YouTube links (2.2.0) ----------------------------------------------------
# Bonfire's link preview turns https://youtu.be/ID into "youtu.be/undefined", while
# https://www.youtube.com/watch?v=ID gets the right card. Short/mobile/embed/shorts forms
# are rewritten to the full watch URL. Only the post text changes: ids come from the raw
# Facebook item (item_fingerprint), so no id changes.
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_KEEP_PARAMS = ("t", "start", "list", "index")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
YOUTUBE_STATS: Counter = Counter()  # links rewritten while building post text


def normalize_youtube_url(url: str) -> str:
    """youtu.be/ID, youtube.com/shorts|embed|live|v/ID, m./http watch -> https://www.youtube.com/watch?v=ID.

    Keeps only t/start/list/index (drops feature=share, si=..., etc.). An URL that is
    already https://www.youtube.com/watch?... is returned unchanged. Anything not
    recognised (channels, attribution links, odd ids) is returned unchanged."""
    try:
        u = urlparse(url)
    except ValueError:
        return url
    host = (u.hostname or "").lower()
    if u.scheme.lower() not in ("http", "https") or u.username or u.password or u.port:
        return url
    vid = None
    path = u.path or ""
    if host in ("youtu.be", "www.youtu.be"):
        vid = path.strip("/").split("/")[0] if path.strip("/") else None
    elif host in YOUTUBE_HOSTS or host == "www.youtube-nocookie.com" or host == "youtube-nocookie.com":
        if path.rstrip("/") == "/watch":
            if url.startswith("https://www.youtube.com/watch?"):
                return url
            vid = (urllib.parse.parse_qs(u.query).get("v") or [None])[0]
        else:
            m = re.match(r"^/(shorts|embed|live|v)/([^/?#]+)/?$", path)
            if m:
                vid = m.group(2)
    if not vid or not YOUTUBE_ID_RE.match(vid):
        return url
    keep = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=False)
            if k in YOUTUBE_KEEP_PARAMS]
    out = "https://www.youtube.com/watch?" + urllib.parse.urlencode([("v", vid)] + keep)
    if u.fragment and re.match(r"^t=\w+$", u.fragment):
        out += "#" + u.fragment
    return out


def rewrite_youtube_in_text(text: str) -> str:
    """Rewrite every YouTube short/mobile/embed URL found in plain text or markdown."""
    def sub(m: "re.Match[str]") -> str:
        raw = m.group("url")
        url = raw.rstrip(".,;:!?")
        return normalize_youtube_url(url) + raw[len(url):]
    return URL_RE.sub(sub, text)



def linkify_plain(text: str) -> tuple[str, str]:
    """Return (html_inner, markdown) for one line, with URLs linked and the rest escaped."""
    html_parts = []
    md_parts = []
    pos = 0
    for match in URL_RE.finditer(text):
        pre = text[pos : match.start()]
        url = match.group("url").rstrip(".,;:!?")
        # If we stripped trailing punctuation, leave it in the following chunk
        consumed = match.group("url")
        trailing = consumed[len(url) :]
        new_url = normalize_youtube_url(url)  # 2.2.0: youtu.be/... -> youtube.com/watch?v=...
        if new_url != url:
            YOUTUBE_STATS["rewritten"] += 1
            url = new_url
        html_parts.append(html.escape(pre))
        md_parts.append(pre)
        html_parts.append(f'<a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>')
        md_parts.append(f"[{url}]({url})")
        if trailing:
            html_parts.append(html.escape(trailing))
            md_parts.append(trailing)
        pos = match.end()
    rest = text[pos:]
    html_parts.append(html.escape(rest))
    md_parts.append(rest)
    return "".join(html_parts), "".join(md_parts)


def text_to_html_and_markdown(text: str) -> tuple[str, str]:
    paragraphs = text.split("\n\n")
    html_ps = []
    md_ps = []
    for para in paragraphs:
        lines = para.split("\n")
        html_lines = []
        md_lines = []
        for line in lines:
            h, m = linkify_plain(line)
            html_lines.append(h)
            md_lines.append(m)
        html_ps.append("<p>" + "<br>\n".join(html_lines) + "</p>")
        # Bonfire sample uses markdown with "\\\n" for hard breaks inside a paragraph
        md_ps.append("\\\n".join(md_lines) if len(md_lines) > 1 else md_lines[0])
    html_out = "\n".join(html_ps)
    md_out = "\n\n".join(md_ps)
    if md_out and not md_out.endswith("\n"):
        md_out += "\n"
    return html_out, md_out


def build_body(item: dict) -> tuple[str, list[dict], dict]:
    """Assemble the post body and attachments. Returns (text, attachments, stats)."""
    chunks: list[str] = []
    post = first_post_text(item)
    if post:
        chunks.append(post)

    extras = collect_extra_texts(item)
    media = collect_media(item)
    # If there is no post text, use a media description that isn't already included
    if not post:
        for m in media:
            desc = clean_fb_text(m.get("description") or "")
            if desc and desc not in chunks:
                chunks.append(desc)
                break

    for extra in extras:
        if extra and extra not in chunks and extra != post:
            # Skip attachment text that merely restates the auto title
            chunks.append(extra)

    urls = collect_urls(item)
    body_so_far = "\n".join(chunks)
    for url in urls:
        if url not in body_so_far:
            chunks.append(url)
            body_so_far = "\n".join(chunks)

    places = collect_places(item)
    for name in places:
        line = f"At {name}"
        if name not in body_so_far and line not in body_so_far:
            chunks.append(line)

    tags = collect_tag_names(item)
    if tags:
        line = "With " + ", ".join(tags)
        chunks.append(line)

    text = "\n\n".join(chunk.strip() for chunk in chunks if chunk and chunk.strip())
    attachments = media_attachments(media)
    stats = {
        "has_post": bool(post),
        "n_media": len(media),
        "n_urls": len(urls),
        "n_places": len(places),
        "n_tags": len(tags),
        "n_extras": len(extras),
    }
    return text, attachments, stats


def is_empty(text: str, attachments: list, stats: dict) -> bool:
    return not text and not attachments and not stats["n_urls"] and not stats["n_places"] and not stats["n_extras"]


def audience(visibility: str, actor: str) -> tuple[list[str], list[str], bool]:
    """Return (to, cc, indexable).

    "local" (everyone on this Bonfire instance) cannot be expressed in a way
    the outbox importer honors. Bonfire's Local preset grants the built-in
    "Local users" circle (id 3SERSFR0MY0VR10CA11NSTANCE), which has no
    ActivityPub actor URL. The importer only treats as:Public as public, a
    followers collection as followers-only, and empty to/cc as visible only
    to the person importing. Empty to/cc is rejected by 1.0.7 BoundariesMRF
    on incoming (remote) insert, so on 1.0.7 use followers instead.
    interactionPolicy is omitted for non-public audiences so Posts.ap_receive_activity
    does not mis-route the post as a Message.
    """
    if visibility in ("private", "local"):
        return [], [], False
    if visibility == "followers":
        return [f"{actor}/followers"], [], False
    return [PUBLIC], [], True


def default_interaction_policy(actor: str) -> dict:
    return {
        "canAnnounce": {"automaticApproval": [PUBLIC]},
        "canLike": {"automaticApproval": [PUBLIC]},
        "canQuote": {
            "automaticApproval": [actor],
            "manualApproval": [PUBLIC],
        },
        "canReply": {"automaticApproval": [PUBLIC]},
    }




# ---------------------------------------------------------------------------
# v2 additions
# ---------------------------------------------------------------------------

# The @context of Bonfire's own export (copied from a Bonfire 1.0.7 outbox.json).
DEFAULT_CONTEXT = [
    "https://www.w3.org/ns/activitystreams",
    {
        "@language": "en",
        "Hashtag": "as:Hashtag",
        "KeyPackage": "https://purl.archive.org/socialweb/mls#KeyPackage",
        "ValueFlows": "https://w3id.org/valueflows#",
        "_misskey_quote": "https://misskey-hub.net/ns/#_misskey_quote",
        "mlsSignature": "https://purl.archive.org/socialweb/mls#Signature",
        "mlsSignerKeyId": "https://purl.archive.org/socialweb/mls#SignerKeyId",
        "om2": "http://www.ontology-of-units-of-measure.org/resource/om-2/",
        "quote": {"@id": "https://w3id.org/fep/044f#quote", "@type": "@id"},
        "quoteAuthorization": {"@id": "https://w3id.org/fep/044f#quoteAuthorization", "@type": "@id"},
        "sensitive": "as:sensitive",
    },
]

# Bonfire 1.1 (bonfire_files MimeTypes.image_media) accepts png, apng, jpeg, gif, svg, webp.
# Anything else (avif, heic) is refused with file_type_not_allowed, so it is converted.
BONFIRE_IMAGE_TYPES = {"image/png", "image/apng", "image/jpeg", "image/gif", "image/svg+xml", "image/webp"}
BONFIRE_VIDEO_TYPES = {
    "video/mp4", "video/mpeg", "video/ogg", "video/x-matroska", "video/webm",
    "video/3gpp", "video/3gpp2", "video/x-msvideo", "video/quicktime",
}
# The names Bonfire's archive reader treats specially (Source.Archive @known / profile media).
RESERVED_ZIP_NAMES = {
    "outbox.json", "actor.json", "following.csv", "requests.csv", "ghosted.csv", "silenced.csv",
    "bookmarks.csv", "likes.csv", "boosts.csv", "blocked.csv", "circles.csv", "likes.json",
    "bookmarks.json", "followers.csv", "posts.csv", "messages.csv", "keys.asc",
}


def log(msg: str = "") -> None:
    print(msg, file=sys.stderr)


def deterministic_ulid(dt: datetime, key: str) -> str:
    """ULID whose time part is the post date and whose 80 'random' bits come from a hash."""
    ts_ms = max(0, min(int(dt.timestamp() * 1000), 0xFFFFFFFFFFFF))
    rand = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:10], "big")
    val = (ts_ms << 80) | rand
    chars = []
    for _ in range(26):
        chars.append(ULID_ALPHABET[val & 31])
        val >>= 5
    return "".join(reversed(chars))


def item_fingerprint(item: dict) -> str:
    """Stable identity of one Facebook post: its timestamp and its raw content."""
    return json.dumps(
        {k: item.get(k) for k in ("timestamp", "title", "data", "attachments", "tags")},
        sort_keys=True, ensure_ascii=True,
    )


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Profile checks always stay on https (plain http to the Bonfire host does not work)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlparse(newurl).scheme != "https":
            raise urllib.error.URLError(f"refusing non-https redirect to {urllib.parse.urlparse(newurl).scheme}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTPS_OPENER = urllib.request.build_opener(_HttpsOnlyRedirect)


def force_https_url(url: str) -> str:
    """Rewrite http:// to https://. Empty / other schemes unchanged."""
    u = urllib.parse.urlparse((url or "").strip())
    if u.scheme == "http" and u.netloc:
        return urllib.parse.urlunparse(("https", u.netloc, u.path, u.params, u.query, u.fragment))
    return (url or "").strip()


def webfinger_lookup(handle: str, timeout: int = 20) -> dict:
    """One public WebFinger GET for name@host, always over https. Returns
    {"ok": bool, "actor": url|None, "status": "found"|"not_found"|"bad_handle"|"error", "message": str}."""
    handle = (handle or "").strip().lstrip("@")
    m = re.fullmatch(r"([A-Za-z0-9_.\-]+)@([A-Za-z0-9.\-]+\.[A-Za-z]{2,}|localhost)(:\d+)?", handle)
    if not m:
        return {"ok": False, "actor": None, "status": "bad_handle",
                "message": f"The handle must look like name@host (for example you@b.example.org), got {handle!r}."}
    host = m.group(2) + (m.group(3) or "")
    url = f"https://{host}/.well-known/webfinger?resource=" + urllib.parse.quote(f"acct:{m.group(1)}@{m.group(2)}")
    req = urllib.request.Request(url, headers={"Accept": "application/jrd+json, application/json",
                                               "User-Agent": f"fb_to_bonfire/{__version__}"})
    try:
        with _HTTPS_OPENER.open(req, timeout=timeout) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return {"ok": False, "actor": None, "status": "not_found",
                    "message": f"{handle} does not exist on {host} (WebFinger answered {exc.code}). "
                               "Create the profile in Bonfire first, then convert."}
        return {"ok": False, "actor": None, "status": "error",
                "message": f"WebFinger lookup for {handle} failed: HTTP {exc.code}. Try again, or give the actor URL."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "actor": None, "status": "error",
                "message": f"WebFinger lookup for {handle} failed: {exc}. Try again, or give the actor URL."}
    for link in (data.get("links") or []) if isinstance(data, dict) else []:
        if link.get("rel") == "self" and "activity+json" in (link.get("type") or "") and link.get("href"):
            return {"ok": True, "actor": force_https_url(link["href"]), "status": "found",
                    "message": f"Found {handle}."}
    return {"ok": False, "actor": None, "status": "not_found",
            "message": f"{host} answered, but has no ActivityPub profile for {handle}. Create the profile first."}


def actor_lookup(url: str, timeout: int = 20) -> dict:
    """GET an actor / profile URL over https (http:// is rewritten to https://).
    Accepts the ActivityPub actor URL, or a profile page like https://host/@name.
    Returns {"ok", "actor", "status", "message", optional "preferredUsername", "name"}."""
    raw = (url or "").strip()
    https_url = force_https_url(raw)
    u = urllib.parse.urlparse(https_url)
    if u.scheme != "https" or not u.netloc or not u.path.strip("/"):
        return {"ok": False, "actor": None, "status": "bad_actor",
                "message": "The actor URL must be an https URL like https://your.host/pub/person/01ABC… "
                           "or https://your.host/@name."}
    req = urllib.request.Request(https_url, headers={
        "Accept": "application/activity+json, application/ld+json; profile=\"https://www.w3.org/ns/activitystreams\", application/json",
        "User-Agent": f"fb_to_bonfire/{__version__}"})
    try:
        with _HTTPS_OPENER.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            body = resp.read()
            final = resp.geturl()
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return {"ok": False, "actor": None, "status": "not_found",
                    "message": f"No profile at that URL (https check answered {exc.code}). "
                               "Create the profile in Bonfire first, then convert."}
        return {"ok": False, "actor": None, "status": "error",
                "message": f"Actor URL check failed over https: HTTP {exc.code}."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "actor": None, "status": "error",
                "message": f"Actor URL check failed over https: {exc}."}
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return {"ok": False, "actor": None, "status": "error",
                "message": "That URL did not return an ActivityPub profile (got a web page or non-JSON). "
                           "Paste the profile’s actor URL (https://host/pub/person/…), or use the handle Check."}
    if not isinstance(data, dict):
        return {"ok": False, "actor": None, "status": "error",
                "message": "That URL did not return an ActivityPub profile object."}
    types = data.get("type")
    types = [types] if isinstance(types, str) else list(types or [])
    actor = force_https_url(str(data.get("id") or final or https_url))
    au = urllib.parse.urlparse(actor)
    if au.scheme != "https" or not au.netloc:
        return {"ok": False, "actor": None, "status": "error",
                "message": "The profile document did not include a valid https actor id."}
    if not any(t in ("Person", "Service", "Application", "Group", "Organization") for t in types):
        return {"ok": False, "actor": actor, "status": "not_found",
                "message": f"https check reached {actor}, but it is not a profile (type {types or 'unknown'})."}
    pref = data.get("preferredUsername")
    name = data.get("name") if isinstance(data.get("name"), str) else None
    who = pref or name or actor
    extra = f" ({name})" if name and pref and name != pref else ""
    return {"ok": True, "actor": actor, "status": "found",
            "preferredUsername": pref, "name": name,
            "message": f"Found {who}{extra}. Posts will be credited to {actor}."}


def resolve_actor(handle: str) -> str:
    """user@host -> ActivityPub actor URL, via WebFinger (one GET)."""
    res = webfinger_lookup(handle)
    if not res["ok"]:
        raise SystemExit(res["message"] + "\nPass --actor instead if you know the URL.")
    return res["actor"]


def find_in_export(root: Path) -> tuple[list[Path], Path | None]:
    """In an unzipped Facebook export, find the posts JSON files and the folder media URIs start from."""
    posts = sorted(root.rglob("your_posts__check_ins__photos_and_videos_*.json"))
    if not posts:
        posts = sorted(p for p in root.rglob("your_posts*.json"))
    media_root = None
    for cand in root.rglob("your_facebook_activity"):
        if cand.is_dir():
            media_root = cand.parent
            break
    return posts, media_root or root


class MediaResolver:
    """Finds a Facebook media URI (your_facebook_activity/posts/media/...) on disk.

    --media-dir may be the export root, the your_facebook_activity folder, the posts folder,
    or the media folder: the longest URI suffix that exists under it wins.
    """

    def __init__(self, media_dirs: list[Path]):
        self.dirs = [d for d in media_dirs if d]

    def find(self, uri: str) -> Path | None:
        parts = [p for p in uri.replace("\\", "/").split("/") if p and p not in (".", "..")]
        for d in self.dirs:
            for i in range(len(parts)):
                cand = d.joinpath(*parts[i:])
                if cand.is_file():
                    return cand
        return None


def load_posts(paths: list[Path]) -> list[dict]:
    items: list[dict] = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            # some export variants wrap the list
            for v in data.values():
                if isinstance(v, list):
                    data = v
                    break
        if not isinstance(data, list):
            raise SystemExit(f"{p}: expected a JSON list of Facebook posts")
        items.extend(data)
    return items


def build_create(item: dict, *, actor: str, visibility: str, id_origin: str, id_key: str) -> dict | None:
    """The proven v1 Create/Note shape, with deterministic ids."""
    published_dt = backdated_or_timestamp(item)
    text, attachments, stats = build_body(item)
    if is_empty(text, attachments, stats):
        return None
    if not text:
        title = clean_fb_text(item.get("title") or "")
        if title:
            text = title
        else:
            n_img = sum(1 for a in attachments if a["type"] == "Image")
            n_vid = sum(1 for a in attachments if a["type"] == "Video")
            bits = []
            if n_img:
                bits.append(f"{n_img} photo" + ("s" if n_img != 1 else ""))
            if n_vid:
                bits.append(f"{n_vid} video" + ("s" if n_vid != 1 else ""))
            text = "Attached " + " and ".join(bits) if bits else "Imported Facebook post"

    content, markdown = text_to_html_and_markdown(text)
    if visibility == "private":
        to, cc, indexable = [], [], False
    else:
        to, cc, indexable = audience(visibility, actor)
    published = iso_utc(published_dt)
    object_id = f"{id_origin}/objects/{deterministic_ulid(published_dt, 'object|' + id_key)}"
    activity_id = f"{id_origin}/activities/{uuid.uuid5(uuid.NAMESPACE_URL, 'activity|' + id_key)}"
    note = {
        "attachment": attachments,
        "attributedTo": actor,
        "cc": list(cc),
        "content": content,
        "id": object_id,
        "indexable": indexable,
        "published": published,
        "sensitive": False,
        "source": {"content": markdown, "mediaType": "text/markdown"},
        "tag": [],
        "to": list(to),
        "type": "Note",
    }
    if indexable:
        note["interactionPolicy"] = default_interaction_policy(actor)
    return {
        "actor": actor,
        "cc": list(cc),
        "context": None,
        "id": activity_id,
        "object": note,
        "published": published,
        "to": list(to),
        "type": "Create",
    }


def make_outbox(items: list[dict], context: Any) -> dict:
    return {"@context": context, "id": "outbox.json", "type": "OrderedCollection", "orderedItems": items}


# --- media preparation for the 1.1 zip --------------------------------------

def have_pillow() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def convert_image(src: Path, dst: Path, max_bytes: int, max_side: int | None) -> tuple[bool, str]:
    """Re-encode to JPEG (for avif/heic, or images over the size limit). Needs Pillow."""
    try:
        from PIL import Image, ImageOps
        try:  # HEIC support is a separate plugin
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
    except ImportError:
        return False, "Pillow not installed (pip install pillow)"
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            side = max_side
            quality = 90
            for _ in range(12):
                work = im
                if side and max(work.size) > side:
                    work = work.copy()
                    work.thumbnail((side, side))
                buf = io.BytesIO()
                work.save(buf, "JPEG", quality=quality, optimize=True)
                if buf.tell() <= max_bytes:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(buf.getvalue())
                    return True, f"re-encoded as JPEG {buf.tell()} bytes"
                if quality > 70:
                    quality -= 10
                else:
                    side = int((side or max(im.size)) * 0.8)
        return False, "could not get under the size limit"
    except Exception as exc:  # noqa: BLE001
        return False, f"could not read image: {exc}"


def shrink_video(src: Path, dst: Path, max_bytes: int) -> tuple[bool, str]:
    """Re-encode a video under max_bytes with ffmpeg (H.264/AAC, 720p max)."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return False, "ffmpeg/ffprobe not installed"
    try:
        dur = float(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
            capture_output=True, text=True, check=True).stdout.strip())
    except Exception as exc:  # noqa: BLE001
        return False, f"ffprobe failed: {exc}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    budget_kbit = max_bytes * 8 / 1000 * 0.92 / max(dur, 1)
    for factor in (1.0, 0.8, 0.6, 0.45):
        v_kbit = max(int(budget_kbit * factor) - 96, 150)
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src),
               "-vf", "scale='min(1280,iw)':-2", "-c:v", "libx264", "-preset", "medium",
               "-b:v", f"{v_kbit}k", "-maxrate", f"{int(v_kbit*1.3)}k", "-bufsize", f"{v_kbit*2}k",
               "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(dst)]
        try:
            subprocess.run(cmd, check=True, capture_output=True)
        except subprocess.CalledProcessError as exc:
            return False, f"ffmpeg failed: {exc.stderr.decode(errors='replace')[-300:]}"
        if dst.stat().st_size <= max_bytes:
            return True, f"re-encoded to {dst.stat().st_size} bytes"
    return False, "could not get under the size limit"


def prepare_media(outbox_items: list[dict], resolver: MediaResolver, work: Path, args) -> tuple[dict, dict, list]:
    """For every attachment URL, decide the file that goes in the zip and its zip name.

    Returns (url -> (zip_name, file_path, media_type, kind)), stats, problems.
    Attachment urls keep Facebook's relative path with a leading slash, which Bonfire 1.1's
    staged_attachment_path/2 trims and looks up relative to the archive root.
    """
    plan: dict[str, tuple[str, Path, str, str]] = {}
    stats: Counter[str] = Counter()
    problems: list[dict] = []
    img_max = int(args.image_max_mb * 1_000_000)
    vid_max = int(args.video_max_mb * 1_000_000)
    used_names: set[str] = set()
    for act in outbox_items:
        for att in act["object"]["attachment"]:
            url = att["url"]
            if url in plan:
                continue
            rel = url.lstrip("/")
            src = resolver.find(rel)
            if src is None:
                problems.append({"url": url, "problem": "file not found in --media-dir"})
                stats["missing"] += 1
                continue
            mime = att["mediaType"]
            size = src.stat().st_size
            zip_name = rel
            kind = "copy"
            path = src
            if att["type"] == "Image" and (mime not in BONFIRE_IMAGE_TYPES or size > img_max):
                reason = "type not accepted by Bonfire" if mime not in BONFIRE_IMAGE_TYPES else "over image size limit"
                if args.no_convert:
                    problems.append({"url": url, "problem": f"{reason} ({mime}, {size} bytes); --no-convert set"})
                else:
                    dst_name = str(Path(rel).with_suffix(".jpg"))
                    dst = work / "converted" / dst_name
                    ok, note = convert_image(src, dst, img_max, None)
                    if ok:
                        zip_name, path, mime, kind = dst_name, dst, "image/jpeg", "converted"
                        stats["images_converted"] += 1
                    else:
                        problems.append({"url": url, "problem": f"{reason}; conversion failed: {note}"})
            elif att["type"] == "Video" and size > vid_max:
                if args.no_convert:
                    problems.append({"url": url, "problem": f"video {size} bytes over {args.video_max_mb} MB limit; --no-convert set"})
                else:
                    dst_name = str(Path(rel).with_suffix(".mp4"))
                    dst = work / "converted" / dst_name
                    log(f"  shrinking video {rel} ({size/1e6:.1f} MB)...")
                    ok, note = shrink_video(src, dst, vid_max)
                    if ok:
                        zip_name, path, mime, kind = dst_name, dst, "video/mp4", "converted"
                        stats["videos_converted"] += 1
                    else:
                        problems.append({"url": url, "problem": f"video over {args.video_max_mb} MB; {note}"})
            elif att["type"] == "Video" and mime not in BONFIRE_VIDEO_TYPES:
                problems.append({"url": url, "problem": f"video type {mime} not accepted by Bonfire"})
            if zip_name in used_names or zip_name in RESERVED_ZIP_NAMES or Path(zip_name).stem in ("avatar", "header") and "/" not in zip_name:
                zip_name = "media/" + zip_name
            used_names.add(zip_name)
            plan[url] = (zip_name, path, mime, kind)
            stats["files"] += 1
    return plan, dict(stats), problems


def rewrite_attachments(items: list[dict], plan: dict) -> list[dict]:
    out = json.loads(json.dumps(items))
    for act in out:
        new_atts = []
        for att in act["object"]["attachment"]:
            p = plan.get(att["url"])
            if p:
                zip_name, _path, mime, _kind = p
                att = {**att, "url": "/" + zip_name, "mediaType": mime}
            new_atts.append(att)
        act["object"]["attachment"] = new_atts
    return out


def write_zip(zip_path: Path, outbox: dict, plan: dict, items: list[dict]) -> int:
    """outbox.json at the root (Bonfire's archive_root/1 then uses ""), media at their relative paths."""
    needed = []
    seen = set()
    for act in items:
        for att in act["object"]["attachment"]:
            name = att["url"].lstrip("/")
            if name in seen:
                continue
            for zip_name, path, _m, _k in plan.values():
                if zip_name == name:
                    needed.append((zip_name, path))
                    seen.add(name)
                    break
    tmp = zip_path.with_suffix(".zip.part")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("outbox.json", json.dumps(outbox, ensure_ascii=False, indent=2) + "\n")
        for name, path in needed:
            # already-compressed media: store, don't deflate
            z.write(path, name, compress_type=zipfile.ZIP_STORED)
    tmp.replace(zip_path)
    return len(needed)


def check_zip(zip_path: Path) -> list[str]:
    """Re-check a zip the way Bonfire 1.1 Source.Archive + Import.staged_attachment_path read it."""
    issues = []
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if len(names) != len(set(names)):
            issues.append("duplicate entry names (Bonfire: 'This archive has the same file twice')")
        for n in names:
            if n.startswith("/") or ".." in Path(n).parts:
                issues.append(f"unsafe entry name {n}")
        if "outbox.json" not in names:
            issues.append("no outbox.json at the zip root")
            return issues
        outbox = json.loads(z.read("outbox.json"))
        nameset = set(names)
        for act in outbox.get("orderedItems") or []:
            for att in (act.get("object") or {}).get("attachment") or []:
                if att.get("type") == "Link":
                    continue
                u = urlparse(att.get("url") or "")
                rel = (u.path or "").lstrip("/")
                if u.netloc:
                    issues.append(f"attachment url has a host, expected a relative path: {att.get('url')}")
                if rel not in nameset:
                    issues.append(f"attachment {att.get('url')} has no file in the zip")
                mt = att.get("mediaType")
                if mt not in BONFIRE_IMAGE_TYPES | BONFIRE_VIDEO_TYPES:
                    issues.append(f"attachment {att.get('url')} mediaType {mt} not accepted by Bonfire uploaders")
    return issues


def validate_shape(outbox: dict) -> list[str]:
    """The proven 1.0.7 shape (same checks as v1's validate)."""
    issues = []
    if outbox.get("type") != "OrderedCollection" or outbox.get("id") != "outbox.json":
        issues.append("top level must be OrderedCollection with id outbox.json")
    for i, item in enumerate(outbox.get("orderedItems") or []):
        if set(item) != CREATE_ACTIVITY_KEYS:
            issues.append(f"item {i}: activity keys {sorted(item)}")
        obj = item.get("object") or {}
        req = NOTE_KEYS if obj.get("indexable") else NOTE_KEYS - {"interactionPolicy"}
        if not req <= set(obj) or not set(obj) <= NOTE_KEYS:
            issues.append(f"item {i}: note keys {sorted(obj)}")
        if item.get("type") != "Create" or obj.get("type") != "Note":
            issues.append(f"item {i}: not Create/Note")
        if obj.get("published") != item.get("published"):
            issues.append(f"item {i}: published mismatch")
        if obj.get("attributedTo") != item.get("actor"):
            issues.append(f"item {i}: attributedTo != actor")
        host = urlparse(item.get("actor") or "").netloc
        for key in (item.get("id"), obj.get("id")):
            if urlparse(key or "").netloc == host:
                issues.append(f"item {i}: id {key} is on the actor's host (fails on Bonfire 1.0.7)")
    return issues


CREATE_ACTIVITY_KEYS = {"actor", "cc", "context", "id", "object", "published", "to", "type"}
NOTE_KEYS = {"attachment", "attributedTo", "cc", "content", "id", "indexable", "interactionPolicy",
             "published", "sensitive", "source", "tag", "to", "type"}


def previous_keys(path: Path) -> set[tuple[str, str]]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    # 2.2.0 rewrites YouTube short links; normalise the old text the same way so it still matches
    return {(a["published"], rewrite_youtube_in_text(a["object"]["source"]["content"]))
            for a in data.get("orderedItems") or [] if isinstance(a, dict) and a.get("object")}


def pick_trial(items: list[dict], n: int) -> list[dict]:
    """The newest N posts, swapping in (when the export has them) one post with a photo and
    one with a video, so a trial exercises both of Bonfire 1.1's uploaders (ImageUploader and
    VideoUploader are picked per attachment by Bonfire.Files.ap_receive_local_attachment/3).

    Selection does not depend on the order of `items`. Since 2.3.0 the full archive is
    oldest-first; the trial stays a sample of the newest posts and is returned newest-first.
    """
    if not n or not items:
        return []
    newest_first = sorted(items, key=lambda a: a["published"], reverse=True)
    trial = newest_first[:n]

    def has(act: dict, kind: str) -> bool:
        return any(att["type"] == kind for att in act["object"]["attachment"])

    for kind in ("Image", "Video"):
        if any(has(a, kind) for a in trial):
            continue
        cand = next((a for a in newest_first if has(a, kind) and a not in trial), None)
        if not cand:
            continue
        # The trial list is newest-first here, so the end is the oldest of the
        # sample. Replace the oldest text-only post in the window (or the last
        # post, if every one has media). A one-post trial that already has media
        # is left as it is, below.
        idx = next((i for i in range(len(trial) - 1, -1, -1) if not trial[i]["object"]["attachment"]), len(trial) - 1)
        if n == 1 and trial[0]["object"]["attachment"]:
            break
        trial[idx] = cand
    trial.sort(key=lambda a: a["published"], reverse=True)
    return trial


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="fb_to_bonfire.py",
        description="Convert a Facebook posts export into Bonfire import files (outbox.json and a 1.1 media zip).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="See README.md for the import steps in Bonfire.",
    )
    src = ap.add_argument_group("input")
    src.add_argument("--posts", nargs="+", type=Path, help="Facebook your_posts__check_ins__photos_and_videos_*.json file(s)")
    src.add_argument("--media-dir", type=Path, action="append", default=[],
                     help="folder holding the media (export root, your_facebook_activity, or posts). Repeatable.")
    src.add_argument("--facebook-export", type=Path, help="unzipped Facebook export folder, or the export .zip: finds posts and media")
    who = ap.add_argument_group("target profile")
    who.add_argument("--actor", help="ActivityPub URL of the profile importing, e.g. https://host/pub/person/01ABC...")
    who.add_argument("--handle", help="name@host of the profile importing; the actor URL is looked up by WebFinger")
    out = ap.add_argument_group("output")
    out.add_argument("--out", type=Path, default=Path("bonfire-import"), help="output folder (default: %(default)s)")
    out.add_argument("--visibility", choices=("public", "private"), default="public",
                     help="public (proven on 1.0.7) or private: visible only to you, Bonfire 1.1+ only (default: %(default)s)")
    out.add_argument("--id-origin", default=DEFAULT_ID_ORIGIN, help="origin for object/activity ids (default: %(default)s); must not be your Bonfire host")
    out.add_argument("--id-namespace", default="fb", help="changes every generated id; use a new value to re-import posts already on the profile (default: %(default)s)")
    out.add_argument("--trial", type=int, default=0, metavar="N", help="also write trial_outbox.json / trial_archive.zip with N posts")
    out.add_argument("--trial-namespace", default=None, metavar="NAME",
                     help="id namespace for the trial posts (default: <--id-namespace>-trial), so a trial never uses up the real ids")
    out.add_argument("--trial-only", action="store_true", help="write only the trial files (and report.json), not the full outbox/zip")
    out.add_argument("--no-zip", action="store_true", help="only write outbox.json (Bonfire 1.0.x)")
    out.add_argument("--only-with-media", action="store_true", help="only posts that have photos or videos")
    out.add_argument("--skip-previous", type=Path, metavar="OUTBOX_JSON",
                     help="leave out posts already present (same date and text) in an outbox you imported before")
    med = ap.add_argument_group("media (1.1 zip)")
    med.add_argument("--image-max-mb", type=float, default=5, help="Bonfire UPLOAD_LIMIT_IMAGES (default %(default)s)")
    med.add_argument("--video-max-mb", type=float, default=20, help="Bonfire UPLOAD_LIMIT_VIDEOS (default %(default)s)")
    med.add_argument("--no-convert", action="store_true", help="never re-encode media; just report what Bonfire would refuse")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args(argv)

    tmpdir = Path(tempfile.mkdtemp(prefix="fb2bonfire-"))
    try:
        posts_paths = list(args.posts or [])
        media_dirs = list(args.media_dir)
        if args.facebook_export:
            root = args.facebook_export
            if root.is_file() and root.suffix.lower() == ".zip":
                log(f"Unzipping {root} to a temporary folder...")
                with zipfile.ZipFile(root) as z:
                    z.extractall(tmpdir / "export")
                root = tmpdir / "export"
            found_posts, media_root = find_in_export(root)
            posts_paths = posts_paths or found_posts
            media_dirs.append(media_root)
        if not posts_paths:
            ap.error("give --posts or --facebook-export")
        if not media_dirs:
            # Facebook URIs are relative to the export root; try next to the posts file
            media_dirs = [posts_paths[0].resolve().parent]
        if bool(args.actor) == bool(args.handle):
            ap.error("give exactly one of --actor or --handle")
        actor = args.actor or resolve_actor(args.handle)
        if not urlparse(actor).scheme.startswith("http"):
            ap.error(f"--actor must be an https URL, got {actor!r}")

        id_origin = args.id_origin.rstrip("/")
        if urlparse(id_origin).netloc == urlparse(actor).netloc:
            ap.error("--id-origin must not be your Bonfire host: Bonfire treats those ids as local objects and the import fails")

        log(f"Reading {len(posts_paths)} posts file(s)...")
        fb_items = load_posts(posts_paths)
        log(f"Converting {len(fb_items)} Facebook items...")
        YOUTUBE_STATS.clear()
        prev = previous_keys(args.skip_previous) if args.skip_previous else set()

        items, skipped, seen_keys = [], Counter(), Counter()
        rebuild: dict[str, tuple[dict, str]] = {}
        skipped_previous = 0
        for item in fb_items:
            if not isinstance(item, dict) or "timestamp" not in item:
                skipped["(malformed item)"] += 1
                continue
            fp = item_fingerprint(item)
            seen_keys[fp] += 1
            id_key = f"{args.id_namespace}|{actor}|{fp}|{seen_keys[fp]}"
            act = build_create(item, actor=actor, visibility=args.visibility, id_origin=id_origin, id_key=id_key)
            if act is not None:
                # what's needed to rebuild this post with the trial's own ids (see --trial-namespace)
                rebuild[act["id"]] = (item, f"{fp}|{seen_keys[fp]}")
            if act is None:
                skipped[clean_fb_text(item.get("title") or "(no title)")] += 1
                continue
            if args.only_with_media and not act["object"]["attachment"]:
                continue
            if prev and (act["published"], act["object"]["source"]["content"]) in prev:
                skipped_previous += 1
                continue
            items.append(act)
        # 2.3.0: full archive is oldest-first so Bonfire queues the oldest posts
        # first (one Oban job per orderedItems entry, in this order). The sort is
        # stable: posts that share a published value stay in Facebook's order.
        # pick_trial() still takes the newest posts, independent of this order.
        items.sort(key=lambda a: a["published"])
        youtube_rewritten = YOUTUBE_STATS["rewritten"]

        args.out.mkdir(parents=True, exist_ok=True)
        outbox = make_outbox(items, DEFAULT_CONTEXT)
        issues = validate_shape(outbox)
        if not args.trial_only:
            (args.out / "outbox.json").write_text(json.dumps(outbox, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        trial_items = pick_trial(items, args.trial) if args.trial else []
        trial_ns = args.trial_namespace if args.trial_namespace is not None else f"{args.id_namespace}-trial"
        if trial_items and trial_ns != args.id_namespace:
            # Bonfire 1.1 skips an object whose id it already has (Bonfire.Social.Import
            # maybe_insert_embedded_object/4: ActivityPub.Object.get_cached), and attaches no media
            # then. A trial imported with the real ids would use up those ids, so the full import
            # later would skip those posts. The trial gets ids of its own.
            trial_items = [
                build_create(rebuild[a["id"]][0], actor=actor, visibility=args.visibility, id_origin=id_origin,
                             id_key=f"{trial_ns}|{actor}|{rebuild[a['id']][1]}")
                for a in trial_items
            ]
        if args.trial_only and not trial_items:
            ap.error("--trial-only needs --trial N")
        if trial_items:
            (args.out / "trial_outbox.json").write_text(
                json.dumps(make_outbox(trial_items, DEFAULT_CONTEXT), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        report: dict[str, Any] = {
            "tool_version": __version__,
            "facebook_items": len(fb_items),
            "converted": len(items),
            "skipped_empty": sum(skipped.values()),
            "skipped_titles": dict(skipped),
            "skipped_previous": skipped_previous,
            "posts_with_media": sum(1 for a in items if a["object"]["attachment"]),
            "attachments": dict(Counter(att["type"] for a in items for att in a["object"]["attachment"])),
            "actor": actor,
            "visibility": args.visibility,
            "id_origin": id_origin,
            "id_namespace": args.id_namespace,
            "trial_id_namespace": trial_ns if trial_items else None,
            "trial_only": bool(args.trial_only),
            # [oldest, newest]. Computed from the values, not from list position,
            # so it stays [oldest, newest] now that orderedItems is oldest-first.
            "order": "oldest_first",
            "date_range": [min(a["published"] for a in items), max(a["published"] for a in items)] if items else None,
            "shape_issues": issues,
            "youtube_links_rewritten": youtube_rewritten,
        }

        if not args.no_zip:
            work = tmpdir / "work"
            zip_source = trial_items if args.trial_only else items + [a for a in trial_items if a not in items]
            n_att = len({att["url"] for a in zip_source for att in a["object"]["attachment"]})
            log(f"Preparing {n_att} media files...")
            plan, mstats, problems = prepare_media(zip_source, MediaResolver(media_dirs), work, args)
            log("Writing zip...")

            def keep_planned(acts: list[dict]) -> list[dict]:
                out_acts = rewrite_attachments(acts, plan)
                # posts whose media is all missing keep their attachment list only if files exist
                for act in out_acts:
                    act["object"]["attachment"] = [att for att in act["object"]["attachment"]
                                                   if any(p[0] == att["url"].lstrip("/") for p in plan.values())]
                return out_acts

            if not args.trial_only:
                zitems = keep_planned(items)
                zoutbox = make_outbox(zitems, DEFAULT_CONTEXT)
                zpath = args.out / "bonfire_archive.zip"
                n = write_zip(zpath, zoutbox, plan, zitems)
                zissues = check_zip(zpath)
                report["zip"] = {"path": str(zpath), "media_files": n, "media_stats": mstats,
                                 "media_problems": problems, "zip_issues": zissues,
                                 "bytes": zpath.stat().st_size}
            else:
                report["trial_media"] = {"media_stats": mstats, "media_problems": problems}
            if trial_items:
                titems = keep_planned(trial_items)
                tpath = args.out / "trial_archive.zip"
                write_zip(tpath, make_outbox(titems, DEFAULT_CONTEXT), plan, titems)
                report["trial_zip_issues"] = check_zip(tpath)
                report["trial_posts"] = [
                    {"published": a["published"], "id": a["object"]["id"],
                     "media": [att["type"] for att in a["object"]["attachment"]]}
                    for a in titems
                ]

        (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print(f"Facebook posts read:   {report['facebook_items']}")
        print(f"Converted posts:       {report['converted']}  (with media: {report['posts_with_media']})")
        print(f"Skipped (no content):  {report['skipped_empty']}")
        if skipped_previous:
            print(f"Skipped (imported before): {skipped_previous}")
        print(f"Dates:                 {report['date_range']}")
        print("Order:                 oldest first (full archive); trial is the newest posts")
        print(f"Actor:                 {actor}")
        if not args.trial_only:
            print(f"Wrote:                 {args.out / 'outbox.json'}  (Bonfire 1.0.x+, text only)")
        if "zip" in report:
            z = report["zip"]
            print(f"Wrote:                 {z['path']}  (Bonfire 1.1+, {z['media_files']} media files, {z['bytes']/1e6:.1f} MB)")
            if z["media_stats"]:
                print(f"Media:                 {z['media_stats']}")
            for p in z["media_problems"]:
                print(f"  MEDIA PROBLEM: {p['url']}: {p['problem']}")
            for p in z["zip_issues"]:
                print(f"  ZIP ISSUE: {p}")
        if trial_items:
            print(f"Trial:                 {len(trial_items)} posts (ids: {trial_ns}) -> trial_outbox.json" + ("" if args.no_zip else " / trial_archive.zip"))
        for i in issues[:20]:
            print(f"  SHAPE ISSUE: {i}")
        for p in report.get("trial_media", {}).get("media_problems", []):
            print(f"  MEDIA PROBLEM: {p['url']}: {p['problem']}")
        bad = (issues or report.get("zip", {}).get("zip_issues") or report.get("trial_zip_issues")
               or report.get("trial_media", {}).get("media_problems"))
        print("Check:                 " + ("PROBLEMS, see above" if bad else "OK"))
        return 1 if bad else 0
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
