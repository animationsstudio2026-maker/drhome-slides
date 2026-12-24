"""Getting content in: URLs (SSRF-guarded), Drive/Dropbox share links, bundles and watch folders.

A *bundle* is a folder for one post: one video, or images (a carousel), plus optional
`caption.txt` (caption, with hashtags on the last lines), `meta.json` (title, per-platform text,
slide timing, ...) and an audio file (soundtrack for the YouTube slideshow).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import mimetypes
import re
import socket
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Problem
from app.core.logging import get_logger
from app.core.timeutil import utcnow
from app.db.models import MediaAsset, Post, WatchedFile, WatchFolder, Workspace
from app.services import audit, media, posts, scheduling

log = get_logger(__name__)

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac"}
PLATFORMS = ("youtube", "instagram", "tiktok")
SKIP_SUFFIXES = (".part", ".tmp", ".crdownload", ".download", ".partial")


# --- URL import ---------------------------------------------------------------------------------
def direct_link(url: str) -> str:
    """Turn a Dropbox / Google Drive *share* link into a direct download link."""
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    if host.endswith("dropbox.com"):
        q = dict(urllib.parse.parse_qsl(u.query))
        q["dl"] = "1"
        return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))
    if host in ("drive.google.com", "docs.google.com"):
        m = re.search(r"/file/d/([A-Za-z0-9_-]+)", u.path)
        fid = m.group(1) if m else dict(urllib.parse.parse_qsl(u.query)).get("id")
        if fid:
            return "https://drive.usercontent.google.com/download?" + urllib.parse.urlencode(
                {"id": fid, "export": "download", "confirm": "t"}
            )
    return url


def resolve(host: str) -> list[str]:
    """DNS lookup (separate so tests can stub it)."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(i[4][0]) for i in infos})


def _safe_ip(host: str) -> str:
    try:
        addrs = resolve(host)
    except OSError:
        raise Problem(400, "url_unreachable", f"Can't resolve {host}") from None
    if not addrs:
        raise Problem(400, "url_unreachable", f"Can't resolve {host}")
    for a in addrs:
        ip = ipaddress.ip_address(a)
        if not ip.is_global or ip.is_multicast:
            raise Problem(
                400,
                "url_not_allowed",
                "That address points inside a private network",
                hint="Only public http(s) URLs can be imported.",
            )
    return addrs[0]


class _StreamReader:
    """File-like `read()` over an httpx byte iterator, with an overall deadline."""

    def __init__(self, it: Iterator[bytes], deadline: float) -> None:
        self.it, self.buf, self.deadline = it, b"", deadline

    def read(self, n: int = -1) -> bytes:
        while n < 0 or len(self.buf) < n:
            if time.monotonic() > self.deadline:
                raise Problem(408, "url_timeout", "The download took too long")
            try:
                self.buf += next(self.it)
            except StopIteration:
                break
        if n < 0:
            out, self.buf = self.buf, b""
        else:
            out, self.buf = self.buf[:n], self.buf[n:]
        return out


def _filename(resp: httpx.Response, url: str) -> str:
    cd = resp.headers.get("content-disposition")
    if cd:
        msg = Message()
        msg["content-disposition"] = cd
        name = msg.get_filename()
        if name:
            return Path(name).name
    return Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name or "download"


def import_url(
    db: Session,
    ws: Workspace,
    url: str,
    actor: audit.Actor,
    *,
    created_by: uuid.UUID | None = None,
    source: str = "url",
) -> MediaAsset:
    """Download a public media URL into storage. Every hop is checked against private addresses
    and the connection goes to the checked IP (no DNS rebinding between check and connect)."""
    s = get_settings()
    target = direct_link(url.strip())
    deadline = time.monotonic() + s.url_import_timeout_s
    timeout = httpx.Timeout(30.0, connect=10.0)
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for _ in range(6):
            u = urllib.parse.urlsplit(target)
            if u.scheme not in ("http", "https") or not u.hostname:
                raise Problem(400, "url_invalid", "Only http(s) URLs can be imported")
            if u.username or u.password:
                raise Problem(400, "url_invalid", "URLs with credentials aren't allowed")
            ip = _safe_ip(u.hostname)
            host_ip = f"[{ip}]" if ":" in ip else ip
            port = f":{u.port}" if u.port else ""
            pinned = urllib.parse.urlunsplit(u._replace(netloc=f"{host_ip}{port}"))
            req = client.build_request(
                "GET",
                pinned,
                headers={"Host": u.netloc.rsplit("@", 1)[-1], "User-Agent": "PostPilot/1.0"},
                extensions={"sni_hostname": u.hostname},
            )
            resp = client.send(req, stream=True)
            if resp.is_redirect:
                loc = resp.headers.get("location", "")
                resp.close()
                target = urllib.parse.urljoin(target, loc)
                continue
            try:
                if resp.status_code != 200:
                    raise Problem(
                        502, "url_failed", f"The server answered {resp.status_code}", url=target
                    )
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                name = _filename(resp, target)
                guessed = mimetypes.guess_type(name)[0] or ""
                if ctype in ("application/octet-stream", "binary/octet-stream", ""):
                    ctype = guessed
                if not ctype.startswith(("video/", "image/", "audio/")):
                    raise Problem(
                        415,
                        "unsupported_media_type",
                        f"The URL serves {ctype or 'an unknown type'}, not a video or image",
                        hint="Use a direct link to the file (for Drive/Dropbox, a shared link).",
                    )
                declared = int(resp.headers.get("content-length") or 0)
                if declared > s.max_upload_mb * 1024 * 1024:
                    raise Problem(413, "file_too_large", f"Larger than {s.max_upload_mb} MB")
                reader = _StreamReader(resp.iter_bytes(1024 * 1024), deadline)
                return media.ingest_stream(
                    db,
                    ws.id,
                    reader,  # type: ignore[arg-type]
                    name,
                    ctype,
                    actor,
                    source=source,
                    source_ref=url[:1024],
                    created_by=created_by,
                )
            finally:
                resp.close()
    raise Problem(400, "url_redirects", "Too many redirects")


# --- bundles --------------------------------------------------------------------------------------
_TAG_LINE = re.compile(r"^\s*(#[\w\d_]+[\s,]*)+$", re.UNICODE)


_SECTION = re.compile(
    r"^\s*(TIKTOK CAPTION|INSTAGRAM CAPTION|YOUTUBE TITLE|YOUTUBE DESCRIPTION)\s*:[ \t]*",
    re.IGNORECASE | re.MULTILINE,
)
_SECTION_KEYS = {
    "TIKTOK CAPTION": "tiktok",
    "INSTAGRAM CAPTION": "instagram",
    "YOUTUBE TITLE": "youtube_title",
    "YOUTUBE DESCRIPTION": "youtube_description",
}


def parse_sections(text: str) -> dict[str, str] | None:
    """Per-platform caption files:

        TIKTOK CAPTION:        INSTAGRAM CAPTION:        YOUTUBE TITLE:        YOUTUBE DESCRIPTION:

    Each section runs to the next header. Returns None when the text has none of them.
    """
    text = text.replace("\r\n", "\n")
    marks = list(_SECTION.finditer(text))
    if not marks:
        return None
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end() : end].strip()
        if body:
            out[_SECTION_KEYS[m.group(1).upper()]] = body
    return out or None


def parse_caption(text: str) -> dict[str, Any]:
    """caption.txt -> {caption, hashtags, title}. Lines made only of #tags at the end are hashtags.

    An optional first line `Title: ...` sets the YouTube title. A file with TIKTOK CAPTION: /
    INSTAGRAM CAPTION: / YOUTUBE TITLE: / YOUTUBE DESCRIPTION: sections also returns them as
    `sections`, and each platform gets its own text exactly as written.
    """
    sections = parse_sections(text)
    if sections:
        return {"caption": "", "hashtags": [], "title": None, "sections": sections}
    lines = text.replace("\r\n", "\n").strip().split("\n")
    title = None
    if lines and lines[0].lower().startswith("title:"):
        title = lines.pop(0).split(":", 1)[1].strip() or None
    tags: list[str] = []
    while lines and (not lines[-1].strip() or _TAG_LINE.match(lines[-1])):
        tags = re.findall(r"#([\w\d_]+)", lines.pop(), re.UNICODE) + tags
    caption = "\n".join(lines).strip()
    return {"caption": caption, "hashtags": tags, "title": title}


def _natural(name: str) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def bundle_files(folder: Path) -> dict[str, list[Path]]:
    out: dict[str, list[Path]] = {"video": [], "image": [], "audio": []}
    for p in sorted(folder.iterdir(), key=lambda p: _natural(p.name)):
        if not p.is_file() or p.name.startswith(".") or p.name.endswith(SKIP_SUFFIXES):
            continue
        ext = p.suffix.lower()
        if ext in media.VIDEO_EXT:
            out["video"].append(p)
        elif ext in media.IMAGE_EXT:
            out["image"].append(p)
        elif ext in AUDIO_EXT:
            out["audio"].append(p)
    return out


def _section_variants(sec: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Per-platform text from a sectioned caption file (hashtags stay inside the text)."""
    out: dict[str, dict[str, Any]] = {}
    for p in ("tiktok", "instagram"):
        if sec.get(p):
            out[p] = {"caption": sec[p], "hashtags": [], "first_comment": None, "options": {}}
    title = sec.get("youtube_title") or (sec.get("youtube_description") or "").split("\n")[0]
    if title or sec.get("youtube_description"):
        out["youtube"] = {
            "title": title[:100],
            "caption": sec.get("youtube_description", ""),
            "hashtags": [],
            "first_comment": None,
            "options": {},
        }
    return out


def _variants(meta: dict[str, Any], cap: dict[str, Any], name: str) -> dict[str, dict[str, Any]]:
    if cap.get("sections") and not meta.get("caption"):
        found = _section_variants(cap["sections"])
        allowed = meta.get("platforms") or PLATFORMS
        return {p: v for p, v in found.items() if p in allowed}
    base = {
        "caption": meta.get("caption", cap["caption"]),
        "hashtags": meta.get("hashtags", cap["hashtags"]),
        "first_comment": meta.get("first_comment"),
    }
    title = meta.get("title") or cap.get("title")
    if not title:
        first = (base["caption"] or "").split("\n", 1)[0].strip()
        title = first[:100] or name[:100]
    out: dict[str, dict[str, Any]] = {}
    for p in meta.get("platforms") or PLATFORMS:
        if p not in PLATFORMS:
            continue
        v = dict(base)
        if p == "youtube":
            v["title"] = title[:100]
        v.update({k: val for k, val in (meta.get(p) or {}).items() if k != "options"})
        opts = dict((meta.get(p) or {}).get("options") or {})
        v["options"] = opts
        out[p] = v
    return out


def import_bundle(
    db: Session,
    ws: Workspace,
    folder: Path,
    actor: audit.Actor,
    *,
    source: str = "bundle",
    created_by: uuid.UUID | None = None,
    batch_id: str | None = None,
) -> tuple[Post, list[str]]:
    """One folder -> one post (video or carousel) with text for every platform."""
    files = bundle_files(folder)
    warnings: list[str] = []
    if len(files["video"]) > 1:
        raise Problem(422, "one_video_per_bundle", f"{folder.name} has more than one video")
    if not files["video"] and not files["image"]:
        raise Problem(422, "empty_bundle", f"{folder.name} has no video or images")
    if files["video"] and files["image"]:
        warnings.append("bundle has a video and images: posted the video, ignored the images")
    meta: dict[str, Any] = {}
    mp = folder / "meta.json"
    if mp.is_file():
        try:
            loaded = json.loads(mp.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise Problem(422, "bad_meta_json", f"{folder.name}/meta.json: {exc}") from None
        if not isinstance(loaded, dict):
            raise Problem(422, "bad_meta_json", f"{folder.name}/meta.json must be an object")
        meta = loaded
    cp = folder / "caption.txt"
    cap = parse_caption(cp.read_text(encoding="utf-8")) if cp.is_file() else parse_caption("")

    def ingest(p: Path) -> MediaAsset:
        with p.open("rb") as f:
            return media.ingest_stream(
                db,
                ws.id,
                f,
                p.name,
                mimetypes.guess_type(p.name)[0],
                actor,
                source=source,
                source_ref=str(p)[:1024],
                created_by=created_by,
            )

    chosen = files["video"][:1] or files["image"]
    assets = [ingest(p) for p in chosen]
    variants = _variants(meta, cap, folder.name)
    if not files["video"] and files["audio"] and "youtube" in variants:
        audio = ingest(files["audio"][0])
        variants["youtube"]["options"]["audio_media_id"] = str(audio.id)
    if meta.get("slide_seconds") and "youtube" in variants:
        variants["youtube"]["options"]["slide_seconds"] = float(meta["slide_seconds"])
    post, warns = posts.create_post(
        db,
        ws,
        actor,
        media_ids=[a.id for a in assets],
        variants=variants,
        title_internal=meta.get("name") or folder.name,
        tags=list(meta.get("tags") or []),
        source=source,
        created_by=created_by,
        batch_id=batch_id,
    )
    return post, warnings + warns


# --- watch folders -------------------------------------------------------------------------------
def check_root(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    roots = [Path(r).expanduser().resolve() for r in get_settings().import_roots]
    if not roots:
        raise Problem(
            403,
            "path_import_disabled",
            "Server folders are off",
            hint="Set IMPORT_ROOTS in .env to the folders PostPilot may read.",
        )
    if not any(p == r or r in p.parents for r in roots):
        raise Problem(403, "path_not_allowed", "That folder is outside IMPORT_ROOTS")
    if not p.is_dir():
        raise Problem(404, "folder_not_found", f"No folder at {path}")
    return p


def _entries(p: Path) -> list[Path]:
    files = [p] if p.is_file() else [f for f in p.iterdir() if f.is_file()]
    return [f for f in files if not f.name.startswith(".")]


def fingerprint(p: Path) -> tuple[str, float]:
    """(hash of names/sizes/mtimes, newest mtime) of a file or a bundle folder."""
    h = hashlib.sha256()
    newest = 0.0
    for f in sorted(_entries(p)):
        st = f.stat()
        newest = max(newest, st.st_mtime)
        h.update(f"{f.name}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest(), newest


def _ready(p: Path, newest: float) -> bool:
    if p.is_dir() and (p / ".ready").exists():
        return True
    if any(f.name.endswith(SKIP_SUFFIXES) for f in _entries(p)):
        return False
    return time.time() - newest >= get_settings().watch_settle_s


def scan(db: Session, wf: WatchFolder) -> dict[str, Any]:
    """Import new entries of one watch folder; queue them when `auto_schedule` is on."""
    ws = db.get(Workspace, wf.workspace_id)
    assert ws is not None
    actor = audit.Actor.system("watch")
    result: dict[str, Any] = {"imported": [], "failed": [], "waiting": 0, "scheduled": 0}
    try:
        root = check_root(wf.path)
    except Problem as exc:
        wf.last_error = exc.detail
        wf.last_scan_at = utcnow()
        db.commit()
        result["error"] = exc.detail
        return result
    new_posts: list[Post] = []
    for entry in sorted(root.iterdir(), key=lambda p: _natural(p.name)):
        if entry.name.startswith(".") or entry.name.endswith(SKIP_SUFFIXES):
            continue
        if entry.is_file() and entry.suffix.lower() not in media.VIDEO_EXT | media.IMAGE_EXT:
            continue
        if entry.is_dir() and not any(bundle_files(entry)[k] for k in ("video", "image")):
            continue
        fp, newest = fingerprint(entry)
        seen = db.scalar(
            select(WatchedFile.id).where(
                WatchedFile.folder_id == wf.id,
                WatchedFile.name == entry.name,
                WatchedFile.fingerprint == fp,
            )
        )
        if seen:
            continue
        if not _ready(entry, newest):
            result["waiting"] += 1
            continue
        row = WatchedFile(folder_id=wf.id, name=entry.name[:512], fingerprint=fp)
        try:
            if entry.is_dir():
                post, _ = import_bundle(db, ws, entry, actor, source="watch")
            else:
                post = _import_single(db, ws, entry, actor)
            row.post_id = post.id
            new_posts.append(post)
            result["imported"].append(entry.name)
        except Problem as exc:
            db.rollback()
            row.status, row.error = "failed", exc.detail[:1000]
            result["failed"].append({"name": entry.name, "error": exc.detail})
            log.warning("watch.import_failed", folder=wf.path, name=entry.name, error=exc.detail)
        db.add(row)
        db.commit()
    if new_posts and wf.auto_schedule:
        result["scheduled"] = _schedule(db, ws, wf, new_posts, actor)
    wf.last_scan_at = utcnow()
    wf.last_error = None
    audit_after = {k: v for k, v in result.items() if v}
    if result["imported"] or result["failed"]:
        audit.record(
            db,
            actor,
            "watch.scan",
            workspace_id=ws.id,
            entity_type="watch_folder",
            entity_id=str(wf.id),
            after=audit_after,
        )
    db.commit()
    return result


def _import_single(db: Session, ws: Workspace, f: Path, actor: audit.Actor) -> Post:
    """A loose file: a post with text from a sibling `<name>.txt`, if there is one."""
    side = f.with_suffix(".txt")
    cap = parse_caption(side.read_text(encoding="utf-8")) if side.is_file() else parse_caption("")
    with f.open("rb") as fh:
        asset = media.ingest_stream(
            db,
            ws.id,
            fh,
            f.name,
            mimetypes.guess_type(f.name)[0],
            actor,
            source="watch",
            source_ref=str(f)[:1024],
        )
    post, _ = posts.create_post(
        db,
        ws,
        actor,
        media_ids=[asset.id],
        variants=_variants({}, cap, f.stem),
        title_internal=f.stem,
        source="watch",
    )
    return post


def _schedule(
    db: Session, ws: Workspace, wf: WatchFolder, new_posts: list[Post], actor: audit.Actor
) -> int:
    ready = [p for p in new_posts if p.approved_at]  # approval-required posts wait for approval
    if not ready:
        return 0
    q = scheduling.get_queue(db, ws, str(wf.queue_id) if wf.queue_id else None)
    accts = scheduling.queue_accounts(db, q)
    if wf.account_ids:
        wanted = set(wf.account_ids)
        accts = [a for a in accts if str(a.id) in wanted]
    if not accts:
        return 0
    plan = scheduling.plan_queue(db, ws, ready, q, accts)
    pubs = scheduling.commit(db, ws, plan, actor, batch_id=scheduling.new_batch_id())
    db.commit()
    return len(pubs)


def scan_all(db: Session) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for wf in db.scalars(select(WatchFolder).where(WatchFolder.enabled.is_(True))).all():
        try:
            out[str(wf.id)] = scan(db, wf)
        except Exception as exc:  # one broken folder must not stop the others
            db.rollback()
            log.exception("watch.scan_failed", folder=wf.path)
            wf.last_error = str(exc)[:1000]
            db.commit()
    return out
