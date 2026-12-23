"""Startup settings stay discoverable and survive template updates."""

import ast
import os
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
from dotenv import dotenv_values

from aniworld.env import initialize_app_env, merge_env, persist_env_values
from aniworld.web.media import SITE_KEYS

SOURCE = Path(__file__).resolve().parents[1] / "src" / "aniworld"


@pytest.mark.parametrize("source", ["environment", "dotenv"])
@pytest.mark.parametrize("value", ["", "   ", "\t \t"])
def test_blank_install_folder_uses_default_directory(
    tmp_path, monkeypatch, source, value
):
    home = tmp_path / "home"
    default_dir = home / ".aniworld"
    default_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    example = tmp_path / "example"
    example.write_text(
        "ANIWORLD_INSTALL_FOLDER=.aniworld\nANIWORLD_LANGUAGE=German Dub\n"
    )
    saved_folder = value if source == "dotenv" else "relocated"
    env_path = default_dir / ".env"
    env_path.write_text(
        f'ANIWORLD_INSTALL_FOLDER="{saved_folder}"\nANIWORLD_LANGUAGE=English Dub\n'
    )
    if source == "environment":
        monkeypatch.setenv("ANIWORLD_INSTALL_FOLDER", value)
    else:
        monkeypatch.delenv("ANIWORLD_INSTALL_FOLDER", raising=False)

    assert initialize_app_env(example, default_dir) == default_dir
    assert dotenv_values(env_path)["ANIWORLD_LANGUAGE"] == "English Dub"
    assert list(home.iterdir()) == [default_dir]


@pytest.mark.parametrize("source", ["environment", "dotenv"])
def test_nonblank_install_folder_preserves_spaces(tmp_path, monkeypatch, source):
    home = tmp_path / "home"
    default_dir = home / ".aniworld"
    default_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    example = tmp_path / "example"
    example.write_text("ANIWORLD_INSTALL_FOLDER=.aniworld\n")
    value = "custom data"
    if source == "environment":
        monkeypatch.setenv("ANIWORLD_INSTALL_FOLDER", value)
    else:
        monkeypatch.delenv("ANIWORLD_INSTALL_FOLDER", raising=False)
        (default_dir / ".env").write_text(f'ANIWORLD_INSTALL_FOLDER="{value}"\n')

    expected_dir = (home / value).resolve()
    assert initialize_app_env(example, default_dir) == expected_dir
    assert (expected_dir / ".env").is_file()


def test_install_folder_resolution_preserves_surrounding_spaces(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    value = "  custom data  "
    monkeypatch.setenv("ANIWORLD_INSTALL_FOLDER", value)
    # Windows cannot reliably create a directory whose name ends in spaces.
    merge = Mock()
    monkeypatch.setattr("aniworld.env.merge_env", merge)
    example = tmp_path / "example"

    expected_dir = (home / value).resolve()
    assert initialize_app_env(example, home / ".aniworld") == expected_dir
    merge.assert_called_once_with(example, expected_dir / ".env")


@pytest.mark.parametrize("default_encoding", ["utf-8", "cp1252"])
def test_template_covers_application_settings(monkeypatch, default_encoding):
    read_text = Path.read_text

    def read_with_default(path, *args, **kwargs):
        kwargs.setdefault("encoding", default_encoding)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_with_default)
    settings = set(dotenv_values(SOURCE / ".env.example"))
    used = {f"ANIWORLD_ENABLE_{site.upper()}" for site in SITE_KEYS}
    for path in SOURCE.rglob("*.py"):
        used.update(
            node.value
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and re.fullmatch(r"ANIWORLD_[A-Z0-9_]+", node.value)
            and node.value != "ANIWORLD_ENABLE_"
        )
    assert all(key.startswith("ANIWORLD_") for key in settings)
    # Still read for older setups, but no longer offered in the template
    assert used - {"ANIWORLD_NAMING_TEMPLATE"} == settings


def test_mangafire_format_migrates_without_overriding_process_env(
    tmp_path, monkeypatch
):
    example = tmp_path / "example"
    example.write_text("ANIWORLD_MANGAFIRE_FORMAT=jpg\n")
    env = tmp_path / ".env"
    env.write_text("MANGAFIRE_FORMAT=cbz\n")
    monkeypatch.setenv("ANIWORLD_MANGAFIRE_FORMAT", "jpg")
    merge_env(example, env)
    assert dotenv_values(env) == {"ANIWORLD_MANGAFIRE_FORMAT": "cbz"}
    assert os.environ["ANIWORLD_MANGAFIRE_FORMAT"] == "jpg"


def test_explicit_new_format_wins_during_migration(tmp_path, monkeypatch):
    example = tmp_path / "example"
    example.write_text("ANIWORLD_MANGAFIRE_FORMAT=jpg\n")
    env = tmp_path / ".env"
    env.write_text("MANGAFIRE_FORMAT=cbz\nANIWORLD_MANGAFIRE_FORMAT=jpg\n")
    monkeypatch.delenv("ANIWORLD_MANGAFIRE_FORMAT", raising=False)
    merge_env(example, env)
    assert dotenv_values(env) == {"ANIWORLD_MANGAFIRE_FORMAT": "jpg"}


def test_exported_dotenv_assignments_survive_startup(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(" \texport\tANIWORLD_LANGUAGE='English Dub' # preferred\n")
    monkeypatch.delenv("ANIWORLD_LANGUAGE", raising=False)

    merge_env(SOURCE / ".env.example", env)

    assert dotenv_values(env)["ANIWORLD_LANGUAGE"] == "English Dub"
    assert os.environ["ANIWORLD_LANGUAGE"] == "English Dub"


def test_settings_update_replaces_exported_assignments(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "ANIWORLD_LANGUAGE=German Dub\n"
        "export ANIWORLD_LANGUAGE=English Dub\n"
        "export ANIWORLD_PROVIDER=VOE\n"
    )

    persist_env_values(env, {"ANIWORLD_LANGUAGE": "German Sub"})

    assert dotenv_values(env)["ANIWORLD_LANGUAGE"] == "German Sub"
    assert "export ANIWORLD_PROVIDER=VOE\n" in env.read_text()


@pytest.mark.parametrize(
    "old, movie",
    [
        ("{title}/{title} E{episode}.mkv", "{title} ({year})/{title} ({year}).mkv"),
        ('"{title}/{title} E{episode}.mp4"', "{title} ({year})/{title} ({year}).mp4"),
    ],
)
def test_the_single_naming_template_migrates_to_series(tmp_path, old, movie):
    example = tmp_path / "example"
    example.write_text(
        'ANIWORLD_SERIES_NAMING_TEMPLATE="{title}/S{season}E{episode}.mkv"\n'
        'ANIWORLD_MOVIE_NAMING_TEMPLATE="{title} ({year})/{title} ({year}).mkv"\n'
    )
    env = tmp_path / ".env"
    env.write_text(f"ANIWORLD_NAMING_TEMPLATE={old}\n")
    merge_env(example, env)
    assert dotenv_values(env) == {
        "ANIWORLD_SERIES_NAMING_TEMPLATE": old.strip('"'),
        "ANIWORLD_MOVIE_NAMING_TEMPLATE": movie,
    }


@pytest.mark.parametrize("quote", ["", '"', "'"])
def test_a_process_naming_template_beats_the_env_defaults(tmp_path, monkeypatch, quote):
    example = tmp_path / "example"
    example.write_text(
        'ANIWORLD_SERIES_NAMING_TEMPLATE="{title}/S{season}E{episode}.mkv"\n'
        'ANIWORLD_MOVIE_NAMING_TEMPLATE="{title} ({year})/{title} ({year}).mkv"\n'
    )
    env = tmp_path / ".env"
    template = f"{quote}{{title}}/{{title}} - {{episode}}.mp4{quote}"
    monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", template)
    monkeypatch.delenv("ANIWORLD_SERIES_NAMING_TEMPLATE", raising=False)
    monkeypatch.delenv("ANIWORLD_MOVIE_NAMING_TEMPLATE", raising=False)
    merge_env(example, env)
    assert os.environ["ANIWORLD_SERIES_NAMING_TEMPLATE"] == template
    assert os.environ["ANIWORLD_MOVIE_NAMING_TEMPLATE"] == (
        "{title} ({year})/{title} ({year}).mp4"
    )


@pytest.mark.parametrize("edited", ["series", "movie"])
def test_a_leftover_process_template_does_not_override_edited_keys(
    tmp_path, monkeypatch, edited
):
    example = tmp_path / "example"
    defaults = {
        "series": "{title}/S{season}E{episode}.mkv",
        "movie": "{title} ({year})/{title} ({year}).mkv",
    }
    values = {**defaults, edited: "Mine/{title}.mkv"}
    keys = {kind: f"ANIWORLD_{kind.upper()}_NAMING_TEMPLATE" for kind in values}
    example.write_text("".join(f'{keys[k]}="{v}"\n' for k, v in defaults.items()))
    env = tmp_path / ".env"
    env.write_text("".join(f"{keys[k]}='{v}'\n" for k, v in values.items()))
    for key in keys.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", "Old/{title}.mp4")
    merge_env(example, env)
    expected = {
        "series": "Old/{title}.mp4",
        "movie": "{title} ({year})/{title} ({year}).mp4",
        edited: "Mine/{title}.mkv",
    }
    assert {kind: os.environ[key] for kind, key in keys.items()} == expected


def test_the_process_template_keeps_beating_an_old_env_file(tmp_path, monkeypatch):
    """The first start and every later one have to agree."""
    key = "ANIWORLD_SERIES_NAMING_TEMPLATE"
    example = tmp_path / "example"
    example.write_text(f'{key}="{{title}}/{{episode}}.mkv"\n')
    env = tmp_path / ".env"
    env.write_text("ANIWORLD_NAMING_TEMPLATE=File/{title}.mkv\n")
    monkeypatch.setenv("ANIWORLD_NAMING_TEMPLATE", "Docker/{title}.mkv")
    for _ in range(2):
        monkeypatch.delenv(key, raising=False)
        merge_env(example, env)
        assert os.environ[key] == "Docker/{title}.mkv"


@pytest.mark.parametrize("rewrite", ["startup", "settings"])
def test_rewriting_a_legacy_locale_env_preserves_the_values(
    tmp_path, monkeypatch, rewrite
):
    env = tmp_path / ".env"
    env.write_bytes("ANIWORLD_WEBHOOK_BODY=Grüße\n".encode("cp1252"))
    read_text = Path.read_text

    def read_with_windows_locale(path, encoding=None, **kwargs):
        if encoding == "locale":
            encoding = "cp1252"
        return read_text(path, encoding=encoding, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_with_windows_locale)
    monkeypatch.delenv("ANIWORLD_INSTALL_FOLDER", raising=False)
    if rewrite == "settings":
        persist_env_values(env, {"ANIWORLD_WEBHOOK_METHOD": "POST"})
    else:
        initialize_app_env(SOURCE / ".env.example", tmp_path)

    assert dotenv_values(env)["ANIWORLD_WEBHOOK_BODY"] == "Grüße"


def test_cli_and_filmo_settings_survive_startup(tmp_path, monkeypatch):
    example = SOURCE / ".env.example"
    for key in dotenv_values(example):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    values = {
        "ANIWORLD_NO_MENU": "1",
        "ANIWORLD_MENU_DOWNLOAD_ONLY": "1",
        "ANIWORLD_KEEP_WATCHING": "1",
        "ANIWORLD_ENABLE_FILMO": "0",
    }
    env.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    merge_env(example, env)
    loaded = dotenv_values(env)
    assert {key: loaded[key] for key in values} == values
