"""File validation and metadata removal (no database needed)."""

import io

import pytest
from fastapi import UploadFile
from PIL import Image
from src.app.services import document_files
from src.app.services.document_files import FileTooLargeError, UnsupportedFileError

GPS_IFD = 0x8825
ORIENTATION = 0x0112


def _jpeg_with_gps(orientation: int = 1) -> bytes:
    image = Image.new("RGB", (40, 20), "red")
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # Make
    exif[ORIENTATION] = orientation
    exif[GPS_IFD] = {1: "N", 2: (48.0, 51.0, 24.0)}
    output = io.BytesIO()
    image.save(output, format="JPEG", exif=exif.tobytes())
    return output.getvalue()


def _png_with_text() -> bytes:
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Author", "Lucas Martin")
    output = io.BytesIO()
    Image.new("RGBA", (10, 10), "blue").save(output, format="PNG", pnginfo=info)
    return output.getvalue()


def test_the_type_comes_from_the_magic_bytes():
    assert document_files.sniff_mime_type(b"%PDF-1.4 ...") == "application/pdf"
    assert document_files.sniff_mime_type(_jpeg_with_gps()) == "image/jpeg"
    assert document_files.sniff_mime_type(_png_with_text()) == "image/png"


@pytest.mark.parametrize(
    "content",
    [b"MZ\x90\x00 an executable renamed .pdf", b"<html><script>", b"GIF89a....", b"PK\x03\x04"],
)
def test_a_spoofed_or_unsupported_file_is_refused(content):
    with pytest.raises(UnsupportedFileError) as exc:
        document_files.sanitize(content)
    assert exc.value.status_code == 415


def test_a_fake_image_with_a_jpeg_signature_is_refused():
    with pytest.raises(UnsupportedFileError):
        document_files.sanitize(b"\xff\xd8\xff" + b"not really an image" * 10)


def test_exif_and_gps_are_removed_from_jpeg():
    original = _jpeg_with_gps()
    assert Image.open(io.BytesIO(original)).getexif().get(GPS_IFD)

    mime_type, clean = document_files.sanitize(original)

    assert mime_type == "image/jpeg"
    with Image.open(io.BytesIO(clean)) as image:
        assert not image.getexif()
        assert "exif" not in image.info
    assert b"PhoneMaker" not in clean


def test_the_orientation_is_applied_before_the_exif_is_removed():
    # Orientation 6 = rotated 90°: the stored pixels must become upright (20 x 40).
    _, clean = document_files.sanitize(_jpeg_with_gps(orientation=6))

    with Image.open(io.BytesIO(clean)) as image:
        assert image.size == (20, 40)


def test_png_text_chunks_are_removed():
    _, clean = document_files.sanitize(_png_with_text())

    assert b"Lucas Martin" not in clean
    with Image.open(io.BytesIO(clean)) as image:
        assert image.mode == "RGBA"


def test_a_pdf_is_kept_as_is():
    content = b"%PDF-1.7\n1 0 obj\n%%EOF\n"
    assert document_files.sanitize(content) == ("application/pdf", content)


def test_huge_images_are_refused(monkeypatch):
    monkeypatch.setattr(document_files, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(UnsupportedFileError):
        document_files.sanitize(_jpeg_with_gps())


async def test_the_upload_is_read_up_to_the_limit_only():
    upload = UploadFile(io.BytesIO(b"x" * 101), filename="big.pdf")

    with pytest.raises(FileTooLargeError) as exc:
        await document_files.read_limited(upload, max_bytes=100, max_mb=1)
    assert exc.value.status_code == 413


async def test_an_empty_upload_is_refused():
    with pytest.raises(UnsupportedFileError):
        await document_files.read_limited(UploadFile(io.BytesIO(b""), filename="a"), 100, 1)


@pytest.mark.parametrize(
    "name,expected",
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\lucas\\Passeport.pdf", "Passeport.pdf"),
        ("visa\x00\n.pdf", "visa.pdf"),
        ("   ", "document"),
        (None, "document"),
        ("é" * 300, "é" * 255),
    ],
)
def test_file_names_are_cleaned(name, expected):
    assert document_files.clean_filename(name) == expected


@pytest.mark.parametrize(
    "name,mime_type,expected",
    [
        ("Passeport", "application/pdf", "Passeport.pdf"),
        ("Passeport.PDF", "application/pdf", "Passeport.PDF"),
        ("CNI.jpeg", "image/jpeg", "CNI.jpeg"),
        ("CNI", "image/png", "CNI.png"),
    ],
)
def test_the_download_name_has_the_right_extension(name, mime_type, expected):
    assert document_files.download_name(name, mime_type) == expected
