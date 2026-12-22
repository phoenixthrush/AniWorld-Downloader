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


def test_an_episode_saved_like_a_film_is_found(page, tmp_path):
    url = page("arcane-s02e09", "Arcane S02E09")
    old = tmp_path / "Arcane S02E09 (2021)" / "Arcane S02E09 (2021).mkv"
    old.parent.mkdir()
    old.touch()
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
