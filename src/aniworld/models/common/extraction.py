"""Shared helpers for reading episode players and resolving streams."""

from html.parser import HTMLParser

from ...config import Audio, Subtitles


class _TagParser(HTMLParser):
    def __init__(self, tag):
        super().__init__()
        self.tag = tag
        self.matches = []

    def handle_starttag(self, tag, attrs):
        if tag == self.tag:
            self.matches.append(dict(attrs))


def _tag_attributes(html, tag):
    parser = _TagParser(tag)
    parser.feed(html)
    parser.close()
    return parser.matches


def links_by_class(html, class_name):
    """Extract navigation links regardless of quoting and attribute order."""
    return [
        attrs["href"]
        for attrs in _tag_attributes(html, "a")
        if attrs.get("href") and class_name in (attrs.get("class") or "").split()
    ]


def player_buttons(html):
    """Read each hoster's link and attributes from its own button."""
    return [
        attrs
        for attrs in _tag_attributes(html, "button")
        if attrs.get("data-play-url") and attrs.get("data-provider-name")
    ]


def require_provider_link(episode):
    """Look up the selected language and hoster, raising when the link is missing."""
    language = episode.selected_language
    provider = episode.selected_provider
    link = episode.provider_link(language, provider)
    if link is None:
        raise ValueError(
            f"Language '{language}' with provider '{provider}' is not available for "
            f"episode: {episode.url}"
        )
    return link


def _dubbed_provider_bucket(episode):
    data = episode.provider_data or {}
    audio = (
        Audio.ENGLISH if episode.selected_language == "English Dub" else Audio.GERMAN
    )
    return data.get((audio, Subtitles.NONE)) or next(iter(data.values()), {})


def dubbed_provider_link(episode, language=None, provider=None):
    """Look up a hoster in a model that loads providers for its selected dub."""
    if provider is None:
        provider = episode.selected_provider
    bucket = _dubbed_provider_bucket(episode)
    return bucket.get(provider) or bucket.get(str(provider).upper())


def available_dubbed_providers(episode, language=None):
    return tuple(_dubbed_provider_bucket(episode))


def resolve_stream_url(episode):
    """Resolve a provider URL and reject missing extractors or empty results."""
    from ...extractors import provider_functions

    provider = episode.selected_provider
    extractor = provider_functions.get(f"get_direct_link_from_{provider.lower()}")
    if extractor is None:
        raise ValueError(f"The provider '{provider}' is not yet implemented.")
    # Keep extractor failures separate from a missing registry entry.
    stream = extractor(episode.provider_url)
    if not isinstance(stream, str) or not stream:
        raise ValueError(f"Provider {provider} returned no stream URL")
    return stream
