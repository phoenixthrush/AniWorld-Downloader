"""MegaKino movie and serial pages retain canonical hoster aliases."""

import pytest

from aniworld.config import Audio, Subtitles
from aniworld.extractors import provider_functions
from aniworld.models.common import common
from aniworld.models.megakino import MegaKinoEpisode
from aniworld.providers import resolve_provider
from aniworld.web.views import api_media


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
    html = """
        <select class="se-select"><option value="ep1">Episode 1</option></select>
        <select class="mr-select" id="ep1">
            <option value="https://voe.sx/e/first">VOE</option>
        </select>
    """
    monkeypatch.setattr(MegaKinoEpisode, "_html", property(lambda self: html))
    url = "https://megakino.example/drama/1424-breaking-bad-staffel-2.html"

    assert api_media._single_page_seasons(resolve_provider(url), url) == [
        {"url": url, "season_number": 2, "episode_count": 1, "are_movies": False}
    ]


def serial(monkeypatch, title, url="https://megakino.example/serials/1-x.html"):
    html = f"""<meta itemprop="name" content="{title}">
        <span itemprop="dateCreated"><a href="/year">2023</a></span>
        <select class="se-select"><option value="ep1">Episode 1</option></select>"""
    monkeypatch.setattr(MegaKinoEpisode, "_html", property(lambda self: html))
    return url


@pytest.mark.parametrize(
    "title, slug, show, season",
    [
        ("Hijack - 2 Staffel", "1-x", "Hijack", 2),
        ("Hijack - Staffel 1", "1-x", "Hijack", 1),
        ("Das Sommerhaus der Stars - Staffel 09", "1-x", "Das Sommerhaus der Stars", 9),
        ("The Night Agent - Straffel 1", "1-x", "The Night Agent", 1),
        ("Stranger Things - 5 Stafffel", "1-x", "Stranger Things", 5),
        ("Killing Grounds - 1 Stafel", "1-x", "Killing Grounds", 1),
        ("Severance", "5218-severance-staffel-2", "Severance", 2),
        ("The Runarounds", "5680-the-runarounds", "The Runarounds", 1),
        ("Area 51", "77-area-51", "Area 51", 1),
    ],
)
def test_seasons_of_a_show_share_one_folder(
    monkeypatch, tmp_path, title, slug, show, season
):
    url = serial(monkeypatch, title, f"https://megakino.example/serials/{slug}.html")
    episode = MegaKinoEpisode(f"{url}#mkep=1", selected_path=str(tmp_path))
    assert episode._episode_path == (
        tmp_path / show / f"Season {season:02d}" / f"{show} S{season:02d}E001.mkv"
    )


@pytest.mark.parametrize(
    "old",
    [
        "Hijack - 2 Staffel (2023)/Season 01/Hijack - 2 Staffel S01E001.mkv",
        "Hijack - 2 Staffel/Hijack - 2 Staffel - E01.mkv",
    ],
)
def test_seasons_downloaded_under_the_old_name_are_found(
    monkeypatch, tmp_path, old, episode_transfers
):
    url = serial(monkeypatch, "Hijack - 2 Staffel")
    path = tmp_path / old
    path.parent.mkdir(parents=True)
    path.write_text(f"aniworld_episode_url={url}#mkep=1")
    assert MegaKinoEpisode(url, selected_path=str(tmp_path))._episode_path == path


def test_an_old_download_is_found_with_a_resolution_in_the_name(
    monkeypatch, tmp_path, episode_transfers
):
    monkeypatch.setenv(
        "ANIWORLD_NAMING_TEMPLATE",
        "{title} ({year})/Season {season}/{title} S{season}E{episode} {resolution}.mkv",
    )
    url = serial(monkeypatch, "Hijack - 2 Staffel")
    name = "Hijack - 2 Staffel"
    path = tmp_path / f"{name} (2023)" / "Season 01" / f"{name} S01E001 1080p.mkv"
    path.parent.mkdir(parents=True)
    path.write_text(f"aniworld_episode_url={url}#mkep=1")
    episode = MegaKinoEpisode(url, selected_path=str(tmp_path))
    monkeypatch.setattr(common, "_read_container_resolution", lambda _: "1080p")
    common._prepare_resolution_naming(episode)
    assert episode._episode_path == path


@pytest.mark.parametrize(
    "template, first, third",
    [
        (
            "{title}/{title} E{episode}.mkv",
            "Reacher - 1 Staffel/Reacher - 1 Staffel E001.mkv",
            "Reacher - 3 Staffel/Reacher - 3 Staffel E001.mkv",
        ),
        (
            "{title}/{season:>3} E{episode}.mkv",
            "Reacher/01 E001.mkv",
            "Reacher/03 E001.mkv",
        ),
        (
            "%title%/S%season%E%episode%.mkv",
            "Reacher/S01E001.mkv",
            "Reacher/S03E001.mkv",
        ),
    ],
)
def test_seasons_never_share_a_path(monkeypatch, tmp_path, template, first, third):
    monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", template)
    url = serial(monkeypatch, "Reacher - 1 Staffel")
    path = MegaKinoEpisode(url, selected_path=str(tmp_path))._episode_path
    assert path == tmp_path / first
    path.parent.mkdir(parents=True)
    path.touch()
    serial(monkeypatch, "Reacher - 3 Staffel")
    path = MegaKinoEpisode(url, selected_path=str(tmp_path))._episode_path
    assert path == tmp_path / third


@pytest.mark.parametrize(
    "old",
    [
        "Hijack - 2 Staffel (2023)/Hijack - 2 Staffel E001.mkv",
        "Hijack - 2 Staffel/Hijack - 2 Staffel - E01.mkv",
    ],
)
def test_old_downloads_are_found_without_a_season_in_the_template(
    monkeypatch, tmp_path, old, episode_transfers
):
    monkeypatch.setenv(
        "ANIWORLD_NAMING_TEMPLATE", "{title} ({year})/{title} E{episode}.mkv"
    )
    url = serial(monkeypatch, "Hijack - 2 Staffel")
    path = tmp_path / old
    path.parent.mkdir(parents=True)
    path.write_text(f"aniworld_episode_url={url}#mkep=1")
    assert MegaKinoEpisode(url, selected_path=str(tmp_path))._episode_path == path


def test_season_one_is_not_taken_for_a_later_season(monkeypatch, tmp_path):
    url = "https://megakino.example/drama/5218-severance-staffel-2.html"
    serial(monkeypatch, "Severance")
    monkeypatch.setattr(MegaKinoEpisode, "release_year", None)
    first = tmp_path / "Severance" / "Season 01" / "Severance S01E001.mkv"
    first.parent.mkdir(parents=True)
    first.touch()
    episode = MegaKinoEpisode(url, selected_path=str(tmp_path))
    assert episode._episode_path.name == "Severance S02E001.mkv"


def test_web_seasons_show_the_season_number(monkeypatch):
    url = serial(monkeypatch, "Hijack - 2 Staffel")
    seasons = api_media._single_page_seasons(resolve_provider(url), url)
    assert [(s["season_number"], s["episode_count"]) for s in seasons] == [(2, 1)]


def test_season_ticks_follow_the_page_across_mirrors(
    client, monkeypatch, downloads, episode_transfers
):
    title = "Hijack - 2 Staffel"
    url = serial(monkeypatch, title, "https://megakino.example/drama/42-hijack.html")
    other = "https://megakino.example/drama/87-hijack-staffel-3.html"
    cards = [
        {"title": title, "url": url, "poster": ""},
        {"title": "Hijack", "url": other, "poster": ""},
    ]
    monkeypatch.setattr(api_media.sitesearch, "search", lambda *a, **kw: cards)
    monkeypatch.setattr(
        api_media.sitesearch, "genre_results", lambda *a: (cards, False)
    )
    monkeypatch.setattr(api_media, "_browse_cache", {})
    folder = downloads / "Hijack/Season 02"
    folder.mkdir(parents=True)
    path = folder / "Hijack S02E001.mkv"
    path.write_text(
        "aniworld_episode_url=https://megakino23.example/serials/42-old.html#mkep=1"
    )
    (folder / "Hijack S03E001.temp_full.mkv").write_text(
        f"aniworld_episode_url={other}#mkep=1"
    )

    genre = "/api/genre?site=megakino&slug=serials"
    search = client.post("/api/search", json={"site": "megakino", "keyword": "Hijack"})
    for response in (search, client.get(genre)):
        assert [row["downloaded"] for row in response.get_json()["results"]] == [
            True,
            False,
        ]
    rows = api_media._single_page_episodes(resolve_provider(url), url)
    assert rows[0]["downloaded"] is True
    path.write_text(f"aniworld_episode_url={url}#mkep=2")
    assert (
        api_media._single_page_episodes(resolve_provider(url), url)[0]["downloaded"]
        is False
    )
    path.write_text("untagged")
    assert not any(row["downloaded"] for row in client.get(genre).get_json()["results"])


@pytest.fixture
def serial_download(monkeypatch, episode_transfers):
    url = serial(
        monkeypatch, "Nemesis", "https://megakino.example/drama/301-nemesis.html"
    )
    monkeypatch.setattr(
        MegaKinoEpisode, "provider_attempt_order", lambda self: ("VOE",)
    )
    monkeypatch.setattr(MegaKinoEpisode, "stream_url", "https://example.test/stream")
    return url, episode_transfers


def test_serial_download_records_page_and_episode_and_survives_domain_change(
    serial_download,
):
    url, transfers = serial_download
    first = MegaKinoEpisode(url)
    first.download()
    assert first._episode_path.read_text() == f"aniworld_episode_url={url}#mkep=1"

    mirror = "https://megakino23.example/serials/301-nemesis-staffel-1.html#mkep=1"
    MegaKinoEpisode(mirror).download()
    assert len(transfers) == 1


@pytest.mark.parametrize(
    "other, template",
    [
        ("482-nemesis.html#mkep=1", None),
        ("301-nemesis.html#mkep=2", "{title}/Season {season}/{title}.mkv"),
    ],
)
def test_serial_collision_cannot_skip_or_modify_a_different_episode(
    monkeypatch, serial_download, other, template
):
    url, transfers = serial_download
    if template:
        monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", template)
    first = MegaKinoEpisode(url)
    first.download()
    path = first._episode_path
    original = path.read_bytes()
    second = MegaKinoEpisode(f"https://megakino.example/drama/{other}")
    assert second._episode_path == path
    with pytest.raises(ValueError, match="source conflict"):
        second.download()
    assert len(transfers) == 1
    assert path.read_bytes() == original


def test_serial_file_replaced_during_probe_cannot_be_skipped(
    monkeypatch, serial_download
):
    url, transfers = serial_download
    episode = MegaKinoEpisode(url)
    episode.download()
    check = common.check_downloaded

    def replace_before_probe(path):
        path.write_text(f"aniworld_episode_url={url}#mkep=22")
        return check(path)

    monkeypatch.setattr(common, "check_downloaded", replace_before_probe)
    with pytest.raises(ValueError, match="source conflict"):
        episode.download()
    assert len(transfers) == 1


def test_serial_conflict_during_transfer_stops_before_muxing(
    monkeypatch, serial_download
):
    url, transfers = serial_download
    episode = MegaKinoEpisode(url)
    path = episode._episode_path
    download = common._download_full_stream

    def concurrent_download(*args):
        download(*args)
        path.write_bytes(b"another download")

    monkeypatch.setattr(common, "_download_full_stream", concurrent_download)
    monkeypatch.setattr(
        common,
        "_run_ffmpeg_with_progress",
        lambda *a, **kw: pytest.fail("unexpected mux"),
    )
    with pytest.raises(ValueError, match="source conflict"):
        episode.download()
    assert len(transfers) == 1
    assert not transfers[0].exists()
    assert path.read_bytes() == b"another download"


@pytest.mark.parametrize(
    "comment",
    ["legacy", "aniworld_episode_url=https://megakino.example/drama/301-nemesis.html"],
)
def test_unverified_legacy_file_is_preserved(
    monkeypatch, serial_download, downloads, comment
):
    url, transfers = serial_download
    monkeypatch.setenv(
        "ANIWORLD_NAMING_TEMPLATE",
        "{title} ({year})/Season {season}/{title} S{season}E{episode} {resolution}.mkv",
    )
    monkeypatch.setattr(common, "_read_container_resolution", lambda path: "1080p")
    old = downloads / "Nemesis (2023)/Season 01/Nemesis S01E001 1080p.mkv"
    old.parent.mkdir(parents=True)
    old.write_text(comment)
    if comment == "legacy":
        MegaKinoEpisode(url).download()
        MegaKinoEpisode(url).download()
        new = downloads / "Nemesis/Season 01/Nemesis S01E001 1080p.mkv"
        assert new.read_text() == f"aniworld_episode_url={url}#mkep=1"
        assert len(transfers) == 1
    else:
        with pytest.raises(ValueError, match="source conflict"):
            MegaKinoEpisode(url).download()
        assert not transfers
    assert old.read_text() == comment


def test_unreadable_legacy_episode_is_not_treated_as_untagged(
    monkeypatch, serial_download, downloads
):
    url, transfers = serial_download
    old = downloads / "Nemesis (2023)/Season 01/Nemesis S01E001.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"unreadable")

    def failed_probe(path):
        raise OSError("probe failed")

    monkeypatch.setattr(common.ffmpeg, "probe", failed_probe)
    with pytest.raises(ValueError, match="source conflict: .*could not be read"):
        MegaKinoEpisode(url).download()
    assert not transfers
    assert old.read_bytes() == b"unreadable"
