"""Unified compression entry point and parallel batch queue runner."""

from __future__ import annotations

import os
import shutil
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import pikepdf

from pdf_compressor.core.engine_acrobat_max import compress_acrobat_max
from pdf_compressor.core.engine_gs import compress_ghostscript
from pdf_compressor.core.engine_py import compress_python
from pdf_compressor.core.models import (
    CompressionResult,
    CompressionSettings,
    EngineKind,
    ImageCodec,
    JobItem,
    JobStatus,
    OutputSettings,
    PassTelemetry,
    ToolPaths,
)
from pdf_compressor.core.target_size import compress_to_target_size
from pdf_compressor.core.tools import (
    CancellationToken,
    CancelledError,
    atomic_replace,
    find_ghostscript,
    make_temp_pdf_path,
    resolve_output_path,
    safe_remove_path,
)

JobProgressCallback = Callable[[str, float, str], None]
JobStatusCallback = Callable[[str, JobStatus, str], None]
JobFinishedCallback = Callable[[str, CompressionResult], None]
JobTelemetryCallback = Callable[[str, PassTelemetry], None]


def compress_pdf(
    input_path: str | Path,
    output_path: str | Path | None,
    settings: CompressionSettings,
    output_settings: OutputSettings | None = None,
    tool_paths: ToolPaths | None = None,
    relative_root: Path | None = None,
    password: str = "",
    token: CancellationToken | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
    telemetry_cb: Callable[[PassTelemetry], None] | None = None,
) -> CompressionResult:
    """Compress a single PDF file safely with atomic writes and anti-inflation protection."""
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_cfg = output_settings or OutputSettings()

    if not in_path.is_file():
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(output_path or ""),
            original_size=0,
            compressed_size=0,
            status=JobStatus.ERROR,
            message=f"Input file not found: {in_path}",
            duration_sec=time.perf_counter() - t0,
        )

    orig_size = in_path.stat().st_size

    if output_path is not None:
        final_out = Path(output_path)
        should_skip = False
    else:
        final_out, should_skip = resolve_output_path(in_path, out_cfg, relative_root=relative_root)

    if should_skip:
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(final_out),
            original_size=orig_size,
            compressed_size=orig_size,
            status=JobStatus.SKIPPED,
            message="Skipped because output file already exists.",
            duration_sec=time.perf_counter() - t0,
        )

    # Validate PDF opens (catch password-protected or corrupt inputs cleanly)
    try:
        with pikepdf.open(str(in_path), password=password):
            pass
    except pikepdf.PasswordError:
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(final_out),
            original_size=orig_size,
            compressed_size=0,
            status=JobStatus.ERROR,
            message="Password required: PDF is encrypted.",
            duration_sec=time.perf_counter() - t0,
        )
    except Exception as exc:
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(final_out),
            original_size=orig_size,
            compressed_size=0,
            status=JobStatus.ERROR,
            message=f"Unable to open PDF: {exc}",
            duration_sec=time.perf_counter() - t0,
        )

    # Always write engine output to a temp file first, then inspect size & move atomically
    stage_tmp = make_temp_pdf_path(near=final_out, prefix=".pdfcomp_stage_")
    if token:
        token.register_temp(stage_tmp)

    try:
        if token:
            token.check()

        if settings.target_size.enabled:
            res = compress_to_target_size(
                in_path,
                stage_tmp,
                settings,
                tool_paths=tool_paths,
                password=password,
                token=token,
                progress_cb=progress_cb,
                telemetry_cb=telemetry_cb,
            )
        elif settings.engine == EngineKind.ACROBAT_MAX:
            res = compress_acrobat_max(
                in_path,
                stage_tmp,
                settings,
                tool_paths=tool_paths,
                password=password,
                token=token,
                progress_cb=progress_cb,
            )
        elif settings.engine == EngineKind.GHOSTSCRIPT:
            res = compress_ghostscript(
                in_path,
                stage_tmp,
                settings,
                tool_paths=tool_paths,
                password=password,
                token=token,
                progress_cb=progress_cb,
            )
        elif settings.engine == EngineKind.PYTHON:
            res = compress_python(
                in_path,
                stage_tmp,
                settings,
                password=password,
                token=token,
                progress_cb=progress_cb,
            )
        else:
            # AUTO: prefer pure-Python for lossless/Flate/JPX, Ghostscript for lossy JPEG + font subsetting
            is_lossless = (not settings.images.enable_downsample) and settings.images.codec == ImageCodec.FLATE
            gs_avail = find_ghostscript(tool_paths.ghostscript_path if tool_paths else "").available
            if (
                not is_lossless
                and gs_avail
                and settings.images.codec not in (ImageCodec.JPX, ImageCodec.INDEXED_FLATE)
            ):
                res = compress_ghostscript(
                    in_path,
                    stage_tmp,
                    settings,
                    tool_paths=tool_paths,
                    password=password,
                    token=token,
                    progress_cb=progress_cb,
                )
            else:
                res = compress_python(
                    in_path,
                    stage_tmp,
                    settings,
                    password=password,
                    token=token,
                    progress_cb=progress_cb,
                )

        if token:
            token.check()

        comp_size = stage_tmp.stat().st_size
        res.output_path = str(final_out)
        res.original_size = orig_size

        # Anti-inflation safety guarantee: never silently inflate a file
        if comp_size >= orig_size:
            if out_cfg.keep_original_if_larger:
                same_path = os.path.normcase(os.path.abspath(str(in_path))) == os.path.normcase(
                    os.path.abspath(str(final_out))
                )
                if not same_path:
                    copy_tmp = make_temp_pdf_path(near=final_out, prefix=".pdfcomp_orig_")
                    try:
                        shutil.copy2(str(in_path), str(copy_tmp))
                        atomic_replace(copy_tmp, final_out)
                    finally:
                        safe_remove_path(copy_tmp)
                res.compressed_size = orig_size
                res.kept_original = True
                res.warnings.append(
                    f"Compressed output ({comp_size:,} B) was not smaller than original ({orig_size:,} B); kept original."
                )
                res.message = "Already optimal — kept original file."
            else:
                atomic_replace(stage_tmp, final_out)
                res.compressed_size = comp_size
                res.warnings.append(
                    f"Output ({comp_size:,} B) is larger than original ({orig_size:,} B)."
                )
        else:
            atomic_replace(stage_tmp, final_out)
            res.compressed_size = comp_size

        res.duration_sec = time.perf_counter() - t0
        return res
    except CancelledError as exc:
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(final_out),
            original_size=orig_size,
            compressed_size=0,
            status=JobStatus.CANCELLED,
            message=str(exc),
            duration_sec=time.perf_counter() - t0,
        )
    except PermissionError as exc:
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(final_out),
            original_size=orig_size,
            compressed_size=0,
            status=JobStatus.ERROR,
            message=f"Password required: {exc}",
            duration_sec=time.perf_counter() - t0,
        )
    except Exception as exc:
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(final_out),
            original_size=orig_size,
            compressed_size=0,
            status=JobStatus.ERROR,
            message=f"Compression failed: {exc}",
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        if token:
            token.unregister_temp(stage_tmp)
        safe_remove_path(stage_tmp)


class BatchRunner:
    """Parallel batch processor with pause, resume, and clean subprocess cancellation."""

    def __init__(self, max_workers: int | None = None) -> None:
        default_workers = max(1, (os.cpu_count() or 2) // 2)
        self.max_workers = max(1, max_workers or default_workers)
        self._lock = threading.Lock()
        self._pause_event = threading.Event()
        self._pause_event.set()  # set == not paused
        self._cancel_event = threading.Event()
        self._active_tokens: dict[str, CancellationToken] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._futures: list[Future] = []
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_paused(self) -> bool:
        return not self._pause_event.is_set()

    def pause(self) -> None:
        self._pause_event.clear()

    def resume(self) -> None:
        self._pause_event.set()

    def cancel_all(self) -> None:
        """Cancel all queued and running jobs and terminate active subprocesses."""
        self._cancel_event.set()
        self._pause_event.set()  # Unblock any paused workers so they exit immediately
        with self._lock:
            tokens = list(self._active_tokens.values())
        for tok in tokens:
            tok.cancel()

    def run_batch(
        self,
        jobs: list[JobItem],
        settings: CompressionSettings,
        output_settings: OutputSettings,
        tool_paths: ToolPaths,
        *,
        max_workers: int | None = None,
        on_status: JobStatusCallback | None = None,
        on_progress: JobProgressCallback | None = None,
        on_telemetry: JobTelemetryCallback | None = None,
        on_finished: JobFinishedCallback | None = None,
        on_batch_done: Callable[[], None] | None = None,
    ) -> None:
        """Start processing `jobs` asynchronously on a worker thread pool."""
        workers = max(1, max_workers or self.max_workers)
        self._cancel_event.clear()
        self._pause_event.set()
        self._running = True

        def _coordinator() -> None:
            pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pdfcomp")
            self._executor = pool
            futures: list[Future] = []
            try:
                for job in jobs:
                    fut = pool.submit(
                        self._run_single_job,
                        job,
                        settings,
                        output_settings,
                        tool_paths,
                        on_status,
                        on_progress,
                        on_telemetry,
                        on_finished,
                    )
                    futures.append(fut)
                self._futures = futures
                for fut in futures:
                    try:
                        fut.result()
                    except Exception:
                        pass
            finally:
                pool.shutdown(wait=True, cancel_futures=False)
                self._running = False
                self._executor = None
                if on_batch_done:
                    on_batch_done()

        t = threading.Thread(target=_coordinator, name="pdfcomp-coordinator", daemon=True)
        t.start()

    def _run_single_job(
        self,
        job: JobItem,
        base_settings: CompressionSettings,
        output_settings: OutputSettings,
        tool_paths: ToolPaths,
        on_status: JobStatusCallback | None,
        on_progress: JobProgressCallback | None,
        on_telemetry: JobTelemetryCallback | None,
        on_finished: JobFinishedCallback | None,
    ) -> None:
        # Respect Pause before starting the next queued file
        while not self._pause_event.is_set():
            if self._cancel_event.is_set():
                break
            time.sleep(0.1)

        if self._cancel_event.is_set():
            res = CompressionResult(
                input_path=job.input_path,
                output_path=job.output_path,
                original_size=job.original_size,
                compressed_size=0,
                status=JobStatus.CANCELLED,
                message="Cancelled before start.",
            )
            if on_finished:
                on_finished(job.id, res)
            return

        token = CancellationToken()
        with self._lock:
            self._active_tokens[job.id] = token

        try:
            if on_status:
                on_status(job.id, JobStatus.COMPRESSING, "Starting...")

            job_settings = (
                job.settings_override.clone()
                if job.settings_override is not None
                else base_settings.clone()
            )
            if job.page_overrides:
                job_settings.page_overrides.update(job.page_overrides)

            rel_root = Path(job.relative_root) if job.relative_root else None
            res = compress_pdf(
                input_path=job.input_path,
                output_path=None,
                settings=job_settings,
                output_settings=output_settings,
                tool_paths=tool_paths,
                relative_root=rel_root,
                password=job.password,
                token=token,
                progress_cb=(lambda frac, msg: on_progress(job.id, frac, msg)) if on_progress else None,
                telemetry_cb=(lambda tel: on_telemetry(job.id, tel)) if on_telemetry else None,
            )
            if on_finished:
                on_finished(job.id, res)
        finally:
            token.cleanup_temps()
            with self._lock:
                self._active_tokens.pop(job.id, None)
