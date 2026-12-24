"""Stage 4: media rules, ffmpeg/Pillow renditions, slideshows, bundles, watch folders, imports."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import media as rules
from app.core.config import get_settings
from app.db.models import MediaRendition, Publication
from app.media import MediaInfo, ffmpeg
from app.services import imports
from tests.test_content_api import upload

V1 = "/api/v1"
REPO = Path(__file__).resolve().parents[3]
DAY1 = REPO / "slides" / "day-01"

needs_ffmpeg = pytest.mark.skipif(not ffmpeg.available(), reason="ffmpeg not installed")


def probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(  # noqa: S603
        [
            shutil.which("ffprobe") or "ffprobe",
            "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path),
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    data: dict[str, Any] = json.loads(out.stdout)
    return data


def streams(path: Path) -> tuple[dict[str, Any], dict[str, Any] | None, float]:
    d = probe(path)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), None)
    return v, a, float(d["format"]["duration"])


def clip(tmp: Path, name: str, size: str, seconds: float, audio: bool, rate: int = 30) -> Path:
    out = tmp / name
    args = ["-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100"]
    subprocess.run(  # noqa: S603
        [
            shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", *args,
            "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
            *(["-c:a", "aac"] if audio else []), str(out),
        ],
        check=True,
    )  # fmt: skip
    return out


@pytest.fixture
def auto_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIA_AUTO_FIX", "true")
    get_settings.cache_clear()


@pytest.fixture
def roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    root = tmp_path / "inbox"
    root.mkdir()
    monkeypatch.setenv("IMPORT_ROOTS", f"{root},{REPO / 'slides'}")
    monkeypatch.setenv("WATCH_SETTLE_S", "0")
    get_settings.cache_clear()
    return root


# --- rules ---------------------------------------------------------------------------------------
def test_rules_flag_what_cant_be_fixed_and_fix_the_rest() -> None:
    long = MediaInfo(kind="video", width=1080, height=1920, duration_ms=200_000, fps=30)
    issues = rules.check_video("youtube", long)
    assert [(i.code, i.fixable) for i in issues] == [("too_long", False)]
    assert rules.check_video("instagram", long) == []  # Reels allow 15 minutes

    wide = MediaInfo(kind="video", width=1920, height=1080, duration_ms=10_000, fps=120,
                     video_codec="h264", audio_codec="opus", pix_fmt="yuv444p")  # fmt: skip
    codes = {i.code for i in rules.check_video("instagram", wide)}
    assert codes >= {"aspect", "fps", "audio_codec", "pix_fmt"}
    assert all(i.fixable for i in rules.check_video("instagram", wide))

    slide = MediaInfo(kind="image", width=1080, height=1920, image_format="png")
    ig = rules.check_post("instagram", "carousel", [slide] * 11)
    assert {i.code for i in ig} >= {"too_many", "aspect", "format"}
    assert rules.check_post("youtube", "carousel", [slide] * 11) == []  # slideshow
    tt = rules.check_post("tiktok", "carousel", [slide] * 11)  # 35 allowed; PNG -> JPEG
    assert tt and {i.code for i in tt} == {"format"} and all(i.fixable for i in tt)


# --- renditions ----------------------------------------------------------------------------------
@needs_ffmpeg
def test_landscape_silent_120fps_clip_becomes_a_safe_vertical_video(tmp_path: Path) -> None:
    src = clip(tmp_path, "wide.mp4", "640x360", 1.5, audio=False, rate=120)
    out = ffmpeg.render_video(src, tmp_path / "out.mp4", has_audio=False, fps=120.0)
    v, a, dur = streams(out)
    assert (v["width"], v["height"]) == (1080, 1920)
    assert v["codec_name"] == "h264" and v["profile"] == "High" and v["pix_fmt"] == "yuv420p"
    assert v["avg_frame_rate"] == "60/1"  # capped at the platforms' 60 fps maximum
    assert a and a["codec_name"] == "aac" and a["sample_rate"] == "48000" and a["channels"] == 2
    assert abs(dur - 1.5) < 0.15  # never cut


@needs_ffmpeg
def test_loudness_is_normalised_to_minus_14_lufs(tmp_path: Path) -> None:
    src = clip(tmp_path, "loud.mp4", "360x640", 4, audio=True)
    out = ffmpeg.render_video(src, tmp_path / "n.mp4", has_audio=True, fps=30.0)
    measured = ffmpeg.measure_loudness(out)
    assert measured and abs(float(measured["input_i"]) - (-14)) < 1.5


@needs_ffmpeg
def test_day_01_slides_become_a_youtube_slideshow(tmp_path: Path) -> None:
    slides = sorted(DAY1.glob("*.jpg"))
    assert len(slides) == 7
    out = ffmpeg.slideshow(slides, tmp_path / "show.mp4", seconds=2.0)
    v, a, dur = streams(out)
    assert (v["width"], v["height"]) == (1080, 1920) and a is not None
    assert abs(dur - 14.0) < 0.3


def test_image_renditions_pad_to_4_5_and_drop_metadata(tmp_path: Path) -> None:
    from app.media import images

    src = tmp_path / "tall.jpg"
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"  # Make
    Image.new("RGB", (900, 1600), (200, 30, 30)).save(src, exif=exif)
    out = images.render(src, tmp_path / "ig.jpg", 1080, 1350)
    with Image.open(out) as img:
        assert img.size == (1080, 1350) and img.format == "JPEG"
        assert not img.getexif()


# --- bundles -------------------------------------------------------------------------------------
def test_caption_txt_parsing() -> None:
    cap = imports.parse_caption((DAY1 / "caption.txt").read_text())
    assert cap["hashtags"] == [
        "cleantok",
        "cleaninghacks",
        "cleaningtips",
        "homehacks",
        "lifehacks",
    ]
    assert cap["caption"].endswith("New hack every day!") and "#" not in cap["caption"]
    assert (
        imports.parse_caption("Title: Hello\nBody #not_a_tag_line here\n#a #b")["title"] == "Hello"
    )


@needs_ffmpeg
def test_day_01_imports_as_carousel_and_youtube_slideshow(
    owner_client, db: Session, roots: Path, auto_fix: None
) -> None:
    client, h, _ = owner_client
    accts = {}
    for p in ("youtube", "instagram", "tiktok"):
        accts[p] = client.post(f"{V1}/accounts/connect/{p}", json={}, headers=h).json()["account"]
    r = client.post(f"{V1}/posts/import-bundle", json={"path": str(DAY1)}, headers=h)
    assert r.status_code == 201, r.text
    post = r.json()
    assert post["kind"] == "carousel" and len(post["media"]) == 7
    yt = next(v for v in post["variants"] if v["platform"] == "youtube")
    assert yt["title"].startswith("Save this") and "cleantok" in yt["hashtags"]

    check = client.get(f"{V1}/posts/{post['id']}/media-check", headers=h).json()["platforms"]
    assert check["youtube"] == {"ok": True, "as": "slideshow video", "issues": []}
    assert check["instagram"]["ok"] and all(i["fixable"] for i in check["instagram"]["issues"])

    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now",
        json={"account_ids": [a["id"] for a in accts.values()]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    states = {p["platform"]: p["state"] for p in r.json()["publications"]}
    assert states == {"youtube": "published", "instagram": "published", "tiktok": "published"}
    profiles = sorted(
        {
            r.profile
            for r in db.scalars(select(MediaRendition).where(MediaRendition.status == "ready"))
        }
    )
    # TikTok takes the 1080x1920 JPEG slides as they are; Instagram needs 4:5 copies.
    assert profiles == ["instagram.image", "slideshow"]
    show = db.scalar(select(MediaRendition).where(MediaRendition.profile == "slideshow"))
    assert show and show.width == 1080 and show.height == 1920
    assert show.duration_ms and abs(show.duration_ms - 21_000) < 300  # 7 slides x 3 s


def test_bundle_with_meta_json_and_audio(owner_client, roots: Path, sample_video: Path) -> None:
    client, h, _ = owner_client
    b = roots / "post-a"
    b.mkdir()
    for i in (2, 10, 1):  # natural order: 1, 2, 10
        Image.new("RGB", (1080, 1920), (i * 20, 0, 0)).save(b / f"{i}.png")
    (b / "meta.json").write_text(
        json.dumps(
            {
                "title": "My title",
                "caption": "Hi",
                "hashtags": ["x"],
                "platforms": ["youtube", "tiktok"],
                "slide_seconds": 2,
                "tiktok": {"caption": "TikTok text"},
            }
        )
    )
    r = client.post(f"{V1}/posts/import-bundle", json={"path": str(b)}, headers=h)
    assert r.status_code == 201, r.text
    post = r.json()
    assert [m["filename"] for m in post["media"]] == ["1.png", "2.png", "10.png"]
    v = {x["platform"]: x for x in post["variants"]}
    assert set(v) == {"youtube", "tiktok"} and v["tiktok"]["caption"] == "TikTok text"
    assert v["youtube"]["title"] == "My title" and v["youtube"]["options"]["slide_seconds"] == 2

    r = client.post(f"{V1}/posts/import-bundle", json={"path": "/etc"}, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "path_not_allowed"


# --- watch folders -------------------------------------------------------------------------------
def test_watch_folder_file_reaches_a_queue_slot_with_no_clicks(
    owner_client, db: Session, roots: Path, sample_video: Path
) -> None:
    from app.workers.tasks.media import watch_task

    client, h, _ = owner_client
    for p in ("youtube", "instagram", "tiktok"):
        client.post(f"{V1}/accounts/connect/{p}", json={}, headers=h)
    r = client.post(f"{V1}/watch-folders", json={"path": str(roots)}, headers=h)
    assert r.status_code == 201, r.text
    assert (
        client.post(f"{V1}/watch-folders", json={"path": str(roots)}, headers=h).status_code == 409
    )

    shutil.copy(sample_video, roots / "tip-1.mp4")
    (roots / "tip-1.txt").write_text("Fold towels like this\n#laundry")
    (roots / "notes.docx").write_text("ignored")
    (roots / "half.mp4.part").write_text("still downloading")

    out = next(iter(watch_task.delay().get().values()))
    assert out["imported"] == ["tip-1.mp4"] and out["scheduled"] == 3
    pubs = list(db.scalars(select(Publication)))
    assert {p.platform for p in pubs} == {"youtube", "instagram", "tiktok"}
    assert all(p.state == "scheduled" and p.queue_item_id and p.dry_run for p in pubs)

    again = next(iter(watch_task.delay().get().values()))
    assert again["imported"] == []  # never imported twice
    posts = client.get(f"{V1}/posts", headers=h).json()
    assert len(posts) == 1 and posts[0]["source"] == "watch"
    v = next(x for x in posts[0]["variants"] if x["platform"] == "tiktok")
    assert v["caption"] == "Fold towels like this" and v["hashtags"] == ["laundry"]


SECTIONED = """TIKTOK CAPTION:
No votes yet, so Leo gave the crown to Arlo... What should Leo do next? Comment 1, 2 or 3! #stickman #animation #mistakenidentity

INSTAGRAM CAPTION:
Part 3! The crown split into two crowns. Comment your number, your vote decides Part 4! #stickman #2danimation #animatedstory #storytime #mistakenidentity

YOUTUBE TITLE:
The Crown SPLIT and the Duchess Is Our AUNT?! | Not the Prince Part 3

YOUTUBE DESCRIPTION:
The Duchess has the royal star too. What should Leo do? Comment below! #stickman #animation #animatedstory
"""


def test_sectioned_caption_file_gives_each_platform_its_own_text() -> None:
    sec = imports.parse_sections(SECTIONED)
    assert sec is not None and set(sec) == {
        "tiktok",
        "instagram",
        "youtube_title",
        "youtube_description",
    }
    assert sec["tiktok"].endswith("#mistakenidentity") and "Part 4" in sec["instagram"]
    v = imports._variants({}, imports.parse_caption(SECTIONED), "x")
    assert set(v) == {"youtube", "instagram", "tiktok"}
    assert v["youtube"]["title"].startswith("The Crown SPLIT") and len(v["youtube"]["title"]) <= 100
    assert v["youtube"]["caption"].startswith("The Duchess has the royal star")
    assert v["tiktok"]["caption"].count("#") == 3 and v["tiktok"]["hashtags"] == []
    assert imports.parse_sections("Fold towels\n#laundry") is None  # old format still works
    assert imports.parse_sections("tiktok caption: hi")["tiktok"] == "hi"  # case-insensitive


def test_drive_style_pair_becomes_a_post_with_per_platform_text(
    owner_client, roots: Path, sample_video: Path
) -> None:
    client, h, _ = owner_client
    for p in ("youtube", "instagram", "tiktok"):
        client.post(f"{V1}/accounts/connect/{p}", json={}, headers=h)
    client.post(f"{V1}/watch-folders", json={"path": str(roots)}, headers=h)
    name = "Not-the-Prince-Part3-The-Duchess-Sister"
    shutil.copy(sample_video, roots / f"{name}.mp4")
    (roots / f"{name}.txt").write_text(SECTIONED)
    from app.workers.tasks.media import watch_task

    out = next(iter(watch_task.delay().get().values()))
    assert out["imported"] == [f"{name}.mp4"] and out["scheduled"] == 3
    post = client.get(f"{V1}/posts", headers=h).json()[0]
    by = {x["platform"]: x for x in post["variants"]}
    assert by["youtube"]["title"].endswith("Not the Prince Part 3")
    assert "Part 4" in by["instagram"]["caption"] and "Part 4" not in by["tiktok"]["caption"]


def test_watch_folder_waits_for_files_to_settle(
    owner_client, roots: Path, sample_video: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, h, _ = owner_client
    monkeypatch.setenv("WATCH_SETTLE_S", "3600")
    get_settings.cache_clear()
    wf = client.post(
        f"{V1}/watch-folders", json={"path": str(roots), "auto_schedule": False}, headers=h
    ).json()
    shutil.copy(sample_video, roots / "fresh.mp4")
    r = client.post(f"{V1}/watch-folders/{wf['id']}/scan", headers=h).json()
    assert r["imported"] == [] and r["waiting"] == 1
    bundle = roots / "ready-bundle"
    bundle.mkdir()
    shutil.copy(sample_video, bundle / "v.mp4")
    (bundle / ".ready").touch()  # explicit "done copying" marker skips the wait
    r = client.post(f"{V1}/watch-folders/{wf['id']}/scan", headers=h).json()
    assert r["imported"] == ["ready-bundle"]


# --- URL import ----------------------------------------------------------------------------------
def test_share_links_become_direct_downloads() -> None:
    assert imports.direct_link("https://www.dropbox.com/s/abc/v.mp4?dl=0").endswith("dl=1")
    d = imports.direct_link("https://drive.google.com/file/d/1AbC_d-9/view?usp=sharing")
    assert d.startswith("https://drive.usercontent.google.com/download?id=1AbC_d-9")


@respx.mock
def test_url_import_downloads_public_media(
    owner_client, sample_video: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, h, _ = owner_client
    monkeypatch.setattr(imports, "resolve", lambda host: ["93.184.216.34"])
    respx.get("https://93.184.216.34/v/clip.mp4").mock(
        return_value=httpx.Response(
            200, content=sample_video.read_bytes(), headers={"content-type": "video/mp4"}
        )
    )
    respx.get("https://93.184.216.34/page").mock(
        return_value=httpx.Response(200, text="<html>", headers={"content-type": "text/html"})
    )
    r = client.post(
        f"{V1}/media/import-url", json={"url": "https://cdn.example.com/v/clip.mp4"}, headers=h
    )
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["kind"] == "video" and m["filename"] == "clip.mp4" and m["width"] == 360
    assert respx.calls.last.request.headers["host"] == "cdn.example.com"

    r = client.post(
        f"{V1}/media/import-url", json={"url": "https://cdn.example.com/page"}, headers=h
    )
    assert r.status_code == 415


@respx.mock
def test_url_import_refuses_private_addresses_and_redirects_to_them(
    owner_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, h, _ = owner_client
    addrs = {"evil.example.com": ["127.0.0.1"], "meta.example.com": ["169.254.169.254"],
             "ok.example.com": ["93.184.216.34"], "v6.example.com": ["::1"]}  # fmt: skip
    monkeypatch.setattr(imports, "resolve", lambda host: addrs[host])
    for host in ("evil.example.com", "meta.example.com", "v6.example.com"):
        r = client.post(f"{V1}/media/import-url", json={"url": f"http://{host}/x.mp4"}, headers=h)
        assert r.status_code == 400 and r.json()["code"] == "url_not_allowed", host
    respx.get("http://93.184.216.34/r").mock(
        return_value=httpx.Response(302, headers={"location": "http://meta.example.com/latest"})
    )
    r = client.post(f"{V1}/media/import-url", json={"url": "http://ok.example.com/r"}, headers=h)
    assert r.status_code == 400 and r.json()["code"] == "url_not_allowed"
    r = client.post(f"{V1}/media/import-url", json={"url": "file:///etc/passwd"}, headers=h)
    assert r.status_code == 400 and r.json()["code"] == "url_invalid"


# --- storage -------------------------------------------------------------------------------------
@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    from moto import mock_aws

    from app import storage

    monkeypatch.setenv("S3_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("S3_REGION", "us-east-1")
    monkeypatch.setenv("S3_BUCKET", "pp-test")
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    get_settings.cache_clear()
    storage._s3.cache_clear()
    with mock_aws():
        st = storage.get_storage()
        assert isinstance(st, storage.S3Storage)
        st.client.create_bucket(Bucket="pp-test")
        yield st
    storage._s3.cache_clear()


def test_s3_storage_upload_cache_and_presigned_url(s3, owner_client, sample_video: Path) -> None:  # type: ignore[no-untyped-def]
    client, h, _ = owner_client
    m = upload(client, h, sample_video)
    from app.db.models import MediaAsset

    assert m["status"] == "ready"
    key = next(iter(o["Key"] for o in s3.client.list_objects_v2(Bucket="pp-test")["Contents"]
                    if o["Key"].endswith(".mp4")))  # fmt: skip
    assert s3.exists(key)
    s3.cache.delete(key)  # a fresh worker: the file is fetched back from S3
    assert s3.local_path(key).read_bytes() == sample_video.read_bytes()
    assert "X-Amz-Signature" in s3.public_url(key)
    _ = MediaAsset


def test_s3_multipart_upload_is_resumable(s3, owner_client, sample_video: Path) -> None:  # type: ignore[no-untyped-def]
    client, h, o = owner_client
    data = sample_video.read_bytes()
    cfg = client.get(f"{V1}/uploads/config", headers=h).json()
    assert cfg["multipart"] is True
    start = client.post(
        f"{V1}/uploads/multipart",
        json={"filename": "big.mp4", "mime": "video/mp4", "size": len(data)},
        headers=h,
    ).json()
    key, uid = start["key"], start["upload_id"]
    assert key.startswith(f"ws/{o.workspace_id}/") and start["parts"] == 1
    urls = client.post(
        f"{V1}/uploads/multipart/sign",
        json={"key": key, "upload_id": uid, "part_numbers": [1]},
        headers=h,
    ).json()["urls"]
    assert "partNumber=1" in urls["1"]
    # The browser PUTs to the presigned URL; here boto does the same request.
    s3.client.upload_part(Bucket="pp-test", Key=key, UploadId=uid, PartNumber=1, Body=data)
    parts = client.get(
        f"{V1}/uploads/multipart/parts", params={"key": key, "upload_id": uid}, headers=h
    ).json()["parts"]
    assert parts[0]["part"] == 1 and parts[0]["size"] == len(data)  # a resume skips it
    r = client.post(
        f"{V1}/uploads/multipart/complete",
        json={
            "key": key,
            "upload_id": uid,
            "filename": "big.mp4",
            "mime": "video/mp4",
            "parts": [{"part": 1, "etag": parts[0]["etag"]}],
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    assert r.json()["width"] == 360 and r.json()["size"] == len(data)
    r = client.post(
        f"{V1}/uploads/multipart/sign",
        json={"key": "ws/other/x.mp4", "upload_id": uid, "part_numbers": [1]},
        headers=h,
    )
    assert r.status_code == 403


def test_multipart_needs_s3(owner_client) -> None:
    client, h, _ = owner_client
    r = client.post(f"{V1}/uploads/multipart", json={"filename": "a.mp4", "size": 10}, headers=h)
    assert r.status_code == 409 and r.json()["code"] == "multipart_needs_s3"


# --- thumbnails, watermark, cache --------------------------------------------------------------
@needs_ffmpeg
def test_upload_gets_a_thumbnail(owner_client, sample_video: Path) -> None:
    client, h, _ = owner_client
    m = upload(client, h, sample_video)
    assert m["thumbnail_url"]
    r = client.get(m["thumbnail_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"


@needs_ffmpeg
def test_watermark_and_rendition_cache(
    owner_client, db: Session, sample_video: Path, tmp_path: Path, auto_fix: None
) -> None:
    from app.db.models import Post, Workspace
    from app.services import renditions

    client, h, o = owner_client
    logo_path = tmp_path / "logo.png"
    Image.new("RGBA", (200, 80), (255, 255, 255, 200)).save(logo_path)
    logo = upload(client, h, logo_path)  # sent as "video/mp4": the bytes say PNG
    assert logo["kind"] == "image" and logo["mime"] == "image/png"
    vid = upload(client, h, sample_video)
    post = client.post(f"{V1}/posts", json={"media_ids": [vid["id"]]}, headers=h).json()
    ws = db.get(Workspace, __import__("uuid").UUID(o.workspace_id))
    p = db.get(Post, __import__("uuid").UUID(post["id"]))
    assert ws and p

    first = renditions.for_platform(db, ws, p, "tiktok")[0]
    again = renditions.for_platform(db, ws, p, "instagram")[0]
    assert first.key == again.key  # one rendition serves every platform; made once
    ws.media_settings = {"watermark": {"media_id": logo["id"], "position": "top-left"}}
    db.commit()
    marked = renditions.for_platform(db, ws, p, "tiktok")[0]
    assert marked.key != first.key
    v, _, dur = streams(marked.path)
    assert (v["width"], v["height"]) == (1080, 1920) and abs(dur - 4) < 0.2


@needs_ffmpeg
def test_too_long_video_is_flagged_not_cut(owner_client, tmp_path: Path, auto_fix: None) -> None:
    client, h, _ = owner_client
    for p in ("youtube",):
        acct = client.post(f"{V1}/accounts/connect/{p}", json={}, headers=h).json()["account"]
    long = tmp_path / "long.mp4"
    subprocess.run(  # noqa: S603
        [shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "color=c=black:size=180x320:rate=5", "-t", "181", "-c:v", "libx264",
         "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(long)],
        check=True,
    )  # fmt: skip
    m = upload(client, h, long)
    post = client.post(f"{V1}/posts", json={"media_ids": [m["id"]]}, headers=h).json()
    r = client.post(f"{V1}/schedule", json={"post_ids": [post["id"]]}, headers=h).json()
    assert r["assignments"] == [] and "longer than youtube's 180s" in r["skipped"][0]["why"]
    r = client.post(
        f"{V1}/posts/{post['id']}/publish-now", json={"account_ids": [acct["id"]]}, headers=h
    ).json()
    pub = r["publications"][0]
    assert pub["state"] == "failed" and pub["last_error_code"] == "media_invalid"


def test_cli_push_bundle_and_queue(
    owner_client, roots: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from app.cli import app as cli

    client, h, o = owner_client
    for p in ("instagram", "tiktok"):
        client.post(f"{V1}/accounts/connect/{p}", json={}, headers=h)
    r = CliRunner().invoke(cli, ["--json", "push", str(DAY1), "--queue"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert out["created"][0]["kind"] == "carousel" and out["scheduled"]["booked"] == 2


def test_mcp_add_content_takes_a_bundle(owner_client, db: Session, roots: Path) -> None:
    from tests.test_mcp import Mcp, agent

    client, h, o = owner_client
    m = Mcp(client, agent(db, o))
    out = m.call("add_content", items=[{"bundle": str(DAY1)}])
    assert out["created"][0]["kind"] == "carousel"
    # 7 slides are fine everywhere: Instagram allows 10, TikTok 35, YouTube gets a slideshow
    assert "cant_post_to" not in out["created"][0]


def test_cli_watch_add_scan_list(owner_client, roots: Path, sample_video: Path) -> None:
    from typer.testing import CliRunner

    from app.cli import app as cli

    client, h, _ = owner_client
    client.post(f"{V1}/accounts/connect/youtube", json={}, headers=h)
    run = CliRunner()
    r = run.invoke(cli, ["--json", "watch", "add", str(roots)])
    assert r.exit_code == 0, r.output
    wid = json.loads(r.output)["id"]
    shutil.copy(sample_video, roots / "a.mp4")
    r = run.invoke(cli, ["--json", "watch", "scan", wid])
    out = json.loads(r.output)
    assert out["imported"] == ["a.mp4"] and out["scheduled"] == 1
    r = run.invoke(cli, ["--json", "watch", "list"])
    assert json.loads(r.output)["folders"][0]["last_scan"]
    r = run.invoke(cli, ["--json", "watch", "add", "/etc"])
    assert r.exit_code == 1 and json.loads(r.output)["error"] == "path_not_allowed"
