"""Library completeness check (issue #405).

An on-demand, read-only pass over the library: for every title folder it looks
the series up on aniworld.to, compares the episodes available online against the
files already on disk, and reports what is missing.

Unlike AutoSync this is driven by the library itself, not by the newest-episodes
feed, and it never queues or downloads anything. It answers one question -- "do
I have every episode that exists online?" -- for the whole library at once.

The run happens on a background thread; poll ``state()`` for progress and the
final report.
"""

import re
import threading
import time
import unicodedata
from itertools import groupby

from ..logger import get_logger
from ..models.common.numbering import downloaded_episode_owners
from ..providers import normalize_url, resolve_provider
from ..search import query as search_query
from . import paths
from .media import episode_files_in_folder, folder_matches_title

logger = get_logger(__name__)

# Trailing decoration the naming template appends: "(2026)", "[imdbid-tt...]".
# Dropped before searching so "Naruto (2002) [imdbid-tt0409591]" searches for
# "Naruto".
_DECORATION = re.compile(r"\s*[([{].*$")
# What other tools put where a title has characters a filesystem dislikes:
# "Dagashi.Kashi", "Online_" for "Online?", "Danmachi; Is It..." for "Danmachi:".
_SEPARATORS = re.compile(r"[._;]+|\s+-\s+")

# Seconds between two requests to the site. A library-wide check otherwise
# fires a search and the season scrapes for every folder back to back, and the
# site starts refusing after a few dozen. Its search allows 30 per minute.
_REQUEST_INTERVAL = 2.1
# Pauses before retrying a search that failed. The last one outlasts the site's
# one-minute limit.
_RETRY_DELAYS = (5, 60)
# Failed searches in a row after which the site counts as unreachable.
_MAX_SEARCH_FAILURES = 3
_request_lock = threading.Lock()
_last_request = 0.0

_run_lock = threading.Lock()
_state_lock = threading.Lock()
_state = {"running": False, "report": None, "progress": None}


# ---------------------------------------------------------------------------
# Matching a folder to an online series
# ---------------------------------------------------------------------------
def _search_keyword(folder_name):
    """Turn a folder name into a search term by dropping template decoration."""
    cleaned = _DECORATION.sub("", folder_name).strip()
    return cleaned or folder_name.strip()


def _search_keywords(folder_name):
    """Search terms to try in order: as named, separators as spaces, head only."""
    base = _search_keyword(folder_name)
    spaced = " ".join(_SEPARATORS.sub(" ", base).split())
    head = re.split(r"\s+-\s+|[;:]", base, maxsplit=1)[0]
    head = " ".join(_SEPARATORS.sub(" ", head).split())
    keywords = []
    for keyword in (base, spaced, head):
        if keyword and keyword not in keywords:
            keywords.append(keyword)
    return keywords


def _loose_key(text):
    """Letters and digits only, so "Online_" and "Online?" compare equal."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", text.lower().replace("&", "and"))


def _pace():
    """Wait until the last request to the site is _REQUEST_INTERVAL ago."""
    global _last_request
    with _request_lock:
        wait = _last_request + _REQUEST_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _search(keyword):
    """search_query with pacing, retried after a pause when it fails."""
    error = None
    for delay in (0, *_RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        _pace()
        try:
            return search_query(keyword)
        except Exception as exc:
            error = exc
            logger.info("completeness: search for %r failed: %s", keyword, exc)
    raise error


def _pick(folder_name, results):
    """(title, url) of the result this folder holds, or None.

    The library's own strict match wins, the longest title if several match:
    "Shaman King (2021)" also starts with "Shaman King". Failing that, a result
    whose title equals the folder name once punctuation is ignored, and then one
    whose title contains it ("Bunny Girl Senpai" in "Rascal Does Not Dream of
    Bunny Girl Senpai"); each only when exactly one result qualifies. Rows
    that need attention name the matched title, so a wrong match shows there.
    """
    candidates = []
    for result in results or []:
        title = (result.get("title") or result.get("name") or "").strip()
        url = result.get("url") or ""
        if title and url:
            candidates.append((title, url))
    strict = [c for c in candidates if folder_matches_title(folder_name, c[0])]
    if strict:
        return max(strict, key=lambda c: len(c[0]))
    key = _loose_key(_search_keyword(folder_name))
    if len(key) < 4:
        return None
    equal = [c for c in candidates if _loose_key(c[0]) == key]
    if len(equal) == 1:
        return equal[0]
    if len(key) >= 6:
        inside = [c for c in candidates if key in _loose_key(c[0])]
        if len(inside) == 1:
            return inside[0]
    return None


def _match_series_url(folder_name):
    """Best aniworld.to series for a folder.

    Returns ``(series_url, matched_title, None)`` on a hit, or
    ``(None, None, reason)`` when nothing matched or the search failed. Tries
    the folder name as is, then with separators as spaces, then only the part
    before a subtitle, stopping at the first hit.
    """
    failed = False
    for keyword in _search_keywords(folder_name):
        try:
            results = _search(keyword)
        except Exception:
            failed = True
            continue
        hit = _pick(folder_name, results)
        if hit:
            title, url = hit
            return normalize_url(url), title, None
    return None, None, "search-failed" if failed else "no-match"


# ---------------------------------------------------------------------------
# Comparing online episodes against the files on disk
# ---------------------------------------------------------------------------
def _episode_languages(season):
    """{episode url: language labels} from a season's listing, {} when unknown."""
    try:
        return dict(getattr(season, "episode_languages", None) or {})
    except Exception:  # pragma: no cover - a provider without language badges
        return {}


def _coverage(series_url, have):
    """(online episode total, {missing episode URL: languages}) for one series.

    ``have`` is the set of (season, episode) numbers already on disk. The
    mapping from local numbers to online episodes is left to
    ``downloaded_episode_owners`` so absolute vs seasonal numbering lines up the
    same way it does for the "already downloaded" badge and for AutoSync.

    Each missing episode carries the language labels the season listing shows
    for it: an empty list means it is listed but not out yet, ``None`` that the
    provider does not say.

    Raises ``ValueError("no-episodes")`` when the page lists no seasons or a
    season lists no episodes. The site lists episodes before they air, so that
    means the page could not be read, not that nothing is missing.
    """
    _pace()
    series = resolve_provider(series_url).series_cls(url=series_url)
    total = 0
    missing = {}
    if not series.seasons:
        raise ValueError("no-episodes")
    for season in series.seasons:
        _pace()
        episodes = season.episodes
        if not episodes:
            raise ValueError("no-episodes")
        languages = _episode_languages(season)
        downloaded_urls = set(
            downloaded_episode_owners(episodes, have, strict=False).values()
        )
        for episode in episodes:
            total += 1
            if episode.url not in downloaded_urls:
                known = languages.get(episode.url) if languages else None
                missing[episode.url] = list(known) if known is not None else None
    return total, missing


def split_by_language(missing, languages):
    """Sort missing episodes by whether this copy's language is out yet.

    Returns (loadable, waiting, unreleased): loadable episodes are out in one of
    ``languages`` (or the provider does not say), waiting ones only in other
    languages so far (a dub that lags behind the subtitled release), unreleased
    ones are listed without any language yet.
    """
    if not isinstance(missing, dict):  # no languages known: everything counts
        missing = dict.fromkeys(missing)
    wanted = set(languages or ())
    loadable, waiting, unreleased = [], [], []
    for url, labels in missing.items():
        if labels is None or not wanted:
            loadable.append(url)
        elif not labels:
            unreleased.append(url)
        elif wanted & set(labels):
            loadable.append(url)
        else:
            waiting.append(url)
    return loadable, waiting, unreleased


def _folder_languages(folder):
    """Languages the copy in ``folder`` is held in, the configured one if unknown."""
    from .autosync import detect_languages
    from .settings_store import default_language

    lang_folder = folder.parent.name if paths.lang_separation_enabled() else None
    try:
        found = detect_languages(folder, lang_folder)
    except Exception:  # pragma: no cover - a probe must not break the check
        found = set()
    return found or {default_language()}


def _title_folders():
    """Every title folder on disk with a human label for where it sits."""
    from .autosync import _library_folders

    found = []
    for _base, entries in groupby(_library_folders(), key=lambda e: e[0].parent):
        for folder, _path_id, lang_folder, root_name in sorted(
            entries, key=lambda e: e[0].name.lower()
        ):
            label = f"{root_name} / {lang_folder}" if lang_folder else root_name
            found.append((folder, label))
    return found


# ---------------------------------------------------------------------------
# Running a check
# ---------------------------------------------------------------------------
def _check_folder(folder, where):
    """One report row for a single title folder, None to leave it out. Never raises."""
    row = {"folder": folder.name, "where": where, "have": 0}
    try:
        have = episode_files_in_folder(folder)
    except Exception as exc:  # pragma: no cover - disk read guard
        return {**row, "status": "error", "reason": str(exc)[:200]}
    row["have"] = len(have)
    if not have:
        return None  # no episode files: not a title folder (or nothing to compare)

    series_url, matched_title, reason = _match_series_url(folder.name)
    if not series_url:
        return {**row, "status": reason or "no-match"}
    row.update(series_url=series_url, matched_title=matched_title)

    try:
        total, by_url = _coverage(series_url, have)
    except Exception as exc:
        return {**row, "status": "error", "reason": str(exc)[:200]}

    # An episode that is not out in this copy's language yet (a dub lagging
    # behind the subtitled release, or not aired at all) is not missing:
    # queueing it would only fail.
    languages = _folder_languages(folder) if by_url else set()
    missing, waiting, unreleased = split_by_language(by_url, languages)
    return {
        **row,
        "online_total": total,
        "languages": sorted(languages),
        "missing": len(missing),
        "missing_episodes": missing,
        "waiting": len(waiting),
        "unreleased": len(unreleased),
        "status": "complete" if not missing else "incomplete",
    }


def run_check():
    """Walk the library once and return a report dict. Read-only, no queueing."""
    if not _run_lock.acquire(blocking=False):
        raise RuntimeError("A completeness check is already running")

    try:
        folders = _title_folders()

        with _state_lock:
            _state["running"] = True
            _state["progress"] = {"done": 0, "total": len(folders)}

        rows = []
        failures = 0
        for index, (folder, where) in enumerate(folders, start=1):
            row = _check_folder(folder, where)
            if row is not None:
                rows.append(row)
                failed = row["status"] == "search-failed"
                failures = failures + 1 if failed else 0
            with _state_lock:
                _state["progress"] = {"done": index, "total": len(folders)}
            if failures == _MAX_SEARCH_FAILURES:
                break

        report = {
            "stopped": failures == _MAX_SEARCH_FAILURES,
            "checked": len(rows),
            "complete": sum(1 for r in rows if r["status"] == "complete"),
            "incomplete": sum(1 for r in rows if r["status"] == "incomplete"),
            "missing_episodes": sum(r.get("missing", 0) for r in rows),
            "waiting_episodes": sum(r.get("waiting", 0) for r in rows),
            "unmatched": sum(
                1 for r in rows if r["status"] in ("no-match", "search-failed")
            ),
            "results": rows,
        }
        with _state_lock:
            _state["report"] = report
            _state["running"] = False
        logger.info(
            "Completeness check: %d checked, %d incomplete, %d missing episode(s)",
            report["checked"],
            report["incomplete"],
            report["missing_episodes"],
        )
        return report
    finally:
        with _state_lock:
            _state["running"] = False
        _run_lock.release()


def mark_started():
    """Flag a run as started before its thread does, so the first status poll
    right after the request does not see the previous report as the result."""
    with _state_lock:
        _state["running"] = True
        _state["progress"] = {"done": 0, "total": 0}


def is_running():
    with _state_lock:
        return _state["running"]


def state():
    """Current running flag, progress and the last finished report."""
    with _state_lock:
        return {
            "running": _state["running"],
            "progress": _state["progress"],
            "report": _state["report"],
        }
