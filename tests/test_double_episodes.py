"""Files that hold more than one episode count for each of them."""

from types import SimpleNamespace

import pytest

from aniworld.models.common import numbering
from aniworld.web.media import episode_files_in_folder, episode_keys


@pytest.mark.parametrize(
    "name, keys",
    [
        ("Show S01E01.mkv", [(1, 1)]),
        ("Show S01E01E02.mkv", [(1, 1), (1, 2)]),
        ("Show S01E01-E02.mkv", [(1, 1), (1, 2)]),
        ("Show S01E01-E03.mkv", [(1, 1), (1, 2), (1, 3)]),
        ("Show S01E01-03.mkv", [(1, 1), (1, 2), (1, 3)]),
        ("Show.S01E01-1080p.mkv", [(1, 1)]),
        ("Show.S01E05-720p.WEB.mkv", [(1, 5)]),
        ("Show S01E05E99.mkv", [(1, 5)]),
        ("Show S01E05-E04.mkv", [(1, 5)]),
        ("Show S02E10-pt1.mkv", [(2, 10)]),
        ("Show S01E01-2019.mkv", [(1, 1)]),
        ("no marker.mkv", []),
    ],
)
def test_episode_keys(name, keys):
    assert episode_keys(name) == keys


def test_a_double_episode_counts_for_both_numbers(tmp_path):
    (tmp_path / "Show S01E01E02.mkv").write_bytes(b"x")
    (tmp_path / "Show S01E03.mkv").write_bytes(b"x")
    found = episode_files_in_folder(tmp_path)
    assert set(found) == {(1, 1), (1, 2), (1, 3)}


def _plain_episodes(season_number, count):
    season = SimpleNamespace(season_number=season_number)
    return [
        SimpleNamespace(
            url=f"https://aniworld.to/anime/stream/show/staffel-{season_number}/episode-{n}",
            episode_number=n,
            season=season,
        )
        for n in range(1, count + 1)
    ]


def test_a_double_episode_owns_both_episodes(tmp_path, monkeypatch):
    monkeypatch.setattr(numbering, "_read_sources", lambda paths: {})
    (tmp_path / "Show - S01E01-E02 - T.mkv").write_bytes(b"x")
    (tmp_path / "Show - S01E03 - T.mkv").write_bytes(b"x")
    have = episode_files_in_folder(tmp_path)
    episodes = _plain_episodes(1, 4)
    owners = numbering.downloaded_episode_owners(episodes, have, strict=False)
    assert set(owners.values()) == {e.url for e in episodes[:3]}


@pytest.mark.parametrize(
    "name",
    [
        "Show.S01E01-10bit.x265.mkv",
        "Show - S01E03-10Bit-HEVC.mkv",
        "Show.S01E05-08bit.mkv",
        "Show.S01E15-24fps.mkv",
        "Show.S01E50-60fps.mkv",
        "Show.S01E41-48Hz.mkv",
        "Show.S01E05-10th.Anniversary.mkv",
        "Show.S01E01-02-2024.mkv",
        "Show.S01E715-720.HDTV.mkv",
        "[Grp] Show - S01E05-10 [1080p].mkv",
    ],
)
def test_technical_numbers_are_no_episode_range(name):
    assert len(episode_keys(name)) == 1


def test_a_range_is_capped():
    assert len(episode_keys("Show S01E01-E10.mkv")) == 10
    assert episode_keys("Show S01E01-E11.mkv") == [(1, 1)]
