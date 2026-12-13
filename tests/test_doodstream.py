"""Doodstream extraction through its Cloudflare-gated mirrors."""

from types import SimpleNamespace

import pytest

from aniworld.extractors.provider import doodstream

EMBED_HTML = """
<p>video you are looking for is not found.</p>
<script>
$.get('/pass_md5/123-45-abc/xyz', function(data) {
    window.location = data + makePlay() + '?token=t0k3n&expiry=' + Date.now();
});
</script>
"""


def _response(url, text):
    return SimpleNamespace(url=url, text=text, raise_for_status=lambda: None)


@pytest.mark.parametrize(
    "title",
    ["Log Horizon S01E02 - DoodStream", "Video Not Found: Test Footage"],
    ids=["ordinary-title", "not-found-prefix"],
)
def test_pass_md5_is_requested_from_the_mirror_the_embed_redirected_to(
    monkeypatch, title
):
    seen = []

    def get(url, **kwargs):
        seen.append((url, kwargs))
        if "/pass_md5/" in url:
            return _response(url, "https://cdn.example/video~")
        return _response(
            "https://playmogo.com/e/abc123", f"<title>{title}</title>{EMBED_HTML}"
        )

    monkeypatch.setattr(doodstream.requests, "get", get)
    link = doodstream.get_direct_link_from_doodstream("https://do7go.com/e/abc123")

    assert link.startswith("https://cdn.example/video~")
    pass_md5_url, kwargs = seen[1]
    assert pass_md5_url == "https://playmogo.com/pass_md5/123-45-abc/xyz"
    assert kwargs["headers"]["Referer"] == "https://playmogo.com/e/abc123"


@pytest.mark.parametrize("stalls", [2, 3], ids=["recovers", "gives-up"])
def test_stalled_requests_are_retried(monkeypatch, stalls):
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if len(calls) <= stalls:
            raise doodstream.requests.exceptions.Timeout("curl: (28)")
        return _response(url, "ok")

    monkeypatch.setattr(doodstream.requests, "get", get)
    url = "https://playmogo.com/e/abc123"
    if stalls < doodstream.REQUEST_ATTEMPTS:
        assert doodstream._doodstream_get(url, {}).text == "ok"
    else:
        with pytest.raises(doodstream.requests.exceptions.Timeout):
            doodstream._doodstream_get(url, {})
    assert calls == [url] * min(stalls + 1, doodstream.REQUEST_ATTEMPTS)


def test_pass_md5_timeout_retries_only_that_request(monkeypatch, caplog):
    embed = "https://playmogo.com/e/abc123"
    player = "https://playmogo.com/pass_md5/123-45-abc/xyz"
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if url == embed:
            return _response(url, EMBED_HTML)
        if calls.count(player) == 1:
            raise doodstream.requests.exceptions.Timeout("curl: (28)")
        return _response(url, "https://cdn.example/video~")

    monkeypatch.setattr(doodstream.requests, "get", get)
    with caplog.at_level("DEBUG", logger=doodstream.__name__):
        link = doodstream.get_direct_link_from_doodstream(embed)
    assert link.startswith("https://cdn.example/video~")
    assert calls == [embed, player, player]
    assert player not in caplog.text


@pytest.mark.parametrize(
    "page,message",
    [
        (
            "<title>Video not found | DoodStream</title><p>not found.</p>",
            "Doodstream video not found",
        ),
        (
            "<title>Log Horizon</title><style>.captcha-player{}</style>",
            "Doodstream requires a CAPTCHA",
        ),
        (
            "<div class='captcha-player'></div><script>const path = '/pass_md5/';</script>",
            "Doodstream requires a CAPTCHA",
        ),
        ("<title>Unexpected embed page</title>", "pass_md5 URL not found"),
    ],
    ids=["missing-video", "captcha", "captcha-with-incidental-link-text", "unknown"],
)
def test_pages_without_a_player_are_named(monkeypatch, page, message):
    seen = []

    def get(url, **kwargs):
        seen.append(url)
        return _response("https://playmogo.com/e/abc123", page)

    monkeypatch.setattr(doodstream.requests, "get", get)
    with pytest.raises(ValueError, match=message):
        doodstream.get_direct_link_from_doodstream("https://dood.li/e/abc123")
    assert len(seen) == 1
