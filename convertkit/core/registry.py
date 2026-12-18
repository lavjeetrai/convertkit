"""Central registry mapping file extensions to available ConvertKit actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Sequence

from convertkit.core.images import IMAGE_EXTENSIONS, RESIZE_PRESETS
from convertkit.core.pdf import PDF_EXTENSIONS
from convertkit.core.utils import normalize_ext

ActionCategory = Literal["image", "pdf"]


@dataclass(frozen=True)
class ActionSpec:
    """Declarative metadata for a ConvertKit action."""

    id: str
    label: str
    category: ActionCategory
    description: str
    extensions: tuple[str, ...]
    needs_dialog: bool = False
    multi_file_aggregate: bool = False
    default_params: dict[str, Any] = field(default_factory=dict)
    show_in_context_menu: bool = True
    exclude_extensions: tuple[str, ...] = ()
    menu_order: int = 50


def _build_actions() -> list[ActionSpec]:
    actions: list[ActionSpec] = [
        ActionSpec(
            id="img-convert-png",
            label="Convert to PNG",
            category="image",
            description="Convert image to lossless PNG format.",
            extensions=IMAGE_EXTENSIONS,
            default_params={"to": "png"},
            exclude_extensions=(".png",),
            menu_order=10,
        ),
        ActionSpec(
            id="img-convert-jpg",
            label="Convert to JPEG",
            category="image",
            description="Convert image to JPEG (transparency filled with white).",
            extensions=IMAGE_EXTENSIONS,
            default_params={"to": "jpg"},
            exclude_extensions=(".jpg", ".jpeg"),
            menu_order=11,
        ),
        ActionSpec(
            id="img-convert-webp",
            label="Convert to WebP",
            category="image",
            description="Convert image to modern WebP format.",
            extensions=IMAGE_EXTENSIONS,
            default_params={"to": "webp"},
            exclude_extensions=(".webp",),
            menu_order=12,
        ),
        ActionSpec(
            id="img-convert-bmp",
            label="Convert to BMP",
            category="image",
            description="Convert image to uncompressed Windows BMP.",
            extensions=IMAGE_EXTENSIONS,
            default_params={"to": "bmp"},
            exclude_extensions=(".bmp",),
            menu_order=13,
        ),
        ActionSpec(
            id="img-convert-tiff",
            label="Convert to TIFF",
            category="image",
            description="Convert image to lossless TIFF.",
            extensions=IMAGE_EXTENSIONS,
            default_params={"to": "tiff"},
            exclude_extensions=(".tiff", ".tif"),
            menu_order=14,
        ),
        ActionSpec(
            id="img-convert",
            label="Convert Image Format...",
            category="image",
            description="Convert image to a chosen format (PNG, JPEG, WebP, BMP, TIFF).",
            extensions=IMAGE_EXTENSIONS,
            needs_dialog=True,
            show_in_context_menu=False,
            menu_order=15,
        ),
        ActionSpec(
            id="img-resize",
            label="Resize Image...",
            category="image",
            description="Resize by exact pixels, percentage, or social/document preset.",
            extensions=IMAGE_EXTENSIONS,
            needs_dialog=True,
            menu_order=20,
        ),
        ActionSpec(
            id="img-preset",
            label="Resize with Preset...",
            category="image",
            description="Resize using a preset (Instagram, WhatsApp, Passport, HD, Full HD).",
            extensions=IMAGE_EXTENSIONS,
            needs_dialog=True,
            show_in_context_menu=False,
            menu_order=21,
        ),
        ActionSpec(
            id="img-compress",
            label="Compress to Target Size...",
            category="image",
            description="Compress image to fit under a target size in KB (e.g. 200 KB).",
            extensions=IMAGE_EXTENSIONS,
            needs_dialog=True,
            menu_order=30,
        ),
        ActionSpec(
            id="img-strip-exif",
            label="Strip EXIF Metadata",
            category="image",
            description="Remove camera, GPS, and EXIF metadata from the image.",
            extensions=IMAGE_EXTENSIONS,
            menu_order=31,
        ),
        ActionSpec(
            id="img-rotate",
            label="Rotate / Flip Image...",
            category="image",
            description="Rotate images 90°, 180°, 270° clockwise or flip horizontally and vertically.",
            extensions=IMAGE_EXTENSIONS,
            needs_dialog=True,
            menu_order=32,
        ),
        ActionSpec(
            id="img-to-pdf",
            label="Convert to PDF",
            category="pdf",
            description="Combine selected image(s) into a single PDF file.",
            extensions=IMAGE_EXTENSIONS,
            multi_file_aggregate=True,
            menu_order=40,
        ),
        ActionSpec(
            id="pdf-to-images",
            label="PDF to Images...",
            category="pdf",
            description="Export each PDF page as PNG or JPEG at selectable DPI.",
            extensions=PDF_EXTENSIONS,
            needs_dialog=True,
            menu_order=10,
        ),
        ActionSpec(
            id="pdf-merge",
            label="Merge PDFs",
            category="pdf",
            description="Combine multiple selected PDF files into one PDF.",
            extensions=PDF_EXTENSIONS,
            multi_file_aggregate=True,
            menu_order=11,
        ),
        ActionSpec(
            id="pdf-split",
            label="Split PDF...",
            category="pdf",
            description="Split every page or extract a custom page range (e.g. 1-3,5).",
            extensions=PDF_EXTENSIONS,
            needs_dialog=True,
            menu_order=12,
        ),
        ActionSpec(
            id="pdf-compress",
            label="Compress PDF",
            category="pdf",
            description="Reduce PDF file size by optimizing streams and images.",
            extensions=PDF_EXTENSIONS,
            menu_order=13,
        ),
        ActionSpec(
            id="pdf-to-docx",
            label="PDF to Word (.docx)",
            category="pdf",
            description="Convert PDF into an editable Microsoft Word document.",
            extensions=PDF_EXTENSIONS,
            menu_order=14,
        ),
        ActionSpec(
            id="pdf-to-pptx",
            label="PDF to PowerPoint (.pptx)...",
            category="pdf",
            description="Convert PDF to PowerPoint in Image mode or Editable Text mode.",
            extensions=PDF_EXTENSIONS,
            needs_dialog=True,
            menu_order=15,
        ),
        ActionSpec(
            id="pdf-rotate",
            label="Rotate PDF...",
            category="pdf",
            description="Rotate all pages or selected page ranges by 90°, 180°, or 270° clockwise.",
            extensions=PDF_EXTENSIONS,
            needs_dialog=True,
            default_params={
                "angle": 90,
                "rotate_mode": "all",
                "page_range": "",
            },
            menu_order=16,
        ),
        ActionSpec(
            id="pdf-remove-pages",
            label="Remove PDF Pages...",
            category="pdf",
            description="Delete specific pages or ranges (e.g. 2,4-6) and save a trimmed copy.",
            extensions=PDF_EXTENSIONS,
            needs_dialog=True,
            default_params={"page_range": ""},
            menu_order=17,
        ),
    ]

    for idx, (preset_key, (preset_label, _w, _h)) in enumerate(RESIZE_PRESETS.items()):
        actions.append(
            ActionSpec(
                id=f"img-preset-{preset_key}",
                label=f"Resize: {preset_label}",
                category="image",
                description=f"Resize image to {preset_label}.",
                extensions=IMAGE_EXTENSIONS,
                default_params={"preset": preset_key},
                show_in_context_menu=False,
                menu_order=22 + idx,
            )
        )

    return actions


_ALL_ACTIONS: tuple[ActionSpec, ...] = tuple(_build_actions())
_ACTIONS_BY_ID: dict[str, ActionSpec] = {a.id: a for a in _ALL_ACTIONS}


def get_all_actions() -> list[ActionSpec]:
    """Return all registered ActionSpec entries."""
    return list(_ALL_ACTIONS)


def get_action(action_id: str) -> ActionSpec | None:
    """Look up an ActionSpec by its unique action ID."""
    return _ACTIONS_BY_ID.get(action_id.strip().lower())


def get_supported_extensions() -> tuple[str, ...]:
    """Return all file extensions supported by ConvertKit."""
    return IMAGE_EXTENSIONS + PDF_EXTENSIONS


def get_actions_for_extension(ext: str, context_menu_only: bool = False) -> list[ActionSpec]:
    """Return all actions valid for a given file extension (e.g. '.png' or 'pdf')."""
    norm = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
    matched = [
        action
        for action in _ALL_ACTIONS
        if norm in action.extensions
        and norm not in action.exclude_extensions
        and (not context_menu_only or action.show_in_context_menu)
    ]
    return sorted(matched, key=lambda a: (a.menu_order, a.label))


def get_actions_for_files(paths: Sequence[str | Path]) -> list[ActionSpec]:
    """Return actions compatible with all currently selected files in the GUI."""
    if not paths:
        return []

    exts = [normalize_ext(p) for p in paths]
    if any(ext not in get_supported_extensions() for ext in exts):
        return []

    all_images = all(ext in IMAGE_EXTENSIONS for ext in exts)
    all_pdfs = all(ext in PDF_EXTENSIONS for ext in exts)
    if not (all_images or all_pdfs):
        return []

    unique_exts = set(exts)
    candidates: list[ActionSpec] = []
    for action in _ALL_ACTIONS:
        if not action.show_in_context_menu:
            continue
        if not all(ext in action.extensions for ext in unique_exts):
            continue
        if action.exclude_extensions and unique_exts.issubset(set(action.exclude_extensions)):
            continue
        if action.id == "pdf-merge" and len(paths) < 2:
            continue
        candidates.append(action)

    return sorted(candidates, key=lambda a: (a.menu_order, a.label))
