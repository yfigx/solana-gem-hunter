"""Единый язык бота и панели (ru/en). Перевод ru -> en по таблице подстрок i18n_en.json (та же, что в панели)."""
import json
import os

import db

_PAIRS: list[list[str]] = []
LANG = "ru"


def _load() -> None:
    if not _PAIRS:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n_en.json"), encoding="utf-8") as f:
            web = json.load(f)
        from i18n_bot import BOT_PAIRS
        merged = [[k, v] for k, v in BOT_PAIRS.items()] + web
        merged.sort(key=lambda p: -len(p[0]))  # длинные фразы первыми, чтобы короткие не ломали их
        _PAIRS.extend(merged)


def init() -> None:
    global LANG
    LANG = "en" if db.kv_get("lang") == "en" else "ru"


def set_lang(lang: str) -> str:
    global LANG
    LANG = "en" if lang == "en" else "ru"
    db.kv_set("lang", LANG)
    return LANG


def tr(text):
    if LANG != "en" or not isinstance(text, str):
        return text
    _load()
    for ru, en in _PAIRS:
        text = text.replace(ru, en)
    return text
