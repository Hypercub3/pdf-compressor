"""Main PySide6 desktop application window for PDF Compressor."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import fitz
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from pdf_compressor.core.models import (
    CompressionResult,
    CompressionSettings,
    JobItem,
    JobStatus,
    PassTelemetry,
    PresetStore,
    ToolPaths,
    format_bytes,
)
from pdf_compressor.core.tools import detect_all_tools, discover_pdf_files
from pdf_compressor.core.worker import BatchRunner
from pdf_compressor.ui.inspector_dialog import InspectorDialog
from pdf_compressor.ui.queue_widget import QueueWidget
from pdf_compressor.ui.settings_panel import SettingsPanel
from pdf_compressor.ui.theme import apply_theme
from pdf_compressor.ui.tooltips import MAIN_TOOLTIPS, set_tooltip


def _resolve_app_icon() -> QIcon:
    """Locate the bundled application icon (supports source tree and PyInstaller)."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        base = Path(meipass) / "pdf_compressor" / "assets"
        candidates.extend([base / "app_icon.ico", base / "app_icon.png"])
    local_assets = Path(__file__).resolve().parent.parent / "assets"
    candidates.extend([local_assets / "app_icon.ico", local_assets / "app_icon.png"])
    for path in candidates:
        if path.is_file():
            return QIcon(str(path))
    return QIcon()


class MainWindow(QMainWindow):
    """Production-quality Windows desktop PDF Compressor main window."""

    # Thread-safe Qt signals emitted from background worker callbacks
    sig_job_status = Signal(str, object, str)  # (job_id, JobStatus, detail)
    sig_job_progress = Signal(str, float, str)  # (job_id, progress, detail)
    sig_job_telemetry = Signal(str, object)  # (job_id, PassTelemetry)
    sig_job_finished = Signal(str, object)  # (job_id, CompressionResult)
    sig_batch_done = Signal()

    def __init__(self, *, preset_store: PresetStore | None = None) -> None:
        super().__init__()
        self.setWindowTitle("PDF Compressor — Hybrid Desktop Optimizer")
        app_icon = _resolve_app_icon()
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)
        self.resize(1380, 840)

        self.preset_store = preset_store or PresetStore()
        prefs = self.preset_store.load_preferences()
        self._dark_theme = bool(prefs.get("dark_theme", True))
        self._inspector_dialog: InspectorDialog | None = None
        self._syncing_inspector_settings = False
        self._syncing_panel_scope = False
        self._panel_scope: str = "global"
        self._global_settings: CompressionSettings = CompressionSettings()
        self._global_selected_preset_id: str = ""

        default_workers = max(1, (os.cpu_count() or 2) // 2)
        self.runner = BatchRunner(max_workers=int(prefs.get("workers", default_workers)))

        self._build_toolbar(default_workers, prefs)
        self._build_central_layout()
        self._global_settings = self.settings_panel.collect_settings()
        self._global_selected_preset_id = self.settings_panel.selected_preset_id()
        self._sync_panel_scope_ui()

        # Connect worker signals to main-thread slots
        self.sig_job_status.connect(self._on_job_status)
        self.sig_job_progress.connect(self._on_job_progress)
        self.sig_job_telemetry.connect(self._on_job_telemetry)
        self.sig_job_finished.connect(self._on_job_finished)
        self.sig_batch_done.connect(self._on_batch_done)

        # Restore saved tool paths & check external tools
        tp = ToolPaths(
            ghostscript_path=str(prefs.get("ghostscript_path", "")),
            jbig2enc_path=str(prefs.get("jbig2enc_path", "")),
        )
        self.settings_panel.set_tool_paths(tp)
        self._refresh_tool_banner()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_toolbar(self, default_workers: int, prefs: dict) -> None:
        tb = QToolBar("Main Toolbar")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.btn_add_files = QPushButton("Add PDFs")
        set_tooltip(self.btn_add_files, MAIN_TOOLTIPS["add_files"])
        self.btn_add_files.clicked.connect(self._add_files_dialog)
        tb.addWidget(self.btn_add_files)

        self.btn_add_folder = QPushButton("Add Folder")
        set_tooltip(self.btn_add_folder, MAIN_TOOLTIPS["add_folder"])
        self.btn_add_folder.clicked.connect(self._add_folder_dialog)
        tb.addWidget(self.btn_add_folder)

        tb.addSeparator()

        self.btn_start = QPushButton("Compress Queue")
        self.btn_start.setObjectName("PrimaryButton")
        set_tooltip(self.btn_start, MAIN_TOOLTIPS["start_batch"])
        self.btn_start.clicked.connect(self._start_batch)
        tb.addWidget(self.btn_start)

        self.btn_pause = QPushButton("Pause")
        self.btn_pause.setEnabled(False)
        set_tooltip(self.btn_pause, MAIN_TOOLTIPS["pause_batch"])
        self.btn_pause.clicked.connect(self._toggle_pause)
        tb.addWidget(self.btn_pause)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("DangerButton")
        self.btn_cancel.setEnabled(False)
        set_tooltip(self.btn_cancel, MAIN_TOOLTIPS["cancel_batch"])
        self.btn_cancel.clicked.connect(self._cancel_batch)
        tb.addWidget(self.btn_cancel)

        tb.addSeparator()

        self.btn_inspect_sel = QPushButton("Inspect / Compare")
        self.btn_inspect_sel.setEnabled(False)
        set_tooltip(self.btn_inspect_sel, MAIN_TOOLTIPS["inspect_selected"])
        self.btn_inspect_sel.clicked.connect(self._inspect_selected)
        tb.addWidget(self.btn_inspect_sel)

        self.btn_clear_selected = QPushButton("Clear Selected")
        self.btn_clear_selected.setEnabled(False)
        set_tooltip(self.btn_clear_selected, MAIN_TOOLTIPS["clear_selected"])
        self.btn_clear_selected.clicked.connect(lambda: self._clear_selected())
        tb.addWidget(self.btn_clear_selected)

        self.btn_clear_done = QPushButton("Clear Done")
        set_tooltip(self.btn_clear_done, MAIN_TOOLTIPS["clear_done"])
        self.btn_clear_done.clicked.connect(self._clear_done)
        tb.addWidget(self.btn_clear_done)

        self.btn_clear_all = QPushButton("Clear All")
        set_tooltip(self.btn_clear_all, MAIN_TOOLTIPS["clear_all"])
        self.btn_clear_all.clicked.connect(self._clear_all)
        tb.addWidget(self.btn_clear_all)

        tb.addSeparator()

        self.lbl_workers = QLabel("  Workers: ")
        set_tooltip(self.lbl_workers, MAIN_TOOLTIPS["workers"])
        tb.addWidget(self.lbl_workers)
        self.spin_workers = QSpinBox()
        self.spin_workers.setRange(1, max(1, os.cpu_count() or 8))
        self.spin_workers.setValue(int(prefs.get("workers", default_workers)))
        set_tooltip(self.spin_workers, MAIN_TOOLTIPS["workers"])
        tb.addWidget(self.spin_workers)

        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().Policy.Expanding, spacer.sizePolicy().Policy.Preferred)
        tb.addWidget(spacer)

        self.btn_theme = QPushButton("Light Theme" if self._dark_theme else "Dark Theme")
        set_tooltip(
            self.btn_theme,
            MAIN_TOOLTIPS["theme_to_light"] if self._dark_theme else MAIN_TOOLTIPS["theme_to_dark"],
        )
        self.btn_theme.clicked.connect(self._toggle_theme)
        tb.addWidget(self.btn_theme)

    def _build_central_layout(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_lay = QVBoxLayout(central)
        main_lay.setContentsMargins(10, 8, 10, 8)
        main_lay.setSpacing(8)

        # Non-blocking external tool notice banner
        self.notice_banner = QFrame()
        self.notice_banner.setObjectName("NoticeBanner")
        set_tooltip(self.notice_banner, MAIN_TOOLTIPS["notice_banner"])
        nb_lay = QHBoxLayout(self.notice_banner)
        nb_lay.setContentsMargins(10, 4, 10, 4)
        self.lbl_notice = QLabel("")
        self.lbl_notice.setWordWrap(True)
        set_tooltip(self.lbl_notice, MAIN_TOOLTIPS["notice_banner"])
        btn_cfg_tools = QPushButton("Configure Tools")
        btn_cfg_tools.setObjectName("ActionBtn")
        btn_cfg_tools.setFixedHeight(26)
        set_tooltip(btn_cfg_tools, MAIN_TOOLTIPS["configure_tools"])
        btn_cfg_tools.clicked.connect(lambda: self.settings_panel.show_tools_tab())
        btn_dismiss = QPushButton("×")
        btn_dismiss.setObjectName("IconBtn")
        btn_dismiss.setFixedSize(26, 26)
        set_tooltip(btn_dismiss, MAIN_TOOLTIPS["dismiss_notice"])
        btn_dismiss.clicked.connect(lambda: self.notice_banner.setVisible(False))
        nb_lay.addWidget(self.lbl_notice, stretch=1)
        nb_lay.addWidget(btn_cfg_tools)
        nb_lay.addWidget(btn_dismiss)
        self.notice_banner.setVisible(False)
        main_lay.addWidget(self.notice_banner)

        # Main Horizontal Splitter: Left = Queue + Telemetry, Right = Settings Panel
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_pane = QWidget()
        left_lay = QVBoxLayout(left_pane)
        left_lay.setContentsMargins(0, 0, 4, 0)
        left_lay.setSpacing(8)

        self.queue_widget = QueueWidget()
        self.queue_widget.paths_dropped.connect(self._enqueue_paths)
        self.queue_widget.inspect_requested.connect(self._open_inspector)
        self.queue_widget.open_input_requested.connect(self._open_input)
        self.queue_widget.open_output_requested.connect(self._open_output)
        self.queue_widget.reveal_requested.connect(self._reveal_in_explorer)
        self.queue_widget.retry_requested.connect(self._retry_job)
        self.queue_widget.remove_requested.connect(self._remove_job)
        self.queue_widget.remove_selected_requested.connect(self._clear_selected)
        self.queue_widget.selection_changed.connect(self._on_queue_selection_changed)
        self.queue_widget.override_preset_changed.connect(self._on_row_override_preset_changed)
        self.queue_widget.assign_preset_requested.connect(self._on_bulk_assign_preset)
        self.queue_widget.edit_override_requested.connect(self._enter_file_override_scope)
        self.queue_widget.reset_override_requested.connect(self._reset_jobs_to_global)
        self.queue_widget.clear_page_overrides_requested.connect(self._clear_jobs_page_overrides)
        left_lay.addWidget(self.queue_widget, stretch=5)

        # Selected-File Override strip
        ov_bar = QHBoxLayout()
        ov_bar.setSpacing(6)
        self.lbl_selected_override = QLabel("File Override: Select a file in the queue")
        self.lbl_selected_override.setObjectName("MutedLabel")
        set_tooltip(self.lbl_selected_override, MAIN_TOOLTIPS["lbl_selected_override"])
        ov_bar.addWidget(self.lbl_selected_override, stretch=1)

        self.btn_edit_override = QPushButton("Edit Override")
        self.btn_edit_override.setObjectName("ActionBtn")
        self.btn_edit_override.setFixedHeight(26)
        self.btn_edit_override.setEnabled(False)
        set_tooltip(self.btn_edit_override, MAIN_TOOLTIPS["btn_edit_override"])
        self.btn_edit_override.clicked.connect(self._toggle_selected_override_edit)
        ov_bar.addWidget(self.btn_edit_override)

        self.btn_reset_override = QPushButton("Reset to Global")
        self.btn_reset_override.setObjectName("ActionBtn")
        self.btn_reset_override.setFixedHeight(26)
        self.btn_reset_override.setEnabled(False)
        set_tooltip(self.btn_reset_override, MAIN_TOOLTIPS["btn_reset_override"])
        self.btn_reset_override.clicked.connect(
            lambda: self._reset_jobs_to_global(self.queue_widget.selected_job_ids())
        )
        ov_bar.addWidget(self.btn_reset_override)

        self.btn_clear_page_ov = QPushButton("Clear Page Overrides")
        self.btn_clear_page_ov.setObjectName("ActionBtn")
        self.btn_clear_page_ov.setFixedHeight(26)
        self.btn_clear_page_ov.setEnabled(False)
        set_tooltip(self.btn_clear_page_ov, MAIN_TOOLTIPS["btn_clear_page_ov"])
        self.btn_clear_page_ov.clicked.connect(
            lambda: self._clear_jobs_page_overrides(self.queue_widget.selected_job_ids())
        )
        ov_bar.addWidget(self.btn_clear_page_ov)
        left_lay.addLayout(ov_bar)

        # Overall batch progress bar
        prog_row = QHBoxLayout()
        self.lbl_overall = QLabel("Ready")
        self.lbl_overall.setObjectName("MutedLabel")
        set_tooltip(self.lbl_overall, MAIN_TOOLTIPS["overall_progress"])
        self.overall_progress = QProgressBar()
        self.overall_progress.setRange(0, 100)
        self.overall_progress.setValue(0)
        set_tooltip(self.overall_progress, MAIN_TOOLTIPS["overall_progress"])
        prog_row.addWidget(self.lbl_overall)
        prog_row.addWidget(self.overall_progress, stretch=1)
        left_lay.addLayout(prog_row)

        # Compact live activity / telemetry log
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(115)
        self.log_box.setPlaceholderText("Live compression telemetry and warnings will appear here...")
        set_tooltip(self.log_box, MAIN_TOOLTIPS["log_box"])
        left_lay.addWidget(self.log_box)

        self.settings_panel = SettingsPanel(self.preset_store)
        self.settings_panel.setMinimumWidth(430)
        self.settings_panel.setMaximumWidth(560)
        self.settings_panel.settings_changed.connect(self._on_settings_panel_changed)
        self.settings_panel.presets_changed.connect(self._on_presets_changed)
        self.settings_panel.tools_changed.connect(self._refresh_tool_banner)
        self.settings_panel.tools_changed.connect(self._on_tools_changed)
        self.settings_panel.scope_requested.connect(self._on_panel_scope_requested)
        self.settings_panel.reset_override_requested.connect(
            lambda: self._reset_jobs_to_global(self.queue_widget.selected_job_ids())
        )
        self.settings_panel.copy_to_global_requested.connect(self._copy_current_override_to_global)
        self.queue_widget.set_presets(self.settings_panel.presets())

        splitter.addWidget(left_pane)
        splitter.addWidget(self.settings_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        main_lay.addWidget(splitter, stretch=1)

    # ------------------------------------------------------------------
    # Queue Management
    # ------------------------------------------------------------------

    def _add_files_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Select PDF Files", "", "PDF Files (*.pdf)")
        if files:
            self._enqueue_paths(files)

    def _add_folder_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Folder Containing PDFs")
        if folder:
            self._enqueue_paths([folder])

    def _enqueue_paths(self, paths: list[str]) -> None:
        recursive = self.settings_panel.recursive_scan_enabled()
        discovered = discover_pdf_files(paths, recursive=recursive)
        existing = {
            os.path.normcase(os.path.abspath(j.input_path)) for j in self.queue_widget.jobs()
        }
        added = 0
        for pdf_path, root_dir in discovered:
            norm = os.path.normcase(os.path.abspath(str(pdf_path)))
            if norm in existing:
                continue
            existing.add(norm)
            size = pdf_path.stat().st_size if pdf_path.exists() else 0
            pages = 0
            try:
                with fitz.open(str(pdf_path)) as doc:
                    if not doc.is_encrypted:
                        pages = len(doc)
            except Exception:
                pages = 0
            job = JobItem(
                input_path=str(pdf_path),
                relative_root=str(root_dir) if root_dir else "",
                page_count=pages,
                original_size=size,
                status=JobStatus.QUEUED,
            )
            self.queue_widget.add_job(job)
            added += 1

        if added:
            self._append_log(f"Added {added} PDF file(s) to queue.")
            self._sync_inspector_jobs()
        elif paths:
            self._append_log("No new PDF files found in the selected path(s).")

    def _retry_job(self, job_id: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job:
            return
        job.status = JobStatus.QUEUED
        job.progress = 0.0
        job.status_detail = "Re-queued"
        job.result = None
        self.queue_widget.update_job(job)

    def _remove_job(self, job_id: str) -> None:
        self.queue_widget.remove_job(job_id)
        if not self.queue_widget.jobs():
            self.overall_progress.setValue(0)
            self.lbl_overall.setText("Ready")
        self._refresh_selected_override_bar()
        self._sync_inspector_jobs()

    def _clear_selected(self, job_ids: list[str] | None = None) -> None:
        ids = list(job_ids) if job_ids is not None else self.queue_widget.selected_job_ids()
        if not ids:
            return
        removed, skipped = self.queue_widget.remove_jobs(ids)
        if removed:
            msg = f"Removed {removed} selected file(s) from queue."
            if skipped:
                msg += f" ({skipped} active file(s) skipped)"
            self._append_log(msg)
        elif skipped:
            self._append_log("Cannot remove actively compressing/analyzing file(s); cancel first.")
        if not self.queue_widget.jobs():
            self.overall_progress.setValue(0)
            self.lbl_overall.setText("Ready")
        self.btn_inspect_sel.setEnabled(bool(self.queue_widget.selected_job_id()))
        self._refresh_selected_override_bar()
        self._sync_inspector_jobs()

    def _clear_done(self) -> None:
        self.queue_widget.clear_completed()
        self._refresh_selected_override_bar()
        self._sync_inspector_jobs()

    def _clear_all(self) -> None:
        if self.runner.is_running:
            QMessageBox.information(self, "Batch Running", "Cancel the active batch before clearing all items.")
            return
        self.queue_widget.clear_all()
        self.overall_progress.setValue(0)
        self.lbl_overall.setText("Ready")
        self._refresh_selected_override_bar()
        self._sync_inspector_jobs()

    # ------------------------------------------------------------------
    # Batch Execution Controls
    # ------------------------------------------------------------------

    def _start_batch(self) -> None:
        if self.runner.is_running:
            return
        pending = [
            j for j in self.queue_widget.jobs() if j.status in (JobStatus.QUEUED, JobStatus.CANCELLED)
        ]
        if not pending:
            QMessageBox.information(
                self,
                "Nothing to Compress",
                "Add PDF files or click Retry on completed/errored rows to compress them again.",
            )
            return

        settings = self._global_settings.clone()
        out_settings = self.settings_panel.collect_output_settings()
        tool_paths = self.settings_panel.collect_tool_paths()
        workers = self.spin_workers.value()

        self._save_preferences()
        self._set_running_ui(True)
        self.overall_progress.setValue(0)
        self.lbl_overall.setText(f"Compressing {len(pending)} file(s) with {workers} worker(s)...")
        self._append_log(
            f"Starting batch ({len(pending)} file(s), preset='{settings.preset_id}', "
            f"target_mode={'ON' if settings.target_size.enabled else 'OFF'})..."
        )

        self.runner.run_batch(
            jobs=pending,
            settings=settings,
            output_settings=out_settings,
            tool_paths=tool_paths,
            max_workers=workers,
            on_status=lambda jid, st, msg: self.sig_job_status.emit(jid, st, msg),
            on_progress=lambda jid, frac, msg: self.sig_job_progress.emit(jid, frac, msg),
            on_telemetry=lambda jid, tel: self.sig_job_telemetry.emit(jid, tel),
            on_finished=lambda jid, res: self.sig_job_finished.emit(jid, res),
            on_batch_done=lambda: self.sig_batch_done.emit(),
        )

    def _toggle_pause(self) -> None:
        if not self.runner.is_running:
            return
        if self.runner.is_paused:
            self.runner.resume()
            self.btn_pause.setText("Pause")
            set_tooltip(self.btn_pause, MAIN_TOOLTIPS["pause_batch"])
            self.lbl_overall.setText("Resumed batch...")
            self._append_log("Batch resumed.")
        else:
            self.runner.pause()
            self.btn_pause.setText("Resume")
            set_tooltip(self.btn_pause, MAIN_TOOLTIPS["resume_batch"])
            self.lbl_overall.setText("Paused (active files will finish, queued files paused)")
            self._append_log("Batch paused.")

    def _cancel_batch(self) -> None:
        if not self.runner.is_running:
            return
        self.runner.cancel_all()
        self.lbl_overall.setText("Cancelling active subprocesses...")
        self._append_log("Cancellation requested — terminating active Ghostscript / jbig2enc processes...")

    def _set_running_ui(self, running: bool) -> None:
        self.btn_start.setEnabled(not running)
        self.btn_pause.setEnabled(running)
        self.btn_pause.setText("Pause")
        set_tooltip(self.btn_pause, MAIN_TOOLTIPS["pause_batch"])
        self.btn_cancel.setEnabled(running)
        self.spin_workers.setEnabled(not running)
        self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()
        if self._inspector_dialog is not None:
            self._inspector_dialog.set_compress_busy(running)

    # ------------------------------------------------------------------
    # Worker Signal Handlers (Main Thread)
    # ------------------------------------------------------------------

    def _on_job_status(self, job_id: str, status: JobStatus, detail: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job:
            return
        job.status = status
        job.status_detail = detail
        self.queue_widget.update_job(job)

    def _on_job_progress(self, job_id: str, frac: float, detail: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job:
            return
        job.progress = max(0.0, min(1.0, frac))
        job.status_detail = detail
        self.queue_widget.update_job(job)
        self._update_overall_progress()

    def _on_job_telemetry(self, job_id: str, tel: PassTelemetry) -> None:
        job = self.queue_widget.get_job(job_id)
        name = Path(job.input_path).name if job else job_id
        self._append_log(f"[{name}] {tel.format_line()}")

    def _on_job_finished(self, job_id: str, res: CompressionResult) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job:
            return
        job.status = res.status
        job.output_path = res.output_path
        job.compressed_size = res.compressed_size
        job.progress = 1.0 if res.status == JobStatus.DONE else 0.0
        job.status_detail = res.message
        job.result = res
        self.queue_widget.update_job(job)
        self._update_overall_progress()

        fname = Path(job.input_path).name
        if res.status == JobStatus.DONE:
            self._append_log(
                f"[{fname}] {res.message} "
                f"({format_bytes(res.original_size)} -> {format_bytes(res.compressed_size)}, "
                f"{res.savings_percent:.1f}% saved in {res.duration_sec:.1f}s)"
            )
            for w in res.warnings:
                self._append_log(f"  Warning [{fname}]: {w}")
        else:
            self._append_log(f"[{fname}] {res.status.value}: {res.message}")

        # Refresh open Inspector with real compressed output when matching job completes
        if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
            self._inspector_dialog.refresh_job_output(job)

        # Offer interactive password prompt if encrypted
        if res.status == JobStatus.ERROR and "Password required" in res.message:
            QTimer.singleShot(50, lambda j=job: self._prompt_password_for_job(j))

    def _on_batch_done(self) -> None:
        self._set_running_ui(False)
        self._update_overall_progress()
        self.lbl_overall.setText("Batch complete")
        self._append_log("Batch finished.")

    def _update_overall_progress(self) -> None:
        jobs = self.queue_widget.jobs()
        if not jobs:
            self.overall_progress.setValue(0)
            return
        total = len(jobs)
        acc = 0.0
        for j in jobs:
            if j.status in (JobStatus.DONE, JobStatus.SKIPPED, JobStatus.ERROR, JobStatus.CANCELLED):
                acc += 1.0
            elif j.status in (JobStatus.COMPRESSING, JobStatus.ANALYZING):
                acc += j.progress
        self.overall_progress.setValue(int(round((acc / total) * 100)))

    # ------------------------------------------------------------------
    # Per-Row Actions & Inspector
    # ------------------------------------------------------------------

    def _on_queue_selection_changed(self, job_id: str) -> None:
        self.btn_inspect_sel.setEnabled(bool(job_id))
        if self._panel_scope == "file":
            ids = self.queue_widget.selected_job_ids()
            if not ids:
                self._switch_panel_to_global()
            else:
                self._load_selected_jobs_into_file_scope(ids)
        else:
            self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()
        if (
            job_id
            and self._inspector_dialog is not None
            and self._inspector_dialog.isVisible()
            and self._inspector_dialog.job.id != job_id
        ):
            job = self.queue_widget.get_job(job_id)
            if job is not None:
                self._inspector_dialog.switch_job(job)

    def _on_presets_changed(self) -> None:
        presets = self.settings_panel.presets()
        if self._panel_scope == "global":
            self._global_selected_preset_id = self.settings_panel.selected_preset_id()
        self.queue_widget.set_presets(presets)
        if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
            self._inspector_dialog.sync_presets_from_main()

    def _on_tools_changed(self) -> None:
        if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
            self._inspector_dialog.sync_settings_from_main(
                self._global_settings.clone(),
                tool_paths=self.settings_panel.collect_tool_paths(),
            )

    def _selected_jobs(self) -> list[JobItem]:
        ids = self.queue_widget.selected_job_ids()
        return [j for i in ids if (j := self.queue_widget.get_job(i)) is not None]

    def _format_file_scope_tab_text(self, jobs: list[JobItem]) -> str:
        if not jobs:
            return "Selected File"
        if len(jobs) == 1:
            name = Path(jobs[0].input_path).name
            if len(name) > 22:
                name = f"{name[:19]}..."
            return f"File: {name}"
        return f"{len(jobs)} Selected Files"

    def _sync_panel_scope_ui(self) -> None:
        jobs = self._selected_jobs()
        tab_text = self._format_file_scope_tab_text(jobs)
        if self._panel_scope == "file" and not jobs:
            self._panel_scope = "global"

        if self._panel_scope == "file":
            has_any_ov = any(j.settings_override is not None for j in jobs)
            if len(jobs) == 1:
                fname = Path(jobs[0].input_path).name
                if jobs[0].settings_override is not None:
                    title = f"Editing Override: {fname}"
                    subtitle = "Global Defaults are preserved — changes apply only to this file."
                else:
                    title = f"File Scope: {fname}"
                    subtitle = "Inheriting Global Defaults — edit any setting below to create a per-file override."
            else:
                title = f"Editing Override: {len(jobs)} Selected Files"
                subtitle = "Global Defaults are preserved — edits apply to all selected files."
            self.settings_panel.set_scope_ui(
                "file",
                file_tab_text=tab_text,
                banner_title=title,
                banner_subtitle=subtitle,
                file_enabled=True,
                has_override=has_any_ov,
                can_reset=not self.runner.is_running,
                can_copy_global=not self.runner.is_running,
            )
        else:
            self.settings_panel.set_scope_ui(
                "global",
                file_tab_text=tab_text,
                file_enabled=bool(jobs),
                has_override=False,
            )

    def _switch_panel_to_global(self) -> None:
        self._panel_scope = "global"
        self._syncing_panel_scope = True
        try:
            self.settings_panel.apply_external_settings(self._global_settings)
        finally:
            self._syncing_panel_scope = False
        self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()

    def _load_selected_jobs_into_file_scope(self, job_ids: list[str]) -> None:
        jobs = [j for i in job_ids if (j := self.queue_widget.get_job(i)) is not None]
        if not jobs:
            self._switch_panel_to_global()
            return
        self._panel_scope = "file"
        primary = jobs[0]
        src = primary.settings_override if primary.settings_override is not None else self._global_settings
        self._syncing_panel_scope = True
        try:
            self.settings_panel.apply_external_settings(src)
        finally:
            self._syncing_panel_scope = False
        self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()

    def _on_panel_scope_requested(self, scope: str) -> None:
        if scope == "global":
            self._switch_panel_to_global()
            return
        ids = self.queue_widget.selected_job_ids()
        if not ids:
            self._sync_panel_scope_ui()
            return
        self._load_selected_jobs_into_file_scope(ids)

    def _enter_file_override_scope(self, job_ids: list[str]) -> None:
        if not job_ids:
            return
        self._load_selected_jobs_into_file_scope(job_ids)

    def _toggle_selected_override_edit(self) -> None:
        if self._panel_scope == "file":
            self._switch_panel_to_global()
        else:
            ids = self.queue_widget.selected_job_ids()
            if ids:
                self._enter_file_override_scope(ids)

    def _copy_current_override_to_global(self) -> None:
        if self._panel_scope != "file":
            return
        self._global_settings = self.settings_panel.collect_settings()
        self._global_selected_preset_id = self.settings_panel.selected_preset_id()
        if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
            self._inspector_dialog.sync_settings_from_main(
                self._global_settings.clone(),
                tool_paths=self.settings_panel.collect_tool_paths(),
            )
        self._append_log(
            f"Copied file override settings into Global Defaults "
            f"(engine={self._global_settings.engine.value}, Q={self._global_settings.images.quality})."
        )

    def _refresh_selected_override_bar(self) -> None:
        jobs = self._selected_jobs()
        if not jobs:
            if self._panel_scope == "file":
                self._switch_panel_to_global()
                return
            self.lbl_selected_override.setText("File Override: Select a file in the queue")
            self.btn_clear_selected.setEnabled(False)
            self.btn_edit_override.setEnabled(False)
            self.btn_edit_override.setText("Edit Override")
            self.btn_reset_override.setEnabled(False)
            self.btn_clear_page_ov.setEnabled(False)
            self._sync_panel_scope_ui()
            return

        has_any_removable = any(
            j.status not in (JobStatus.COMPRESSING, JobStatus.ANALYZING) for j in jobs
        )
        has_any_file_ov = any(j.settings_override is not None for j in jobs)
        has_any_page_ov = any(bool(j.page_overrides) for j in jobs)
        self.btn_clear_selected.setEnabled(has_any_removable)
        self.btn_edit_override.setEnabled(not self.runner.is_running)
        self.btn_edit_override.setText(
            "Back to Global" if self._panel_scope == "file" else "Edit Override"
        )
        self.btn_reset_override.setEnabled(has_any_file_ov and not self.runner.is_running)
        self.btn_clear_page_ov.setEnabled(has_any_page_ov and not self.runner.is_running)

        if len(jobs) == 1:
            j = jobs[0]
            ov_name = j.override_label or "Custom Override" if j.settings_override is not None else "Global"
            pg_txt = f" • {len(j.page_overrides)} page override(s)" if j.page_overrides else ""
            self.lbl_selected_override.setText(f"Selected: {ov_name}{pg_txt}")
        else:
            ov_cnt = sum(1 for j in jobs if j.settings_override is not None)
            pg_cnt = sum(len(j.page_overrides) for j in jobs)
            extra = f" • {ov_cnt} file override(s)" if ov_cnt else " • all Global"
            if pg_cnt:
                extra += f" • {pg_cnt} page override(s)"
            self.lbl_selected_override.setText(f"{len(jobs)} files selected{extra}")

    def _on_row_override_preset_changed(self, job_id: str, preset_id: str) -> None:
        self._on_bulk_assign_preset([job_id], preset_id)

    def _on_bulk_assign_preset(self, job_ids: list[str], preset_id: str) -> None:
        if not job_ids:
            return
        preset_obj = None
        if preset_id != "__global__":
            for p in self.settings_panel.presets():
                if p.id == preset_id:
                    preset_obj = p
                    break
        updated = 0
        for jid in job_ids:
            job = self.queue_widget.get_job(jid)
            if job is None:
                continue
            if preset_id == "__global__" or preset_obj is None:
                job.settings_override = None
                job.override_label = ""
            else:
                job.settings_override = preset_obj.settings.clone()
                job.override_label = preset_obj.name
            self.queue_widget.update_job(job)
            if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
                self._inspector_dialog.sync_job_override_from_main(job)
            updated += 1
        if updated:
            lbl = preset_obj.name if preset_obj is not None else "Global (Default)"
            self._append_log(f"Assigned profile override '{lbl}' to {updated} file(s).")
        if self._panel_scope == "file":
            sel_ids = self.queue_widget.selected_job_ids()
            if sel_ids and sel_ids[0] in job_ids:
                self._load_selected_jobs_into_file_scope(sel_ids)
                return
        self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()

    def _reset_jobs_to_global(self, job_ids: list[str]) -> None:
        self._on_bulk_assign_preset(job_ids, "__global__")

    def _clear_jobs_page_overrides(self, job_ids: list[str]) -> None:
        cleared = 0
        for jid in job_ids:
            job = self.queue_widget.get_job(jid)
            if job is None or not job.page_overrides:
                continue
            job.page_overrides = {}
            self.queue_widget.update_job(job)
            if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
                self._inspector_dialog.sync_job_override_from_main(job)
            cleared += 1
        if cleared:
            self._append_log(f"Cleared per-page overrides on {cleared} file(s).")
        self._refresh_selected_override_bar()

    def _on_inspector_file_override_updated(
        self, job_id: str, settings_override, override_label: str
    ) -> None:
        job = self.queue_widget.get_job(job_id)
        if job is None:
            return
        job.settings_override = settings_override.clone() if settings_override is not None else None
        job.override_label = override_label
        self.queue_widget.update_job(job)
        if self._panel_scope == "file" and self.queue_widget.selected_job_id() == job_id:
            self._syncing_panel_scope = True
            try:
                target = job.settings_override if job.settings_override is not None else self._global_settings
                self.settings_panel.apply_external_settings(target)
            finally:
                self._syncing_panel_scope = False
        self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()

    def _sync_inspector_jobs(self) -> None:
        if self._inspector_dialog is not None:
            self._inspector_dialog.set_jobs(self.queue_widget.jobs())

    def _on_settings_panel_changed(self) -> None:
        if self._syncing_inspector_settings or self._syncing_panel_scope:
            return
        snap = self.settings_panel.collect_settings()
        if self._panel_scope == "global":
            self._global_settings = snap.clone()
            self._global_selected_preset_id = self.settings_panel.selected_preset_id()
            if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
                self._inspector_dialog.sync_settings_from_main(
                    self._global_settings.clone(),
                    tool_paths=self.settings_panel.collect_tool_paths(),
                )
            return

        # File override scope: apply directly to selected job(s) without touching Global Defaults
        jobs = self._selected_jobs()
        if not jobs:
            self._switch_panel_to_global()
            return
        cur_preset = self.settings_panel.current_preset()
        label = "Custom"
        if cur_preset is not None and cur_preset.settings.to_dict() == snap.to_dict():
            label = cur_preset.name
        for job in jobs:
            job.settings_override = snap.clone()
            job.override_label = label
            self.queue_widget.update_job(job)
            if self._inspector_dialog is not None and self._inspector_dialog.isVisible():
                self._inspector_dialog.sync_job_override_from_main(job)
        self._sync_panel_scope_ui()
        self._refresh_selected_override_bar()

    def _on_inspector_settings_edited(self, settings) -> None:
        self._global_settings = settings.clone()
        if settings.preset_id:
            self._global_selected_preset_id = settings.preset_id
        if self._panel_scope != "global":
            return
        self._syncing_inspector_settings = True
        try:
            self.settings_panel.apply_external_settings(self._global_settings)
            self._global_selected_preset_id = self.settings_panel.selected_preset_id()
        finally:
            self._syncing_inspector_settings = False

    def _on_inspector_preset_selected(self, preset_id: str) -> None:
        if self._panel_scope == "global":
            self._syncing_inspector_settings = True
            try:
                self.settings_panel.select_preset_by_id(preset_id)
                self._global_settings = self.settings_panel.collect_settings()
                self._global_selected_preset_id = self.settings_panel.selected_preset_id()
            finally:
                self._syncing_inspector_settings = False
        else:
            for p in self.settings_panel.presets():
                if p.id == preset_id:
                    self._global_settings = p.settings.clone()
                    self._global_selected_preset_id = p.id
                    break

    def _on_inspector_presets_changed(self) -> None:
        self.settings_panel.sync_presets_from_store()
        if self._panel_scope == "global":
            self._global_selected_preset_id = self.settings_panel.selected_preset_id()
        self.queue_widget.set_presets(self.settings_panel.presets())

    def _on_inspector_open_pdf(self, file_path: str) -> None:
        self._enqueue_paths([file_path])
        target_norm = os.path.normcase(os.path.abspath(file_path))
        for j in self.queue_widget.jobs():
            if os.path.normcase(os.path.abspath(j.input_path)) == target_norm:
                if self._inspector_dialog is not None:
                    self._inspector_dialog.set_jobs(self.queue_widget.jobs(), active_job_id=j.id)
                break

    def _compress_single_job_from_inspector(self, job_id: str) -> None:
        if self.runner.is_running:
            QMessageBox.information(self, "Batch Running", "Wait for or cancel the active batch first.")
            return
        job = self.queue_widget.get_job(job_id)
        if job is None:
            return
        job.status = JobStatus.QUEUED
        job.progress = 0.0
        job.status_detail = "Queued from Inspector"
        job.result = None
        self.queue_widget.update_job(job)

        settings = self._global_settings.clone()
        out_settings = self.settings_panel.collect_output_settings()
        tool_paths = self.settings_panel.collect_tool_paths()
        self._save_preferences()
        self._set_running_ui(True)
        self.overall_progress.setValue(0)
        self.lbl_overall.setText(f"Compressing {Path(job.input_path).name}...")
        eff_preset = job.settings_override.preset_id if job.settings_override is not None else settings.preset_id
        self._append_log(
            f"Compressing single file from Inspector: {Path(job.input_path).name} "
            f"(preset='{eff_preset}')..."
        )
        self.runner.run_batch(
            jobs=[job],
            settings=settings,
            output_settings=out_settings,
            tool_paths=tool_paths,
            max_workers=1,
            on_status=lambda jid, st, msg: self.sig_job_status.emit(jid, st, msg),
            on_progress=lambda jid, frac, msg: self.sig_job_progress.emit(jid, frac, msg),
            on_telemetry=lambda jid, tel: self.sig_job_telemetry.emit(jid, tel),
            on_finished=lambda jid, res: self.sig_job_finished.emit(jid, res),
            on_batch_done=lambda: self.sig_batch_done.emit(),
        )

    def _on_inspector_closed(self) -> None:
        self._inspector_dialog = None

    def _inspect_selected(self) -> None:
        jid = self.queue_widget.selected_job_id()
        if jid:
            self._open_inspector(jid)

    def _open_inspector(self, job_id: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job:
            return
        if self._inspector_dialog is not None:
            self._inspector_dialog.set_jobs(self.queue_widget.jobs())
            self._inspector_dialog.switch_job(job)
            self._inspector_dialog.sync_settings_from_main(
                self._global_settings.clone(),
                tool_paths=self.settings_panel.collect_tool_paths(),
            )
            self._inspector_dialog.set_compress_busy(self.runner.is_running)
            self._inspector_dialog.show()
            self._inspector_dialog.raise_()
            self._inspector_dialog.activateWindow()
            return

        dlg = InspectorDialog(
            job=job,
            settings=self._global_settings.clone(),
            tool_paths=self.settings_panel.collect_tool_paths(),
            parent=self,
            jobs=self.queue_widget.jobs(),
            preset_store=self.preset_store,
        )
        dlg.setWindowFlag(Qt.WindowType.Window, True)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.overrides_updated.connect(self._on_overrides_updated)
        dlg.file_override_updated.connect(self._on_inspector_file_override_updated)
        dlg.settings_edited.connect(self._on_inspector_settings_edited)
        dlg.preset_selected.connect(self._on_inspector_preset_selected)
        dlg.presets_changed.connect(self._on_inspector_presets_changed)
        dlg.open_pdf_requested.connect(self._on_inspector_open_pdf)
        dlg.compress_job_requested.connect(self._compress_single_job_from_inspector)
        dlg.destroyed.connect(self._on_inspector_closed)
        dlg.set_compress_busy(self.runner.is_running)
        self._inspector_dialog = dlg
        dlg.show()

    def _on_overrides_updated(self, job_id: str, overrides: dict) -> None:
        job = self.queue_widget.get_job(job_id)
        if job:
            job.page_overrides = dict(overrides)
            self.queue_widget.update_job(job)
            self._refresh_selected_override_bar()
            self._append_log(
                f"Updated per-page overrides for {Path(job.input_path).name}: {len(overrides)} override(s)."
            )

    def _open_input(self, job_id: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job or not job.input_path or not Path(job.input_path).exists():
            return
        if os.name == "nt":
            os.startfile(job.input_path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", job.input_path])

    def _open_output(self, job_id: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job or not job.output_path or not Path(job.output_path).exists():
            return
        if os.name == "nt":
            os.startfile(job.output_path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", job.output_path])

    def _reveal_in_explorer(self, job_id: str) -> None:
        job = self.queue_widget.get_job(job_id)
        if not job:
            return
        target = job.output_path if (job.output_path and Path(job.output_path).exists()) else job.input_path
        if not Path(target).exists():
            return
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
        else:
            subprocess.Popen(["xdg-open", str(Path(target).parent)])

    def _prompt_password_for_job(self, job: JobItem) -> None:
        pwd, ok = QInputDialog.getText(
            self,
            "Encrypted PDF Password",
            f"Enter password for '{Path(job.input_path).name}' (Cancel to keep skipped/error):",
            QLineEdit.EchoMode.Password,
        )
        if ok and pwd:
            job.password = pwd
            job.status = JobStatus.QUEUED
            job.status_detail = "Password set — ready to retry"
            self.queue_widget.update_job(job)
            self._append_log(f"Password stored for {Path(job.input_path).name}; click Compress Queue to retry.")

    # ------------------------------------------------------------------
    # Theme, Tool Banner & Lifecycle
    # ------------------------------------------------------------------

    def _toggle_theme(self) -> None:
        self._dark_theme = not self._dark_theme
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, dark=self._dark_theme)
        self.btn_theme.setText("Light Theme" if self._dark_theme else "Dark Theme")
        set_tooltip(
            self.btn_theme,
            MAIN_TOOLTIPS["theme_to_light"] if self._dark_theme else MAIN_TOOLTIPS["theme_to_dark"],
        )
        self._save_preferences()

    def _refresh_tool_banner(self) -> None:
        info = detect_all_tools(self.settings_panel.collect_tool_paths())
        missing: list[str] = []
        if not info["jbig2enc"].available:
            missing.append(
                "jbig2enc not found — 1-bit scans automatically use lossless CCITT Group 4 (/CCITTFaxDecode); "
                "point to jbig2.exe in Output & Tools to enable JBIG2 symbol dictionaries."
            )
        if not info["ghostscript"].available:
            missing.append(
                "Ghostscript not found — standard presets use the pure-Python pikepdf/Pillow fallback."
            )
        if missing:
            self.lbl_notice.setText("  |  ".join(missing))
            self.notice_banner.setVisible(True)
        else:
            self.notice_banner.setVisible(False)

    def _append_log(self, msg: str) -> None:
        self.log_box.appendPlainText(msg)

    def _save_preferences(self) -> None:
        tp = self.settings_panel.collect_tool_paths()
        if self._panel_scope == "global":
            self._global_settings = self.settings_panel.collect_settings()
            self._global_selected_preset_id = self.settings_panel.selected_preset_id()
        self.preset_store.save_preferences(
            {
                "dark_theme": self._dark_theme,
                "workers": self.spin_workers.value(),
                "ghostscript_path": tp.ghostscript_path,
                "jbig2enc_path": tp.jbig2enc_path,
            }
        )
        self.preset_store.save_last_session_settings(
            self._global_settings, self._global_selected_preset_id
        )

    def closeEvent(self, event) -> None:
        self._save_preferences()
        if self._inspector_dialog is not None:
            try:
                self._inspector_dialog.close()
            except Exception:
                pass
        if self.runner.is_running:
            self.runner.cancel_all()
        super().closeEvent(event)


def launch_gui() -> int:
    """Create the HiDPI PySide6 application and run the desktop GUI event loop."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PDFCompressor.DesktopApp")
        except Exception:
            pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication.instance() or QApplication(sys.argv)
    assert isinstance(app, QApplication)
    app.setApplicationName("PDF Compressor")
    app.setOrganizationName("PDFCompressor")
    app_icon = _resolve_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    prefs = PresetStore().load_preferences()
    apply_theme(app, dark=bool(prefs.get("dark_theme", True)))

    win = MainWindow()
    win.show()
    return app.exec()
