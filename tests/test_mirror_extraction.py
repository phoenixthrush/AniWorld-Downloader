import base64
import json
from unittest.mock import Mock

import pytest

from aniworld.extractors.provider import vixeo
from aniworld.models.burningseries import series as bs
from aniworld.models.filmpalast_to import FilmPalastEpisode


@pytest.mark.parametrize("warning_at_redirect", [False, True])
def test_burningseries_vpn_warning_does_not_launch_browser(
    monkeypatch, warning_at_redirect
):
    from aniworld.playwright import captcha

    warning = (
        "<style>" + "x" * 7000 + "</style>"
        "<h3>Burning Series Streams via VPN abrufbar!</h3>"
    )

    def fetch(url, referer):
        if warning_at_redirect and "/stream/" not in url:
            return "<script>window.open('/stream/123')</script>", url
        return warning, url

    browser = Mock(side_effect=AssertionError("warning pages must not open a browser"))
    monkeypatch.setattr(captcha, "playwright_get_iframe_url", browser)
    monkeypatch.setattr(bs, "_bs_curl_get", fetch)
    monkeypatch.setattr(bs.time, "sleep", lambda seconds: None)
    with pytest.raises(bs.BurningSeriesVPNWarning, match="VPN warning page"):
        bs._resolve_hoster_link(
            "serie/example/1/1-example/de/VOE", "https://bs.cine.to/"
        )
    browser.assert_not_called()


def test_burningseries_tries_other_mirror_after_vpn_warning(monkeypatch):
    calls = []

    def fetch(url, referer):
        calls.append(url)
        if url.startswith(bs._STREAM_DOMAINS[0]):
            return "<h3>Burning Series via VPN!</h3>", url
        if "/stream/" in url:
            return "", "https://voe.sx/e/example"
        return "<script>window.open('/stream/123')</script>", url

    monkeypatch.setattr(bs, "_bs_curl_get", fetch)
    monkeypatch.setattr(bs.time, "sleep", lambda seconds: None)
    assert (
        bs._resolve_hoster_link(
            "serie/example/1/1-example/de/VOE", "https://bs.cine.to/"
        )
        == "https://voe.sx/e/example"
    )
    assert len(calls) == 3


def test_burningseries_warning_detection_ignores_scripts_and_styles():
    assert not bs._is_vpn_warning(
        "<script>const ad = 'Burning Series VPN';</script>"
        "<style>/* Burning Series VPN */</style><h3>Episode player</h3>"
    )


@pytest.mark.parametrize(
    "base",
    ["", "/"]
    + [
        f"{scheme}://{prefix}{host}/"
        for host in bs._BS_HOSTS
        for scheme in ("http", "https")
        for prefix in ("", "www.")
    ],
)
def test_burningseries_mirror_links(monkeypatch, base):
    show = bs.BurningSeriesSeries("https://bs.cine.to/serie/from")
    show._BurningSeriesSeries__html = f'<a href="{base}serie/from/2/de">2</a>'
    assert [season.season_number for season in show.seasons] == [2]
    page = (
        '<table class="episodes"><tr><td>'
        f'<a href="{base}serie/from/2/1-title/de">Episode</a>'
        "</td></tr></table>"
    )
    monkeypatch.setattr(bs, "bs_get_with_fallback", lambda *args: page)
    assert show.seasons[0]._episode_rows("de") == [
        ("serie/from/2/1-title/de", 2, "1-title")
    ]


@pytest.mark.parametrize(
    "base",
    [
        "",
        "/",
        "https://filmpalast.to/",
        "http://filmpalast.to/",
        "https://www.filmpalast.example/",
    ],
)
def test_filmpalast_genre_links(base):
    movie = FilmPalastEpisode("https://filmpalast.to/stream/example")
    movie._FilmPalastEpisode__html = (
        '<nav><a href="/search/genre/Englisch">Englisch</a></nav>'
        "<li><p>Kategorien, Genre</p><span>"
        f'<a href="{base}search/genre/action" class="rb">Action</a>'
        f'<a href="{base}search/genre/drama">\n Drama\n </a>'
        '<a href="https://unrelated.example/search/genre/horror">Horror</a>'
        "</span></li>"
        '<aside><a href="/search/genre/Western">Western</a></aside>'
    )
    assert movie.genres == ["Action", "Drama"]


def test_filmpalast_reads_multiline_director():
    movie = FilmPalastEpisode("https://filmpalast.to/stream/example")
    movie._FilmPalastEpisode__html = (
        '<li><p>Regie</p><span><a class="rb" href="/search/director/BT Meza">'
        "\n BT Meza &amp; Company\n </a></span></li>"
    )
    assert movie.director == "BT Meza & Company"


@pytest.mark.parametrize(
    "preferred, expected_order",
    [
        (None, ("VOE", "Vidara", "Vixeo")),
        ("Vidara", ("Vidara", "VOE", "Vixeo")),
        ("Vixeo", ("Vixeo", "VOE", "Vidara")),
    ],
)
def test_filmpalast_discovers_alternate_hosters(monkeypatch, preferred, expected_order):
    monkeypatch.setenv("ANIWORLD_PROVIDER_FALLBACK_ORDER", "VOE,Vidmoly,Vidoza")
    movie = FilmPalastEpisode(
        "https://filmpalast.to/stream/example", selected_provider=preferred
    )
    movie._FilmPalastEpisode__html = """
        <li class="hostBg rb"><p class="hostName">VIDARA HD</p></li>
        <li class="streamPlayBtn"><a href="https://vidaraa.cc/e/sample123">Play</a></li>
        <li class="hostBg rb"><p class="hostName">VOE HD</p></li>
        <li class="streamPlayBtn"><a href="https://voe.sx/e/sample123">Play</a></li>
        <li class="hostBg rb"><p class="hostName">Vixeo HD</p></li>
        <li class="streamPlayBtn"><a href="https://vidsonic.net/e/sample123">Play</a></li>
        <li class="hostBg rb"><p class="hostName">Vixeo HD</p></li>
        <li class="streamPlayBtn"><a href="https://vixeo.io/e/sample123">Play</a></li>
    """

    assert movie.provider_link(provider="Vidara") == "https://vidaraa.cc/e/sample123"
    assert movie.provider_link(provider="Vixeo") == "https://vixeo.io/e/sample123"
    assert movie.provider_attempt_order() == expected_order


def test_filmpalast_keeps_each_active_link_in_its_own_row(monkeypatch):
    movie = FilmPalastEpisode("https://filmpalast.to/stream/example")
    movie._FilmPalastEpisode__html = """
        <li><p class="hostName">VOE HD</p></li>
        <li class="streamPlayBtn"><!--<a href="https://voe.sx/gone">Play</a>--></li>
        <li><p class="hostName">VIDARA HD</p></li>
        <li class="streamPlayBtn"><a data-player-url="//vidaraa.cc/e/abc">Play</a></li>
        <li><p class="hostName">VOE HD</p></li>
        <li class="streamPlayBtn"><a href="https://voe.sx/abc">Play</a></li>
    """
    fetch = Mock()
    monkeypatch.setattr(vixeo.GLOBAL_SESSION, "get", fetch)
    movie.selected_provider = "VOE"
    assert movie.provider_url == "https://voe.sx/abc"
    movie.selected_provider = "Vidara"
    assert movie.provider_url == "https://vidaraa.cc/e/abc"
    fetch.assert_not_called()


def test_vixeo_reads_stream_from_player_config(monkeypatch):
    stream_url = "https://cdn.example/video/master.m3u8"
    source = stream_url.encode("ascii")[::-1].hex("|")
    config = base64.b64encode(json.dumps({"source": source}).encode()).decode()
    response = Mock(
        is_redirect=False,
        url="https://vixstream.app/e/sample123",
        text=f'<div data-config="{config}" id="streamsonic-player-root"></div>',
    )
    redirect = Mock(is_redirect=True, headers={"Location": response.url})
    fetch = Mock(side_effect=[redirect, response])
    monkeypatch.setattr(vixeo.GLOBAL_SESSION, "get", fetch)

    assert (
        vixeo.get_direct_link_from_vixeo("https://vixeo.io/e/sample123") == stream_url
    )
    response.raise_for_status.assert_called_once_with()
    assert fetch.call_args.args[0] == response.url


def test_vixeo_checks_the_destination_before_following_a_redirect(monkeypatch):
    redirect = Mock(
        is_redirect=True, headers={"Location": "https://unrelated.example/"}
    )
    fetch = Mock(return_value=redirect)
    monkeypatch.setattr(vixeo.GLOBAL_SESSION, "get", fetch)
    with pytest.raises(ValueError, match="Invalid Vixeo embed URL"):
        vixeo.get_direct_link_from_vixeo("https://vixeo.io/e/sample123")
    fetch.assert_called_once()
    assert fetch.call_args.kwargs["allow_redirects"] is False


def test_vixeo_rejects_an_unrelated_embed_domain():
    with pytest.raises(ValueError, match="Invalid Vixeo embed URL"):
        vixeo.get_direct_link_from_vixeo("https://vixeo.io.example/e/sample123")


def test_burningseries_rejects_unrelated_absolute_links(monkeypatch):
    show = bs.BurningSeriesSeries("https://bs.cine.to/serie/from")
    show._BurningSeriesSeries__html = (
        '<a href="https://example.org/serie/from/9/de">9</a>'
    )
    assert [season.season_number for season in show.seasons] == [1]
    monkeypatch.setattr(
        bs,
        "bs_get_with_fallback",
        lambda *args: (
            '<table class="episodes"><td><a href="https://example.org/serie/from/1/1-title/de">Wrong</a></td></table>'
        ),
    )
    assert show.seasons[0]._episode_rows("de") == []


def test_burningseries_season_fetches_each_language_once(monkeypatch):
    paths = []

    def fetch(path):
        paths.append(path)
        return (
            '<table class="episodes"><td><a href="serie/from/1/1-title/de">'
            "Episode</a></td></table>"
            if path.endswith("/de")
            else ""
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    season = bs.BurningSeriesSeason("https://bs.cine.to/serie/from/1")
    assert season.language_labels == ["German Dub"]
    assert season.language_labels == ["German Dub"]
    assert len(season.episodes) == 1
    assert paths == ["/serie/from/1/de", "/serie/from/1/en"]


def test_burningseries_recovers_episode_rows_after_a_failed_request(monkeypatch):
    results = iter(
        [
            ConnectionError("German page unavailable"),
            "",
            '<table class="episodes"><td><a href="serie/from/1/1-title/de">Episode</a></td></table>',
        ]
    )

    def fetch(_path):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    get = Mock(side_effect=fetch)
    monkeypatch.setattr(bs, "bs_get_with_fallback", get)
    season = bs.BurningSeriesSeason("https://bs.cine.to/serie/from/1")
    assert season.episodes == []
    assert len(season.episodes) == 1
    assert len(season.episodes) == 1
    assert get.call_count == 3
