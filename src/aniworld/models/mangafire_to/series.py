import re
import tempfile
import zipfile
import zlib
from decimal import Decimal
from os import getenv
from pathlib import Path
from urllib.parse import urlencode, urlparse

from ...common.search import (
    limit_reached,
    limit_results,
    optional_filters,
    validate_limit,
)
from ...config import GLOBAL_SESSION
from ...playwright.captcha import is_captcha_page, solve_captcha
from ..common import clean_title
from ..common.naming import format_path, naming_template, title_folder
from ..common.paths import resolve_download_path
from .vrf import sign_url

SEARCH_API = "https://mangafire.to/api/titles"
FILTER_OPTIONS_API = "https://mangafire.to/api/filter-options"
CHAPTERS_API = "https://mangafire.to/api/titles/{}/chapters?language=en&sort=number&order=asc&page={}&limit=200"
CHAPTER_URL = "https://mangafire.to/title/{}/chapter/{}"
CHAPTER_API = "https://mangafire.to/api/chapters/{}"
VOLUMES_API = "https://mangafire.to/api/titles/{}/volumes"
VOLUME_API = "https://mangafire.to/api/volumes/{}"

HEADERS = {"Referer": "https://mangafire.to/"}


# -----------------------------
# helpers
# -----------------------------


def _safe_name(value: str) -> str:
    """Return a filesystem-safe name."""
    return clean_title(value) or "untitled"


def _output_format(format: str = "") -> str:
    """Return the requested output format or the configured default."""
    return (
        format.strip().lower()
        or getenv("ANIWORLD_MANGAFIRE_FORMAT", "jpg").strip().lower()
    )


def _file_suffix_from_url(url: str) -> str:
    """Return the file suffix from a url."""
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix or ".jpg"


def _get(url: str, timeout=None):
    """Send a get request."""
    request_url = sign_url(url) if url.startswith("https://mangafire.to/api/") else url
    response = GLOBAL_SESSION.get(request_url, headers=HEADERS, timeout=timeout)
    if url.startswith("https://mangafire.to/") and is_captcha_page(
        response.text or "", response.status_code
    ):
        solve_captcha(request_url)
        response = GLOBAL_SESSION.get(request_url, headers=HEADERS, timeout=timeout)
    response.raise_for_status()
    return response


def _valid_image(data: bytes) -> bool:
    """Reject unknown image data and common corruption without a decoder."""
    if data.startswith(b"\xff\xd8\xff"):
        return b"\xff\xda" in data and data.endswith(b"\xff\xd9")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        offset = 8
        has_pixels = False
        while offset + 12 <= len(data):
            size = int.from_bytes(data[offset : offset + 4], "big")
            end = offset + 8 + size
            if end + 4 > len(data):
                return False
            chunk = data[offset + 4 : end]
            if zlib.crc32(chunk) != int.from_bytes(data[end : end + 4], "big"):
                return False
            has_pixels |= chunk[:4] == b"IDAT" and size > 0
            if chunk[:4] == b"IEND":
                return has_pixels and size == 0 and end + 4 == len(data)
            offset = end + 4
        return False
    if data.startswith(b"RIFF"):
        return (
            len(data) >= 20
            and data[8:12] == b"WEBP"
            and data[12:16] in (b"VP8 ", b"VP8L", b"VP8X")
            and int.from_bytes(data[4:8], "little") + 8 == len(data)
        )
    if data.startswith((b"GIF87a", b"GIF89a")):
        return len(data) > 13 and data.endswith(b";")
    return False


def _download_file(url: str, file_path: Path) -> Path:
    """Validate an image before atomically replacing its destination."""
    file_path.parent.mkdir(parents=True, exist_ok=True)

    response = _get(url)
    data = response.content
    if not _valid_image(data):
        raise ValueError(f"Invalid or incomplete MangaFire image: {url}")
    with tempfile.TemporaryDirectory(prefix=".mangafire-", dir=file_path.parent) as tmp:
        temporary = Path(tmp) / file_path.name
        temporary.write_bytes(data)
        temporary.replace(file_path)

    return file_path


def _strip_html(value: str) -> str:
    """Return a plain-text version of a HTML fragment."""
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", " ", value)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _chapter_key(url: str):
    """Identify a chapter independently of the title slug and number formatting."""
    title, _, number = urlparse(url).path.rstrip("/").rsplit("/", 2)
    return title.rsplit("/", 1)[-1].split("-", 1)[0], Decimal(number)


# -----------------------------
# image
# -----------------------------


class MangaFireToImage:
    """Store MangaFire image data."""

    def __init__(self, image_url: str, width: int, height: int):
        """Set up the image."""
        self.image_url = image_url
        self.width = width
        self.height = height

    def __str__(self) -> str:
        """Return a readable image string."""
        return self.image_url

    def __repr__(self) -> str:
        """Return a readable debug string."""
        return f"Image({self.width}x{self.height})"

    @property
    def file_suffix(self) -> str:
        """Return the image file suffix."""
        return _file_suffix_from_url(self.image_url)

    def download(self, file_path: str | Path) -> Path:
        """Download the image to disk."""
        return _download_file(self.image_url, Path(file_path).expanduser())


# -----------------------------
# page
# -----------------------------


class MangaFireToPage:
    """Store MangaFire page data."""

    def __init__(
        self,
        chapter,
        page_number: int,
        image_url: str,
        width: int,
        height: int,
    ):
        """Set up the page."""
        self.chapter = chapter
        self.page_number = page_number
        self.image = MangaFireToImage(
            image_url=image_url,
            width=width,
            height=height,
        )

    def __str__(self) -> str:
        """Return a readable page string."""
        return f"Page {self.page_number}"

    def __repr__(self) -> str:
        """Return a readable debug string."""
        return str(self)

    @property
    def image_url(self) -> str:
        """Return the page image url."""
        return self.image.image_url

    @property
    def file_name(self) -> str:
        """Return the default file name."""
        return f"{self.page_number:03}{self.image.file_suffix}"

    def download(self, folder: str | Path | None = None, total_pages: int = 0) -> Path:
        """Download the page image."""
        if folder is None:
            folder = self.chapter.chapter_path()
        else:
            folder = Path(folder).expanduser()

        file_path = folder / self.file_name
        progress = (
            f"{self.page_number:03}/{total_pages:03}"
            if total_pages
            else f"{self.page_number:03}"
        )

        if file_path.exists() and _valid_image(file_path.read_bytes()):
            print(f"[SKIP] {progress} {file_path}")
            return file_path

        print(f"[DOWN] {progress} {file_path}")
        return self.image.download(file_path)


# -----------------------------
# chapter
# -----------------------------


class MangaFireToChapter:
    """Store MangaFire chapter or volume data."""

    def __init__(
        self,
        url: str,
        series=None,
        chapter_id: int | None = None,
        chapter_number: float | None = None,
        chapter_name: str = "",
        chapter_language: str = "",
        chapter_type: str = "",
        created_at: int = 0,
        selected_path=None,
        selected_language=None,
        selected_provider=None,
        selected_pages: list[int] | None = None,
        format: str = "",
    ):
        """Set up the chapter."""
        self.mangafire_format = _output_format(format)
        self._series = series
        self.is_volume = "/volume/" in urlparse(url).path.lower()
        self.chapter_url = url
        self.chapter_id = chapter_id
        if self.is_volume and self.chapter_id is None:
            self.chapter_id = int(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])
        self.chapter_number = chapter_number
        self.chapter_name = chapter_name
        self.chapter_language = chapter_language
        self.chapter_type = chapter_type
        self.created_at = created_at

        self.__selected_path_param = selected_path
        self.__selected_language_param = selected_language
        self.__selected_provider_param = selected_provider
        self.__selected_pages_param = selected_pages

        self.__chapter_data = None
        self.__pages = None

        if self.chapter_number is None and not self.is_volume:
            self.chapter_number = self.__extract_chapter_number_from_url(url)

        self.__load_metadata_from_series()
        api = VOLUME_API if self.is_volume else CHAPTER_API
        self.chapter_api_url = api.format(self.chapter_id or 0)

    def __str__(self) -> str:
        """Return a readable chapter string."""
        self.__load_volume_metadata()
        if self.chapter_name:
            return f"{self._label} {self.chapter_number} - {self.chapter_name}"
        return f"{self._label} {self.chapter_number}"

    def __repr__(self) -> str:
        """Return a readable debug string."""
        return str(self)

    def __extract_chapter_number_from_url(self, chapter_url: str):
        """Return the chapter number encoded in a MangaFire chapter url."""
        chapter_part = urlparse(chapter_url).path.rstrip("/").rsplit("/", 1)[-1]
        try:
            value = float(chapter_part)
        except ValueError:
            return chapter_part
        return int(value) if value.is_integer() else value

    def __load_metadata_from_series(self) -> None:
        """Fill chapter metadata from the parent series when possible."""
        if self.is_volume or (self.chapter_id and self.chapter_number is not None):
            return

        try:
            chapters = getattr(self.series, "chapters", []) or []
        except Exception:
            chapters = []

        key = _chapter_key(self.chapter_url)
        for chapter in chapters:
            chapter_url = getattr(chapter, "chapter_url", "")
            if chapter_url and _chapter_key(chapter_url) == key:
                self.chapter_id = getattr(chapter, "chapter_id", self.chapter_id)
                self.chapter_number = getattr(
                    chapter, "chapter_number", self.chapter_number
                )
                self.chapter_name = self.chapter_name or getattr(
                    chapter, "chapter_name", ""
                )
                self.chapter_language = self.chapter_language or getattr(
                    chapter, "chapter_language", ""
                )
                self.chapter_type = self.chapter_type or getattr(
                    chapter, "chapter_type", ""
                )
                self.created_at = self.created_at or getattr(chapter, "created_at", 0)
                break

    def __load_volume_metadata(self) -> None:
        """Resolve a volume URL's ID to its display number and language."""
        if self.is_volume and self.chapter_number is None:
            data = self.chapter_data
            self.chapter_number = data["number"]
            self.chapter_name = data.get("name", "")
            self.chapter_language = data.get("language", "en")
            self.chapter_type = "volume"

    @property
    def _label(self) -> str:
        """Return the display label for a chapter or volume."""
        return "Volume" if self.is_volume else "Chapter"

    @property
    def volume_number(self):
        """Return the volume number for a volume, otherwise None."""
        self.__load_volume_metadata()
        return self.chapter_number if self.is_volume else None

    @property
    def chapter_data(self) -> dict:
        """Return the chapter data."""
        if self.__chapter_data is None:
            if not self.chapter_id:
                self.__load_metadata_from_series()
                if not self.chapter_id:
                    raise ValueError(
                        f"Could not resolve MangaFire chapter ID: {self.chapter_url}"
                    )
                self.chapter_api_url = CHAPTER_API.format(self.chapter_id)
            response = _get(self.chapter_api_url)
            self.__chapter_data = response.json().get("data", {})
        return self.__chapter_data

    @property
    def pages(self) -> list:
        """Return chapter page objects."""
        if self.__pages is None:
            self.__pages = [
                MangaFireToPage(
                    chapter=self,
                    page_number=index,
                    image_url=page["url"],
                    width=page.get("width", 0),
                    height=page.get("height", 0),
                )
                for index, page in enumerate(
                    self.chapter_data.get("pages", []), start=1
                )
            ]

        return self.__pages

    @property
    def images(self) -> list:
        """Return page images."""
        return [page.image for page in self.pages]

    def chapter_path(self, root=None, series_folder=None) -> Path:
        """Return the page folder from the manga naming template.

        An explicit series folder replaces the one the template would pick.
        """
        self.__load_volume_metadata()
        # Only fetch the series page for a year when the template uses one.
        year = self.series.release_year if "year" in naming_template("manga") else ""
        values = {
            "title": _safe_name(self.series_title),
            "year": year,
            "type": self._label,
            "number": self.chapter_number,
            "name": self.chapter_name,
            "language": self.chapter_language,
        }
        root = self.selected_path if root is None else root
        path = format_path(root, "manga", values)
        old_name = f"{self._label} {self.chapter_number}"
        if self.chapter_name:
            old_name += f" - {self.chapter_name}"
        if series_folder is None:
            old_folder = Path(root).expanduser() / values["title"]
        else:
            old_folder = Path(series_folder)
            path = old_folder / path.relative_to(title_folder(root, path))
        old = old_folder / _safe_name(old_name)
        # Older versions kept trailing dots and double spaces, so a chapter
        # already on disk under that name stays there.
        archive = (
            f".{self.mangafire_format}"
            if self.mangafire_format in ("cbz", "epub")
            else ""
        )
        for suffix in dict.fromkeys((archive, "")):
            for folder in (path, old):
                if folder.with_name(folder.name + suffix).exists():
                    return folder
        return path

    @property
    def folder_name(self) -> str:
        """Return the chapter folder name."""
        return self.chapter_path().name

    @property
    def season_number(self):
        """Return a chapter or volume number for web UI compatibility."""
        self.__load_volume_metadata()
        return self.chapter_number

    @property
    def episode_number(self):
        """Return a chapter or volume number for episode-style UIs."""
        self.__load_volume_metadata()
        return self.chapter_number

    @property
    def episode_count(self) -> int:
        """Return one selectable item per chapter."""
        return 1

    @property
    def are_movies(self) -> bool:
        """MangaFire chapters are not movies."""
        return False

    @property
    def title_en(self) -> str:
        """Return the English title label for the chapter."""
        self.__load_volume_metadata()
        return self.chapter_name or f"{self._label} {self.chapter_number}"

    @property
    def title_de(self) -> str:
        """Return the German title label for the chapter."""
        return self.title_en

    @property
    def episodes(self) -> list:
        """Return this chapter as the only selectable unit."""
        return [self]

    @property
    def selected_path(self):
        """Return the expanded download root."""
        return str(resolve_download_path(self.__selected_path_param))

    @property
    def selected_language(self):
        """Return the selected language label, if any."""
        return self.__selected_language_param

    @property
    def selected_provider(self):
        """Return the selected provider label, if any."""
        return self.__selected_provider_param

    @property
    def selected_pages(self):
        """Return selected page numbers, if any."""
        return self.__selected_pages_param

    @property
    def series(self):
        """Return the parent series."""
        if self._series is None:
            series_url = self.chapter_url.rstrip("/").rsplit("/", 2)[0]
            self._series = MangaFireToSeries(series_url=series_url)
        return self._series

    @property
    def series_title(self) -> str:
        """Use parent metadata or the manga title embedded in the chapter data."""
        if self._series is not None:
            return self._series.title
        title = self.chapter_data.get("title") or {}
        return title.get("name") or self.series.title

    @property
    def url(self) -> str:
        """Return the canonical chapter url."""
        return self.chapter_url

    def download(
        self,
        folder: str | Path | None = None,
        chapter_index: int = 0,
        total_chapters: int = 0,
    ) -> Path:
        """Download chapter or volume pages as loose images, CBZ, or EPUB."""
        if self.mangafire_format == "epub":
            try:
                from .epub import write_epub
            except ModuleNotFoundError as exc:
                if exc.name != "PIL":
                    raise
                raise RuntimeError(
                    "EPUB output requires Pillow. Install it with: "
                    'python -m pip install "aniworld[epub]"'
                ) from exc

        if folder is None:
            folder = self.chapter_path()
        else:
            folder = Path(folder).expanduser()

        archive_path = folder.with_name(folder.name + f".{self.mangafire_format}")

        chapter_progress = (
            f"{chapter_index:03}/{total_chapters:03}"
            if chapter_index and total_chapters
            else "---/---"
        )

        pages = self.pages
        if self.selected_pages is not None:
            selected = {int(page_number) for page_number in self.selected_pages}
            pages = [page for page in pages if page.page_number in selected]

        total_pages = len(pages)
        if not pages:
            raise ValueError("No MangaFire pages selected for download")

        if self.mangafire_format not in ("cbz", "epub"):
            folder.mkdir(parents=True, exist_ok=True)
            print(f"[{chapter_progress}] {self}")
            for page in pages:
                page.download(folder, total_pages=total_pages)
            return folder

        existing_files = set()
        if archive_path.exists():
            try:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    for name in set(zf.namelist()):
                        try:
                            if (
                                self.mangafire_format != "epub"
                                or re.fullmatch(r"\d+\.(jpg|jpeg|png|gif|webp)", name)
                            ) and _valid_image(zf.read(name)):
                                existing_files.add(name)
                        except (zipfile.BadZipFile, zlib.error, EOFError):
                            continue
            except (zipfile.BadZipFile, zlib.error, EOFError):
                pass

        if self.mangafire_format == "epub":
            existing_numbers = {int(Path(name).stem) for name in existing_files}
            pages_to_download = [
                p for p in pages if p.page_number not in existing_numbers
            ]
            # Rebuild EPUB metadata even when all selected images can be reused.
        else:
            pages_to_download = [p for p in pages if p.file_name not in existing_files]

        if not pages_to_download and self.mangafire_format != "epub":
            print(
                f"[SKIP] [{chapter_progress}] {archive_path.name} (all selected pages already in archive)"
            )
            return archive_path

        archive_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"[{chapter_progress}] {self}")

        with tempfile.TemporaryDirectory(
            prefix=".mangafire-", dir=archive_path.parent
        ) as tmp:
            page_paths = []
            for page in pages_to_download:
                path = folder / page.file_name
                if not path.is_file() or not _valid_image(path.read_bytes()):
                    path = page.download(tmp, total_pages=total_pages)
                page_paths.append(path)

            print(f"[ZIP] Updating {archive_path.name}...")
            temporary = Path(tmp) / archive_path.name
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zf:
                if self.mangafire_format == "epub":
                    images = {}
                    if existing_files:
                        with zipfile.ZipFile(archive_path, "r") as existing:
                            images = {
                                name: existing.read(name) for name in existing_files
                            }
                    images.update((path.name, path.read_bytes()) for path in page_paths)
                    write_epub(zf, self, self.series_title, images)
                else:
                    if existing_files:
                        with zipfile.ZipFile(archive_path, "r") as existing:
                            for name in sorted(existing_files):
                                zf.writestr(name, existing.read(name))
                    for path in page_paths:
                        zf.write(path, arcname=path.name)
            with zipfile.ZipFile(temporary, "r") as zf:
                if zf.testzip() is not None:
                    raise ValueError("MangaFire archive verification failed")
            temporary.replace(archive_path)

        return archive_path


# -----------------------------
# series
# -----------------------------


class MangaFireToSeries:
    """Store MangaFire series data."""

    def __init__(self, series_url: str | None = None, url: str | None = None):
        """Set up the series."""
        if series_url is None:
            series_url = url
        if not series_url:
            raise ValueError("series_url is required")

        self.series_url = series_url

        self.__series_item = None
        self.__chapters_data = None
        self.__chapters = None
        self.__volumes = None
        self.__poster_url = ""
        self.__description = ""
        self.__genres = []
        self.__release_year = ""
        self.__series_data = None

        self.__load_from_series_url(series_url)

    def __load_from_series_url(self, series_url: str) -> None:
        """Read the title ID and optional display slug from a MangaFire URL."""
        slug_part = urlparse(series_url).path.strip("/").split("/")[1]
        hid, _, slug = slug_part.partition("-")
        self.__series_item = {
            "hid": hid,
            "slug": slug,
            "title": slug.replace("-", " ").title() or hid,
        }

    def __load_series_metadata(self) -> None:
        """Load title metadata from MangaFire's title detail API."""
        if self.__series_data is not None:
            return

        response = _get(f"https://mangafire.to/api/titles/{self.hid}")
        payload = response.json().get("data", {})
        self.__series_data = payload

        title = payload.get("title")
        if title:
            self.__series_item["title"] = title

        poster = payload.get("poster") or {}
        self.__poster_url = (
            poster.get("large")
            or poster.get("medium")
            or poster.get("small")
            or self.__poster_url
        )

        synopsis = payload.get("synopsisHtml") or payload.get("synopsis") or ""
        self.__description = _strip_html(synopsis)

        genres = payload.get("genres") or []
        self.__genres = [item.get("title", "") for item in genres if item.get("title")]

        year = payload.get("year")
        self.__release_year = str(year) if year else ""

    def __str__(self) -> str:
        """Return a readable series string."""
        return self.title

    def __repr__(self) -> str:
        """Return a readable debug string."""
        return str(self)

    # -----------------------------
    # series fields
    # -----------------------------

    @property
    def series_item(self) -> dict:
        """Return the raw series item."""
        return self.__series_item

    @property
    def hid(self) -> str:
        """Return the series hid."""
        return self.series_item["hid"]

    @property
    def slug(self) -> str:
        """Return the series slug."""
        return self.series_item["slug"]

    @property
    def title(self) -> str:
        """Return the series title."""
        if self.__series_data is None:
            self.__load_series_metadata()
        return self.series_item["title"]

    @property
    def title_cleaned(self) -> str:
        """Return a filesystem-safe title for folder matching."""
        return _safe_name(self.title)

    @property
    def poster_url(self) -> str:
        """Return the series poster url when available."""
        if self.__series_data is None:
            self.__load_series_metadata()
        return self.__poster_url

    @property
    def description(self) -> str:
        """Return the series description when available."""
        if self.__series_data is None:
            self.__load_series_metadata()
        return self.__description

    @property
    def genres(self) -> list:
        """Return the series genres when available."""
        if self.__series_data is None:
            self.__load_series_metadata()
        return self.__genres

    @property
    def release_year(self) -> str:
        """Return the release year when available."""
        if self.__series_data is None:
            self.__load_series_metadata()
        return self.__release_year

    # -----------------------------
    # chapters
    # -----------------------------

    @property
    def chapters_api_url(self) -> str:
        """Return the chapters API url."""
        return CHAPTERS_API.format(self.hid, 1)

    @property
    def chapters_data(self) -> dict:
        """Return raw chapter data."""
        if self.__chapters_data is None:
            chapters_data = {}
            items = []
            seen = set()
            page = 1

            while True:
                payload = _get(CHAPTERS_API.format(self.hid, page)).json()
                if page == 1:
                    chapters_data = payload

                new_items = [
                    item for item in payload.get("items", []) if item["id"] not in seen
                ]
                if not new_items:
                    break

                items.extend(new_items)
                seen.update(item["id"] for item in new_items)
                page += 1

            chapters_data["items"] = items
            self.__chapters_data = chapters_data
        return self.__chapters_data

    @property
    def chapters(self) -> list:
        """Return all chapter objects."""
        if self.__chapters is None:
            self.__chapters = [
                MangaFireToChapter(
                    url=CHAPTER_URL.format(self.hid, item["number"]),
                    series=self,
                    chapter_id=item["id"],
                    chapter_number=item["number"],
                    chapter_name=item["name"],
                    chapter_language=item["language"],
                    chapter_type=item["type"],
                    created_at=item["createdAt"],
                )
                for item in self.chapters_data.get("items", [])
            ]

        return self.__chapters

    @property
    def volumes(self) -> list:
        """Return the source's published English volumes in reading order."""
        if self.__volumes is None:
            self.__load_series_metadata()
            volumes = []
            # A legacy all-chapter bundle can exist even when there are no volumes.
            if self.__series_data.get("hasVolumes"):
                items = _get(VOLUMES_API.format(self.hid)).json().get("items", [])
                for item in sorted(items, key=lambda item: item["number"]):
                    if item["language"] != "en":
                        continue
                    volumes.append(
                        MangaFireToChapter(
                            url=f"{self.series_url.rstrip('/')}/volume/{item['id']}",
                            series=self,
                            chapter_id=item["id"],
                            chapter_number=item["number"],
                            chapter_name=item.get("name", ""),
                            chapter_language=item["language"],
                            chapter_type="volume",
                        )
                    )
            self.__volumes = volumes
        return self.__volumes

    def download_items(self, format: str = "") -> list:
        """Prefer native volumes for archives, falling back to chapters."""
        output = _output_format(format)
        if output in ("cbz", "epub") and self.volumes:
            return self.volumes
        return self.preferred_chapters

    @property
    def seasons(self) -> list:
        """Return chapter objects in a season-like shape for the web UI."""
        return self.chapters

    @property
    def official_chapters(self) -> list:
        """Return official chapters."""
        return [
            chapter for chapter in self.chapters if chapter.chapter_type == "official"
        ]

    @property
    def unofficial_chapters(self) -> list:
        """Return unofficial chapters."""
        return [
            chapter for chapter in self.chapters if chapter.chapter_type == "unofficial"
        ]

    @property
    def preferred_chapters(self) -> list:
        """Return official chapters if available, else unofficial chapters."""
        return self.official_chapters or self.unofficial_chapters

    def download(
        self,
        folder: str | Path | None = None,
        chapters: list | None = None,
        format: str = "",
    ) -> Path:
        """Download native volumes for CBZ/EPUB, or chapter images."""
        format = format.strip().lower()
        root = resolve_download_path()
        selected_chapters = (
            chapters if chapters is not None else self.download_items(format)
        )
        explicit = folder is not None
        if explicit:
            folder = Path(folder).expanduser()
        elif selected_chapters:
            folder = title_folder(root, selected_chapters[0].chapter_path(root))
        else:
            folder = root / _safe_name(self.title)

        folder.mkdir(parents=True, exist_ok=True)

        total_chapters = len(selected_chapters)

        for index, chapter in enumerate(selected_chapters, start=1):
            if format:
                chapter.mangafire_format = format
            chapter.download(
                chapter.chapter_path(root, folder if explicit else None),
                chapter_index=index,
                total_chapters=total_chapters,
            )

        return folder


# -----------------------------
# search
# -----------------------------


def fetch_mangafire_genres() -> list:
    """Fetch the current genre IDs and names from MangaFire's filter options."""
    return _get(FILTER_OPTIONS_API, timeout=15).json()["data"]["genres"]


def search_series(query: str = "", *, genre=None, sort=None, limit=20) -> list:
    """Search titles, optionally filtered by a runtime genre name or ID.

    sort uses the site's field:direction notation (e.g. score:desc).
    limit=None follows all pages; limit=0 makes no requests.
    """
    validate_limit(limit)
    if limit == 0:
        return []
    params = optional_filters(keyword=query)
    if genre is not None and genre != "":
        genres = fetch_mangafire_genres()
        selected = next(
            (
                item
                for item in genres
                if str(item["id"]) == str(genre)
                or item["name"].casefold() == str(genre).strip().casefold()
            ),
            None,
        )
        if selected is None:
            raise ValueError(f"MangaFire genre not available: {genre}")
        params["genres_in[]"] = selected["id"]
    if sort:
        field, separator, direction = sort.partition(":")
        if not separator or not field or direction not in ("asc", "desc"):
            raise ValueError("sort must use field:asc or field:desc.")
        params[f"order[{field}]"] = direction

    params["limit"] = min(limit, 20) if limit is not None else 20
    results = []
    seen = set()
    page = 1
    while True:
        params["page"] = page
        response = _get(f"{SEARCH_API}?{urlencode(params)}", timeout=15).json()
        previous_count = len(results)
        for item in response.get("items", []):
            key = item.get("id")
            if key is None:
                key = item.get("hid") or item["url"]
            if key not in seen:
                seen.add(key)
                results.append(item)
        if limit_reached(results, limit) or len(results) == previous_count:
            break
        if not response.get("meta", {}).get("hasNext"):
            break
        page += 1
    return limit_results(results, limit)


# -----------------------------
# example
# -----------------------------


if __name__ == "__main__":
    # query = "velvet kiss"
    # results = search_series(query)

    # if not results:
    #    raise ValueError(f"No series found for query: {query}")

    # first_item = results[0]
    # series_url = f"https://mangafire.to{first_item['url']}"
    # series = MangaFireToSeries(series_url=series_url)

    series = MangaFireToSeries(series_url="https://mangafire.to/title/z9w-velvet-kisss")

    print(series)
    print()

    print("preferred chapters:")
    for item in series.preferred_chapters[:5]:
        print("-", item)

    print()
    first_chapter = series.preferred_chapters[0]

    print("page count:")
    print(len(first_chapter.pages))

    print()
    print("pages:")
    for page in first_chapter.pages:
        print("-", page, page.image_url)

    series.download()
