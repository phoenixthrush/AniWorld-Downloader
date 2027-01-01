"""Naming templates for series, movies and manga, shared by every site."""

import glob
import os
import re
import string
from pathlib import Path

from ...config import (
    MANGA_NAMING_TEMPLATE,
    MOVIE_NAMING_TEMPLATE,
    SERIES_NAMING_TEMPLATE,
)
from .common import check_downloaded, clean_title, movie_folder_enabled
from .numbering import (
    SourceConflict,
    downloaded_episode_owners,
    episode_file_matches_source,
    episode_source_conflict,
    season_episode_context,
    season_episode_numbers_enabled,
)
from .paths import resolve_download_path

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
# Without these, different movies or chapters would share one path.
_REQUIRED_PLACEHOLDERS = {"movie": "title", "manga": "number"}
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
# Stands for whatever resolution an existing file was named with
_ANY_RESOLUTION = "__ANY_RESOLUTION__"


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


def _works_on_text(spec):
    """Whether a format spec such as ":>3" can pad or cut a text value."""
    try:
        format("", spec)
    except ValueError:
        return False
    return not re.search(r"[\\/]", spec)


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
        if name is not None and (
            name not in allowed or conversion or not _works_on_text(spec)
        ):
            field = name + (f"!{conversion}" if conversion else "")
            field += f":{spec}" if spec else ""
            raise ValueError(
                f"Unsupported placeholder {{{field}}} in the {kind} naming "
                f"template {template!r}. {hint}"
            )
    required = _REQUIRED_PLACEHOLDERS.get(kind)
    if required and required not in {name for _, name, _, _ in fields}:
        raise ValueError(
            f"The {kind} naming template {template!r} must contain "
            f"{{{required}}}, otherwise different downloads share one path. {hint}"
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
    return shorten_title(text) if key in _LONG_VALUES else text


def shorten_title(text):
    """Cut a long title, so the rendered name keeps its S01E001 or year."""
    short = _fit(text, _MAX_VALUE_BYTES)
    return text if short == text else short.rstrip(" .")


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
    if not folders:
        template = re.split(r"[\\/]", template)[-1]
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
    names = [_tidy(part.format(**cleaned)) for part in folder_parts]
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


def _find_file(path):
    """`path` if that file exists, whatever resolution it was named with."""
    text = str(path)
    if _ANY_RESOLUTION not in text:
        return path if path.is_file() else None
    wanted = re.escape(text).replace(_ANY_RESOLUTION, r"(?:\d+p|unknown)")
    matches = glob.glob(glob.escape(text).replace(_ANY_RESOLUTION, "*"))
    return next((Path(m) for m in sorted(matches) if re.fullmatch(wanted, m)), None)


def reuse_existing(root, path, *old_paths, accept=None):
    """`path`, or the first old path that exists while `path` does not.

    Older versions named some downloads differently. Those files stay where
    they are instead of being downloaded again. `accept` can turn a file down.
    """
    if path.is_file():
        return path
    root = Path(root).expanduser()
    for old in old_paths:
        old = root / old
        if not old.is_relative_to(root) or ".." in old.relative_to(root).parts:
            continue
        # Only the resolution may differ, so nothing was named differently.
        same = re.escape(str(old)).replace(_ANY_RESOLUTION, r"[^/\\]*")
        if re.fullmatch(same, str(path)):
            continue
        found = _find_file(old)
        if found and (accept is None or accept(found)):
            return found
    return path


def movie_path(root, values, *, folders=True):
    """The movie template's path, or the "Title (Year)" file of older versions."""
    path = format_path(root, "movie", values, folders=folders)
    title, year = values["title"], values["year"]
    name = f"{title} ({year})" if year else title
    old = f"{name}{path.suffix}"
    return reuse_existing(root, path, f"{name}/{old}" if folders else old)


def series_path(root, values, *, file_values=None):
    """The series template's path, or the untidied file of older versions."""
    root = Path(root).expanduser()
    path = format_path(root, "series", values, file_values=file_values)
    old_values = {**values, "resolution": _ANY_RESOLUTION}
    _, old = _old_series_path(root, old_values, path.suffix, file_values=file_values)
    parts = [
        re.sub(r"\s*\[imdbid-\]\s*", "", part).strip()
        for part in old.relative_to(root).parts
    ]
    return reuse_existing(root, path, Path(*parts))


def old_template_paths(root, values, *, is_series, movie_folder=True):
    """Where older versions put MegaKino and Moflix files, movies included.

    They named both from the one template that names series today.
    """
    template = naming_template("series")
    for key in values:
        template = template.replace(f"%{key}%", f"{{{key}}}")
    values = {key: clean_title(str(value or "")) for key, value in values.items()}
    values["resolution"] = _ANY_RESOLUTION
    parts = template.split("/")
    if not is_series:
        parts = [part for part in parts[:-1] if "{season}" not in part] + parts[-1:]
        parts[-1] = parts[-1].replace("{title} S{season}E{episode}", "{title} ({year})")
        parts[-1] = parts[-1].replace("S{season}E{episode}", "")
        if not movie_folder:
            parts = parts[-1:]
    stem, extension = split_template_extension(parts[-1])
    parts[-1] = f"{stem}.{extension or 'mkv'}"
    formatted = []
    for part in parts:
        try:
            part = part.format(**values)
        except (KeyError, IndexError, ValueError):
            # A broken series template must not stop a movie.
            return []
        part = re.sub(r"\s*\[imdbid-\]\s*", " ", part)
        part = clean_title(part.replace("()", ""))
        part = re.sub(r"\s+", " ", part).strip(" .")
        if part not in {"", ".", ".."}:
            formatted.append(part)
    return [Path(root).expanduser().joinpath(*formatted)]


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
    if legacy[1] != path:
        _, old = _legacy_numbered_episode_path(
            episode, number, padding=padding, resolution=_ANY_RESOLUTION
        )
        existing = reuse_existing(episode.selected_path, path, old)
        if existing != path:
            return title_folder(episode.selected_path, existing), existing
    legacy_base = legacy[0].expanduser()
    if (
        legacy_base != base
        and legacy_base.parent == Path(episode.selected_path).expanduser()
        and legacy_base.name not in {"", ".", ".."}
        and legacy_base.is_dir()
        and not base.is_dir()
    ):
        return legacy
    return base, path


def _legacy_numbered_episode_path(
    episode, number, *, padding=3, legacy_folders=False, resolution=None
):
    values = _numbered_values(episode, number, padding)
    if resolution:
        values["resolution"] = resolution
    return _old_series_path(
        episode.selected_path,
        values,
        f".{episode._file_extension}",
        legacy_folders=legacy_folders,
    )


def _old_series_path(
    root, values, extension, *, file_values=None, legacy_folders=False
):
    """Paths as versions before the shared formatter rendered them."""
    template = naming_template("series")
    folders, _, filename = template.rpartition("/")
    for key in values:
        placeholder = f"%{key}%"
        replacement = f"{{{key}}}"
        filename = filename.replace(placeholder, replacement)
        if not legacy_folders:
            folders = folders.replace(placeholder, replacement)
    parts = folders.split("/") if "/" in template else []
    base = Path(root)
    if parts:
        base /= parts[0].format(**values)
    folder = base / parts[1].format(**values) if len(parts) > 1 else base
    filename, _ = split_template_extension(filename)
    filename = filename.format(**{**values, **(file_values or {})})
    return base, folder / f"{filename}{extension}"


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


class TemplateEpisodePaths:
    """Shared destinations for models with series templates and legacy files.

    Implement _new_episode_path and optionally _legacy_episode_paths. Path lookup
    never modifies a file. Models that require a source match supply
    _episode_source_url for the shared downloader to tag and verify.
    """

    def __init__(self, selected_path):
        self.selected_path = selected_path

    @property
    def selected_path(self):
        if self.__selected_path is None:
            self.__selected_path = str(
                resolve_download_path(self.__selected_path_param)
            )
        return self.__selected_path

    @selected_path.setter
    def selected_path(self, value):
        self.__selected_path_param = value
        self.__selected_path = None
        self._reset_episode_path()

    def _reset_episode_path(self):
        self.__episode_path = None
        self.__is_downloaded = None

    def _movie_folder(self, name):
        root = Path(self.selected_path)
        return root / name if movie_folder_enabled() else root

    @property
    def naming_kind(self):
        return "series" if self.is_series else "movie"

    def _movie_path(self, name, suffix=None):
        """The fixed "Title (Year)" file that older versions used for movies."""
        if suffix is None:
            suffix = f".{naming_extension(self.naming_kind)}"
        return self._movie_folder(name) / f"{name}{suffix}"

    def _template_values(self, title, *, year=None, season=None, episode=None):
        return {
            "title": title,
            "year": year,
            "imdbid": "",
            "season": f"{season:02d}" if season is not None else "",
            "episode": f"{episode:03d}" if episode is not None else "",
            "language": self.selected_language,
            "resolution": getattr(self, "_resolution", "unknown"),
        }

    def _template_path(self, title, **numbers):
        return format_path(
            self.selected_path,
            self.naming_kind,
            self._template_values(title, **numbers),
            folders=self.is_series or movie_folder_enabled(),
        )

    def _old_template_paths(self, title, **numbers):
        """The same file as versions with a single template named it."""
        return old_template_paths(
            self.selected_path,
            self._template_values(title, **numbers),
            is_series=self.is_series,
            movie_folder=movie_folder_enabled(),
        )

    def _legacy_episode_paths(self, suffix):
        """Older file locations in preference order, with the rendered suffix."""
        return ()

    def _can_reuse(self, path):
        # Pre-source-tag episodes can stay at the old location.
        # A different tag or a failed probe still needs review.
        source = getattr(self, "_episode_source_url", None)
        return (
            not source
            or episode_source_conflict(path, source) is not SourceConflict.UNTAGGED
        )

    @property
    def _episode_path(self):
        if self.__episode_path is None:
            path = self._new_episode_path
            if not os.path.lexists(path):
                path = reuse_existing(
                    self.selected_path,
                    path,
                    *self._legacy_episode_paths(path.suffix),
                    accept=self._can_reuse,
                )
            self.__episode_path = path
        return self.__episode_path

    @property
    def _base_folder(self):
        root = Path(self.selected_path)
        relative = self._episode_path.relative_to(root)
        return root / relative.parts[0] if len(relative.parts) > 1 else root

    @property
    def _folder_path(self):
        return self._episode_path.parent

    @property
    def _file_name(self):
        return self._episode_path.stem

    @property
    def _file_extension(self):
        return self._episode_path.suffix.lstrip(".")

    @property
    def is_downloaded(self):
        if self.__is_downloaded is None:
            self.__is_downloaded = check_downloaded(self._episode_path)
        return self.__is_downloaded
