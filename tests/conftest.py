"""Shared fixtures.

Every test runs against a throwaway config directory, a throwaway database and
a throwaway download folder, so nothing here can touch a real install. None of
these tests reach the network, providers are never called for real.
"""

import os
import shutil
import socket
import tempfile
from pathlib import Path

import pytest
from curl_cffi import AsyncCurl, Curl
from patchright.async_api import BrowserType as AsyncBrowserType
from patchright.sync_api import BrowserType

# Has to happen before aniworld is imported: config.py reads this at import
# time to decide where .env, the database and the flask secret live.
_SANDBOX = Path(tempfile.mkdtemp(prefix="aniworld-tests-"))
_CONFIG = _SANDBOX / "config"
_CONFIG.mkdir()
# An absent .env triggers migration from the user's real ~/.aniworld folder.
(_CONFIG / ".env").touch()
os.environ["ANIWORLD_INSTALL_FOLDER"] = str(_CONFIG)


def blocked_network(*args, **kwargs):
    raise RuntimeError(
        "a test tried to open a network connection, stub the fetch instead"
    )


def block_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", blocked_network)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked_network)
    monkeypatch.setattr(socket.socket, "sendto", blocked_network)
    monkeypatch.setattr(socket, "create_connection", blocked_network)
    monkeypatch.setattr(socket, "getaddrinfo", blocked_network)
    monkeypatch.setattr(socket, "gethostbyname", blocked_network)
    # libcurl and Chromium open connections outside Python's socket module.
    monkeypatch.setattr(Curl, "perform", blocked_network)
    monkeypatch.setattr(AsyncCurl, "add_handle", blocked_network)
    for browser_type in (BrowserType, AsyncBrowserType):
        monkeypatch.setattr(browser_type, "launch", blocked_network)
        monkeypatch.setattr(browser_type, "launch_persistent_context", blocked_network)
        monkeypatch.setattr(browser_type, "connect", blocked_network)
        monkeypatch.setattr(browser_type, "connect_over_cdp", blocked_network)


# Also guard application imports and test collection, before fixtures run.
_NETWORK_GUARD = pytest.MonkeyPatch()
block_network(_NETWORK_GUARD)

# These scripts are manual checks against live providers, never CI tests.
collect_ignore_glob = ["test_providers_*.py"]

from aniworld.web import app as web_app
from aniworld.web import db

# Prefixes wiped between tests. Settings live in the environment, so without
# this a test that flips a setting would change the next one's behaviour.
_OWNED_PREFIXES = ("ANIWORLD_", "MANGAFIRE_")


def pytest_sessionfinish(session, exitstatus):
    _NETWORK_GUARD.undo()
    shutil.rmtree(_SANDBOX, ignore_errors=True)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Nothing here may talk to aniworld.to or a hoster.

    A test that forgets to stub a fetch would otherwise pass quietly against
    the live site and start failing the day that site changes.
    """
    block_network(monkeypatch)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    """Reset every setting and point downloads at a temp folder."""
    for key in list(os.environ):
        if key.startswith(_OWNED_PREFIXES):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ANIWORLD_INSTALL_FOLDER", str(_CONFIG))

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", str(downloads))
    return downloads


@pytest.fixture(autouse=True)
def no_background_threads(monkeypatch):
    """No test may start the real queue worker or Auto-Sync.

    Both spawn a daemon thread that lives for the rest of the process, and
    ensure_started() only starts one per process, so a single test that calls
    it for real leaks a thread into every test after it. fresh_db repoints
    DB_PATH per test and the worker re-reads it on every poll, so that thread
    then claims rows out of later tests' databases and marks them running and
    then failed. It shows up as an unrelated test failing on the queue order,
    on a different test each run, and only when the timing lines up.
    """
    from aniworld.web import autosync, worker

    monkeypatch.setattr(worker, "ensure_started", lambda: None)
    monkeypatch.setattr(autosync, "ensure_started", lambda: None)


@pytest.fixture(autouse=True)
def fresh_autosync_anchor(monkeypatch):
    """Auto-Sync counts fixed times from when the process first saw them.

    That moment is remembered in a module global, so without this a test that
    looks at the schedule would fix the anchor for every test after it.
    """
    from aniworld.web import autosync

    monkeypatch.setattr(autosync, "_anchored_at", None)


@pytest.fixture
def downloads(clean_env):
    """The default download root for this test."""
    return clean_env


@pytest.fixture(autouse=True)
def fresh_source_store(monkeypatch, tmp_path):
    """Remembered episode sources live in this test's folder, never in ~/.aniworld."""
    from aniworld.models.common import numbering

    monkeypatch.setattr(
        numbering, "_sources", numbering._SourceStore(tmp_path / "episode-sources.db")
    )
    numbering._read_episode_url.cache_clear()


@pytest.fixture
def episode_transfers(monkeypatch):
    """Simulate FFmpeg by storing the actual output comment in place of a video."""
    from aniworld.models.common import common

    monkeypatch.setattr(
        common.DependencyManager, "fetch_binary", lambda self, name: name
    )
    transfers = []

    def download(stream_url, temp, inputs, headers, metadata, *args):
        transfers.append(temp)
        temp.write_text(metadata.get("metadata", "").removeprefix("comment="))

    def probe(path):
        return {
            "format": {"tags": {"COMMENT": path.read_text()}},
            "streams": [
                {"codec_type": "video"},
                {"codec_type": "audio", "tags": {"language": "deu"}},
            ],
        }

    monkeypatch.setattr(common, "_download_full_stream", download)
    monkeypatch.setattr(common.ffmpeg, "probe", probe)
    return transfers


@pytest.fixture(autouse=True)
def fresh_db(clean_env, monkeypatch, tmp_path):
    """A brand new database per test."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "aniworld.db")
    monkeypatch.setattr(db, "_initialized", False)
    db.init_db()
    yield
    monkeypatch.setattr(db, "_initialized", False)


@pytest.fixture
def make_app(monkeypatch):
    """Build a real app without starting the worker or the discord bot."""

    def factory(**kwargs):
        monkeypatch.setattr(web_app, "_start_background_services", lambda: None)
        application = web_app.create_app(**kwargs)
        application.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        return application

    return factory


@pytest.fixture
def app(make_app):
    """The usual setup: no accounts, everyone is an admin."""
    return make_app()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def auth_app(make_app):
    return make_app(auth_enabled=True)


@pytest.fixture
def auth_client(auth_app):
    return auth_app.test_client()


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------
@pytest.fixture
def queue_item():
    """Put an item in the queue with sensible defaults."""

    def factory(title="Test Anime", episodes=None, **kwargs):
        options = {
            "series_url": f"https://aniworld.to/anime/stream/{title.lower()}",
            "language": "German Dub",
            "provider": "VOE",
        }
        options.update(kwargs)
        return db.add_to_queue(
            title=title,
            episodes=episodes if episodes is not None else ["ep1"],
            **options,
        )

    return factory


@pytest.fixture
def episode_file(downloads):
    """Create a fake downloaded episode and return its path."""

    def factory(title, season, episode, base=None, suffix=".mkv", size=1024):
        root = Path(base) if base else downloads
        folder = root / title / f"Season {season}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{title} S{season:02d}E{episode:03d}{suffix}"
        path.write_bytes(b"x" * size)
        return path

    return factory


@pytest.fixture
def api_key():
    """Mint a working API key and return (raw key, id)."""
    from aniworld.web import apikeys

    def factory(scope="write", name="test key", expires_days=None):
        raw = apikeys.generate()
        key_id = db.create_api_key(
            name=name,
            key_hash=apikeys.hash_key(raw),
            prefix=raw[:10],
            scope=scope,
            expires_days=expires_days,
        )
        return raw, key_id

    return factory
