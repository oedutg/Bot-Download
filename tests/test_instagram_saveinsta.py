import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

from services.platforms import instagram_saveinsta as insta


def proxy(media_id, host="s.cdninstagram.com"):
    key = base64.urlsafe_b64encode(f"{media_id}_123".encode()).decode()
    url = f"https://{host}/image.jpg?" + urlencode({"ig_cache_key": key})
    token = base64.urlsafe_b64encode(json.dumps({"url": url}).encode()).decode()
    return "https://i.snapcdn.app/?token=header." + token + ".sig"


def item(kind, media_id="123", link=None):
    link = link or f"https://dl.snapcdn.app/{kind}-{media_id}"
    icon = "icon-dlvideo" if kind == "video" else ""
    label = "video" if kind == "video" else "image"
    return f'<li><img src="{proxy(media_id)}"><i class="{icon}"></i><a href="{link}">Download {label}</a></li>'


def test_album_order_and_exact_story():
    markup = item("photo", "123") + item("video", "456")
    assert insta.parse_media_links(markup) == [
        ("photo", "https://dl.snapcdn.app/photo-123"),
        ("video", "https://dl.snapcdn.app/video-456"),
    ]
    assert insta.parse_media_links(markup, "456") == [("video", "https://dl.snapcdn.app/video-456")]
    for story in ["789", "123"]:
        with pytest.raises(ValueError, match="uniquely"):
            insta.parse_media_links(markup + item("photo", "123"), story)


@pytest.mark.parametrize("url", ["http://dl.snapcdn.app/file", "https://dl.snapcdn.app.evil.invalid/file",
                                "https://user@dl.snapcdn.app/file", "https://dl.snapcdn.app:444/file"])
def test_media_link_rejects_untrusted_destinations(url):
    with pytest.raises(ValueError, match="without a media link"):
        insta.parse_media_links(item("photo", link=url))


@pytest.mark.parametrize("link", ["https://i.snapcdn.app/?token=x", "https://evil.invalid/",
                                 proxy("not_numeric"), proxy("123", "evil.invalid")])
def test_invalid_story_identity(link):
    assert insta._proxy_media_id(link) is None


def test_structured_caption_identity_and_normalization():
    def context(shortcode, desc):
        return json.dumps(json.dumps({"context": {"shortcode": shortcode}, "gql_data": {
            "shortcode_media": {"shortcode": shortcode, "owner": {"username": "tester"},
                                "edge_media_to_caption": {"edges": [{"node": {"text": desc}}]}}
        }}))
    markup = '"contextJSON":' + context("wrong", "not this") + ', "contextJSON":' + context("abc", "first\\nsecond")
    assert insta.parse_embed_metadata(markup, "abc") == {"description": "first\nsecond", "author": "tester"}
    assert insta.parse_embed_metadata(markup, "other") == {}


def test_embed_caption_excludes_comments_and_author():
    html = ('<a data-log-event="mediaClick" href="/p/abc/">link</a>'
            '<div class="Caption"><a class="CaptionUsername" href="/tester/">tester</a>'
            'hello<br>world<img src="image"><span class="CaptionComments">ignore</span>'
            '<script>ignore</script></div><div>other</div>')
    assert insta.parse_embed_metadata(html, "abc") == {"description": "hello\nworld", "author": "tester"}
    assert insta.parse_embed_metadata(html, "wrong") == {}


@pytest.mark.parametrize("url", ["http://instagram.com/p/abc", "https://instagram.com.evil.invalid/p/abc",
                                "https://user@instagram.com/p/abc", "https://instagram.com:444/p/abc",
                                "https://instagram.com/stories/tester", "https://instagram.com/stories/highlights/123"])
def test_invalid_download_url(monkeypatch, tmp_path, url):
    curl = Mock()
    monkeypatch.setattr(insta, "_curl", curl)
    assert insta.download_saveinsta(url, str(tmp_path)) == []
    assert insta.fetch_post_metadata(url) == {}
    curl.assert_not_called()


def test_fetch_metadata_canonical_url(monkeypatch):
    curl = Mock(return_value='<a data-log-event="mediaClick" href="/p/abc/"></a><div class="Caption">hello</div>')
    monkeypatch.setattr(insta, "_curl", curl)
    assert insta.fetch_post_metadata("https://instagram.com/reel/abc/?igsh=sample")["description"] == "hello"
    curl.assert_called_once_with("https://www.instagram.com/p/abc/embed/captioned/", timeout=12)


@pytest.mark.parametrize("kind,expected_duration", [("photo", 0), ("video", 8)])
def test_probe(monkeypatch, kind, expected_duration):
    run = Mock(return_value=SimpleNamespace(stdout=json.dumps({"streams": [{"width": 720, "height": 1280}],
                                                               "format": {"duration": "8.9"}})))
    monkeypatch.setattr(insta.subprocess, "run", run)
    assert insta._probe("test.mp4", kind) == {"width": 720, "height": 1280, "duration": expected_duration}
    assert run.call_args.kwargs["timeout"] == 15
    run.return_value.stdout = "{}"
    with pytest.raises(ValueError, match="invalid media"):
        insta._probe("test.mp4", kind)


def test_curl_security_and_failure(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="image/jpeg"))
    monkeypatch.setattr(insta.subprocess, "run", run)
    assert insta._curl("https://example.invalid/", data={"q": "test video"}, destination="/tmp/example") == "image/jpeg"
    args = run.call_args.args[0]
    assert args[args.index("--proto-redir")+1] == "=https"
    assert run.call_args.kwargs["input"] == "q=test+video"
    run.return_value.returncode = 7
    with pytest.raises(RuntimeError, match="exit 7"):
        insta._curl("https://example.invalid/")


@pytest.mark.parametrize("url,story", [("https://instagram.com/reels/abc/?test=1", None),
                                      ("https://instagram.com/stories/tester/456", "456")])
def test_download_media_verified_type_and_order(monkeypatch, tmp_path, url, story):
    calls = []
    def curl(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/en1"):
            return 'k_exp="expiry"; k_token="verification"'
        if url.endswith("/userverify"):
            return '{"token":"sample"}'
        if url.endswith("/ajaxSearch"):
            return json.dumps({"status": "ok", "data": item("photo", "123") + item("video", "456")})
        Path(kwargs["destination"]).write_bytes(b"mock-media")
        return "video/mp4" if "/video-" in url else "image/jpeg"
    monkeypatch.setattr(insta, "_curl", curl)
    monkeypatch.setattr(insta, "_probe", Mock(return_value={"width": 1, "height": 2, "duration": 3}))
    media = insta.download_saveinsta(url, str(tmp_path))
    assert [m["type"] for m in media] == (["video"] if story else ["photo", "video"])
    assert all(Path(m["url"]).exists() for m in media)
    assert calls[1][1]["data"]["url"] == ("https://www.instagram.com/stories/tester/" if story else "https://www.instagram.com/reel/abc/")
    assert calls[2][1]["data"]["cftoken"] == "sample"


@pytest.mark.parametrize("responses,error", [
    ([""], "tokens missing"),
    (['k_exp="x"; k_token="y"', "{}"], "verification failed"),
    (['k_exp="x"; k_token="y"', '{"token":"x"}', '{"status":"error"}'], "search failed"),
])
def test_provider_response_errors(monkeypatch, tmp_path, responses, error):
    monkeypatch.setattr(insta, "_curl", Mock(side_effect=responses))
    with pytest.raises(ValueError, match=error):
        insta.download_saveinsta("https://instagram.com/p/test", str(tmp_path))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["content-type", "empty", "probe"])
def test_partial_album_cleanup(monkeypatch, tmp_path, failure):
    def curl(url, **kwargs):
        if url.endswith("/en1"):
            return 'k_exp="x"; k_token="y"'
        if url.endswith("/userverify"):
            return '{"token":"x"}'
        if url.endswith("/ajaxSearch"):
            return json.dumps({"status": "ok", "data": item("photo") + item("video")})
        if "/photo-" in url:
            Path(kwargs["destination"]).write_bytes(b"image")
            return "image/jpeg"
        if failure != "empty":
            Path(kwargs["destination"]).write_bytes(b"video")
        return "text/html" if failure == "content-type" else "video/mp4"
    monkeypatch.setattr(insta, "_curl", curl)
    probe = Mock(return_value={})
    if failure == "probe":
        probe.side_effect = [{}, ValueError("probe failed")]
    monkeypatch.setattr(insta, "_probe", probe)
    with pytest.raises(ValueError):
        insta.download_saveinsta("https://instagram.com/p/test", str(tmp_path))
    assert not list(tmp_path.iterdir())
