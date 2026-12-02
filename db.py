"""SQLite-хранилище: миграции, резервные копии, экспорт."""
import csv
import glob
import io
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_path = ""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init(data_dir: str) -> str:
    """Открывает базу, применяет миграции из migrations/*.sql по порядку."""
    global _conn, _path
    os.makedirs(data_dir, exist_ok=True)
    _path = os.path.join(data_dir, "gemhunter.db")
    _conn = sqlite3.connect(_path, check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA synchronous=NORMAL")
    _conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    done = {r[0] for r in _conn.execute("SELECT version FROM schema_version")}
    for f in sorted(glob.glob(os.path.join(HERE, "migrations", "*.sql"))):
        version = int(os.path.basename(f).split("_", 1)[0])
        if version in done:
            continue
        with _lock:
            _conn.execute("BEGIN")
            try:
                for stmt in open(f, encoding="utf-8").read().split(";\n"):
                    if stmt.strip():
                        _conn.execute(stmt)
                _conn.execute("INSERT INTO schema_version VALUES (?, ?)", (version, now()))
                _conn.execute("COMMIT")
            except Exception:
                _conn.execute("ROLLBACK")
                raise
    try:
        os.chmod(_path, 0o600)
    except OSError:
        pass
    return _path


def db() -> sqlite3.Connection:
    assert _conn is not None, "db.init() не вызван"
    return _conn


def kv_get(key: str, default=None):
    row = db().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def kv_set(key: str, value) -> None:
    with _lock:
        db().execute("INSERT INTO kv VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, json.dumps(value, ensure_ascii=False)))


def replace_users(users: dict[str, str]) -> None:
    with _lock:
        c = db()
        c.execute("BEGIN")
        old = {r["id"]: r["added_at"] for r in c.execute("SELECT id, added_at FROM users")}
        c.execute("DELETE FROM users")
        c.executemany("INSERT INTO users (id, label, added_at) VALUES (?, ?, ?)",
                      [(u, l, old.get(u, now())) for u, l in users.items()])
        c.execute("COMMIT")


def load_users() -> dict[str, str]:
    return {r["id"]: r["label"] for r in db().execute("SELECT id, label FROM users")}


def replace_wallets(wallets: dict[str, str]) -> None:
    with _lock:
        c = db()
        c.execute("BEGIN")
        old = {r["address"]: (r["category"], r["added_at"]) for r in c.execute("SELECT * FROM wallets")}
        c.execute("DELETE FROM wallets")
        c.executemany("INSERT INTO wallets (address, name, category, added_at) VALUES (?, ?, ?, ?)",
                      [(a, n, old.get(a, ("UNKNOWN", ""))[0], old.get(a, ("", now()))[1]) for a, n in wallets.items()])
        c.execute("COMMIT")


def load_wallets() -> dict[str, str]:
    return {r["address"]: r["name"] for r in db().execute("SELECT address, name FROM wallets")}


def trade_id(t: dict) -> str:
    return t.get("id") or f"{t['mint']}:{t['found_at']}"


def save_trades(trades: list[dict], watch: dict) -> None:
    """Сохраняет сделки (upsert, закрытые не удаляются) и избранное."""
    with _lock:
        c = db()
        c.execute("BEGIN")
        for t in trades:
            t["id"] = trade_id(t)
            c.execute(
                "INSERT INTO trades (id, mint, status, found_at, closed_at, exit_pct, data) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, closed_at=excluded.closed_at, "
                "exit_pct=excluded.exit_pct, data=excluded.data",
                (t["id"], t["mint"], t.get("status", "open"), t["found_at"], t.get("closed_at"),
                 t.get("exit_pct"), json.dumps(t, ensure_ascii=False)))
        c.execute("DELETE FROM watch")
        c.executemany("INSERT INTO watch VALUES (?, ?)", [(m, json.dumps(w, ensure_ascii=False)) for m, w in watch.items()])
        c.execute("COMMIT")


def load_trades() -> tuple[list[dict], dict]:
    trades = [json.loads(r["data"]) for r in db().execute("SELECT data FROM trades ORDER BY found_at")]
    watch = {r["mint"]: json.loads(r["data"]) for r in db().execute("SELECT mint, data FROM watch")}
    return trades, watch


def audit(actor: str, action: str, detail: str = "") -> None:
    with _lock:
        db().execute("INSERT INTO audit_log (ts, actor, action, detail) VALUES (?,?,?,?)", (now(), actor, action, detail[:500]))


def api_error(source: str, status: int | None, message: str) -> None:
    with _lock:
        db().execute("INSERT INTO api_errors (ts, source, status, message) VALUES (?,?,?,?)", (now(), source, status, message[:300]))
        db().execute("DELETE FROM api_errors WHERE id < (SELECT MAX(id) FROM api_errors) - 2000")


def backup(dest_dir: str, keep: int = 7) -> str:
    """Согласованная копия базы (sqlite backup API), хранится последние keep штук."""
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, "gemhunter-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + ".db")
    out = sqlite3.connect(dest)
    with _lock:
        db().backup(out)
    out.close()
    for old in sorted(glob.glob(os.path.join(dest_dir, "gemhunter-*.db")))[:-keep]:
        os.remove(old)
    return dest


def trades_csv() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["found_at", "name", "symbol", "mint", "status", "reason", "entry", "last", "max_pct", "exit_pct", "closed_at"])
    for r in db().execute("SELECT data FROM trades ORDER BY found_at"):
        t = json.loads(r["data"])
        w.writerow([t.get("found_at"), t.get("name"), t.get("symbol"), t.get("mint"), t.get("status"), t.get("reason", ""),
                    t.get("entry"), t.get("last"), t.get("max_pct"), t.get("exit_pct"), t.get("closed_at")])
    return buf.getvalue().encode("utf-8")
