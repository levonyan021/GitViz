"""Tiny i18n layer. Source strings are Russian; `tr()` returns the English text when lang == "en"."""
from __future__ import annotations

_lang = "ru"


def set_lang(code: str) -> None:
    global _lang
    _lang = code if code in ("ru", "en") else "ru"


def lang() -> str:
    return _lang


def tr(text: str, *args) -> str:
    """Translate `text` (Russian source). `{0}`, `{1}` placeholders are filled from args."""
    if _lang == "en":
        from .translations_en import EN
        text = EN.get(text, text)
    return text.format(*args) if args else text
