import os
from argparse import ArgumentParser

from aniworld.models import AniworldEpisode

parser = ArgumentParser(description="Inspect AniSkip timings for an episode.")
parser.add_argument(
    "--watch", action="store_true", help="Open the player with AniSkip enabled."
)
args = parser.parse_args()

episode = AniworldEpisode(
    "https://aniworld.to/anime/highschool-dxd/staffel-1/episode-1"
)

# Enable AniSkip feature
os.environ["ANIWORLD_ANISKIP"] = "1"

# Watch the episode with AniSkip enabled
if args.watch:
    episode.watch()
else:
    print("Skip Times:", episode.skip_times)
