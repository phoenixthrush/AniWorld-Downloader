import re
from functools import cached_property
from itertools import pairwise
from urllib.parse import urljoin

from ...config import (
    ANIWORLD_SERIES_PATTERN,
    aniworld_page_url,
    logger,
    normalize_aniworld_url,
)
from ..common import clean_title
from ..common.http import get_html
from .markup import attributes, class_content, text
from .season import AniworldSeason


class AniworldSeries:
    """
    Represents an anime series on AniWorld.

    Parameters:
        url:    Required. Must be a valid AniWorld series URL,
                e.g. https://aniworld.to/anime/highschool-dxd

    Attributes (Example):
        url:            "https://aniworld.to/anime/stream/highschool-dxd"
        title:          "Highschool DxD"
        title_cleaned:  "Highschool DxD"
        description:    "Oberschüler Issei Hyodo findet einfach keine Freundin [...]"
        genres:         ["Actionkomödie", "Action", "Ecchi", "Harem", "Komödie", "Romanze"]
        release_year:   "2012-2018"
        poster_url:     "https://aniworld.to/public/img/cover/highschool-dxd-stream-cover-iepoc76t56fF6faMuE6yOo3f4RrvQW3a_220x330.jpg"
        directors:      ["Tetsuya Yanagisawa"]
        actors:         ["Yūki Kaji", "Ayana Taketatsu", "Shizuka Itō", "Yoko Hikasa", "Azumi Asakura", "Fumihiko Tachiki", "Saori Seto", "Risa Taneda"]
        producer:       "TNK"
        country:        "Japan"
        age_rating:     "16"
        rating:         "94%"
        imdb:           "tt2230051"
        mal_id:         [11617, 15451, 24703, 34281]
        has_movies:     true
        seasons:        [<aniworld.models.aniworld_to.season.AniworldSeason object at 0x10afe5fd0>, [...]]
        season_count:   4
        _html:          "<!doctype html>[...]"

    Methods:
        download()
        watch()
        syncplay()
    """

    def __init__(self, url: str):
        if not self.is_valid_aniworld_series_url(url):
            raise ValueError(f"Invalid AniWorld series URL: {url}")

        self.url = normalize_aniworld_url(url)

        # Extracted from self.html
        self.__title = None
        self.__title_cleaned = None
        self.__description = None
        self.__genres = None
        self.__release_year = None
        self.__poster_url = None
        self.__directors = None
        self.__actors = None
        self.__producer = None
        self.__country = None
        self.__age_rating = None
        self.__rating = None
        self.__imdb = None

        self.__mal_id = None
        self._mal_tv_counts_before_special = {}

        self.__has_movies = None

        self.__seasons = None
        self.__season_count = None

        self.__html = None

        logger.debug(f"Initialized {self.url}")

    # -----------------------------
    # STATIC METHODS
    # -----------------------------

    @staticmethod
    def is_valid_aniworld_series_url(url):
        """Checks if the URL is a valid AniWorld series URL."""

        return isinstance(url, str) and bool(
            ANIWORLD_SERIES_PATTERN.fullmatch(url.strip())
        )

    # -----------------------------
    # PUBLIC PROPERTIES (lazy load)
    # -----------------------------

    @property
    def _html(self):
        if self.__html is None:
            logger.debug(f"fetching ({self.url})...")
            self.__html = get_html(aniworld_page_url(self.url))
        return self.__html

    @property
    def title(self):
        if self.__title is None:
            self.__title = self.__extract_title()
        return self.__title

    @property
    def title_cleaned(self):
        if self.__title_cleaned is None:
            self.__title_cleaned = clean_title(self.title)
        return self.__title_cleaned

    @property
    def description(self):
        if self.__description is None:
            self.__description = self.__extract_description()
        return self.__description

    @property
    def genres(self):
        if self.__genres is None:
            self.__genres = self.__extract_genres()
        return self.__genres

    @property
    def release_year(self):
        if self.__release_year is None:
            self.__release_year = self.__extract_release_year()
        return self.__release_year

    @property
    def poster_url(self):
        if self.__poster_url is None:
            self.__poster_url = self.__extract_poster_url()
        return self.__poster_url

    @property
    def directors(self):
        if self.__directors is None:
            self.__directors = self.__extract_directors()
        return self.__directors

    @property
    def actors(self):
        if self.__actors is None:
            self.__actors = self.__extract_actors()
        return self.__actors

    @property
    def producer(self):
        if self.__producer is None:
            self.__producer = self.__extract_producer()
        return self.__producer

    @property
    def country(self):
        if self.__country is None:
            self.__country = self.__extract_country()
        return self.__country

    @property
    def age_rating(self):
        if self.__age_rating is None:
            self.__age_rating = self.__extract_age_rating()
        return self.__age_rating

    @property
    def rating(self):
        if self.__rating is None:
            self.__rating = self.__extract_rating()
        return self.__rating

    @property
    def imdb(self):
        if self.__imdb is None:
            self.__imdb = self.__extract_imdb()
        return self.__imdb

    @property
    def mal_id(self):
        if not self.__mal_id:
            self.__mal_id = self.__extract_mal_id()
        return self.__mal_id

    @property
    def has_movies(self):
        if self.__has_movies is None:
            self.__has_movies = self.__extract_movies()
        return self.__has_movies

    @property
    def seasons(self):
        if self.__seasons is None:
            self.__seasons = self.__extract_seasons()
        return self.__seasons

    @property
    def season_count(self):
        if self.__season_count is None:
            self.__season_count = self.__extract_season_count()
        return self.__season_count

    # -----------------------------
    # PRIVATE EXTRACTION FUNCTIONS
    # -----------------------------

    def __extract_mal_id(self):
        from ...aniskip.tenrai import get_season_parts

        parts = get_season_parts(self.title, start_year=self._mal_start_year)
        self._mal_tv_counts_before_special = {
            part.mal_id: part.episodes
            for part, following in pairwise(parts)
            if part.media_type == "TV" and following.media_type == "TV Special"
        }
        return [part.mal_id for part in parts if part.media_type == "TV"]

    @cached_property
    def _mal_start_year(self):
        year = re.match(r"\d{4}", self.release_year or "")
        return int(year[0]) if year else None

    @cached_property
    def _mal_continuous_entry(self):
        from ...aniskip.tenrai import get_continuous_tv_entry

        return get_continuous_tv_entry(self.title, start_year=self._mal_start_year)

    @cached_property
    def _mal_season_parts(self):
        from ...aniskip.tenrai import align_season_parts

        episode_counts = {
            season.season_number: season.episode_count
            for season in self.seasons
            if not season.are_movies
        }
        return dict(
            zip(
                episode_counts,
                align_season_parts(
                    self.title, episode_counts.values(), start_year=self._mal_start_year
                ),
            )
        )

    @cached_property
    def _series_meta(self):
        return class_content(self._html, "p", "series-hero__meta")

    @cached_property
    def _series_details(self):
        details = class_content(self._html, "div", "series-desc__extra")
        groups = {}
        for key, label in re.findall(
            r'<a\b[^>]*href="/(regisseur|schauspieler|produzent|land)/[^"]+"[^>]*>(.*?)</a>',
            details,
            re.DOTALL,
        ):
            groups.setdefault(key, []).append(text(label))
        return groups

    @cached_property
    def _season_urls(self):
        nav = re.search(
            r'<nav\b[^>]*\bid="season-nav"[^>]*>(.*?)</nav>', self._html, re.DOTALL
        )
        if not nav:
            return []
        slug = re.escape(self.url.rsplit("/", 1)[-1])
        paths = re.findall(rf'href="(/anime/{slug}/staffel-\d+)"', nav[1])
        return list(
            dict.fromkeys(
                normalize_aniworld_url(urljoin(self.url, path)) for path in paths
            )
        )

    def __extract_title(self):
        """Read the series name from the hero heading."""
        return text(class_content(self._html, "h1", "series-hero__title")) or None

    def __extract_description(self):
        """Read the synopsis from the description body."""
        description = re.search(
            r"<span\b[^>]*\bdata-desc-body\b[^>]*>(.*?)</span>", self._html, re.DOTALL
        )
        return text(description[1]) if description else None

    def __extract_genres(self):
        """Read genre names from the series hero."""
        return list(
            dict.fromkeys(
                text(label)
                for label in re.findall(
                    r'<a\b[^>]*href="/genre/[^"]+"[^>]*>(.*?)</a>',
                    self._series_meta,
                    re.DOTALL,
                )
            )
        )

    def __extract_release_year(self):
        """Read the first and last release year, when present."""
        years = re.findall(r'href="/jahr/(\d{4})"', self._series_meta)
        return "-".join(dict.fromkeys(years)) or None

    def __extract_poster_url(self):
        """Resolve the real poster image from the hero's lazy-loaded picture."""
        poster = re.search(
            r"<img\b[^>]*>", class_content(self._html, "div", "series-hero__poster")
        )
        if poster:
            attrs = attributes(poster[0])
            source = attrs.get("data-src") or attrs.get("src")
            return urljoin(self.url, source) if source else None
        return None

    def __extract_directors(self):
        return self._series_details.get("regisseur", [])

    def __extract_actors(self):
        return self._series_details.get("schauspieler", [])

    def __extract_producer(self):
        return ", ".join(self._series_details.get("produzent", [])) or None

    def __extract_country(self):
        return next(iter(self._series_details.get("land", [])), None)

    def __extract_age_rating(self):
        rating = re.search(r"\bFSK\s+(\d+)", self._series_meta)
        return rating[1] if rating else None

    def __extract_rating(self):
        """Read the audience approval percentage shown by AniWorld."""
        rating = re.search(r'title="(\d{1,3})\s*%\s+von\b', self._series_meta)
        return f"{rating[1]}%" if rating else None

    def __extract_imdb(self):
        match = re.search(r"imdb\.com/title/(tt\d+)", self._series_meta)
        return match[1] if match else None

    def __extract_movies(self):
        return any(url.endswith("/filme") for url in self._season_urls)

    def __extract_seasons(self):
        seasons = [AniworldSeason(url, series=self) for url in self._season_urls]
        return sorted(
            seasons, key=lambda season: (season.are_movies, season.season_number)
        )

    def __extract_season_count(self):
        if self.has_movies:
            return len(self.seasons) - 1

        return len(self.seasons)

    # -----------------------------
    # PUBLIC METHODS
    # -----------------------------

    def download(self):
        # One failed episode must not abandon the rest of the batch.
        for season in self.seasons:
            season.download()

    def watch(self):
        # One failed episode must not abandon the rest of the batch.
        for season in self.seasons:
            season.watch()

    def syncplay(self):
        # One failed episode must not abandon the rest of the batch.
        for season in self.seasons:
            season.syncplay()
