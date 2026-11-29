"""Validated, per-input workload limits shared by Graphify's parsers."""
from __future__ import annotations

import math
import os
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path


MIB = 1024 * 1024
_MAX_SETTING = (1 << 63) - 1
_SVG_HEADER_BYTES = 65_536
_JPEG_SOF_MARKERS = {
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
}


class WorkloadLimitExceeded(ValueError):
    """An input exceeded a configured bound or could not be measured safely."""


class WorkloadProcessingError(RuntimeError):
    """A supported input could not be processed and must be skipped whole."""


class WorkloadConfigurationError(ValueError):
    """A workload environment variable is malformed or outside its accepted range."""


@dataclass(frozen=True)
class WorkloadLimits:
    max_input_bytes: int = 100 * MIB
    max_local_media_bytes: int = 1024 * MIB
    max_pdf_pages: int = 500
    max_docx_uncompressed_bytes: int = 256 * MIB
    max_xlsx_uncompressed_bytes: int = 512 * MIB
    max_docx_chars: int = 10_000_000
    max_xlsx_sheets: int = 100
    max_xlsx_rows: int = 100_000
    max_xlsx_cells: int = 1_000_000
    max_xlsx_chars: int = 20_000_000
    max_image_pixels: int = 40_000_000
    max_media_duration_seconds: int = 240 * 60
    max_url_download_bytes: int = 1024 * MIB
    max_processing_seconds: int = 900
    max_working_bytes: int = 512 * MIB


def _positive_setting(name: str, default: int, env: dict[str, str]) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    if not re.fullmatch(r"[0-9]+", raw):
        raise WorkloadConfigurationError(
            f"{name} must be a positive integer from 1 to {_MAX_SETTING}; got {raw!r}."
        )
    value = int(raw, 10)
    if value < 1 or value > _MAX_SETTING:
        raise WorkloadConfigurationError(
            f"{name} must be a positive integer from 1 to {_MAX_SETTING}; got {raw!r}."
        )
    return value


def load_workload_limits(env: dict[str, str] | None = None) -> WorkloadLimits:
    """Parse all controls eagerly so invalid settings fail before input processing."""
    values = os.environ if env is None else env
    office_override = values.get("GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES")
    if office_override is None:
        docx_office_bytes = 256 * MIB
        xlsx_office_bytes = 512 * MIB
    else:
        docx_office_bytes = _positive_setting(
            "GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES", 256 * MIB, values
        )
        xlsx_office_bytes = docx_office_bytes

    return WorkloadLimits(
        max_input_bytes=_positive_setting("GRAPHIFY_MAX_INPUT_BYTES", 100 * MIB, values),
        max_local_media_bytes=_positive_setting(
            "GRAPHIFY_MAX_LOCAL_MEDIA_BYTES", 1024 * MIB, values
        ),
        max_pdf_pages=_positive_setting("GRAPHIFY_MAX_PDF_PAGES", 500, values),
        max_docx_uncompressed_bytes=docx_office_bytes,
        max_xlsx_uncompressed_bytes=xlsx_office_bytes,
        max_docx_chars=_positive_setting("GRAPHIFY_MAX_DOCX_CHARS", 10_000_000, values),
        max_xlsx_sheets=_positive_setting("GRAPHIFY_MAX_XLSX_SHEETS", 100, values),
        max_xlsx_rows=_positive_setting("GRAPHIFY_MAX_XLSX_ROWS", 100_000, values),
        max_xlsx_cells=_positive_setting("GRAPHIFY_MAX_XLSX_CELLS", 1_000_000, values),
        max_xlsx_chars=_positive_setting("GRAPHIFY_MAX_XLSX_CHARS", 20_000_000, values),
        max_image_pixels=_positive_setting("GRAPHIFY_MAX_IMAGE_PIXELS", 40_000_000, values),
        max_media_duration_seconds=_positive_setting(
            "GRAPHIFY_MAX_MEDIA_DURATION_SECONDS", 240 * 60, values
        ),
        max_url_download_bytes=_positive_setting(
            "GRAPHIFY_MAX_VIDEO_BYTES", 1024 * MIB, values
        ),
        max_processing_seconds=_positive_setting(
            "GRAPHIFY_MAX_PROCESSING_SECONDS", 900, values
        ),
        max_working_bytes=_positive_setting(
            "GRAPHIFY_MAX_WORKING_BYTES", 512 * MIB, values
        ),
    )


class WorkloadBudget:
    """One monotonic deadline and accounted working-data budget for one input."""

    def __init__(
        self,
        path: Path | str,
        limits: WorkloadLimits,
        *,
        started_at: float | None = None,
    ) -> None:
        self.path = Path(path)
        self.limits = limits
        self.started_at = time.monotonic() if started_at is None else started_at

    def check_time(self, stage: str) -> None:
        elapsed = time.monotonic() - self.started_at
        if elapsed > self.limits.max_processing_seconds:
            raise WorkloadLimitExceeded(
                f"{self.path}: exceeded GRAPHIFY_MAX_PROCESSING_SECONDS "
                f"({elapsed:.3f}s > {self.limits.max_processing_seconds}s) during {stage}; "
                "the input was skipped whole."
            )

    def check_working_bytes(self, size: int, stage: str) -> None:
        if size > self.limits.max_working_bytes:
            raise WorkloadLimitExceeded(
                f"{self.path}: {stage} requires {size} accounted bytes, above "
                f"GRAPHIFY_MAX_WORKING_BYTES ({self.limits.max_working_bytes}); "
                "the input was skipped whole."
            )


def input_byte_limit(path: Path, limits: WorkloadLimits) -> tuple[int, str]:
    if path.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mp3", ".wav", ".m4a", ".ogg"}:
        return limits.max_local_media_bytes, "GRAPHIFY_MAX_LOCAL_MEDIA_BYTES"
    return limits.max_input_bytes, "GRAPHIFY_MAX_INPUT_BYTES"


def check_file_bytes(
    path: Path,
    limits: WorkloadLimits,
    budget: WorkloadBudget | None = None,
) -> int:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise WorkloadLimitExceeded(
            f"{path}: input size could not be established ({type(exc).__name__}: {exc}); "
            "the input was skipped."
        ) from exc
    limit, setting = input_byte_limit(path, limits)
    if size > limit:
        raise WorkloadLimitExceeded(
            f"{path}: {size} input bytes exceeds {setting} ({limit}); "
            "raise the setting or reduce the input."
        )
    if budget is not None:
        budget.check_time("input size check")
    return size


def check_limit(path: Path, value: int, limit: int, setting: str, units: str) -> None:
    if value > limit:
        raise WorkloadLimitExceeded(
            f"{path}: {value} {units} exceeds {setting} ({limit}); "
            "raise the setting or reduce the input."
        )


def office_uncompressed_bytes(
    path: Path,
    limit: int,
    setting: str,
    budget: WorkloadBudget,
) -> int:
    """Check declared ZIP expansion before a DOCX/XLSX parser opens the archive."""
    budget.check_time("Office archive preflight")
    total = 0
    with zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            total += max(0, member.file_size)
            if total > limit:
                raise WorkloadLimitExceeded(
                    f"{path}: declared ZIP expansion exceeds {setting} ({limit} bytes); "
                    "reduce the Office file or raise the setting."
                )
    budget.check_time("Office archive preflight")
    budget.check_working_bytes(total, "Office ZIP expansion")
    return total


def _png_dimensions(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as source:
        header = source.read(24)
    if len(header) >= 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
        return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
    return None


def _gif_dimensions(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as source:
        header = source.read(10)
    if len(header) >= 10 and header[:6] in (b"GIF87a", b"GIF89a"):
        return int.from_bytes(header[6:8], "little"), int.from_bytes(header[8:10], "little")
    return None


def _jpeg_dimensions(path: Path, budget: WorkloadBudget) -> tuple[int, int] | None:
    with path.open("rb") as source:
        if source.read(2) != b"\xff\xd8":
            return None
        while True:
            budget.check_time("JPEG header scan")
            byte = source.read(1)
            if not byte:
                return None
            if byte != b"\xff":
                continue
            marker_byte = source.read(1)
            while marker_byte == b"\xff":
                marker_byte = source.read(1)
            if not marker_byte:
                return None
            marker = marker_byte[0]
            if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
                if marker == 0xD9:
                    return None
                continue
            length_bytes = source.read(2)
            if len(length_bytes) != 2:
                return None
            length = int.from_bytes(length_bytes, "big")
            if length < 2:
                return None
            if marker in _JPEG_SOF_MARKERS:
                frame = source.read(5)
                if len(frame) != 5:
                    return None
                height = int.from_bytes(frame[1:3], "big")
                width = int.from_bytes(frame[3:5], "big")
                return width, height
            if marker == 0xDA:
                return None
            source.seek(length - 2, os.SEEK_CUR)


def _webp_dimensions(path: Path, budget: WorkloadBudget) -> tuple[int, int] | None:
    with path.open("rb") as source:
        header = source.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
            return None
        while True:
            budget.check_time("WebP header scan")
            chunk_header = source.read(8)
            if len(chunk_header) != 8:
                return None
            chunk_type = chunk_header[:4]
            chunk_size = int.from_bytes(chunk_header[4:8], "little")
            prefix = source.read(min(chunk_size, 10))
            if chunk_type == b"VP8X" and len(prefix) >= 10:
                width = 1 + int.from_bytes(prefix[4:7], "little")
                height = 1 + int.from_bytes(prefix[7:10], "little")
                return width, height
            if chunk_type == b"VP8L" and len(prefix) >= 5 and prefix[0] == 0x2F:
                width = 1 + prefix[1] + ((prefix[2] & 0x3F) << 8)
                height = 1 + (prefix[2] >> 6) + (prefix[3] << 2) + ((prefix[4] & 0x0F) << 10)
                return width, height
            if chunk_type == b"VP8 " and len(prefix) >= 10 and prefix[3:6] == b"\x9d\x01\x2a":
                width = int.from_bytes(prefix[6:8], "little") & 0x3FFF
                height = int.from_bytes(prefix[8:10], "little") & 0x3FFF
                return width, height
            source.seek(chunk_size - len(prefix) + (chunk_size & 1), os.SEEK_CUR)


def _svg_dimensions(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as source:
        header = source.read(_SVG_HEADER_BYTES)
    root = re.search(rb"<(?:[A-Za-z_][\w.-]*:)?svg\b([^>]*)>", header, re.IGNORECASE)
    if root is None:
        return None
    attributes = {
        key.decode("ascii", "ignore").lower(): value.decode("utf-8", "ignore")
        for key, _quote, value in re.findall(rb"([\w:.-]+)\s*=\s*([\"'])(.*?)\2", root.group(1))
    }

    def parse_length(value: str | None) -> float | None:
        if value is None:
            return None
        match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(px|pt|pc|in|cm|mm)?\s*", value, re.IGNORECASE)
        if match is None:
            return None
        number = float(match.group(1))
        unit = (match.group(2) or "px").lower()
        factors = {"px": 1.0, "pt": 96 / 72, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4}
        result = number * factors[unit]
        return result if math.isfinite(result) and result > 0 else None

    width = parse_length(attributes.get("width"))
    height = parse_length(attributes.get("height"))
    if width is None or height is None:
        viewbox = re.fullmatch(
            r"\s*[-+0-9.eE]+[ ,]+[-+0-9.eE]+[ ,]+([0-9]+(?:\.[0-9]+)?)[ ,]+([0-9]+(?:\.[0-9]+)?)\s*",
            attributes.get("viewbox", ""),
        )
        if viewbox is None:
            return None
        width = width or float(viewbox.group(1))
        height = height or float(viewbox.group(2))
    if not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0:
        return None
    return math.ceil(width), math.ceil(height)


def image_dimensions(path: Path, budget: WorkloadBudget) -> tuple[int, int] | None:
    ext = path.suffix.lower()
    if ext == ".png":
        return _png_dimensions(path)
    if ext in {".jpg", ".jpeg"}:
        return _jpeg_dimensions(path, budget)
    if ext == ".gif":
        return _gif_dimensions(path)
    if ext == ".webp":
        return _webp_dimensions(path, budget)
    if ext == ".svg":
        return _svg_dimensions(path)
    return None


def validate_image(
    path: Path,
    limits: WorkloadLimits,
    budget: WorkloadBudget,
) -> tuple[int, int]:
    try:
        dimensions = image_dimensions(path, budget)
    except OSError as exc:
        raise WorkloadLimitExceeded(
            f"{path}: image dimensions could not be read "
            f"({type(exc).__name__}: {exc}); the image was not sent to the semantic provider."
        ) from exc
    if dimensions is None:
        raise WorkloadLimitExceeded(
            f"{path}: image dimensions could not be established from its header; "
            "the image was not sent to the semantic provider. Replace or repair the image."
        )
    width, height = dimensions
    if width < 1 or height < 1:
        raise WorkloadLimitExceeded(
            f"{path}: image dimensions are invalid; the image was not sent to the semantic provider."
        )
    pixels = width * height
    check_limit(path, pixels, limits.max_image_pixels, "GRAPHIFY_MAX_IMAGE_PIXELS", "pixels")
    estimated_bytes = pixels * 4
    budget.check_working_bytes(estimated_bytes, "estimated RGBA image decode")
    budget.check_time("image header inspection")
    return width, height


def atomic_write_bytes(path: Path, data: bytes, budget: WorkloadBudget | None = None) -> None:
    """Publish a complete file with a sibling temporary and atomic replacement."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if budget is not None:
        budget.check_time("before temporary output write")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if budget is not None:
            budget.check_time("before output publication")
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def atomic_write_text(path: Path, text: str, budget: WorkloadBudget | None = None) -> int:
    encoded = text.encode("utf-8")
    if budget is not None:
        budget.check_working_bytes(len(encoded), "encoded output")
    atomic_write_bytes(path, encoded, budget)
    return len(encoded)
