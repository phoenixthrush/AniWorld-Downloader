"""Search, browse and the series/season/episode endpoints."""

import ipaddress
import re
import socket
import time
from types import SimpleNamespace

from curl_cffi.requests.exceptions import HTTPError as CurlHTTPError
from curl_cffi.requests.exceptions import RequestException as CurlRequestException
from flask import Response, jsonify, request
from niquests.exceptions import HTTPError, RequestException
from niquests.packages.urllib3 import PoolManager, ResolverDescription
from niquests.packages.urllib3.backend import HttpVersion
from niquests.packages.urllib3.util import parse_url

from ...config import CA_CERT_BUNDLE, DEFAULT_USER_AGENT, GLOBAL_SESSION
from ...extractors.provider.hanime_tv import fetch_hanime_trending
from ...logger import get_logger
from ...models.common import clean_title
from ...models.filmpalast_to.episode import (
    EPISODE_TITLE_SUFFIX,
    series_by_url,
)
from ...models.mangafire_to.series import _get as get_mangafire
from ...models.megakino.series import megakino_season_number, megakino_show_title
from ...models.moflix_stream.http import MoflixError
from ...providers import normalize_url, resolve_provider
from ...search import (
    GENRE_PAGE_SIZE,
    fetch_burningseries_series,
    fetch_filmo_movies,
    fetch_filmpalast_movies,
    fetch_genre_animes,
    fetch_kinox_movies,
    fetch_moflix_movies,
    fetch_new_animes,
    fetch_new_series,
    fetch_popular_animes,
    fetch_popular_movies,
    fetch_popular_series,
    random_anime,
)
from .. import media, sitesearch
from ..settings_store import english_sub_disabled

logger = get_logger(__name__)

_PROXY_IMAGE_TYPES = frozenset(
    {"image/avif", "image/gif", "image/jpeg", "image/png", "image/webp"}
)
_MAX_PROXY_IMAGE_BYTES = 8 * 1024 * 1024

# Browse rows change slowly, so cache them for an hour per process.
BROWSE_TTL = 3600
_browse_cache = {}

# Sites that list one movie per page instead of seasons.
SINGLE_PAGE_SITES = ("MegaKino", "FilmPalast", "Filmo")

# These resolve their stream per episode, so the language is read once at the
# season level instead of probing every episode.
SEASON_LEVEL_LANGUAGE_SITES = ("Kinox",)

# Sites whose season endpoint has no per-episode language information. Keeping
# the known languages here avoids probing every episode just to build the list.
SEASON_LANGUAGE_OVERRIDES = {"Moflix": ("German Dub",)}

# These take the language at construction time instead of resolving it lazily,
# and only carry dubs. Building them with the user's default would fail outright
# for anyone who picked a sub track, so pin one the site actually has.
PINNED_LANGUAGE_SITES = ("MegaKino", "Filmo")


def _build_kwargs(provider):
    """Extra constructor arguments a site needs before it can be built at all."""
    if provider.name in PINNED_LANGUAGE_SITES:
        return {"selected_language": "German Dub"}
    return {}


def register(bp):
    bp.add_url_rule("/search", view_func=search, methods=["POST"])
    bp.add_url_rule("/series", view_func=series)
    bp.add_url_rule("/seasons", view_func=seasons)
    bp.add_url_rule("/episodes", view_func=episodes)
    bp.add_url_rule("/providers", view_func=providers)
    bp.add_url_rule("/random", view_func=random_title)
    bp.add_url_rule("/proxy-image", view_func=proxy_image)
    bp.add_url_rule("/downloaded-folders", view_func=downloaded_folders)
    bp.add_url_rule("/genres", view_func=genres)
    bp.add_url_rule("/genre", view_func=genre)
    for path, key, fetch in _BROWSE_ROWS:
        bp.add_url_rule(
            path,
            endpoint=f"browse_{key}",
            view_func=_make_browse_view(key, fetch),
        )


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
def search():
    data = request.get_json(silent=True) or {}
    keyword = (data.get("keyword") or "").strip()
    site = (data.get("site") or "aniworld").strip()
    if not keyword:
        return jsonify({"error": "keyword is required"}), 400

    try:
        if site == "htv":
            results = _search_hanime(keyword)
        else:
            results = [
                {
                    "title": item["title"],
                    "url": item["url"],
                    "poster_url": media.proxy_image(item["poster"]),
                }
                for item in sitesearch.search(site, keyword, raise_errors=True)
            ]
            if site == "filmpalast":
                results = _one_per_show(results)
            elif site == "megakino":
                results = _megakino_badges(results)
    except MoflixError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception as exc:
        logger.warning("Search on %s failed (%s)", site, type(exc).__name__)
        return jsonify({"error": f"Search on {site} failed. Please try again."}), 502
    return jsonify({"results": results})


def _megakino_badges(results):
    """Season cards share a folder. Check their page IDs without fetching the pages."""
    pages = {
        item["url"]: item["title"]
        for item in results
        if "/serials/" in item["url"]
        or megakino_season_number(item["title"], item["url"]) is not None
    }
    titles = set(pages.values())
    downloaded = media.downloaded_by_source(
        titles | {megakino_show_title(title) for title in titles},
        pages,
        whole_page=True,
    )
    return [
        {**item, "downloaded": item["url"] in downloaded}
        if item["url"] in pages
        else item
        for item in results
    ]


def _one_per_show(results):
    """FilmPalast finds single episodes, each page opens the whole series."""
    episodes = series_by_url(result["url"] for result in results)
    shows = {}
    for result in results:
        episode = episodes.get(result["url"])
        if episode:
            title = EPISODE_TITLE_SUFFIX.sub("", result["title"])
            result = {**result, "title": title}
        key = ("series", episode.show) if episode else ("film", result["url"])
        shows.setdefault(key, result)
    return list(shows.values())


def _search_hanime(keyword):
    """hanime groups sequels under one slug family, show one card per franchise."""
    from ...search import query_hanime

    hits = query_hanime(keyword) or []
    return [
        {
            "title": re.sub(r"\s+\d+$", "", hit.get("name", "")).strip(),
            "url": f"https://hanime.tv/videos/hentai/{hit['slug']}",
            "poster_url": media.proxy_image(
                hit.get("cover_url") or hit.get("poster_url") or ""
            ),
        }
        for hit in _one_per_franchise(hits)
    ]


def _one_per_franchise(hits):
    """Hits with a slug, skipping sequels whose slug only adds a -N suffix."""
    seen = set()
    for hit in hits:
        slug = hit.get("slug", "")
        if not slug:
            continue
        franchise = re.sub(r"-\d+$", "", slug)
        if franchise in seen:
            continue
        seen.add(franchise)
        yield hit


# ---------------------------------------------------------------------------
# Series / seasons / episodes
# ---------------------------------------------------------------------------
def _requested_url():
    url = request.args.get("url", "").strip()
    return url or None


def _hanime_fallback_title(url):
    slug = url.rstrip("/").split("/")[-1]
    title = re.sub(r"-\d+$", "", slug).replace("-", " ").strip()
    return title.title() if title else slug


def series():
    url = _requested_url()
    if not url:
        return jsonify({"error": "url is required"}), 400

    provider = None
    try:
        url = normalize_url(url)
        provider = resolve_provider(url)
        found = _series_model(provider, url)
        return jsonify(
            {
                "title": (
                    found.series_title
                    if provider.name == "FilmPalast" and found.is_series
                    else found.title
                ),
                "poster_url": media.proxy_image(
                    media.absolute_poster(getattr(found, "poster_url", ""), url)
                ),
                "description": getattr(found, "description", ""),
                "genres": getattr(found, "genres", []),
                "release_year": getattr(found, "release_year", ""),
                "imdb": getattr(found, "imdb", None) or None,
            }
        )
    except Exception as exc:
        # hanime pages often fail to parse; a title from the slug still works
        if provider is not None and provider.name == "HanimeTV":
            logger.warning("Hanime series fallback for %s: %s", url, exc)
            return jsonify(
                {
                    "title": _hanime_fallback_title(url),
                    "poster_url": "",
                    "description": "",
                    "genres": [],
                    "release_year": "",
                    "imdb": None,
                }
            )
        logger.exception("Series fetch failed")
        return jsonify({"error": str(exc)}), 500


def _hentaihaven_series_url(url):
    """A HentaiHaven episode link points back at its title page."""
    return re.sub(r"/(?:episode|season)-\d+/?$", "/", url)


def _series_model(provider, url):
    """Whatever the series endpoint reads the title, poster and details from."""
    if provider.name == "HentaiTV":
        # hentai.tv has no title pages, every search hit is a single episode
        return provider.episode_cls(url=url)
    if provider.name == "HentaiHaven":
        # The title page only links its episodes, the details sit on each one
        first = provider.series_cls(url=_hentaihaven_series_url(url)).episodes[0]
        return SimpleNamespace(
            title=first.series_title,
            poster_url=first.poster_url,
            description=first.description,
            genres=first.genres,
            release_year=first.release_year,
        )
    return provider.series_cls(url=url, **_build_kwargs(provider))


def seasons():
    url = _requested_url()
    if not url:
        return jsonify({"error": "url is required"}), 400

    provider = None
    try:
        url = normalize_url(url)
        provider = resolve_provider(url)
        if provider.name in SINGLE_PAGE_SITES:
            listed = _single_page_seasons(provider, url)
            if listed is None:
                return jsonify(
                    {"error": "Could not load the MegaKino title. Please try again."}
                ), 502
            return jsonify({"seasons": listed})
        if provider.name in media.SELF_HOSTED_LANGUAGES:
            # Neither site has seasons. HentaiHaven's count fills in once the
            # episodes load, counting them here would fetch the page twice.
            return jsonify(
                {
                    "seasons": [
                        {
                            "url": url,
                            "season_number": 1,
                            "episode_count": 1 if provider.name == "HentaiTV" else None,
                            "are_movies": False,
                        }
                    ]
                }
            )

        found = provider.series_cls(url=url)
        # burning-series has no per-season count on the series page, reading it
        # here would fetch every season up front. The count fills in when a
        # season is expanded instead.
        defer_counts = provider.name == "BurningSeries"
        output = request.args.get("mangafire_format") or media.mangafire_format()
        listed = (
            found.download_items(output)
            if provider.name == "MangaFire"
            and output.strip().lower() in ("cbz", "epub")
            else found.seasons
        )
        return jsonify(
            {
                "seasons": [
                    {
                        "url": season.url,
                        "season_number": season.season_number,
                        "episode_count": None if defer_counts else season.episode_count,
                        "are_movies": getattr(season, "are_movies", False),
                        "chapter_type": getattr(season, "chapter_type", ""),
                        "is_volume": getattr(season, "is_volume", False),
                    }
                    for season in listed
                ]
            }
        )
    except Exception as exc:
        if provider is not None and provider.name == "HanimeTV":
            logger.warning("Hanime seasons fallback for %s: %s", url, exc)
            return jsonify({"seasons": []})
        logger.exception("Seasons fetch failed")
        return jsonify({"error": str(exc)}), 500


def _single_page_seasons(provider, url):
    """Group episodes listed directly on a title page, or return a single film."""
    # Serials also sit under genre paths (/drama/...), so only the page can tell.
    if provider.name == "MegaKino":
        try:
            episode = provider.episode_cls(url=url)
            if episode.is_series:
                return [
                    {
                        "url": url,
                        "season_number": episode.season_number,
                        "episode_count": len(episode.series_episodes),
                        "are_movies": False,
                    }
                ]
        except Exception as exc:
            logger.warning("MegaKino series detection failed (%s)", type(exc).__name__)
            return None

    if provider.name == "FilmPalast":
        episode = provider.episode_cls(url=url)
        if episode.is_series:
            # Every episode page links all others, the first one stands for its season.
            found = {}
            for entry in episode.series_episodes:
                found.setdefault(entry.season, []).append(entry.url)
            return [
                {
                    "url": urls[0],
                    "season_number": number,
                    "episode_count": len(urls),
                    "are_movies": False,
                }
                for number, urls in found.items()
            ]

    return [{"url": url, "season_number": 1, "episode_count": 1, "are_movies": True}]


def episodes():
    url = _requested_url()
    if not url:
        return jsonify({"error": "url is required"}), 400

    series_url = request.args.get("series_url", "").strip() or None
    provider = None
    try:
        url = normalize_url(url)
        series_url = normalize_url(series_url)
        provider = resolve_provider(url)
        if provider.name in SINGLE_PAGE_SITES:
            return jsonify({"episodes": _single_page_episodes(provider, url)})
        if provider.name == "MangaFire":
            return jsonify({"episodes": _mangafire_pages(provider, url, series_url)})
        if provider.name in media.SELF_HOSTED_LANGUAGES:
            return jsonify({"episodes": _self_hosted_episodes(provider, url)})
        failed_languages = []
        rows = _season_episodes(
            provider, url, series_url, failed_languages=failed_languages
        )
        if failed_languages:
            return jsonify({"episodes": rows, "failed_languages": failed_languages})
        return jsonify({"episodes": rows})
    except Exception as exc:
        if provider is not None and provider.name == "HanimeTV":
            logger.warning("Hanime episodes fallback for %s: %s", url, exc)
            return jsonify({"episodes": []})
        logger.exception("Episodes fetch failed")
        return jsonify({"error": str(exc)}), 500


def _episode_row(url, number, languages, title=None):
    return {
        "url": url,
        "episode_number": number,
        "title_de": "",
        "title_en": f"Episode {number}" if title is None else title,
        "downloaded": False,
        "available_languages": languages,
    }


def _single_page_episodes(provider, url):
    episode = provider.episode_cls(url=url, selected_language="German Dub")

    if provider.name == "MegaKino" and episode.is_series:
        titles = {episode.title_cleaned, megakino_show_title(episode.title_cleaned)}
        rows = [
            _episode_row(
                f"{episode.url}#mkep={entry['number']}",
                entry["number"],
                ["German Dub"] if entry["providers"] else [],
                entry["label"] or None,
            )
            for entry in episode.series_episodes
        ]

    elif provider.name == "FilmPalast" and episode.is_series:
        # Only the current page lists its players. Leave the others unlabelled
        # rather than making an extra request for every linked episode.
        languages = media.language_labels(episode.provider_data)
        titles = {episode.series_title}
        rows = [
            _episode_row(
                entry.url,
                entry.number,
                languages if entry.url == episode.current_episode.url else [],
            )
            for entry in episode.series_episodes
            if entry.season == episode.season_number
        ]

    else:
        try:
            languages = media.language_labels(episode.provider_data)
        except Exception as exc:
            logger.warning("%s language detection failed: %s", provider.name, exc)
            languages = ["German Dub"]

        title = getattr(episode, "title_cleaned", None) or getattr(episode, "title", "")
        return [_episode_row(url, 1, languages, title)]

    downloaded = media.downloaded_by_source(titles, (row["url"] for row in rows))
    for row in rows:
        row["downloaded"] = row["url"] in downloaded
    return rows


def _resolve_series(provider, url, series_url):
    """Build the series a season belongs to, so the season model has its context."""
    if provider.name == "HanimeTV":
        return provider.series_cls(url=series_url or url)

    if series_url is None:
        # serienstream's own season->series fallback splits on "-" and breaks,
        # so derive the series URL here instead.
        series_url = re.sub(r"/staffel-\d+/?$", "", url)
        series_url = re.sub(r"/filme/?$", "", series_url)
    try:
        return provider.series_cls(url=series_url)
    except Exception:
        return None


def _season_episodes(provider, url, series_url, *, failed_languages=None):
    found = _resolve_series(provider, url, series_url)

    if provider.name == "HanimeTV":
        if not found or not found.seasons:
            return []
        season = found.seasons[0]
    else:
        season = provider.season_cls(url=url, series=found)

    override_languages = SEASON_LANGUAGE_OVERRIDES.get(provider.name)
    season_languages = list(override_languages) if override_languages else None
    episode_languages = {}
    fallback_languages = None
    fallback_languages_resolved = False
    if provider.name in ("SerienStream", "AniWorld"):
        episode_languages = dict(getattr(season, "episode_languages", {}) or {})
    if season_languages is None and provider.name in SEASON_LEVEL_LANGUAGE_SITES:
        try:
            season_languages = list(getattr(season, "language_labels", []) or [])
        except Exception as exc:
            logger.warning("%s language detection failed: %s", provider.name, exc)
            season_languages = ["German Dub"]

    episodes = season.episodes
    if provider.name == "BurningSeries" and failed_languages is not None:
        failed_languages.extend(season.failed_languages)
    downloaded_urls = media.downloaded_episode_urls(found, episodes) if found else set()
    results = []
    for episode in episodes:
        if provider.name == "BurningSeries":
            languages = episode.language_labels
        elif season_languages is not None:
            languages = season_languages
        elif provider.name == "SerienStream":
            row_languages = episode_languages.get(
                getattr(episode, "season_episode_number", episode.episode_number)
            )
            if row_languages is not None:
                languages = list(row_languages)
            else:
                # Alternate/older pages may omit the row flags. Probe one
                # episode at most and reuse its labels instead of requesting
                # every episode page in the season.
                if not fallback_languages_resolved:
                    try:
                        fallback_languages = media.language_labels(
                            episode.provider_data
                        )
                    except Exception as exc:
                        logger.warning(
                            "SerienStream language detection failed: %s", exc
                        )
                        fallback_languages = ["German Dub"]
                    fallback_languages_resolved = True
                languages = fallback_languages
        elif provider.name == "AniWorld" and episode.url in episode_languages:
            languages = list(episode_languages[episode.url])
        else:
            languages = media.language_labels(episode.provider_data)
        if provider.name == "HanimeTV" and not languages:
            languages = ["Japanese"]

        results.append(
            {
                "url": episode.url,
                "episode_number": episode.episode_number,
                "title_de": getattr(episode, "title_de", ""),
                "title_en": getattr(episode, "title_en", ""),
                "downloaded": episode.url in downloaded_urls,
                "available_languages": languages,
                "page_count": 0,
            }
        )
        if provider.name == "BurningSeries":
            results[-1]["language_urls"] = episode.language_urls
    return results


def _self_hosted_title(provider, episode):
    if provider.name == "HentaiTV":
        return episode.title
    # A HentaiHaven title would cost one request per episode, its URL says
    # enough. A few titles name their only video "season-1".
    kind = "Season" if "/season-" in episode.url else "Episode"
    return f"{kind} {episode.episode_number}"


def _self_hosted_episodes(provider, url):
    """hentai.tv pages hold one episode, a HentaiHaven title lists several."""
    if provider.name == "HentaiTV":
        found = [provider.episode_cls(url=url)]
    else:
        found = provider.series_cls(url=_hentaihaven_series_url(url)).episodes

    # Both name the folder after the series, the same way the download does
    series = SimpleNamespace(title_cleaned=clean_title(found[0].series_title))
    downloaded = media.downloaded_episodes(series)
    language = media.SELF_HOSTED_LANGUAGES[provider.name]

    return [
        {
            "url": episode.url,
            "episode_number": episode.episode_number,
            "title_de": "",
            "title_en": _self_hosted_title(provider, episode),
            "downloaded": (episode.season_number, episode.episode_number) in downloaded,
            "available_languages": [language],
            "page_count": 0,
        }
        for episode in found
    ]


def _mangafire_pages(provider, url, series_url):
    """A MangaFire "season" is a chapter or volume; its episodes are pages."""
    from .. import paths

    found = _resolve_series(provider, url, series_url or url)
    chapter = provider.season_cls(url=url, series=found)

    title = (
        getattr(found, "title_cleaned", None) or getattr(found, "title", "") or ""
    ).lower()
    bases = [base for base in paths.scan_bases() if base.is_dir()]

    def on_disk(page):
        if not title:
            return False
        for base in bases:
            try:
                entries = list(base.iterdir())
            except OSError:
                continue
            for folder in entries:
                if not folder.is_dir() or not folder.name.lower().startswith(title):
                    continue
                if (folder / chapter.folder_name / page.file_name).exists():
                    return True
        return False

    try:
        pages = list(getattr(chapter, "pages", []) or [])
    except Exception:
        pages = []

    return [
        {
            "url": chapter.url,
            "chapter_url": chapter.url,
            "episode_number": page.page_number,
            "page_number": page.page_number,
            "page_count": len(pages),
            "title_de": f"Page {page.page_number}",
            "title_en": f"Page {page.page_number}",
            "downloaded": on_disk(page),
            "available_languages": ["English Dub"],
        }
        for page in pages
    ]


def _burningseries_provider_data(provider, url):
    """A page only lists its own language's hosters, so read each offered one."""
    provider_data = {}
    offered = set(media.BADGE_ORDER)
    error = None
    for language in media.BADGE_ORDER:
        if language == "English Sub" and english_sub_disabled():
            continue
        if language not in offered:
            continue
        try:
            episode = provider.episode_cls(url=url, selected_language=language)
            provider_data.update(episode.provider_data)
            # A translated page can lack the selector. Keep earlier exclusions.
            offered.intersection_update(episode.language_labels)
        except Exception as exc:
            logger.warning("%s providers failed for %s: %s", language, url, exc)
            error = exc
    if error and not provider_data:
        raise error
    return provider_data


def providers():
    url = _requested_url()
    if not url:
        return jsonify({"error": "url is required"}), 400

    try:
        url = normalize_url(url)
        provider = resolve_provider(url)
        if provider.name == "MangaFire":
            return jsonify({"providers": {}})

        if provider.name == "BurningSeries":
            language = request.args.get("language")
            if language is None:
                provider_data = _burningseries_provider_data(provider, url)
            elif language not in media.BADGE_ORDER:
                return jsonify({"error": "Unknown BurningSeries language"}), 400
            elif language == "English Sub" and english_sub_disabled():
                provider_data = {}
            else:
                provider_data = provider.episode_cls(
                    url=url, selected_language=language
                ).provider_data
        else:
            provider_data = provider.episode_cls(
                url=url, **_build_kwargs(provider)
            ).provider_data
        return jsonify(
            {
                "providers": media.provider_map(
                    provider_data, drop_english_sub=english_sub_disabled()
                )
            }
        )
    except Exception as exc:
        logger.exception("Providers fetch failed")
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------
def random_title():
    if request.args.get("site", "aniworld").strip() == "sto":
        return jsonify({"error": "Random is not available for serienstream.to"}), 400
    url = random_anime()
    if url:
        return jsonify({"url": url})
    return jsonify({"error": "Failed to fetch random anime"}), 500


def _public_image_addresses(host):
    """Resolve once via DoH and reject any non-public address in the answer."""
    infos = GLOBAL_SESSION.resolver.getaddrinfo(
        host, None, socket.AF_UNSPEC, socket.SOCK_STREAM
    )
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        ip = getattr(address, "ipv4_mapped", None) or address
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or getattr(ip, "is_site_local", False)
        ):
            return []
        addresses.append(str(address))
    return addresses


def proxy_image():
    target = request.args.get("url", "").strip()
    try:
        parsed = parse_url(target)
        if parsed.scheme not in ("http", "https") or not parsed.host or parsed.auth:
            return "", 400
        host = parsed.host.strip("[]")
        addresses = _public_image_addresses(host)
    except Exception:
        return "", 400
    if not addresses:
        return "", 400

    # A request-local resolver pins the checked addresses while preserving the
    # original hostname for the Host header and TLS certificate verification.
    resolver = ResolverDescription.from_url("in-memory://default").new()
    for address in addresses:
        resolver.register(host, address)

    try:
        headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept-Encoding": "identity"}
        if "hanime" in target:
            headers["Referer"] = "https://hanime.tv/"
        # A direct pool keeps shared cookies and environment proxies out of this request.
        with (
            PoolManager(
                resolver=resolver,
                ca_certs=CA_CERT_BUNDLE,
                cert_reqs="CERT_REQUIRED",
                disabled_svn={HttpVersion.h3},
            ) as pool,
            pool.request(
                "GET",
                parsed.url,
                headers=headers,
                timeout=10,
                redirect=False,
                retries=False,
                preload_content=False,
                decode_content=False,
            ) as response,
        ):
            content_type = (
                response.headers.get("Content-Type", "")
                .partition(";")[0]
                .strip()
                .lower()
            )
            encoding = (
                response.headers.get("Content-Encoding", "identity").strip().lower()
            )
            if (
                response.status != 200
                or content_type not in _PROXY_IMAGE_TYPES
                or encoding not in ("", "identity")
            ):
                return "", 502
            body = bytearray()
            for chunk in response.stream(64 * 1024, decode_content=False):
                if len(body) + len(chunk) > _MAX_PROXY_IMAGE_BYTES:
                    return "", 502
                body.extend(chunk)
        return Response(
            bytes(body),
            content_type=content_type,
            headers={"Cache-Control": "public, max-age=3600"},
        )
    except Exception as exc:
        logger.warning("Image proxy failed for %s: %s", host, exc)
        return "", 502


def downloaded_folders():
    return jsonify({"folders": media.downloaded_folder_names()})


# ---------------------------------------------------------------------------
# Genres
# ---------------------------------------------------------------------------
def genres():
    """The genre list for the discover row of whichever site is open."""
    site = (request.args.get("site") or "aniworld").strip()
    if site not in sitesearch.GENRE_SITES:
        return jsonify({"genres": []})
    results = _cached(f"genres:{site}", lambda: sitesearch.genres(site))
    if not results:
        return jsonify({"error": f"Failed to fetch genres for {site}"}), 500
    return jsonify({"genres": results})


def _genre_page(site, slug, page):
    """One page worth of a genre listing, plus whether another one follows.

    AniWorld pages its own genre listing. The other sites hand back a single
    flat list, so ask for one title more than the page needs: that both fills
    the page and settles whether there is anything behind it.
    """
    if site == "aniworld":
        return fetch_genre_animes(slug, page)

    end = page * GENRE_PAGE_SIZE
    results, has_more = sitesearch.genre_results(site, slug, end + 1)
    return {
        "results": [
            {"title": item["title"], "url": item["url"], "poster_url": item["poster"]}
            for item in results[end - GENRE_PAGE_SIZE : end]
        ],
        "has_more": has_more,
    }


def genre():
    """One page of a genre listing, 30 titles per page."""
    site = (request.args.get("site") or "aniworld").strip()
    slug = (request.args.get("slug") or "").strip()
    if not slug or any(char in slug for char in "/\\") or slug in {".", ".."}:
        return jsonify({"error": "Invalid genre slug"}), 400
    if site not in sitesearch.GENRE_SITES:
        return jsonify({"error": f"No genre listing for {site}"}), 400

    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        return jsonify({"error": "page must be a number"}), 400

    try:
        data = _cached(
            f"genre:{site}:{slug}:{page}",
            lambda: _genre_page(site, slug, page),
            raise_errors=True,
        )
    except (HTTPError, CurlHTTPError) as exc:
        if exc.response is not None and exc.response.status_code == 404:
            return jsonify({"error": f"Genre not available: {slug}"}), 404
        return jsonify({"error": f"Failed to fetch genre {slug}"}), 502
    except (RequestException, CurlRequestException):
        return jsonify({"error": f"Failed to fetch genre {slug}"}), 502
    except MoflixError as exc:
        return jsonify({"error": str(exc)}), 502
    except ValueError:
        # Sites that know their genres up front reject an unknown one outright
        return jsonify({"error": f"Genre not available: {slug}"}), 404
    if data is None:
        return jsonify({"error": f"Failed to fetch genre {slug}"}), 500

    results = data["results"]
    if site == "megakino":
        results = _megakino_badges(results)
    return jsonify(
        {
            "results": [
                {**item, "poster_url": media.proxy_image(item.get("poster_url", ""))}
                for item in results
            ],
            "has_more": data["has_more"],
            "page": page,
        }
    )


# ---------------------------------------------------------------------------
# Browse rows
# ---------------------------------------------------------------------------
def _fetch_hanime_trending():
    """Trending hanime, one card per franchise."""
    try:
        hits = fetch_hanime_trending() or []
    except Exception as exc:
        logger.warning("HTV trending fetch failed: %s", exc)
        return None

    return [
        {
            "title": hit["name"],
            "url": f"https://hanime.tv/videos/hentai/{hit['slug']}",
            "poster_url": hit.get("cover_url") or hit.get("poster_url") or "",
            "genre": ", ".join(hit.get("tags", [])[:3]),
        }
        for hit in _one_per_franchise(hit for hit in hits if hit.get("name", ""))
    ]


def _fetch_mangafire_trending():
    response = get_mangafire("https://mangafire.to/api/top-titles", timeout=20)
    items = (response.json() or {}).get("items", [])
    return [_mangafire_card(item) for item in items if isinstance(item, dict)]


def _mangafire_card(item):
    url = item.get("url", "") or ""
    if url and not url.startswith("http"):
        url = f"https://mangafire.to{url}"

    genres = [
        entry.get("title", "")
        for entry in (item.get("genres") or [])
        if isinstance(entry, dict) and entry.get("title")
    ]
    subtitle = ", ".join(genres)
    if not subtitle:
        status = item.get("status", "")
        year = item.get("year")
        parts = [
            part
            for part in (status.title() if status else "", str(year) if year else "")
            if part
        ]
        subtitle = " | ".join(parts)

    return {
        "title": item.get("title", "Unknown"),
        "url": url,
        "poster_url": item.get("poster", ""),
        "genre": subtitle,
    }


_BROWSE_ROWS = (
    ("/new-animes", "new_animes", fetch_new_animes),
    ("/popular-animes", "popular_animes", fetch_popular_animes),
    ("/new-series", "new_series", fetch_new_series),
    ("/popular-series", "popular_series", fetch_popular_series),
    ("/popular-movies", "popular_movies", fetch_popular_movies),
    ("/kinox-movies", "kinox_movies", fetch_kinox_movies),
    ("/filmpalast-movies", "filmpalast_movies", fetch_filmpalast_movies),
    ("/filmo-movies", "filmo_movies", fetch_filmo_movies),
    ("/burningseries-series", "burningseries_series", fetch_burningseries_series),
    ("/moflix-movies", "moflix_movies", fetch_moflix_movies),
    ("/htv-trending", "htv_trending", _fetch_hanime_trending),
    ("/mangafire-trending", "mangafire_trending", _fetch_mangafire_trending),
)


def _cached(key, fetch, *, raise_errors=False):
    now = time.time()
    entry = _browse_cache.get(key)
    if entry and now - entry[0] < BROWSE_TTL:
        return entry[1]
    try:
        results = fetch()
    except Exception as exc:
        if raise_errors:
            raise
        logger.warning("Browse fetch '%s' failed: %s", key, exc)
        return None
    if results is not None:
        _browse_cache[key] = (now, results)
    return results


def _make_browse_view(key, fetch):
    def view():
        try:
            results = _cached(key, fetch, raise_errors=True)
        except MoflixError as exc:
            return jsonify({"error": str(exc)}), 502
        except Exception as exc:
            logger.warning("Browse fetch '%s' failed (%s)", key, type(exc).__name__)
            results = None
        if results is None:
            return jsonify({"error": f"Failed to fetch {key.replace('_', ' ')}"}), 500
        if key == "popular_movies":
            results = _megakino_badges(results)
        return jsonify(
            {
                "results": [
                    {
                        **item,
                        "poster_url": media.proxy_image(item.get("poster_url", "")),
                    }
                    for item in results
                ]
            }
        )

    view.__name__ = f"browse_{key}"
    return view
