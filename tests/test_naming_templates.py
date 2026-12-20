"""One naming template per media type, shared by every site."""

from types import SimpleNamespace

import pytest

from aniworld.models.common.naming import (
    format_path,
    naming_extension,
    naming_template,
    numbered_episode_path,
    title_folder,
)

SERIES = {
    "title": "Naruto",
    "year": "2002",
    "imdbid": "tt0409591",
    "season": "01",
    "episode": "001",
    "language": "German Dub",
}


@pytest.fixture(autouse=True)
def default_templates(monkeypatch):
    for key in (
        "ANIWORLD_NAMING_TEMPLATE",
        "ANIWORLD_SERIES_NAMING_TEMPLATE",
        "ANIWORLD_MOVIE_NAMING_TEMPLATE",
        "ANIWORLD_MANGA_NAMING_TEMPLATE",
    ):
        monkeypatch.delenv(key, raising=False)


def test_defaults(tmp_path):
    assert format_path(tmp_path, "series", SERIES) == (
        tmp_path
        / "Naruto (2002) [imdbid-tt0409591]"
        / "Season 01"
        / "Naruto S01E001.mkv"
    )
    assert format_path(tmp_path, "movie", {"title": "Your Name", "year": 2016}) == (
        tmp_path / "Your Name (2016)" / "Your Name (2016).mkv"
    )
    manga = {"title": "One Piece", "type": "Chapter", "number": "10.5", "name": "X"}
    assert format_path(tmp_path, "manga", manga) == (
        tmp_path / "One Piece" / "Chapter 10.5 - X"
    )


def test_missing_values_leave_no_debris(tmp_path):
    values = {**SERIES, "year": None, "imdbid": ""}
    assert format_path(tmp_path, "series", values) == (
        tmp_path / "Naruto" / "Season 01" / "Naruto S01E001.mkv"
    )
    assert (
        format_path(tmp_path, "movie", {"title": "A B"}) == tmp_path / "A B" / "A B.mkv"
    )
    manga = {"title": "T", "type": "Volume", "number": "1", "name": ""}
    assert format_path(tmp_path, "manga", manga) == tmp_path / "T" / "Volume 1"


def test_year_range_becomes_first_year(tmp_path):
    path = format_path(tmp_path, "series", {**SERIES, "year": "2018-2023"})
    assert path.parent.parent.name == "Naruto (2018) [imdbid-tt0409591]"


def test_every_folder_level_is_kept_and_nothing_escapes_the_root(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "ANIWORLD_SERIES_NAMING_TEMPLATE",
        "../../{title}/a/b/{title} - S{season}E{episode} - {language}.mp4",
    )
    assert format_path(tmp_path, "series", {**SERIES, "language": ""}) == (
        tmp_path / "Naruto" / "a" / "b" / "Naruto - S01E001.mp4"
    )


def test_values_cannot_add_separators_or_reserved_names(tmp_path):
    path = format_path(tmp_path, "series", {**SERIES, "title": "../AC/DC: x?"})
    assert path.relative_to(tmp_path).parts[0].startswith("..ACDC x")
    con = format_path(tmp_path, "movie", {"title": "CON"})
    assert con == tmp_path / "CON_" / "CON_.mkv"


def test_trailing_dots_and_long_names(tmp_path):
    path = format_path(tmp_path, "movie", {"title": "Dr. Stone..."})
    assert path == tmp_path / "Dr. Stone" / "Dr. Stone.mkv"
    long = format_path(tmp_path, "movie", {"title": "X" * 300})
    assert all(len(part.encode()) <= 200 for part in long.relative_to(tmp_path).parts)
    assert long.suffix == ".mkv"


def test_literal_braces_for_plex_ids(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "ANIWORLD_SERIES_NAMING_TEMPLATE",
        "{title} ({year}) {{imdb-{imdbid}}}/{title} S{season}E{episode}.mkv",
    )
    assert format_path(tmp_path, "series", SERIES).parent.name == (
        "Naruto (2002) {imdb-tt0409591}"
    )
    no_id = format_path(tmp_path, "series", {**SERIES, "imdbid": None})
    assert no_id.parent.name == "Naruto (2002)"


def test_percent_placeholders(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIWORLD_MOVIE_NAMING_TEMPLATE", "%title%/%title% (%year%).mp4")
    assert format_path(tmp_path, "movie", {"title": "M", "year": "1999"}) == (
        tmp_path / "M" / "M (1999).mp4"
    )


@pytest.mark.parametrize(
    "kind, template, field",
    [
        ("series", "{foo}/{title}", "{foo}"),
        ("series", "{title} S{season:02}", "{season:02}"),
        ("movie", "{title} S{season}", "{season}"),
        ("manga", "{title}/{episode}", "{episode}"),
    ],
)
def test_unknown_placeholders_are_named(tmp_path, monkeypatch, kind, template, field):
    monkeypatch.setenv(f"ANIWORLD_{kind.upper()}_NAMING_TEMPLATE", template)
    with pytest.raises(ValueError, match=r"Unsupported placeholder") as error:
        format_path(tmp_path, kind, {})
    assert field in str(error.value)


def test_template_without_a_file_name_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIWORLD_MOVIE_NAMING_TEMPLATE", "{title}/{imdbid}")
    with pytest.raises(ValueError, match="gives no file name"):
        format_path(tmp_path, "movie", {"title": "M"})


def test_movie_without_folder_and_file_values(tmp_path):
    assert format_path(tmp_path, "movie", {"title": "M", "year": 1}, folders=False) == (
        tmp_path / "M.mkv"
    )
    path = format_path(tmp_path, "series", SERIES, file_values={"title": "Video"})
    assert path.parent.parent.name.startswith("Naruto")
    assert path.name == "Video S01E001.mkv"


def test_old_single_template_still_names_series(monkeypatch):
    monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", "{title}/{title} E{episode}.mp4")
    assert naming_template("series") == "{title}/{title} E{episode}.mp4"
    assert naming_extension("series") == "mp4"
    assert naming_extension("movie") == "mkv"
    monkeypatch.setenv("ANIWORLD_SERIES_NAMING_TEMPLATE", "{title} E{episode}.mkv")
    assert naming_template("series") == "{title} E{episode}.mkv"


def test_title_folder(tmp_path):
    assert title_folder(tmp_path, tmp_path / "A" / "B" / "c.mkv") == tmp_path / "A"
    assert title_folder(tmp_path, tmp_path / "c.mkv") == tmp_path


def _episode(tmp_path, year="2018-2023", imdb="tt1"):
    return SimpleNamespace(
        series=SimpleNamespace(title_cleaned="Show", release_year=year, imdb=imdb),
        season=SimpleNamespace(season_number=1),
        selected_language="German Dub",
        selected_path=str(tmp_path),
        _file_extension="mkv",
    )


def test_new_series_use_the_new_folder(tmp_path):
    base, path = numbered_episode_path(_episode(tmp_path), 2)
    assert base == tmp_path / "Show (2018) [imdbid-tt1]"
    assert path == base / "Season 01" / "Show S01E002.mkv"


@pytest.mark.parametrize(
    "year, imdb, old_folder",
    [
        ("2018-2023", "tt1", "Show (2018-2023) [imdbid-tt1]"),
        (None, None, "Show (None) [imdbid-None]"),
    ],
)
def test_series_already_on_disk_keep_their_folder(tmp_path, year, imdb, old_folder):
    (tmp_path / old_folder / "Season 01").mkdir(parents=True)
    base, path = numbered_episode_path(_episode(tmp_path, year, imdb), 2)
    assert base == tmp_path / old_folder
    assert path == base / "Season 01" / "Show S01E002.mkv"


def test_new_folder_wins_once_it_exists(tmp_path):
    (tmp_path / "Show (2018-2023) [imdbid-tt1]").mkdir()
    (tmp_path / "Show (2018) [imdbid-tt1]").mkdir()
    base, _ = numbered_episode_path(_episode(tmp_path), 2)
    assert base == tmp_path / "Show (2018) [imdbid-tt1]"


def test_long_titles_keep_the_episode_tag(tmp_path):
    long = "日本語のタイトル" * 9
    first = format_path(tmp_path, "series", {**SERIES, "title": long})
    second = format_path(
        tmp_path, "series", {**SERIES, "title": long, "episode": "002"}
    )
    assert first != second
    assert first.name.endswith(" S01E001.mkv")
    assert first.parent.parent.name.endswith("(2002) [imdbid-tt0409591]")


def test_reserved_names_with_dots_and_real_brackets(tmp_path):
    path = format_path(tmp_path, "movie", {"title": "nul.txt", "year": "2020"})
    assert path.name == "nul_.txt (2020).mkv"
    kept = format_path(tmp_path, "movie", {"title": "Saga (Re-) [x-]"})
    assert kept.name == "Saga (Re-) [x-].mkv"


def test_an_old_file_name_in_the_same_folder_is_reused(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "ANIWORLD_SERIES_NAMING_TEMPLATE",
        "{title}/Season {season}/{title} ({year}) S{season}E{episode}.mkv",
    )
    old = tmp_path / "Show" / "Season 01" / "Show (2018-2023) S01E002.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"")
    assert numbered_episode_path(_episode(tmp_path), 2) == (tmp_path / "Show", old)
    new = numbered_episode_path(_episode(tmp_path), 3)[1]
    assert new.name == "Show (2018) S01E003.mkv"
