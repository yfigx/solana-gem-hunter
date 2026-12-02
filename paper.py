"""Paper Trading 2.0: виртуальная торговля с комиссиями, проскальзыванием, частичной фиксацией, PnL и просадкой.

Это симуляция по ценам DexScreener: реальное исполнение (MEV, задержки, отказ транзакций, пониженная
ликвидность на выходе) может быть хуже. Результат не гарантирует прибыль.
"""
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def impact_pct(usd: float, liquidity: float, slip_pct: float) -> float:
    """Проскальзывание: базовое + влияние размера на пул (≈ размер / половина ликвидности). Нет ликвидности -> x3 к базе."""
    extra = 200.0 * usd / liquidity if liquidity and liquidity > 0 else slip_pct * 2
    return min(90.0, slip_pct + extra)


def buy_fill(price: float, usd: float, liquidity: float, fee_pct: float, slip_pct: float) -> dict:
    imp = impact_pct(usd, liquidity, slip_pct)
    eff = price * (1 + imp / 100)
    fee = usd * fee_pct / 100
    return {"qty": (usd - fee) / eff, "eff": eff, "fee": fee, "impact": imp}


def sell_fill(price: float, qty: float, liquidity: float, fee_pct: float, slip_pct: float) -> dict:
    imp = impact_pct(qty * price, liquidity, slip_pct)
    eff = price * (1 - imp / 100)
    gross = qty * eff
    fee = gross * fee_pct / 100
    return {"net": gross - fee, "eff": eff, "fee": fee, "impact": imp}


def new_account(start_usd: float) -> dict:
    return {"start": start_usd, "cash": start_usd, "peak": start_usd, "max_dd": 0.0, "fees": 0.0, "since": _now()}


def open_position(acct: dict, price: float, usd: float, liquidity: float, fee_pct: float, slip_pct: float) -> dict | None:
    if price <= 0 or usd <= 0 or acct["cash"] < usd:
        return None
    f = buy_fill(price, usd, liquidity, fee_pct, slip_pct)
    acct["cash"] -= usd
    acct["fees"] += f["fee"]
    return {"status": "open", "size": usd, "qty0": f["qty"], "qty": f["qty"], "entry": price, "entry_eff": f["eff"],
            "proceeds": 0.0, "fees": f["fee"], "tp_done": [], "opened": _now(),
            "fills": [{"kind": "BUY", "price": price, "eff": f["eff"], "usd": usd, "fee": f["fee"], "impact": round(f["impact"], 2)}]}


def _sell(acct: dict, pos: dict, qty: float, price: float, liquidity: float, kind: str, fee_pct: float, slip_pct: float) -> dict:
    qty = min(qty, pos["qty"])
    f = sell_fill(price, qty, liquidity, fee_pct, slip_pct)
    pos["qty"] -= qty
    pos["proceeds"] += f["net"]
    pos["fees"] += f["fee"]
    acct["cash"] += f["net"]
    acct["fees"] += f["fee"]
    pos["fills"].append({"kind": kind, "price": price, "eff": f["eff"], "usd": f["net"], "fee": f["fee"], "impact": round(f["impact"], 2)})
    return f


def partial_tp(acct: dict, pos: dict, idx: int, price: float, liquidity: float, sell_share_pct: float,
               fee_pct: float, slip_pct: float) -> float | None:
    """Частичная фиксация на TP{idx} (1 или 2): доля от начальной позиции. Возвращает выручку или None."""
    if pos["status"] != "open" or idx in pos["tp_done"] or pos["qty"] <= 0:
        return None
    pos["tp_done"].append(idx)
    qty = pos["qty0"] * sell_share_pct / 100
    if qty <= 0:
        return None
    return _sell(acct, pos, qty, price, liquidity, f"TP{idx}", fee_pct, slip_pct)["net"]


def close_position(acct: dict, pos: dict, price: float, liquidity: float, reason: str, fee_pct: float, slip_pct: float) -> float | None:
    if pos["status"] != "open":
        return None
    if pos["qty"] > 0 and price > 0:
        _sell(acct, pos, pos["qty"], price, liquidity, reason, fee_pct, slip_pct)
    pos.update(status="closed", reason=reason, closed=_now(), pnl_usd=round(pos["proceeds"] - pos["size"], 4),
               pnl_pct=round((pos["proceeds"] / pos["size"] - 1) * 100, 2) if pos["size"] else 0.0)
    return pos["pnl_usd"]


def position_value(pos: dict, last_price: float) -> float:
    return pos["qty"] * last_price if pos["status"] == "open" else 0.0


def equity(acct: dict, positions: list[tuple[dict, float]]) -> float:
    """Баланс: кэш + рыночная стоимость открытых остатков по последней цене (без учёта издержек выхода)."""
    return acct["cash"] + sum(position_value(p, px) for p, px in positions)


def mark(acct: dict, eq: float) -> None:
    acct["peak"] = max(acct["peak"], eq)
    if acct["peak"] > 0:
        acct["max_dd"] = max(acct["max_dd"], (acct["peak"] - eq) / acct["peak"] * 100)


def stats(acct: dict, positions: list[dict], eq: float) -> dict:
    closed = [p for p in positions if p["status"] == "closed"]
    wins = [p for p in closed if p.get("pnl_usd", 0) > 0]
    pnl = [p.get("pnl_usd", 0.0) for p in closed]
    dd_now = (acct["peak"] - eq) / acct["peak"] * 100 if acct["peak"] else 0.0
    return {
        "start": round(acct["start"], 2), "cash": round(acct["cash"], 2), "equity": round(eq, 2),
        "pnl_usd": round(eq - acct["start"], 2), "pnl_pct": round((eq / acct["start"] - 1) * 100, 2) if acct["start"] else 0.0,
        "open": len(positions) - len(closed), "closed": len(closed), "wins": len(wins),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
        "realized_usd": round(sum(pnl), 2), "fees": round(acct["fees"], 2),
        "best": round(max(pnl), 2) if pnl else 0.0, "worst": round(min(pnl), 2) if pnl else 0.0,
        "partials": sum(len(p.get("tp_done", [])) for p in positions),
        "max_dd": round(acct["max_dd"], 2), "dd_now": round(max(0.0, dd_now), 2),
    }
