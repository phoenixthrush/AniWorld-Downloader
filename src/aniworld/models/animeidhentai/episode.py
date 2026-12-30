from ...config import ANIME_ID_HENTAI_EPISODE_PATTERN, Audio, Subtitles
from ..hentai_tv.episode import HentaiTVEpisode


class AnimeIDHentaiEpisode(HentaiTVEpisode):
    """AnimeID episode; its nhplayer extractor is shared with hentai.tv."""

    site_name = "animeidhentai.com"
    provider_name = "AnimeIDHentai"
    url_pattern = ANIME_ID_HENTAI_EPISODE_PATTERN

    # The site marks untranslated uploads "Raw": Japanese audio, no subtitles.
    @property
    def _is_raw(self):
        return self._metadata.get("language") == "Raw"

    @property
    def _default_language(self):
        return "Japanese" if self._is_raw else "English Sub"

    @property
    def _language_key(self):
        subtitles = Subtitles.NONE if self._is_raw else Subtitles.ENGLISH
        return (Audio.JAPANESE, subtitles)
