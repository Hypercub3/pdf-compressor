"""Headless CLI and desktop launcher for PDF Compressor."""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from pdf_compressor.core.analyzer import analyze_size_breakdown
from pdf_compressor.core.models import (
    BinarizeMethod,
    CollisionPolicy,
    CompressionSettings,
    JBIG2Mode,
    JobStatus,
    MixedPageMode,
    MonoCodec,
    MonoConversionMode,
    OutputMode,
    OutputSettings,
    PhotoCodec,
    ToolPaths,
    format_bytes,
    get_builtin_preset,
)
from pdf_compressor.core.tools import detect_all_tools, discover_pdf_files
from pdf_compressor.core.worker import compress_pdf


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf-compressor",
        description="Production-quality PDF Compressor (CLI + PySide6 desktop GUI).",
    )
    sub = parser.add_subparsers(dest="command")

    # ---- gui ----
    sub.add_parser("gui", help="Launch the PySide6 desktop GUI application.")

    # ---- analyze ----
    p_an = sub.add_parser("analyze", help="Analyze PDF byte breakdown and page classifications.")
    p_an.add_argument("input", help="Path to PDF file to inspect.")
    p_an.add_argument("--password", default="", help="Password for encrypted PDF.")
    p_an.add_argument("--no-classify", action="store_true", help="Skip per-page bitmap classification.")
    p_an.add_argument("--halftone-protection", type=float, default=0.55, help="Halftone/photo protection (0.0-1.0).")
    p_an.add_argument("--json", action="store_true", help="Output breakdown as JSON.")

    # ---- compress ----
    p_cmp = sub.add_parser("compress", help="Compress one or more PDF files or folders headlessly.")
    p_cmp.add_argument("inputs", nargs="+", help="Input PDF file(s) and/or folder(s).")
    p_cmp.add_argument("-o", "--output", default="", help="Output file path (single input) or output directory.")
    p_cmp.add_argument("--suffix", default="_compressed", help="Suffix when saving to same folder (default: _compressed).")
    p_cmp.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=True, help="Scan folders recursively.")
    p_cmp.add_argument(
        "--collision",
        choices=["auto-rename", "skip", "overwrite"],
        default="auto-rename",
        help="Behavior when output already exists.",
    )
    p_cmp.add_argument(
        "--keep-original-if-larger",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Keep original file if compressed output is not smaller.",
    )

    p_cmp.add_argument(
        "--preset",
        default="ebook",
        help="Built-in preset ID (lossless, print, ebook, web, max-standard, acrobat-max) or path to preset JSON.",
    )
    p_cmp.add_argument("--mono-mode", choices=["auto", "force", "off"], default=None)
    p_cmp.add_argument("--mono-codec", choices=["auto", "jbig2", "ccitt"], default=None)
    p_cmp.add_argument("--binarize", choices=["auto", "sauvola", "otsu", "fixed"], default=None)
    p_cmp.add_argument("--fixed-threshold", type=int, default=None, help="Threshold 0-255 for fixed binarization.")
    p_cmp.add_argument("--darkness-bias", type=float, default=None, help="Darkness/bleed bias (-1.0 to +1.0).")
    p_cmp.add_argument("--despeckle", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--bg-normalize", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--clean-margins", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--stroke-smooth", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--deskew", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--halftone-protection", type=float, default=None, help="Photo protection (0.0-1.0).")
    p_cmp.add_argument("--text-dpi", type=int, default=None, help="Text scan DPI for 1-bit pipeline (default 300).")
    p_cmp.add_argument("--jbig2-mode", choices=["lossless", "safe", "lossy-globals"], default=None)
    p_cmp.add_argument("--jbig2-threshold", type=float, default=None, help="Safe symbol threshold (0.90-0.98).")
    p_cmp.add_argument("--jbig2-chunk-size", type=int, default=None, help="Pages per shared JBIG2Globals dict.")
    p_cmp.add_argument("--mixed-mode", choices=["auto", "mrc", "cutout", "off"], default=None)
    p_cmp.add_argument("--mrc-bg-dpi", type=int, default=None, help="Background DPI for Hybrid MRC (default 120).")
    p_cmp.add_argument("--photo-codec", choices=["jpx", "jpeg"], default=None)
    p_cmp.add_argument("--photo-dpi", type=int, default=None, help="Photo page DPI (default 150).")
    p_cmp.add_argument("--photo-quality", type=int, default=None, help="Photo quality 1-100.")
    p_cmp.add_argument("--ssim-floor", type=float, default=None, help="Optional perceptual SSIM floor (e.g. 0.96).")
    p_cmp.add_argument("--optimize-ocr-fonts", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--compact-vectors", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--strip-struct-tree", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--strip-hidden-layers", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--strip-output-intents", action=argparse.BooleanOptionalAction, default=None)
    p_cmp.add_argument("--pdf-version", default=None, help="Target PDF version (e.g. 1.2, 1.3, 1.4, 1.5, 1.7).")

    p_cmp.add_argument("--target-size", type=float, default=None, help="Enable Target File-Size mode (MB).")
    p_cmp.add_argument("--min-dpi", type=int, default=72, help="Min DPI floor for target-size mode.")
    p_cmp.add_argument("--min-quality", type=int, default=35, help="Min quality floor for target-size mode.")
    p_cmp.add_argument("--max-passes", type=int, default=6, help="Max search passes for target-size mode.")

    p_cmp.add_argument("--gs-path", default="", help="Optional path to Ghostscript executable.")
    p_cmp.add_argument("--jbig2-path", default="", help="Optional path to jbig2enc executable.")
    p_cmp.add_argument("--password", default="", help="Password for encrypted PDFs.")
    p_cmp.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="Parallel worker count.")

    return parser


def _load_settings_from_args(args: argparse.Namespace) -> CompressionSettings:
    preset_arg = str(args.preset)
    if Path(preset_arg).is_file():
        raw = json.loads(Path(preset_arg).read_text(encoding="utf-8"))
        settings = CompressionSettings.from_dict(raw.get("settings", raw))
    else:
        settings = get_builtin_preset(preset_arg).settings

    if args.mono_mode is not None:
        settings.mono.mode = {
            "auto": MonoConversionMode.AUTO,
            "force": MonoConversionMode.FORCE_ALL_SCANS,
            "off": MonoConversionMode.OFF,
        }[args.mono_mode]

    if args.mono_codec is not None:
        settings.mono.mono_codec = MonoCodec(args.mono_codec)

    if args.binarize is not None:
        settings.mono.binarize_method = BinarizeMethod(args.binarize)

    if args.fixed_threshold is not None:
        settings.mono.fixed_threshold = int(args.fixed_threshold)
    if args.darkness_bias is not None:
        settings.mono.darkness_bias = float(args.darkness_bias)
    if args.despeckle is not None:
        settings.mono.auto_despeckle = bool(args.despeckle)
    if args.bg_normalize is not None:
        settings.mono.background_normalize = bool(args.bg_normalize)
    if args.clean_margins is not None:
        settings.mono.clean_margins = bool(args.clean_margins)
    if args.stroke_smooth is not None:
        settings.mono.stroke_smooth = bool(args.stroke_smooth)
    if args.deskew is not None:
        settings.mono.auto_deskew = bool(args.deskew)
    if args.halftone_protection is not None:
        settings.mono.halftone_protection = float(args.halftone_protection)
    if args.text_dpi is not None:
        settings.mono.text_dpi = int(args.text_dpi)

    if args.jbig2_mode is not None:
        settings.mono.jbig2_mode = {
            "lossless": JBIG2Mode.LOSSLESS,
            "safe": JBIG2Mode.SAFE_SYMBOL,
            "lossy-globals": JBIG2Mode.LOSSY_GLOBALS,
        }[args.jbig2_mode]
    if args.jbig2_threshold is not None:
        settings.mono.jbig2_threshold = float(args.jbig2_threshold)
    if args.jbig2_chunk_size is not None:
        settings.mono.jbig2_chunk_size = int(args.jbig2_chunk_size)

    if args.mixed_mode is not None:
        settings.mono.mixed_mode = {
            "auto": MixedPageMode.AUTO,
            "mrc": MixedPageMode.MRC,
            "cutout": MixedPageMode.ROI_CUTOUT,
            "off": MixedPageMode.OFF,
        }[args.mixed_mode]
    if args.mrc_bg_dpi is not None:
        settings.mono.mrc_bg_dpi = int(args.mrc_bg_dpi)

    if args.photo_codec is not None:
        settings.mono.photo_codec = PhotoCodec(args.photo_codec)
    if args.photo_dpi is not None:
        settings.mono.photo_dpi = int(args.photo_dpi)
    if args.photo_quality is not None:
        settings.mono.photo_quality = int(args.photo_quality)
    if args.ssim_floor is not None:
        settings.images.ssim_floor = float(args.ssim_floor)

    if args.optimize_ocr_fonts is not None:
        settings.structure.optimize_ocr_fonts = bool(args.optimize_ocr_fonts)
    if args.compact_vectors is not None:
        settings.structure.compact_vector_streams = bool(args.compact_vectors)
    if args.strip_struct_tree is not None:
        settings.cleanup.strip_struct_tree = bool(args.strip_struct_tree)
    if args.strip_hidden_layers is not None:
        settings.cleanup.strip_hidden_layers = bool(args.strip_hidden_layers)
    if args.strip_output_intents is not None:
        settings.cleanup.strip_output_intents = bool(args.strip_output_intents)

    if args.pdf_version is not None:
        settings.structure.target_pdf_version = str(args.pdf_version)

    if args.target_size is not None:
        settings.target_size.enabled = True
        settings.target_size.target_mb = float(args.target_size)
        settings.target_size.min_dpi = int(args.min_dpi)
        settings.target_size.min_quality = int(args.min_quality)
        settings.target_size.max_passes = int(args.max_passes)

    return settings


def _cmd_analyze(args: argparse.Namespace) -> int:
    bd = analyze_size_breakdown(
        args.input,
        password=args.password,
        classify_pages=not args.no_classify,
        halftone_protection=args.halftone_protection,
    )
    if args.json:
        payload = {
            "file_path": bd.file_path,
            "file_size": bd.file_size,
            "page_count": bd.page_count,
            "object_count": bd.object_count,
            "struct_tree_bytes": bd.struct_tree_bytes,
            "has_piece_info": bd.has_piece_info,
            "encrypted": bd.encrypted,
            "error": bd.error,
            "categories": bd.categories,
            "recommendation": bd.recommendation,
            "pages": [
                {
                    "page": c.page_index + 1,
                    "kind": c.kind.value,
                    "badge": c.badge_label(),
                    "sparse_line_art": c.is_sparse_line_art,
                    "effective_dpi": round(c.effective_dpi, 1),
                    "has_ocr": c.has_ocr_text,
                }
                for c in bd.page_classifications
            ],
        }
        print(json.dumps(payload, indent=2))
        return 1 if bd.error else 0

    if bd.error:
        print(f"Error: {bd.error}", file=sys.stderr)
        return 1

    print(f"File: {bd.file_path}")
    print(f"Size: {format_bytes(bd.file_size)} ({bd.file_size:,} bytes) | Pages: {bd.page_count} | Objects: {bd.object_count}")
    print("\nSize Breakdown:")
    total = max(1, bd.file_size)
    for cat, val in bd.categories.items():
        pct = (val / total) * 100.0
        print(f"  {cat:<32} {format_bytes(val):>10} ({pct:5.1f}%)")

    if bd.page_classifications:
        print("\nPage Classifications:")
        for c in bd.page_classifications:
            ocr = " [OCR]" if c.has_ocr_text else ""
            print(f"  Page {c.page_index + 1:>4}: {c.badge_label():<26}{ocr} — {c.reason}")

    print(f"\nRecommendation: {bd.recommendation}")
    return 0


def _cmd_compress(args: argparse.Namespace) -> int:
    discovered = discover_pdf_files(args.inputs, recursive=args.recursive)
    if not discovered:
        print("No PDF files found in input paths.", file=sys.stderr)
        return 1

    settings = _load_settings_from_args(args)
    tool_paths = ToolPaths(ghostscript_path=args.gs_path, jbig2enc_path=args.jbig2_path)
    tools = detect_all_tools(tool_paths)
    print(
        f"Tools: Ghostscript={'OK (' + tools['ghostscript'].version + ')' if tools['ghostscript'].available else 'fallback'} | "
        f"jbig2enc={'OK' if tools['jbig2enc'].available else 'CCITT-G4'}"
    )

    collision = {
        "auto-rename": CollisionPolicy.AUTO_RENAME,
        "skip": CollisionPolicy.SKIP,
        "overwrite": CollisionPolicy.OVERWRITE,
    }[args.collision]

    explicit_single_out: Path | None = None
    out_cfg = OutputSettings(
        mode=OutputMode.SAME_FOLDER,
        suffix=args.suffix,
        collision_policy=collision,
        keep_original_if_larger=args.keep_original_if_larger,
    )
    if args.output:
        out_p = Path(args.output)
        if len(discovered) == 1 and out_p.suffix.lower() == ".pdf":
            explicit_single_out = out_p
        else:
            out_cfg.mode = OutputMode.CUSTOM_DIR
            out_cfg.output_dir = str(out_p)

    errors = 0
    total_orig = 0
    total_comp = 0

    def _run_one(item: tuple[Path, Path | None]):
        pdf_path, rel_root = item
        return compress_pdf(
            input_path=pdf_path,
            output_path=explicit_single_out,
            settings=settings,
            output_settings=out_cfg,
            tool_paths=tool_paths,
            relative_root=rel_root,
            password=args.password,
            telemetry_cb=lambda tel: print(f"  [{pdf_path.name}] {tel.format_line()}"),
        )

    workers = max(1, min(int(args.workers), len(discovered)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_run_one, item) for item in discovered]
        for fut in as_completed(futs):
            res = fut.result()
            fname = Path(res.input_path).name
            if res.status == JobStatus.DONE:
                total_orig += res.original_size
                total_comp += res.compressed_size
                print(
                    f"[DONE] {fname}: {format_bytes(res.original_size)} -> {format_bytes(res.compressed_size)} "
                    f"({res.savings_percent:.1f}% saved) | {res.message}"
                )
                for w in res.warnings:
                    print(f"  Warning: {w}")
            elif res.status == JobStatus.SKIPPED:
                print(f"[SKIP] {fname}: {res.message}")
            else:
                errors += 1
                print(f"[ERR ] {fname}: {res.message}", file=sys.stderr)

    if total_orig > 0:
        saved = total_orig - total_comp
        pct = (saved / total_orig) * 100.0
        print(
            f"\nSummary: {len(discovered) - errors}/{len(discovered)} succeeded | "
            f"{format_bytes(total_orig)} -> {format_bytes(total_comp)} "
            f"(saved {format_bytes(saved)} / {pct:.1f}%)"
        )

    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None or args.command == "gui":
        from pdf_compressor.ui.main_window import launch_gui

        return launch_gui()
    if args.command == "analyze":
        return _cmd_analyze(args)
    if args.command == "compress":
        return _cmd_compress(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
