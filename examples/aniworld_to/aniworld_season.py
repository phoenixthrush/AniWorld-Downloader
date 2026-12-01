from aniworld.models import AniworldSeason

season_url = "https://aniworld.to/anime/highschool-dxd/staffel-1"

season = AniworldSeason(season_url)

print("=== SEASON INFO ===")
print("URL:", season.url)
print("Are Movies:", season.are_movies)
print("Season Number:", season.season_number)
print("Episode Count:", season.episode_count)
print("Episodes:", season.episodes)
print("Languages:", season.episode_languages)
print()

print("=== SERIES INFO ===")
print("Title:", season.series.title)
print()

# season.download()
# season.watch()
# season.syncplay()
