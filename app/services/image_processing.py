"""Validate and prepare an uploaded meal photo before the AI sees it (Architecture §4 step 1).

Example: a 4032×3024 iPhone HEIC photo (3.1 MB, with GPS location in its EXIF data)
  -> verified as a real image (by content, not file name)
  -> rotated upright using its EXIF orientation
  -> shrunk to 1024×768
  -> re-saved as JPEG quality 85 (~150 KB) with NO EXIF/GPS data
The original bytes are never stored.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

pillow_heif.register_heif_opener()  # lets Pillow open HEIC/HEIF photos from iPhones/iPads

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF", "AVIF"}  # AVIF: common for images saved from websites
MIN_SIDE_PX = 64
MAX_PIXELS = 60_000_000  # ~60 MP; protects against "decompression bomb" images
JPEG_QUALITY = 85


class ImageError(ValueError):
    """A problem with the uploaded image, with a message safe to show the user."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class PreparedImage:
    jpeg: bytes
    width: int
    height: int
    original_format: str
    original_bytes: int


def prepare_image(data: bytes, *, max_side: int) -> PreparedImage:
    if not data:
        raise ImageError("The file is empty. Please choose a photo.")

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            probe.verify()  # checks the file structure without decoding all pixels
        img = Image.open(io.BytesIO(data))  # verify() leaves the image unusable; reopen
        img.load()
    except Image.DecompressionBombError as exc:
        raise ImageError("That image is too large to process. Please use a normal photo.", 413) from exc
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ImageError("That file isn't a supported image. Please upload a JPG, PNG, HEIC, WEBP or AVIF photo.", 415) from exc

    if fmt not in ALLOWED_FORMATS:
        raise ImageError("That image type isn't supported. Please upload a JPG, PNG, HEIC, WEBP or AVIF photo.", 415)

    img = ImageOps.exif_transpose(img)  # apply the phone's rotation BEFORE we drop the EXIF data
    if min(img.size) < MIN_SIDE_PX:
        raise ImageError("That image is too small to recognize food. Please use a larger photo.")

    # Flatten transparency onto white (JPEG has no alpha channel), then convert to plain RGB.
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        background = Image.new("RGB", img.size, (255, 255, 255))
        background.paste(img.convert("RGBA"), mask=img.convert("RGBA").getchannel("A"))
        img = background
    else:
        img = img.convert("RGB")

    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)  # keeps aspect ratio; never enlarges

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)  # no exif= argument -> metadata dropped
    return PreparedImage(
        jpeg=out.getvalue(),
        width=img.width,
        height=img.height,
        original_format=fmt,
        original_bytes=len(data),
    )
