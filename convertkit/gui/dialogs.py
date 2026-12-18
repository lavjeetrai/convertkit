"""PySide6 parameter dialogs, progress window, worker thread, and notifications."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from pypdf import PdfReader
from PySide6.QtCore import QEventLoop, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from convertkit.config import AppConfig, load_config
from convertkit.core.images import RESIZE_PRESETS
from convertkit.core.utils import InvalidParameterError, ProgressCallback, parse_page_ranges
from convertkit.gui.styles import APP_STYLESHEET, create_app_icon

BatchRunner = Callable[
    [str, list[Path], dict[str, Any], AppConfig, ProgressCallback | None],
    tuple[list[Path], str],
]


class BatchWorker(QThread):
    """Background worker thread that runs a ConvertKit batch operation without freezing UI."""

    progress = Signal(int, int, str)
    finished_ok = Signal(list, str)
    failed = Signal(str)

    def __init__(
        self,
        runner: BatchRunner,
        action_id: str,
        files: list[Path],
        params: dict[str, Any],
        config: AppConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._runner = runner
        self._action_id = action_id
        self._files = files
        self._params = params
        self._config = config

    def run(self) -> None:
        """Execute the batch action and emit progress/completion signals."""
        try:
            outputs, summary = self._runner(
                self._action_id,
                self._files,
                self._params,
                self._config,
                self._on_progress,
            )
            self.finished_ok.emit([str(p) for p in outputs], summary)
        except Exception as exc:
            self.failed.emit(str(exc))

    def _on_progress(self, current: int, total: int, message: str) -> None:
        self.progress.emit(current, total, message)


class ConvertImageDialog(QDialog):
    """Dialog for selecting target image format and quality."""

    def __init__(self, parent: QWidget | None = None, default_quality: int = 92) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Convert Image")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(360)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.format_combo = QComboBox()
        for label, fmt in [
            ("JPEG (.jpg)", "jpg"),
            ("PNG (.png)", "png"),
            ("WebP (.webp)", "webp"),
            ("BMP (.bmp)", "bmp"),
            ("TIFF (.tiff)", "tiff"),
        ]:
            self.format_combo.addItem(label, fmt)
        form.addRow("Target format:", self.format_combo)

        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(10, 100)
        self.quality_spin.setValue(default_quality)
        self.quality_spin.setSuffix(" %")
        form.addRow("Quality (JPEG/WebP):", self.quality_spin)

        layout.addLayout(form)

        note = QLabel("Transparent PNGs converted to JPEG/BMP use a white background.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #64748B; font-size: 12px;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_params(self) -> dict[str, Any]:
        """Return selected format conversion parameters."""
        return {
            "to": str(self.format_combo.currentData()),
            "quality": self.quality_spin.value(),
        }


class ResizeDialog(QDialog):
    """Dialog for resizing images by exact pixels, percentage, or named presets."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Resize Image")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()

        px_tab = QWidget()
        px_form = QFormLayout(px_tab)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(0, 20000)
        self.width_spin.setValue(1920)
        self.width_spin.setSpecialValueText("Auto")
        self.width_spin.setSuffix(" px")

        self.height_spin = QSpinBox()
        self.height_spin.setRange(0, 20000)
        self.height_spin.setValue(1080)
        self.height_spin.setSpecialValueText("Auto")
        self.height_spin.setSuffix(" px")

        self.keep_aspect_cb = QCheckBox("Keep aspect ratio")
        self.keep_aspect_cb.setChecked(True)

        self.px_fit_combo = QComboBox()
        self.px_fit_combo.addItem("Fit inside dimensions (no crop)", "fit")
        self.px_fit_combo.addItem("Fill & center-crop to exact size", "fill")
        self.px_fit_combo.addItem("Stretch to exact dimensions", "stretch")

        self.keep_aspect_cb.toggled.connect(self.px_fit_combo.setEnabled)

        px_form.addRow("Width:", self.width_spin)
        px_form.addRow("Height:", self.height_spin)
        px_form.addRow("", self.keep_aspect_cb)
        px_form.addRow("Fit mode:", self.px_fit_combo)
        self.tabs.addTab(px_tab, "Exact Pixels")

        pct_tab = QWidget()
        pct_form = QFormLayout(pct_tab)
        self.percent_spin = QSpinBox()
        self.percent_spin.setRange(1, 500)
        self.percent_spin.setValue(50)
        self.percent_spin.setSuffix(" %")
        pct_form.addRow("Scale percentage:", self.percent_spin)

        quick_row = QHBoxLayout()
        for pct in (25, 50, 75, 150, 200):
            btn = QPushButton(f"{pct}%")
            btn.clicked.connect(lambda _checked=False, p=pct: self.percent_spin.setValue(p))
            quick_row.addWidget(btn)
        pct_form.addRow("Quick pick:", quick_row)
        self.tabs.addTab(pct_tab, "Percentage")

        preset_tab = QWidget()
        preset_form = QFormLayout(preset_tab)
        self.preset_combo = QComboBox()
        for key, (label, _w, _h) in RESIZE_PRESETS.items():
            self.preset_combo.addItem(label, key)

        self.preset_fit_combo = QComboBox()
        self.preset_fit_combo.addItem("Fill & center-crop (recommended)", "fill")
        self.preset_fit_combo.addItem("Fit inside dimensions (no crop)", "fit")
        self.preset_fit_combo.addItem("Stretch to exact dimensions", "stretch")

        preset_form.addRow("Preset:", self.preset_combo)
        preset_form.addRow("Fit mode:", self.preset_fit_combo)
        self.tabs.addTab(preset_tab, "Presets")

        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate_and_accept(self) -> None:
        if self.tabs.currentIndex() == 0:
            if self.width_spin.value() == 0 and self.height_spin.value() == 0:
                QMessageBox.warning(
                    self,
                    "Invalid Dimensions",
                    "Please enter a non-zero width, height, or both.",
                )
                return
        self.accept()

    def get_params(self) -> dict[str, Any]:
        """Return resize parameters corresponding to the active tab."""
        tab = self.tabs.currentIndex()
        if tab == 0:
            width = self.width_spin.value() or None
            height = self.height_spin.value() or None
            keep_aspect = self.keep_aspect_cb.isChecked()
            fit_mode = str(self.px_fit_combo.currentData()) if keep_aspect else "stretch"
            return {
                "width": width,
                "height": height,
                "keep_aspect": keep_aspect,
                "fit_mode": fit_mode,
            }
        if tab == 1:
            return {"percent": float(self.percent_spin.value())}
        return {
            "preset": str(self.preset_combo.currentData()),
            "fit_mode": str(self.preset_fit_combo.currentData()),
        }


class CompressImageDialog(QDialog):
    """Dialog for specifying a target output size in kilobytes."""

    def __init__(self, parent: QWidget | None = None, default_kb: int = 200) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Compress Image")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.kb_spin = QSpinBox()
        self.kb_spin.setRange(10, 50000)
        self.kb_spin.setValue(default_kb)
        self.kb_spin.setSuffix(" KB")
        form.addRow("Target maximum size:", self.kb_spin)

        quick_row = QHBoxLayout()
        for label, kb in [("50 KB", 50), ("100 KB", 100), ("200 KB", 200), ("500 KB", 500), ("1 MB", 1024)]:
            btn = QPushButton(label)
            btn.clicked.connect(lambda _checked=False, v=kb: self.kb_spin.setValue(v))
            quick_row.addWidget(btn)
        form.addRow("Quick pick:", quick_row)
        layout.addLayout(form)

        note = QLabel(
            "ConvertKit iteratively lowers JPEG quality (and dimensions if needed) "
            "to keep the output under your target size."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #64748B; font-size: 12px;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_params(self) -> dict[str, Any]:
        """Return target compression size in KB."""
        return {"target_kb": self.kb_spin.value()}


class RotateFlipImageDialog(QDialog):
    """Dialog for selecting an image rotation/flip transform and optional output folder."""

    def __init__(
        self,
        first_image: Path | None = None,
        file_count: int = 1,
        config: AppConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Rotate / Flip Image")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(400)
        self._first_image = first_image

        layout = QVBoxLayout(self)

        if first_image is not None:
            label_text = f"File: {first_image.name}"
            if file_count > 1:
                label_text += f"  (+{file_count - 1} more)"
            info = QLabel(label_text)
            info.setStyleSheet("font-weight: 600; color: #334155;")
            layout.addWidget(info)

        form = QFormLayout()

        self.transform_combo = QComboBox()
        for label, key in [
            ("Rotate 90° clockwise", "rotate_90"),
            ("Rotate 180°", "rotate_180"),
            ("Rotate 270° clockwise", "rotate_270"),
            ("Flip horizontally", "flip_h"),
            ("Flip vertically", "flip_v"),
        ]:
            self.transform_combo.addItem(label, key)
        form.addRow("Transformation:", self.transform_combo)

        custom_default = (
            config.custom_output_dir.strip()
            if config is not None and config.output_mode == "custom"
            else ""
        )
        out_row = QHBoxLayout()
        self.output_dir_input = QLineEdit()
        self.output_dir_input.setPlaceholderText(
            f"Default: {custom_default}"
            if custom_default
            else "Same folder as source image (default)"
        )
        self.browse_btn = QPushButton("Browse...")
        self.browse_btn.clicked.connect(self._browse_output_dir)
        out_row.addWidget(self.output_dir_input, stretch=1)
        out_row.addWidget(self.browse_btn)
        form.addRow("Output folder:", out_row)

        layout.addLayout(form)

        note = QLabel("Creates a new rotated or flipped image without modifying the original file.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #64748B; font-size: 12px;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_output_dir(self) -> None:
        start_dir = self.output_dir_input.text().strip() or (
            str(self._first_image.parent) if self._first_image is not None else str(Path.home())
        )
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Choose Output Folder",
            start_dir,
        )
        if chosen:
            self.output_dir_input.setText(chosen)

    def _validate_and_accept(self) -> None:
        out_dir_text = self.output_dir_input.text().strip()
        if out_dir_text and Path(out_dir_text).is_file():
            QMessageBox.warning(
                self,
                "Invalid Output Folder",
                "The selected output path is a file. Please choose a folder.",
            )
            self.output_dir_input.setFocus()
            return
        self.accept()

    def get_params(self) -> dict[str, Any]:
        """Return selected image transformation and optional output directory."""
        params: dict[str, Any] = {
            "transform": str(self.transform_combo.currentData()),
        }
        out_dir = self.output_dir_input.text().strip()
        if out_dir:
            params["output_dir"] = out_dir
        return params


class PdfToImagesDialog(QDialog):
    """Dialog for selecting output format and DPI when exporting PDF pages to images."""

    def __init__(self, parent: QWidget | None = None, default_dpi: int = 150) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — PDF to Images")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(360)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.format_combo = QComboBox()
        self.format_combo.addItem("PNG (Lossless)", "png")
        self.format_combo.addItem("JPEG (Smaller file size)", "jpg")
        form.addRow("Image format:", self.format_combo)

        self.dpi_combo = QComboBox()
        for dpi_val, label in [
            (72, "72 DPI (Screen / Draft)"),
            (150, "150 DPI (Standard)"),
            (200, "200 DPI (High)"),
            (300, "300 DPI (Print Quality)"),
        ]:
            self.dpi_combo.addItem(label, dpi_val)
        idx = self.dpi_combo.findData(default_dpi)
        if idx >= 0:
            self.dpi_combo.setCurrentIndex(idx)
        form.addRow("Resolution (DPI):", self.dpi_combo)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_params(self) -> dict[str, Any]:
        """Return image format and DPI settings."""
        return {
            "image_format": str(self.format_combo.currentData()),
            "dpi": int(self.dpi_combo.currentData()),
        }


class SplitPdfDialog(QDialog):
    """Dialog for choosing between splitting every page or extracting a page range."""

    def __init__(self, first_pdf: Path | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Split PDF")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(400)

        layout = QVBoxLayout(self)

        if first_pdf is not None and first_pdf.exists():
            try:
                page_count = len(PdfReader(str(first_pdf)).pages)
                info = QLabel(f"File: {first_pdf.name} ({page_count} page(s))")
                info.setStyleSheet("font-weight: 600; color: #334155;")
                layout.addWidget(info)
            except Exception:
                pass

        self.all_radio = QRadioButton("Split every page into a separate PDF")
        self.range_radio = QRadioButton("Extract specific page range:")
        self.all_radio.setChecked(True)

        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText("e.g. 1-3,5,8-10")
        self.range_input.setEnabled(False)

        self.combine_cb = QCheckBox("Combine extracted pages into a single PDF")
        self.combine_cb.setChecked(True)
        self.combine_cb.setEnabled(False)

        self.range_radio.toggled.connect(self.range_input.setEnabled)
        self.range_radio.toggled.connect(self.combine_cb.setEnabled)

        layout.addWidget(self.all_radio)
        layout.addWidget(self.range_radio)
        layout.addWidget(self.range_input)
        layout.addWidget(self.combine_cb)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate_and_accept(self) -> None:
        if self.range_radio.isChecked() and not self.range_input.text().strip():
            QMessageBox.warning(
                self,
                "Missing Page Range",
                "Enter a page range such as '1-3,5'.",
            )
            return
        self.accept()

    def get_params(self) -> dict[str, Any]:
        """Return split mode and page range options."""
        if self.all_radio.isChecked():
            return {"split_mode": "all", "page_range": "", "combine_range": True}
        return {
            "split_mode": "range",
            "page_range": self.range_input.text().strip(),
            "combine_range": self.combine_cb.isChecked(),
        }


class RemovePdfPagesDialog(QDialog):
    """Dialog for specifying 1-based PDF pages to delete and an optional output folder."""

    def __init__(
        self,
        first_pdf: Path | None = None,
        file_count: int = 1,
        pdf_files: list[Path] | None = None,
        config: AppConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Remove PDF Pages")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(420)
        self._first_pdf = first_pdf
        self._pdf_files = list(pdf_files or ([first_pdf] if first_pdf is not None else []))
        self._file_count = max(1, file_count)

        layout = QVBoxLayout(self)
        if first_pdf is not None and first_pdf.exists():
            try:
                page_count = len(PdfReader(str(first_pdf)).pages)
                label_text = f"File: {first_pdf.name} ({page_count} page(s))"
                if self._file_count > 1:
                    label_text += f"  (+{self._file_count - 1} more)"
                info = QLabel(label_text)
                info.setStyleSheet("font-weight: 600; color: #334155;")
                layout.addWidget(info)
            except Exception:
                pass

        form = QFormLayout()
        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText("e.g. 2,4-6,9")
        form.addRow("Pages to remove:", self.range_input)

        custom_default = (
            config.custom_output_dir.strip()
            if config is not None and config.output_mode == "custom"
            else ""
        )
        out_row = QHBoxLayout()
        self.output_dir_input = QLineEdit()
        self.output_dir_input.setPlaceholderText(
            f"Default: {custom_default}"
            if custom_default
            else "Same folder as source PDF (default)"
        )
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_output_dir)
        out_row.addWidget(self.output_dir_input, stretch=1)
        out_row.addWidget(browse_btn)
        form.addRow("Output folder:", out_row)
        layout.addLayout(form)

        help_lbl = QLabel(
            "Enter 1-based page numbers or ranges separated by commas (e.g. 2,4-6,9). "
            "Creates a new trimmed PDF without modifying the original file."
        )
        help_lbl.setWordWrap(True)
        help_lbl.setStyleSheet("color: #64748B; font-size: 12px;")
        layout.addWidget(help_lbl)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_output_dir(self) -> None:
        start_dir = self.output_dir_input.text().strip() or (
            str(self._first_pdf.parent) if self._first_pdf is not None else str(Path.home())
        )
        chosen = QFileDialog.getExistingDirectory(self, "Choose Output Folder", start_dir)
        if chosen:
            self.output_dir_input.setText(chosen)

    def _validate_and_accept(self) -> None:
        range_text = self.range_input.text().strip()
        if not range_text:
            QMessageBox.warning(
                self,
                "Missing Page Range",
                "Enter 1-based pages or ranges to remove (e.g. 2,4-6,9).",
            )
            self.range_input.setFocus()
            return

        try:
            for pdf_path in self._pdf_files:
                with pdf_path.open("rb") as in_fh:
                    page_count = len(PdfReader(in_fh).pages)
                    groups = parse_page_ranges(range_text, page_count)
                    remove_indices = {idx for grp in groups for idx in grp}
                    if len(remove_indices) >= page_count:
                        raise InvalidParameterError(
                            f"Cannot remove all pages from {pdf_path.name}. "
                            "At least one page must remain."
                        )
        except InvalidParameterError as exc:
            QMessageBox.warning(self, "Invalid Page Range", str(exc))
            self.range_input.setFocus()
            return
        except Exception as exc:
            QMessageBox.warning(self, "Invalid PDF", str(exc))
            self.range_input.setFocus()
            return

        out_dir_text = self.output_dir_input.text().strip()
        if out_dir_text and Path(out_dir_text).is_file():
            QMessageBox.warning(
                self,
                "Invalid Output Folder",
                "The selected output path is a file. Please choose a folder.",
            )
            self.output_dir_input.setFocus()
            return
        self.accept()

    def get_params(self) -> dict[str, Any]:
        """Return page range and optional output directory."""
        params: dict[str, Any] = {"page_range": self.range_input.text().strip()}
        out_dir = self.output_dir_input.text().strip()
        if out_dir:
            params["output_dir"] = out_dir
        return params


class RotatePdfDialog(QDialog):
    """Dialog for selecting rotation angle, page range, and output folder for a PDF."""

    def __init__(
        self,
        first_pdf: Path | None = None,
        file_count: int = 1,
        pdf_files: list[Path] | None = None,
        config: AppConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — Rotate PDF")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(420)
        self._first_pdf = first_pdf
        self._file_count = max(1, file_count)
        self._page_count: int | None = None
        self._pdf_files = list(pdf_files or ([first_pdf] if first_pdf is not None else []))

        layout = QVBoxLayout(self)

        if first_pdf is not None and first_pdf.exists():
            try:
                self._page_count = len(PdfReader(str(first_pdf)).pages)
                label_text = f"File: {first_pdf.name} ({self._page_count} page(s))"
                if self._file_count > 1:
                    label_text += f"  (+{self._file_count - 1} more)"
                info = QLabel(label_text)
                info.setStyleSheet("font-weight: 600; color: #334155;")
                layout.addWidget(info)
            except Exception:
                pass

        angle_form = QFormLayout()
        self.angle_combo = QComboBox()
        self.angle_combo.addItem("90° clockwise", 90)
        self.angle_combo.addItem("180°", 180)
        self.angle_combo.addItem("270° clockwise (90° counter-clockwise)", 270)
        angle_form.addRow("Rotation angle:", self.angle_combo)
        layout.addLayout(angle_form)

        self.all_radio = QRadioButton("Rotate all pages")
        self.range_radio = QRadioButton("Rotate selected pages / range:")
        self.all_radio.setChecked(True)

        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText("e.g. 1-3,5,8-10")
        self.range_input.setEnabled(False)
        self.range_radio.toggled.connect(self.range_input.setEnabled)

        layout.addWidget(self.all_radio)
        layout.addWidget(self.range_radio)
        layout.addWidget(self.range_input)

        out_form = QFormLayout()
        out_row = QHBoxLayout()
        custom_default = (
            config.custom_output_dir.strip()
            if config is not None and config.output_mode == "custom"
            else ""
        )
        self.output_dir_input = QLineEdit()
        self.output_dir_input.setPlaceholderText(
            f"Default: {custom_default}"
            if custom_default
            else "Same folder as source PDF (default)"
        )
        self.browse_btn = QPushButton("Browse...")
        self.browse_btn.clicked.connect(self._browse_output_dir)
        out_row.addWidget(self.output_dir_input, stretch=1)
        out_row.addWidget(self.browse_btn)
        out_form.addRow("Output folder:", out_row)
        layout.addLayout(out_form)

        note = QLabel("Creates a new rotated PDF without modifying the original file.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #64748B; font-size: 12px;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_output_dir(self) -> None:
        start_dir = self.output_dir_input.text().strip() or (
            str(self._first_pdf.parent) if self._first_pdf is not None else str(Path.home())
        )
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Choose Output Folder",
            start_dir,
        )
        if chosen:
            self.output_dir_input.setText(chosen)

    def _validate_and_accept(self) -> None:
        if self.range_radio.isChecked():
            range_text = self.range_input.text().strip()
            if not range_text:
                QMessageBox.warning(
                    self,
                    "Missing Page Range",
                    "Enter a 1-based page range such as '1-3,5'.",
                )
                self.range_input.setFocus()
                return
            try:
                if self._pdf_files:
                    for pdf_path in self._pdf_files:
                        with pdf_path.open("rb") as in_fh:
                            page_count = len(PdfReader(in_fh).pages)
                            parse_page_ranges(range_text, page_count)
                elif self._page_count is not None:
                    parse_page_ranges(range_text, self._page_count)
            except InvalidParameterError as exc:
                QMessageBox.warning(self, "Invalid Page Range", str(exc))
                self.range_input.setFocus()
                return
            except Exception as exc:
                QMessageBox.warning(self, "Invalid PDF", str(exc))
                self.range_input.setFocus()
                return

        out_dir_text = self.output_dir_input.text().strip()
        if out_dir_text and Path(out_dir_text).is_file():
            QMessageBox.warning(
                self,
                "Invalid Output Folder",
                "The selected output path is a file. Please choose a folder.",
            )
            self.output_dir_input.setFocus()
            return

        self.accept()

    def get_params(self) -> dict[str, Any]:
        """Return rotation angle, page selection mode, range, and optional output directory."""
        params: dict[str, Any] = {
            "angle": int(self.angle_combo.currentData()),
            "rotate_mode": "all" if self.all_radio.isChecked() else "range",
            "page_range": "" if self.all_radio.isChecked() else self.range_input.text().strip(),
        }
        out_dir = self.output_dir_input.text().strip()
        if out_dir:
            params["output_dir"] = out_dir
        return params


class PdfToPptxDialog(QDialog):
    """Dialog for selecting Image mode vs Editable Text mode for PDF -> PPTX."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ConvertKit — PDF to PowerPoint")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)

        self.image_radio = QRadioButton("Image mode (exact visual layout, full-slide image per page)")
        self.text_radio = QRadioButton("Text mode (best-effort editable text boxes and images)")
        self.image_radio.setChecked(True)

        self.dpi_combo = QComboBox()
        for dpi_val, label in [
            (150, "150 DPI (Balanced)"),
            (200, "200 DPI (High quality)"),
            (300, "300 DPI (Ultra sharp)"),
        ]:
            self.dpi_combo.addItem(label, dpi_val)
        self.dpi_combo.setCurrentIndex(1)

        dpi_row = QHBoxLayout()
        dpi_row.addSpacing(24)
        dpi_row.addWidget(QLabel("Render DPI:"))
        dpi_row.addWidget(self.dpi_combo)
        dpi_row.addStretch()

        self.image_radio.toggled.connect(self.dpi_combo.setEnabled)

        layout.addWidget(self.image_radio)
        layout.addLayout(dpi_row)
        layout.addSpacing(6)
        layout.addWidget(self.text_radio)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_params(self) -> dict[str, Any]:
        """Return PPTX export mode and render DPI."""
        return {
            "pptx_mode": "image" if self.image_radio.isChecked() else "text",
            "dpi": int(self.dpi_combo.currentData()),
        }


class ProgressDialog(QDialog):
    """Compact progress window shown during multi-file or long-running CLI/context-menu jobs."""

    def __init__(
        self,
        title: str,
        runner: BatchRunner,
        action_id: str,
        files: list[Path],
        params: dict[str, Any],
        config: AppConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"ConvertKit — {title}")
        self.setWindowIcon(create_app_icon())
        self.setMinimumWidth(420)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        self.output_paths: list[str] = []
        self.summary_message: str = ""
        self.error_message: str | None = None

        layout = QVBoxLayout(self)
        self.status_label = QLabel(f"Starting {title}...")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, max(1, len(files)))
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        self._worker = BatchWorker(runner, action_id, files, params, config, self)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Prevent closing the progress dialog while the QThread is still running."""
        if self._worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)

    def exec_job(self) -> bool:
        """Start the background worker and display the modal progress dialog."""
        self._worker.start()
        self.exec()
        self._worker.wait(5000)
        return self.error_message is None

    def _on_progress(self, current: int, total: int, message: str) -> None:
        if total <= 0:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(min(current, total))
        self.status_label.setText(message)

    def _on_finished(self, outputs: list[str], summary: str) -> None:
        self.output_paths = outputs
        self.summary_message = summary
        self.progress_bar.setValue(self.progress_bar.maximum())
        self.accept()

    def _on_failed(self, error_msg: str) -> None:
        self.error_message = error_msg
        self.reject()


def prompt_params_for_action(
    action_id: str,
    files: list[Path],
    config: AppConfig | None = None,
    parent: QWidget | None = None,
) -> dict[str, Any] | None:
    """Open the appropriate PySide6 parameter dialog for an action."""
    cfg = config or load_config()
    aid = action_id.strip().lower()

    if aid == "img-convert":
        dlg = ConvertImageDialog(parent, default_quality=cfg.default_jpeg_quality)
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid in ("img-resize", "img-preset"):
        dlg = ResizeDialog(parent)
        if aid == "img-preset":
            dlg.tabs.setCurrentIndex(2)
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "img-compress":
        dlg = CompressImageDialog(parent, default_kb=cfg.default_compress_kb)
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "img-rotate":
        first_image = files[0] if files else None
        dlg = RotateFlipImageDialog(
            first_image=first_image,
            file_count=len(files),
            config=cfg,
            parent=parent,
        )
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "pdf-to-images":
        dlg = PdfToImagesDialog(parent, default_dpi=cfg.default_pdf_dpi)
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "pdf-split":
        first_pdf = files[0] if files else None
        dlg = SplitPdfDialog(first_pdf=first_pdf, parent=parent)
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "pdf-remove-pages":
        first_pdf = files[0] if files else None
        dlg = RemovePdfPagesDialog(
            first_pdf=first_pdf,
            file_count=len(files),
            pdf_files=files,
            config=cfg,
            parent=parent,
        )
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "pdf-rotate":
        first_pdf = files[0] if files else None
        dlg = RotatePdfDialog(
            first_pdf=first_pdf,
            file_count=len(files),
            pdf_files=files,
            config=cfg,
            parent=parent,
        )
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    if aid == "pdf-to-pptx":
        dlg = PdfToPptxDialog(parent)
        return dlg.get_params() if dlg.exec() == QDialog.DialogCode.Accepted else None

    return {}


def ensure_qt_app() -> QApplication:
    """Return the existing QApplication instance or initialize a styled one."""
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    created = QApplication(["ConvertKit"])
    created.setApplicationName("ConvertKit")
    created.setStyleSheet(APP_STYLESHEET)
    created.setWindowIcon(create_app_icon())
    return created


def show_toast_notification(
    title: str,
    message: str,
    is_error: bool = False,
    wait_ms: int = 3500,
) -> None:
    """Display a native Windows tray/toast notification safely using a local QEventLoop."""
    app = ensure_qt_app()
    if QSystemTrayIcon.isSystemTrayAvailable():
        prev_quit_on_close = app.quitOnLastWindowClosed()
        app.setQuitOnLastWindowClosed(False)
        tray = QSystemTrayIcon(create_app_icon(), app)
        tray.setVisible(True)
        try:
            icon = (
                QSystemTrayIcon.MessageIcon.Critical
                if is_error
                else QSystemTrayIcon.MessageIcon.Information
            )
            tray.showMessage(title, message, icon, wait_ms)
            if wait_ms > 0:
                loop = QEventLoop()
                QTimer.singleShot(wait_ms, loop.quit)
                loop.exec()
        finally:
            tray.setVisible(False)
            tray.deleteLater()
            app.setQuitOnLastWindowClosed(prev_quit_on_close)
        return

    if is_error:
        show_error_dialog(title, message)


def show_error_dialog(title: str, message: str, parent: QWidget | None = None) -> None:
    """Display a clear, styled error dialog."""
    ensure_qt_app()
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setWindowIcon(create_app_icon())
    box.setIcon(QMessageBox.Icon.Critical)
    box.setText(message)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()
