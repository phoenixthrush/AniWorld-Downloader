"""CAPTCHA interactions, URL capture and cleanup without live provider traffic."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest
from patchright.sync_api import Error

from aniworld import autodeps, config
from aniworld.extractors.common import ProviderUnavailable
from aniworld.models.common.http import PlayerVerificationTimeout
from aniworld.playwright import captcha

SOURCE = "https://s.to/serie/example/staffel-1/episode-1"
PLAYER = "https://rotating-provider.example/e/video"


@pytest.fixture
def browser(monkeypatch):
    from patchright import sync_api

    page = Mock(url=SOURCE, frames=[])
    page.goto.return_value = None
    page.query_selector.return_value = None
    context = Mock(pages=[page])
    context.new_page.return_value = page
    context.cookies.return_value = []
    handle = SimpleNamespace(context=context, close=Mock())
    monkeypatch.setattr(sync_api, "sync_playwright", MagicMock())
    monkeypatch.setattr(autodeps, "ensure_patchright_chromium", Mock())
    monkeypatch.setattr(autodeps, "_ensure_xvfb", Mock())
    monkeypatch.setattr(captcha, "_launch_browser_context", Mock(return_value=handle))
    monkeypatch.setattr(captcha, "_sync_session_user_agent", Mock())
    monkeypatch.setattr(captcha._local, "queue_id", None, raising=False)
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(captcha.time, "monotonic", lambda: clock.now)

    def wait(milliseconds):
        clock.now += milliseconds / 1000

    page.wait_for_timeout.side_effect = wait
    return handle, page


@pytest.fixture
def player_frame(browser):
    _, page = browser
    handlers = {}
    page.on.side_effect = handlers.__setitem__
    frame = Mock(parent_frame=page.main_frame, url="about:blank")
    page.query_selector.return_value = Mock(content_frame=Mock(return_value=frame))

    def request(url, *, method="GET", redirected_from=None):
        navigation = Mock(
            url=url, method=method, redirected_from=redirected_from, frame=frame
        )
        navigation.is_navigation_request.return_value = True
        handlers["request"](navigation)
        return navigation

    def commit(navigation):
        frame.url = navigation.url
        handlers["framenavigated"](frame)

    def fail(navigation, reason):
        navigation.failure = reason
        handlers["requestfailed"](navigation)

    return SimpleNamespace(request=request, commit=commit, fail=fail)


def test_browser_prepares_chromium_and_display_before_launch(browser, monkeypatch):
    from patchright import sync_api

    handle, page = browser
    events = []
    runtime = sync_api.sync_playwright()
    monkeypatch.setattr(
        autodeps, "ensure_patchright_chromium", lambda: events.append("chromium")
    )
    monkeypatch.setattr(autodeps, "_ensure_xvfb", lambda: events.append("display"))

    def start():
        events.append("runtime")
        return runtime

    def launch(*args, **kwargs):
        events.append("launch")
        return handle

    monkeypatch.setattr(sync_api, "sync_playwright", start)
    monkeypatch.setattr(captcha, "_launch_browser_context", launch)
    with captcha._browser(SOURCE) as result:
        assert result == (handle.context, page)
    assert events == ["chromium", "display", "runtime", "launch"]
    handle.close.assert_called_once_with()


@pytest.mark.parametrize(
    "host, enabled, queue_id, profile_name",
    [
        ("https://aniworld.to", "1", None, "aniworld-browser-profile"),
        ("https://serienstream.to", "1", None, "serienstream-browser-profile"),
        ("https://aniworld.to", "0", None, None),
        ("https://serienstream.to", "0", None, None),
        ("https://aniworld.to", "1", 1, None),
        ("https://serienstream.to", "1", 1, None),
        ("https://s.to", "1", None, None),
        ("http://aniworld.to", "1", None, None),
    ],
)
def test_player_session_profile_is_opt_in_and_local(
    browser, player_frame, monkeypatch, tmp_path, host, enabled, queue_id, profile_name
):
    from aniworld.models.common import common

    handle, page = browser
    monkeypatch.setattr(config, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(captcha._local, "queue_id", queue_id)
    monkeypatch.setattr(common, "_force_cancel_requested", lambda: False)
    monkeypatch.setenv("ANIWORLD_BROWSER_SESSION", enabled)
    inject = Mock()
    export = Mock()
    monkeypatch.setattr(captcha, "_inject_session_cookies", inject)
    monkeypatch.setattr(captcha, "_export_session_cookies", export)
    link = f"{host}/r?t=voe"
    page.evaluate.return_value = ["voe", "1", link]

    def goto(url, **kwargs):
        page.url = url
        if url == f"{host}/login":
            return SimpleNamespace(
                ok=True, url=f"{host}/", request=SimpleNamespace(redirected_from=Mock())
            )
        initial = player_frame.request(link)
        player_frame.commit(player_frame.request(PLAYER, redirected_from=initial))

    page.goto.side_effect = goto
    if profile_name:
        hostname = host.removeprefix("https://")
        handle.context.cookies.return_value = [
            {"name": "remember_token", "domain": hostname, "value": "test-token"}
        ]

    assert captcha.wait_for_player(host, "VOE", "German Dub", "1") == PLAYER

    expected_profile = tmp_path / profile_name if profile_name else None
    assert (
        captcha._launch_browser_context.call_args.kwargs["profile"] == expected_profile
    )
    if profile_name:
        inject.assert_not_called()
        export.assert_not_called()
        captcha._sync_session_user_agent.assert_not_called()
    else:
        inject.assert_called_once_with(handle.context, host)
        export.assert_called_once_with(handle.context)
    handle.close.assert_called_once_with()


@pytest.mark.parametrize("host", ["aniworld.to", "serienstream.to"])
def test_browser_session_opens_login_before_the_episode(
    browser, player_frame, monkeypatch, tmp_path, host
):
    handle, page = browser
    origin = f"https://{host}"
    episode_url = f"{origin}/episode"
    login_url = f"{origin}/login"
    page.url = login_url
    monkeypatch.setattr(config, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setenv("ANIWORLD_BROWSER_SESSION", "1")
    cookie = {"name": "remember_token", "domain": host, "value": "test-token"}
    link = f"{origin}/r?t=voe"
    page.evaluate.return_value = ["voe", "1", link]
    advance = page.wait_for_timeout.side_effect

    def goto(url, **kwargs):
        page.url = url
        if url == episode_url:
            initial = player_frame.request(link)
            player_frame.commit(player_frame.request(PLAYER, redirected_from=initial))

    page.goto.side_effect = goto

    def sign_in(milliseconds):
        assert page.goto.call_args.args == (login_url,)
        advance(milliseconds)
        handle.context.cookies.return_value = [cookie]
        if page.wait_for_timeout.call_count == 2:
            page.url = f"{origin}/"

    page.wait_for_timeout.side_effect = sign_in
    assert captcha.wait_for_player(episode_url, "VOE", "German Dub", "1") == PLAYER
    assert page.wait_for_timeout.call_count == 2
    assert [navigation.args[0] for navigation in page.goto.call_args_list] == [
        login_url,
        episode_url,
    ]


def test_browser_session_timeout_leaves_the_episode_unopened(
    browser, monkeypatch, tmp_path
):
    handle, page = browser
    login_url = "https://aniworld.to/login"
    page.url = login_url
    monkeypatch.setattr(config, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setenv("ANIWORLD_BROWSER_SESSION", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "1")
    with pytest.raises(PlayerVerificationTimeout, match="Browser sign-in timed out"):
        captcha.wait_for_player("https://aniworld.to/episode", "VOE", "German Dub", "1")
    page.goto.assert_called_once_with(
        login_url, wait_until="domcontentloaded", timeout=30000
    )
    handle.close.assert_called_once()


@pytest.mark.parametrize("host", ["aniworld.to", "serienstream.to"])
def test_leaving_login_with_an_unchanged_token_does_not_open_the_episode(
    browser, monkeypatch, tmp_path, host
):
    handle, page = browser
    origin = f"https://{host}"
    page.url = f"{origin}/login"
    handle.context.cookies.return_value = [
        {"name": "remember_token", "domain": host, "value": "old-token"}
    ]
    monkeypatch.setattr(config, "ANIWORLD_CONFIG_DIR", tmp_path)
    monkeypatch.setenv("ANIWORLD_BROWSER_SESSION", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "1")
    advance = page.wait_for_timeout.side_effect

    def leave_login(milliseconds):
        advance(milliseconds)
        page.url = f"{origin}/"

    page.wait_for_timeout.side_effect = leave_login
    with pytest.raises(PlayerVerificationTimeout, match="Browser sign-in timed out"):
        captcha.wait_for_player(f"{origin}/episode", "VOE", "German Dub", "1")
    page.goto.assert_called_once_with(
        f"{origin}/login", wait_until="domcontentloaded", timeout=30000
    )


@pytest.mark.parametrize("already_open", [False, True])
def test_manual_player_ignores_other_frames_and_tabs(
    browser, player_frame, already_open
):
    handle, page = browser
    link = "https://s.to/r?t=voe"
    page.evaluate.return_value = ["voe", "1", link]
    decoy = SimpleNamespace(name="player-iframe", url="https://voe.sx/e/unrelated")
    page.frames = [decoy]
    handle.context.pages = [Mock(url=decoy.url, frames=[]), page]

    def open_player():
        initial = player_frame.request(link)
        player_frame.commit(player_frame.request(PLAYER, redirected_from=initial))

    if already_open:
        page.goto.side_effect = lambda *a, **k: open_player()
    else:
        page.wait_for_timeout.side_effect = lambda _: open_player()
    assert captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1") == PLAYER
    page.query_selector.assert_called_with("#player-iframe")
    assert page.wait_for_timeout.call_count == (0 if already_open else 1)
    page.goto.assert_called_once_with(
        SOURCE, wait_until="domcontentloaded", timeout=30000
    )
    page.mouse.click.assert_not_called()
    page.locator.assert_not_called()
    handle.close.assert_called_once_with()


@pytest.mark.parametrize("old_already_loaded", [False, True])
def test_manual_player_waits_for_the_selected_navigation(
    browser, player_frame, old_already_loaded
):
    handle, page = browser
    default_link, selected_link = (
        "https://s.to/r?t=default",
        "https://s.to/r?t=selected",
    )
    default_url = "https://voe.sx/e/default-dub"
    page.evaluate.return_value = ["voe", "1", default_link]
    navigations = {}

    def goto(*args, **kwargs):
        request = player_frame.request(default_link)
        navigations["default"] = player_frame.request(
            default_url, redirected_from=request
        )
        if old_already_loaded:
            player_frame.commit(navigations["default"])

    page.goto.side_effect = goto

    def navigate_frame(milliseconds):
        if page.wait_for_timeout.call_count == 1:
            if not old_already_loaded:
                player_frame.commit(navigations["default"])
            page.evaluate.return_value = ["voe", "2", selected_link]
            navigations["selected"] = player_frame.request(selected_link)
        else:
            player_frame.commit(
                player_frame.request(PLAYER, redirected_from=navigations["selected"])
            )
            page.evaluate.return_value = None

    page.wait_for_timeout.side_effect = navigate_frame
    assert captcha.wait_for_player(SOURCE, "VOE", "English Dub", "2") == PLAYER
    assert page.wait_for_timeout.call_count == 2
    page.mouse.click.assert_not_called()
    handle.close.assert_called_once_with()


def test_manual_player_accepts_hoster_navigation_from_the_committed_bridge(
    browser, player_frame
):
    _, page = browser
    link = "https://s.to/r?t=bridge"
    page.evaluate.return_value = ["voe", "1", link]

    def goto(*args, **kwargs):
        player_frame.commit(player_frame.request(link))
        verification = player_frame.request("https://s.to/r", method="POST")
        player_frame.commit(verification)
        player_frame.commit(player_frame.request(PLAYER))

    page.goto.side_effect = goto
    assert captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1") == PLAYER


@pytest.mark.parametrize("host", ["aniworld.to", "serienstream.to"])
@pytest.mark.parametrize("manual", [False, True])
def test_player_bridge_advances_and_solves_late_altcha(
    browser, player_frame, monkeypatch, host, manual
):
    _, page = browser
    origin = f"https://{host}"
    source = f"{origin}/episode"
    link = f"{origin}/r?t=selected"
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1" if manual else "0")
    page.evaluate.return_value = ["voe", "1", link]
    frame = page.query_selector.return_value.content_frame.return_value
    frame.child_frames = []
    button = Mock()
    button.inner_text.return_value = "Weiter"
    frame.locator.return_value.all.return_value = [button]
    stage = {"submitted": 0, "verified": False, "verify_calls": 0}

    def evaluate(script, **kwargs):
        if script == captcha._WIDGETS_JS:
            if not stage["submitted"]:
                return []
            return [{"kind": "altcha", "ready": stage["verified"]}]
        assert "widget.verify()" in script
        stage["verify_calls"] += 1
        stage["verified"] = True
        return True

    frame.evaluate.side_effect = evaluate

    def submit(script):
        stage["submitted"] += 1
        if stage["submitted"] == 2:
            assert stage["verified"]
            player_frame.commit(player_frame.request(PLAYER))

    button.evaluate.side_effect = submit

    def goto(url, **kwargs):
        page.url = url
        player_frame.commit(player_frame.request(link))

    page.goto.side_effect = goto
    advance = page.wait_for_timeout.side_effect

    def wait(milliseconds):
        advance(milliseconds)
        if manual and stage["submitted"]:
            stage["verified"] = True

    page.wait_for_timeout.side_effect = wait
    assert captcha.wait_for_player(source, "VOE", "German Dub", "1") == PLAYER
    assert stage["submitted"] == 2
    assert stage["verify_calls"] == (0 if manual else 1)


def test_player_challenge_does_not_repeat_continue_while_turnstile_is_pending(
    browser, monkeypatch
):
    _, page = browser
    frame = Mock(url="https://s.to/r?t=selected", child_frames=[])
    frame.evaluate.return_value = [
        {"kind": "turnstile", "ready": False, "modal": True, "pending": True}
    ]
    button = Mock()
    button.inner_text.return_value = "Weiter"
    frame.locator.return_value.all.return_value = [button]
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "0")
    challenge = captcha._PlayerChallenge()
    for _ in range(3):
        challenge.advance(page, [frame])
    button.evaluate.assert_called_once()
    frame.evaluate.return_value = [{"kind": "turnstile", "ready": True, "modal": True}]
    challenge.advance(page, [frame])
    challenge.advance(page, [frame])
    assert button.evaluate.call_count == 2


@pytest.mark.parametrize("queued", [False, True])
def test_player_solves_the_episode_page_modal(
    browser, player_frame, monkeypatch, queued
):
    from aniworld.models.common import common

    _, page = browser
    monkeypatch.setattr(captcha._local, "queue_id", 9 if queued else None)
    monkeypatch.setattr(common, "_force_cancel_requested", lambda: False)
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "0")
    link = "https://s.to/r?t=selected"
    page.evaluate.return_value = ["voe", "1", link]
    bridge = page.query_selector.return_value.content_frame.return_value
    bridge.child_frames = []
    bridge.evaluate.return_value = []
    bridge.locator.return_value.all.return_value = []
    modal = Mock()
    modal.count.return_value = 1
    page.locator.return_value = modal
    main = page.main_frame
    main.child_frames = []
    button = Mock()
    button.inner_text.return_value = "Weiter"
    main.locator.return_value.all.return_value = [button]
    state = {"submissions": 0, "verified": False}

    def evaluate(script, **kwargs):
        if script == captcha._WIDGETS_JS:
            if not state["submissions"]:
                return [
                    {
                        "kind": "turnstile",
                        "ready": False,
                        "modal": True,
                        "pending": True,
                    }
                ]
            return [{"kind": "altcha", "ready": state["verified"], "modal": True}]
        assert "widget.verify()" in script
        state["verified"] = True
        return True

    main.evaluate.side_effect = evaluate

    def submit(script):
        state["submissions"] += 1
        if state["submissions"] == 2:
            assert state["verified"]
            player_frame.commit(player_frame.request(PLAYER))

    button.evaluate.side_effect = submit
    page.goto.side_effect = lambda *args, **kwargs: player_frame.commit(
        player_frame.request(link)
    )
    assert captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1") == PLAYER
    assert state == {"submissions": 2, "verified": True}
    assert all(
        "#playerPrepareModal" in args.args[0] for args in main.locator.call_args_list
    )
    if queued:
        page.screenshot.assert_called()


@pytest.mark.parametrize(
    "frame_url",
    ["https://ads.example/r?t=x", "https://s.to/other", "https://voe.sx/e/video"],
)
def test_player_bridge_never_interacts_with_unrelated_frames(frame_url):
    frame = Mock(url=frame_url)
    assert captcha._player_bridge_frames(frame, captcha.urlparse(SOURCE)) == []


def test_player_bridge_does_not_visit_nested_documents():
    child = Mock(url="https://ads.example/banner", child_frames=[])
    child.is_detached.return_value = False
    bridge = Mock(url="https://s.to/r?t=selected", child_frames=[child])
    assert captcha._player_bridge_frames(bridge, captcha.urlparse(SOURCE)) == [bridge]


def test_player_leaves_embedded_checks_to_the_user(browser, monkeypatch):
    _, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "0")
    child = Mock(url="https://challenges.cloudflare.com/widget")
    child.is_detached.return_value = False
    bridge = Mock(url="https://s.to/r?t=selected", child_frames=[child])
    bridge.evaluate.return_value = [{"kind": "turnstile", "ready": False}]

    captcha._PlayerChallenge().advance(page, [bridge])

    child.frame_element.return_value.scroll_into_view_if_needed.assert_not_called()
    page.mouse.click.assert_not_called()
    bridge.locator.assert_not_called()


def test_player_dialog_leaves_unrelated_page_controls_alone(browser, monkeypatch):
    _, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "0")
    page.main_frame.child_frames = []
    page.main_frame.evaluate.return_value = [
        {"kind": "checkbox", "ready": False, "modal": False}
    ]

    captcha._PlayerChallenge().advance(page, [page.main_frame], modal=True)

    page.main_frame.get_by_role.assert_not_called()
    page.main_frame.locator.assert_not_called()


@pytest.mark.parametrize(
    "choice",
    [("voe", "2"), ("other", "1")],
)
def test_unrequested_player_does_not_interact_with_bridge_or_modal(
    browser, player_frame, monkeypatch, choice
):
    _, page = browser
    link = "https://s.to/r?t=default"
    page.evaluate.return_value = [*choice, link]
    page.goto.side_effect = lambda *a, **k: player_frame.commit(
        player_frame.request(link)
    )
    page.locator.return_value.count.return_value = 1
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "1")
    advance = Mock()
    monkeypatch.setattr(captcha._PlayerChallenge, "advance", advance)

    with pytest.raises(PlayerVerificationTimeout):
        captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1")
    advance.assert_not_called()


@pytest.mark.parametrize("manual", ["0", "1"])
def test_player_leaves_unrelated_submit_buttons_alone(browser, monkeypatch, manual):
    _, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", manual)
    frame = Mock(url="https://s.to/r?t=selected", child_frames=[])
    frame.evaluate.return_value = []
    preferences = Mock()
    preferences.inner_text.return_value = "Save preferences"
    frame.locator.return_value.all.return_value = [preferences]

    captcha._PlayerChallenge().advance(page, [frame])
    preferences.evaluate.assert_not_called()


@pytest.mark.parametrize("queued", [False, True])
def test_player_selects_the_requested_track_once_after_a_dialog_closes(
    browser, player_frame, monkeypatch, queued
):
    from aniworld.models.common import common

    _, page = browser
    monkeypatch.setattr(captcha._local, "queue_id", 9 if queued else None)
    monkeypatch.setattr(common, "_force_cancel_requested", lambda: False)
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "0")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "5")
    page.evaluate.return_value = ["voe", "1", "https://s.to/r?t=default"]
    link = "https://s.to/r?t=english"
    dialog = Mock()
    dialog.count.side_effect = [1, 0, 0]
    dialog.get_attribute.return_value = "unrelated-dialog"
    option = Mock()
    option.count.return_value = 1
    option.is_visible.return_value = True

    def locate(selector):
        if selector.startswith("dialog"):
            return dialog
        assert 'data-provider-name="VOE" i' in selector
        assert 'data-language-id="2"' in selector
        return option

    page.locator.side_effect = locate
    advance = page.wait_for_timeout.side_effect

    def navigate(milliseconds):
        advance(milliseconds)
        if dialog.count.call_count < 2:
            option.click.assert_not_called()
            option.evaluate.assert_not_called()
        if page.wait_for_timeout.call_count == 4:
            page.evaluate.return_value = ["voe", "2", link]
            start = player_frame.request(link)
            player_frame.commit(player_frame.request(PLAYER, redirected_from=start))

    page.wait_for_timeout.side_effect = navigate
    assert captcha.wait_for_player(SOURCE, "VOE", "English Dub", "2") == PLAYER
    option.evaluate.assert_called_once()
    option.click.assert_not_called()
    if queued:
        page.screenshot.assert_called()


@pytest.mark.parametrize("queued", [False, True])
def test_sto_switches_away_from_default_player_dialog(
    browser, player_frame, monkeypatch, queued
):
    from aniworld.models.common import common

    _, page = browser
    monkeypatch.setattr(captcha._local, "queue_id", 9 if queued else None)
    monkeypatch.setattr(common, "_force_cancel_requested", lambda: False)
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "0")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "5")
    default = "https://s.to/r?t=default"
    requested = "https://s.to/r?t=requested"
    page.evaluate.return_value = ["voe", "1", default]
    page.goto.side_effect = lambda *a, **k: player_frame.commit(
        player_frame.request(default)
    )
    dialog, close, option = Mock(), Mock(), Mock()
    dialog.get_attribute.return_value = "playerPrepareModal"
    # Bootstrap ignores the first dismissal while the modal is opening.
    dialog.count.side_effect = lambda: int(close.evaluate.call_count < 2)
    close.count.return_value = option.count.return_value = 1
    option.is_visible.return_value = True

    def locate(selector):
        if selector.startswith("dialog"):
            return dialog
        if "data-bs-dismiss" in selector:
            assert "#playerPrepareModal" in selector
            return close
        assert 'data-provider-name="Doodstream" i' in selector
        assert 'data-language-id="1"' in selector
        return option

    def select(*args, **kwargs):
        assert close.evaluate.call_count == 2
        page.evaluate.return_value = ["doodstream", "1", requested]
        start = player_frame.request(requested)
        player_frame.commit(player_frame.request(PLAYER, redirected_from=start))

    page.locator.side_effect = locate
    option.evaluate.side_effect = select
    advance = Mock()
    monkeypatch.setattr(captcha._PlayerChallenge, "advance", advance)
    assert captcha.wait_for_player(SOURCE, "Doodstream", "German Dub", "1") == PLAYER
    advance.assert_not_called()
    option.evaluate.assert_called_once()
    option.click.assert_not_called()
    close.click.assert_not_called()


@pytest.mark.parametrize(
    ("current", "target_count", "dialog_count"),
    [
        (None, 1, 1),
        (["doodstream", "1", "https://s.to/r?t=chosen"], 1, 1),
        (["voe", "1", "https://s.to/r?t=default"], 0, 1),
        (["voe", "1", "https://s.to/r?t=default"], 1, 2),
    ],
)
def test_sto_leaves_dialog_open_without_a_clear_player_switch(
    browser, current, target_count, dialog_count
):
    _, page = browser
    page.evaluate.return_value = current
    dialog, option, close = Mock(), Mock(), Mock()
    dialog.count.return_value = dialog_count
    dialog.get_attribute.return_value = "playerPrepareModal"
    option.count.return_value = target_count
    close.count.return_value = 1

    def locate(selector):
        if selector.startswith("dialog"):
            return dialog
        return close if "data-bs-dismiss" in selector else option

    page.locator.side_effect = locate
    captcha._select_player_option(page, "Doodstream", "1", [])
    close.evaluate.assert_not_called()
    close.click.assert_not_called()
    option.evaluate.assert_not_called()
    option.click.assert_not_called()


@pytest.mark.parametrize("required_clicks", [1, 2, 3])
def test_aniworld_uses_button_handlers_under_overlays_and_retries_a_reset_track_once(
    browser, required_clicks
):
    _, page = browser
    page.url = "https://aniworld.to/anime/example/staffel-1/episode-1"
    dialog, language, menu, option = Mock(), Mock(), Mock(), Mock()
    dialog.count.return_value = 0
    option.count.return_value = 1
    option.get_attribute.return_value = "ja+de"
    option.is_visible.side_effect = lambda: menu.evaluate.called
    language.is_visible.side_effect = lambda: (
        language.evaluate.call_count < required_clicks
    )
    dropdown = Mock()
    dropdown.filter.return_value.locator.return_value = menu
    menu.is_visible.return_value = True

    def locate(selector):
        if selector.startswith("dialog"):
            return dialog
        if selector == ".dropdown":
            return dropdown
        if 'data-track-key="ja+de"' in selector:
            return language
        return option

    page.locator.side_effect = locate
    clicked = []
    for _ in range(5):
        captcha._select_player_option(page, "Doodstream", "3", clicked)
    for control in (language, menu, option):
        control.click.assert_not_called()
    assert language.evaluate.call_count == min(required_clicks, 2)
    if required_clicks <= 2:
        menu.evaluate.assert_called_once()
        option.evaluate.assert_called_once()
    else:
        menu.evaluate.assert_not_called()
        option.evaluate.assert_not_called()


@pytest.mark.parametrize(
    "manual, current_url",
    [
        ("1", SOURCE),
        ("0", "https://other.example/episode"),
        ("0", SOURCE.replace("episode-1", "episode-2")),
    ],
)
def test_player_leaves_manual_and_unrelated_pages_alone(
    browser, monkeypatch, manual, current_url
):
    _, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", manual)
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "2")
    page.url = current_url
    page.evaluate.return_value = ["voe", "1", "https://s.to/r?t=default"]
    with pytest.raises(PlayerVerificationTimeout):
        captcha.wait_for_player(SOURCE, "VOE", "English Dub", "2")
    page.locator.assert_not_called()


def test_player_ignores_matching_provider_on_another_episode(
    browser, player_frame, monkeypatch
):
    _, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "3")
    advance = page.wait_for_timeout.side_effect

    def open_episode(url, track, target):
        page.url = url
        link = f"https://s.to/r?t={track}"
        page.evaluate.return_value = ["voe", "1", link]
        start = player_frame.request(link)
        player_frame.commit(player_frame.request(target, redirected_from=start))

    def go_back(milliseconds):
        advance(milliseconds)
        open_episode(f"{SOURCE}/?lang=de#player", "original", PLAYER)

    open_other = SOURCE.replace("episode-1", "episode-2")
    page.goto.side_effect = lambda *a, **k: open_episode(
        open_other, "other", "https://voe.sx/e/other-episode"
    )
    page.wait_for_timeout.side_effect = go_back
    assert captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1") == PLAYER


@pytest.mark.parametrize(
    "track, failure, unavailable",
    [
        ("default", "net::ERR_BLOCKED_BY_RESPONSE", False),
        ("chosen", "net::ERR_ABORTED", False),
        ("chosen", "net::ERR_BLOCKED_BY_RESPONSE", True),
    ],
)
def test_only_a_blocked_redirect_for_the_selected_track_marks_the_provider_unavailable(
    browser, player_frame, track, failure, unavailable
):
    _, page = browser
    selected = "https://s.to/r?t=chosen"
    page.evaluate.return_value = ["voe", "2", selected]

    def goto(*args, **kwargs):
        start = player_frame.request(f"https://s.to/r?t={track}")
        blocked = player_frame.request(PLAYER, redirected_from=start)
        player_frame.fail(blocked, failure)

    page.goto.side_effect = goto
    if unavailable:
        with pytest.raises(ProviderUnavailable, match="VOE"):
            captcha.wait_for_player(SOURCE, "VOE", "English Dub", "2")
        page.wait_for_timeout.assert_not_called()
        return

    def finish(_):
        start = player_frame.request(selected)
        player_frame.commit(player_frame.request(PLAYER, redirected_from=start))

    page.wait_for_timeout.side_effect = finish
    assert captcha.wait_for_player(SOURCE, "VOE", "English Dub", "2") == PLAYER


def test_hidden_player_waits_for_the_configured_timeout(browser, monkeypatch):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_VISIBLE", "0")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "3")
    page.evaluate.return_value = None

    with pytest.raises(
        PlayerVerificationTimeout, match="ANIWORLD_CAPTCHA_VISIBLE=auto"
    ) as error:
        captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1")

    assert "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN" in str(error.value)
    assert page.wait_for_timeout.call_count == 6
    handle.close.assert_called_once_with()


@pytest.mark.parametrize(
    "host, setting",
    [
        ("aniworld.to", "ANIWORLD_ANIWORLD_REMEMBER_TOKEN"),
        ("serienstream.to", "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN"),
    ],
)
@pytest.mark.parametrize("token", ["", "test-token"])
def test_manual_player_timeout_closes_browser_and_logs_account_hint(
    browser, monkeypatch, host, setting, token
):
    handle, page = browser
    page.evaluate.return_value = None
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "1")
    monkeypatch.setenv(setting, token)
    warning = Mock()
    monkeypatch.setattr(captcha.logger, "warning", warning)
    with pytest.raises(
        PlayerVerificationTimeout, match="complete verification"
    ) as error:
        captcha.wait_for_player(f"https://{host}/episode", "VOE", "German Dub", "1")
    message = str(error.value)
    assert (setting in message) == (not token)
    assert "test-token" not in message
    warning.assert_called_once_with("%s", message)
    handle.close.assert_called_once_with()


def test_force_cancel_closes_the_manual_player(browser, monkeypatch):
    from aniworld.models.common import common

    handle, _ = browser
    monkeypatch.setattr(captcha._local, "queue_id", 9)
    monkeypatch.setattr(common, "_force_cancel_requested", lambda: True)
    with pytest.raises(common.DownloadCancelled):
        captcha.wait_for_player(SOURCE, "VOE", "German Dub", "1")
    assert 9 not in captcha._active_sessions
    handle.close.assert_called_once_with()


@pytest.mark.parametrize(
    "marker", ["cf-turnstile", "hcaptcha.com", "g-recaptcha", "altcha-widget"]
)
def test_html_detection_supports_existing_widgets(marker):
    assert captcha.is_captcha_page(f"<div>{marker}</div>")
    assert not captcha.is_captcha_page("<html>ordinary page</html>")


@pytest.mark.parametrize("status", [403, 503])
def test_blocked_responses_use_the_browser(status):
    assert captcha.is_captcha_page("", status)


def test_dom_detection_keeps_solved_widget_until_form_is_submitted():
    page = Mock()
    page.evaluate.return_value = False
    frame = Mock()
    frame.child_frames = []
    frame.evaluate.return_value = [{"kind": "hcaptcha", "ready": True}]
    page.frames = [frame]
    assert captcha._is_captcha_page_dom(page)
    frame.evaluate.return_value = []
    assert not captcha._is_captcha_page_dom(page)


def test_navigation_during_detection_keeps_waiting():
    page = Mock()
    page.evaluate.side_effect = Error("execution context destroyed")
    assert captcha._is_captcha_page_dom(page)


@pytest.mark.parametrize(
    "kind,source",
    [
        ("turnstile", "https://challenges.cloudflare.com/widget"),
        ("hcaptcha", "https://newassets.hcaptcha.com/widget"),
        ("recaptcha", "https://www.google.com/recaptcha/api2/anchor"),
    ],
)
def test_stacked_widgets_wait_for_every_token_and_do_not_repeat_clicks(
    kind, source, monkeypatch
):
    offset = Mock(side_effect=[-3, 3])
    monkeypatch.setattr(captcha.random, "randint", offset)
    page = Mock()
    owner = Mock()
    child = Mock(url=source)
    child.is_detached.return_value = False
    child.frame_element.return_value.bounding_box.return_value = {
        "x": 100,
        "y": 200,
        "width": 300,
        "height": 70,
    }
    owner.child_frames = [child]
    owner.evaluate.return_value = [
        {"kind": kind, "ready": False},
        {"kind": "altcha", "ready": True},
    ]
    page.frames = [owner]
    solver = captcha._ChallengeSolver()
    assert not solver.ready_to_submit(page)
    assert not solver.ready_to_submit(page)
    page.mouse.click.assert_called_once_with(125, 238)
    assert offset.call_args_list == [call(-3, 3), call(-3, 3)]
    owner.evaluate.return_value = [
        {"kind": kind, "ready": True},
        {"kind": "altcha", "ready": True},
    ]
    assert solver.ready_to_submit(page)
    assert not captcha._ChallengeSolver().ready_to_submit(Mock(frames=[]))


def test_image_challenge_is_left_for_user():
    page = Mock()
    owner = Mock()
    owner.evaluate.return_value = [{"kind": "hcaptcha", "ready": False}]
    child = Mock(url="https://hcaptcha.com/challenge")
    child.is_detached.return_value = False
    child.frame_element.return_value.bounding_box.return_value = {
        "x": 0,
        "y": 0,
        "width": 400,
        "height": 500,
    }
    owner.child_frames = [child]
    page.frames = [owner]
    assert not captcha._ChallengeSolver().ready_to_submit(page)
    page.mouse.click.assert_not_called()


def test_widget_click_retries_after_interception(monkeypatch):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(captcha.time, "monotonic", lambda: clock.now)
    child = Mock(url="https://challenges.cloudflare.com/widget")
    child.is_detached.return_value = False
    child.frame_element.return_value.bounding_box.return_value = {
        "x": 0,
        "y": 0,
        "width": 300,
        "height": 70,
    }
    frame = Mock(child_frames=[child])
    frame.evaluate.return_value = [{"kind": "turnstile", "ready": False}]
    page = Mock(frames=[frame])
    solver = captcha._ChallengeSolver()
    assert not solver.ready_to_submit(page)
    clock.now += 1
    assert not solver.ready_to_submit(page)
    page.mouse.click.assert_called_once()
    clock.now += 4
    assert not solver.ready_to_submit(page)
    assert page.mouse.click.call_count == 2


def test_detached_widget_cannot_make_other_solved_widgets_ready():
    ready = Mock()
    ready.child_frames = []
    ready.evaluate.return_value = [{"kind": "turnstile", "ready": True}]
    detached = Mock()
    detached.evaluate.side_effect = Error("frame detached")
    page = Mock(frames=[ready, detached])
    assert not captcha._ChallengeSolver().ready_to_submit(page)


@pytest.mark.parametrize(
    "widgets_by_poll",
    [
        pytest.param(
            [[{"kind": "turnstile", "ready": False, "pending": True, "modal": True}]],
            id="pending-turnstile-only",
        ),
        pytest.param(
            [[{"kind": "turnstile", "ready": False, "modal": True}]],
            id="failed-turnstile-only",
        ),
        pytest.param(
            [
                [
                    {"kind": "turnstile", "ready": True},
                    {"kind": "altcha", "ready": False, "pending": True},
                ],
                [
                    {"kind": "turnstile", "ready": True},
                    {"kind": "altcha", "ready": False},
                ],
                [
                    {"kind": "turnstile", "ready": True},
                    {"kind": "altcha", "ready": True},
                ],
            ],
            id="late-altcha",
        ),
        pytest.param(
            [
                [
                    {"kind": "turnstile", "ready": False, "modal": True},
                    {"kind": "altcha", "ready": False, "pending": True},
                ],
                [
                    {"kind": "turnstile", "ready": False, "modal": True},
                    {"kind": "altcha", "ready": False},
                ],
                [
                    {"kind": "turnstile", "ready": False, "modal": True},
                    {"kind": "altcha", "ready": True},
                ],
            ],
            id="altcha-with-failed-turnstile",
        ),
    ],
)
def test_sto_submits_only_after_active_verification_completes(
    browser, monkeypatch, widgets_by_poll
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    page.evaluate.side_effect = lambda script, *args: bool(args)
    frame = Mock(url=SOURCE, child_frames=[])

    def render_widgets(script, **kwargs):
        assert script == captcha._WIDGETS_JS
        poll = min(page.wait_for_timeout.call_count, len(widgets_by_poll) - 1)
        return list(widgets_by_poll[poll])

    frame.evaluate.side_effect = render_widgets
    page.frames = [frame]

    def submit(page):
        assert page.wait_for_timeout.call_count == len(widgets_by_poll) - 1
        page.url = PLAYER
        return True

    submit_button = Mock(side_effect=submit)
    monkeypatch.setattr(captcha, "_click_submit_button", submit_button)
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") == PLAYER
    submit_button.assert_called_once_with(page)
    handle.close.assert_called_once()


def test_sto_waits_for_a_new_required_widget_after_verified_submission(
    browser, monkeypatch
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "4")
    page.evaluate.side_effect = lambda script, *args: bool(args)
    frame = Mock(url=SOURCE, child_frames=[])
    page.frames = [frame]

    def render_widgets(script, **kwargs):
        assert script == captcha._WIDGETS_JS
        poll = page.wait_for_timeout.call_count
        widgets = [{"kind": "turnstile", "ready": False, "modal": True}]
        if poll >= 3:
            widgets.append({"kind": "altcha", "ready": poll >= 5, "pending": poll == 3})
        return widgets

    frame.evaluate.side_effect = render_widgets
    submissions = []

    def submit(page):
        submissions.append(page.wait_for_timeout.call_count)
        if len(submissions) == 2:
            page.url = PLAYER
        return True

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") == PLAYER
    assert submissions == [0, 5]
    handle.close.assert_called_once()


def test_sto_failed_turnstile_alone_does_not_repeat_weiter(browser, monkeypatch):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "4")
    monkeypatch.delenv("ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN", raising=False)
    warning = Mock()
    monkeypatch.setattr(captcha.logger, "warning", warning)
    page.evaluate.side_effect = lambda script, *args: bool(args)
    frame = Mock(url=SOURCE, child_frames=[])
    frame.evaluate.return_value = [{"kind": "turnstile", "ready": False, "modal": True}]
    page.frames = [frame]
    submissions = []

    def submit(page):
        submissions.append(page.wait_for_timeout.call_count)
        return True

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") is None
    assert submissions == [0]
    message, *args = warning.call_args.args
    assert "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN" in message % tuple(args)
    handle.close.assert_called_once()


@pytest.mark.parametrize("verified_at,submissions", [(3, [3]), (None, [])])
def test_sto_waits_for_full_page_turnstile(
    browser, monkeypatch, verified_at, submissions
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "4")
    page.evaluate.side_effect = lambda script, *args: bool(args)
    frame = Mock(url=SOURCE, child_frames=[])
    page.frames = [frame]

    def render_widgets(script, **kwargs):
        poll = page.wait_for_timeout.call_count
        ready = verified_at is not None and poll >= verified_at
        return [{"kind": "turnstile", "ready": ready, "modal": False}]

    frame.evaluate.side_effect = render_widgets
    calls = []

    def submit(page):
        calls.append(page.wait_for_timeout.call_count)
        page.url = PLAYER
        return True

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    expected = PLAYER if verified_at is not None else None
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") == expected
    assert calls == submissions
    handle.close.assert_called_once()


@pytest.mark.parametrize(
    "verified_at,disabled_at,expected",
    [
        (3, None, [0, 3]),
        (1, None, [0, 1]),
        (0, None, [0]),
        pytest.param(3, 3, [0, 3, 4], id="weiter-temporarily-disabled"),
    ],
)
def test_sto_resubmits_once_after_manual_turnstile_success(
    browser, monkeypatch, verified_at, disabled_at, expected
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "4")
    page.evaluate.side_effect = lambda script, *args: bool(args)
    frame = Mock(url=SOURCE, child_frames=[])
    page.frames = [frame]

    def render_widgets(script, **kwargs):
        ready = page.wait_for_timeout.call_count >= verified_at
        return [{"kind": "turnstile", "ready": ready, "modal": True}]

    frame.evaluate.side_effect = render_widgets
    attempts = []

    def submit(page):
        poll = page.wait_for_timeout.call_count
        attempts.append(poll)
        return poll != disabled_at

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    # The modal never closes, so a click loop would show up as extra attempts.
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") is None
    assert attempts == expected
    handle.close.assert_called_once()


@pytest.mark.parametrize("verified_at,submissions", [(2, [2]), (None, [])])
def test_sto_waits_for_turnstile_frame_outside_modal(
    browser, monkeypatch, verified_at, submissions
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "4")
    page.evaluate.side_effect = lambda script, *args: bool(args)
    # The outside Turnstile sits in a closed shadow root, hidden from _WIDGETS_JS.
    outside = Mock(url="https://challenges.cloudflare.com/widget")
    outside.is_detached.return_value = False

    def frame_state(script, name):
        assert (script, name) == (captcha._FRAME_WIDGET_JS, "cf-turnstile-response")
        poll = page.wait_for_timeout.call_count
        return {
            "modal": False,
            "ready": verified_at is not None and poll >= verified_at,
        }

    outside.frame_element.return_value.evaluate.side_effect = frame_state
    frame = Mock(url=SOURCE, child_frames=[outside])
    frame.evaluate.side_effect = lambda *a, **kw: [
        {"kind": "turnstile", "ready": False, "modal": True}
    ]
    page.frames = [frame]
    calls = []

    def submit(page):
        calls.append(page.wait_for_timeout.call_count)
        page.url = PLAYER
        return True

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    expected = PLAYER if verified_at is not None else None
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") == expected
    assert calls == submissions
    handle.close.assert_called_once()


def test_generic_solver_still_requires_turnstile(browser, monkeypatch):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "4")
    page.evaluate.return_value = False
    frame = Mock(url=SOURCE, child_frames=[])
    frame.evaluate.return_value = [{"kind": "turnstile", "ready": False}]
    page.frames = [frame]
    submit = Mock(return_value=True)
    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    assert captcha.solve_captcha(SOURCE) is None
    submit.assert_not_called()
    handle.close.assert_called_once()


@pytest.mark.parametrize("outcome", ["solved", "timeout", "navigation-error"])
def test_interactive_solve_delivers_clicks_and_always_cleans_up(
    browser, monkeypatch, outcome
):
    handle, page = browser
    started, ended = Mock(), Mock()
    monkeypatch.setattr(captcha._local, "queue_id", 42)
    monkeypatch.setattr(captcha, "_on_captcha_start", started)
    monkeypatch.setattr(captcha, "_on_captcha_end", ended)
    monkeypatch.setattr(
        captcha, "_is_captcha_page_dom", lambda page: outcome != "solved"
    )
    solver = Mock()
    solver.ready_to_submit.return_value = False
    monkeypatch.setattr(captcha, "_ChallengeSolver", lambda **_: solver)
    sessions = []

    def navigate(*args, **kwargs):
        assert captcha.get_captcha_status()["url"] == SOURCE
        session = captcha._active_sessions[42]
        sessions.append(session)
        session.enqueue_click(120, 80)
        if outcome == "navigation-error":
            raise Error("navigation failed")

    page.goto.side_effect = navigate
    page.screenshot.return_value = b"jpeg"
    if outcome == "navigation-error":
        with pytest.raises(Error, match="navigation failed"):
            captcha._solve(SOURCE, timeout=1)
    else:
        assert captcha._solve(SOURCE, timeout=1) == (
            SOURCE if outcome == "solved" else None
        )
        page.mouse.click.assert_called_once_with(120, 80)
        assert sessions[0].get_screenshot() == b"jpeg"
        page.screenshot.assert_called_with(
            type="jpeg", quality=65, scale="css", timeout=3000
        )
    assert sessions[0].done
    assert sessions[0].result_url == (SOURCE if outcome == "solved" else None)
    assert captcha.get_captcha_status() is None
    assert 42 not in captcha._active_sessions
    started.assert_called_once_with(42, SOURCE)
    ended.assert_called_once_with(42)
    handle.close.assert_called_once()


@pytest.mark.parametrize("destination", ["iframe", "popup"])
@pytest.mark.parametrize("manual", ["0", "1"])
def test_sto_clicks_continue_without_touching_widgets(
    browser, monkeypatch, destination, manual
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", manual)
    frame = Mock(url="about:blank")
    frame.name = "player-iframe"
    page.frames = [frame]
    button = Mock()
    frame.locator.return_value.all.return_value = [button]
    solver = Mock()
    monkeypatch.setattr(captcha, "_ChallengeSolver", lambda **_: solver)
    monkeypatch.setattr(captcha, "_is_captcha_page_dom", Mock(return_value=False))
    ad = Mock(url="https://ads.example/")

    def prepare(*args):
        handle.context.on.call_args.args[1](ad)
        return True

    page.evaluate.side_effect = prepare

    def submit(*args):
        if destination == "iframe":
            frame.url = PLAYER
        else:
            popup = Mock(url=PLAYER, frames=[])
            handle.context.on.call_args.args[1](popup)
            popup.close.assert_not_called()
            handle.context.pages.append(popup)

    button.evaluate.side_effect = submit
    assert (
        captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch", "https://s.to/r?t=token")
        == PLAYER
    )
    ad.close.assert_called_once()
    solver.ready_to_submit.assert_not_called()
    button.evaluate.assert_called_once()
    handle.close.assert_called_once()


@pytest.mark.parametrize("manual", ["0", "1"])
def test_sto_solves_required_widgets_after_initial_submission(
    browser, monkeypatch, manual
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", manual)
    page.evaluate.side_effect = lambda script, *args: bool(args)
    solver = Mock()
    ad = Mock(url="https://ads.example/")

    def wait_for_widgets(page):
        if solver.ready_to_submit.call_count == 1:
            handle.context.on.call_args.args[1](ad)
            return False
        return True

    solver.ready_to_submit.side_effect = wait_for_widgets
    monkeypatch.setattr(captcha, "_ChallengeSolver", lambda **_: solver)
    submissions = []

    def submit(page):
        submissions.append(page.url)
        if len(submissions) == 2:
            page.url = PLAYER
        return True

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    assert captcha.solve_sto_modal(SOURCE, "VOE", "Deutsch") == PLAYER
    assert len(submissions) == 2
    assert solver.ready_to_submit.call_count == 2
    ad.close.assert_called_once()
    handle.close.assert_called_once()


@pytest.mark.parametrize(
    "visible,offscreen,hidden",
    [
        ("auto", False, False),
        ("auto", True, True),
        ("1", True, False),
        ("0", False, True),
        ("invalid", True, True),
        (" AUTO ", False, False),
    ],
)
def test_window_visibility_keeps_chromium_headed(
    tmp_path, monkeypatch, visible, offscreen, hidden
):
    executable = tmp_path / "chromium"
    executable.touch()
    runtime = Mock()
    runtime.chromium.executable_path = str(executable)
    monkeypatch.setenv("ANIWORLD_CAPTCHA_VISIBLE", visible)
    handle = captcha._launch_browser_context(runtime, offscreen=offscreen)
    options = runtime.chromium.launch.call_args.kwargs
    assert options["headless"] is False
    assert ("--window-position=-32000,-32000" in options["args"]) == hidden
    assert not any(arg.startswith("--window-size") for arg in options["args"])
    runtime.chromium.launch.return_value.new_context.assert_called_once_with(
        no_viewport=True
    )
    handle.close()
    runtime.chromium.launch.return_value.close.assert_called_once()


def test_manual_mode_waits_for_user_tokens_without_interacting(monkeypatch):
    monkeypatch.setenv("ANIWORLD_CAPTCHA_MANUAL", "1")
    owner = Mock(child_frames=[])
    kinds = ["turnstile", "hcaptcha", "recaptcha", "checkbox", "altcha"]
    owner.evaluate.side_effect = [
        [{"kind": kind, "ready": False} for kind in kinds],
        [{"kind": kind, "ready": True} for kind in kinds],
    ]
    page = Mock(frames=[owner])
    solver = captcha._ChallengeSolver()
    assert not solver.ready_to_submit(page)
    assert solver.ready_to_submit(page)
    page.mouse.click.assert_not_called()
    owner.get_by_role.assert_not_called()
    assert owner.evaluate.call_count == 2


@pytest.mark.parametrize(
    "configured,waits", [("2", 4), ("invalid", 2), ("0", 2), ("-1", 2), ("", 2)]
)
def test_solve_timeout_override_and_invalid_fallback(
    browser, monkeypatch, configured, waits
):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", configured)
    monkeypatch.setattr(captcha, "_is_captcha_page_dom", lambda page: True)
    solver = Mock()
    solver.ready_to_submit.return_value = False
    monkeypatch.setattr(captcha, "_ChallengeSolver", lambda **_: solver)
    assert captcha._solve(SOURCE, timeout=1) is None
    assert page.wait_for_timeout.call_count == waits
    handle.close.assert_called_once()


def test_hanime_timeout_uses_override_and_releases_browser(browser, monkeypatch):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_TIMEOUT", "1")
    monkeypatch.setattr(captcha, "_is_captcha_page_dom", lambda page: False)
    with pytest.raises(TimeoutError, match="after 1s"):
        captcha.playwright_get_hanime_manifest_token(SOURCE)
    assert page.wait_for_timeout.call_count == 2
    assert captcha.get_captcha_status() is None
    handle.close.assert_called_once()


@pytest.mark.parametrize("enabled", ["0", "1"])
def test_debug_logs_browser_errors_and_ignores_ordinary_console_messages(
    monkeypatch, enabled
):
    monkeypatch.setenv("ANIWORLD_CAPTCHA_DEBUG_LOG", enabled)
    log = Mock()
    monkeypatch.setattr(captcha, "logger", log)
    page = Mock()
    captcha._attach_debug_listeners(page)
    if enabled == "0":
        page.on.assert_not_called()
        page.context.new_cdp_session.assert_not_called()
        return
    debug = page.context.new_cdp_session.return_value
    debug.send.assert_called_once_with("Runtime.enable")
    callbacks = {call.args[0]: call.args[1] for call in debug.on.call_args_list}
    for kind in ("log", "debug", "info"):
        callbacks["Runtime.consoleAPICalled"](
            {"type": kind, "args": [{"value": "ordinary message"}]}
        )
    log.warning.assert_not_called()
    for kind in ("error", "warning"):
        callbacks["Runtime.consoleAPICalled"](
            {"type": kind, "args": [{"value": "browser message"}]}
        )
        log.warning.assert_called_with(
            "CAPTCHA browser %s: %s", kind, "browser message"
        )
    callbacks["Runtime.exceptionThrown"](
        {
            "exceptionDetails": {
                "text": "Uncaught",
                "exception": {"description": "script failed"},
            }
        }
    )
    log.warning.assert_called_with("CAPTCHA page error: %s", "script failed")
    callbacks["Runtime.exceptionThrown"](
        {"exceptionDetails": {"text": "Uncaught error"}}
    )
    log.warning.assert_called_with("CAPTCHA page error: %s", "Uncaught error")
    callbacks = {call.args[0]: call.args[1] for call in page.on.call_args_list}
    callbacks["requestfailed"](SimpleNamespace(url=SOURCE, failure="net::ERR_FAILED"))
    log.warning.assert_called_with(
        "CAPTCHA request failed: %s (%s)", SOURCE, "net::ERR_FAILED"
    )


def test_debug_listener_setup_does_not_break_hanime_token_capture(browser, monkeypatch):
    handle, page = browser
    monkeypatch.setenv("ANIWORLD_CAPTCHA_DEBUG_LOG", "1")

    def navigate(*args, **kwargs):
        callbacks = {call.args[0]: call.args[1] for call in page.on.call_args_list}
        page.context.new_cdp_session.return_value.send.assert_called_once_with(
            "Runtime.enable"
        )
        callbacks["response"](
            SimpleNamespace(
                status=200,
                url="https://auth.hanime.tv/",
                header_value=lambda name: "token",
            )
        )

    page.goto.side_effect = navigate
    assert captcha.playwright_get_hanime_manifest_token(SOURCE) == "token"
    handle.close.assert_called_once()


def test_provider_capture_rejects_challenges_and_existing_ad_frames():
    frames = []
    for url in (
        "https://ads.example/banner",
        "https://newassets.hcaptcha.com/widget",
        "https://challenges.cloudflare.com/widget",
        "https://www.google.com/recaptcha/api2/anchor",
        "https://s.to/r?t=token",
    ):
        frame = Mock(url=url)
        frame.name = ""
        frames.append(frame)
    page = Mock(url=SOURCE, frames=frames)
    context = Mock(pages=[page])
    assert captcha._provider_result(context, SOURCE, False, set()) is None
    assert captcha._provider_result(context, SOURCE, True, {frames[0].url}) is None
    player = Mock(url=PLAYER)
    player.name = "player-iframe"
    frames.append(player)
    assert captcha._provider_result(context, SOURCE, False, set()) == PLAYER
    assert captcha._extract_iframe_url(page, SOURCE) == PLAYER


def test_browser_closes_when_context_creation_fails(tmp_path):
    executable = tmp_path / "chromium"
    executable.touch()
    runtime = Mock()
    runtime.chromium.executable_path = str(executable)
    browser = runtime.chromium.launch.return_value
    browser.new_context.side_effect = Error("context failed")
    with pytest.raises(Error, match="context failed"):
        captcha._launch_browser_context(runtime)
    browser.close.assert_called_once()


def test_failed_handshake_does_not_leave_queue_session_active(browser, monkeypatch):
    handle, page = browser
    monkeypatch.setattr(captcha._local, "queue_id", 42)
    page.goto.side_effect = Error("navigation failed")
    with pytest.raises(Error, match="navigation failed"):
        captcha.playwright_get_hanime_manifest_token(SOURCE)
    assert captcha.get_captcha_status() is None
    assert 42 not in captcha._active_sessions
    handle.close.assert_called_once()


def test_navigation_ignores_old_child_frames():
    owner = Mock()
    owner.evaluate.return_value = []
    detached = Mock(url="https://hcaptcha.com/widget")
    detached.is_detached.return_value = True
    active = Mock(url="https://challenges.cloudflare.com/widget")
    active.is_detached.return_value = False
    active.frame_element.return_value.evaluate.return_value = {
        "modal": False,
        "ready": False,
    }
    owner.child_frames = [detached, active]
    assert captcha._widgets(owner) == [
        {"kind": "turnstile", "ready": False, "modal": False}
    ]


@pytest.mark.parametrize(
    "placement,modal",
    [
        ({"modal": True, "ready": False}, True),
        ({"modal": False, "ready": False}, False),
        (Error("detached"), False),
    ],
)
def test_challenge_frame_is_optional_only_inside_sto_modal(placement, modal):
    owner = Mock()
    owner.evaluate.return_value = []
    child = Mock(url="https://challenges.cloudflare.com/widget")
    child.is_detached.return_value = False
    child.frame_element.return_value.evaluate.side_effect = [placement]
    owner.child_frames = [child]
    widgets = captcha._widgets(owner)
    assert widgets == [{"kind": "turnstile", "ready": False, "modal": modal}]
    solver = captcha._ChallengeSolver(optional=("turnstile",))
    assert solver.blocks(widgets[0]) is not modal


def test_checkbox_is_not_clicked_again_during_image_task(monkeypatch):
    owner = Mock()
    owner.evaluate.side_effect = lambda *a, **kw: [{"kind": "hcaptcha", "ready": False}]
    child = Mock(url="https://hcaptcha.com/checkbox")
    child.is_detached.return_value = False
    child.frame_element.return_value.bounding_box.return_value = {
        "x": 0,
        "y": 0,
        "width": 300,
        "height": 70,
    }
    owner.child_frames = [child]
    page = Mock(frames=[owner])
    solver = captcha._ChallengeSolver()
    assert not solver.ready_to_submit(page)
    monkeypatch.setattr(captcha.time, "monotonic", lambda: 1000000)
    assert not solver.ready_to_submit(page)
    page.mouse.click.assert_called_once()


@pytest.mark.parametrize(
    "host", ["www.s.to", "serienstream.to", "serienstream.cx", "186.2.175.5"]
)
def test_sto_redirect_between_its_own_hosts_is_not_a_provider(host):
    assert not captcha._is_provider_url(f"https://{host}/r?t=token", SOURCE)


def test_generic_solver_submits_completed_widgets_before_returning(
    browser, monkeypatch
):
    handle, page = browser
    monkeypatch.setattr(captcha, "_is_captcha_page_dom", lambda page: True)
    solver = Mock()
    solver.ready_to_submit.return_value = True
    monkeypatch.setattr(captcha, "_ChallengeSolver", lambda **_: solver)

    def submit(page):
        page.url = PLAYER
        return True

    monkeypatch.setattr(captcha, "_click_submit_button", submit)
    assert captcha.solve_captcha(SOURCE) == PLAYER
    solver.ready_to_submit.assert_called_once_with(page)
    handle.close.assert_called_once()


def test_solve_captcha_page_returns_the_html_the_browser_loaded(browser, monkeypatch):
    handle, page = browser
    page.url = "https://voe.sx/e/example"
    checks = iter([True, False, False])
    monkeypatch.setattr(captcha, "_is_captcha_page_dom", lambda page: next(checks))
    # The first read hits a navigation and is retried on the next pass.
    page.content.side_effect = [Error("page is navigating"), "<html>player</html>"]

    assert captcha.solve_captcha_page(page.url) == "<html>player</html>"
    assert page.content.call_count == 2
    handle.close.assert_called_once()


@pytest.mark.parametrize("player_location", ["tab", "frame"])
def test_solve_captcha_page_waits_for_the_main_document(
    browser, monkeypatch, player_location
):
    handle, page = browser
    page.url = "https://voe.sx/e/example"
    player = Mock(url="https://vidmoly.net/e/example", frames=[], child_frames=[])
    player.evaluate.return_value = []
    if player_location == "tab":
        handle.context.pages.append(player)
    else:
        page.frames = [player]
    blocked = True
    wait = page.wait_for_timeout.side_effect

    def finish_verification(milliseconds):
        nonlocal blocked
        blocked = False
        wait(milliseconds)

    page.wait_for_timeout.side_effect = finish_verification
    page.content.side_effect = lambda: (
        "<title>DDoS-Guard</title>" if blocked else "<html>player</html>"
    )
    monkeypatch.setattr(captcha, "_is_captcha_page_dom", lambda _: blocked)

    assert captcha.solve_captcha_page(page.url) == "<html>player</html>"
    page.content.assert_called_once_with()
    handle.close.assert_called_once()
