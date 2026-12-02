-- Stage 2: intelligence modules (smart money, dev history, migrations).
CREATE TABLE smart_events (id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, mint TEXT NOT NULL, side TEXT NOT NULL, amount REAL NOT NULL, price REAL, sig TEXT, ts TEXT NOT NULL);
CREATE UNIQUE INDEX smart_events_sig ON smart_events(wallet, mint, sig);
CREATE INDEX smart_events_wallet ON smart_events(wallet);
CREATE TABLE early_buyers (mint TEXT NOT NULL, wallet TEXT NOT NULL, sniper INTEGER NOT NULL DEFAULT 0, seen_at TEXT NOT NULL, PRIMARY KEY (mint, wallet));
CREATE INDEX early_buyers_wallet ON early_buyers(wallet);
CREATE TABLE token_hits (mint TEXT PRIMARY KEY, hit_at TEXT NOT NULL);
CREATE TABLE dev_tokens (creator TEXT NOT NULL, mint TEXT NOT NULL, first_seen TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'OPEN', PRIMARY KEY (creator, mint));
CREATE INDEX dev_tokens_creator ON dev_tokens(creator);
CREATE TABLE migrations (mint TEXT NOT NULL, pair TEXT NOT NULL, dex TEXT NOT NULL DEFAULT '', liquidity REAL NOT NULL DEFAULT 0, first_seen TEXT NOT NULL, alerted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (mint, pair))
