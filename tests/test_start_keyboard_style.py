import pytest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from keyboards import inline_keyboards as kb


@pytest.mark.parametrize("lang,label", [("pt-BR", "⚡ Modo inline"), ("en", "⚡ Try inline")])
def test_start_highlights_only_inline_and_preserves_links(lang, label):
    rows = kb.start_keyboard("ExampleBot", lang=lang).model_dump(exclude_none=True)["inline_keyboard"]
    assert [len(row) for row in rows] == [1, 1, 2]
    inline, settings, share, group = [item for row in rows for item in row]
    assert inline["text"] == label
    assert inline["switch_inline_query_current_chat"] == ""
    if "style" in InlineKeyboardButton.model_fields:
        assert inline["style"] == "primary"
    assert settings["callback_data"] == "back_to_settings"
    assert share["url"].startswith("https://t.me/share/url?")
    assert group["url"] == "https://t.me/ExampleBot?startgroup=true"
    assert all("style" not in item for item in (settings, share, group))


def test_start_works_when_sdk_lacks_style(monkeypatch):
    class OldButton:
        model_fields = {}
        def __new__(cls, **data):
            assert "style" not in data
            return InlineKeyboardButton(**data)

    monkeypatch.setattr(kb, "InlineKeyboardButton", OldButton)
    assert isinstance(kb.start_keyboard(), InlineKeyboardMarkup)
