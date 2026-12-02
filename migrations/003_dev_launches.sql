-- Stage 3: запуски токенов отслеживаемыми девами (Dev Tracker: Launches).
CREATE TABLE dev_launches (creator TEXT NOT NULL, mint TEXT NOT NULL, sig TEXT, seen_at TEXT NOT NULL, PRIMARY KEY (creator, mint));
CREATE INDEX dev_launches_creator ON dev_launches(creator)
