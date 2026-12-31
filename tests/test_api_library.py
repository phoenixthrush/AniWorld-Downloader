"""Library, genre and page endpoints."""

import socket
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

import curl_cffi.requests
import niquests
import pytest

from aniworld.web import db
from aniworld.web.views import api_media


@pytest.fixture(autouse=True)
def empty_browse_cache():
    """The browse cache lives for the process, clear it between tests."""
    api_media._browse_cache.clear()
    yield
    api_media._browse_cache.clear()


@pytest.mark.parametrize("site", ["moflix", "aniworld", "htv"])
def test_search_errors_are_reported_without_exposing_exception_details(
    client, monkeypatch, caplog, site
):
    from aniworld import search
    from aniworld.web import sitesearch

    def fail(keyword):
        raise RuntimeError("private-session-value")

    monkeypatch.setitem(sitesearch.SITE_SEARCH, site, fail)
    monkeypatch.setattr(search, "query_hanime", fail)
    response = client.post("/api/search", json={"site": site, "keyword": "test"})
    assert response.status_code == 502
    assert "error" in response.get_json()
    assert "results" not in response.get_json()
    assert "private-session-value" not in response.get_data(as_text=True)
    assert "private-session-value" not in caplog.text


def test_search_distinguishes_no_matches_from_upstream_failure(client, monkeypatch):
    monkeypatch.setitem(api_media.sitesearch.SITE_SEARCH, "moflix", lambda keyword: [])
    response = client.post("/api/search", json={"site": "moflix", "keyword": "test"})
    assert response.status_code == 200
    assert response.get_json() == {"results": []}


def test_aggregate_search_can_still_skip_a_failed_source(monkeypatch):
    from aniworld.web import sitesearch

    def fail(keyword):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(sitesearch, "MOVIE_SITES", ("moflix", "kinox"))
    monkeypatch.setitem(sitesearch.SITE_SEARCH, "moflix", fail)
    monkeypatch.setitem(
        sitesearch.SITE_SEARCH,
        "kinox",
        lambda keyword: [
            {"title": "Example", "url": "https://kinox.to/Stream/test.html"}
        ],
    )
    assert sitesearch.aggregate("test", "movie")[0]["site"] == "kinox"


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("post", "/api/search", {"site": "moflix", "keyword": "test"}),
        ("get", "/api/moflix-movies", None),
        ("get", "/api/genre?site=moflix&slug=Action", None),
    ],
)
def test_moflix_failures_have_public_errors_and_can_be_retried(
    client, monkeypatch, method, path, body
):
    import json

    from aniworld.models.moflix_stream import http

    calls = []

    def fetch(url, *args):
        calls.append(url)
        response = http.requests.Response()
        response.status_code = 200
        if len(calls) == 1:
            response.content = b"<title>Just a moment...</title>"
        elif url == http.BASE_URL + "/":
            response.content = b'window.bootstrapData = {"csrf_token": "test"};'
        else:
            title = {"id": 42, "name": "Silo", "model_type": "title"}
            response.headers["Content-Type"] = "application/json"
            response.content = json.dumps(
                {"results": [title], "titles": [title], "pagination": {"data": [title]}}
            ).encode()
        return response

    monkeypatch.setattr(http, "get_response", fetch)
    request = getattr(client, method)
    failed = request(path, json=body)
    assert failed.status_code == 502
    assert "verification" in failed.get_json()["error"]
    assert api_media._browse_cache == {}
    retried = request(path, json=body)
    assert retried.status_code == 200
    assert retried.get_json()["results"][0]["title"] == "Silo"
    assert len(calls) == 3


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------
def test_locations_are_listed(client, downloads):
    body = client.get("/api/library/locations").get_json()
    assert body["locations"][0]["path"] == str(downloads)


def test_titles_are_listed(client, episode_file):
    episode_file("Naruto", 1, 1)
    titles = client.get("/api/library/titles").get_json()["titles"]
    assert [t["folder"] for t in titles] == ["Naruto"]


def test_titles_of_a_custom_path(client, episode_file, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    path_id = db.add_custom_path("Other", str(other))
    episode_file("Naruto", 1, 1, base=other)
    body = client.get(f"/api/library/titles?path_id={path_id}").get_json()
    assert [t["folder"] for t in body["titles"]] == ["Naruto"]


def test_a_bad_path_id_is_a_400(client):
    assert client.get("/api/library/titles?path_id=4242").status_code == 400


def test_a_non_numeric_path_id_is_treated_as_the_default(client, episode_file):
    episode_file("Naruto", 1, 1)
    assert client.get("/api/library/titles?path_id=abc").status_code == 200


def test_one_title_is_read(client, episode_file):
    episode_file("Naruto", 1, 1)
    body = client.get("/api/library/title?folder=Naruto").get_json()
    assert body["total_episodes"] == 1
    assert body["seasons"]["1"][0]["episode"] == 1


def test_title_lookup_preserves_the_exact_folder_name(client, downloads):
    for folder in ("Films", " Films"):
        (downloads / folder).mkdir()
    (downloads / "Films" / "Other.mkv").touch()
    (downloads / " Films" / "Selected.mkv").touch()

    body = client.get(
        "/api/library/title", query_string={"folder": " Films"}
    ).get_json()

    assert body["folder"] == " Films"
    assert body["seasons"]["movie"][0]["file"] == "Selected.mkv"


def test_reading_needs_a_folder(client):
    assert client.get("/api/library/title").status_code == 400


def test_reading_a_missing_title_is_a_400(client):
    assert client.get("/api/library/title?folder=Nope").status_code == 400


@pytest.mark.parametrize("folder", ["../../etc", "..", "a/b"])
def test_reading_refuses_traversal(client, folder):
    assert client.get(f"/api/library/title?folder={folder}").status_code == 400


def test_a_title_can_be_deleted(client, episode_file, downloads):
    episode_file("Naruto", 1, 1)
    body = client.post("/api/library/delete", json={"folder": "Naruto"}).get_json()
    assert body == {"ok": True, "deleted": 1}
    assert not (downloads / "Naruto").exists()


def test_an_episode_can_be_deleted(client, episode_file):
    episode_file("Naruto", 1, 1)
    episode_file("Naruto", 1, 2)
    response = client.post(
        "/api/library/delete", json={"folder": "Naruto", "season": 1, "episode": 1}
    )
    assert response.get_json()["deleted"] == 1
    assert (
        client.get("/api/library/title?folder=Naruto").get_json()["total_episodes"] == 1
    )


def test_movie_delete_follows_the_selected_file_after_a_new_movie_arrives(
    client, downloads
):
    folder = downloads / "Films"
    folder.mkdir()
    (folder / "B.mkv").touch()
    (folder / "C.mkv").touch()
    listing = client.get("/api/library/title?folder=Films").get_json()
    selected = listing["seasons"]["movie"][1]
    assert selected["file"] == "C.mkv"

    (folder / "A.mkv").touch()
    response = client.post(
        "/api/library/delete",
        json={
            "folder": "Films",
            "season": "movie",
            "episode": selected["episode"],
            "movie_id": selected["movie_id"],
        },
    )

    assert response.get_json() == {"ok": True, "deleted": 1}
    assert {file.name for file in folder.iterdir()} == {"A.mkv", "B.mkv"}


@pytest.mark.parametrize(
    "selection",
    [
        {"season": "movie", "episode": 1},
        {"season": "movie", "episode": None},
        {"season": "movie", "movie_path": "A.mkv"},
        {"season": "movie", "movie_id": None},
        {"season": "movie", "movie_id": ""},
        {"movie_id": "missing-season"},
    ],
)
def test_invalid_movie_selection_never_deletes_the_first_or_all_movies(
    client, downloads, selection
):
    folder = downloads / "Films"
    folder.mkdir()
    (folder / "A.mkv").touch()
    (folder / "B.mkv").touch()

    response = client.post("/api/library/delete", json={"folder": "Films", **selection})

    assert response.status_code == 400
    assert {file.name for file in folder.iterdir()} == {"A.mkv", "B.mkv"}


def test_deleting_the_movie_season_keeps_numbered_episodes(
    client, episode_file, downloads
):
    kept = episode_file("Films", 1, 1)
    folder = downloads / "Films"
    (folder / "A.mkv").touch()
    (folder / "B.mkv").touch()

    response = client.post(
        "/api/library/delete", json={"folder": "Films", "season": "movie"}
    )

    assert response.get_json() == {"ok": True, "deleted": 2}
    assert kept.is_file()
    assert not list(folder.glob("*.mkv"))


def test_deleting_needs_a_folder(client):
    assert client.post("/api/library/delete", json={}).status_code == 400


def test_deleting_something_missing_is_a_400(client):
    assert (
        client.post("/api/library/delete", json={"folder": "Nope"}).status_code == 400
    )


def test_every_library_endpoint_closes_when_the_library_is_off(client, monkeypatch):
    monkeypatch.setenv("ANIWORLD_ENABLE_LIBRARY", "0")
    assert client.get("/api/library/locations").status_code == 404
    assert client.get("/api/library/titles").status_code == 404
    assert client.get("/api/library/title?folder=x").status_code == 404
    assert client.post("/api/library/delete", json={"folder": "x"}).status_code == 404


# ---------------------------------------------------------------------------
# Genres
# ---------------------------------------------------------------------------
@pytest.fixture
def genres(monkeypatch):
    from aniworld.web import sitesearch

    listing = [
        {"name": "Action", "slug": "action"},
        {"name": "Mecha", "slug": "mecha"},
    ]
    monkeypatch.setattr(sitesearch, "genres", lambda site: listing)

    pages = {}

    def fetch(slug, page=1):
        return pages.get((slug, page))

    monkeypatch.setattr(api_media, "fetch_genre_animes", fetch)
    return pages


def test_the_genre_list_is_served(client, genres):
    body = client.get("/api/genres").get_json()
    assert [genre["slug"] for genre in body["genres"]] == ["action", "mecha"]


def test_a_genre_page_is_served_with_proxied_posters(client, genres):
    genres[("mecha", 1)] = {
        "results": [
            {
                "title": "BULLBUSTER",
                "url": "https://aniworld.to/anime/stream/bullbuster",
                "genre": "Mecha",
                "poster_url": "https://aniworld.to/p.jpg",
            }
        ],
        "has_more": True,
    }
    body = client.get("/api/genre?slug=mecha").get_json()
    assert body["page"] == 1
    assert body["has_more"] is True
    assert body["results"][0]["title"] == "BULLBUSTER"
    assert body["results"][0]["poster_url"].startswith("/api/proxy-image?url=")


def test_a_later_page_is_requested(client, genres):
    genres[("mecha", 2)] = {"results": [], "has_more": False}
    assert client.get("/api/genre?slug=mecha&page=2").get_json()["page"] == 2


@pytest.mark.parametrize("slug", ["", "../../etc/passwd", "action/../mecha"])
def test_invalid_genre_path_is_rejected(client, genres, slug):
    assert client.get(f"/api/genre?slug={slug}").status_code == 400


def test_genre_missing_from_discovery_can_be_requested(client, genres):
    genres[("new-genre", 1)] = {"results": [], "has_more": False}
    assert client.get("/api/genre?slug=new-genre").status_code == 200


def test_site_404_is_reported(client, monkeypatch):
    import niquests

    def fetch(slug, page=1):
        response = niquests.Response()
        response.status_code = 404
        response.raise_for_status()

    monkeypatch.setattr(api_media, "fetch_genre_animes", fetch)
    response = client.get("/api/genre?slug=missing")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Genre not available: missing"


def test_a_non_numeric_page_is_a_400(client, genres):
    assert client.get("/api/genre?slug=mecha&page=abc").status_code == 400


@pytest.mark.parametrize("page", ["0", "-5"])
def test_a_page_below_one_is_clamped(client, genres, page):
    genres[("mecha", 1)] = {"results": [], "has_more": False}
    assert client.get(f"/api/genre?slug=mecha&page={page}").get_json()["page"] == 1


def test_a_failed_genre_fetch_is_a_500(client, genres):
    assert client.get("/api/genre?slug=mecha").status_code == 500


def test_genre_pages_are_cached(client, genres, monkeypatch):
    calls = []

    def fetch(slug, page=1):
        calls.append((slug, page))
        return {"results": [], "has_more": False}

    monkeypatch.setattr(api_media, "fetch_genre_animes", fetch)
    client.get("/api/genre?slug=mecha")
    client.get("/api/genre?slug=mecha")
    assert calls == [("mecha", 1)], "the second call comes from the cache"


def test_different_pages_are_cached_separately(client, genres, monkeypatch):
    calls = []

    def fetch(slug, page=1):
        calls.append((slug, page))
        return {"results": [], "has_more": False}

    monkeypatch.setattr(api_media, "fetch_genre_animes", fetch)
    client.get("/api/genre?slug=mecha&page=1")
    client.get("/api/genre?slug=mecha&page=2")
    assert calls == [("mecha", 1), ("mecha", 2)]


def test_an_unknown_site_offers_no_genres(client):
    assert client.get("/api/genres?site=unknown").get_json() == {"genres": []}
    assert client.get("/api/genre?site=unknown&slug=action").status_code == 400


def test_moflix_uses_the_same_genre_endpoints(client, monkeypatch):
    from aniworld import search

    def fetch(endpoint):
        limit = int(parse_qs(urlsplit(endpoint).query)["limit"][0])
        assert 1 <= limit <= 12
        return {
            "genres": ["Action"],
            "titles": [
                {"id": 42 + n, "name": f"Example {n}", "poster": ""}
                for n in range(limit)
            ],
        }

    monkeypatch.setattr(search, "_moflix_json", fetch)
    assert client.get("/api/genres?site=moflix").get_json() == {
        "genres": [{"name": "Action", "slug": "Action"}]
    }
    response = client.get("/api/genre?site=moflix&slug=Action")
    assert response.status_code == 200
    body = response.get_json()
    assert len(body["results"]) == 12
    assert body["results"][0]["url"] == "https://moflix-stream.xyz/titles/42"
    assert body["has_more"] is False


@pytest.mark.parametrize("library", [niquests, curl_cffi.requests])
@pytest.mark.parametrize("status", [404, 422, 503])
def test_genre_http_errors_return_json(client, monkeypatch, library, status):
    def fetch(site, genre, limit):
        response = library.Response()
        response.status_code = status
        raise library.exceptions.HTTPError("upstream error", response=response)

    monkeypatch.setattr(api_media.sitesearch, "genre_results", fetch)
    response = client.get("/api/genre?site=moflix&slug=Action")
    assert response.status_code == (404 if status == 404 else 502)
    assert response.get_json() == {
        "error": "Genre not available: Action"
        if status == 404
        else "Failed to fetch genre Action"
    }
    assert "genre:moflix:Action:1" not in api_media._browse_cache


@pytest.mark.parametrize("library", [niquests, curl_cffi.requests])
def test_genre_timeouts_return_json(client, monkeypatch, library):
    def fetch(site, genre, limit):
        raise library.exceptions.Timeout("upstream timed out")

    monkeypatch.setattr(api_media.sitesearch, "genre_results", fetch)
    response = client.get("/api/genre?site=moflix&slug=Action")
    assert response.status_code == 502
    assert response.get_json() == {"error": "Failed to fetch genre Action"}
    assert "genre:moflix:Action:1" not in api_media._browse_cache


def test_the_genre_list_is_cached_per_site(client, monkeypatch):
    from aniworld.web import sitesearch

    calls = []

    def listing(site):
        calls.append(site)
        return [{"name": "Horror", "slug": "horror"}]

    monkeypatch.setattr(sitesearch, "genres", listing)
    client.get("/api/genres?site=kinox")
    client.get("/api/genres?site=kinox")
    client.get("/api/genres?site=megakino")
    assert calls == ["kinox", "megakino"], "only the second kinox call is cached"


@pytest.fixture
def flat_listing(monkeypatch):
    """Every site but aniworld hands back one list instead of pages."""
    from aniworld.web import sitesearch

    calls = []
    titles = [
        {"title": f"Movie {n}", "url": f"https://kinox.to/{n}.html", "poster": ""}
        for n in range(100)
    ]

    def results(site, genre, limit):
        calls.append((site, genre, limit))
        page = titles[:limit]
        return page, len(page) >= limit

    monkeypatch.setattr(sitesearch, "genre_results", results)
    return calls


def test_a_flat_listing_is_sliced_into_pages(client, flat_listing):
    body = client.get("/api/genre?site=kinox&slug=Horror&page=2").get_json()
    # one title past the page, which is what settles has_more
    assert flat_listing == [("kinox", "Horror", 61)]
    assert [item["title"] for item in body["results"]] == [
        f"Movie {n}" for n in range(30, 60)
    ]
    assert body["has_more"] is True


def test_the_end_of_a_flat_listing_reports_no_more(client, monkeypatch):
    from aniworld.web import sitesearch

    monkeypatch.setattr(
        sitesearch,
        "genre_results",
        lambda site, genre, limit: (
            [{"title": "Nosferatu", "url": "https://x/1", "poster": "https://x/p.jpg"}],
            False,
        ),
    )
    body = client.get("/api/genre?site=megakino&slug=horror").get_json()
    assert body["has_more"] is False
    assert body["results"][0]["poster_url"].startswith("/api/proxy-image?url=")


def test_a_full_page_the_site_could_not_fill_still_offers_more(client, monkeypatch):
    """A title normalising away must not read as the end of the listing."""
    from aniworld.web import sitesearch

    monkeypatch.setattr(
        sitesearch,
        "genre_results",
        lambda site, genre, limit: (
            [
                {"title": f"Show {n}", "url": f"https://x/{n}", "poster": ""}
                for n in range(limit - 1)
            ],
            True,
        ),
    )
    body = client.get("/api/genre?site=sto&slug=horror").get_json()
    assert len(body["results"]) == 30
    assert body["has_more"] is True


def test_a_genre_a_site_does_not_have_is_a_404(client, monkeypatch):
    from aniworld.web import sitesearch

    def results(site, genre, limit):
        raise ValueError(f"BurningSeries genre not available: {genre}")

    monkeypatch.setattr(sitesearch, "genre_results", results)
    response = client.get("/api/genre?site=burningseries&slug=missing")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Genre not available: missing"


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("codes", "failing", "expected", "requested"),
    [
        (
            ["de", "des"],
            None,
            {"German Dub": ["VOE"], "German Sub": ["VOE"]},
            ["de", "des"],
        ),
        (["des"], None, {"German Sub": ["VOE"]}, ["de", "des"]),
        (["de", "des"], "de", {"German Sub": ["VOE"]}, ["de", "des"]),
        (["de", "des"], "des", {"German Dub": ["VOE"]}, ["de", "des"]),
    ],
)
def test_burningseries_providers_cover_every_offered_language(
    client, monkeypatch, codes, failing, expected, requested
):
    from aniworld.models.burningseries import series as bs

    fetched = []

    def fetch(path):
        code = path.rsplit("/", 1)[1]
        fetched.append(code)
        if code == failing:
            raise ConnectionError("page unavailable")
        # The site serves another language when the requested one is missing.
        served = code if code in codes else codes[0]
        options = "".join(f'<option value="{c}">{c}</option>' for c in codes)
        return (
            f'<select class="series-language">{options}</select>'
            f'<a href="serie/Naruto/1/1-Title/{served}/VOE">VOE</a>'
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    response = client.get(
        "/api/providers?url=https://bs.cine.to/serie/Naruto/1/1-Title/de"
    )
    assert response.get_json() == {"providers": expected}
    assert fetched == requested


@pytest.mark.parametrize("missing", ["empty", "fallback-selector", "404"])
def test_burningseries_translated_episode_slug(client, monkeypatch, missing):
    from aniworld.models.burningseries import series as bs

    def fetch(path):
        if path == "/serie/Demo/1/1-Nacht/de":
            return (
                '<select class="series-language"><option value="de"></option>'
                '<option value="en"></option></select>'
                f'<a href="{path}/VOE">VOE</a>'
            )
        if path == "/serie/Demo/1/1-Nacht/en":
            if missing == "404":
                response = niquests.Response()
                response.status_code = 404
                raise niquests.exceptions.HTTPError(response=response)
            if missing == "fallback-selector":
                return '<select class="series-language"><option value="de"></option></select>'
            return '<a href="/serie/Demo/1/1-Nacht/de/VOE">German fallback</a>'
        if path == "/serie/Demo/1/en":
            return (
                '<table class="episodes"><td><a href="/serie/Demo/1/11-Day/en">11</a></td>'
                '<td><a href="/serie/Demo/1/1-Night/en">1</a></td></table>'
            )
        if path == "/serie/Demo/1/1-Night/en":
            return f'<a href="{path}/Doodstream">Doodstream</a>'
        pytest.fail(f"unexpected request for {path}")

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    url = "https://bs.cine.to/serie/Demo/1/1-Nacht/de"
    result = client.get("/api/providers", query_string={"url": url})
    assert result.get_json()["providers"] == {
        "German Dub": ["VOE"],
        "English Dub": ["Doodstream"],
    }

    episode = bs.BurningSeriesEpisode(
        url, selected_language="English Dub", selected_provider="Doodstream"
    )
    assert episode.redirect_url == "/serie/Demo/1/1-Night/en/Doodstream"
    assert episode._episode_page_path() == "/serie/Demo/1/1-Night/en"
    episode.selected_language = "German Dub"
    assert episode.available_providers() == ("VOE",)


# ---------------------------------------------------------------------------
# Browse rows
# ---------------------------------------------------------------------------
def test_a_browse_row_is_served_from_the_cache(client):
    """The row views hold their fetch function directly, so the cache is
    seeded here rather than stubbing the fetch."""
    import time

    api_media._browse_cache["new_animes"] = (
        time.time(),
        [{"title": "Naruto", "url": "https://x", "poster_url": "https://x/p.jpg"}],
    )
    body = client.get("/api/new-animes").get_json()
    assert body["results"][0]["title"] == "Naruto"
    assert body["results"][0]["poster_url"].startswith("/api/proxy-image?url=")


def test_a_browse_row_that_fails_is_a_500(client, monkeypatch):
    monkeypatch.setattr(api_media, "_cached", lambda key, fetch, **kwargs: None)
    assert client.get("/api/new-animes").status_code == 500


def test_a_failed_fetch_is_not_cached(monkeypatch):
    """A blip must not blank the row for the next hour."""
    calls = []

    def flaky():
        calls.append(1)
        raise RuntimeError("upstream down")

    assert api_media._cached("row", flaky) is None
    assert api_media._cached("row", flaky) is None
    assert len(calls) == 2, "it is tried again rather than served from a cached failure"


def test_a_good_fetch_is_cached(monkeypatch):
    calls = []

    def once():
        calls.append(1)
        return [{"title": "Naruto"}]

    assert api_media._cached("row", once) == [{"title": "Naruto"}]
    assert api_media._cached("row", once) == [{"title": "Naruto"}]
    assert len(calls) == 1


def test_a_stale_cache_entry_is_refetched(monkeypatch):
    import time

    calls = []

    def fetch():
        calls.append(1)
        return ["fresh"]

    api_media._browse_cache["row"] = (time.time() - api_media.BROWSE_TTL - 1, ["stale"])
    assert api_media._cached("row", fetch) == ["fresh"]
    assert len(calls) == 1


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
def test_the_home_page_renders(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"AniWorld" in response.data


def test_the_settings_page_renders(client):
    assert client.get("/settings").status_code == 200


def test_the_library_page_renders(client):
    assert client.get("/library").status_code == 200


def test_the_autosync_page_is_hidden_until_enabled(client, monkeypatch):
    assert client.get("/autosync").status_code == 404
    monkeypatch.setenv("ANIWORLD_ENABLE_AUTOSYNC", "1")
    assert client.get("/autosync").status_code == 200


def test_hanime_is_hidden_from_the_home_page_by_default(client):
    assert b'data-site="htv"' not in client.get("/").data


def test_hanime_appears_once_enabled(client, monkeypatch):
    monkeypatch.setenv("ANIWORLD_ENABLE_HTV", "1")
    assert b'data-site="htv"' in client.get("/").data


def test_the_genre_bar_is_on_the_home_page(client):
    assert b'id="genreList"' in client.get("/").data


def test_the_favicon_is_served(client):
    assert client.get("/favicon.ico").status_code == 200


def test_an_unknown_page_is_a_404(client):
    assert client.get("/nope").status_code == 404


def _resolve_to(monkeypatch, *addresses):
    resolve = Mock(
        return_value=[
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, 0, 0, 0))
            if ":" in address
            else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))
            for address in addresses
        ]
    )
    monkeypatch.setattr(
        api_media.GLOBAL_SESSION.resolver,
        "getaddrinfo",
        resolve,
    )
    return resolve


@pytest.fixture
def image_fetch(monkeypatch):
    response = MagicMock(status=200, headers={"Content-Type": "image/png"})
    response.__enter__.return_value = response
    response.stream.return_value = iter([b"img"])
    pool = MagicMock()
    pool.__enter__.return_value = pool
    pool.request.return_value = response
    factory = Mock(return_value=pool)
    monkeypatch.setattr(api_media, "PoolManager", factory)
    return factory, pool, response


def test_proxy_image_pins_the_doh_addresses(client, monkeypatch, image_fetch):
    # An ISP DNS block only affects the system resolver, not the DoH one.
    addresses = ["93.184.216.34", "2606:4700:4700::1111"]
    dns = _resolve_to(monkeypatch, *addresses)

    def system_dns(*args, **kwargs):
        raise OSError("blocked by the ISP")

    monkeypatch.setattr(api_media.socket, "getaddrinfo", system_dns)
    response = client.get("/api/proxy-image?url=https://cdn.example/p.png")

    assert response.status_code == 200
    resolver = image_fetch[0].call_args.kwargs["resolver"]
    records = resolver.getaddrinfo(
        "cdn.example", 443, socket.AF_UNSPEC, socket.SOCK_STREAM
    )
    assert [record[4][0] for record in records] == addresses
    dns.assert_called_once_with(
        "cdn.example", None, socket.AF_UNSPEC, socket.SOCK_STREAM
    )


def test_proxy_image_refuses_hosts_the_resolver_cannot_resolve(client, monkeypatch):
    def unresolvable(*args, **kwargs):
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr(api_media.GLOBAL_SESSION.resolver, "getaddrinfo", unresolvable)
    response = client.get("/api/proxy-image?url=https://missing.example/p.png")
    assert response.status_code == 400


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "192.168.1.10", "169.254.169.254", "::1", "::ffff:127.0.0.1"],
)
def test_proxy_image_refuses_hosts_that_resolve_to_private_addresses(
    client, monkeypatch, image_fetch, address
):
    _resolve_to(monkeypatch, "93.184.216.34", address)
    response = client.get("/api/proxy-image?url=http://internal.example/admin")
    assert response.status_code == 400
    image_fetch[0].assert_not_called()


@pytest.mark.parametrize(
    "status, headers",
    [
        (200, {"Content-Type": "text/html"}),
        (200, {"Content-Type": "image/svg+xml"}),
        (200, {"Content-Type": "image/png", "Content-Encoding": "gzip"}),
        (302, {"Content-Type": "image/png"}),
    ],
)
def test_proxy_image_refuses_unsupported_responses_before_reading(
    client, monkeypatch, image_fetch, status, headers
):
    _resolve_to(monkeypatch, "93.184.216.34")
    _, _, upstream = image_fetch
    upstream.status = status
    upstream.headers = headers
    response = client.get("/api/proxy-image?url=https://cdn.example/p.jpg")
    assert response.status_code == 502
    upstream.stream.assert_not_called()
    upstream.__exit__.assert_called_once()


def test_proxy_image_passes_public_images_through_without_redirects(
    client, monkeypatch, image_fetch
):
    _resolve_to(monkeypatch, "93.184.216.34")
    factory, pool, upstream = image_fetch
    upstream.headers = {"Content-Type": "image/webp"}
    response = client.get("/api/proxy-image?url=https://cdn.example/p.webp")
    assert response.status_code == 200
    assert response.data == b"img"
    assert response.content_type == "image/webp"
    assert factory.call_args.kwargs["cert_reqs"] == "CERT_REQUIRED"
    assert pool.request.call_args.args == ("GET", "https://cdn.example/p.webp")
    assert pool.request.call_args.kwargs["redirect"] is False
    assert pool.request.call_args.kwargs["preload_content"] is False


def test_proxy_image_stops_reading_when_the_size_limit_is_exceeded(
    client, monkeypatch, image_fetch
):
    _resolve_to(monkeypatch, "93.184.216.34")
    monkeypatch.setattr(api_media, "_MAX_PROXY_IMAGE_BYTES", 3)
    _, _, upstream = image_fetch

    def chunks():
        yield b"12"
        yield b"34"
        pytest.fail("proxy read past the size limit")

    upstream.stream.return_value = chunks()
    response = client.get("/api/proxy-image?url=https://cdn.example/p.png")
    assert response.status_code == 502
    assert not response.data
    upstream.__exit__.assert_called_once()


def test_burningseries_dialog_uses_per_episode_languages_and_urls(client, monkeypatch):
    from aniworld.models.burningseries import series as bs

    calls = []

    def fetch(path):
        calls.append(path)
        if path == "/serie/Demo":
            return "<h2>Demo</h2>"
        if path.count("/") == 5:
            return f'<a href="{path}/VOE">VOE</a>'
        code = path.rsplit("/", 1)[-1]
        rows = {"des": ["1-Eins"], "en": ["1-One", "2-Two"]}.get(code, [])
        links = "".join(
            f'<td><a href="serie/Demo/1/{slug}/{code}">Episode</a></td>'
            for slug in rows
        )
        return f'<table class="episodes">{links}</table>'

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    url = "https://bs.cine.to/serie/Demo/1"
    result = client.get("/api/episodes", query_string={"url": url}).get_json()
    first, second = result["episodes"]
    assert first["available_languages"] == ["German Sub", "English Dub"]
    assert second["available_languages"] == ["English Dub"]
    assert first["language_urls"] == {
        "German Sub": f"{url}/1-Eins/des",
        "English Dub": f"{url}/1-One/en",
    }
    assert second["url"] == second["language_urls"]["English Dub"] == f"{url}/2-Two/en"
    assert len([p for p in calls if p.count("/") == 4]) == 4
    assert not any(p.count("/") == 5 for p in calls)
    calls.clear()
    response = client.get(
        "/api/providers",
        query_string={
            "url": first["language_urls"]["English Dub"],
            "language": "English Dub",
        },
    )
    assert response.get_json() == {"providers": {"English Dub": ["VOE"]}}
    assert calls == ["/serie/Demo/1/1-One/en"]

    calls.clear()
    monkeypatch.setenv("ANIWORLD_DISABLE_ENGLISH_SUB", "1")
    query = {"url": first["url"], "language": "English Sub"}
    response = client.get("/api/providers", query_string=query)
    assert response.get_json() == {"providers": {}}
    query["language"] = "Unknown"
    assert client.get("/api/providers", query_string=query).status_code == 400
    assert not calls


def test_burningseries_reports_a_failed_language_without_hiding_the_others(
    client, monkeypatch
):
    from aniworld.models.burningseries import series as bs

    offline = True

    def fetch(path):
        if path == "/serie/Demo":
            return "<h2>Demo</h2>"
        code = path.rsplit("/", 1)[-1]
        if code == "en" and offline:
            raise ConnectionError("temporary")
        if code not in ("de", "en"):
            return '<table class="episodes"></table>'
        return (
            '<table class="episodes"><td>'
            f'<a href="serie/Demo/1/1-Name/{code}">1</a></td></table>'
        )

    monkeypatch.setattr(bs, "bs_get_with_fallback", fetch)
    query = {"url": "https://bs.cine.to/serie/Demo/1"}
    partial = client.get("/api/episodes", query_string=query).get_json()
    assert partial["failed_languages"] == ["English Dub"]
    assert partial["episodes"][0]["available_languages"] == ["German Dub"]

    offline = False
    complete = client.get("/api/episodes", query_string=query).get_json()
    assert "failed_languages" not in complete
    assert complete["episodes"][0]["available_languages"] == [
        "German Dub",
        "English Dub",
    ]


def test_burningseries_failed_listing_is_distinct_from_an_empty_season(
    client, monkeypatch
):
    from aniworld.models.burningseries import series as bs

    def fail(path):
        if path == "/serie/Demo":
            return "<h2>Demo</h2>"
        raise ConnectionError("unavailable")

    url = "https://bs.cine.to/serie/Demo/1"
    monkeypatch.setattr(bs, "bs_get_with_fallback", fail)
    assert client.get("/api/episodes", query_string={"url": url}).status_code == 500
    monkeypatch.setattr(
        bs, "bs_get_with_fallback", lambda path: '<table class="episodes"></table>'
    )
    assert client.get("/api/episodes", query_string={"url": url}).get_json() == {
        "episodes": []
    }
