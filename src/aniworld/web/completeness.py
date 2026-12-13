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


def _match_series_url(folder_name):
    """Best aniworld.to series for a folder.

    Returns ``(series_url, matched_title, None)`` on a hit, or
    ``(None, None, reason)`` when nothing matched or the search failed. Only a
    result whose title the folder actually belongs to counts, so a vague search
    hit never pulls a wrong series into the report.
    """
    keyword = _search_keyword(folder_name)
    try:
        results = search_query(keyword)
    except Exception as exc:
        logger.info("completeness: search failed for %r: %s", keyword, exc)
        return None, None, "search-failed"

    for result in results or []:
        title = (result.get("title") or result.get("name") or "").strip()
        url = result.get("url") or ""
        if url and title and folder_matches_title(folder_name, title):
            return normalize_url(url), title, None
    return None, None, "no-match"


# ---------------------------------------------------------------------------
# Comparing online episodes against the files on disk
# ---------------------------------------------------------------------------
def _coverage(series_url, have):
    """(online episode total, list of missing episode URLs) for one series.

    ``have`` is the set of (season, episode) numbers already on disk. The
    mapping from local numbers to online episodes is left to
    ``downloaded_episode_owners`` so absolute vs seasonal numbering lines up the
    same way it does for the "already downloaded" badge and for AutoSync.
    """
    series = resolve_provider(series_url).series_cls(url=series_url)
    total = 0
    missing = []
    for season in series.seasons:
        episodes = season.episodes
        downloaded_urls = set(
            downloaded_episode_owners(episodes, have, strict=False).values()
        )
        for episode in episodes:
            total += 1
            if episode.url not in downloaded_urls:
                missing.append(episode.url)
    return total, missing


def _title_folders():
    """Every title folder on disk with a human label for where it sits."""
    separated = paths.lang_separation_enabled()
    found = []
    for root_name, _path_id, root in paths.download_roots():
        bases = (
            [(root / name, f"{root_name} / {name}") for name in paths.ALL_LANG_FOLDERS]
            if separated
            else [(root, root_name)]
        )
        for base, label in bases:
            if not base.is_dir():
                continue
            try:
                children = sorted(base.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for folder in children:
                if folder.is_dir() and not folder.name.startswith("."):
                    found.append((folder, label))
    return found


# ---------------------------------------------------------------------------
# Running a check
# ---------------------------------------------------------------------------
def _check_folder(folder, where):
    """One report row for a single title folder. Never raises."""
    row = {"folder": folder.name, "where": where, "have": 0}
    try:
        have = episode_files_in_folder(folder)
    except Exception as exc:  # pragma: no cover - disk read guard
        return {**row, "status": "error", "reason": str(exc)[:200]}
    row["have"] = len(have)

    series_url, matched_title, reason = _match_series_url(folder.name)
    if not series_url:
        return {**row, "status": reason or "no-match"}

    try:
        total, missing = _coverage(series_url, have)
    except Exception as exc:
        return {**row, "status": "error", "reason": str(exc)[:200]}

    return {
        **row,
        "series_url": series_url,
        "matched_title": matched_title,
        "online_total": total,
        "missing": len(missing),
        "missing_episodes": missing,
        "status": "complete" if not missing else "incomplete",
    }


def run_check(limit=None):
    """Walk the library once and return a report dict. Read-only, no queueing."""
    if not _run_lock.acquire(blocking=False):
        raise RuntimeError("A completeness check is already running")

    try:
        folders = _title_folders()
        if limit:
            folders = folders[:limit]

        with _state_lock:
            _state["running"] = True
            _state["progress"] = {"done": 0, "total": len(folders)}

        rows = []
        for index, (folder, where) in enumerate(folders, start=1):
            rows.append(_check_folder(folder, where))
            with _state_lock:
                _state["progress"] = {"done": index, "total": len(folders)}

        report = {
            "checked": len(rows),
            "complete": sum(1 for r in rows if r["status"] == "complete"),
            "incomplete": sum(1 for r in rows if r["status"] == "incomplete"),
            "missing_episodes": sum(r.get("missing", 0) for r in rows),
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
