-- Stage 1: persistent storage (SQLite). Applied once by db.py, tracked in schema_version.
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE users (id TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'user', added_at TEXT NOT NULL);
CREATE TABLE wallets (address TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'UNKNOWN', added_at TEXT NOT NULL);
-- one row per signal / paper trade; closed trades are never deleted. data = full JSON of the trade.
CREATE TABLE trades (
  id TEXT PRIMARY KEY, mint TEXT NOT NULL, status TEXT NOT NULL,
  found_at TEXT NOT NULL, closed_at TEXT, exit_pct REAL, data TEXT NOT NULL);
CREATE INDEX trades_mint ON trades(mint);
CREATE INDEX trades_found ON trades(found_at);
CREATE TABLE watch (mint TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE api_errors (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, source TEXT NOT NULL, status INTEGER, message TEXT NOT NULL DEFAULT '');
CREATE INDEX api_errors_ts ON api_errors(ts);
