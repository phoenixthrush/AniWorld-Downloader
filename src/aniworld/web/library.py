"""Library browsing.

Everything is loaded on demand: listing the locations only checks that the
directories exist, opening a location lists its folder names, and only opening
a single title walks that one folder. Nothing ever scans the whole tree.
"""

import hashlib
import os
import shutil

from ..logger import get_logger
from . import db, paths
from .media import EPISODE_RE, is_partial_download

logger = get_logger(__name__)

VIDEO_EXTENSIONS = {
    ".mkv",
    ".mp4",
    ".avi",
    ".webm",
    ".flv",
    ".mov",
    ".wmv",
    ".m4v",
    ".ts",
}


class LibraryError(ValueError):
    """Raised for an invalid library request."""


def _resolve_base(custom_path_id, lang_folder):
    """Turn the request parameters into a directory, rejecting anything unknown."""
    if custom_path_id:
        base = paths.custom_path_base(custom_path_id)
        if base is None:
            raise LibraryError("Custom path not found")
    else:
        base = paths.default_download_path()

    if lang_folder:
        if lang_folder not in paths.ALL_LANG_FOLDERS:
            raise LibraryError("Invalid language folder")
        base = base / lang_folder
    return base


def list_locations():
    """Browsable roots, one entry per (download path x language folder)."""
    separated = paths.lang_separation_enabled()
    locations = []

    for label, path_id, root in paths.download_roots():
        if not separated:
            locations.append(
                {
                    "label": label,
                    "custom_path_id": path_id,
                    "lang_folder": None,
                    "path": str(root),
                    "exists": root.is_dir(),
                }
            )
            continue

        for folder in paths.ALL_LANG_FOLDERS:
            base = root / folder
            if not base.is_dir():
                continue
            locations.append(
                {
                    "label": label,
                    "custom_path_id": path_id,
                    "lang_folder": folder,
                    "path": str(base),
                    "exists": True,
                }
            )

    return {"lang_separation": separated, "locations": locations}


def list_titles(custom_path_id=None, lang_folder=None):
    """Folder names inside one location. A single iterdir, no recursion."""
    base = _resolve_base(custom_path_id, lang_folder)
    if not base.is_dir():
        return []

    skip = set(paths.ALL_LANG_FOLDERS) if not lang_folder else set()
    try:
        entries = list(base.iterdir())
    except OSError as exc:
        logger.warning("Could not read %s: %s", base, exc)
        return []

    titles = [
        entry.name
        for entry in entries
        if entry.is_dir() and entry.name not in skip and not entry.name.startswith(".")
    ]
    titles.sort(key=str.lower)
    return titles


def _movie_files(target):
    """Video files with no SxxExx pattern, e.g. a standalone film. Stable order.

    Temporary download and remux outputs are hidden until they are moved
    to their final filenames.
    """
    files = [
        f
        for f in target.rglob("*")
        if f.is_file()
        and not is_partial_download(f)
        and f.suffix.lower() in VIDEO_EXTENSIONS
        and not EPISODE_RE.search(f.name)
    ]
    files.sort(key=lambda f: f.name.lower())
    return files


def _movie_id(target, file, stat):
    """Keep the selection stable across reordering but reject a replacement file."""
    identity = (
        f"{file.relative_to(target)}\0{stat.st_dev}:{stat.st_ino}:"
        f"{stat.st_ctime_ns}:{stat.st_mtime_ns}:{stat.st_size}"
    )
    return hashlib.sha256(os.fsencode(identity)).hexdigest()


def classify_title(target):
    """Whether a title folder has numbered seasons, movie files, or both.

    A folder-scoped walk (only this title, never the whole tree), used to
    sort a title into the "series" and/or "movies" groups in the library
    view. In-progress (.temp_) files count too: they already carry the
    SxxExx marker, or lack of it, in their filename, so classification does
    not have to wait for the download to finish.
    """
    has_series = False
    has_movies = False
    for file in target.rglob("*"):
        if not file.is_file():
            continue
        if EPISODE_RE.search(file.name):
            has_series = True
        elif file.suffix.lower() in VIDEO_EXTENSIONS:
            has_movies = True
    return has_series, has_movies


def read_title(folder, custom_path_id=None, lang_folder=None):
    """Seasons and episode files of one title. Only this folder is walked.

    Files without a SxxExx marker are not skipped outright: if they are a
    video file they are almost always a movie rather than a missing episode,
    so they are grouped under a synthetic "movie" season instead of vanishing
    from the listing.
    """
    base = _resolve_base(custom_path_id, lang_folder)
    target = _safe_child(base, folder)
    if target is None or not target.is_dir():
        raise LibraryError("Title not found")

    seasons = {}
    total_size = 0
    total_episodes = 0

    for file in target.rglob("*"):
        if not file.is_file() or is_partial_download(file):
            continue
        match = EPISODE_RE.search(file.name)
        if not match:
            continue

        season = str(int(match.group(1)))
        episode = int(match.group(2))
        try:
            size = file.stat().st_size
        except OSError:
            size = 0
        is_video = file.suffix.lower() in VIDEO_EXTENSIONS

        entries = seasons.setdefault(season, [])
        if any(e["episode"] == episode and e["file"] == file.name for e in entries):
            continue
        entries.append(
            {
                "episode": episode,
                "file": file.name,
                "size": size,
                "is_video": is_video,
            }
        )
        total_size += size
        if is_video:
            total_episodes += 1

    for entries in seasons.values():
        entries.sort(key=lambda e: e["episode"])

    movies = []
    for file in _movie_files(target):
        try:
            stat = file.stat()
        except OSError:
            continue
        movies.append(
            {
                "episode": len(movies) + 1,
                "file": file.name,
                "movie_path": file.relative_to(target).as_posix(),
                "movie_id": _movie_id(target, file, stat),
                "size": stat.st_size,
                "is_video": True,
            }
        )
        total_size += stat.st_size
        total_episodes += 1
    if movies:
        seasons["movie"] = movies

    return {
        "folder": folder,
        "seasons": seasons,
        "total_episodes": total_episodes,
        "total_size": total_size,
    }


def _safe_child(base, folder):
    """Return a child within `base`, excluding the base itself."""
    name = str(folder or "")
    if not name or "/" in name or "\\" in name or "\x00" in name or ".." in name:
        return None
    child = base / name
    try:
        resolved_base = base.resolve()
        resolved_child = child.resolve()
        if resolved_child == resolved_base:
            return None
        resolved_child.relative_to(resolved_base)
    except (ValueError, OSError):
        return None
    return child


def _is_language_folder(base, target):
    """Recognize a reserved language directory and any alias to it."""
    if target.name in paths.ALL_LANG_FOLDERS:
        return True
    for folder in paths.ALL_LANG_FOLDERS:
        try:
            if target.samefile(base / folder):
                return True
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise LibraryError("Could not verify the folder to delete") from exc
    return False


def delete(
    folder,
    season=None,
    episode=None,
    custom_path_id=None,
    lang_folder=None,
    movie_id=None,
):
    """Delete a whole title, one season, a single episode, or one movie file."""
    if movie_id is not None and season != "movie":
        raise LibraryError("movie_id requires the movie season")

    base = _resolve_base(custom_path_id, lang_folder)
    target = _safe_child(base, folder)
    if target is None or (not lang_folder and _is_language_folder(base, target)):
        raise LibraryError("Invalid folder name")
    if not target.is_dir():
        raise LibraryError("Nothing found to delete")

    if season is None:
        try:
            shutil.rmtree(target)
        except OSError as exc:
            logger.warning("Could not delete %s: %s", target, exc)
            raise LibraryError("Could not delete the folder") from exc
        return 1

    if season == "movie":
        if episode is not None and not movie_id:
            raise LibraryError("Reload the library to get a movie_id for this movie.")
        deleted = 0
        for file in _movie_files(target):
            try:
                if (
                    movie_id is not None
                    and _movie_id(target, file, file.stat()) != movie_id
                ):
                    continue
                file.unlink()
                deleted += 1
                if movie_id is not None:
                    break
            except OSError:
                pass
        if deleted == 0:
            if movie_id is not None:
                raise LibraryError(
                    "Could not delete the selected movie. It may have changed."
                )
            raise LibraryError("Nothing found to delete")
        _prune_empty(target)
        return deleted

    deleted = 0
    for file in list(target.rglob("*")):
        match = EPISODE_RE.search(file.name)
        if (
            file.is_file()
            and match
            and int(match.group(1)) == int(season)
            and (episode is None or int(match.group(2)) == int(episode))
        ):
            try:
                file.unlink()
                deleted += 1
            except OSError:
                pass

    _prune_empty(target)
    if deleted == 0:
        raise LibraryError("Nothing found to delete")
    return deleted


def _prune_empty(root):
    """Remove directories left empty after a delete, deepest first."""
    for path in sorted(root.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
    try:
        root.rmdir()
    except OSError:
        pass


def list_titles_with_meta(custom_path_id=None, lang_folder=None):
    """Titles plus which of "series"/"movies" each one belongs to.

    A title can be both (e.g. a series with a bonus film in the same
    folder), so this is a list of categories per title, not a single value.
    """
    base = _resolve_base(custom_path_id, lang_folder)
    titles = list_titles(custom_path_id, lang_folder)

    result = []
    for folder in titles:
        target = _safe_child(base, folder)
        has_series, has_movies = classify_title(target) if target else (True, False)
        categories = [
            c for c, flag in (("series", has_series), ("movies", has_movies)) if flag
        ]
        if not categories:
            categories = ["series"]
        result.append({"folder": folder, "categories": categories})
    return result


def custom_path_labels():
    return {entry["id"]: entry["name"] for entry in db.get_custom_paths()}
