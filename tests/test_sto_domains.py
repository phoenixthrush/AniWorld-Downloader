from urllib.parse import urljoin

import pytest

from aniworld.config import STO_ALL_HOSTS
from aniworld.models.s_to import SerienstreamSeason, SerienstreamSeries

BASES = [""] + [
    f"{scheme}://{prefix}{host}"
    for host in STO_ALL_HOSTS
    for scheme in ("http", "https")
    for prefix in ("", "www.")
]


@pytest.mark.parametrize("base", BASES)
def test_season_and_metadata_extraction(base):
    series = SerienstreamSeries("https://serienstream.to/serie/from")
    season_url = f"{base}/serie/from/staffel-1"
    series._SerienstreamSeries__html = (
        f'<a href="{season_url}">Season 1</a>'
        f'<a class="small text-muted" href="{base}/jahr/2022">2022</a>'
        f'<img data-src="{base}/media/images/channel/desktop/from.jpg">'
    )
    assert series.season_count == 1
    assert [season.url for season in series.seasons] == [
        urljoin(series.url, season_url)
    ]
    assert series.release_year == "2022"
    assert (
        series.poster_url
        == "https://serienstream.to/media/images/channel/desktop/from.jpg"
    )


def test_series_metadata_groups_keep_link_order_and_the_first_matching_group():
    series = SerienstreamSeries("https://serienstream.to/serie/from")
    series._SerienstreamSeries__html = """
        <li class="series-group"><strong class="me-1">Genre:</strong>
            <a href="/genre/horror" class="link-light"> Horror </a>
            <a href="/genre/drama" class="link-light">Drama</a>
        </li>
        <li class="series-group"><strong class="me-1">Genre:</strong>
            <a href="/genre/comedy" class="link-light">Comedy</a>
        </li>
        <li class="series-group"><strong class="me-1">Regisseur:</strong>
            <a href="/regisseur/a" class="link-light">A</a>
            <span class="extra-items d-none"><a href="/regisseur/b" class="link-light">B</a></span>
        </li>
        <li class="series-group"><strong class="me-1">Besetzung:</strong>
            <a href="/schauspieler/c" class="link-light">C &amp; D</a>
        </li>
        <li class="series-group"><strong class="me-1">Produzent:</strong>
            <a href="/produzent/e" class="link-light">E</a>
        </li>
        <li class="series-group"><strong class="me-1">Land:</strong>
            <a href="/land/usa" class="link-light">USA</a>
            <a href="/land/kanada" class="link-light">Kanada</a>
        </li>
    """

    assert series.genres == ["Horror", "Drama"]
    assert series.directors == ["A", "B"]
    assert series.actors == ["C &amp; D"]
    assert series.producer == ["E"]
    assert series.country == "USA"


def test_series_metadata_groups_without_links_use_empty_defaults():
    series = SerienstreamSeries("https://serienstream.to/serie/from")
    series._SerienstreamSeries__html = """
        <li class="series-group"><strong class="me-1">Land:</strong>
            <a href="/land/usa" class="other-link">USA</a>
        </li>
    """

    assert series.genres == series.directors == series.actors == series.producer == []
    assert series.country is None


@pytest.mark.parametrize("base", BASES)
def test_episode_extraction(base):
    series = SerienstreamSeries("https://serienstream.to/serie/from")
    season = SerienstreamSeason(f"{series.url}/staffel-1", series=series)
    episode_url = f"{base}/serie/from/staffel-1/episode-1"
    season._SerienstreamSeason__html = f'<a href="{episode_url}">Episode 1</a>'
    assert season.episode_count == 1
    assert [episode.url for episode in season.episodes] == [
        urljoin(season.url, episode_url)
    ]


def test_unrelated_domains_are_not_extracted():
    series = SerienstreamSeries("https://serienstream.to/serie/from")
    season = SerienstreamSeason(f"{series.url}/staffel-1", series=series)
    series._SerienstreamSeries__html = (
        '<a href="https://serienstream.to.example.org/serie/from/staffel-1">Wrong</a>'
    )
    season._SerienstreamSeason__html = (
        '<a href="https://example.org/serie/from/staffel-1/episode-1">Wrong</a>'
    )
    assert series.seasons == []
    assert series.season_count == 0
    assert season.episodes == []
    assert season.episode_count == 0


def test_episode_languages_are_read_from_season_rows():
    series = SerienstreamSeries("https://serienstream.to/serie/from")
    season = SerienstreamSeason(f"{series.url}/staffel-1", series=series)
    season._SerienstreamSeason__html = """
        <tr class="episode-row">
          <td><a href="/serie/from/staffel-1/episode-1">Episode 1</a></td>
          <td><i class="svg-flag-german"></i><i class="svg-flag-english"></i></td>
        </tr>
        <tr class="episode-row active">
          <td><a href="/serie/from/staffel-1/episode-2">Episode 2</a></td>
          <td><i class="svg-flag-german"></i></td>
        </tr>
    """

    assert season.episode_languages == {
        1: ("German Dub", "English Dub"),
        2: ("German Dub",),
    }


@pytest.mark.parametrize(
    ("dub_flags", "expected"),
    [
        ("", ("German Sub",)),
        ('<i class="svg-flag-german"></i>', ("German Dub", "German Sub")),
        ('<i class="svg-flag-english"></i>', ("German Sub", "English Dub")),
    ],
)
def test_subtitle_flag_is_german_sub_not_an_english_dub(dub_flags, expected):
    season = SerienstreamSeason("https://serienstream.to/serie/fairy-tail/staffel-8")
    season._SerienstreamSeason__html = f"""
        <tr class="episode-row">
          <td><a href="/serie/fairy-tail/staffel-8/episode-1">Episode 1</a></td>
          <td>
            <svg class="watch-language large svg-flag-english-german">
              <use href="#icon-flag-english-german"></use>
            </svg>
            {dub_flags}
          </td>
        </tr>
        <tr class="episode-row">
          <td><a href="/serie/fairy-tail/staffel-8/episode-2">Episode 2</a></td>
        </tr>
    """

    assert season.episode_languages == {1: expected}


def test_unknown_flags_keep_an_empty_language_row():
    season = SerienstreamSeason("https://serienstream.to/serie/from/staffel-1")
    season._SerienstreamSeason__html = """
        <tr class="episode-row">
          <td><a href="/serie/from/staffel-1/episode-1">Episode 1</a></td>
          <td><i class="svg-flag-japanese"></i></td>
        </tr>
    """

    assert season.episode_languages == {1: ()}
