"""Doodstream extraction through its Cloudflare-gated mirrors."""

from types import SimpleNamespace

import pytest

from aniworld.extractors.provider import doodstream

EMBED_HTML = """
<title>Log Horizon S01E02 - DoodStream</title>
<p>video you are looking for is not found.</p>
<script>
$.get('/pass_md5/123-45-abc/xyz', function(data) {
    window.location = data + makePlay() + '?token=t0k3n&expiry=' + Date.now();
});
</script>
"""


@pytest.fixture
def requests_seen(monkeypatch):
    seen = []

    def get(url, **kwargs):
        seen.append((url, kwargs))
        if "/pass_md5/" in url:
            return _response(url, "https://cdn.example/video~")
        return _response("https://playmogo.com/e/abc123", EMBED_HTML)

    monkeypatch.setattr(doodstream.requests, "get", get)
    return seen


def _response(url, text):
    return SimpleNamespace(url=url, text=text, raise_for_status=lambda: None)


def test_pass_md5_is_requested_from_the_mirror_the_embed_redirected_to(
    requests_seen,
):
    doodstream.get_direct_link_from_doodstream("https://do7go.com/e/abc123")

    pass_md5_url, kwargs = requests_seen[1]
    assert pass_md5_url == "https://playmogo.com/pass_md5/123-45-abc/xyz"
    assert kwargs["headers"]["Referer"] == "https://playmogo.com/e/abc123"


@pytest.mark.parametrize(
    "page,message",
    [
        (
            "<title>Video not found | DoodStream</title><p>not found.</p>",
            "deleted",
        ),
        (
            "<title>Log Horizon</title><style>.captcha-player{}</style>",
            "captcha",
        ),
    ],
    ids=["deleted", "captcha"],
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


def test_a_normal_page_with_the_hidden_not_found_text_still_plays(requests_seen):
    """Every embed page carries the not-found text, only the title tells."""
    link = doodstream.get_direct_link_from_doodstream("https://dood.li/e/abc123")
    assert link.startswith("https://cdn.example/video~")
