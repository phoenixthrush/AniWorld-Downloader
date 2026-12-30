"""Resolve Vidara's player API to its HLS stream."""

import re
from urllib.parse import urlsplit

from curl_cffi import requests

from ..common import ProviderUnavailable

_MIRROR = re.compile(
    r"""\bvar\s+MIRROR\s*=\s*['"](https://pioqthn\.com/e/([a-zA-Z0-9]+))['"]"""
)


def _check_response(response):
    if response.status_code == 429:
        raise ProviderUnavailable(
            "Vidara rate limit reached (HTTP 429), try again later"
        )
    response.raise_for_status()


def get_direct_link_from_vidara(embed_url):
    parsed = urlsplit(embed_url or "")
    if parsed.scheme != "https" or parsed.netloc.lower() not in {
        "vidara.to",
        "vidara.so",
        "vidaraa.cc",
        "odysseusa.cc",
    }:
        raise ValueError("Invalid Vidara embed URL")
    filecode = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if not filecode or not filecode.isalnum():
        raise ValueError("Invalid Vidara file code")

    with requests.Session(impersonate="chrome124") as session:
        page = session.get(embed_url, timeout=20)
        _check_response(page)

        # Vidara's player opens its mirror when reachable, otherwise it plays here.
        mirror = _MIRROR.search(page.text)
        if mirror and mirror[2] == filecode:
            try:
                player = session.get(mirror[1], timeout=5, allow_redirects=False)
            except requests.RequestsError:
                pass
            else:
                if player.status_code == 200:
                    embed_url = mirror[1]

        origin = f"https://{urlsplit(embed_url).netloc}"
        response = session.post(
            f"{origin}/api/stream",
            json={"filecode": filecode, "device": "web"},
            headers={"Origin": origin, "Referer": embed_url},
            timeout=20,
            allow_redirects=False,
        )
        _check_response(response)
        data = response.json()

    stream_url = data.get("streaming_url") if isinstance(data, dict) else None
    stream = urlsplit(stream_url if isinstance(stream_url, str) else "")
    if stream.scheme != "https" or not stream.hostname:
        raise ValueError("Vidara did not return a usable stream URL")
    return stream_url
