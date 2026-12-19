"""Library endpoints. Each one loads exactly one level of the tree."""

import threading

from flask import abort, jsonify, request

from ...logger import get_logger
from .. import completeness, library
from ..settings_store import library_enabled

logger = get_logger(__name__)


def register(bp):
    bp.add_url_rule("/library/locations", view_func=library_locations)
    bp.add_url_rule("/library/titles", view_func=library_titles)
    bp.add_url_rule("/library/title", view_func=library_title)
    bp.add_url_rule("/library/delete", view_func=delete_library_item, methods=["POST"])
    bp.add_url_rule("/library/check", view_func=library_check, methods=["POST"])
    bp.add_url_rule("/library/check/status", view_func=library_check_status)


def _guard():
    if not library_enabled():
        abort(404)


def _location_args():
    path_id = request.args.get("path_id", "").strip()
    lang_folder = request.args.get("lang_folder", "").strip() or None
    return (int(path_id) if path_id.isdigit() else None), lang_folder


def library_locations():
    _guard()
    return jsonify(library.list_locations())


def library_titles():
    _guard()
    path_id, lang_folder = _location_args()
    try:
        return jsonify({"titles": library.list_titles_with_meta(path_id, lang_folder)})
    except library.LibraryError as exc:
        return jsonify({"error": str(exc)}), 400


def library_title():
    _guard()
    path_id, lang_folder = _location_args()
    folder = request.args.get("folder", "")
    if not folder:
        return jsonify({"error": "folder is required"}), 400
    try:
        return jsonify(library.read_title(folder, path_id, lang_folder))
    except library.LibraryError as exc:
        return jsonify({"error": str(exc)}), 400


def delete_library_item():
    _guard()
    data = request.get_json(silent=True) or {}
    folder = data.get("folder", "")
    if not folder:
        return jsonify({"error": "folder is required"}), 400

    # Only an omitted selection means the whole movie season.
    movie_id = data.get("movie_id")
    single_movie = (
        "movie_id" in data
        or "movie_path" in data
        or (data.get("season") == "movie" and "episode" in data)
    )
    if single_movie and (not isinstance(movie_id, str) or not movie_id):
        return jsonify({"error": "Reload the library to get a valid movie_id."}), 400

    try:
        deleted = library.delete(
            folder,
            season=data.get("season"),
            episode=data.get("episode"),
            movie_id=movie_id,
            custom_path_id=data.get("custom_path_id"),
            lang_folder=data.get("lang_folder"),
        )
    except library.LibraryError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "deleted": deleted})


# ---------------------------------------------------------------------------
# Completeness check (issue #405): read-only, never downloads
# ---------------------------------------------------------------------------
def library_check():
    """Start a background pass that reports which episodes are missing online."""
    _guard()
    if not _sent_as_json():
        return jsonify({"error": "Content-Type must be application/json"}), 415
    if completeness.is_running():
        return jsonify({"error": "A completeness check is already running"}), 409

    completeness.mark_started()
    threading.Thread(
        target=_run_check_quietly, name="aniworld-completeness", daemon=True
    ).start()
    return jsonify({"ok": True, "started": True})


def _sent_as_json():
    """Whether the request declares JSON, even with an empty body.

    The app-wide check only looks at requests that carry a body, and these
    endpoints take none, so a plain cross-site form could otherwise start a
    library-wide scrape. A browser only sends this header from our own pages.
    """
    return (request.content_type or "").startswith("application/json")


def _run_check_quietly():
    try:
        completeness.run_check()
    except RuntimeError as exc:
        logger.info("Completeness check skipped: %s", exc)
    except Exception:
        logger.exception("Completeness check failed")


def library_check_status():
    _guard()
    return jsonify(completeness.state())
