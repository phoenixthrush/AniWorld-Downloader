"""AniWorld episode titles keep German and English apart when one is missing."""

import pytest

from aniworld.models import AniworldEpisode, AniworldSeason

SERIES = "https://aniworld.to/anime/stream/example"

# Trimmed from the live episode view: the German title is the main one, the
# English one sits beside it; without a German title only the English is main.
BOTH = """
<h1 class="episode-title">
  <span class="episode-title__context">Example · Staffel 1 · Episode 1</span>
  <span class="episode-title__main">
    Das Schicksal der Abenteurer
  </span>
</h1>
<span class="episode-title__alt">The Fate of Particular Adventurers</span> ·
"""
ENGLISH_ONLY = """
<h1 class="episode-title">
  <span class="episode-title__context">Example · Staffel 1 · Episode 1</span>
  <span class="episode-title__main">
    The God Who Destroys
  </span>
</h1>
"""


@pytest.mark.parametrize(
    "html,german,english",
    [
        (BOTH, "Das Schicksal der Abenteurer", "The Fate of Particular Adventurers"),
        (ENGLISH_ONLY, "", "The God Who Destroys"),
        (
            ENGLISH_ONLY + '<span class="episode-title__alt"> &nbsp; </span>',
            "",
            "The God Who Destroys",
        ),
    ],
    ids=["both", "english-only", "blank-alternate"],
)
def test_episode_page_titles(html, german, english):
    episode = AniworldEpisode(f"{SERIES}/staffel-1/episode-1")
    episode._AniworldEpisode__html = html
    assert (episode.title_de, episode.title_en) == (german, english)


def test_season_row_without_german_title_needs_no_episode_page(monkeypatch):
    season = AniworldSeason(f"{SERIES}/staffel-1")
    season._AniworldSeason__html = """
        <tr class="episode-row" onclick="window.location='/anime/stream/example/staffel-1/episode-1'">
          <strong class="d-block episode-title-ger" title=""></strong>
          <span class="text-white-50 episode-title-eng" title="The God Who Destroys">
            The God Who Destroys
          </span>
        </tr>"""

    def fetched(*args, **kwargs):
        raise AssertionError("an episode page must not be fetched")

    monkeypatch.setattr("aniworld.models.aniworld_to.episode.get_html", fetched)
    episode = season.episodes[0]
    assert (episode.title_de, episode.title_en) == ("", "The God Who Destroys")
