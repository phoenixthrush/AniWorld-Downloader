import os
import re
import shutil
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

# Match dotenv assignments with or without the optional export prefix.
ENV_LINE_RE = re.compile(r"^[ \t]*(?:export[ \t]+)?([^#\n=]+?)=(.*)$")
ENV_TEMPLATE_PATH = Path(__file__).resolve().with_name(".env.example")
CA_BUNDLE_ENV_VARS = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE")


def _read_env_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Older versions wrote this file using the system's text encoding.
        return path.read_text(encoding="locale")


def resolve_env_directory(name: str, default: Path) -> Path:
    """Use an absolute environment directory, otherwise its platform default."""
    value = os.environ.get(name, "")
    if value.strip():
        path = Path(value)
        if path.is_absolute():
            return path
    return default


def initialize_app_env(example_path: Path, default_dir: Path) -> Path:
    """Resolve the app directory and load its .env file.

    The default .env doubles as the pointer to a relocated app directory. On
    first relocation, copy the existing file so user settings move with it.
    """
    default_dir = Path(default_dir).expanduser().resolve()
    default_env_path = default_dir / ".env"

    configured_dir = os.environ.get("ANIWORLD_INSTALL_FOLDER")
    if configured_dir is None and default_env_path.exists():
        configured_dir = dotenv_values(
            stream=StringIO(_read_env_file(default_env_path))
        ).get("ANIWORLD_INSTALL_FOLDER")
    if configured_dir is not None and not configured_dir.strip():
        configured_dir = None

    app_dir = Path(configured_dir or default_dir).expanduser()
    if not app_dir.is_absolute():
        app_dir = Path.home() / app_dir
    app_dir = app_dir.resolve()

    env_path = app_dir / ".env"
    if (
        env_path != default_env_path
        and not env_path.exists()
        and default_env_path.exists()
    ):
        app_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(default_env_path, env_path)

    merge_env(example_path, env_path)
    return app_dir


def merge_env(example_path: Path, env_path: Path):
    example_path = Path(example_path).expanduser()
    env_path = Path(env_path).expanduser()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    if not example_path.exists():
        if env_path.exists():
            load_dotenv(stream=StringIO(_read_env_file(env_path)))
        return

    example_lines = example_path.read_text(encoding="utf-8").splitlines()

    # Load existing values from old env
    existing_values = {}
    if env_path.exists():
        for line in _read_env_file(env_path).splitlines():
            m = ENV_LINE_RE.match(line)
            if m:
                existing_values[m.group(1).strip()] = m.group(2).strip()

    # Preserve existing MangaFire preferences when upgrading the setting name.
    if "MANGAFIRE_FORMAT" in existing_values:
        existing_values.setdefault(
            "ANIWORLD_MANGAFIRE_FORMAT", existing_values["MANGAFIRE_FORMAT"]
        )

    # The single template named series; movies keep its chosen container.
    defaults = {
        m.group(1).strip(): m.group(2).strip()
        for m in map(ENV_LINE_RE.match, example_lines)
        if m
    }
    movie = defaults.get("ANIWORLD_MOVIE_NAMING_TEMPLATE", "")
    movie_mp4 = re.sub(r"\.mkv(?=[\"']?$)", ".mp4", movie)
    # Docker or the shell may still set the single template. It beats the .env
    # defaults and the old .env key, but not a new key somebody edited.
    process_template = os.environ.get("ANIWORLD_NAMING_TEMPLATE", "").strip()
    if process_template:
        migrated = {"ANIWORLD_SERIES_NAMING_TEMPLATE": process_template}
        if process_template.strip("\"'").lower().endswith(".mp4") and movie:
            migrated["ANIWORLD_MOVIE_NAMING_TEMPLATE"] = movie_mp4.strip("\"'")
        for key, value in migrated.items():
            current = existing_values.get(key, "").strip("\"'")
            if current in ("", defaults.get(key, "").strip("\"'")):
                os.environ.setdefault(key, value)
    old_template = (
        None if process_template else existing_values.get("ANIWORLD_NAMING_TEMPLATE")
    )
    if old_template:
        existing_values.setdefault("ANIWORLD_SERIES_NAMING_TEMPLATE", old_template)
        if old_template.strip("\"'").lower().endswith(".mp4") and movie:
            existing_values.setdefault("ANIWORLD_MOVIE_NAMING_TEMPLATE", movie_mp4)

    merged_lines = []
    for line in example_lines:
        m = ENV_LINE_RE.match(line)
        if not m:
            # keep comments, blank lines, formatting exactly
            merged_lines.append(line)
            continue

        key = m.group(1).strip()
        default_value = m.group(2)

        # replace value if user has one
        if key in existing_values:
            merged_lines.append(f"{key}={existing_values[key]}")
        else:
            merged_lines.append(f"{key}={default_value}")

    # These client settings are outside the AniWorld template but must survive
    # merging, so they can be loaded before certificate defaults are applied.
    for key in CA_BUNDLE_ENV_VARS:
        if key in existing_values:
            merged_lines.append(f"{key}={existing_values[key]}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(merged_lines) + "\n", encoding="utf-8")

    # Load the merged env file
    load_dotenv(env_path)


def quote_env_value(value: str) -> str:
    """Quote a value so python-dotenv reads back exactly this text.

    Single quotes keep spaces, "#" and double quotes as they are, and
    backslashes and single quotes are escaped, the two escapes python-dotenv
    undoes inside them. "${...}" cannot be protected this way, python-dotenv
    expands it even inside single quotes, so callers have to refuse it.
    """
    if value == "":
        return ""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def persist_env_values(env_path: Path, updates: dict):
    """Write specific KEY=VALUE pairs into the .env file, preserving the rest.

    Only the given keys are touched: existing lines (comments, other keys,
    formatting) are kept as-is, matching keys are rewritten in place, and any
    missing keys are appended at the end. Used to persist settings that must
    survive a restart (e.g. the Discord bot config) while every other web-UI
    setting stays session-only.
    """
    env_path = Path(env_path).expanduser()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines = _read_env_file(env_path).splitlines() if env_path.exists() else []

    remaining = dict(updates)
    out = []
    for line in lines:
        m = ENV_LINE_RE.match(line)
        key = m.group(1).strip() if m else None
        if key in updates:
            out.append(f"{key}={updates[key]}")
            remaining.pop(key, None)
        else:
            out.append(line)

    for key, value in remaining.items():
        out.append(f"{key}={value}")

    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
