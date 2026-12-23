"""FilmPalast lists the English dub of a film as a separate "*ENGLISH*" page."""

from types import SimpleNamespace

import niquests
import pytest

from aniworld import search
from aniworld.models.common import http
from aniworld.models.filmpalast_to import FilmPalastEpisode
from aniworld.web import media

BASE = "https://filmpalast.to/stream/"
ENGLISH, GERMAN = "English Dub", "German Dub"


def film(title, year, director, code):
    return f"""
        <em itemprop="name">{title}</em>
        <li>Ver&ouml;ffentlicht: {year}</li>
        <a href="/search/director/x" class="rb">{director}</a>
        <li class="hostBg rb"> <p class="hostName">VOE HD</p></li>
        <li class="streamPlayBtn clearfix rb">
        <a class="button rb iconPlay" href="https://voe.sx/{code}">Play</a></li>"""


PAGES = {
    "avengers-doomsday": film("Avengers: Doomsday", 2026, "Joe Russo", "de"),
    "avengers-doomsday-english": film(
        "Avengers: Doomsday *ENGLISH*", 2026, "Joe Russo", "en"
    ),
    # The pages of one film can disagree on the year
    "the-gentlemen": film("The Gentlemen", 2020, "Guy Ritchie", "de"),
    "the-gentlemen-english": film("The Gentlemen *ENGLISH*", 2019, "Guy Ritchie", "en"),
    "cocaine-bear": film("Cocaine Bear", 2023, "Elizabeth Banks", "de"),
    "cocaine-bear-englisch": film(
        "Cocaine Bear (Englisch)", 2023, "Elizabeth Banks", "en"
    ),
    # Same slug, other film
    "resident-evil": film("Resident Evil", 2002, "Paul W. S. Anderson", "de"),
    "resident-evil-english": film(
        "Resident Evil *ENGLISH*", 2026, "Zach Cregger", "en"
    ),
    # The normal page of a remake carries a year in its slug
    "shelter": film("Shelter", 2010, "Måns Mårlind", "de"),
    "shelter-2026": film("Shelter *2026*", 2026, "Ric Roman Waugh", "de"),
    "shelter-english": film("Shelter *ENGLISH*", 2026, "Ric Roman Waugh", "en"),
    "whistle-2025": film("Whistle (2025)", 2026, "Corin Hardy", "de"),
    "whistle-english": film("Whistle *ENGLISH*", 2026, "Corin Hardy", "en"),
    "hangman": film("Hangman", 2016, "Adam Mason", "de"),
    "hangman-english": film("Hangman *ENGLISH*", 2017, "Johnny Martin", "en"),
    "johnny": film("Johnny", 2022, "Daniel Jaroszek", "de"),
    "johnny-english": film("Johnny English", 2003, "Peter Howitt", "de"),
    "iron-lung-english": film("Iron Lung *ENGLISH*", 2026, "Mark Fischbach", "en"),
}
PAIRS = [
    ("avengers-doomsday", "avengers-doomsday-english"),
    ("the-gentlemen", "the-gentlemen-english"),
    ("cocaine-bear", "cocaine-bear-englisch"),
    ("shelter-2026", "shelter-english"),
    ("whistle-2025", "whistle-english"),
]


@pytest.fixture
def site(monkeypatch):
    """Serve PAGES and record which of them were requested."""
    requested = []
    failing = set()

    def get(url, **kwargs):
        slug = url.removeprefix(BASE)
        requested.append(slug)
        response = niquests.Response()
        response.url = url
        response.status_code = 503 if slug in failing else 200
        if slug not in PAGES:
            response.status_code = 404
        response._content = PAGES.get(slug, "").encode()
        response.encoding = "utf-8"
        return response

    monkeypatch.setattr(http.GLOBAL_SESSION, "get", get)
    return SimpleNamespace(requested=requested, failing=failing)


@pytest.mark.parametrize("normal, english", PAIRS)
def test_both_pages_offer_both_languages(site, normal, english):
    for slug in (normal, english):
        movie = FilmPalastEpisode(BASE + slug)
        assert media.provider_map(movie.provider_data) == {
            GERMAN: ["VOE"],
            ENGLISH: ["VOE"],
        }
        assert movie.provider_link(GERMAN, "VOE") == "https://voe.sx/de"
        assert movie.provider_link(ENGLISH, "VOE") == "https://voe.sx/en"


@pytest.mark.parametrize(
    "slug, language",
    [
        ("resident-evil", GERMAN),
        ("resident-evil-english", ENGLISH),
        ("shelter", GERMAN),
        ("hangman", GERMAN),
        ("hangman-english", ENGLISH),
        ("johnny", GERMAN),
        ("johnny-english", GERMAN),
        ("iron-lung-english", ENGLISH),
    ],
)
def test_other_films_with_a_matching_slug_stay_apart(site, slug, language):
    movie = FilmPalastEpisode(BASE + slug)
    assert list(media.provider_map(movie.provider_data)) == [language]
    missing = GERMAN if language == ENGLISH else ENGLISH
    assert movie.available_providers(missing) == ()
    assert movie.provider_link(missing, "VOE") is None


def test_each_language_keeps_its_own_file(site, tmp_path):
    movie = FilmPalastEpisode(BASE + "avengers-doomsday", selected_path=str(tmp_path))
    movie.selected_language = ENGLISH
    assert movie._file_name == "Avengers Doomsday ENGLISH (2026)"
    assert movie.redirect_url == "https://voe.sx/en"
    movie.selected_language = GERMAN
    assert movie._file_name == "Avengers Doomsday (2026)"
    assert movie.redirect_url == "https://voe.sx/de"


def test_the_pages_own_language_needs_no_lookup(site):
    movie = FilmPalastEpisode(BASE + "avengers-doomsday", selected_language=GERMAN)
    assert movie.available_providers() == ("VOE",)
    assert movie._file_name == "Avengers Doomsday (2026)"
    assert site.requested == ["avengers-doomsday"]


def test_a_failed_lookup_keeps_this_page_and_is_retried(site):
    site.failing.add("avengers-doomsday-english")
    movie = FilmPalastEpisode(BASE + "avengers-doomsday")
    assert list(media.provider_map(movie.provider_data)) == [GERMAN]
    with pytest.raises(niquests.exceptions.HTTPError):
        movie.provider_link(ENGLISH, "VOE")
    site.failing.clear()
    assert list(media.provider_map(movie.provider_data)) == [GERMAN, ENGLISH]


def test_an_error_on_the_page_itself_is_raised_once(site):
    site.failing.add("avengers-doomsday")
    movie = FilmPalastEpisode(BASE + "avengers-doomsday")
    with pytest.raises(niquests.exceptions.HTTPError):
        _ = movie.provider_data
    assert site.requested == ["avengers-doomsday"]


def cards(*slugs):
    return "".join(
        f'<article class="liste"><h2><a href="//filmpalast.to/stream/{slug}" '
        f'title="{slug}">{slug}</a></h2></article>'
        for slug in slugs
    )


@pytest.mark.parametrize("english_first", [False, True])
def test_a_list_shows_a_film_once(site, english_first):
    slugs = ["avengers-doomsday", "avengers-doomsday-english", "iron-lung-english"]
    if english_first:
        slugs.reverse()
    results = search._parse_filmpalast_cards(cards(*slugs), "https://filmpalast.to")
    assert {result["url"].removeprefix(BASE) for result in results} == {
        "avengers-doomsday",
        "iron-lung-english",
    }
    assert len(results) == 2


def test_a_list_keeps_remakes_and_names_containing_english(site):
    slugs = ["resident-evil", "resident-evil-english", "johnny", "johnny-english"]
    results = search._parse_filmpalast_cards(cards(*slugs), "https://filmpalast.to")
    assert [result["url"].removeprefix(BASE) for result in results] == slugs


def test_a_list_merges_a_remake_with_its_own_page_only(site):
    slugs = ["shelter", "shelter-english", "shelter-2026"]
    results = search._parse_filmpalast_cards(cards(*slugs), "https://filmpalast.to")
    assert [result["url"].removeprefix(BASE) for result in results] == [
        "shelter",
        "shelter-2026",
    ]


def test_a_list_survives_a_failed_lookup(site):
    site.failing.add("avengers-doomsday-english")
    slugs = ["avengers-doomsday", "avengers-doomsday-english"]
    results = search._parse_filmpalast_cards(cards(*slugs), "https://filmpalast.to")
    assert [result["url"].removeprefix(BASE) for result in results] == slugs
