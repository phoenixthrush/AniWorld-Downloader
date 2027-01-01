"""FilmPalast lists the English dub of a film as a separate "*ENGLISH*" page."""

import sys
from pathlib import Path
from types import SimpleNamespace

import niquests
import pytest

from aniworld import entry, search
from aniworld.models.common import common, http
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
    "harbor": film("Harbor", 2026, "A. North", "de"),
    "harbor-english": film("Harbor", 2026, "A. North", "en"),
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


@pytest.mark.parametrize(
    "slug,default,flags,expected,code",
    [
        ("avengers-doomsday-english", GERMAN, [], ENGLISH, "en"),
        ("avengers-doomsday-english", GERMAN, ["--language", GERMAN], GERMAN, "de"),
        ("avengers-doomsday", GERMAN, ["-l", ENGLISH], ENGLISH, "en"),
        ("avengers-doomsday", ENGLISH, [], ENGLISH, "en"),
        ("iron-lung-english", GERMAN, [], ENGLISH, "en"),
        ("cocaine-bear-englisch", GERMAN, [], ENGLISH, "en"),
        ("johnny-english", GERMAN, [], GERMAN, "de"),
    ],
)
def test_direct_cli_uses_english_page_unless_overridden(
    site, monkeypatch, slug, default, flags, expected, code
):
    monkeypatch.setenv("ANIWORLD_LANGUAGE", default)
    monkeypatch.setattr(sys, "argv", ["aniworld", BASE + slug, *flags])
    selected = []
    monkeypatch.setattr(
        FilmPalastEpisode,
        "download",
        lambda movie: selected.append((movie.selected_language, movie.redirect_url)),
    )
    assert entry.aniworld() == 0
    assert selected == [(expected, f"https://voe.sx/{code}")]


@pytest.mark.parametrize("source", ["--no-menu", "--episode-file"])
def test_batch_language_is_local_to_each_url(site, monkeypatch, tmp_path, source):
    urls = [BASE + "iron-lung-english", BASE + "avengers-doomsday"]
    if source == "--episode-file":
        path = tmp_path / "movies.txt"
        path.write_text("\n".join(urls))
        urls = [str(path)]
    monkeypatch.setenv("ANIWORLD_LANGUAGE", GERMAN)
    monkeypatch.setattr(sys, "argv", ["aniworld", source, *urls])
    selected = []
    monkeypatch.setattr(
        FilmPalastEpisode,
        "download",
        lambda movie: selected.append(movie.selected_language),
    )
    assert entry.aniworld() == 0
    assert selected == [ENGLISH, GERMAN]


@pytest.mark.parametrize("folders", ["0", "1"])
def test_slug_only_english_release_has_its_own_path(site, monkeypatch, folders):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", folders)
    monkeypatch.setenv("ANIWORLD_LANG_SEPARATION", "0")

    movie = FilmPalastEpisode(BASE + "harbor", selected_language=GERMAN)
    german = movie._episode_path
    movie.selected_language = ENGLISH
    english = movie._episode_path
    assert german.stem == "Harbor (2026)"
    assert english.stem == "Harbor ENGLISH (2026)"
    direct = FilmPalastEpisode(BASE + "harbor-english", selected_language=ENGLISH)
    assert direct._episode_path == english
    assert site.requested == ["harbor", "harbor-english", "harbor-english"]


def test_same_year_with_conflicting_directors_keeps_both_films(site, monkeypatch):
    monkeypatch.setitem(
        PAGES, "harbor-english", film("Harbor *ENGLISH*", 2026, "B. West", "en")
    )
    slugs = ["harbor", "harbor-english"]
    results = search._parse_filmpalast_cards(cards(*slugs), "https://filmpalast.to")
    assert [row["url"] for row in results] == [BASE + slug for slug in slugs]
    assert FilmPalastEpisode(BASE + "harbor").provider_link(ENGLISH, "VOE") is None
    assert (
        FilmPalastEpisode(BASE + "harbor-english").provider_link(GERMAN, "VOE") is None
    )


@pytest.mark.parametrize("folders", ["0", "1"])
def test_old_english_file_is_reused_and_never_takes_german_audio(
    site, monkeypatch, downloads, folders
):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", folders)
    folder = downloads / "Harbor (2026)" if folders == "1" else downloads
    folder.mkdir(exist_ok=True)
    old = folder / "Harbor (2026).mkv"
    old.write_bytes(b"old")
    monkeypatch.setattr(
        "ffmpeg.probe",
        lambda path: {
            "streams": [
                {"codec_type": "video"},
                {"codec_type": "audio", "tags": {"language": "eng"}},
            ]
        },
    )

    movie = FilmPalastEpisode(BASE + "harbor", selected_language=ENGLISH)
    assert movie._episode_path == old
    assert common._media_title(movie) == "Harbor ENGLISH (2026)"
    movie.selected_language = GERMAN
    assert movie._episode_path.stem == "Harbor GERMAN (2026)"
    movie.selected_path = str(downloads / "other")
    assert movie._episode_path.stem == "Harbor (2026)"


def test_an_old_mistagged_english_release_is_left_alone(site, monkeypatch, downloads):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", "0")
    monkeypatch.setattr(
        "ffmpeg.probe",
        lambda path: {
            "streams": [
                {"codec_type": "video"},
                {"codec_type": "audio", "tags": {"language": "deu"}},
            ]
        },
    )
    old = downloads / "Iron Lung ENGLISH (2026).mkv"
    old.write_bytes(b"old")
    url = BASE + "iron-lung-english"
    movie = FilmPalastEpisode(url, selected_language=ENGLISH)
    assert movie._episode_path == downloads / "Iron Lung ENGLISH (2026) [eng].mkv"
    movie._episode_path.write_bytes(b"other")
    conflict = FilmPalastEpisode(url, selected_language=ENGLISH)
    with pytest.raises(FileExistsError):
        _ = conflict._episode_path
    assert common._media_title(conflict) == "Iron Lung ENGLISH (2026)"


@pytest.mark.parametrize("folders", ["0", "1"])
def test_ambiguous_german_movie_gets_one_verified_copy(
    site, monkeypatch, downloads, episode_transfers, folders
):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", folders)
    streams = []

    def stream(movie):
        streams.append(movie.redirect_url)
        return "https://example.test/stream"

    monkeypatch.setattr(FilmPalastEpisode, "stream_url", property(stream))
    folder = downloads / "Harbor (2026)" if folders == "1" else downloads
    folder.mkdir(exist_ok=True)
    old = folder / "Harbor (2026).mkv"
    old.write_bytes(b"possibly English with a German audio tag")
    for slug in ("harbor-english", "harbor"):
        movie = FilmPalastEpisode(BASE + slug, selected_language=GERMAN)
        movie.download()
        assert movie._episode_path.stem == "Harbor GERMAN (2026)"
        assert movie._episode_path.read_text() == f"aniworld_episode_url={BASE}harbor"
        assert common._media_title(movie) == "Harbor (2026)"
        # Once the German copy exists, the English page can go offline.
        site.failing.add("harbor-english")
    assert streams == ["https://voe.sx/de"]
    assert len(episode_transfers) == 1
    assert old.read_bytes() == b"possibly English with a German audio tag"


def test_legacy_german_movie_with_a_distinct_english_title_is_reused(
    site, monkeypatch, downloads, episode_transfers
):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", "0")
    old = downloads / "Avengers Doomsday (2026).mkv"
    old.write_bytes(b"untagged German")
    movie = FilmPalastEpisode(BASE + "avengers-doomsday", selected_language=GERMAN)
    movie.download()
    assert movie._episode_path == old
    assert old.read_bytes() == b"untagged German"
    assert not episode_transfers


def test_a_replaced_legacy_movie_is_rechecked_before_download(
    site, monkeypatch, downloads, episode_transfers
):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", "0")
    monkeypatch.setattr(FilmPalastEpisode, "stream_url", "https://example.test/stream")
    old = downloads / "Avengers Doomsday (2026).mkv"
    old.write_bytes(b"untagged German")
    movie = FilmPalastEpisode(BASE + "avengers-doomsday", selected_language=GERMAN)
    assert movie._episode_path == old
    replacement = f"aniworld_episode_url={BASE}other"
    old.write_text(replacement)
    movie.download()
    assert old.read_text() == replacement
    assert len(episode_transfers) == 1
    assert movie._episode_path.read_text() == f"aniworld_episode_url={movie.url}"


def test_verified_plain_german_movie_needs_no_lookup_or_duplicate(
    site, monkeypatch, episode_transfers
):
    monkeypatch.setattr(FilmPalastEpisode, "stream_url", "https://example.test/stream")
    for _ in range(2):
        movie = FilmPalastEpisode(BASE + "harbor", selected_language=GERMAN)
        movie.download()
        assert movie._episode_path.stem == "Harbor (2026)"
        assert movie._episode_path.read_text() == f"aniworld_episode_url={BASE}harbor"
    assert len(episode_transfers) == 1
    assert site.requested == ["harbor", "harbor"]


def test_occupied_german_alternate_is_not_assumed_safe(
    site, monkeypatch, downloads, episode_transfers
):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", "0")
    old = downloads / "Harbor (2026).mkv"
    old.write_bytes(b"ambiguous")
    alternate = downloads / "Harbor GERMAN (2026).mkv"
    alternate.write_bytes(b"unknown")
    with pytest.raises(FileExistsError):
        FilmPalastEpisode(BASE + "harbor", selected_language=GERMAN).download()
    assert not episode_transfers
    assert old.read_bytes() == b"ambiguous"
    assert alternate.read_bytes() == b"unknown"


def test_dubs_stay_apart_under_a_custom_movie_template(
    site, monkeypatch, downloads, episode_transfers
):
    monkeypatch.setenv("ANIWORLD_MOVIE_NAMING_TEMPLATE", "Films/{title}.mkv")
    monkeypatch.setattr(FilmPalastEpisode, "stream_url", "https://example.test/stream")
    for language, name in ((GERMAN, "Harbor"), (ENGLISH, "Harbor ENGLISH")):
        movie = FilmPalastEpisode(BASE + "harbor", selected_language=language)
        movie.download()
        assert movie._episode_path == downloads / "Films" / f"{name}.mkv"
    assert len(episode_transfers) == 2


def test_a_finished_movie_gets_its_resolution_and_is_found_again(
    site, monkeypatch, downloads, episode_transfers
):
    monkeypatch.setenv("ANIWORLD_MOVIE_NAMING_TEMPLATE", "{title} {resolution}.mkv")
    monkeypatch.setattr(FilmPalastEpisode, "stream_url", "https://example.test/stream")
    monkeypatch.setattr(common, "_read_container_resolution", lambda _: "1080p")
    for _ in range(2):
        movie = FilmPalastEpisode(BASE + "harbor", selected_language=GERMAN)
        movie.download()
        assert movie._episode_path == downloads / "Harbor 1080p.mkv"
    assert len(episode_transfers) == 1


def test_a_new_template_still_finds_the_older_movie(site, monkeypatch, downloads):
    monkeypatch.setenv("ANIWORLD_MOVIE_NAMING_TEMPLATE", "Films/{title}.mkv")
    old = downloads / "Harbor (2026)" / "Harbor (2026).mkv"
    old.parent.mkdir()
    old.write_text(f"aniworld_episode_url={BASE}harbor")
    streams = [
        {"codec_type": kind, "tags": {"language": "deu"}} for kind in ("video", "audio")
    ]
    monkeypatch.setattr(
        "ffmpeg.probe",
        lambda path: {
            "streams": streams,
            "format": {"tags": {"comment": Path(path).read_text()}},
        },
    )
    movie = FilmPalastEpisode(BASE + "harbor", selected_language=GERMAN)
    assert movie._episode_path == old
    movie.selected_language = ENGLISH
    assert movie._episode_path == downloads / "Films" / "Harbor ENGLISH.mkv"
