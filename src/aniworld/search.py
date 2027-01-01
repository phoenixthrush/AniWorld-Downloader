import html as html_module
import json
import os
import random
import re
import time
from functools import wraps
from html.parser import HTMLParser
from urllib.parse import quote, quote_plus, unquote, urljoin

import niquests

from .ascii import display_ascii_art
from .common.search import (
    limit_reached,
    limit_results,
    optional_filters,
    validate_limit,
)
from .config import (
    ANIWORLD_EPISODE_PATTERN,
    ANIWORLD_SERIES_PATTERN,
    DEFAULT_USER_AGENT,
    GLOBAL_SESSION,
    logger,
    normalize_aniworld_url,
)
from .models.aniworld_to.markup import attributes, class_content, text

SEARCH_URL = "https://aniworld.to/suche"
RANDOM_URL = "https://aniworld.to/random"
NEW_EPISODES_URL = "https://aniworld.to/neue-episoden"
HOME_URL = "https://aniworld.to"
MAX_PAGES = 15

# A genre page lists 30 animes.
GENRE_PAGE_SIZE = 30

_HOMEPAGE_CACHE_TTL = 60
_homepage_cache = {}


def _cache_homepage(fetch):
    """Share a recent response between shelves that read the same page."""

    @wraps(fetch)
    def cached():
        entry = _homepage_cache.get(fetch)
        if entry and time.monotonic() - entry[0] < _HOMEPAGE_CACHE_TTL:
            return entry[1]
        html = fetch()
        if html is not None:
            _homepage_cache[fetch] = (time.monotonic(), html)
        return html

    return cached


def random_anime():
    """Fetch a random anime series from Aniworld and return its URL."""
    try:
        page = GLOBAL_SESSION.get(RANDOM_URL, timeout=15)
        page.raise_for_status()
        token = re.search(
            r'<meta\b[^>]*name="csrf-token"[^>]*content="([^"]+)"', page.text
        )
        if not token:
            logger.error("AniWorld random page has no form token")
            return None
        response = GLOBAL_SESSION.post(
            f"{HOME_URL}/api/random/shows",
            json={},
            headers={"X-CSRF-TOKEN": token[1]},
            timeout=15,
        )
        response.raise_for_status()
        urls = [
            urljoin(HOME_URL, result.get("url") or "")
            for result in response.json().get("results", [])
        ]
        urls = [
            normalize_aniworld_url(url)
            for url in urls
            if ANIWORLD_SERIES_PATTERN.fullmatch(url)
        ]
        if urls:
            return random.choice(urls)
        logger.error("Random anime response is empty")
        return None
    except Exception as e:
        logger.error(f"Failed to fetch random anime: {e}")
        return None


def query(keyword, *, limit=None):
    """Return AniWorld series search results using the existing link format."""
    validate_limit(limit)
    if limit == 0:
        return []
    results = {}
    previous_html = None
    # The plain search page only previews 6 shows; type=shows lists them all.
    for page in range(1, MAX_PAGES + 1):
        try:
            response = GLOBAL_SESSION.get(
                SEARCH_URL,
                params={"term": keyword, "type": "shows", "page": page},
                timeout=15,
            )
            response.raise_for_status()
            html = response.text or ""
        except Exception as exc:
            if page == 1:
                raise
            logger.warning(
                "AniWorld search page %s failed (%s)", page, type(exc).__name__
            )
            break
        if html == previous_html:
            break
        previous_html = html
        for item in _parse_aniworld_cards(html):
            url = item["url"]
            results.setdefault(url, {**item, "link": url.removeprefix(HOME_URL)})
            if limit_reached(results, limit):
                return list(results.values())
        if not re.search(r'<a\b[^>]*\brel="next"', html):
            break
    return list(results.values())


def _relevance_score(title: str, keyword: str) -> int:
    t = title.lower()
    k = keyword.lower()
    if t == k:
        return 0
    if t.startswith(k):
        return 1
    words = t.split()
    if k in words:
        return 2
    if k in t:
        return 3
    # No direct match on the whole phrase: rank by how many of the keyword's
    # individual words are missing from the title, so partial matches (e.g.
    # "F1 - Der Film" for "F1 Movie") beat wholly unrelated results.
    tokens = [tok for tok in re.split(r"\W+", k) if tok]
    if tokens:
        title_tokens = set(re.split(r"\W+", t))
        missing = sum(1 for tok in tokens if tok not in title_tokens and tok not in t)
        return 4 + missing
    return 4


def _megakino_get(session, url, headers):
    response = session.get(url, headers=headers, timeout=15)
    response.raise_for_status()
    if "location.replace" in response.text or "yg=token" in response.text:
        response = session.get(url, headers=headers, timeout=15)
        response.raise_for_status()
    return response


def _fetch_megakino_page(path):
    from .models.megakino.series import get_megakino_domain

    base = f"https://{get_megakino_domain()}"
    headers = {"Accept-Encoding": "identity", "User-Agent": DEFAULT_USER_AGENT}
    with niquests.Session() as session:
        session.get(f"{base}/index.php?yg=token", headers=headers, timeout=15)
        return _megakino_get(session, f"{base}{path}", headers).text, base


def fetch_megakino_genres():
    """Fetch current genre names and slugs from MegaKino's sidebar."""
    page, _ = _fetch_megakino_page("/")
    section = re.search(
        r'<div\b[^>]*class=["\']side-block__title["\'][^>]*>\s*Genres\s*</div>'
        r"\s*<ul\b[^>]*>(.*?)</ul>",
        page,
        re.IGNORECASE | re.DOTALL,
    )
    if not section:
        return []
    return _unique_genres(
        re.findall(
            r'<a\b[^>]*href=["\']/([^/"\'?#]+)/?["\'][^>]*>(.*?)</a>',
            section.group(1),
            re.IGNORECASE | re.DOTALL,
        ),
        named_only=True,
    )


def query_megakino(keyword="", *, genre=None, limit=None):
    """Search by keyword, or fetch the first results page for a genre slug.

    Use fetch_megakino_genres() to discover current names and slugs.
    """
    validate_limit(limit)
    if limit == 0:
        return []
    if genre:
        if keyword:
            raise ValueError("Use either a keyword or a genre, not both.")
        page, base = _fetch_megakino_page(f"/{quote(genre, safe='')}/")
        # Every genre page opens with the same promo row of 16 cards, the
        # genre's own listing only starts at #dle-content. Cut the row off or
        # each genre reads as the one before it — issue #317.
        listing = re.search(r"\bid=[\"']dle-content[\"']", page)
        return limit_results(
            [
                {"title": title, "url": url, "poster_url": poster}
                for title, url, poster in _extract_megakino_cards(
                    page[listing.start() :] if listing else page, base
                )
            ],
            limit,
        )
    try:
        from .models.megakino.series import get_megakino_domain

        base_url = f"https://{get_megakino_domain()}"
    except Exception as exc:
        logger.error(f"Failed to resolve MegaKino domain: {exc}")
        return []
    token_url = f"{base_url}/index.php?yg=token"
    headers = {"Accept-Encoding": "identity"}

    session = niquests.Session()

    try:
        session.get(token_url, timeout=15, headers=headers)
    except Exception:
        pass

    titles_links = []
    seen_urls = set()

    for page in range(MAX_PAGES):
        result_from = page * 20 + 1
        url = (
            f"{base_url}/index.php?do=search&subaction=search"
            f"&search_start={page * 2}&full_search=0"
            f"&result_from={result_from}&story={quote_plus(keyword)}"
        )
        try:
            response = _megakino_get(session, url, headers)
        except Exception:
            break

        html = response.text
        page_results = _extract_megakino_cards(html, base_url)

        if not page_results:
            break

        for title, abs_url, poster_url in page_results:
            if abs_url in seen_urls:
                continue
            seen_urls.add(abs_url)
            titles_links.append((title, abs_url, poster_url))

    if not titles_links:
        return []

    # MegaKino's own search already decides relevance — it matches titles, alt
    # titles and page text, not just an exact title substring. Re-filtering to
    # `keyword in title` dropped valid hits the site returned (e.g. no results
    # for "F1 Movie" although "F1 - Der Film" was listed; only 9 of 18 "Batman"
    # hits kept) — issue #248. Trust the site's result set and only reorder so
    # the closest title matches surface first.
    titles_links.sort(key=lambda item: _relevance_score(item[0], keyword))

    return limit_results(
        [
            {"title": title, "url": url, "poster_url": poster_url}
            for title, url, poster_url in titles_links
        ],
        limit,
    )


def _extract_megakino_poster_url(inner_html, base_url):
    """Return the first non-placeholder poster URL from a MegaKino card."""

    for img_match in re.finditer(
        r"<img\b[^>]*>", inner_html, re.IGNORECASE | re.DOTALL
    ):
        img_tag = img_match.group(0)
        for attr_name in ("data-src", "data-original", "data-lazy-src", "src"):
            attr_match = re.search(
                rf'\b{re.escape(attr_name)}=["\']([^"\']+)["\']',
                img_tag,
                re.IGNORECASE,
            )
            if not attr_match:
                continue

            poster_url = html_module.unescape(attr_match.group(1).strip())
            if not poster_url or "no-img" in poster_url.lower():
                continue
            if poster_url.startswith("//"):
                poster_url = f"https:{poster_url}"
            elif not poster_url.startswith("http"):
                poster_url = urljoin(base_url, poster_url)
            return poster_url

    return ""


def _extract_megakino_cards(section_html, base_url):
    """Extract MegaKino poster cards from a HTML section."""

    results = []
    seen_urls = set()

    for match in re.finditer(
        r"<a\b[^>]*>(.*?)</a>", section_html, re.IGNORECASE | re.DOTALL
    ):
        anchor_html = match.group(0)
        if "poster" not in anchor_html.lower():
            continue

        href_match = re.search(r'href=["\']([^"\']+)["\']', anchor_html, re.IGNORECASE)
        if not href_match:
            continue

        href = href_match.group(1).strip()
        abs_url = urljoin(base_url, href)
        if abs_url in seen_urls:
            continue
        seen_urls.add(abs_url)

        inner = match.group(1)
        title_match = re.search(
            r'<h3\s+class=["\']poster__title[^"\']*["\']>([^<]+)</h3>',
            inner,
            re.IGNORECASE | re.DOTALL,
        )
        if not title_match:
            title_match = re.search(
                r'<img[^>]+\balt=["\']([^"\']+)["\']',
                inner,
                re.IGNORECASE | re.DOTALL,
            )
        if not title_match:
            continue

        title = html_module.unescape(title_match.group(1).strip())
        poster_url = _extract_megakino_poster_url(inner, base_url)
        results.append((title, abs_url, poster_url))

    return results


@_cache_homepage
def _fetch_megakino_homepage():
    """Fetch the MegaKino homepage HTML."""
    try:
        from .models.megakino.series import get_megakino_domain

        base_url = f"https://{get_megakino_domain()}"
    except Exception as exc:
        logger.error(f"Failed to resolve MegaKino domain: {exc}")
        return None
    token_url = f"{base_url}/index.php?yg=token"
    headers = {"Accept-Encoding": "identity"}

    session = niquests.Session()

    try:
        session.get(token_url, timeout=15, headers=headers)
        response = session.get(base_url, timeout=15, headers=headers)
        response.raise_for_status()
        return response.text
    except Exception as e:
        logger.error(f"Failed to fetch MegaKino homepage: {e}")
        return None


def _extract_megakino_homepage_section(html, heading_hints, fallback_index):
    """Extract a homepage section from MegaKino and return poster cards."""

    section_html = None

    for hint in heading_hints:
        heading_pattern = re.compile(
            rf"<h2[^>]*>\s*{hint}\s*</h2>", re.IGNORECASE | re.DOTALL
        )
        heading_match = heading_pattern.search(html)
        if not heading_match:
            continue

        start = heading_match.end()
        next_h2 = re.search(r"<h2[^>]*>", html[start:])
        section_html = (
            html[start : start + next_h2.start()] if next_h2 else html[start:]
        )
        break

    if section_html is None:
        sections = [
            m.start()
            for m in re.finditer(
                r'<a\s+class=["\'][^"\']*\bposter\b', html, re.IGNORECASE
            )
        ]
        if sections and fallback_index < len(sections):
            start = sections[fallback_index]
            end = (
                sections[fallback_index + 1]
                if fallback_index + 1 < len(sections)
                else len(html)
            )
            section_html = html[start:end]

    if not section_html:
        return []

    from .models.megakino.series import get_megakino_domain

    cards = _extract_megakino_cards(section_html, f"https://{get_megakino_domain()}")
    return [
        {"title": title, "url": url, "poster_url": poster_url}
        for title, url, poster_url in cards
    ]


def fetch_popular_movies():
    """Fetch the MegaKino homepage movie showcase section."""

    html = _fetch_megakino_homepage()
    if html is None:
        return None
    return _extract_megakino_homepage_section(
        html,
        heading_hints=[
            r"Topaktuelle\s+Neuheiten",
            r"Zuletzt\s+hinzugefügt",
            r"Film-Nachrichten",
        ],
        fallback_index=0,
    )


def _parse_aniworld_feed(html):
    flags = {
        "Deutsch · Synchron": "german",
        "Englisch · Synchron": "english",
        "Deutsch · Untertitel": "japanese-german",
        "Englisch · Untertitel": "japanese-english",
    }
    episodes = {}
    for row in re.findall(r"<tr\b[^>]*>.*?</tr>", html, re.DOTALL):
        link = re.search(
            r'<a\b[^>]*href="(/anime/[^"]+/staffel-(\d+)/episode-(\d+))"[^>]*>(.*?)</a>',
            row,
            re.DOTALL,
        )
        if not link:
            continue
        url = urljoin(HOME_URL, link[1])
        if not ANIWORLD_EPISODE_PATTERN.fullmatch(url):
            continue
        url = normalize_aniworld_url(url)
        date = re.search(r"<td\b[^>]*>(.*?)</td>", row, re.DOTALL)
        entry = episodes.setdefault(
            url,
            {
                "title": text(link[4]),
                "url": url,
                "season": int(link[2]),
                "episode": int(link[3]),
                "date": text(date[1]) if date else "",
                "languages": [],
            },
        )
        for label in re.findall(r'aria-label="([^"]+)"', row):
            flag = flags.get(html_module.unescape(label))
            if flag and flag not in entry["languages"]:
                entry["languages"].append(flag)
    return list(episodes.values())


def fetch_new_episodes():
    """Read the latest episode releases and merge language variants by URL."""
    try:
        response = GLOBAL_SESSION.get(NEW_EPISODES_URL, timeout=15)
        response.raise_for_status()
        return _parse_aniworld_feed(response.text)
    except Exception as exc:
        logger.error("Failed to fetch new episodes: %s", exc)
        return None


def _parse_sto_feed(html):
    # Ger-Sub (english-german) is dropped, the s.to models only download dubs
    flags = {"german", "english"}
    episodes = {}
    for row in re.findall(r"<tr\b[^>]*>.*?</tr>", html, re.DOTALL):
        link = re.search(
            r'<a\b[^>]*href="(/serie/[^"/]+/staffel-(\d+)/episode-(\d+))"[^>]*>(.*?)</a>',
            row,
            re.DOTALL,
        )
        if not link:
            continue
        # One canonical host so exclusions and the queue see the same URL
        url = f"https://serienstream.to{link[1]}"
        date = re.search(r"<td\b[^>]*>(.*?)</td>", row, re.DOTALL)
        entry = episodes.setdefault(
            url,
            {
                "title": text(link[4]),
                "url": url,
                "season": int(link[2]),
                "episode": int(link[3]),
                "date": text(date[1]) if date else "",
                "languages": [],
            },
        )
        for flag in re.findall(r'href="#icon-flag-([a-z-]+)"', row):
            if flag in flags and flag not in entry["languages"]:
                entry["languages"].append(flag)
    return list(episodes.values())


def fetch_new_sto_episodes():
    """Read serienstream.to's latest episode releases, merged by URL."""
    try:
        from .models.s_to.http import response_text, sto_get

        url = "https://serienstream.to/neue-episoden"
        response = sto_get(url, timeout=15)
        return _parse_sto_feed(response_text(response, url))
    except Exception as exc:
        logger.error("Failed to fetch new s.to episodes: %s", exc)
        return None


@_cache_homepage
def _fetch_homepage():
    """Fetch the AniWorld homepage HTML."""
    try:
        response = GLOBAL_SESSION.get(HOME_URL)
        response.raise_for_status()
        return response.text
    except Exception as e:
        logger.error(f"Failed to fetch homepage: {e}")
        return None


def _parse_aniworld_cards(html):
    results = {}
    for opening, body in re.findall(r"(<a\b[^>]*>)(.*?)</a>", html, re.DOTALL):
        attrs = attributes(opening)
        classes = set(attrs.get("class", "").split())
        if not classes.intersection({"v2-poster", "show-card", "show-cover"}):
            continue
        url = urljoin(HOME_URL, attrs.get("href", ""))
        if not ANIWORLD_SERIES_PATTERN.fullmatch(url):
            continue
        url = normalize_aniworld_url(url)
        image = re.search(r"<img\b[^>]*>", body)
        if not image:
            continue
        image_attrs = attributes(image[0])
        title = image_attrs.get("alt", "").strip()
        if not title:
            label = re.search(r'<span\b[^>]*class="v2-poster__title"[^>]*>', body)
            if label:
                title = attributes(label[0]).get("title", "").strip()
        if not title:
            continue
        poster = image_attrs.get("data-src") or image_attrs.get("src")
        genre = text(
            class_content(body, "span", "v2-poster__sub")
            or class_content(body, "span", "show-genre")
        )
        results.setdefault(
            url,
            {
                "title": title,
                "url": url,
                "genre": genre,
                "poster_url": urljoin(HOME_URL, poster) if poster else "",
            },
        )
    return list(results.values())


def _extract_aniworld_shelf(html, section_id):
    section = re.search(
        rf'<section\b[^>]*aria-labelledby="{section_id}"[^>]*>(.*?)</section>',
        html,
        re.DOTALL,
    )
    return _parse_aniworld_cards(section[1]) if section else []


def fetch_genres():
    """Read the genre chips listed on the search page."""
    # The homepage shows only 11 genres; the search page chips list all of them.
    response = GLOBAL_SESSION.get(SEARCH_URL, timeout=15)
    response.raise_for_status()
    genre_list = class_content(response.text, "ul", "search-chip-list")
    return [
        genre
        for genre in _unique_genres(
            re.findall(
                r'<a\b[^>]*href="/genre/([^"/]+)"[^>]*>(.*?)</a>',
                genre_list,
                re.DOTALL,
            )
        )
        # These chips are audio/subtitle languages, not genres.
        if genre["slug"] not in {"ger", "gersub", "engsub"}
    ]


def fetch_genre_animes(slug, page=1, *, limit=None):
    """Read one genre page and indicate whether another page is available."""
    validate_limit(limit)
    if limit == 0:
        return {"results": [], "has_more": False}
    url = f"{HOME_URL}/genre/{quote(slug, safe='')}"
    if page > 1:
        url = f"{url}?page={page}"
    response = GLOBAL_SESSION.get(url, timeout=15)
    response.raise_for_status()
    html = response.text
    return {
        "results": limit_results(_parse_aniworld_cards(html), limit),
        "has_more": bool(re.search(r'<a\b[^>]*\brel="next"', html)),
    }


def fetch_aniworld_genres():
    """Return AniWorld's current genre names and slugs."""
    return fetch_genres()


def query_aniworld(keyword="", *, genre=None, limit=None):
    """Search AniWorld titles, or follow its genre pages up to a result limit."""
    validate_limit(limit)
    if limit == 0:
        return []
    if genre not in (None, ""):
        if keyword.strip():
            raise ValueError("Use either a keyword or an AniWorld genre, not both.")
        results = []
        page = 1
        while True:
            data = fetch_genre_animes(genre, page=page)
            results.extend(data["results"])
            if (
                limit_reached(results, limit)
                or not data["has_more"]
                or not data["results"]
            ):
                return limit_results(results, limit)
            page += 1
    if not keyword.strip():
        return []
    return query(keyword, limit=limit)


def fetch_new_animes():
    """Fetch the 'Neue Animes' section from the homepage.

    Returns a list of anime dicts or None on error.
    """
    html = _fetch_homepage()
    if html is None:
        return None
    return _extract_aniworld_shelf(html, "v2-new-title")


def fetch_popular_animes():
    """Fetch the 'Derzeit beliebt' section from the homepage.

    Returns a list of anime dicts or None on error.
    """
    html = _fetch_homepage()
    if html is None:
        return None
    # The shelf has four rankings (now, today, week, month); "now" is the default tab.
    now = re.search(
        r'<div\b[^>]*\bid="v2-rank-now"(.*?)(?=<div\b[^>]*\bid="v2-rank-|</section>)',
        html,
        re.DOTALL,
    )
    # A missing tab is a failed fetch for the browse cache, not an empty ranking.
    return _parse_aniworld_cards(now[1]) if now else None


@_cache_homepage
def _fetch_series_homepage():
    """Fetch the SerienStream popular series page."""
    try:
        from .models.s_to.http import response_text, sto_get

        response = sto_get("https://serienstream.to/beliebte-serien")
        response.raise_for_status()
        return response_text(response, "https://serienstream.to/beliebte-serien")
    except Exception as e:
        logger.error(f"Failed to fetch serienstream.to popular series page: {e}")
        return None


def _extract_series_cards(section_html):
    """Extract series cards from an serienstream.to HTML section.

    Parses <a> tags linking to /serie/ paths and extracts title from the
    <img> alt attribute and poster from src/data-src. Deduplicates by slug.
    """
    results = []
    seen_slugs = set()

    # Match <a> tags with /serie/ hrefs — deliberately loose on class to
    # survive class-name changes; we only require the href pattern.
    link_pattern = re.compile(
        r'<a\s[^>]*href="(/serie/[^"]+)"[^>]*>(.*?)</a>',
        re.DOTALL,
    )

    for m in link_pattern.finditer(section_html):
        path, inner = m.groups()

        # Normalise to the base series slug (strip /staffel-N etc.)
        parts = path.strip("/").split("/")
        # Expected: ["serie", "slug"] or ["serie", "slug", "staffel-8"]
        if len(parts) < 2:
            continue
        series_slug = parts[1]

        if series_slug in seen_slugs:
            continue
        seen_slugs.add(series_slug)

        url = f"https://serienstream.to/serie/{series_slug}"

        # --- Title: try img alt, then link title attr, then alt on any tag ---
        title = ""
        for pat in [
            r'<img[^>]+\balt="([^"]+)"',
            r'\btitle="([^"]+)"',
        ]:
            t = re.search(pat, inner)
            if t:
                title = html_module.unescape(t.group(1).strip())
                break

        # --- Poster: try data-src first (lazy-loaded real URL), then src ---
        poster_url = ""
        for pat in [
            r'<img[^>]+\bdata-src="(/[^"]+)"',
            r'<img[^>]+\bsrc="(/[^"]+)"',
            r'<img[^>]+\bsrc="(https?://[^"]+)"',
        ]:
            p = re.search(pat, inner)
            if p:
                raw = p.group(1).strip()
                poster_url = (
                    raw if raw.startswith("http") else f"http://186.2.175.5{raw}"
                )
                break

        if title or poster_url:
            results.append(
                {
                    "title": title,
                    "url": url,
                    "genre": "",
                    "poster_url": poster_url,
                }
            )

    return results


def _find_series_section(full_html, heading_hints, fallback_index):
    """Locate an serienstream.to section and extract its series cards.

    Tries to find the section by heading text patterns first (resilient to
    surrounding markup changes), then falls back to the Nth mb-5 div by
    positional index.
    """
    section_html = None

    # strat 1: find by heading text inside an <h2> (avoids meta tags)
    for hint in heading_hints:
        h2_pattern = re.compile(r"<h2[^>]*>[^<]*" + hint, re.IGNORECASE | re.DOTALL)
        match = h2_pattern.search(full_html)
        if match:
            start = match.start()
            # Grab content from the heading to the next mb-5 section or end
            rest = full_html[start:]
            next_section = re.search(r'<div[^>]*class="[^"]*\bmb-5\b', rest[50:])
            section_html = rest[: next_section.start() + 50] if next_section else rest
            break

    # strat 2: split by mb-5 divs and pick by index
    if section_html is None:
        mb5_starts = [
            m.start() for m in re.finditer(r'<div[^>]*class="[^"]*\bmb-5\b', full_html)
        ]
        if fallback_index < len(mb5_starts):
            start = mb5_starts[fallback_index]
            end = (
                mb5_starts[fallback_index + 1]
                if fallback_index + 1 < len(mb5_starts)
                else len(full_html)
            )
            section_html = full_html[start:end]

    if not section_html:
        return []

    return _extract_series_cards(section_html)


def fetch_new_series():
    """Fetch the 'Neue Staffeln diese Woche' section from serienstream.to.

    Returns a list of series dicts or None on error.
    """
    html = _fetch_series_homepage()
    if html is None:
        return None
    return _find_series_section(
        html,
        heading_hints=[r"Neue\s+Staffeln", r"Neue\s+Serien", r"\U0001f970"],
        fallback_index=0,
    )


def fetch_popular_series():
    """Fetch the 'Meistgesehen gerade' section from serienstream.to.

    Returns a list of series dicts or None on error.
    """
    html = _fetch_series_homepage()
    if html is None:
        return None
    return _find_series_section(
        html,
        heading_hints=[r"Meistgesehen", r"Beliebt", r"\U0001f525"],
        fallback_index=1,
    )


def _curses_menu(stdscr, options):
    """Display a simple curses menu to select an option with scrolling support."""
    import curses

    curses.curs_set(0)
    curses.start_color()
    curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)

    selected = 0
    top = 0

    while True:
        stdscr.clear()
        h, w = stdscr.getmaxyx()
        display_height = h - 2  # leave room for borders

        # Adjust top for scrolling
        if selected < top:
            top = selected
        elif selected >= top + display_height:
            top = selected - display_height + 1

        # Display visible options
        for idx in range(top, min(top + display_height, len(options))):
            option = options[idx]
            title = (
                option.get("title", "Unknown Title")
                .replace("<em>", "")
                .replace("</em>", "")
            )
            title = title[: w - 4]  # clip to width
            y = idx - top + 1
            x = 2
            if idx == selected:
                stdscr.attron(curses.color_pair(1))
                stdscr.addstr(y, x, title)
                stdscr.attroff(curses.color_pair(1))
            else:
                stdscr.addstr(y, x, title)

        stdscr.refresh()
        key = stdscr.getch()

        if key in [curses.KEY_UP, ord("k")]:
            selected = (selected - 1) % len(options)
        elif key in [curses.KEY_DOWN, ord("j")]:
            selected = (selected + 1) % len(options)
        elif key in [curses.KEY_ENTER, ord("\n")]:
            return options[selected]


def _normalize_s_to_link(link: str) -> str:
    """
    Normalize serienstream.to links to the canonical form used by our provider patterns:
    - /serie/<slug>
    Also accepts /serie/stream/<slug> and converts it back.
    """
    if not link:
        return link

    link = link.strip()

    # Convert /serie/stream/<slug> -> /serie/<slug>
    if link.startswith("/serie/stream/"):
        slug = link[len("/serie/stream/") :].strip("/")
        return f"/serie/{slug}" if slug else link

    # Keep canonical /serie/<slug>
    if link.startswith("/serie/"):
        # ensure it doesn't include extra path segments
        slug = link[len("/serie/") :].strip("/").split("/", 1)[0]
        return f"/serie/{slug}" if slug else link

    return link


class _StoSearchParser(HTMLParser):
    def __init__(self, genre_page=False):
        super().__init__()
        self.results = []
        self.next_url = None
        self.genre_page = genre_page
        self.depth = 0
        self.link = None
        self.title = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif attrs.get("data-group") == "shows":
                self.depth = 1
        if not self.depth and not self.genre_page:
            return
        if tag == "a":
            href = attrs.get("href", "")
            if "next" in attrs.get("rel", "").split():
                self.next_url = href
            elif href.startswith("/serie/"):
                self.link = _normalize_s_to_link(href)
        elif tag == "h6" and (
            "show-title" in attrs.get("class", "").split()
            or self.genre_page
            and "text-truncate" in attrs.get("class", "").split()
        ):
            self.title = []

    def handle_data(self, data):
        if self.title is not None:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "h6" and self.title is not None:
            title = "".join(self.title).strip()
            if self.link and title:
                self.results.append({"title": title, "link": self.link})
            self.link = None
            self.title = None
        if tag == "div" and self.depth:
            self.depth -= 1


def _unique_genres(pairs, *, named_only=False):
    """Turn (slug, label) matches into unique {"name", "slug"} genre entries.

    Every site prints its genre menu as a list of links or options, only the
    markup around them differs, so the fetchers below share the cleanup.
    With named_only, links without a label are skipped instead of falling
    back to the slug.
    """
    results = []
    seen = set()
    for slug, label in pairs:
        slug = unquote(html_module.unescape(slug)).strip().rstrip("/")
        name = html_module.unescape(re.sub(r"<[^>]+>", "", label)).strip()
        if slug and slug not in seen and (name or not named_only):
            seen.add(slug)
            results.append({"name": name or slug, "slug": slug})
    return results


def fetch_s_to_genres():
    """Fetch current genre names and slugs from serienstream.to's homepage.

    The genre pages themselves do not link to their siblings, the footer does.
    """
    from .models.s_to.http import response_text, sto_get

    url = "https://serienstream.to/"
    response = sto_get(url)
    response.raise_for_status()
    return _unique_genres(
        re.findall(
            r'<a\b[^>]*href=["\'][^"\']*?/genre/([^"\'/?#]+)["\'][^>]*>(.*?)</a>',
            response_text(response, url),
            re.IGNORECASE | re.DOTALL,
        )
    )


def query_s_to(
    keyword="",
    *,
    genre=None,
    fsk=None,
    prod_start=None,
    prod_end=None,
    sort=None,
    limit=None,
):
    """Search by keyword, or browse a genre slug with optional site filters.

    Genre browsing accepts fsk, prod_start/prod_end (years), and sort:
    name_asc, name_desc, latest, release, or ratings_desc.
    Keyword search cannot be combined with genre filters.
    """
    validate_limit(limit)
    if limit == 0:
        return []
    from .models.s_to.http import response_text, sto_get

    url = "https://serienstream.to/suche"
    filters = optional_filters(
        fsk=fsk, prod_start=prod_start, prod_end=prod_end, sort=sort
    )
    if genre:
        if keyword:
            raise ValueError("Use either a keyword or a genre, not both.")
        url = f"https://serienstream.to/genre/{quote(genre, safe='')}"
        params = filters
    else:
        if filters:
            raise ValueError("SerienStream filters require a genre.")
        params = {"term": keyword}
    results = []
    seen_links = set()
    visited = set()
    while url not in visited:
        visited.add(url)
        response = sto_get(url, params=params)
        response.raise_for_status()
        parser = _StoSearchParser(genre_page=bool(genre))
        parser.feed(response_text(response, url))
        previous_count = len(results)
        for result in parser.results:
            if result["link"] not in seen_links:
                seen_links.add(result["link"])
                results.append(result)
        if limit_reached(results, limit):
            break
        if len(results) == previous_count or not parser.next_url:
            break
        url = urljoin(url, parser.next_url)
        params = None
    return limit_results(results, limit)


def _clean_search_query(keyword):
    """Drop trailing year / bracketed qualifiers so a stricter site search
    still matches (e.g. "Dune 2021" -> "Dune")."""
    cleaned = re.sub(r"\s*\(?\b(19|20)\d{2}\b\)?\s*$", "", keyword).strip()
    cleaned = re.sub(r"\s*\[[^\]]*\]\s*$", "", cleaned).strip()
    return cleaned or keyword


def fetch_filmpalast_genres():
    """Fetch current genre names and URL slugs from FilmPalast's sidebar."""
    from .config import FILMPALAST_HOST_PATTERN

    response = GLOBAL_SESSION.get(
        "https://filmpalast.to/",
        headers={"Accept-Encoding": "gzip, deflate"},
        timeout=15,
    )
    response.raise_for_status()
    section = re.search(
        r"<section\b[^>]*\bid=[\"']genre[\"'][^>]*>(.*?)</section>",
        response.text,
        re.IGNORECASE | re.DOTALL,
    )
    if not section:
        return []
    return _unique_genres(
        re.findall(
            rf"<a\b[^>]*href=[\"'](?:https?://{FILMPALAST_HOST_PATTERN}/|/)?search/genre/([^\"'?#]+)[\"'][^>]*>(.*?)</a>",
            section.group(1),
            re.IGNORECASE | re.DOTALL,
        ),
        named_only=True,
    )


def _parse_filmpalast_cards(page, base):
    """Parse the FilmPalast result cards of a search or browse page."""
    results = []
    seen = set()
    for block in page.split('<article class="liste')[1:]:
        h2 = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.DOTALL | re.IGNORECASE)
        if not h2:
            continue
        href = re.search(r'href="([^"]+)"', h2.group(1), re.IGNORECASE)
        if not href:
            continue
        movie_url = href.group(1).strip()
        if movie_url.startswith("//"):
            movie_url = "https:" + movie_url
        elif movie_url.startswith("/"):
            movie_url = base + movie_url

        if not movie_url or movie_url in seen:
            continue

        title_m = re.search(r'title="([^"]+)"', h2.group(1), re.IGNORECASE)
        title = html_module.unescape(title_m.group(1)).strip() if title_m else ""
        if not title:
            anchor = re.search(r"<a[^>]*>(.*?)</a>", h2.group(1), re.DOTALL)
            if not anchor:
                continue
            title = html_module.unescape(
                re.sub(r"<[^>]+>", "", anchor.group(1))
            ).strip()
        if not title:
            continue
        seen.add(movie_url)

        poster = ""
        pm = re.search(
            r'<img\s+[^>]*src="([^"]+)"[^>]*class="[^"]*cover[^"]*"',
            block,
            re.IGNORECASE,
        ) or re.search(
            r'<img\s+[^>]*class="[^"]*cover[^"]*"[^>]*src="([^"]+)"',
            block,
            re.IGNORECASE,
        )
        if pm:
            poster = pm.group(1).strip()
            if poster.startswith("//"):
                poster = "https:" + poster
            elif poster.startswith("/"):
                poster = base + poster

        results.append(
            {
                "title": title,
                "url": movie_url,
                "poster_url": poster,
            }
        )
    return _merge_filmpalast_languages(results)


def _merge_filmpalast_languages(results):
    """Drop a film's "*ENGLISH*" card when its normal card is listed as well.

    The remaining card offers both languages, see FilmPalastEpisode.counterpart.
    """
    from .models.filmpalast_to.episode import (
        ENGLISH_SLUG_SUFFIX,
        YEAR_SLUG_SUFFIX,
        FilmPalastEpisode,
    )

    urls = {result["url"] for result in results}
    merged = []
    for result in results:
        normal = ENGLISH_SLUG_SUFFIX.sub("", result["url"])
        related = re.compile(f"{re.escape(normal)}(?:{YEAR_SLUG_SUFFIX})?")
        if normal != result["url"] and any(map(related.fullmatch, urls)):
            try:
                page = FilmPalastEpisode(result["url"]).counterpart
            except Exception as exc:
                logger.debug(f"filmpalast language lookup failed: {exc}")
                page = None
            if page and page.url in urls:
                continue
        merged.append(result)
    return merged


def query_filmpalast(keyword="", *, genre=None, limit=None):
    """Search by title, or fetch the first result page for a genre slug.

    Use fetch_filmpalast_genres() to discover the site's current genres.
    """
    validate_limit(limit)
    if limit == 0:
        return []
    base = "https://filmpalast.to"
    if genre and keyword:
        raise ValueError("Use either a keyword or a genre, not both.")

    def _run(term):
        kind = "genre" if genre else "title"
        url = f"{base}/search/{kind}/{quote(term, safe='')}"
        try:
            resp = GLOBAL_SESSION.get(
                url,
                headers={"Accept-Encoding": "gzip, deflate", "Referer": f"{base}/"},
                timeout=15,
            )
            resp.raise_for_status()
        except Exception as exc:
            if genre:
                raise
            logger.debug(f"filmpalast search failed for {term!r}: {exc}")
            return []

        results = _parse_filmpalast_cards(resp.text, base)
        return limit_results(results if genre else results[:30], limit)

    results = _run(genre or keyword)
    if not results and not genre:
        cleaned = _clean_search_query(keyword)
        if cleaned.lower() != keyword.lower():
            results = _run(cleaned)
    return results


def fetch_filmo_genres():
    """Fetch Filmo's current genre IDs and names from the browse filters.

    The slugs are the numeric IDs query_filmo() takes as genre_id.
    """
    base = "https://filmo.to"
    response = GLOBAL_SESSION.get(
        f"{base}/movies",
        headers={"Accept-Encoding": "gzip, deflate", "Referer": f"{base}/"},
        timeout=15,
    )
    response.raise_for_status()
    options = re.search(
        r'<select\b[^>]*\bname=["\']genre_id["\'][^>]*>(.*?)</select>',
        response.text,
        re.IGNORECASE | re.DOTALL,
    )
    if not options:
        return []
    # The "Any" option carries an empty value and is left out by the \d+ match.
    return _unique_genres(
        re.findall(
            r'<option\b[^>]*\bvalue=["\'](\d+)["\'][^>]*>(.*?)</option>',
            options.group(1),
            re.IGNORECASE | re.DOTALL,
        )
    )


def query_filmo(
    keyword="",
    *,
    genre=None,
    genre_id=None,
    year=None,
    runtime_min=None,
    runtime_max=None,
    country=None,
    sort=None,
    limit=None,
):
    """Search by keyword, or browse movies with optional site filters.

    Browsing follows all result pages. genre (or genre_id) uses Filmo's numeric IDs,
    runtime bounds are minutes, and country uses a two-letter country code.
    Omit filters or pass None / "" to use the site's defaults.
    """
    validate_limit(limit)
    if limit == 0:
        return []
    if genre not in (None, ""):
        if genre_id not in (None, "") and str(genre_id) != str(genre):
            raise ValueError("genre and genre_id must identify the same Filmo genre.")
        genre_id = genre
    base = "https://filmo.to"
    filters = optional_filters(
        genre_id=genre_id,
        year=year,
        runtime_min=runtime_min,
        runtime_max=runtime_max,
        country=country,
        sort=sort,
    )
    if keyword and filters:
        raise ValueError("Use either a keyword or Filmo browse filters, not both.")
    url = f"{base}/search?q={quote_plus(keyword)}" if keyword else f"{base}/movies"
    params = filters if not keyword else None
    results = []
    seen = set()
    visited = set()
    while url not in visited:
        visited.add(url)
        try:
            resp = GLOBAL_SESSION.get(
                url,
                params=params,
                headers={"Accept-Encoding": "gzip, deflate", "Referer": f"{base}/"},
                timeout=15,
            )
            resp.raise_for_status()
        except Exception as exc:
            if not keyword:
                raise
            logger.debug(f"filmo search failed for {keyword!r}: {exc}")
            return []
        previous_count = len(results)
        for result in _parse_filmo_cards(resp.text, base):
            if result["url"] not in seen:
                seen.add(result["url"])
                results.append(result)
        if keyword:
            return limit_results(results[:30], limit)
        next_link = re.search(
            r"<a\b(?=[^>]*\brel=[\"']next[\"'])[^>]*\bhref=[\"']([^\"']+)",
            resp.text,
            re.IGNORECASE,
        )
        if limit_reached(results, limit):
            break
        if len(results) == previous_count or not next_link:
            break
        url = urljoin(url, html_module.unescape(next_link.group(1)))
        params = None
    return limit_results(results, limit)


def _parse_filmo_cards(page, base):
    results = []
    seen = set()
    card_pattern = re.compile(
        r'<a\b[^>]*href=["\']([^"\']*/movies/[\w-]+)["\'][^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for match in card_pattern.finditer(page):
        movie_url, card = match.groups()
        movie_url = urljoin(base, movie_url)
        if movie_url in seen:
            continue

        title_match = re.search(
            r'class=["\'][^"\']*(?:popular-spotlight-card__title|movie-poster-grid-card__title)[^"\']*["\'][^>]*>(.*?)</',
            card,
            re.IGNORECASE | re.DOTALL,
        )
        if not title_match:
            continue
        title = html_module.unescape(
            re.sub(r"<[^>]+>", "", title_match.group(1))
        ).strip()
        if not title:
            continue

        poster = ""
        image_match = re.search(r'<img\b[^>]*\bsrc=["\']([^"\']+)', card, re.IGNORECASE)
        if image_match:
            poster = urljoin(base, html_module.unescape(image_match.group(1)))

        seen.add(movie_url)
        results.append({"title": title, "url": movie_url, "poster_url": poster})

    return results


def fetch_kinox_genres():
    """Fetch current genre slugs and names from Kinox's genre menu."""
    from .models.kinox.series import KINOX_DOMAIN

    base = f"https://{KINOX_DOMAIN}"
    response = GLOBAL_SESSION.get(
        f"{base}/",
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Encoding": "gzip, deflate",
        },
        timeout=15,
    )
    response.raise_for_status()
    return _unique_genres(
        # Each entry ends in a span with its title count, and a few carry
        # nothing else, so those fall back to the slug as their name.
        (slug, re.sub(r"<span\b.*?</span>", "", label, flags=re.DOTALL))
        for slug, label in re.findall(
            r'<a\b[^>]*href=["\'][^"\']*?/Genre/([^"\'/?#]+)["\'][^>]*>(.*?)</a>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        )
    )


def _kinox_card_title(block):
    # Quotes can truncate the title attribute, but the heading is sometimes empty.
    for pattern in (r"<h1>(.*?)</h1>", r'title="([^"]+)"'):
        match = re.search(pattern, block, re.DOTALL | re.IGNORECASE)
        if match:
            title = html_module.unescape(re.sub(r"<[^>]+>", "", match.group(1)))
            title = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip()
            if title:
                return title
    return ""


def _parse_kinox_cards(page, base):
    """Parse the Kinox movie cards of a search, genre or browse page."""
    results = []
    seen = set()
    for block in page.split('class="Opt leftOpt Headlne"')[1:]:
        href = re.search(r'href="([^"]+)"', block, re.IGNORECASE)
        if not href:
            continue
        movie_url = href.group(1).strip()
        if "/Stream/" not in movie_url:
            continue
        if movie_url.startswith("/"):
            movie_url = base + movie_url
        if movie_url in seen:
            continue
        title = _kinox_card_title(block)
        if not title:
            continue
        seen.add(movie_url)

        poster = ""
        pm = re.search(
            r'<div class="Thumb"><img[^>]*src="([^"]+)"', block, re.IGNORECASE
        )
        if pm:
            poster = pm.group(1).strip()
            if poster.startswith("/"):
                poster = base + poster

        results.append(
            {
                "title": title,
                "url": movie_url,
                "poster_url": poster,
            }
        )
    return results


def query_kinox(keyword="", *, genre=None, limit=None):
    """Search Kinox by keyword, or fetch a genre's Top 100 in site order."""
    validate_limit(limit)
    if limit == 0:
        return []
    from .models.kinox.series import KINOX_DOMAIN

    base = f"https://{KINOX_DOMAIN}"
    if genre and keyword:
        raise ValueError("Use either a keyword or a genre, not both.")
    url = (
        f"{base}/Genre/{quote(genre, safe='')}/Popular"
        if genre
        else f"{base}/Search.html?q={quote_plus(keyword)}"
    )
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept-Encoding": "gzip, deflate",
        "Referer": f"{base}/",
    }
    try:
        resp = GLOBAL_SESSION.get(
            url,
            headers=headers,
            timeout=15,
        )
        resp.raise_for_status()
    except Exception as exc:
        if genre:
            raise
        logger.debug(f"kinox search failed for {keyword!r}: {exc}")
        return []

    page = resp.text
    if genre:
        params_match = re.search(
            r"<input\b(?=[^>]*\bid=[\"']ListParams[\"'])[^>]*\bvalue=[\"']([^\"']*)",
            page,
            re.IGNORECASE,
        )
        if params_match:
            # Genre pages load their cards via AJAX; no browser cookies are needed.
            params = json.loads(html_module.unescape(params_match.group(1)))
            params["Length"] = min(limit, 100) if limit is not None else 100
            resp = GLOBAL_SESSION.post(
                f"{base}/aGET/List/",
                data={
                    "Page": 1,
                    "Per_Page": params["Length"],
                    "ListMode": "cover",
                    "additional": json.dumps(params),
                    "iDisplayStart": 0,
                    "iDisplayLength": params["Length"],
                },
                headers={**headers, "Referer": url},
                timeout=15,
            )
            resp.raise_for_status()
            page = resp.json().get("Content")
            if not isinstance(page, str):
                raise RuntimeError("Kinox did not return a movie list.")

    results = _parse_kinox_cards(page, base)
    if genre and not results:
        seen = set()
        for cell in re.findall(
            r'<td\b[^>]*class=["\'][^"\']*\bTitle\b[^"\']*["\'][^>]*>(.*?)</td>',
            page,
            re.IGNORECASE | re.DOTALL,
        ):
            match = re.search(
                r'<a\b[^>]*href=["\']([^"\']*/Stream/[^"\']+)["\'][^>]*>(.*?)</a>',
                cell,
                re.IGNORECASE | re.DOTALL,
            )
            if not match:
                continue
            url = urljoin(base, html_module.unescape(match.group(1)))
            title = html_module.unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
            if title and url not in seen:
                seen.add(url)
                results.append({"title": title, "url": url, "poster_url": ""})
    return limit_results(results[:100] if genre else results[:30], limit)


_bs_index_cache = None


def fetch_burningseries_genres():
    """Genre names off the BurningSeries index, in the site's own order.

    query_burningseries() takes these names as its genre, and the index they
    come from is the same one it searches, fetched once per process.
    """
    global _bs_index_cache
    if _bs_index_cache is None:
        from .models.burningseries.series import bs_get_with_fallback

        _bs_index_cache = bs_get_with_fallback("/andere-serien")
    return _unique_genres(
        (name, name)
        for name in re.findall(
            r'<div\s+class=["\']genre["\']>\s*<span>\s*<strong>(.*?)</strong>',
            _bs_index_cache,
            re.IGNORECASE | re.DOTALL,
        )
    )


def query_burningseries(keyword="", *, genre=None, limit=None):
    """Search the cached BurningSeries index, optionally within a genre name.

    Genre names are case-insensitive and can be combined with a keyword.
    Genre searches return all matches; plain keyword searches return up to 30.
    """
    validate_limit(limit)
    if limit == 0:
        return []
    from .models.burningseries.series import bs_current_base, bs_get_with_fallback

    global _bs_index_cache
    if _bs_index_cache is None:
        try:
            _bs_index_cache = bs_get_with_fallback("/andere-serien")
        except Exception as exc:
            if genre:
                raise
            logger.debug(f"burning-series index fetch failed: {exc}")
            return []

    index = _bs_index_cache
    if genre:
        for name, entries in re.findall(
            r'<div\s+class=["\']genre["\']>\s*<span>\s*<strong>(.*?)</strong>'
            r"\s*</span>\s*<ul>(.*?)</ul>",
            index,
            re.IGNORECASE | re.DOTALL,
        ):
            if (
                html_module.unescape(name).strip().casefold()
                == genre.strip().casefold()
            ):
                index = entries
                break
        else:
            raise ValueError(f"BurningSeries genre not available: {genre}")

    base = bs_current_base()
    keyword_lower = keyword.lower()
    results = []
    seen = set()
    for m in re.finditer(
        r'<a[^>]*href=["\']/?(serie/([^"\'/]+))["\'][^>]*>(.*?)</a>',
        index,
        re.IGNORECASE | re.DOTALL,
    ):
        slug = m.group(2)
        text = html_module.unescape(re.sub(r"<[^>]+>", "", m.group(3)).strip())
        if not text or slug in seen:
            continue
        if keyword_lower in text.lower() or keyword_lower in slug.lower():
            seen.add(slug)
            results.append(
                {"title": text, "url": f"{base}/serie/{slug}", "poster_url": ""}
            )

    results.sort(key=lambda item: _relevance_score(item["title"], keyword))
    return limit_results(results if genre else results[:30], limit)


def fetch_filmpalast_movies():
    """Fetch the newest movies from filmpalast.to for the browse grid."""
    base = "https://filmpalast.to"
    try:
        resp = GLOBAL_SESSION.get(
            f"{base}/movies/new/page/1",
            headers={"Accept-Encoding": "gzip, deflate", "Referer": f"{base}/"},
            timeout=15,
        )
        resp.raise_for_status()
    except Exception as exc:
        logger.debug(f"filmpalast browse failed: {exc}")
        return None

    results = _parse_filmpalast_cards(resp.text, base)
    return [{**result, "genre": ""} for result in results[:30]]


def fetch_filmo_movies():
    """Fetch the newest movies from filmo.to for the browse grid."""
    try:
        results = query_filmo(limit=30)
    except Exception as exc:
        logger.debug(f"filmo browse failed: {exc}")
        return None
    return [{**result, "genre": ""} for result in results]


def fetch_kinox_movies():
    """Fetch the newest cinema movies from kinox for the browse grid."""
    from .models.kinox.series import KINOX_DOMAIN

    base = f"https://{KINOX_DOMAIN}"
    try:
        resp = GLOBAL_SESSION.get(
            f"{base}/Kino-Filme.html",
            headers={"Accept-Encoding": "gzip, deflate", "Referer": f"{base}/"},
            timeout=15,
        )
        resp.raise_for_status()
    except Exception as exc:
        logger.debug(f"kinox browse failed: {exc}")
        return None

    results = _parse_kinox_cards(resp.text, base)
    return [{**result, "genre": ""} for result in results][:30]


def _bs_cover(session, base, slug):
    """Fetch a burning-series series page and return its cover URL (or '')."""
    try:
        resp = session.get(
            f"{base}/serie/{slug}",
            headers={
                "Accept-Encoding": "gzip, deflate",
                "User-Agent": DEFAULT_USER_AGENT,
            },
            timeout=8,
        )
        html = resp.text
    except Exception:
        return ""
    m = re.search(
        r'<img[^>]*src="([^"]*/cover/[^"]+\.(?:jpg|jpeg|png|webp))"',
        html,
        re.IGNORECASE,
    )
    if not m:
        return ""
    poster = m.group(1).strip()
    if poster.startswith("//"):
        return "https:" + poster
    if poster.startswith("/"):
        return base + poster
    return poster


def fetch_burningseries_series():
    """Fetch recently updated series from the burning-series homepage.

    burning-series has no listing page with inline covers, so the covers are
    fetched from each series page concurrently here (once, then cached by the
    browse layer). A dedicated plain session is used for the fan-out because the
    shared GLOBAL_SESSION serialises requests through its DoH resolver, which
    turned this into an ~18 s wait instead of well under a second.
    """
    from concurrent.futures import ThreadPoolExecutor

    from .models.burningseries.series import bs_current_base, bs_get_with_fallback

    try:
        html = bs_get_with_fallback("/")
    except Exception as exc:
        logger.debug(f"burning-series browse failed: {exc}")
        return None

    base = bs_current_base()
    items = []
    seen = set()
    # Homepage lists the latest episodes; each carries the series slug + title.
    for m in re.finditer(
        r'<a[^>]*href="/?serie/([^"/]+)[^"]*"[^>]*title="([^"]+)"', html, re.IGNORECASE
    ):
        slug = m.group(1)
        if slug in seen:
            continue
        seen.add(slug)
        title = html_module.unescape(m.group(2).split("|")[0].split(":")[0].strip())
        items.append({"slug": slug, "title": title})
        if len(items) >= 12:
            break

    # Fetch covers truly in parallel (plain session, OS DNS) so the grid is
    # ready in one short wait rather than trickling in.
    cover_session = niquests.Session()
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            covers = list(
                pool.map(
                    lambda s: _bs_cover(cover_session, base, s),
                    [it["slug"] for it in items],
                )
            )
    finally:
        try:
            cover_session.close()
        except Exception:
            pass

    return [
        {
            "title": it["title"],
            "url": f"{base}/serie/{it['slug']}",
            "poster_url": cover,
            "genre": "",
        }
        for it, cover in zip(items, covers)
    ]


def search(is_aniworld=None):
    """Prompt user for a search keyword and return a single series URL using a curses menu."""
    import curses

    display_ascii_art()

    use_random = os.getenv("ANIWORLD_RANDOM_ANIME", "0") == "1"

    if is_aniworld is None:
        is_aniworld = os.getenv("ANIWORLD_USE_STO_SEARCH", "0") != "1"

    # print(f"Using {'Aniworld' if is_aniworld else 'serienstream.to'} for search results.\n")

    base_url = "https://aniworld.to" if is_aniworld else "https://serienstream.to"
    query_fn = query if is_aniworld else query_s_to

    if use_random:
        result = random_anime()
        if result:
            logger.debug(f"Random anime selected: {result}")
            return result
        else:
            logger.error("Failed to get random anime. Please try again.")
            return None

    while True:
        try:
            keyword = input("\nSearch for a series: ").strip()
        except EOFError:
            return None
        if not keyword:
            logger.error("No keyword entered, aborting search.")
            return None

        results = query_fn(keyword)

        if not results:
            logger.error("No results found. Please try again.")
            continue

        if isinstance(results, dict):
            results = [results]
        elif isinstance(results, str):
            return results

        logger.debug(results)

        if is_aniworld:
            stream_pattern = re.compile(
                r"^/anime/stream/[a-zA-Z0-9\-]+/?$", re.IGNORECASE
            )
        else:
            stream_pattern = re.compile(
                r"^/serie/(stream/)?[a-zA-Z0-9\-]+/?$", re.IGNORECASE
            )

        stream_results = [
            item for item in results if stream_pattern.match(item.get("link") or "")
        ]

        if not stream_results:
            logger.error("No streamable series found. Please try again.")
            continue

        if len(stream_results) == 1:
            selected_item = stream_results[0]
            title = selected_item.get("title") or selected_item.get(
                "name", "Unknown Title"
            )
            logger.debug(f"Auto-selected: {title}")
            return f"{base_url}{selected_item['link']}"

        def menu_wrapper(stdscr, stream_results=stream_results):
            curses.start_color()
            curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)
            selected_item = _curses_menu(stdscr, stream_results)
            return f"{base_url}{selected_item['link']}"

        return curses.wrapper(menu_wrapper)


def _moflix_json(endpoint):
    from .models.moflix_stream.http import (
        BASE_URL,
        get_response,
        parse_csrf_token,
        parse_json,
    )

    page = get_response(BASE_URL + "/")
    csrf = parse_csrf_token(page)
    response = get_response(BASE_URL + endpoint, page.cookies, csrf)
    return parse_json(response)


def fetch_moflix_movies():
    from .models.moflix_stream.http import MoflixError

    data = _moflix_json("/api/v1/titles?perPage=24&orderBy=createdAt&orderDir=desc")
    pagination = data.get("pagination")
    if not isinstance(pagination, dict) or not isinstance(pagination.get("data"), list):
        raise MoflixError("Moflix returned an invalid title list.")
    results = []
    for item in pagination["data"]:
        if not isinstance(item, dict) or not re.fullmatch(
            r"[0-9]+", str(item.get("id"))
        ):
            continue
        url = f"https://moflix-stream.xyz/titles/{item.get('id')}"
        title = item.get("name") or "Unknown"
        poster = item.get("poster") or ""
        if poster and not poster.startswith("http"):
            poster = "https://moflix-stream.xyz/" + poster.lstrip("/")
        results.append({"title": title, "url": url, "poster_url": poster})
    return results


def fetch_moflix_genres():
    """Discover genres from Moflix's public recommendation API."""
    from .models.moflix_stream.http import MoflixError

    data = _moflix_json(
        "/api/v1/moflix/recommendations?route=genre&mediaType=all&limit=1"
    )
    genres = data.get("genres")
    if not isinstance(genres, list) or not all(
        isinstance(name, str) for name in genres
    ):
        raise MoflixError("Moflix returned an invalid genre list.")
    return [{"name": name, "slug": name} for name in genres]


def query_moflix(keyword="", *, genre=None, limit=None):
    """Search titles, or browse up to 12 genre recommendations."""
    from .models.moflix_stream.http import MoflixError

    validate_limit(limit)
    if limit == 0:
        return []
    if genre not in (None, ""):
        if keyword.strip():
            raise ValueError("Use either a keyword or a Moflix genre, not both.")
        endpoint = (
            "/api/v1/moflix/recommendations?route=genre&mediaType=all&genres="
            + quote(str(genre), safe="")
        )
        # Recommendations have no pagination and reject limits above 12.
        # The Web UI asks for 31 to detect whether another page follows.
        endpoint += f"&limit={min(limit, 12) if limit is not None else 12}"
        data = _moflix_json(endpoint)
        items = data.get("titles")
    else:
        keyword = keyword.strip()
        if not keyword:
            return []
        data = _moflix_json(f"/api/v1/search/{quote(keyword, safe='')}")
        items = data.get("results")
    if not isinstance(items, list):
        raise MoflixError("Moflix returned an invalid search result list.")
    results = []
    for item in items:
        # The search API also returns people. Their IDs cannot be opened
        # through /titles/ and would produce a 404 in the detail view.
        if not isinstance(item, dict):
            continue
        if genre in (None, "") and item.get("model_type") != "title":
            continue
        title_id = item.get("id")
        if not str(title_id).isdigit():
            continue
        url = f"https://moflix-stream.xyz/titles/{title_id}"
        title = item.get("name") or "Unknown"
        poster = item.get("poster") or ""
        if poster and not poster.startswith("http"):
            poster = "https://moflix-stream.xyz/" + poster.lstrip("/")
        results.append({"title": title, "url": url, "poster_url": poster})
    return limit_results(results, limit)


def query_hanime(keyword="", *, genre=None, sort=None, limit=24):
    """Search Hanime videos or browse one genre page."""
    from .extractors.provider.hanime_tv import search_hanime

    return search_hanime(keyword, limit=limit, genre=genre, sort=sort)


def fetch_hanime_genres():
    """Return Hanime's current genres as name/slug entries."""
    from .extractors.provider.hanime_tv import fetch_hanime_genres as fetch

    return [{"name": tag, "slug": tag} for tag in fetch()]


def query_mangafire(keyword="", *, genre=None, sort=None, limit=20):
    """Search MangaFire titles with optional genre and sorting filters."""
    from .models.mangafire_to.series import search_series

    return search_series(keyword, genre=genre, sort=sort, limit=limit)


def fetch_mangafire_genres():
    """Return MangaFire's current genres as name/slug entries, keeping IDs."""
    from .models.mangafire_to.series import fetch_mangafire_genres as fetch

    return [{**item, "slug": str(item["id"])} for item in fetch()]


def _query_nhplayer_site(base, keyword, limit, animeid=False):
    from .models.hentai_tv.http import get_response

    validate_limit(limit)
    if limit == 0 or not keyword.strip():
        return []
    response = get_response(
        base + "/api/search", params={"q": keyword.strip(), "limit": limit or 1000}
    )
    results = []
    seen = set()
    for item in response.json().get("videos", []):
        slug = item.get("slug")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        path = f"/{item['wpId']}/{slug}" if animeid and item.get("wpId") else f"/{slug}"
        if not animeid:
            path = f"/hentai/{slug}"
        url = base + path
        results.append(
            {
                "title": f"{item.get('title') or slug} Episode {item.get('ep', 1)}",
                "url": url,
                "link": url,
                "poster": urljoin(base, item["cover"]) if item.get("cover") else "",
            }
        )
    return limit_results(results, limit)


def query_hentai_tv(keyword, *, limit=30):
    """Search hentai.tv episodes; result URLs can be passed directly to the CLI."""
    return _query_nhplayer_site("https://hentai.tv", keyword, limit)


def query_animeidhentai(keyword, *, limit=30):
    """Search AnimeID episodes, including the legacy numeric-ID URL form."""
    return _query_nhplayer_site(
        "https://animeidhentai.com", keyword, limit, animeid=True
    )


def query_hentaihaven(keyword, *, limit=30):
    """Search HentaiHaven titles, excluding unrelated catalogue results."""
    from .models.hentai_tv.http import get_response

    validate_limit(limit)
    if limit == 0 or not keyword.strip():
        return []
    base = "https://hentaihaven.xxx"
    results = []
    seen = set()
    for page in range(1, MAX_PAGES + 1):
        payload = get_response(
            base + "/api/manga/",
            params={
                "search": keyword.strip(),
                "live": "1",
                "locale": "en",
                "per_page": 24,
                "page": page,
                "orderby": "date",
                "order": "desc",
            },
        ).json()
        items = payload.get("data", [])
        fresh = False
        for item in items:
            slug = item.get("slug")
            if not slug or slug in seen:
                continue
            fresh = True
            seen.add(slug)
            title = html_module.unescape(item.get("title", {}).get("rendered", slug))
            if not all(word in title.casefold() for word in keyword.casefold().split()):
                continue
            url = f"{base}/watch/{slug}/"
            poster = item.get("meta", {}).get("vraven_remote_thumbnail", "")
            results.append(
                {
                    "title": title,
                    "url": url,
                    "link": url,
                    "poster": urljoin("https://img.hentaihaven.xxx/", poster)
                    if poster
                    else "",
                }
            )
            if limit_reached(results, limit):
                return results
        if not fresh or page >= payload.get("totalPages", 1):
            break
    return results


if __name__ == "__main__":
    print("New series:", fetch_new_series())
    print("Popular series:", fetch_popular_series())
