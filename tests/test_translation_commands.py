import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from handlers import commands as cmd, user


@pytest.mark.parametrize("value,expected", [
    (" PT_br ", "pt-BR"), ("en", "en"), ("zh-Hant", "zh-HANT"), ("", None),
    ("--help", None), ("en; ls", None), ("en us", None), ("123", None),
])
def test_language_argument_validation(value, expected):
    assert cmd._normalize_translation_language(value) == expected


@pytest.mark.parametrize("line,expected", [("", True), ("https://example.invalid", True),
    ("@account", True), ("📸 Photographer", True), ("🗞 Source", True),
    ("@account wrote a message", False), ("Normal text", False)])
def test_translation_preserves_links_and_credits(line, expected):
    assert cmd._should_preserve_translation_line(line) == expected


def test_clean_translation_input_drops_bot_footer_only():
    assert cmd._clean_translation_input("Title\n\nText\nPowered by Save Video DL Bot") == "Title\n\nText"
    assert cmd._clean_translation_input("") == ""


@pytest.mark.parametrize("text,max_chars", [("first second third fourth", 8), ("x"*30, 8),
    ("paragraph\n\nsecond paragraph", 15), ("", 5)])
def test_translate_chunks_keep_words_where_possible(text, max_chars):
    chunks = cmd._translation_chunks(text, max_chars)
    assert all(len(x) <= max_chars for x in chunks)
    assert "".join("".join(chunks).split()) == "".join(text.split())


@pytest.mark.asyncio
@pytest.mark.parametrize("output,source", [(b"Detected language\nen", "en"), (b"pt_BR", "pt-BR"), (b"unknown language!", "AUTO")])
async def test_language_identification_handles_shell_output(monkeypatch, output, source):
    proc = NS(communicate=AsyncMock(return_value=(output, b"warning")))
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(cmd.asyncio, "create_subprocess_exec", spawn)
    assert await cmd._identify_translation_language("trans", "sample") == source
    assert "-identify" in spawn.await_args.args


@pytest.mark.asyncio
async def test_identify_timeout_terminates_process(monkeypatch):
    proc = NS(communicate=AsyncMock(side_effect=[asyncio.TimeoutError(), (b"", b"")]), kill=Mock())
    monkeypatch.setattr(cmd.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    assert await cmd._identify_translation_language("trans", "sample") == "AUTO"
    proc.kill.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("source,expected", [("en", "en:pt-BR"), ("AUTO", ":pt-BR")])
async def test_translation_uses_argv_not_shell(monkeypatch, source, expected):
    proc = NS(communicate=AsyncMock(return_value=(b"translated", b"warning")), returncode=0)
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(cmd.asyncio, "create_subprocess_exec", spawn)
    text = "Hello; $(echo example)"
    assert await cmd._translate_text_chunk("trans", text, source, "pt-BR") == "translated"
    assert spawn.await_args.args[-2:] == (expected, text)


@pytest.mark.asyncio
@pytest.mark.parametrize("code,output", [(1, b"error"), (0, b"")])
async def test_translation_rejects_failed_shell_output(monkeypatch, code, output):
    proc = NS(communicate=AsyncMock(return_value=(output, b"")), returncode=code)
    monkeypatch.setattr(cmd.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(RuntimeError):
        await cmd._translate_text_chunk("trans", "hello", "en", "pt")


@pytest.mark.asyncio
async def test_translation_timeout_terminates_process(monkeypatch):
    proc = NS(communicate=AsyncMock(side_effect=[asyncio.TimeoutError(), (b"", b"")]), returncode=None, kill=Mock())
    monkeypatch.setattr(cmd.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(asyncio.TimeoutError):
        await cmd._translate_text_chunk("trans", "hello", "en", "pt")
    proc.kill.assert_called_once()


@pytest.mark.asyncio
async def test_translate_long_text_preserves_paragraphs_links_and_mentions(monkeypatch):
    translate = AsyncMock(side_effect=lambda bin, text, source, target: text.upper())
    monkeypatch.setattr(cmd, "_translate_text_chunk", translate)
    result = await cmd._translate_long_text("trans", "First\nhttps://example.invalid\nSecond\n\n📸 Credit\n@account", "en", "pt")
    assert result == "FIRST\nhttps://example.invalid\nSECOND\n\n📸 Credit\n@account"
    assert translate.await_count == 2
    assert await cmd._translate_long_text("trans", "", "en", "pt") == ""


@pytest.fixture
def translation(monkeypatch):
    monkeypatch.setattr(cmd, "is_banned", AsyncMock(return_value=False))
    monkeypatch.setattr(user.db, "get_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(cmd.shutil, "which", Mock(return_value="/fake/trans"))
    monkeypatch.setattr(cmd, "_identify_translation_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(cmd, "_translate_long_text", AsyncMock(return_value="Translated"))
    monkeypatch.setattr(cmd, "get_bot_username", AsyncMock(return_value="bot"))
    monkeypatch.setattr(user, "send_analytics", AsyncMock())
    return NS(from_user=NS(id=7, language_code="en"), chat=NS(id=9, type="private"),
              text="", caption=None, reply_to_message=None, reply=AsyncMock(), answer=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("text,expected", [
    ("/trad", "translation_usage"), ("/trad --bad hi", "translation_invalid_language"),
    ("/trad en", "translation_usage"),
])
async def test_translate_command_rejects_missing_or_invalid_input(translation, text, expected):
    translation.text = text
    await cmd.translate_command(translation)
    assert translation.reply.await_args.args[0] == getattr(cmd.bm, expected)(lang="en")
    cmd._translate_long_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_translate_command_rejects_oversized_input(translation):
    translation.text = "/trad en " + "a" * (cmd._TRAD_MAX_INPUT + 1)
    await cmd.translate_command(translation)
    assert translation.reply.await_args.args[0] == cmd.bm.translation_text_too_long(cmd._TRAD_MAX_INPUT, lang="en")


@pytest.mark.asyncio
async def test_translate_command_reports_missing_executable(translation):
    translation.text = "/trad pt hello"
    cmd.shutil.which.return_value = None
    await cmd.translate_command(translation)
    assert translation.reply.await_args.args[0] == cmd.bm.translation_service_unavailable(lang="en")


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [True, False])
async def test_translate_command_replies_to_correct_message(translation, reply):
    if reply:
        translation.text = "/trad pt"
        original = NS(text="Hello", caption=None, reply=AsyncMock())
        translation.reply_to_message = original
    else:
        translation.text = "/trad pt Hello"
        original = translation
    await cmd.translate_command(translation)
    assert "Translated" in original.reply.await_args.args[0]
    assert original.reply.await_args.kwargs["parse_mode"] == "HTML"
    assert cmd._translate_long_text.await_args.args[-1] == "pt"


@pytest.mark.asyncio
@pytest.mark.parametrize("error,expected", [(None, "translation_failed"), (RuntimeError("failure"), "translation_error")])
async def test_translate_command_handles_no_result_or_failure(translation, error, expected):
    translation.text = "/trad pt hello"
    cmd._translate_long_text.return_value = ""
    cmd._translate_long_text.side_effect = error
    await cmd.translate_command(translation)
    assert translation.reply.await_args.args[0] == getattr(cmd.bm, expected)(lang="en")


@pytest.mark.asyncio
async def test_translate_command_splits_large_output(translation):
    translation.text = "/trad pt Hello"
    cmd._translate_long_text.return_value = "A" * 6200
    await cmd.translate_command(translation)
    assert translation.reply.await_count == 1
    assert translation.answer.await_count == 2
