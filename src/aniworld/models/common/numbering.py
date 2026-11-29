"""English episode markers used by AniWorld and SerienStream."""

import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import ffmpeg

from ...config import ANIWORLD_CONFIG_DIR, is_sto_host, logger

EPISODE_URL_PREFIX = "aniworld_episode_url="
SEASON_EPISODE_NUMBERS_ENV = "ANIWORLD_SEASON_EPISODE_NUMBERS"

_EPISODE_MARKER = re.compile(
    r"\[\s*(?:JP\s+)?Episode\s+([0-9]+)\s*\]|^\s*(?:JP\s+)?Episode\s+([0-9]+)\s*$",
    re.IGNORECASE,
)


def season_episode_numbers_enabled():
    """Opt-in: keep the site's per-season index instead of title markers."""
    return os.environ.get(SEASON_EPISODE_NUMBERS_ENV, "0") == "1"


def episode_number_from_title(title):
    """Read an explicit marker, never an unrelated number in a title."""
    numbers = {
        int(marked or standalone)
        for marked, standalone in _EPISODE_MARKER.findall(title or "")
    }
    if len(numbers) == 1:
        number = numbers.pop()
        if number > 0:
            return number
    return None


def episode_url_from_file(path):
    """Read source metadata again only when the local file changes."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return None
    return _read_episode_url(path, stat.st_mtime_ns, stat.st_size)


class _SourceStore:
    """Source tags already read, kept across restarts in a small SQLite file.

    Reading a tag runs ffprobe, which takes a noticeable moment per file on
    slow storage. A row only answers while the file's mtime and size match.
    Without a usable file the store stays empty and every tag is probed.
    """

    _MISSING = object()
    _RETRY_SECONDS = 60

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._connection = None
        self._retry_at = 0.0

    def _connect(self):
        if self._connection is None and time.monotonic() >= self._retry_at:
            try:
                connection = sqlite3.connect(
                    str(self.path), timeout=2, check_same_thread=False
                )
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS sources (path TEXT PRIMARY KEY,"
                    " modified_ns INTEGER NOT NULL, size INTEGER NOT NULL, url TEXT)"
                )
                self._connection = connection
            except sqlite3.Error as exc:
                logger.debug(
                    "Episode source store unavailable at %s: %s", self.path, exc
                )
                self._retry_at = time.monotonic() + self._RETRY_SECONDS
        return self._connection

    def get(self, path, modified_ns, size):
        with self._lock:
            connection = self._connect()
            if connection is None:
                return self._MISSING
            try:
                row = connection.execute(
                    "SELECT url FROM sources WHERE path = ? AND modified_ns = ?"
                    " AND size = ?",
                    (str(path), modified_ns, size),
                ).fetchone()
            except sqlite3.Error:
                return self._MISSING
        return self._MISSING if row is None else row[0]

    def put(self, path, modified_ns, size, url):
        with self._lock:
            connection = self._connect()
            if connection is None:
                return
            try:
                with connection:
                    connection.execute(
                        "INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?)",
                        (str(path), modified_ns, size, url),
                    )
            except sqlite3.Error as exc:
                logger.debug("Could not store the source of %s: %s", path, exc)


_sources = _SourceStore(ANIWORLD_CONFIG_DIR / "episode-sources.db")


@lru_cache(maxsize=2048)
def _read_episode_url(path, modified_ns, size):
    stored = _sources.get(path, modified_ns, size)
    if stored is not _SourceStore._MISSING:
        return stored
    try:
        tags = ffmpeg.probe(path).get("format", {}).get("tags", {})
    except (ffmpeg.Error, OSError):
        return None
    url = _source_from_tags(tags)
    _sources.put(path, modified_ns, size, url)
    return url


def _source_from_tags(tags):
    for key, value in tags.items():
        if (
            key.lower() == "comment"
            and isinstance(value, str)
            and value.startswith(EPISODE_URL_PREFIX)
        ):
            return value.removeprefix(EPISODE_URL_PREFIX)
    return None


def _episode_identity(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = "serienstream" if is_sto_host(url) else parsed.hostname
    return host, parsed.path.rstrip("/")


_SOURCE_READERS = 4


def _read_sources(files):
    """Source URL per file, probing uncached files a few at a time."""
    files = list(dict.fromkeys(files))
    if len(files) < 2:
        return {file: episode_url_from_file(file) for file in files}
    with ThreadPoolExecutor(_SOURCE_READERS) as pool:
        return dict(zip(files, pool.map(episode_url_from_file, files)))


def episode_file_matches_source(path, url):
    """Check a recorded source URL, including SerienStream's mirror domains."""
    source = episode_url_from_file(path)
    return bool(source and _episode_identity(source) == _episode_identity(url))


def downloaded_episode_owners(
    episodes, downloaded, *, strict=True, ambiguous_urls=None
):
    """Match source tags first, optionally collecting ambiguous URLs without guessing."""
    episodes = list(episodes)
    use_sources = any(hasattr(episode, "season_episode_number") for episode in episodes)
    identities = {_episode_identity(episode.url): episode.url for episode in episodes}
    candidates = defaultdict(set)
    seasonal = {}
    for episode in episodes:
        season = episode.season.season_number
        seasonal[
            season, getattr(episode, "season_episode_number", episode.episode_number)
        ] = episode.url
        for number in {
            episode.episode_number,
            getattr(episode, "season_episode_number", episode.episode_number),
        }:
            candidates[season, number].add(episode.url)

    owners = {}
    seasons = {season for season, _ in candidates}
    files_by_key = {
        key: list(downloaded[key]) if isinstance(downloaded, Mapping) else [key]
        for key in downloaded
        if key[0] in seasons
    }
    sources = (
        _read_sources(
            file
            for files in files_by_key.values()
            for file in files
            if isinstance(file, Path)
        )
        if use_sources
        else {}
    )
    for key, files in files_by_key.items():
        urls = candidates.get(key, set())
        for file in files:
            source = sources.get(file)
            if source:
                url = identities.get(_episode_identity(source))
                if url is not None:
                    owners[file] = url
                continue
            if not urls:
                continue
            matches = urls
            if len(matches) != 1:
                season, number = key
                if not strict:
                    if ambiguous_urls is not None:
                        ambiguous_urls.update(matches)
                        continue
                    # Read-only callers fall back to the pre-English seasonal naming.
                    logger.warning(
                        "Ambiguous episode numbering at S%02dE%03d without source "
                        "metadata, assuming the seasonal index: %s",
                        season,
                        number,
                        file,
                    )
                    if key in seasonal:
                        owners[file] = seasonal[key]
                    continue
                raise ValueError(
                    f"Ambiguous episode numbering at S{season:02d}E{number:03d}: "
                    "the file could be a seasonal or English-title episode number "
                    "and has no matching source metadata. Check this file before retrying."
                )
            url = next(iter(matches))
            if file in owners and owners[file] != url:
                raise ValueError(f"Episode path matches multiple episodes: {file}")
            owners[file] = url
    return owners


def episode_is_downloaded(episode, downloaded, *, ambiguous_urls=None):
    """Recognise old and new names, resolving overlaps against the season list."""
    season = episode.season.season_number
    if not any(sn == season for sn, _ in downloaded):
        return False
    episodes = season_episode_context(episode)
    owners = downloaded_episode_owners(
        episodes, downloaded, strict=False, ambiguous_urls=ambiguous_urls
    )
    return episode.url in owners.values()


def season_episode_context(episode):
    """Include direct/feed entries even if the season listing is not updated yet."""
    return [
        entry
        for entry in getattr(episode.season, "episodes", ())
        if entry.url != episode.url
    ] + [episode]
