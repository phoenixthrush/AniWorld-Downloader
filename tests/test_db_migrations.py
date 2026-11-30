"""Opening a database written by an older release upgrades it in place."""

import sqlite3

from aniworld.web import db

# users as created before SSO, download_queue as shipped in v.4.0.0
_OLD_SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin', 'user')),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE download_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    series_url TEXT NOT NULL,
    episodes TEXT NOT NULL,
    total_episodes INTEGER NOT NULL,
    language TEXT NOT NULL,
    provider TEXT NOT NULL,
    username TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued','running','completed','failed','cancelled')),
    current_episode INTEGER NOT NULL DEFAULT 0,
    current_url TEXT,
    errors TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    completed_at TEXT
);
INSERT INTO users (username, password_hash, role) VALUES ('old', 'x', 'admin');
INSERT INTO download_queue (title, series_url, episodes, total_episodes, language, provider)
VALUES ('Old Show', 'https://aniworld.to/anime/stream/old', '[]', 1, 'German Dub', 'VOE');
"""


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _indexes(conn):
    return {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }


def test_an_old_database_is_upgraded(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(_OLD_SCHEMA)
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_initialized", False)

    db.init_db()

    with sqlite3.connect(path) as conn:
        assert {"position", "source", "started_at"} <= _columns(conn, "download_queue")
        assert {"sso_issuer", "sso_subject"} <= _columns(conn, "users")
        assert {"idx_queue_status", "idx_sso_identity"} <= _indexes(conn)
        assert conn.execute(
            "SELECT title, position FROM download_queue"
        ).fetchall() == [("Old Show", 1)]
    assert db.has_any_admin() is True
