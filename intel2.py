"""Этап 3: Advanced Duplicate Detection, Data Quality Monitor, Unified Score.

Те же правила, что в intel.py: нет достоверных данных -> UNKNOWN, а не «безопасно».
Ни одна оценка не гарантирует безопасность или прибыль.
"""
import difflib
import hashlib
import re
import time
from collections import deque
from typing import Any

from intel import CLEAR_NOTE, ICON, Fetch, num, res, unknown, worst

ICON.update({"OK": "🟢", "DEGRADED": "🟠", "DOWN": "🔴", "HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🔴"})
DEX_SEARCH = "https://api.dexscreener.com/latest/dex/search"


# ---------- 9. Advanced Duplicate Detection ----------
def norm(s: Any) -> str:
    return re.sub(r"[\W_]+", "", str(s or "").lower())


def name_similarity(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def social_keys(info: dict | None) -> set[str]:
    """Сайт и соцсети токена в нормализованном виде (без схемы, www, параметров и хвостового /)."""
    out: set[str] = set()
    info = info or {}
    urls = [w.get("url") for w in info.get("websites") or [] if isinstance(w, dict)]
    urls += [s.get("url") for s in info.get("socials") or [] if isinstance(s, dict)]
    for u in urls:
        u = re.sub(r"^https?://(www\.)?", "", str(u or "").strip().lower()).split("?")[0].rstrip("/")
        u = u.replace("x.com/", "twitter.com/")
        if "/" in u or "." in u:
            out.add(u)
    return out


def duplicate_matches(tok: dict, pairs: list[dict], mint: str, min_name_sim: float = 0.85) -> list[dict]:
    """tok: name, symbol, image, socials(set), created_ms. pairs: пары DexScreener. Берутся только более старые токены."""
    seen: dict[str, dict] = {}
    for p in pairs or []:
        base = p.get("baseToken") or {}
        addr = base.get("address")
        if p.get("chainId") != "solana" or not addr or addr == mint:
            continue
        created = num(p.get("pairCreatedAt"))
        if tok.get("created_ms") and created and created >= tok["created_ms"]:
            continue  # более новая копия не делает наш токен копией
        info = p.get("info") or {}
        why, strong = [], False
        if norm(base.get("symbol")) and norm(base.get("symbol")) == norm(tok.get("symbol")):
            why.append("тикер")
        sim = name_similarity(base.get("name", ""), tok.get("name", ""))
        if sim >= min_name_sim:
            why.append(f"название {sim * 100:.0f}%")
        img = info.get("imageUrl")
        if img and tok.get("image") and img == tok["image"]:
            why.append("изображение (тот же файл)"); strong = True
        shared = social_keys(info) & set(tok.get("socials") or ())
        if shared:
            why.append("сайт/соцсети: " + sorted(shared)[0]); strong = True
        if not why:
            continue
        liq = num((p.get("liquidity") or {}).get("usd"))
        cur = seen.get(addr)
        if cur is None or liq > cur["liquidity"]:
            seen[addr] = {"mint": addr, "name": base.get("name", ""), "symbol": base.get("symbol", ""), "why": why,
                          "strong": strong, "liquidity": liq, "image": img, "created_ms": created}
    return sorted(seen.values(), key=lambda m: (not m["strong"], -m["liquidity"]))


def duplicate_assessment(matches: list[dict], searched_ok: bool, notes_extra: list[str] | None = None) -> dict:
    extra = notes_extra or []
    if not matches:
        if not searched_ok:
            return unknown("поиск копий через DexScreener не удался")
        return res("CLEAR", ["среди найденных поиском DexScreener старых токенов копий нет (поиск не полный)"] + extra,
                   matches=[])
    notes = [f"{m['name']} (${m['symbol']}, {m['mint'][:6]}…) ликвидность ${m['liquidity']:,.0f}: " + ", ".join(m["why"])
             for m in matches[:3]]
    if any(m["strong"] for m in matches):
        status = "RISK"
    elif any(len(m["why"]) >= 2 or m["liquidity"] >= 20000 for m in matches):
        status = "WARN"
    else:
        status = "WARN" if len(matches) >= 3 else "CLEAR"
    if status == "CLEAR":
        notes.insert(0, "только слабое совпадение по одному признаку у малоликвидного токена")
    return res(status, notes + extra, matches=[{k: m[k] for k in ("mint", "name", "symbol", "why", "strong")} for m in matches[:5]])


async def duplicate_check(fetch: Fetch, fetch_bin, *, mint: str, name: str, symbol: str, image: str | None,
                          socials: set[str], created_ms: float) -> dict:
    queries = [q for q in dict.fromkeys([symbol, name]) if q and q not in ("???", "Unknown")]
    if not queries:
        return unknown("у токена нет названия и тикера")
    pairs, ok = [], 0
    for q in queries[:2]:
        try:
            data = await fetch(DEX_SEARCH, params={"q": q})
            pairs += (data or {}).get("pairs") or []
            ok += 1
        except Exception:
            pass
    tok = {"name": name, "symbol": symbol, "image": image, "socials": socials, "created_ms": created_ms}
    matches = duplicate_matches(tok, pairs, mint)
    extra: list[str] = []
    # Сверка изображений по содержимому файла для слабых совпадений (до 3 загрузок)
    if fetch_bin and tok["image"]:
        mine = None
        for m in [m for m in matches if not m["strong"] and m["image"]][:3]:
            try:
                if mine is None:
                    mine = await fetch_bin(tok["image"])
                theirs = await fetch_bin(m["image"])
                if mine and theirs and hashlib.sha256(mine).digest() == hashlib.sha256(theirs).digest():
                    m["strong"] = True
                    m["why"].append("изображение (совпадает по содержимому)")
            except Exception:
                extra.append("изображение не удалось сверить")
                break
    elif not image:
        extra.append("у токена нет изображения: сверка по картинке невозможна")
    return duplicate_assessment(matches, ok == len(queries[:2]), extra)


# ---------- 10. Data Quality Monitor ----------
class DataQuality:
    """Сводка по источникам данных: ошибки, задержки, давность. Хранится в памяти (окно последних вызовов)."""

    def __init__(self, window: int = 40, horizon: float = 900.0):
        self.calls: dict[str, deque] = {}
        self.beats: dict[str, float] = {}
        self.expect: dict[str, float] = {}
        self.window, self.horizon = window, horizon
        self.started = time.time()

    def record(self, source: str, ok: bool, latency: float = 0.0, status: int | None = None, now: float | None = None) -> None:
        self.calls.setdefault(source, deque(maxlen=self.window)).append((now or time.time(), ok, latency, status))

    def beat(self, name: str, now: float | None = None) -> None:
        self.beats[name] = now or time.time()

    def expect_beat(self, name: str, max_age: float) -> None:
        self.expect[name] = max_age

    def source(self, name: str, now: float | None = None) -> dict:
        now = now or time.time()
        rows = [c for c in self.calls.get(name, ()) if now - c[0] <= self.horizon]
        if not rows:
            return {"name": name, "status": "UNKNOWN", "note": f"нет запросов за {self.horizon / 60:.0f} мин."}
        n, bad = len(rows), sum(1 for c in rows if not c[1])
        limited = sum(1 for c in rows if c[3] == 429)
        lat = sum(c[2] for c in rows) / n
        last_ok = max((c[0] for c in rows if c[1]), default=None)
        ratio = bad / n
        status = "OK"
        if n >= 4 and ratio >= 0.5 or last_ok is None and n >= 2:
            status = "DOWN"
        elif ratio >= 0.2 and n >= 4 or lat >= 5 or limited >= 3:
            status = "DEGRADED"
        note = f"запросов {n}, ошибок {bad}, средняя задержка {lat:.1f} с"
        if limited:
            note += f", лимитов 429: {limited}"
        if last_ok:
            note += f", последний успех {now - last_ok:.0f} с назад"
        return {"name": name, "status": status, "note": note, "calls": n, "errors": bad, "latency": round(lat, 2)}

    def loop(self, name: str, now: float | None = None) -> dict:
        now = now or time.time()
        limit = self.expect.get(name, 0)
        last = self.beats.get(name)
        if last is None:
            if now - self.started > limit * 2:
                return {"name": name, "status": "DOWN", "note": "цикл ещё не отработал ни разу"}
            return {"name": name, "status": "UNKNOWN", "note": "ещё не было первого прохода"}
        age = now - last
        return {"name": name, "status": "OK" if age <= limit else "DOWN",
                "note": f"последний проход {age:.0f} с назад (норма до {limit:.0f} с)"}

    def report(self, now: float | None = None) -> dict:
        srcs = [self.source(n, now) for n in sorted(self.calls)]
        loops = [self.loop(n, now) for n in sorted(self.expect)]
        allr = srcs + loops
        bad = [r for r in allr if r["status"] in ("DOWN", "DEGRADED")]
        if not allr:
            status = "UNKNOWN"
        elif any(r["status"] == "DOWN" for r in allr):
            status = "DOWN"
        elif bad:
            status = "DEGRADED"
        elif all(r["status"] == "UNKNOWN" for r in allr):
            status = "UNKNOWN"
        else:
            status = "OK"
        return {"status": status, "sources": srcs, "loops": loops}


def token_data_quality(report: dict | None, dex: dict | None, analysis: dict | None, dq: dict | None) -> dict:
    """Насколько полны данные по конкретному токену."""
    missing = []
    if not report:
        missing.append("RugCheck")
    if not dex:
        missing.append("DexScreener")
    unk = [k for k, v in (analysis or {}).items() if isinstance(v, dict) and v.get("status") == "UNKNOWN"
           and k not in ("dq", "unified")]
    down = [r["name"] for r in (dq or {}).get("sources", []) if r["status"] == "DOWN"]
    notes = []
    if missing:
        notes.append("нет данных: " + ", ".join(missing))
    if unk:
        notes.append("модулей без данных (UNKNOWN): " + ", ".join(unk))
    if down:
        notes.append("источники с ошибками: " + ", ".join(down))
    if not report and not dex:
        return res("UNKNOWN", notes or ["нет данных"], missing=missing, unknown=unk)
    if missing or down or len(unk) >= 3:
        return res("DEGRADED", notes, missing=missing, unknown=unk)
    return res("OK", notes + ["источники отвечают; свежесть данных — на момент запроса"], missing=[], unknown=unk)


def format_dq(rep: dict) -> str:
    lines = [f"{ICON[rep['status']]} <b>Data Quality: {rep['status']}</b>"]
    for r in rep["sources"] + rep["loops"]:
        lines.append(f"{ICON[r['status']]} {r['name']}: {r['status']} — {r['note']}")
    if not rep["sources"] and not rep["loops"]:
        lines.append("❔ Данных пока нет: бот только запустился.")
    lines.append("\nUNKNOWN значит «данных нет», а не «всё в порядке». Бесплатные API могут отставать.")
    return "\n".join(lines)


# ---------- 11. Unified Score ----------
WEIGHTS = {"antirug": 30, "early": 20, "smart": 15, "market": 20, "narrative": 15}
TITLES = {"antirug": "Anti-Rug", "early": "Early", "smart": "Smart Money", "market": "Рынок", "narrative": "Narrative"}
CRITICAL = ("sell", "liquidity")


def antirug_component(report: dict | None, metrics: dict | None) -> float | None:
    if not report or not metrics:
        return None
    s = 100 - num(metrics.get("risk"))
    if metrics.get("mint_auth") or metrics.get("freeze_auth"):
        s -= 25
    if metrics.get("bundle"):
        s -= 25
    if num(metrics.get("lp_locked")) < 20:
        s -= 15
    if num(metrics.get("top10")) > 60:
        s -= 10
    if report.get("rugged"):
        s = 0
    return max(0.0, min(100.0, s))


def market_component(buys: float, sells: float, liquidity: float, volume: float) -> float | None:
    if not (buys or sells) and not volume:
        return None
    s = 0.0
    ratio = buys / max(1.0, sells)
    s += 45 if ratio >= 2.5 else 30 if ratio >= 1.5 else 15 if ratio >= 1 else 0
    turn = volume / liquidity if liquidity else 0
    s += 35 if turn >= 0.3 else 20 if turn >= 0.1 else 8 if turn >= 0.03 else 0
    s += 20 if buys + sells >= 80 else 10 if buys + sells >= 30 else 0
    return min(100.0, s)


def smart_component(smart: dict | None) -> float | None:
    st = (smart or {}).get("status")
    return 85.0 if st == "CLEAR" else 40.0 if st == "NONE" else None


def unified_score(*, antirug: float | None, early: float | None, smart: float | None, market: float | None,
                  narrative: float | None, analysis: dict | None, rug_ok: bool | None = None) -> dict:
    comp = {"antirug": antirug, "early": early, "smart": smart, "market": market, "narrative": narrative}
    have = {k: v for k, v in comp.items() if v is not None}
    total_w = sum(WEIGHTS[k] for k in have)
    shown = {TITLES[k]: (round(v) if v is not None else None) for k, v in comp.items()}
    if antirug is None:
        return res("UNKNOWN", ["нет отчёта Anti-Rug: единая оценка невозможна"], score=None, confidence=total_w, components=shown)
    if total_w < 60:
        return res("UNKNOWN", [f"данных мало: доступно {total_w}% компонентов"], score=None, confidence=total_w, components=shown)
    score = sum(WEIGHTS[k] * v for k, v in have.items()) / total_w
    notes = [f"уверенность {total_w}%: учтено {len(have)} из 5 компонентов"
             + (" (нет: " + ", ".join(TITLES[k] for k in comp if k not in have) + ")" if len(have) < 5 else "")]
    a = analysis or {}
    risks = [k for k, v in a.items() if isinstance(v, dict) and v.get("status") == "RISK" and k in
             ("sniper", "sell", "liquidity", "dev", "volume", "dup")]
    warns = [k for k, v in a.items() if isinstance(v, dict) and v.get("status") == "WARN" and k in
             ("sniper", "sell", "liquidity", "dev", "volume", "dup")]
    score -= min(16, 4 * len(warns))
    if warns:
        notes.append("предупреждения: " + ", ".join(warns))
    if risks:
        score = min(score, 35.0)
        notes.append("опасные признаки (RISK): " + ", ".join(risks) + " — оценка ограничена")
    if rug_ok is False:
        score = min(score, 25.0)
        notes.append("Anti-Rug не пройден — оценка ограничена")
    crit_unknown = [k for k in CRITICAL if (a.get(k) or {}).get("status") == "UNKNOWN"]
    if crit_unknown and score > 69:
        score = 69.0
        notes.append("нет данных по " + ", ".join(crit_unknown) + " — высокая оценка недоступна")
    if total_w < 80 and score > 69:
        score = 69.0
    score = max(0.0, min(100.0, score))
    label = "HIGH" if score >= 70 else "MEDIUM" if score >= 45 else "LOW"
    notes.append("оценка по открытым данным, не гарантия безопасности или прибыли")
    return res(label, notes, score=round(score), confidence=total_w, components=shown)


# ---------- Dev Tracker: запуски токенов ----------
def launched_mints(tx: dict | None, dev: str) -> list[str]:
    """Новые mint-ы, созданные в транзакции, которую подписал dev (по инструкциям initializeMint)."""
    msg = ((tx or {}).get("transaction") or {}).get("message") or {}
    signers = {k.get("pubkey") for k in msg.get("accountKeys") or [] if isinstance(k, dict) and k.get("signer")}
    if dev not in signers:
        return []
    ins = list(msg.get("instructions") or [])
    for inner in ((tx or {}).get("meta") or {}).get("innerInstructions") or []:
        ins += inner.get("instructions") or []
    out: list[str] = []
    for i in ins:
        p = (i or {}).get("parsed")
        if isinstance(p, dict) and str(p.get("type", "")).startswith("initializeMint"):
            m = (p.get("info") or {}).get("mint")
            if m and m not in out:
                out.append(m)
    return out


def record_launch(creator: str, mint: str, sig: str) -> bool:
    import db
    with db._lock:
        cur = db.db().execute("INSERT OR IGNORE INTO dev_launches (creator, mint, sig, seen_at) VALUES (?,?,?,?)",
                              (creator, mint, sig, db.now()))
    return cur.rowcount > 0


def dev_launch_count(creator: str) -> int:
    import db
    return db.db().execute("SELECT COUNT(*) FROM dev_launches WHERE creator=?", (creator,)).fetchone()[0]
