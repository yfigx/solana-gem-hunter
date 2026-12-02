"""LLM-анализ нарративов через CheapDev (OpenAI-совместимый Chat Completions).

Ключ берётся из CHEAPDEV_API_KEY, модель из LLM_MODEL. Без ключа возвращается понятная ошибка, а не падение.
"""
import json
import os
import uuid
from typing import Any

import aiohttp

BASE_URL = os.getenv("CHEAPDEV_BASE_URL", "https://cheapdev.ru/v1").rstrip("/")


class LLMError(Exception):
    pass


def enabled() -> bool:
    return bool(os.getenv("CHEAPDEV_API_KEY", "").strip())


def build_prompt(rows: list[dict]) -> list[dict]:
    data = [{"word": r.get("word"), "pairs": r.get("count"), "volume_usd": round(float(r.get("volume") or 0))}
            for r in rows[:15]]
    return [
        {"role": "system", "content": "Ты аналитик мем-коинов Solana. Отвечай по-русски, кратко, без советов купить. "
                                      "Используй только переданные данные, не выдумывай цифры."},
        {"role": "user", "content": "Слова из названий новых пар за последние часы:\n" + json.dumps(data, ensure_ascii=False)
                                    + "\nСгруппируй по темам (до 5), для каждой: 1 строка, чем объясняется, и риск быстрого слива."},
    ]


def parse_reply(body: Any) -> str:
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise LLMError("неожиданный формат ответа LLM")
    text = (text or "").strip()
    if not text:
        raise LLMError("LLM вернул пустой ответ")
    return text


async def chat(session: aiohttp.ClientSession, messages: list[dict], max_tokens: int = 600) -> str:
    key = os.getenv("CHEAPDEV_API_KEY", "").strip()
    if not key:
        raise LLMError("не задан CHEAPDEV_API_KEY")
    payload = {"model": os.getenv("LLM_MODEL", "deepseek-v4-flash"), "messages": messages, "max_tokens": max_tokens}
    headers = {"Authorization": f"Bearer {key}", "Idempotency-Key": uuid.uuid4().hex}
    try:
        async with session.post(f"{BASE_URL}/chat/completions", json=payload, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=60)) as r:
            if r.status == 401:
                raise LLMError("ключ CheapDev не принят")
            if r.status == 402:
                raise LLMError("недостаточно токенов на балансе CheapDev")
            if r.status == 429:
                raise LLMError("лимит запросов CheapDev, повтори позже")
            if r.status >= 400:
                raise LLMError(f"CheapDev ответил HTTP {r.status}")
            body = await r.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as e:
        raise LLMError(f"сеть: {type(e).__name__}")
    return parse_reply(body)


async def narratives_summary(session: aiohttp.ClientSession, rows: list[dict]) -> str:
    if not rows:
        raise LLMError("пока нет данных о нарративах, подожди пару сканов")
    return await chat(session, build_prompt(rows))
