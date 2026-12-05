import os
import re
from collections import defaultdict
from urllib.parse import urljoin, urlparse

from niquests.exceptions import RequestException

from ...config import (
    ANIWORLD_EPISODE_PATTERN,
    GLOBAL_SESSION,
    INVERSE_LANG_KEY_MAP,
    LANG_KEY_MAP,
    LANG_LABELS,
    NAMING_TEMPLATE,
    aniworld_page_url,
    build_provider_attempt_order,
    logger,
    normalize_aniworld_url,
)
from ..common import ProviderData, check_downloaded
from ..common.common import (
    download as episode_download,
)
from ..common.common import (
    syncplay as episode_syncplay,
)
from ..common.common import (
    watch as episode_watch,
)
from ..common.extraction import player_buttons, resolve_stream_url
from ..common.http import (
    CaptchaRequired,
    PlayerLinkGone,
    get_html,
    get_saved_login_player,
    raise_for_gone_player_link,
)
from ..common.naming import existing_numbered_episode_path
from ..common.numbering import episode_number_from_title
from ..common.paths import resolve_download_path
from .markup import class_content, text


class AniworldEpisode:
    """
    Represents a single episode (or movie entry) of an AniWorld anime series.

    Parameters:
        url:                Required. The AniWorld URL for this episode, e.g.,
                            https://aniworld.to/anime/stream/highschool-dxd/staffel-1/episode-1
        series:             The parent series object.
        season:             The parent season object this episode belongs to.
        episode_number:     Optional. The episode index within the season; generated when creating a season object.
        title_de:           Optional. The German episode title; generated when creating a season object.
        title_en:           Optional. The English episode title; generated when creating a season object.
        selected_path:      Optional. The chosen path; provided in cases such as using a menu.
        selected_language:  Optional. The chosen language; provided in cases such as using a menu.
        selected_provider:  Optional. The chosen provider; provided in cases such as using a menu.

    Attributes (Example):
        url:                    "https://aniworld.to/anime/stream/highschool-dxd/staffel-1/episode-1"
        series:                 <AniworldSeries object>
        season:                 <AniworldSeason object>

        title_de:               "Ich habe endlich eine Freundin!"
        title_en:               "I Got a Girlfriend!"
        episode_number:         1
        provider_data:          ProviderData({(<Audio.GERMAN: 'German'>, <Subtitles.NONE: 'None'>): {'VOE': 'https://aniworld.to/redirect/2526098', 'Filemoon': 'https://aniworld.to/redirect/2883363', 'Vidmoly': 'https://aniworld.to/redirect/3028732'}, (<Audio.JAPANESE: 'Japanese'>, <Subtitles.ENGLISH: 'English'>): {'VOE': 'https://aniworld.to/redirect/1791080', 'Filemoon': 'https://aniworld.to/redirect/2883251', 'Vidmoly': 'https://aniworld.to/redirect/3674098'}, (<Audio.JAPANESE: 'Japanese'>, <Subtitles.GERMAN: 'German'>): {'VOE': 'https://aniworld.to/redirect/1791211', 'Filemoon': 'https://aniworld.to/redirect/2883481', 'Vidmoly': 'https://aniworld.to/redirect/3028797'}})

        selected_path:          "/Users/phoenixthrush/Downloads"
        selected_language:      "German Dub"
        selected_provider:      "VOE"

        redirect_url:           "https://aniworld.to/redirect/2526098"
        provider_url:           "https://voe.sx/e/brrfb6svahr0"
        stream_url:             "https://cdn-9hkqbevdlsunmsrc.edgeon-bandwidth.com/engine/hls2-c/01/11265/brrfb6svahr0_,n,l,.urlset/master.m3u8?t=7H-ROabLHNhRW7YUk7ukuV3gtpx-WPTn0Lhl9ZYwqkk&s=1768754148&e=14400&f=56328906&node=j9A3uKlh9EJIvaW3p3v65VuzDBUEiinc24sqRscdXcg=&i=185.213&sp=2500&asn=39351&q=n,l&rq=F2b2aGFqiQE6hVBHR3zxjsqBxOeHRuB3Setre8LO"

        self._base_folder:      /Users/phoenixthrush/Downloads/Highschool DxD (2012-2018) [imdbid-tt2230051]
        self._folder_path:      /Users/phoenixthrush/Downloads/Highschool DxD (2012-2018) [imdbid-tt2230051]/Season 01
        self._file_name:        Highschool DxD S01E01
        self._file_extension:   mkv
        self._episode_path:     /Users/phoenixthrush/Downloads/Highschool DxD (2012-2018) [imdbid-tt2230051]/Season 01/Highschool DxD S01E01.mkv

        is_movie                false
        is_downloaded           {'exists': False, 'video_langs': set(), 'audio_langs': set()}

        skip_times:             {'found': True, 'results': [{'interval': {'start_time': 123.014, 'end_time': 213.014}, 'skip_type': 'op', 'skip_id': '1fd0d19a-4332-479e-9e3d-03e9b293db6a', 'episode_length': 1422.0416}, {'interval': {'start_time': 1187.09, 'end_time': 1277.09}, 'skip_type': 'ed', 'skip_id': '17a28c6e-5104-4142-9334-b57dbd024425', 'episode_length': 1422.0416}]}

        _html:                  "<!doctype html>[...]"

    Methods:
        download()
        watch()
        syncplay()

        provider_link(language=None, provider=None)  # <Audio.GERMAN: 'German'>, <Subtitles.NONE: 'None'>)
    """

    def __init__(
        self,
        url=None,
        series=None,
        season=None,
        episode_number=None,
        title_de=None,
        title_en=None,
        selected_path=None,
        selected_language=None,
        selected_provider=None,
    ):
        if not self.is_valid_aniworld_episode_url(url):
            raise ValueError(f"Invalid AniWorld episode URL: {url}")

        self.url = normalize_aniworld_url(url)
        self._series = series
        self._season = season

        self.__title_de = title_de
        self.__title_en = title_en
        self.__season_episode_number = episode_number
        self.__episode_number = None

        self.__selected_path_param = selected_path
        self.__selected_language_param = selected_language
        self.__selected_provider_param = selected_provider

        self.__provider_data = None

        self.__selected_path = None
        self.__selected_language = None
        self.__selected_provider = None

        self.__redirect_url = None
        self.__provider_url = None

        # https://jellyfin.org/docs/general/server/media/shows/#organization
        self.__base_folder = None
        self.__file_extension = None
        self.__episode_path = None

        self.__is_movie = None
        self.__is_downloaded = None

        self.__skip_times = None

        self.__html = None

    @staticmethod
    def is_valid_aniworld_episode_url(url):
        """
        Checks if the URL is a valid AniWorld episode URL.
        """

        # https://aniworld.to/anime/stream/highschool-dxd/staffel-1/episode-1
        # or
        # https://aniworld.to/anime/stream/highschool-dxd/filme/film-1

        return isinstance(url, str) and bool(
            ANIWORLD_EPISODE_PATTERN.fullmatch(url.strip())
        )

    @property
    def redirect_url(self):
        if self.__redirect_url is None:
            link = self.provider_link(self.selected_language, self.selected_provider)
            if link is None:
                raise ValueError(
                    f"Language '{self.selected_language}' with provider "
                    f"'{self.selected_provider}' is not available for "
                    f"episode: {self.url}"
                )
            self.__redirect_url = link
        return self.__redirect_url

    def _fetch_player_redirect(self):
        redirect_url = self.redirect_url
        response = get_saved_login_player(
            redirect_url,
            host="aniworld.to",
            site_hosts=("aniworld.to",),
        )
        if response is not None:
            return response
        response = GLOBAL_SESSION.get(redirect_url, timeout=15)
        if urlparse(redirect_url).hostname in {
            "aniworld.to",
            "www.aniworld.to",
        }:
            raise_for_gone_player_link(response, redirect_url)
        response.raise_for_status()
        return response

    @property
    def provider_url(self):
        if self.__provider_url is None:
            from ...playwright.captcha import is_player_bridge, wait_for_player

            try:
                response = self._fetch_player_redirect()
            except PlayerLinkGone:
                self.__html = self.__provider_data = self.__redirect_url = None
                response = self._fetch_player_redirect()
            url = str(response.url or "").strip()
            if urlparse(url).hostname in {
                "aniworld.to",
                "www.aniworld.to",
            } and is_player_bridge(response.text):
                language_id = INVERSE_LANG_KEY_MAP[
                    self._normalize_language(self.selected_language)
                ]
                url = wait_for_player(
                    aniworld_page_url(self.url),
                    self.selected_provider,
                    LANG_LABELS[language_id],
                    language_id,
                )
            parsed = urlparse(url)
            if parsed.hostname in {"aniworld.to", "www.aniworld.to"}:
                if urlparse(self.redirect_url).path == "/r":
                    raise CaptchaRequired(
                        f"AniWorld returned a verification page for {self.url}"
                    )
                raise ValueError(f"AniWorld stayed on its own site for {self.url}")
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError(
                    f"Failed to resolve provider URL for {self.selected_provider} "
                    f"for {self.url}"
                )
            self.__provider_url = url
        return self.__provider_url

    @property
    def stream_url(self):
        return resolve_stream_url(self)

    @property
    def _base_folder(self):
        _ = self._episode_path
        return self.__base_folder

    @property
    def _folder_path(self):
        return self._episode_path.parent

    @property
    def _file_name(self):
        return self._episode_path.stem

    @property
    def _file_extension(self):
        if self.__file_extension is None:
            naming_template = os.getenv("ANIWORLD_NAMING_TEMPLATE", NAMING_TEMPLATE)
            file_part = naming_template.split("/")[-1]
            if "." in file_part:
                ext = file_part.rsplit(".", 1)[-1]
                self.__file_extension = ext if ext else "mkv"
            else:
                self.__file_extension = "mkv"
        return self.__file_extension

    @property
    def _episode_path(self):
        if self.__episode_path is None:
            self.__base_folder, self.__episode_path = existing_numbered_episode_path(
                self
            )
        return self.__episode_path

    # END

    @property
    def title_de(self):
        if self.__title_de is None:
            self.__title_de = self.__extract_title_de()
        return self.__title_de

    @property
    def title_en(self):
        if self.__title_en is None:
            self.__title_en = self.__extract_title_en()
        return self.__title_en

    @property
    def episode_number(self):
        """Number from the English title, falling back to the season's index."""
        if self.__episode_number is None:
            number = None if self.is_movie else episode_number_from_title(self.title_en)
            self.__episode_number = (
                number if number is not None else self.season_episode_number
            )
        return self.__episode_number

    @property
    def season_episode_number(self):
        """Original season index used by URLs and season-specific metadata."""
        if self.__season_episode_number is None:
            self.__season_episode_number = self.__extract_episode_number()
        return self.__season_episode_number

    @property
    def season(self):
        if self._season is None:
            from .season import AniworldSeason

            season_url = self.url.rsplit("/", 1)[0]
            self._season = AniworldSeason(season_url, series=self._series)

        return self._season

    @property
    def series(self):
        if self._series is None:
            from .series import AniworldSeries

            series_url = self.url.rsplit("/", 2)[0]
            self._series = AniworldSeries(series_url)

        return self._series

    @property
    def _html(self):
        if self.__html is None:
            logger.debug(f"fetching ({self.url})...")
            self.__html = get_html(aniworld_page_url(self.url))
        return self.__html

    @property
    def provider_data(self):
        if self.__provider_data is None:
            raw = self.__extract_provider_data()
            self.__provider_data = ProviderData(raw)
        return self.__provider_data

    # Load Configuration Values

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
        self.__is_downloaded = None
        self.__base_folder = None
        self.__episode_path = None

    @property
    def selected_language(self):
        if self.__selected_language is None:
            self.__selected_language = self.__selected_language_param or os.getenv(
                "ANIWORLD_LANGUAGE", "German Dub"
            )
        return self.__selected_language

    @selected_language.setter
    def selected_language(self, value):
        self.__selected_language_param = value
        self.__selected_language = None
        self.__redirect_url = None
        self.__provider_url = None
        self.__is_downloaded = None
        self.__base_folder = None
        self.__episode_path = None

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

    ###

    @property
    def is_movie(self):
        if self.__is_movie is None:
            self.__is_movie = self.__extract_is_movie()
        return self.__is_movie

    @property
    def is_downloaded(self):
        if self.__is_downloaded is None:
            self.__is_downloaded = check_downloaded(self._episode_path)
        return self.__is_downloaded

    @property
    def skip_times(self):
        if self.__skip_times is None:
            self.__skip_times = self.__extract_skip_times()
        return self.__skip_times

    def __extract_episode_number(self):
        """
        Extract episode number.

        Returns:
            int: Episode number if found, otherwise None.
        """

        match = re.search(r"\d+(?!.*\d)", self.url)
        return int(match.group()) if match else None

    def __extract_title_de(self):
        """Read the episode's primary title shown by the episode view."""
        return text(class_content(self._html, "span", "episode-title__main")) or None

    def __extract_title_en(self):
        """Read the alternate title shown by the episode view."""
        return text(class_content(self._html, "span", "episode-title__alt")) or None

    def provider_link(self, language=None, provider=None):
        """
        Get the provider URL for a given language and provider name.

        Args:
            language: tuple (Audio, Subtitles) or str. Defaults to self.selected_language.
            provider: str, provider name. Defaults to self.selected_provider.

        Returns:
            str URL if found, else None
        """
        if language is None:
            language = self.selected_language
        language = self._normalize_language(language)
        if provider is None:
            provider = self.selected_provider

        provider_dict = self.__provider_dict_for_language(language)
        if not provider_dict:
            return None
        return provider_dict.get(provider)

    def available_providers(self, language=None):
        if language is None:
            language = self.selected_language
        language = self._normalize_language(language)
        provider_dict = self.__provider_dict_for_language(language)
        return tuple(provider_dict.keys()) if provider_dict else ()

    def provider_attempt_order(self):
        return build_provider_attempt_order(
            self.selected_provider,
            self.available_providers(),
        )

    def _normalize_language(self, language):
        if isinstance(language, tuple) and len(language) == 2:
            return language

        if isinstance(language, str):
            key = next((k for k, v in LANG_LABELS.items() if v == language), None)
            if key is not None:
                return LANG_KEY_MAP[key]

        raise ValueError(f"Unsupported AniWorld language selection: {language}")

    def __provider_dict_for_language(self, language):
        if not (isinstance(language, tuple) and len(language) == 2):
            return None

        for key in self.provider_data._data:
            if key[0].value == language[0].value and key[1].value == language[1].value:
                return self.provider_data._data[key]

        provider_dict = self.provider_data.get(language)
        return provider_dict or None

    # Episode actions are implemented in aniworld.models.common.common
    download = episode_download
    watch = episode_watch
    syncplay = episode_syncplay

    # -----------------------------
    # Extraction helpers
    # -----------------------------

    # TODO: extract thumbnail lazy loaded too
    def __extract_provider_data(self):
        """Group the site's hoster buttons by their audio and subtitle track."""
        providers = defaultdict(dict)
        for button in player_buttons(self._html):
            language = LANG_KEY_MAP.get(button.get("data-language-id"))
            path = button["data-play-url"]
            if language and path.startswith("/r?"):
                providers[language][button["data-provider-name"]] = urljoin(
                    self.url, path
                )
        return dict(providers)

    def __extract_is_movie(self):
        """
        Determine whether the current URL points to a movie page.

        Returns:
            bool: True if the URL matches the movie pattern, otherwise False.
        """
        return self.url.rsplit("/", 2)[-2] == "filme"

    def __extract_skip_times(self):
        if self.is_movie:
            return None

        season_index = self.season.season_number - 1
        if season_index < 0:
            return None

        from ...aniskip import get_skip_times

        series = self.series
        try:
            mal_ids = series.mal_id
            if not mal_ids:
                logger.debug("No MAL ID for this season, skipping AniSkip")
                return None

            episode_number = self.season_episode_number
            if season_index >= len(mal_ids):
                if len(mal_ids) == 1:
                    entry = getattr(series, "_mal_continuous_entry", None)
                    if entry:
                        absolute = episode_number_from_title(self.title_en)
                        if (
                            absolute
                            and absolute > episode_number
                            and (entry.episodes is None or absolute <= entry.episodes)
                        ):
                            return get_skip_times(entry.mal_id, absolute)
                return None

            mal_id = mal_ids[season_index]
            if len(mal_ids) <= getattr(series, "season_count", len(mal_ids)):
                # AniWorld can append a special without adding another TV entry.
                tv_count = getattr(series, "_mal_tv_counts_before_special", {}).get(
                    mal_id
                )
                if not isinstance(tv_count, int) or not 0 < tv_count < episode_number:
                    return get_skip_times(mal_id, episode_number)

            for part in series._mal_season_parts.get(season_index + 1, ()):
                if episode_number <= part.episodes:
                    return get_skip_times(part.mal_id, episode_number)
                episode_number -= part.episodes
            return None
        except (CaptchaRequired, RequestException) as exc:
            logger.debug("Could not read AniWorld season data for AniSkip: %s", exc)
            return None
