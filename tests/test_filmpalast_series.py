"""FilmPalast has one page per episode, each links every episode of its series."""

import pytest

from aniworld.models.filmpalast_to import FilmPalastEpisode
from aniworld.providers import resolve_provider
from aniworld.web.views import api_media

BASE = "https://filmpalast.to/stream/"
SLUGS = ["arcane-s02e01", "arcane-s01e02", "arcane-s01e01", "arcane-s02e09"]


def link(slug):
    return f"""<a  id="staffId_"
                    href="//filmpalast.to/stream/{slug}"
                    class="getStaffelStream"
                    data-sid="0">"""


@pytest.fixture
def page(monkeypatch):
    def build(slug, title, links=()):
        html = f"""<em itemprop="name">{title}</em>
            <li>Ver&ouml;ffentlicht: 2021</li>
            <li class="hostBg rb"> <p class="hostName">VOE HD</p></li>
            <li class="streamPlayBtn clearfix rb">
            <a class="button rb iconPlay" href="https://voe.sx/abc">Play</a></li>
            {"".join(map(link, links))}"""
        monkeypatch.setattr(FilmPalastEpisode, "_html", property(lambda self: html))
        return BASE + slug

    return build


def test_an_episode_is_saved_in_its_series(page, tmp_path):
    url = page("arcane-s02e09", "Arcane S02E09", SLUGS)
    episode = FilmPalastEpisode(url, selected_path=str(tmp_path))
    path = tmp_path / "Arcane" / "Season 02" / "Arcane S02E009.mkv"
    assert episode._episode_path == path
    assert episode._folder_path == path.parent
    assert episode._base_folder == tmp_path / "Arcane"
    assert episode._file_name == "Arcane S02E009"


def test_an_episode_saved_like_a_film_is_found(page, tmp_path, transfers):
    url = page("arcane-s02e09", "Arcane S02E09")
    old = tmp_path / "Arcane S02E09 (2021)" / "Arcane S02E09 (2021).mkv"
    old.parent.mkdir()
    old.write_text(f"aniworld_episode_url={url}")
    assert FilmPalastEpisode(url, selected_path=str(tmp_path))._episode_path == old


@pytest.mark.parametrize(
    "slug, title",
    [("scream-7", "Scream 7"), ("ocean-s-8", "Ocean's 8"), ("se7en", "Se7en")],
)
def test_a_film_stays_a_film(page, tmp_path, slug, title):
    movie = FilmPalastEpisode(page(slug, title), selected_path=str(tmp_path))
    assert not movie.is_series
    assert movie.series_title is None
    assert movie._episode_path == (tmp_path / f"{title} (2021)" / f"{title} (2021).mkv")


def test_an_episode_does_not_search_for_an_english_page(page):
    episode = FilmPalastEpisode(page("arcane-s02e09", "Arcane S02E09"))
    assert episode.counterpart is None


def test_a_slug_without_a_separator_is_an_episode():
    episode = FilmPalastEpisode(BASE + "narcoss01e10-189")
    assert (episode.season_number, episode.episode_number) == (1, 10)


@pytest.mark.parametrize(
    "slug, title, show, season, number",
    [
        ("extant-s01e07e8", "Extant S01E07E8", "Extant", 1, 7),
        ("extant-s01e09e10", "Extant S01E09E10", "Extant", 1, 9),
        (
            "under-the-dome-s03e01e02",
            "Under the Dome S03E01E02",
            "Under the Dome",
            3,
            1,
        ),
    ],
)
def test_a_double_episode_is_saved_as_its_first(
    page, tmp_path, slug, title, show, season, number
):
    episode = FilmPalastEpisode(page(slug, title), selected_path=str(tmp_path))
    assert (episode.season_number, episode.episode_number) == (season, number)
    assert episode.series_title == show
    assert episode._episode_path == (
        tmp_path
        / show
        / f"Season {season:02d}"
        / f"{show} S{season:02d}E{number:03d}.mkv"
    )


@pytest.mark.parametrize(
    "title, show",
    [
        ("Extant S01E07E8", "Extant"),
        ("Extant S01E07E8 *ENGLISH*", "Extant"),
        ("Demo S02E03 (Englisch)", "Demo"),
        ("Extant S01E07E", "Extant"),
        ("Das Haus am See", "Das Haus am See"),
    ],
)
def test_only_an_episode_marker_is_cut_from_a_title(title, show):
    assert api_media.EPISODE_TITLE_SUFFIX.sub("", title) == show


def test_web_lists_double_episodes(page):
    slugs = [
        f"extant-s01e{number}" for number in ("06", "07e8", "09e10", "11", "12", "13")
    ]
    url = page(slugs[0], "Extant S01E06", slugs)
    episodes = api_media._single_page_episodes(resolve_provider(url), url)
    assert [(e["episode_number"], e["url"].removeprefix(BASE)) for e in episodes] == [
        (number, slug) for number, slug in zip((6, 7, 9, 11, 12, 13), slugs)
    ]


def test_web_lists_every_season_and_episode(page):
    url = page("arcane-s02e09", "Arcane S02E09", SLUGS)
    provider = resolve_provider(url)
    seasons = api_media._single_page_seasons(provider, url)
    assert [
        (s["season_number"], s["episode_count"], s["url"].removeprefix(BASE))
        for s in seasons
    ] == [(1, 2, "arcane-s01e01"), (2, 2, "arcane-s02e01")]
    episodes = api_media._single_page_episodes(provider, seasons[0]["url"])
    assert [(e["episode_number"], e["url"].removeprefix(BASE)) for e in episodes] == [
        (1, "arcane-s01e01"),
        (2, "arcane-s01e02"),
    ]


def test_episode_ticks_require_the_right_release(page, downloads, transfers):
    url = page("arcane-s02e09", "Arcane S02E09", SLUGS)
    FilmPalastEpisode(url).download()
    other = downloads / "Arcane/Season 02/Arcane S02E001.mkv"
    other.write_text(f"aniworld_episode_url={BASE}arcane-2026-s02e01")
    rows = api_media._single_page_episodes(resolve_provider(url), url)
    assert [(row["episode_number"], row["downloaded"]) for row in rows] == [
        (1, False),
        (9, True),
    ]


def test_web_lists_the_page_itself_without_an_episode_list(page):
    url = page("arcane-s02e09", "Arcane S02E09")
    seasons = api_media._single_page_seasons(resolve_provider(url), url)
    assert [(s["season_number"], s["url"]) for s in seasons] == [(2, url)]


def test_web_search_shows_a_series_once():
    results = [
        {"title": title, "url": BASE + slug}
        for title, slug in [
            ("Arcane S02E09", "arcane-s02e09"),
            ("Arcane S02E08", "arcane-s02e08"),
            ("Arcane", "arcane"),
            ("Der Dunkle Kristall: Ära des Widerstands S", "der-kristall-s01e02"),
        ]
    ]
    assert [r["title"] for r in api_media._one_per_show(results)] == [
        "Arcane",
        "Arcane",
        "Der Dunkle Kristall: Ära des Widerstands",
    ]


@pytest.fixture
def transfers(monkeypatch, episode_transfers):
    monkeypatch.setattr(FilmPalastEpisode, "stream_url", "https://example.test/stream")
    return episode_transfers


@pytest.mark.parametrize(
    "first, second, template",
    [
        ("demo-s01e01", "demo-s02e01", "{title}/{title} E{episode}.mkv"),
        ("demo-s01e01", "demo-s01e02", "{title}/{title} S{season}.mkv"),
        ("demo-s01e01", "demo-2026-s01e01", None),
        ("demo-s01e07e8", "demo-s01e07", None),
    ],
)
def test_collisions_preserve_the_first_episode(
    page, transfers, monkeypatch, first, second, template
):
    if template:
        monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", template)
    url = page(first, "Demo " + first.split("-")[-1].upper())
    episode = FilmPalastEpisode(url)
    episode.download()
    path = episode._episode_path
    assert path.read_text() == f"aniworld_episode_url={url}"
    FilmPalastEpisode(url.replace("https://", "http://www.") + "/").download()

    other = FilmPalastEpisode(page(second, "Demo " + second.split("-")[-1].upper()))
    assert other._episode_path == path
    with pytest.raises(ValueError, match="source conflict"):
        other.download()
    assert len(transfers) == 1
    assert path.read_text() == f"aniworld_episode_url={url}"


@pytest.mark.parametrize("source", ["arcane-s02e09", "arcane-s02e08"])
def test_legacy_reuse_requires_a_matching_source(page, transfers, downloads, source):
    url = page("arcane-s02e09", "Arcane S02E09")
    old = downloads / "Arcane S02E09 (2021)" / "Arcane S02E09 (2021).mkv"
    old.parent.mkdir()
    comment = f"aniworld_episode_url={BASE}{source}"
    old.write_text(comment)
    episode = FilmPalastEpisode(url)
    assert episode._episode_path == old
    if source == "arcane-s02e09":
        episode.download()
    else:
        with pytest.raises(ValueError, match="source conflict"):
            episode.download()
    assert not transfers
    assert old.read_text() == comment


@pytest.mark.parametrize("occupied", [False, True])
def test_untagged_film_style_episode_stays_in_place(
    page, transfers, downloads, occupied
):
    url = page("arcane-s02e09", "Arcane S02E09")
    old = downloads / "Arcane S02E09 (2021)" / "Arcane S02E09 (2021).mkv"
    old.parent.mkdir()
    old.write_bytes(b"old movie-style download")
    target = downloads / "Arcane/Season 02/Arcane S02E009.mkv"
    if occupied:
        target.parent.mkdir(parents=True)
        target.write_bytes(b"unknown")
        with pytest.raises(ValueError, match="source conflict: .*has no source tag"):
            FilmPalastEpisode(url).download()
        assert not transfers
        assert target.read_bytes() == b"unknown"
    else:
        FilmPalastEpisode(url).download()
        FilmPalastEpisode(url).download()
        assert len(transfers) == 1
        assert target.read_text() == f"aniworld_episode_url={url}"
    assert old.read_bytes() == b"old movie-style download"


def test_selected_text_and_only_valid_siblings_are_listed(monkeypatch):
    url = BASE + "a-b-s01e02"
    html = f"""
        <span class="selected">Episode 2</span>
        <a class='active getStaffelStream' href='/stream/a-b-s01e03/'>3</a>
        {link("a-b-s01e01")}{link("a-b-s01e01")}
        {link("ab-s01e04")}{link("another-s01e05")}{link("not-an-episode")}
        <a href="https://other.test/stream/a-b-s01e06" class="getStaffelStream">
        <a href="//[invalid" class="getStaffelStream">
        <a href="/stream/a-b-s01e07" class="other">
    """
    monkeypatch.setattr(FilmPalastEpisode, "_html", html)
    rows = api_media._single_page_episodes(resolve_provider(url), url)
    assert [row["url"] for row in rows] == [
        BASE + "a-b-s01e01",
        url,
        BASE + "a-b-s01e03",
    ]


@pytest.mark.parametrize(
    "label, host, expected",
    [
        ("", "VOE HD", ["German Dub"]),
        (" *ENGLISH*", "VOE HD", ["English Dub"]),
        ("", "Unknown", []),
    ],
)
def test_language_badges_use_only_the_fetched_page(monkeypatch, label, host, expected):
    url = BASE + "demo-s01e02"
    fetched = []

    def fetch(page_url, **kwargs):
        fetched.append(page_url)
        return f"""
            <em itemprop="name">Demo S01E02{label}</em>
            <li><p class="hostName">{host}</p></li>
            <li class="streamPlayBtn"><a href="https://voe.sx/abc">Play</a></li>
            {link("demo-s01e01")}{link("demo-s01e02")}
        """

    monkeypatch.setattr("aniworld.models.filmpalast_to.episode.get_html", fetch)
    rows = api_media._single_page_episodes(resolve_provider(url), url)
    assert [row["available_languages"] for row in rows] == [[], expected]
    assert fetched == [url]


def test_compact_slugs_group_with_one_show_and_keep_remakes_and_films(page):
    first = "the-last-ship-s01e01"
    legacy = "thelastships04e03-164"
    remake = "the-last-ship-2026-s01e01"
    film = "the-last-ship"
    url = page(legacy, "The Last Ship S04E03", [first, legacy, remake, film])
    seasons = api_media._single_page_seasons(resolve_provider(url), url)
    assert [s["season_number"] for s in seasons] == [1, 4]
    results = [
        {"title": "The Last Ship", "url": BASE + slug}
        for slug in (first, legacy, remake, film)
    ]
    assert api_media._one_per_show(results) == [results[0], *results[2:]]


def test_similar_show_slugs_are_not_merged():
    results = [
        {"title": "Demo", "url": BASE + slug}
        for slug in ("a-bc-s01e01", "ab-c-s02e01", "abcs01e01-164")
    ]
    assert api_media._one_per_show(results) == results


def test_series_path_tracks_language_and_output_folder(page, monkeypatch, tmp_path):
    monkeypatch.setenv(
        "ANIWORLD_NAMING_TEMPLATE",
        "{title}/{language}/S{season}E{episode}.mp4",
    )
    url = page("demo-s02e03", "Demo S02E03 *ENGLISH*")
    episode = FilmPalastEpisode(url, selected_path=tmp_path)
    assert episode._episode_path == tmp_path / "Demo/German Dub/S02E003.mp4"
    episode.selected_language = "English Dub"
    assert episode._episode_path == tmp_path / "Demo/English Dub/S02E003.mp4"
    episode.selected_path = tmp_path / "other"
    assert episode._episode_path == tmp_path / "other/Demo/English Dub/S02E003.mp4"


def test_an_episode_named_by_v5_8_6_is_reused(page, transfers, monkeypatch, downloads):
    """The old formatter kept the dangling dash of an empty value."""
    monkeypatch.setenv(
        "ANIWORLD_SERIES_NAMING_TEMPLATE",
        "{title} - {year}/{title} S{season}E{episode}",
    )
    url = page("arcane-s02e09", "Arcane S02E09")
    old = downloads / "Arcane -" / "Arcane S02E009.mkv"
    old.parent.mkdir()
    old.write_text(f"aniworld_episode_url={url}")
    episode = FilmPalastEpisode(url)
    assert episode._episode_path == old
    episode.download()
    assert not transfers

    new = FilmPalastEpisode(page("arcane-s02e08", "Arcane S02E08"))
    assert new._episode_path == downloads / "Arcane" / "Arcane S02E008.mkv"
