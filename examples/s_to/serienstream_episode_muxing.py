from argparse import ArgumentParser

from aniworld.models import SerienstreamEpisode

url = "https://serienstream.to/serie/american-horror-story-die-dunkle-seite-in-dir/staffel-1/episode-1"

# ----------------------------
# Language variations
# ----------------------------
variations = [
    ("German Dub", "VOE"),  # German audio, no subtitles
    ("English Dub", "VOE"),  # English audio, no subtitles
]

parser = ArgumentParser(description="Mux available audio tracks into one MKV file.")
parser.add_argument(
    "--download", action="store_true", help="Download the listed tracks."
)
args = parser.parse_args()
source = SerienstreamEpisode(url)

for language, provider in variations:
    if provider not in source.available_providers(language):
        print(f"Unavailable: {language} via {provider}")
        continue
    print(f"{language} via {provider}")

    if args.download:
        episode = SerienstreamEpisode(
            url=url, selected_language=language, selected_provider=provider
        )
        # Download will mux everything into one MKV file.
        episode.download()
