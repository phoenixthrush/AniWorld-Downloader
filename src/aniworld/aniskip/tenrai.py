"""Resolve an anime's TV seasons to MyAnimeList IDs through Tenrai."""

import re
import time
from collections import deque
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from functools import lru_cache
from threading import Lock
from unicodedata import normalize

from niquests.exceptions import RequestException

from ..config import GLOBAL_SESSION, logger

TENRAI_ANIME_URL = "https://api.tenrai.org/v1/anime"
LOOKUP_TIMEOUT = 5
REQUEST_TIMEOUT = 2
REQUESTS_PER_SECOND = 4
REQUESTS_PER_MINUTE = 120

_request_lock = Lock()
_request_times = deque()
_retry_after_until = 0.0


class TenraiUnavailable(Exception):
    """The lookup cannot finish within the time available for playback."""


class TenraiRateLimited(TenraiUnavailable):
    """Tenrai returned HTTP 429 for the current request."""


@dataclass(frozen=True)
class AnimeEntry:
    mal_id: int
    media_type: str
    episodes: int | None


def _request_timeout(deadline):
    """Pace requests only when Tenrai's public quota requires it."""
    now = time.monotonic()
    if now < _retry_after_until:
        raise TenraiUnavailable("Tenrai rate limit is active")
    while _request_times and _request_times[0] <= now - 60:
        _request_times.popleft()

    ready = now
    if len(_request_times) >= REQUESTS_PER_SECOND:
        ready = max(ready, _request_times[-REQUESTS_PER_SECOND] + 1)
    if len(_request_times) >= REQUESTS_PER_MINUTE:
        ready = max(ready, _request_times[0] + 60)
    if ready >= deadline:
        raise TenraiUnavailable("Tenrai lookup timed out")
    if ready > now:
        time.sleep(ready - now)
    return min(REQUEST_TIMEOUT, deadline - ready)


def _remember_rate_limit(retry_after):
    global _retry_after_until

    try:
        delay = int(retry_after)
    except ValueError:
        try:
            delay = parsedate_to_datetime(retry_after).timestamp() - time.time()
        except (ValueError, OverflowError, OSError):
            delay = 1

    _retry_after_until = max(_retry_after_until, time.monotonic() + delay)


def _get(path, deadline, params=None):
    if not _request_lock.acquire(timeout=max(0, deadline - time.monotonic())):
        raise TenraiUnavailable("Tenrai lookup timed out")
    try:
        timeout = _request_timeout(deadline)
        try:
            response = GLOBAL_SESSION.get(
                f"{TENRAI_ANIME_URL}{path}",
                params=params,
                headers={"Accept": "application/json", "Referer": None},
                timeout=timeout,
            )
        finally:
            # A slow connection can make requests arrive much closer together
            # than their start times suggest. Track when each one finished.
            _request_times.append(time.monotonic())
        if response.status_code == 429:
            _remember_rate_limit(response.headers.get("Retry-After", "1"))
            raise TenraiRateLimited("Tenrai returned HTTP 429")
    finally:
        _request_lock.release()
    response.raise_for_status()
    return response.json()


def _title_key(title):
    return "".join(
        char for char in normalize("NFKC", title).casefold() if char.isalnum()
    )


def _matches_title(anime, query_key):
    return any(
        _title_key(title) == query_key
        for title in (
            anime.get("title"),
            anime.get("title_english"),
            anime.get("title_japanese"),
            *(anime.get("title_synonyms") or []),
        )
        if title
    )


def _load_details(ids, details, get):
    first, *extra = ids
    params = {"ids": ",".join(map(str, extra))} if extra else None
    result = get(f"/{first}/full", params)
    for anime in (result["data"], *result.get("included", [])):
        details[anime["mal_id"]] = anime


def _related_entries(anime, *relations):
    return (
        entry
        for group in anime["relations"]
        if group["relation"].casefold() in relations
        for entry in group["entry"]
        if entry["type"] == "anime"
    )


def _follow(start, relation, details, get):
    chain = []
    visited = {start}
    current = start
    while True:
        related = {
            entry["mal_id"]: entry.get("media_type")
            for entry in _related_entries(details[current], relation)
        }
        # Some arcs exist in both a film and an episodic TV version.
        if set(related.values()) == {"TV", "Movie"}:
            tv_entries = {
                mal_id: kind for mal_id, kind in related.items() if kind == "TV"
            }
            if len(tv_entries) == 1:
                related = tv_entries
        if len(related) > 1 and relation == "prequel":
            raise TenraiUnavailable("Tenrai returned multiple possible prequels")
        if len(related) != 1:
            return chain

        current = next(iter(related))
        if current in visited:
            raise TenraiUnavailable("Tenrai returned a circular season relationship")
        visited.add(current)
        if current not in details:
            # Fill gaps between the TV entries already found by the title search.
            pending = (
                entry["mal_id"]
                for anime in details.values()
                for entry in _related_entries(anime, "prequel", "sequel")
                if entry["mal_id"] not in details
            )
            ids = list(dict.fromkeys([current, *pending]))[:5]
            _load_details(ids, details, get)
        chain.append(current)


@lru_cache(maxsize=256)
def _lookup_seasons(query, start_year=None):
    deadline = time.monotonic() + LOOKUP_TIMEOUT
    retried = False

    def get(path, params=None):
        nonlocal retried
        try:
            return _get(path, deadline, params)
        except TenraiRateLimited:
            now = time.monotonic()
            ready = max(now, _retry_after_until)
            if retried or ready + REQUEST_TIMEOUT > deadline:
                raise
            retried = True
            if ready > now:
                time.sleep(ready - now)
            return _get(path, deadline, params)

    result = get(
        "",
        {"q": query, "type": "tv", "limit": 5, "order_by": "popularity", "sort": "asc"},
    )
    candidates = [anime for anime in result["data"] if anime["type"] == "TV"]
    if not candidates:
        return ()

    eligible = candidates
    if start_year:
        eligible = [anime for anime in candidates if anime.get("year") == start_year]
        if not eligible:
            eligible = [anime for anime in candidates if not anime.get("year")]
        if not eligible:
            return ()

    query_key = _title_key(query)
    match = next(
        (anime for anime in eligible if _matches_title(anime, query_key)),
        eligible[0],
    )
    start = match["mal_id"]
    detail_ids = list(
        dict.fromkeys([start, *(anime["mal_id"] for anime in candidates)])
    )
    details = {}
    _load_details(detail_ids, details, get)
    # A separately listed sequel starts at its own release year on AniWorld.
    prequels = []
    if not start_year or match.get("year") != start_year:
        prequels = _follow(start, "prequel", details, get)
    sequels = _follow(start, "sequel", details, get)
    return tuple(
        AnimeEntry(mal_id, details[mal_id]["type"], details[mal_id].get("episodes"))
        for mal_id in (*reversed(prequels), start, *sequels)
    )


def _franchise(query, start_year=None):
    if not query or not query.strip():
        return ()
    query = query.strip()
    with_year = re.fullmatch(r"(.*\S)\s*\((\d{4})\)", query)
    if with_year:
        query = with_year[1]
        start_year = start_year or int(with_year[2])
    try:
        return _lookup_seasons(query, start_year)
    except (
        TenraiUnavailable,
        RequestException,
        AttributeError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        logger.debug("Could not look up MAL IDs through Tenrai for %r: %s", query, exc)
        return ()


def get_all_seasons_by_query(query="love is war", *, start_year=None):
    """Return TV season MAL IDs in franchise order, following specials between seasons."""
    return [
        entry.mal_id
        for entry in _franchise(query, start_year)
        if entry.media_type == "TV"
    ]


def get_continuous_tv_entry(query, *, start_year=None):
    """Return the TV entry of a series that uses one continuous MAL episode list."""
    entries = [
        entry for entry in _franchise(query, start_year) if entry.media_type == "TV"
    ]
    return entries[0] if len(entries) == 1 else None


def get_season_parts(query, *, start_year=None):
    """Return the TV entries and specials that can make up an AniWorld season."""
    return [
        entry
        for entry in _franchise(query, start_year)
        if entry.media_type in {"TV", "TV Special"}
    ]


def align_season_parts(query, episode_counts, *, start_year=None):
    """Align split MAL entries to AniWorld seasons by exact episode totals."""
    entries = iter(get_season_parts(query, start_year=start_year))
    entry = next(entries, None)
    for remaining in episode_counts:
        if remaining <= 0:
            return
        # A standalone special between seasons does not start an AniWorld season.
        while entry and entry.media_type != "TV":
            entry = next(entries, None)

        parts = []
        while remaining:
            if not entry or not isinstance(entry.episodes, int):
                return
            if not 0 < entry.episodes <= remaining:
                return
            parts.append(entry)
            remaining -= entry.episodes
            entry = next(entries, None)
        yield parts
