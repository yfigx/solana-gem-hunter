"""Этап 4: Advanced Alerts, Watchlist 2.0, Market Overview 2.0 (чистая логика, без сети).

Правила те же: нет достоверных данных -> UNKNOWN, а не «безопасно». Ни один статус
не гарантирует безопасность или прибыль.
"""
import re
from typing import Any

import db

WATCH_LEVELS = [5, 10, 20, 30, 50]

# вид алерта -> (иконка, название, имя настройки-переключателя)
ALERT_KINDS: dict[str, tuple[str, str, str]] = {
    "SMART_BUY": ("🐋", "Покупка Smart Money", "ALERT_SMART_BUY"),
    "DEV_SELL": ("🔴", "Продажа дева", "ALERT_DEV_SELL"),
    "SNIPERS": ("🎯", "Снайперы", "ALERT_SNIPERS"),
    "BREAKOUT": ("🟢", "Пробой", "ALERT_BREAKOUT"),
    "LIQ_REMOVAL": ("💧", "Вывод ликвидности", "ALERT_LIQ_REMOVAL"),
    "RUG_THREAT": ("☠️", "Угроза Rug Pull", "ALERT_RUG_THREAT"),
}
# сигналы угрозы: ключ -> описание
THREAT_SIGNALS = {
    "dev_sell": "создатель продаёт токен",
    "liq_removed": "ликвидность выводится",
    "lp_unlock": "доля заблокированной LP снизилась",
    "authority": "у токена есть mint/freeze authority",
    "snipers": "высокая доля снайперов среди холдеров",
    "sell_risk": "признаки невозможной продажи",
}
THREAT_TTL = 24 * 3600
ALERT_COOLDOWN = 3600


def num(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


# ---------- Advanced Alerts ----------
def should_send(sent: dict, kind: str, mint: str, now: float, cooldown: float = ALERT_COOLDOWN) -> bool:
    """Один алерт вида kind по токену не чаще раза в cooldown секунд. Фиксирует отправку."""
    key = f"{kind}:{mint}"
    if mint and now - sent.get(key, -1e12) < cooldown:
        return False
    sent[key] = now
    return True


def log_alert(kind: str, mint: str, text: str) -> None:
    try:
        db.db().execute("INSERT INTO alerts_log (ts, kind, mint, text) VALUES (?,?,?,?)",
                        (db.now(), kind, mint, re.sub(r"<[^>]+>", "", text)[:500]))
        db.db().execute("DELETE FROM alerts_log WHERE id < (SELECT MAX(id) FROM alerts_log) - 500")
    except Exception:
        pass


def recent_alerts(limit: int = 10) -> list[dict]:
    return [dict(r) for r in db.db().execute("SELECT ts, kind, mint, text FROM alerts_log ORDER BY id DESC LIMIT ?", (limit,))]


def add_threat(flags: dict, mint: str, signal: str, now: float) -> None:
    flags.setdefault(mint, {})[signal] = now


def rug_threat(active: dict | None, now: float, checked: bool = True) -> dict:
    """active: {сигнал: время}. Нет проверенных данных -> UNKNOWN. Один сигнал = WARN, два и больше = RISK.
    Отсутствие сигналов не значит «безопасно»: это только «флагов не найдено»."""
    if not checked:
        return {"status": "UNKNOWN", "signals": [], "notes": ["данных для оценки недостаточно"]}
    live = [s for s, ts in (active or {}).items() if s in THREAT_SIGNALS and now - ts <= THREAT_TTL]
    notes = [THREAT_SIGNALS[s] for s in live]
    if len(live) >= 2:
        return {"status": "RISK", "signals": live, "notes": notes}
    if live:
        return {"status": "WARN", "signals": live, "notes": notes}
    return {"status": "CLEAR", "signals": [], "notes": ["флагов не найдено (не гарантия)"]}


# ---------- Watchlist 2.0 ----------
def level_event(state: dict, key: str, move: float, levels: list[int] = WATCH_LEVELS) -> tuple[int, int] | None:
    """Пересечение порогов. state[key] = {"up": [...], "down": [...]} уже уведомлённые пороги.
    Возвращает (направление +1/-1, порог) для самого высокого нового порога или None.
    Порог перевооружается, когда движение вернулось ниже половины порога."""
    st = state.setdefault(key, {"up": [], "down": []})
    for side, m in (("up", move), ("down", -move)):
        st[side] = [l for l in st[side] if m >= l * 0.5]
    for side, sign, m in (("up", 1, move), ("down", -1, -move)):
        crossed = [l for l in levels if m >= l]
        new = [l for l in crossed if l not in st[side]]
        if new:
            st[side] = sorted(set(st[side]) | set(crossed))
            return sign, max(new)
    return None


def watch_events(w: dict, price: float, liq: float | None, levels: list[int] = WATCH_LEVELS) -> list[dict]:
    """Состояние монеты w (ключи ref, liq_ref, lv) обновляется на месте. Цена и ликвидность независимы:
    нет данных по ликвидности (None/0) -> проверка ликвидности пропускается, а не выдумывается."""
    out = []
    lv = w.setdefault("lv", {})
    ref = w.get("ref") or w.get("price0")
    if price and ref:
        move = (price / ref - 1) * 100
        ev = level_event(lv, "price", move, levels)
        if ev:
            out.append({"type": "price", "dir": ev[0], "level": ev[1], "move": move, "price": price, "ref": ref})
            if ev[1] >= max(levels):
                w["ref"], lv["price"] = price, {"up": [], "down": []}
    if liq:
        if not w.get("liq_ref"):
            w["liq_ref"] = liq
        else:
            move = (liq / w["liq_ref"] - 1) * 100
            ev = level_event(lv, "liq", move, levels)
            if ev:
                out.append({"type": "liq", "dir": ev[0], "level": ev[1], "move": move, "liq": liq, "ref": w["liq_ref"]})
                if ev[1] >= max(levels):
                    w["liq_ref"], lv["liq"] = liq, {"up": [], "down": []}
    return out


# ---------- Market Overview 2.0 ----------
def clamp(x: float) -> float:
    return max(-1.0, min(1.0, x))


def market_state(sol_h1: float | None, sol_h24: float | None, vol_now: float | None, vol_hist: list[float],
                 buys: float, sells: float, closed_pcts: list[float]) -> dict:
    """Состояние рынка BULLISH / NEUTRAL / BEARISH по доступным компонентам (каждый -1..+1).
    Меньше двух компонентов -> UNKNOWN. Это описание текущей выборки, не прогноз и не совет."""
    comps: dict[str, float] = {}
    notes: list[str] = []
    if sol_h1 is not None and sol_h24 is not None:
        comps["sol"] = clamp(sol_h1 / 2.0 * 0.5 + sol_h24 / 6.0 * 0.5)
        notes.append(f"SOL: {sol_h1:+.1f}% за 1ч, {sol_h24:+.1f}% за 24ч")
    elif sol_h24 is not None:
        comps["sol"] = clamp(sol_h24 / 6.0)
        notes.append(f"SOL: {sol_h24:+.1f}% за 24ч")
    if vol_now is not None and len(vol_hist) >= 3:
        avg = sum(vol_hist) / len(vol_hist)
        if avg > 0:
            ch = (vol_now / avg - 1) * 100
            comps["volume"] = clamp(ch / 50.0)
            notes.append(f"объём новых пар {ch:+.0f}% к среднему последних {len(vol_hist)} замеров")
    if buys + sells >= 100:
        ratio = buys / max(1.0, sells)
        comps["flow"] = clamp((ratio - 1.0) / 0.5)
        notes.append(f"покупки/продажи в новых парах: {buys:.0f}/{sells:.0f} ({ratio:.2f})")
    if len(closed_pcts) >= 5:
        pos = sum(1 for p in closed_pcts if p > 0) / len(closed_pcts)
        comps["breadth"] = clamp((pos - 0.4) / 0.3)
        notes.append(f"сигналов в плюсе: {pos * 100:.0f}% из {len(closed_pcts)}")
    if len(comps) < 2:
        return {"status": "UNKNOWN", "score": None, "components": comps,
                "notes": notes + ["данных недостаточно для оценки (нужно минимум 2 источника)"]}
    score = sum(comps.values()) / len(comps)
    status = "BULLISH" if score >= 0.25 else "BEARISH" if score <= -0.25 else "NEUTRAL"
    return {"status": status, "score": round(score, 2), "components": comps, "notes": notes}
