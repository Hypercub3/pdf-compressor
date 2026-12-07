"""Before/After Size Breakdown Inspector, Visual Diff (Split Curtain / Side-by-Side), and Per-Page Overrides."""

from __future__ import annotations

import time
from pathlib import Path

import fitz
from PySide6.QtCore import QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_compressor.core.analyzer import analyze_size_breakdown, classify_page
from pdf_compressor.core.engine_acrobat_max import compress_single_page_preview
from pdf_compressor.core.models import (
    BREAKDOWN_CATEGORIES,
    CompressionSettings,
    JobItem,
    PageClassification,
    PageOverride,
    SizeBreakdown,
    ToolPaths,
    format_bytes,
)
from pdf_compressor.ui.theme import CATEGORY_COLORS


class _AnalyzeWorker(QThread):
    finished_analysis = Signal(object, object)  # (before_bd, after_bd)

    def __init__(self, input_path: str, output_path: str, password: str, halftone_prot: float) -> None:
        super().__init__()
        self.input_path = input_path
        self.output_path = output_path
        self.password = password
        self.halftone_prot = halftone_prot

    def run(self) -> None:
        before = analyze_size_breakdown(
            self.input_path,
            password=self.password,
            classify_pages=True,
            halftone_protection=self.halftone_prot,
            max_classify_pages=40,
        )
        after = None
        if self.output_path and Path(self.output_path).is_file():
            after = analyze_size_breakdown(
                self.output_path,
                password="",
                classify_pages=False,
            )
        self.finished_analysis.emit(before, after)


class _SinglePagePreviewWorker(QThread):
    preview_ready = Signal(bytes, object, int, int, float, str)  # (pdf_bytes, cls, orig_b, comp_b, elapsed, err)

    def __init__(
        self,
        input_path: str,
        page_index: int,
        settings: CompressionSettings,
        tool_paths: ToolPaths,
        password: str,
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.page_index = page_index
        self.settings = settings
        self.tool_paths = tool_paths
        self.password = password

    def run(self) -> None:
        t0 = time.perf_counter()
        try:
            pdf_bytes, cls, orig_b, comp_b = compress_single_page_preview(
                self.input_path,
                self.page_index,
                self.settings,
                tool_paths=self.tool_paths,
                password=self.password,
            )
            self.preview_ready.emit(pdf_bytes, cls, orig_b, comp_b, time.perf_counter() - t0, "")
        except Exception as exc:
            self.preview_ready.emit(b"", None, 0, 0, time.perf_counter() - t0, str(exc))


class StackedBarChartWidget(QWidget):
    """Custom QPainter stacked horizontal bar chart comparing Before vs After PDF byte categories."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(145)
        self._before: SizeBreakdown | None = None
        self._after: SizeBreakdown | None = None

    def set_breakdowns(self, before: SizeBreakdown | None, after: SizeBreakdown | None) -> None:
        self._before = before
        self._after = after
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        if not self._before:
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Analyzing PDF structure...")
            return

        max_bytes = max(
            1,
            self._before.file_size,
            self._after.file_size if self._after else 0,
        )
        left_margin = 76
        right_margin = 92
        bar_w = max(80, w - left_margin - right_margin)
        bar_h = 26

        def _draw_row(label: str, bd: SizeBreakdown, y: int) -> None:
            painter.setPen(self.palette().text().color())
            font = QFont(self.font())
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(QRectF(6, y, left_margin - 12, bar_h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, label)

            total_w = bar_w * (bd.file_size / max_bytes)
            cat_sum = max(1, sum(bd.categories.values()))
            x = float(left_margin)
            for cat in BREAKDOWN_CATEGORIES:
                val = bd.categories.get(cat, 0)
                if val <= 0:
                    continue
                seg_w = total_w * (val / cat_sum)
                if seg_w < 0.8:
                    continue
                color = QColor(CATEGORY_COLORS.get(cat, "#64748B"))
                painter.fillRect(QRectF(x, y, seg_w, bar_h), color)
                x += seg_w

            painter.setPen(QColor("#475569"))
            painter.drawRect(QRectF(left_margin, y, max(2.0, total_w), bar_h))

            painter.setPen(self.palette().text().color())
            font.setBold(False)
            painter.setFont(font)
            painter.drawText(
                QRectF(left_margin + total_w + 8, y, right_margin - 10, bar_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                format_bytes(bd.file_size),
            )

        _draw_row("Before", self._before, 14)
        if self._after:
            _draw_row("After", self._after, 50)
            legend_y = 92
        else:
            legend_y = 56

        # Draw compact color legend wrapping neatly across width
        lx = 12
        ly = legend_y
        small_font = QFont(self.font())
        small_font.setPointSizeF(8.2)
        painter.setFont(small_font)
        fm = painter.fontMetrics()
        for cat in BREAKDOWN_CATEGORIES:
            short = cat.replace("Private App Data (/PieceInfo)", "/PieceInfo").replace("Page Content Streams", "Content")
            tw = fm.horizontalAdvance(short) + 26
            if lx + tw > w - 10:
                lx = 12
                ly += 20
            painter.fillRect(QRectF(lx, ly + 3, 11, 11), QColor(CATEGORY_COLORS.get(cat, "#64748B")))
            painter.setPen(self.palette().text().color())
            painter.drawText(QRectF(lx + 15, ly, tw - 15, 18), Qt.AlignmentFlag.AlignVCenter, short)
            lx += tw


class VisualCompareCanvas(QWidget):
    """Interactive zoomable, pannable Before/After renderer supporting Split Curtain and Side-by-Side modes."""

    zoom_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(500, 420)
        self.setMouseTracking(True)
        self._before_pm: QPixmap | None = None
        self._after_pm: QPixmap | None = None
        self._split_mode = True  # True = Split Curtain, False = Side-by-Side
        self._split_pos = 0.5  # 0.0 - 1.0
        self._zoom = 1.0
        self._fit_mode = True
        self._pan = QPointF(0.0, 0.0)
        self._dragging_curtain = False
        self._dragging_pan = False
        self._last_mouse = QPointF()

    def set_images(self, before: QPixmap | None, after: QPixmap | None, reset_view: bool = False) -> None:
        self._before_pm = before
        self._after_pm = after
        if reset_view:
            self._pan = QPointF(0.0, 0.0)
            self._fit_mode = True
        self.update()

    def set_split_mode(self, split: bool) -> None:
        self._split_mode = split
        self.update()

    def set_zoom_fit(self) -> None:
        self._fit_mode = True
        self._pan = QPointF(0.0, 0.0)
        self.update()
        self.zoom_changed.emit(self._effective_scale())

    def set_zoom_factor(self, factor: float) -> None:
        self._fit_mode = False
        self._zoom = max(0.2, min(6.0, factor))
        self.update()
        self.zoom_changed.emit(self._zoom)

    def _effective_scale(self) -> float:
        ref = self._before_pm or self._after_pm
        if not ref or ref.isNull():
            return 1.0
        if not self._fit_mode:
            return self._zoom
        avail_w = max(40.0, (self.width() - 28.0) if self._split_mode else (self.width() - 36.0) / 2.0)
        avail_h = max(40.0, self.height() - 28.0)
        return min(avail_w / max(1, ref.width()), avail_h / max(1, ref.height()))

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            cur = self._effective_scale()
            step = 1.15 if delta > 0 else (1.0 / 1.15)
            self.set_zoom_factor(cur * step)
            event.accept()
            return
        # Vertical scroll pans smoothly
        dy = event.angleDelta().y() * 0.45
        self._pan = QPointF(self._pan.x(), self._pan.y() + dy)
        self.update()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._split_mode and self._after_pm is not None:
                curtain_x = self._split_pos * self.width()
                if abs(pos.x() - curtain_x) <= 14:
                    self._dragging_curtain = True
                    self.setCursor(Qt.CursorShape.SplitHCursor)
                    return
            self._dragging_pan = True
            self._last_mouse = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._dragging_curtain:
            self._split_pos = max(0.02, min(0.98, pos.x() / max(1.0, float(self.width()))))
            self.update()
            return
        if self._dragging_pan:
            delta = pos - self._last_mouse
            self._last_mouse = pos
            self._pan = QPointF(self._pan.x() + delta.x(), self._pan.y() + delta.y())
            self.update()
            return
        if self._split_mode and self._after_pm is not None:
            curtain_x = self._split_pos * self.width()
            if abs(pos.x() - curtain_x) <= 12:
                self.setCursor(Qt.CursorShape.SplitHCursor)
                return
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._dragging_curtain = False
        self._dragging_pan = False
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor("#0F1218"))

        ref = self._before_pm or self._after_pm
        if not ref or ref.isNull():
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No page preview loaded.")
            return

        scale = self._effective_scale()
        dw = ref.width() * scale
        dh = ref.height() * scale

        if self._split_mode:
            cx = (self.width() - dw) / 2.0 + self._pan.x()
            cy = (self.height() - dh) / 2.0 + self._pan.y()
            target_rect = QRectF(cx, cy, dw, dh)

            if self._after_pm is None:
                if self._before_pm:
                    painter.drawPixmap(target_rect, self._before_pm, QRectF(self._before_pm.rect()))
                self._draw_pill(painter, 12, 12, "ORIGINAL (Click 'Quick Single-Page Preview' to compare)")
                return

            split_x = self._split_pos * self.width()

            # Left half: BEFORE
            painter.save()
            painter.setClipRect(QRectF(0, 0, split_x, self.height()))
            if self._before_pm:
                painter.drawPixmap(target_rect, self._before_pm, QRectF(self._before_pm.rect()))
            painter.restore()

            # Right half: AFTER
            painter.save()
            painter.setClipRect(QRectF(split_x, 0, self.width() - split_x, self.height()))
            painter.drawPixmap(target_rect, self._after_pm, QRectF(self._after_pm.rect()))
            painter.restore()

            # Curtain divider + grab handle
            painter.setPen(QPen(QColor("#3B82F6"), 2.0))
            painter.drawLine(QPointF(split_x, 0), QPointF(split_x, self.height()))
            mid_y = self.height() / 2.0
            painter.setBrush(QColor("#2563EB"))
            painter.drawRoundedRect(QRectF(split_x - 11, mid_y - 20, 22, 40), 6, 6)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRectF(split_x - 11, mid_y - 20, 22, 40), Qt.AlignmentFlag.AlignCenter, "⇔")

            self._draw_pill(painter, 12, 12, "BEFORE (Original)")
            self._draw_pill(painter, self.width() - 165, 12, "AFTER (Compressed)")
        else:
            # Side-by-Side synchronized pan & zoom
            half_w = self.width() / 2.0
            left_clip = QRectF(0, 0, half_w - 2, self.height())
            right_clip = QRectF(half_w + 2, 0, half_w - 2, self.height())

            lx = (half_w - dw) / 2.0 + self._pan.x()
            ly = (self.height() - dh) / 2.0 + self._pan.y()
            rx = half_w + (half_w - dw) / 2.0 + self._pan.x()

            painter.save()
            painter.setClipRect(left_clip)
            if self._before_pm:
                painter.drawPixmap(QRectF(lx, ly, dw, dh), self._before_pm, QRectF(self._before_pm.rect()))
            painter.restore()

            painter.save()
            painter.setClipRect(right_clip)
            if self._after_pm:
                painter.drawPixmap(QRectF(rx, ly, dw, dh), self._after_pm, QRectF(self._after_pm.rect()))
            else:
                painter.setPen(QColor("#94A3B8"))
                painter.drawText(
                    right_clip,
                    Qt.AlignmentFlag.AlignCenter,
                    "No compressed output yet.\nClick 'Quick Single-Page Preview' above.",
                )
            painter.restore()

            painter.setPen(QPen(QColor("#334155"), 2.0))
            painter.drawLine(QPointF(half_w, 0), QPointF(half_w, self.height()))
            self._draw_pill(painter, 12, 12, "BEFORE (Original)")
            self._draw_pill(painter, int(half_w) + 12, 12, "AFTER (Compressed)")

    @staticmethod
    def _draw_pill(painter: QPainter, x: int, y: int, text: str) -> None:
        fm = painter.fontMetrics()
        bw = fm.horizontalAdvance(text) + 18
        rect = QRectF(x, y, bw, 24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(15, 23, 42, 200))
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


def _render_fitz_page_to_pixmap(doc: fitz.Document, page_index: int, dpi: int = 150) -> QPixmap:
    page = doc[page_index]
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
    return QPixmap.fromImage(img)


class InspectorDialog(QDialog):
    """Before/After Size Breakdown & Interactive Visual Diff Inspector with Per-Page Overrides."""

    overrides_updated = Signal(str, dict)  # (job_id, page_overrides)

    def __init__(
        self,
        job: JobItem,
        settings: CompressionSettings,
        tool_paths: ToolPaths,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.job = job
        self.settings = settings.clone()
        self.tool_paths = tool_paths
        self.overrides: dict[int, PageOverride] = dict(job.page_overrides)
        self._classifications: dict[int, PageClassification] = {}
        if job.result and job.result.page_classifications:
            for c in job.result.page_classifications:
                self._classifications[c.page_index] = c

        self._before_doc: fitz.Document | None = None
        self._after_doc: fitz.Document | None = None
        self._preview_doc: fitz.Document | None = None
        self._preview_page_index: int = -1
        self._analyze_worker: _AnalyzeWorker | None = None
        self._preview_worker: _SinglePagePreviewWorker | None = None

        self.setWindowTitle(f"PDF Inspector — {Path(job.input_path).name}")
        self.resize(1120, 760)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_visual_tab(), "Visual Compare && Per-Page Overrides")
        self.tabs.addTab(self._build_breakdown_tab(), "Size Breakdown")
        root.addWidget(self.tabs, stretch=1)

        footer = QHBoxLayout()
        self.lbl_footer_status = QLabel("")
        self.lbl_footer_status.setObjectName("MutedLabel")
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        footer.addWidget(self.lbl_footer_status, stretch=1)
        footer.addWidget(btn_close)
        root.addLayout(footer)

        self._open_documents()
        self._start_analysis()
        self._load_current_page(reset_view=True)

    # ------------------------------------------------------------------
    # Tab Builders
    # ------------------------------------------------------------------

    def _build_visual_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(6)

        # Navigation & Zoom toolbar
        bar1 = QHBoxLayout()
        self.btn_prev = QPushButton("◀ Prev")
        self.spin_page = QSpinBox()
        self.spin_page.setMinimum(1)
        self.spin_page.setPrefix("Page ")
        self.lbl_total_pages = QLabel("/ 1")
        self.btn_next = QPushButton("Next ▶")

        self.btn_prev.clicked.connect(lambda: self.spin_page.setValue(max(1, self.spin_page.value() - 1)))
        self.btn_next.clicked.connect(lambda: self.spin_page.setValue(min(self.spin_page.maximum(), self.spin_page.value() + 1)))
        self.spin_page.valueChanged.connect(lambda _: self._load_current_page(reset_view=False))

        bar1.addWidget(self.btn_prev)
        bar1.addWidget(self.spin_page)
        bar1.addWidget(self.lbl_total_pages)
        bar1.addWidget(self.btn_next)
        bar1.addSpacing(12)

        for label, z in (("Fit", None), ("100%", 1.0), ("200%", 2.0), ("400%", 4.0)):
            b = QPushButton(label)
            b.setFixedHeight(26)
            if z is None:
                b.clicked.connect(lambda _=False: self.canvas.set_zoom_fit())
            else:
                b.clicked.connect(lambda _=False, val=z: self.canvas.set_zoom_factor(val))
            bar1.addWidget(b)

        bar1.addSpacing(12)
        self.btn_view_mode = QPushButton("View: Split Curtain")
        self.btn_view_mode.setCheckable(True)
        self.btn_view_mode.setChecked(True)
        self.btn_view_mode.toggled.connect(self._on_view_mode_toggled)
        bar1.addWidget(self.btn_view_mode)
        bar1.addStretch()

        lay.addLayout(bar1)

        # Classification badge + Per-Page Override + Quick Single-Page Preview bar
        bar2 = QHBoxLayout()
        self.lbl_page_badge = QLabel("Classifying...")
        self.lbl_page_badge.setObjectName("BadgeLabel")

        bar2.addWidget(QLabel("Classification:"))
        bar2.addWidget(self.lbl_page_badge)
        bar2.addSpacing(10)

        bar2.addWidget(QLabel("Per-Page Override:"))
        self.combo_override = QComboBox()
        self.combo_override.addItem("Auto", PageOverride.AUTO)
        self.combo_override.addItem("Force 1-Bit JBIG2", PageOverride.FORCE_1BIT)
        self.combo_override.addItem("Force 1-Bit CCITT G4", PageOverride.FORCE_1BIT_CCITT)
        self.combo_override.addItem("Force Grayscale", PageOverride.FORCE_GRAYSCALE)
        self.combo_override.addItem("Force Color", PageOverride.FORCE_COLOR)
        self.combo_override.currentIndexChanged.connect(self._on_override_changed)
        bar2.addWidget(self.combo_override)
        bar2.addStretch()

        self.btn_quick_preview = QPushButton("Quick Single-Page Preview")
        self.btn_quick_preview.setObjectName("PrimaryButton")
        self.btn_quick_preview.setToolTip(
            "Compress only the currently viewed page (<1-2s) with your current settings & override."
        )
        self.btn_quick_preview.clicked.connect(self._run_quick_preview)
        bar2.addWidget(self.btn_quick_preview)

        lay.addLayout(bar2)

        self.canvas = VisualCompareCanvas()
        lay.addWidget(self.canvas, stretch=1)

        self.lbl_preview_info = QLabel("Tip: Drag the blue curtain handle left/right to compare, drag image to pan, Ctrl+Scroll to zoom.")
        self.lbl_preview_info.setObjectName("MutedLabel")
        lay.addWidget(self.lbl_preview_info)
        return w

    def _build_breakdown_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        # Hint banner
        self.hint_frame = QFrame()
        self.hint_frame.setObjectName("NoticeBanner")
        hl = QHBoxLayout(self.hint_frame)
        self.lbl_hint = QLabel("Analyzing PDF object graph...")
        self.lbl_hint.setWordWrap(True)
        hl.addWidget(self.lbl_hint)
        lay.addWidget(self.hint_frame)

        # Stacked Bar Chart
        self.chart = StackedBarChartWidget()
        lay.addWidget(self.chart)

        # Breakdown Table
        self.bd_table = QTableWidget(len(BREAKDOWN_CATEGORIES) + 1, 5)
        self.bd_table.setHorizontalHeaderLabels(["Category", "Before", "Before %", "After", "Delta"])
        self.bd_table.verticalHeader().setVisible(False)
        self.bd_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hdr = self.bd_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 5):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.bd_table, stretch=1)
        return w

    # ------------------------------------------------------------------
    # Documents, Analysis & Rendering
    # ------------------------------------------------------------------

    def _open_documents(self) -> None:
        try:
            doc = fitz.open(self.job.input_path)
            if doc.is_encrypted:
                doc.authenticate(self.job.password)
            self._before_doc = doc
            page_cnt = max(1, len(doc))
            self.spin_page.setMaximum(page_cnt)
            self.lbl_total_pages.setText(f"/ {page_cnt}")
        except Exception as exc:
            self.lbl_footer_status.setText(f"Could not open input PDF: {exc}")

        if self.job.output_path and Path(self.job.output_path).is_file():
            try:
                self._after_doc = fitz.open(self.job.output_path)
            except Exception:
                self._after_doc = None

    def _start_analysis(self) -> None:
        self._analyze_worker = _AnalyzeWorker(
            self.job.input_path,
            self.job.output_path,
            self.job.password,
            self.settings.mono.halftone_protection,
        )
        self._analyze_worker.finished_analysis.connect(self._on_analysis_done)
        self._analyze_worker.start()

    def _on_analysis_done(self, before: SizeBreakdown, after: SizeBreakdown | None) -> None:
        self.job.before_breakdown = before
        self.job.after_breakdown = after
        for cls in before.page_classifications:
            if cls.page_index not in self._classifications:
                self._classifications[cls.page_index] = cls

        self.chart.set_breakdowns(before, after)
        if before.error:
            self.lbl_hint.setText(f"Analysis note: {before.error}")
        else:
            self.lbl_hint.setText(f"Optimization Hint: {before.recommendation}")

        b_total = max(1, before.file_size)
        for row, cat in enumerate(BREAKDOWN_CATEGORIES):
            bv = before.categories.get(cat, 0)
            av = after.categories.get(cat, 0) if after else None
            self.bd_table.setItem(row, 0, QTableWidgetItem(cat))
            self.bd_table.setItem(row, 1, QTableWidgetItem(format_bytes(bv)))
            self.bd_table.setItem(row, 2, QTableWidgetItem(f"{(bv / b_total) * 100.0:.1f}%"))
            self.bd_table.setItem(row, 3, QTableWidgetItem(format_bytes(av) if av is not None else "—"))
            if av is not None:
                diff = av - bv
                sign = "+" if diff > 0 else ""
                item = QTableWidgetItem(f"{sign}{format_bytes(diff)}")
                if diff < 0:
                    item.setForeground(QColor("#22C55E"))
                self.bd_table.setItem(row, 4, item)
            else:
                self.bd_table.setItem(row, 4, QTableWidgetItem("—"))

        # Total row
        r_tot = len(BREAKDOWN_CATEGORIES)
        self.bd_table.setItem(r_tot, 0, QTableWidgetItem("Total File Size"))
        self.bd_table.setItem(r_tot, 1, QTableWidgetItem(format_bytes(before.file_size)))
        self.bd_table.setItem(r_tot, 2, QTableWidgetItem("100.0%"))
        if after:
            diff = after.file_size - before.file_size
            pct = (diff / max(1, before.file_size)) * 100.0
            self.bd_table.setItem(r_tot, 3, QTableWidgetItem(format_bytes(after.file_size)))
            tot_item = QTableWidgetItem(f"{format_bytes(diff)} ({pct:+.1f}%)")
            if diff < 0:
                tot_item.setForeground(QColor("#22C55E"))
            self.bd_table.setItem(r_tot, 4, tot_item)
        else:
            self.bd_table.setItem(r_tot, 3, QTableWidgetItem("—"))
            self.bd_table.setItem(r_tot, 4, QTableWidgetItem("—"))

        self._update_page_badge(self.spin_page.value() - 1)

    def _load_current_page(self, reset_view: bool = False) -> None:
        if not self._before_doc:
            return
        idx = self.spin_page.value() - 1
        if idx < 0 or idx >= len(self._before_doc):
            return

        before_pm = _render_fitz_page_to_pixmap(self._before_doc, idx, dpi=150)
        after_pm = None
        if self._preview_doc is not None and self._preview_page_index == idx:
            after_pm = _render_fitz_page_to_pixmap(self._preview_doc, 0, dpi=150)
        elif self._after_doc is not None and idx < len(self._after_doc):
            after_pm = _render_fitz_page_to_pixmap(self._after_doc, idx, dpi=150)

        self.canvas.set_images(before_pm, after_pm, reset_view=reset_view)

        # Sync override combo without firing change signal
        ov = self.overrides.get(idx, PageOverride.AUTO)
        self.combo_override.blockSignals(True)
        for i in range(self.combo_override.count()):
            if self.combo_override.itemData(i) == ov:
                self.combo_override.setCurrentIndex(i)
                break
        self.combo_override.blockSignals(False)

        self._update_page_badge(idx)

    def _update_page_badge(self, page_index: int) -> None:
        cls = self._classifications.get(page_index)
        if cls is None and self._before_doc is not None and page_index < len(self._before_doc):
            try:
                cls = classify_page(
                    self._before_doc,
                    page_index,
                    halftone_protection=self.settings.mono.halftone_protection,
                    override=self.overrides.get(page_index, PageOverride.AUTO),
                )
                self._classifications[page_index] = cls
            except Exception:
                cls = None
        if cls is not None:
            cls.applied_override = self.overrides.get(page_index, PageOverride.AUTO)
            badge = cls.badge_label(self.settings.mono.photo_codec, self.settings.mono.mono_codec)
            self.lbl_page_badge.setText(badge)
            self.lbl_page_badge.setToolTip(cls.reason)
        else:
            self.lbl_page_badge.setText("Unknown")

    def _on_override_changed(self) -> None:
        idx = self.spin_page.value() - 1
        ov = self.combo_override.currentData() or PageOverride.AUTO
        if ov == PageOverride.AUTO:
            self.overrides.pop(idx, None)
        else:
            self.overrides[idx] = ov
        self.job.page_overrides = dict(self.overrides)
        self.overrides_updated.emit(self.job.id, dict(self.overrides))
        self._update_page_badge(idx)

    def _on_view_mode_toggled(self, checked: bool) -> None:
        self.canvas.set_split_mode(checked)
        self.btn_view_mode.setText("View: Split Curtain" if checked else "View: Side-by-Side")

    def _run_quick_preview(self) -> None:
        if self._preview_worker and self._preview_worker.isRunning():
            return
        idx = self.spin_page.value() - 1
        self.btn_quick_preview.setEnabled(False)
        self.btn_quick_preview.setText("Previewing...")
        self.lbl_preview_info.setText(f"Compressing page {idx + 1} with current settings...")

        preview_settings = self.settings.clone()
        preview_settings.page_overrides = dict(self.overrides)

        self._preview_worker = _SinglePagePreviewWorker(
            self.job.input_path,
            idx,
            preview_settings,
            self.tool_paths,
            self.job.password,
        )
        self._preview_worker.preview_ready.connect(self._on_preview_ready)
        self._preview_worker.start()

    def _on_preview_ready(
        self,
        pdf_bytes: bytes,
        cls: PageClassification | None,
        orig_b: int,
        comp_b: int,
        elapsed: float,
        err: str,
    ) -> None:
        self.btn_quick_preview.setEnabled(True)
        self.btn_quick_preview.setText("Quick Single-Page Preview")
        if err:
            self.lbl_preview_info.setText(f"Preview failed: {err}")
            return

        if self._preview_doc is not None:
            self._preview_doc.close()
        self._preview_doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        self._preview_page_index = self.spin_page.value() - 1
        if cls is not None:
            self._classifications[self._preview_page_index] = cls

        pct = ((orig_b - comp_b) / max(1, orig_b)) * 100.0
        self.lbl_preview_info.setText(
            f"Single-page preview ready in {elapsed:.2f}s: "
            f"{format_bytes(orig_b)} -> {format_bytes(comp_b)} ({pct:+.1f}% savings)"
        )
        self._load_current_page(reset_view=False)

    def closeEvent(self, event) -> None:
        for doc in (self._before_doc, self._after_doc, self._preview_doc):
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
        super().closeEvent(event)
