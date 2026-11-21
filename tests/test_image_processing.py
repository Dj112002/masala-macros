import io

import pytest
from PIL import Image

from app.services.image_processing import ImageError, prepare_image
from tests.fakes import make_image_bytes


def open_out(prepared):
    return Image.open(io.BytesIO(prepared.jpeg))


def test_large_jpeg_is_shrunk_and_keeps_aspect_ratio():
    p = prepare_image(make_image_bytes(size=(4000, 3000)), max_side=1024)
    assert (p.width, p.height) == (1024, 768)
    assert open_out(p).format == "JPEG"
    assert p.original_format == "JPEG"


def test_small_image_is_not_enlarged():
    p = prepare_image(make_image_bytes(size=(500, 300)), max_side=1024)
    assert (p.width, p.height) == (500, 300)


def test_png_with_transparency_becomes_rgb_jpeg():
    p = prepare_image(make_image_bytes(fmt="PNG", mode="RGBA"), max_side=1024)
    assert open_out(p).mode == "RGB"


def test_webp_supported():
    assert prepare_image(make_image_bytes(fmt="WEBP"), max_side=1024).original_format == "WEBP"


def test_avif_supported():
    """Images saved from websites are often AVIF, even when the file is named .jpg."""
    p = prepare_image(make_image_bytes(fmt="AVIF"), max_side=1024)
    assert p.original_format == "AVIF"
    assert open_out(p).format == "JPEG"


def test_exif_and_gps_are_removed():
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"               # camera make
    exif[0x8825] = {1: "N", 2: (51.0, 30.0, 0.0)}  # GPS info
    original = make_image_bytes(exif=exif)
    assert Image.open(io.BytesIO(original)).getexif()  # the input really has EXIF
    p = prepare_image(original, max_side=1024)
    assert not open_out(p).getexif()
    assert b"PhoneMaker" not in p.jpeg


def test_exif_rotation_is_applied():
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90° clockwise" (how phones store portrait photos)
    p = prepare_image(make_image_bytes(size=(800, 600), exif=exif), max_side=1024)
    assert (p.width, p.height) == (600, 800)


@pytest.mark.parametrize("data,status", [
    (b"", 400),
    (b"this is not an image at all", 415),
    (b"%PDF-1.4 fake pdf", 415),
])
def test_non_images_rejected(data, status):
    with pytest.raises(ImageError) as exc:
        prepare_image(data, max_side=1024)
    assert exc.value.status == status


def test_unsupported_format_rejected():
    with pytest.raises(ImageError) as exc:
        prepare_image(make_image_bytes(fmt="BMP"), max_side=1024)
    assert exc.value.status == 415


def test_tiny_image_rejected():
    with pytest.raises(ImageError, match="too small"):
        prepare_image(make_image_bytes(size=(40, 40)), max_side=1024)
