"""English episode markers used by AniWorld and SerienStream."""

import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from enum import Enum
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import ffmpeg

from ...config import ANIWORLD_CONFIG_DIR, MEGAKINO_SERIES_PATTERN, is_sto_host, logger

EPISODE_URL_PREFIX = "aniworld_episode_url="
SEASON_EPISODE_NUMBERS_ENV = "ANIWORLD_SEASON_EPISODE_NUMBERS"
_UNREADABLE_SOURCE = object()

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
    source = _episode_source(path)
    return None if source is _UNREADABLE_SOURCE else source


def _file_signature(path):
    stat = path.stat()
    return (
        f"{stat.st_dev}:{stat.st_ino}:{stat.st_ctime_ns}:"
        f"{stat.st_mtime_ns}:{stat.st_size}"
    )


def _episode_source(path):
    path = Path(path)
    try:
        return _read_episode_url(path, _file_signature(path))
    except (ffmpeg.Error, OSError):
        # The next read can retry a failed probe even if the file has not changed.
        return _UNREADABLE_SOURCE


class _SourceStore:
    """Source tags already read, kept across restarts in a small SQLite file.

    Reading a tag runs ffprobe, which takes a noticeable moment per file on
    slow storage. A row only answers while the file identity and stat data match.
    Without a usable file the store stays empty and every tag is probed.
    """

    _RETRY_SECONDS = 60

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._connection = None
        self._retry_at = 0.0

    def _connect(self):
        if self._connection is None and time.monotonic() >= self._retry_at:
            # This cache is optional, so contention should fall back quickly.
            self._connection = sqlite3.connect(
                self.path, timeout=0.1, check_same_thread=False
            )
            self._connection.execute("PRAGMA journal_mode=WAL")
            # Losing the last rows on a power cut only means probing again.
            self._connection.execute("PRAGMA synchronous=NORMAL")
            # The earlier cache did not record file identity.
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS sources_v2 (path BLOB PRIMARY KEY,"
                " signature TEXT NOT NULL, url TEXT)"
            )
        return self._connection

    def _execute(self, sql, params):
        with self._lock:
            try:
                connection = self._connect()
                if connection is None:
                    return None
                with connection:
                    return connection.execute(sql, params).fetchone()
            except sqlite3.Error as exc:
                self._retry_at = time.monotonic() + self._RETRY_SECONDS
                connection, self._connection = self._connection, None
                if connection is not None:
                    with suppress(sqlite3.Error):
                        connection.close()
                logger.debug(
                    "Episode source store unavailable at %s: %s", self.path, exc
                )
                return None

    def get(self, path, signature):
        """The stored row, ``(url,)`` with url None for an untagged file, or None."""
        return self._execute(
            "SELECT url FROM sources_v2 WHERE path = ? AND signature = ?",
            (os.fsencode(path), signature),
        )

    def put(self, path, signature, url):
        self._execute(
            "INSERT OR REPLACE INTO sources_v2 VALUES (?, ?, ?)",
            (os.fsencode(path), signature, url),
        )


_sources = _SourceStore(ANIWORLD_CONFIG_DIR / "episode-sources.db")


@lru_cache(maxsize=2048)
def _read_episode_url(path, signature):
    row = _sources.get(path, signature)
    if row is not None:
        return row[0]
    tags = ffmpeg.probe(path).get("format", {}).get("tags", {})
    if _file_signature(path) != signature:
        raise OSError("Episode file changed while reading its source metadata")
    url = _source_from_tags(tags)
    _sources.put(path, signature, url)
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
    if MEGAKINO_SERIES_PATTERN.fullmatch(url):
        # A MegaKino page covers a whole season. Domains and slugs can change.
        page_id = parsed.path.rstrip("/").rsplit("/", 1)[-1].partition("-")[0]
        return "megakino", page_id, parsed.fragment
    host = "serienstream" if is_sto_host(url) else parsed.hostname
    return host, parsed.path.rstrip("/")


_SOURCE_READERS = 4
_reader_pool = None
_reader_pool_lock = threading.Lock()


def _read_sources(files):
    """Source URL per file, probing uncached files a few at a time."""
    global _reader_pool
    with _reader_pool_lock:
        if _reader_pool is None:
            _reader_pool = ThreadPoolExecutor(
                _SOURCE_READERS, thread_name_prefix="episode-source"
            )
    files = list(dict.fromkeys(files))
    return dict(zip(files, _reader_pool.map(_episode_source, files)))


class SourceConflict(Enum):
    UNREADABLE = "could not be read"
    UNTAGGED = "has no source tag"
    DIFFERENT = "was downloaded from a different source"


def episode_source_conflict(path, url):
    """Only a successful probe can distinguish a legacy file from a read error."""
    source = _episode_source(path)
    if source is _UNREADABLE_SOURCE:
        return SourceConflict.UNREADABLE
    if source is None:
        return SourceConflict.UNTAGGED
    if not source or _episode_identity(source) != _episode_identity(url):
        return SourceConflict.DIFFERENT
    return None


def episode_file_matches_source(path, url):
    """Check a recorded source URL, including SerienStream's mirror domains."""
    return episode_source_conflict(path, url) is None


def tagged_episode_urls(files, urls, *, whole_page=False):
    """Match exact episode sources, or any selector on a MegaKino season card."""
    sources = {
        source for source in _read_sources(files).values() if isinstance(source, str)
    }
    if whole_page:
        sources = {source.partition("#")[0] for source in sources if "#mkep=" in source}
    identities = {_episode_identity(source) for source in sources}
    identities.discard(None)
    return {url for url in urls if _episode_identity(url) in identities}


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
    paths = [f for files in files_by_key.values() for f in files if isinstance(f, Path)]
    sources = _read_sources(paths) if use_sources and paths else {}
    for key, files in files_by_key.items():
        urls = candidates.get(key, set())
        for file in files:
            source = sources.get(file)
            if source is _UNREADABLE_SOURCE:
                # Filename fallback is safe for writes only after a successful probe.
                if strict:
                    continue
            elif source:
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
