"""Backend download roots share one policy without changing CLI destinations."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from aniworld import arguments
from aniworld.models.animeidhentai.episode import AnimeIDHentaiEpisode
from aniworld.models.aniworld_to.episode import AniworldEpisode
from aniworld.models.burningseries.series import BurningSeriesEpisode
from aniworld.models.filmo_to.episode import FilmoEpisode
from aniworld.models.filmpalast_to.episode import FilmPalastEpisode
from aniworld.models.hanime_tv.episode import HanimeTVEpisode
from aniworld.models.hentai_tv.episode import HentaiTVEpisode
from aniworld.models.hentaihaven.episode import HentaiHavenEpisode
from aniworld.models.kinox.series import KinoxEpisode
from aniworld.models.mangafire_to.series import MangaFireToChapter, MangaFireToSeries
from aniworld.models.megakino.series import MegaKinoEpisode
from aniworld.models.moflix_stream.series import MoflixEpisode
from aniworld.models.s_to.episode import SerienstreamEpisode

MODELS = [
    (AniworldEpisode, "https://aniworld.to/anime/stream/example/staffel-1/episode-1"),
    (SerienstreamEpisode, "https://s.to/serie/example/staffel-1/episode-1"),
    (HanimeTVEpisode, "https://hanime.tv/videos/hentai/example-1"),
    (HentaiTVEpisode, "https://hentai.tv/hentai/example-episode-2"),
    (AnimeIDHentaiEpisode, "https://animeidhentai.com/641/example-episode-2-sub-eng"),
    (HentaiHavenEpisode, "https://hentaihaven.xxx/watch/example/episode-2/"),
    (MegaKinoEpisode, "https://megakino.example/serials/123-example.html"),
    (MoflixEpisode, "https://moflix-stream.xyz/titles/42/season/2/episodes/3"),
    (KinoxEpisode, "https://kinox.to/Stream/Example.html"),
    (BurningSeriesEpisode, "https://bs.to/serie/example/1/1-example/de"),
    (FilmPalastEpisode, "https://filmpalast.to/stream/example"),
    (FilmoEpisode, "https://filmo.to/movies/example"),
    (MangaFireToChapter, "https://mangafire.to/title/z9w-velvet-kisss/chapter/1"),
]


@pytest.fixture(params=MODELS, ids=[cls.__name__ for cls, _ in MODELS])
def model(request):
    cls, url = request.param
    return lambda selected_path=None: cls(url, selected_path=selected_path)


@pytest.fixture
def home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    # expanduser uses HOME on Unix and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return home


@pytest.mark.parametrize(
    "path", ["Videos/Media", "~/Videos/Media", Path("Videos/Media")]
)
def test_selected_paths_expand_beneath_home(model, home, monkeypatch, path):
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", str(home / "ignored"))
    assert Path(model(path).selected_path) == home / "Videos/Media"


@pytest.mark.parametrize("path", ["Videos/Media", "~/Videos/Media"])
def test_configured_paths_expand_beneath_home(model, home, monkeypatch, path):
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", path)
    assert Path(model().selected_path) == home / "Videos/Media"


@pytest.mark.parametrize("setting", [None, "", "   "])
def test_default_download_root(model, home, monkeypatch, setting):
    if setting is None:
        monkeypatch.delenv("ANIWORLD_DOWNLOAD_PATH", raising=False)
    else:
        monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", setting)
    assert Path(model().selected_path) == home / "Downloads"


def test_absolute_paths_are_preserved(model, home, tmp_path):
    destination = tmp_path / "absolute media"
    assert Path(model(destination).selected_path) == destination


def test_configured_path_whitespace_matches_library_root(model, home, monkeypatch):
    from aniworld.web.paths import default_download_path

    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", "  ~/Videos with spaces  ")
    expected = home / "Videos with spaces"
    assert Path(model().selected_path) == expected
    assert default_download_path() == expected


@pytest.mark.parametrize("selected", ["", "   "])
def test_blank_selection_uses_configured_root(model, home, monkeypatch, selected):
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", "~/Configured")
    assert Path(model(selected).selected_path) == home / "Configured"


def test_explicit_path_spaces_are_preserved(model, home):
    assert Path(model("  Media  ").selected_path) == home / "  Media  "


def test_relative_parent_components_are_preserved(model, home):
    assert Path(model("../Media").selected_path) == home / "../Media"


def test_symlink_root_is_preserved(model, home, tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = home / "linked-media"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if sys.platform == "win32" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows requires symlink privileges for this case")
        raise
    selected = Path(model(link).selected_path)
    assert selected == link
    assert selected.resolve() == target.resolve()


@pytest.mark.parametrize(
    "cls,url", MODELS[:-1], ids=[cls.__name__ for cls, _ in MODELS[:-1]]
)
@pytest.mark.parametrize("quote,extension", [("", "mkv"), ('"', "mp4"), ("'", "MP4")])
def test_changing_selected_root_updates_complete_video_path(
    cls, url, quote, extension, home, monkeypatch
):
    series = SimpleNamespace(
        title_cleaned="Example", release_year="2024", imdb="", raw_franchise_videos=[]
    )
    season = SimpleNamespace(season_number=1)
    # Supply metadata only; exercise the real path properties and setters.
    monkeypatch.setattr(cls, "series", property(lambda self: series), raising=False)
    monkeypatch.setattr(cls, "season", property(lambda self: season), raising=False)
    for name, value in {
        "title_de": "Example",
        "title_cleaned": "Example",
        "series_title": "Example",
        "release_year": "2024",
        "season_number": 1,
        "episode_number": 1,
        "is_series": True,
        # The nhplayer sites read the episode's language from the page data.
        "_metadata": {},
    }.items():
        monkeypatch.setattr(cls, name, value, raising=False)
    monkeypatch.setenv(
        "ANIWORLD_NAMING_TEMPLATE",
        f"{quote}{{title}}/Season {{season}}/{{title}} S{{season}}E{{episode}}.{extension}{quote}",
    )
    # The old single template names series only; movies have their own.
    monkeypatch.setenv(
        "ANIWORLD_MOVIE_NAMING_TEMPLATE",
        f"{quote}{{title}}/{{title}} ({{year}}).{extension}{quote}",
    )
    episode = cls(url, selected_path="~/First")
    old_path = episode._episode_path
    relative = old_path.relative_to(home / "First")
    assert old_path.suffix == f".{extension}"
    assert not any(part.startswith(('"', "'")) for part in relative.parts)
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.touch()
    monkeypatch.setattr("ffmpeg.probe", lambda _: {"streams": []})
    assert episode.is_downloaded["exists"] is True

    episode.selected_path = "Second"
    assert episode._episode_path == home / "Second" / relative
    assert episode._episode_path != old_path
    assert episode.is_downloaded["exists"] is False


@pytest.mark.parametrize("cls,url", MODELS[10:12], ids=["FilmPalast", "Filmo"])
@pytest.mark.parametrize(
    "env,year,expected",
    [
        ({}, 2016, "Your Name (2016)/Your Name (2016).mkv"),
        ({}, None, "Your Name/Your Name.mkv"),
        ({"ANIWORLD_MOVIE_FOLDER": "0"}, 2016, "Your Name (2016).mkv"),
        (
            {"ANIWORLD_MOVIE_NAMING_TEMPLATE": "Movies/{title} [{language}].mp4"},
            2016,
            "Movies/Your Name [German Dub].mp4",
        ),
        # the series template no longer decides a movie's extension
        (
            {"ANIWORLD_NAMING_TEMPLATE": "{title}.mp4"},
            2016,
            "Your Name (2016)/Your Name (2016).mkv",
        ),
    ],
)
def test_movie_sites_use_the_movie_template(
    cls, url, home, monkeypatch, env, year, expected
):
    monkeypatch.setattr(cls, "title_cleaned", "Your Name", raising=False)
    if cls is FilmPalastEpisode:
        monkeypatch.setattr(cls, "_html", "")
    monkeypatch.setattr(cls, "release_year", year, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    episode = cls(url, selected_path="~/M", selected_language="German Dub")
    path = home / "M" / expected
    assert episode.naming_kind == "movie"
    assert episode._episode_path == path
    assert episode._file_name == path.stem
    assert episode._file_extension == path.suffix[1:]
    assert episode._folder_path == path.parent
    folders = Path(expected).parts[:-1]
    assert episode._base_folder == home / "M" / Path(*folders[:1])


@pytest.mark.parametrize(
    "kwargs,season,folder,name",
    [
        ({}, 0, "Season 00", "Example S00E001"),
        ({"season_number": 0}, 0, "Season 00", "Example S00E001"),
        ({"season_number": 2}, 2, "Season 02", "Example S02E001"),
    ],
)
def test_burningseries_season_zero_is_not_season_one(
    home, monkeypatch, kwargs, season, folder, name
):
    series = SimpleNamespace(title_cleaned="Example", release_year="")
    monkeypatch.setattr(
        BurningSeriesEpisode, "series", property(lambda self: series), raising=False
    )
    episode = BurningSeriesEpisode(
        "https://bs.to/serie/example/0/1-example/de", selected_path="~/M", **kwargs
    )
    assert episode.season_number == season
    assert episode._episode_path == home / "M" / "Example" / folder / f"{name}.mkv"
    assert episode._base_folder == home / "M" / "Example"


def test_burningseries_series_template_names_episode(home, monkeypatch):
    series = SimpleNamespace(title_cleaned="Example", release_year="2010")
    monkeypatch.setattr(
        BurningSeriesEpisode, "series", property(lambda self: series), raising=False
    )
    episode = BurningSeriesEpisode(
        "https://bs.to/serie/example/2/7-example/de", selected_path="~/M"
    )
    folder = home / "M" / "Example (2010)"
    assert episode._episode_path == folder / "Season 02" / "Example S02E007.mkv"
    assert episode._base_folder == folder
    assert episode._folder_path == folder / "Season 02"
    assert episode._file_name == "Example S02E007"
    assert episode._file_extension == "mkv"


@pytest.mark.parametrize(
    "url,year,folder_setting,expected",
    [
        (
            "https://kinox.to/Stream/Example.html?s=2&e=7",
            "2019",
            None,
            "Example (2019)/Season 02/Example S02E007.mkv",
        ),
        (
            "https://kinox.to/Stream/Example.html?s=1&e=3",
            "",
            None,
            "Example/Season 01/Example S01E003.mkv",
        ),
        (
            "https://kinox.to/Stream/Example.html",
            "2019",
            None,
            "Example (2019)/Example (2019).mkv",
        ),
        ("https://kinox.to/Stream/Example.html", "", None, "Example/Example.mkv"),
        ("https://kinox.to/Stream/Example.html", "2019", "0", "Example (2019).mkv"),
    ],
)
def test_kinox_paths_follow_naming_templates(
    home, monkeypatch, url, year, folder_setting, expected
):
    series = SimpleNamespace(title_cleaned="Example", release_year=year)
    monkeypatch.setattr(
        KinoxEpisode, "series", property(lambda self: series), raising=False
    )
    if folder_setting is not None:
        monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", folder_setting)
    episode = KinoxEpisode(url, selected_path="~/M")
    assert episode.naming_kind == ("movie" if episode.is_movie else "series")
    assert episode._episode_path == home / "M" / expected
    parts = Path(expected).parts
    assert episode._base_folder == home / "M" / (parts[0] if len(parts) > 1 else "")


@pytest.mark.parametrize("separated", ["0", "1"])
@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize(
    "cls,url",
    [
        (KinoxEpisode, "https://kinox.to/Stream/Ex.html?s=1&e={}"),
        (BurningSeriesEpisode, "https://bs.to/serie/ex/1/{}-ex/de"),
    ],
)
def test_title_only_downloads_of_older_versions_are_reused(
    home, monkeypatch, cls, url, custom, separated
):
    from aniworld.web import db, media, paths

    series = SimpleNamespace(title_cleaned="Ex", release_year="2019")
    monkeypatch.setattr(cls, "series", property(lambda self: series), raising=False)
    monkeypatch.setattr("ffmpeg.probe", lambda _: {"streams": []})
    monkeypatch.setenv("ANIWORLD_LANG_SEPARATION", separated)
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", str(home / "Default"))
    path_id = db.add_custom_path("Extra", str(home / "Extra")) if custom else None
    target = paths.target_path("German Dub", path_id) or str(home / "Default")

    old = Path(target) / "Ex" / "Season 01" / "Ex S01E03.mkv"
    old.parent.mkdir(parents=True)
    old.touch()
    episode = cls(url.format(3), selected_path=target)
    assert episode._episode_path == old
    assert episode._base_folder == Path(target) / "Ex"
    assert episode.is_downloaded["exists"] is True
    assert media.downloaded_episodes(series) == {(1, 3)}

    following = cls(url.format(4), selected_path=target)
    new = Path(target) / "Ex (2019)" / "Season 01" / "Ex S01E004.mkv"
    assert following._episode_path == new


@pytest.mark.parametrize("folder", ["0", "1"])
@pytest.mark.parametrize("name", ["Saiki K.", "Foo  Bar"])
@pytest.mark.parametrize(
    "cls,url",
    [MODELS[8], MODELS[10], MODELS[11]],
    ids=["Kinox", "FilmPalast", "Filmo"],
)
def test_movies_named_by_older_versions_are_reused(
    home, monkeypatch, cls, url, name, folder
):
    monkeypatch.setenv("ANIWORLD_MOVIE_FOLDER", folder)
    series = SimpleNamespace(title_cleaned=name, release_year="")
    monkeypatch.setattr(cls, "series", property(lambda self: series), raising=False)
    monkeypatch.setattr(cls, "title_cleaned", name, raising=False)
    monkeypatch.setattr(cls, "release_year", None, raising=False)
    if cls is FilmPalastEpisode:
        # It only reuses a file whose audio fits the page.
        monkeypatch.setattr(cls, "_html", "")
        streams = [
            {"codec_type": kind, "tags": {"language": "deu"}}
            for kind in ("video", "audio")
        ]
        monkeypatch.setattr("ffmpeg.probe", lambda _: {"streams": streams})
    root = home / "M"
    old = (root / name if folder == "1" else root) / f"{name}.mkv"
    old.parent.mkdir(parents=True)
    old.touch()
    assert cls(url, selected_path=root)._episode_path == old


def test_relative_cli_output_stays_beneath_working_directory(model, home, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["aniworld", "--output", "./downloads"])
    arguments.parse_args()
    assert Path(model().selected_path) == Path.cwd() / "downloads"


@pytest.mark.parametrize(
    "value,folder", [("~", ""), ("~/Videos with spaces", "Videos with spaces")]
)
def test_quoted_cli_output_expands_tilde(home, monkeypatch, value, folder):
    monkeypatch.setattr(sys, "argv", ["aniworld", "--output", value])

    arguments.parse_args()

    assert Path(os.environ["ANIWORLD_DOWNLOAD_PATH"]) == home / folder


def test_absolute_cli_output_preserves_parent_components(home, monkeypatch, tmp_path):
    destination = tmp_path / "Media with spaces" / ".." / "Videos"
    monkeypatch.setattr(sys, "argv", ["aniworld", "--output", str(destination)])

    arguments.parse_args()

    assert os.environ["ANIWORLD_DOWNLOAD_PATH"] == str(destination)


@pytest.mark.parametrize("path_type", ["tilde", "relative", "absolute"])
def test_cli_episode_file_loads_urls(home, monkeypatch, path_type):
    base = Path.cwd() if path_type == "relative" else home
    episode_file = base / "Episode lists" / "urls.txt"
    episode_file.parent.mkdir()
    urls = [
        "https://aniworld.to/anime/stream/example/staffel-1/episode-1",
        "https://aniworld.to/anime/stream/example/staffel-1/episode-2",
    ]
    episode_file.write_text(f"\n  {urls[0]}  \n\n{urls[1]}\n")
    if path_type == "tilde":
        value = "~/Episode lists/urls.txt"
    elif path_type == "relative":
        value = str(episode_file.relative_to(Path.cwd()))
    else:
        value = str(episode_file)
    positional_url = "https://aniworld.to/anime/stream/example/staffel-1/episode-3"
    monkeypatch.setattr(
        sys, "argv", ["aniworld", positional_url, "--episode-file", value]
    )

    args = arguments.parse_args()

    assert args.url == [positional_url, *urls]


@pytest.fixture
def direct_provider_download(monkeypatch):
    import ffmpeg

    from aniworld.extractors import provider_functions

    stream = Mock()
    monkeypatch.setattr(ffmpeg, "input", Mock(return_value=stream))
    monkeypatch.setitem(
        provider_functions,
        "get_direct_link_from_voe",
        lambda url: "https://example.invalid/video.mp4",
    )

    def run_ffmpeg():
        destination = Path(stream.output.call_args.args[0])
        assert destination.parent.is_dir()

    stream.output.return_value.run.side_effect = run_ffmpeg

    def download(*options):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "aniworld",
                "--provider",
                "VOE",
                "--provider-url",
                "https://voe.sx/e/example",
                *options,
            ],
        )
        with pytest.raises(SystemExit) as exc:
            arguments.parse_args()
        assert exc.value.code == 0
        stream.output.return_value.run.assert_called_once_with()
        return Path(stream.output.call_args.args[0])

    return download


@pytest.mark.parametrize(
    "setting,folder",
    [
        (None, "Downloads"),
        ("", "Downloads"),
        (" \t ", "Downloads"),
        ("Media/Videos", "Media/Videos"),
        ("~/Media/Videos", "Media/Videos"),
        ("  ~/Media with spaces/Videos  ", "Media with spaces/Videos"),
    ],
)
def test_direct_provider_download_resolves_configured_root(
    home, monkeypatch, direct_provider_download, setting, folder
):
    if setting is None:
        monkeypatch.delenv("ANIWORLD_DOWNLOAD_PATH", raising=False)
    else:
        monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", setting)

    assert direct_provider_download() == home / folder / "input.mkv"


@pytest.mark.parametrize("existing", [False, True])
def test_direct_provider_download_preserves_absolute_root(
    home, tmp_path, monkeypatch, direct_provider_download, existing
):
    destination = tmp_path / "Absolute media" / "Videos"
    if existing:
        destination.mkdir(parents=True)
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", str(destination))

    assert direct_provider_download() == destination / "input.mkv"


@pytest.mark.parametrize("path_type", ["relative", "tilde", "absolute"])
def test_direct_provider_download_uses_cli_output(
    home, tmp_path, monkeypatch, direct_provider_download, path_type
):
    if path_type == "relative":
        value = "Media with spaces/Videos"
        destination = Path.cwd() / value
    elif path_type == "tilde":
        value = "~/Media with spaces/Videos"
        destination = home / "Media with spaces" / "Videos"
    else:
        destination = tmp_path / "Absolute media" / "Videos"
        value = str(destination)
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", "~/ignored")

    assert direct_provider_download("--output", value) == destination / "input.mkv"
    assert not (home / "ignored").exists()


def test_mangafire_download_uses_expanded_selected_path(home, monkeypatch):
    series = SimpleNamespace(title="Velvet Kiss")
    chapter = MangaFireToChapter(
        "https://mangafire.to/title/z9w-velvet-kisss/chapter/1",
        series=series,
        chapter_number=1,
        selected_path="~/Manga",
        format="jpg",
    )
    page = SimpleNamespace(download=Mock())
    monkeypatch.setattr(chapter, "_MangaFireToChapter__pages", [page])
    destination = chapter.download()
    assert destination == home / "Manga" / "Velvet Kiss" / "Chapter 1"
    assert destination.is_dir()
    page.download.assert_called_once_with(destination, total_pages=1)


def test_mangafire_series_uses_shared_configured_root(home, monkeypatch):
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", "~/Manga")
    series = MangaFireToSeries("https://mangafire.to/title/z9w-velvet-kisss")
    monkeypatch.setattr(MangaFireToSeries, "title", "Velvet Kiss")
    chapter = MangaFireToChapter(
        "https://mangafire.to/title/z9w-velvet-kisss/chapter/1",
        series=series,
        chapter_number=1,
    )
    monkeypatch.setattr(chapter, "download", Mock())
    destination = series.download(chapters=[chapter])
    assert destination == home / "Manga" / "Velvet Kiss"
    chapter.download.assert_called_once_with(
        destination / "Chapter 1", chapter_index=1, total_chapters=1
    )


def test_mangafire_explicit_folder_remains_a_direct_destination(home, monkeypatch):
    chapter = MangaFireToChapter(
        "https://mangafire.to/title/z9w-velvet-kisss/chapter/1",
        chapter_id=5484330,
        chapter_number=1,
        selected_path="~/ignored",
        format="jpg",
    )
    page = SimpleNamespace(download=Mock())
    monkeypatch.setattr(chapter, "_MangaFireToChapter__pages", [page])
    assert chapter.download(folder="direct/Chapter 1") == Path("direct/Chapter 1")
    assert (Path.cwd() / "direct/Chapter 1").is_dir()
    assert not (home / "direct").exists()
