import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
from urllib.parse import parse_qsl
from datetime import datetime, timezone
from typing import Any

import adv
import db
import intel
import intel2
import i18n
import llm
import paper
import trader
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    BotCommand, BufferedInputFile, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo,
)
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
OWNER_CHAT_ID = os.getenv("OWNER_CHAT_ID", "").strip()
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "15"))
MIN_LIQUIDITY_USD = float(os.getenv("MIN_LIQUIDITY_USD", "10000"))
MIN_AGE_MINUTES = int(os.getenv("MIN_AGE_MINUTES", "2"))
MAX_AGE_HOURS = int(os.getenv("MAX_AGE_HOURS", "24"))
MIN_VOLUME_5M_USD = float(os.getenv("MIN_VOLUME_5M_USD", "1000"))
MIN_TXNS_5M = int(os.getenv("MIN_TXNS_5M", "8"))
MIN_NARRATIVE_SCORE = int(os.getenv("MIN_NARRATIVE_SCORE", "35"))
RUGCHECK_REQUIRED = os.getenv("RUGCHECK_REQUIRED", "true").lower() == "true"
# Флаги RugCheck уровня danger, которые не отклоняют токен сами: их порог задаётся числами в anti_rug
# (MAX_TOP1_PCT, MAX_TOP10_PCT, MIN_LP_LOCKED_PCT) и MIN_LIQUIDITY_USD. Пустое значение возвращает строгий режим.
RUGCHECK_IGNORE_FLAGS = {
    f.strip().lower()
    for f in os.getenv(
        "RUGCHECK_IGNORE_FLAGS",
        "Large Amount of LP Unlocked,Single holder ownership,Top 10 holders high ownership,High ownership,Low Liquidity",
    ).split(",")
    if f.strip()
}
# Anti-Rug и расширенные фильтры (меняются из панели)
MIN_MCAP_USD = 0.0
MAX_MCAP_USD = 1e9
MIN_BUYERS_5M = 0
MAX_RISK_SCORE = 70
MAX_TOP1_PCT = 30.0
MAX_TOP10_PCT = 80.0
MIN_LP_LOCKED_PCT = 0.0
BLOCK_AUTHORITIES = True
BLOCK_BUNDLES = True
BLOCK_DUPLICATES = True
MIN_EARLY_SCORE = 0
TP1_PCT = 50.0
TP2_PCT = 100.0
TP3_PCT = 200.0
SL_PCT = 30.0
WATCH_ALERT_PCT = 10.0

# Реальное время для кошельков: любой Solana RPC (например Helius). Без него работает только сравнение снимков RugCheck.
HELIUS_API_KEY = os.getenv("HELIUS_API_KEY", "").strip()
SOLANA_RPC_URL = os.getenv("SOLANA_RPC_URL", "").strip() or (
    f"https://mainnet.helius-rpc.com/?api-key={HELIUS_API_KEY}" if HELIUS_API_KEY else "")
WALLET_POLL_SEC = max(15, int(os.getenv("WALLET_POLL_SEC", "45")))
WALLET_LAST: dict[str, str] = {}
STABLE_MINTS = {
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}

WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
if not WEBAPP_URL and os.getenv("RAILWAY_PUBLIC_DOMAIN"):
    WEBAPP_URL = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
PORT = int(os.getenv("PORT", "8080"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Для постоянного хранения на Railway смонтируй volume и задай DATA_DIR на его путь
DATA_DIR = os.getenv("DATA_DIR", BASE_DIR)
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
TRADES_FILE = os.path.join(DATA_DIR, "trades.json")

# Настройки, доступные в мини-приложении: имя -> (тип, мин, макс, подпись)
SETTING_SPECS: dict[str, tuple] = {
    "SCAN_ENABLED": ("bool", None, None, "Сканирование включено"),
    "SCAN_INTERVAL": ("int", 10, 3600, "Интервал сканирования, сек."),
    "MIN_LIQUIDITY_USD": ("float", 0, 1e9, "Мин. ликвидность, $"),
    "MIN_AGE_MINUTES": ("int", 0, 100000, "Мин. возраст пары, мин."),
    "MAX_AGE_HOURS": ("int", 1, 10000, "Макс. возраст пары, ч."),
    "MIN_VOLUME_5M_USD": ("float", 0, 1e9, "Мин. объём за 5 мин, $"),
    "MIN_TXNS_5M": ("int", 0, 100000, "Мин. сделок за 5 мин"),
    "MIN_NARRATIVE_SCORE": ("int", 0, 100, "Мин. narrative score"),
    "RUGCHECK_REQUIRED": ("bool", None, None, "RugCheck обязателен"),
    "MIN_MCAP_USD": ("float", 0, 1e12, "Мин. капитализация (FDV), $"),
    "MAX_MCAP_USD": ("float", 0, 1e12, "Макс. капитализация (FDV), $"),
    "MIN_BUYERS_5M": ("int", 0, 100000, "Мин. покупок за 5 мин"),
    "MAX_RISK_SCORE": ("int", 0, 100, "Макс. риск RugCheck (0-100)"),
    "MAX_TOP1_PCT": ("float", 0, 100, "Макс. доля топ-1 холдера, %"),
    "MAX_TOP10_PCT": ("float", 0, 100, "Макс. доля топ-10 холдеров, %"),
    "MIN_LP_LOCKED_PCT": ("float", 0, 100, "Мин. залоченная ликвидность, %"),
    "BLOCK_AUTHORITIES": ("bool", None, None, "Отсекать mint/freeze authority (honeypot)"),
    "BLOCK_BUNDLES": ("bool", None, None, "Отсекать бандлы / инсайдеров"),
    "BLOCK_DUPLICATES": ("bool", None, None, "Отсекать копии известных токенов"),
    "MIN_EARLY_SCORE": ("int", 0, 100, "Мин. Early score (0 = выкл.)"),
    "TP1_PCT": ("float", 1, 100000, "TP1, % от цены входа"),
    "TP2_PCT": ("float", 1, 100000, "TP2, %"),
    "TP3_PCT": ("float", 1, 100000, "TP3, %"),
    "SL_PCT": ("float", 1, 99, "Stop Loss, %"),
    "INTEL_ENABLED": ("bool", None, None, "Модули анализа (снайперы, продажа, объём и др.)"),
    "BLOCK_SELL_RISK": ("bool", None, None, "Отсекать токены с признаками невозможной продажи (RISK)"),
    "BLOCK_WASH": ("bool", None, None, "Отсекать токены с признаками Wash Trading (RISK)"),
    "WATCH_ALERT_PCT": ("float", 1, 1000, "Алерт watchlist при движении, %"),
    "DEV_TRACK_TX": ("bool", None, None, "Слежка за девами: транзакции (покупки/продажи дев-кошельков)"),
    "SMART_TRACK_TX": ("bool", None, None, "Умные кошельки: алерты о покупках/продажах (не дев-кошельки)"),
    "DEV_TRACK_LAUNCHES": ("bool", None, None, "Слежка за девами: запуск новых токенов"),
    "DUP_ADVANCED": ("bool", None, None, "Advanced Duplicate Detection (название, тикер, картинка, соцсети)"),
    "BLOCK_DUP_STRONG": ("bool", None, None, "Отсекать копии с совпадением картинки/соцсетей (RISK)"),
    "MIN_UNIFIED_SCORE": ("int", 0, 100, "Мин. Unified Score (0 = выкл.; UNKNOWN не проходит)"),
    "DQ_ALERTS": ("bool", None, None, "Data Quality Monitor: алерты о сбоях источников"),
    "ALERT_SMART_BUY": ("bool", None, None, "Advanced Alerts: покупки Smart Money"),
    "ALERT_DEV_SELL": ("bool", None, None, "Advanced Alerts: продажи Dev"),
    "ALERT_SNIPERS": ("bool", None, None, "Advanced Alerts: снайперы в новом сигнале"),
    "ALERT_BREAKOUT": ("bool", None, None, "Advanced Alerts: пробои"),
    "ALERT_LIQ_REMOVAL": ("bool", None, None, "Advanced Alerts: вывод ликвидности"),
    "ALERT_RUG_THREAT": ("bool", None, None, "Advanced Alerts: угроза Rug Pull (2+ признака)"),
    "WATCH_LIQ_ALERTS": ("bool", None, None, "Watchlist 2.0: алерты при изменении ликвидности (5/10/20/30/50%)"),
    "PAPER_ENABLED": ("bool", None, None, "Paper Trading 2.0: виртуальная торговля сигналами"),
    "PAPER_POSITION_USD": ("float", 1, 1e7, "Paper: размер позиции, $"),
    "PAPER_FEE_PCT": ("float", 0, 20, "Paper: комиссия за сторону, %"),
    "PAPER_SLIPPAGE_PCT": ("float", 0, 50, "Paper: базовое проскальзывание, % (плюс влияние размера на пул)"),
    "PAPER_TP1_SELL_PCT": ("float", 0, 100, "Paper: доля позиции к продаже на TP1, %"),
    "PAPER_TP2_SELL_PCT": ("float", 0, 100, "Paper: доля позиции к продаже на TP2, %"),
}
SCAN_ENABLED = True
ALERT_SMART_BUY = ALERT_DEV_SELL = ALERT_SNIPERS = ALERT_BREAKOUT = ALERT_LIQ_REMOVAL = ALERT_RUG_THREAT = True
WATCH_LIQ_ALERTS = True
ALERT_SENT: dict[str, float] = {}
THREAT_FLAGS: dict[str, dict[str, float]] = {}
MARKET_VOL_HIST: list[float] = []
SOL_CACHE: dict = {"ts": 0.0, "h1": None, "h24": None}
INTEL_ENABLED = True
BLOCK_SELL_RISK = True
BLOCK_WASH = False
DEV_TRACK_TX = True
SMART_TRACK_TX = True
DEV_TRACK_LAUNCHES = True
DUP_ADVANCED = True
BLOCK_DUP_STRONG = False
MIN_UNIFIED_SCORE = 0
DQ_ALERTS = True
PAPER_ENABLED = True
PAPER_START_USD = float(os.getenv("PAPER_START_USD", "1000"))
PAPER_POSITION_USD = 50.0
PAPER_FEE_PCT = 0.5
PAPER_SLIPPAGE_PCT = 1.0
PAPER_TP1_SELL_PCT = 40.0
PAPER_TP2_SELL_PCT = 30.0
DQ = intel2.DataQuality()
DQ_ALERTED: dict[str, float] = {}
# Подключение Axiom: хранится на сервере, наружу отдаётся только в замаскированном виде
AXIOM: dict[str, str] = {"username": "", "token": ""}
# Пользователи, которым владелец разрешил пользоваться ботом: chat_id -> подпись
USERS: dict[str, str] = {}
SAVED_WALLETS = False  # True, если список кошельков уже сохранён в settings.json

GECKO_URL = "https://api.geckoterminal.com/api/v2/networks/solana/new_pools"
DEX_TOKEN_URL = "https://api.dexscreener.com/tokens/v1/solana/"
RUGCHECK_REPORT_URL = "https://api.rugcheck.xyz/v1/tokens/{}/report"
RUGCHECK_URL = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("solana-gem-hunter")

bot: Bot | None = None
dp = Dispatcher()
http: aiohttp.ClientSession | None = None
seen_pool_ids: set[str] = set()
GECKO_MULTI_URL = "https://api.geckoterminal.com/api/v2/networks/solana/pools/multi/{}"
PENDING_POOLS: dict[str, tuple[str, str | None]] = {}  # id пула -> (адрес, время создания)
PENDING_MAX_MINUTES = 45   # сколько минут новый пул перепроверяется, пока не пройдёт дешёвые фильтры
PENDING_BATCH = 30         # адресов в одном запросе pools/multi
JUP_RECENT_URL = "https://lite-api.jup.ag/tokens/v2/recent"
PENDING_MINTS: dict[str, str | None] = {}  # запасной источник: mint -> время создания
DONE_MINTS: set[str] = set()
# Отслеживаемые сигналы: mint -> данные о находке (в памяти, сбрасывается при рестарте)
tracked: dict[str, dict] = {}
GAIN_STEPS = [25, 50, 100, 200, 500, 1000, 2000]
TRACK_HOURS = 24
# История сигналов (Trade Tracker) и избранные монеты (Watchlist); хранятся в trades.json
TRADES: list[dict] = []
WATCH: dict[str, dict] = {}  # избранное владельца
USER_WATCH: dict[str, dict[str, dict]] = {}  # избранное остальных пользователей: chat_id -> {mint: данные}
# Личные настройки пользователей (не владельца): chat_id -> {ключ: значение}
FILTER_KEYS = (
    "MIN_LIQUIDITY_USD", "MIN_AGE_MINUTES", "MAX_AGE_HOURS", "MIN_VOLUME_5M_USD", "MIN_TXNS_5M", "MIN_NARRATIVE_SCORE",
    "RUGCHECK_REQUIRED", "MIN_MCAP_USD", "MAX_MCAP_USD", "MIN_BUYERS_5M", "MAX_RISK_SCORE", "MAX_TOP1_PCT", "MAX_TOP10_PCT",
    "MIN_LP_LOCKED_PCT", "BLOCK_AUTHORITIES", "BLOCK_BUNDLES", "BLOCK_DUPLICATES", "MIN_EARLY_SCORE", "BLOCK_SELL_RISK",
    "BLOCK_WASH", "BLOCK_DUP_STRONG", "MIN_UNIFIED_SCORE")
PER_USER_KEYS = FILTER_KEYS + (
    "ALERT_SMART_BUY", "ALERT_DEV_SELL", "ALERT_SNIPERS", "ALERT_BREAKOUT", "ALERT_LIQ_REMOVAL", "ALERT_RUG_THREAT",
    "DQ_ALERTS", "WATCH_ALERT_PCT", "WATCH_LIQ_ALERTS",
    "TP1_PCT", "TP2_PCT", "TP3_PCT", "SL_PCT", "DEV_TRACK_TX", "SMART_TRACK_TX", "DEV_TRACK_LAUNCHES",
    "PAPER_ENABLED", "PAPER_POSITION_USD", "PAPER_FEE_PCT", "PAPER_SLIPPAGE_PCT", "PAPER_TP1_SELL_PCT", "PAPER_TP2_SELL_PCT")
USER_SETTINGS: dict[str, dict] = {}
USER_DEFAULTS = {k: globals()[k] for k in PER_USER_KEYS}  # значения до загрузки сохранённых настроек

def wl(uid: Any) -> dict[str, dict]:
    """Избранное конкретного пользователя."""
    return WATCH if is_owner(uid) else USER_WATCH.setdefault(str(uid), {})

USER_WALLETS: dict[str, dict[str, str]] = {}  # личные списки кошельков остальных пользователей

def wallets_of(uid: Any) -> dict[str, str]:
    return WALLETS if is_owner(uid) else USER_WALLETS.setdefault(str(uid), {})

def scan_cfg(uid: Any) -> dict:
    """Фильтры сканера пользователя и его кошельки (ключ _W)."""
    c = {k: uset(uid, k) for k in FILTER_KEYS}
    c["_W"] = wallets_of(uid)
    return c

def set_user_setting(uid: Any, key: str, value: Any) -> None:
    if is_owner(uid):
        globals()[key] = value
    else:
        USER_SETTINGS.setdefault(str(uid), {})[key] = value
    save_settings()

def my_trade(t: dict, uid: Any) -> bool:
    r = t.get("recipients")
    return r is None or str(uid) in r

def user_view(t: dict, uid: Any) -> tuple[str, float]:
    """Статус и результат сделки с точки зрения пользователя (у каждого свои TP/SL)."""
    us = (t.get("u") or {}).get(str(uid))
    if us is None:
        return t.get("status", "open"), number(t.get("exit_pct") if t.get("status") != "open" else t.get("last_pct"))
    if us.get("closed"):
        return "closed", number(us.get("exit_pct"))
    return "open", number(t.get("last_pct"))

def uset(uid: Any, key: str) -> Any:
    """Значение личной настройки: у владельца глобальная, у остальных своя или значение по умолчанию."""
    if is_owner(uid):
        return globals()[key]
    return USER_SETTINGS.get(str(uid), {}).get(key, USER_DEFAULTS[key])
# Обзор рынка по последним просканированным парам
MARKET: dict = {"state": None, "buys": 0.0, "sells": 0.0, "updated": None, "pools": 0, "volume_m5": 0.0, "avg_liq": 0.0, "top": [], "words": [], "narratives": []}
RUG_CACHE: dict[str, tuple[float, dict]] = {}

# Простая эвристика по ключевым словам, а не полноценный анализ трендов.
NARRATIVE_KEYWORDS = {
    "ai": 16, "agent": 14, "robot": 10, "meme": 8, "pepe": 8,
    "dog": 5, "cat": 5, "trump": 8, "politics": 8, "gaming": 8,
    "game": 6, "depin": 12, "infra": 8, "solana": 4, "community": 5,
    "viral": 8, "elon": 8, "mascot": 5,
}

def load_saved_settings() -> None:
    global AXIOM, SAVED_WALLETS
    migrate_legacy_files()
    for key, value in (db.kv_get("settings") or {}).items():
        try:
            apply_setting(key, value)
        except ValueError:
            pass
    ax = db.kv_get("axiom") or {}
    AXIOM = {"username": str(ax.get("username", "")), "token": str(ax.get("token", ""))}
    USERS.update(db.load_users())
    USER_SETTINGS.update(db.kv_get("user_settings") or {})
    USER_WALLETS.update(db.kv_get("user_wallets") or {})
    if db.kv_get("wallets_saved"):
        SAVED_WALLETS = True
        WALLETS.clear()
        WALLETS.update(db.load_wallets())

def save_settings() -> None:
    db.kv_set("settings", current_settings())
    db.kv_set("axiom", AXIOM)
    db.replace_users(USERS)
    db.kv_set("user_settings", USER_SETTINGS)
    db.kv_set("user_wallets", USER_WALLETS)
    db.replace_wallets(WALLETS)
    db.kv_set("wallets_saved", True)

def migrate_legacy_files() -> None:
    """Однократный импорт settings.json / trades.json из прежней версии в базу."""
    if db.kv_get("legacy_imported"):
        return
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        db.kv_set("settings", data.get("settings") or {})
        db.kv_set("axiom", data.get("axiom") or {})
        db.replace_users({str(k): str(v) for k, v in (data.get("users") or {}).items()})
        if isinstance(data.get("wallets"), dict):
            db.replace_wallets({str(k): str(v) for k, v in data["wallets"].items()})
            db.kv_set("wallets_saved", True)
    except (FileNotFoundError, ValueError):
        pass
    try:
        with open(TRADES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        db.save_trades([t for t in data.get("trades", []) if isinstance(t, dict)], data.get("watch") or {})
    except (FileNotFoundError, ValueError):
        pass
    db.kv_set("legacy_imported", True)

def current_settings() -> dict:
    return {key: globals()[key] for key in SETTING_SPECS}

def apply_setting(key: str, value: Any) -> None:
    if key not in SETTING_SPECS:
        raise ValueError(f"Неизвестная настройка: {key}")
    kind, lo, hi, _ = SETTING_SPECS[key]
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{key}: ожидается true/false")
        globals()[key] = value
        return
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key}: ожидается число")
    if num != num or not lo <= num <= hi:
        raise ValueError(f"{key}: допустимо от {lo:g} до {hi:g}")
    globals()[key] = int(num) if kind == "int" else num

def mask(token: str) -> str:
    return "" if not token else ("•" * 8 + token[-4:] if len(token) > 8 else "•" * len(token))

def load_wallets(path: str = "wallets.txt") -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), path), encoding="utf-8") as f:
            for line in f:
                if "|" in line:
                    addr, name = line.strip().split("|", 1)
                    result[addr.strip()] = name.strip()
    except FileNotFoundError:
        pass
    return result

WALLETS = load_wallets()

def is_owner(chat_id: Any) -> bool:
    return bool(OWNER_CHAT_ID) and str(chat_id) == OWNER_CHAT_ID

def is_allowed(chat_id: Any) -> bool:
    return is_owner(chat_id) or str(chat_id) in USERS

def recipients() -> list[int]:
    ids = [OWNER_CHAT_ID, *USERS]
    return [int(i) for i in dict.fromkeys(ids) if i.lstrip("-").isdigit()]

async def broadcast(text: str, to: list | None = None, flag: str | None = None) -> None:
    """to — только этим chat_id (None = всем); flag — личная настройка-переключатель получателя."""
    ids = recipients() if to is None else [int(i) for i in to if str(i).lstrip("-").isdigit()]
    for chat_id in ids:
        if flag and not uset(chat_id, flag):
            continue
        try:
            await bot.send_message(chat_id, text, parse_mode="HTML", disable_web_page_preview=True)
        except Exception as exc:
            log.warning("Не удалось отправить %s: %s", chat_id, exc)

async def send_alert(kind: str, mint: str, text: str, cooldown: float = adv.ALERT_COOLDOWN, signal: str | None = None,
                     to: list | None = None) -> None:
    """Advanced Alerts: личный переключатель вида, защита от повторов, журнал. signal — признак для оценки угрозы Rug Pull."""
    now = time.time()
    if signal and mint:
        adv.add_threat(THREAT_FLAGS, mint, signal, now)
    flag = adv.ALERT_KINDS[kind][2]
    ids = recipients() if to is None else [int(i) for i in to]
    if not any(uset(i, flag) for i in ids):
        return
    if not adv.should_send(ALERT_SENT, kind, mint, now, cooldown):
        return
    adv.log_alert(kind, mint, text)
    await broadcast(text, to=ids, flag=flag)
    if signal and mint:
        await threat_check(mint, to)

async def threat_check(mint: str, to: list | None = None) -> None:
    t = adv.rug_threat(THREAT_FLAGS.get(mint), time.time())
    if t["status"] != "RISK":
        return
    tr = tracked.get(mint)
    label = f"{tr['name']} (${tr['symbol']})" if tr else mint[:8] + "…"
    if not any(uset(i, "ALERT_RUG_THREAT") for i in (recipients() if to is None else to)) or not adv.should_send(ALERT_SENT, "RUG_THREAT", mint, time.time(), 6 * 3600):
        return
    text = (f"☠️ <b>Угроза Rug Pull: {label}</b>\nСовпало несколько признаков: " + "; ".join(t["notes"]) +
            ".\n⚠️ Это эвристика по доступным данным: она не доказывает мошенничество и не заменяет собственную проверку.\n"
            f"<code>{mint}</code>")
    adv.log_alert("RUG_THREAT", mint, text)
    await broadcast(text, to=to, flag="ALERT_RUG_THREAT")


def save_trades() -> None:
    db.save_trades(TRADES, WATCH)
    db.kv_set("user_watch", USER_WATCH)

def load_trades() -> None:
    trades, watch = db.load_trades()
    TRADES.extend(trades)
    WATCH.update(watch)
    USER_WATCH.update(db.kv_get("user_watch") or {})
    for tr in TRADES:  # открытые сделки продолжают отслеживаться после рестарта
        if tr.get("status") == "open" or any(not v.get("closed") for v in (tr.get("u") or {}).values()):
            tracked[tr["mint"]] = {
                "name": tr["name"], "symbol": tr["symbol"], "price": tr["entry"], "url": tr["url"],
                "found_at": datetime.fromisoformat(tr["found_at"]), "notified": set(tr.get("hits", [])),
                "last": tr.get("last") or tr["entry"], "max_pct": tr.get("max_pct", 0.0), "trade": tr,
                "liq": tr.get("liq", 0.0),
            }

def trade_stats(uid: Any = None) -> dict:
    uid = OWNER_CHAT_ID if uid is None else uid
    mine = [(t, *user_view(t, uid)) for t in TRADES if my_trade(t, uid)]
    closed = [(t, st, ex) for t, st, ex in mine if st == "closed"]
    wins = [x for x in closed if x[2] > 0]
    curve, total = [], 0.0
    for _, _, ex in closed[-100:]:
        total += ex
        curve.append(round(total, 1))
    pnl = [ex for _, _, ex in closed]
    return {
        "signals": len(mine), "open": len(mine) - len(closed), "closed": len(closed),
        "wins": len(wins), "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
        "total_pnl": round(sum(pnl), 1), "avg_pnl": round(sum(pnl) / len(pnl), 1) if pnl else 0.0,
        "best": round(max(pnl), 1) if pnl else 0.0, "worst": round(min(pnl), 1) if pnl else 0.0,
        "curve": curve,
    }

async def rug_report(mint: str, fresh: bool = False) -> dict:
    cached = RUG_CACHE.get(mint)
    if cached and not fresh and asyncio.get_event_loop().time() - cached[0] < 300:
        return cached[1]
    try:
        report = await get_json(RUGCHECK_REPORT_URL.format(mint))
    except Exception as exc:
        log.warning("RugCheck report error for %s: %s", mint, exc)
        return {}
    if not isinstance(report, dict):
        return {}
    RUG_CACHE[mint] = (asyncio.get_event_loop().time(), report)
    if len(RUG_CACHE) > 300:
        for key in list(RUG_CACHE)[:100]:
            RUG_CACHE.pop(key, None)
    return report

def anti_rug(report: dict, C: dict | None = None) -> tuple[bool, list[str], dict]:
    C = C or scan_cfg(OWNER_CHAT_ID)
    """Анти-раг проверка по полному отчёту RugCheck: (проходит, причины отказа, метрики)."""
    if not report:
        return (not C["RUGCHECK_REQUIRED"], ["нет отчёта RugCheck"], {})
    known = report.get("knownAccounts") or {}
    pcts, insiders_pct = [], 0.0
    for h in report.get("topHolders") or []:
        h = h or {}
        info = known.get(h.get("address")) or known.get(h.get("owner")) or {}
        if str(info.get("type", "")).upper() in {"AMM", "CEX", "PROTOCOL"}:
            continue
        pct = number(h.get("pct"))
        pcts.append(pct)
        if h.get("insider"):
            insiders_pct += pct
    pcts.sort(reverse=True)
    lp_locked = max((number(((m or {}).get("lp") or {}).get("lpLockedPct")) for m in report.get("markets") or []), default=0.0)
    bundle = number(report.get("graphInsidersDetected")) > 0 or bool(report.get("insiderNetworks"))
    metrics = {
        "top1": round(pcts[0], 1) if pcts else 0.0, "top10": round(sum(pcts[:10]), 1),
        "lp_locked": round(lp_locked, 1), "risk": int(number(report.get("score_normalised"))),
        "insiders": round(insiders_pct, 1), "bundle": bundle, "holders": int(number(report.get("totalHolders"))),
        "mint_auth": bool(report.get("mintAuthority")), "freeze_auth": bool(report.get("freezeAuthority")),
    }
    bad = []
    if report.get("rugged"):
        bad.append("токен помечен как rug")
    if C["BLOCK_AUTHORITIES"] and (metrics["mint_auth"] or metrics["freeze_auth"]):
        bad.append("есть mint/freeze authority")
    if metrics["top1"] > C["MAX_TOP1_PCT"]:
        bad.append(f"топ-1 холдер {metrics['top1']}%")
    if metrics["top10"] > C["MAX_TOP10_PCT"]:
        bad.append(f"топ-10 холдеров {metrics['top10']}%")
    if lp_locked < C["MIN_LP_LOCKED_PCT"]:
        bad.append(f"LP залочена {lp_locked:.0f}%")
    if metrics["risk"] > C["MAX_RISK_SCORE"]:
        bad.append(f"риск RugCheck {metrics['risk']}")
    if C["BLOCK_BUNDLES"] and bundle:
        bad.append("бандл / связанные кошельки")
    return (not bad, bad, metrics)

async def find_duplicate(name: str, symbol: str, mint: str, created_ms: float) -> str | None:
    """Ищет более старый и ликвидный токен с тем же тикером на Solana."""
    try:
        data = await get_json("https://api.dexscreener.com/latest/dex/search", params={"q": symbol})
    except Exception as exc:
        log.warning("Duplicate search error for %s: %s", symbol, exc)
        return None
    for pair in (data or {}).get("pairs") or []:
        base = pair.get("baseToken") or {}
        if pair.get("chainId") != "solana" or base.get("address") == mint:
            continue
        if str(base.get("symbol", "")).lower() != symbol.lower():
            continue
        if number((pair.get("liquidity") or {}).get("usd")) >= 20000 and number(pair.get("pairCreatedAt")) < created_ms:
            return f"{base.get('name', symbol)} ({base.get('address', '')[:6]}…)"
    return None

def early_score(age: float, buys: int, sells: int, liquidity: float, volume: float) -> int:
    score = 40 if age <= 30 else 25 if age <= 90 else 10 if age <= 240 else 0
    ratio = buys / max(1, sells)
    score += 25 if ratio >= 3 else 15 if ratio >= 1.8 else 5
    score += 20 if liquidity and volume / liquidity >= 0.3 else 10 if liquidity and volume / liquidity >= 0.1 else 0
    score += 15 if buys >= 40 else 8 if buys >= 20 else 0
    return min(100, score)

async def wallet_intel(mint: str, report: dict | None = None, W: dict | None = None) -> tuple[str | None, list[str]]:
    """Создатель токена и топ-холдеры из списка отслеживаемых кошельков."""
    report = report if report is not None else await rug_report(mint)
    if not report:
        return None, []
    W = WALLETS if W is None else W
    creator = W.get(str(report.get("creator") or ""))
    holders = []
    for h in report.get("topHolders") or []:
        name = W.get(str((h or {}).get("owner") or ""))
        if name and name not in holders:
            holders.append(name)
    return creator, holders

def number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default

async def get_json(url: str, params: dict | None = None) -> Any:
    assert http is not None
    src = url.split("/")[2]
    for attempt in range(4):
        t0 = time.monotonic()
        try:
            async with http.get(url, params=params) as response:
                if response.status >= 400:
                    db.api_error(src, response.status, url[:200])
                # 4xx кроме 401/403/429 (например 404 «токен не найден») — источник ответил, это не сбой
                answered = response.status < 400 or response.status in (400, 404)
                DQ.record(src, answered, time.monotonic() - t0, response.status)
                if response.status == 429 and attempt < 3:
                    delay = min(30.0, number(response.headers.get("Retry-After"), 2.0 * (attempt + 1)))
                else:
                    response.raise_for_status()
                    return await response.json()
        except aiohttp.ClientResponseError:
            raise
        except Exception:
            DQ.record(src, False, time.monotonic() - t0, None)
            raise
        await asyncio.sleep(delay)

async def get_bytes(url: str, limit: int = 1_000_000) -> bytes | None:
    """Скачивает небольшой файл (картинку токена) для сверки; None при ошибке или слишком большом размере."""
    assert http is not None
    if not url.startswith("https://"):
        return None
    async with http.get(url) as response:
        if response.status != 200 or number(response.headers.get("Content-Length")) > limit:
            return None
        data = await response.content.read(limit + 1)
        return data if len(data) <= limit else None

def narrative_score(name: str, symbol: str) -> tuple[int, list[str]]:
    text = f"{name} {symbol}".lower()
    matches = [word for word in NARRATIVE_KEYWORDS if word in text]
    return min(100, sum(NARRATIVE_KEYWORDS[word] for word in matches)), matches[:5]

def age_in_minutes(created_at: str | None) -> float:
    if not created_at:
        return 10**9
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - created).total_seconds() / 60
    except ValueError:
        return 10**9

def included_items(payload: dict) -> dict:
    return {
        item.get("id"): item
        for item in payload.get("included", [])
        if item.get("id")
    }

def extract_base_token(pool: dict, included: dict) -> tuple[str, str, str]:
    relation = pool.get("relationships", {}).get("base_token", {}).get("data") or {}
    token_id = relation.get("id", "")
    token = included.get(token_id, {}).get("attributes", {})
    mint = token_id.split("_", 1)[1] if "_" in token_id else ""
    return token.get("name", "Unknown"), token.get("symbol", "???"), mint

async def check_rug(mint: str, C: dict | None = None) -> tuple[bool, str]:
    C = C or scan_cfg(OWNER_CHAT_ID)
    try:
        report = await get_json(RUGCHECK_URL.format(mint))
    except Exception as exc:
        return (not C["RUGCHECK_REQUIRED"], f"RugCheck недоступен ({type(exc).__name__})")

    if not isinstance(report, dict):
        return False, "Нет корректного отчёта RugCheck"

    risks = report.get("risks") or []
    dangerous = []
    for risk in risks:
        if not isinstance(risk, dict):
            continue
        level = str(risk.get("level", risk.get("severity", ""))).lower()
        if level in {"danger", "critical", "high"}:
            name = str(risk.get("name") or risk.get("description") or level)
            if name.strip().lower() not in RUGCHECK_IGNORE_FLAGS:
                dangerous.append(name)

    if dangerous:
        return False, "Опасные флаги: " + ", ".join(dangerous[:3])
    return True, "Отчёт получен; ручная проверка обязательна"

async def get_dex_data(mint: str) -> dict | None:
    try:
        rows = await get_json(DEX_TOKEN_URL + mint)
        if isinstance(rows, list) and rows:
            return max(rows, key=lambda row: number((row.get("liquidity") or {}).get("usd")))
    except Exception as exc:
        log.warning("DexScreener error for %s: %s", mint, exc)
    return None

async def get_dex_pairs(mint: str) -> list[dict]:
    try:
        rows = await get_json(DEX_TOKEN_URL + mint)
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    except Exception as exc:
        log.warning("DexScreener pairs error for %s: %s", mint, exc)
        return []

async def run_analysis(mint: str, pool: str, report: dict, price: float, liquidity: float, fdv: float,
                       attrs: dict | None, holders: list[str]) -> dict:
    return await intel.analyze(get_json, rpc if SOLANA_RPC_URL else None, mint=mint, pool=pool, report=report,
                               price=price, liquidity=liquidity, fdv=fdv, attrs=attrs, known_holders=holders)

async def extend_analysis(a: dict | None, *, mint: str, name: str, symbol: str, dex: dict | None, report: dict,
                          metrics: dict | None, rug_ok: bool | None, early: float | None, narrative: float | None,
                          buys: float, sells: float, liquidity: float, volume: float, created_ms: float) -> dict:
    """Добавляет к анализу модули этапа 3: Duplicates, Data Quality, Unified Score (прежние ключи не трогает)."""
    a = dict(a or {})
    if DUP_ADVANCED:
        info = (dex or {}).get("info") or {}
        a["dup"] = await intel.safe(intel2.duplicate_check(
            get_json, get_bytes, mint=mint, name=name, symbol=symbol, image=info.get("imageUrl"),
            socials=intel2.social_keys(info), created_ms=created_ms))
    a["dq"] = intel2.token_data_quality(report, dex, a, DQ.report())
    a["unified"] = intel2.unified_score(
        antirug=intel2.antirug_component(report, metrics), early=early, smart=intel2.smart_component(a.get("smart")),
        market=intel2.market_component(buys, sells, liquidity, volume), narrative=narrative, analysis=a, rug_ok=rug_ok)
    return a

async def inspect_pool(pool: dict, included: dict, C: dict | None = None) -> dict | None:
    C = C or scan_cfg(OWNER_CHAT_ID)
    name, symbol, mint = extract_base_token(pool, included)
    if not mint:
        return None

    attrs = pool.get("attributes", {})
    age = age_in_minutes(attrs.get("pool_created_at"))
    liquidity = number(attrs.get("reserve_in_usd"))
    volume = attrs.get("volume_usd") or {}
    volume_5m = number(volume.get("m5"))
    transactions = attrs.get("transactions") or {}
    tx5 = transactions.get("m5") or {}
    buys = int(number(tx5.get("buys")))
    sells = int(number(tx5.get("sells")))

    if not C["MIN_AGE_MINUTES"] <= age <= C["MAX_AGE_HOURS"] * 60:
        return None
    if liquidity < C["MIN_LIQUIDITY_USD"] or volume_5m < C["MIN_VOLUME_5M_USD"]:
        return None
    if buys + sells < C["MIN_TXNS_5M"] or sells > buys * 1.5 or buys < C["MIN_BUYERS_5M"]:
        return None
    fdv_usd = number(attrs.get("fdv_usd"))
    if fdv_usd and not C["MIN_MCAP_USD"] <= fdv_usd <= C["MAX_MCAP_USD"]:
        return None

    if pool.get("id"):
        seen_pool_ids.add(pool["id"])  # дошёл до платных проверок: решение принято, повторно не разбираем
    safe, risk_message = await check_rug(mint, C)
    if not safe:
        log.info("Rejected %s: %s", symbol, risk_message)
        return None

    report = await rug_report(mint)
    ok, bad, metrics = anti_rug(report, C)
    if not ok:
        log.info("Anti-rug rejected %s: %s", symbol, ", ".join(bad))
        return None

    created_ms = (datetime.now(timezone.utc).timestamp() - age * 60) * 1000
    duplicate = await find_duplicate(name, symbol, mint, created_ms)
    if duplicate and C["BLOCK_DUPLICATES"]:
        log.info("Duplicate rejected %s: copy of %s", symbol, duplicate)
        return None

    early = early_score(age, buys, sells, liquidity, volume_5m)
    if early < C["MIN_EARLY_SCORE"]:
        return None

    dex = await get_dex_data(mint)
    if dex:
        liquidity = max(liquidity, number((dex.get("liquidity") or {}).get("usd")))

    score, themes = narrative_score(name, symbol)
    words = {w for w in re.split(r"[^a-z0-9]+", f"{name} {symbol}".lower()) if len(w) >= 3}
    trend = sorted(words & set(MARKET["words"]))
    if trend:
        score = min(100, score + 15)
        themes = (themes + [f"тренд:{w}" for w in trend])[:6]
    dev_name, smart_holders = await wallet_intel(mint, report, C["_W"])
    # Известный дев или 2+ отслеживаемых кошелька среди холдеров заменяют нарратив-фильтр
    trusted = bool(dev_name) or len(smart_holders) >= 2
    if score < C["MIN_NARRATIVE_SCORE"] and not trusted:
        return None

    pool_address = attrs.get("address", "")
    price_now = number((dex or {}).get("priceUsd")) or number(attrs.get("base_token_price_usd"))
    analysis = None
    if INTEL_ENABLED:
        analysis = await run_analysis(mint, pool_address, report, price_now, liquidity, fdv_usd, attrs, smart_holders)
    try:
        analysis = await extend_analysis(analysis, mint=mint, name=name, symbol=symbol, dex=dex, report=report, metrics=metrics,
                                         rug_ok=ok, early=early, narrative=score, buys=buys, sells=sells,
                                         liquidity=liquidity, volume=volume_5m, created_ms=created_ms)
    except Exception:
        log.exception("extend_analysis")
    if C["MIN_UNIFIED_SCORE"] and not (analysis and "unified" in analysis):
        return None  # оценка не посчитана: UNKNOWN не проходит активный фильтр
    if analysis and "unified" in analysis:
        u = analysis["unified"]
        if C["MIN_UNIFIED_SCORE"] and (u["data"].get("score") is None or u["data"]["score"] < C["MIN_UNIFIED_SCORE"]):
            log.info("Unified Score rejected %s: %s", symbol, u["data"].get("score"))
            return None
        if C["BLOCK_DUP_STRONG"] and (analysis.get("dup") or {}).get("status") == "RISK":
            log.info("Advanced duplicate rejected %s", symbol)
            return None
    if analysis:
        if C["BLOCK_SELL_RISK"] and analysis.get("sell", {}).get("status") == "RISK":
            log.info("Sellability rejected %s: %s", symbol, "; ".join(analysis["sell"]["notes"]))
            return None
        if C["BLOCK_WASH"] and analysis.get("volume", {}).get("status") == "RISK":
            log.info("Wash trading rejected %s", symbol)
            return None
    return {
        "analysis": analysis,
        "name": name,
        "symbol": symbol,
        "mint": mint,
        "pool": pool_address,
        "age": age,
        "liquidity": liquidity,
        "volume": volume_5m,
        "buys": buys,
        "sells": sells,
        "fdv": number(attrs.get("fdv_usd")),
        "score": score,
        "themes": themes,
        "risk": risk_message,
        "dev": dev_name,
        "smart": smart_holders,
        "metrics": metrics,
        "early": early,
        "duplicate": duplicate,
        "creator": str(report.get("creator") or ""),
        "creator_balance": number(report.get("creatorBalance")),
        "wallets_in": {n: h_pct for n, h_pct in holder_pcts(report, C["_W"]).items()},
        "price": number((dex or {}).get("priceUsd")) or number(attrs.get("base_token_price_usd")),
        "dex_url": (dex or {}).get("url"),
        "url": (dex or {}).get("url") or f"https://www.geckoterminal.com/solana/pools/{pool_address}",
    }

def holder_pcts(report: dict, W: dict | None = None) -> dict[str, float]:
    """Доля каждого отслеживаемого кошелька среди топ-холдеров."""
    W = WALLETS if W is None else W
    result: dict[str, float] = {}
    for h in report.get("topHolders") or []:
        name = W.get(str((h or {}).get("owner") or ""))
        if name:
            result[name] = number(h.get("pct"))
    return result

def user_tp(uid: Any = None) -> tuple[float, float, float]:
    uid = OWNER_CHAT_ID if uid is None else uid
    return uset(uid, "TP1_PCT"), uset(uid, "TP2_PCT"), uset(uid, "TP3_PCT")

def levels(price: float, uid: Any = None) -> dict:
    uid = OWNER_CHAT_ID if uid is None else uid
    return {
        "tp": [price * (1 + x / 100) for x in user_tp(uid)],
        "sl": price * (1 - uset(uid, "SL_PCT") / 100),
    }

def reasons(item: dict) -> list[str]:
    m = item.get("metrics") or {}
    out = [f"ликвидность ${item['liquidity']:,.0f}, объём 5м ${item['volume']:,.0f}",
           f"давление покупателей {item['buys']}/{item['sells']}"]
    if item["themes"]:
        out.append("нарратив: " + ", ".join(item["themes"]))
    if item.get("dev"):
        out.append(f"известный дев {item['dev']}")
    if item.get("smart"):
        out.append("смарт-кошельки: " + ", ".join(item["smart"][:4]))
    if m.get("lp_locked", 0) >= 50:
        out.append(f"LP залочена на {m['lp_locked']:.0f}%")
    if item.get("early", 0) >= 60:
        out.append(f"ранний вход (Early {item['early']})")
    return out

def make_signal(item: dict, uid: Any = None) -> str:
    uid = OWNER_CHAT_ID if uid is None else uid
    lv = levels(item["price"], uid)
    m = item.get("metrics") or {}
    price = item["price"]
    tps = " | ".join(f"TP{i + 1} ${p:.10g} (+{pc:g}%)" for i, (p, pc) in enumerate(zip(lv["tp"], user_tp(uid))))
    guard = ""
    if m:
        guard = (f"🛡 Anti-Rug: риск {m['risk']}/100, топ-1 {m['top1']}%, топ-10 {m['top10']}%, "
                 f"LP lock {m['lp_locked']:.0f}%, холдеров {m['holders']}\n"
                 f"Authority: {'есть' if m['mint_auth'] or m['freeze_auth'] else 'отозваны'}, "
                 f"бандлы: {'найдены' if m['bundle'] else 'нет'}"
                 + (f", копия: {item['duplicate']}" if item.get("duplicate") else "") + "\n")
    return (
        "🟢 <b>SOLANA GEM HUNTER</b>"
        + (" 🌱 <b>EARLY GEM</b>" if item.get("early", 0) >= 60 else "") + "\n\n"
        f"<b>{item['name']} (${item['symbol']})</b>\n"
        f"Вход: ${price:.10g}\n"
        f"{tps}\n"
        f"Stop Loss: ${lv['sl']:.10g} (-{uset(uid, 'SL_PCT'):g}%)\n"
        f"💡 Почему: {'; '.join(reasons(item))}\n\n"
        f"Возраст пары: {item['age']:.0f} мин.\n"
        f"Ликвидность: ${item['liquidity']:,.0f}\n"
        f"Объём за 5 мин: ${item['volume']:,.0f}\n"
        f"FDV: ${item['fdv']:,.0f}\n"
        f"Нарратив-score: {item['score']}/100\n"
        + guard
        + (f"👤 <b>Известный дев:</b> {item['dev']}\n" if item.get("dev") else "")
        + (f"🧠 <b>Отслеживаемые кошельки в топ-холдерах:</b> {', '.join(item['smart'][:8])}\n" if item.get("smart") else "")
        + (("\n🔬 <b>Анализ</b> (UNKNOWN = данных недостаточно, это не «безопасно»)\n"
            + intel.format_analysis(item.get("analysis")) + "\n") if item.get("analysis") else "")
        + "\n"
        "⚠️ Это предварительный фильтр, не гарантия безопасности или прибыли.\n\n"
        f'<a href="{item["url"]}">Открыть пару</a> | '
        f'<a href="https://axiom.trade/meme/{item["pool"]}">Axiom</a>\n'
        f"🔗 <a href=\"https://dexscreener.com/solana/{item['mint']}\">DexScreener</a> | "
        f"<a href=\"https://solscan.io/token/{item['mint']}\">Solscan</a> | "
        f"<a href=\"https://rugcheck.xyz/tokens/{item['mint']}\">RugCheck</a>\n"
        f"<code>{item['mint']}</code>"
    )

def fmt_pct(p: float) -> str:
    return f"{p:+.1f}%"

async def current_price(mint: str) -> float:
    dex = await get_dex_data(mint)
    return number((dex or {}).get("priceUsd"))

# ---------- Paper Trading 2.0 ----------
PAPER_ACCT: dict = {}  # счёт владельца
PAPER_ACCTS: dict[str, dict] = {}  # счета остальных пользователей
PAPER_OUT: list[tuple[str, str]] = []

def acct_of(uid: Any) -> dict:
    if is_owner(uid):
        return PAPER_ACCT
    return PAPER_ACCTS.setdefault(str(uid), paper.new_account(PAPER_START_USD))

def paper_load() -> None:
    global PAPER_ACCT
    PAPER_ACCT = db.kv_get("paper_account") or paper.new_account(PAPER_START_USD)
    PAPER_ACCTS.update(db.kv_get("paper_accounts") or {})

def paper_save() -> None:
    db.kv_set("paper_account", PAPER_ACCT)
    db.kv_set("paper_accounts", PAPER_ACCTS)

def paper_cost(uid: Any) -> dict:
    return {"fee_pct": uset(uid, "PAPER_FEE_PCT"), "slip_pct": uset(uid, "PAPER_SLIPPAGE_PCT")}

def paper_pos(trade: dict, uid: Any) -> dict | None:
    p = trade.get("paper") if is_owner(uid) else (trade.get("paper_u") or {}).get(str(uid))
    return p if isinstance(p, dict) else None

def paper_open(trade: dict, price: float, liquidity: float, uid: Any = None) -> None:
    uid = OWNER_CHAT_ID if uid is None else uid
    pos = paper.open_position(acct_of(uid), price, uset(uid, "PAPER_POSITION_USD"), liquidity, **paper_cost(uid))
    if not pos:
        log.info("Paper: позиция по %s не открыта (нет цены или недостаточно виртуального баланса)", trade.get("symbol"))
        return
    if is_owner(uid):
        trade["paper"] = pos
    else:
        trade.setdefault("paper_u", {})[str(uid)] = pos
    fill = pos["fills"][0]
    PAPER_OUT.append((str(uid), f"📄 <b>Paper: куплено ${trade['symbol']}</b> на ${pos['size']:,.2f} "
                     f"(проскальзывание {fill['impact']:.1f}%, комиссия ${fill['fee']:.2f}); цена исполнения ${pos['entry_eff']:.10g}"))

def paper_tp(t: dict, step: float, price: float, uid: Any = None) -> None:
    uid = OWNER_CHAT_ID if uid is None else uid
    pos = paper_pos(t["trade"], uid)
    if not pos or pos["status"] != "open":
        return
    tp1, tp2, _ = user_tp(uid)
    for idx, tp, share in ((1, tp1, uset(uid, "PAPER_TP1_SELL_PCT")), (2, tp2, uset(uid, "PAPER_TP2_SELL_PCT"))):
        if step == tp:
            net = paper.partial_tp(acct_of(uid), pos, idx, price, t.get("liq", 0.0), share, **paper_cost(uid))
            if net is not None:
                PAPER_OUT.append((str(uid), f"📄 <b>Paper: частичная фиксация ${t['symbol']} на TP{idx}</b>: продано {share:g}% позиции, "
                                 f"выручка ${net:,.2f}; остаток держится дальше"))
            return

def paper_close(t: dict, reason: str, uid: Any = None) -> None:
    uid = OWNER_CHAT_ID if uid is None else uid
    pos = paper_pos(t["trade"], uid)
    if not pos or pos["status"] != "open":
        return
    price = t.get("last") or t["trade"].get("last") or 0.0
    pnl = paper.close_position(acct_of(uid), pos, price, t.get("liq", 0.0), reason, **paper_cost(uid))
    if pnl is not None:
        PAPER_OUT.append((str(uid), f"📄 <b>Paper: закрыта ${t['symbol']}</b> ({reason}): PnL {pnl:+,.2f}$ ({pos['pnl_pct']:+.1f}%) "
                         f"после комиссий ${pos['fees']:.2f} и проскальзывания"))

def paper_positions(uid: Any = None) -> list[dict]:
    uid = OWNER_CHAT_ID if uid is None else uid
    return [p for p in (paper_pos(t, uid) for t in TRADES) if p]

def paper_equity(uid: Any = None) -> float:
    uid = OWNER_CHAT_ID if uid is None else uid
    open_ = [(p, t.get("last") or t.get("entry") or 0.0) for t in TRADES
             for p in [paper_pos(t, uid)] if p and p["status"] == "open"]
    return paper.equity(acct_of(uid), open_)

def paper_stats(uid: Any = None) -> dict:
    uid = OWNER_CHAT_ID if uid is None else uid
    return paper.stats(acct_of(uid), paper_positions(uid), paper_equity(uid))

async def paper_flush() -> bool:
    """Отправляет накопленные paper-сообщения, обновляет просадку и сохраняет счета. True, если были события."""
    if not PAPER_ACCT:
        return False
    paper.mark(PAPER_ACCT, paper_equity(OWNER_CHAT_ID))
    for uid, acct in PAPER_ACCTS.items():
        paper.mark(acct, paper_equity(uid))
    paper_save()
    msgs, PAPER_OUT[:] = list(PAPER_OUT), []
    for uid, m in msgs:
        await broadcast(m + "\n<i>Симуляция, не гарантия результата.</i>", to=[uid])
    return bool(msgs)

# ---------- Live Trading (реальные свопы через Jupiter) ----------
LIVE_DEFAULTS = {"enabled": False, "buy_sol": 0.05, "slippage_pct": 15.0, "priority_sol": 0.0005,
                 "max_open": 3, "daily_limit_sol": 0.3, "day": "", "spent": 0.0}
LIVE: dict = dict(LIVE_DEFAULTS)
LIVE_LIMITS = {"buy_sol": (0.001, 10.0), "slippage_pct": (1.0, 50.0), "priority_sol": (0.0, 0.01),
               "max_open": (1, 20), "daily_limit_sol": (0.001, 100.0)}
_live_tasks: set = set()

def live_load() -> None:
    LIVE.update(LIVE_DEFAULTS)
    LIVE.update({k: v for k, v in (db.kv_get("live_cfg") or {}).items() if k in LIVE_DEFAULTS})
    trader.load_keypair(db.kv_get("solana_key") or "")
    if not trader.configured():
        LIVE["enabled"] = False

def live_save() -> None:
    db.kv_set("live_cfg", dict(LIVE))

def live_active() -> bool:
    return bool(LIVE["enabled"]) and trader.configured() and bool(SOLANA_RPC_URL)

def live_open_count() -> int:
    return sum(1 for t in TRADES if isinstance(t.get("live"), dict) and t["live"].get("status") == "open")

def live_spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _live_tasks.add(task)
    task.add_done_callback(_live_tasks.discard)

def _live_bps() -> int:
    return int(LIVE["slippage_pct"] * 100)

def _live_prio() -> int:
    return int(LIVE["priority_sol"] * 1e9)

async def live_buy(trade: dict) -> None:
    """Реальная покупка по новому сигналу. Любой отказ только логируется и сообщается, сигнал при этом продолжает работать."""
    sym, mint = trade["symbol"], trade["mint"]
    try:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if LIVE["day"] != today:
            LIVE["day"], LIVE["spent"] = today, 0.0
        if live_open_count() >= LIVE["max_open"]:
            await broadcast(f"⏭ <b>Live: ${sym} пропущен</b> — уже открыто {live_open_count()} позиций (лимит {LIVE['max_open']})")
            return
        if LIVE["spent"] + LIVE["buy_sol"] > LIVE["daily_limit_sol"]:
            await broadcast(f"⏭ <b>Live: ${sym} пропущен</b> — дневной лимит {LIVE['daily_limit_sol']:g} SOL исчерпан (потрачено {LIVE['spent']:g})")
            return
        bal = await trader.sol_balance(rpc)
        if bal < LIVE["buy_sol"] + trader.FEE_RESERVE_SOL:
            await broadcast(f"⏭ <b>Live: ${sym} пропущен</b> — на кошельке {bal:.4f} SOL, нужно {LIVE['buy_sol'] + trader.FEE_RESERVE_SOL:.4f}")
            return
        res = await trader.buy(http, rpc, mint, LIVE["buy_sol"], _live_bps(), _live_prio())
        LIVE["spent"] += LIVE["buy_sol"]
        live_save()
        trade["live"] = {"status": "open", "spent_sol": res["spent_sol"], "got_sol": 0.0, "qty0": res["out_raw"],
                         "tp_done": [], "sigs": [res["sig"]]}
        save_trades()
        db.audit("bot", "live_buy", f"{mint} {res['spent_sol']} SOL {res['sig']}")
        await broadcast(f"💸 <b>Live: куплено ${sym}</b> на {res['spent_sol']:g} SOL\n"
                        f"<a href=\"https://solscan.io/tx/{res['sig']}\">Транзакция</a>\n<code>{mint}</code>")
    except Exception as exc:
        log.exception("live_buy")
        await broadcast(f"❌ <b>Live: покупка ${sym} не удалась</b>: {str(exc)[:300]}\nДеньги не списаны, если транзакция не подтверждена.")

async def live_sell(trade: dict, share_of_initial_pct: float | None, reason: str) -> None:
    """Продажа доли от начальной позиции (share=None: всё, что есть на кошельке). Повторяет с удвоенным проскальзыванием."""
    lv, sym, mint = trade.get("live"), trade["symbol"], trade["mint"]
    if not isinstance(lv, dict) or lv.get("status") != "open" or lv.get("selling"):
        return
    lv["selling"] = True
    try:
        bal = await trader.token_balance_raw(rpc, mint)
        amount = bal if share_of_initial_pct is None else min(bal, int(lv["qty0"] * share_of_initial_pct / 100))
        if amount <= 0:
            if share_of_initial_pct is None:
                lv["status"] = "closed"
            return
        last_exc: Exception | None = None
        for bps in (_live_bps(), min(5000, _live_bps() * 2)):
            try:
                res = await trader.sell(http, rpc, mint, amount, bps, _live_prio())
                break
            except Exception as exc:
                last_exc = exc
        else:
            raise last_exc or RuntimeError("sell failed")
        lv["got_sol"] += res["got_sol"]
        lv["sigs"].append(res["sig"])
        if share_of_initial_pct is None or amount >= bal:
            lv["status"] = "closed"
            lv["pnl_sol"] = round(lv["got_sol"] - lv["spent_sol"], 6)
        save_trades()
        db.audit("bot", "live_sell", f"{mint} {reason} {res['got_sol']:.6f} SOL {res['sig']}")
        tail = f"\nИтог: {lv['got_sol']:.4f} SOL из {lv['spent_sol']:g} SOL ({lv['pnl_sol']:+.4f})" if lv["status"] == "closed" else ""
        await broadcast(f"💰 <b>Live: продано ${sym}</b> ({reason}) за {res['got_sol']:.4f} SOL{tail}\n"
                        f"<a href=\"https://solscan.io/tx/{res['sig']}\">Транзакция</a>")
    except Exception as exc:
        log.exception("live_sell")
        await broadcast(f"❌ <b>Live: продажа ${sym} не удалась</b> ({reason}): {str(exc)[:300]}\n"
                        f"Токен остался на кошельке, продай вручную: <code>{mint}</code>")
    finally:
        lv["selling"] = False

def live_tp(t: dict, step: float) -> None:
    tr = t["trade"]
    lv = tr.get("live")
    if not isinstance(lv, dict) or lv.get("status") != "open":
        return
    for idx, tp, share in ((1, TP1_PCT, PAPER_TP1_SELL_PCT), (2, TP2_PCT, PAPER_TP2_SELL_PCT)):
        if step == tp and idx not in lv["tp_done"]:
            lv["tp_done"].append(idx)
            if share > 0:
                live_spawn(live_sell(tr, share, f"TP{idx}"))
            return

def live_close(t: dict, reason: str) -> None:
    lv = t["trade"].get("live")
    if isinstance(lv, dict) and lv.get("status") == "open":
        live_spawn(live_sell(t["trade"], None, reason))

def live_text() -> str:
    on = live_active()
    lines = [f"💸 <b>Live Trading</b>: {'ВКЛЮЧЕНА' if on else 'выключена'}"]
    if trader.configured():
        lines.append(f"Кошелёк: <code>{trader.address()}</code>")
    else:
        lines.append(f"⚠️ {trader.key_error()}. Добавь переменную SOLANA_PRIVATE_KEY (ключ отдельного кошелька только под бота).")
    if not SOLANA_RPC_URL:
        lines.append("⚠️ Нужен SOLANA_RPC_URL или HELIUS_API_KEY.")
    lines += [f"Покупка: {LIVE['buy_sol']:g} SOL на сигнал, проскальзывание {LIVE['slippage_pct']:g}%, приоритетная комиссия {LIVE['priority_sol']:g} SOL",
              f"Лимиты: не более {LIVE['max_open']} открытых позиций, {LIVE['daily_limit_sol']:g} SOL в сутки (сегодня {LIVE['spent'] if LIVE['day'] == datetime.now(timezone.utc).strftime('%Y-%m-%d') else 0:g})",
              f"Открыто сейчас: {live_open_count()}. Продажи по TP1/TP2 ({PAPER_TP1_SELL_PCT:g}% и {PAPER_TP2_SELL_PCT:g}% позиции), остаток на TP3 / SL / по таймеру.",
              "Команды: /live on, /live off, /live set buy_sol|slippage_pct|priority_sol|max_open|daily_limit_sol &lt;число&gt;",
              "⚠️ Реальные деньги. Свопы мем-токенов могут не пройти, дать худшую цену (MEV) или токен окажется honeypot. Не гарантия прибыли. Держи на кошельке только сумму, которую готов потерять."]
    return "\n".join(lines)

@dp.message(Command("live"))
async def live_command(message: Message):
    if not is_owner(message.chat.id):
        return
    parts = (message.text or "").split()
    sub = parts[1].lower() if len(parts) > 1 else ""
    if sub == "on":
        if not trader.configured() or not SOLANA_RPC_URL:
            await message.answer(live_text(), parse_mode="HTML")
            return
        LIVE["enabled"] = True
        live_save(); db.audit("owner", "live_on", "")
        await message.answer("Live включена: следующие сигналы будут куплены за реальные SOL.\n\n" + live_text(), parse_mode="HTML")
        return
    if sub == "off":
        LIVE["enabled"] = False
        live_save(); db.audit("owner", "live_off", "")
        await message.answer("Live выключена. Открытые позиции продолжат закрываться по TP/SL.")
        return
    if sub == "set" and len(parts) == 4 and parts[2] in LIVE_LIMITS:
        lo, hi = LIVE_LIMITS[parts[2]]
        try:
            val = float(parts[3])
        except ValueError:
            val = float("nan")
        if not lo <= val <= hi:
            await message.answer(f"{parts[2]}: допустимо от {lo:g} до {hi:g}")
            return
        LIVE[parts[2]] = int(val) if parts[2] == "max_open" else val
        live_save(); db.audit("owner", "live_set", f"{parts[2]}={val}")
    await message.answer(live_text(), parse_mode="HTML")

async def dq_pass() -> None:
    """Data Quality Monitor: один алерт при сбое источника или зависшего цикла и один при восстановлении."""
    DQ.expect_beat("scan_loop", max(600, SCAN_INTERVAL * 8))
    DQ.expect_beat("track_loop", 300)
    now = time.time()
    for r in DQ.report()["sources"] + DQ.report()["loops"]:
        key = r["name"]
        if key == "solana-rpc":
            continue  # RPC необязателен (лимиты 429 публичных узлов), состояние видно в /health
        if r["status"] == "DOWN" and now - DQ_ALERTED.get(key, 0) > 1800:
            DQ_ALERTED[key] = now
            await broadcast(f"🔴 <b>Data Quality: {key} — сбой</b>\n{r['note']}\n"
                            "Пока источник недоступен, оценки по нему будут UNKNOWN, а не «безопасно».", flag="DQ_ALERTS")
        elif r["status"] == "OK" and key in DQ_ALERTED:
            DQ_ALERTED.pop(key, None)
            await broadcast(f"🟢 <b>Data Quality: {key} — снова в норме</b>\n{r['note']}", flag="DQ_ALERTS")

def close_trade(t: dict, reason: str, pct: float, final: bool = True) -> None:
    """Закрытие сделки у владельца (final=False: другие пользователи ещё следят) или полное (final=True)."""
    paper_close(t, reason, OWNER_CHAT_ID)
    live_close(t, reason)
    tr = t["trade"]
    if final:
        for uid in (tr.get("paper_u") or {}):
            paper_close(t, reason, uid)
    if tr.get("status") == "closed":
        return
    tr.update(status="closed", reason=reason, exit_pct=round(pct, 1),
              closed_at=datetime.now(timezone.utc).isoformat())
    try:
        intel.set_dev_outcome(tr["mint"], "SL" if reason == "SL" else "WIN" if pct > 0 else "FLAT")
    except Exception:
        log.exception("set_dev_outcome")

def wallet_state(tr: dict, uid: Any) -> dict:
    """Доли кошельков пользователя среди холдеров на прошлой проверке."""
    if is_owner(uid):
        return tr.setdefault("wallets_in", {})
    return tr.setdefault("wallets_in_u", {}).setdefault(str(uid), {})

def set_wallet_state(tr: dict, uid: Any, value: dict) -> None:
    if is_owner(uid):
        tr["wallets_in"] = value
    else:
        tr.setdefault("wallets_in_u", {})[str(uid)] = value

async def wallet_watch_pass() -> None:
    """Dev Wallet / Whale Tracker: сравнивает снимки RugCheck по открытым сделкам (у каждого пользователя свои кошельки)."""
    for mint, t in list(tracked.items())[-15:]:
        tr = t["trade"]
        report = await rug_report(mint, fresh=True)
        if not report:
            continue
        rec = tr.get("recipients") or [str(i) for i in recipients()]
        label = f"{t['name']} (${t['symbol']})"
        bal0, bal = tr.get("creator_balance", 0), number(report.get("creatorBalance"))
        if bal0 > 0 and bal <= bal0 * 0.5 and not tr.get("dev_alert"):
            tr["dev_alert"] = True
            to = [u for u in rec if uset(u, "DEV_TRACK_TX")]
            if to:
                await send_alert("DEV_SELL", mint, f"🔴 <b>Дев продаёт {label}</b>\nБаланс создателя упал с {bal0:,.0f} до {bal:,.0f}\n"
                                 f"<a href=\"{t['url']}\">Открыть пару</a>\n<code>{mint}</code>", signal="dev_sell", to=to)
        for uid in rec:
            W = wallets_of(uid)
            if not W:
                continue
            before, now = wallet_state(tr, uid), holder_pcts(report, W)
            for name, pct in now.items():
                if name not in before:
                    await broadcast(f"🐋 <b>Кошелёк {name}</b> вошёл в топ-холдеры {label}: {pct:.1f}%\n<code>{mint}</code>", to=[uid])
                elif pct <= before[name] * 0.5:
                    await broadcast(f"🐋 <b>Кошелёк {name}</b> продаёт {label}: {before[name]:.1f}% → {pct:.1f}%\n<code>{mint}</code>", to=[uid])
            for name in before:
                if name not in now:
                    await broadcast(f"🐋 <b>Кошелёк {name}</b> вышел из топ-холдеров {label}\n<code>{mint}</code>", to=[uid])
            set_wallet_state(tr, uid, now)
        tr["creator_balance"] = bal or bal0
    save_trades()

def watch_levels(uid: Any = None) -> list[float]:
    pct = uset(uid, "WATCH_ALERT_PCT") if uid is not None else WATCH_ALERT_PCT
    return sorted(set(adv.WATCH_LEVELS) | {pct})

def all_watchlists() -> dict[str, dict[str, dict]]:
    out = {str(OWNER_CHAT_ID): WATCH}
    for uid, w in USER_WATCH.items():
        if w and is_allowed(uid):
            out[uid] = w
    return out

async def watch_pass() -> None:
    """Watchlist 2.0: у каждого пользователя свой список, свои пороги; алерт уходит только владельцу списка."""
    lists = all_watchlists()
    prices: dict[str, tuple[float, float | None]] = {}
    for mint in {m for w in lists.values() for m in w}:
        dex = await get_dex_data(mint)
        price = number((dex or {}).get("priceUsd"))
        if price:
            prices[mint] = (price, number(((dex or {}).get("liquidity") or {}).get("usd")) or None)
    for uid, wlist in lists.items():
        for mint, w in list(wlist.items()):
            if mint not in prices:
                continue
            price, liq = prices[mint]
            w["last"] = price
            if price > number(w.get("peak")):
                w["peak"], w["peak_at"] = price, datetime.now(timezone.utc).isoformat()
            if liq:
                w["liq"] = liq
            for ev in adv.watch_events(w, price, liq if uset(uid, "WATCH_LIQ_ALERTS") else None, watch_levels(uid)):
                arrow = "📈" if ev["dir"] > 0 else "📉"
                if ev["type"] == "price":
                    text = (f"⭐ {arrow} <b>{w['name']} (${w['symbol']})</b> {fmt_pct(ev['move'])} (порог {ev['level']:g}%) → ${price:.10g}\n"
                            f"С момента добавления: {fmt_pct((price / w['price0'] - 1) * 100)}\n")
                else:
                    text = (f"⭐ 💧 <b>{w['name']} (${w['symbol']})</b> ликвидность {fmt_pct(ev['move'])} (порог {ev['level']:g}%): "
                            f"${ev['ref']:,.0f} → ${ev['liq']:,.0f}\n")
                    if ev["dir"] < 0 and ev["level"] >= 30:
                        text += "Резкое снижение ликвидности: возможный риск, проверь /check.\n"
                try:
                    await bot.send_message(int(uid), text + f"<a href=\"{w['url']}\">Открыть пару</a>",
                                           parse_mode="HTML", disable_web_page_preview=True)
                    adv.log_alert("WATCH", mint, text)
                except Exception as exc:
                    log.warning("Watch alert error (%s): %s", uid, exc)
    if any(lists.values()):
        save_trades()

LIQ_STATE: dict[str, dict] = {}
BREAKOUT_ALERTED: dict[str, float] = {}

async def migration_check(mint: str) -> None:
    """Один алерт на каждый новый пул токена; повторы подавляются таблицей migrations."""
    for ev in intel.migration_events(mint, await get_dex_pairs(mint)):
        t = tracked.get(mint)
        name = f"{t['name']} (${t['symbol']})" if t else mint[:8] + "…"
        await broadcast(
            f"🔀 <b>Миграция {name}</b>\n{ev['from']} (${ev['from_liq']:,.0f}) → {ev['to']} (${ev['liquidity']:,.0f})\n"
            f"Новый пул учтён без повторного сигнала.\n"
            f"<a href=\"{ev['url'] or 'https://dexscreener.com/solana/' + ev['pair']}\">Открыть пул</a>\n<code>{mint}</code>")

async def intel_pass(tick: int) -> None:
    """Liquidity Monitor, Breakout Detector и Token Migration Tracker по открытым сигналам."""
    for mint, t in list(tracked.items())[-15:]:
        label = f"{t['name']} (${t['symbol']})"
        try:
            dex = await get_dex_data(mint)
            liq = number(((dex or {}).get("liquidity") or {}).get("usd"))
            lp = None
            if tick % 5 == 0:
                lp_report = await rug_report(mint, fresh=True)
                ms = (lp_report or {}).get("markets") or []
                if ms:
                    lp = max(number(((m or {}).get("lp") or {}).get("lpLockedPct")) for m in ms)
            prev = LIQ_STATE.get(mint)
            if liq:
                for kind, text in intel.liquidity_events(prev, liq, lp if lp is not None else (prev or {}).get("lp")):
                    icon = "🔴" if kind in {"REMOVED", "DRAIN", "LP_UNLOCK"} else "💧"
                    msg = (f"{icon} <b>Liquidity Monitor: {label}</b>\n{text}\n"
                           f"<a href=\"{t['url']}\">Открыть пару</a>\n<code>{mint}</code>")
                    if kind in {"REMOVED", "DRAIN", "LP_UNLOCK"}:
                        await send_alert("LIQ_REMOVAL", mint, msg, cooldown=1800,
                                         signal="lp_unlock" if kind == "LP_UNLOCK" else "liq_removed")
                    else:
                        await broadcast(msg)
                LIQ_STATE[mint] = {"liq": liq, "peak": max((prev or {}).get("peak", 0), liq),
                                   "lp": lp if lp is not None else (prev or {}).get("lp")}
            if tick % 5 == 0:
                await migration_check(mint)
                pool = t["trade"].get("pool")
                now = asyncio.get_event_loop().time()
                if pool and now - BREAKOUT_ALERTED.get(mint, -1e9) > 3600:
                    attrs = ((await get_json(f"{intel.GECKO}/pools/{pool}")).get("data") or {}).get("attributes")
                    b = await intel.breakout_check(get_json, pool, attrs)
                    if b["status"] == "BREAKOUT":
                        BREAKOUT_ALERTED[mint] = now
                        await send_alert("BREAKOUT", mint, f"🟢 <b>Breakout Detector: {label}</b>\n" + "; ".join(b["notes"]) +
                                         f"\n⚠️ Признак ускорения, не гарантия роста.\n<a href=\"{t['url']}\">Открыть пару</a>\n<code>{mint}</code>", cooldown=0)
        except Exception:
            log.exception("Ошибка intel_pass для %s", mint)

async def track_loop():
    tick = 0
    while True:
        await asyncio.sleep(60)
        tick += 1
        now = datetime.now(timezone.utc)
        changed = False
        for mint, t in list(tracked.items()):
            tr = t["trade"]
            if not t["price"]:
                continue
            if tr.get("recipients") is None:  # старая сделка: адресаты = те, кто есть сейчас
                tr["recipients"] = [str(i) for i in recipients()]
            rec = tr["recipients"]
            us_all = tr.setdefault("u", {})
            for uid in rec:
                us_all.setdefault(uid, {"hits": list(tr.get("hits", [])), "closed": None})
            dex_now = await get_dex_data(mint)
            price = number((dex_now or {}).get("priceUsd"))
            pct = tr.get("last_pct", 0.0)
            if price:
                t["last"] = price
                t["liq"] = number(((dex_now or {}).get("liquidity") or {}).get("usd")) or t.get("liq", 0.0)
                pct = (price / t["price"] - 1) * 100
                t["max_pct"] = max(t.get("max_pct", 0), pct)
                tr.update(last=price, last_pct=round(pct, 1), max_pct=round(t["max_pct"], 1))
                for uid in rec:
                    us = us_all[uid]
                    if us["closed"]:
                        continue
                    tps = user_tp(uid)
                    sl = uset(uid, "SL_PCT")
                    for step in sorted(set(GAIN_STEPS) | set(tps)):
                        if pct >= step and step not in us["hits"]:
                            us["hits"].append(step)
                            if step not in t["notified"]:
                                t["notified"].add(step)
                                tr["hits"] = sorted(t["notified"])
                                if step >= tps[0]:
                                    try:
                                        intel.record_token_hit(mint)
                                    except Exception:
                                        log.exception("record_token_hit")
                            paper_tp(t, step, price, uid)
                            if is_owner(uid):
                                live_tp(t, step)
                            tag = next((f"🎯 TP{i + 1}" for i, v in enumerate(tps) if v == step), "🚀")
                            mins = (now - t["found_at"]).total_seconds() / 60
                            await broadcast(
                                f"{tag} <b>{t['name']} (${t['symbol']})</b> {fmt_pct(pct)} с момента находки\n"
                                f"Найден: ${t['price']:.10g} → сейчас ${price:.10g}\n"
                                f"Прошло: {mins:.0f} мин.\n"
                                f"<a href=\"{t['url']}\">Открыть пару</a>\n<code>{mint}</code>", to=[uid])
                    reason = "TP3" if pct >= tps[2] else "SL" if pct <= -sl else None
                    if reason:
                        if reason == "SL":
                            await broadcast(f"🛑 <b>Stop Loss: {t['name']} (${t['symbol']})</b> {fmt_pct(pct)}\n"
                                            f"Вход ${t['price']:.10g} → ${price:.10g}\n<code>{mint}</code>", to=[uid])
                        us.update(closed=reason, exit_pct=round(pct, 1))
                        paper_close(t, reason, uid)
                        if is_owner(uid):
                            close_trade(t, reason, pct, final=False)
                        changed = True
            if (now - t["found_at"]).total_seconds() > TRACK_HOURS * 3600:
                for uid in rec:
                    if not us_all[uid]["closed"]:
                        us_all[uid].update(closed="EXPIRED", exit_pct=tr.get("last_pct", 0.0))
                        paper_close(t, "EXPIRED", uid)
                        if is_owner(uid):
                            close_trade(t, "EXPIRED", tr.get("last_pct", 0.0), final=False)
            if all(us_all[uid]["closed"] for uid in rec):
                close_trade(t, next((us_all[u]["closed"] for u in reversed(rec)), "EXPIRED"), pct)
                tracked.pop(mint, None)
                changed = True
        paper_events = await paper_flush()
        DQ.beat("track_loop")
        try:
            await refresh_market_state()
        except Exception:
            log.exception("refresh_market_state")
        if changed or paper_events or tick % 5 == 0:
            save_trades()
        try:
            await dq_pass()
            if tick % 5 == 0:
                await wallet_watch_pass()
            if INTEL_ENABLED:
                await intel_pass(tick)
            await watch_pass()
        except Exception:
            log.exception("Ошибка проверки кошельков / watchlist")

def update_market(payload: dict, included: dict) -> None:
    pools = payload.get("data", [])
    rows, words, vols = [], {}, {}
    for pool in pools:
        name, symbol, mint = extract_base_token(pool, included)
        attrs = pool.get("attributes", {})
        rows.append({"name": name, "symbol": symbol, "mint": mint, "volume": number((attrs.get("volume_usd") or {}).get("m5")),
                     "liq": number(attrs.get("reserve_in_usd")),
                     "buys": number((((attrs.get("transactions") or {}).get("m5")) or {}).get("buys")),
                     "sells": number((((attrs.get("transactions") or {}).get("m5")) or {}).get("sells")), "pool": attrs.get("address", "")})
        for w in set(re.split(r"[^a-z0-9]+", f"{name} {symbol}".lower())):
            if len(w) >= 3 and w not in {"the", "coin", "token", "sol", "solana", "for", "and"}:
                words[w] = words.get(w, 0) + 1
                vols[w] = vols.get(w, 0.0) + rows[-1]["volume"]
    if rows:
        rows.sort(key=lambda r: r["volume"], reverse=True)
        MARKET.update(
            updated=datetime.now(timezone.utc).isoformat(), pools=len(rows),
            volume_m5=sum(r["volume"] for r in rows), avg_liq=sum(r["liq"] for r in rows) / len(rows),
            buys=sum(r["buys"] for r in rows), sells=sum(r["sells"] for r in rows),
            top=rows[:5], words=[w for w, c in sorted(words.items(), key=lambda x: -x[1]) if c >= 2][:8],
            narratives=[{"word": w, "count": c, "volume": vols[w]}
                        for w, c in sorted(words.items(), key=lambda x: (-x[1], -vols[x[0]])) if c >= 2][:8],
        )

async def rpc(method: str, params: list) -> Any:
    assert http is not None
    t0 = time.monotonic()
    try:
        async with http.post(SOLANA_RPC_URL, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) as r:
            if r.status == 429:
                DQ.record("solana-rpc", False, time.monotonic() - t0, 429)
                await asyncio.sleep(2)
                raise RuntimeError("RPC 429")
            r.raise_for_status()
            data = await r.json()
    except RuntimeError:
        raise
    except Exception:
        DQ.record("solana-rpc", False, time.monotonic() - t0, None)
        raise
    DQ.record("solana-rpc", not data.get("error"), time.monotonic() - t0, 200)
    if data.get("error"):
        raise RuntimeError(str(data["error"])[:200])
    return data.get("result")

def token_deltas(tx: dict, owner: str) -> dict[str, float]:
    meta = (tx or {}).get("meta") or {}
    def amounts(key: str) -> dict[str, float]:
        out: dict[str, float] = {}
        for b in meta.get(key) or []:
            if b.get("owner") == owner:
                out[b["mint"]] = out.get(b["mint"], 0.0) + number((b.get("uiTokenAmount") or {}).get("uiAmount"))
        return out
    pre, post = amounts("preTokenBalances"), amounts("postTokenBalances")
    return {m: post.get(m, 0.0) - pre.get(m, 0.0) for m in set(pre) | set(post)
            if m not in STABLE_MINTS and abs(post.get(m, 0.0) - pre.get(m, 0.0)) > 0}

async def check_wallet(addr: str, sem: asyncio.Semaphore) -> None:
    async with sem:
        last = WALLET_LAST.get(addr)
        opts: dict = {"limit": 10}
        if last:
            opts["until"] = last
        sigs = await rpc("getSignaturesForAddress", [addr, opts]) or []
        if not sigs:
            return
        WALLET_LAST[addr] = sigs[0]["signature"]
        if not last:  # первый проход: только запоминаем позицию, без алертов по старым сделкам
            return
        for item in reversed(sigs):
            if item.get("err"):
                continue
            tx = await rpc("getTransaction", [item["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])
            if any(uset(u, "DEV_TRACK_LAUNCHES") for u in map(str, recipients())):
                for new_mint in intel2.launched_mints(tx, addr):
                    await launch_alert(addr, new_mint, item["signature"])
            for mint, delta in token_deltas(tx, addr).items():
                await wallet_alert(addr, mint, delta, item["signature"])

def dev_creators() -> set[str]:
    """Создатели открытых сигналов: за ними следим даже если их нет в списке кошельков."""
    return {str(t["trade"].get("creator") or "") for t in list(tracked.values())[-15:]} - {""}

def is_dev_wallet(addr: str, name: str = "") -> bool:
    """Дев-кошелёк: создатель отслеживаемого сигнала, создатель из истории дева или кошелёк с «dev» в названии."""
    if addr in dev_creators() or "dev" in name.lower():
        return True
    try:
        return db.db().execute("SELECT 1 FROM dev_tokens WHERE creator=? LIMIT 1", (addr,)).fetchone() is not None
    except Exception:
        return False

def watch_addresses() -> list[str]:
    ids = list(map(str, recipients()))
    extra = dev_creators() if any(uset(u, "DEV_TRACK_TX") or uset(u, "DEV_TRACK_LAUNCHES") for u in ids) else set()
    lists = [a for u in ids for a in wallets_of(u)]
    return list(dict.fromkeys([*lists, *extra]))

def addr_audience(addr: str, mint: str | None = None) -> list[tuple[str, str]]:
    """Кому интересен адрес: (chat_id, название) — у кого он в списке, и получатели сделок этого создателя."""
    out: dict[str, str] = {str(u): wallets_of(u)[addr] for u in map(str, recipients()) if addr in wallets_of(u)}
    for t in list(tracked.values())[-15:]:
        if t["trade"].get("creator") == addr:
            for u in t["trade"].get("recipients") or [str(i) for i in recipients()]:
                out.setdefault(str(u), addr[:6])
    return list(out.items())

async def launch_alert(addr: str, mint: str, sig: str) -> None:
    """Dev Tracker: дев запустил новый токен. Один алерт на пару (дев, mint)."""
    if not intel2.record_launch(addr, mint, sig):
        return
    try:
        intel.record_dev_token(addr, mint)
    except Exception:
        log.exception("record_dev_token")
    prior = max(0, intel2.dev_launch_count(addr) - 1)
    for uid, name in addr_audience(addr):
        await broadcast(
            f"🚀 <b>Дев {name} запустил новый токен</b>\n"
            f"Запусков этого дева, замеченных ботом ранее: {prior}\n"
            "Токен только создан: данных для оценки может не быть (UNKNOWN), это не «безопасно». Проверь /check.\n"
            f"<a href=\"https://solscan.io/tx/{sig}\">Транзакция</a> | <a href=\"https://dexscreener.com/solana/{mint}\">DexScreener</a> | "
            f"<a href=\"https://pump.fun/coin/{mint}\">pump.fun</a>\n<code>{mint}</code>", to=[uid], flag="DEV_TRACK_LAUNCHES")

async def wallet_alert(addr: str, mint: str, delta: float, sig: str) -> None:
    t = tracked.get(mint)
    dev = bool(t and t["trade"].get("creator") == addr)
    dex = await get_dex_data(mint)
    base = (dex or {}).get("baseToken") or {}
    label = f"{base.get('name', '?')} (${base.get('symbol', '?')})"
    try:
        intel.record_smart_event(addr, mint, delta, number((dex or {}).get("priceUsd")), sig)
    except Exception:
        log.exception("record_smart_event")
    vol = f"{abs(delta):,.0f}" if abs(delta) >= 100 else f"{abs(delta):,.4f}".rstrip("0").rstrip(".")
    links = (f"<a href=\"https://solscan.io/tx/{sig}\">Транзакция</a> | "
             f"<a href=\"{(dex or {}).get('url') or 'https://dexscreener.com/solana/' + mint}\">Пара</a>\n<code>{mint}</code>")
    for uid, name in addr_audience(addr):
        dev_wallet = is_dev_wallet(addr, name)
        if (dev or dev_wallet) and not uset(uid, "DEV_TRACK_TX"):
            continue  # транзакции девов выключены у этого пользователя
        if not dev and not dev_wallet and not uset(uid, "SMART_TRACK_TX"):
            continue
        if dev and delta < 0:
            head = f"🔴 <b>Дев {name} продаёт {label}</b>"
        elif dev_wallet and delta < 0:
            head = f"🛠 <b>Дев {name} продаёт {label}</b>"
        elif dev_wallet:
            head = f"🛠 <b>Дев {name} покупает {label}</b>"
        elif delta < 0:
            head = f"🐋 <b>{name} продаёт {label}</b>"
        else:
            head = f"🐋 <b>{name} покупает {label}</b>"
        body = f"{head}\nОбъём: {vol} токенов\n{links}"
        if delta < 0 and (dev or dev_wallet):
            await send_alert("DEV_SELL", mint, body, cooldown=0, signal="dev_sell", to=[uid])
        elif delta > 0 and not dev_wallet:
            await send_alert("SMART_BUY", mint, body, cooldown=0, to=[uid])
        else:
            await broadcast(body, to=[uid])

async def wallet_loop() -> None:
    if not SOLANA_RPC_URL:
        log.info("SOLANA_RPC_URL / HELIUS_API_KEY не заданы: алерты кошельков в реальном времени выключены")
        return
    log.info("Реальное время для кошельков включено: %s кошельков каждые %s сек.", len(watch_addresses()), WALLET_POLL_SEC)
    sem = asyncio.Semaphore(4)
    DQ.expect_beat("wallet_loop", WALLET_POLL_SEC * 4 + 300)
    while True:
        started = asyncio.get_event_loop().time()
        results = await asyncio.gather(*(check_wallet(a, sem) for a in watch_addresses()), return_exceptions=True)
        DQ.beat("wallet_loop")
        errors = [r for r in results if isinstance(r, Exception)]
        if errors:
            log.warning("Ошибки опроса кошельков: %s из %s (%s)", len(errors), len(results), errors[0])
        await asyncio.sleep(max(5, WALLET_POLL_SEC - (asyncio.get_event_loop().time() - started)))

def narratives_text() -> str:
    rows = MARKET.get("narratives") or []
    if not rows:
        return "Данных пока нет, сканер ещё не завершил первый проход."
    lines = [f"{i + 1}. <b>{r['word']}</b> — {r['count']} пар, объём 5м ${r['volume']:,.0f}" for i, r in enumerate(rows)]
    return "🧭 <b>Трендовые нарративы (новые пары Solana)</b>\n" + "\n".join(lines) + \
        "\nМонеты с этими словами получают бонус к narrative score."

async def signal_alerts(signal: dict, to: list | None = None) -> None:
    """Advanced Alerts по свежему сигналу: снайперы и признаки угрозы по данным анализа (UNKNOWN не считается угрозой)."""
    mint, a = signal["mint"], signal.get("analysis") or {}
    label = f"{signal['name']} (${signal['symbol']})"
    try:
        sn = a.get("sniper") or {}
        if sn.get("status") in ("WARN", "RISK"):
            await send_alert("SNIPERS", mint, f"🎯 <b>Снайперы: {label}</b> {intel.ICON.get(sn['status'], '')} {sn['status']}\n" +
                             "; ".join(sn.get("notes") or []) + f"\n<code>{mint}</code>", cooldown=0,
                             signal="snipers" if sn["status"] == "RISK" else None, to=to)
        if (a.get("sell") or {}).get("status") == "RISK":
            adv.add_threat(THREAT_FLAGS, mint, "sell_risk", time.time())
        m = signal.get("metrics") or {}
        if m.get("mint_auth") or m.get("freeze_auth"):
            adv.add_threat(THREAT_FLAGS, mint, "authority", time.time())
        await threat_check(mint, to)
    except Exception:
        log.exception("signal_alerts")

async def handle_pool(pool: dict, included: dict) -> None:
    """Разбор одного пула по настройкам каждого получателя; решение (seen) фиксирует inspect_pool."""
    pool_id = pool.get("id")
    _, _, pool_mint = extract_base_token(pool, included)
    if pool_mint and (pool_mint in tracked or intel.already_signaled(pool_mint)):
        # Тот же токен в новом пуле: миграция, а не новый сигнал
        await migration_check(pool_mint)
        seen_pool_ids.add(pool_id)
        return
    # у каждого пользователя свои фильтры: пул разбирается по каждому уникальному набору настроек
    groups: dict[tuple, tuple[dict, list[str]]] = {}
    for uid in map(str, recipients()):
        c = scan_cfg(uid)
        key = (tuple((k, c[k]) for k in FILTER_KEYS), tuple(sorted(c["_W"].items())))
        groups.setdefault(key, (c, []))[1].append(uid)
    signal, sig_to, owner_pass, per_sig = None, [], False, {}
    for c, uids in sorted(groups.values(), key=lambda g: str(OWNER_CHAT_ID) not in g[1]):
        try:
            sg = await inspect_pool(pool, included, c)
        except Exception:
            log.exception("inspect_pool")
            continue
        if sg:
            sig_to += uids
            signal = signal or sg
            owner_pass = owner_pass or str(OWNER_CHAT_ID) in uids
            per_sig.update({u: sg for u in uids})
    if signal and bot and OWNER_CHAT_ID:
        found_at = datetime.now(timezone.utc)
        lv = levels(signal["price"])
        trade = {
            "mint": signal["mint"], "name": signal["name"], "symbol": signal["symbol"],
            "entry": signal["price"], "url": signal["url"], "found_at": found_at.isoformat(),
            "tp": lv["tp"], "sl": lv["sl"], "status": "open", "hits": [], "reasons": reasons(signal),
            "early": signal["early"], "risk": (signal.get("metrics") or {}).get("risk"),
            "creator_balance": signal["creator_balance"], "wallets_in": (per_sig.get(str(OWNER_CHAT_ID)) or {}).get("wallets_in", {}),
            "wallets_in_u": {u: g["wallets_in"] for u, g in per_sig.items() if not is_owner(u)},
            "u": {u: {"hits": [], "closed": None} for u in sig_to},
            "creator": signal["creator"], "pool": signal["pool"],
            "analysis": {k: v["status"] for k, v in (signal.get("analysis") or {}).items()},
            "unified": ((signal.get("analysis") or {}).get("unified") or {}).get("data", {}).get("score"),
            "liq": signal["liquidity"], "recipients": sig_to,
        }
        for u in sig_to:
            if uset(u, "PAPER_ENABLED"):
                paper_open(trade, per_sig[u]["price"], per_sig[u]["liquidity"], u)
        try:
            intel.record_dev_token(signal["creator"], signal["mint"])
            intel.migration_baseline(signal["mint"], await get_dex_pairs(signal["mint"]))
        except Exception:
            log.exception("Не удалось записать историю дева / базу миграций")
        TRADES.append(trade)
        if live_active() and owner_pass:
            live_spawn(live_buy(trade))
        tracked[signal["mint"]] = {
            "name": signal["name"], "symbol": signal["symbol"],
            "price": signal["price"], "url": signal["url"], "found_at": found_at,
            "notified": set(), "last": signal["price"], "max_pct": 0.0, "trade": trade,
            "liq": signal["liquidity"],
        }
        save_trades()
        for u in sig_to:
            await broadcast(make_signal(per_sig[u], u), to=[u])
        await signal_alerts(signal, sig_to)
        await paper_flush()


async def gecko_scan() -> None:
    """Основной источник: GeckoTerminal new_pools + свежие данные созревших пулов через pools/multi."""
    payload = await get_json(
        GECKO_URL,
        params={"include": "base_token,quote_token,dex", "page": "1"},
    )
    update_market(payload, included_items(payload))
    # Страница new_pools охватывает лишь последние секунды, а пул моложе MIN_AGE_MINUTES отбрасывается:
    # новые пулы копим в PENDING_POOLS и разбираем позже по свежим данным, когда они повзрослеют.
    for pool in payload.get("data", []):
        pid = pool.get("id")
        addr = (pool.get("attributes") or {}).get("address")
        if pid and addr and pid not in seen_pool_ids and pid not in PENDING_POOLS:
            PENDING_POOLS[pid] = (addr, (pool.get("attributes") or {}).get("pool_created_at"))
    min_age = scan_cfg(OWNER_CHAT_ID)["MIN_AGE_MINUTES"]
    ready: list[tuple[str, str]] = []
    for pid, (addr, created) in list(PENDING_POOLS.items()):
        age = age_in_minutes(created)
        if pid in seen_pool_ids or age > PENDING_MAX_MINUTES:
            PENDING_POOLS.pop(pid, None)
        elif age >= min_age:
            ready.append((pid, addr))
    ready = ready[-PENDING_BATCH * 3:]
    for i in range(0, len(ready), PENDING_BATCH):
        chunk = ready[i:i + PENDING_BATCH]
        fresh = await get_json(
            GECKO_MULTI_URL.format(",".join(a for _, a in chunk)),
            params={"include": "base_token,quote_token,dex"},
        )
        included = included_items(fresh)
        for pool in fresh.get("data", []):
            DQ.beat("scan_loop")
            pool_id = pool.get("id")
            if not pool_id or pool_id in seen_pool_ids:
                continue
            await handle_pool(pool, included)
            if pool_id in seen_pool_ids:
                PENDING_POOLS.pop(pool_id, None)
    while len(PENDING_POOLS) > 500:
        PENDING_POOLS.pop(next(iter(PENDING_POOLS)))


def dex_pair_to_pool(pair: dict) -> tuple[dict, dict]:
    """Пара DexScreener -> структура пула GeckoTerminal, которую понимает inspect_pool."""
    base, quote = pair.get("baseToken") or {}, pair.get("quoteToken") or {}
    m5 = (pair.get("txns") or {}).get("m5") or {}
    created = pair.get("pairCreatedAt")
    created_iso = datetime.fromtimestamp(number(created) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if created else None
    token_id = "solana_" + str(base.get("address", ""))
    pool = {
        "id": "solana_" + str(pair.get("pairAddress", "")),
        "attributes": {
            "address": pair.get("pairAddress"), "name": f"{base.get('symbol', '?')} / {quote.get('symbol', '?')}",
            "pool_created_at": created_iso,
            "reserve_in_usd": number((pair.get("liquidity") or {}).get("usd")),
            "volume_usd": {"m5": number((pair.get("volume") or {}).get("m5"))},
            "transactions": {"m5": {"buys": m5.get("buys", 0), "sells": m5.get("sells", 0)}},
            "fdv_usd": number(pair.get("fdv")), "base_token_price_usd": pair.get("priceUsd"),
        },
        "relationships": {"base_token": {"data": {"id": token_id}}},
    }
    return pool, {token_id: {"attributes": {"name": base.get("name", "Unknown"), "symbol": base.get("symbol", "???")}}}

async def fallback_scan() -> None:
    """Запасной источник, когда GeckoTerminal отвечает ошибкой (429): новые токены из Jupiter,
    данные пулов из DexScreener. Дальше всё идёт через тот же handle_pool и те же фильтры."""
    rows = await get_json(JUP_RECENT_URL)
    for row in rows if isinstance(rows, list) else []:
        mint = row.get("id")
        created = row.get("createdAt") or (row.get("firstPool") or {}).get("createdAt")
        if mint and mint not in PENDING_MINTS and mint not in DONE_MINTS:
            PENDING_MINTS[mint] = created
    min_age = scan_cfg(OWNER_CHAT_ID)["MIN_AGE_MINUTES"]
    ready: list[str] = []
    for mint, created in list(PENDING_MINTS.items()):
        age = age_in_minutes(created)
        if mint in DONE_MINTS or age > PENDING_MAX_MINUTES:
            PENDING_MINTS.pop(mint, None)
        elif age >= min_age:
            ready.append(mint)
    ready = ready[-PENDING_BATCH * 3:]
    for i in range(0, len(ready), PENDING_BATCH):
        chunk = ready[i:i + PENDING_BATCH]
        pairs = await get_json(DEX_TOKEN_URL + ",".join(chunk))
        best: dict[str, dict] = {}
        for pair in pairs if isinstance(pairs, list) else []:
            addr = (pair.get("baseToken") or {}).get("address")
            if addr in chunk and (addr not in best or number((pair.get("liquidity") or {}).get("usd")) > number((best[addr].get("liquidity") or {}).get("usd"))):
                best[addr] = pair
        for mint, pair in best.items():
            DQ.beat("scan_loop")
            pool, included = dex_pair_to_pool(pair)
            if pool["id"] in seen_pool_ids:
                DONE_MINTS.add(mint)
                PENDING_MINTS.pop(mint, None)
                continue
            await handle_pool(pool, included)
            if pool["id"] in seen_pool_ids:
                DONE_MINTS.add(mint)
                PENDING_MINTS.pop(mint, None)
    while len(PENDING_MINTS) > 500:
        PENDING_MINTS.pop(next(iter(PENDING_MINTS)))

async def scan_loop():
    global seen_pool_ids, DONE_MINTS
    while True:
        DQ.beat("scan_loop")
        if not SCAN_ENABLED:
            await asyncio.sleep(5)
            continue
        try:
            try:
                await gecko_scan()
            except Exception as exc:
                log.warning("GeckoTerminal недоступен (%s), запасной источник Jupiter + DexScreener", exc)
                await fallback_scan()
            if len(seen_pool_ids) > 5000:
                seen_pool_ids = set(list(seen_pool_ids)[-2000:])
            if len(DONE_MINTS) > 5000:
                DONE_MINTS = set(list(DONE_MINTS)[-2000:])
        except Exception:
            log.exception("Ошибка цикла сканирования")
        await asyncio.sleep(max(10, SCAN_INTERVAL))

@dp.message(Command("start"))
async def start(message: Message):
    if not is_allowed(message.chat.id):
        await message.answer(f"Нет доступа. Передай владельцу свой ID: <code>{message.chat.id}</code>", parse_mode="HTML")
        return
    await message.answer(
        "🛰 <b>Solana Gem Hunter запущен</b>\n"
        "Я ищу новые пары Solana и присылаю монеты, прошедшие фильтры.\n\n"
        "/app — панель управления (владелец)\n/status — настройки\n/list — открытые сигналы и их рост\n"
        "/stats — история сигналов, Win Rate, PnL\n/paper — виртуальный счёт\n/health — состояние источников данных\n/devtrack — слежка за девами\n/market — обзор рынка Solana\n/narratives — трендовые нарративы\n/export, /backup — CSV сигналов и копия базы (владелец)\n"
        "/watchlist, /watch &lt;mint&gt;, /unwatch &lt;mint&gt; — избранное (владелец)\n/help — справка",
        parse_mode="HTML",
    )

@dp.message(Command("app"))
async def app_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    if not WEBAPP_URL.startswith("https://"):
        await message.answer("Задай WEBAPP_URL (https) — публичный адрес сервиса.")
        return
    await message.answer(
        "Панель управления:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⚙️ Открыть панель", web_app=WebAppInfo(url=WEBAPP_URL))
        ]]),
    )

class TrBot(Bot):
    """Bot, переводящий исходящие тексты и кнопки на выбранный язык (/lang)."""
    async def __call__(self, method, request_timeout=None):
        if i18n.LANG == "en":
            upd = {}
            for f in ("text", "caption", "description"):
                if isinstance(getattr(method, f, None), str):
                    upd[f] = i18n.tr(getattr(method, f))
            mk = getattr(method, "reply_markup", None)
            if isinstance(mk, InlineKeyboardMarkup):
                upd["reply_markup"] = mk.model_copy(update={"inline_keyboard": [
                    [b.model_copy(update={"text": i18n.tr(b.text)}) for b in row] for row in mk.inline_keyboard]})
            cmds = getattr(method, "commands", None)
            if cmds:
                upd["commands"] = [c.model_copy(update={"description": i18n.tr(c.description)}) for c in cmds]
            mb = getattr(method, "menu_button", None)
            if isinstance(mb, MenuButtonWebApp):
                upd["menu_button"] = mb.model_copy(update={"text": i18n.tr(mb.text)})
            if upd:
                method = method.model_copy(update=upd)
        return await super().__call__(method, request_timeout=request_timeout)

async def apply_lang_menu() -> None:
    try:
        await bot.set_my_commands([BotCommand(command=c, description=s[:256]) for c, s, _ in COMMANDS])
        if WEBAPP_URL.startswith("https://") and OWNER_CHAT_ID:
            await bot.set_chat_menu_button(chat_id=int(OWNER_CHAT_ID),
                                           menu_button=MenuButtonWebApp(text="Панель", web_app=WebAppInfo(url=WEBAPP_URL)))
    except Exception:
        log.exception("Не удалось обновить меню команд")

@dp.message(Command("lang"))
async def lang_command(message: Message):
    if not is_owner(message.chat.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip().lower() if len(parts) > 1 else ""
    new = "en" if arg in ("en", "eng", "english") else "ru" if arg in ("ru", "rus", "russian") else ("ru" if i18n.LANG == "en" else "en")
    i18n.set_lang(new)
    await message.answer("Язык: русский (везде: бот и панель)" if new == "ru" else "Language: English (bot and panel)")
    await apply_lang_menu()

@dp.message(Command("wallets"))
async def wallets_command(message: Message):
    """/wallets — сколько кошельков отслеживается; /wallets clear — убрать все (владелец)."""
    if not is_allowed(message.chat.id):
        return
    W = wallets_of(message.chat.id)
    parts = (message.text or "").split()
    if len(parts) > 1 and parts[1].lower() == "clear":
        n = len(W)
        W.clear()
        save_settings()
        await message.answer(f"Удалено кошельков: {n}. Отслеживаемых кошельков: 0")
        return
    await message.answer(f"Отслеживаемых кошельков: {len(W)}. Убрать все: /wallets clear")

@dp.message(Command("status"))
async def status(message: Message):
    if not is_allowed(message.chat.id):
        return
    U = lambda k: uset(message.chat.id, k)
    await message.answer(
        f"Сеть: Solana\n"
        f"Отслеживаемых кошельков: {len(wallets_of(message.chat.id))} ({'реальное время' if SOLANA_RPC_URL else 'снимки раз в 5 мин, нужен RPC для реального времени'})\n"
        f"Ликвидность от: ${U('MIN_LIQUIDITY_USD'):,.0f}\n"
        f"Возраст пары: {U('MIN_AGE_MINUTES')} мин. — {U('MAX_AGE_HOURS')} ч.\n"
        f"Объём 5м от: ${U('MIN_VOLUME_5M_USD'):,.0f}\n"
        f"Сделок 5м от: {U('MIN_TXNS_5M')}\n"
        f"Narrative score от: {U('MIN_NARRATIVE_SCORE')}/100\n"
        f"RugCheck обязателен: {'да' if U('RUGCHECK_REQUIRED') else 'нет'}\n"
        f"Интервал сканирования: {SCAN_INTERVAL} сек."
    )

@dp.message(Command("list"))
async def list_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    mine = {m: t for m, t in tracked.items() if my_trade(t["trade"], message.chat.id)}
    if not mine:
        await message.answer("Пока нет отслеживаемых монет.")
        return
    lines = []
    for mint, t in mine.items():
        pct = (t["last"] / t["price"] - 1) * 100 if t["price"] else 0
        lines.append(f"{t['name']} (${t['symbol']}): {fmt_pct(pct)} (макс {fmt_pct(t['max_pct'])}) "
                     f"<a href=\"{t['url']}\">пара</a>")
    await message.answer("\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)

async def add_watch(mint: str, call: bool = False, uid: Any = None) -> dict:
    W = wl(uid if uid is not None else OWNER_CHAT_ID)
    mint = mint.strip()
    if not 32 <= len(mint) <= 50 or not mint.isalnum():
        raise ValueError("Некорректный mint-адрес")
    dex = await get_dex_data(mint)
    price = number((dex or {}).get("priceUsd"))
    if not dex or not price:
        raise ValueError("Монета не найдена на DexScreener")
    base = dex.get("baseToken") or {}
    W[mint] = {"name": base.get("name", "?"), "symbol": base.get("symbol", "?"), "price0": price,
                   "last": price, "liq": number((dex.get("liquidity") or {}).get("usd")), "url": dex.get("url") or f"https://dexscreener.com/solana/{mint}",
                   "added": datetime.now(timezone.utc).isoformat()}
    W[mint].update(peak=price, peak_at=W[mint]["added"], call=call,
                   mc0=number(dex.get("marketCap")) or number(dex.get("fdv")))
    save_trades()
    return W[mint]

def watch_stats_text(w: dict) -> str:
    """Доходность с момента, когда ссылку прислали, и пик за это время."""
    p0 = number(w.get("price0"))
    last = number(w.get("last")) or p0
    peak = max(number(w.get("peak")), last, p0)
    if not p0:
        return "❔ Нет цены входа (UNKNOWN)"
    try:
        mins = (datetime.now(timezone.utc) - datetime.fromisoformat(w["added"])).total_seconds() / 60
        age = f"{mins / 60:.1f} ч" if mins >= 120 else f"{mins:.0f} мин"
    except Exception:
        age = "?"
    peak_pct = (peak / p0 - 1) * 100
    now_pct = (last / p0 - 1) * 100
    drop = (last / peak - 1) * 100 if peak else 0.0
    return (f"⏱ С момента, как ты прислал ссылку ({age} назад): <b>{fmt_pct(now_pct)}</b>\n"
            f"Цена тогда ${p0:.10g} → сейчас ${last:.10g}\n"
            f"🏔 Пик: {fmt_pct(peak_pct)} (${peak:.10g}), от пика сейчас {fmt_pct(drop)}")

def stats_text(uid: Any = None) -> str:
    st = trade_stats(uid)
    return (f"📊 <b>Статистика сигналов</b>\nВсего: {st['signals']} (открыто {st['open']}, закрыто {st['closed']})\n"
            f"Win Rate: {st['win_rate']}% ({st['wins']}/{st['closed']})\n"
            f"Суммарный PnL: {fmt_pct(st['total_pnl'])}, средний: {fmt_pct(st['avg_pnl'])}\n"
            f"Лучший: {fmt_pct(st['best'])}, худший: {fmt_pct(st['worst'])}\n"
            "PnL — гипотетический, по цене входа сигнала.")

async def refresh_market_state() -> None:
    """Market Overview 2.0: состояние BULLISH/NEUTRAL/BEARISH по SOL, объёму, потоку покупок и итогам сигналов."""
    now = time.time()
    if now - SOL_CACHE["ts"] > 300:
        SOL_CACHE["ts"] = now
        dex = await get_dex_data(intel.WSOL)
        pc = (dex or {}).get("priceChange") or {}
        SOL_CACHE["h1"] = number(pc["h1"]) if pc.get("h1") is not None else None
        SOL_CACHE["h24"] = number(pc["h24"]) if pc.get("h24") is not None else None
        if MARKET["updated"]:
            MARKET_VOL_HIST.append(MARKET["volume_m5"])
            del MARKET_VOL_HIST[:-12]
    results = [t.get("exit_pct") if t.get("status") != "open" else t.get("last_pct") for t in TRADES[-30:]]
    results = [number(r) for r in results if r is not None]
    MARKET["state"] = adv.market_state(
        SOL_CACHE["h1"], SOL_CACHE["h24"], MARKET["volume_m5"] if MARKET["updated"] else None,
        MARKET_VOL_HIST[:-1] if MARKET_VOL_HIST and MARKET_VOL_HIST[-1] == MARKET["volume_m5"] else MARKET_VOL_HIST,
        MARKET["buys"], MARKET["sells"], results)

def market_state_text() -> str:
    st = MARKET.get("state")
    if not st:
        return "Состояние рынка: UNKNOWN (ещё нет данных)"
    icon = {"BULLISH": "🟢", "NEUTRAL": "⚪", "BEARISH": "🔴", "UNKNOWN": "❔"}[st["status"]]
    score = f" (индекс {st['score']:+.2f})" if st["score"] is not None else ""
    return (f"{icon} <b>Состояние рынка: {st['status']}</b>{score}\n" + "\n".join(f"• {n}" for n in st["notes"]) +
            "\nЭто описание текущей выборки, не прогноз и не гарантия прибыли.")

def market_text() -> str:
    if not MARKET["updated"]:
        return "Данных пока нет, сканер ещё не завершил первый проход."
    def link(r: dict) -> str:
        addr = r.get("mint") or r.get("pool")
        return f"\n   <a href=\"https://dexscreener.com/solana/{r.get('pool') or addr}\">DexScreener</a>" + (
            f" · <code>{r['mint']}</code>" if r.get("mint") else "") if addr else ""
    top = "\n".join(f"{i + 1}. {r['name']} (${r['symbol']}) — объём 5м ${r['volume']:,.0f}{link(r)}" for i, r in enumerate(MARKET["top"]))
    return (f"🌐 <b>Рынок Solana (новые пары)</b>\nПар в выборке: {MARKET['pools']}\n"
            f"Объём за 5 мин: ${MARKET['volume_m5']:,.0f}\nСредняя ликвидность: ${MARKET['avg_liq']:,.0f}\n"
            f"Тренд-слова: {', '.join(MARKET['words']) or 'нет'}\n\n{top}\n\n{market_state_text()}")

@dp.message(Command("stats"))
async def stats_command(message: Message):
    if is_allowed(message.chat.id):
        await message.answer(stats_text(message.chat.id), parse_mode="HTML")

@dp.message(Command("market"))
async def market_command(message: Message):
    if is_allowed(message.chat.id):
        await message.answer(market_text(), parse_mode="HTML")

@dp.message(Command("narratives"))
async def narratives_command(message: Message):
    if is_allowed(message.chat.id):
        await message.answer(narratives_text(), parse_mode="HTML")

@dp.message(Command("ainarr"))
async def ainarr_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    if not llm.enabled():
        await message.answer("LLM не настроен: задай CHEAPDEV_API_KEY.")
        return
    try:
        text = await llm.narratives_summary(http, MARKET.get("narratives") or [])
    except llm.LLMError as e:
        await message.answer(f"AI-анализ недоступен: {e}")
        return
    await message.answer("🤖 AI-анализ нарративов\n\n" + text[:3800] + "\n\nЭто не гарантия и не совет.")

@dp.message(Command("watchlist"))
async def watchlist_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    W = wl(message.chat.id)
    if not W:
        await message.answer("Watchlist пуст. /watch &lt;mint&gt;", parse_mode="HTML")
        return
    def line(w: dict) -> str:
        liq = f", ликвидность ${w['liq']:,.0f}" + (f" ({fmt_pct((w['liq'] / w['liq_ref'] - 1) * 100)} к базе)" if w.get("liq_ref") and w.get("liq") else "") if w.get("liq") else ", ликвидность UNKNOWN"
        pk = max(number(w.get("peak")), w["last"], w["price0"])
        return f"{w['name']} (${w['symbol']}): {fmt_pct((w['last'] / w['price0'] - 1) * 100)}, пик {fmt_pct((pk / w['price0'] - 1) * 100)}{liq}"
    await message.answer("⭐ Watchlist 2.0 — алерты при движении цены и ликвидности на "
                         + "/".join(f"{l:g}" for l in watch_levels(message.chat.id)) + "%\n" + "\n".join(line(w) for w in W.values()))

@dp.message(Command("watch"))
async def watch_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    parts = (message.text or "").split()
    try:
        w = await add_watch(parts[1] if len(parts) > 1 else "", uid=message.chat.id)
        await message.answer(f"⭐ Добавлено: {w['name']} (${w['symbol']}) по ${w['price0']:.10g}")
    except ValueError as exc:
        await message.answer(str(exc))

@dp.message(Command("unwatch"))
async def unwatch_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    parts = (message.text or "").split()
    wl(message.chat.id).pop(parts[1] if len(parts) > 1 else "", None)
    save_trades()
    await message.answer("Удалено из watchlist.")

@dp.message(Command("backup"))
async def backup_command(message: Message):
    if not is_owner(message.chat.id):
        return
    path = db.backup(os.path.join(DATA_DIR, "backups"))
    db.audit("owner", "backup", os.path.basename(path))
    await message.answer_document(FSInputFile(path), caption="Резервная копия базы (SQLite)")

@dp.message(Command("export"))
async def export_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    await message.answer_document(BufferedInputFile(db.trades_csv(), filename="signals.csv"), caption="История сигналов")

async def backup_loop() -> None:
    while True:
        await asyncio.sleep(24 * 3600)
        try:
            db.backup(os.path.join(DATA_DIR, "backups"))
        except Exception:
            log.exception("Ошибка автоматического бэкапа")

async def full_analysis(mint: str) -> str:
    pairs = await get_dex_pairs(mint)
    if not pairs:
        return "❔ Токен не найден на DexScreener: данных нет, оценка невозможна (UNKNOWN)."
    dex = max(pairs, key=lambda r: number((r.get("liquidity") or {}).get("usd")))
    pool = dex.get("pairAddress", "")
    attrs = None
    try:
        attrs = ((await get_json(f"{intel.GECKO}/pools/{pool}")).get("data") or {}).get("attributes")
    except Exception:
        pass
    report = await rug_report(mint, fresh=True)
    ok_, bad, metrics = anti_rug(report)
    _, holders = await wallet_intel(mint, report)
    a = await run_analysis(mint, pool, report, number(dex.get("priceUsd")), number((dex.get("liquidity") or {}).get("usd")),
                           number(dex.get("fdv")), attrs, holders)
    base = dex.get("baseToken") or {}
    tx5 = (dex.get("txns") or {}).get("m5") or {}
    liq_now = number((dex.get("liquidity") or {}).get("usd"))
    vol5 = number((dex.get("volume") or {}).get("m5"))
    has_age = bool(dex.get("pairCreatedAt"))
    age_m = age_in_minutes_ms(dex.get("pairCreatedAt")) if has_age else 0.0
    n_score, _t = narrative_score(base.get("name", ""), base.get("symbol", ""))
    try:
        a = await extend_analysis(
            a, mint=mint, name=base.get("name", ""), symbol=base.get("symbol", ""), dex=dex, report=report,
            metrics=metrics if report else None, rug_ok=ok_ if report else None,
            early=early_score(age_m, int(number(tx5.get("buys"))), int(number(tx5.get("sells"))), liq_now, vol5) if has_age and tx5 else None,
            narrative=n_score, buys=number(tx5.get("buys")), sells=number(tx5.get("sells")), liquidity=liq_now, volume=vol5,
            created_ms=number(dex.get("pairCreatedAt")))
    except Exception:
        log.exception("extend_analysis")
    mig = len({p.get("pairAddress") for p in pairs})
    return (f"🔬 <b>{base.get('name', '?')} (${base.get('symbol', '?')})</b>\n"
            + ("🛡 Anti-Rug: " + ("проходит фильтры" if ok_ else "не проходит: " + ", ".join(bad)) + "\n" if report else "🛡 Anti-Rug: UNKNOWN (нет отчёта RugCheck)\n")
            + (f"💲 ${number(dex.get('priceUsd')):.10g} | ликвидность ${number((dex.get('liquidity') or {}).get('usd')):,.0f} | "
               f"FDV ${number(dex.get('fdv')):,.0f}\n"
               f"📈 5м {number((dex.get('priceChange') or {}).get('m5')):+.1f}% | 1ч {number((dex.get('priceChange') or {}).get('h1')):+.1f}% | "
               f"24ч {number((dex.get('priceChange') or {}).get('h24')):+.1f}% | объём 24ч ${number((dex.get('volume') or {}).get('h24')):,.0f}\n"
               + (f"🕒 Возраст пары: {format_age(age_in_minutes_ms(dex.get('pairCreatedAt')))}\n" if dex.get("pairCreatedAt") else ""))
            + f"🔀 Пулов у токена: {mig} ({', '.join(sorted({str(p.get('dexId')) for p in pairs}))})\n\n"
            + intel.format_analysis(a, verbose=True)
            + "\n\n⚠️ Оценка по открытым данным. UNKNOWN значит «данных недостаточно», а не «безопасно». Не гарантия безопасности или прибыли."
            + f"\n\n🔗 <a href=\"{dex.get('url') or 'https://dexscreener.com/solana/' + mint}\">DexScreener</a> | "
              f"<a href=\"https://axiom.trade/meme/{pool}\">Axiom</a> | "
              f"<a href=\"https://solscan.io/token/{mint}\">Solscan</a> | "
              f"<a href=\"https://rugcheck.xyz/tokens/{mint}\">RugCheck</a> | "
              f"<a href=\"https://birdeye.so/token/{mint}?chain=solana\">Birdeye</a> | "
              f"<a href=\"https://gmgn.ai/sol/token/{mint}\">GMGN</a>"
            + f"\n<code>{mint}</code>")

def age_in_minutes_ms(created_ms: Any) -> float:
    return max(0.0, (datetime.now(timezone.utc).timestamp() * 1000 - number(created_ms)) / 60000)

def format_age(minutes: float) -> str:
    return f"{minutes:.0f} мин." if minutes < 120 else f"{minutes / 60:.1f} ч." if minutes < 2880 else f"{minutes / 1440:.1f} дн."

BASE58_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")

async def resolve_mint(candidate: str) -> str | None:
    """Адрес из сообщения может быть mint-ом токена или адресом пары (ссылки DexScreener/Birdeye): определяем, что это."""
    if await get_dex_pairs(candidate):
        return candidate
    try:
        data = await get_json(f"https://api.dexscreener.com/latest/dex/pairs/solana/{candidate}")
        pair = ((data or {}).get("pairs") or [None])[0] or {}
        return (pair.get("baseToken") or {}).get("address")
    except Exception:
        return None

def extract_candidates(text: str) -> list[str]:
    out: list[str] = []
    for c in BASE58_RE.findall(text or ""):
        if c not in out and c not in STABLE_MINTS and c != "So11111111111111111111111111111111111111112":
            out.append(c)
    return out[:3]

@dp.message(F.text & ~F.text.startswith("/"))
async def link_analysis(message: Message):
    """Ссылка или адрес токена в чате: бот присылает разбор и ссылки."""
    if not is_allowed(message.chat.id):
        return
    cands = extract_candidates(message.text)
    if not cands:
        return
    wait = await message.answer("🔎 Анализирую…")
    done: set[str] = set()
    for cand in cands:
        try:
            mint = await resolve_mint(cand)
            if not mint:
                continue
            if mint in done:
                continue
            done.add(mint)
            await message.answer(await full_analysis(mint), parse_mode="HTML", disable_web_page_preview=True)
            if is_allowed(message.chat.id):
                try:
                    W = wl(message.chat.id)
                    if mint in W:
                        W[mint]["call"] = True
                        await message.answer("📌 Уже отслеживаю:\n" + watch_stats_text(W[mint]), parse_mode="HTML")
                    else:
                        w = await add_watch(mint, call=True, uid=message.chat.id)
                        await message.answer(f"📌 Начал отслеживать с этого момента: ${w['price0']:.10g}. "
                                             "Пришлю ссылку снова — покажу % и пик. Убрать: /unwatch &lt;mint&gt;", parse_mode="HTML")
                except ValueError as exc:
                    log.info("Не добавлен в watchlist: %s", exc)
        except Exception:
            log.exception("Ошибка анализа ссылки %s", cand)
            await message.answer("❔ Не удалось получить данные по этому адресу (UNKNOWN). Попробуй позже.")
    if not done:
        await message.answer("❔ Не нашёл Solana-токен по этому адресу на DexScreener: данных нет (UNKNOWN).")
    try:
        await wait.delete()
    except Exception:
        pass

@dp.message(Command("check"))
async def check_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    parts = (message.text or "").split()
    mint = parts[1].strip() if len(parts) > 1 else ""
    if not 32 <= len(mint) <= 50 or not mint.isalnum():
        await message.answer("Использование: /check &lt;mint&gt;", parse_mode="HTML")
        return
    await message.answer(await full_analysis(mint), parse_mode="HTML", disable_web_page_preview=True)

# --- /pnl: картинка и иксы с момента колла ---
PNL_IMAGES_DIR = os.getenv("PNL_IMAGES_DIR", "pnl_images")
PNL_PINTEREST = [u.strip() for u in os.getenv("PNL_PINTEREST", "").split(",") if u.strip()]
_BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}

async def _pinterest_image(url: str) -> bytes | None:
    """Пин (pinterest.com/pin/<id>) -> og:image. Для страницы доски берём случайный пин из её HTML, если он там есть."""
    import random
    async def fetch(u: str) -> str:
        async with http.get(u, headers=_BROWSER_UA, timeout=aiohttp.ClientTimeout(total=15)) as r:
            return await r.text() if r.status == 200 else ""
    html = await fetch(url)
    if "/pin/" not in url:
        ids = sorted(set(re.findall(r"/pin/(\d+)", html)))
        if not ids:
            return None
        html = await fetch(f"https://www.pinterest.com/pin/{random.choice(ids)}/")
    m = re.search(r'<meta[^>]+content="(https://i\.pinimg\.com/[^"]+)"[^>]+og:image"', html) or \
        re.search(r'og:image"[^>]+content="(https://i\.pinimg\.com/[^"]+)"', html)
    if not m:
        return None
    async with http.get(m.group(1), headers=_BROWSER_UA, timeout=aiohttp.ClientTimeout(total=20)) as r:
        return await r.read() if r.status == 200 else None

PNL_CATEGORIES = [(100, "0-99"), (200, "100-199"), (500, "200-499"), (1000, "500-999"), (float("inf"), "1000+")]

def pnl_category(pct: float) -> str:
    """Категория карточки по текущему PnL в %: 0-99 (в т.ч. минус), 100-199, 200-499, 500-999, 1000+."""
    return next(name for top, name in PNL_CATEGORIES if pct < top)

async def pnl_random_image(cat: str = "") -> bytes | None:
    """Карточка из категории: папка pnl_images/<cat>/ и PNL_PINTEREST_<CAT> (напр. PNL_PINTEREST_100_199).
    Если в категории пусто, берём общий пул (pnl_images/*, PNL_PINTEREST)."""
    import random
    exts = (".jpg", ".jpeg", ".png", ".webp")
    def files(d: str) -> list:
        try:
            return [("file", os.path.join(d, f)) for f in os.listdir(d) if f.lower().endswith(exts)]
        except OSError:
            return []
    pool: list = []
    if cat:
        key = "PNL_PINTEREST_" + cat.replace("+", "").replace("-", "_")
        pool = [("pin", u.strip()) for u in os.getenv(key, "").split(",") if u.strip()]
        pool += files(os.path.join(PNL_IMAGES_DIR, cat))
    if not pool:
        pool = [("pin", u) for u in PNL_PINTEREST] + files(PNL_IMAGES_DIR)
    random.shuffle(pool)
    for kind, ref in pool[:4]:
        try:
            if kind == "file":
                with open(ref, "rb") as f:
                    return f.read()
            img = await _pinterest_image(ref)
            if img:
                return img
        except Exception as exc:
            log.warning("PnL картинка %s недоступна: %s", ref, exc)
    return None

def fmt_pct_x(x: float) -> str:
    """Множитель цены -> процент к цене колла: 3.5 -> +250%, 0.88 -> -12%."""
    p = (x - 1) * 100
    return f"{p:+,.0f}%" if abs(p) >= 10 else f"{p:+.1f}%"

def fmt_usd_short(v: float) -> str:
    return f"${v / 1e6:.1f}M" if v >= 1e6 else f"${v / 1e3:.1f}K" if v >= 1e3 else f"${v:.0f}"

def pnl_record(mint: str, uid: Any) -> dict | None:
    """Колл по токену: из watchlist (ссылка в чате) или из сигналов бота."""
    w = wl(uid).get(mint) or wl(OWNER_CHAT_ID).get(mint)
    if w and number(w.get("price0")):
        return {"name": w["name"], "symbol": w["symbol"], "p0": number(w["price0"]), "peak": number(w.get("peak")),
                "at": w.get("added"), "mc0": number(w.get("mc0"))}
    for t in reversed(TRADES):
        if t.get("mint") == mint and number(t.get("entry")):
            p0 = number(t["entry"])
            return {"name": t["name"], "symbol": t["symbol"], "p0": p0, "peak": p0 * (1 + number(t.get("max_pct")) / 100),
                    "at": t.get("found_at"), "mc0": 0.0}
    return None

async def pnl_mint(message: Message) -> str | None:
    parts = (message.text or "").split()
    texts = [parts[1]] if len(parts) > 1 else []
    r = message.reply_to_message
    if r:
        texts.append(r.text or r.caption or "")
        texts += [e.url for e in (r.entities or r.caption_entities or []) if getattr(e, "url", None)]
    for text in texts:
        for cand in extract_candidates(text):
            mint = await resolve_mint(cand)
            if mint:
                return mint
    if not r:  # без ответа: последний колл
        calls = [(m, w) for m, w in wl(message.chat.id).items() if w.get("call")]
        if calls:
            return max(calls, key=lambda mw: mw[1].get("added") or "")[0]
    return None

def pnl_art_path(cat: str) -> str | None:
    """Случайный арт из pnl_images/<cat>/ (иначе из любой категории)."""
    import random
    exts = (".jpg", ".jpeg", ".png", ".webp")
    def listing(d: str) -> list:
        try:
            return [os.path.join(d, f) for f in os.listdir(d) if f.lower().endswith(exts)]
        except OSError:
            return []
    pool = listing(os.path.join(PNL_IMAGES_DIR, cat)) or [p for c, _ in [(n, 0) for _, n in PNL_CATEGORIES]
                                                          for p in listing(os.path.join(PNL_IMAGES_DIR, c))]
    return random.choice(pool) if pool else None

@dp.message(Command("pnl"))
async def pnl_command(message: Message):
    uid = message.chat.id
    if not (is_allowed(uid) or (message.from_user and is_allowed(message.from_user.id))):
        return
    mint = await pnl_mint(message)
    if not mint:
        await message.answer("Ответь /pnl на сообщение с токеном (адрес или ссылка) или напиши /pnl &lt;mint&gt;.", parse_mode="HTML")
        return
    rec = pnl_record(mint, uid)
    if not rec:
        await message.answer("Не помню колл по этому токену. Пришли ссылку или адрес в чат, и я начну считать с этого момента.")
        return
    price = await current_price(mint)
    last = price or rec["p0"]
    peak = max(rec["peak"], last, rec["p0"])
    try:
        secs = (datetime.now(timezone.utc) - datetime.fromisoformat(rec["at"])).total_seconds()
        age = f"{int(secs // 86400)}d {int(secs % 86400 // 3600)}h" if secs >= 86400 else \
              f"{int(secs // 3600)}h {int(secs % 3600 // 60)}m" if secs >= 3600 else f"{int(secs // 60)}m {int(secs % 60)}s"
    except Exception:
        age = "?"
    called = f"Called at {fmt_usd_short(rec['mc0'])} · " if rec["mc0"] else ""
    caption = (f"<b>{rec['name']} (${rec['symbol']})</b>\n"
               f"Сейчас: <b>{fmt_pct_x(last / rec['p0'])}</b>\n"
               f"Максимум: <b>{fmt_pct_x(peak / rec['p0'])}</b>\n"
               f"{called}{age}")
    pct = (last / rec["p0"] - 1) * 100
    cat = pnl_category(pct)
    try:
        import pnl_card
        card = pnl_card.render(rec["name"], rec["symbol"], pct, cat,
                               f"Called at {fmt_usd_short(rec['mc0'])}" if rec["mc0"] else "", age, pnl_art_path(cat))
        cap = f"<b>{rec['name']} (${rec['symbol']})</b>\nМаксимум: <b>{fmt_pct_x(peak / rec['p0'])}</b>"
        await message.answer_photo(BufferedInputFile(card, filename="pnl.jpg"), caption=cap, parse_mode="HTML")
        return
    except Exception as exc:
        log.warning("PnL карточка не нарисована: %s", exc)
    img = await pnl_random_image(cat)
    if img:
        await message.answer_photo(BufferedInputFile(img, filename="pnl.jpg"), caption=caption, parse_mode="HTML")
    else:
        await message.answer(caption, parse_mode="HTML")

@dp.message(Command("smart"))
async def smart_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    lines = ["🧠 <b>Smart Money</b>"]
    for addr, name in list(wallets_of(message.chat.id).items()):
        r = intel.wallet_report(addr)
        d = r["data"]
        if d.get("buys") or d.get("sells"):
            lines.append(f"{intel.ICON[r['status']]} {name}: покупок {d['buys']}, продаж {d['sells']} — {r['notes'][0]}")
    if len(lines) == 1:
        lines.append("❔ UNKNOWN: сделок отслеживаемых кошельков пока не записано (нужен RPC, см. HELIUS_API_KEY).")
    cands = intel.smart_candidates()
    if cands:
        lines.append("\nКандидаты (рано покупали ≥2 токенов, дошедших до TP1; не гарантия):")
        lines += [f"<code>{c['wallet']}</code> — {c['hits']} из {c['seen']}" for c in cands[:8]]
    else:
        lines.append("\nКандидатов пока нет: нужно ≥2 токена с TP1 и данные RPC о ранних покупателях.")
    await message.answer("\n".join(lines), parse_mode="HTML")

def paper_text(uid: Any = None) -> str:
    uid = OWNER_CHAT_ID if uid is None else uid
    U = lambda k: uset(uid, k)
    st = paper_stats(uid)
    return (f"📄 <b>Paper Trading 2.0</b> ({'открывает новые позиции' if U('PAPER_ENABLED') else 'новые позиции выключены'})\n"
            f"Баланс: ${st['equity']:,.2f} (старт ${st['start']:,.2f}, {st['pnl_pct']:+.1f}%), свободно ${st['cash']:,.2f}\n"
            f"Реализованный PnL: {st['realized_usd']:+,.2f}$, комиссии всего ${st['fees']:,.2f}\n"
            f"Позиций: открыто {st['open']}, закрыто {st['closed']}, Win Rate {st['win_rate']}% ({st['wins']}/{st['closed']})\n"
            f"Лучшая {st['best']:+,.2f}$, худшая {st['worst']:+,.2f}$, частичных фиксаций: {st['partials']}\n"
            f"Макс. просадка: {st['max_dd']:.1f}% (сейчас {st['dd_now']:.1f}%)\n"
            f"Модель: позиция ${U('PAPER_POSITION_USD'):g}, комиссия {U('PAPER_FEE_PCT'):g}% за сторону, проскальзывание {U('PAPER_SLIPPAGE_PCT'):g}% "
            f"+ влияние размера на пул; TP1 продаёт {U('PAPER_TP1_SELL_PCT'):g}%, TP2 {U('PAPER_TP2_SELL_PCT'):g}%, остаток на TP3/SL/по таймеру.\n"
            "⚠️ Симуляция по ценам DexScreener: реальное исполнение (MEV, задержки, пропуски) может быть хуже. Не гарантия прибыли.")

@dp.message(Command("paper"))
async def paper_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    uid = message.chat.id
    parts = (message.text or "").split()
    if len(parts) > 1 and parts[1] == "reset":
        if len(parts) < 3 or parts[2] != "confirm":
            await message.answer("Сброс обнулит твой виртуальный счёт, открытые paper-позиции закроются без записи. "
                                 "История сигналов не удаляется. Подтверди: /paper reset confirm")
            return
        global PAPER_ACCT
        for t in TRADES:
            p = paper_pos(t, uid)
            if p and p["status"] == "open":
                p["status"] = "closed"; p["reason"] = "RESET"; p["pnl_usd"] = 0.0; p["pnl_pct"] = 0.0
        if is_owner(uid):
            PAPER_ACCT = paper.new_account(PAPER_START_USD)
        else:
            PAPER_ACCTS[str(uid)] = paper.new_account(PAPER_START_USD)
        paper_save(); save_trades()
        db.audit("owner" if is_owner(uid) else str(uid), "paper_reset", "")
        await message.answer(f"Paper-счёт сброшен: ${PAPER_START_USD:,.0f}")
        return
    await message.answer(paper_text(uid), parse_mode="HTML")

@dp.message(Command("health"))
async def health_command(message: Message):
    if is_allowed(message.chat.id):
        await message.answer(intel2.format_dq(DQ.report()), parse_mode="HTML")

@dp.message(Command("devtrack"))
async def devtrack_command(message: Message):
    """/devtrack — состояние; /devtrack tx on|off, /devtrack launches on|off — личные переключатели слежки за девами."""
    if not is_allowed(message.chat.id):
        return
    uid = message.chat.id
    parts = (message.text or "").lower().split()
    if len(parts) == 3 and parts[1] in ("tx", "launches") and parts[2] in ("on", "off"):
        set_user_setting(uid, "DEV_TRACK_TX" if parts[1] == "tx" else "DEV_TRACK_LAUNCHES", parts[2] == "on")
        db.audit("owner" if is_owner(uid) else str(uid), "devtrack", f"{parts[1]} {parts[2]}")
    onoff = lambda v: "включено" if v else "выключено"
    await message.answer(
        f"👤 <b>Слежка за девами</b>\nТранзакции девов: {onoff(uset(uid, 'DEV_TRACK_TX'))}\nЗапуск новых токенов: {onoff(uset(uid, 'DEV_TRACK_LAUNCHES'))}\n"
        f"Следим за {len(watch_addresses())} кошельками ({'реальное время' if SOLANA_RPC_URL else 'нужен HELIUS_API_KEY/SOLANA_RPC_URL — без него работают только снимки RugCheck по открытым сигналам'}).\n"
        "Переключить: /devtrack tx on|off, /devtrack launches on|off", parse_mode="HTML")

@dp.message(Command("smarttrack"))
async def smarttrack_command(message: Message):
    """/smarttrack on|off — алерты о транзакциях умных кошельков (кошельки из списка, не девы)."""
    if not is_allowed(message.chat.id):
        return
    uid = message.chat.id
    parts = (message.text or "").lower().split()
    if len(parts) == 2 and parts[1] in ("on", "off"):
        set_user_setting(uid, "SMART_TRACK_TX", parts[1] == "on")
        db.audit("owner" if is_owner(uid) else str(uid), "smarttrack", parts[1])
    await message.answer(f"🐋 <b>Умные кошельки</b>: алерты {'включены' if uset(uid, 'SMART_TRACK_TX') else 'выключены'}\n"
                         "Переключить: /smarttrack on|off", parse_mode="HTML")

@dp.message(Command("alerts"))
async def alerts_command(message: Message):
    """/alerts — твои переключатели и последние алерты; /alerts <вид> on|off."""
    if not is_allowed(message.chat.id):
        return
    uid = message.chat.id
    parts = (message.text or "").lower().split()
    if len(parts) == 3 and parts[2] in ("on", "off"):
        key = next((k for k, v in adv.ALERT_KINDS.items() if k.lower() == parts[1]), None)
        if key:
            set_user_setting(uid, adv.ALERT_KINDS[key][2], parts[2] == "on")
            db.audit("owner" if is_owner(uid) else str(uid), "alerts", f"{key} {parts[2]}")
    lines = ["🔔 <b>Advanced Alerts</b>"]
    for k, (icon, name, flag) in adv.ALERT_KINDS.items():
        lines.append(f"{icon} {name}: {'вкл' if uset(uid, flag) else 'выкл'} (/alerts {k.lower()} on|off)")
    recent = adv.recent_alerts(5)
    if recent:
        lines.append("\nПоследние:")
        lines += [f"{r['ts'][11:16]} {r['kind']}: {r['text'].splitlines()[0][:80]}" for r in recent]
    lines.append("\nАлерты строятся по доступным данным и не гарантируют безопасность или прибыль.")
    await message.answer("\n".join(lines), parse_mode="HTML")

# (команда, короткое описание для меню "/", подробное описание для /help)
COMMANDS: list[tuple[str, str, str]] = [
    ("lang", "Язык бота и панели: /lang ru | en", "переключает язык везде: в боте и в панели"),
    ("wallets", "Отслеживаемые кошельки: /wallets clear", "число кошельков; /wallets clear убирает все (владелец)"),
    ("help", "Справка по всем командам", "эта справка"),
    ("start", "Запуск и краткий список команд", "приветствие и краткий список"),
    ("status", "Текущие настройки фильтров", "ликвидность, возраст пары, объём, интервал сканирования и другие фильтры"),
    ("list", "Открытые сигналы и их рост", "монеты, по которым бот прислал сигнал и ещё следит за ценой (до 24 ч.)"),
    ("stats", "История сигналов, Win Rate, PnL", "итоги по закрытым сигналам: сколько выиграно, средний и общий результат"),
    ("market", "Обзор рынка новых пар Solana", "объём и ликвидность по последним просканированным парам, топ пар"),
    ("narratives", "Трендовые слова среди новых пар", "какие темы (AI, pepe, trump и т.д.) чаще встречаются в новых парах"),
    ("pnl", "PnL колла: ответом на сообщение с токеном", "ответь /pnl на сообщение с токеном (или /pnl <mint>): пришлю случайную картинку и сколько иксов с момента колла и максимум"),
    ("check", "Полный анализ токена: /check <mint>", "разбор любого токена: снайперы, возможность продажи, ликвидность, смарт-мани, история дева, объём, пробой, миграции. UNKNOWN значит данных недостаточно, а не «безопасно»"),
    ("smart", "Smart Money: кошельки и кандидаты", "результативность отслеживаемых кошельков и кандидаты, рано покупавшие токены с TP1"),
    ("paper", "Paper Trading 2.0: виртуальный счёт", "виртуальная торговля сигналами с комиссиями, проскальзыванием, частичной фиксацией, PnL и просадкой; /paper reset сбрасывает счёт (владелец)"),
    ("live", "Реальная авто-покупка: /live on|off", "реальные свопы через Jupiter по сигналам с лимитами; /live on|off, /live set <параметр> <число> (владелец)"),
    ("health", "Data Quality: состояние источников", "ошибки API, задержки и давность данных по источникам и циклам бота"),
    ("devtrack", "Слежка за девами: транзакции и запуски", "отдельные переключатели: /devtrack tx on|off — транзакции девов, /devtrack launches on|off — запуск новых токенов (владелец)"),
    ("smarttrack", "Умные кошельки: алерты on/off", "/smarttrack on|off — включает или выключает алерты о покупках и продажах умных кошельков из списка (владелец)"),
    ("alerts", "Advanced Alerts: виды и последние", "алерты: покупки Smart Money, продажи дева, снайперы, пробои, вывод ликвидности, угроза Rug Pull; /alerts <вид> on|off (владелец)"),
    ("watchlist", "Избранные монеты", "Watchlist 2.0: монеты в избранном, изменение цены и ликвидности (алерты при 5/10/20/30/50%) (владелец)"),
    ("watch", "Добавить в избранное: /watch <mint>", "добавляет монету в избранное, бот пришлёт алерт при движении цены (владелец)"),
    ("unwatch", "Убрать из избранного: /unwatch <mint>", "убирает монету из избранного (владелец)"),
    ("app", "Панель управления (Mini App)", "открывает панель: настройки, кошельки, пользователи, история (владелец)"),
    ("export", "CSV с историей сигналов", "присылает файл CSV со всеми сигналами (владелец)"),
    ("backup", "Копия базы данных", "присылает файл базы SQLite для резервной копии (владелец)"),
]

def help_text() -> str:
    lines = ["📖 <b>Команды Solana Gem Hunter</b>\n"]
    lines += [f"/{c} — {d.replace('<', '&lt;').replace('>', '&gt;')}" for c, _, d in COMMANDS]
    lines.append(
        "\nПо умолчанию бот только присылает сигналы; реальная авто-покупка включается владельцем командой /live. "
        "Статусы анализа: ❔ UNKNOWN — данных нет, 🟡 CLEAR — флагов не найдено, 🟠 WARN — есть предупреждения, 🔴 RISK — есть опасные признаки. "
        "Ни один статус не гарантирует безопасность или прибыль. Бесплатные API могут задерживать данные, сначала тестируй сигналы без реальных денег.")
    return "\n".join(lines)

@dp.message(Command("help"))
async def help_command(message: Message):
    if not is_allowed(message.chat.id):
        return
    await message.answer(help_text(), parse_mode="HTML")

@dp.message(F.text.regexp(r"^/(хелп|помощь|справка)(@\w+)?$"))
async def help_ru(message: Message):
    await help_command(message)

def verify_init_data(init_data: str, want_uid: bool = False):
    """Проверка подписи Telegram WebApp initData: 'owner', 'user' (разрешён владельцем) или ''."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received = pairs.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received):
            return ("", "") if want_uid else ""
        if datetime.now(timezone.utc).timestamp() - int(pairs.get("auth_date", "0")) > 86400:
            return ("", "") if want_uid else ""
        uid = json.loads(pairs.get("user", "{}")).get("id")
        role = "owner" if is_owner(uid) else "user" if is_allowed(uid) else ""
        return (role, str(uid)) if want_uid else role
    except Exception:
        return ("", "") if want_uid else ""

@web.middleware
async def auth_middleware(request: web.Request, handler):
    if request.path.startswith("/api/"):
        role, uid = verify_init_data(request.headers.get("X-Init-Data", ""), True)
        # разрешённые пользователи пользуются панелью как владелец, кроме доступа, Axiom, ключа/автопокупки и языка
        owner_only = ("/api/users", "/api/axiom", "/api/live", "/api/lang")
        if not role or (role != "owner" and request.path in owner_only):
            return web.json_response({"error": "forbidden"}, status=403)
        request["role"] = role
        request["uid"] = uid
    return await handler(request)

LIVE_BAL: dict = {"ts": 0.0, "sol": None}

async def live_balance() -> float | None:
    if not (trader.configured() and SOLANA_RPC_URL):
        return None
    if time.time() - LIVE_BAL["ts"] > 20:
        try:
            LIVE_BAL["sol"] = await asyncio.wait_for(trader.sol_balance(rpc), 5)
        except Exception:
            LIVE_BAL["sol"] = None
        LIVE_BAL["ts"] = time.time()
    return LIVE_BAL["sol"]

def live_payload() -> dict:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    pos = [{"name": t["name"], "symbol": t["symbol"], "url": t["url"], "status": t["live"].get("status"),
            "spent_sol": t["live"].get("spent_sol", 0.0), "got_sol": t["live"].get("got_sol", 0.0),
            "pnl_sol": t["live"].get("pnl_sol"), "pct": t.get("last_pct", 0.0), "tp_done": t["live"].get("tp_done", []),
            "sig": (t["live"].get("sigs") or [""])[0]}
           for t in reversed(TRADES) if isinstance(t.get("live"), dict)]
    closed = [p for p in pos if p["status"] == "closed"]
    return {"configured": trader.configured(), "key_error": trader.key_error(), "rpc": bool(SOLANA_RPC_URL),
            "address": trader.address(), "key_source": trader.KEY_SOURCE, "enabled": live_active(), "balance": LIVE_BAL["sol"],
            "cfg": {k: LIVE[k] for k in LIVE_LIMITS}, "limits": {k: list(v) for k, v in LIVE_LIMITS.items()},
            "spent_today": LIVE["spent"] if LIVE["day"] == today else 0.0, "open": live_open_count(),
            "positions": pos[:30], "realized_sol": round(sum(p["pnl_sol"] or 0 for p in closed), 6),
            "closed": len(closed)}

def state_payload(uid: Any = None) -> dict:
    uid = OWNER_CHAT_ID if uid is None else uid
    W = wl(uid)
    own = is_owner(uid)
    keys = list(SETTING_SPECS) if own else list(PER_USER_KEYS)
    return {
        "live": live_payload(),
        "lang": i18n.LANG,
        "settings": {k: uset(uid, k) for k in keys},
        "specs": {k: {"type": SETTING_SPECS[k][0], "min": SETTING_SPECS[k][1], "max": SETTING_SPECS[k][2], "label": SETTING_SPECS[k][3]} for k in keys},
        "axiom": {"username": AXIOM["username"], "token": mask(AXIOM["token"]), "connected": bool(AXIOM["token"] or AXIOM["username"])},
        "stats": trade_stats(uid),
        "paper": paper_stats(uid) if PAPER_ACCT else None,
        "health": DQ.report(),
        "market": MARKET,
        "watch": [{"mint": m, "name": w["name"], "symbol": w["symbol"], "url": w["url"],
                   "pct": (w["last"] / w["price0"] - 1) * 100 if w["price0"] else 0}
                  for m, w in W.items() if not w.get("call")],
        "calls": [{"mint": m, "name": w["name"], "symbol": w["symbol"], "url": w["url"], "added": w.get("added", ""),
                   "price0": w["price0"], "last": w["last"],
                   "pct": (w["last"] / w["price0"] - 1) * 100 if w["price0"] else 0,
                   "peak_pct": (max(number(w.get("peak")), w["last"], w["price0"]) / w["price0"] - 1) * 100 if w["price0"] else 0}
                  for m, w in reversed(list(W.items())) if w.get("call")],
        "trades": [{"name": t["name"], "symbol": t["symbol"], "url": t["url"], "status": user_view(t, uid)[0],
                    "reason": ((t.get("u") or {}).get(str(uid)) or {}).get("closed") or t.get("reason", ""),
                    "pct": user_view(t, uid)[1], "unified": t.get("unified")}
                   for t in [x for x in TRADES if my_trade(x, uid)][-25:][::-1]],
        "wallets": [{"address": a, "name": n} for a, n in wallets_of(uid).items()],
        "users": [{"id": u, "label": l} for u, l in USERS.items()],
        "tracked": [
            {"name": t["name"], "symbol": t["symbol"], "url": t["url"], "mint": m,
             "pct": (t["last"] / t["price"] - 1) * 100 if t["price"] else 0, "max_pct": t["max_pct"]}
            for m, t in tracked.items() if my_trade(t["trade"], uid)
        ],
    }

async def api_state(request: web.Request) -> web.Response:
    asyncio.create_task(live_balance())  # баланс обновляется в фоне, ответ не ждёт RPC
    data = state_payload(request.get("uid"))
    data["role"] = request.get("role", "user")
    if data["role"] != "owner":  # доступ, Axiom и автопокупка видны только владельцу
        data["users"] = []
        data["axiom"] = {"username": "", "token": "", "connected": False}
        data["live"] = None
    return web.json_response(data)

async def api_lang(request: web.Request) -> web.Response:
    body = await request.json()
    i18n.set_lang(str(body.get("lang")))
    asyncio.create_task(apply_lang_menu())  # меню в Telegram обновляем в фоне, ответ панели не ждёт
    return web.json_response({"lang": i18n.LANG})

async def api_settings(request: web.Request) -> web.Response:
    uid = request.get("uid")
    try:
        body = await request.json()
        updates = body["settings"]
        if not isinstance(updates, dict):
            raise ValueError("settings должен быть объектом")
        if not is_owner(uid):  # у остальных только личные настройки, глобальные не трогаем
            bad = [k for k in updates if k not in PER_USER_KEYS]
            if bad:
                raise ValueError("Недоступно: " + ", ".join(bad))
            backup = current_settings()
            try:
                for key, value in updates.items():
                    apply_setting(key, value)  # проверка значения
                mine = {k: globals()[k] for k in updates}
            finally:
                for key, value in backup.items():
                    globals()[key] = value
            USER_SETTINGS.setdefault(str(uid), {}).update(mine)
        else:
            backup = current_settings()
            try:
                for key, value in updates.items():
                    apply_setting(key, value)
            except ValueError:
                for key, value in backup.items():
                    globals()[key] = value
                raise
    except (KeyError, ValueError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    save_settings()
    db.audit("owner" if is_owner(uid) else str(uid), "settings", ", ".join(updates))
    return web.json_response(state_payload(uid))

async def api_axiom(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "bad json"}, status=400)
    if body.get("disconnect"):
        AXIOM.update(username="", token="")
    else:
        AXIOM["username"] = str(body.get("username", AXIOM["username"]))[:64].strip()
        token = str(body.get("token", "")).strip()[:4096]
        if token:
            AXIOM["token"] = token
    save_settings()
    db.audit("owner", "axiom", "disconnect" if body.get("disconnect") else "update")
    return web.json_response(state_payload(request.get("uid")))

async def api_users(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        uid = str(body.get("id", "")).strip()
        if not uid.isdigit() or len(uid) > 20:
            raise ValueError("ID должен быть числом")
        if body.get("remove"):
            USERS.pop(uid, None)
        elif not is_owner(uid):
            USERS[uid] = str(body.get("label", "")).strip()[:40]
        db.audit("owner", "user_remove" if body.get("remove") else "user_add", uid)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    save_settings()
    return web.json_response(state_payload(request.get("uid")))

async def api_wallets(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        addr = str(body.get("address", "")).strip()
        if not 32 <= len(addr) <= 50 or not addr.isalnum():
            raise ValueError("Некорректный адрес кошелька")
        if body.get("remove"):
            wallets_of(request.get("uid")).pop(addr, None)
        else:
            name = str(body.get("name", "")).strip()[:60].replace("|", " ").replace("\n", " ")
            wallets_of(request.get("uid"))[addr] = name or addr[:6]
        db.audit("owner", "wallet_remove" if body.get("remove") else "wallet_add", addr)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    save_settings()
    return web.json_response(state_payload(request.get("uid")))

async def api_watch(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        uid = request.get("uid")
        if body.get("remove"):
            wl(uid).pop(str(body.get("mint", "")), None)
            save_trades()
        else:
            await add_watch(str(body.get("mint", "")), uid=uid)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(state_payload(request.get("uid")))

async def api_live(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        updates = body.get("set") or {}
        if not isinstance(updates, dict):
            raise ValueError("set должен быть объектом")
        if body.get("clear_key"):
            db.kv_set("solana_key", "")
            trader.load_keypair("")
            if not trader.configured():
                LIVE["enabled"] = False
                live_save()
            LIVE_BAL["ts"] = 0.0
            db.audit("owner", "live_panel", "key_clear")
        elif "key" in body:
            if not isinstance(body["key"], str):
                raise ValueError("key: ожидается строка")
            trader.set_key(body["key"], "panel")
            db.kv_set("solana_key", body["key"].strip())
            LIVE_BAL["ts"] = 0.0
            db.audit("owner", "live_panel", "key_set")
        clean = {}
        for k, v in updates.items():
            if k not in LIVE_LIMITS:
                raise ValueError(f"Неизвестная настройка: {k}")
            lo, hi = LIVE_LIMITS[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not lo <= v <= hi:
                raise ValueError(f"{k}: допустимо от {lo:g} до {hi:g}")
            clean[k] = int(v) if k == "max_open" else float(v)
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise ValueError("enabled: ожидается true/false")
            if body["enabled"] and not (trader.configured() and SOLANA_RPC_URL):
                raise ValueError("Нужны SOLANA_PRIVATE_KEY и SOLANA_RPC_URL / HELIUS_API_KEY")
    except (ValueError, AttributeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    LIVE.update(clean)
    if "enabled" in body:
        LIVE["enabled"] = body["enabled"]
    live_save()
    db.audit("owner", "live_panel", json.dumps({**clean, **({"enabled": body["enabled"]} if "enabled" in body else {})}))
    return web.json_response(state_payload(request.get("uid")))

async def index(request: web.Request) -> web.Response:
    return web.FileResponse(os.path.join(BASE_DIR, "webapp", "index.html"),
                            headers={"Cache-Control": "no-store"})

async def start_web() -> web.AppRunner:
    app = web.Application(middlewares=[auth_middleware])
    app.add_routes([
        web.get("/", index),
        web.get("/api/state", api_state),
        web.post("/api/settings", api_settings),
        web.post("/api/lang", api_lang),
        web.post("/api/axiom", api_axiom),
        web.post("/api/users", api_users),
        web.post("/api/wallets", api_wallets),
        web.post("/api/watch", api_watch),
        web.post("/api/live", api_live),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Mini App на порту %s", PORT)
    return runner

async def main():
    global bot, http
    if not BOT_TOKEN or not OWNER_CHAT_ID:
        raise RuntimeError("Заполни BOT_TOKEN и OWNER_CHAT_ID в .env")

    bot = TrBot(BOT_TOKEN)
    timeout = aiohttp.ClientTimeout(total=20)
    headers = {
        "Accept": "application/json;version=20230203",
        "User-Agent": "SolanaGemHunter/0.1",
    }
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        http = session
        log.info("База данных: %s", db.init(DATA_DIR))
        i18n.init()
        load_saved_settings()
        load_trades()
        paper_load()
        live_load()
        await start_web()
        if WEBAPP_URL.startswith("https://"):
            try:
                await bot.set_chat_menu_button(
                    chat_id=int(OWNER_CHAT_ID),
                    menu_button=MenuButtonWebApp(text="Панель", web_app=WebAppInfo(url=WEBAPP_URL)),
                )
            except Exception:
                log.exception("Не удалось задать кнопку меню")
        try:  # меню, которое открывается при вводе "/"
            await bot.set_my_commands([BotCommand(command=c, description=s[:256]) for c, s, _ in COMMANDS])
        except Exception:
            log.exception("Не удалось задать меню команд")
        await bot.delete_webhook(drop_pending_updates=True)
        asyncio.create_task(scan_loop())
        asyncio.create_task(track_loop())
        asyncio.create_task(wallet_loop())
        asyncio.create_task(backup_loop())
        await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
