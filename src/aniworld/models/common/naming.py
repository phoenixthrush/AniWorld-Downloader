"""Template paths for movie and series models."""

import os
import re
from pathlib import Path

from ...config import NAMING_TEMPLATE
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


def unquote_template(template):
    if len(template) >= 2 and template[0] in "\"'" and template[-1] == template[0]:
        return template[1:-1]
    return template


def naming_template():
    return unquote_template(os.getenv("ANIWORLD_NAMING_TEMPLATE", NAMING_TEMPLATE))


def split_template_extension(template):
    stem, dot, extension = template.rpartition(".")
    if dot and "/" not in extension and stem.rpartition("/")[2]:
        return stem, extension.strip()
    return template, ""


def naming_extension():
    return split_template_extension(naming_template())[1] or "mkv"


def numbered_episode_path(episode, number, *, padding=3, legacy_folders=False):
    """Render the existing AniWorld/SerienStream template with one episode number."""
    template = naming_template()
    values = {
        "title": episode.series.title_cleaned,
        "year": episode.series.release_year,
        "imdbid": episode.series.imdb,
        "season": f"{episode.season.season_number:02d}",
        "episode": f"{number:0{padding}d}",
        "language": episode.selected_language,
        "resolution": getattr(episode, "_resolution", "unknown"),
    }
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
    template = naming_template()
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


def template_path(root, template, values, *, is_series, movie_folder=True):
    """Format all path components, keeping metadata inside each component."""
    template = unquote_template(template)
    for key in values:
        template = template.replace(f"%{key}%", f"{{{key}}}")
    values = {key: clean_title(str(value or "")) for key, value in values.items()}
    parts = template.split("/")
    if not is_series:
        parts = [part for part in parts[:-1] if "{season}" not in part] + parts[-1:]
        parts[-1] = parts[-1].replace("{title} S{season}E{episode}", "{title} ({year})")
        parts[-1] = parts[-1].replace("S{season}E{episode}", "")
        if not movie_folder:
            parts = parts[-1:]
    stem, extension = split_template_extension(parts[-1])
    if extension:
        parts[-1] = f"{stem}.{extension}"
    formatted = []
    for part in parts:
        part = part.format(**values)
        part = re.sub(r"\s*\[imdbid-\]\s*", " ", part)
        part = part.replace("()", "")
        part = clean_title(part)
        part = re.sub(r"\s+", " ", part).strip(" .")
        if part in {"", ".", ".."}:
            continue
        formatted.append(part)
    if not formatted:
        raise ValueError("Naming template does not produce a filename")
    path = Path(root).expanduser().joinpath(*formatted)
    return path if extension else Path(f"{path}.mkv")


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

    def _movie_path(self, name, suffix=None):
        if suffix is None:
            suffix = f".{naming_extension()}"
        return self._movie_folder(name) / f"{name}{suffix}"

    def _template_path(self, title, *, year=None, season=None, episode=None):
        return template_path(
            self.selected_path,
            naming_template(),
            {
                "title": title,
                "year": year,
                "imdbid": "",
                "season": f"{season:02d}" if season is not None else "",
                "episode": f"{episode:03d}" if episode is not None else "",
                "language": self.selected_language,
                "resolution": getattr(self, "_resolution", "unknown"),
            },
            is_series=self.is_series,
            movie_folder=movie_folder_enabled(),
        )

    def _legacy_episode_paths(self, suffix):
        """Older file locations in preference order, with the rendered suffix."""
        return ()

    @property
    def _episode_path(self):
        if self.__episode_path is None:
            path = self._new_episode_path
            if not os.path.lexists(path):
                for candidate in self._legacy_episode_paths(path.suffix):
                    if not candidate.exists():
                        continue
                    # Pre-source-tag episodes can stay at the old location.
                    # A different tag or a failed probe still needs review.
                    source = getattr(self, "_episode_source_url", None)
                    if (
                        source
                        and episode_source_conflict(candidate, source)
                        is SourceConflict.UNTAGGED
                    ):
                        continue
                    path = candidate
                    break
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
