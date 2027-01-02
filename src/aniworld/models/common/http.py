"""Thin HTTP helpers shared by the scraping models.

They wrap the project's GLOBAL_SESSION so every site model fetches pages with
the same browser-like headers and DoH resolver, and adds an opt-in captcha
check that raises a readable error instead of silently parsing a challenge
page.
"""

import os
import re
from urllib.parse import urljoin, urlsplit

from ...config import GLOBAL_SESSION, new_http_session

_CHALLENGE_STATUSES = (403, 429, 503)
_CAPTCHA_HINTS = (
    "cf-challenge",
    "captcha",
    "just a moment",
    "verifizierung",
    "verification required",
    "attention required",
)
PLAYER_ACCOUNT_SETTINGS = {
    "aniworld.to": "ANIWORLD_ANIWORLD_REMEMBER_TOKEN",
    "serienstream.to": "ANIWORLD_SERIENSTREAM_REMEMBER_TOKEN",
}


class CaptchaRequired(RuntimeError):
    """Raised when a page looks like a Cloudflare / captcha challenge."""


class PlayerLinkGone(RuntimeError):
    """The site's own player endpoint returned HTTP 410."""


class PlayerBrowserRequired(CaptchaRequired):
    """A recognized player check needs the site's browser verification flow."""


class PlayerVerificationTimeout(TimeoutError):
    """The user did not complete verification within the manual wait."""


def raise_for_hoster_status(response):
    """Raise for a hoster's HTTP error, except its Cloudflare bot challenge.

    Callers only need the hoster's URL. A challenge (e.g. Doodstream's 403 to
    this session) says nothing about the video, and the extractor fetches the
    page itself with a client the hoster accepts.
    """
    if (
        getattr(response, "status_code", None) in _CHALLENGE_STATUSES
        and response.headers.get("cf-mitigated") == "challenge"
    ):
        return
    response.raise_for_status()


def raise_for_gone_player_link(response, requested_url):
    """Distinguish a gone first-party player link from a hoster's HTTP error."""
    if getattr(response, "status_code", None) != 410:
        return
    requested = urlsplit(requested_url)
    final = urlsplit(response.url or requested_url)
    if requested.path == final.path == "/r" and requested.hostname == final.hostname:
        raise PlayerLinkGone("The site's player link is no longer available (HTTP 410)")


def _raise_for_player_status(response, requested_url):
    """Distinguish AniWorld's browser check from an ordinary access denial."""
    raise_for_gone_player_link(response, requested_url)
    target = urlsplit(response.url or "")
    if (
        target.scheme == "https"
        and target.netloc.lower() in {"aniworld.to", "www.aniworld.to"}
        and target.path == "/r"
        and response.status_code in (200, 403, 503)
    ):
        html = (response.text or "").lower()
        if ("ddg-l10n-title" in html or "ddos-guard" in html) and (
            "checking your browser" in html or "ddg-img-loading" in html
        ):
            raise PlayerBrowserRequired("AniWorld requires a DDoS-Guard browser check")
    response.raise_for_status()


def _is_external_hoster(url, site_hosts):
    target = urlsplit(url)
    return (
        target.scheme in {"http", "https"}
        and target.hostname is not None
        and target.hostname.removeprefix("www.") not in site_hosts
    )


def get_public_player(url, *, site_hosts, timeout=15):
    """Follow a player link without account credentials, including returns to /r."""
    response = GLOBAL_SESSION.get(url, timeout=timeout)
    if _is_external_hoster(str(response.url or url), site_hosts):
        raise_for_hoster_status(response)
    else:
        _raise_for_player_status(response, url)
    return response


def get_saved_login_player(redirect_url, *, host, site_hosts, hoster_timeout=15):
    """Fetch the player using a cookie scoped to the first-party HTTPS request."""
    setting = PLAYER_ACCOUNT_SETTINGS[host]
    token = os.getenv(setting, "").strip()
    if not token:
        return None
    parsed = urlsplit(redirect_url)
    if (parsed.scheme, parsed.netloc, parsed.path) != ("https", host, "/r"):
        return None
    if not re.fullmatch(r"[A-Za-z0-9._~+/%=\-]+", token):
        raise ValueError(f"{setting} must contain only the cookie value")

    # Keep account state out of the shared session and out of redirects.
    with new_http_session(GLOBAL_SESSION.headers) as session:
        response = session.get(
            redirect_url,
            headers={"Cookie": f"remember_token={token}"},
            timeout=15,
            allow_redirects=False,
        )
    _raise_for_player_status(response, redirect_url)
    location = response.headers.get("Location") if response.is_redirect else None
    if location:
        hoster_url = urljoin(redirect_url, location)
        if _is_external_hoster(hoster_url, site_hosts):
            return get_public_player(
                hoster_url, site_hosts=site_hosts, timeout=hoster_timeout
            )
    raise CaptchaRequired(
        f"{host} did not return a hoster for the saved login. "
        f"Sign in again and update {setting}."
    )


def get_session():
    """Return the shared HTTP session."""
    return GLOBAL_SESSION


def is_captcha_page(html, status_code=200):
    if status_code in _CHALLENGE_STATUSES:
        return True
    lowered = (html or "")[:4000].lower()
    return any(hint in lowered for hint in _CAPTCHA_HINTS)


def get_html(url, headers=None, timeout=20, check_captcha=True):
    """Fetch HTML with the session's supported encodings unless overridden."""
    resp = GLOBAL_SESSION.get(url, headers=headers or {}, timeout=timeout)
    resp.raise_for_status()
    text = resp.text
    if check_captcha and is_captcha_page(text, resp.status_code):
        raise CaptchaRequired(f"captcha / challenge page for {url}")
    return text
