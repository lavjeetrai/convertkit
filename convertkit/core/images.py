"""Offline image conversion, resizing, rotation/flip, compression, and EXIF stripping."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Literal

from PIL import Image, ImageOps

from convertkit.core.utils import (
    ConvertKitError,
    InvalidParameterError,
    UnsupportedFormatError,
    ensure_file_exists,
    format_file_size,
    normalize_ext,
    unique_output_path,
)

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:
    HEIF_AVAILABLE = False

IMAGE_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tiff",
    ".tif",
    ".heic",
    ".heif",
)

FORMAT_MAP: dict[str, tuple[str, str]] = {
    "png": ("PNG", ".png"),
    "jpg": ("JPEG", ".jpg"),
    "jpeg": ("JPEG", ".jpg"),
    "webp": ("WEBP", ".webp"),
    "bmp": ("BMP", ".bmp"),
    "tiff": ("TIFF", ".tiff"),
    "tif": ("TIFF", ".tiff"),
}

NO_ALPHA_FORMATS: frozenset[str] = frozenset({"JPEG", "BMP"})

RESIZE_PRESETS: dict[str, tuple[str, int, int]] = {
    "instagram": ("Instagram Post (1080x1080)", 1080, 1080),
    "whatsapp": ("WhatsApp DP (500x500)", 500, 500),
    "passport": ("Passport Photo (413x531)", 413, 531),
    "hd": ("HD (1280x720)", 1280, 720),
    "full_hd": ("Full HD (1920x1080)", 1920, 1080),
}

FitMode = Literal["fit", "fill", "stretch"]
ImageTransform = Literal["rotate_90", "rotate_180", "rotate_270", "flip_h", "flip_v"]

_IMAGE_TRANSFORMS: dict[str, tuple[Image.Transpose, str, str]] = {
    "rotate_90": (Image.Transpose.ROTATE_270, "_rotated_90", "Rotated 90° clockwise"),
    "rotate_180": (Image.Transpose.ROTATE_180, "_rotated_180", "Rotated 180°"),
    "rotate_270": (Image.Transpose.ROTATE_90, "_rotated_270", "Rotated 270° clockwise"),
    "flip_h": (Image.Transpose.FLIP_LEFT_RIGHT, "_flipped_h", "Flipped horizontally"),
    "flip_v": (Image.Transpose.FLIP_TOP_BOTTOM, "_flipped_v", "Flipped vertically"),
}


@dataclass(frozen=True)
class ImageOperationResult:
    """Metadata returned after completing an image operation."""

    output_path: Path
    original_size: int
    output_size: int
    width: int
    height: int
    details: str = ""


def _open_image(input_path: Path) -> Image.Image:
    """Open an image file with validation and automatic EXIF orientation handling."""
    path = ensure_file_exists(input_path)
    ext = normalize_ext(path)
    if ext not in IMAGE_EXTENSIONS:
        raise UnsupportedFormatError(f"Unsupported image format: '{ext or 'unknown'}'.")
    if ext in {".heic", ".heif"} and not HEIF_AVAILABLE:
        raise ConvertKitError(
            "HEIC/HEIF support requires 'pillow-heif'. Install it with: pip install pillow-heif"
        )

    try:
        with Image.open(path) as img:
            img.load()
            transposed = ImageOps.exif_transpose(img)
            return transposed.copy()
    except Exception as exc:
        raise ConvertKitError(f"Failed to open image '{path.name}': {exc}") from exc


def _has_transparency(img: Image.Image) -> bool:
    """Check whether an image carries an alpha channel or palette transparency."""
    if img.mode in ("RGBA", "LA", "PA"):
        return True
    if img.mode == "P" and "transparency" in img.info:
        return True
    return False


def _normalize_high_bit_depth(img: Image.Image) -> Image.Image:
    """Scale 16-bit grayscale images into 8-bit space safely across Pillow 10/11."""
    if img.mode.startswith("I;16"):
        return img.convert("I").point(lambda p: p / 256.0).convert("L")
    if img.mode == "I":
        extrema = img.getextrema()
        max_val = extrema[1] if isinstance(extrema, tuple) else 255
        if max_val > 255:
            scale = 255.0 / max_val
            return img.point(lambda p: p * scale).convert("L")
        return img.convert("L")
    if img.mode == "F":
        return img.convert("L")
    return img


def _prepare_for_format(img: Image.Image, pillow_format: str) -> Image.Image:
    """Convert image color mode safely for the target Pillow encoder."""
    img = _normalize_high_bit_depth(img)

    if pillow_format in NO_ALPHA_FORMATS:
        if _has_transparency(img):
            rgba = img.convert("RGBA")
            white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            composited = Image.alpha_composite(white_bg, rgba)
            return composited.convert("RGB")
        if img.mode != "RGB":
            return img.convert("RGB")
        return img

    if pillow_format == "WEBP":
        if _has_transparency(img):
            return img.convert("RGBA")
        if img.mode not in ("RGB", "RGBA"):
            return img.convert("RGB")
        return img

    if pillow_format == "PNG":
        if img.mode in ("CMYK", "YCbCr"):
            return img.convert("RGB")
        if img.mode == "P" and "transparency" in img.info:
            return img.convert("RGBA")
        return img

    if pillow_format == "TIFF":
        if img.mode == "YCbCr":
            return img.convert("RGB")
        return img

    return img


def _save_image(
    img: Image.Image,
    output_path: Path,
    pillow_format: str,
    quality: int = 92,
    strip_metadata: bool = False,
) -> None:
    """Save a Pillow Image using format-appropriate encoder options."""
    prepared = _prepare_for_format(img, pillow_format)
    save_kwargs: dict[str, object] = {}

    if pillow_format == "JPEG":
        save_kwargs["quality"] = max(1, min(100, quality))
        save_kwargs["optimize"] = True
        save_kwargs["subsampling"] = 0 if quality >= 90 else 2
    elif pillow_format == "WEBP":
        save_kwargs["quality"] = max(1, min(100, quality))
        save_kwargs["method"] = 4
    elif pillow_format == "PNG":
        save_kwargs["optimize"] = True
    elif pillow_format == "TIFF":
        save_kwargs["compression"] = "tiff_deflate"

    if not strip_metadata and prepared.mode == img.mode:
        icc = img.info.get("icc_profile")
        if icc and pillow_format in ("JPEG", "PNG", "WEBP", "TIFF"):
            save_kwargs["icc_profile"] = icc

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prepared.save(output_path, format=pillow_format, **save_kwargs)


def _infer_output_format(input_path: Path) -> tuple[str, str]:
    """Infer an output Pillow format and extension for in-place style operations."""
    ext = normalize_ext(input_path).lstrip(".")
    if ext in FORMAT_MAP:
        return FORMAT_MAP[ext]
    return ("JPEG", ".jpg")


def convert_image(
    input_path: str | Path,
    target_format: str,
    output_dir: Path | None = None,
    quality: int = 92,
) -> ImageOperationResult:
    """Convert an image to a different format (PNG, JPEG, WebP, BMP, TIFF)."""
    src = ensure_file_exists(input_path)
    fmt_key = target_format.strip().lower().lstrip(".")
    if fmt_key not in FORMAT_MAP:
        allowed = ", ".join(sorted({"png", "jpg", "webp", "bmp", "tiff"}))
        raise UnsupportedFormatError(
            f"Unsupported target format '{target_format}'. Supported formats: {allowed}."
        )

    pillow_format, target_ext = FORMAT_MAP[fmt_key]
    original_size = src.stat().st_size

    img = _open_image(src)
    suffix = "_converted" if normalize_ext(src) == target_ext else ""
    out_path = unique_output_path(src, suffix=suffix, new_ext=target_ext, output_dir=output_dir)

    _save_image(img, out_path, pillow_format=pillow_format, quality=quality)
    output_size = out_path.stat().st_size

    return ImageOperationResult(
        output_path=out_path,
        original_size=original_size,
        output_size=output_size,
        width=img.width,
        height=img.height,
        details=f"Converted to {pillow_format} ({img.width}x{img.height})",
    )


def resize_image(
    input_path: str | Path,
    width: int | None = None,
    height: int | None = None,
    keep_aspect: bool = True,
    percent: float | None = None,
    fit_mode: FitMode = "fit",
    output_dir: Path | None = None,
    suffix: str | None = None,
    quality: int = 92,
) -> ImageOperationResult:
    """Resize an image by exact pixel dimensions or by a percentage factor."""
    src = ensure_file_exists(input_path)
    original_size = src.stat().st_size
    img = _open_image(src)
    orig_w, orig_h = img.size

    if percent is not None:
        if percent <= 0 or percent > 1000:
            raise InvalidParameterError("Resize percentage must be between 1 and 1000.")
        new_w = max(1, round(orig_w * (percent / 100.0)))
        new_h = max(1, round(orig_h * (percent / 100.0)))
        resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        auto_suffix = f"_{int(round(percent))}pct"
    else:
        if width is None and height is None:
            raise InvalidParameterError("Provide at least width, height, or percent.")
        if width is not None and width <= 0:
            raise InvalidParameterError("Width must be a positive integer.")
        if height is not None and height <= 0:
            raise InvalidParameterError("Height must be a positive integer.")

        if width is not None and height is not None:
            if not keep_aspect or fit_mode == "stretch":
                resized = img.resize((width, height), Image.Resampling.LANCZOS)
            elif fit_mode == "fill":
                resized = ImageOps.fit(img, (width, height), method=Image.Resampling.LANCZOS)
            else:
                scale = min(width / orig_w, height / orig_h)
                new_w = max(1, round(orig_w * scale))
                new_h = max(1, round(orig_h * scale))
                resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        elif width is not None:
            new_h = max(1, round(orig_h * (width / orig_w)))
            resized = img.resize((width, new_h), Image.Resampling.LANCZOS)
        else:
            assert height is not None
            new_w = max(1, round(orig_w * (height / orig_h)))
            resized = img.resize((new_w, height), Image.Resampling.LANCZOS)

        auto_suffix = f"_{resized.width}x{resized.height}"

    pillow_format, out_ext = _infer_output_format(src)
    final_suffix = suffix if suffix is not None else auto_suffix
    out_path = unique_output_path(src, suffix=final_suffix, new_ext=out_ext, output_dir=output_dir)

    _save_image(resized, out_path, pillow_format=pillow_format, quality=quality)
    output_size = out_path.stat().st_size

    return ImageOperationResult(
        output_path=out_path,
        original_size=original_size,
        output_size=output_size,
        width=resized.width,
        height=resized.height,
        details=f"Resized {orig_w}x{orig_h} -> {resized.width}x{resized.height}",
    )


def resize_image_preset(
    input_path: str | Path,
    preset_key: str,
    fit_mode: FitMode = "fill",
    output_dir: Path | None = None,
) -> ImageOperationResult:
    """Resize an image using one of the built-in named presets."""
    key = preset_key.strip().lower()
    if key not in RESIZE_PRESETS:
        valid = ", ".join(RESIZE_PRESETS.keys())
        raise InvalidParameterError(f"Unknown preset '{preset_key}'. Valid presets: {valid}.")

    label, width, height = RESIZE_PRESETS[key]
    result = resize_image(
        input_path=input_path,
        width=width,
        height=height,
        keep_aspect=(fit_mode != "stretch"),
        fit_mode=fit_mode,
        output_dir=output_dir,
        suffix=f"_{key}",
    )
    return ImageOperationResult(
        output_path=result.output_path,
        original_size=result.original_size,
        output_size=result.output_size,
        width=result.width,
        height=result.height,
        details=f"Preset {label}: {result.width}x{result.height}",
    )


def _encode_jpeg_bytes(rgb_img: Image.Image, quality: int) -> bytes:
    """Encode an RGB Pillow image to JPEG in memory and return its bytes."""
    buf = BytesIO()
    rgb_img.save(
        buf,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
    )
    return buf.getvalue()


def compress_image_to_size(
    input_path: str | Path,
    target_kb: int,
    output_dir: Path | None = None,
    min_quality: int = 20,
    max_quality: int = 95,
) -> ImageOperationResult:
    """Compress an image so the output JPEG fits within `target_kb` kilobytes."""
    if target_kb <= 0:
        raise InvalidParameterError("Target file size must be greater than 0 KB.")
    if not (1 <= min_quality <= max_quality <= 100):
        raise InvalidParameterError("Quality bounds must satisfy 1 <= min_quality <= max_quality <= 100.")

    src = ensure_file_exists(input_path)
    original_size = src.stat().st_size
    target_bytes = target_kb * 1024

    img = _open_image(src)
    rgb = _prepare_for_format(img, "JPEG")

    working = rgb
    scale = 1.0
    chosen_bytes: bytes | None = None
    chosen_quality = max_quality
    min_long_edge = 64

    while True:
        high_bytes = _encode_jpeg_bytes(working, max_quality)
        if len(high_bytes) <= target_bytes:
            chosen_bytes = high_bytes
            chosen_quality = max_quality
            break

        low_bytes = _encode_jpeg_bytes(working, min_quality)
        if len(low_bytes) <= target_bytes:
            lo, hi = min_quality, max_quality
            best_bytes = low_bytes
            best_q = min_quality
            while lo <= hi:
                mid = (lo + hi) // 2
                mid_bytes = _encode_jpeg_bytes(working, mid)
                if len(mid_bytes) <= target_bytes:
                    best_bytes = mid_bytes
                    best_q = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            chosen_bytes = best_bytes
            chosen_quality = best_q
            break

        scale *= 0.85
        new_w = max(1, round(rgb.width * scale))
        new_h = max(1, round(rgb.height * scale))
        if max(new_w, new_h) < min_long_edge or (new_w == working.width and new_h == working.height):
            chosen_bytes = low_bytes
            chosen_quality = min_quality
            break
        working = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)

    assert chosen_bytes is not None
    out_path = unique_output_path(
        src,
        suffix=f"_compressed_{target_kb}kb",
        new_ext=".jpg",
        output_dir=output_dir,
    )
    out_path.write_bytes(chosen_bytes)
    output_size = len(chosen_bytes)

    return ImageOperationResult(
        output_path=out_path,
        original_size=original_size,
        output_size=output_size,
        width=working.width,
        height=working.height,
        details=(
            f"Compressed {format_file_size(original_size)} -> {format_file_size(output_size)} "
            f"(quality={chosen_quality}, {working.width}x{working.height})"
        ),
    )


def strip_exif(
    input_path: str | Path,
    output_dir: Path | None = None,
    quality: int = 95,
) -> ImageOperationResult:
    """Strip all EXIF, GPS, XMP, and text metadata while preserving visual orientation."""
    src = ensure_file_exists(input_path)
    original_size = src.stat().st_size

    img = _normalize_high_bit_depth(_open_image(src))
    if img.mode in ("P", "PA"):
        pixel_src = (
            img.convert("RGBA")
            if img.mode == "PA" or "transparency" in img.info
            else img.convert("RGB")
        )
    else:
        pixel_src = img

    clean = Image.frombytes(pixel_src.mode, pixel_src.size, pixel_src.tobytes())
    pillow_format, out_ext = _infer_output_format(src)
    out_path = unique_output_path(src, suffix="_no_exif", new_ext=out_ext, output_dir=output_dir)

    _save_image(clean, out_path, pillow_format=pillow_format, quality=quality, strip_metadata=True)
    output_size = out_path.stat().st_size

    return ImageOperationResult(
        output_path=out_path,
        original_size=original_size,
        output_size=output_size,
        width=clean.width,
        height=clean.height,
        details="Stripped EXIF and embedded metadata",
    )


def transform_image(
    input_path: str | Path,
    transform: ImageTransform,
    output_dir: Path | None = None,
    quality: int = 92,
) -> ImageOperationResult:
    """Rotate (90/180/270 deg clockwise) or flip (horizontal/vertical) an image."""
    if not isinstance(transform, str):
        valid = ", ".join(_IMAGE_TRANSFORMS.keys())
        raise InvalidParameterError(f"Invalid transform '{transform}'. Valid transforms: {valid}.")

    key = transform.strip().lower()
    if key not in _IMAGE_TRANSFORMS:
        valid = ", ".join(_IMAGE_TRANSFORMS.keys())
        raise InvalidParameterError(f"Unknown transform '{transform}'. Valid transforms: {valid}.")

    transpose_op, suffix, label = _IMAGE_TRANSFORMS[key]
    src = ensure_file_exists(input_path)
    original_size = src.stat().st_size

    img = _open_image(src)
    transformed = img.transpose(transpose_op)
    if "icc_profile" in img.info and "icc_profile" not in transformed.info:
        transformed.info["icc_profile"] = img.info["icc_profile"]

    pillow_format, out_ext = _infer_output_format(src)
    out_path = unique_output_path(src, suffix=suffix, new_ext=out_ext, output_dir=output_dir)

    _save_image(transformed, out_path, pillow_format=pillow_format, quality=quality)
    output_size = out_path.stat().st_size

    return ImageOperationResult(
        output_path=out_path,
        original_size=original_size,
        output_size=output_size,
        width=transformed.width,
        height=transformed.height,
        details=f"{label} ({transformed.width}x{transformed.height})",
    )
