-- Stage 4: журнал Advanced Alerts.
CREATE TABLE alerts_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, mint TEXT, text TEXT);
CREATE INDEX alerts_log_ts ON alerts_log(ts)
