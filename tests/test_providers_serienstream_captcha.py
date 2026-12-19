"""Manual SerienStream CAPTCHA check using a fixed episode.

Run repeatedly to exercise the solver when the site presents a challenge.

    PYTHONPATH=src python tests/test_providers_serienstream_captcha.py
"""

if __name__ == "__main__":
    from aniworld.models import SerienstreamEpisode

    episode = SerienstreamEpisode(
        "https://serienstream.to/serie/mr-pickles/staffel-1/episode-1"
    )

    print("=== SERIES INFO ===")
    print("URL:", episode.url)
    print("Title:", episode.title_de)
    print("Redirect URL:", episode.redirect_url)
    print("Provider URL:", episode.provider_url)
    print("Stream URL:", episode.stream_url)
