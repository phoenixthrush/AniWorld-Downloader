"""Regressions for provider failures and preview URL construction."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call
from urllib.parse import urljoin

import pytest
from niquests import Response

from aniworld.autodeps import ChromiumDependencyError
from aniworld.config import GLOBAL_SESSION, STO_DOMAINS
from aniworld.extractors.common import ProviderUnavailable
from aniworld.extractors.provider import voe
from aniworld.models import AniworldEpisode, SerienstreamEpisode
from aniworld.models.common import common
from aniworld.models.common import http as common_http
from aniworld.models.common.http import PlayerLinkGone, PlayerVerificationTimeout
from aniworld.models.s_to import episode as sto
from aniworld.models.s_to import http as sto_http
from aniworld.playwright import captcha


@pytest.fixture
def voe_preview_session(monkeypatch):
    session = SimpleNamespace(
        get=Mock(return_value=SimpleNamespace(text="", raise_for_status=Mock())),
        head=Mock(
            return_value=SimpleNamespace(
                headers={"Content-Type": "image/jpeg"}, raise_for_status=Mock()
            )
        ),
    )
    monkeypatch.setattr(voe, "GLOBAL_SESSION", session)
    return session


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("padding", ["", " \n\t"])
def test_voe_preview_requests_the_unquoted_url(voe_preview_session, quote, padding):
    session = voe_preview_session
    session.get.return_value.text = (
        f"window.location = {quote}{padding}https://mirror.example/e/abc{quote};"
    )
    headers = {"Referer": "https://voe.sx/"}
    expected = "https://mirror.example/cache/abc_storyboard_L2.jpg"

    result = voe.get_preview_image_link_from_voe(
        "https://voe.sx/e/start", headers=headers
    )

    assert result == expected
    session.get.assert_called_once_with("https://voe.sx/e/start", headers=headers)
    session.head.assert_called_once_with(
        expected, headers=headers, allow_redirects=True
    )
    session.get.return_value.raise_for_status.assert_called_once()
    session.head.return_value.raise_for_status.assert_called_once()


def test_voe_preview_without_a_redirect_does_not_request_an_image(voe_preview_session):
    with pytest.raises(ValueError, match="No redirect URL found"):
        voe.get_preview_image_link_from_voe("https://voe.sx/e/start")
    voe_preview_session.head.assert_not_called()


def test_voe_preview_rejects_a_non_image_response(voe_preview_session):
    voe_preview_session.get.return_value.text = (
        'window.location = "https://mirror.example/e/abc";'
    )
    voe_preview_session.head.return_value.headers = {"Content-Type": "text/html"}

    with pytest.raises(ValueError, match="Preview image not reachable"):
        voe.get_preview_image_link_from_voe("https://voe.sx/e/start")


@pytest.mark.parametrize("status", [404, 410])
@pytest.mark.parametrize("redirect", [False, True])
def test_deleted_voe_does_not_retry(monkeypatch, status, redirect):
    responses = [("deleted", "https://voe.sx/e/deleted", status)]
    if redirect:
        responses.insert(
            0,
            (
                'window.location="https://voe.sx/e/deleted"',
                "https://voe.sx/e/start",
                200,
            ),
        )
    fetch = Mock(side_effect=responses)
    sleep = Mock()
    monkeypatch.setattr(voe, "_voe_get", fetch)
    monkeypatch.setattr(voe.time, "sleep", sleep)
    with pytest.raises(ProviderUnavailable, match=f"HTTP {status}"):
        voe.get_direct_link_from_voe("https://voe.sx/e/start")
    assert fetch.call_count == len(responses)
    sleep.assert_not_called()


def test_temporary_voe_failure_still_retries(monkeypatch):
    fetch = Mock(
        side_effect=[
            ("error", "https://voe.sx/e/start", 500),
            ("'hls': 'https://cdn.example/video.m3u8'", "https://voe.sx/e/start", 200),
        ]
    )
    sleep = Mock()
    monkeypatch.setattr(voe, "_voe_get", fetch)
    monkeypatch.setattr(voe.time, "sleep", sleep)
    assert (
        voe.get_direct_link_from_voe("https://voe.sx/e/start")
        == "https://cdn.example/video.m3u8"
    )
    sleep.assert_called_once_with(2)


@pytest.mark.parametrize("redirect", [False, True])
def test_voe_keeps_the_chromium_dependency_error(monkeypatch, redirect):
    source = "https://voe.example/e/start"
    challenge = "https://mirror.example/e/episode" if redirect else source
    responses = [("verification required", challenge, 403)]
    if redirect:
        responses.insert(0, (f"window.location='{challenge}'", source, 200))
    fetch = Mock(side_effect=responses)
    browser = Mock(
        side_effect=ChromiumDependencyError("Chromium cannot load libnspr4.so")
    )
    monkeypatch.setattr(voe, "_voe_get", fetch)
    monkeypatch.setattr(voe, "is_captcha_page", lambda html, status: status == 403)
    monkeypatch.setattr(voe, "solve_captcha_page", browser)

    with pytest.raises(ChromiumDependencyError, match=r"libnspr4\.so"):
        voe.get_direct_link_from_voe(source)

    browser.assert_called_once_with(challenge)
    assert fetch.call_count == len(responses)


def test_missing_chromium_error_survives_modal_solver(monkeypatch, tmp_path):
    from patchright import sync_api

    from aniworld import autodeps

    monkeypatch.setenv("ANIWORLD_NO_AUTO_INSTALL", "1")
    runtime = MagicMock()
    runtime.chromium.executable_path = str(tmp_path / "missing-chromium")
    playwright = MagicMock()
    playwright.return_value.__enter__.return_value = runtime
    monkeypatch.setattr(sync_api, "sync_playwright", playwright)
    monkeypatch.setattr(autodeps, "_ensure_xvfb", Mock())
    with pytest.raises(RuntimeError, match="python -m patchright install chromium"):
        captcha.solve_sto_modal(
            "https://serienstream.to/serie/example/staffel-1/episode-1",
            "VOE",
            "Deutsch",
        )
    runtime.chromium.launch.assert_not_called()
    runtime.chromium.launch_persistent_context.assert_not_called()


def test_modal_browser_opens_an_active_host_for_legacy_links(monkeypatch):
    path = "/serie/example/staffel-1/episode-1"
    host = sto.sto_host()
    redirect = f"https://{host}/r?t=example"
    monkeypatch.setattr(sto.SerienstreamEpisode, "provider_link", lambda *a: redirect)
    monkeypatch.setattr(
        sto.SerienstreamEpisode,
        "_fetch_player_redirect",
        lambda self: SimpleNamespace(url=redirect, text="<html></html>"),
    )
    solve = Mock(return_value="https://voe.sx/e/example")
    monkeypatch.setattr(captcha, "solve_sto_modal", solve)
    episode = sto.SerienstreamEpisode(f"https://s.to{path}")
    assert episode.provider_url == "https://voe.sx/e/example"
    assert solve.call_args.args[0] == f"https://{host}{path}"


def test_failed_modal_does_not_cache_serienstream_url(monkeypatch):
    episode = sto.SerienstreamEpisode(
        "https://serienstream.to/serie/example/staffel-1/episode-1"
    )
    redirect = "https://serienstream.to/r?t=example"
    monkeypatch.setattr(sto.SerienstreamEpisode, "provider_link", lambda *a: redirect)
    monkeypatch.setattr(
        sto,
        "sto_get",
        lambda *args, **kwargs: SimpleNamespace(url=redirect, text="<html></html>"),
    )
    solve = Mock(return_value=None)
    monkeypatch.setattr(captcha, "solve_sto_modal", solve)
    for _ in range(2):
        with pytest.raises(ValueError, match="Failed to resolve provider URL"):
            _ = episode.stream_url
    assert solve.call_count == 2


@pytest.mark.parametrize("site", ["aniworld", "serienstream"])
@pytest.mark.parametrize("outcome", ["fresh", "still-gone", "hoster-gone"])
def test_episode_only_refreshes_a_gone_player_link_once(monkeypatch, site, outcome):
    if site == "aniworld":
        origin = "https://aniworld.to"
        episode_url = f"{origin}/anime/example/staffel-1/episode-1"
        model = AniworldEpisode
    else:
        origin = f"https://{STO_DOMAINS[0]}"
        episode_url = f"{origin}/serie/example/staffel-1/episode-1"
        model = SerienstreamEpisode
        monkeypatch.setattr(sto_http, "_active_idx", 0)
    episode = model(
        episode_url, selected_provider="VOE", selected_language="German Dub"
    )

    embed = "https://voe.sx/e/sample"
    requested = []
    episode_requests = 0

    def get(url, **kwargs):
        nonlocal episode_requests
        requested.append(url)
        if url == episode_url:
            episode_requests += 1
            return SimpleNamespace(
                url=url,
                status_code=200,
                text=f'<button data-play-url="/r?t={episode_requests}" '
                'data-language-id="1" data-language-label="Deutsch" '
                'data-provider-name="VOE"></button>',
                raise_for_status=Mock(),
            )
        if outcome == "hoster-gone":
            final_url = embed
        else:
            final_url = url
        if outcome == "fresh" and url == f"{origin}/r?t=2":
            return SimpleNamespace(url=embed, status_code=200, raise_for_status=Mock())
        return SimpleNamespace(
            url=final_url,
            status_code=410,
            raise_for_status=Mock(side_effect=RuntimeError("HTTP 410 from hoster")),
        )

    monkeypatch.setattr(GLOBAL_SESSION, "get", get)
    monkeypatch.setattr(sto_http, "_session", lambda: GLOBAL_SESSION)
    monkeypatch.setattr(sto_http, "reset_sto_session", lambda: None)
    if outcome == "hoster-gone":
        with pytest.raises(RuntimeError, match="HTTP 410 from hoster") as exc:
            _ = episode.provider_url
        assert not isinstance(exc.value, PlayerLinkGone)
        assert episode_requests == 1
        return

    if outcome == "fresh":
        assert episode.provider_url == embed
        assert episode.provider_url == embed
    else:
        with pytest.raises(PlayerLinkGone):
            _ = episode.provider_url

    assert requested == [episode_url, f"{origin}/r?t=1", episode_url, f"{origin}/r?t=2"]


@pytest.mark.parametrize(
    "model, series_url, setting",
    [
        (
            AniworldEpisode,
            "https://aniworld.to/anime/example",
            "ANIWORLD_ANIWORLD_REMEMBER_TOKEN",
        ),
        (
            SerienstreamEpisode,
            "https://serienstream.to/serie/example",
            "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN",
        ),
    ],
)
def test_signed_in_episode_refreshes_a_gone_player_link(
    monkeypatch, model, series_url, setting
):
    player_url = urljoin(series_url, "/r")
    episode_url = f"{series_url}/staffel-1/episode-1"
    embed = "https://voe.sx/e/sample"
    episode = model(
        episode_url, selected_provider="VOE", selected_language="German Dub"
    )
    monkeypatch.setattr(sto_http, "_active_idx", 0)
    monkeypatch.setattr(sto_http, "_session", lambda: GLOBAL_SESSION)
    monkeypatch.setenv(setting, "test-token")

    def episode_page(index):
        return SimpleNamespace(
            url=episode_url,
            status_code=200,
            text=f'<button data-play-url="/r?t={index}" data-language-id="1" '
            'data-language-label="Deutsch" data-provider-name="VOE"></button>',
            raise_for_status=Mock(),
        )

    expired, fresh = Response(), Response()
    expired.url, expired.status_code = f"{player_url}?t=1", 410
    fresh.url, fresh.status_code = f"{player_url}?t=2", 302
    fresh.headers["Location"] = embed
    account_get = Mock(side_effect=[expired, fresh])
    monkeypatch.setattr(
        common_http,
        "new_http_session",
        lambda _: nullcontext(SimpleNamespace(get=account_get)),
    )
    public_get = Mock(
        side_effect=[
            episode_page(1),
            episode_page(2),
            SimpleNamespace(url=embed, raise_for_status=Mock()),
        ]
    )
    monkeypatch.setattr(GLOBAL_SESSION, "get", public_get)

    assert episode.provider_url == embed
    assert [request.args[0] for request in public_get.call_args_list] == [
        episode_url,
        episode_url,
        embed,
    ]
    assert all(
        "Cookie" not in request.kwargs.get("headers", {})
        for request in public_get.call_args_list
    )
    assert account_get.call_args_list == [
        call(
            f"{player_url}?t={index}",
            headers={"Cookie": "remember_token=test-token"},
            timeout=15,
            allow_redirects=False,
        )
        for index in (1, 2)
    ]


@pytest.mark.parametrize("action", ["download", "watch", "syncplay"])
@pytest.mark.parametrize(
    "failure", [PlayerVerificationTimeout, PlayerLinkGone, ProviderUnavailable]
)
def test_player_failure_stays_bounded_across_episode_actions(
    monkeypatch, tmp_path, action, failure
):
    episode_dir = tmp_path / "Example"
    episode_dir.mkdir()
    path = episode_dir / "Episode 1.mkv"
    partial = path.with_suffix(".temp_full.mkv")
    partial.touch()
    attempts = []

    class Episode:
        selected_language = "German Dub"
        selected_path = tmp_path
        _episode_path = path
        _folder_path = _base_folder = episode_dir
        _file_name = path.stem
        _provider = "VOE"

        @property
        def selected_provider(self):
            return self._provider

        @selected_provider.setter
        def selected_provider(self, value):
            self._provider = value

        def provider_attempt_order(self):
            return ("VOE", "Filemoon")

        @property
        def stream_url(self):
            attempts.append(self.selected_provider)
            raise failure("Player did not open")

    monkeypatch.setattr(common, "get_player_path", lambda: "mpv")
    monkeypatch.setattr(common, "_mpv_args", lambda *args: [])
    dependency_manager = SimpleNamespace(fetch_binary=Mock(return_value="ffmpeg"))
    manager_factory = Mock(return_value=dependency_manager)
    monkeypatch.setattr(common.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        common,
        "DependencyManager",
        manager_factory,
    )
    if failure is PlayerVerificationTimeout:
        with pytest.raises(PlayerVerificationTimeout, match="Player did not open"):
            getattr(common, action)(Episode())
        assert attempts == ["VOE"]
    else:
        with pytest.raises(RuntimeError, match="VOE: .*Filemoon:"):
            getattr(common, action)(Episode())
        assert attempts == ["VOE", "Filemoon"]
    if action == "download":
        manager_factory.assert_called_once_with()
        dependency_manager.fetch_binary.assert_called_once_with("ffmpeg")
        assert not partial.exists()
        assert not episode_dir.exists()
        assert tmp_path.is_dir()
    else:
        manager_factory.assert_not_called()
