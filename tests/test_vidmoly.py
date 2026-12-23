"""Vidmoly embed extraction."""

from types import SimpleNamespace

from aniworld.extractors.provider import vidmoly

EMBED_HTML = """
<script>
player.setup({sources: [{file: "https://cdn.example/hls/master.m3u8?t=1"}]});
</script>
"""


def test_embed_is_requested_without_brotli(monkeypatch):
    seen = []

    def get(url, **kwargs):
        seen.append(kwargs)
        return SimpleNamespace(text=EMBED_HTML, raise_for_status=lambda: None)

    monkeypatch.setattr(vidmoly.GLOBAL_SESSION, "get", get)

    link = vidmoly.get_direct_link_from_vidmoly("https://vidmoly.biz/embed-x.html")

    assert link == "https://cdn.example/hls/master.m3u8?t=1"
    assert "br" not in seen[0]["headers"]["Accept-Encoding"]
