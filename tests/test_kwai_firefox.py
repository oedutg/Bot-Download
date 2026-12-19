import ctypes
import ctypes.util
import json
import sqlite3
import struct
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.platforms import kwai_firefox as ff


@pytest.mark.parametrize("version", [15, 16])
def test_read_profile_cookies_filters_domains_context_expiry(tmp_path, version, monkeypatch):
    database = tmp_path / "cookies.sqlite"
    expiry = 2000000000 * (1000 if version >= 16 else 1)
    with sqlite3.connect(database) as db:
        db.execute(f"PRAGMA user_version={version}")
        db.execute("CREATE TABLE moz_cookies(host, name, value, path, expiry, isSecure, originAttributes)")
        db.executemany("INSERT INTO moz_cookies VALUES (?, ?, ?, ?, ?, ?, ?)", [
            (".kwai.com", "session", "fake", "/", expiry, 1, ""),
            ("www.kwai.com", "expired", "fake", "/", 1, 1, ""),
            ("evilkwai.com", "evil", "fake", "/", expiry, 1, ""),
            (".kwai.com", "container", "fake", "/", expiry, 1, "^userContextId=1"),
            (".kwai.com", "newline", "bad\nvalue", "/", expiry, 1, ""),
        ])
    monkeypatch.setattr(ff.time, "time", lambda: 1800000000)
    jar = ff.load_kwai_cookies(str(tmp_path))
    assert [(c.name, c.expires, c.secure) for c in jar] == [("session", 2000000000, True)]
    assert database.exists()


def test_session_cookies_override_persistent(tmp_path, monkeypatch):
    record = {"host": ".kwai.com", "name": "session", "value": "old", "secure": True}
    monkeypatch.setattr(ff, "_persistent_cookies", lambda _: [record])
    monkeypatch.setattr(ff, "_session_cookies", lambda _: [
        dict(record, value="new", originAttributes={"userContextId": 0}),
        dict(record, value="private", originAttributes={"privateBrowsingId": 1}),
        dict(record, value="wrong", host="kwai.com.evil.invalid"),
        dict(record, name=""), dict(record, name=None), dict(record, value=None),
    ])
    assert [(c.name, c.value, c.discard) for c in ff.load_kwai_cookies(str(tmp_path))] == [("session", "new", True)]
    file = tmp_path / "not-directory"
    file.touch()
    with pytest.raises(ValueError):
        ff.load_kwai_cookies(str(file))


def test_newest_session_only(tmp_path, monkeypatch):
    import os
    old = tmp_path / "sessionstore.jsonlz4"
    directory = tmp_path / "sessionstore-backups"
    directory.mkdir()
    new = directory / "recovery.jsonlz4"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    os.utime(old, (1, 1))
    os.utime(new, (2, 2))
    decode = Mock(return_value={"cookies": [{"name": "current"}, None]})
    monkeypatch.setattr(ff, "_decode_session", decode)
    assert ff._session_cookies(tmp_path) == [{"name": "current"}]
    decode.assert_called_once_with(b"new")
    decode.return_value = {"cookies": "invalid"}
    with pytest.raises(ValueError, match="cookies"):
        ff._session_cookies(tmp_path)
    monkeypatch.setattr(ff, "MAX_STATE_BYTES", 1)
    with pytest.raises(ValueError, match="size"):
        ff._session_cookies(tmp_path)


@pytest.mark.parametrize("data", [b"", b"badheaderxxx", b"mozLz40\0" + struct.pack("<I", 0),
                                 b"mozLz40\0" + struct.pack("<I", 999999999)])
def test_invalid_session_lz4_header(data):
    with pytest.raises(ValueError):
        ff._decode_session(data)


def test_real_lz4_session_decode():
    libname = ctypes.util.find_library("lz4")
    if not libname:
        pytest.skip("liblz4 unavailable")
    lib = ctypes.CDLL(libname)
    raw = json.dumps({"cookies": [{"name": "test"}]}).encode()
    buffer = ctypes.create_string_buffer(len(raw) * 2)
    size = lib.LZ4_compress_default(raw, buffer, len(raw), len(buffer))
    payload = b"mozLz40\0" + struct.pack("<I", len(raw)) + buffer.raw[:size]
    assert ff._decode_session(payload) == {"cookies": [{"name": "test"}]}
    with pytest.raises(ValueError):
        ff._decode_session(payload[:14])


def test_locked_database_uses_temporary_copy(tmp_path, monkeypatch):
    database = tmp_path / "cookies.sqlite"
    database.write_bytes(b"test-db")
    (tmp_path / "cookies.sqlite-wal").write_bytes(b"test-wal")
    paths = []
    def read(path):
        paths.append(path)
        if path == database:
            raise sqlite3.OperationalError("locked")
        assert path.read_bytes() == b"test-db"
        assert Path(str(path) + "-wal").read_bytes() == b"test-wal"
        return [{"name": "sample"}]
    monkeypatch.setattr(ff, "_sqlite_cookies", read)
    assert ff._persistent_cookies(tmp_path) == [{"name": "sample"}]
    assert not paths[-1].exists()
    assert database.read_bytes() == b"test-db"


URL = "https://www.kwai.com/@tester/video/12345678"


@pytest.mark.parametrize("url", [URL + "?test=1", URL + "#abc", URL.replace("https", "http"),
                                URL.replace("www.kwai.com", "www.kwai.com.evil.invalid"),
                                URL.replace("12345678", "123"), URL.replace("/video/", "/other/")])
def test_fetch_rejects_noncanonical_url(monkeypatch, url):
    load = Mock()
    monkeypatch.setattr(ff, "load_kwai_cookies", load)
    assert ff.fetch_kwai_firefox_page(url, "/ignored") is None
    load.assert_not_called()


@pytest.mark.parametrize("failure", [None, "empty-cookie", "oversized-cookie", "redirect", "curl-failed", "oversized-page", "exception"])
def test_fetch_sends_cookie_only_in_stdin_and_never_follows_redirect(monkeypatch, failure):
    class Jar:
        def add_cookie_header(self, request):
            if failure != "empty-cookie":
                request.add_unredirected_header("Cookie", "session=" + ("x" * 65536 if failure == "oversized-cookie" else "fake"))
    monkeypatch.setattr(ff, "load_kwai_cookies", lambda _: Jar())
    def run(args, **kwargs):
        assert "session=fake" in kwargs["input"].decode()
        assert not any("session=fake" in arg for arg in args)
        assert "--location" not in args
        assert args[-1] == URL
        assert kwargs["timeout"] == 30
        if failure == "exception":
            raise OSError("test")
        output = Path(args[args.index("--output") + 1])
        output.write_bytes(b"x" * (ff.MAX_PAGE_BYTES + 1) if failure == "oversized-page" else b"<html>ok</html>")
        return SimpleNamespace(returncode=1 if failure == "curl-failed" else 0,
                               stdout=b"302" if failure == "redirect" else b"200")
    mocked = Mock(side_effect=run)
    monkeypatch.setattr(ff.subprocess, "run", mocked)
    assert ff.fetch_kwai_firefox_page(URL, "/ignored") == (None if failure else (URL, "<html>ok</html>"))
    if failure in {"empty-cookie", "oversized-cookie"}:
        mocked.assert_not_called()
