"""Regression cases for real Facebook photo/album gallery-dl JSON messages."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest

from services.platforms import facebook_media, universal_extractor


POST_ID = "1726664292157547"
URL = f"https://www.facebook.com/100044419778231/posts/{POST_ID}/"
IDS = (
    "1726663952157581",
    "1726664042157572",
    "1726664032157573",
    "1726663962157580",
    "1726663955490914",
)
TEXT = (
    "🚨 Flamengo tem três desfalques confirmados para enfrentar o Estudiantes. "
    "❌ Arrascaeta; ❌ Danilo; ❌ Evertton Araújo; ⚠️ Saúl."
)


def album_messages(ids=IDS, text=TEXT):
    """gallery-dl v1.32.14 emits Directory + Url for each album photo."""
    messages = []
    for index, photo_id in enumerate(ids):
        meta = {
            "id": photo_id,
            "set_id": f"pcb.{POST_ID}",
            "first_photo_id": ids[0],
            "post_photo": f"https://www.facebook.com/photo/?fbid={ids[0]}&set=pcb.{POST_ID}",
            "post_text": text,
            "caption": "",
            "num": index + 1,
            "next_photo_id": ids[index + 1] if index + 1 < len(ids) else ids[0],
            "extension": "png",
            "username": "Coluna do Fla / Flamengo",
        }
        messages.append([2, dict(meta)])
        messages.append([3, f"https://example-cdn.invalid/{photo_id}.png", dict(meta)])
    return messages


def test_album_parses_only_url_messages_and_preserves_order_and_post_text():
    data = album_messages()
    record = facebook_media._facebook_profile_post_json(data, URL)
    assert record == {"ids": IDS, "description": TEXT}
    assert len(record["ids"]) == 5


@pytest.mark.parametrize("change", [
    lambda rows: rows[3][2].update(id=IDS[0]),
    lambda rows: rows[3][2].update(set_id="pcb.999999999999"),
    lambda rows: rows[3][2].update(post_photo="https://www.facebook.com/photo/?fbid=12345678"),
    lambda rows: rows[3][2].update(first_photo_id="12345678"),
    lambda rows: rows[3][2].update(num=7),
    lambda rows: rows[3][2].update(next_photo_id="12345678"),
    lambda rows: rows[3][2].update(post_text="Texto de outra publicação"),
])
def test_album_rejects_conflicting_media_metadata(change):
    data = album_messages()
    change(data)
    assert facebook_media._facebook_profile_post_json(data, URL) is None


def test_album_rejects_error_record_even_when_other_photos_exist():
    data = album_messages()
    data.append([-1, {"error": "AuthRequired", "message": "Login required"}])
    assert facebook_media._facebook_profile_post_json(data, URL) is None


def test_album_rejects_truncated_sequence_with_unseen_next_id():
    data = album_messages()
    data[-1][2]["next_photo_id"] = "999999999999"
    assert facebook_media._facebook_profile_post_json(data, URL) is None


def test_album_rejects_wrong_publication_url():
    assert facebook_media._facebook_profile_post_json(
        album_messages(),
        "https://www.facebook.com/100044419778231/posts/999999999999/",
    ) is None


def test_album_paths_follow_preflight_order_not_filesystem_order():
    paths = [f"/tmp/gallery/{photo_id}.png" for photo_id in reversed(IDS)]
    assert facebook_media._order_facebook_photo_paths(paths, IDS) == [
        f"/tmp/gallery/{photo_id}.png" for photo_id in IDS
    ]


def test_single_photo_ignores_unrelated_post_text_and_keeps_photo_caption():
    single = "1577004777801677"
    src = {
        "id": single,
        "set_id": "",
        "post_photo": f"https://www.facebook.com/photo/?fbid={single}",
        "post_text": "Mr. Worldwide back in the 305 — Pitbull",
        "caption": "Do lixo à organização! Transforme a embalagem em um cestinho.",
        "num": 1,
        "next_photo_id": "999999999999",  # Navigation to other photos is not an album.
    }
    url = "https://www.facebook.com/100064765086437/posts/1577004794468342/"
    assert facebook_media._facebook_profile_post_json(
        [[2, dict(src)], [3, "https://example.invalid/photo.png", src]], url
    ) == {
        "ids": (single,),
        "description": "Do lixo à organização! Transforme a embalagem em um cestinho.",
    }


def test_single_photo_with_no_photo_caption_drops_untrusted_post_text():
    single = "1577004777801677"
    src = {
        "id": single,
        "set_id": "",
        "post_photo": f"https://www.facebook.com/photo/?fbid={single}",
        "post_text": "Mr. Worldwide back in the 305 — Pitbull",
        "caption": "",
    }
    url = "https://www.facebook.com/100064765086437/posts/1577004794468342/"
    assert facebook_media._facebook_profile_post_json(
        [[2, dict(src)], [3, "https://example.invalid/photo.png", src]], url,
    ) == {"ids": (single,), "description": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("caption, expected", [
    ("Do lixo à organização! Transforme uma embalagem em um cestinho!",
     "Do lixo à organização! Transforme uma embalagem em um cestinho!"),
    ("", ""),
])
async def test_gallery_first_single_photo_never_uses_unrelated_post_text(
    monkeypatch, tmp_path, caption, expected,
):
    photo_id = "1577004777801677"
    media_dir = tmp_path / "gdl_test"
    media_dir.mkdir()
    photo_path = media_dir / f"{photo_id}.jpg"
    photo_path.write_bytes(b"fake photo")
    (media_dir / f"{photo_id}.jpg.json").write_text(json.dumps({
        "id": photo_id,
        "post_photo": f"https://www.facebook.com/photo/?fbid={photo_id}",
        "set_id": "",
        "caption": caption,
        "post_text": "Mr. Worldwide back in the 305 — Pitbull",
        "title": "Photos from some Facebook post",
    }))
    proc = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(return_value=(b"", b"")),
    )
    monkeypatch.setattr(
        universal_extractor.asyncio, "create_subprocess_exec",
        AsyncMock(return_value=proc),
    )
    url = "https://www.facebook.com/100064765086437/posts/1577004794468342/"
    result = await universal_extractor._download_with_gallery_dl(
        url, str(tmp_path), "test", facebook_gallery_public_unverified=True,
    )
    assert result is not None
    assert len(result.media_list) == 1
    assert result.description == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("source_id", [POST_ID, "999999999999"])
async def test_album_preflight_reads_only_requested_post_from_first_page(monkeypatch, source_id):
    import asyncio

    attachments = [{"media": {"__typename": "Photo", "id": ident}} for ident in (*IDS, IDS[0])]
    document = {"__typename": "Story", "post_id": source_id,
                "attachments": attachments, "message": {"text": TEXT}}
    misleading = dict(document, post_id=POST_ID, message={"text": "Unrelated later response"})

    async def spawn(*args, cwd, **kwargs):
        Path(cwd, "01_page.txt").write_text(
            f'<script type="application/json">{json.dumps(document)}</script>', encoding="utf-8",
        )
        Path(cwd, "02_page.txt").write_text(
            f'<script type="application/json">{json.dumps(misleading)}</script>', encoding="utf-8",
        )
        assert kwargs["stdout"] == asyncio.subprocess.DEVNULL
        return SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(None, None)))

    process = AsyncMock(side_effect=spawn)
    monkeypatch.setattr(facebook_media.asyncio, "create_subprocess_exec", process)
    record = await facebook_media._facebook_profile_post_metadata(URL, "/firefox/test")
    if source_id == POST_ID:
        assert record == {"ids": IDS, "description": TEXT, "source_post_id": POST_ID}
    else:
        assert record is None
    assert "--cookies-from-browser" in process.await_args.args


def _write_photo(directory, photo_id, *, sidecar=None, data=b"nonempty image", ext=".png"):
    path = Path(directory, photo_id + ext)
    path.write_bytes(data)
    Path(str(path) + ".json").write_text(
        json.dumps(sidecar if sidecar is not None else {"id": photo_id}), encoding="utf-8",
    )
    return SimpleNamespace(type="photo", url=str(path), index=99)


@pytest.mark.asyncio
@pytest.mark.parametrize(("post_caption", "download_caption"), [
    (TEXT, TEXT), (TEXT, "Photos from an unrelated post"), ("", "Photos from an unrelated post"),
])
async def test_verified_album_uses_only_post_bound_caption_and_exact_photos(
    monkeypatch, tmp_path, post_caption, download_caption,
):
    monkeypatch.delenv("FACEBOOK_ALBUM_BROWSER", raising=False)
    monkeypatch.setattr(
        facebook_media, "_facebook_profile_post_metadata",
        AsyncMock(return_value={"ids": IDS, "description": post_caption, "source_post_id": POST_ID}),
    )

    async def download(url, directory, _post_id, **kwargs):
        photo_id, = parse_qs(urlsplit(url).query)["fbid"]
        assert kwargs["facebook_browser_profile"] == "/firefox/test"
        return SimpleNamespace(
            description=download_caption, media_list=[_write_photo(directory, photo_id)],
        )

    gallery = AsyncMock(side_effect=download)
    final = await facebook_media._download_facebook_profile_post_photos(
        URL, str(tmp_path), "test", browser_profile="/firefox/test", gallery_downloader=gallery,
    )
    assert final.description == post_caption
    assert [Path(item.url).stem for item in final.media_list] == list(IDS)
    assert [item.index for item in final.media_list] == list(range(len(IDS)))
    assert gallery.await_count == len(IDS)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["empty", "wrong-extension", "wrong-id", "wrong-post"])
async def test_direct_photo_does_not_deliver_unverified_file(monkeypatch, tmp_path, bad):
    monkeypatch.delenv("FACEBOOK_ALBUM_BROWSER", raising=False)
    monkeypatch.setattr(
        facebook_media, "_facebook_profile_post_metadata",
        AsyncMock(return_value={
            "ids": (IDS[0],), "description": TEXT, "source_post_id": "123" if bad == "wrong-post" else POST_ID,
        }),
    )

    async def download(url, directory, _post_id, **kwargs):
        return SimpleNamespace(description="unverified", media_list=[_write_photo(
            directory, IDS[0], data=b"" if bad == "empty" else b"image",
            ext=".txt" if bad == "wrong-extension" else ".png",
            sidecar={"id": "999"} if bad == "wrong-id" else None,
        )])

    gallery = AsyncMock(side_effect=download)
    assert await facebook_media._download_facebook_profile_post_photos(
        URL, str(tmp_path), "test", browser_profile=None, gallery_downloader=gallery,
    ) is None
    if bad == "wrong-post":
        gallery.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmed_single_photo_skips_browser_album_probe(monkeypatch, tmp_path):
    monkeypatch.setenv("FACEBOOK_ALBUM_BROWSER", "1")
    monkeypatch.setattr(
        facebook_media, "_facebook_profile_post_metadata",
        AsyncMock(return_value={"ids": (IDS[0],), "description": TEXT, "source_post_id": POST_ID}),
    )
    probe = AsyncMock(return_value=IDS)
    monkeypatch.setattr(facebook_media, "_fb85_chrome_post_photos", probe)

    async def download(url, directory, _post_id, **kwargs):
        return SimpleNamespace(description="", media_list=[_write_photo(directory, IDS[0])])

    result = await facebook_media._download_facebook_profile_post_photos(
        URL, str(tmp_path), "test", browser_profile="/firefox/test", gallery_downloader=download,
    )
    assert result.description == TEXT
    probe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["verified", "wrong-prefix", "wrong-sidecar", "no-profile"])
async def test_browser_album_requires_verified_same_post_and_sorts_all_photos(monkeypatch, tmp_path, case):
    ids = tuple(str(1726663952157581 + index) for index in range(18))
    monkeypatch.setenv("FACEBOOK_ALBUM_BROWSER", "1")
    monkeypatch.setattr(facebook_media, "_facebook_profile_post_metadata", AsyncMock(return_value=None))
    probe = AsyncMock(return_value=(("999",) + ids[1:4]) if case == "wrong-prefix" else ids[:4])
    monkeypatch.setattr(facebook_media, "_fb85_chrome_post_photos", probe)
    monkeypatch.setattr(facebook_media, "_fb85_gallery_json", AsyncMock(return_value=album_messages(ids)))

    async def download(url, directory, _post_id, **kwargs):
        assert kwargs["facebook_expected_photo_ids"] == ids
        assert kwargs["facebook_album_max"] >= 18
        parent = Path(directory, f"Photos (pcb.{POST_ID})")
        parent.mkdir()
        result = []
        for ident in reversed(ids):
            set_id = "pcb.999" if ident == ids[-1] and case == "wrong-sidecar" else f"pcb.{POST_ID}"
            result.append(_write_photo(parent, ident, sidecar={"id": ident, "set_id": set_id}))
        return SimpleNamespace(description="Unverified gallery caption", media_list=result)

    gallery = AsyncMock(side_effect=download)
    result = await facebook_media._download_facebook_profile_post_photos(
        URL, str(tmp_path), "test",
        browser_profile=None if case == "no-profile" else "/firefox/test",
        gallery_downloader=gallery,
    )
    if case == "verified":
        assert result.facebook_browser_album is True
        assert result.description == ""
        assert [Path(item.url).stem for item in result.media_list] == list(ids)
        assert [item.index for item in result.media_list] == list(range(len(ids)))
    else:
        assert result is None
    if case in {"wrong-prefix", "no-profile"}:
        gallery.assert_not_awaited()
    if case == "no-profile":
        probe.assert_not_awaited()


def test_verified_album_sidecars_must_match_post_identity_and_photo_ids(tmp_path):
    parent = tmp_path / f"Photos (pcb.{POST_ID})"
    parent.mkdir()
    paths = []
    for photo_id in IDS:
        photo = parent / f"{photo_id}.png"
        photo.write_bytes(b"fake image bytes")
        (parent / f"{photo_id}.png.json").write_text(
            json.dumps({"id": photo_id, "set_id": f"pcb.{POST_ID}"})
        )
        paths.append(str(photo))

    assert facebook_media._verified_facebook_profile_photos(URL, paths, IDS)
    assert not facebook_media._verified_facebook_profile_photos(
        URL, paths, IDS[:-1] + ("999999999999",)
    )
    (parent / f"{IDS[2]}.png.json").write_text(
        json.dumps({"id": IDS[2], "set_id": "pcb.999999999999"})
    )
    assert not facebook_media._verified_facebook_profile_photos(URL, paths, IDS)
