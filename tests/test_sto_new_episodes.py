"""serienstream.to newest-episodes feed parser (AutoSync)."""

from pathlib import Path

import pytest

from aniworld import search

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def _by_url(episodes):
    return {episode["url"]: episode for episode in episodes}


DEVILS_CREST = "https://serienstream.to/serie/devils-crest/staffel-1/episode-8"
JUWEL = "https://serienstream.to/serie/das-heilige-juwel/staffel-1/episode-4"
DSCHUNGELBUCH = "https://serienstream.to/serie/das-dschungelbuch/staffel-0/episode-1"


@pytest.fixture
def sto_new_episodes_page(monkeypatch):
    from aniworld.models.s_to import http

    class Response:
        text = fixture("sto_new_episodes.html")

    monkeypatch.setattr(http, "sto_get", lambda *a, **k: Response())


def test_the_sto_feed_is_parsed(sto_new_episodes_page):
    episodes = _by_url(search.fetch_new_sto_episodes())
    assert set(episodes) == {DEVILS_CREST, JUWEL, DSCHUNGELBUCH}
    assert episodes[DEVILS_CREST]["title"] == "Devils' Crest"
    assert episodes[DEVILS_CREST]["date"] == "18.12.2026 13:11"


def test_sto_rows_of_one_episode_merge_their_languages(sto_new_episodes_page):
    episodes = _by_url(search.fetch_new_sto_episodes())
    assert episodes[DEVILS_CREST]["languages"] == ["german", "english"]


def test_sto_ger_sub_is_dropped(sto_new_episodes_page):
    """The s.to models cannot download German Sub, so it is never announced."""
    episodes = _by_url(search.fetch_new_sto_episodes())
    assert episodes[JUWEL]["languages"] == ["german"]


def test_an_sto_movie_is_season_zero(sto_new_episodes_page):
    from aniworld.config import SERIENSTREAM_EPISODE_PATTERN

    movie = _by_url(search.fetch_new_sto_episodes())[DSCHUNGELBUCH]
    assert (movie["season"], movie["episode"]) == (0, 1)
    assert SERIENSTREAM_EPISODE_PATTERN.fullmatch(movie["url"])


def test_a_failed_sto_feed_fetch_returns_nothing(monkeypatch):
    from aniworld.models.s_to import http

    def explode(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(http, "sto_get", explode)
    assert search.fetch_new_sto_episodes() is None
