"""Validation and minimisation of the uploaded files, before encryption.

The type is read from the magic bytes, never from the client's Content-Type or extension.
Images are re-encoded without metadata (EXIF: GPS position, device, date; XMP; text chunks).
"""

import io
import re
import unicodedata

from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

from src.app.core.exceptions import StudaFlyException

PDF = "application/pdf"
JPEG = "image/jpeg"
PNG = "image/png"

EXTENSIONS = {PDF: ".pdf", JPEG: ".jpg", PNG: ".png"}

_SIGNATURES = (
    (b"%PDF-", PDF),
    (b"\xff\xd8\xff", JPEG),
    (b"\x89PNG\r\n\x1a\n", PNG),
)
_PIL_FORMATS = {JPEG: "JPEG", PNG: "PNG"}

# A scanned A4 page at 600 dpi is ~35 Mpx: anything above is refused (decompression bombs).
MAX_IMAGE_PIXELS = 50_000_000
JPEG_QUALITY = 90
_READ_CHUNK = 1024 * 1024


class FileTooLargeError(StudaFlyException):
    def __init__(self, max_mb: int) -> None:
        super().__init__(
            f"The file exceeds the {max_mb} MB limit", code="FILE_TOO_LARGE", status_code=413
        )


class UnsupportedFileError(StudaFlyException):
    def __init__(self, message: str = "Only PDF, JPEG and PNG files are accepted") -> None:
        super().__init__(message, code="UNSUPPORTED_FILE_TYPE", status_code=415)


async def read_limited(file: UploadFile, max_bytes: int, max_mb: int) -> bytes:
    """Reads the upload by chunks and stops as soon as it is too large."""
    buffer = bytearray()
    while chunk := await file.read(_READ_CHUNK):
        buffer.extend(chunk)
        if len(buffer) > max_bytes:
            raise FileTooLargeError(max_mb)
    if not buffer:
        raise UnsupportedFileError("The file is empty")
    return bytes(buffer)


def sniff_mime_type(data: bytes) -> str:
    for signature, mime_type in _SIGNATURES:
        if data.startswith(signature):
            return mime_type
    raise UnsupportedFileError()


def strip_image_metadata(data: bytes, mime_type: str) -> bytes:
    """Re-encodes the image with only its pixels (and colour profile), upright."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != _PIL_FORMATS[mime_type]:
                raise UnsupportedFileError("The file content does not match an image")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise UnsupportedFileError("The image is too large")
            icc_profile = image.info.get("icc_profile")
            upright = ImageOps.exif_transpose(image)
            clean = upright.copy()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError):
        raise UnsupportedFileError("The image is corrupted") from None

    clean.info = {}
    options: dict = {"icc_profile": icc_profile} if icc_profile else {}
    if mime_type == JPEG:
        if clean.mode not in ("RGB", "L", "CMYK"):
            clean = clean.convert("RGB")
        options |= {"quality": JPEG_QUALITY, "optimize": True}
    output = io.BytesIO()
    clean.save(output, format=_PIL_FORMATS[mime_type], **options)
    return output.getvalue()


def sanitize(data: bytes) -> tuple[str, bytes]:
    """(mime type, content to store)."""
    mime_type = sniff_mime_type(data)
    if mime_type == PDF:
        return mime_type, data
    return mime_type, strip_image_metadata(data, mime_type)


_UNSAFE = re.compile(r"[\x00-\x1f\x7f/\\]")


def clean_filename(name: str | None, fallback: str = "document") -> str:
    """Keeps a readable name without path or control characters."""
    name = unicodedata.normalize("NFC", (name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    name = _UNSAFE.sub("", name).strip().strip(".")
    return name[:255] or fallback


def download_name(display_name: str, mime_type: str) -> str:
    extension = EXTENSIONS.get(mime_type, "")
    if extension and not display_name.lower().endswith(extension):
        if not (mime_type == JPEG and display_name.lower().endswith(".jpeg")):
            return f"{display_name}{extension}"
    return display_name
