import re
from functools import cached_property
from urllib.parse import urljoin

from ...config import (
    ANIWORLD_EPISODE_PATTERN,
    ANIWORLD_SEASON_PATTERN,
    aniworld_page_url,
    logger,
    normalize_aniworld_url,
)
from ..common import run_each
from ..common.http import get_html
from .episode import AniworldEpisode
from .markup import class_content, language_flags, text

# Flag images in an episode row, in the order the web UI shows the badges.
FLAG_LABELS = (
    ("german", "German Dub"),
    ("japanese-german", "German Sub"),
    ("english", "English Dub"),
    ("japanese-english", "English Sub"),
)


class AniworldSeason:
    """
    Represents a single season (or a movie collection) of an AniWorld anime series.

    Parameters:
        url:        Required. The AniWorld URL for this season, e.g.
                    https://aniworld.to/anime/stream/highschool-dxd/staffel-1
                    or
                    https://aniworld.to/anime/stream/highschool-dxd/filme
        series:     <Parent series object>

    Attributes (Example):
        series:         <AniworldSeries object>
        url:            "https://aniworld.to/anime/stream/highschool-dxd/staffel-1"
        are_movies:     false
        season_number:  1
        episode_count:  12
        episodes:       [<aniworld.models.aniworld_to.episode.AniworldEpisode object at 0x10b2023c0>, [...]]
        _html:          "<!doctype html>[...]"

    Methods:
        download()
        watch()
        syncplay()
    """

    def __init__(self, url, series=None):
        if not self.is_valid_aniworld_season_url(url):
            raise ValueError(f"Invalid AniWorld season URL: {url}")

        self.url = normalize_aniworld_url(url)

        self._series = series

        self.__are_movies = None
        self.__season_number = None
        self.__episode_count = None
        self.__episodes = None
        self.__episode_languages = None

        self.__html = None

    @staticmethod
    def is_valid_aniworld_season_url(url):
        """
        Checks if the URL is a valid AniWorld season URL.
        """

        # https://aniworld.to/anime/stream/highschool-dxd/staffel-1
        # or
        # https://aniworld.to/anime/stream/highschool-dxd/filme

        return isinstance(url, str) and bool(
            ANIWORLD_SEASON_PATTERN.fullmatch(url.strip())
        )

    @property
    def series(self):
        if self._series is None:
            series_url = self.url.rsplit("/", 1)[0]
            from .series import AniworldSeries

            self._series = AniworldSeries(series_url)
        return self._series

    @property
    def _html(self):
        if self.__html is None:
            logger.debug(f"fetching ({self.url})...")
            self.__html = get_html(aniworld_page_url(self.url))
        return self.__html

    @property
    def are_movies(self):
        if self.__are_movies is None:
            self.__are_movies = self.__check_if_are_movies()
        return self.__are_movies

    @property
    def season_number(self):
        if self.__season_number is None:
            self.__season_number = self.__extract_season_number()
        return self.__season_number

    @property
    def episodes(self):
        if self.__episodes is None:
            self.__episodes = self.__extract_episodes()
        return self.__episodes

    @property
    def episode_languages(self):
        """Language badges keyed by episode URL, read from this page's rows."""
        if self.__episode_languages is None:
            self.__episode_languages = self.__extract_episode_languages()
        return self.__episode_languages

    @property
    def episode_count(self):
        if self.__episode_count is None:
            # If episodes are already extracted, use that count
            if self.__episodes is not None:
                self.__episode_count = len(self.__episodes)
            else:
                self.__episode_count = self.__extract_episode_count()
        return self.__episode_count

    # -----------------------------
    # Extraction helpers
    # -----------------------------

    def __check_if_are_movies(self):
        """
        Check whether the current URL represents the movie collection page
        of a series on AniWorld.

        A movie collection URL follows this pattern:
            https://aniworld.to/anime/stream/<series>/filme

        Returns:
            bool: True if the URL matches the movie collection pattern,
                otherwise False.
        """
        return self.url.endswith("/filme")

    def __extract_season_number(self):
        """
        Extract the season number from the URL.

        Behavior:
        - If the series consists only of movies (no seasons), return 0.
        - If the URL contains a season indicator of the form "staffel-<number>",
        return that number.
        - If no season number can be determined, raise a ValueError.

        Returns:
            int: The extracted season number, or 0 for movie-only series.

        Raises:
            ValueError: If the URL does not contain a valid season number and the
                        series is not movie-only.
        """
        if self.are_movies:
            return 0

        match = re.fullmatch(r"staffel-(\d+)", self.url.rsplit("/", 1)[-1])
        if match:
            return int(match.group(1))

        raise ValueError(f"Could not extract season number from URL: {self.url}")

    @cached_property
    def _episode_rows(self):
        rows = {}
        for row in re.findall(r"<tr\b[^>]*>.*?</tr>", self._html, re.DOTALL):
            match = re.search(r"""window\.location\s*=\s*['"]([^'"]+)['"]""", row)
            if not match:
                continue
            absolute_url = urljoin(self.url, match[1])
            if not ANIWORLD_EPISODE_PATTERN.fullmatch(absolute_url):
                continue
            url = normalize_aniworld_url(absolute_url)
            if url.rsplit("/", 1)[0] == self.url:
                rows[url] = row
        return rows

    def __extract_episode_languages(self):
        """Read the language badges from each episode row."""
        languages = {}
        for url, row in self._episode_rows.items():
            flags = set(language_flags(row))
            languages[url] = tuple(
                label for flag, label in FLAG_LABELS if flag in flags
            )
        return languages

    def __extract_episodes(self):
        return [
            AniworldEpisode(
                url,
                series=self.series,
                season=self,
                # Empty, not None: the row is authoritative, so no episode page fetch.
                title_de=text(class_content(row, "strong", "episode-title-ger")),
                title_en=text(class_content(row, "span", "episode-title-eng")),
            )
            for url, row in self._episode_rows.items()
        ]

    def __extract_episode_count(self):
        return len(self._episode_rows)

    def download(self):
        # One failed episode must not abandon the rest of the batch.
        return run_each(self.episodes, "download")

    def watch(self):
        # One failed episode must not abandon the rest of the batch.
        return run_each(self.episodes, "watch")

    def syncplay(self):
        # One failed episode must not abandon the rest of the batch.
        return run_each(self.episodes, "syncplay")
