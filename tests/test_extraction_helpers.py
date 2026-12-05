"""Regressions for the parsing and stream resolution shared by site backends."""

import base64
import json
from html import escape
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from aniworld.config import Audio, Subtitles
from aniworld.extractors import provider_functions
from aniworld.extractors.common import (
    decode_base64url,
    extract_video_metadata,
    unpack_js,
)
from aniworld.extractors.provider import doodstream, filemoon
from aniworld.models import (
    AniworldEpisode,
    BurningSeriesEpisode,
    FilmoEpisode,
    FilmPalastEpisode,
    KinoxEpisode,
    MegaKinoEpisode,
    MoflixEpisode,
    SerienstreamEpisode,
)
from aniworld.models.common.extraction import resolve_stream_url
from aniworld.models.hentaihaven import HentaiHavenEpisode


@pytest.mark.parametrize(
    ("model", "url"),
    [
        (KinoxEpisode, "https://kinox.to/Stream/Example.html"),
        (BurningSeriesEpisode, "https://bs.to/serie/example/1/1-example/de"),
    ],
)
def test_dubbed_provider_links_keep_language_and_case_fallbacks(
    monkeypatch, model, url
):
    providers = {
        (Audio.GERMAN, Subtitles.NONE): {"VOE": "/german"},
        (Audio.ENGLISH, Subtitles.NONE): {"VOE": "/english"},
    }
    monkeypatch.setattr(model, "provider_data", property(lambda _: providers))
    episode = model(url, selected_language="German Dub", selected_provider="VOE")

    assert episode.available_providers() == ("VOE",)
    assert episode.redirect_url == "/german"
    assert episode.provider_link(provider="voe") == "/german"
    assert episode.provider_link(provider="unknown") is None

    episode.selected_language = "English Dub"
    assert episode.redirect_url == "/english"
    del providers[Audio.ENGLISH, Subtitles.NONE]
    assert episode.provider_link() == "/german"


@pytest.mark.parametrize(
    ("model", "url"),
    [
        (AniworldEpisode, "https://aniworld.to/anime/example/staffel-1/episode-1"),
        (
            SerienstreamEpisode,
            "https://serienstream.to/serie/example/staffel-1/episode-1",
        ),
        (FilmPalastEpisode, "https://filmpalast.to/stream/example"),
        (MegaKinoEpisode, "https://megakino.example/films/123-example.html"),
    ],
)
def test_redirect_lookup_retries_missing_links_and_caches_each_selection(
    monkeypatch, model, url
):
    episode = model(url, selected_language="German Dub", selected_provider="VOE")
    lookup = Mock(return_value=None)
    monkeypatch.setattr(episode, "provider_link", lookup)

    with pytest.raises(ValueError) as exc:
        _ = episode.redirect_url
    assert str(exc.value) == (
        "Language 'German Dub' with provider 'VOE' is not available for "
        f"episode: {episode.url}"
    )

    lookup.return_value = "https://host.example/first"
    assert episode.redirect_url == episode.redirect_url == lookup.return_value
    assert lookup.call_count == 2
    lookup.assert_called_with("German Dub", "VOE")

    episode.selected_provider = "Vidmoly"
    lookup.return_value = "https://host.example/second"
    assert episode.redirect_url == lookup.return_value
    lookup.assert_called_with("German Dub", "Vidmoly")

    episode.selected_language = "English Dub"
    lookup.return_value = "https://host.example/third"
    assert episode.redirect_url == lookup.return_value
    lookup.assert_called_with(episode.selected_language, "Vidmoly")


@pytest.mark.parametrize(
    "model",
    [
        AniworldEpisode,
        BurningSeriesEpisode,
        FilmoEpisode,
        FilmPalastEpisode,
        KinoxEpisode,
        MegaKinoEpisode,
        MoflixEpisode,
        SerienstreamEpisode,
    ],
)
def test_models_resolve_through_the_registered_extractor(monkeypatch, model):
    calls = []

    def extract(url):
        calls.append(url)
        return "https://media.example/video.m3u8"

    monkeypatch.setitem(provider_functions, "get_direct_link_from_test", extract)
    monkeypatch.setattr(model, "selected_provider", property(lambda self: "Test"))
    monkeypatch.setattr(
        model, "provider_url", property(lambda self: "https://host.example/embed")
    )
    episode = object.__new__(model)
    assert episode.stream_url == "https://media.example/video.m3u8"
    assert calls == ["https://host.example/embed"]


def test_missing_extractor_does_not_fetch_the_provider_page():
    class Episode:
        selected_provider = "Missing"

        @property
        def provider_url(self):
            pytest.fail("An unsupported provider must not fetch a page")

    with pytest.raises(ValueError, match="provider 'Missing' is not yet implemented"):
        resolve_stream_url(Episode())


@pytest.mark.parametrize("result", [None, "", {}, 42])
def test_empty_or_invalid_extractor_result_is_rejected(monkeypatch, result):
    monkeypatch.setitem(
        provider_functions, "get_direct_link_from_test", lambda url: result
    )
    episode = SimpleNamespace(
        selected_provider="Test", provider_url="https://host.example/embed"
    )
    with pytest.raises(ValueError, match="Provider Test returned no stream URL"):
        resolve_stream_url(episode)


def test_extractor_key_error_is_not_misreported_as_a_missing_provider(monkeypatch):
    def extract(url):
        raise KeyError("sources")

    monkeypatch.setitem(provider_functions, "get_direct_link_from_test", extract)
    episode = SimpleNamespace(
        selected_provider="Test", provider_url="https://host.example/embed"
    )
    with pytest.raises(KeyError, match="sources"):
        resolve_stream_url(episode)


def test_redirect_failure_preserves_its_original_error(monkeypatch):
    called = []
    monkeypatch.setitem(
        provider_functions, "get_direct_link_from_test", lambda url: called.append(url)
    )

    class Episode:
        selected_provider = "Test"

        @property
        def provider_url(self):
            raise ValueError("Failed to resolve provider URL")

    with pytest.raises(ValueError, match="Failed to resolve provider URL"):
        resolve_stream_url(Episode())
    assert called == []


@pytest.mark.parametrize("structure", ["object", "array", "graph", "nested_graph"])
def test_video_metadata_skips_bad_scripts_and_handles_json_ld_shapes(structure):
    video = {
        "@type": "VideoObject",
        "name": "Example & Friends",
        "uploadDate": "2023-09-22",
    }
    if structure == "object":
        data = video
    elif structure == "array":
        data = [{"@type": "WebSite"}, video]
    elif structure == "graph":
        data = {"@graph": [{"@type": "WebSite"}, video]}
    else:
        data = [{"@graph": [video]}]
    html = '<script type="application/ld+json">broken JSON</script>'
    html += (
        '<SCRIPT TYPE="application/ld+json">' + escape(json.dumps(data)) + "</SCRIPT>"
    )
    assert extract_video_metadata(html) == video


@pytest.mark.parametrize(
    "html",
    [
        "",
        '<script type="application/json">{"@type":"VideoObject"}</script>',
        '<script type="application/ld+json">null</script>',
        '<script type="application/ld+json">{"@type":"WebSite"}</script>',
    ],
)
def test_absent_video_metadata_is_an_empty_mapping(html):
    assert extract_video_metadata(html) == {}


def test_haven_release_date_uses_video_metadata_in_a_graph(monkeypatch):
    html = (
        '<script type="application/ld+json">'
        + json.dumps(
            {
                "@graph": [
                    {"@type": "WebPage", "datePublished": "2020-01-01"},
                    {"@type": "VideoObject", "uploadDate": "2023-09-22"},
                ]
            }
        )
        + "</script>"
    )
    monkeypatch.setattr(HentaiHavenEpisode, "_html", property(lambda self: html))
    episode = HentaiHavenEpisode("https://hentaihaven.xxx/watch/example/episode-1/")
    assert episode.release_date == "2023-09-22"


@pytest.mark.parametrize("plain", [b"", b"f", b"fo", b"foo", b"\xfb\xff"])
@pytest.mark.parametrize("as_bytes", [False, True])
@pytest.mark.parametrize("padded", [False, True])
def test_base64url_handles_padding_and_url_safe_characters(plain, as_bytes, padded):
    encoded = base64.urlsafe_b64encode(plain)
    if not padded:
        encoded = encoded.rstrip(b"=")
    if not as_bytes:
        encoded = encoded.decode("ascii")
    assert decode_base64url(encoded) == plain


def test_filemoon_decrypts_unpadded_byse_playback_data():
    key = bytes(range(32))
    iv = bytes(range(12))
    payload = {
        "sources": [
            {"url": "https://media.example/720.m3u8", "height": 720},
            {"url": "https://media.example/1080.m3u8", "height": 1080},
        ]
    }
    ciphertext = AESGCM(key).encrypt(iv, json.dumps(payload).encode(), None)

    def encode(value):
        return base64.urlsafe_b64encode(value).decode().rstrip("=")

    playback = {
        "key_parts": [encode(key[:16]), encode(key[16:])],
        "iv": encode(iv),
        "payload": encode(ciphertext),
    }
    decrypted = filemoon._decrypt_playback_data(playback)
    assert decrypted == payload
    assert (
        filemoon._extract_best_source_url(decrypted)
        == "https://media.example/1080.m3u8"
    )


def _encode(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _byse_playback(version, *, part_count=30):
    """Byse API shape: 24-byte decoys plus the two real key halves."""
    key = bytes(range(32))
    iv = bytes(range(12))
    payload = {"sources": [{"url": "https://media.example/1080.m3u8", "height": 1080}]}
    parts = [_encode(bytes([index]) * 24) for index in range(part_count)]
    parts[version - 1] = _encode(key[:16])
    parts[part_count - version] = _encode(key[16:])
    playback = {
        "key_parts": parts,
        "version": version,
        "iv": _encode(iv),
        "payload": _encode(AESGCM(key).encrypt(iv, json.dumps(payload).encode(), None)),
    }
    return playback, payload


@pytest.mark.parametrize("version", [1, 4, 15, 16, 18, 20, 30])
def test_filemoon_key_halves_follow_the_playback_version(version):
    playback, payload = _byse_playback(version)
    assert filemoon._decrypt_playback_data(playback) == payload


def test_filemoon_falls_back_to_either_half_order_without_a_version():
    playback, payload = _byse_playback(20)
    del playback["version"]
    assert filemoon._decrypt_playback_data(playback) == payload


def test_filemoon_tries_the_second_payload_after_a_failed_first_one():
    playback, payload = _byse_playback(16)
    playback["iv2"], playback["payload2"] = playback["iv"], playback["payload"]
    playback["payload"] = _encode(b"\0" * 64)
    assert filemoon._decrypt_playback_data(playback) == payload


def test_doodstream_requests_verify_tls_and_time_out(monkeypatch):
    calls = []
    embed = "$.get('/pass_md5/abc', function(){}); token=tok123"

    def fake_get(url, **kwargs):
        calls.append(kwargs)
        text = embed if "/e/" in url else "https://cdn.example/video"
        return SimpleNamespace(text=text, url=url, raise_for_status=lambda: None)

    monkeypatch.setattr(doodstream.requests, "get", fake_get)

    link = doodstream.get_direct_link_from_doodstream("https://dood.li/e/x")

    assert link.startswith("https://cdn.example/video")
    assert "token=tok123" in link
    assert len(calls) == 2
    for kwargs in calls:
        assert kwargs["impersonate"] == "chrome"
        assert kwargs.get("verify", True) is True
        assert kwargs["timeout"]
        assert kwargs["curl_options"][doodstream.CurlOpt.PROTOCOLS_STR] == "https"
        assert kwargs["curl_options"][doodstream.CurlOpt.REDIR_PROTOCOLS_STR] == "https"


@pytest.mark.parametrize(
    "radix,token,index",
    [(2, "10", 2), (10, "10", 10), (36, "z", 35), (62, "A", 36), (62, "Z", 61)],
)
def test_packed_player_tokens_are_decoded_in_the_declared_radix(radix, token, index):
    keywords = [""] * 62
    keywords[index] = "video"
    assert unpack_js(token, radix, keywords) == "video"


def test_packed_player_preserves_unknown_or_empty_tokens():
    assert unpack_js("0 1 2 A _ café", 36, ["video", ""]) == "video 1 2 A _ café"


def test_filemoon_legacy_packed_player_uses_the_shared_unpacker():
    html = """eval(function(p,a,c,k,e,d){return p;}('0:[{1:"2"}]',36,3,'sources|file|https://media.example/video.m3u8'.split('|')))"""
    assert filemoon._try_extract_from_html(html) == "https://media.example/video.m3u8"


def test_vidoza_and_megakino_raise_when_no_stream_is_found(monkeypatch):
    from aniworld.extractors.provider import megakino, vidoza

    page = SimpleNamespace(text="<html></html>", raise_for_status=lambda: None)
    monkeypatch.setattr(vidoza.GLOBAL_SESSION, "get", lambda *a, **k: page)
    monkeypatch.setattr(megakino, "_fetch_megakino_player_page", lambda *a, **k: "")
    with pytest.raises(ValueError):
        vidoza.get_direct_link_from_vidoza("https://videzz.net/embed-x.html")
    with pytest.raises(ValueError):
        megakino.get_direct_link_from_megakino("https://megakino.example/x")


def test_voe_shift_letters_matches_the_hand_written_rot13():
    import random

    from aniworld.extractors.provider import voe

    def old_shift_letters(input_str):
        result = []
        for c in input_str:
            code = ord(c)
            if 65 <= code <= 90:
                code = (code - 65 + 13) % 26 + 65
            elif 97 <= code <= 122:
                code = (code - 97 + 13) % 26 + 97
            result.append(chr(code))
        return "".join(result)

    rng = random.Random(0)
    samples = ["", "".join(map(chr, range(0x3000)))]
    samples += [
        "".join(chr(rng.randrange(0x110000)) for _ in range(rng.randrange(64)))
        for _ in range(500)
    ]
    for sample in samples:
        assert voe.shift_letters(sample) == old_shift_letters(sample)


@pytest.mark.parametrize(
    "slug,title,english",
    [
        ("example", "Example (English)", True),
        ("bastille-day-englisch", "Bastille Day *ENGLISCH*", True),
        ("example-english", "Example", True),
        ("johnny-english", "Johnny English", False),
        (
            "johnny-english-man-lebt-nur-dreimal",
            "Johnny English - Man lebt nur dreimal",
            False,
        ),
    ],
)
def test_filmpalast_language_does_not_depend_on_title_access_order(
    slug, title, english
):
    movie = FilmPalastEpisode(f"https://filmpalast.to/stream/{slug}")
    movie._FilmPalastEpisode__html = f'<em itemprop="name">{title}</em>'
    assert movie._is_english is english
    assert movie.title_de == title
    assert movie._is_english is english


def test_filmpalast_challenge_page_is_not_parsed(monkeypatch):
    from aniworld.models.common import http

    page = SimpleNamespace(
        text="Just a moment...", status_code=200, raise_for_status=lambda: None
    )
    monkeypatch.setattr(http.GLOBAL_SESSION, "get", lambda *a, **k: page)
    movie = FilmPalastEpisode("https://filmpalast.to/stream/example")
    with pytest.raises(http.CaptchaRequired):
        _ = movie.title_de
