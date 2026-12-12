"""Read the stream URL from Vixeo's public player configuration."""

import base64
import json
import re
from urllib.parse import urljoin, urlsplit

from ...config import GLOBAL_SESSION

_HOSTS = {"vixeo.io", "vixstream.app"}
_PLAYER_CONFIG = re.compile(
    r'<div\b(?=[^>]*\bid="streamsonic-player-root")[^>]*\bdata-config="([^"]+)"'
)


def is_vixeo_embed_url(url):
    try:
        parsed = urlsplit(url or "")
        return parsed.scheme == "https" and parsed.netloc.lower() in _HOSTS
    except ValueError:
        return False


def _get_player(embed_url):
    if not is_vixeo_embed_url(embed_url):
        raise ValueError("Invalid Vixeo embed URL")

    response = GLOBAL_SESSION.get(
        embed_url,
        headers={"Accept-Encoding": "gzip, deflate"},
        timeout=15,
        allow_redirects=False,
    )
    response.raise_for_status()
    return response


def get_direct_link_from_vixeo(embed_url):
    response = _get_player(embed_url)
    if response.is_redirect:
        response = _get_player(urljoin(embed_url, response.headers["Location"]))

    match = _PLAYER_CONFIG.search(response.text)
    if match is None:
        raise ValueError("Vixeo player configuration not found")

    try:
        config = json.loads(base64.b64decode(match[1], validate=True))
        # The player stores the source as reversed ASCII encoded in hex.
        source = config["source"].replace("|", "")
        stream_url = bytes.fromhex(source)[::-1].decode("ascii")
        stream = urlsplit(stream_url)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid Vixeo player configuration") from exc

    if stream.scheme != "https" or not stream.hostname:
        raise ValueError("Vixeo did not return a usable stream URL")
    return stream_url
