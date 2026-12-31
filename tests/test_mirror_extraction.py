import base64
import json
from unittest.mock import Mock

import pytest

from aniworld.config import BURNINGSERIES_EPISODE_PATTERN, BURNINGSERIES_SEASON_PATTERN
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
    assert paths == [
        "/serie/from/1/de",
        "/serie/from/1/des",
        "/serie/from/1/en",
        "/serie/from/1/jps",
    ]


def test_burningseries_uses_the_sites_capitalisation_and_updated_titles(monkeypatch):
    listed = "serie/From/1/1-Eine-lange-Reise-in-die-Nacht/de"
    old = "/serie/from/1/1-Long-Day/de"

    def fetch(path):
        if path == old:
            return (
                '<a href="serie/From/1/11-Another/de/Filemoon">11</a>'
                '<a href="serie/Other/1/1-Eine-lange-Reise-in-die-Nacht/de/Vidara">1</a>'
                f'<a href="{listed}/VOE">VOE</a>'
            )
        if path == "/serie/from/1/de":
            return f'<table class="episodes"><td><a href="{listed}">1</a></td></table>'
        if path in ("/serie/from/1/des", "/serie/from/1/en", "/serie/from/1/jps"):
            return ""
        pytest.fail(f"unexpected request for {path}")

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    season = bs.BurningSeriesSeason("https://bs.cine.to/serie/from/1")
    assert [ep.url for ep in season.episodes] == [f"{bs.bs_current_base()}/{listed}"]
    episode = bs.BurningSeriesEpisode(
        "https://bs.cine.to" + old,
        selected_language="German Dub",
        selected_provider="VOE",
    )
    assert episode.available_providers() == ("VOE",)
    assert episode.redirect_url == f"{listed}/VOE"
    assert episode._episode_page_path() == f"/{listed}"


def test_burningseries_recovers_episode_rows_after_a_failed_request(monkeypatch):
    results = iter(
        [
            ConnectionError("German page unavailable"),
            "",
            "",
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
    assert get.call_count == 5


def test_burningseries_providers_belong_to_the_episode(monkeypatch):
    # The page lists the season's other episodes with their hosters first.
    page = """
<div class="epiInfo 1"><div class="links">
<a href="serie/Breaking-Bad/3/1-No-Mas/de/VOE" title="VOE"><i class="hoster VOE"></i></a>
<a href="serie/Breaking-Bad/3/1-No-Mas/de/Filemoon" title="Filemoon"><i class="hoster Filemoon"></i></a>
</div></div>
<ul class="hoster-tabs top">
<li class="active"><a class="special" href="serie/Breaking-Bad/3/5-Mas/de/VOE">
<i class="hoster VOE"></i>VOE</a></li>
<li><a href="serie/Breaking-Bad/3/5-Mas/de/Doodstream">
<i class="hoster Doodstream"></i>Doodstream</a></li>
</ul>
"""
    monkeypatch.setattr(bs, "bs_get_with_fallback", lambda path: page)
    episode = bs.BurningSeriesEpisode(
        "https://bs.cine.to/serie/Breaking-Bad/3/5-Mas/de",
        selected_language="German Dub",
    )
    assert episode.provider_data == {
        bs.LANG_KEY_MAP["1"]: {
            "VOE": "serie/Breaking-Bad/3/5-Mas/de/VOE",
            "Doodstream": "serie/Breaking-Bad/3/5-Mas/de/Doodstream",
        }
    }


def test_burningseries_ignores_a_language_the_site_lacks(monkeypatch):
    # /en of a German-only series serves the German page.
    def fetch(path):
        return (
            '<table class="episodes"><tr><td>'
            '<a href="serie/Naruto/1/1-Episode-001-Wer-ist-Naruto/de">1</a></td><td>'
            '<a href="serie/Naruto/1/1-Episode-001-Wer-ist-Naruto/de/VOE" title="VOE">'
            '<i class="hoster VOE"></i></a></td></tr></table>'
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    season = bs.BurningSeriesSeason("https://bs.cine.to/serie/Naruto/1")
    assert season.language_labels == ["German Dub"]
    episode = bs.BurningSeriesEpisode(
        "https://bs.cine.to/serie/Naruto/1/1-Episode-001-Wer-ist-Naruto/de",
        selected_language="English Dub",
    )
    assert episode.provider_data == {}


def test_burningseries_lists_subbed_only_series(monkeypatch):
    slug = "Tensei-Goblin-What-s-Wrong-with-Getting-Reborn-as-a-Goblin"
    epslug = "1-So-What-s-Wrong-with-Getting-Reborn-as-a-Goblin"

    def fetch(path):
        return (
            f'<table class="episodes"><tr><td><a href="serie/{slug}/1/{epslug}/des">'
            f'1</a></td><td><a href="serie/{slug}/1/{epslug}/des/VOE" title="VOE">'
            '<i class="hoster VOE"></i></a></td></tr></table>'
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    season = bs.BurningSeriesSeason(f"https://bs.cine.to/serie/{slug}/1")
    assert season.language_labels == ["German Sub"]
    assert [episode.url for episode in season.episodes] == [
        f"https://bs.cine.to/serie/{slug}/1/{epslug}/des"
    ]
    episode = bs.BurningSeriesEpisode(
        season.episodes[0].url, selected_language="German Sub"
    )
    assert episode.provider_data == {
        bs.LANG_KEY_MAP["3"]: {"VOE": f"serie/{slug}/1/{epslug}/des/VOE"}
    }
    assert episode.redirect_url == f"serie/{slug}/1/{epslug}/des/VOE"
    assert BURNINGSERIES_SEASON_PATTERN.match(f"https://bs.cine.to/serie/{slug}/1/des")
    assert BURNINGSERIES_EPISODE_PATTERN.match(episode.url)


def test_burningseries_merges_numbers_and_keeps_language_specific_paths(monkeypatch):
    calls = []

    def fetch(path):
        calls.append(path)
        lang = path.rsplit("/", 1)[-1]
        if path.count("/") == 5:
            return f'<a href="{path}/VOE">VOE</a>'
        rows = {
            "de": ["3-Drei", "1-Eins", "1-Eins"],
            "des": ["2-Two", "1-One"],
            "en": ["4-Four", "3-Three"],
            "jps": ["0-Special"],
        }[lang]
        links = "".join(
            f'<td><a href="serie/Demo/0/{slug}/{lang}">Episode</a></td>'
            for slug in rows
        )
        return (
            '<table class="episodes">'
            + links
            + '<td><a href="serie/Other/0/8-Other/de">8</a></td>'
            + '<td><a href="serie/Demo/1/9-Other/de">9</a></td></table>'
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    season = bs.BurningSeriesSeason("https://bs.cine.to/serie/Demo/0")
    episodes = season.episodes
    assert [ep.episode_number for ep in episodes] == [0, 1, 2, 3, 4]
    assert [ep.language_labels for ep in episodes] == [
        ["English Sub"],
        ["German Dub", "German Sub"],
        ["German Sub"],
        ["German Dub", "English Dub"],
        ["English Dub"],
    ]
    assert season.episode_count == 5
    assert len(calls) == 4
    first = episodes[1]
    first.selected_provider = "VOE"
    first.selected_language = "German Sub"
    assert first.redirect_url == "/serie/Demo/0/1-One/des/VOE"
    first.selected_language = "German Dub"
    assert first.redirect_url == "/serie/Demo/0/1-Eins/de/VOE"
    first.selected_language = "English Dub"
    assert first.provider_data == {}
    assert len(calls) == 6


def test_burningseries_partial_season_retries_only_the_failed_language(monkeypatch):
    calls = []

    def fetch(path):
        code = path.rsplit("/", 1)[-1]
        calls.append(code)
        if code == "en" and calls.count("en") == 1:
            raise ConnectionError("temporary")
        served = "en" if code == "en" else "des"
        number = 2 if served == "en" else 1
        return (
            '<table class="episodes"><td>'
            f'<a href="serie/Demo/1/{number}-Name/{served}">Episode</a></td></table>'
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    season = bs.BurningSeriesSeason("https://bs.cine.to/serie/Demo/1")
    assert [ep.episode_number for ep in season.episodes] == [1]
    assert [ep.episode_number for ep in season.episodes] == [1, 2]
    assert season.language_labels == ["German Sub", "English Dub"]
    assert calls == ["de", "des", "en", "jps", "en"]
