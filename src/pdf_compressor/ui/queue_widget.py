"""Drag-and-drop batch queue table with per-row actions and live progress."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_compressor.core.models import JobItem, JobStatus, format_bytes
from pdf_compressor.ui.tooltips import (
    QUEUE_HEADER_TOOLTIPS,
    QUEUE_TOOLTIPS,
    TOOLTIP_PERSIST_MS,
    build_job_comp_tooltip,
    build_job_name_tooltip,
    build_job_orig_tooltip,
    build_job_pages_tooltip,
    build_job_savings_tooltip,
    build_job_status_tooltip,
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
    open_output_requested = Signal(str)  # job_id
    reveal_requested = Signal(str)  # job_id
    retry_requested = Signal(str)  # job_id
    remove_requested = Signal(str)  # job_id
    selection_changed = Signal(str)  # selected job_id or ""

    COL_NAME = 0
    COL_PAGES = 1
    COL_ORIG = 2
    COL_COMP = 3
    COL_SAVINGS = 4
    COL_STATUS = 5
    COL_ACTIONS = 6

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._jobs: list[JobItem] = []
        self._row_by_id: dict[str, int] = {}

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
        self.table = QTableWidget(0, 7, self)
        self.table.setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.table.viewport().setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.table.horizontalHeader().setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.table.setHorizontalHeaderLabels(
            ["Filename", "Pages", "Original", "Compressed", "Savings", "Status", "Actions"]
        )
        for col, tip in QUEUE_HEADER_TOOLTIPS.items():
            hdr_item = self.table.horizontalHeaderItem(col)
            if hdr_item is not None:
                hdr_item.setToolTip(tip)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_NAME, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self.COL_PAGES, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_ORIG, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_COMP, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_SAVINGS, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self.COL_ACTIONS, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(self.COL_STATUS, 155)

        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellDoubleClicked.connect(self._on_double_click)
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

    def selected_job_id(self) -> str:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return ""
        r = rows[0].row()
        if 0 <= r < len(self._jobs):
            return self._jobs[r].id
        return ""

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
        pages_item = QTableWidgetItem(pages_txt)
        pages_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        pages_item.setToolTip(build_job_pages_tooltip(job))
        self.table.setItem(row, self.COL_PAGES, pages_item)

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
        if done_jobs:
            d_orig = sum(j.original_size for j in done_jobs)
            d_comp = sum(j.compressed_size for j in done_jobs)
            saved = d_orig - d_comp
            pct = (saved / d_orig * 100.0) if d_orig > 0 else 0.0
            self.summary_label.setText(
                f"{total} file(s) ({format_bytes(orig_sum)})  •  "
                f"{len(done_jobs)} completed: {format_bytes(d_orig)} -> {format_bytes(d_comp)} "
                f"(saved {format_bytes(saved)} / {pct:.1f}%)"
            )
        else:
            self.summary_label.setText(f"{total} file(s) queued ({format_bytes(orig_sum)})")

    def _on_selection_changed(self) -> None:
        self.selection_changed.emit(self.selected_job_id())

    def _on_double_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._jobs):
            self.inspect_requested.emit(self._jobs[row].id)
