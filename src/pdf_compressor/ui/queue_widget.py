"""Drag-and-drop batch queue table with per-row actions and live progress."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_compressor.core.models import JobItem, JobStatus, Preset, build_builtin_presets, format_bytes
from pdf_compressor.ui.settings_panel import _make_combo_compact, format_preset_dropdown_label
from pdf_compressor.ui.tooltips import (
    QUEUE_HEADER_TOOLTIPS,
    QUEUE_TOOLTIPS,
    TOOLTIP_PERSIST_MS,
    build_job_comp_tooltip,
    build_job_name_tooltip,
    build_job_orig_tooltip,
    build_job_override_tooltip,
    build_job_pages_tooltip,
    build_job_savings_tooltip,
    build_job_status_tooltip,
    build_preset_tooltip,
    format_tooltip,
    set_tooltip,
)

STATUS_COLORS: dict[JobStatus, str] = {
    JobStatus.QUEUED: "#94A3B8",
    JobStatus.ANALYZING: "#38BDF8",
    JobStatus.COMPRESSING: "#60A5FA",
    JobStatus.DONE: "#22C55E",
    JobStatus.SKIPPED: "#F59E0B",
    JobStatus.ERROR: "#EF4444",
    JobStatus.CANCELLED: "#F97316",
}


class QueueWidget(QWidget):
    """Queue table widget supporting PDF/folder drag-and-drop and per-row action buttons."""

    paths_dropped = Signal(list)  # list[str]
    inspect_requested = Signal(str)  # job_id
    open_input_requested = Signal(str)  # job_id
    open_output_requested = Signal(str)  # job_id
    reveal_requested = Signal(str)  # job_id
    retry_requested = Signal(str)  # job_id
    remove_requested = Signal(str)  # job_id
    remove_selected_requested = Signal(list)  # list[job_id]
    selection_changed = Signal(str)  # primary selected job_id or ""
    override_preset_changed = Signal(str, str)  # (job_id, preset_id | "__global__")
    edit_override_requested = Signal(list)  # list[job_id]
    reset_override_requested = Signal(list)  # list[job_id]
    clear_page_overrides_requested = Signal(list)  # list[job_id]
    assign_preset_requested = Signal(list, str)  # (list[job_id], preset_id | "__global__")

    COL_NAME = 0
    COL_PAGES = 1
    COL_OVERRIDE = 2
    COL_ORIG = 3
    COL_COMP = 4
    COL_SAVINGS = 5
    COL_STATUS = 6
    COL_ACTIONS = 7

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._jobs: list[JobItem] = []
        self._row_by_id: dict[str, int] = {}
        self._presets: list[Preset] = build_builtin_presets()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Drop hint bar
        self.drop_hint = QLabel(
            "Drag & drop PDF files or folders here — or use Add Files / Add Folder above."
        )
        self.drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drop_hint.setObjectName("MutedLabel")
        self.drop_hint.setStyleSheet(
            "border: 1.5px dashed #475569; border-radius: 6px; padding: 10px; font-weight: 500;"
        )
        set_tooltip(self.drop_hint, QUEUE_TOOLTIPS["drop_hint"])
        layout.addWidget(self.drop_hint)

        # Queue table
        self.table = QTableWidget(0, 8, self)
        self.table.setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.table.viewport().setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.table.horizontalHeader().setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.table.setHorizontalHeaderLabels(
            ["Filename", "Pages", "Override", "Original", "Compressed", "Savings", "Status", "Actions"]
        )
        for col, tip in QUEUE_HEADER_TOOLTIPS.items():
            hdr_item = self.table.horizontalHeaderItem(col)
            if hdr_item is not None:
                hdr_item.setToolTip(tip)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self.COL_ACTIONS, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(44)
        self.table.setColumnWidth(self.COL_NAME, 240)
        self.table.setColumnWidth(self.COL_PAGES, 64)
        self.table.setColumnWidth(self.COL_OVERRIDE, 148)
        self.table.setColumnWidth(self.COL_ORIG, 82)
        self.table.setColumnWidth(self.COL_COMP, 90)
        self.table.setColumnWidth(self.COL_SAVINGS, 105)
        self.table.setColumnWidth(self.COL_STATUS, 110)

        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self._del_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table)
        self._del_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._del_shortcut.activated.connect(self._on_delete_key)
        layout.addWidget(self.table, stretch=1)

        # Summary strip
        summary_bar = QHBoxLayout()
        self.summary_label = QLabel("0 files queued")
        self.summary_label.setObjectName("MutedLabel")
        set_tooltip(self.summary_label, QUEUE_TOOLTIPS["summary_label"])
        summary_bar.addWidget(self.summary_label)
        summary_bar.addStretch()
        layout.addLayout(summary_bar)

    # ------------------------------------------------------------------
    # Drag & Drop
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        local_paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        if local_paths:
            self.paths_dropped.emit(local_paths)
            event.acceptProposedAction()

    # ------------------------------------------------------------------
    # Queue operations
    # ------------------------------------------------------------------

    def jobs(self) -> list[JobItem]:
        return list(self._jobs)

    def get_job(self, job_id: str) -> JobItem | None:
        row = self._row_by_id.get(job_id)
        if row is not None and 0 <= row < len(self._jobs):
            return self._jobs[row]
        return None

    def set_presets(self, presets: list[Preset]) -> None:
        """Update preset options shown in every row's inline Override dropdown."""
        self._presets = list(presets)
        for row, job in enumerate(self._jobs):
            self._set_override_widget(row, job)

    def selected_job_ids(self) -> list[str]:
        rows = sorted(idx.row() for idx in self.table.selectionModel().selectedRows())
        return [self._jobs[r].id for r in rows if 0 <= r < len(self._jobs)]

    def selected_job_id(self) -> str:
        ids = self.selected_job_ids()
        return ids[0] if ids else ""

    def add_job(self, job: JobItem) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._jobs.append(job)
        self._row_by_id[job.id] = row
        self._populate_row(row, job)
        self.drop_hint.setVisible(False)
        self._update_summary()

    def update_job(self, job: JobItem) -> None:
        row = self._row_by_id.get(job.id)
        if row is None:
            return
        self._jobs[row] = job
        self._populate_row(row, job)
        self._update_summary()

    def remove_job(self, job_id: str) -> None:
        row = self._row_by_id.get(job_id)
        if row is None:
            return
        self.table.removeRow(row)
        self._jobs.pop(row)
        self._rebuild_index()
        self.drop_hint.setVisible(len(self._jobs) == 0)
        self._update_summary()

    def remove_jobs(self, job_ids: list[str]) -> tuple[int, int]:
        """Remove multiple queued jobs, skipping actively running ones. Returns (removed, skipped_active)."""
        target = set(job_ids)
        if not target:
            return 0, 0
        removed = 0
        skipped_active = 0
        keep: list[JobItem] = []
        for idx in range(len(self._jobs) - 1, -1, -1):
            job = self._jobs[idx]
            if job.id in target:
                if job.status in (JobStatus.COMPRESSING, JobStatus.ANALYZING):
                    skipped_active += 1
                    keep.append(job)
                else:
                    self.table.removeRow(idx)
                    removed += 1
            else:
                keep.append(job)
        if removed:
            self._jobs = list(reversed(keep))
            self._rebuild_index()
            self.drop_hint.setVisible(len(self._jobs) == 0)
            self._update_summary()
        return removed, skipped_active

    def clear_completed(self) -> None:
        keep: list[JobItem] = []
        for idx in range(len(self._jobs) - 1, -1, -1):
            if self._jobs[idx].status in (JobStatus.DONE, JobStatus.SKIPPED):
                self.table.removeRow(idx)
            else:
                keep.append(self._jobs[idx])
        self._jobs = list(reversed(keep))
        self._rebuild_index()
        self.drop_hint.setVisible(len(self._jobs) == 0)
        self._update_summary()

    def clear_all(self) -> None:
        self.table.setRowCount(0)
        self._jobs.clear()
        self._row_by_id.clear()
        self.drop_hint.setVisible(True)
        self._update_summary()

    def _rebuild_index(self) -> None:
        self._row_by_id = {j.id: i for i, j in enumerate(self._jobs)}

    def _populate_row(self, row: int, job: JobItem) -> None:
        p = Path(job.input_path)
        name_item = QTableWidgetItem(p.name)
        name_item.setToolTip(build_job_name_tooltip(job))
        self.table.setItem(row, self.COL_NAME, name_item)

        pages_txt = str(job.page_count) if job.page_count > 0 else "—"
        if job.page_overrides:
            pages_txt = f"{pages_txt} ({len(job.page_overrides)}ov)"
        pages_item = QTableWidgetItem(pages_txt)
        pages_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        pages_item.setToolTip(build_job_pages_tooltip(job))
        self.table.setItem(row, self.COL_PAGES, pages_item)

        self._set_override_widget(row, job)

        orig_item = QTableWidgetItem(format_bytes(job.original_size) if job.original_size > 0 else "—")
        orig_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        orig_item.setToolTip(build_job_orig_tooltip(job))
        self.table.setItem(row, self.COL_ORIG, orig_item)

        if job.compressed_size > 0 and job.status in (JobStatus.DONE, JobStatus.SKIPPED):
            comp_txt = format_bytes(job.compressed_size)
            saved = job.original_size - job.compressed_size
            pct = (saved / job.original_size * 100.0) if job.original_size > 0 else 0.0
            if saved >= 0:
                sav_txt = f"-{format_bytes(saved)} ({pct:.1f}%)"
            else:
                sav_txt = f"+{format_bytes(-saved)} ({pct:.1f}%)"
        else:
            comp_txt = "—"
            sav_txt = "—"

        comp_item = QTableWidgetItem(comp_txt)
        comp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        comp_item.setToolTip(build_job_comp_tooltip(job))
        self.table.setItem(row, self.COL_COMP, comp_item)

        sav_item = QTableWidgetItem(sav_txt)
        sav_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if job.status == JobStatus.DONE and job.original_size > job.compressed_size > 0:
            sav_item.setForeground(QColor("#22C55E"))
        sav_item.setToolTip(build_job_savings_tooltip(job))
        self.table.setItem(row, self.COL_SAVINGS, sav_item)

        status_tip = build_job_status_tooltip(job)
        # Status / inline progress cell
        if job.status in (JobStatus.COMPRESSING, JobStatus.ANALYZING):
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(round(job.progress * 100)))
            bar.setFormat(f"{job.status.value} {int(round(job.progress * 100))}%")
            set_tooltip(bar, status_tip)
            bar.setFixedHeight(22)
            wrap = QWidget()
            set_tooltip(wrap, status_tip)
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(4, 4, 4, 4)
            wl.addWidget(bar)
            self.table.setCellWidget(row, self.COL_STATUS, wrap)
        else:
            self.table.removeCellWidget(row, self.COL_STATUS)
            st_text = job.status.value
            if job.result and job.result.kept_original:
                st_text = "Done (Kept Orig)"
            st_item = QTableWidgetItem(st_text)
            st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            st_item.setForeground(QColor(STATUS_COLORS.get(job.status, "#94A3B8")))
            st_item.setToolTip(status_tip)
            self.table.setItem(row, self.COL_STATUS, st_item)

        # Actions widget
        self._set_action_buttons(row, job)

    def _set_override_widget(self, row: int, job: JobItem) -> None:
        ov_tip = build_job_override_tooltip(job)
        backing_item = QTableWidgetItem("")
        backing_item.setToolTip(ov_tip)
        self.table.setItem(row, self.COL_OVERRIDE, backing_item)

        combo = QComboBox()
        combo.setFixedHeight(26)
        combo.addItem("Global (Default)", "__global__")
        combo.setItemData(
            0,
            format_tooltip(
                "Global (Default)",
                "Inherit whatever settings are currently active in the right-hand Settings Panel.",
            ),
            Qt.ItemDataRole.ToolTipRole,
        )

        selected_idx = 0
        has_custom_pinned = False
        if job.settings_override is not None:
            matched_preset_id = (
                job.settings_override.preset_id
                if job.override_label and job.override_label != "Custom"
                else ""
            )
            if not matched_preset_id or not any(p.id == matched_preset_id for p in self._presets):
                has_custom_pinned = True
                lbl = f"Custom ({job.override_label})" if (job.override_label and job.override_label != "Custom") else "Custom Override"
                combo.addItem(lbl, "__custom__")
                combo.setItemData(1, ov_tip, Qt.ItemDataRole.ToolTipRole)
                selected_idx = 1

        any_builtins = any(p.builtin for p in self._presets)
        for p in self._presets:
            idx = combo.count()
            label = format_preset_dropdown_label(p, any_builtins_visible=any_builtins)
            combo.addItem(label, p.id)
            combo.setItemData(idx, build_preset_tooltip(p), Qt.ItemDataRole.ToolTipRole)
            if (
                not has_custom_pinned
                and job.settings_override is not None
                and job.settings_override.preset_id == p.id
            ):
                selected_idx = idx

        _make_combo_compact(combo, min_chars=8)
        combo.setCurrentIndex(selected_idx)
        set_tooltip(combo, ov_tip)
        combo.setEnabled(job.status not in (JobStatus.COMPRESSING, JobStatus.ANALYZING))

        jid = job.id
        combo.currentIndexChanged.connect(
            lambda _idx, i=jid, cb=combo: self._on_row_override_changed(i, cb)
        )

        wrap = QWidget()
        wrap.setStyleSheet("background: transparent;")
        set_tooltip(wrap, ov_tip)
        wl = QHBoxLayout(wrap)
        wl.setContentsMargins(4, 4, 4, 4)
        wl.addWidget(combo)
        self.table.setCellWidget(row, self.COL_OVERRIDE, wrap)

    def _on_row_override_changed(self, job_id: str, combo: QComboBox) -> None:
        data = str(combo.currentData() or "__global__")
        if data == "__custom__":
            return
        self.override_preset_changed.emit(job_id, data)

    def _build_context_menu(self, jobs: list[JobItem]) -> QMenu:
        ids = [j.id for j in jobs]
        is_single = len(jobs) == 1
        single_job = jobs[0] if is_single else None
        has_input = bool(single_job and single_job.input_path and Path(single_job.input_path).exists())
        has_output = bool(single_job and single_job.output_path and Path(single_job.output_path).exists())
        editable_jobs = [
            j for j in jobs if j.status not in (JobStatus.COMPRESSING, JobStatus.ANALYZING)
        ]
        has_editable = bool(editable_jobs)
        has_file_override = any(j.settings_override is not None for j in editable_jobs)
        has_page_override = any(bool(j.page_overrides) for j in editable_jobs)

        menu = QMenu(self)
        menu.setToolTipsVisible(True)

        act_inspect = menu.addAction("Inspect / Compare...")
        act_inspect.setEnabled(is_single)
        if is_single and single_job is not None:
            act_inspect.triggered.connect(lambda _=False, jid=single_job.id: self.inspect_requested.emit(jid))
        else:
            act_inspect.setToolTip("Select a single PDF to inspect.")

        act_open_file = menu.addAction("Open File")
        act_open_file.setEnabled(is_single and has_input)
        if is_single and single_job is not None:
            act_open_file.triggered.connect(lambda _=False, jid=single_job.id: self.open_input_requested.emit(jid))
        if not is_single:
            act_open_file.setToolTip("Select a single PDF to open.")
        elif not has_input:
            act_open_file.setToolTip("Original PDF file was not found on disk.")

        act_open_comp = menu.addAction("Open Compressed File")
        act_open_comp.setEnabled(is_single and has_output)
        if is_single and single_job is not None:
            act_open_comp.triggered.connect(lambda _=False, jid=single_job.id: self.open_output_requested.emit(jid))
        if not is_single:
            act_open_comp.setToolTip("Select a single PDF to open.")
        elif not has_output:
            act_open_comp.setToolTip("No compressed output file exists yet.")

        act_open_folder = menu.addAction("Open Folder")
        act_open_folder.setEnabled(is_single and (has_output or has_input))
        if is_single and single_job is not None:
            act_open_folder.triggered.connect(lambda _=False, jid=single_job.id: self.reveal_requested.emit(jid))
        if not is_single:
            act_open_folder.setToolTip("Select a single PDF to open its folder.")
        elif not (has_output or has_input):
            act_open_folder.setToolTip("File not found on disk.")

        menu.addSeparator()

        sub = menu.addMenu("Assign Profile Override")
        sub.menuAction().setEnabled(has_editable)
        if not has_editable:
            sub.menuAction().setToolTip("Cannot change overrides while selected file(s) are compressing.")
        act_global = sub.addAction("Global (Default)")
        act_global.triggered.connect(lambda: self.assign_preset_requested.emit(ids, "__global__"))
        if self._presets:
            sub.addSeparator()
            any_builtins = any(p.builtin for p in self._presets)
            for p in self._presets:
                label = format_preset_dropdown_label(p, any_builtins_visible=any_builtins)
                act = sub.addAction(label)
                act.triggered.connect(lambda _=False, pid=p.id: self.assign_preset_requested.emit(ids, pid))

        act_edit_ov = menu.addAction("Edit Custom Settings in Panel")
        act_edit_ov.setEnabled(has_editable)
        act_edit_ov.triggered.connect(lambda: self.edit_override_requested.emit(ids))
        if not has_editable:
            act_edit_ov.setToolTip("Cannot edit overrides while selected file(s) are compressing.")

        act_reset = menu.addAction("Reset Selected File Override(s) to Global")
        act_reset.setEnabled(has_file_override)
        act_reset.triggered.connect(lambda: self.reset_override_requested.emit(ids))
        if not has_editable:
            act_reset.setToolTip("Cannot reset overrides while selected file(s) are compressing.")
        elif not has_file_override:
            act_reset.setToolTip("Selected file(s) already use Global settings.")

        act_clear_pg = menu.addAction("Clear Per-Page Overrides")
        act_clear_pg.setEnabled(has_page_override)
        act_clear_pg.triggered.connect(lambda: self.clear_page_overrides_requested.emit(ids))
        if not has_editable:
            act_clear_pg.setToolTip("Cannot clear page overrides while selected file(s) are compressing.")
        elif not has_page_override:
            act_clear_pg.setToolTip("No per-page overrides are set on selected file(s).")

        menu.addSeparator()
        clear_label = "Clear Selected File" if is_single else f"Clear Selected Files ({len(jobs)})"
        act_clear_sel = menu.addAction(clear_label)
        act_clear_sel.setEnabled(has_editable)
        act_clear_sel.triggered.connect(lambda: self.remove_selected_requested.emit(list(ids)))
        if not has_editable:
            act_clear_sel.setToolTip("Cannot remove actively compressing or analyzing files.")
        return menu

    def _on_context_menu(self, pos: QPoint) -> None:
        idx = self.table.indexAt(pos)
        if idx.isValid() and not self.table.selectionModel().isRowSelected(idx.row()):
            self.table.selectRow(idx.row())
        ids = self.selected_job_ids()
        if not ids:
            return
        jobs = [self.get_job(i) for i in ids]
        jobs = [j for j in jobs if j is not None]
        if not jobs:
            return
        menu = self._build_context_menu(jobs)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_delete_key(self) -> None:
        ids = self.selected_job_ids()
        if ids:
            self.remove_selected_requested.emit(ids)

    def _set_action_buttons(self, row: int, job: JobItem) -> None:
        container = QWidget()
        container.setStyleSheet("background: transparent;")
        hl = QHBoxLayout(container)
        hl.setContentsMargins(6, 4, 6, 4)
        hl.setSpacing(5)

        jid = job.id
        has_output = bool(job.output_path and Path(job.output_path).exists())

        btn_inspect = QPushButton("Inspect")
        btn_inspect.setObjectName("ActionBtn")
        set_tooltip(btn_inspect, QUEUE_TOOLTIPS["row_inspect"])
        btn_inspect.setFixedHeight(26)
        btn_inspect.clicked.connect(lambda _=False, i=jid: self.inspect_requested.emit(i))
        hl.addWidget(btn_inspect)

        btn_open = QPushButton("Open")
        btn_open.setObjectName("ActionBtn")
        set_tooltip(btn_open, QUEUE_TOOLTIPS["row_open"])
        btn_open.setFixedHeight(26)
        btn_open.setEnabled(has_output)
        btn_open.clicked.connect(lambda _=False, i=jid: self.open_output_requested.emit(i))
        hl.addWidget(btn_open)

        btn_reveal = QPushButton("Folder")
        btn_reveal.setObjectName("ActionBtn")
        set_tooltip(btn_reveal, QUEUE_TOOLTIPS["row_reveal"])
        btn_reveal.setFixedHeight(26)
        btn_reveal.clicked.connect(lambda _=False, i=jid: self.reveal_requested.emit(i))
        hl.addWidget(btn_reveal)

        btn_retry = QPushButton("Retry")
        btn_retry.setObjectName("ActionBtn")
        set_tooltip(btn_retry, QUEUE_TOOLTIPS["row_retry"])
        btn_retry.setFixedHeight(26)
        btn_retry.setEnabled(job.status in (JobStatus.DONE, JobStatus.ERROR, JobStatus.SKIPPED, JobStatus.CANCELLED))
        btn_retry.clicked.connect(lambda _=False, i=jid: self.retry_requested.emit(i))
        hl.addWidget(btn_retry)

        btn_rm = QPushButton("×")
        btn_rm.setObjectName("IconBtn")
        set_tooltip(btn_rm, QUEUE_TOOLTIPS["row_remove"])
        btn_rm.setFixedSize(26, 26)
        btn_rm.setEnabled(job.status not in (JobStatus.COMPRESSING, JobStatus.ANALYZING))
        btn_rm.clicked.connect(lambda _=False, i=jid: self.remove_requested.emit(i))
        hl.addWidget(btn_rm)

        self.table.setCellWidget(row, self.COL_ACTIONS, container)
        self.table.resizeColumnToContents(self.COL_ACTIONS)

    def _update_summary(self) -> None:
        total = len(self._jobs)
        done_jobs = [j for j in self._jobs if j.status == JobStatus.DONE and j.compressed_size > 0]
        orig_sum = sum(j.original_size for j in self._jobs)
        ov_files = sum(1 for j in self._jobs if j.settings_override is not None)
        ov_pages = sum(len(j.page_overrides) for j in self._jobs)
        ov_parts: list[str] = []
        if ov_files:
            ov_parts.append(f"{ov_files} file override(s)")
        if ov_pages:
            ov_parts.append(f"{ov_pages} page override(s)")
        ov_suffix = f"  •  {', '.join(ov_parts)}" if ov_parts else ""
        if done_jobs:
            d_orig = sum(j.original_size for j in done_jobs)
            d_comp = sum(j.compressed_size for j in done_jobs)
            saved = d_orig - d_comp
            pct = (saved / d_orig * 100.0) if d_orig > 0 else 0.0
            self.summary_label.setText(
                f"{total} file(s) ({format_bytes(orig_sum)})  •  "
                f"{len(done_jobs)} completed: {format_bytes(d_orig)} -> {format_bytes(d_comp)} "
                f"(saved {format_bytes(saved)} / {pct:.1f}%){ov_suffix}"
            )
        else:
            self.summary_label.setText(f"{total} file(s) queued ({format_bytes(orig_sum)}){ov_suffix}")

    def _on_selection_changed(self) -> None:
        self.selection_changed.emit(self.selected_job_id())

    def _on_double_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._jobs):
            self.inspect_requested.emit(self._jobs[row].id)
