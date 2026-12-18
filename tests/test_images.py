"""Unit tests for convertkit.core.images."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from PIL import Image, ImageCms

from convertkit.cli import (
    _build_parser,
    _needs_interactive_input,
    execute_batch_action,
    main as cli_main,
)
from convertkit.config import AppConfig
from convertkit.core.images import (
    HEIF_AVAILABLE,
    RESIZE_PRESETS,
    compress_image_to_size,
    convert_image,
    resize_image,
    resize_image_preset,
    strip_exif,
    transform_image,
)
from convertkit.core.registry import get_action, get_actions_for_files
from convertkit.core.utils import InvalidParameterError, UnsupportedFormatError


def _make_rgba_png(path: Path, size: tuple[int, int] = (200, 120)) -> Path:
    """Create a PNG with transparent outer area and an opaque red center."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(size[0] // 4, 3 * size[0] // 4):
        for y in range(size[1] // 4, 3 * size[1] // 4):
            img.putpixel((x, y), (220, 40, 40, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")
    return path


def _make_noisy_rgb_png(path: Path, size: tuple[int, int] = (900, 600)) -> Path:
    """Create a high-entropy RGB image suitable for testing size-targeted compression."""
    rng = random.Random(42)
    raw = bytes(rng.getrandbits(8) for _ in range(size[0] * size[1] * 3))
    img = Image.frombytes("RGB", size, raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")
    return path


def test_convert_png_transparency_to_jpeg_uses_white_background(tmp_path: Path) -> None:
    src = _make_rgba_png(tmp_path / "logo.png")
    res = convert_image(src, target_format="jpg")

    assert res.output_path.exists()
    assert res.output_path.suffix == ".jpg"
    assert res.output_path != src

    with Image.open(res.output_path) as out:
        assert out.mode == "RGB"
        corner = out.getpixel((5, 5))
        center = out.getpixel((100, 60))
        assert all(c >= 250 for c in corner)
        assert center[0] > 180 and center[1] < 80


def test_convert_never_overwrites_existing_output(tmp_path: Path) -> None:
    src = _make_rgba_png(tmp_path / "sample.png")
    first = convert_image(src, target_format="webp")
    second = convert_image(src, target_format="webp")

    assert first.output_path.exists()
    assert second.output_path.exists()
    assert first.output_path != second.output_path
    assert second.output_path.stem.endswith("_1")


def test_convert_unsupported_format_raises(tmp_path: Path) -> None:
    src = _make_rgba_png(tmp_path / "sample.png")
    with pytest.raises(UnsupportedFormatError):
        convert_image(src, target_format="xyz")


def test_resize_exact_keep_aspect_and_stretch(tmp_path: Path) -> None:
    src = _make_rgba_png(tmp_path / "banner.png", size=(400, 200))

    fit_res = resize_image(src, width=200, height=200, keep_aspect=True, fit_mode="fit")
    assert (fit_res.width, fit_res.height) == (200, 100)

    stretch_res = resize_image(src, width=200, height=200, keep_aspect=False)
    assert (stretch_res.width, stretch_res.height) == (200, 200)

    pct_res = resize_image(src, percent=50)
    assert (pct_res.width, pct_res.height) == (200, 100)


@pytest.mark.parametrize("preset_key", list(RESIZE_PRESETS.keys()))
def test_resize_presets_produce_exact_target_dimensions(tmp_path: Path, preset_key: str) -> None:
    _label, expected_w, expected_h = RESIZE_PRESETS[preset_key]
    src = _make_rgba_png(tmp_path / "photo.png", size=(600, 400))

    res = resize_image_preset(src, preset_key=preset_key, fit_mode="fill")
    assert res.output_path.exists()
    assert (res.width, res.height) == (expected_w, expected_h)


def test_compress_image_to_target_size(tmp_path: Path) -> None:
    src = _make_noisy_rgb_png(tmp_path / "detailed.png", size=(800, 600))
    target_kb = 60

    res = compress_image_to_size(src, target_kb=target_kb)
    assert res.output_path.exists()
    assert res.output_path.suffix == ".jpg"
    assert res.output_size <= target_kb * 1024

    with pytest.raises(InvalidParameterError):
        compress_image_to_size(src, target_kb=0)


def test_strip_exif_removes_metadata(tmp_path: Path) -> None:
    src = tmp_path / "camera_photo.jpg"
    img = Image.new("RGB", (160, 120), (30, 120, 200))
    exif = img.getexif()
    exif[271] = "TestCameraCorp"
    exif[272] = "Model X100"
    img.save(src, format="JPEG", exif=exif.tobytes())

    with Image.open(src) as before:
        assert before.getexif().get(271) == "TestCameraCorp"

    res = strip_exif(src)
    assert res.output_path.exists()
    with Image.open(res.output_path) as after:
        assert len(after.getexif()) == 0


def test_unicode_and_spaces_in_paths(tmp_path: Path) -> None:
    nested = tmp_path / "My Photos 日本語" / "café 2026 image.png"
    _make_rgba_png(nested, size=(120, 80))

    res = convert_image(nested, target_format="bmp")
    assert res.output_path.exists()
    assert res.output_path.parent == nested.parent
    assert res.output_path.suffix == ".bmp"


def test_convert_16bit_grayscale_png_does_not_clip_white(tmp_path: Path) -> None:
    src = tmp_path / "depth16.png"
    img = Image.new("I;16", (64, 64), 32768)
    img.save(src, format="PNG")

    res = convert_image(src, target_format="jpg")
    assert res.output_path.exists()
    with Image.open(res.output_path) as out:
        r, g, b = out.getpixel((32, 32))
        assert 115 <= r <= 140 and 115 <= g <= 140 and 115 <= b <= 140


def test_compress_panoramic_preserves_aspect_ratio(tmp_path: Path) -> None:
    src = _make_noisy_rgb_png(tmp_path / "pano.png", size=(1600, 200))
    res = compress_image_to_size(src, target_kb=25)
    assert res.output_size <= 25 * 1024
    expected_ratio = 1600 / 200
    actual_ratio = res.width / max(1, res.height)
    assert abs(actual_ratio - expected_ratio) < 0.35


def _make_asymmetric_rgba_png(path: Path) -> Path:
    """Create a 40x20 RGBA PNG with distinct transparent and corner-marker pixels."""
    img = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    img.putpixel((0, 0), (255, 0, 0, 255))
    img.putpixel((39, 0), (0, 255, 0, 255))
    img.putpixel((0, 19), (0, 0, 255, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")
    return path


def test_transform_image_rotations_dimensions_and_pixels(tmp_path: Path) -> None:
    src = _make_asymmetric_rgba_png(tmp_path / "marker.png")
    original_bytes = src.read_bytes()

    res_90 = transform_image(src, "rotate_90")
    assert res_90.output_path.stem == "marker_rotated_90"
    assert (res_90.width, res_90.height) == (20, 40)
    with Image.open(res_90.output_path) as out90:
        assert out90.mode == "RGBA"
        assert out90.getpixel((19, 0)) == (255, 0, 0, 255)
        assert out90.getpixel((19, 39)) == (0, 255, 0, 255)
        assert out90.getpixel((0, 0)) == (0, 0, 255, 255)
        assert out90.getpixel((10, 20)) == (0, 0, 0, 0)

    res_180 = transform_image(src, "rotate_180")
    assert res_180.output_path.stem == "marker_rotated_180"
    assert (res_180.width, res_180.height) == (40, 20)
    with Image.open(res_180.output_path) as out180:
        assert out180.getpixel((39, 19)) == (255, 0, 0, 255)
        assert out180.getpixel((0, 19)) == (0, 255, 0, 255)
        assert out180.getpixel((39, 0)) == (0, 0, 255, 255)

    res_270 = transform_image(src, "rotate_270")
    assert res_270.output_path.stem == "marker_rotated_270"
    assert (res_270.width, res_270.height) == (20, 40)
    with Image.open(res_270.output_path) as out270:
        assert out270.getpixel((0, 39)) == (255, 0, 0, 255)
        assert out270.getpixel((0, 0)) == (0, 255, 0, 255)
        assert out270.getpixel((19, 39)) == (0, 0, 255, 255)

    assert src.read_bytes() == original_bytes


def test_transform_image_flips_dimensions_and_pixels(tmp_path: Path) -> None:
    src = _make_asymmetric_rgba_png(tmp_path / "flip.png")

    res_h = transform_image(src, "flip_h")
    assert res_h.output_path.stem == "flip_flipped_h"
    assert (res_h.width, res_h.height) == (40, 20)
    with Image.open(res_h.output_path) as out_h:
        assert out_h.getpixel((39, 0)) == (255, 0, 0, 255)
        assert out_h.getpixel((0, 0)) == (0, 255, 0, 255)
        assert out_h.getpixel((39, 19)) == (0, 0, 255, 255)

    res_v = transform_image(src, "flip_v")
    assert res_v.output_path.stem == "flip_flipped_v"
    assert (res_v.width, res_v.height) == (40, 20)
    with Image.open(res_v.output_path) as out_v:
        assert out_v.getpixel((0, 19)) == (255, 0, 0, 255)
        assert out_v.getpixel((39, 19)) == (0, 255, 0, 255)
        assert out_v.getpixel((0, 0)) == (0, 0, 255, 255)


@pytest.mark.parametrize(
    ("ext", "pillow_fmt"),
    [
        (".jpg", "JPEG"),
        (".webp", "WEBP"),
        (".bmp", "BMP"),
        (".tiff", "TIFF"),
    ],
)
def test_transform_image_supported_formats(tmp_path: Path, ext: str, pillow_fmt: str) -> None:
    src = tmp_path / f"sample{ext}"
    Image.new("RGB", (40, 20), (30, 100, 200)).save(src, format=pillow_fmt)

    res = transform_image(src, "rotate_90")
    assert res.output_path.exists()
    assert res.output_path.suffix == ext
    assert (res.width, res.height) == (20, 40)


def test_transform_image_preserves_icc_profile(tmp_path: Path) -> None:
    src = tmp_path / "icc_sample.png"
    icc_bytes = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.new("RGB", (30, 15), (40, 120, 200)).save(src, format="PNG", icc_profile=icc_bytes)

    res = transform_image(src, "rotate_180")
    with Image.open(res.output_path) as out:
        assert out.info.get("icc_profile") == icc_bytes


def test_transform_image_heic_outputs_jpeg(tmp_path: Path) -> None:
    if not HEIF_AVAILABLE:
        pytest.skip("pillow-heif is not installed")

    src = tmp_path / "iphone_photo.heic"
    Image.new("RGB", (40, 20), (120, 160, 200)).save(src, format="HEIF")

    res = transform_image(src, "rotate_90")
    assert res.output_path.exists()
    assert res.output_path.suffix == ".jpg"
    assert res.output_path.stem == "iphone_photo_rotated_90"
    assert (res.width, res.height) == (20, 40)


def test_transform_image_normalizes_exif_orientation(tmp_path: Path) -> None:
    src = tmp_path / "exif_rot6.jpg"
    # Stored 40x20 with EXIF orientation 6 (visually 20x40 upright after exif_transpose).
    img = Image.new("RGB", (40, 20), (0, 0, 0))
    for x in range(10):
        for y in range(10):
            img.putpixel((x, y), (240, 20, 20))
    exif = img.getexif()
    exif[274] = 6
    img.save(src, format="JPEG", exif=exif.tobytes(), quality=95)

    res = transform_image(src, "rotate_90")
    # 20x40 upright rotated 90° clockwise -> 40x20.
    assert (res.width, res.height) == (40, 20)
    with Image.open(res.output_path) as out:
        # Storage (0,0) -> EXIF 6 puts it at top-right (19,0) of 20x40 -> +90° CW puts it at (39,19).
        r, g, b = out.getpixel((35, 15))
        assert r > 180 and g < 60 and b < 60


def test_transform_image_safety_unique_paths_and_unicode_dir(tmp_path: Path) -> None:
    src = _make_asymmetric_rgba_png(tmp_path / "My Photos 日本語" / "café 2026.png")
    out_dir = tmp_path / "custom output"

    first = transform_image(src, "flip_h", output_dir=out_dir)
    second = transform_image(src, "flip_h", output_dir=out_dir)

    assert first.output_path.parent == out_dir
    assert first.output_path.stem == "café 2026_flipped_h"
    assert second.output_path.stem == "café 2026_flipped_h_1"
    assert first.output_path != second.output_path


def test_transform_image_validation_errors(tmp_path: Path) -> None:
    src = _make_asymmetric_rgba_png(tmp_path / "valid.png")

    with pytest.raises(InvalidParameterError):
        transform_image(src, "rotate_45")  # type: ignore[arg-type]

    with pytest.raises(InvalidParameterError):
        transform_image(src, "")  # type: ignore[arg-type]

    with pytest.raises(InvalidParameterError):
        transform_image(src, 90)  # type: ignore[arg-type]

    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("not an image", encoding="utf-8")
    with pytest.raises(UnsupportedFormatError):
        transform_image(bad_ext, "rotate_90")

    with pytest.raises(FileNotFoundError):
        transform_image(tmp_path / "missing.png", "rotate_90")


def test_transform_image_registry_batch_and_cli_integration(tmp_path: Path) -> None:
    spec = get_action("img-rotate")
    assert spec is not None
    assert spec.needs_dialog is True

    src = _make_asymmetric_rgba_png(tmp_path / "cli_pic.png")
    assert any(a.id == "img-rotate" for a in get_actions_for_files([src]))

    assert _needs_interactive_input("img-rotate", {}) is True
    assert _needs_interactive_input("img-rotate", {"transform": "flip_h"}) is False

    parsed = _build_parser().parse_args(
        ["--action", "img-rotate", "--transform", "flip_v", str(src)]
    )
    assert parsed.transform == "flip_v"

    batch_out = tmp_path / "batch_out"
    outputs, summary = execute_batch_action(
        "img-rotate",
        [src],
        {"transform": "rotate_90", "output_dir": str(batch_out)},
        AppConfig(),
    )
    assert len(outputs) == 1
    assert outputs[0].parent == batch_out
    assert "90" in summary

    cli_out = tmp_path / "cli_out"
    exit_code = cli_main(
        [
            "--action",
            "img-rotate",
            "--transform",
            "rotate_270",
            "--output-dir",
            str(cli_out),
            "--no-gui",
            str(src),
        ]
    )
    assert exit_code == 0
    cli_files = list(cli_out.glob("*.png"))
    assert len(cli_files) == 1
    with Image.open(cli_files[0]) as out:
        assert out.size == (20, 40)
