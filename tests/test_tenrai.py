from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from niquests.exceptions import Timeout

from aniworld import AniworldEpisode, AniworldSeries, aniskip
from aniworld.aniskip import get_all_seasons_by_query, tenrai


def anime(mal_id, title="Example", *, kind="TV", **relations):
    return {
        "mal_id": mal_id,
        "title": title,
        "type": kind,
        "relations": [
            {
                "relation": relation.capitalize(),
                "entry": [{"mal_id": related_id, "type": "anime"}],
            }
            for relation, related_id in relations.items()
        ],
    }


def response(data=None, *, status=200, headers=None, **extra):
    return SimpleNamespace(
        status_code=status,
        headers=headers or {},
        raise_for_status=Mock(),
        json=lambda: {"data": data, **extra},
    )


@pytest.fixture(autouse=True)
def reset_lookup(monkeypatch):
    monkeypatch.setattr(tenrai, "_request_times", deque())
    monkeypatch.setattr(tenrai, "_retry_after_until", 0.0)
    cache_clear = tenrai._lookup_seasons.cache_clear
    cache_clear()
    yield
    cache_clear()


def test_tenrai_follows_prequels_and_specials_and_caches_season_order(monkeypatch):
    first = anime(400, "Example", sequel=300)
    special = anime(300, kind="OVA", prequel=400, sequel=100)
    second = anime(100, "Example 2", prequel=300, sequel=200)
    third = anime(200, "Example 3", prequel=100)
    unrelated = anime(999, "Unrelated")
    get = Mock(
        side_effect=[
            response([unrelated, second, first, third]),
            response(second, included=[unrelated, first, third]),
            response(special),
        ]
    )
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)

    # AniWorld's title can match a later season more closely than the first season.
    ids = get_all_seasons_by_query("Example 2")
    assert ids == [400, 100, 200]
    ids.clear()
    assert get_all_seasons_by_query("Example 2") == [400, 100, 200]
    assert [call.args[0] for call in get.call_args_list] == [
        tenrai.TENRAI_ANIME_URL,
        f"{tenrai.TENRAI_ANIME_URL}/100/full",
        f"{tenrai.TENRAI_ANIME_URL}/300/full",
    ]
    assert get.call_args_list[1].kwargs["params"] == {"ids": "999,400,200"}


def test_tenrai_matches_a_remake_by_release_year(monkeypatch):
    original = anime(100) | {"year": 1999}
    remake = anime(200) | {"year": 2011}
    get = Mock(
        side_effect=[
            response([remake, original]),
            response(original, included=[remake]),
            response([remake, original]),
            response(remake, included=[original]),
        ]
    )
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)

    assert get_all_seasons_by_query("Example (1999)") == [100]
    assert get.call_args_list[0].kwargs["params"]["q"] == "Example"
    assert get_all_seasons_by_query("Example", start_year=2011) == [200]


def test_tenrai_prefers_the_episodic_version_on_a_movie_tv_branch(monkeypatch):
    first = anime(100) | {
        "relations": [
            {
                "relation": "Sequel",
                "entry": [
                    {"mal_id": 200, "type": "anime", "media_type": "Movie"},
                    {"mal_id": 300, "type": "anime", "media_type": "TV"},
                ],
            }
        ]
    }
    second = anime(300, sequel=400)
    third = anime(400)
    get = Mock(
        side_effect=[
            response([first, second, third]),
            response(first, included=[second, third]),
        ]
    )
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)

    assert get_all_seasons_by_query("Example") == [100, 300, 400]


@pytest.mark.parametrize(
    ("title", "mal_count", "expected"),
    [
        ("Title [Episode 063]", 148, 63),
        ("Title [Episode 063]", None, 63),
        ("Title", None, None),
        ("Title [Episode 149]", 148, None),
    ],
)
def test_aniskip_uses_an_explicit_absolute_number_for_a_continuous_entry(
    monkeypatch, title, mal_count, expected
):
    series = SimpleNamespace(
        mal_id=[11061], _mal_continuous_entry=tenrai.AnimeEntry(11061, "TV", mal_count)
    )
    episode = AniworldEpisode(
        "https://aniworld.to/anime/example/staffel-2/episode-1",
        series=series,
        season=SimpleNamespace(season_number=2),
        title_en=title,
    )
    fetch = Mock(return_value={"found": True})
    monkeypatch.setattr(aniskip, "get_skip_times", fetch)

    if expected is None:
        assert episode.skip_times is None
        fetch.assert_not_called()
    else:
        assert episode.skip_times == {"found": True}
        fetch.assert_called_once_with(11061, expected)


def test_tenrai_honors_retry_after_without_waiting_on_playback(monkeypatch):
    current_time = [100.0]
    sleep = Mock()
    monkeypatch.setattr(
        tenrai, "time", SimpleNamespace(monotonic=lambda: current_time[0], sleep=sleep)
    )
    entry = anime(123)
    get = Mock(
        side_effect=[
            response(status=429, headers={"Retry-After": "15"}),
            response([entry]),
            response(entry),
        ]
    )
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)

    assert get_all_seasons_by_query("Example") == []
    current_time[0] = 114.0
    assert get_all_seasons_by_query("Another anime") == []
    assert get.call_count == 1
    current_time[0] = 115.0
    assert get_all_seasons_by_query("Example") == [123]
    assert get.call_count == 3
    sleep.assert_not_called()


@pytest.mark.parametrize("rate_limited_again", [False, True])
def test_tenrai_retries_one_request_during_the_same_lookup(
    monkeypatch, rate_limited_again
):
    current_time = [100.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        current_time[0] += seconds

    monkeypatch.setattr(
        tenrai, "time", SimpleNamespace(monotonic=lambda: current_time[0], sleep=sleep)
    )
    first = anime(123, sequel=456)
    second = anime(456, prequel=123)
    rate_limit = response(status=429, headers={"Retry-After": "1"})
    get = Mock(
        side_effect=[
            response([first]),
            rate_limit,
            response(first),
            rate_limit if rate_limited_again else response(second),
        ]
    )
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)

    assert get_all_seasons_by_query("Example") == (
        [] if rate_limited_again else [123, 456]
    )
    assert sleeps == [1.0]
    assert [call.args[0] for call in get.call_args_list] == [
        tenrai.TENRAI_ANIME_URL,
        f"{tenrai.TENRAI_ANIME_URL}/123/full",
        f"{tenrai.TENRAI_ANIME_URL}/123/full",
        f"{tenrai.TENRAI_ANIME_URL}/456/full",
    ]


def test_tenrai_does_not_cache_partial_results_after_a_timeout(monkeypatch):
    first = anime(123, sequel=456)
    second = anime(456, prequel=123)
    get = Mock(
        side_effect=[
            response([first]),
            response(first),
            Timeout("connection timed out"),
            response([first, second]),
            response(first, included=[second]),
        ]
    )
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)
    monkeypatch.setattr(tenrai, "REQUESTS_PER_SECOND", 5)

    assert get_all_seasons_by_query("Example") == []
    assert get_all_seasons_by_query("Example") == [123, 456]


def test_tenrai_paces_only_requests_over_the_burst_limit(monkeypatch):
    current_time = [100.0]

    def sleep(seconds):
        sleeps.append(seconds)
        current_time[0] += seconds

    sleeps = []
    monkeypatch.setattr(
        tenrai, "time", SimpleNamespace(monotonic=lambda: current_time[0], sleep=sleep)
    )
    get = Mock(return_value=response(anime(123)))
    monkeypatch.setattr(tenrai.GLOBAL_SESSION, "get", get)

    for _ in range(tenrai.REQUESTS_PER_SECOND):
        tenrai._get("/123/full", 105.0)
    assert sleeps == []
    tenrai._get("/123/full", 105.0)
    assert sleeps == [1.0]


@pytest.mark.parametrize(
    ("parts", "listed_count", "episode_number", "expected"),
    [
        ("split", 11, 6, (200, 6)),
        ("split", 11, 7, (300, 1)),
        ("split", 11, 11, (350, 1)),
        ("split", 10, 7, (300, 1)),
        ("split", 9, 7, None),
        ("special", 7, 6, (200, 6)),
        ("special", 7, 7, (350, 1)),
        ("special", 8, 7, None),
        ("tv_only", 7, 7, (200, 7)),
    ],
)
def test_aniskip_maps_a_combined_aniworld_season(
    monkeypatch, parts, listed_count, episode_number, expected
):
    franchise = [
        tenrai.AnimeEntry(100, "TV", 12),
        tenrai.AnimeEntry(150, "OVA", 1),
        tenrai.AnimeEntry(200, "TV", 6),
    ]
    if parts == "split":
        franchise.append(tenrai.AnimeEntry(300, "TV", 4))
    if parts != "tv_only":
        franchise.append(tenrai.AnimeEntry(350, "TV Special", 1))
    monkeypatch.setattr(tenrai, "_lookup_seasons", lambda query, start_year: franchise)
    seasons = [
        SimpleNamespace(are_movies=False, season_number=1, episode_count=12),
        SimpleNamespace(are_movies=False, season_number=2, episode_count=listed_count),
    ]
    monkeypatch.setattr(AniworldSeries, "title", "Example")
    monkeypatch.setattr(AniworldSeries, "release_year", None)
    monkeypatch.setattr(AniworldSeries, "seasons", seasons)
    monkeypatch.setattr(AniworldSeries, "has_movies", False)
    base = "https://aniworld.to/anime/example"
    episode = AniworldEpisode(
        f"{base}/staffel-2/episode-{episode_number}",
        series=AniworldSeries(base),
        season=seasons[1],
    )
    fetch = Mock(return_value={"found": True})
    monkeypatch.setattr(aniskip, "get_skip_times", fetch)

    if expected is None:
        assert episode.skip_times is None
        fetch.assert_not_called()
    else:
        assert episode.skip_times == {"found": True}
        fetch.assert_called_once_with(*expected)
