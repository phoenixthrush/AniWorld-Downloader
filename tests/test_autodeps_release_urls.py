"""Windows release lookups fetch only the asset that is used."""

from unittest.mock import Mock

import pytest

from aniworld import autodeps
from aniworld.common import common


@pytest.mark.parametrize("release,endpoint", [("latest", "latest"), ("v1", "tags/v1")])
def test_github_assets_use_one_release_request(monkeypatch, release, endpoint):
    url = "https://github.com/org/repo/releases/download/v1/build.ZIP"
    response = Mock()
    response.json.return_value = {
        "tag_name": "v1",
        "assets": [
            {"browser_download_url": url},
            {"browser_download_url": url + ".sha256"},
        ],
    }
    get = Mock(return_value=response)
    monkeypatch.setattr(common.GLOBAL_SESSION, "get", get)

    assert common.fetch_github_asset_urls("org/repo", r"\.zip$", release) == [url]
    get.assert_called_once_with(
        f"https://api.github.com/repos/org/repo/releases/{endpoint}"
    )


@pytest.mark.parametrize(
    "metadata", [{}, {"assets": None}, {"assets": {}}, {"assets": [{}]}]
)
def test_incomplete_latest_assets_use_the_tagged_release(monkeypatch, metadata):
    url = "https://github.com/org/repo/releases/download/v1/build.zip"
    latest, tagged = Mock(), Mock()
    latest.json.return_value = {"tag_name": "v1", **metadata}
    tagged.json.return_value = {"assets": [{"browser_download_url": url}]}
    get = Mock(side_effect=[latest, tagged])
    monkeypatch.setattr(common.GLOBAL_SESSION, "get", get)

    assert common.fetch_github_asset_urls("org/repo", r"\.zip$") == [url]
    get.assert_called_with("https://api.github.com/repos/org/repo/releases/tags/v1")


def test_empty_github_asset_list_needs_no_second_lookup(monkeypatch):
    response = Mock()
    response.json.return_value = {"tag_name": "v1", "assets": []}
    get = Mock(return_value=response)
    monkeypatch.setattr(common.GLOBAL_SESSION, "get", get)
    assert common.fetch_github_asset_urls("org/repo", r"\.zip$") == []
    get.assert_called_once()


def test_missing_github_tag_preserves_public_result(monkeypatch):
    response = Mock()
    response.json.return_value = {}
    get = Mock(return_value=response)
    monkeypatch.setattr(common.GLOBAL_SESSION, "get", get)
    assert common.get_latest_github_release("org/repo") is None
    get.assert_called_once()


def test_latest_github_assets_fall_back_to_html(monkeypatch):
    root = "https://github.com/org/repo/releases"
    link = "/org/repo/releases/download/v1/build.zip"
    pages = {
        f"{root}/latest": Mock(url=f"{root}/tag/v1"),
        f"{root}/expanded_assets/v1": Mock(text=f'<a href="{link}">build</a>'),
    }

    def get(url, **kwargs):
        if url.startswith("https://api.github.com/"):
            raise OSError("API unavailable")
        return pages[url]

    monkeypatch.setattr(common.GLOBAL_SESSION, "get", get)
    assert common.fetch_github_asset_urls("org/repo", r"\.zip$") == [
        f"https://github.com{link}"
    ]


def test_both_mpv_builds_share_one_release_lookup(monkeypatch):
    base = "https://example.com/mpv-x86_64-"
    v3 = base + "v3-20260101-git-abc.7z"
    standard = base + "20260101-git-abc.7z"
    response = Mock()
    response.json.return_value = {
        "tag_name": "v1",
        "assets": [{"browser_download_url": url} for url in (standard, v3)],
    }
    get = Mock(return_value=response)
    monkeypatch.setattr(common.GLOBAL_SESSION, "get", get)
    assert autodeps.get_mpv_release_urls() == {"v3": [v3], "non_v3": [standard]}
    get.assert_called_once()


@pytest.mark.parametrize("v3", [False, True])
def test_mpv_url_fetches_only_requested_build(monkeypatch, v3):
    fetch = Mock(return_value=["https://example.com/mpv.7z"])
    monkeypatch.setattr(autodeps, "fetch_github_asset_urls", fetch)

    assert autodeps.get_mpv_windows_url(v3=v3) == "https://example.com/mpv.7z"
    key = "v3" if v3 else "non_v3"
    fetch.assert_called_once_with(autodeps.MPV_REPO, autodeps.MPV_PATTERNS[key])


def test_mpv_url_is_none_without_match(monkeypatch):
    monkeypatch.setattr(autodeps, "fetch_github_asset_urls", Mock(return_value=[]))
    assert autodeps.get_mpv_windows_url() is None


@pytest.mark.parametrize(
    "name,resolver",
    [
        ("mpv", "get_mpv_windows_url"),
        ("syncplay", "get_syncplay_windows_url"),
        ("ffmpeg", "get_ffmpeg_windows_url"),
    ],
)
@pytest.mark.parametrize("platform", ["Windows", "Linux"])
def test_resolve_download_url(monkeypatch, tmp_path, name, resolver, platform):
    monkeypatch.setattr(autodeps, "PLATFORM", platform)
    monkeypatch.setattr(autodeps, resolver, lambda: f"https://example.com/{name}")
    manager = autodeps.DependencyManager(install_folder=tmp_path)
    dep_info = {}

    url = manager._resolve_download_url(name, dep_info)

    expected = f"https://example.com/{name}" if platform == "Windows" else None
    assert url == expected
    assert dep_info.get("url") == expected


def test_resolve_download_url_keeps_known_url(monkeypatch, tmp_path):
    monkeypatch.setattr(autodeps, "PLATFORM", "Windows")
    monkeypatch.setattr(
        autodeps, "get_mpv_windows_url", lambda: pytest.fail("unexpected lookup")
    )
    manager = autodeps.DependencyManager(install_folder=tmp_path)

    url = manager._resolve_download_url("mpv", {"url": "https://example.com/a.7z"})

    assert url == "https://example.com/a.7z"
