"""Ghostscript-backed PDF compression engine with graceful Python fallback."""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Callable

import fitz
import pikepdf

from pdf_compressor.core.engine_py import apply_cleanup, compress_python, save_pikepdf_atomic
from pdf_compressor.core.models import (
    ColorConversion,
    CompressionResult,
    CompressionSettings,
    DownsampleFilter,
    FormHandling,
    ImageCodec,
    JobStatus,
    ToolPaths,
)
from pdf_compressor.core.tools import (
    CancellationToken,
    CancelledError,
    atomic_replace,
    find_ghostscript,
    make_temp_pdf_path,
    safe_remove_path,
    subprocess_creation_flags,
)

ProgressCallback = Callable[[float, str], None]

_PAGE_RE = re.compile(r"Page\s+(\d+)", re.IGNORECASE)


def _gs_filter_name(flt: DownsampleFilter) -> str:
    if flt == DownsampleFilter.SUBSAMPLE:
        return "/Subsample"
    if flt == DownsampleFilter.AVERAGE:
        return "/Average"
    return "/Bicubic"


def _quality_to_qfactor(quality: int) -> float:
    """Map user JPEG quality (1-100) to Ghostscript/Distiller QFactor."""
    q = max(1, min(100, int(quality)))
    if q >= 95:
        return 0.15
    if q >= 85:
        return 0.25 + (95 - q) * 0.015
    if q >= 70:
        return 0.40 + (85 - q) * 0.025
    if q >= 50:
        return 0.77 + (70 - q) * 0.032
    return 1.40 + (50 - q) * 0.03


def build_ghostscript_args(
    gs_exe: str,
    input_path: Path,
    temp_out: Path,
    settings: CompressionSettings,
    password: str = "",
) -> list[str]:
    """Build Ghostscript CLI arguments for the requested compression settings."""
    img = settings.images
    struct = settings.structure

    args = [
        gs_exe,
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.5",
        "-dNOPAUSE",
        "-dBATCH",
        "-dSAFER",
        "-dDetectDuplicateImages=true",
        f"-dCompressStreams={'true' if struct.compress_streams else 'false'}",
        f"-dSubsetFonts={'true' if struct.subset_fonts else 'false'}",
        "-dEmbedAllFonts=true",
    ]

    if password:
        args.append(f"-sPDFPassword={password}")

    # Image downsampling
    flt = _gs_filter_name(img.downsample_filter)
    if img.enable_downsample:
        color_ratio = max(1.0, img.color_threshold_dpi / max(1, img.color_dpi))
        gray_ratio = max(1.0, img.gray_threshold_dpi / max(1, img.gray_dpi))
        mono_ratio = max(1.0, img.mono_threshold_dpi / max(1, img.mono_dpi))
        args.extend(
            [
                "-dDownsampleColorImages=true",
                f"-dColorImageDownsampleType={flt}",
                f"-dColorImageResolution={img.color_dpi}",
                f"-dColorImageDownsampleThreshold={color_ratio:.2f}",
                "-dDownsampleGrayImages=true",
                f"-dGrayImageDownsampleType={flt}",
                f"-dGrayImageResolution={img.gray_dpi}",
                f"-dGrayImageDownsampleThreshold={gray_ratio:.2f}",
                "-dDownsampleMonoImages=true",
                f"-dMonoImageDownsampleType={flt}",
                f"-dMonoImageResolution={img.mono_dpi}",
                f"-dMonoImageDownsampleThreshold={mono_ratio:.2f}",
            ]
        )
    else:
        args.extend(
            [
                "-dDownsampleColorImages=false",
                "-dDownsampleGrayImages=false",
                "-dDownsampleMonoImages=false",
            ]
        )

    # Color space conversion
    if img.color_conversion == ColorConversion.SRGB:
        args.extend(["-sColorConversionStrategy=RGB", "-dProcessColorModel=/DeviceRGB"])
    elif img.color_conversion == ColorConversion.GRAYSCALE:
        args.extend(["-sColorConversionStrategy=Gray", "-dProcessColorModel=/DeviceGray"])

    args.append(f"-sOutputFile={str(temp_out)}")

    # Codec & quality (note: `-c ... -f` must immediately precede input filenames)
    if img.codec == ImageCodec.FLATE:
        args.extend(
            [
                "-dAutoFilterColorImages=false",
                "-dColorImageFilter=/FlateEncode",
                "-dAutoFilterGrayImages=false",
                "-dGrayImageFilter=/FlateEncode",
            ]
        )
    else:
        qfactor = _quality_to_qfactor(img.quality)
        args.extend(
            [
                "-dAutoFilterColorImages=false",
                "-dColorImageFilter=/DCTEncode",
                "-dAutoFilterGrayImages=false",
                "-dGrayImageFilter=/DCTEncode",
                "-c",
                (
                    f"<< /ColorACSImageDict << /QFactor {qfactor:.3f} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2] >> "
                    f"/ColorImageDict << /QFactor {qfactor:.3f} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2] >> "
                    f"/GrayACSImageDict << /QFactor {qfactor:.3f} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2] >> "
                    f"/GrayImageDict << /QFactor {qfactor:.3f} /Blend 1 /HSamples [2 1 1 2] /VSamples [2 1 1 2] >> >> setdistillerparams"
                ),
                "-f",
            ]
        )

    args.append(str(input_path))
    return args


def compress_ghostscript(
    input_path: str | Path,
    output_path: str | Path,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    token: CancellationToken | None = None,
    progress_cb: ProgressCallback | None = None,
) -> CompressionResult:
    """Compress a PDF using Ghostscript with pikepdf post-cleanup, falling back to Python if unavailable."""
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_path = Path(output_path)
    orig_size = in_path.stat().st_size

    gs_info = find_ghostscript(tool_paths.ghostscript_path if tool_paths else "")
    if not gs_info.available or not gs_info.path:
        res = compress_python(in_path, out_path, settings, password=password, token=token, progress_cb=progress_cb)
        res.warnings.insert(
            0,
            "Ghostscript was not detected; used pure-Python fallback engine (configure Ghostscript in Settings for full font subsetting).",
        )
        return res

    # If user explicitly chose JPX, Indexed Flate, or Monochrome conversion, Python/Acrobat-Max handles it directly
    if (
        settings.images.codec in (ImageCodec.JPX, ImageCodec.INDEXED_FLATE)
        or settings.images.color_conversion == ColorConversion.MONOCHROME
    ):
        return compress_python(in_path, out_path, settings, password=password, token=token, progress_cb=progress_cb)

    total_pages = 1
    try:
        with fitz.open(str(in_path)) as doc:
            if doc.is_encrypted and not doc.authenticate(password):
                raise PermissionError("Invalid or missing PDF password.")
            total_pages = max(1, len(doc))
    except PermissionError:
        raise
    except Exception:
        total_pages = 1

    # Handle FormHandling.FLATTEN before Ghostscript if requested
    work_in = in_path
    flatten_tmp: Path | None = None
    if settings.cleanup.form_handling == FormHandling.FLATTEN:
        flatten_tmp = make_temp_pdf_path(near=out_path, prefix=".gs_flat_")
        if token:
            token.register_temp(flatten_tmp)
        try:
            with fitz.open(str(in_path)) as doc:
                if doc.is_encrypted:
                    doc.authenticate(password)
                if hasattr(doc, "bake"):
                    doc.bake(annots=False, widgets=True)
                doc.save(str(flatten_tmp), garbage=2, deflate=True)
            work_in = flatten_tmp
        except Exception:
            safe_remove_path(flatten_tmp)
            if token:
                token.unregister_temp(flatten_tmp)
            flatten_tmp = None

    gs_tmp = make_temp_pdf_path(near=out_path, prefix=".gs_out_")
    if token:
        token.register_temp(gs_tmp)

    try:
        if token:
            token.check()
        if progress_cb:
            progress_cb(0.05, f"Running Ghostscript ({gs_info.version})...")

        cmd = build_ghostscript_args(gs_info.path, work_in, gs_tmp, settings, password=password)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess_creation_flags(),
        )
        if token:
            token.register_process(proc)

        output_lines: list[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if token and token.is_cancelled:
                    break
                output_lines.append(line.strip())
                m = _PAGE_RE.search(line)
                if m and progress_cb:
                    pg = int(m.group(1))
                    frac = min(0.82, 0.08 + 0.74 * (pg / total_pages))
                    progress_cb(frac, f"Ghostscript page {pg}/{total_pages}...")
            retcode = proc.wait()
        finally:
            if token:
                token.unregister_process(proc)

        if token and token.is_cancelled:
            raise CancelledError("Ghostscript cancelled by user.")

        if retcode != 0 or not gs_tmp.exists() or gs_tmp.stat().st_size == 0:
            err_tail = " | ".join(output_lines[-4:]) if output_lines else f"exit code {retcode}"
            res = compress_python(in_path, out_path, settings, password=password, token=token, progress_cb=progress_cb)
            res.warnings.insert(0, f"Ghostscript failed ({err_tail}); fell back to pure-Python engine.")
            return res

        # Post-process with pikepdf for PieceInfo, privacy cleanup, object streams, and linearization
        if progress_cb:
            progress_cb(0.88, "Finalizing structure & linearization...")

        with pikepdf.open(str(gs_tmp)) as pdf:
            apply_cleanup(pdf, settings.cleanup, settings.structure)
            save_pikepdf_atomic(pdf, out_path, settings.structure, token=token)

        comp_size = out_path.stat().st_size
        if progress_cb:
            progress_cb(1.0, "Done")
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(out_path),
            original_size=orig_size,
            compressed_size=comp_size,
            status=JobStatus.DONE,
            message=f"Compressed with Ghostscript {gs_info.version} + pikepdf.",
            engine_used="ghostscript",
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        if token:
            token.unregister_temp(gs_tmp)
        safe_remove_path(gs_tmp)
        if flatten_tmp is not None:
            if token:
                token.unregister_temp(flatten_tmp)
            safe_remove_path(flatten_tmp)
