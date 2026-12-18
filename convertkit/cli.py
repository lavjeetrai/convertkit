"""Command-line and Windows context-menu entry point for ConvertKit."""

from __future__ import annotations

import argparse
import getpass
import multiprocessing
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from pypdf import PdfReader

# Ensure package root is importable when launched directly via script path from Explorer.
_PACKAGE_PARENT = str(Path(__file__).resolve().parent.parent)
if not getattr(sys, "frozen", False) and _PACKAGE_PARENT not in sys.path:
    sys.path.insert(0, _PACKAGE_PARENT)

from convertkit import __app_name__, __version__
from convertkit.config import AppConfig, load_config, resolve_output_dir
from convertkit.core.images import (
    compress_image_to_size,
    convert_image,
    resize_image,
    resize_image_preset,
    strip_exif,
    transform_image,
)
from convertkit.core.pdf import (
    compress_pdf,
    images_to_pdf,
    merge_pdfs,
    pdf_to_docx,
    pdf_to_images,
    pdf_to_pptx,
    remove_pdf_pages,
    rotate_pdf,
    split_pdf,
    validate_pdf_page_removal,
)
from convertkit.core.registry import get_action
from convertkit.core.utils import (
    ConvertKitError,
    InvalidParameterError,
    ProgressCallback,
    parse_page_ranges,
)


def _ensure_std_streams() -> None:
    """Prevent crashes when PyInstaller --windowed builds run with None stdout/stderr."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def execute_batch_action(
    action_id: str,
    files: list[Path],
    params: dict[str, Any],
    config: AppConfig,
    progress_cb: ProgressCallback | None = None,
) -> tuple[list[Path], str]:
    """Execute a ConvertKit action across one or more files."""
    if not files:
        raise InvalidParameterError("No input files were provided.")

    aid = action_id.strip().lower()
    spec = get_action(aid)
    merged_params: dict[str, Any] = {}
    if spec is not None:
        merged_params.update(spec.default_params)
    merged_params.update(params)

    explicit_out_dir = merged_params.get("output_dir")

    if aid == "pdf-remove-pages":
        page_range = str(merged_params.get("page_range", "")).strip()
        for src in files:
            validate_pdf_page_removal(src, page_range)

    if aid == "pdf-rotate" and str(merged_params.get("rotate_mode", "all")) == "range":
        range_spec = str(merged_params.get("page_range", "")).strip()
        for src in files:
            with src.open("rb") as in_fh:
                reader = PdfReader(in_fh)
                parse_page_ranges(range_spec, len(reader.pages))

    def _dest_dir(src: Path) -> Path:
        if explicit_out_dir:
            dest = Path(explicit_out_dir)
            dest.mkdir(parents=True, exist_ok=True)
            return dest
        return resolve_output_dir(src, config)

    if aid == "pdf-remove-pages":
        for src in files:
            _dest_dir(src)

    outputs: list[Path] = []
    details_list: list[str] = []

    def _rollback_removal_outputs() -> None:
        if aid == "pdf-remove-pages":
            for committed_path in outputs:
                committed_path.unlink(missing_ok=True)

    def _emit(cur: int, tot: int, msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(cur, tot, msg)
            except Exception:
                _rollback_removal_outputs()
                raise

    if aid == "img-to-pdf":
        res = images_to_pdf(
            image_paths=files,
            output_dir=_dest_dir(files[0]),
            progress_cb=progress_cb,
        )
        return (res.output_paths, res.details)

    if aid == "pdf-merge":
        res = merge_pdfs(
            pdf_paths=files,
            output_dir=_dest_dir(files[0]),
            progress_cb=progress_cb,
        )
        return (res.output_paths, res.details)

    total = len(files)

    for idx, src in enumerate(files, start=1):
        out_dir = _dest_dir(src)
        _emit(idx - 1, total, f"[{idx}/{total}] Processing {src.name}...")

        sub_cb: ProgressCallback | None = progress_cb if total == 1 else None

        if aid == "img-convert" or aid.startswith("img-convert-"):
            target_fmt = str(merged_params.get("to") or "").strip()
            if not target_fmt:
                raise InvalidParameterError("Specify target format with --to (png, jpg, webp, bmp, tiff).")
            quality = int(merged_params.get("quality", config.default_jpeg_quality))
            res = convert_image(src, target_format=target_fmt, output_dir=out_dir, quality=quality)
            outputs.append(res.output_path)
            details_list.append(res.details)

        elif aid == "img-preset" or aid.startswith("img-preset-"):
            preset_key = str(merged_params.get("preset") or "").strip()
            if not preset_key:
                raise InvalidParameterError("Specify a resize preset with --preset.")
            fit_mode = str(merged_params.get("fit_mode", "fill"))
            res = resize_image_preset(src, preset_key=preset_key, fit_mode=fit_mode, output_dir=out_dir)  # type: ignore[arg-type]
            outputs.append(res.output_path)
            details_list.append(res.details)

        elif aid == "img-resize":
            if merged_params.get("preset"):
                fit_mode = str(merged_params.get("fit_mode", "fill"))
                res = resize_image_preset(
                    src,
                    preset_key=str(merged_params["preset"]),
                    fit_mode=fit_mode,  # type: ignore[arg-type]
                    output_dir=out_dir,
                )
            else:
                res = resize_image(
                    src,
                    width=merged_params.get("width"),
                    height=merged_params.get("height"),
                    keep_aspect=bool(merged_params.get("keep_aspect", True)),
                    percent=merged_params.get("percent"),
                    fit_mode=str(merged_params.get("fit_mode", "fit")),  # type: ignore[arg-type]
                    output_dir=out_dir,
                    quality=config.default_jpeg_quality,
                )
            outputs.append(res.output_path)
            details_list.append(res.details)

        elif aid == "img-compress":
            target_kb = int(merged_params.get("target_kb", config.default_compress_kb))
            res = compress_image_to_size(src, target_kb=target_kb, output_dir=out_dir)
            outputs.append(res.output_path)
            details_list.append(res.details)

        elif aid == "img-strip-exif":
            res = strip_exif(src, output_dir=out_dir)
            outputs.append(res.output_path)
            details_list.append(res.details)

        elif aid == "img-rotate":
            transform = str(merged_params.get("transform") or "").strip()
            if not transform:
                raise InvalidParameterError(
                    "Specify a transform with --transform "
                    "(rotate_90, rotate_180, rotate_270, flip_h, flip_v)."
                )
            quality = int(merged_params.get("quality", config.default_jpeg_quality))
            res = transform_image(
                src,
                transform=transform,  # type: ignore[arg-type]
                output_dir=out_dir,
                quality=quality,
            )
            outputs.append(res.output_path)
            details_list.append(res.details)

        elif aid == "pdf-to-images":
            img_fmt = str(merged_params.get("image_format", "png"))
            dpi = int(merged_params.get("dpi", config.default_pdf_dpi))
            pdf_res = pdf_to_images(src, image_format=img_fmt, dpi=dpi, output_dir=out_dir, progress_cb=sub_cb)
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        elif aid == "pdf-split":
            split_mode = str(merged_params.get("split_mode", "all"))
            page_range = str(merged_params.get("page_range", ""))
            combine_range = bool(merged_params.get("combine_range", True))
            pdf_res = split_pdf(
                src,
                mode=split_mode,  # type: ignore[arg-type]
                page_range=page_range,
                combine_range=combine_range,
                output_dir=out_dir,
                progress_cb=sub_cb,
            )
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        elif aid == "pdf-remove-pages":
            page_range = str(merged_params.get("page_range", "")).strip()
            try:
                pdf_res = remove_pdf_pages(
                    src,
                    page_range=page_range,
                    output_dir=out_dir,
                    progress_cb=sub_cb,
                )
            except Exception:
                _rollback_removal_outputs()
                raise
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        elif aid == "pdf-rotate":
            raw_angle = merged_params.get("angle", 90)
            if isinstance(raw_angle, (bool, float)):
                raise InvalidParameterError(
                    "Rotation angle must be 90, 180, or 270 degrees clockwise."
                )
            try:
                angle = int(raw_angle)
            except (TypeError, ValueError) as exc:
                raise InvalidParameterError(
                    "Rotation angle must be 90, 180, or 270 degrees clockwise."
                ) from exc
            rotate_mode = str(merged_params.get("rotate_mode", "all"))
            page_range = str(merged_params.get("page_range", ""))
            pdf_res = rotate_pdf(
                src,
                angle=angle,
                mode=rotate_mode,  # type: ignore[arg-type]
                page_range=page_range,
                output_dir=out_dir,
                progress_cb=sub_cb,
            )
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        elif aid == "pdf-compress":
            pdf_res = compress_pdf(src, output_dir=out_dir, progress_cb=sub_cb)
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        elif aid == "pdf-to-docx":
            pdf_res = pdf_to_docx(src, output_dir=out_dir, progress_cb=sub_cb)
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        elif aid == "pdf-to-pptx":
            pptx_mode = str(merged_params.get("pptx_mode", "image"))
            dpi = int(merged_params.get("dpi", 200))
            pdf_res = pdf_to_pptx(
                src,
                mode=pptx_mode,  # type: ignore[arg-type]
                dpi=dpi,
                output_dir=out_dir,
                progress_cb=sub_cb,
            )
            outputs.extend(pdf_res.output_paths)
            details_list.append(pdf_res.details)

        else:
            raise InvalidParameterError(f"Unknown action: '{action_id}'.")

    _emit(total, total, f"Finished {total} file(s).")

    if total == 1 and details_list:
        summary = f"{details_list[0]} -> {outputs[0].name}" if len(outputs) == 1 else details_list[0]
    else:
        summary = f"Processed {total} file(s) ({len(outputs)} output file(s) created)."

    return (outputs, summary)


def _norm_path_key(p: Path) -> str:
    try:
        return os.path.normcase(str(p.resolve()))
    except OSError:
        return os.path.normcase(str(p))


def _coalesce_explorer_files(action_id: str, initial_files: list[Path]) -> list[Path] | None:
    """Coalesce simultaneous Windows Explorer launches using a kernel mutex + Named Pipe."""
    if sys.platform != "win32":
        return initial_files

    import ctypes
    from multiprocessing.connection import Client, Listener

    safe_user = re.sub(r"[^a-zA-Z0-9_]", "_", getpass.getuser())
    safe_action = re.sub(r"[^a-zA-Z0-9_]", "_", action_id)
    mutex_name = f"Local\\ConvertKit_Batch_{safe_user}_{safe_action}"
    pipe_address = rf"\\.\pipe\convertkit_{safe_user}_{safe_action}"
    sentinel = "__CONVERTKIT_STOP__"
    error_already_exists = 183

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex_handle = kernel32.CreateMutexW(None, False, mutex_name)
    already_exists = ctypes.get_last_error() == error_already_exists

    def _close_mutex() -> None:
        if mutex_handle:
            kernel32.CloseHandle(mutex_handle)

    if already_exists:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                with Client(pipe_address, family="AF_PIPE") as conn:
                    conn.send([str(p) for p in initial_files])
                _close_mutex()
                return None
            except OSError:
                time.sleep(0.025)
        _close_mutex()
        return initial_files

    try:
        listener = Listener(pipe_address, family="AF_PIPE")
    except OSError:
        _close_mutex()
        return initial_files

    collected: list[Path] = list(initial_files)
    seen = {_norm_path_key(p) for p in collected}
    last_arrival = [time.monotonic()]
    lock = threading.Lock()

    def _accept_loop() -> None:
        while True:
            try:
                conn = listener.accept()
            except OSError:
                break
            try:
                payload = conn.recv()
            except Exception:
                conn.close()
                continue
            conn.close()

            if payload == sentinel:
                break
            if isinstance(payload, list):
                with lock:
                    for raw_path in payload:
                        p = Path(str(raw_path))
                        key = _norm_path_key(p)
                        if key not in seen:
                            seen.add(key)
                            collected.append(p)
                    last_arrival[0] = time.monotonic()

    worker = threading.Thread(target=_accept_loop, daemon=True)
    worker.start()

    start_time = time.monotonic()
    quiet_window = 0.40
    max_wait = 3.0

    while True:
        time.sleep(0.05)
        now = time.monotonic()
        with lock:
            idle = now - last_arrival[0]
        if idle >= quiet_window or (now - start_time) >= max_wait:
            break

    try:
        with Client(pipe_address, family="AF_PIPE") as conn:
            conn.send(sentinel)
    except OSError:
        pass
    try:
        listener.close()
    except OSError:
        pass
    worker.join(timeout=0.5)
    _close_mutex()

    return collected


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="convertkit",
        description=f"{__app_name__} v{__version__} — Offline file converter for Windows.",
    )
    parser.add_argument("--version", action="version", version=f"{__app_name__} {__version__}")
    parser.add_argument("--action", type=str, default=None, help="Action ID to execute.")
    parser.add_argument("--to", type=str, default=None, help="Target format for img-convert.")
    parser.add_argument("--width", type=int, default=None, help="Target width in pixels.")
    parser.add_argument("--height", type=int, default=None, help="Target height in pixels.")
    parser.add_argument("--percent", type=float, default=None, help="Resize scale percentage.")
    parser.add_argument("--no-keep-aspect", action="store_true", help="Disable aspect-ratio lock.")
    parser.add_argument("--fit-mode", choices=("fit", "fill", "stretch"), default=None)
    parser.add_argument("--preset", choices=("instagram", "whatsapp", "passport", "hd", "full_hd"), default=None)
    parser.add_argument("--target-kb", type=int, default=None, help="Target max size in KB.")
    parser.add_argument("--quality", type=int, default=None, help="Encoder quality (10-100).")
    parser.add_argument(
        "--transform",
        choices=("rotate_90", "rotate_180", "rotate_270", "flip_h", "flip_v"),
        default=None,
        help="Image rotation or flip operation for img-rotate.",
    )
    parser.add_argument("--dpi", type=int, default=None, help="Render DPI for PDF conversions.")
    parser.add_argument("--image-format", choices=("png", "jpg", "jpeg"), default=None)
    parser.add_argument("--split-mode", choices=("all", "range"), default=None)
    parser.add_argument("--rotate-mode", choices=("all", "range"), default=None)
    parser.add_argument(
        "--angle",
        type=int,
        choices=(90, 180, 270),
        default=None,
        help="Clockwise rotation angle in degrees for pdf-rotate.",
    )
    parser.add_argument("--pages", type=str, default=None, help="1-based page range (e.g. '1-3,5').")
    parser.add_argument("--separate-ranges", action="store_true")
    parser.add_argument("--pptx-mode", choices=("image", "text"), default=None)
    parser.add_argument("--output-dir", type=str, default=None, help="Override destination folder.")
    parser.add_argument("--no-gui", action="store_true", help="Run strictly in headless terminal mode.")
    parser.add_argument("--from-context-menu", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--install-menu", action="store_true", help="Install HKCU right-click menu.")
    parser.add_argument("--uninstall-menu", action="store_true", help="Remove HKCU right-click menu.")
    parser.add_argument("files", nargs="*", help="Input file path(s) to process.")
    return parser


def _extract_cli_params(args: argparse.Namespace) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if args.to is not None:
        params["to"] = args.to
    if args.width is not None:
        params["width"] = args.width
    if args.height is not None:
        params["height"] = args.height
    if args.percent is not None:
        params["percent"] = args.percent
    if args.no_keep_aspect:
        params["keep_aspect"] = False
    if args.fit_mode is not None:
        params["fit_mode"] = args.fit_mode
    if args.preset is not None:
        params["preset"] = args.preset
    if args.target_kb is not None:
        params["target_kb"] = args.target_kb
    if args.quality is not None:
        params["quality"] = args.quality
    if args.transform is not None:
        params["transform"] = args.transform
    if args.dpi is not None:
        params["dpi"] = args.dpi
    if args.image_format is not None:
        params["image_format"] = args.image_format
    if args.split_mode is not None:
        params["split_mode"] = args.split_mode
    if args.rotate_mode is not None:
        params["rotate_mode"] = args.rotate_mode
    if args.angle is not None:
        params["angle"] = args.angle
    if args.pages is not None:
        params["page_range"] = args.pages
        params.setdefault("split_mode", "range")
        params.setdefault("rotate_mode", "range")
    if args.separate_ranges:
        params["combine_range"] = False
    if args.pptx_mode is not None:
        params["pptx_mode"] = args.pptx_mode
    if args.output_dir is not None:
        params["output_dir"] = args.output_dir
    return params


def _needs_interactive_input(action_id: str, cli_params: dict[str, Any]) -> bool:
    aid = action_id.strip().lower()
    if aid == "img-convert":
        return "to" not in cli_params
    if aid == "img-resize":
        return not any(k in cli_params for k in ("width", "height", "percent", "preset"))
    if aid == "img-preset":
        return "preset" not in cli_params
    if aid == "img-compress":
        return "target_kb" not in cli_params
    if aid == "img-rotate":
        return "transform" not in cli_params
    if aid == "pdf-to-images":
        return "image_format" not in cli_params and "dpi" not in cli_params
    if aid == "pdf-split":
        return "split_mode" not in cli_params and "page_range" not in cli_params
    if aid == "pdf-remove-pages":
        return "page_range" not in cli_params
    if aid == "pdf-rotate":
        if "angle" not in cli_params:
            return True
        return cli_params.get("rotate_mode") == "range" and not str(
            cli_params.get("page_range", "")
        ).strip()
    if aid == "pdf-to-pptx":
        return "pptx_mode" not in cli_params
    return False


def main(argv: list[str] | None = None) -> int:
    """Main entry point for CLI, context menu, and desktop GUI launches."""
    multiprocessing.freeze_support()
    _ensure_std_streams()

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.install_menu:
        from convertkit.shell.install_menu import install_context_menu

        try:
            count = install_context_menu()
            print(f"ConvertKit context menu installed for {count} file type(s).")
            return 0
        except Exception as exc:
            print(f"Error installing context menu: {exc}", file=sys.stderr)
            return 1

    if args.uninstall_menu:
        from convertkit.shell.install_menu import uninstall_context_menu

        try:
            uninstall_context_menu()
            print("ConvertKit context menu removed.")
            return 0
        except Exception as exc:
            print(f"Error removing context menu: {exc}", file=sys.stderr)
            return 1

    input_paths = [Path(f) for f in args.files]

    if not args.action:
        from convertkit.gui.dialogs import ensure_qt_app
        from convertkit.gui.main_window import MainWindow

        app = ensure_qt_app()
        window = MainWindow(runner=execute_batch_action, initial_files=input_paths)
        window.show()
        return app.exec()

    if args.from_context_menu and input_paths:
        coalesced = _coalesce_explorer_files(args.action, input_paths)
        if coalesced is None:
            return 0
        input_paths = coalesced

    config = load_config()
    params = _extract_cli_params(args)
    spec = get_action(args.action)
    action_label = spec.label if spec else args.action

    if args.no_gui:
        try:
            def _print_progress(cur: int, tot: int, msg: str) -> None:
                print(f"[{cur}/{tot}] {msg}")

            outputs, summary = execute_batch_action(
                args.action,
                input_paths,
                params,
                config,
                progress_cb=_print_progress,
            )
            print(f"Success: {summary}")
            for out in outputs:
                print(f"  -> {out}")
            return 0
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    from convertkit.gui.dialogs import (
        ProgressDialog,
        ensure_qt_app,
        prompt_params_for_action,
        show_error_dialog,
        show_toast_notification,
    )

    ensure_qt_app()

    if not input_paths:
        show_error_dialog("ConvertKit", "No input files were provided.")
        return 1

    if _needs_interactive_input(args.action, params):
        dialog_params = prompt_params_for_action(args.action, input_paths, config=config)
        if dialog_params is None:
            return 0
        params.update(dialog_params)

    show_progress = len(input_paths) > 1 or args.action in (
        "pdf-to-docx",
        "pdf-to-pptx",
        "pdf-to-images",
        "pdf-compress",
        "pdf-merge",
        "img-to-pdf",
    )

    if show_progress:
        progress_dlg = ProgressDialog(
            title=action_label,
            runner=execute_batch_action,
            action_id=args.action,
            files=input_paths,
            params=params,
            config=config,
        )
        ok = progress_dlg.exec_job()
        if not ok:
            show_error_dialog(
                f"ConvertKit — {action_label} Failed",
                progress_dlg.error_message or "An unknown error occurred.",
            )
            return 1
        if config.show_notifications:
            show_toast_notification("ConvertKit Complete", progress_dlg.summary_message)
        return 0

    try:
        _outputs, summary = execute_batch_action(args.action, input_paths, params, config)
        if config.show_notifications:
            show_toast_notification("ConvertKit Complete", summary)
        return 0
    except ConvertKitError as exc:
        show_error_dialog(f"ConvertKit — {action_label} Failed", str(exc))
        return 1
    except Exception as exc:
        show_error_dialog("ConvertKit — Unexpected Error", str(exc))
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
