"""Opening a database written by an older release upgrades it in place."""

import sqlite3
from contextlib import closing

import pytest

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
VALUES ('Old Show', 'https://example.com/old-show', '[]', 1, 'German Dub', 'VOE');
"""


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _indexes(conn):
    return {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }


@pytest.fixture
def old_db(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(_OLD_SCHEMA)
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "_initialized", False)
    return path


def test_an_old_database_is_upgraded(old_db):
    db.init_db()

    with closing(sqlite3.connect(old_db)) as conn:
        assert {"position", "source", "started_at"} <= _columns(conn, "download_queue")
        assert {"sso_issuer", "sso_subject"} <= _columns(conn, "users")
        assert {"idx_queue_status", "idx_sso_identity"} <= _indexes(conn)
        assert conn.execute(
            "SELECT title, position FROM download_queue"
        ).fetchall() == [("Old Show", 1)]
    assert db.has_any_admin() is True


def test_index_failure_rolls_back_column_migrations(old_db):
    with closing(sqlite3.connect(old_db)) as conn, conn:
        conn.execute("ALTER TABLE users ADD COLUMN sso_issuer TEXT")
        conn.execute("ALTER TABLE users ADD COLUMN sso_subject TEXT")
        conn.execute("UPDATE users SET sso_issuer = 'issuer', sso_subject = 'subject'")
        conn.execute(
            "INSERT INTO users (username, password_hash, sso_issuer, sso_subject) "
            "VALUES ('duplicate', 'x', 'issuer', 'subject')"
        )

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint"):
        db.init_db()

    with closing(sqlite3.connect(old_db)) as conn, conn:
        assert "position" not in _columns(conn, "download_queue")
        conn.execute("DELETE FROM users WHERE username = 'duplicate'")

    db.init_db()

    with closing(sqlite3.connect(old_db)) as conn:
        assert "idx_sso_identity" in _indexes(conn)
        assert conn.execute("SELECT position FROM download_queue").fetchone() == (1,)


def test_admin_bootstrap_failure_can_be_retried(old_db, monkeypatch):
    with closing(sqlite3.connect(old_db)) as conn, conn:
        conn.execute("UPDATE users SET role = 'user' WHERE username = 'old'")

    monkeypatch.setenv("ANIWORLD_WEB_ADMIN_USER", "old")
    monkeypatch.setenv("ANIWORLD_WEB_ADMIN_PASS", "test-password")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint"):
        db.init_db()

    monkeypatch.setenv("ANIWORLD_WEB_ADMIN_USER", "new-admin")
    db.init_db()

    assert db.verify_user("new-admin", "test-password")["role"] == "admin"
    assert db.list_users()[0]["role"] == "user"
