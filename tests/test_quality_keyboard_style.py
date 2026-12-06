import pytest
from aiogram.types import InlineKeyboardButton

from keyboards import inline_keyboards as kb


@pytest.mark.parametrize("lang,word", [("pt-BR", "Recomendada"), ("en", "Recommended")])
@pytest.mark.parametrize("selected", ["best", "balanced", "saver", None])
def test_quality_highlight_preserves_saved_selection_and_callbacks(lang, word, selected):
    buttons = [row[0] for row in kb.return_field_keyboard("video_quality", selected, lang).inline_keyboard]
    assert [item.callback_data for item in buttons] == [
        "setting:video_quality:best", "setting:video_quality:balanced",
        "setting:video_quality:saver", "settings_cat:media",
    ]
    assert "720p" in buttons[1].text and word in buttons[1].text
    styles = [item.model_dump(exclude_none=True).get("style") for item in buttons]
    assert styles == [None, "primary" if "style" in InlineKeyboardButton.model_fields else None, None, None]
    assert [b.callback_data for b in buttons if b.text.startswith("✅")] == [
        f"setting:video_quality:{selected or 'best'}"
    ]


def test_quality_keyboard_can_build_without_aiogram_style(monkeypatch):
    class OldButton:
        model_fields = {"text": None, "callback_data": None}
        def __new__(cls, *, text, callback_data):
            return InlineKeyboardButton(text=text, callback_data=callback_data)

    monkeypatch.setattr(kb, "InlineKeyboardButton", OldButton)
    row = kb.return_field_keyboard("video_quality", "best").inline_keyboard[1]
    assert "Recomendada" in row[0].text
    assert "style" not in row[0].model_dump(exclude_none=True)


def test_audio_settings_stay_neutral():
    buttons = [row[0] for row in kb.return_field_keyboard("audio_format", "mp3").inline_keyboard]
    assert all("style" not in item.model_dump(exclude_none=True) for item in buttons)
