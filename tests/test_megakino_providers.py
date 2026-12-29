"""MegaKino movie and serial pages retain canonical hoster aliases."""

import pytest

from aniworld.config import Audio, Subtitles
from aniworld.extractors import provider_functions
from aniworld.models.megakino import MegaKinoEpisode


@pytest.fixture(params=["movie", "series"])
def megakino_page(request, monkeypatch):
    def build(url):
        if request.param == "movie":
            html = (
                f'<div class="tabs-block__content"><iframe src="{url}"></iframe></div>'
            )
            page_url = "https://megakino.example/films/123-example.html"
        else:
            html = f"""
                <select class="se-select">
                    <option value="ep1">Episode 1</option>
                    <option value="ep2">Episode 2</option>
                </select>
                <select class="mr-select" id="ep1">
                    <option value="https://voe.sx/e/first">VOE</option>
                </select>
                <select class="mr-select" id="ep2">
                    <option value="{url}">Mirror</option>
                </select>
            """
            page_url = "https://megakino.example/serials/123-example.html#mkep=2"

        monkeypatch.setattr(MegaKinoEpisode, "_html", property(lambda self: html))
        return MegaKinoEpisode(page_url, selected_language="German Dub")

    return build


@pytest.mark.parametrize(
    "host, provider",
    [
        ("www.voe.sx", "VOE"),
        ("dood.watch", "Doodstream"),
        ("www.filemoon.sx", "Filemoon"),
        ("gupload.xyz", "Gupload"),
        ("www.gxplayer.xyz", "MegaKino"),
        ("moflix-stream.click", "MoflixClick"),
        ("vidara.so", "Vidara"),
    ],
)
def test_pages_keep_supported_hoster_aliases(megakino_page, host, provider):
    url = f"https://{host}/e/video"
    episode = megakino_page(url)

    assert episode.provider_data.get((Audio.GERMAN, Subtitles.NONE)) == {provider: url}
    assert episode.provider_link("German Dub", provider) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://unsupported.example/e/video",
        "https://unsupported.example/e/video?next=https://voe.sx/e/video",
        "/e/video",
    ],
)
def test_pages_ignore_unknown_hosts(megakino_page, url):
    assert megakino_page(url).provider_data is None


def test_english_selection_returns_the_german_links(megakino_page):
    episode = megakino_page("https://voe.sx/e/video")

    assert episode.available_providers("English") == ("VOE",)
    assert episode.provider_link("English Dub", "VOE") == "https://voe.sx/e/video"
    assert episode.provider_link((Audio.GERMAN, Subtitles.NONE), "VOE") == (
        "https://voe.sx/e/video"
    )


def test_pages_ignore_hosters_without_a_registered_extractor(
    megakino_page, monkeypatch
):
    monkeypatch.delitem(provider_functions, "get_direct_link_from_doodstream")

    assert megakino_page("https://dood.watch/e/video").provider_data is None


def test_gxplayer_stream_url_uses_m3u8_extension(monkeypatch):
    from aniworld.extractors.provider import megakino

    monkeypatch.setattr(
        megakino,
        "_fetch_megakino_player_page",
        lambda link, headers=None: '{"id":"11407","uid":"3","md5":"abc123"}',
    )

    url = megakino.get_direct_link_from_megakino("https://watch.gxplayer.xyz/watch?v=X")

    # FFmpeg rejects the text/plain playlist under a ".txt" name and the
    # downloader only takes its HLS path for ".m3u8" URLs.
    assert url == (
        "https://watch.gxplayer.xyz/m3u8/3/abc123/master.m3u8?s=1&id=11407&cache=1"
    )


@pytest.mark.parametrize(
    "url, valid",
    [
        ("https://megakino.example/films/205-deadpool.html", True),
        ("https://megakino.example/serials/1421-breaking-bad-staffel-5.html", True),
        ("https://megakino.example/drama/1424-breaking-bad-staffel-2.html", True),
        ("https://megakino.example/science-fiction/9-x.html#mkep=3", True),
        ("https://megakino.example/drama/", False),
        ("https://megakino.example/drama/page/2/", False),
        ("https://megakino.example/films/rss.xml", False),
        ("https://megakino.example/index.php?do=feedback", False),
    ],
)
def test_title_urls_match_under_any_genre_path(url, valid):
    from aniworld.providers import resolve_provider

    assert MegaKinoEpisode.is_valid_megakino_series_url(url) is valid
    if valid:
        assert resolve_provider(url).name == "MegaKino"


def test_serial_metadata_skips_empty_spans_and_the_site_category(monkeypatch):
    # Serial pages print an empty directors span right before the actors.
    html = """
        <div class="pmovie__genres" itemprop="genre">Serien / Drama</div>
        <span itemprop="directors"></span>
        <span itemprop="actors"><a href="/xfsearch/cast/Bryan%20Cranston/">Bryan Cranston</a>, <a href="/xfsearch/cast/Aaron%20Paul/">Aaron Paul</a></span>
        <span itemprop="productionCompany"></span>
    """
    monkeypatch.setattr(MegaKinoEpisode, "_html", property(lambda self: html))
    episode = MegaKinoEpisode("https://megakino.example/drama/1424-breaking-bad.html")

    assert episode.directors is None
    assert episode.actors == ["Bryan Cranston", "Aaron Paul"]
    assert episode.producer is None
    assert episode.genres == ["Drama"]


def test_web_seasons_reports_a_failed_lookup_and_allows_retry(client, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import niquests

    url = "https://megakino.example/drama/1-demo.html"
    token = SimpleNamespace(cookies={})
    page = SimpleNamespace(
        text='<select class="se-select"><option value="ep1">Pilot</option></select>',
        raise_for_status=Mock(),
    )
    get = Mock(
        side_effect=[
            token,
            niquests.exceptions.Timeout("private upstream details"),
            token,
            page,
        ]
    )
    monkeypatch.setattr(niquests, "get", get)

    failed = client.get("/api/seasons", query_string={"url": url})
    assert failed.status_code == 502
    assert "seasons" not in failed.get_json()
    assert "try again" in failed.get_json()["error"].lower()
    assert "private upstream details" not in failed.get_data(as_text=True)

    retried = client.get("/api/seasons", query_string={"url": url})
    assert retried.status_code == 200
    assert retried.get_json()["seasons"] == [
        {"url": url, "season_number": 1, "episode_count": 1, "are_movies": False}
    ]
    assert [c.args[0] for c in get.call_args_list].count(url) == 2


def test_web_seasons_list_serials_under_genre_paths(monkeypatch):
    from aniworld.providers import resolve_provider
    from aniworld.web.views.api_media import _single_page_seasons

    html = """
        <select class="se-select"><option value="ep1">Episode 1</option></select>
        <select class="mr-select" id="ep1">
            <option value="https://voe.sx/e/first">VOE</option>
        </select>
    """
    monkeypatch.setattr(MegaKinoEpisode, "_html", property(lambda self: html))
    url = "https://megakino.example/drama/1424-breaking-bad-staffel-2.html"

    assert _single_page_seasons(resolve_provider(url), url) == [
        {"url": url, "season_number": 1, "episode_count": 1, "are_movies": False}
    ]
