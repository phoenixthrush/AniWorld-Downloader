import os
import re
from enum import Enum
from html import unescape
from urllib.parse import urlsplit

from ...config import (
    NAMING_TEMPLATE,
    SERIENSTREAM_EPISODE_PATTERN,
    STO_ALL_HOSTS,
    STO_DOMAINS,
    build_provider_attempt_order,
    is_sto_host,
    logger,
)
from ..common import check_downloaded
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
    PLAYER_ACCOUNT_SETTINGS,
    PlayerLinkGone,
    get_saved_login_player,
)
from ..common.naming import existing_numbered_episode_path
from ..common.numbering import episode_number_from_title
from ..common.paths import resolve_download_path
from .http import response_text, sto_get, sto_host, sto_rewrite


# -----------------------------
# Language Stuff (serienstream.to only)
# -----------------------------
class Audio(Enum):
    """
    Available audio language options (serienstream.to only):
        - GERMAN:  German dub
        - ENGLISH: English dub
    """

    GERMAN = "German"
    ENGLISH = "English"


class Subtitles(Enum):
    """
    Available subtitle options (serienstream.to only):
        - NONE: no subtitles
    """

    NONE = "None"


# Map UI labels to enum tuples (serienstream.to labels)
LANG_LABEL_TO_ENUM = {
    "Deutsch": (Audio.GERMAN, Subtitles.NONE),
    "Englisch": (Audio.ENGLISH, Subtitles.NONE),
}

# ISO language codes for media players (IINA/mpv)
LANG_CODE_MAP = {
    Audio.ENGLISH: "eng",
    Audio.GERMAN: "deu",
    Subtitles.NONE: None,
}


class SerienstreamEpisode:
    """
    Represents a single episode of an Serienstream series.

    Parameters:
        url:                Required. The Serienstream URL for this episode, e.g.,
                            https://serienstream.to/serie/american-horror-story-die-dunkle-seite-in-dir/staffel-1/episode-1
        series:             The parent series object.
        season:             The parent season object this episode belongs to.
        episode_number:     Optional. The episode index within the season; generated when creating a season object.
        title_de:           Optional. The German episode title; generated when creating a season object.
        title_en:           Optional. The English episode title; generated when creating a season object.
        selected_path:      Optional. The chosen path; provided in cases such as using a menu.
        selected_language:  Optional. The chosen language; provided in cases such as using a menu.
        selected_provider:  Optional. The chosen provider; provided in cases such as using a menu.

    Attributes (Example):
        url:                    "https://serienstream.to/serie/american-horror-story-die-dunkle-seite-in-dir/staffel-1/episode-1"
        series:                 <aniworld.models.s_to.series.SerienstreamSeries object at 0x10ad96cf0>
        season:                 <aniworld.models.s_to.season.SerienstreamSeason object at 0x10ad96e40>

        title_de:               "Neuanfang"
        title_en:               "Pilot"
        episode_number:         1
        provider_data:          {('German', 'None'): {'VOE': 'https://serienstream.to/r?t=eyJpdiI6IkdVR2hyQjFXOUVLUGRqRGd1Ylo3cUE9PSIsInZhbHVlIjoiRDVIOEdHb2xOcGk3MmsrTVB2Yk9lakZoYS9YVXFsNlJ0SVJwYTNXZTM1bmQvOFpQaFJ4TWdoSHRzUEhzRTZoQVg1Zkx1OFVxZjhpNWYyR3VUd1U0SVE9PSIsIm1hYyI6IjAzOTAxNjA1YTFkMmM0OWI0MDEzNGE3NzQ5YzI0NWZmYTRiZDgxZDRiMDg0ZGYzOGE2M2JiZDQyMjgyZGE4YjMiLCJ0YWciOiIifQ%3D%3D'}, ('English', 'None'): {'VOE': 'https://serienstream.to/r?t=eyJpdiI6IitKSjl2K1EwOGcyZjNHS1VrRW0yQ0E9PSIsInZhbHVlIjoiVDRSQ01RMnpUdFZLblpLb1BGSm1LdE5RQ0U2b2h0cmdDRGRlTi82Q1VPMWJGellGQjhGZE45TldoeE9ESWNxWEhNNDBPQWl0OHM1MjJlaDNRdVY3Z0E9PSIsIm1hYyI6IjUyYjNkZjIwZGMwZWFlZjA1ZTgzNzIzNWI0M2FmZDI3NDcxNmY3OTQ3YTMxNGE0ZjFkNjcyYzFiZWM0MWE2YWUiLCJ0YWciOiIifQ%3D%3D'}}

        selected_path:          Downloads
        selected_language:      "German Dub"
        selected_provider:      "VOE"

        redirect_url:           https://serienstream.to/r?t=eyJpdiI6IlNvVkFWOURJTklBT05wTiszQkF5VVE9PSIsInZhbHVlIjoiUCtoM3JETHQxbUZVMThkY1RuT2p6TTd1aXdnYW9LNzNOb2t3QU5DV2RzUGxJWFA0WUxBaUpZd0Y4dGhJazhrRjFzT1dWVTlISFRpWTE5N0t2dWFtUEE9PSIsIm1hYyI6IjhiMzIxOTljMThlN2ZiYmZlNjJmMjYxYmE5YjhhMjY1NjI0YzM4NThhYzUzMTg3YzdiZjg5Y2U0ZmRhYjU5YmYiLCJ0YWciOiIifQ%3D%3D
        provider_url:           https://voe.sx/e/2gevxuvhffzd
        stream_url:             https://cdn-ybrlgbugcqvfwfxm.edgeon-bandwidth.com/engine/hls2-c/01/12274/32xqoasasgio_,n,.urlset/master.m3u8?t=AyZvb2TAsfUJASynb8yS1VVvV9VLR4L6iELp5QnC5NY&s=1769786403&e=14400&f=69846104&node=5oVG/75jdb0Y5X40bYOVrWQ5Z8VHd1xf5E7nxyia+5E=&i=185.213&sp=2500&asn=39351&q=n&rq=pSN9X93FqA34kNMYDUcS0wTzZ2nLYuaQH60wgnXd

        self._base_folder:      Downloads/American Horror Story (2011) [imdbid-tt1844624]
        self._folder_path:      Downloads/American Horror Story (2011) [imdbid-tt1844624]/Season 1
        self._file_name:        American Horror Story S1E1
        self._file_extension:   mkv
        self._episode_path:     Downloads/American Horror Story (2011) [imdbid-tt1844624]/Season 1/American Horror Story S1E1.mkv

        is_downloaded           {'exists': False, 'video_langs': set(), 'audio_langs': set()}

        _html:                  "<!doctype html>[...]"

    Methods:
        download()
        watch()
        syncplay()

    Attributes That Do Not Exists as on Aniworld:
        is_movie, skip_times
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
        if not self.__is_valid_serienstream_episode_url(url):
            raise ValueError(f"Invalid Serienstream episode URL: {url}")

        self.url = url
        self._series = series
        self._season = season

        self.__season_episode_number = episode_number
        self.__episode_number = None
        self.__title_de = title_de
        self.__title_en = title_en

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

        self.__is_downloaded = None

        self.__html = None
        self.__html_host = None

    # -----------------------------
    # STATIC METHODS
    # -----------------------------

    @staticmethod
    def __is_valid_serienstream_episode_url(url):
        return bool(SERIENSTREAM_EPISODE_PATTERN.match(url))

    # -----------------------------
    # PUBLIC PROPERTIES (lazy load)
    # -----------------------------

    @property
    def series(self):
        if self._series is None:
            series_url = self.url.rsplit("/staffel-", 1)[0]
            from .series import SerienstreamSeries

            self._series = SerienstreamSeries(series_url)
        return self._series

    @property
    def season(self):
        if self._season is None:
            from .season import SerienstreamSeason

            if not self.url:
                raise ValueError("Episode URL is missing for season extraction.")
            season_url = self.url.rsplit("/episode-", 1)[0]
            self._season = SerienstreamSeason(url=season_url)
        return self._season

    @property
    def episode_number(self):
        """Number from the English title, falling back to the season's index."""
        if self.__episode_number is None:
            number = episode_number_from_title(self.title_en)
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
    def provider_data(self):
        if self.__provider_data is None:
            self.__provider_data = self.__extract_provider_data()
        return self.__provider_data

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
                "ANIWORLD_LANGUAGE", "German"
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
            host="serienstream.to",
            site_hosts=STO_ALL_HOSTS,
            hoster_timeout=10,
        )
        if response is None:
            return sto_get(redirect_url, preferred_host=urlsplit(redirect_url).hostname)
        return response

    @property
    def provider_url(self):
        if self.__provider_url is None:
            from urllib.parse import urlparse

            from ...playwright.captcha import (
                is_player_bridge,
                solve_sto_modal,
                wait_for_player,
            )

            # Try plain HTTP first — works when no modal is shown
            try:
                resp = self._fetch_player_redirect()
            except PlayerLinkGone:
                self.__html = self.__provider_data = self.__redirect_url = None
                resp = self._fetch_player_redirect()
            url = str(resp.url or "")
            if is_sto_host(url) and is_player_bridge(resp.text):
                audio, _ = self._normalize_language(self.selected_language)
                url = wait_for_player(
                    sto_rewrite(self.url),
                    self.selected_provider,
                    f"{audio.value} Dub",
                    "1" if audio is Audio.GERMAN else "2",
                )
            elif is_sto_host(url):
                # Still on serienstream.to — modal was shown, need browser
                _lang_map = {Audio.GERMAN: "Deutsch", Audio.ENGLISH: "Englisch"}
                lang = self.selected_language
                audio = lang[0] if isinstance(lang, tuple) else lang
                language_label = _lang_map.get(audio, "Deutsch")

                result = solve_sto_modal(
                    self.url,
                    self.selected_provider,
                    language_label,
                    redirect_url=self.redirect_url,
                )
                if result:
                    url = result

            parsed_provider = urlparse(url.strip())
            if (
                parsed_provider.scheme not in {"http", "https"}
                or not parsed_provider.hostname
                or is_sto_host(url)
            ):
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
    def is_downloaded(self):
        if self.__is_downloaded is None:
            self.__is_downloaded = check_downloaded(self._episode_path)
        return self.__is_downloaded

    @property
    def _html(self):
        if self.__html is None:
            if not self.url:
                raise ValueError("Episode URL is missing for HTML fetch.")
            logger.debug(f"fetching ({self.url})...")
            setting = PLAYER_ACCOUNT_SETTINGS["serienstream.to"]
            preferred_host = (
                "serienstream.to" if os.getenv(setting, "").strip() else None
            )
            resp = sto_get(self.url, preferred_host=preferred_host)
            html = response_text(resp, self.url)
            final_url = str(getattr(resp, "url", "") or "")
            host = (urlsplit(final_url).hostname or "").removeprefix("www.")
            self.__html_host = host if host in STO_DOMAINS else sto_host()
            self.__html = html
        return self.__html

    # -----------------------------
    # PRIVATE EXTRACTION FUNCTIONS
    # -----------------------------

    def __extract_episode_number(self):
        """
        https://serienstream.to/serie/american-horror-story-die-dunkle-seite-in-dir/staffel-1/episode-1
        """

        if not self.url:
            raise ValueError("Episode URL is missing for episode number extraction.")
        return int(self.url.rstrip("/").split("-")[-1])

    def __extract_titles(self):
        """Split the trailing English title, preserving parentheses inside titles."""
        match = re.search(
            r"<h2\b[^>]*>\s*S\d+E\d+:\s*([^<]*)</h2>",
            self._html or "",
            re.DOTALL,
        )
        if not match:
            return "", ""
        title = unescape(match.group(1)).strip()
        if title.endswith(")"):
            depth = 0
            for index in range(len(title) - 1, -1, -1):
                if title[index] == ")":
                    depth += 1
                elif title[index] == "(":
                    depth -= 1
                    if depth == 0:
                        return title[:index].strip(), title[index + 1 : -1].strip()
        return title, ""

    def __extract_title_de(self):
        return self.__extract_titles()[0]

    def __extract_title_en(self):
        return self.__extract_titles()[1]

    def __extract_provider_data(self):
        """
        Extract provider links grouped by (Audio, Subtitles).

        Returns:
            dict[(Audio, Subtitles)][provider_name]
        """

        audio_by_label = {"Deutsch": Audio.GERMAN, "Englisch": Audio.ENGLISH}
        provider_data = {}
        buttons = player_buttons(self._html)
        host = self.__html_host or sto_host()
        for button in buttons:
            audio = audio_by_label.get(button.get("data-language-label"))
            if audio is None:
                continue
            path = button["data-play-url"]
            providers = provider_data.setdefault((audio, Subtitles.NONE), {})
            providers[button["data-provider-name"]] = f"https://{host}{path}"

        return provider_data

    def _normalize_language(self, language):
        """
        Convert a string language description to a (Audio, Subtitles) tuple if necessary.
        """
        if isinstance(language, tuple) and len(language) == 2:
            return language
        if language in ["German Dub", "German", "Deutsch"]:
            return (Audio.GERMAN, Subtitles.NONE)
        if language in ["English Dub", "English", "Englisch"]:
            return (Audio.ENGLISH, Subtitles.NONE)
        raise ValueError(
            f"Only 'Deutsch'/'German Dub' and 'Englisch'/'English Dub' are supported for serienstream.to (got: {language})"
        )

    def provider_link(self, language=None, provider=None):
        """
        Get the provider URL for a given language and provider name.

        Args:
            language: tuple (Audio, Subtitles) or str. Defaults to self.selected_language.
            provider: str, provider name. Defaults to self.selected_provider.

        Returns:
            str URL if found, else raises ValueError
        """

        if language is None:
            language = self.selected_language

        language = self._normalize_language(language)

        if provider is None:
            provider = self.selected_provider

        provider_dict = self.__provider_dict_for_language(language)
        if not provider_dict:
            raise ValueError(f"No provider data found for language: {language}")

        url = provider_dict.get(provider)

        if url:
            return url

        raise ValueError(f"Provider '{provider}' not found for language: {language}.")

    def available_providers(self, language=None):
        if language is None:
            language = self.selected_language
        provider_dict = self.__provider_dict_for_language(
            self._normalize_language(language)
        )
        return tuple(provider_dict.keys()) if provider_dict else ()

    def provider_attempt_order(self):
        return build_provider_attempt_order(
            self.selected_provider,
            self.available_providers(),
        )

    def __provider_dict_for_language(self, language):
        provider_dict = self.provider_data.get(language)
        if provider_dict:
            return provider_dict

        for key, pdict in self.provider_data.items():
            if key[0].value == language[0].value and key[1].value == language[1].value:
                return pdict

        return None

    # -----------------------------
    # PUBLIC METHODS
    # -----------------------------

    # Episode actions are implemented in aniworld.models.common.common
    download = episode_download
    watch = episode_watch
    syncplay = episode_syncplay
