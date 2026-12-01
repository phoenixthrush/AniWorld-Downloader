"""Browser-assisted CAPTCHA solving and provider URL capture."""

import os
import queue
import random
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from niquests.cookies import create_cookie
from patchright.sync_api import Error

from ..logger import get_logger

logger = get_logger(__name__)
_local = threading.local()
_active_sessions = {}
_active_sessions_lock = threading.Lock()
_captcha_lock = threading.Lock()
_captcha_state_lock = threading.Lock()
_captcha_state = None
_on_captcha_start = None
_on_captcha_end = None


_CHALLENGE_HOSTS = ("challenges.cloudflare.com", "hcaptcha.com", "recaptcha.net")
_PROVIDER_HOSTS = (
    "voe.sx",
    "vidoza.net",
    "vidoza.to",
    "doodstream.com",
    "dood.to",
    "dood.watch",
    "playmogo.com",
    "filemoon.sx",
    "filemoon.to",
    "vidmoly.to",
    "vidmoly.net",
    "vidmoly.biz",
    "vidara.to",
)
_WIDGETS_JS = """() => {
    const widgets = [];
    const inModal = el => Boolean(el.closest('#playerPrepareModal'));
    const types = {
        turnstile: ['cf-turnstile-response', 'cloudflare.com', 'cf-turnstile'],
        hcaptcha: ['h-captcha-response', 'hcaptcha.com', 'h-captcha'],
        recaptcha: ['g-recaptcha-response', '/recaptcha/', 'g-recaptcha']
    };
    for (const [kind, [name, source, css]] of Object.entries(types)) {
        const inputs = [...document.querySelectorAll(`[name="${name}"]`)];
        const found = [...inputs, ...document.querySelectorAll(
            `iframe[src*="${source}"], .${css}`
        )];
        if (found.length) widgets.push({kind, ready: inputs.length > 0 &&
            inputs.every(input => Boolean(input.value.trim())),
            modal: found.every(inModal)});
    }
    for (const input of document.querySelectorAll('input[type="checkbox"]')) {
        const label = [...(input.labels || [])].map(el => el.textContent).join(' ');
        if (!input.disabled && /robot|roboter|human|mensch|captcha/i.test(label)) {
            widgets.push({kind: 'checkbox', ready: input.checked, modal: inModal(input)});
        }
    }
    for (const widget of document.querySelectorAll('altcha-widget')) {
        const payload = widget.querySelector('[name="altcha"]') || document.querySelector('[name="altcha"]');
        widgets.push({kind: 'altcha', ready: widget.getState?.() === 'verified' ||
            Boolean(payload?.value), modal: inModal(widget)});
    }
    // S.to activates verification areas before their widgets mount. The
    // inline display flag tracks activation even with Bootstrap's d-flex.
    const modal = document.querySelector('#playerPrepareModal');
    const modalWidgets = {
        turnstile: '.cf-turnstile, [name="cf-turnstile-response"], iframe[src*="cloudflare.com"]',
        altcha: 'altcha-widget'
    };
    for (const [kind, selector] of Object.entries(modalWidgets)) {
        const area = modal?.querySelector(`#player-prepare-${kind}`);
        if (area && !area.hidden && area.style.display !== 'none' &&
                area.getClientRects().length && !area.querySelector(selector)) {
            widgets.push({kind, ready: false, pending: true, modal: true});
        }
    }
    return widgets;
}"""
# Challenge iframes can sit inside closed shadow roots, which closest() and
# document queries cannot cross, so placement and token are read from the iframe.
_FRAME_WIDGET_JS = """(el, name) => {
    let modal = false;
    for (let node = el; node; node = node.parentElement || node.getRootNode().host) {
        if (node.id === 'playerPrepareModal') { modal = true; break; }
    }
    const root = el.getRootNode();
    const inputs = [root, root.host].flatMap(node =>
        node ? [...node.querySelectorAll(`[name="${name}"]`)] : []);
    return {modal, ready: inputs.length > 0 &&
        inputs.every(input => Boolean(input.value.trim()))};
}"""
_RESPONSE_INPUTS = {
    "turnstile": "cf-turnstile-response",
    "hcaptcha": "h-captcha-response",
    "recaptcha": "g-recaptcha-response",
}


def _captcha_timeout(default):
    """Use a positive timeout override, otherwise keep the flow's default."""
    try:
        seconds = int(os.getenv("ANIWORLD_CAPTCHA_TIMEOUT", ""))
    except ValueError:
        return default
    return seconds if seconds > 0 else default


def is_captcha_page(html: str, status_code: int = 200) -> bool:
    """Recognize challenge responses before falling back to Chromium."""
    markers = (
        "just a moment",
        "checking your browser",
        "enable javascript and cookies",
        "attention required",
        "cf-turnstile",
        "cf_chl_",
        "challenge-running",
        "cdn-cgi/challenge-platform",
        "challenges.cloudflare.com",
        "hcaptcha.com",
        "g-recaptcha",
        "altcha-widget",
        "player-prepare-turnstile",
        "<title>stream wird vorbereitet...</title>",
        "jschl-answer",
        "ddos protection by cloudflare",
    )
    return status_code in (403, 503) or any(x in html.lower() for x in markers)


def _challenge_kind(url):
    for kind, markers in {
        "turnstile": ("challenges.cloudflare.com", "cdn-cgi/challenge-platform"),
        "hcaptcha": ("hcaptcha.com",),
        "recaptcha": ("/recaptcha/", "recaptcha.net"),
    }.items():
        if any(marker in url.lower() for marker in markers):
            return kind
    return None


def _widgets(frame):
    widgets = frame.evaluate(_WIDGETS_JS, isolated_context=False)
    kinds = {widget["kind"] for widget in widgets}
    # A modal widget must not hide an outside one of the same kind.
    required = {widget["kind"] for widget in widgets if not widget.get("modal")}
    # Chromium exposes frames inside closed shadow roots through child_frames.
    for child in frame.child_frames:
        if child.is_detached():
            continue
        kind = _challenge_kind(child.url)
        if kind and kind not in required:
            try:
                state = child.frame_element().evaluate(
                    _FRAME_WIDGET_JS, _RESPONSE_INPUTS[kind]
                )
                modal, ready = bool(state["modal"]), bool(state["ready"])
            except Error:
                # Unknown placement stays required.
                modal = ready = False
            # A ready modal frame still reports a token hidden from document queries.
            if kind not in kinds or not modal or ready:
                widgets.append({"kind": kind, "ready": ready, "modal": modal})
                kinds.add(kind)
    return widgets


def _is_captcha_page_dom(page) -> bool:
    """Wait for the challenge to disappear, even with existing clearance cookies."""
    try:
        # DDoS-Guard (VOE) runs its JS challenge from /.well-known/ddos-guard/.
        if page.evaluate("""() => /just a moment|attention required|checking your browser|verifizierung|ddos-guard/i
            .test(document.title) || Boolean(document.querySelector(
                '#challenge-running, #cf-challenge-running, #challenge-form, '
                + 'script[src*="/.well-known/ddos-guard/"]'))"""):
            return True
        return any(_widgets(frame) for frame in page.frames)
    except Error:
        # Navigation can replace the document while it is being inspected.
        return True


class _ChallengeSolver:
    """Click checkbox widgets and leave image challenges available to the user."""

    def __init__(self, optional=()):
        self.clicked = {}
        # Optional widgets are still clicked but never block submitting.
        self.optional = frozenset(optional)

    def blocks(self, widget) -> bool:
        # Only widgets inside S.to's player modal can be optional.
        return not widget["ready"] and not (
            widget["kind"] in self.optional and widget.get("modal")
        )

    def optional_verified(self, widgets) -> bool:
        return any(
            w["ready"] and w["kind"] in self.optional and w.get("modal")
            for w in widgets
        )

    def ready_to_submit(self, page) -> bool:
        manual = os.getenv("ANIWORLD_CAPTCHA_MANUAL", "0").strip() == "1"
        widgets = []
        for frame in page.frames:
            try:
                current = _widgets(frame)
                widgets.extend(current)
                for widget in current:
                    if widget.get("pending"):
                        continue
                    kind = widget["kind"]
                    key = (frame, kind)
                    if widget["ready"]:
                        self.clicked.pop(key, None)
                        continue
                    last_click = self.clicked.get(key)
                    if manual or (
                        last_click is not None
                        and (kind != "turnstile" or time.monotonic() - last_click < 5)
                    ):
                        continue
                    clicked = False
                    if kind == "altcha":
                        clicked = frame.evaluate(
                            """() => {
                            let started = false;
                            for (const widget of document.querySelectorAll('altcha-widget')) {
                                if (typeof widget.verify !== 'function') continue;
                                if (widget.getState?.() !== 'verifying' &&
                                    widget.getState?.() !== 'verified') widget.verify();
                                started = true;
                            }
                            return started;
                        }""",
                            isolated_context=False,
                        )
                    elif kind == "checkbox":
                        for checkbox in frame.get_by_role("checkbox").all():
                            if checkbox.is_visible() and not checkbox.is_checked():
                                label = checkbox.get_attribute("aria-label") or ""
                                labels = checkbox.evaluate(
                                    "el => [...(el.labels || [])].map(x => x.textContent).join(' ')"
                                )
                                if any(
                                    word in (label + labels).lower()
                                    for word in (
                                        "robot",
                                        "roboter",
                                        "human",
                                        "mensch",
                                        "captcha",
                                    )
                                ):
                                    checkbox.check(timeout=1000)
                                    clicked = True
                    else:
                        for child in frame.child_frames:
                            if (
                                child.is_detached()
                                or _challenge_kind(child.url) != kind
                            ):
                                continue
                            element = child.frame_element()
                            element.scroll_into_view_if_needed(timeout=1000)
                            box = element.bounding_box()
                            # Larger frames contain image tasks, which need a user.
                            if (
                                box
                                and 40 <= box["height"] <= 100
                                and box["width"] >= 100
                            ):
                                page.mouse.click(
                                    box["x"] + 28 + random.randint(-3, 3),
                                    box["y"]
                                    + box["height"] / 2
                                    + random.randint(-3, 3),
                                )
                                clicked = True
                    if clicked:
                        self.clicked[key] = time.monotonic()
            except Error as exc:
                logger.debug("CAPTCHA widget changed during inspection: %s", exc)
                return False
        self.widgets = widgets
        return bool(widgets) and not any(self.blocks(w) for w in widgets)


class _BrowserHandle:
    def __init__(self, context, close):
        self.context = context
        self.close = close


def _launch_browser_context(runtime, offscreen=False):
    """Use a fresh headed Chromium context with the browser's native viewport."""
    from ..autodeps import (
        ensure_chromium_system_dependencies,
        ensure_ublock_lite,
        launch_ublock_context,
    )

    executable = runtime.chromium.executable_path
    if not Path(executable).is_file():
        raise RuntimeError(
            "Patchright's Chromium browser is missing. "
            "Run 'python -m patchright install chromium', then try again."
        )
    ensure_chromium_system_dependencies(executable)
    visible = os.getenv("ANIWORLD_CAPTCHA_VISIBLE", "auto").strip().lower()
    if visible in ("0", "1"):
        offscreen = visible == "0"
    args = ["--disable-dev-shm-usage"]
    if offscreen:
        args.append("--window-position=-32000,-32000")
    extension = ensure_ublock_lite()
    if extension:
        ublock = launch_ublock_context(
            runtime.chromium,
            extension,
            headless=False,
            args=args,
            no_viewport=True,
        )
        if ublock is not None:
            return _BrowserHandle(*ublock)
    browser = runtime.chromium.launch(headless=False, args=args)
    try:
        context = browser.new_context(no_viewport=True)
    except Exception:
        browser.close()
        raise
    return _BrowserHandle(context, browser.close)


def _sync_session_user_agent(page):
    from ..config import GLOBAL_SESSION

    GLOBAL_SESSION.headers["User-Agent"] = page.evaluate("navigator.userAgent")


def _attach_debug_listeners(page):
    """Log browser errors when CAPTCHA debugging is enabled."""
    if os.getenv("ANIWORLD_CAPTCHA_DEBUG_LOG", "0").strip() != "1":
        return

    def console(event):
        if event["type"] in ("warning", "error"):
            message = " ".join(
                str(arg.get("value", arg.get("description", "")))
                for arg in event["args"]
            )
            logger.warning("CAPTCHA browser %s: %s", event["type"], message)

    def page_error(event):
        details = event["exceptionDetails"]
        message = details.get("exception", {}).get("description") or details["text"]
        logger.warning("CAPTCHA page error: %s", message)

    # Patchright normally leaves Runtime events disabled.
    debug = page.context.new_cdp_session(page)
    debug.on("Runtime.consoleAPICalled", console)
    debug.on("Runtime.exceptionThrown", page_error)
    debug.send("Runtime.enable")
    page.on(
        "requestfailed",
        lambda request: logger.warning(
            "CAPTCHA request failed: %s (%s)", request.url, request.failure
        ),
    )


@contextmanager
def _browser(url, offscreen=True):
    from patchright.sync_api import sync_playwright

    from ..autodeps import _ensure_xvfb, ensure_patchright_chromium

    ensure_patchright_chromium()
    _ensure_xvfb()
    with sync_playwright() as runtime:
        handle = _launch_browser_context(runtime, offscreen=offscreen)
        try:
            _inject_session_cookies(handle.context, url)
            page = handle.context.new_page()
            _attach_debug_listeners(page)
            _sync_session_user_agent(page)
            yield handle.context, page
        finally:
            handle.close()


def _export_session_cookies(context):
    """Copy browser cookies with their domain, path and expiry intact."""
    from ..config import GLOBAL_SESSION

    for item in context.cookies():
        expires = item.get("expires", -1)
        cookie = create_cookie(
            item["name"],
            item["value"],
            domain=item["domain"],
            path=item.get("path", "/"),
            secure=item.get("secure", False),
            expires=int(expires) if expires > 0 else None,
            discard=expires <= 0,
            rest={"HttpOnly": item.get("httpOnly", False)},
        )
        cookie.domain_specified = cookie.domain_initial_dot
        GLOBAL_SESSION.cookies.set_cookie(cookie)


def _inject_session_cookies(context, url):
    """Copy only unexpired cookies belonging to the requested host."""
    from ..config import GLOBAL_SESSION

    host = urlparse(url).hostname
    existing = {(c["domain"], c.get("path", "/"), c["name"]) for c in context.cookies()}
    cookies = []
    for item in GLOBAL_SESSION.cookies:
        domain = item.domain.lstrip(".")
        if not domain or item.is_expired() or not host:
            continue
        if host != domain and not (
            item.domain_specified and host.endswith("." + domain)
        ):
            continue
        browser_domain = "." + domain if item.domain_specified else domain
        if (browser_domain, item.path or "/", item.name) in existing:
            continue
        cookie = {
            "name": item.name,
            "value": item.value,
            "domain": browser_domain,
            "path": item.path or "/",
            "secure": item.secure,
        }
        if item.expires is not None:
            cookie["expires"] = item.expires
        cookies.append(cookie)
    if cookies:
        context.add_cookies(cookies)


class CaptchaSession:
    """Exchange screenshots and clicks with the queue page."""

    def __init__(self):
        self.screenshot = b""
        self.lock = threading.Lock()
        self.clicks = queue.Queue()
        self.done = False
        self.result_url = None

    def get_screenshot(self):
        with self.lock:
            return self.screenshot

    def enqueue_click(self, x, y):
        self.clicks.put((x, y))

    def update(self, page):
        while True:
            try:
                x, y = self.clicks.get_nowait()
            except queue.Empty:
                break
            page.mouse.click(x, y)
        try:
            # The queue sends clicks in image pixels, which must match page.mouse.
            screenshot = page.screenshot(
                type="jpeg", quality=65, scale="css", timeout=3000
            )
            with self.lock:
                self.screenshot = screenshot
        except Error as exc:
            logger.debug("CAPTCHA screenshot unavailable: %s", exc)


def get_captcha_status():
    with _captcha_state_lock:
        return dict(_captcha_state) if _captcha_state else None


def _notify(callback, *args):
    if callback:
        try:
            callback(*args)
        except Exception:
            logger.exception("Could not update CAPTCHA queue status")


@contextmanager
def _solving(url):
    global _captcha_state

    with _captcha_lock:
        queue_id = getattr(_local, "queue_id", None)
        session = CaptchaSession() if queue_id is not None else None
        with _captcha_state_lock:
            _captcha_state = {"url": url, "started_at": time.time(), "solved": False}
        if session:
            with _active_sessions_lock:
                _active_sessions[queue_id] = session
            _notify(_on_captcha_start, queue_id, url)
        logger.info("Opening CAPTCHA browser for %s", url)
        try:
            yield session
        finally:
            if session:
                session.done = True
                _notify(_on_captcha_end, queue_id)
                with _active_sessions_lock:
                    _active_sessions.pop(queue_id, None)
            with _captcha_state_lock:
                _captcha_state = None


def _is_provider_url(candidate, source):
    from ..config import STO_ALL_HOSTS

    parsed = urlparse(candidate)
    host = (parsed.hostname or "").removeprefix("www.")
    source_host = (urlparse(source).hostname or "").removeprefix("www.")
    if source_host in STO_ALL_HOSTS and host in STO_ALL_HOSTS:
        return False
    return (
        parsed.scheme in ("http", "https")
        and bool(host)
        and host != source_host
        and not any(host == x or host.endswith("." + x) for x in _CHALLENGE_HOSTS)
        and "recaptcha" not in parsed.path
        and "cdn-cgi/challenge-platform" not in parsed.path
    )


def _extract_iframe_url(page, current_url):
    frames = sorted(page.frames, key=lambda frame: frame.name != "player-iframe")
    for frame in frames:
        if _is_provider_url(frame.url, current_url):
            return frame.url
    return current_url


def _provider_result(context, source, submitted, existing_frames):
    for tab in context.pages:
        if _is_provider_url(tab.url, source):
            host = urlparse(tab.url).hostname
            if submitted or any(
                host == x or host.endswith("." + x) for x in _PROVIDER_HOSTS
            ):
                return tab.url
        for frame in tab.frames:
            if _is_provider_url(frame.url, source):
                host = urlparse(frame.url).hostname
                if (
                    frame.name == "player-iframe"
                    or (submitted and frame.url not in existing_frames)
                    or any(host == x or host.endswith("." + x) for x in _PROVIDER_HOSTS)
                ):
                    return frame.url
    return None


def _click_submit_button(page):
    for frame in page.frames:
        buttons = frame.locator(
            'button[type="submit"], input[type="submit"], button:has-text("Weiter")'
        )
        for button in buttons.all():
            if button.is_visible() and button.is_enabled():
                # Dispatch the site's click handler without hitting ad overlays.
                button.evaluate("button => button.click()")
                return True
    return False


def _solve(url, prepare=None, timeout=300, optional_widgets=(), html=False):
    timeout = _captcha_timeout(timeout)
    with (
        _solving(url) as session,
        _browser(url, offscreen=session is not None) as (context, page),
    ):
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        submitted = False
        challenge_submitted = False
        # Whether an optional modal widget was verified at the last Weiter or recheck.
        optional_verified = None
        clicking_widget = False
        existing_frames = set()

        def close_popup(tab):
            if not submitted or clicking_widget:
                tab.close()

        context.on("page", close_popup)
        if prepare:
            prepare(page)
        deadline = time.monotonic() + timeout
        solver = _ChallengeSolver(optional=optional_widgets)
        while time.monotonic() < deadline:
            if session:
                session.update(page)
            # HTML comes from the main page, so another tab or frame cannot
            # signal that this document is ready.
            result = None
            if not html:
                result = _provider_result(context, url, submitted, existing_frames)
            if not result and not prepare and not _is_captcha_page_dom(page):
                result = page.url
            if result:
                content = None
                if html:
                    try:
                        content = page.content()
                    except Error:
                        # The page is still navigating; read it on the next pass.
                        page.wait_for_timeout(500)
                        continue
                _export_session_cookies(context)
                if session:
                    session.result_url = result
                return content if html else result
            try:
                retry = False
                if prepare and challenge_submitted:
                    widgets = [w for frame in page.frames for w in _widgets(frame)]
                    # The modal can start another verification after a submission.
                    challenge_submitted = not any(solver.blocks(w) for w in widgets)
                    verified = solver.optional_verified(widgets)
                    # A manually verified Turnstile needs one more Weiter.
                    retry = (
                        challenge_submitted and verified and optional_verified is False
                    )
                    # Keep the verified retry pending until Weiter is clicked.
                    if not retry:
                        optional_verified = verified
                initial_continue = (
                    prepare is not None
                    and not submitted
                    and not _is_captcha_page_dom(page)
                )
                ready = False
                if not challenge_submitted and not initial_continue:
                    clicking_widget = True
                    ready = solver.ready_to_submit(page)
                if initial_continue or ready or retry:
                    clicking_widget = False
                    existing_frames = {frame.url for frame in page.frames}
                    # A popup may open synchronously inside the click handler.
                    submitted = True
                    try:
                        submitted = _click_submit_button(page)
                        if ready:
                            challenge_submitted = submitted
                            optional_verified = solver.optional_verified(solver.widgets)
                        elif retry and submitted:
                            optional_verified = True
                    except Error:
                        submitted = False
                        raise
            except Error as exc:
                logger.debug("CAPTCHA document changed during interaction: %s", exc)
            page.wait_for_timeout(500)
        logger.warning("CAPTCHA timed out after %ss: %s", timeout, url)
        return None


def solve_captcha(url: str):
    """Solve checkbox challenges, with a visible browser or queue interaction."""
    return _solve(url)


def solve_captcha_page(url: str):
    """Solve a challenge like solve_captcha and return the page HTML the browser got.

    For hosts like VOE's DDoS-Guard, whose clearance a plain HTTP client cannot
    reuse even with the browser's cookies and User-Agent.
    """
    return _solve(url, html=True)


def is_player_bridge(html):
    """Whether an episode's redirect must run in its own player page."""
    return bool(re.search(r"""\btype\s*:\s*['"]frameBridge['"]""", html or ""))


def _player_selection(page):
    """Read which host and track the site's player iframe is loading."""
    selection = page.evaluate(
        """() => {
            const player = document.querySelector('#player-iframe[src]');
            if (!player) return null;
            const button = [...document.querySelectorAll(
                'button[data-play-url][data-provider-name][data-language-id]'
            )]
                .find(option => new URL(option.dataset.playUrl, document.baseURI).href === player.src);
            return button ? [button.dataset.providerName.toLowerCase(), button.dataset.languageId] : null;
        }"""
    )
    return tuple(selection) if selection else None


def wait_for_player(url, provider, language, language_id):
    """Wait for the requested host and track to open in the site's player."""
    from ..models.common.common import DownloadCancelled, _force_cancel_requested

    logger.info(
        "Choose %s (%s) and complete verification in the browser", provider, language
    )
    with (
        _solving(url) as session,
        _browser(url, offscreen=session is not None) as (context, page),
    ):
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        deadline = time.monotonic() + _captcha_timeout(120)
        expected = (provider.lower(), language_id)
        selected = previous_url = stale_url = None
        while time.monotonic() < deadline:
            if session and _force_cancel_requested():
                raise DownloadCancelled("Download cancelled")
            if session:
                session.update(page)
            try:
                choice = _player_selection(page)
            except Error:
                # The document can change while the player is opening.
                choice = None
            if choice and choice != selected:
                selected = choice
                stale_url = previous_url
            result = _provider_result(context, url, False, ())
            if selected == expected and result and result != stale_url:
                _export_session_cookies(context)
                if session:
                    session.result_url = result
                return result
            previous_url = result
            page.wait_for_timeout(500)
    raise TimeoutError(f"Player verification did not finish for {url}")


def solve_sto_modal(episode_url, provider_name, language_label, redirect_url=None):
    """Open S.to's player modal and wait for any active verification."""

    def prepare(page):
        clicked = page.evaluate(
            """({redirect, provider, language}) => {
            const target = redirect ? new URL(redirect).pathname + new URL(redirect).search : null;
            for (const button of document.querySelectorAll('[data-play-url]')) {
                const matches = target ? button.dataset.playUrl === target :
                    button.dataset.providerName === provider && button.dataset.languageLabel === language;
                if (matches) { button.click(); return true; }
            }
            return false;
        }""",
            {
                "redirect": redirect_url,
                "provider": provider_name,
                "language": language_label,
            },
        )
        if not clicked and redirect_url:
            page.goto(redirect_url, wait_until="domcontentloaded", timeout=30000)
        elif not clicked:
            raise RuntimeError(
                f"S.to player button not found for {provider_name} ({language_label})"
            )

    # S.to accepts Weiter without a solved Turnstile; ALTCHA still has to pass.
    return _solve(
        episode_url, prepare=prepare, timeout=90, optional_widgets=("turnstile",)
    )


def playwright_get_page_url(url: str) -> str:
    result = solve_captcha(url)
    if result is None:
        raise TimeoutError(f"CAPTCHA did not finish for {url}")
    return result


def playwright_get_iframe_url(url: str, timeout: int = 20) -> str:
    with _browser(url) as (context, page):
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = _extract_iframe_url(page, url)
            if result != url:
                _export_session_cookies(context)
                return result
            page.wait_for_timeout(500)
    return url


def playwright_get_hanime_manifest_token(url: str, timeout: int = 15) -> str:
    """Capture the token returned by Hanime's player authentication request."""
    token = None
    challenge_timeout = _captcha_timeout(300)
    with (
        _solving(url) as session,
        _browser(url, offscreen=session is not None) as (context, page),
    ):

        def capture(response):
            nonlocal token
            if (
                response.status == 200
                and urlparse(response.url).hostname == "auth.hanime.tv"
            ):
                token = response.header_value("x-token") or token

        page.on("response", capture)
        try:
            page.goto(
                url, wait_until="domcontentloaded", timeout=max(1, timeout) * 1000
            )
        except Error:
            if not token:
                raise
        deadline = time.monotonic() + challenge_timeout
        solver = _ChallengeSolver()
        while not token and time.monotonic() < deadline:
            if session:
                session.update(page)
            if _is_captcha_page_dom(page) and solver.ready_to_submit(page):
                _click_submit_button(page)
            page.wait_for_timeout(500)
        if not token:
            raise TimeoutError(
                f"Hanime player handshake timed out after {challenge_timeout}s"
            )
        _export_session_cookies(context)
    return token
