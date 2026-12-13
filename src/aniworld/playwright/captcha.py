"""Browser-assisted CAPTCHA solving and provider URL capture."""

import json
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

    def ready_to_submit(self, page, frames=None) -> bool:
        manual = os.getenv("ANIWORLD_CAPTCHA_MANUAL", "0").strip() == "1"
        widgets = []
        self.widgets = None
        for frame in page.frames if frames is None else frames:
            try:
                current = _widgets(frame)
                if (
                    frames is not None
                    and frame == page.main_frame
                    and any(not widget.get("modal") for widget in current)
                ):
                    # The episode page can have unrelated controls outside the dialog.
                    return False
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
                    elif frames is None:
                        # A scoped player action must not click into embedded pages.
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


def _browser_offscreen(default):
    visible = os.getenv("ANIWORLD_CAPTCHA_VISIBLE", "auto").strip()
    return visible == "0" if visible in ("0", "1") else default


def _launch_browser_context(runtime, offscreen=False, *, profile=None):
    """Use headed Chromium with its native viewport and an optional private profile."""
    from ..autodeps import (
        ensure_chromium_system_dependencies,
        ensure_ublock_lite,
        launch_ublock_context,
    )

    executable = runtime.chromium.executable_path
    if not Path(executable).is_file():
        raise RuntimeError(
            "Patchright's Chromium browser is missing. "
            "Run 'python -m patchright install chromium --no-shell', then try again."
        )
    ensure_chromium_system_dependencies(executable)
    args = ["--disable-dev-shm-usage"]
    if _browser_offscreen(offscreen):
        args.append("--window-position=-32000,-32000")
    if profile is not None:
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    extension = ensure_ublock_lite()
    if extension:
        ublock = launch_ublock_context(
            runtime.chromium,
            extension,
            profile=profile,
            headless=False,
            args=args,
            no_viewport=True,
        )
        if ublock is not None:
            return _BrowserHandle(*ublock)
    if profile is not None:
        context = runtime.chromium.launch_persistent_context(
            profile, headless=False, args=args, no_viewport=True, timeout=30_000
        )
        return _BrowserHandle(context, context.close)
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
def _browser(url, offscreen=True, *, profile=None):
    from patchright.sync_api import sync_playwright

    from ..autodeps import _ensure_xvfb, ensure_patchright_chromium

    ensure_patchright_chromium()
    _ensure_xvfb()
    with sync_playwright() as runtime:
        handle = _launch_browser_context(runtime, offscreen=offscreen, profile=profile)
        try:
            if profile is None:
                _inject_session_cookies(handle.context, url)
            page = handle.context.new_page()
            _attach_debug_listeners(page)
            if profile is None:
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


def _click_submit_button(page, frames=None, *, modal=False):
    selector = 'button[type="submit"], input[type="submit"], button:has-text("Weiter")'
    if frames is not None:
        # A player document can also contain unrelated forms or external form owners.
        scope = "#playerPrepareModal " if modal else ""
        selector = (
            f'{scope}button:has-text("Weiter"):not([form]):not([formaction])'
            ":not(form:not(#player-prepare-form) button)"
        )
    for frame in page.frames if frames is None else frames:
        buttons = frame.locator(selector)
        for button in buttons.all():
            if button.is_visible() and button.is_enabled():
                if (
                    frames is not None
                    and button.inner_text(timeout=500).strip() != "Weiter"
                ):
                    continue
                # Dispatch the site's click handler without hitting ad overlays.
                button.evaluate("button => button.click()")
                return True
    return False


def _solve(
    url, prepare=None, timeout=300, optional_widgets=(), html=False, *, timeout_hint=""
):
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
        logger.warning(
            "CAPTCHA timed out after %ss for %s.%s", timeout, url, timeout_hint
        )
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


def _on_episode_page(page, source):
    """The same provider and language can be selected on a different episode."""
    current = urlparse(page.url)
    return (
        current.scheme == source.scheme
        and current.netloc.lower().removeprefix("www.")
        == source.netloc.lower().removeprefix("www.")
        and current.path.rstrip("/") == source.path.rstrip("/")
    )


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
            return button ? [button.dataset.providerName.toLowerCase(), button.dataset.languageId, player.src] : null;
        }"""
    )
    return tuple(selection) if selection else None


def _select_player_option(page, provider, language_id, clicked):
    """Choose one visible player control per poll, letting the site update first."""
    from ..config import is_sto_host

    sto = is_sto_host(page.url)
    dialogs = page.locator(
        'dialog[open]:visible, [aria-modal="true"]:visible, .modal.show:visible'
    )
    dialog_count = dialogs.count()
    if dialog_count and (
        not sto
        or dialog_count != 1
        or dialogs.get_attribute("id", timeout=500) != "playerPrepareModal"
    ):
        return
    option = page.locator(
        f"button[data-play-url][data-provider-name={json.dumps(provider)} i]"
        f"[data-language-id={json.dumps(language_id)}]:enabled"
        + ('[type="button"]' if sto else "")
    )
    if option.count() != 1:
        return

    if dialog_count:
        # SerienStream can open the default player's dialog before we select
        # a host. Dismiss it only for a known, visible alternative. Bootstrap
        # can ignore a dismissal during the opening transition, so retry once.
        choice = _player_selection(page)
        if (
            not choice
            or choice[:2] == (provider.lower(), language_id)
            or not option.is_visible()
            or clicked.count("dismiss") >= 2
        ):
            return
        close = page.locator(
            '#playerPrepareModal.show button.btn-close[type="button"]'
            '[data-bs-dismiss="modal"]:visible:enabled'
        )
        if close.count() == 1:
            close.evaluate("button => button.click()", timeout=500)
            clicked.append("dismiss")
        return

    # SerienStream shows the buttons directly. AniWorld filters its dropdown by track.
    step, control = "provider", option
    if not option.is_visible():
        track = option.get_attribute("data-track-key", timeout=500)
        if not track:
            return
        language = page.locator(
            f"button[data-track-key={json.dumps(track)}]:not([data-play-url]):not(.active)"
        )
        if language.is_visible():
            step, control = "language", language
        else:
            menu = page.locator(".dropdown").filter(has=option)
            step, control = "menu", menu.locator('button[data-bs-toggle="dropdown"]')
    # AniWorld can restore the default language during startup. Retry only that
    # control once, while the requested language is still inactive.
    retry_language = step == "language" and clicked == ["language"]
    if (step not in clicked or retry_language) and control.is_visible():
        if sto and step == "provider":
            # Use the button's own handler, as for Weiter, to avoid ad overlays.
            control.evaluate("button => button.click()", timeout=500)
        else:
            control.click(timeout=500)
        clicked.append(step)


def _track_player_navigation(page, source):
    """Keep the initiating player link attached to each committed frame URL."""
    parsed_source = urlparse(source)
    host = (parsed_source.hostname or "").removeprefix("www.")
    request_links = {}
    pending = {}
    committed = {}
    blocked = {}

    def request_started(request):
        if not request.is_navigation_request():
            return
        try:
            frame = request.frame
        except Error:
            return
        if frame.parent_frame != page.main_frame:
            return
        blocked.pop(frame, None)
        previous = request.redirected_from
        target = urlparse(request.url)
        if previous is not None:
            link = request_links.pop(previous, None)
        elif (
            request.method == "GET"
            and target.scheme == parsed_source.scheme
            and (target.hostname or "").removeprefix("www.") == host
            and target.path == "/r"
            and target.query
        ):
            link = request.url
        else:
            # A committed bridge page can submit its form or open the hoster.
            link = committed.get(frame)
        request_links[request] = link
        pending[frame, request.url] = link

    def request_failed(request):
        link = request_links.pop(request, None)
        if (
            link
            and request.redirected_from is not None
            and request.failure == "net::ERR_BLOCKED_BY_RESPONSE"
            and _is_provider_url(request.url, source)
        ):
            blocked[request.frame] = link

    def frame_navigated(frame):
        committed[frame] = pending.pop((frame, frame.url), None)

    page.on("request", request_started)
    page.on("requestfailed", request_failed)
    page.on("framenavigated", frame_navigated)
    return committed, blocked


def _player_bridge_frames(frame, source):
    """Only interact with the site's selected player, never a hoster or ad."""
    current = urlparse(frame.url)
    if (
        current.scheme != source.scheme
        or current.netloc.lower().removeprefix("www.")
        != source.netloc.lower().removeprefix("www.")
        or current.path.rstrip("/") != "/r"
    ):
        return []
    return [frame]


class _PlayerChallenge:
    """Advance a player bridge while its verification widgets change."""

    def __init__(self):
        self.solver = _ChallengeSolver(optional=("turnstile",))
        self.submitted = False
        self.optional_verified = None
        self.required = frozenset()

    def advance(self, page, frames, *, modal=False):
        ready = self.solver.ready_to_submit(page, frames)
        widgets = self.solver.widgets
        if widgets is None:
            return
        blocked = any(self.solver.blocks(widget) for widget in widgets)
        verified = self.solver.optional_verified(widgets)
        required = frozenset(
            widget["kind"]
            for widget in widgets
            if not (widget["kind"] in self.solver.optional and widget.get("modal"))
        )
        if blocked:
            self.submitted = False
            return
        retry = self.submitted and (
            (verified and self.optional_verified is False)
            or bool(required - self.required)
        )
        if (
            (not self.submitted and (ready or not widgets)) or retry
        ) and _click_submit_button(page, frames[:1], modal=modal):
            self.submitted = True
            self.optional_verified = verified
            self.required = required


def _player_login_hint(url):
    from ..config import is_sto_host
    from ..models.common.http import PLAYER_ACCOUNT_SETTINGS

    host = "serienstream.to" if is_sto_host(url) else urlparse(url).hostname
    host = (host or "").removeprefix("www.")
    setting = PLAYER_ACCOUNT_SETTINGS.get(host)
    if not setting or os.getenv(setting, "").strip():
        return ""
    return (
        f" To use your account on {host}, set {setting} to your "
        "remember_token cookie value in .env."
    )


def _player_login_destination(url, host):
    current = urlparse(url)
    return (
        current.scheme == "https"
        and (current.hostname or "").removeprefix("www.") == host
        and current.path.rstrip("/") != "/login"
    )


def _player_remember_token(context, host):
    return next(
        (
            cookie["value"]
            for cookie in context.cookies(f"https://{host}/r")
            if cookie["name"] == "remember_token"
            and cookie["domain"].lstrip(".") == host
            and cookie["value"]
        ),
        None,
    )


def _wait_for_player_login(context, page, host):
    previous_token = _player_remember_token(context, host)
    response = page.goto(
        f"https://{host}/login", wait_until="domcontentloaded", timeout=30000
    )
    # Both sites redirect users with a valid saved session away from /login.
    if (
        response is not None
        and response.ok
        and response.request.redirected_from is not None
        and _player_login_destination(response.url, host)
        and _player_remember_token(context, host)
    ):
        return True

    deadline = time.monotonic() + _captcha_timeout(120)
    while time.monotonic() < deadline:
        if _player_login_destination(page.url, host):
            token = _player_remember_token(context, host)
            if token and token != previous_token:
                return True
        page.wait_for_timeout(500)
    return False


def _player_timeout(url, message, hidden_cli):
    from ..models.common.http import PlayerVerificationTimeout

    if hidden_cli:
        message += " Set ANIWORLD_CAPTCHA_VISIBLE=auto in .env to show the browser."
    message += _player_login_hint(url)
    logger.warning("%s", message)
    return PlayerVerificationTimeout(message)


def wait_for_player(url, provider, language, language_id):
    """Select the requested host and track and wait for the site to open them."""
    from ..config import ANIWORLD_CONFIG_DIR
    from ..extractors.common import ProviderUnavailable
    from ..models.common.common import DownloadCancelled, _force_cancel_requested
    from ..models.common.http import PLAYER_ACCOUNT_SETTINGS

    profile = None
    source = urlparse(url)
    host = (source.hostname or "").removeprefix("www.")
    queued = getattr(_local, "queue_id", None) is not None
    hidden_cli = not queued and _browser_offscreen(False)
    viewer = "the queue's CAPTCHA viewer" if queued else "the browser"
    if (
        os.getenv("ANIWORLD_BROWSER_SESSION", "0").strip() == "1"
        and source.scheme == "https"
        and host in PLAYER_ACCOUNT_SETTINGS
        and not queued
    ):
        profile = ANIWORLD_CONFIG_DIR / f"{host.split('.', 1)[0]}-browser-profile"
        logger.info("Sign in to %s in the browser if needed", host)
    logger.info(
        "Opening %s (%s). If prompted, complete verification in %s.",
        provider,
        language,
        viewer,
    )
    with (
        _solving(url) as session,
        _browser(url, offscreen=queued, profile=profile) as (
            context,
            page,
        ),
    ):
        if profile is not None and not _wait_for_player_login(context, page, host):
            raise _player_timeout(
                url, f"Browser sign-in timed out for {host}.", hidden_cli
            )
        player_links, blocked = _track_player_navigation(page, url)
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        deadline = time.monotonic() + _captcha_timeout(120)
        expected = (provider.lower(), language_id)
        auto_select = os.getenv("ANIWORLD_CAPTCHA_MANUAL", "0").strip() != "1"
        clicked = []
        selected = None
        last_choice = ()
        challenge = None
        challenge_key = None
        modal_challenge = None
        while time.monotonic() < deadline:
            if session and _force_cancel_requested():
                raise DownloadCancelled("Download cancelled")
            if session:
                session.update(page)
            if not _on_episode_page(page, source):
                selected = None
                last_choice = ()
                clicked.clear()
                challenge = challenge_key = modal_challenge = None
                page.wait_for_timeout(500)
                continue
            result = None
            try:
                choice = _player_selection(page)
                stable = choice == last_choice
                last_choice = choice
                if choice:
                    selected = choice
                if selected and selected[:2] == expected:
                    element = page.query_selector("#player-iframe")
                    if element is not None:
                        try:
                            frame = element.content_frame()
                            if frame is not None and blocked.get(frame) == selected[2]:
                                raise ProviderUnavailable(
                                    f"The browser blocked the embedded {provider} player"
                                )
                            if (
                                frame is not None
                                and player_links.get(frame) == selected[2]
                                and _is_provider_url(frame.url, url)
                            ):
                                result = frame.url
                            elif (
                                choice is not None
                                and frame is not None
                                and player_links.get(frame) == selected[2]
                            ):
                                frames = _player_bridge_frames(frame, source)
                                if frames:
                                    key = (frame, selected[2])
                                    if key != challenge_key:
                                        challenge = _PlayerChallenge()
                                        challenge_key = key
                                        modal_challenge = None
                                    challenge.advance(page, frames)
                                    if (
                                        page.locator(
                                            "#playerPrepareModal:visible"
                                        ).count()
                                        == 1
                                    ):
                                        if modal_challenge is None:
                                            modal_challenge = _PlayerChallenge()
                                        modal_challenge.advance(
                                            page, [page.main_frame], modal=True
                                        )
                                    else:
                                        modal_challenge = None
                        finally:
                            element.dispose()
                # The site can reset the initial selection while the player loads.
                elif auto_select and stable and "provider" not in clicked:
                    _select_player_option(page, provider, language_id, clicked)
            except Error:
                # The document can change while the player is opening.
                pass
            if result and _on_episode_page(page, source):
                if profile is None:
                    _export_session_cookies(context)
                if session:
                    session.result_url = result
                return result
            page.wait_for_timeout(500)
    raise _player_timeout(
        url,
        f"Player verification timed out for {url}. Retry and complete verification in {viewer}.",
        hidden_cli,
    )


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
        episode_url,
        prepare=prepare,
        timeout=90,
        optional_widgets=("turnstile",),
        timeout_hint=_player_login_hint(episode_url),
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
