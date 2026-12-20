"""Naming templates for series, movies and manga, shared by every site."""

import os
import re
import string
from pathlib import Path

from ...config import (
    MANGA_NAMING_TEMPLATE,
    MOVIE_NAMING_TEMPLATE,
    SERIES_NAMING_TEMPLATE,
)
from .common import clean_title
from .numbering import (
    downloaded_episode_owners,
    episode_file_matches_source,
    season_episode_context,
    season_episode_numbers_enabled,
)

NAMING_TEMPLATES = {
    "series": ("ANIWORLD_SERIES_NAMING_TEMPLATE", SERIES_NAMING_TEMPLATE),
    "movie": ("ANIWORLD_MOVIE_NAMING_TEMPLATE", MOVIE_NAMING_TEMPLATE),
    "manga": ("ANIWORLD_MANGA_NAMING_TEMPLATE", MANGA_NAMING_TEMPLATE),
}
NAMING_PLACEHOLDERS = {
    "series": (
        "title",
        "year",
        "imdbid",
        "season",
        "episode",
        "language",
        "resolution",
    ),
    "movie": ("title", "year", "imdbid", "language", "resolution"),
    "manga": ("title", "year", "type", "number", "name", "language"),
}
VIDEO_EXTENSIONS = ("mkv", "mp4")
# Older setups only had one template; it still names series.
LEGACY_NAMING_TEMPLATE_ENV = "ANIWORLD_NAMING_TEMPLATE"

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_YEAR = re.compile(r"\d{4}")
# "()", "[]", "{}" and id tags such as "[imdbid-]" left by an empty value
_EMPTY_GROUP = re.compile(
    r"[(\[{]\s*(?:(?:imdb|tmdb|tvdb)(?:id)?-)?\s*[)\]}]", re.IGNORECASE
)
_DANGLING_START = re.compile(r"^(?:\s*[-–—]\s+)+")
_DANGLING_END = re.compile(r"(?:\s+[-–—])+\s*$")
_REPEATED_DASH = re.compile(r"\s+[-–—](?:\s+[-–—])+\s+")
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{n}" for n in range(1, 10)),
    *(f"LPT{n}" for n in range(1, 10)),
}
# File systems allow 255 bytes per name; leave room for temporary suffixes.
_MAX_NAME_BYTES = 200
_MAX_VALUE_BYTES = 120
_LONG_VALUES = ("title", "name")


def naming_kind(item):
    """Which template names this item: "series" unless the model says otherwise."""
    return getattr(item, "naming_kind", "series")


def unquote_template(template):
    if len(template) >= 2 and template[0] in "\"'" and template[-1] == template[0]:
        return template[1:-1]
    return template


def configured_naming_template(kind):
    """The template as set in the environment, quotes included, or ""."""
    template = os.getenv(NAMING_TEMPLATES[kind][0], "").strip()
    if not template and kind == "series":
        template = os.getenv(LEGACY_NAMING_TEMPLATE_ENV, "").strip()
    return template


def naming_template(kind):
    """The configured template for one media type, or its default."""
    return (
        unquote_template(configured_naming_template(kind)) or NAMING_TEMPLATES[kind][1]
    )


def split_template_extension(template):
    stem, dot, extension = template.rpartition(".")
    if dot and "/" not in extension and stem.rpartition("/")[2]:
        return stem, extension.strip()
    return template, ""


def _with_braces(template, kind):
    for key in NAMING_PLACEHOLDERS[kind]:
        template = template.replace(f"%{key}%", f"{{{key}}}")
    return template


def validate_naming_template(kind, template):
    """Reject placeholders a site cannot fill, before any path is built."""
    allowed = NAMING_PLACEHOLDERS[kind]
    hint = (
        f"Allowed placeholders: {', '.join('{' + key + '}' for key in allowed)}. "
        "Write {{ and }} for literal braces."
    )
    try:
        fields = list(string.Formatter().parse(_with_braces(template, kind)))
    except ValueError as error:
        raise ValueError(
            f"Invalid {kind} naming template {template!r}: {error}. {hint}"
        ) from None
    for _, name, spec, conversion in fields:
        if name is not None and (name not in allowed or spec or conversion):
            field = name + (f"!{conversion}" if conversion else "")
            field += f":{spec}" if spec else ""
            raise ValueError(
                f"Unsupported placeholder {{{field}}} in the {kind} naming "
                f"template {template!r}. {hint}"
            )


def _split_extension(file_part, kind):
    if kind == "manga":
        return file_part, ""
    stem, dot, suffix = file_part.rpartition(".")
    if dot and suffix.lower() in VIDEO_EXTENSIONS:
        return stem, f".{suffix}"
    return file_part, ".mkv"


def naming_extension(kind):
    """The video container the template asks for, "mkv" or "mp4" as written."""
    file_part = re.split(r"[\\/]", naming_template(kind))[-1]
    return _split_extension(file_part, kind)[1].lstrip(".")


def _clean_value(key, value):
    text = "" if value is None else str(value)
    if key == "year":
        # AniWorld reports ranges like "2018-2023"; media servers want one year.
        match = _YEAR.search(text)
        text = match.group(0) if match else ""
    text = _CONTROL_CHARS.sub("", clean_title(text))
    # Cut long titles here, so the rendered name keeps its S01E001 or year.
    return _fit(text, _MAX_VALUE_BYTES).rstrip(" .") if key in _LONG_VALUES else text


def _fit(name, limit):
    data = name.encode("utf-8")
    if len(data) <= limit:
        return name
    return data[:limit].decode("utf-8", "ignore")


def _tidy(part, limit=_MAX_NAME_BYTES):
    part = _EMPTY_GROUP.sub("", part)
    part = _REPEATED_DASH.sub(" - ", part)
    part = re.sub(r"\s+", " ", part)
    part = _DANGLING_START.sub("", part)
    part = _DANGLING_END.sub("", part)
    # Windows drops trailing dots and spaces, which would break existence checks.
    part = _fit(part.strip(), limit).rstrip(" .")
    head, dot, rest = part.partition(".")
    if head.strip().upper() in _RESERVED_NAMES:
        part = f"{head.rstrip()}_{dot}{rest}" if dot else f"{part}_"
    return part


def format_path(root, kind, values, *, file_values=None, folders=True):
    """Build one download path from the template of `kind`.

    Each value is cleaned before it is placed, so metadata never adds path
    separators, and empty values leave no "()" or dangling " - " behind.
    `file_values` overrides values for the file name only, e.g. a video title
    inside a franchise folder. `folders=False` keeps only the file name.
    """
    template = naming_template(kind)
    validate_naming_template(kind, template)
    *folder_parts, file_part = re.split(r"[\\/]", _with_braces(template, kind))
    file_part, extension = _split_extension(file_part, kind)
    cleaned = {
        key: _clean_value(key, values.get(key)) for key in NAMING_PLACEHOLDERS[kind]
    }
    file_cleaned = {
        **cleaned,
        **{key: _clean_value(key, value) for key, value in (file_values or {}).items()},
    }
    names = [_tidy(part.format(**cleaned)) for part in folder_parts] if folders else []
    names = [name for name in names if name not in {"", ".", ".."}]
    stem = _tidy(file_part.format(**file_cleaned), _MAX_NAME_BYTES - len(extension))
    if stem in {"", ".", ".."}:
        raise ValueError(f"The {kind} naming template {template!r} gives no file name")
    return Path(root).expanduser().joinpath(*names, f"{stem}{extension}")


def title_folder(root, path):
    """The folder directly below `root` that holds `path`, or `root` itself."""
    root = Path(root).expanduser()
    parts = Path(path).relative_to(root).parts
    return root / parts[0] if len(parts) > 1 else root


def _numbered_values(episode, number, padding):
    return {
        "title": episode.series.title_cleaned,
        "year": episode.series.release_year,
        "imdbid": episode.series.imdb,
        "season": f"{episode.season.season_number:02d}",
        "episode": f"{number:0{padding}d}",
        "language": episode.selected_language,
        "resolution": getattr(episode, "_resolution", "unknown"),
    }


def numbered_episode_path(episode, number, *, padding=3, legacy_folders=False):
    """Render the series template for one AniWorld/SerienStream episode number.

    A series already on disk under the paths older versions rendered keeps
    using them, so new episodes join the existing folder instead of a second one.
    """
    path = format_path(
        episode.selected_path, "series", _numbered_values(episode, number, padding)
    )
    legacy = _legacy_numbered_episode_path(
        episode, number, padding=padding, legacy_folders=legacy_folders
    )
    if legacy_folders:
        return legacy
    base = title_folder(episode.selected_path, path)
    legacy_base = legacy[0].expanduser()
    if (
        legacy_base != base
        and legacy_base.parent == Path(episode.selected_path).expanduser()
        and legacy_base.name not in {"", ".", ".."}
        and legacy_base.is_dir()
        and not base.is_dir()
    ):
        return legacy
    if (
        legacy_base == base
        and legacy[1] != path
        and legacy[1].is_file()
        and not path.is_file()
    ):
        return legacy
    return base, path


def _legacy_numbered_episode_path(episode, number, *, padding=3, legacy_folders=False):
    """Paths as versions before the shared formatter rendered them."""
    template = naming_template("series")
    values = _numbered_values(episode, number, padding)
    folders, _, filename = template.rpartition("/")
    for key in values:
        placeholder = f"%{key}%"
        replacement = f"{{{key}}}"
        filename = filename.replace(placeholder, replacement)
        if not legacy_folders:
            folders = folders.replace(placeholder, replacement)
    parts = folders.split("/") if "/" in template else []
    base = Path(episode.selected_path)
    if parts:
        base /= parts[0].format(**values)
    folder = base / parts[1].format(**values) if len(parts) > 1 else base
    filename, _ = split_template_extension(filename)
    return base, folder / f"{filename.format(**values)}.{episode._file_extension}"


def legacy_numbered_episode_paths(episode):
    """Yield the paths rendered before percent placeholders worked in folders."""
    template = naming_template("series")
    if "%" not in template.rpartition("/")[0]:
        return
    for number in dict.fromkeys(
        (episode.episode_number, episode.season_episode_number)
    ):
        for padding in (3, 2):
            legacy = numbered_episode_path(
                episode, number, padding=padding, legacy_folders=True
            )
            if legacy != numbered_episode_path(episode, number, padding=padding):
                yield legacy


def existing_numbered_episode_path(episode):
    """Keep using existing downloads at their seasonal or legacy template paths."""
    seasonal = episode.season_episode_number
    preferred = seasonal if season_episode_numbers_enabled() else episode.episode_number
    base, path = numbered_episode_path(episode, preferred)
    candidates = [
        (number, *numbered_episode_path(episode, number, padding=padding))
        for number in dict.fromkeys((episode.episode_number, seasonal))
        for padding in (3, 2)
    ]
    existing = [entry for entry in candidates if entry[2].is_file()]
    if existing:
        episodes = season_episode_context(episode)
        numbers = {
            number
            for entry in episodes
            for number in (entry.episode_number, entry.season_episode_number)
        }
        have = {}
        for number in numbers:
            files = {
                numbered_episode_path(episode, number, padding=padding)[1]
                for padding in (3, 2)
            }
            have[episode.season.season_number, number] = [
                file for file in files if file.is_file()
            ]
        owners = downloaded_episode_owners(episodes, have)
        for _, candidate_base, candidate in existing:
            if owners.get(candidate) == episode.url:
                return candidate_base, candidate
    # Literal folders could be shared across series, so numbering alone is unsafe.
    for candidate_base, candidate in legacy_numbered_episode_paths(episode):
        if candidate.is_file() and episode_file_matches_source(candidate, episode.url):
            return candidate_base, candidate
    if any(number == preferred for number, _, _ in existing):
        raise ValueError(
            f"Episode path belongs to a different episode or could not be verified: {path}"
        )
    return base, path
