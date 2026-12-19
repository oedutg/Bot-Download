import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from handlers import collections as handler
from services.media import collection_flow as flow
from services.platforms import media_collections as media
from services.platforms import spotify_media
from services.media.collection_flow import CollectionEntry, CollectionListing

YT = "https://www.youtube.com/playlist?list=PL123456789"
SPOTIFY = "https://open.spotify.com/album/123ABC"


@pytest.mark.parametrize("url,expected", [
    (YT, YT), ("https://youtu.be/abcdefghijk?list=PL123456789", YT),
    ("https://music.youtube.com/watch?v=abc&list=PL123456789", "https://music.youtube.com/playlist?list=PL123456789"),
    ("https://www.youtube.com/watch?v=abc", None),
    ("https://example.invalid/playlist?list=PL123456789", None),
    ("https://user@youtube.com/playlist?list=PL123456789", None),
    ("https://youtube.com:999/playlist?list=PL123456789", None),
    ("https://youtube.com/channel/123?list=PL123456789", None),
    ("https://youtube.com/playlist?list=x", None),
    ("https://youtube.com:bad/playlist?list=PL123456789", None),
])
def test_youtube_collection_url_validation(url, expected):
    assert media.youtube_collection_url(url) == expected


@pytest.mark.parametrize("url,expected", [(YT, False), ("https://music.youtube.com/playlist?list=PL123456789", True),
    ("https://youtube.com/playlist?list=OLAK123456", True), ("https://example.invalid", False)])
def test_music_playlists_choose_audio(url, expected):
    assert media.youtube_collection_prefers_audio(url) == expected


@pytest.mark.parametrize("value,expected", [("0", 1), ("8", 8), ("999", 200), ("bad", 50)])
def test_collection_limit(monkeypatch, value, expected):
    monkeypatch.setenv("COLLECTION_MAX_ITEMS", value)
    assert media.collection_limit() == expected


@pytest.mark.parametrize("url,expected", [(SPOTIFY, SPOTIFY),
    ("spotify:album:123ABC", SPOTIFY), ("https://open.spotify.com/track/123ABC", None),
    ("https://user@open.spotify.com/album/123ABC", None), ("https://open.spotify.com:123/album/123ABC", None)])
def test_spotify_collection_url_validation(url, expected):
    assert media.spotify_collection_url(url) == expected


def make_factory(data):
    ydl = Mock()
    ydl.extract_info.return_value = data
    ctx = Mock()
    ctx.__enter__ = Mock(return_value=ydl)
    ctx.__exit__ = Mock(return_value=False)
    return Mock(return_value=ctx), ydl


def test_youtube_listing_preserves_order_repeated_tracks_and_unavailable_entries():
    listing = {"_type": "playlist", "id": "PL123456789", "title": "List", "playlist_count": 6,
               "entries": [{"id": "abcdefghijk", "title": "first"},
                           {"id": "abcdefghijk", "title": "repeat"},
                           {"id": "bcdefghijkl", "availability": "private"},
                           {"id": "cdefghijklm", "is_live": True}, None,
                           {"id": "defghijklmn"}]}
    factory, ydl = make_factory(listing)
    result = media.extract_youtube_listing(YT, 5, factory)
    assert result.total == 6 and result.limited
    assert [e.url for e in result.entries] == ["https://www.youtube.com/watch?v=abcdefghijk"] * 2 + [None] * 3
    assert factory.call_args.args[0]["playlistend"] == 6
    ydl.extract_info.assert_called_once_with(YT, download=False)


@pytest.mark.parametrize("payload", [None, {"_type": "video"}, {"_type": "playlist", "id": "wrong"}])
def test_youtube_listing_rejects_wrong_identity(payload):
    factory, _ = make_factory(payload)
    with pytest.raises(media.CollectionError):
        media.extract_youtube_listing(YT, 5, factory)


@pytest.mark.asyncio
async def test_youtube_listing_async_runs_metadata_in_thread(monkeypatch):
    listing = CollectionListing("test", [CollectionEntry("url")])
    fn = Mock(return_value=listing)
    monkeypatch.setattr(media, "extract_youtube_listing", fn)
    assert await media.get_youtube_collection(YT, limit=3) is listing
    fn.assert_called_once_with(YT, 3)


def embedded(entity):
    return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({
        "props": {"pageProps": {"state": {"data": {"entity": entity}}}}}) + "</script>"


def test_spotify_embed_is_partial_and_preserves_metadata():
    entity = {"uri": "spotify:album:123ABC", "name": "A", "trackCount": 4,
              "coverArt": {"sources": [{"url": "https://example.invalid/cover.jpg"}]},
              "trackList": [{"uri": "spotify:track:abc", "title": "A &amp; B", "subtitle": "Artist",
                             "duration": 60000}, {"uri": "spotify:episode:abc"}, {"uri": "spotify:track:def", "isPlayable": False}]}
    listing = media.parse_spotify_embed(embedded(entity), "album", "123ABC", 3)
    assert listing.partial and listing.limited and listing.total == 4
    assert [entry.url for entry in listing.entries] == ["https://open.spotify.com/track/abc", None, None]
    assert listing.entries[0].title == "A & B"
    assert listing.entries[0].metadata["duration"] == 60


@pytest.mark.parametrize("page", ["", '<script id="__NEXT_DATA__">bad</script>',
    embedded({"uri": "spotify:album:wrong"}), embedded({"uri": "spotify:album:123ABC"})])
def test_spotify_embed_malformed_or_wrong_identity(page):
    with pytest.raises(media.CollectionError):
        media.parse_spotify_embed(page, "album", "123ABC", 5)


def mock_session(responses):
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        response = responses.pop(0)
        ctx = AsyncMock()
        ctx.__aenter__.return_value = response
        return ctx
    return NS(get=Mock(side_effect=get)), calls


@pytest.mark.asyncio
async def test_spotify_api_paginates_using_trusted_endpoint(monkeypatch):
    metadata = {"id": "123ABC", "name": "Playlist"}
    page1 = {"items": [{"track": {"id": "abc", "name": "Track A"}}, {"is_local": True, "track": {"id": "def"}}],
             "total": 3, "next": "https://untrusted.invalid"}
    page2 = {"items": [{"item": {"id": "ghi", "name": "Track C"}}], "total": 3, "next": None}
    responses = [NS(status=200, payload=x) for x in (metadata, page1, page2)]
    session, calls = mock_session(responses)
    monkeypatch.setattr(spotify_media, "_get_token", AsyncMock(return_value="test-token"))
    monkeypatch.setattr(spotify_media, "_read_json_response", AsyncMock(side_effect=lambda response, _: response.payload))
    listing = await media._spotify_api_listing(session, "playlist", "123ABC", 5)
    assert [e.url for e in listing.entries] == ["https://open.spotify.com/track/abc", None, "https://open.spotify.com/track/ghi"]
    assert not listing.partial
    assert all(url.startswith("https://api.spotify.com/v1/") for url, _ in calls)
    assert calls[-1][1]["params"]["offset"] == 2


@pytest.mark.asyncio
async def test_spotify_api_falls_back_to_legacy_items_endpoint(monkeypatch):
    responses = [NS(status=200, payload={"id": "123ABC"}), NS(status=404),
                 NS(status=200, payload={"items": [], "total": 0})]
    session, calls = mock_session(responses)
    monkeypatch.setattr(spotify_media, "_get_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(spotify_media, "_read_json_response", AsyncMock(side_effect=lambda response, _: response.payload))
    listing = await media._spotify_api_listing(session, "playlist", "123ABC", 2)
    assert listing.entries == []
    assert calls[1][0].endswith("/items") and calls[2][0].endswith("/tracks")


@pytest.mark.asyncio
async def test_spotify_public_embed_fallback(monkeypatch):
    import aiohttp
    page = embedded({"uri": "spotify:album:123ABC", "trackList": [{"uri": "spotify:track:abc"}]})
    session, calls = mock_session([NS(status=200, text=AsyncMock(return_value=page))])
    ctx = AsyncMock()
    ctx.__aenter__.return_value = session
    monkeypatch.setattr(aiohttp, "ClientSession", Mock(return_value=ctx))
    monkeypatch.setattr(media, "_spotify_api_listing", AsyncMock(side_effect=media.CollectionError("no access")))
    listing = await media.get_spotify_collection(SPOTIFY, limit=1)
    assert listing.partial and listing.entries[0].url.endswith("/abc")
    assert calls[0][0] == "https://open.spotify.com/embed/album/123ABC"


@pytest.mark.asyncio
async def test_collection_flow_continues_over_unavailable_and_errors():
    listing = CollectionListing("test", [CollectionEntry("one"), CollectionEntry(None), CollectionEntry("two"),
                                         CollectionEntry("three"), CollectionEntry("four")])
    deliver = AsyncMock(side_effect=[True, RuntimeError("failed"), False, True])
    progress, on_error = AsyncMock(), AsyncMock()
    result = await flow.run_collection(listing, deliver, progress, lambda: False, on_error=on_error)
    assert (result.sent, result.failed, result.unavailable) == (2, 2, 1)
    assert progress.await_count == 5
    on_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_collection_stop_on_backpressure():
    listing = CollectionListing("test", [CollectionEntry("one"), CollectionEntry("two")])
    deliver = AsyncMock(side_effect=handler.DownloadQueueBusyError(3))
    result = await flow.run_collection(listing, deliver, AsyncMock(), lambda: False, stop_on=(handler.DownloadQueueBusyError,))
    assert result.stopped and result.failed == 1
    deliver.assert_awaited_once()


@pytest.mark.asyncio
async def test_cleanup_collection_only_removes_owned_files(tmp_path):
    for name in ("abc.mp3", "abc.part", "def.mp3"):
        (tmp_path / name).touch()
    remove = AsyncMock()
    await flow.cleanup_collection_audio(tmp_path, "../abc", remove)
    remove.assert_not_awaited()
    await flow.cleanup_collection_audio(tmp_path, "abc", remove)
    assert {call.args[0] for call in remove.await_args_list} == {str(tmp_path / "abc.mp3"), str(tmp_path / "abc.part")}


@pytest.fixture
def job(monkeypatch):
    monkeypatch.setattr(handler, "_jobs", {})
    monkeypatch.setattr(handler, "_owners", {})
    lease = Mock()
    for name in ("safe_edit_text", "update_info", "maybe_delete_user_message", "handle_download_error"):
        monkeypatch.setattr(handler, name, AsyncMock())
    monkeypatch.setattr(handler, "should_skip_duplicate_business_message", AsyncMock(return_value=False))
    monkeypatch.setattr(handler, "load_user_settings", AsyncMock(return_value={"delete_message": "off"}))
    monkeypatch.setattr(handler, "claim_message_request", AsyncMock(return_value=lease))
    msg = NS(from_user=NS(id=1), chat=NS(id=2), reply=AsyncMock(return_value=NS(message_id=3)))
    return msg, lease


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,audio", [("YouTube", False), ("YouTube", True), ("Spotify", True)])
async def test_collection_handler_delivers_items_and_releases_job(monkeypatch, job, kind, audio):
    from handlers import spotify, youtube
    msg, lease = job
    listing = CollectionListing("<Playlist>", [CollectionEntry("first", "<title>"), CollectionEntry(None)], 3, partial=True, limited=True)
    resolver = AsyncMock(return_value=listing)
    monkeypatch.setattr(handler, "get_spotify_collection" if kind == "Spotify" else "get_youtube_collection", resolver)
    fn = AsyncMock(return_value=True)
    if kind == "Spotify":
        monkeypatch.setattr(spotify, "process_spotify", fn)
    else:
        monkeypatch.setattr(youtube, "download_music" if audio else "download_video", fn)
    assert await handler.process_collection(msg, "playlist", platform=kind, audio=audio)
    assert fn.await_args.kwargs["collection_item"] and fn.await_args.kwargs["direct_url"] == "first"
    lease.mark_success.assert_called_once()
    lease.finish.assert_called_once()
    assert not handler._jobs and not handler._owners


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [True, False])
async def test_collection_handler_reports_empty_or_failed_metadata(monkeypatch, job, empty):
    msg, lease = job
    resolver = AsyncMock(return_value=CollectionListing("Empty", [])) if empty else AsyncMock(side_effect=RuntimeError())
    monkeypatch.setattr(handler, "get_youtube_collection", resolver)
    assert not await handler.process_collection(msg, "playlist", platform="YouTube")
    lease.finish.assert_called_once()
    lease.mark_success.assert_not_called()
    assert not handler._jobs


@pytest.mark.asyncio
@pytest.mark.parametrize("owner,chat,status,success", [(1, 2, 3, True), (9, 2, 3, False), (1, 9, 3, False), (1, 2, 9, False)])
async def test_collection_cancel_is_bound_to_owner_and_message(job, owner, chat, status, success):
    active = handler.Job(1, 2, None, "token", status_id=3)
    handler._jobs["token"] = active
    call = NS(data="collection:cancel:token", from_user=NS(id=owner), message=NS(chat=NS(id=chat), message_id=status), answer=AsyncMock())
    await handler.cancel_collection(call)
    assert active.cancelled.is_set() is success
    assert call.answer.await_args.kwargs["show_alert"] is True
