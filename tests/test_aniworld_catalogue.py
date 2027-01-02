"""Compatibility checks for the current AniWorld catalogue and episode markup."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from niquests import Response
from niquests.exceptions import HTTPError

from aniworld import search
from aniworld.config import GLOBAL_SESSION
from aniworld.models import AniworldEpisode, AniworldSeason, AniworldSeries
from aniworld.models.common import http
from aniworld.models.common.http import CaptchaRequired
from aniworld.playwright import captcha
from aniworld.providers import normalize_url

SERIES = "https://aniworld.to/anime/example"
LEGACY = "https://aniworld.to/anime/stream/example"


def _response(html, url=""):
    return SimpleNamespace(
        text=html, url=url, status_code=200, raise_for_status=lambda: None
    )


def test_current_series_metadata_and_seasons(monkeypatch):
    monkeypatch.setattr(
        GLOBAL_SESSION,
        "get",
        lambda url, **kwargs: _response(
            """
            <h1 class="series-hero__title fw-bold">Example &amp; Friends</h1>
            <div class="series-hero__poster">
              <img src="/placeholder.gif" data-src="/media/channel/example.jpg">
            </div>
            <p class="series-hero__meta">
              <a href="/jahr/2021">2021</a> – <a href="/jahr/2025">2025</a>
              FSK 12 <a href="https://www.imdb.com/title/tt1234567/">IMDb</a>
              <a href="/genre/action">Action</a>
              <span title="94 % von 10 Bewertungen mögen die Serie">94 %</span>
            </p>
            <p class="series-desc"><span data-desc-body>A description.</span></p>
            <div class="series-desc__extra">
              <a href="/regisseur/a">A</a>
              <a href="/schauspieler/b">B</a>
              <a href="/produzent/c">C</a>
              <a href="/land/japan">Japan</a>
            </div>
            <nav id="season-nav">
              <a href="/anime/example/staffel-0">Filme</a>
              <a href="/anime/example/staffel-1">1</a>
              <a href="/anime/example/staffel-2">2</a>
              <a href="/anime/another-title/staffel-5">Different title</a>
            </nav>
            """
        ),
    )
    series = AniworldSeries(SERIES)
    assert series.url == LEGACY
    assert series.title == "Example & Friends"
    assert series.description == "A description."
    assert series.poster_url == "https://aniworld.to/media/channel/example.jpg"
    assert series.genres == ["Action"]
    assert series.release_year == "2021-2025"
    assert (series.directors, series.actors, series.producer) == (["A"], ["B"], "C")
    assert (series.country, series.age_rating, series.rating) == ("Japan", "12", "94%")
    assert series.imdb == "tt1234567"
    assert series.has_movies is True
    assert [season.season_number for season in series.seasons] == [1, 2, 0]
    assert series.season_count == 2


@pytest.mark.parametrize("imdb", ["tt1234567", None])
def test_series_api_returns_imdb_id_or_null(client, monkeypatch, imdb):
    imdb_link = f'<a href="https://www.imdb.com/title/{imdb}/">IMDb</a>' if imdb else ""
    monkeypatch.setattr(
        GLOBAL_SESSION,
        "get",
        lambda url, **kwargs: _response(
            '<h1 class="series-hero__title">Example</h1>'
            f'<p class="series-hero__meta">{imdb_link}</p>'
        ),
    )

    response = client.get("/api/series", query_string={"url": LEGACY})

    assert response.status_code == 200
    assert response.json["title"] == "Example"
    assert response.json["imdb"] == imdb


@pytest.mark.parametrize("series_url", [SERIES, LEGACY])
def test_current_movie_row_preserves_the_download_identity(monkeypatch, series_url):
    monkeypatch.setattr(
        GLOBAL_SESSION,
        "get",
        lambda url, **kwargs: _response(
            """
            <tr class="episode-row" onclick="window.location='/anime/example/staffel-0/episode-1'">
              <strong class="episode-title-ger">Der Film</strong>
              <span class="episode-title-eng">The Movie</span>
              <span class="lang-chip lang-chip--sub">
                <svg><use href="#icon-flag-german"></use></svg>
              </span>
            </tr>
            """
        ),
    )
    season = AniworldSeason(f"{series_url}/staffel-0")
    movie_url = f"{LEGACY}/filme/film-1"
    assert normalize_url(f"{series_url}/staffel-0/episode-1") == movie_url
    assert season.url == f"{LEGACY}/filme"
    assert season.are_movies and season.episode_count == 1
    assert season.episode_languages == {movie_url: ("German Sub",)}
    movie = season.episodes[0]
    assert (movie.url, movie.is_movie) == (movie_url, True)
    assert (movie.title_de, movie.title_en) == ("Der Film", "The Movie")


def test_current_episode_hoster_buttons_and_verification(monkeypatch):
    episode_url = f"{SERIES}/staffel-1/episode-1"
    model = AniworldEpisode(
        episode_url, selected_language="German Sub", selected_provider="VOE"
    )
    entry = "https://aniworld.to/r?t=placeholder&view=1"
    player_calls = []

    def get(url, **kwargs):
        if url == entry:
            player_calls.append(url)
            return _response("", url=url)
        return _response(
            """
            <h1 class="episode-title">
              <span class="episode-title__main">Folge 1</span>
              <span class="episode-title__alt">Episode 1</span>
            </h1>
            <button data-provider-name="VOE" data-language-id="3"
                    data-play-url="/r?t=placeholder&amp;view=1"></button>
            <button data-language-id="2" data-play-url="/r?t=other"
                    data-provider-name="Vidmoly"></button>
            """
        )

    monkeypatch.setattr(GLOBAL_SESSION, "get", get)
    assert (model.title_de, model.title_en) == ("Folge 1", "Episode 1")
    assert model.available_providers("English Sub") == ("Vidmoly",)
    assert model.redirect_url == entry
    for _ in range(2):
        with pytest.raises(CaptchaRequired, match="verification page"):
            _ = model.provider_url
    assert len(player_calls) == 2


@pytest.mark.parametrize("saved_login", [False, True], ids=["guest", "saved-login"])
def test_aniworld_bridge_returns_the_manually_opened_provider(monkeypatch, saved_login):
    episode_url = f"{SERIES}/staffel-1/episode-1"
    redirect = "https://aniworld.to/r?t=placeholder"
    embed = "https://voe.sx/e/sample"
    episode = AniworldEpisode(
        episode_url, selected_language="German Dub", selected_provider="VOE"
    )
    episode._AniworldEpisode__html = (
        '<button data-play-url="/r?t=placeholder"'
        ' data-provider-name="VOE" data-language-id="1"></button>'
    )
    if saved_login:
        monkeypatch.setenv("ANIWORLD_ANIWORLD_REMEMBER_TOKEN", "test-token")
        response = Response()
        response.url = redirect
        response.status_code = 302
        response.headers["Location"] = embed
        account = Mock(get=Mock(return_value=response))
        monkeypatch.setattr(
            http, "new_http_session", lambda headers: nullcontext(account)
        )

    # The hoster can redirect the signed-in request back to a player bridge.
    monkeypatch.setattr(
        GLOBAL_SESSION,
        "get",
        lambda *a, **k: _response("type: 'frameBridge'", redirect),
    )
    calls = []

    def verified(*args):
        calls.append(args)
        return embed

    monkeypatch.setattr(captcha, "wait_for_player", verified)
    assert episode.provider_url == embed
    assert episode.provider_url == embed
    assert calls == [(episode_url, "VOE", "German Dub", "1")]


CHALLENGE = {"cf-mitigated": "challenge"}
DDOS_GUARD = (
    "<title>DDoS-Guard</title>"
    '<h1 id="ddg-l10n-title">Checking your browser before accessing aniworld.to</h1>'
)


@pytest.mark.parametrize("route", ["guest", "saved-login", "back-from-hoster"])
@pytest.mark.parametrize(
    "status, body",
    [
        (403, DDOS_GUARD),
        (200, DDOS_GUARD),
        (503, '<h1 id="ddg-l10n-title"></h1><img id="ddg-img-loading">'),
    ],
)
def test_aniworld_player_browser_check_opens_the_selected_track(
    monkeypatch, route, status, body
):
    episode_url = f"{SERIES}/staffel-1/episode-5"
    redirect = "https://aniworld.to/r?t=placeholder"
    embed = "https://vidmoly.biz/embed-sample.html"
    episode = AniworldEpisode(
        episode_url, selected_language="German Sub", selected_provider="Vidmoly"
    )
    episode._AniworldEpisode__html = (
        '<button data-play-url="/r?t=placeholder"'
        ' data-provider-name="Vidmoly" data-language-id="3"></button>'
    )
    check = Response()
    check.url, check.status_code = redirect, status
    check._content = body.encode()
    public_get = Mock(return_value=check)
    monkeypatch.setattr(GLOBAL_SESSION, "get", public_get)
    if route != "guest":
        monkeypatch.setenv("ANIWORLD_ANIWORLD_REMEMBER_TOKEN", "test-token")
        initial = check
        if route == "back-from-hoster":
            initial = Response()
            initial.url, initial.status_code = redirect, 302
            initial.headers["Location"] = embed
        account = Mock(get=Mock(return_value=initial))
        monkeypatch.setattr(http, "new_http_session", lambda _: nullcontext(account))

    browser = Mock(return_value=embed)
    monkeypatch.setattr(captcha, "wait_for_player", browser)
    assert episode.provider_url == embed
    assert episode.provider_url == embed
    browser.assert_called_once_with(episode_url, "Vidmoly", "German Sub", "3")
    if route == "saved-login":
        public_get.assert_not_called()
    else:
        public_get.assert_called_once_with(
            redirect if route == "guest" else embed, timeout=15
        )


@pytest.mark.parametrize(
    "url, body",
    [
        ("https://aniworld.to/r?t=x", "Forbidden"),
        ("https://aniworld.to/r?t=x", "<title>DDoS-Guard</title>Access denied"),
        ("https://aniworld.to/login", DDOS_GUARD),
        ("https://playmogo.com/r?t=x", DDOS_GUARD),
    ],
)
def test_aniworld_does_not_open_browser_for_other_forbidden_responses(
    monkeypatch, url, body
):
    episode = AniworldEpisode(f"{SERIES}/staffel-1/episode-1")
    monkeypatch.setattr(
        episode, "provider_link", lambda *_: "https://aniworld.to/r?t=x"
    )
    response = Response()
    response.url, response.status_code = url, 403
    response._content = body.encode()
    monkeypatch.setattr(GLOBAL_SESSION, "get", Mock(return_value=response))
    browser = Mock()
    monkeypatch.setattr(captcha, "wait_for_player", browser)
    with pytest.raises(HTTPError, match="403"):
        _ = episode.provider_url
    browser.assert_not_called()


@pytest.mark.parametrize(
    ("final_url", "status", "headers", "resolves"),
    [
        ("https://playmogo.com/e/sample", 403, CHALLENGE, True),
        ("https://playmogo.com/e/sample", 403, {}, False),
        ("https://playmogo.com/e/sample", 410, CHALLENGE, False),
        ("https://aniworld.to/r?t=x", 403, CHALLENGE, False),
    ],
    ids=["hoster-challenge", "hoster-error", "hoster-gone", "aniworld-challenge"],
)
def test_only_a_hoster_challenge_passes_the_player_redirect(
    monkeypatch, final_url, status, headers, resolves
):
    episode = AniworldEpisode(
        f"{SERIES}/staffel-1/episode-1",
        selected_language="German Dub",
        selected_provider="Doodstream",
    )
    episode._AniworldEpisode__html = (
        '<button data-play-url="/r?t=x"'
        ' data-provider-name="Doodstream" data-language-id="1"></button>'
    )

    response = Response()
    response.url = final_url
    response.status_code = status
    response.headers.update(headers)
    monkeypatch.setattr(GLOBAL_SESSION, "get", Mock(return_value=response))
    if resolves:
        assert episode.provider_url == final_url
    else:
        with pytest.raises(HTTPError, match=str(status)):
            _ = episode.provider_url


@pytest.mark.parametrize(
    "location",
    ["https://voe.sx/e/sample", "/login", None],
    ids=["hoster", "login-redirect", "verification-page"],
)
def test_saved_aniworld_login_stays_on_the_player_request(monkeypatch, location):
    episode_url = f"{SERIES}/staffel-1/episode-1"
    redirect_url = "https://aniworld.to/r?t=placeholder"
    hoster_url = "https://voe.sx/e/sample"
    episode = AniworldEpisode(
        episode_url, selected_language="German Dub", selected_provider="VOE"
    )
    guest_get = Mock(
        side_effect=[
            _response(
                '<button data-play-url="/r?t=placeholder"'
                ' data-provider-name="VOE" data-language-id="1"></button>',
                episode_url,
            ),
            _response("", hoster_url),
        ]
    )
    monkeypatch.setattr(GLOBAL_SESSION, "get", guest_get)
    monkeypatch.setenv("ANIWORLD_ANIWORLD_REMEMBER_TOKEN", "test-token%3D")
    response = Response()
    response.url = redirect_url
    response.status_code = 302 if location else 200
    if location:
        response.headers["Location"] = location
    account_session = Mock()
    account_session.get.return_value = response
    monkeypatch.setattr(
        http,
        "new_http_session",
        lambda headers: nullcontext(account_session),
    )
    browser = Mock()
    monkeypatch.setattr(captcha, "wait_for_player", browser)

    if location == hoster_url:
        assert episode.provider_url == hoster_url
        guest_get.assert_called_with(hoster_url, timeout=15)
        assert guest_get.call_count == 2
    else:
        with pytest.raises(
            CaptchaRequired, match="update ANIWORLD_ANIWORLD_REMEMBER_TOKEN"
        ):
            _ = episode.provider_url
        assert guest_get.call_count == 1
    assert guest_get.call_args_list[0].args == (episode_url,)
    assert "Cookie" not in guest_get.call_args_list[0].kwargs["headers"]
    account_session.get.assert_called_once_with(
        redirect_url,
        headers={"Cookie": "remember_token=test-token%3D"},
        timeout=15,
        allow_redirects=False,
    )
    browser.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "http://aniworld.to/r?t=placeholder",
        "https://aniworld.to/login",
        "https://aniworld.to@voe.sx/r?t=placeholder",
        "https://aniworld.to.example/r?t=placeholder",
        "https://aniworld.to:8443/r?t=placeholder",
    ],
)
def test_saved_aniworld_login_only_accepts_its_https_player_endpoint(monkeypatch, url):
    monkeypatch.setenv("ANIWORLD_ANIWORLD_REMEMBER_TOKEN", "test-token")
    new_session = Mock()
    monkeypatch.setattr(http, "new_http_session", new_session)
    assert (
        http.get_saved_login_player(
            url, host="aniworld.to", site_hosts=("aniworld.to",)
        )
        is None
    )
    new_session.assert_not_called()


def test_saved_aniworld_login_rejects_a_cookie_header_as_the_value(monkeypatch):
    monkeypatch.setenv(
        "ANIWORLD_ANIWORLD_REMEMBER_TOKEN", "remember_token=one; other=two"
    )
    new_session = Mock()
    monkeypatch.setattr(http, "new_http_session", new_session)
    with pytest.raises(ValueError, match="must contain only the cookie value"):
        http.get_saved_login_player(
            "https://aniworld.to/r?t=placeholder",
            host="aniworld.to",
            site_hosts=("aniworld.to",),
        )
    new_session.assert_not_called()


def test_current_catalogue_cards_keep_legacy_links(monkeypatch):
    html = """
        <section aria-labelledby="v2-new-title">
          <a href="/anime/example" class="v2-poster">
            <img src="/media/example.jpg" alt="">
            <span class="v2-poster__title" title="Example &amp; Friends">Example &amp; Friends</span>
            <span class="v2-poster__sub">Action</span>
          </a>
        </section>
        <a href="/anime/example/staffel-1/episode-1" class="search-row">Episode 1</a>
    """
    monkeypatch.setattr(search, "_fetch_homepage", lambda: html)
    monkeypatch.setattr(GLOBAL_SESSION, "get", lambda *a, **k: _response(html))
    expected = {
        "title": "Example & Friends",
        "url": LEGACY,
        "genre": "Action",
        "poster_url": "https://aniworld.to/media/example.jpg",
    }
    assert search.fetch_new_animes() == [expected]
    assert search.query_aniworld("Example") == [
        {**expected, "link": "/anime/stream/example"}
    ]


def test_homepage_shelves_refresh_after_cache_expiry(monkeypatch):
    def page(title):
        return _response(
            '<section aria-labelledby="v2-new-title">'
            '<a href="/anime/example" class="v2-poster">'
            f'<img src="/media/example.jpg" alt="{title}"></a></section>'
        )

    get = Mock(side_effect=[OSError("unavailable"), page("First"), page("Updated")])
    clock = Mock(return_value=1000)
    monkeypatch.setattr(GLOBAL_SESSION, "get", get)
    monkeypatch.setattr(search, "_homepage_cache", {})
    monkeypatch.setattr(search, "time", SimpleNamespace(monotonic=clock))

    assert search.fetch_new_animes() is None
    assert search.fetch_new_animes()[0]["title"] == "First"
    assert search.fetch_new_animes()[0]["title"] == "First"
    assert get.call_count == 2
    clock.return_value += search._HOMEPAGE_CACHE_TTL + 1
    assert search.fetch_new_animes()[0]["title"] == "Updated"
    assert get.call_count == 3


def test_current_latest_feed_merges_duplicate_language_rows(monkeypatch):
    row = """
        <tr>
          <td><span>01.12.2026 15:42</span></td>
          <td>Tuesday</td>
          <td><a href="/anime/example/staffel-1/episode-4">Example &amp; Friends</a></td>
          <td><span aria-label="{}"></span></td>
        </tr>
    """
    html = (
        '<table class="new-episodes-table">'
        + row.format("Deutsch · Untertitel")
        + row.format("Englisch · Untertitel")
        + "</table>"
    )
    monkeypatch.setattr(GLOBAL_SESSION, "get", lambda *a, **k: _response(html))
    assert search.fetch_new_episodes() == [
        {
            "title": "Example & Friends",
            "url": f"{LEGACY}/staffel-1/episode-4",
            "season": 1,
            "episode": 4,
            "date": "01.12.2026 15:42",
            "languages": ["japanese-german", "japanese-english"],
        }
    ]
