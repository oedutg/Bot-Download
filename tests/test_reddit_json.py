import io
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from PIL import Image

from services.platforms import reddit_json as reddit

POST = "https://www.reddit.com/r/test/comments/abc123/title/"
IMG = "https://i.redd.it/example.png"


@pytest.mark.parametrize("url,valid", [
    (IMG, True), ("https://preview.redd.it/example.jpg?a=1", True),
    ("http://i.redd.it/a.png", False), ("https://i.redd.it.evil.invalid/a.png", False),
    ("https://user@i.redd.it/a.png", False), ("https://i.redd.it:8080/a.png", False),
    ("https://i.redd.it:bad/a.png", False),
])
def test_image_host_validation(url, valid):
    assert reddit._allowed_image_url(url) == valid


@pytest.mark.parametrize("url,valid", [
    ("https://v.redd.it/abc/DASHPlaylist.mpd", True),
    ("https://v.redd.it/abc/HLSPlaylist.m3u8", True),
    ("https://v.redd.it/abc/DASH_720.mp4", True), (None, False),
    ("https://v.redd.it/abc/a.jpg", False), ("https://v.redd.it:bad/a.mp4", False),
    ("https://external.invalid/a.mp4", False),
])
def test_video_host_validation(url, valid):
    assert reddit.allowed_video_url(url) == valid


def gallery():
    return {"id": "abc123", "title": "Post", "author": "User",
            "gallery_data": {"items": [{"media_id": "b"}, {"media_id": "a"}]},
            "media_metadata": {"a": {"e": "Image", "m": "image/jpeg", "status": "valid", "s": {"u": "https://i.redd.it/a.jpg"}},
                               "b": {"e": "Image", "m": "image/png", "s": {"u": IMG + "?a=1&amp;b=2"}}}}


def test_gallery_order_is_declared_not_metadata_order():
    assert reddit.gallery_sources(gallery()) == [IMG + "?a=1&b=2", "https://i.redd.it/a.jpg"]


@pytest.mark.parametrize("change", [
    lambda p: p.pop("gallery_data"),
    lambda p: p["gallery_data"].update(items=[]),
    lambda p: p["media_metadata"].pop("a"),
    lambda p: p["media_metadata"]["b"].update(e="AnimatedImage"),
    lambda p: p["media_metadata"]["b"].update(m="image/gif"),
    lambda p: p["media_metadata"]["b"].update(status="failed"),
    lambda p: p["media_metadata"]["b"]["s"].update(u="https://evil.invalid/a.png"),
])
def test_gallery_rejects_invalid_items(change):
    post = gallery()
    change(post)
    assert reddit.gallery_sources(post) is None


def test_crosspost_parent_must_be_explicit():
    parent = {"name": "t3_abc", "url": IMG}
    post = {"crosspost_parent": "t3_abc", "crosspost_parent_list": [{"name": "t3_wrong", "url": "https://i.redd.it/wrong.png"}, parent]}
    assert reddit.single_image_sources(post) == [IMG]
    post["crosspost_parent"] = "t3_unmatched"
    assert reddit.single_image_sources(post) is None


@pytest.mark.parametrize("data,expected", [
    ({"url": IMG}, [IMG]), ({"url": IMG, "is_video": True}, None), ({"url": IMG, "is_gallery": True}, None),
    ({"url": "https://i.redd.it/a.webp"}, None), ({"url": 5}, None), ({}, None),
])
def test_single_image_sources(data, expected):
    assert reddit.single_image_sources(data) == expected


@pytest.mark.parametrize("data,expected", [
    ({"dash_url": "https://v.redd.it/a/DASHPlaylist.mpd", "has_audio": True}, True),
    ({"hls_url": "https://v.redd.it/a/HLS.m3u8", "has_audio": False}, False),
    ({"fallback_url": "https://v.redd.it/a/clip.mp4", "is_gif": True}, False),
    ({"fallback_url": "https://v.redd.it/a/clip.mp4", "has_audio": True}, None),
    ({"dash_url": "https://unknown.invalid/a.mpd"}, None),
])
def test_native_video_uses_manifest_and_requires_audio_when_declared(data, expected):
    value = reddit.native_video_source({"secure_media": {"reddit_video": data}})
    assert (value["expects_audio"] if value else None) is expected


def response(status, payload=b"", location=None):
    return NS(status_code=status, headers={"Location": location} if location else {},
              close=Mock(), iter_content=Mock(return_value=[payload]))


def fake_session(monkeypatch, responses):
    from curl_cffi import requests
    session = Mock()
    session.get.side_effect = responses
    ctx = Mock()
    ctx.__enter__ = Mock(return_value=session)
    ctx.__exit__ = Mock(return_value=False)
    factory = Mock(return_value=ctx)
    monkeypatch.setattr(requests, "Session", factory)
    return session, factory


def test_post_json_selects_exact_id(monkeypatch):
    from http.cookiejar import CookieJar
    monkeypatch.setattr(reddit, "_load_cookies", lambda p: CookieJar())
    data = [{"data": {"children": [{"kind": "t3", "data": {"id": "wrong"}}, {"kind": "t3", "data": {"id": "abc123", "title": "Correct"}}]}}]
    resp = response(200, json.dumps(data).encode())
    session, _ = fake_session(monkeypatch, [resp])
    result = reddit._fetch_post_sync(POST, None)
    assert result["status"] == "ok" and result["post"]["title"] == "Correct"
    assert session.get.call_args.args[0] == "https://www.reddit.com/comments/abc123.json?raw_json=1"
    assert session.get.call_args.kwargs["allow_redirects"] is False
    resp.close.assert_called_once()


@pytest.mark.parametrize("status,expected", [(403, "blocked"), (429, "blocked"), (404, "failed"), (200, "invalid")])
def test_post_json_failure_status(monkeypatch, status, expected):
    from http.cookiejar import CookieJar
    monkeypatch.setattr(reddit, "_load_cookies", lambda p: CookieJar())
    resp = response(status, b'{"data":{"children":[]}}')
    fake_session(monkeypatch, [resp])
    assert reddit._fetch_post_sync(POST, None)["status"] == expected
    resp.close.assert_called_once()


@pytest.mark.parametrize("location,expected", [(POST, "ok"), ("https://evil.invalid/", "unresolved")])
def test_short_link_redirect_stays_inside_reddit(monkeypatch, location, expected):
    from http.cookiejar import CookieJar
    monkeypatch.setattr(reddit, "_load_cookies", lambda p: CookieJar())
    redir = response(302, location=location)
    post = response(200, b'{"data":{"children":[{"kind":"t3","data":{"id":"abc123"}}]}}')
    session, _ = fake_session(monkeypatch, [redir, post])
    result = reddit._fetch_post_sync("https://www.reddit.com/r/test/s/example", None)
    assert result["status"] == expected
    assert session.get.call_count == (2 if expected == "ok" else 1)
    redir.close.assert_called_once()


def image_bytes(format="PNG"):
    stream = io.BytesIO()
    with Image.new("RGB", (2, 2)) as image:
        image.save(stream, format)
    return stream.getvalue()


@pytest.mark.parametrize("format,ext", [("PNG", ".png"), ("JPEG", ".jpg")])
def test_image_download_verifies_format_and_uses_cookie_free_session(monkeypatch, tmp_path, format, ext):
    resp = response(200, image_bytes(format))
    _, factory = fake_session(monkeypatch, [resp])
    item = reddit._download_image_sync(0, IMG, tmp_path, 10000)
    assert Path(item.url).suffix == ext and Path(item.url).exists()
    assert not (tmp_path / "reddit_gallery_0.part").exists()
    assert "cookies" not in factory.call_args.kwargs
    resp.close.assert_called_once()


@pytest.mark.parametrize("responses,code", [
    ([response(403)], "image_http_403"),
    ([response(302, location="https://evil.invalid/a.png")], "image_redirect_host_rejected"),
    ([response(302)], "image_redirect_missing_location"),
    ([response(302, location=IMG)], "image_redirect_loop"),
    ([response(200, b"x" * 101)], "image_size_limit"),
])
def test_download_image_fails_closed_and_removes_partial_file(monkeypatch, tmp_path, responses, code):
    fake_session(monkeypatch, responses)
    with pytest.raises(reddit.RedditImageError, match=code):
        reddit._download_image_sync(0, IMG, tmp_path, 100)
    assert list(tmp_path.iterdir()) == []


def test_preview_redirect_to_viewer_retries_native_cdn(monkeypatch, tmp_path):
    redir = response(302, location="https://www.reddit.com/media?url=example")
    session, _ = fake_session(monkeypatch, [redir, response(200, image_bytes())])
    result = reddit._download_image_sync(0, "https://preview.redd.it/example.png?x=1", tmp_path, 10000)
    assert Path(result.url).exists()
    assert session.get.call_args.args[0] == IMG


def test_gallery_worker_preserves_order_and_cleans_failure(monkeypatch, tmp_path):
    def download(index, url, directory, max_bytes, deadline):
        path = directory / f"reddit_gallery_{index}.png"
        path.write_bytes(b"data")
        return reddit.RedditImage(str(path), index=index)
    monkeypatch.setattr(reddit, "_download_image_sync", download)
    output = reddit._download_gallery_sync(gallery(), [IMG, IMG], tmp_path, 100)
    assert [item.index for item in output.media_list] == [0, 1]
    def fail(*args):
        raise RuntimeError("download failed")
    monkeypatch.setattr(reddit, "_download_image_sync", fail)
    with pytest.raises(RuntimeError):
        reddit._download_gallery_sync(gallery(), [IMG], tmp_path, 100)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_async_fetch_handles_invalid_direct_and_network_failure(monkeypatch):
    assert await reddit.fetch_reddit_post("https://evil.invalid/", None) == {"status": "invalid"}
    assert await reddit.fetch_reddit_post(IMG, None) == {"status": "direct"}
    monkeypatch.setattr(reddit, "_fetch_post_sync", Mock(side_effect=RuntimeError()))
    assert await reddit.fetch_reddit_post(POST, None) == {"status": "failed", "error": "RuntimeError"}
    monkeypatch.setattr(reddit, "_fetch_post_sync", Mock(return_value={"status": "ok"}))
    assert await reddit.fetch_reddit_post(POST, None) == {"status": "ok"}
