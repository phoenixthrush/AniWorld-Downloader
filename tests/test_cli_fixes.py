"""Offline checks for small CLI fixes: search abort, --provider-url, banner, Anime4K remove."""

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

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


def test_anime4k_remove_deletes_assets(monkeypatch, tmp_path):
    monkeypatch.setattr(a4k, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(a4k, "MPV_CONFIG_DIR", tmp_path / "mpv")
    assets = tmp_path / "Anime4K" / "GLSL_Windows_High-end"
    assets.mkdir(parents=True)
    a4k.anime4k(mode="remove")
    assert not (tmp_path / "Anime4K").exists()


def test_anime4k_switch_keeps_cached_assets(monkeypatch, tmp_path):
    monkeypatch.setattr(a4k, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(a4k, "MPV_CONFIG_DIR", tmp_path / "mpv")
    names = a4k.get_anime4k_folder_names()
    assets = tmp_path / "Anime4K"
    for mode in ("high", "low"):
        folder = assets / names[mode]
        folder.mkdir(parents=True)
        (folder / "input.conf").write_text(f"# Optimized shaders for {mode}er-end GPU:")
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
    a4k.anime4k("high")
    a4k.anime4k("low")
    assert a4k.detect_current_mode() == "low"
    assert (assets / names["high"]).is_dir()
