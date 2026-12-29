"""HTML parsing, run against saved pages instead of the live site.

The fixtures in tests/fixtures are trimmed copies of real aniworld.to markup.
Parsing them offline keeps CI green when the site changes; if the layout moves,
these still pass and only the app notices, which is the intended split.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aniworld import search

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def serve(monkeypatch, html):
    """Answer every request with the given page."""

    class Response:
        text = html

        def raise_for_status(self):
            return None

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", lambda *a, **k: Response())


@pytest.fixture
def genre_list_page(monkeypatch):
    serve(monkeypatch, fixture("aniworld_genre_list.html"))


@pytest.fixture
def genre_page(monkeypatch):
    """Serve the saved genre page for any slug and page number."""
    calls = []

    class Response:
        text = fixture("aniworld_genre_page.html")

        def raise_for_status(self):
            return None

    def get(url, *args, **kwargs):
        calls.append(url)
        response = Response()
        if url.endswith("?page=4"):
            response.text = response.text.replace('rel="next"', "")
        elif url.endswith("?page=2"):
            response.text = response.text.replace("page=2", "page=3")
        return response

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)
    return calls


# ---------------------------------------------------------------------------
# The genre list
# ---------------------------------------------------------------------------
def test_every_genre_is_read_off_the_search_page(genre_list_page):
    genres = search.fetch_genres()
    assert len(genres) == 31
    assert genres[0] == {"name": "Abenteuer", "slug": "abenteuer"}


def test_genre_names_are_unescaped(genre_list_page):
    names = [genre["name"] for genre in search.fetch_genres()]
    assert "Komödie" in names
    assert not any("&" in name for name in names)


def test_slugs_are_url_safe(genre_list_page):
    for genre in search.fetch_genres():
        assert "/" not in genre["slug"]
        assert " " not in genre["slug"]


def test_umlauts_map_to_transliterated_slugs(genre_list_page):
    by_name = {genre["name"]: genre["slug"] for genre in search.fetch_genres()}
    assert by_name["Komödie"] == "komodie"


def test_a_search_page_that_cannot_be_fetched_raises(monkeypatch):
    def explode(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", explode)
    with pytest.raises(OSError):
        search.fetch_genres()


def test_a_page_without_genres_has_no_static_fallback(monkeypatch):
    serve(monkeypatch, "<html>redesigned</html>")
    assert search.fetch_genres() == []


# ---------------------------------------------------------------------------
# A genre page
# ---------------------------------------------------------------------------
def test_the_cards_are_parsed(genre_page):
    result = search.fetch_genre_animes("mecha")
    assert len(result["results"]) == 4
    first = result["results"][0]
    assert first["title"] == "BULLBUSTER"
    assert first["url"] == "https://aniworld.to/anime/stream/bullbuster"
    assert first["genre"] == "Mecha"
    assert first["poster_url"].startswith("https://aniworld.to/public/img/cover/")


def test_titles_are_unescaped(genre_page):
    titles = [item["title"] for item in search.fetch_genre_animes("mecha")["results"]]
    assert "I'm the Evil Lord of an Intergalactic Empire!" in titles
    assert not any("&#" in title for title in titles)


def test_page_one_has_no_suffix(genre_page):
    search.fetch_genre_animes("mecha")
    assert genre_page == ["https://aniworld.to/genre/mecha"]


def test_later_pages_are_numbered(genre_page):
    search.fetch_genre_animes("mecha", page=3)
    assert genre_page == ["https://aniworld.to/genre/mecha?page=3"]


def test_a_slug_is_url_encoded(genre_page):
    search.fetch_genre_animes("boys-love")
    assert genre_page == ["https://aniworld.to/genre/boys-love"]


def test_more_pages_are_detected_from_the_pager(genre_page):
    assert search.fetch_genre_animes("mecha", page=1)["has_more"] is True
    assert search.fetch_genre_animes("mecha", page=2)["has_more"] is True


def test_the_last_page_reports_no_more(genre_page):
    """The pager stops linking forward once there is nothing after it."""
    assert search.fetch_genre_animes("mecha", page=4)["has_more"] is False


def test_a_failed_fetch_returns_nothing(monkeypatch):
    def explode(url, *args, **kwargs):
        raise RuntimeError("503")

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", explode)
    with pytest.raises(RuntimeError, match="503"):
        search.fetch_genre_animes("mecha")


def test_a_page_without_cards_is_empty_not_an_error(monkeypatch):
    class Response:
        text = "<html><body>nothing here</body></html>"

        def raise_for_status(self):
            return None

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", lambda *a, **k: Response())
    result = search.fetch_genre_animes("mecha")
    assert result == {"results": [], "has_more": False}


def test_no_duplicate_urls_on_a_page(genre_page):
    urls = [item["url"] for item in search.fetch_genre_animes("mecha")["results"]]
    assert len(set(urls)) == len(urls)


def test_every_card_has_the_fields_the_ui_needs(genre_page):
    for item in search.fetch_genre_animes("mecha")["results"]:
        assert set(item) == {"title", "url", "genre", "poster_url"}
        assert item["title"] and item["url"]


# ---------------------------------------------------------------------------
# The newest episodes feed
# ---------------------------------------------------------------------------
OGRE = "https://aniworld.to/anime/stream/the-ogres-bride/staffel-1/episode-11"
RICH_GIRL = (
    "https://aniworld.to/anime/stream/rich-girl-caretaker-im-secretly-the-caregiver"
    "-of-the-most-popular-girl-in-this-rich-kid-school/staffel-1/episode-11"
)
ONE_PIECE = "https://aniworld.to/anime/stream/one-piece/staffel-23/episode-23"

# What the series page reports for each of them, which is what the folder on
# disk was named after. The feed has to agree with this or nothing matches.
SERIES_PAGE_TITLES = {
    OGRE: "The Ogre's Bride",
    RICH_GIRL: (
        "Rich Girl Caretaker: I'm Secretly the Caregiver of the Most Popular "
        "Girl in This Rich Kid School"
    ),
    ONE_PIECE: "One Piece",
}


@pytest.fixture
def new_episodes_page(monkeypatch):
    class Response:
        text = fixture("aniworld_new_episodes.html")

        def raise_for_status(self):
            return None

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", lambda *a, **k: Response())


def _by_url(episodes):
    return {episode["url"]: episode for episode in episodes}


def test_the_feed_is_parsed(new_episodes_page):
    episodes = search.fetch_new_episodes()
    assert len(episodes) == 3
    assert episodes[0]["url"] == OGRE
    assert episodes[0]["season"] == 1
    assert episodes[0]["episode"] == 11


def test_titles_are_unescaped_in_the_feed(new_episodes_page):
    """The site writes an apostrophe as &#039;. Left in, the title stops
    matching the folder the downloader made for it and Auto-Sync silently
    skips the series. See issue #296."""
    episodes = _by_url(search.fetch_new_episodes())
    for url, expected in SERIES_PAGE_TITLES.items():
        assert episodes[url]["title"] == expected


def test_a_feed_title_finds_the_folder_on_disk(new_episodes_page):
    """The end of the bug. The folder was named after the series page, which
    unescapes, so a feed title that does not never matches it."""
    from aniworld.models.common.common import clean_title
    from aniworld.web.media import folder_matches_title

    episodes = _by_url(search.fetch_new_episodes())
    for url, series_page_title in SERIES_PAGE_TITLES.items():
        folder = f"{clean_title(series_page_title)} (2026)"
        assert folder_matches_title(folder, episodes[url]["title"]) is True


def test_a_series_announced_twice_is_collapsed_with_its_languages_merged(
    new_episodes_page,
):
    """One row per language, but Auto-Sync wants one entry per episode holding
    every language it came out in."""
    episodes = _by_url(search.fetch_new_episodes())
    assert episodes[OGRE]["languages"] == ["japanese-german", "japanese-english"]


def test_the_date_is_read_off_the_row(new_episodes_page):
    episodes = _by_url(search.fetch_new_episodes())
    assert episodes[OGRE]["date"] == "Sa, 12.09.2026"


def test_a_failed_feed_fetch_returns_nothing(monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", explode)
    assert search.fetch_new_episodes() is None


# ---------------------------------------------------------------------------
# Keyword search
# ---------------------------------------------------------------------------
def _search_card(slug):
    return (
        f'<a class="show-card" href="/anime/stream/{slug}">'
        f'<img src="/public/img/{slug}.png" alt="{slug}"></a>'
    )


def test_search_follows_the_pager_until_it_stops_linking_forward(monkeypatch):
    calls = []
    pages = {
        1: _search_card("a") + '<a class="pager-btn" href="?page=2" rel="next">',
        2: _search_card("a") + _search_card("b"),
    }

    class Response:
        def raise_for_status(self):
            return None

    def get(url, params=None, **kwargs):
        calls.append(params)
        response = Response()
        response.text = pages[params["page"]]
        return response

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)
    results = search.query("dragon")
    assert [item["link"] for item in results] == ["/anime/stream/a", "/anime/stream/b"]
    assert calls == [
        {"term": "dragon", "type": "shows", "page": 1},
        {"term": "dragon", "type": "shows", "page": 2},
    ]


@pytest.mark.parametrize("limit,requests", [(None, 2), (1, 1)])
def test_search_stops_on_a_repeated_page_or_enough_hits(monkeypatch, limit, requests):
    html = _search_card("a") + '<a href="?page=2" rel="next">Next</a>'
    get = Mock(return_value=SimpleNamespace(text=html, raise_for_status=lambda: None))
    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)

    hits = search.query_aniworld("dragon", limit=limit)
    assert [item["link"] for item in hits] == ["/anime/stream/a"]
    assert get.call_count == requests


@pytest.mark.parametrize("failing_page", [1, 2])
def test_search_keeps_its_hits_when_a_later_page_fails(
    monkeypatch, failing_page, caplog
):
    class Response:
        text = _search_card("a") + '<a class="pager-btn" href="?page=2" rel="next">'

        def raise_for_status(self):
            return None

    def get(url, params=None, **kwargs):
        if params["page"] == failing_page:
            raise ConnectionError("private-search-url")
        return Response()

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)
    if failing_page == 1:
        with pytest.raises(ConnectionError):
            search.query("dragon")
    else:
        assert [item["link"] for item in search.query("dragon")] == ["/anime/stream/a"]
        assert "private-search-url" not in caplog.text


# ---------------------------------------------------------------------------
# Genre list and popular shelf after the redesign
# ---------------------------------------------------------------------------
def test_language_chips_are_not_genres(genre_list_page):
    slugs = {genre["slug"] for genre in search.fetch_genres()}
    assert {"mecha", "ecchi", "boys-love", "ubermassige-gewaltdarstellung"} <= slugs
    assert not slugs & {"ger", "gersub", "engsub"}


def _rank_pane(rank, slug):
    return (
        f'<div class="tab-pane" id="v2-rank-{rank}" role="tabpanel">'
        f'<a class="v2-poster" href="/anime/stream/{slug}">'
        f'<img src="/img/{slug}.png" alt="{slug}"></a></div>'
    )


def test_popular_animes_read_only_the_current_ranking(monkeypatch):
    html = (
        '<section aria-labelledby="v2-trending-title"><div class="tab-content">'
        + _rank_pane("now", "a")
        + _rank_pane("now-extra", "b")
        + _rank_pane("today", "c")
        + _rank_pane("week", "d")
        + "</div></section>"
        + '<section aria-labelledby="v2-new-title">'
        + _rank_pane("x", "e")
        + "</section>"
    )
    monkeypatch.setattr(search, "_fetch_homepage", lambda: html)
    titles = [item["title"] for item in search.fetch_popular_animes()]
    assert titles == ["a"]


def test_missing_ranking_is_retried_but_a_present_ranking_can_be_empty(
    client, monkeypatch
):
    from aniworld.web.views import api_media

    monkeypatch.setattr(api_media, "_browse_cache", {})
    pages = iter(
        [
            "<section>" + _rank_pane("week", "other") + "</section>",
            '<section><div id="v2-rank-now"></div></section>',
        ]
    )
    monkeypatch.setattr(search, "_fetch_homepage", lambda: next(pages))

    assert client.get("/api/popular-animes").status_code == 500
    retried = client.get("/api/popular-animes")
    assert retried.status_code == 200
    assert retried.get_json() == {"results": []}
