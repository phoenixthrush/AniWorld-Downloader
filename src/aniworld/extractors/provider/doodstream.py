import logging
import random
import re
import sys
import time
from urllib.parse import urljoin

from curl_cffi import CurlOpt, requests

try:
    from ...config import DEFAULT_USER_AGENT
except ImportError:
    from aniworld.config import DEFAULT_USER_AGENT

logger = logging.getLogger(__name__)

# -----------------------------
# Constants
# -----------------------------
DOODSTREAM_BASE_URL = "https://dood.li"
RANDOM_STRING_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
PASS_MD5_PATTERN = r"\$\.get\('([^']*\/pass_md5\/[^']*)'"
TOKEN_PATTERN = r"token=([a-zA-Z0-9]+)"
REQUEST_TIMEOUT = 15
REQUEST_ATTEMPTS = 3


# -----------------------------
# Helper Functions
# -----------------------------
def _get_headers(referer=None):
    """Return headers for Doodstream requests."""
    return {
        "User-Agent": DEFAULT_USER_AGENT,
        "Referer": referer or f"{DOODSTREAM_BASE_URL}/",
    }


def _extract_regex(pattern, content, name, url):
    """Extract a regex match or raise ValueError."""
    match = re.search(pattern, content)
    if not match:
        raise ValueError(f"{name} not found in {url}")
    return match.group(1)


def _generate_random_string(length=10):
    """Generate a random alphanumeric string."""
    return "".join(random.choices(RANDOM_STRING_CHARS, k=length))


def _doodstream_get(url, headers):
    """Fetch with Chrome's TLS fingerprint, which Cloudflare lets through."""
    # The hoster sometimes stalls a request without sending a byte while an
    # immediate retry answers in about a second.
    for attempt in range(1, REQUEST_ATTEMPTS + 1):
        try:
            resp = requests.get(
                url,
                headers=headers,
                impersonate="chrome",
                timeout=REQUEST_TIMEOUT,
                curl_options={
                    CurlOpt.PROTOCOLS_STR: "https",
                    CurlOpt.REDIR_PROTOCOLS_STR: "https",
                },
            )
            break
        except requests.exceptions.Timeout:
            if attempt == REQUEST_ATTEMPTS:
                raise
            logger.debug(
                "Doodstream request timed out, retrying (attempt %d/%d)",
                attempt + 1,
                REQUEST_ATTEMPTS,
            )
    resp.raise_for_status()
    return resp


def _get_pass_md5_url(embed_html, page_url):
    """Resolve the player link or report why the embed has no player."""
    match = re.search(PASS_MD5_PATTERN, embed_html)
    if match:
        return urljoin(page_url, match.group(1))

    title = re.search(r"<title>(.*?)</title>", embed_html, re.DOTALL | re.IGNORECASE)
    if title and title.group(1).strip().lower().startswith("video not found"):
        raise ValueError(f"Doodstream video not found: {page_url}")
    if "captcha-player" in embed_html:
        raise ValueError(f"Doodstream requires a CAPTCHA: {page_url}")
    raise ValueError(f"pass_md5 URL not found in {page_url}")


def _get_token(embed_html, page_url):
    """Extract the token from embed HTML."""
    return _extract_regex(TOKEN_PATTERN, embed_html, "token", page_url)


# -----------------------------
# Main Doodstream Functions
# -----------------------------
def get_direct_link_from_doodstream(embed_url):
    """Extract the direct video link from a Doodstream embed URL."""
    if not embed_url:
        raise ValueError("Embed URL cannot be empty")

    logger.info(f"Extracting Doodstream direct link from: {embed_url}")
    embed = _doodstream_get(embed_url, _get_headers(embed_url))
    embed_html, page_url = embed.text, str(embed.url)
    pass_md5_url = _get_pass_md5_url(embed_html, page_url)
    token = _get_token(embed_html, page_url)

    md5_resp = _doodstream_get(pass_md5_url, _get_headers(page_url))
    video_base_url = md5_resp.text.strip()
    if not video_base_url:
        raise ValueError(f"Empty video base URL returned from {pass_md5_url}")

    random_str = _generate_random_string(10)
    expiry = int(time.time())
    direct_link = f"{video_base_url}{random_str}?token={token}&expiry={expiry}"

    logger.info("Successfully extracted Doodstream direct link")
    return direct_link


def get_preview_image_link_from_doodstream(embed_url):
    """Get the preview image URL from a Doodstream embed (not implemented)."""
    raise NotImplementedError("Preview image extraction is not implemented yet.")


if __name__ == "__main__":
    # Tested on 2026/11 -> WORKING
    # Example URLs: https://doodsearch.site

    # logging.basicConfig(level=logging.DEBUG)

    link = input("Enter Doodstream Link: ").strip()
    if not link:
        print("Error: No link provided")
        sys.exit(1)

    try:
        print("=" * 25)

        direct_link = get_direct_link_from_doodstream(link)
        print("Direct link:", direct_link)
        print("=" * 25)

        # Preview image extraction not yet implemented
        try:
            preview_img = get_preview_image_link_from_doodstream(link)
            print("Preview image:", preview_img)
        except NotImplementedError:
            print("Preview image: Not implemented")
        print("=" * 25)

        print(
            f"mpv --http-header-fields='Referer: {DOODSTREAM_BASE_URL}/' '{direct_link}'"
        )
        print("=" * 25)

    except Exception as e:
        print("Error:", e)
        sys.exit(1)
