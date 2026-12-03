"""Read the private NCAA baseball logo archive installed with Roster Scout."""

import io
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PIL import Image

DEFAULT_ARCHIVE = Path(__file__).resolve().parents[1] / "data" / "ncaa-baseball-logos.zip"
PICKER_MANIFEST = DEFAULT_ARCHIVE.parents[1] / "static" / "logos" / "picker" / "manifest.json"


@lru_cache(maxsize=1)
def picker_logo_sheets() -> dict:
    try:
        manifest = json.loads(PICKER_MANIFEST.read_text(encoding="utf-8"))
        return {
            division: {
                "columns": manifest["columns"],
                "version": sheet["version"],
                "slots": {team_id: slot for slot, team_id in enumerate(sheet["ids"])},
            }
            for division, sheet in manifest["sheets"].items()
        }
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _archive_path() -> Path:
    return Path(os.environ.get("NCAA_LOGO_ARCHIVE") or DEFAULT_ARCHIVE)


def _archive_signature(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=4)
def _archive_entries(path: Path, signature: tuple[int, int, int]) -> frozenset[str]:
    with ZipFile(path) as archive:
        return frozenset(
            entry.removeprefix("logos/").removesuffix(".webp")
            for entry in archive.namelist()
            if re.fullmatch(r"logos/[0-9]{1,12}\.webp", entry)
        )


def archive_logo_ids() -> frozenset[str]:
    path = _archive_path()
    try:
        return _archive_entries(path, _archive_signature(path))
    except (OSError, BadZipFile):
        return frozenset()


@lru_cache(maxsize=1024)
def _archive_logo_webp(path: Path, signature: tuple[int, int, int], team_id: str) -> bytes | None:
    if team_id not in _archive_entries(path, signature):
        return None
    with ZipFile(path) as archive:
        with archive.open(f"logos/{team_id}.webp") as file:
            content = file.read(256_001)
    if len(content) > 256_000 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        return None
    return content


def archive_logo_webp(team_id: str) -> bytes | None:
    if not re.fullmatch(r"[0-9]{1,12}", team_id):
        return None
    path = _archive_path()
    try:
        return _archive_logo_webp(path, _archive_signature(path), team_id)
    except (OSError, BadZipFile, KeyError, ValueError):
        return None


@lru_cache(maxsize=64)
def _picker_preview(webp: bytes) -> bytes:
    with Image.open(io.BytesIO(webp), formats=["WEBP"]) as image:
        if image.width * image.height > 1_000_000:
            return b""
        image.thumbnail((72, 72), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, "WEBP", quality=85)
        return output.getvalue()


def archive_logo_preview(team_id: str) -> bytes | None:
    if webp := archive_logo_webp(team_id):
        try:
            return _picker_preview(webp)
        except (OSError, ValueError, Image.DecompressionBombError):
            return None
    return None


@lru_cache(maxsize=6)
def _picker_sheet(division: str, version: str) -> Image.Image:
    path = PICKER_MANIFEST.with_name(f"{division}-{version}.webp")
    with Image.open(path, formats=["WEBP"]) as sheet:
        return sheet.convert("RGBA")


@lru_cache(maxsize=1024)
def picker_sheet_preview(
    division: str, version: str, columns: int, slot: int, image_format: str = "WEBP",
) -> bytes | None:
    """Read a team's bundled tile when its full-size archive image is unavailable."""
    try:
        sheet = _picker_sheet(division, version)
        size = sheet.width // columns
        x = slot % columns * size
        y = slot // columns * size
        tile = sheet.crop((x, y, x + size, y + size))
        output = io.BytesIO()
        tile.save(output, image_format)
        return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def bundled_team_logo(team_id: str, division: str, image_format: str) -> bytes | None:
    sheets = picker_logo_sheets()
    for candidate in (division,) if division in sheets else sheets:
        sheet = sheets[candidate]
        if team_id in sheet["slots"]:
            return picker_sheet_preview(
                candidate, sheet["version"], sheet["columns"], sheet["slots"][team_id], image_format,
            )
    return None


@lru_cache(maxsize=1024)
def _archive_logo_png(path: Path, signature: tuple[int, int, int], team_id: str) -> bytes | None:
    content = _archive_logo_webp(path, signature, team_id)
    if content is None:
        return None
    with Image.open(io.BytesIO(content), formats=["WEBP"]) as image:
        if image.width * image.height > 1_000_000:
            return None
        output = io.BytesIO()
        image.convert("RGBA").save(output, "PNG")
        return output.getvalue()


def archive_logo_png(team_id: str) -> bytes | None:
    if not re.fullmatch(r"[0-9]{1,12}", team_id):
        return None
    path = _archive_path()
    try:
        return _archive_logo_png(path, _archive_signature(path), team_id)
    except (OSError, BadZipFile, KeyError, ValueError, Image.DecompressionBombError):
        return None
