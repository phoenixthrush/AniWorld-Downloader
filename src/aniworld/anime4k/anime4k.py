import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    from ..common import get_latest_github_release, unzip
    from ..config import ANIWORLD_CONFIG_DIR, GLOBAL_SESSION, MPV_CONFIG_DIR, logger
except ImportError:
    from aniworld.common import get_latest_github_release, unzip
    from aniworld.config import (
        ANIWORLD_CONFIG_DIR,
        GLOBAL_SESSION,
        MPV_CONFIG_DIR,
        logger,
    )


def get_anime4k_folder_names():
    """Return platform-specific Anime4K folder names."""
    platform_folders = {
        "win": {"low": "GLSL_Windows_Low-end", "high": "GLSL_Windows_High-end"},
        "linux": {"low": "GLSL_Mac_Linux_Low-end", "high": "GLSL_Mac_Linux_High-end"},
        "darwin": {"low": "GLSL_Mac_Linux_Low-end", "high": "GLSL_Mac_Linux_High-end"},
    }

    for key, folders in platform_folders.items():
        if sys.platform.startswith(key):
            return folders

    raise RuntimeError(f"Unsupported platform: {sys.platform}")


def get_anime4k_urls():
    """Return platform-specific Anime4K GLSL URLs."""
    repo = "Tama47/Anime4K"
    release = get_latest_github_release(repo)

    folder_names = get_anime4k_folder_names()

    base = f"https://github.com/{repo}/releases/download/{release}/"
    return {
        "low": base + folder_names["low"] + ".zip",
        "high": base + folder_names["high"] + ".zip",
    }


def _read_manifest(cache):
    """Cache files use relative paths, mpv files use absolute paths. Never follow keys as paths."""
    path = cache / "installed-shaders.json"
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        installed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read Anime4K shader manifest: %s", exc)
        return {}
    return installed if isinstance(installed, dict) else {}


def _replace_file(path, data):
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(data)
        if path.is_file() and not path.is_symlink():
            shutil.copymode(path, staged)
        staged.replace(path)


def _save_manifest(cache, installed):
    path = cache / "installed-shaders.json"
    data = json.dumps(installed).encode()
    if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
        _replace_file(path, data)


def _fingerprint(path):
    """An identical copy replacing the installed file belongs to the user."""
    stat = path.stat(follow_symlinks=False)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return [stat.st_dev, stat.st_ino, stat.st_mtime_ns, digest]


def _unchanged(path, record):
    return (
        record
        and not path.is_symlink()
        and path.is_file()
        and _fingerprint(path) == record
    )


def _prune_empty(folder):
    if not folder.is_symlink() and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _clean_cache(cache):
    if cache.is_symlink() or not cache.is_dir():
        return
    installed = _read_manifest(cache)
    for folder in cache.glob("GLSL_*-end"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        shaders = folder / "shaders"
        files = [path for path in folder.iterdir() if path != shaders]
        if shaders.is_symlink():
            continue
        if shaders.is_dir():
            files.extend(shaders.iterdir())
        # A partial cache would prevent the next install from using this preset.
        if all(_unchanged(p, installed.get(str(p.relative_to(cache)))) for p in files):
            for path in files:
                path.unlink()
            _prune_empty(shaders)
            _prune_empty(folder)
    (cache / "installed-shaders.json").unlink(missing_ok=True)
    _prune_empty(cache)


def download_anime4k(target_dir=None, mode="high"):
    """Download Anime4K GLSL assets only if not already extracted."""
    target_dir = Path(target_dir or ANIWORLD_CONFIG_DIR).expanduser() / "Anime4K"

    if mode == "remove":
        _clean_cache(target_dir)
        return []

    urls = get_anime4k_urls()
    if mode not in urls:
        raise ValueError(f"Invalid mode '{mode}'. Use 'high', 'low', or 'remove'.")

    target_dir.mkdir(parents=True, exist_ok=True)
    url = urls[mode]
    filepath = target_dir / Path(url).name
    if not filepath.with_suffix("").is_dir():
        with GLOBAL_SESSION.get(url, stream=True) as response:
            response.raise_for_status()
            with TemporaryDirectory(dir=target_dir) as tmp:
                staged = Path(tmp) / filepath.name
                with staged.open("wb") as f:
                    shutil.copyfileobj(response.raw, f)
                staged.replace(filepath)
    return [filepath]


def extract_anime4k(files, target_dir=None):
    """Extract downloaded zip files and clean up."""
    target_dir = Path(target_dir or ANIWORLD_CONFIG_DIR).expanduser() / "Anime4K"
    extracted_dirs = []

    for filepath in files:
        filepath = Path(filepath).expanduser()
        extracted_dir = target_dir / filepath.stem
        if extracted_dir.exists():
            logger.debug(f"{extracted_dir} exists, skipping extraction.")
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target_dir) as tmp:
                staged = Path(tmp) / filepath.stem
                unzip(filepath, staged)
                macosx_dir = staged / "__MACOSX"
                if macosx_dir.is_dir():
                    shutil.rmtree(macosx_dir)
                staged.rename(extracted_dir)
            installed = _read_manifest(target_dir)
            # Only record files from a fresh extraction, never a pre-existing cache.
            for path in extracted_dir.rglob("*"):
                if not path.is_symlink() and path.is_file():
                    installed[str(path.relative_to(target_dir))] = _fingerprint(path)
            _save_manifest(target_dir, installed)
            logger.debug(f"Extracted {filepath.name} -> {extracted_dir}")
        filepath.unlink(missing_ok=True)
        extracted_dirs.append(extracted_dir)

    return extracted_dirs


_CONFIGS = ("mpv.conf", "input.conf")


def _blocks(data):
    """Yield the byte ranges of complete blocks only."""
    start = None
    offset = 0
    for line in data.splitlines(keepends=True):
        if line.strip() == b"# BEGIN Anime4K CONFIG":
            start = offset
        elif line.strip() == b"# END Anime4K CONFIG" and start is not None:
            yield slice(start, offset + len(line))
            start = None
        offset += len(line)


def detect_current_mode():
    """Only recognize mode comments inside a managed block."""
    for name in _CONFIGS:
        path = MPV_CONFIG_DIR / name
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        for block in _blocks(data):
            for mode in ("low", "high"):
                if f"# Optimized shaders for {mode}er-end GPU".encode() in data[block]:
                    return mode
    return None


def _marked_config(src):
    return b"# BEGIN Anime4K CONFIG\n" + src.read_bytes() + b"\n# END Anime4K CONFIG\n"


def remove_anime4k_lines(file_path, replacement=b""):
    """Replace only complete blocks, preserving all other bytes and line endings."""
    path = Path(file_path).expanduser()
    if path.is_symlink() or not path.is_file():
        return
    original = path.read_bytes()
    updated = bytearray(original)
    for block in reversed(list(_blocks(original))):
        updated[block] = replacement
    if updated == original:
        return
    if updated:
        _replace_file(path, updated)
    else:
        path.unlink()


def copy_with_markers(src_file, dst_file):
    """Leave existing, unmarked mpv configs alone."""
    block = _marked_config(Path(src_file).expanduser())
    path = Path(dst_file).expanduser()
    if path.is_symlink():
        return
    if path.exists():
        if not path.is_file() or not any(_blocks(path.read_bytes())):
            return
        remove_anime4k_lines(path, block)
    else:
        with path.open("xb") as output:
            output.write(block)
    return hashlib.sha256(block).hexdigest()


def _matches_legacy_block(name, block):
    # Older versions left only the marked block and the cached preset.
    for folder in get_anime4k_folder_names().values():
        src = ANIWORLD_CONFIG_DIR / "Anime4K" / folder / name
        if src.is_file() and _marked_config(src).splitlines() == block.splitlines():
            return True
    return False


def _check_configs(installed):
    for name in _CONFIGS:
        path = MPV_CONFIG_DIR / name
        expected = installed.get(str(path))
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        blocks = [data[block] for block in _blocks(data)]
        if not blocks and not expected:
            continue
        if len(blocks) == 1:
            if expected and hashlib.sha256(blocks[0]).hexdigest() == expected:
                continue
            if not expected and _matches_legacy_block(name, blocks[0]):
                continue
        raise ValueError(
            f"Cannot verify the Anime4K block in {path}. Leaving the installation untouched."
        )


def _sync_shaders(source, installed):
    """Install missing shaders and change only files that are still ours."""
    folder = MPV_CONFIG_DIR / "shaders"
    shaders = folder.resolve()
    wanted = {}
    if source is not None:
        if folder.is_symlink() and not folder.is_dir():
            raise ValueError(f"Broken mpv shader directory link: {folder}")
        shaders.mkdir(parents=True, exist_ok=True)
        for src in (source / "shaders").glob("*.glsl"):
            if not src.is_symlink() and src.is_file():
                wanted[src.name] = src.read_bytes()

    if not shaders.is_dir():
        return
    obsolete = []
    for path in shaders.glob("*.glsl"):
        record = installed.get(str(path))
        data = wanted.pop(path.name, None)
        if not _unchanged(path, record):
            installed.pop(str(path), None)
        elif data is None:
            obsolete.append(path)
        elif hashlib.sha256(data).hexdigest() != record[-1]:
            _replace_file(path, data)
            installed[str(path)] = _fingerprint(path)

    for name, data in wanted.items():
        path = shaders / name
        try:
            with path.open("xb") as output:
                output.write(data)
        except FileExistsError:
            continue
        installed[str(path)] = _fingerprint(path)
    for path in obsolete:
        if _unchanged(path, installed.pop(str(path))):
            path.unlink()
    if source is None and obsolete:
        _prune_empty(folder)


def setup_anime4k(mode="low"):
    """Install a preset, preserving any unmanaged or modified files."""
    source = ANIWORLD_CONFIG_DIR / "Anime4K" / get_anime4k_folder_names()[mode]
    if not source.is_dir():
        raise ValueError(f"Missing Anime4K preset: {source}")
    installed = _read_manifest(source.parent)
    _check_configs(installed)
    _sync_shaders(source, installed)
    for name in _CONFIGS:
        src = source / name
        dst = MPV_CONFIG_DIR / name
        if src.is_file():
            digest = copy_with_markers(src, dst)
            if digest:
                installed[str(dst)] = digest
    _save_manifest(source.parent, installed)


def _remove_installed_anime4k():
    installed = _read_manifest(ANIWORLD_CONFIG_DIR / "Anime4K")
    _check_configs(installed)
    for name in _CONFIGS:
        remove_anime4k_lines(MPV_CONFIG_DIR / name)
    _sync_shaders(None, installed)


def _check_preset(source):
    """Check the incoming preset before touching the working installation."""
    shaders = source / "shaders"
    if shaders.is_symlink() or not shaders.is_dir():
        raise ValueError(f"Missing Anime4K shaders: {shaders}")
    for name in _CONFIGS:
        path = source / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Incomplete Anime4K preset: {path}")
        referenced = set(
            re.findall(r"Anime4K_[\w.-]+\.glsl", path.read_text(encoding="utf-8"))
        )
        if name == "mpv.conf" and not referenced:
            raise ValueError(f"No Anime4K shaders configured in {path}")
        for shader in referenced:
            file = shaders / shader
            if file.is_symlink() or not file.is_file() or not file.stat().st_size:
                raise ValueError(f"Missing Anime4K shader: {file}")


def anime4k(mode="high"):
    """Main entry point for Anime4K setup and removal."""
    if mode == "remove":
        _remove_installed_anime4k()
        download_anime4k(mode="remove")
        return

    folders = get_anime4k_folder_names()
    if mode not in folders:
        raise ValueError(f"Invalid mode '{mode}'. Use 'high', 'low', or 'remove'.")

    source = ANIWORLD_CONFIG_DIR / "Anime4K" / folders[mode]
    if not source.is_dir():
        extract_anime4k(download_anime4k(mode=mode))
    _check_preset(source)
    setup_anime4k(mode=mode)


if __name__ == "__main__":
    anime4k(mode="high")  # options: "high", "low", "remove"
