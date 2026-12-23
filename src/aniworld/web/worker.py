"""Background download worker.

One global thread processes the queue a single item at a time, so downloads
never fight over ffmpeg or the captcha browser.
"""

import json
import threading
import time

from ..logger import get_logger
from ..providers import normalize_url, resolve_provider
from . import db, paths, webhook
from .media import BADGE_ORDER, mangafire_format, provider_map
from .settings_store import english_sub_disabled

logger = get_logger(__name__)

# Queue language that downloads every language an episode offers
ALL_LANGUAGES = "All Languages"

_started = False
_start_lock = threading.Lock()

# How long to wait before looking at the queue again when it is empty.
IDLE_SECONDS = 3


def ensure_started():
    """Start the worker thread once per process."""
    global _started
    with _start_lock:
        if _started:
            return
        _started = True
    db.reset_stale_running()
    threading.Thread(target=_run, name="aniworld-queue", daemon=True).start()


def _claim_next():
    """Take the next queued item and mark it running, or None if busy/empty."""
    if db.get_running():
        return None
    item = db.get_next_queued()
    if not item:
        return None
    try:
        db.set_queue_status(item["id"], "running")
    except Exception:
        logger.exception("Could not mark queue item %s as running", item["id"])
        return None
    return item


def _run():
    finished = 0
    while True:
        item = None
        status = None
        try:
            item = _claim_next()
            if not item:
                finished = _after_item(None, finished)
                time.sleep(IDLE_SECONDS)
                continue
            status = _process(item)
        except Exception:
            logger.exception("Queue worker error")
            if item:
                try:
                    db.set_queue_status(item["id"], "failed")
                except Exception:
                    pass
            time.sleep(IDLE_SECONDS)
        finished = _after_item(status, finished)


def _after_item(status, finished):
    """Call the webhook once the queue runs dry, if anything finished on the way.

    `finished` counts the items that completed since the queue was last empty.
    A queue that only held failed or cancelled items has nothing new on disk,
    so it does not call the webhook. Returns the new count. Never raises, the
    worker thread must survive anything that goes wrong here.
    """
    if status == "completed":
        finished += 1
    if not finished:
        return 0
    try:
        if db.get_next_queued() or db.get_running():
            return finished
    except Exception:
        logger.exception("Could not check whether the queue is empty")
        return finished
    webhook.queue_finished(finished)
    return 0


def _episode_request(entry):
    """Normalise a queued entry into (url, extra episode kwargs)."""
    if not isinstance(entry, dict):
        return str(entry), {}

    url = (entry.get("url") or "").strip()
    extra = {}
    if entry.get("selected_pages") is not None:
        extra["selected_pages"] = entry["selected_pages"]
    if entry.get("series_url"):
        extra["_series_url"] = entry["series_url"]
    extra["_format"] = entry.get("mangafire_format", mangafire_format())
    return url, extra


def _build_episode(url, extra, item, selected_path):
    url = normalize_url(url)
    provider = resolve_provider(url)
    kwargs = {
        "url": url,
        "selected_language": item["language"],
        "selected_provider": item["provider"],
    }

    series = None
    if provider.name == "MangaFire":
        series_url = extra.get("_series_url") or url.rstrip("/").rsplit("/", 2)[0]
        series_url = normalize_url(series_url)
        try:
            series = provider.series_cls(url=series_url)
        except Exception:
            series = None
        kwargs["format"] = extra.get("_format") or mangafire_format()

    # MegaKino episodes build their own series context internally
    if series is not None and provider.name != "MegaKino":
        kwargs["series"] = series
    if "selected_pages" in extra:
        kwargs["selected_pages"] = extra["selected_pages"]
    if selected_path:
        kwargs["selected_path"] = selected_path

    return provider, provider.episode_cls(**kwargs)


def _captcha_hint(provider, error):
    """Kinox guards downloads with a captcha every visitor gets.

    Attach the title page so the UI can offer a "solve it, then retry" button.
    """
    try:
        from ..models.kinox.series import KINOX_CAPTCHA_MARKER, kinox_captcha_page_url

        if provider and provider.name == "Kinox" and KINOX_CAPTCHA_MARKER in str(error):
            return kinox_captcha_page_url
    except Exception:
        pass
    return None


def _download(queue_id, index, url, extra, item, selected_path, errors, language=None):
    """Download one episode of a queue item. Returns True when it worked."""
    from ..playwright import captcha

    provider = None
    try:
        db.update_queue_progress(queue_id, index, url)
        provider, episode = _build_episode(url, extra, item, selected_path)
        # Tells the captcha module to stream its browser into this queue item
        captcha._local.queue_id = queue_id
        try:
            episode.download()
        finally:
            captcha._local.queue_id = None
        return True
    except Exception as exc:
        captcha._local.queue_id = None
        # A force cancel kills the download on purpose. Whatever it raised
        # on the way down is the cancel, not a failure worth showing.
        if db.cancel_flags(queue_id)[1]:
            logger.info("Download of %s stopped by force cancel", url)
        else:
            logger.error("Download failed for %s: %s", url, exc)
            failure = {"url": url, "error": str(exc)}
            if language:
                failure["language"] = language
            page_url = _captcha_hint(provider, exc)
            if page_url:
                failure["captcha_url"] = page_url(url)
            errors.append(failure)
            db.update_queue_errors(queue_id, errors)
        return False


def _download_all_languages(queue_id, index, url, extra, item, errors):
    """Download an episode once per language it offers. Returns how many worked."""
    try:
        db.update_queue_progress(queue_id, index, url)
        # MegaKino and Filmo need a language they carry just to be built
        provider, episode = _build_episode(
            url, extra, dict(item, language="German Dub"), None
        )
        no_english_sub = english_sub_disabled()
        probes = {None: episode}
        if provider.name == "BurningSeries":
            # One page per language, and provider_data only reads its own page
            probes = {
                language: _build_episode(
                    url, extra, dict(item, language=language), None
                )[1]
                for language in BADGE_ORDER
                if not (no_english_sub and language == "English Sub")
            }
        offered = {}
        failures = []
        for language, probe in probes.items():
            try:
                offered.update(
                    provider_map(
                        getattr(probe, "provider_data", None),
                        drop_english_sub=no_english_sub,
                    )
                )
            except Exception as exc:
                if language is None:
                    raise
                logger.warning("%s probe failed for %s: %s", language, url, exc)
                failures.append({"url": url, "error": str(exc), "language": language})
        if failures and not db.cancel_flags(queue_id)[1]:
            errors.extend(failures)
            db.update_queue_errors(queue_id, errors)
        # Dubs first: in a shared file a later Dub only adds its audio, so a Sub
        # downloaded first would leave no video without burned-in subtitles
        languages = sorted(offered, key=lambda language: language.endswith(" Sub"))
        if not languages and not failures:
            raise ValueError("No downloadable languages found")
    except Exception as exc:
        if db.cancel_flags(queue_id)[1]:
            logger.info("Download of %s stopped by force cancel", url)
            return 0
        logger.error("Download failed for %s: %s", url, exc)
        errors.append({"url": url, "error": str(exc)})
        db.update_queue_errors(queue_id, errors)
        return 0

    downloaded = 0
    for language in languages:
        # A plain cancel still lets the whole episode finish, a force cancel does not
        if db.cancel_flags(queue_id)[1]:
            break
        # A fresh episode per language, so no cached path or stream carries over
        downloaded += _download(
            queue_id,
            index,
            url,
            extra,
            dict(item, language=language),
            paths.target_path(language, item.get("custom_path_id")),
            errors,
            language,
        )
    return downloaded


def _process(item):
    """Download every episode of a queue item. Returns its final status."""
    queue_id = item["id"]
    entries = json.loads(item["episodes"])
    selected_path = paths.target_path(item["language"], item.get("custom_path_id"))
    errors = []
    downloaded = 0

    for index, entry in enumerate(entries):
        url, extra = _episode_request(entry)
        if item["language"] == ALL_LANGUAGES:
            downloaded += _download_all_languages(
                queue_id, index, url, extra, item, errors
            )
        else:
            downloaded += _download(
                queue_id, index, url, extra, item, selected_path, errors
            )

        cancelled, forced = db.cancel_flags(queue_id)
        if cancelled:
            logger.info(
                "Download %s for queue item %s",
                "force cancelled" if forced else "cancelled",
                queue_id,
            )
            # a forced stop killed this episode part way, it does not count
            done = index if forced else index + 1
            db.update_queue_progress(queue_id, done, "")
            # asking to stop after the last episode still leaves everything on disk
            everything_done = not forced and done >= len(entries) and not errors
            status = "completed" if everything_done else "cancelled"
            db.set_queue_status(queue_id, status)
            if everything_done and item.get("source") == "discord":
                _notify_discord(item)
            return status

    db.update_queue_progress(queue_id, len(entries), "")
    status = "failed" if errors and not downloaded else "completed"
    db.set_queue_status(queue_id, status)

    if status == "completed" and item.get("source") == "discord":
        _notify_discord(item)
    return status


def _notify_discord(item):
    try:
        from .discord_bot import notify_completed

        media_type = "movie" if int(item.get("total_episodes") or 1) <= 1 else "series"
        notify_completed(
            item.get("title") or "Unknown",
            media_type,
            item.get("language") or "",
            item.get("discord_user_id"),
        )
    except Exception as exc:
        logger.info("Discord completion notice skipped: %s", exc)
