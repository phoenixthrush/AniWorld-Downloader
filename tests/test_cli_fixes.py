"""Offline checks for small CLI fixes: search abort, --provider-url, banner, Anime4K remove."""

import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call
from zipfile import ZipFile

import pytest

from aniworld import entry, search
from aniworld.models.common.http import PlayerVerificationTimeout

# The packages re-export functions that shadow their submodule names.
a4k = importlib.import_module("aniworld.anime4k.anime4k")
ascii_art = importlib.import_module("aniworld.ascii.ascii")


def test_aborted_search_exits_cleanly(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["aniworld"])
    monkeypatch.setattr(search, "search", lambda: None)
    assert entry.aniworld() == 1
    assert "unexpected error" not in capsys.readouterr().err


def test_search_eof_exits_cleanly(monkeypatch, capsys):
    def eof(_prompt):
        raise EOFError

    monkeypatch.setattr(sys, "argv", ["aniworld"])
    monkeypatch.setattr("builtins.input", eof)
    assert entry.aniworld() == 1
    assert "unexpected error" not in capsys.readouterr().err


def test_player_timeout_exits_without_an_unexpected_error(monkeypatch, capsys):
    url = "https://serienstream.to/serie/example/staffel-1/episode-1"
    monkeypatch.setattr(sys, "argv", ["aniworld", url])
    run = Mock(side_effect=PlayerVerificationTimeout("Verification timed out"))
    monkeypatch.setattr(entry, "run_action", run)
    unexpected = Mock()
    monkeypatch.setattr(entry.logger, "exception", unexpected)

    assert entry.aniworld() == 1
    run.assert_called_once()
    unexpected.assert_not_called()
    assert "unexpected error" not in capsys.readouterr().err


@pytest.mark.parametrize("source", ["--no-menu", "--episode-file"])
def test_cli_batch_continues_after_url_and_action_failures(
    monkeypatch, capsys, tmp_path, source
):
    urls = [f"https://example.test/episode-{number}" for number in (1, 2, 3)]
    last_download = Mock()
    build = Mock(
        side_effect=[
            ValueError("unavailable title"),
            SimpleNamespace(download=Mock(side_effect=RuntimeError("no stream"))),
            SimpleNamespace(download=last_download),
        ]
    )
    if source == "--episode-file":
        episode_file = tmp_path / "episodes.txt"
        episode_file.write_text("\n".join(urls))
        arguments = [str(episode_file)]
    else:
        arguments = urls
    monkeypatch.setattr(sys, "argv", ["aniworld", source, *arguments])
    monkeypatch.setattr(entry, "model_for_url", build)

    assert entry.aniworld() == 1
    assert build.call_args_list == [call(url) for url in urls]
    last_download.assert_called_once_with()
    summary = capsys.readouterr().out
    assert "Downloaded 1 of 3" in summary
    assert f"{urls[0]}: unavailable title" in summary
    assert f"{urls[1]}: no stream" in summary


@pytest.mark.parametrize("debug", ["--debug", "-d", "env", None])
def test_startup_environment_requires_debug_and_hides_secrets(
    monkeypatch, capsys, debug
):
    monkeypatch.setattr("logging.Logger.setLevel", lambda *_: None)
    monkeypatch.setattr(search, "search", lambda: None)
    monkeypatch.setenv("ANIWORLD_DEBUG_MODE", "1" if debug == "env" else "0")
    monkeypatch.setenv("ANIWORLD_LANGUAGE", "German Dub")
    monkeypatch.setenv("ANIWORLD_WEB_BASE_URL", "")
    monkeypatch.setenv("SSL_CERT_FILE", "/example/ca.pem")
    monkeypatch.setenv("UNRELATED_SETTING", "unrelated")
    monkeypatch.setenv("ANIWORLD_NOT_A_SETTING", "unrelated")
    monkeypatch.delenv("ANIWORLD_USE_STO_SEARCH", raising=False)
    secret_settings = {
        "ANIWORLD_ANIWORLD_REMEMBER_TOKEN": "fake-aniworld-cookie",
        "ANIWORLD_DISCORD_TOKEN": "fake-token",
        "ANIWORLD_OIDC_CLIENT_SECRET": "",
        "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN": "fake-serienstream-cookie",
        "ANIWORLD_WEB_ADMIN_PASS": "fake-web-password",
        "ANIWORLD_WEBHOOK_BODY": "fake-body",
        "ANIWORLD_WEBHOOK_HEADERS": "Authorization: fake-key",
        "ANIWORLD_WEBHOOK_URL": "https://example.invalid/private",
    }
    for key, value in secret_settings.items():
        monkeypatch.setenv(key, value)
    argv = [
        "aniworld",
        "--language",
        "English Sub",
        "--action",
        "Syncplay",
        "--syncplay-password",
        "fake-syncplay-password",
    ]
    if debug in ("--debug", "-d"):
        argv.append(debug)
    monkeypatch.setattr(sys, "argv", argv)

    assert entry.aniworld() == 1
    output = capsys.readouterr().err
    if debug is None:
        assert "AniWorld startup environment" not in output
        return

    assert output.count("AniWorld startup environment") == 1
    assert "ANIWORLD_DEBUG_MODE='1'" in output
    assert "ANIWORLD_LANGUAGE='English Sub'" in output
    assert "ANIWORLD_LANGUAGE='German Dub'" not in output
    assert "SSL_CERT_FILE='/example/ca.pem'" in output
    assert "UNRELATED_SETTING" not in output
    assert "ANIWORLD_NOT_A_SETTING" not in output
    lines = output.splitlines()
    assert "ANIWORLD_USE_STO_SEARCH=" in lines
    assert "ANIWORLD_WEB_BASE_URL=" in lines
    for key, value in secret_settings.items():
        expected = "XXXXXXXX" if value else ""
        assert f"{key}={expected}" in lines
    assert "ANIWORLD_SYNCPLAY_PASSWORD=XXXXXXXX" in lines
    assert "fake-" not in output
    assert "example.invalid/private" not in output


def test_web_reloader_does_not_repeat_startup_environment(monkeypatch, capsys):
    monkeypatch.setenv("ANIWORLD_DEBUG_MODE", "1")
    monkeypatch.setenv("WERKZEUG_RUN_MAIN", "true")
    monkeypatch.setattr(sys, "argv", ["aniworld", "--web-ui"])

    entry.parse_args()

    assert "AniWorld startup environment" not in capsys.readouterr().err


def test_provider_url_without_provider_is_rejected(monkeypatch):
    monkeypatch.setattr(
        sys, "argv", ["aniworld", "--provider-url", "https://voe.sx/e/x"]
    )
    with pytest.raises(SystemExit) as exc:
        entry.parse_args()
    assert exc.value.code == 2


def test_invalid_provider_url_args_leave_anime4k_alone(monkeypatch):
    remove = []
    monkeypatch.setattr("aniworld.arguments.anime4k", remove.append)
    monkeypatch.setattr(
        sys,
        "argv",
        ["aniworld", "--anime4k", "Remove", "--provider-url", "https://voe.sx/e/x"],
    )
    with pytest.raises(SystemExit) as exc:
        entry.parse_args()
    assert exc.value.code == 2
    assert remove == []


def test_provider_extraction_failure_reports_clean_cli_error(monkeypatch, caplog):
    from aniworld.extractors import provider_functions

    def missing_stream(_url):
        raise ValueError("No Vidoza stream URL found")

    monkeypatch.setitem(
        provider_functions, "get_direct_link_from_vidoza", missing_stream
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "aniworld",
            "--provider",
            "Vidoza",
            "--provider-url",
            "https://vidoza.net/embed-x.html",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        entry.aniworld()
    assert exc.value.code == 1
    assert "No Vidoza stream URL found" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize("provider,expect_headers", [("Vidoza", False), ("VOE", True)])
def test_direct_provider_cli_only_passes_configured_headers(
    monkeypatch, tmp_path, provider, expect_headers
):
    import ffmpeg

    from aniworld.extractors import provider_functions

    monkeypatch.setitem(
        provider_functions, f"get_direct_link_from_{provider.lower()}", lambda url: url
    )
    commands = []
    monkeypatch.setattr(
        ffmpeg.nodes.OutputStream,
        "run",
        lambda stream: commands.append(ffmpeg.compile(stream)),
    )
    monkeypatch.setenv("ANIWORLD_DOWNLOAD_PATH", str(tmp_path))
    url = "https://media.example/video.mp4"
    monkeypatch.setattr(
        sys, "argv", ["aniworld", "--provider", provider, "--provider-url", url]
    )
    with pytest.raises(SystemExit) as exc:
        entry.parse_args()
    assert exc.value.code == 0
    [command] = commands
    assert command[command.index("-i") + 1] == url
    assert ("-headers" in command) is expect_headers


@pytest.mark.parametrize("suffix", ["js", "ts"])
def test_direct_vidara_download_handles_disguised_segments(
    monkeypatch, downloads, suffix
):
    import ffmpeg

    from aniworld.extractors import provider_functions
    from aniworld.models.common import common

    embed = "https://vidaraa.cc/e/example"
    playlist = "https://cdn.example/master.m3u8?token=test"
    monkeypatch.setitem(
        provider_functions, "get_direct_link_from_vidara", lambda url: playlist
    )
    monkeypatch.setattr(
        sys, "argv", ["aniworld", "--provider", "Vidara", "--provider-url", embed]
    )
    session = Mock()
    session.get.side_effect = [
        Mock(text=f"#EXTM3U\n#EXTINF:8,\npart.{suffix}\n#EXT-X-ENDLIST"),
        Mock(content=b"segment"),
    ]
    monkeypatch.setattr(common.niquests, "Session", lambda: session)
    inputs = []

    def run(node):
        args = ffmpeg.get_args(node)
        source = args[args.index("-i") + 1]
        inputs.append(source if source == playlist else Path(source).read_bytes())
        assert Path(args[-1]) == downloads / "input.mkv"

    monkeypatch.setattr(ffmpeg.nodes.OutputStream, "run", run)
    with pytest.raises(SystemExit) as exc:
        entry.parse_args()
    assert exc.value.code == 0
    assert inputs == [b"segment" if suffix == "js" else playlist]
    assert not list(downloads.iterdir())


def test_legacy_windows_banner_is_printed(monkeypatch, capsys):
    monkeypatch.setattr(ascii_art.platform, "system", lambda: "Windows")
    monkeypatch.setattr(ascii_art.platform, "release", lambda: "10")
    ascii_art.display_ascii_art()
    assert capsys.readouterr().out.strip()


@pytest.mark.parametrize("manifest", [None, b"{", b"[]"])
def test_anime4k_remove_keeps_untracked_shaders(monkeypatch, tmp_path, manifest):
    monkeypatch.setattr(a4k, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(a4k, "MPV_CONFIG_DIR", tmp_path / "mpv")
    assets = tmp_path / "Anime4K" / "GLSL_Windows_High-end"
    assets.mkdir(parents=True)
    if manifest is not None:
        (assets.parent / "installed-shaders.json").write_bytes(manifest)
    custom = tmp_path / "mpv" / "shaders" / "Anime4K_Custom.glsl"
    custom.parent.mkdir(parents=True)
    custom.write_bytes(b"my shader")

    a4k.anime4k(mode="remove")

    assert not (tmp_path / "Anime4K").exists()
    assert custom.read_bytes() == b"my shader"


@pytest.fixture
def anime4k_presets(monkeypatch, tmp_path):
    monkeypatch.setattr(a4k, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(a4k, "MPV_CONFIG_DIR", tmp_path / "mpv")
    shaders = tmp_path / "mpv" / "shaders"
    shaders.mkdir(parents=True)
    names = a4k.get_anime4k_folder_names()
    assets = tmp_path / "Anime4K"
    for mode in ("high", "low"):
        folder = assets / names[mode]
        (folder / "shaders").mkdir(parents=True)
        for name in ("Existing", "Edited", "Managed"):
            (folder / "shaders" / f"Anime4K_{name}.glsl").write_bytes(mode.encode())
        (folder / "input.conf").write_text(f"# Optimized shaders for {mode}er-end GPU:")
        (folder / "mpv.conf").write_text(
            f"# Optimized shaders for {mode}er-end GPU:\n"
            'glsl-shaders="~~/shaders/Anime4K_Managed.glsl"'
        )
    monkeypatch.setattr(
        a4k,
        "get_anime4k_urls",
        lambda: {
            mode: f"https://example.invalid/{folder}.zip"
            for mode, folder in names.items()
        },
    )

    def unexpected_download(*args, **kwargs):
        pytest.fail("Switching to cached assets attempted a download")

    monkeypatch.setattr(a4k.GLOBAL_SESSION, "get", unexpected_download)
    return shaders


def test_anime4k_switch_and_remove_only_touch_unchanged_installed_shaders(
    anime4k_presets, tmp_path
):
    existing = anime4k_presets / "Anime4K_Existing.glsl"
    edited = anime4k_presets / "Anime4K_Edited.glsl"
    managed = anime4k_presets / "Anime4K_Managed.glsl"
    existing.write_bytes(b"high")  # Identical to the high preset, but user-owned.
    a4k.anime4k("high")
    assert managed.read_bytes() == b"high"
    edited.write_bytes(b"my edits")

    a4k.anime4k("low")
    assert a4k.detect_current_mode() == "low"
    assert (tmp_path / "Anime4K" / a4k.get_anime4k_folder_names()["high"]).is_dir()
    assert managed.read_bytes() == b"low"
    assert existing.read_bytes() == b"high"
    assert edited.read_bytes() == b"my edits"

    managed.write_bytes(b"edited after switching")
    a4k.anime4k("remove")
    assert managed.read_bytes() == b"edited after switching"
    assert existing.read_bytes() == b"high"
    assert edited.read_bytes() == b"my edits"


def test_anime4k_keeps_identical_replacement_and_unrelated_cache_files(
    anime4k_presets, tmp_path
):
    a4k.anime4k("high")
    managed = anime4k_presets / "Anime4K_Managed.glsl"
    replacement = tmp_path / "replacement.glsl"
    replacement.write_bytes(managed.read_bytes())
    replacement.replace(managed)
    custom = tmp_path / "Anime4K" / "Anime4K_Custom.glsl"
    custom.write_bytes(b"mine")

    a4k.anime4k("remove")

    assert managed.read_bytes() == b"high"
    assert custom.read_bytes() == b"mine"
    assert not (anime4k_presets / "Anime4K_Edited.glsl").exists()


def test_anime4k_switch_preserves_user_config_and_updates_its_own_block(
    anime4k_presets,
):
    mpv = anime4k_presets.parent
    (mpv / "input.conf").write_bytes(b"a quit\r\n")
    a4k.anime4k("high")
    config = mpv / "mpv.conf"
    config.write_bytes(b"volume=40\r\n" + config.read_bytes() + b"pause=yes")

    a4k.anime4k("low")
    assert b"lower-end" in config.read_bytes()
    assert (anime4k_presets / "Anime4K_Managed.glsl").read_bytes() == b"low"
    a4k.anime4k("remove")
    assert config.read_bytes() == b"volume=40\r\npause=yes"
    assert (mpv / "input.conf").read_bytes() == b"a quit\r\n"


def test_anime4k_can_repair_a_missing_shader_and_reject_an_incomplete_switch(
    anime4k_presets, tmp_path
):
    a4k.anime4k("high")
    shader = anime4k_presets / "Anime4K_Managed.glsl"
    shader.unlink()
    a4k.anime4k("high")
    assert shader.read_bytes() == b"high"

    low = tmp_path / "Anime4K" / a4k.get_anime4k_folder_names()["low"]
    (low / "shaders" / shader.name).unlink()
    with pytest.raises(ValueError, match="Anime4K_Managed.glsl"):
        a4k.anime4k("low")
    assert a4k.detect_current_mode() == "high"
    assert shader.read_bytes() == b"high"


@pytest.mark.parametrize("mode", ["low", "remove"])
def test_anime4k_keeps_edits_inside_a_managed_block(anime4k_presets, mode):
    a4k.anime4k("high")
    config = anime4k_presets.parent / "mpv.conf"
    edited = config.read_bytes().replace(b"# END", b"volume=40\n# END")
    config.write_bytes(edited)

    with pytest.raises(ValueError, match="mpv.conf"):
        a4k.anime4k(mode)
    assert config.read_bytes() == edited
    assert a4k.detect_current_mode() == "high"
    assert (anime4k_presets / "Anime4K_Managed.glsl").read_bytes() == b"high"


def test_anime4k_cli_reports_an_incomplete_preset(
    monkeypatch, anime4k_presets, tmp_path, capsys
):
    a4k.anime4k("high")
    low = tmp_path / "Anime4K" / a4k.get_anime4k_folder_names()["low"]
    (low / "mpv.conf").unlink()
    monkeypatch.setattr(sys, "argv", ["aniworld", "--anime4k", "Low"])
    with pytest.raises(SystemExit) as exc:
        entry.parse_args()
    assert exc.value.code == 2
    assert "Incomplete Anime4K preset" in capsys.readouterr().err
    assert a4k.detect_current_mode() == "high"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_anime4k_leaves_symlinks_alone(anime4k_presets, tmp_path):
    config = anime4k_presets.parent / "mpv.conf"
    config.symlink_to(tmp_path / "absent")
    a4k.anime4k("high")
    shader = anime4k_presets / "Anime4K_Managed.glsl"
    target = tmp_path / "custom.glsl"
    shader.rename(target)
    shader.symlink_to(target)

    a4k.anime4k("remove")

    assert config.is_symlink() and not config.exists()
    assert shader.is_symlink() and target.read_bytes() == b"high"


def test_anime4k_remove_cleans_only_unchanged_extracted_presets(monkeypatch, tmp_path):
    monkeypatch.setattr(a4k, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(a4k, "MPV_CONFIG_DIR", tmp_path / "mpv")
    cache = tmp_path / "Anime4K"
    names = a4k.get_anime4k_folder_names()
    for folder in names.values():
        archive = tmp_path / f"{folder}.zip"
        with ZipFile(archive, "w") as output:
            output.writestr("shaders/Anime4K_A.glsl", b"shader")
            output.writestr("input.conf", b"settings")
            output.writestr("mpv.conf", b'glsl-shaders="~~/shaders/Anime4K_A.glsl"')
        a4k.extract_anime4k([archive])

    a4k.anime4k("high")
    edited = cache / names["low"] / "shaders" / "Anime4K_A.glsl"
    edited.write_bytes(b"edited")
    a4k.anime4k("remove")
    assert not (cache / names["high"]).exists()
    assert edited.read_bytes() == b"edited"
    assert (cache / names["low"] / "input.conf").read_bytes() == b"settings"


def test_anime4k_remove_after_repeated_setup(monkeypatch, tmp_path):
    monkeypatch.setattr(a4k, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(a4k, "MPV_CONFIG_DIR", tmp_path / "mpv")
    source = tmp_path / "Anime4K" / a4k.get_anime4k_folder_names()["high"] / "shaders"
    source.mkdir(parents=True)
    (source / "Anime4K_First.glsl").write_bytes(b"first")
    a4k.setup_anime4k("high")
    (source / "Anime4K_Second.glsl").write_bytes(b"second")
    a4k.setup_anime4k("high")

    shaders = tmp_path / "mpv" / "shaders"
    first = shaders / "Anime4K_First.glsl"
    second = shaders / "Anime4K_Second.glsl"
    assert first.read_bytes() == b"first"
    assert second.read_bytes() == b"second"
    a4k.anime4k("remove")
    assert not first.exists()
    assert not second.exists()


def test_anime4k_removes_only_complete_config_blocks(tmp_path):
    config = tmp_path / "mpv.conf"
    complete = b"# BEGIN Anime4K CONFIG\nshader=example\n# END Anime4K CONFIG\n"
    incomplete = b"# BEGIN Anime4K CONFIG\r\nuser-option=yes\r\n"
    config.write_bytes(complete + incomplete)

    a4k.remove_anime4k_lines(config)

    assert config.read_bytes() == incomplete
