"""Library completeness check (issue #405).

The network and provider resolution are stubbed; these tests cover the folder
matching, the search-keyword cleanup and the report assembly, not aniworld.to.
"""

from types import SimpleNamespace

import pytest

from aniworld.web import completeness


@pytest.mark.parametrize(
    "folder, keyword",
    [
        ("Naruto (2002) [imdbid-tt0409591]", "Naruto"),
        ("Blood Lad", "Blood Lad"),
        ("Classroom of the Elite [imdbid-tt7336038]", "Classroom of the Elite"),
        ("K-On! (2009)", "K-On!"),
    ],
)
def test_search_keyword_drops_template_decoration(folder, keyword):
    assert completeness._search_keyword(folder) == keyword


def test_match_series_url_accepts_a_folder_that_belongs_to_the_title(monkeypatch):
    monkeypatch.setattr(
        completeness,
        "search_query",
        lambda kw: [
            {"title": "Unrelated Show", "url": "https://aniworld.to/anime/stream/nope"},
            {"title": "Blood Lad", "url": "https://aniworld.to/anime/stream/blood-lad"},
        ],
    )
    monkeypatch.setattr(completeness, "normalize_url", lambda url: url)

    url, title, reason = completeness._match_series_url("Blood Lad (2013) [imdbid-x]")
    assert url == "https://aniworld.to/anime/stream/blood-lad"
    assert title == "Blood Lad"
    assert reason is None


def test_match_series_url_reports_no_match_when_titles_differ(monkeypatch):
    # The folder uses an English alias the catalogue does not carry.
    monkeypatch.setattr(
        completeness,
        "search_query",
        lambda kw: [
            {
                "title": "Rascal Does Not Dream of Bunny Girl Senpai",
                "url": "https://aniworld.to/anime/stream/rascal",
            }
        ],
    )
    url, _title, reason = completeness._match_series_url("Bunny Girl Senpai")
    assert url is None
    assert reason == "no-match"


def test_match_series_url_reports_search_failure(monkeypatch):
    def boom(_kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(completeness, "search_query", boom)
    url, _title, reason = completeness._match_series_url("Blood Lad")
    assert url is None
    assert reason == "search-failed"


def _season(urls):
    return SimpleNamespace(episodes=[SimpleNamespace(url=u) for u in urls])


def test_coverage_counts_missing_episodes(monkeypatch):
    series = SimpleNamespace(seasons=[_season(["s1e1", "s1e2", "s1e3"])])
    monkeypatch.setattr(
        completeness,
        "resolve_provider",
        lambda url: SimpleNamespace(series_cls=lambda url: series),
    )
    # Pretend the first two episodes are already on disk.
    monkeypatch.setattr(
        completeness,
        "downloaded_episode_owners",
        lambda episodes, have, strict=False: {0: "s1e1", 1: "s1e2"},
    )

    total, missing = completeness._coverage(
        "https://aniworld.to/anime/stream/x", have=set()
    )
    assert total == 3
    assert missing == ["s1e3"]


def test_run_check_builds_a_report(monkeypatch, tmp_path):
    complete = tmp_path / "Complete Show"
    partial = tmp_path / "Partial Show"
    unknown = tmp_path / "Unknown Show"
    for folder in (complete, partial, unknown):
        folder.mkdir()

    monkeypatch.setattr(
        completeness,
        "_title_folders",
        lambda: [(complete, "Default"), (partial, "Default"), (unknown, "Default")],
    )
    monkeypatch.setattr(
        completeness, "episode_files_in_folder", lambda folder: {(1, 1)}
    )

    def fake_match(name):
        if name == "Unknown Show":
            return None, None, "no-match"
        return f"https://aniworld.to/anime/stream/{name}", name, None

    def fake_coverage(url, have):
        if url.endswith("Complete Show"):
            return 1, []
        return 3, ["s1e2", "s1e3"]

    monkeypatch.setattr(completeness, "_match_series_url", fake_match)
    monkeypatch.setattr(completeness, "_coverage", fake_coverage)

    report = completeness.run_check()
    assert report["checked"] == 3
    assert report["complete"] == 1
    assert report["incomplete"] == 1
    assert report["unmatched"] == 1
    assert report["missing_episodes"] == 2

    by_folder = {row["folder"]: row for row in report["results"]}
    assert by_folder["Complete Show"]["status"] == "complete"
    assert by_folder["Partial Show"]["missing"] == 2
    assert by_folder["Unknown Show"]["status"] == "no-match"
