"""Target File-Size compression controller using lossless pre-pass + monotonic binary search."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Callable

from pdf_compressor.core.engine_acrobat_max import AcrobatMaxPassCache, compress_acrobat_max
from pdf_compressor.core.engine_gs import compress_ghostscript
from pdf_compressor.core.engine_py import compress_python
from pdf_compressor.core.models import (
    CompressionResult,
    CompressionSettings,
    EngineKind,
    ImageCodec,
    JobStatus,
    MonoConversionMode,
    PassTelemetry,
    ToolPaths,
)
from pdf_compressor.core.tools import (
    CancellationToken,
    atomic_replace,
    find_ghostscript,
    make_temp_pdf_path,
    safe_remove_path,
)

ProgressCallback = Callable[[float, str], None]
TelemetryCallback = Callable[[PassTelemetry], None]


def _build_quality_ladder(min_dpi: int, min_quality: int) -> list[tuple[int, int]]:
    """Build a strictly monotonic quality ladder from highest fidelity down to the user's floor.

    Index 0 is highest quality (largest file); index -1 is lowest quality (smallest file).
    """
    raw_rungs = [
        (300, 95),
        (250, 90),
        (220, 86),
        (190, 82),
        (165, 78),
        (150, 74),
        (135, 70),
        (120, 65),
        (110, 60),
        (100, 55),
        (92, 50),
        (85, 45),
        (78, 40),
        (72, 35),
        (64, 30),
        (56, 25),
    ]
    ladder: list[tuple[int, int]] = []
    for dpi, q in raw_rungs:
        c_dpi = max(min_dpi, dpi)
        c_q = max(min_quality, q)
        if not ladder or ladder[-1] != (c_dpi, c_q):
            ladder.append((c_dpi, c_q))

    floor = (max(36, min_dpi), max(10, min_quality))
    if not ladder or ladder[-1] != floor:
        ladder.append(floor)
    return ladder


def _make_lossless_settings(base: CompressionSettings) -> CompressionSettings:
    s = base.clone()
    s.engine = EngineKind.PYTHON
    s.target_size.enabled = False
    s.images.enable_downsample = False
    s.images.codec = ImageCodec.FLATE
    s.mono.mode = MonoConversionMode.OFF
    s.structure.compress_streams = True
    s.structure.object_streams = True
    s.structure.deduplicate_xobjects = True
    s.structure.strip_piece_info = True
    s.structure.remove_unused_objects = True
    return s


def _make_rung_settings(base: CompressionSettings, dpi: int, quality: int) -> CompressionSettings:
    s = base.clone()
    s.target_size.enabled = False
    s.images.enable_downsample = True
    s.images.color_dpi = dpi
    s.images.color_threshold_dpi = max(dpi, int(round(dpi * 1.05)))
    s.images.gray_dpi = dpi
    s.images.gray_threshold_dpi = max(dpi, int(round(dpi * 1.05)))
    s.images.mono_dpi = max(150, min(300, dpi * 2))
    s.images.mono_threshold_dpi = max(s.images.mono_dpi, int(round(s.images.mono_dpi * 1.05)))
    s.images.quality = quality
    if s.images.codec == ImageCodec.FLATE:
        s.images.codec = ImageCodec.JPEG

    # Also scale Acrobat-Max photo/MRC/text parameters if that engine is selected
    s.mono.photo_dpi = dpi
    s.mono.photo_quality = quality
    s.mono.mrc_bg_dpi = max(72, min(150, dpi))
    s.mono.mrc_fg_dpi = max(60, min(100, int(round(dpi * 0.75))))
    s.mono.text_dpi = max(150, min(300, dpi * 2))
    # Skip linearization overhead during search passes to save time and hint-table bytes
    s.structure.linearize = False
    return s


def _run_pass(
    in_path: Path,
    tmp_out: Path,
    pass_settings: CompressionSettings,
    tool_paths: ToolPaths | None,
    password: str,
    token: CancellationToken | None,
    use_gs: bool,
    acrobat_cache: AcrobatMaxPassCache | None = None,
) -> CompressionResult:
    if pass_settings.engine == EngineKind.ACROBAT_MAX:
        return compress_acrobat_max(
            in_path,
            tmp_out,
            pass_settings,
            tool_paths=tool_paths,
            password=password,
            token=token,
            pass_cache=acrobat_cache,
        )
    if pass_settings.engine == EngineKind.GHOSTSCRIPT or (pass_settings.engine == EngineKind.AUTO and use_gs):
        return compress_ghostscript(
            in_path, tmp_out, pass_settings, tool_paths=tool_paths, password=password, token=token
        )
    return compress_python(in_path, tmp_out, pass_settings, password=password, token=token)


def compress_to_target_size(
    input_path: str | Path,
    output_path: str | Path,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    token: CancellationToken | None = None,
    progress_cb: ProgressCallback | None = None,
    telemetry_cb: TelemetryCallback | None = None,
) -> CompressionResult:
    """Compress a PDF to land just under `settings.target_size.target_mb` within `max_passes`."""
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_path = Path(output_path)
    orig_size = in_path.stat().st_size

    ts = settings.target_size
    target_bytes = max(1024, int(round(ts.target_mb * 1024 * 1024)))
    max_passes = max(2, int(ts.max_passes))
    history: list[PassTelemetry] = []
    warnings: list[str] = []

    use_gs = find_ghostscript(tool_paths.ghostscript_path if tool_paths else "").available
    temp_files: list[Path] = []

    def _new_temp(tag: str) -> Path:
        p = make_temp_pdf_path(near=out_path, prefix=f".ts_{tag}_")
        temp_files.append(p)
        if token:
            token.register_temp(p)
        return p

    try:
        if token:
            token.check()

        # Pass 1: Fast lossless pre-pass
        lossless_tmp = _new_temp("p1")
        if progress_cb:
            progress_cb(0.08, f"Pass 1/{max_passes}: Lossless pre-pass...")

        lossless_cfg = _make_lossless_settings(settings)
        compress_python(in_path, lossless_tmp, lossless_cfg, password=password, token=token)
        ll_size = lossless_tmp.stat().st_size
        t_ll = PassTelemetry(
            pass_index=1,
            max_passes=max_passes,
            dpi=0,
            quality=100,
            size_bytes=ll_size,
            target_bytes=target_bytes,
            met_target=ll_size <= target_bytes,
            note="Lossless",
        )
        history.append(t_ll)
        if telemetry_cb:
            telemetry_cb(t_ll)
        if progress_cb:
            progress_cb(0.18, t_ll.format_line())

        if ll_size <= target_bytes:
            atomic_replace(lossless_tmp, out_path)
            return CompressionResult(
                input_path=str(in_path),
                output_path=str(out_path),
                original_size=orig_size,
                compressed_size=ll_size,
                status=JobStatus.DONE,
                message=f"Target reached losslessly ({ll_size / (1024 * 1024):.2f} MB <= {ts.target_mb:.2f} MB).",
                engine_used="target_size(lossless)",
                pass_history=history,
                duration_sec=time.perf_counter() - t0,
            )

        # Binary search along monotonic quality ladder
        ladder = _build_quality_ladder(ts.min_dpi, ts.min_quality)
        low = 0  # highest quality (largest)
        high = len(ladder) - 1  # lowest quality (smallest)

        best_under_path: Path | None = None
        best_under_size: int = 0
        best_under_rung: tuple[int, int] | None = None

        smallest_path: Path = lossless_tmp
        smallest_size: int = ll_size
        smallest_rung: tuple[int, int] = (0, 100)

        tested: set[int] = set()
        pass_num = 1
        acrobat_cache = AcrobatMaxPassCache() if settings.engine == EngineKind.ACROBAT_MAX else None

        while pass_num < max_passes and low <= high:
            if token:
                token.check()
            mid = (low + high) // 2
            if mid in tested:
                # Pick nearest untested index within [low, high]
                candidates = [i for i in range(low, high + 1) if i not in tested]
                if not candidates:
                    break
                mid = candidates[len(candidates) // 2]
            tested.add(mid)
            pass_num += 1

            dpi, quality = ladder[mid]
            pass_tmp = _new_temp(f"p{pass_num}")
            if progress_cb:
                frac = 0.18 + 0.76 * ((pass_num - 1) / max_passes)
                progress_cb(frac, f"Pass {pass_num}/{max_passes}: Testing {dpi} DPI @ Q{quality}...")

            rung_cfg = _make_rung_settings(settings, dpi, quality)
            _run_pass(
                in_path,
                pass_tmp,
                rung_cfg,
                tool_paths,
                password,
                token,
                use_gs,
                acrobat_cache=acrobat_cache,
            )
            sz = pass_tmp.stat().st_size
            met = sz <= target_bytes

            tel = PassTelemetry(
                pass_index=pass_num,
                max_passes=max_passes,
                dpi=dpi,
                quality=quality,
                size_bytes=sz,
                target_bytes=target_bytes,
                met_target=met,
            )
            history.append(tel)
            if telemetry_cb:
                telemetry_cb(tel)
            if progress_cb:
                frac = 0.18 + 0.76 * (pass_num / max_passes)
                progress_cb(frac, tel.format_line())

            if sz < smallest_size:
                smallest_size = sz
                smallest_path = pass_tmp
                smallest_rung = (dpi, quality)

            if met:
                # Keep the highest-quality (largest <= target) result
                if best_under_path is None or sz > best_under_size:
                    best_under_path = pass_tmp
                    best_under_size = sz
                    best_under_rung = (dpi, quality)
                # Sweet spot: 90%..100% of target -> stop immediately
                if sz >= int(target_bytes * 0.90):
                    break
                # Try higher quality (smaller index)
                high = mid - 1
            else:
                # Need stronger compression (larger index)
                low = mid + 1

        # If we still haven't hit target and haven't tried the absolute floor yet, test floor if passes remain
        floor_idx = len(ladder) - 1
        if best_under_path is None and floor_idx not in tested and pass_num < max_passes:
            pass_num += 1
            dpi, quality = ladder[floor_idx]
            pass_tmp = _new_temp(f"p{pass_num}")
            rung_cfg = _make_rung_settings(settings, dpi, quality)
            _run_pass(
                in_path,
                pass_tmp,
                rung_cfg,
                tool_paths,
                password,
                token,
                use_gs,
                acrobat_cache=acrobat_cache,
            )
            sz = pass_tmp.stat().st_size
            met = sz <= target_bytes
            tel = PassTelemetry(
                pass_index=pass_num,
                max_passes=max_passes,
                dpi=dpi,
                quality=quality,
                size_bytes=sz,
                target_bytes=target_bytes,
                met_target=met,
            )
            history.append(tel)
            if telemetry_cb:
                telemetry_cb(tel)
            if sz < smallest_size:
                smallest_size = sz
                smallest_path = pass_tmp
                smallest_rung = (dpi, quality)
            if met:
                best_under_path = pass_tmp
                best_under_size = sz
                best_under_rung = (dpi, quality)

        if best_under_path is not None and best_under_rung is not None:
            chosen = best_under_path
            chosen_size = best_under_size
            msg = (
                f"Reached target {ts.target_mb:.2f} MB in {len(history)} pass(es): "
                f"{best_under_rung[0]} DPI @ Q{best_under_rung[1]} -> {chosen_size / (1024 * 1024):.2f} MB."
            )
        else:
            chosen = smallest_path
            chosen_size = smallest_size
            warnings.append(
                f"Target {ts.target_mb:.2f} MB was unreachable above the quality floor "
                f"({ts.min_dpi} DPI / Q{ts.min_quality}). Saved smallest valid result "
                f"({chosen_size / (1024 * 1024):.2f} MB)."
            )
            msg = (
                f"Smallest valid result above floor ({smallest_rung[0]} DPI @ Q{smallest_rung[1]}): "
                f"{chosen_size / (1024 * 1024):.2f} MB."
            )

        # Copy/move chosen temp file atomically to output
        atomic_replace(chosen, out_path)
        if progress_cb:
            progress_cb(1.0, "Done")

        return CompressionResult(
            input_path=str(in_path),
            output_path=str(out_path),
            original_size=orig_size,
            compressed_size=chosen_size,
            status=JobStatus.DONE,
            message=msg,
            engine_used="target_size",
            warnings=warnings,
            pass_history=history,
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        for p in temp_files:
            if token:
                token.unregister_temp(p)
            safe_remove_path(p)
