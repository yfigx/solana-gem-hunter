import asyncio, tempfile
import db, intel, intel2, paper

db.init(tempfile.mkdtemp())


def pair(addr, name, sym, liq=50000, created=1000, img=None, web=None):
    info = {}
    if img: info["imageUrl"] = img
    if web: info["websites"] = [{"url": web}]
    return {"chainId": "solana", "baseToken": {"address": addr, "name": name, "symbol": sym}, "info": info,
            "liquidity": {"usd": liq}, "pairCreatedAt": created}


def test_duplicates():
    tok = {"name": "Pepe Coin", "symbol": "PEPE", "image": "https://x/i.png", "socials": {"twitter.com/pepe"}, "created_ms": 5000}
    m = intel2.duplicate_matches(tok, [pair("A", "Pepe Coin", "PEPE", img="https://x/i.png")], "NEW")
    assert m[0]["strong"] and intel2.duplicate_assessment(m, True)["status"] == "RISK"
    m = intel2.duplicate_matches(tok, [pair("B", "Other", "X", web="https://www.twitter.com/pepe/")], "NEW")
    assert m and m[0]["strong"]
    # более новая копия не считается
    assert intel2.duplicate_matches(tok, [pair("C", "Pepe Coin", "PEPE", created=9000)], "NEW") == []
    # слабое совпадение у токена с малой ликвидностью — не тревога
    m = intel2.duplicate_matches(tok, [pair("D", "Zzz", "PEPE", liq=100)], "NEW")
    assert intel2.duplicate_assessment(m, True)["status"] == "CLEAR"
    assert intel2.duplicate_assessment([], False)["status"] == "UNKNOWN"
    assert intel2.duplicate_assessment([], True)["status"] == "CLEAR"


def test_duplicate_search_failure_is_unknown():
    async def bad(*a, **k): raise RuntimeError("x")
    r = asyncio.run(intel2.duplicate_check(bad, None, mint="M", name="A", symbol="B", image=None, socials=set(), created_ms=1))
    assert r["status"] == "UNKNOWN"


def test_image_hash():
    async def fetch(url, params=None): return {"pairs": [pair("A", "Pepe Coin", "PEPE", img="https://x/other.png")]}
    async def fb(url): return b"same-bytes"
    r = asyncio.run(intel2.duplicate_check(fetch, fb, mint="M", name="Pepe Coin", symbol="PEPE", image="https://x/mine.png",
                                           socials=set(), created_ms=9000))
    assert r["status"] == "RISK"


def test_data_quality():
    dq = intel2.DataQuality()
    assert dq.report()["status"] == "UNKNOWN" and dq.source("x")["status"] == "UNKNOWN"
    for _ in range(6): dq.record("api", True, 0.2)
    assert dq.source("api")["status"] == "OK"
    for _ in range(6): dq.record("bad", False, 0.2, 500)
    assert dq.source("bad")["status"] == "DOWN" and dq.report()["status"] == "DOWN"
    for _ in range(5): dq.record("slow", True, 9.0)
    assert dq.source("slow")["status"] == "DEGRADED"
    dq.expect_beat("loop", 60)
    assert dq.loop("loop")["status"] == "UNKNOWN"
    dq.beat("loop", now=1000)
    assert dq.loop("loop", now=1030)["status"] == "OK" and dq.loop("loop", now=1100)["status"] == "DOWN"
    assert intel2.token_data_quality({}, None, {}, None)["status"] == "UNKNOWN"
    assert intel2.token_data_quality({"a": 1}, {"b": 1}, {}, {"sources": []})["status"] == "OK"
    assert intel2.token_data_quality({}, {"b": 1}, {}, None)["status"] == "DEGRADED"


def test_unified():
    good = dict(antirug=90, early=80, smart=85, market=80, narrative=60)
    ok = {"sell": intel.res("CLEAR"), "liquidity": intel.res("CLEAR")}
    r = intel2.unified_score(**good, analysis=ok, rug_ok=True)
    assert r["status"] == "HIGH" and r["data"]["score"] >= 70
    # нет Anti-Rug -> UNKNOWN, а не оценка
    assert intel2.unified_score(**{**good, "antirug": None}, analysis=ok)["status"] == "UNKNOWN"
    # мало данных -> UNKNOWN
    assert intel2.unified_score(antirug=90, early=None, smart=None, market=None, narrative=60, analysis={})["status"] == "UNKNOWN"
    # RISK ограничивает оценку
    r = intel2.unified_score(**good, analysis={**ok, "sell": intel.res("RISK")}, rug_ok=True)
    assert r["data"]["score"] <= 35 and r["status"] == "LOW"
    # UNKNOWN по критичным модулям не даёт HIGH
    r = intel2.unified_score(**good, analysis={"sell": intel.unknown("x")}, rug_ok=True)
    assert r["data"]["score"] <= 69
    assert "не гарантия" in r["notes"][-1]
    assert intel2.antirug_component({}, {}) is None
    assert intel2.market_component(0, 0, 0, 0) is None


def test_launch_detect():
    tx = {"transaction": {"message": {"accountKeys": [{"pubkey": "DEV", "signer": True}, {"pubkey": "X", "signer": False}],
                                      "instructions": []}},
          "meta": {"innerInstructions": [{"instructions": [{"parsed": {"type": "initializeMint2", "info": {"mint": "MINT1"}}}]}]}}
    assert intel2.launched_mints(tx, "DEV") == ["MINT1"]
    assert intel2.launched_mints(tx, "OTHER") == []
    assert intel2.launched_mints(None, "DEV") == []
    assert intel2.record_launch("DEV", "MINT1", "s") is True
    assert intel2.record_launch("DEV", "MINT1", "s") is False
    assert intel2.dev_launch_count("DEV") == 1


def test_paper():
    acct = paper.new_account(1000)
    pos = paper.open_position(acct, 1.0, 100, 10000, 0.5, 1.0)
    assert pos and acct["cash"] == 900 and pos["entry_eff"] > 1.0  # проскальзывание ухудшает цену
    assert paper.open_position(acct, 1.0, 5000, 10000, 0.5, 1.0) is None  # не хватает баланса
    paper.partial_tp(acct, pos, 1, 2.0, 10000, 40, 0.5, 1.0)
    assert paper.partial_tp(acct, pos, 1, 2.0, 10000, 40, 0.5, 1.0) is None  # TP1 один раз
    assert abs(pos["qty"] - pos["qty0"] * 0.6) < 1e-9
    pnl = paper.close_position(acct, pos, 3.0, 10000, "TP3", 0.5, 1.0)
    assert pnl > 0 and pos["status"] == "closed" and acct["fees"] > 0.5
    # без комиссий и проскальзывания сделка по той же цене в ноль минус ничего
    a2 = paper.new_account(1000)
    p2 = paper.open_position(a2, 1.0, 100, 1e9, 0, 0)
    assert abs(paper.close_position(a2, p2, 1.0, 1e9, "EXPIRED", 0, 0)) < 0.01
    # убыток по SL учитывает издержки
    a3 = paper.new_account(1000)
    p3 = paper.open_position(a3, 1.0, 100, 10000, 0.5, 1.0)
    assert paper.close_position(a3, p3, 0.7, 10000, "SL", 0.5, 1.0) < -30
    # просадка
    paper.mark(a3, 1000); paper.mark(a3, 900); paper.mark(a3, 950)
    assert a3["max_dd"] == 10.0
    st = paper.stats(a3, [p3], paper.equity(a3, []))
    assert st["closed"] == 1 and st["wins"] == 0 and st["max_dd"] == 10.0
    assert paper.impact_pct(100, 0, 1.0) == 3.0  # нет ликвидности: пессимистичнее
