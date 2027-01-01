import os
import re
from html import unescape
from typing import NamedTuple
from urllib.parse import urljoin, urlparse

from niquests.exceptions import HTTPError

try:
    from ...config import (
        FILMPALAST_HOST_PATTERN,
        GLOBAL_SESSION,
        Audio,
        Subtitles,
        build_provider_attempt_order,
        logger,
    )
    from ...extractors.provider.vixeo import is_vixeo_embed_url
    from ..common import ProviderData, check_downloaded
    from ..common.common import clean_title
    from ..common.common import (
        download as episode_download,
    )
    from ..common.common import (
        syncplay as episode_syncplay,
    )
    from ..common.common import (
        watch as episode_watch,
    )
    from ..common.extraction import (
        links_by_class,
        require_provider_link,
        resolve_stream_url,
    )
    from ..common.http import get_html
    from ..common.naming import TemplateEpisodePaths
    from ..common.numbering import SourceConflict, episode_source_conflict
    from ..common.provider_map import host_to_provider
except ImportError:
    from aniworld.config import (
        FILMPALAST_HOST_PATTERN,
        GLOBAL_SESSION,
        Audio,
        Subtitles,
        build_provider_attempt_order,
        logger,
    )
    from aniworld.extractors.provider.vixeo import is_vixeo_embed_url
    from aniworld.models.common import (
        ProviderData,
        check_downloaded,
        clean_title,
    )
    from aniworld.models.common import (
        download as episode_download,
    )
    from aniworld.models.common import (
        syncplay as episode_syncplay,
    )
    from aniworld.models.common import (
        watch as episode_watch,
    )
    from aniworld.models.common.extraction import (
        links_by_class,
        require_provider_link,
        resolve_stream_url,
    )
    from aniworld.models.common.http import get_html
    from aniworld.models.common.naming import TemplateEpisodePaths
    from aniworld.models.common.numbering import SourceConflict, episode_source_conflict
    from aniworld.models.common.provider_map import host_to_provider

FILMPALAST_EPISODE_PATTERN = re.compile(r"^https?://(?:www\.)?filmpalast\.to/stream/.+")
ENGLISH_SLUG_SUFFIX = re.compile(r"-(?:english|englisch)$", re.IGNORECASE)
YEAR_SLUG_SUFFIX = r"-(?:19|20)\d\d"
# Every episode of a series has its own page: "arcane-s02e09", in rare cases
# "narcoss01e10-189". A double episode counts as its first: "extant-s01e07e8".
EPISODE_SLUG_SUFFIX = re.compile(r"-?s(\d+)e(\d+)(?:-?e\d+)?(?:-\d+)?$", re.IGNORECASE)
_ENGLISH = r"\s*(?:english|englisch)\s*"
_ENGLISH_LABEL = rf"(?:\({_ENGLISH}\)|\[{_ENGLISH}\]|\*{_ENGLISH}\*|\s[-–]{_ENGLISH})"
# Cards cut long titles, which can leave "… S" or "… S03".
EPISODE_TITLE_SUFFIX = re.compile(
    rf"\s+S\d*(?:\s*E\d*|\s*E\d+-?E\d*)?(?:\s*{_ENGLISH_LABEL})?$", re.IGNORECASE
)


class _SeriesEpisode(NamedTuple):
    url: str
    show: str
    season: int
    number: int
    compact: bool


def _parse_series_episode(url):
    """Keep the full episode slug, including double releases and legacy IDs."""
    page = re.fullmatch(
        r"https?://(?:www\.)?filmpalast\.to/stream/([^/?#\s]+)/?", url, re.IGNORECASE
    )
    if not page:
        return None
    slug = page[1]
    match = EPISODE_SLUG_SUFFIX.search(slug)
    if not match or not match.start():
        return None
    return _SeriesEpisode(
        f"https://filmpalast.to/stream/{slug}",
        slug[: match.start()].casefold(),
        int(match[1]),
        int(match[2]),
        not match[0].startswith("-"),
    )


def series_by_url(urls):
    """Group compact legacy slugs only when the normal spelling is unambiguous."""
    episodes = {}
    spellings = {}
    for url in urls:
        entry = _parse_series_episode(url)
        if entry:
            episodes[url] = entry
            if not entry.compact:
                key = entry.show.replace("-", "")
                spellings.setdefault(key, set()).add(entry.show)

    for url, entry in episodes.items():
        matches = spellings.get(entry.show, ())
        if entry.compact and len(matches) == 1:
            (show,) = matches
            episodes[url] = entry._replace(show=show)
    return episodes


# TODO: update docstring with actual properties and methods of this class, and example values
class FilmPalastEpisode(TemplateEpisodePaths):
    """
    Represents a single episode of an FilmPalast series.

    Parameters:
        url:                Required. The FilmPalast URL for this episode, e.g.,
                            https://filmpalast.to/stream/scream-7
        selected_path:      Optional. The chosen path; provided in cases such as using a menu.
        selected_language:  Optional. The chosen language; provided in cases such as using a menu.
        selected_provider:  Optional. The chosen provider; provided in cases such as using a menu.

    Attributes (Example):
        url:                    "https://filmpalast.to/stream/scream-7"
        title_de:               "Scream 7"
        user_watched:           4006
        release_year:           2026
        runtime_min:            114
        genres:                 ["Horror", "Mystery"]
        description:            "Als in der beschaulichen Stadt, in der sich Sidney Prescott ein neues Leben aufgebaut hat, ein neuer Ghostface-Killer auftaucht, werden ihre schlimmsten Befürchtungen wahr: Ihre Tochter gerät ins Visier der Ermordung. Entschlossen, ihre Familie zu schützen, muss Sidney sich den Schrecken ihrer Vergangenheit stellen, um dem Blutvergießen ein für alle Mal ein Ende zu setzen."
        image_url:              "/files/movies/240/scream-7.jpg"
        director:               "Kevin Williamson"
        actors:                 ["Neve Campbell", "Courteney Cox", "Isabel May", "Jasmin Savoy Brown", "Mason Gooding", "Roger L. Jackson"]
        imdb_rating:            7.3

        provider_data:          {('German', 'None'): {'VOE': 'https://serienstream.to/r?t=eyJpdiI6IkdVR2hyQjFXOUVLUGRqRGd1Ylo3cUE9PSIsInZhbHVlIjoiRDVIOEdHb2xOcGk3MmsrTVB2Yk9lakZoYS9YVXFsNlJ0SVJwYTNXZTM1bmQvOFpQaFJ4TWdoSHRzUEhzRTZoQVg1Zkx1OFVxZjhpNWYyR3VUd1U0SVE9PSIsIm1hYyI6IjAzOTAxNjA1YTFkMmM0OWI0MDEzNGE3NzQ5YzI0NWZmYTRiZDgxZDRiMDg0ZGYzOGE2M2JiZDQyMjgyZGE4YjMiLCJ0YWciOiIifQ%3D%3D'}, ('English', 'None'): {'VOE': 'https://serienstream.to/r?t=eyJpdiI6IitKSjl2K1EwOGcyZjNHS1VrRW0yQ0E9PSIsInZhbHVlIjoiVDRSQ01RMnpUdFZLblpLb1BGSm1LdE5RQ0U2b2h0cmdDRGRlTi82Q1VPMWJGellGQjhGZE45TldoeE9ESWNxWEhNNDBPQWl0OHM1MjJlaDNRdVY3Z0E9PSIsIm1hYyI6IjUyYjNkZjIwZGMwZWFlZjA1ZTgzNzIzNWI0M2FmZDI3NDcxNmY3OTQ3YTMxNGE0ZjFkNjcyYzFiZWM0MWE2YWUiLCJ0YWciOiIifQ%3D%3D'}}

        redirect_url:           https://serienstream.to/r?t=eyJpdiI6IlNvVkFWOURJTklBT05wTiszQkF5VVE9PSIsInZhbHVlIjoiUCtoM3JETHQxbUZVMThkY1RuT2p6TTd1aXdnYW9LNzNOb2t3QU5DV2RzUGxJWFA0WUxBaUpZd0Y4dGhJazhrRjFzT1dWVTlISFRpWTE5N0t2dWFtUEE9PSIsIm1hYyI6IjhiMzIxOTljMThlN2ZiYmZlNjJmMjYxYmE5YjhhMjY1NjI0YzM4NThhYzUzMTg3YzdiZjg5Y2U0ZmRhYjU5YmYiLCJ0YWciOiIifQ%3D%3D
        provider_url:           https://voe.sx/e/2gevxuvhffzd
        stream_url:             https://cdn-ybrlgbugcqvfwfxm.edgeon-bandwidth.com/engine/hls2-c/01/12274/32xqoasasgio_,n,.urlset/master.m3u8?t=AyZvb2TAsfUJASynb8yS1VVvV9VLR4L6iELp5QnC5NY&s=1769786403&e=14400&f=69846104&node=5oVG/75jdb0Y5X40bYOVrWQ5Z8VHd1xf5E7nxyia+5E=&i=185.213&sp=2500&asn=39351&q=n&rq=pSN9X93FqA34kNMYDUcS0wTzZ2nLYuaQH60wgnXd

        selected_path:          "Downloads"
        selected_language:      "German Dub"
        selected_provider:      "VOE"

        self._base_folder:      Downloads/American Horror Story (2011) [imdbid-tt1844624]
        self._folder_path:      Downloads/American Horror Story (2011) [imdbid-tt1844624]/Season 1
        self._file_name:        American Horror Story S1E1
        self._file_extension:   mkv
        self._episode_path:     Downloads/American Horror Story (2011) [imdbid-tt1844624]/Season 1/American Horror Story S1E1.mkv

        is_downloaded:          {'exists': False, 'video_langs': set(), 'audio_langs': set()}

        _html:                  "<!doctype html>[...]"

    Methods:
        download()
        watch()
        syncplay()
    """

    def __init__(
        self,
        url: str,
        selected_path: str | None = None,
        selected_language: str | None = None,
        selected_provider: str | None = None,
    ):
        if not self.__is_valid_filmpalast_episode_url(url):
            raise ValueError(f"Invalid FilmPalast episode URL: {url}")

        self.url = url
        self.current_episode = _parse_series_episode(url)
        self.__title_de = None
        self.__user_watched = None
        self.__release_year = None
        self.__runtime_min = None
        self.__genres = None
        self.__description = None
        self.__image_url = None
        self.__director = None
        self.__actors = None
        self.__imdb_rating = None

        super().__init__(selected_path)
        self.__selected_language_param = selected_language
        self.__selected_provider_param = selected_provider

        self.__provider_data = None
        self.__page_providers = None
        self.__counterpart = None
        self.__counterpart_loaded = False

        self.__selected_language = None
        self.__selected_provider = None

        self.__redirect_url = None
        self.__provider_url = None

        self.__html = None

    # -----------------------------
    # STATIC METHODS
    # -----------------------------

    @staticmethod
    def __is_valid_filmpalast_episode_url(url):
        return bool(FILMPALAST_EPISODE_PATTERN.match(url))

    # -----------------------------
    # PUBLIC PROPERTIES (lazy load)
    # -----------------------------

    @property
    def title_de(self):
        if self.__title_de is None:
            self.__extract_title_de()
        return self.__title_de

    @property
    def user_watched(self):
        if self.__user_watched is None:
            self.__extract_user_watched()
        return self.__user_watched

    @property
    def release_year(self):
        if self.__release_year is None:
            self.__extract_release_year()
        return self.__release_year

    @property
    def runtime_min(self):
        if self.__runtime_min is None:
            self.__extract_runtime_min()
        return self.__runtime_min

    @property
    def genres(self):
        if self.__genres is None:
            self.__extract_genres()
        return self.__genres

    @property
    def description(self):
        if self.__description is None:
            self.__extract_description()
        return self.__description

    @property
    def image_url(self):
        if self.__image_url is None:
            self.__extract_image_url()
        return self.__image_url

    @property
    def director(self):
        if self.__director is None:
            self.__extract_director()
        return self.__director

    @property
    def actors(self):
        if self.__actors is None:
            self.__extract_actors()
        return self.__actors

    @property
    def imdb_rating(self):
        if self.__imdb_rating is None:
            self.__extract_imdb_rating()
        return self.__imdb_rating

    @property
    def provider_data(self):
        """The hosters of this page and of the film's page in the other dub."""
        if self.__provider_data is None:
            data = {(self._page_audio, Subtitles.NONE): self._page_providers}
            try:
                if page := self.counterpart:
                    data[(page._page_audio, Subtitles.NONE)] = page._page_providers
            except Exception as exc:
                # This page still works alone, the next access tries again.
                logger.warning("FilmPalast language lookup failed: %s", exc)
            data = {key: providers for key, providers in data.items() if providers}
            providers = ProviderData(data) if data else None
            if not self.__counterpart_loaded:
                return providers
            self.__provider_data = providers
        return self.__provider_data

    @property
    def is_series(self):
        return self.current_episode is not None

    @property
    def season_number(self):
        return self.current_episode.season if self.current_episode else None

    @property
    def episode_number(self):
        return self.current_episode.number if self.current_episode else None

    @property
    def series_title(self):
        """The title without the episode, or None for a film."""
        return EPISODE_TITLE_SUFFIX.sub("", self.title) if self.is_series else None

    @property
    def series_episodes(self):
        """Include the selected page even when it appears as text instead of a link."""
        current = self.current_episode
        if not current:
            return []
        urls = [current.url]
        for href in links_by_class(self._html, "getStaffelStream"):
            try:
                urls.append(urljoin(current.url, href))
            except ValueError:
                continue
        entries = series_by_url(urls)
        show = entries[current.url].show
        episodes = {e.url: e for e in entries.values() if e.show == show}
        return sorted(episodes.values(), key=lambda entry: (entry.season, entry.number))

    @property
    def counterpart(self):
        """The same film's page in the other dub, or None.

        FilmPalast lists the English dub as a separate "*ENGLISH*" film. The
        pages do not link each other, only their slugs are related.
        """
        if not self.__counterpart_loaded:
            self.__counterpart = self.__find_counterpart()
            self.__counterpart_loaded = True
        return self.__counterpart

    @property
    def selected_language(self):
        if self.__selected_language is None:
            self.__selected_language = self._normalize_language(
                self.__selected_language_param
                or os.getenv("ANIWORLD_LANGUAGE", "German Dub")
            )
        return self.__selected_language

    @selected_language.setter
    def selected_language(self, value):
        self.__selected_language_param = value
        self.__selected_language = None
        self.__redirect_url = None
        self.__provider_url = None
        self._reset_episode_path()

    @property
    def selected_provider(self):
        if self.__selected_provider is None:
            self.__selected_provider = self.__selected_provider_param or os.getenv(
                "ANIWORLD_PROVIDER", "VOE"
            )
        return self.__selected_provider

    @selected_provider.setter
    def selected_provider(self, value):
        self.__selected_provider_param = value
        self.__selected_provider = None
        self.__redirect_url = None
        self.__provider_url = None

    @property
    def title(self):
        return self.title_de or ""

    @property
    def title_cleaned(self):
        return clean_title(self.title_de or "")

    @property
    def poster_url(self):
        return self.image_url

    @property
    def redirect_url(self):
        if self.__redirect_url is None:
            self.__redirect_url = require_provider_link(self)
        return self.__redirect_url

    @property
    def provider_url(self):
        if self.__provider_url is None:
            # Direct player links are already fetched by their extractors.
            link = self.redirect_url
            if self.selected_provider in ("VOE", "Vidara", "Vixeo") and (
                host_to_provider(urlparse(link).hostname) == self.selected_provider
            ):
                self.__provider_url = link
            else:
                self.__provider_url = GLOBAL_SESSION.get(link, timeout=30).url
        return self.__provider_url

    @property
    def stream_url(self):
        return resolve_stream_url(self)

    def _release_title(self, label=""):
        year = f" ({self.release_year})" if self.release_year else ""
        return f"{self.title_cleaned or 'Movie'}{label}{year}"

    @property
    def _playback_title(self):
        # Different local files must not split a Syncplay room.
        page = self._page_for(self.selected_language) or self
        label = " ENGLISH" if page._is_english and not page._has_english_label else ""
        return page._release_title(label)

    def _release_path(self, page, label="", tag=""):
        """Where the movie template puts one dub's release."""
        path = self._template_path(
            f"{page.title_cleaned or 'Movie'}{label}", year=page.release_year
        )
        return path.with_name(f"{path.stem}{tag}{path.suffix}")

    def _reset_episode_path(self):
        super()._reset_episode_path()
        self.__movie_release = None

    @property
    def _movie_release(self):
        """Resolve the destination and its required source together, before writing."""
        if self.__movie_release is None:
            self.__movie_release = self._select_movie_release()
        return self.__movie_release

    def _select_movie_release(self):
        # The dubs are separate releases with their own cut, so each keeps its
        # page's name instead of being muxed into one file.
        page = self._page_for(self.selected_language) or self
        source = "https://filmpalast.to" + urlparse(page.url).path.rstrip("/")
        name = page._release_title()
        english = page._is_english
        url_label = " ENGLISH" if english and not page._has_english_label else ""
        preferred = self._release_path(page, url_label)

        # Older downloads used just the title, even when only the URL marked
        # the release as English. Reuse a matching cut and leave others alone.
        code = "eng" if english else "deu"
        if page._has_english_label:
            # An earlier version could tag English audio as German.
            alternate = f"{name} [eng]", self._release_path(page, tag=" [eng]")
        else:
            label = " ENGLISH" if english else " GERMAN"
            alternate = page._release_title(label), self._release_path(page, label)
        legacy_german = None
        for candidate, target in ((name, self._release_path(page)), alternate):
            # Older versions ignored the template and used the plain title.
            old = self._movie_path(candidate, target.suffix)
            for path in dict.fromkeys((target, old)):
                if not path.is_file():
                    continue
                existing = check_downloaded(path)
                if existing["video_langs"] and code in existing["audio_langs"]:
                    conflict = episode_source_conflict(path, source)
                    if conflict is None:
                        return path, source
                    if conflict is SourceConflict.UNTAGGED:
                        if english or (candidate != name and legacy_german is None):
                            return path, None
                        if candidate == name:
                            legacy_german = legacy_german or path
                if path == self._release_path(page):
                    preferred = alternate[1]

        # v5.8.5 could save a URL-only English cut as German under the same
        # name. Look up its sibling only if no verified copy was found.
        if legacy_german is not None:
            other = self.counterpart if page is self else self
            if not other or other._has_english_label or other._release_title() != name:
                return legacy_german, None
        if os.path.lexists(preferred):
            raise FileExistsError(f"Cannot safely reuse {preferred} for {code} audio")
        return preferred, source

    @property
    def _episode_source_url(self):
        return (
            self.current_episode.url if self.current_episode else self._movie_release[1]
        )

    @property
    def _numbers(self):
        # A season's release year can differ from the show's first year.
        return {"season": self.season_number, "episode": self.episode_number}

    @property
    def _new_episode_path(self):
        if not self.is_series:
            return self._movie_release[0]
        return self._template_path(self.series_title, **self._numbers)

    def _legacy_episode_paths(self, suffix):
        if not self.is_series:
            return []
        # Episodes used to be saved like films. Never move an old download.
        return [
            *self._old_template_paths(self.series_title, **self._numbers),
            self._movie_path(self._playback_title),
        ]

    @property
    def _html(self):
        if self.__html is None:
            if not self.url:
                raise ValueError("Episode URL is missing for HTML fetch.")
            logger.debug(f"fetching ({self.url})...")
            # gzip/deflate only — filmpalast serves Brotli, which niquests
            # can't decode without the optional brotli package.
            self.__html = get_html(
                self.url, headers={"Referer": "https://filmpalast.to/"}
            )
        return self.__html

    # -----------------------------
    # PRIVATE EXTRACTION FUNCTIONS
    # -----------------------------

    def __extract_title_de(self):
        match = re.search(r'<em itemprop="name">(.*?)</em>', self._html)
        if match:
            # Escaped in the markup, and this feeds the folder and file names.
            self.__title_de = unescape(match.group(1).strip())

    def __extract_user_watched(self):
        match = re.search(r"<strong>(\d+)</strong> Nutzer", self._html)
        if match:
            self.__user_watched = int(match.group(1))

    def __extract_release_year(self):
        match = re.search(r"Ver&ouml;ffentlicht: (\d+)", self._html)
        if match:
            self.__release_year = int(match.group(1))

    def __extract_runtime_min(self):
        match = re.search(r"Spielzeit: <em>(.*?)</em>", self._html)
        if match:
            self.__runtime_min = int(re.sub(r"[^0-9]", "", match.group(1)))

    def __extract_genres(self):
        row = re.search(
            r"<li\b[^>]*>\s*<p\b[^>]*>\s*Kategorien,\s*Genre\s*</p>(.*?)</li>",
            self._html,
            re.DOTALL | re.IGNORECASE,
        )
        self.__genres = []
        if row:
            links = re.findall(
                rf'href="(?:https?://{FILMPALAST_HOST_PATTERN}/|/)?search/genre/[^"\s]+"[^>]*>(.*?)</a>',
                row[1],
                re.DOTALL,
            )
            self.__genres = [unescape(genre).strip() for genre in links]

    def __extract_description(self):
        match = re.search(
            r'<span itemprop="description">(.*?)</span>', self._html, re.DOTALL
        )
        if match:
            self.__description = match.group(1).strip()

    def __extract_image_url(self):
        match = re.search(r'itemprop="image" src="(.*?)"', self._html)
        if match:
            self.__image_url = match.group(1)

    def __extract_director(self):
        match = re.search(
            r'href="/search/director/[^"]+"[^>]*>(.*?)</a>', self._html, re.DOTALL
        )
        if match:
            self.__director = unescape(match[1]).strip()

    def __extract_actors(self):
        actors = re.findall(r'href="/search/title/.*?>(.*?)</a>', self._html)
        self.__actors = [a.strip() for a in actors if a.strip()]

    def __extract_imdb_rating(self):
        match = re.search(r"Imdb:\s*([\d.]+)/10", self._html)
        if match:
            self.__imdb_rating = float(match.group(1))

    def __find_counterpart(self):
        # Only films have a known pairing between separate dub pages.
        if self.is_series:
            return None
        # A remake's normal page can carry its year: "shelter-2026" belongs to
        # "shelter-english", sometimes with the year before the listed one.
        url = self.url.rstrip("/")
        year = self.release_year
        if self._is_english:
            normal = ENGLISH_SLUG_SUFFIX.sub("", url)
            candidates = [normal] if normal != url else []
            if candidates and year:
                candidates += [f"{normal}-{year}", f"{normal}-{year - 1}"]
        else:
            slugs = dict.fromkeys((url, re.sub(f"{YEAR_SLUG_SUFFIX}$", "", url)))
            candidates = [
                f"{slug}-{suffix}"
                for slug in slugs
                for suffix in ("english", "englisch")
            ]

        for candidate in candidates:
            page = FilmPalastEpisode(candidate)
            try:
                english = page._is_english
            except HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    continue
                raise
            if english != self._is_english and self.__is_same_film(page):
                return page
        return None

    def __is_same_film(self, page):
        # Slugs also match remakes: "resident-evil" is the 2002 film, but
        # "resident-evil-english" the 2026 one. The two pages of one film can
        # still be a year apart, then the director decides.
        if not self.release_year or not page.release_year:
            return False
        if abs(self.release_year - page.release_year) > 1:
            return False
        if self.director and page.director:
            return self.director.casefold().split() == page.director.casefold().split()
        return self.release_year == page.release_year

    @property
    def _page_providers(self):
        if self.__page_providers is None:
            self.__page_providers = self.__extract_page_providers()
        return self.__page_providers

    @property
    def _page_audio(self):
        return Audio.ENGLISH if self._is_english else Audio.GERMAN

    def __extract_page_providers(self):
        providers = {}

        # The hoster name and its play link live in two adjacent <li> elements:
        #   <li class="hostBg …"><p class="hostName">VOE HD</p></li>
        #   <li class="streamPlayBtn …"> … <a … href="https://voe.sx/…">Play</a>
        pattern = re.compile(
            r'hostName">([^<]+)</p></li>\s*'
            r'<li class="streamPlayBtn[^>]*>\s*<a\b[^>]*\s(?:href|data-player-url)="([^"]+)"',
            re.DOTALL,
        )
        html = re.sub(r"<!--.*?-->", "", self._html, flags=re.DOTALL)
        for name, href in pattern.findall(html):
            provider = host_to_provider(name)
            if not provider or provider in providers:
                continue
            redirect = unescape(href.strip())
            if redirect.startswith("//"):
                redirect = "https:" + redirect
            elif redirect.startswith("/"):
                redirect = "https://filmpalast.to" + redirect
            if provider == "Vixeo" and not is_vixeo_embed_url(redirect):
                continue
            providers[provider] = redirect

        return providers

    @property
    def _has_english_label(self):
        return bool(
            re.search(rf"{_ENGLISH_LABEL}$", self.title_de or "", re.IGNORECASE)
        )

    @property
    def _is_english(self):
        if self._has_english_label:
            return True

        # A suffix added to the URL can indicate a language. A word already
        # present in the title may just be part of the name (Johnny English).
        suffix = re.search(
            r"-(english|englisch)/?$", urlparse(self.url).path.casefold()
        )
        return bool(
            suffix
            and not re.search(rf"\b{suffix[1]}\b", self.title_de or "", re.IGNORECASE)
        )

    def _normalize_language(self, language):
        """FilmPalast only has dubs; accept their labels."""
        text = str(language or "").strip().lower()
        if text in {"english", "englisch", "english dub"}:
            return "English Dub"
        return "German Dub"

    def provider_link(self, language=None, provider=None):
        if provider is None:
            provider = self.selected_provider

        provider_dict = self._language_providers(language)
        key = str(provider).strip()
        return provider_dict.get(key) or provider_dict.get(key.upper())

    def available_providers(self, language=None):
        return tuple(self._language_providers(language))

    def _language_providers(self, language=None):
        page = self._page_for(language)
        return page._page_providers if page else {}

    def _page_for(self, language=None):
        """The page holding a dub, which skips the lookup for this page's own."""
        language = self._normalize_language(language or self.selected_language)
        audio = Audio.ENGLISH if language == "English Dub" else Audio.GERMAN
        return self if audio == self._page_audio else self.counterpart

    def provider_attempt_order(self):
        return build_provider_attempt_order(
            self.selected_provider,
            self.available_providers(),
        )

    # -----------------------------
    # PUBLIC METHODS
    # -----------------------------

    def download(self):
        if not self.is_series:
            # A preview can have accepted an untagged movie that has since
            # been removed or replaced. Resolve the file again before reuse.
            self._reset_episode_path()
        return episode_download(self)

    watch = episode_watch
    syncplay = episode_syncplay


if __name__ == "__main__":
    episode = FilmPalastEpisode("https://filmpalast.to/stream/scream-7")
    print(episode.url)
    print(episode.title_de)
    print(episode.user_watched)
    print(episode.release_year)
    print(episode.runtime_min)
    print(episode.genres)
    print(episode.description)
    print(episode.image_url)
    print(episode.director)
    print(episode.actors)
    print(episode.imdb_rating)
    print(episode.provider_data)
