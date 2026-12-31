from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from niquests import Response
from niquests.exceptions import HTTPError

from aniworld.config import GLOBAL_SESSION, STO_ALL_HOSTS, STO_DOMAINS, STO_IP
from aniworld.config import Audio as SharedAudio
from aniworld.config import Subtitles as SharedSubtitles
from aniworld.models.common import http as common_http
from aniworld.models.s_to import episode as sto_episode
from aniworld.models.s_to import http
from aniworld.playwright import captcha


class FakeSession:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        text, status = reply

        def raise_for_status():
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")

        return SimpleNamespace(
            text=text,
            status_code=status,
            url=url,
            raise_for_status=raise_for_status,
        )


@pytest.fixture(autouse=True)
def reset_active_host():
    previous = http._active_idx
    http._active_idx = 0
    yield
    http._active_idx = previous


def test_hoster_challenge_after_player_redirect_keeps_the_hoster_url():
    hoster = "https://playmogo.com/e/sample"
    blocked = SimpleNamespace(
        text="Just a moment...",
        status_code=403,
        url=hoster,
        headers={"cf-mitigated": "challenge"},
        raise_for_status=Mock(side_effect=RuntimeError("HTTP 403")),
    )
    session = Mock(get=Mock(return_value=blocked))

    response = http.sto_get(f"https://{STO_DOMAINS[0]}/r?t=x", session=session)

    assert response.url == hoster
    session.get.assert_called_once()


def test_external_challenge_on_series_page_tries_next_mirror():
    blocked = Response()
    blocked.url = "https://playmogo.com/e/sample"
    blocked.status_code = 403
    blocked.headers["cf-mitigated"] = "challenge"
    page = SimpleNamespace(
        url=f"https://{STO_DOMAINS[1]}/serie/example",
        text="<html>working</html>",
        status_code=200,
        raise_for_status=Mock(),
    )
    session = Mock(get=Mock(side_effect=[blocked, page]))

    assert (
        http.sto_get(f"https://{STO_DOMAINS[0]}/serie/example", session=session) is page
    )
    assert session.get.call_args.args == (page.url,)
    assert http.sto_host() == STO_DOMAINS[1]


@pytest.mark.parametrize(
    "final_host", ["playmogo.com", "www.serienstream.to", "serienstream.cx", STO_IP]
)
def test_saved_login_challenge_checks_final_host(monkeypatch, final_host):
    monkeypatch.setenv("ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN", "test-token")
    redirect = Response()
    redirect.url = "https://serienstream.to/r?t=placeholder"
    redirect.status_code = 302
    redirect.headers["Location"] = "https://myvidplay.com/e/sample"
    account = Mock(get=Mock(return_value=redirect))
    monkeypatch.setattr(
        common_http, "new_http_session", lambda headers: nullcontext(account)
    )
    blocked = Response()
    blocked.url = f"https://{final_host}/e/sample"
    blocked.status_code = 403
    blocked.headers["cf-mitigated"] = "challenge"
    monkeypatch.setattr(GLOBAL_SESSION, "get", Mock(return_value=blocked))

    def resolve():
        return common_http.get_saved_login_player(
            redirect.url, host="serienstream.to", site_hosts=STO_ALL_HOSTS
        )

    if final_host == "playmogo.com":
        assert resolve() is blocked
    else:
        with pytest.raises(HTTPError, match="403"):
            resolve()


def test_empty_response_falls_back_to_next_domain():
    session = FakeSession([(None, 200), ("<html>working</html>", 200)])

    response = http.sto_get(
        "https://serienstream.to/suche?term=haunted+hotel", session=session
    )

    assert response.text == "<html>working</html>"
    assert [call[0] for call in session.calls] == [
        f"https://{STO_DOMAINS[0]}/suche?term=haunted+hotel",
        f"https://{STO_DOMAINS[1]}/suche?term=haunted+hotel",
    ]
    assert http.sto_host() == STO_DOMAINS[1]


@pytest.mark.parametrize(
    ("language", "label", "display", "track"),
    [
        ("German Dub", "Deutsch", "German Dub", "1"),
        ("English Dub", "Englisch", "English Dub", "2"),
        ("German Sub", "Ger-Sub", "German Sub", "3"),
        ((SharedAudio.GERMAN, SharedSubtitles.NONE), "Deutsch", "German Dub", "1"),
        ((SharedAudio.ENGLISH, SharedSubtitles.NONE), "Englisch", "English Dub", "2"),
    ],
)
def test_browser_redirect_on_another_site_mirror_uses_episode_page(
    monkeypatch, language, label, display, track
):
    url = f"https://{STO_DOMAINS[0]}/serie/from/staffel-1/episode-1"
    episode = sto_episode.SerienstreamEpisode(
        url, selected_language=language, selected_provider="VOE"
    )
    episode._SerienstreamEpisode__html = (
        '<button data-play-url="/r?t=placeholder" '
        f'data-provider-name="VOE" data-language-label="{label}"></button>'
    )

    def bridge(url, **kwargs):
        http._active_idx = 1
        return SimpleNamespace(
            url=f"https://{STO_DOMAINS[1]}/r?t=placeholder",
            text="type: 'frameBridge'",
        )

    monkeypatch.setattr(sto_episode, "sto_get", bridge)
    calls = []

    def verified(*args):
        calls.append(args)
        return "https://voe.sx/e/sample"

    monkeypatch.setattr(captcha, "wait_for_player", verified)
    assert episode.provider_url == "https://voe.sx/e/sample"
    assert calls == [
        (
            f"https://{STO_DOMAINS[1]}/serie/from/staffel-1/episode-1",
            "VOE",
            display,
            track,
        )
    ]


@pytest.mark.parametrize(
    ("language", "label"),
    [
        ("German Dub", "Deutsch"),
        ("English Dub", "Englisch"),
        ("German Sub", "Ger-Sub"),
        ((SharedAudio.ENGLISH, SharedSubtitles.NONE), "Englisch"),
    ],
)
def test_modal_fallback_receives_selected_language(monkeypatch, language, label):
    base = f"https://{STO_DOMAINS[0]}"
    url = f"{base}/serie/from/staffel-1/episode-1"
    redirect = f"{base}/r?t=placeholder"
    episode = sto_episode.SerienstreamEpisode(
        url, selected_language=language, selected_provider="VOE"
    )
    episode._SerienstreamEpisode__html = (
        '<button data-play-url="/r?t=placeholder" '
        f'data-provider-name="VOE" data-language-label="{label}"></button>'
    )
    monkeypatch.setattr(
        sto_episode,
        "sto_get",
        Mock(return_value=SimpleNamespace(url=redirect, text="")),
    )
    modal = Mock(return_value="https://voe.sx/e/sample")
    monkeypatch.setattr(captcha, "solve_sto_modal", modal)

    assert episode.provider_url == "https://voe.sx/e/sample"
    modal.assert_called_once_with(url, "VOE", label, redirect_url=redirect)


def test_provider_links_use_attributes_from_the_same_button(monkeypatch):
    base = f"https://{STO_DOMAINS[0]}"
    html = """
        <button data-play-url="/r?t=incomplete"></button>
        <button data-play-url="/r?t=english"
                data-provider-name="VOE" data-language-label="Englisch"></button>
        <button data-language-label='Deutsch' data-provider-name='Doodstream'
                title="German > English" data-play-url='/r?t=german&amp;view=1'></button>
    """
    monkeypatch.setattr(sto_episode, "sto_get", FakeSession([(html, 200)]).get)
    episode = sto_episode.SerienstreamEpisode(f"{base}/serie/from/staffel-1/episode-1")

    assert episode.provider_link("English Dub", "VOE") == f"{base}/r?t=english"
    assert (
        episode.provider_link("German Dub", "Doodstream") == f"{base}/r?t=german&view=1"
    )


def test_listing_keeps_subs_separate_and_skips_unusable_buttons(monkeypatch, client):
    base = f"https://{STO_DOMAINS[0]}"
    url = f"{base}/serie/squid-game/staffel-1/episode-1"
    html = """
        <button data-language-label="Deutsch" data-provider-name="VOE" data-play-url="/r?t=dub"></button>
        <button data-language-label="Ger-Sub" data-provider-name="VOE" data-play-url="/r?t=sub"></button>
        <button data-language-label="Ger-Sub" data-provider-name="Doodstream" data-play-url="/r?t=other"></button>
        <button data-language-label="Ger-Sub" data-provider-name="Provider" data-play-url="/r?t=gone"></button>
        <button data-language-label="Englisch" data-provider-name="Provider" data-play-url="/r?t=gone"></button>
        <button data-language-label="Unknown" data-provider-name="VOE" data-play-url="/r?t=unknown"></button>
    """
    monkeypatch.setattr(sto_episode, "sto_get", FakeSession([(html, 200)] * 2).get)
    episode = sto_episode.SerienstreamEpisode(url, selected_language="German Sub")

    assert episode.available_providers() == ("VOE", "Doodstream")
    assert episode.provider_attempt_order() == ("VOE", "Doodstream")
    assert episode.available_providers("English Dub") == ()
    assert episode.provider_link("German Dub", "VOE") == f"{base}/r?t=dub"
    assert episode.provider_link("Ger-Sub", "VOE") == f"{base}/r?t=sub"
    assert len(episode.provider_data) == 2
    response = client.get("/api/providers", query_string={"url": url})
    assert response.get_json() == {
        "providers": {"German Dub": ["VOE"], "German Sub": ["VOE", "Doodstream"]}
    }


@pytest.mark.parametrize(
    "host, location",
    [
        ("serienstream.to", "https://voe.sx/e/sample"),
        ("serienstream.to", "https://serienstream.cx/login"),
        ("serienstream.cx", "https://voe.sx/e/sample"),
    ],
    ids=["hoster", "login-redirect", "mirror"],
)
def test_saved_serienstream_login_stays_on_the_primary_player_request(
    monkeypatch, host, location
):
    episode_url = f"https://{host}/serie/from/staffel-1/episode-1"
    redirect_url = f"https://{host}/r?t=placeholder"
    hoster_url = "https://voe.sx/e/sample"
    episode = sto_episode.SerienstreamEpisode(
        episode_url, selected_language="German Dub", selected_provider="VOE"
    )
    monkeypatch.setattr(episode, "provider_link", lambda *args: redirect_url)
    monkeypatch.setenv("ANIWORLD_ANIWORLD_REMEMBER_TOKEN", "wrong-site-token")
    monkeypatch.setenv("ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN", "series-token%3D")

    redirect = Response()
    redirect.url = redirect_url
    redirect.status_code = 302
    redirect.headers["Location"] = location
    account_session = Mock()
    account_session.get.return_value = redirect
    new_session = Mock(return_value=nullcontext(account_session))
    monkeypatch.setattr(common_http, "new_http_session", new_session)
    hoster = Response()
    hoster.url = hoster_url
    hoster.status_code = 200
    public_get = Mock(return_value=hoster)
    monkeypatch.setattr(GLOBAL_SESSION, "get", public_get)
    guest_get = Mock(return_value=hoster)
    monkeypatch.setattr(sto_episode, "sto_get", guest_get)

    if host == "serienstream.cx":
        assert episode.provider_url == hoster_url
        guest_get.assert_called_once_with(redirect_url, preferred_host=host)
        new_session.assert_not_called()
        public_get.assert_not_called()
        return

    if location == hoster_url:
        assert episode.provider_url == hoster_url
        public_get.assert_called_once_with(hoster_url, timeout=10)
    else:
        with pytest.raises(
            common_http.CaptchaRequired,
            match="update ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN",
        ):
            _ = episode.provider_url
        public_get.assert_not_called()
    guest_get.assert_not_called()
    account_session.get.assert_called_once_with(
        redirect_url,
        headers={"Cookie": "remember_token=series-token%3D"},
        timeout=15,
        allow_redirects=False,
    )


def test_saved_serienstream_login_tries_primary_even_after_mirror_fallback(monkeypatch):
    primary = f"https://{STO_DOMAINS[0]}"
    episode_url = f"{primary}/serie/from/staffel-1/episode-1"
    player_url = f"{primary}/r?t=primary"
    embed_url = "https://voe.sx/e/sample"
    html = (
        '<button data-play-url="/r?t=primary" '
        'data-provider-name="VOE" data-language-label="Deutsch"></button>'
    )
    http._active_idx = 1
    guest = FakeSession([(html, 200)])
    monkeypatch.setattr(http, "_session", lambda: guest)
    monkeypatch.setenv("ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN", "test-token")
    redirect = Response()
    redirect.url, redirect.status_code = player_url, 302
    redirect.headers["Location"] = embed_url
    signed_in = Mock()
    signed_in.get.return_value = redirect
    monkeypatch.setattr(
        common_http, "new_http_session", lambda _: nullcontext(signed_in)
    )
    embed = Response()
    embed.url, embed.status_code = embed_url, 200
    monkeypatch.setattr(GLOBAL_SESSION, "get", Mock(return_value=embed))

    episode = sto_episode.SerienstreamEpisode(
        episode_url, selected_language="German Dub", selected_provider="VOE"
    )
    assert episode.provider_url == embed_url
    assert [url for url, _ in guest.calls] == [episode_url]
    signed_in.get.assert_called_once_with(
        player_url,
        headers={"Cookie": "remember_token=test-token"},
        timeout=15,
        allow_redirects=False,
    )


def test_serienstream_uses_the_mirror_that_issued_the_player_link(monkeypatch):
    primary = f"https://{STO_DOMAINS[0]}"
    mirror = f"https://{STO_DOMAINS[1]}"
    episode_path = "/serie/from/staffel-1/episode-1"
    embed_url = "https://voe.sx/e/sample"
    html = (
        '<button data-play-url="/r?t=mirror" '
        'data-provider-name="VOE" data-language-label="Deutsch"></button>'
    )
    guest = FakeSession([(None, 503), (None, 503), (html, 200)])
    monkeypatch.setattr(http, "_session", lambda: guest)
    monkeypatch.setenv("ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN", "test-token")
    new_session = Mock()
    monkeypatch.setattr(common_http, "new_http_session", new_session)
    episode = sto_episode.SerienstreamEpisode(
        primary + episode_path, selected_language="German Dub", selected_provider="VOE"
    )
    assert episode._html == html
    http._active_idx = 0
    embed = Response()
    embed.url, embed.status_code = embed_url, 200
    fetch_embed = Mock(return_value=embed)
    monkeypatch.setattr(http, "_session", lambda: SimpleNamespace(get=fetch_embed))

    assert [url for url, _ in guest.calls] == [
        primary + episode_path,
        primary + episode_path,
        mirror + episode_path,
    ]
    assert episode.provider_url == embed_url
    assert fetch_embed.call_args.args == (f"{mirror}/r?t=mirror",)
    new_session.assert_not_called()


def test_invalid_body_rebuilds_the_calling_threads_session(monkeypatch):
    sessions = iter(
        [
            FakeSession([(None, 200)]),
            FakeSession([("<html>working</html>", 200)]),
        ]
    )
    http.reset_sto_session()
    monkeypatch.setattr(http, "_new_session", lambda: next(sessions))

    response = http.sto_get("https://serienstream.to/suche", params={"term": "from"})

    assert response.text == "<html>working</html>"
    assert http.sto_host() == STO_DOMAINS[0]
    http.reset_sto_session()


def test_worker_threads_do_not_share_sessions(monkeypatch):
    created = []
    barrier = Barrier(4)

    def new_session():
        session = object()
        created.append(session)
        return session

    monkeypatch.setattr(http, "_new_session", new_session)

    def get_session(_):
        barrier.wait()
        first = http._session()
        assert http._session() is first
        return first

    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = list(pool.map(get_session, range(4)))

    assert len(created) == 4
    assert len({id(session) for session in sessions}) == 4


def test_existing_thread_session_receives_updated_captcha_headers(monkeypatch):
    fake = SimpleNamespace(headers={}, cookies={}, close=lambda: None)
    http.reset_sto_session()
    monkeypatch.setattr(http, "_new_session", lambda: fake)

    assert http._session() is fake
    monkeypatch.setitem(GLOBAL_SESSION.headers, "User-Agent", "captcha-browser-agent")
    assert http._session() is fake

    assert fake.headers["User-Agent"] == "captcha-browser-agent"
    assert fake.headers["Accept-Encoding"] == "gzip, deflate"
    http.reset_sto_session()


def test_challenge_and_http_error_fall_back_to_raw_ip():
    session = FakeSession(
        [
            ("<title>Just a moment...</title>", 200),
            ("service unavailable", 503),
            ("<html>working</html>", 200),
        ]
    )

    response = http.sto_get("https://serienstream.to/serie/from", session=session)

    assert response.text == "<html>working</html>"
    ip_url, ip_options = session.calls[-1]
    assert ip_url == f"https://{STO_IP}/serie/from"
    assert ip_options["verify"] is False
    assert ip_options["headers"]["Host"] == STO_DOMAINS[0]


def test_all_invalid_responses_raise_descriptive_error():
    session = FakeSession([(None, 200), (None, 200), (None, 200)])

    with pytest.raises(http.SerienstreamResponseError, match="invalid response body"):
        http.sto_get("https://serienstream.to/serie/from", session=session)


def test_response_text_does_not_include_query_in_error():
    response = SimpleNamespace(text=None)

    with pytest.raises(http.SerienstreamResponseError) as error:
        http.response_text(response, "https://serienstream.to/r?signed=secret")

    assert "signed" not in str(error.value)
    assert "secret" not in str(error.value)
