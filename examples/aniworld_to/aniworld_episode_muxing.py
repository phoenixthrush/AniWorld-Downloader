from argparse import ArgumentParser

from aniworld.models import AniworldEpisode

url = "https://aniworld.to/anime/highschool-dxd/staffel-1/episode-1"

# ----------------------------
# Language variations
# ----------------------------
variations = [
    ("German Dub", "VOE"),  # German audio, no subtitles
    ("English Sub", "VOE"),  # Japanese audio, English subtitles
    ("German Sub", "VOE"),  # Japanese audio, German subtitles
]

parser = ArgumentParser(description="Mux available tracks into one MKV file.")
parser.add_argument(
    "--download", action="store_true", help="Download the listed tracks."
)
args = parser.parse_args()
source = AniworldEpisode(url)

for language, provider in variations:
    if provider not in source.available_providers(language):
        print(f"Unavailable: {language} via {provider}")
        continue
    print(f"{language} via {provider}")
    if args.download:
        episode = AniworldEpisode(
            url=url, selected_language=language, selected_provider=provider
        )
        # Download will mux everything into one MKV file
        episode.download()
