from types import SimpleNamespace

import niquests
import pytest

from aniworld import search
from aniworld.models.kinox import series


def test_top_100_preserves_ranking_and_uses_configured_domain(monkeypatch):
    calls = []
    monkeypatch.setattr(series, "KINOX_DOMAIN", "kinox.example")
    rows = [
        f'<tr><td class="Title"><a href="/Stream/movie-{n}.html">Movie {n}</a></td></tr>'
        for n in range(100)
    ]

    def get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            text="<table>" + "".join(rows + rows[:1]) + "</table>",
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)
    results = search.query_kinox(genre="Sci-Fi")
    assert calls == ["https://kinox.example/Genre/Sci-Fi/Popular"]
    assert [r["title"] for r in results] == [f"Movie {n}" for n in range(100)]
    assert results[0]["url"] == "https://kinox.example/Stream/movie-0.html"


def test_unknown_genre_is_requested_and_http_error_propagates(monkeypatch):
    calls = []
    response = niquests.Response()
    response.status_code = 404

    def get(url, **kwargs):
        calls.append(url)
        return response

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)
    with pytest.raises(niquests.exceptions.HTTPError):
        search.query_kinox(genre="New Genre")
    assert calls[0].endswith("/Genre/New%20Genre/Popular")


def test_keyword_and_genre_are_exclusive():
    with pytest.raises(ValueError, match="either a keyword"):
        search.query_kinox("example", genre="Action")


def test_ajax_top_100_uses_runtime_genre_and_default_headers(monkeypatch):
    import json

    page = '<input id="ListParams" value="{&quot;fGenre&quot;:&quot;new-id&quot;,&quot;Length&quot;:60,&quot;iSortCol_0&quot;:6,&quot;sSortDir_0&quot;:&quot;desc&quot;}">'
    calls = []
    monkeypatch.setattr(series, "KINOX_DOMAIN", "kinox.to")
    monkeypatch.setattr(
        search.GLOBAL_SESSION,
        "get",
        lambda *a, **k: SimpleNamespace(text=page, raise_for_status=lambda: None),
    )

    def post(url, **kwargs):
        calls.append((url, kwargs))
        content = "".join(
            f'<div class="Opt leftOpt Headlne"><a title="Movie {n}" href="/Stream/movie-{n}.html"><h1>Movie {n}</h1></a></div>'
            for n in range(100)
        )
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"Total": 500, "Content": content},
        )

    monkeypatch.setattr(search.GLOBAL_SESSION, "post", post)
    results = search.query_kinox(genre="Action")
    assert [r["title"] for r in results] == [f"Movie {n}" for n in range(100)]
    url, request = calls[0]
    assert url == "https://kinox.to/aGET/List/"
    assert json.loads(request["data"]["additional"]) == {
        "fGenre": "new-id",
        "Length": 100,
        "iSortCol_0": 6,
        "sSortDir_0": "desc",
    }
    assert request["headers"]["User-Agent"] == search.DEFAULT_USER_AGENT
    assert request["headers"]["Referer"] == "https://kinox.to/Genre/Action/Popular"
    assert "Cookie" not in request["headers"]


def test_genres_come_from_the_genre_menu(monkeypatch):
    calls = []
    monkeypatch.setattr(series, "KINOX_DOMAIN", "kinox.example")
    menu = (
        '<a href="/Genre/Action">Action<span>3831</span></a>'
        '<a href="/Genre/Sci-Fi">Science Fiction<span>30</span></a>'
        # a genre nobody filled in prints its count and nothing else
        '<a href="/Genre/Adult"><span>1</span></a>'
        '<a href="/Genre/Action">Duplicate</a>'
        '<a href="/Stream/movie-1.html">Not a genre</a>'
    )

    def get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(text=menu, raise_for_status=lambda: None)

    monkeypatch.setattr(search.GLOBAL_SESSION, "get", get)
    assert search.fetch_kinox_genres() == [
        {"name": "Action", "slug": "Action"},
        {"name": "Science Fiction", "slug": "Sci-Fi"},
        {"name": "Adult", "slug": "Adult"},
    ]
    assert calls == ["https://kinox.example/"]


def test_search_keeps_quotes_in_titles(monkeypatch):
    page = (
        '<div class="Opt leftOpt Headlne"><h1>Navigation</h1></div>'
        '<div class="Opt leftOpt Headlne"><a title="El Camino: Ein "Breaking Bad" Film"'
        ' href="/Stream/El_Camino_Ein_Breaking_Bad_Film.html">'
        '<h1>El Camino: Ein "Breaking Bad" Film</h1></a></div>'
    )
    monkeypatch.setattr(series, "KINOX_DOMAIN", "kinox.to")
    monkeypatch.setattr(
        search.GLOBAL_SESSION,
        "get",
        lambda *a, **k: SimpleNamespace(text=page, raise_for_status=lambda: None),
    )
    results = search.query_kinox("El Camino")
    assert [r["title"] for r in results] == ['El Camino: Ein "Breaking Bad" Film']


def test_page_reads_every_genre_and_the_language_flag():
    entry = series.KinoxSeries(
        "https://kinox.to/Stream/Johnny_English-Man_lebt_nur_dreimal.html"
    )
    entry._KinoxSeries__html = (
        '<meta property="og:title" content="Johnny English - Man lebt nur dreimal'
        ' (2018) Stream   online anschauen und downloaden auf Kinox - KinoS.TO">'
        '<div class="Opt rightOpt Flag"><img width="16" height="11" alt="language"'
        ' src="/gr/sys/lng/1.png"></div>'
        '<li class="DetailDat" title="Genre"><span class="Genre"></span>Action</li>'
        '<tr>\t<td class="Label" nowrap>Genre:</td>\t<td class="Value">'
        '<a href="/Genre/Action">Action</a> <a href="/Genre/Adventure">Adventure</a>'
        ' <a href="/Genre/Comedy">Komödie</a> </td></tr>'
    )
    assert entry.genres == ["Action", "Adventure", "Komödie"]
    assert entry.language_labels == ["German Dub"]


@pytest.mark.parametrize("heading", ["", "  ", "<span></span>", "&nbsp;"])
def test_empty_heading_uses_card_title(heading):
    page = (
        '<div class="Opt leftOpt Headlne"><a href="/Stream/Demo.html" '
        f'title="City &amp; Sea (2026)"><h1>{heading}</h1></a></div>'
    )
    results = search._parse_kinox_cards(page, "https://kinox.example")
    assert [item["title"] for item in results] == ["City & Sea"]
