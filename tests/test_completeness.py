"""Library completeness check (issue #405).

The network and provider resolution are stubbed; these tests cover the folder
matching, the search-keyword cleanup and the report assembly, not aniworld.to.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from aniworld.web import completeness, paths

STATIC = Path(completeness.__file__).parent / "static"
REQUEST_INTERVAL = completeness._REQUEST_INTERVAL
RETRY_DELAYS = completeness._RETRY_DELAYS


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    # The real check waits between requests and before retries; tests stub the
    # site, so they need not.
    monkeypatch.setattr(completeness, "_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(completeness, "_RETRY_DELAYS", (0, 0))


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


def test_match_series_url_accepts_a_unique_title_containing_the_folder(monkeypatch):
    # The folder uses the short name; the catalogue carries the full title.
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
    monkeypatch.setattr(completeness, "normalize_url", lambda url: url)
    url, _title, reason = completeness._match_series_url("Bunny Girl Senpai")
    assert url == "https://aniworld.to/anime/stream/rascal"
    assert reason is None


def test_match_series_url_rejects_an_ambiguous_containing_title(monkeypatch):
    monkeypatch.setattr(
        completeness,
        "search_query",
        lambda kw: [
            {"title": "Rascal Does Not Dream of Bunny Girl Senpai", "url": "a"},
            {"title": "Bunny Girl Senpai: The Movie", "url": "b"},
        ],
    )
    url, _title, reason = completeness._match_series_url("Bunny Girl Senpai")
    assert url is None
    assert reason == "no-match"


@pytest.mark.parametrize(
    "folder, title",
    [
        ("Shaman King (2021)", "Shaman King (2021)"),
        ("Shaman King (2021) [imdbid-x]", "Shaman King (2021)"),
        ("Shaman King (2001)", "Shaman King"),
    ],
)
def test_match_series_url_takes_the_longest_matching_title(monkeypatch, folder, title):
    monkeypatch.setattr(
        completeness,
        "search_query",
        lambda kw: [
            {"title": "Shaman King", "url": "old"},
            {"title": "Shaman King (2021)", "url": "new"},
        ],
    )
    monkeypatch.setattr(completeness, "normalize_url", lambda url: url)
    assert completeness._match_series_url(folder)[1] == title


def test_match_series_url_reports_no_match_when_titles_differ(monkeypatch):
    monkeypatch.setattr(
        completeness,
        "search_query",
        lambda kw: [{"title": "Something Else Entirely", "url": "x"}],
    )
    url, _title, reason = completeness._match_series_url("Bunny Girl Senpai")
    assert url is None
    assert reason == "no-match"


@pytest.mark.parametrize(
    "folder, title",
    [
        (
            "And You Thought There Is Never a Girl Online_",
            "And you thought there is never a girl online?",
        ),
        (
            "Arifureta - From Commonplace to World's Strongest",
            "Arifureta: From Commonplace to World's Strongest",
        ),
        (
            "Danmachi; Is It Wrong to Try to Pick Up Girls in a Dungeon",
            "Danmachi: Is It Wrong to Try to Pick Up Girls in a Dungeon?",
        ),
        ("Dagashi.Kashi", "Dagashi Kashi"),
        ("Don\u2019t Toy With Me, Miss Nagatoro", "Don't Toy With Me, Miss Nagatoro"),
    ],
)
def test_match_series_url_ignores_punctuation_other_tools_change(
    monkeypatch, folder, title
):
    monkeypatch.setattr(
        completeness, "search_query", lambda kw: [{"title": title, "url": "u"}]
    )
    monkeypatch.setattr(completeness, "normalize_url", lambda url: url)
    url, matched, reason = completeness._match_series_url(folder)
    assert (url, matched, reason) == ("u", title, None)


def test_search_keywords_try_separators_and_the_head():
    assert completeness._search_keywords("Danmachi; Is It Wrong") == [
        "Danmachi; Is It Wrong",
        "Danmachi Is It Wrong",
        "Danmachi",
    ]
    assert completeness._search_keywords("Dagashi.Kashi") == [
        "Dagashi.Kashi",
        "Dagashi Kashi",
    ]
    assert completeness._search_keywords("Blood Lad (2013)") == ["Blood Lad"]


def test_match_series_url_falls_back_to_the_next_keyword(monkeypatch):
    seen = []

    def search(kw):
        seen.append(kw)
        return [{"title": "Dagashi Kashi", "url": "u"}] if kw == "Dagashi Kashi" else []

    monkeypatch.setattr(completeness, "search_query", search)
    monkeypatch.setattr(completeness, "normalize_url", lambda url: url)
    assert completeness._match_series_url("Dagashi.Kashi")[0] == "u"
    assert seen == ["Dagashi.Kashi", "Dagashi Kashi"]


def test_search_is_retried_after_a_failure(monkeypatch):
    calls = []

    def flaky(kw):
        calls.append(kw)
        if len(calls) < 3:
            raise RuntimeError("refused")
        return [{"title": "Blood Lad", "url": "u"}]

    monkeypatch.setattr(completeness, "search_query", flaky)
    monkeypatch.setattr(completeness, "normalize_url", lambda url: url)
    assert completeness._match_series_url("Blood Lad")[0] == "u"
    assert len(calls) == 3


def test_mark_started_reports_running_before_the_thread_does():
    completeness._state.update(running=False, report={"old": True}, progress=None)
    completeness.mark_started()
    assert completeness.state()["running"] is True
    completeness._state["running"] = False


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
    assert missing == {"s1e3": None}


def test_coverage_keeps_the_languages_each_missing_episode_is_out_in(monkeypatch):
    season = _season(["e10", "e11", "e12"])
    season.episode_languages = {
        "e10": ("German Dub", "German Sub"),
        "e11": ("German Sub", "English Sub"),
        "e12": (),
    }
    series = SimpleNamespace(seasons=[season])
    monkeypatch.setattr(
        completeness,
        "resolve_provider",
        lambda url: SimpleNamespace(series_cls=lambda url: series),
    )
    monkeypatch.setattr(
        completeness,
        "downloaded_episode_owners",
        lambda episodes, have, strict=False: {},
    )
    _total, missing = completeness._coverage(
        "https://aniworld.to/anime/stream/y", set()
    )
    assert missing == {
        "e10": ["German Dub", "German Sub"],
        "e11": ["German Sub", "English Sub"],
        "e12": [],
    }


@pytest.fixture
def clock(monkeypatch):
    """The real pacing on a fake clock, so nothing sleeps."""
    now = SimpleNamespace(value=1000.0)

    def sleep(seconds):
        now.value += seconds

    monkeypatch.setattr(
        completeness,
        "time",
        SimpleNamespace(monotonic=lambda: now.value, sleep=sleep),
    )
    monkeypatch.setattr(completeness, "_last_request", 0.0)
    monkeypatch.setattr(completeness, "_REQUEST_INTERVAL", REQUEST_INTERVAL)
    monkeypatch.setattr(completeness, "_RETRY_DELAYS", RETRY_DELAYS)
    return now


def test_searches_stay_below_the_limit_of_the_site(monkeypatch, clock):
    asked = []
    monkeypatch.setattr(
        completeness, "search_query", lambda kw: asked.append(clock.value) or []
    )
    for _ in range(31):
        completeness._search("x")
    assert asked[30] - asked[0] > 60


def test_the_last_retry_waits_out_the_limit_of_the_site(monkeypatch, clock):
    asked = []

    def refused(kw):
        asked.append(clock.value)
        raise RuntimeError("429")

    monkeypatch.setattr(completeness, "search_query", refused)
    with pytest.raises(RuntimeError):
        completeness._search("x")
    assert asked[-1] - asked[-2] >= 60


def test_season_pages_are_paced_too(monkeypatch, clock):
    asked = []

    class Season:
        @property
        def episodes(self):
            asked.append(clock.value)
            return [SimpleNamespace(url="e")]

    series = SimpleNamespace(seasons=[Season(), Season()])
    monkeypatch.setattr(
        completeness,
        "resolve_provider",
        lambda url: SimpleNamespace(series_cls=lambda url: series),
    )
    monkeypatch.setattr(
        completeness, "downloaded_episode_owners", lambda *args, **kw: {}
    )
    start = clock.value
    completeness._coverage("u", set())
    assert asked[0] - start >= 2
    assert asked[1] - asked[0] >= 2


@pytest.mark.parametrize("seasons", [[], [["s1e1"], []]])
def test_a_page_without_episodes_is_a_failure(monkeypatch, tmp_path, seasons):
    series = SimpleNamespace(seasons=[_season(urls) for urls in seasons])
    monkeypatch.setattr(
        completeness,
        "resolve_provider",
        lambda url: SimpleNamespace(series_cls=lambda url: series),
    )
    monkeypatch.setattr(
        completeness, "downloaded_episode_owners", lambda *args, **kw: {0: "s1e1"}
    )
    monkeypatch.setattr(completeness, "episode_files_in_folder", lambda f: {(1, 1)})
    monkeypatch.setattr(
        completeness, "_match_series_url", lambda name: ("u", "Blood Lad", None)
    )
    row = completeness._check_folder(tmp_path / "Blood Lad (2013)", "Default")
    assert (row["status"], row["reason"]) == ("error", "no-episodes")
    assert row["matched_title"] == "Blood Lad"


def test_split_by_language_holds_back_a_dub_that_is_not_out_yet():
    missing = {
        "e10": ["German Dub", "German Sub"],
        "e11": ["German Sub", "English Sub"],
        "e12": [],
        "e13": None,
    }
    loadable, waiting, unreleased = completeness.split_by_language(
        missing, {"German Dub"}
    )
    assert loadable == ["e10", "e13"]
    assert waiting == ["e11"]
    assert unreleased == ["e12"]
    # Someone who keeps the subtitled version gets e11 right away
    loadable, waiting, _ = completeness.split_by_language(missing, {"German Sub"})
    assert loadable == ["e10", "e11", "e13"] and waiting == []


def test_a_series_waiting_only_for_its_dub_counts_as_complete(monkeypatch, tmp_path):
    folder = tmp_path / "Firefly Wedding"
    folder.mkdir()
    monkeypatch.setattr(completeness, "episode_files_in_folder", lambda f: {(1, 1)})
    monkeypatch.setattr(
        completeness,
        "_match_series_url",
        lambda name: ("https://aniworld.to/anime/stream/ff", name, None),
    )
    monkeypatch.setattr(
        completeness,
        "_coverage",
        lambda url, have: (12, {"e8": ["German Sub"], "e11": []}),
    )
    monkeypatch.setattr(
        completeness, "_folder_languages", lambda folder: {"German Dub"}
    )
    row = completeness._check_folder(folder, "Default")
    assert row["status"] == "complete"
    assert (row["missing"], row["waiting"], row["unreleased"]) == (0, 1, 1)
    assert row["missing_episodes"] == []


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


@pytest.mark.parametrize(
    "outcomes, checked, stopped",
    [
        (["search-failed"] * 5, 3, True),
        (["search-failed", "search-failed", "no-match", "search-failed"], 4, False),
    ],
)
def test_run_check_stops_when_the_site_is_unreachable(
    monkeypatch, tmp_path, outcomes, checked, stopped
):
    folders = [(tmp_path / str(i), "Default") for i in range(len(outcomes))]
    monkeypatch.setattr(completeness, "_title_folders", lambda: folders)
    monkeypatch.setattr(completeness, "episode_files_in_folder", lambda f: {(1, 1)})
    monkeypatch.setattr(
        completeness,
        "_match_series_url",
        lambda name: (None, None, outcomes[int(name)]),
    )
    report = completeness.run_check()
    assert (report["checked"], report["stopped"]) == (checked, stopped)


@pytest.mark.parametrize("separated", [False, True])
def test_title_folders_are_sorted_and_labelled(monkeypatch, tmp_path, separated):
    lang = paths.ALL_LANG_FOLDERS[0]
    roots = [("Default", None, tmp_path / "one"), ("Anime", 1, tmp_path / "two")]
    expected = []
    for root_name, _path_id, root in roots:
        base = root / lang if separated else root
        for name in ("b", "A", ".hidden"):
            (base / name).mkdir(parents=True)
        label = f"{root_name} / {lang}" if separated else root_name
        expected += [(base / "A", label), (base / "b", label)]
    monkeypatch.setattr(paths, "lang_separation_enabled", lambda: separated)
    monkeypatch.setattr(paths, "download_roots", lambda: roots)
    assert completeness._title_folders() == expected


def test_run_check_leaves_out_folders_without_episode_files(monkeypatch, tmp_path):
    show, empty = tmp_path / "Blood Lad", tmp_path / "incomplete"
    show.mkdir()
    empty.mkdir()
    monkeypatch.setattr(
        completeness, "_title_folders", lambda: [(show, "Default"), (empty, "Default")]
    )
    monkeypatch.setattr(
        completeness,
        "episode_files_in_folder",
        lambda folder: {(1, 1)} if folder == show else {},
    )
    searched = []
    monkeypatch.setattr(
        completeness,
        "_match_series_url",
        lambda name: searched.append(name) or ("u", name, None),
    )
    monkeypatch.setattr(completeness, "_coverage", lambda url, have: (1, []))
    report = completeness.run_check()
    assert [r["folder"] for r in report["results"]] == ["Blood Lad"]
    assert searched == ["Blood Lad"]


def test_check_endpoint_refuses_a_request_not_sent_as_json(client, monkeypatch):
    started = []
    monkeypatch.setattr(completeness, "run_check", lambda **kw: started.append(kw))
    # What a cross-site form can send: no body, no JSON content type.
    response = client.post("/api/library/check")
    assert response.status_code == 415
    assert started == []


def test_check_endpoint_starts_a_run_and_reports_running(client, monkeypatch):
    import threading

    gate = threading.Event()
    monkeypatch.setattr(completeness, "run_check", lambda **kw: gate.wait(5))
    try:
        response = client.post("/api/library/check", json={})
        assert response.status_code == 200
        assert client.get("/api/library/check/status").get_json()["running"] is True
        second = client.post("/api/library/check", json={})
        assert second.status_code == 409
    finally:
        gate.set()
        completeness._state["running"] = False


def test_every_check_text_has_a_german_translation():
    used = set(
        re.findall(
            r'"(library\.(?:check|show_un|hide_un)\w*)"',
            (STATIC / "library.js").read_text(encoding="utf-8"),
        )
    )
    german = (STATIC / "i18n.js").read_text(encoding="utf-8")
    assert "library.check_summary" in used
    assert sorted(key for key in used if f'"{key}":' not in german) == []


# Runs library.js against a minimal page. "answers" are the check requests the
# server gets, in order, as [HTTP ok, body].
_PAGE = """
const [answers, click, files] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const nodes = {};
const node = () => ({ hidden: true, innerHTML: "", textContent: "", on: {},
  addEventListener(type, run) { this.on[type] = run; } });
global.window = global;
global.document = {
  getElementById: (id) => (nodes[id] ||= node()),
  addEventListener() {},
  querySelectorAll: () => [],
};
global.localStorage = { getItem: () => null, setItem() {} };
global.esc = (value) => (value == null ? "" : String(value));
global.showToast = () => {};
global.UI_LANGUAGE = "de";
const timers = new Map();
let timerId = 0;
global.setTimeout = (run) => (timers.set(++timerId, run), timerId);
global.clearTimeout = (id) => timers.delete(id);
global.apiFetch = global.apiSend = async (url) => {
  if (!url.startsWith("/api/library/check")) return { locations: [] };
  const [ok, body] = answers.shift();
  if (!ok) throw new Error(body.error);
  return body;
};
const settle = () => new Promise((done) => setImmediate(done));
(async () => {
  for (const file of files) (0, eval)(require("fs").readFileSync(file, "utf8"));
  await settle();
  if (click) nodes.libraryCheckBtn.on.click();
  await settle();
  console.log(JSON.stringify({
    hidden: nodes.libraryCheckPanel.hidden,
    summary: nodes.libraryCheckSummary.textContent,
    report: nodes.libraryCheckReport.innerHTML,
    polling: timers.size,
    unused: answers.length,
  }));
})();
"""


def _library_page(answers, click=False):
    node = shutil.which("node")
    if not node:
        pytest.skip("needs node")
    files = [str(STATIC / "i18n.js"), str(STATIC / "library.js")]
    done = subprocess.run(
        [node, "-e", _PAGE],
        input=json.dumps([answers, click, files]),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


_IDLE = {"running": False, "report": None, "progress": None}
_RUNNING = {"running": True, "report": None, "progress": {"done": 2, "total": 9}}


def _report(*rows, stopped=False):
    report = {
        "complete": 1,
        "incomplete": 2,
        "missing_episodes": 3,
        "unmatched": 4,
        "stopped": stopped,
        "results": rows,
    }
    return {"running": False, "report": report, "progress": None}


def test_library_page_shows_a_running_check_on_load():
    page = _library_page([[True, _RUNNING]])
    assert page["hidden"] is False
    assert page["summary"].endswith("2/9")
    assert page["polling"] == 1


def test_library_page_shows_the_finished_report_on_load():
    row = {
        "folder": "Avatar (2005)",
        "have": 1,
        "status": "incomplete",
        "online_total": 4,
        "missing": 3,
        "matched_title": "Avatar",
    }
    failed = {**row, "status": "error", "reason": "no-episodes"}
    page = _library_page([[True, _report(row, failed)]])
    assert page["hidden"] is False
    assert page["polling"] == 0
    assert page["summary"] == (
        "1 vollständig, 2 unvollständig, 3 Folge(n) fehlen, 4 nicht gefunden"
    )
    assert page["report"].count("verglichen mit: Avatar") == 2
    assert "konnten keine Folgen gelesen werden" in page["report"]


def test_library_page_stays_quiet_without_a_check():
    page = _library_page([[True, _IDLE]])
    assert (page["hidden"], page["polling"]) == (True, 0)


def test_library_page_says_when_the_check_was_stopped():
    row = {"folder": "Blood Lad", "have": 1, "status": "search-failed"}
    page = _library_page([[True, _report(row, stopped=True)]])
    assert "aniworld.to ist nicht erreichbar" in page["report"]


def test_library_page_keeps_polling_when_a_check_already_runs():
    page = _library_page(
        [
            [True, _IDLE],
            [False, {"error": "A completeness check is already running"}],
            [True, _RUNNING],
        ],
        click=True,
    )
    assert page["unused"] == 0
    assert page["polling"] == 1
    assert page["summary"].endswith("2/9")
