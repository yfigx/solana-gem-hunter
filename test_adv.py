import adv

def test_levels_up_and_rearm():
    st = {}
    assert adv.level_event(st, "p", 4) is None
    assert adv.level_event(st, "p", 5.5) == (1, 5)
    assert adv.level_event(st, "p", 6) is None
    assert adv.level_event(st, "p", 22) == (1, 20)       # прыжок: самый высокий порог
    assert adv.level_event(st, "p", 1) is None            # перевооружение
    assert adv.level_event(st, "p", 11) == (1, 10)

def test_levels_down():
    st = {}
    assert adv.level_event(st, "p", -12) == (-1, 10)
    assert adv.level_event(st, "p", -31) == (-1, 30)

def test_watch_events_liq_and_rebase():
    w = {"price0": 1.0}
    assert adv.watch_events(w, 1.0, 1000) == []           # baseline ликвидности
    ev = adv.watch_events(w, 1.06, 1100)
    assert [e["type"] for e in ev] == ["price", "liq"] and ev[0]["level"] == 5 and ev[1]["level"] == 10
    ev = adv.watch_events(w, 1.6, None)                    # нет ликвидности: пропуск, цена работает
    assert [e["type"] for e in ev] == ["price"] and w["ref"] == 1.6
    assert adv.watch_events({"price0": 1.0}, 0, 0) == []

def test_threat():
    assert adv.rug_threat({}, 0, checked=False)["status"] == "UNKNOWN"
    assert adv.rug_threat({}, 0)["status"] == "CLEAR"
    assert adv.rug_threat({"dev_sell": 0}, 10)["status"] == "WARN"
    assert adv.rug_threat({"dev_sell": 0, "liq_removed": 5}, 10)["status"] == "RISK"
    assert adv.rug_threat({"dev_sell": 0, "liq_removed": 0}, adv.THREAT_TTL + 1)["status"] == "CLEAR"

def test_cooldown():
    s = {}
    assert adv.should_send(s, "K", "m", 0) and not adv.should_send(s, "K", "m", 10)
    assert adv.should_send(s, "K", "m", 4000)

def test_market():
    assert adv.market_state(None, None, None, [], 0, 0, [])["status"] == "UNKNOWN"
    assert adv.market_state(3, 8, None, [], 0, 0, [])["status"] == "UNKNOWN"   # один компонент
    b = adv.market_state(3, 8, 150, [100, 100, 100], 600, 300, [])
    assert b["status"] == "BULLISH"
    r = adv.market_state(-3, -9, 40, [100, 100, 100], 200, 400, [-5] * 6)
    assert r["status"] == "BEARISH"
    assert adv.market_state(0, 0, 100, [100, 100, 100], 0, 0, [])["status"] == "NEUTRAL"
