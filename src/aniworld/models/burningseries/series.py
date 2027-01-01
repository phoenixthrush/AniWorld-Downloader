"""burning-series models (series only).

Matches the current burning-series.io markup: a series page lists seasons, a
season page carries a ``<table class="episodes">`` and each episode has its own
path plus per-hoster anchors. Selecting a hoster yields a ``window.open`` to a
``/stream/<id>`` redirect that lands on the actual hoster embed. Those redirects
are rate-limited by the site, so they are serialised behind a lock with a short
delay.
"""

import html as html_module
import os
import re
import threading
import time
from urllib.parse import urlparse

from niquests.exceptions import HTTPError

from ...config import (
    BS_HOST_PATTERN,
    DEFAULT_USER_AGENT,
    INVERSE_LANG_LABELS,
    LANG_KEY_MAP,
    build_provider_attempt_order,
    logger,
)
from ..common import check_downloaded, run_each
from ..common.batch import run_seasons
from ..common.common import clean_title
from ..common.common import download as episode_download
from ..common.common import syncplay as episode_syncplay
from ..common.common import watch as episode_watch
from ..common.extraction import (
    available_dubbed_providers,
    dubbed_provider_link,
    resolve_stream_url,
)
from ..common.http import get_html, get_session
from ..common.naming import format_path, reuse_existing, title_folder
from ..common.paths import resolve_download_path
from ..common.provider_map import host_to_provider

# Official domains for search / browse / episode listings. bs.cine.to answers
# reliably for these. The first domain that answers is remembered.
_DOMAINS = [
    "https://bs.cine.to",
    "https://burningseries.ac",
    "https://burningseries.cx",
    "https://burning-series.io",
    "https://burning-series.net",
]

# Domains that still serve the classic player with the window.open stream
# redirect that downloads rely on. bs.cine.to's newer markup dropped it, so the
# stream step is resolved against these regardless of the browse domain. The
# per-episode hoster paths are relative, so they work on any burning-series host.
_STREAM_DOMAINS = ["https://burning-series.io", "https://burning-series.net"]
_active_idx = 0

# burning-series rate-limits parallel redirect follows, so serialise them.
_REDIRECT_LOCK = threading.Lock()
_REDIRECT_DELAY = 1.5

_BS_HOSTS = (
    "bs.cine.to",
    "burningseries.ac",
    "burningseries.cx",
    "burning-series.io",
    "burning-series.net",
    "bs.to",
)


class BurningSeriesVPNWarning(RuntimeError):
    """The stream mirrors returned a VPN warning instead of a player."""


def _is_vpn_warning(page_html):
    # Large inline styles can put the actual warning beyond the first 6 KB.
    text = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1\s*>",
        "",
        page_html,
        flags=re.IGNORECASE | re.DOTALL,
    ).lower()
    return "vpn" in text and any(
        marker in text for marker in ("burning series", "zensur", "gesperrt")
    )


def bs_current_base():
    return _DOMAINS[_active_idx]


def bs_get_with_fallback(path, **kwargs):
    """GET a path, rotating through the known domains on any failure.

    A short timeout keeps a dead or slow mirror (e.g. bs.to being down) from
    surfacing as a "connection aborted" error — it just rotates to the next
    domain instead.
    """
    global _active_idx
    kwargs.setdefault("timeout", 8)
    last_err = None
    for offset in range(len(_DOMAINS)):
        idx = (_active_idx + offset) % len(_DOMAINS)
        try:
            html = get_html(f"{_DOMAINS[idx]}{path}", **kwargs)
            _active_idx = idx
            return html
        except Exception as exc:
            logger.debug(f"burning-series domain {_DOMAINS[idx]} failed: {exc}")
            last_err = exc
    raise last_err or RuntimeError(f"all burning-series domains failed for {path}")


def bs_slug_from_url(url):
    m = re.search(r"/serie/([^/?#]+)", url)
    return m.group(1) if m else None


# burning-series language codes, in the order the site lists them.
_BS_LANGS = {
    "German Dub": "de",
    "German Sub": "des",
    "English Dub": "en",
    "English Sub": "jps",
}


def _bs_lang(language):
    return _BS_LANGS.get(language, "de")


def _is_bs_host(url):
    netloc = urlparse(url).netloc.lower()
    return any(netloc.endswith(host) for host in _BS_HOSTS)


def _bs_curl_get(url, referer=None, timeout=12):
    """GET a burning-series URL and return (text, final_url).

    Prefers curl_cffi's real Chrome TLS fingerprint so the Cloudflare/Turnstile
    gate on the stream redirect lets us through (plain niquests gets challenged);
    falls back to the shared session when curl_cffi isn't installed.
    """
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
    if referer:
        headers["Referer"] = referer
    try:
        from curl_cffi import requests as _curl_requests

        resp = _curl_requests.get(
            url,
            headers=headers,
            impersonate="chrome124",
            allow_redirects=True,
            timeout=timeout,
        )
        return resp.text, str(resp.url)
    except ImportError:
        pass
    except Exception as exc:
        logger.debug(f"burning-series curl_cffi fetch failed ({exc}); using niquests")
    resp = get_session().get(
        url, headers=headers, allow_redirects=True, timeout=timeout
    )
    return resp.text, str(resp.url)


def _hoster_rel_path(hoster_path):
    """Strip any burning-series host so the relative hoster path can be rebuilt
    against a stream-capable domain."""
    if hoster_path.startswith("http"):
        hoster_path = re.sub(r"^https?://[^/]+/", "", hoster_path)
    return hoster_path.lstrip("/")


def _resolve_hoster_link(hoster_path, referer):
    """Follow a per-episode hoster link to the final hoster embed URL.

    The classic burning-series.io/.net player carries a ``window.open('…')`` to a
    stream redirect; following that redirect with a real Chrome TLS fingerprint
    (so Cloudflare/Turnstile lets us through) lands on the actual hoster embed.
    The newer bs.cine.to mirror dropped that redirect, so the player page is
    fetched from the stream-capable domains regardless of the browse domain.
    """
    rel = _hoster_rel_path(hoster_path)

    with _REDIRECT_LOCK:
        time.sleep(_REDIRECT_DELAY)

        last_err = None
        vpn_blocked = False
        for base in _STREAM_DOMAINS:
            player_url = f"{base}/{rel}"
            try:
                player_html, _ = _bs_curl_get(player_url, referer)
            except Exception as exc:
                last_err = exc
                continue

            # German ISPs block burning-series, so the site serves a "you must
            # use a VPN" interstitial instead of the player. Detect it to give a
            # clear reason instead of a vague failure.
            if _is_vpn_warning(player_html):
                vpn_blocked = True
                last_err = RuntimeError("VPN required")
                continue

            m = re.search(r"window\.open\(['\"]([^'\"]+)['\"]", player_html)
            if not m:
                last_err = RuntimeError(f"no window.open on {base}")
                continue

            stream_url = m.group(1)
            if stream_url.startswith("//"):
                stream_url = "https:" + stream_url
            elif stream_url.startswith("/"):
                stream_url = base + stream_url

            # Follow the redirect (Chrome impersonation passes Turnstile).
            try:
                body, final = _bs_curl_get(stream_url, player_url)
                if final and not _is_bs_host(final):
                    return final
                if _is_vpn_warning(body):
                    vpn_blocked = True
                    last_err = RuntimeError("VPN warning instead of a player")
                    continue
            except Exception as exc:
                logger.debug(f"burning-series redirect follow failed: {exc}")

            # Fallback: the redirect renders the embed client-side — let the
            # headless browser wait for the real hoster iframe.
            try:
                from ...playwright.captcha import playwright_get_iframe_url

                embed = playwright_get_iframe_url(stream_url)
                if embed and not _is_bs_host(embed):
                    return embed
            except Exception as exc:
                last_err = exc

        if vpn_blocked:
            raise BurningSeriesVPNWarning(
                "BurningSeries returned a VPN warning page instead of a player; "
                "no usable stream mirror was found."
            )
        raise RuntimeError(
            "burning-series: could not resolve the hoster embed on "
            f"burning-series.io/.net ({last_err})."
        )


class _BSLanguageMixin:
    def _normalize_language(self, language):
        text = str(language or "").strip().lower()
        if text in {"english", "englisch", "english dub"}:
            return "English Dub"
        if text in {"german sub", "english sub"}:
            return text.title()
        return "German Dub"


class BurningSeriesEpisode(_BSLanguageMixin):
    def __init__(
        self,
        url,
        selected_path=None,
        selected_language=None,
        selected_provider=None,
        season=None,
        series=None,
        episode_number=None,
        season_number=None,
        language_urls=None,
    ):
        self.url = url
        self.language_urls = language_urls
        self._series = series
        self._season = season

        # URL path: /serie/<slug>/<season>/<epslug>/<lang>
        parts = urlparse(url).path.strip("/").split("/")
        self.__slug = parts[1] if len(parts) > 1 else bs_slug_from_url(url)
        self.__season_number = (
            season_number
            if season_number is not None
            else int(parts[2])
            if len(parts) > 2 and parts[2].isdigit()
            else 1
        )
        self.__epslug = parts[3] if len(parts) > 3 else ""
        self.__page_language = parts[4] if len(parts) > 4 else ""
        self.__listed_paths = {}
        if episode_number is not None:
            self.__episode_number = episode_number
        else:
            m = re.match(r"(\d+)", self.__epslug)
            self.__episode_number = int(m.group(1)) if m else 1

        self.__selected_path_param = selected_path
        self.__selected_language_param = selected_language
        self.__selected_provider_param = selected_provider

        self.__selected_path = None
        self.__selected_language = None
        self.__selected_provider = None

        self.__html = None
        self.__provider_data = None
        self.__redirect_url = None
        self.__provider_url = None

        self.__base_folder = None
        self.__folder_path = None
        self.__file_name = None
        self.__episode_path = None
        self.__is_downloaded = None

    @property
    def series(self):
        if self._series is None:
            self._series = BurningSeriesSeries(
                f"{bs_current_base()}/serie/{self.__slug}"
            )
        return self._series

    @property
    def season(self):
        return self._season

    @property
    def episode_number(self):
        return self.__episode_number

    @property
    def season_number(self):
        # Season 0 is burning-series' movies/specials bucket; keep it distinct.
        return self.__season_number

    @property
    def title_de(self):
        return f"Episode {self.episode_number}"

    @property
    def title_en(self):
        return ""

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
        self.__base_folder = self.__folder_path = self.__episode_path = None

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
        self.__html = self.__provider_data = None
        self.__redirect_url = self.__provider_url = None
        self.__is_downloaded = None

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
        self.__redirect_url = self.__provider_url = None

    def _episode_page_path(self):
        if self.language_urls is not None:
            url = self.language_urls.get(self.selected_language)
            return urlparse(url).path if url else None
        lang = _bs_lang(self.selected_language)
        if lang in self.__listed_paths:
            return self.__listed_paths[lang]
        return f"/serie/{self.__slug}/{self.__season_number}/{self.__epslug}/{lang}"

    @property
    def _html(self):
        if self.__html is None:
            self.__html = bs_get_with_fallback(self._episode_page_path())
        return self.__html

    @property
    def language_labels(self):
        """Use season listings when available, otherwise read the page selector."""
        if self.language_urls is not None:
            return list(self.language_urls)
        select = re.search(
            r'<select class="series-language">(.*?)</select>', self._html, re.DOTALL
        )
        codes = re.findall(r'value="([a-z]+)"', select.group(1)) if select else []
        return [label for label, code in _BS_LANGS.items() if code in codes] or list(
            _BS_LANGS
        )

    @property
    def provider_data(self):
        if self.__provider_data is None:
            self.__provider_data = self.__extract_provider_data()
        return self.__provider_data

    def __extract_provider_data(self):
        path = self._episode_page_path()
        if not path:
            return {}
        lang = _bs_lang(self.selected_language)
        # A direct URL can contain an old or translated episode title. The
        # site can serve the right page with links under its current slug.
        direct = self.language_urls is None and lang not in self.__listed_paths
        missing_page = None
        try:
            providers = self._page_providers(path)
        except HTTPError as exc:
            if not direct or getattr(exc.response, "status_code", None) != 404:
                raise
            missing_page = exc
            providers = {}
        if (
            not providers
            and direct
            and (
                missing_page is not None
                or lang != self.__page_language
                or self.selected_language in self.language_labels
            )
        ):
            listed = self._listed_episode_path(lang)
            if listed and listed != path:
                self.__listed_paths[lang] = listed
                # The response may already contain the canonical player links.
                if missing_page is None:
                    providers = self._page_providers(listed)
                if not providers:
                    self.__html = None
                    providers = self._page_providers(listed)
            elif missing_page is not None:
                raise missing_page
        if not providers:
            return {}

        language = INVERSE_LANG_LABELS[self.selected_language]
        return {LANG_KEY_MAP[language]: providers}

    def _listed_episode_path(self, lang):
        if not re.match(r"^\d+(?:-|$)", self.__epslug):
            return None
        season = self.season or BurningSeriesSeason(
            f"{bs_current_base()}/serie/{self.__slug}/{self.season_number}"
        )
        return next(
            (
                path
                for number, path in season._numbered_paths(lang)
                if number == self.episode_number
            ),
            None,
        )

    def _page_providers(self, path):
        providers = {}
        # The page also links every other episode's hosters, and it serves
        # another language when the requested one is missing, so only take
        # links to this episode in this language.
        for href, name in re.findall(
            rf'href="((?:https?://{BS_HOST_PATTERN}/|/)?{re.escape(path.lstrip("/"))}/([^"/]+))"',
            self._html,
            re.IGNORECASE,
        ):
            provider = host_to_provider(name)
            if provider:
                providers.setdefault(provider, href.strip())

        return providers

    provider_link = dubbed_provider_link
    available_providers = available_dubbed_providers

    def provider_attempt_order(self):
        return build_provider_attempt_order(
            self.selected_provider, self.available_providers()
        )

    @property
    def redirect_url(self):
        if self.__redirect_url is None:
            path = self.provider_link(self.selected_language, self.selected_provider)
            if not path:
                raise ValueError(
                    f"Provider '{self.selected_provider}' unavailable for {self.url}"
                )
            self.__redirect_url = path
        return self.__redirect_url

    @property
    def provider_url(self):
        if self.__provider_url is None:
            self.__provider_url = _resolve_hoster_link(
                self.redirect_url, f"{bs_current_base()}{self._episode_page_path()}"
            )
        return self.__provider_url

    @property
    def stream_url(self):
        return resolve_stream_url(self)

    @property
    def _base_folder(self):
        if self.__base_folder is None:
            self.__base_folder = title_folder(self.selected_path, self._episode_path)
        return self.__base_folder

    @property
    def _folder_path(self):
        if self.__folder_path is None:
            self.__folder_path = self._episode_path.parent
        return self.__folder_path

    @property
    def _file_name(self):
        if self.__file_name is None:
            self.__file_name = self._episode_path.stem
        return self.__file_name

    @property
    def _file_extension(self):
        return self._episode_path.suffix.lstrip(".")

    @property
    def _episode_path(self):
        if self.__episode_path is None:
            title = self.series.title_cleaned
            season = f"{self.season_number:02d}"
            path = format_path(
                self.selected_path,
                "series",
                {
                    "title": title,
                    "year": self.series.release_year,
                    "imdbid": "",
                    "season": season,
                    "episode": f"{self.episode_number:03d}",
                    "language": self.selected_language,
                    "resolution": getattr(self, "_resolution", "unknown"),
                },
            )
            self.__episode_path = reuse_existing(
                self.selected_path,
                path,
                f"{title}/Season {season}/{title} S{season}E{self.episode_number:02d}{path.suffix}",
            )
        return self.__episode_path

    @property
    def is_downloaded(self):
        if self.__is_downloaded is None:
            self.__is_downloaded = check_downloaded(self._episode_path)
        return self.__is_downloaded

    download = episode_download
    watch = episode_watch
    syncplay = episode_syncplay


class BurningSeriesSeason(_BSLanguageMixin):
    def __init__(self, url, series=None, season_number=None):
        self.url = url
        self._series = series
        if season_number is None:
            # URL path: /serie/<slug>/<season>[/<lang>]
            parts = urlparse(url).path.strip("/").split("/")
            season_number = (
                int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
            )
        self.season_number = season_number
        self.are_movies = False
        self.__episodes = None
        self.__episode_rows = {}

    @property
    def series(self):
        if self._series is None:
            slug = bs_slug_from_url(self.url)
            self._series = BurningSeriesSeries(f"{bs_current_base()}/serie/{slug}")
        return self._series

    def _episode_rows(self, lang):
        if lang in self.__episode_rows:
            return self.__episode_rows[lang]
        slug = bs_slug_from_url(self.url) or self.series.slug
        try:
            html = bs_get_with_fallback(f"/serie/{slug}/{self.season_number}/{lang}")
        except Exception:
            return []
        rows = []
        table = re.search(r'<table class="episodes">(.*?)</table>', html, re.DOTALL)
        if table:
            for m in re.finditer(
                rf'<td><a href="(?:https?://{BS_HOST_PATTERN}/|/)?(serie/{re.escape(slug)}/({self.season_number})/([^"/]+)/{lang})"',
                table.group(1),
                re.IGNORECASE,
            ):
                rows.append((m.group(1), int(m.group(2)), m.group(3)))
        self.__episode_rows[lang] = rows
        return rows

    def _numbered_paths(self, lang):
        for path, _, epslug in self._episode_rows(lang):
            match = re.match(r"(\d+)(?:-|$)", epslug)
            if match:
                yield int(match[1]), f"/{path}"

    @property
    def episodes(self):
        if self.__episodes is not None:
            return self.__episodes

        # Titles and row order can differ between languages. The leading
        # episode number identifies a row within this series and season.
        by_number = {}
        for label, code in _BS_LANGS.items():
            for number, path in self._numbered_paths(code):
                urls = by_number.setdefault(number, {})
                urls.setdefault(label, f"{bs_current_base()}{path}")

        if not self.__episode_rows:
            raise RuntimeError("Could not load any BurningSeries language page.")

        episodes = [
            BurningSeriesEpisode(
                next(iter(urls.values())),
                season=self,
                series=self._series,
                episode_number=number,
                season_number=self.season_number,
                language_urls=urls,
            )
            for number, urls in sorted(by_number.items())
        ]
        # Successful pages are cached individually, so only failed pages retry.
        if len(self.__episode_rows) == len(_BS_LANGS):
            self.__episodes = episodes
        return episodes

    @property
    def failed_languages(self):
        """Which language pages failed during the last episode listing."""
        return [
            label
            for label, code in _BS_LANGS.items()
            if code not in self.__episode_rows
        ]

    @property
    def episode_count(self):
        return len(self.episodes)

    @property
    def language_labels(self):
        """Which languages have episodes this season (cheap, cached)."""
        offered = {
            label for episode in self.episodes for label in episode.language_labels
        }
        return [label for label in _BS_LANGS if label in offered]

    def download(self):
        # One failed episode must not abandon the rest of the batch.
        return run_each(self.episodes, "download")

    def watch(self):
        # One failed episode must not abandon the rest of the batch.
        return run_each(self.episodes, "watch")

    def syncplay(self):
        # One failed episode must not abandon the rest of the batch.
        return run_each(self.episodes, "syncplay")


class BurningSeriesSeries:
    def __init__(self, url):
        self.url = url
        self.__html = None
        self.__title = None
        self.__poster_url = None
        self.__seasons = None

    @property
    def slug(self):
        return bs_slug_from_url(self.url)

    @property
    def _html(self):
        if self.__html is None:
            self.__html = bs_get_with_fallback(f"/serie/{self.slug}")
        return self.__html

    @property
    def title(self):
        if self.__title is None:
            m = re.search(r"<h2[^>]*>(.*?)</h2>", self._html, re.DOTALL | re.IGNORECASE)
            if not m:
                m = re.search(
                    r"<h1[^>]*>(.*?)</h1>", self._html, re.DOTALL | re.IGNORECASE
                )
            if m:
                title = re.sub(r"<[^>]+>", " ", m.group(1))
                # The heading also carries the season nav ("… Staffel 1"); drop it.
                title = re.split(r"\bStaffel\b", title, flags=re.IGNORECASE)[0]
                # Unescape after the tags are stripped, not before, or a literal
                # &lt;b&gt; in a title would turn into a tag and be removed.
                title = re.sub(r"\s+", " ", html_module.unescape(title)).strip()
            else:
                title = (self.slug or "").replace("-", " ").title()
            self.__title = title or self.slug
        return self.__title

    @property
    def title_cleaned(self):
        return clean_title(self.title)

    @property
    def release_year(self):
        # "Produktionsjahre" block: <span>Produktionsjahre</span><p><em>2023 …
        m = re.search(
            r"<span>\s*Produktionsjahre?\s*</span>\s*<p>.*?(\d{4})",
            self._html,
            re.DOTALL | re.IGNORECASE,
        )
        return m.group(1) if m else ""

    @property
    def description(self):
        # The synopsis is the first <p> in the left info column (#sp_left),
        # right after the <h2> title heading.
        m = re.search(
            r'id="sp_left".*?<p[^>]*>(.*?)</p>',
            self._html,
            re.DOTALL | re.IGNORECASE,
        )
        if not m:
            return ""
        text = re.sub(r"<[^>]+>", " ", m.group(1))
        return re.sub(r"\s+", " ", html_module.unescape(text)).strip()

    @property
    def genres(self):
        # <span>Genres</span><p><span …>Zeichentrick</span> <span …>Action</span></p>
        block = re.search(
            r"<span>\s*Genres?\s*</span>\s*<p>(.*?)</p>",
            self._html,
            re.DOTALL | re.IGNORECASE,
        )
        if not block:
            return []
        names = re.findall(r">([^<>]+)<", block.group(1))
        return [html_module.unescape(n).strip() for n in names if n.strip()]

    @property
    def poster_url(self):
        if self.__poster_url is None:
            # The series cover is served from …/images/cover/<id>.<ext>.
            m = re.search(
                r'<img[^>]*src="([^"]*/cover/[^"]+\.(?:jpg|jpeg|png|webp))"',
                self._html,
                re.IGNORECASE,
            ) or re.search(
                r'<img[^>]*class="[^"]*cover[^"]*"[^>]*src="([^"]+)"',
                self._html,
                re.IGNORECASE,
            )
            poster = m.group(1).strip() if m else ""
            if poster.startswith("//"):
                poster = "https:" + poster
            elif poster.startswith("/"):
                poster = bs_current_base() + poster
            self.__poster_url = poster
        return self.__poster_url

    @property
    def seasons(self):
        if self.__seasons is None:
            numbers = set()
            # Season tabs look like <li class="sN"><a href="serie/slug/N/lang">N</a>
            for m in re.finditer(
                rf'href="(?:https?://{BS_HOST_PATTERN}/|/)?serie/'
                + re.escape(self.slug)
                + r'/(\d+)(?:/[a-z]{2,3})?"',
                self._html,
                re.IGNORECASE,
            ):
                numbers.add(int(m.group(1)))
            # burning-series exposes "season 0" as a movies/specials bucket that
            # is often empty or holds just a film. List the real numbered seasons
            # first so the modal opens on one that actually has episodes, and keep
            # season 0 at the end rather than dropping it (it can still hold
            # content). Without this the modal defaulted to season 0 and looked
            # like the series had no episodes at all.
            ordered = sorted(n for n in numbers if n > 0)
            if 0 in numbers:
                ordered.append(0)
            if not ordered:
                ordered = [1]
            self.__seasons = [
                BurningSeriesSeason(
                    f"{bs_current_base()}/serie/{self.slug}/{n}",
                    series=self,
                    season_number=n,
                )
                for n in ordered
            ]
        return self.__seasons

    def download(self):
        return run_seasons(self.seasons, "download")
