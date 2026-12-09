"""Before/After Size Breakdown Inspector, Visual Diff (Split Curtain / Side-by-Side / Diff Heatmap), Live Tuning & Per-Page Overrides."""

from __future__ import annotations

import time
from pathlib import Path

import fitz
import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QHelpEvent,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from pdf_compressor.core.analyzer import analyze_size_breakdown, classify_page
from pdf_compressor.core.engine_acrobat_max import compress_single_page_preview
from pdf_compressor.core.estimator import estimate_output_size
from pdf_compressor.core.models import (
    BREAKDOWN_CATEGORIES,
    BinarizeMethod,
    ColorConversion,
    CompressionSettings,
    EngineKind,
    ImageCodec,
    JobItem,
    MixedPageMode,
    MonoCodec,
    MonoConversionMode,
    PageClassification,
    PageKind,
    PageOverride,
    PhotoCodec,
    Preset,
    SizeBreakdown,
    SizeEstimate,
    ToolPaths,
    build_builtin_presets,
    format_bytes,
)
from pdf_compressor.core.tools import CancellationToken, CancelledError
from pdf_compressor.ui.settings_panel import (
    _configure_form,
    _make_combo_compact,
    _make_slider_row,
    _wrap_scroll,
)
from pdf_compressor.ui.theme import CATEGORY_COLORS
from pdf_compressor.ui.tooltips import (
    BINARIZE_METHOD_ITEM_TOOLTIPS,
    BREAKDOWN_HEADER_TOOLTIPS,
    COLOR_CONV_ITEM_TOOLTIPS,
    DIFF_GAIN_ITEM_TOOLTIPS,
    EDIT_SCOPE_ITEM_TOOLTIPS,
    ENGINE_ITEM_TOOLTIPS,
    ESTIMATE_MODE_ITEM_TOOLTIPS,
    IMAGE_CODEC_ITEM_TOOLTIPS,
    INSPECTOR_TAB_TOOLTIPS,
    INSPECTOR_TOOLTIPS,
    MIXED_MODE_ITEM_TOOLTIPS,
    MONO_CODEC_ITEM_TOOLTIPS,
    MONO_MODE_ITEM_TOOLTIPS,
    OVERRIDE_ITEM_TOOLTIPS,
    PAGE_FILTER_ITEM_TOOLTIPS,
    PHOTO_CODEC_ITEM_TOOLTIPS,
    RENDER_DPI_ITEM_TOOLTIPS,
    SETTINGS_TOOLTIPS,
    TOOLTIP_PERSIST_MS,
    VIEW_MODE_ITEM_TOOLTIPS,
    build_breakdown_category_tooltip,
    build_breakdown_total_tooltip,
    build_page_classification_tooltip,
    build_preset_tooltip,
    format_tooltip,
    set_combo_item_tooltips,
    set_row_tooltip,
    set_tooltip,
)


def parse_page_range_text(text: str, page_count: int) -> list[int]:
    """Parse 1-based page ranges like '1, 4-12, 84' into sorted 0-based page indices."""
    indices: set[int] = set()
    for part in text.replace(";", ",").split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            pieces = token.split("-", 1)
            try:
                start = int(pieces[0].strip())
                end = int(pieces[1].strip())
            except ValueError:
                continue
            if start > end:
                start, end = end, start
            for p in range(max(1, start), min(page_count, end) + 1):
                indices.add(p - 1)
        else:
            try:
                p = int(token)
            except ValueError:
                continue
            if 1 <= p <= page_count:
                indices.add(p - 1)
    return sorted(indices)


def _qpixmap_to_rgb_array(pm: QPixmap) -> np.ndarray:
    """Convert a QPixmap into an (H, W, 3) uint8 numpy RGB array."""
    img = pm.toImage().convertToFormat(QImage.Format.Format_RGB888)
    w, h = img.width(), img.height()
    bpl = img.bytesPerLine()
    buf = bytes(img.constBits())
    arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, bpl))
    return arr[:, : w * 3].reshape((h, w, 3)).copy()


def _compute_diff_heatmap_and_ssim(
    before_pm: QPixmap, after_pm: QPixmap, gain: int = 4
) -> tuple[QPixmap, float]:
    """Build an amplified pixel-difference heatmap QPixmap and fast luminance SSIM in [0, 1]."""
    if before_pm.isNull() or after_pm.isNull():
        return QPixmap(), 1.0

    a_pm = after_pm
    if a_pm.size() != before_pm.size():
        a_pm = a_pm.scaled(
            before_pm.size(),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    arr_b = _qpixmap_to_rgb_array(before_pm).astype(np.float32)
    arr_a = _qpixmap_to_rgb_array(a_pm).astype(np.float32)

    # Fast 8x8 block luminance SSIM (downsampled to <= 384 px wide for <3 ms evaluation)
    lum_b = 0.299 * arr_b[:, :, 0] + 0.587 * arr_b[:, :, 1] + 0.114 * arr_b[:, :, 2]
    lum_a = 0.299 * arr_a[:, :, 0] + 0.587 * arr_a[:, :, 1] + 0.114 * arr_a[:, :, 2]
    h, w = lum_b.shape
    step = max(1, int(max(w, h) // 384))
    sb = lum_b[::step, ::step].astype(np.float64)
    sa = lum_a[::step, ::step].astype(np.float64)
    bh = (sb.shape[0] // 8) * 8
    bw = (sb.shape[1] // 8) * 8
    ssim_val = 1.0
    if bh >= 8 and bw >= 8:
        xb = sb[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8).transpose(0, 2, 1, 3).reshape(-1, 64)
        yb = sa[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8).transpose(0, 2, 1, 3).reshape(-1, 64)
        mu_x = xb.mean(axis=1)
        mu_y = yb.mean(axis=1)
        vx = xb.var(axis=1)
        vy = yb.var(axis=1)
        cov = ((xb - mu_x[:, None]) * (yb - mu_y[:, None])).mean(axis=1)
        c1 = (0.01 * 255.0) ** 2
        c2 = (0.03 * 255.0) ** 2
        num = (2.0 * mu_x * mu_y + c1) * (2.0 * cov + c2)
        den = (mu_x**2 + mu_y**2 + c1) * (vx + vy + c2)
        ssim_val = float(np.clip(np.mean(num / np.maximum(den, 1e-12)), 0.0, 1.0))

    # Amplified channel-max difference heatmap (dark navy -> cyan -> yellow -> red)
    diff = np.max(np.abs(arr_a - arr_b), axis=2)
    amp = np.clip((diff * float(max(1, gain))) / 255.0, 0.0, 1.0)

    r = np.zeros_like(amp)
    g = np.zeros_like(amp)
    b = np.zeros_like(amp)

    # Blend original luminance subtly in untouched areas so page layout stays recognizable
    base_lum = (lum_b / 255.0) * 0.22
    m0 = amp < 0.02
    r[m0] = base_lum[m0] * 0.85
    g[m0] = base_lum[m0] * 0.95
    b[m0] = base_lum[m0] * 1.25 + 0.06

    m1 = (amp >= 0.02) & (amp < 0.35)
    t1 = (amp[m1] - 0.02) / 0.33
    r[m1] = 0.05 * (1.0 - t1)
    g[m1] = 0.35 + 0.60 * t1
    b[m1] = 0.65 + 0.35 * t1

    m2 = (amp >= 0.35) & (amp < 0.70)
    t2 = (amp[m2] - 0.35) / 0.35
    r[m2] = t2
    g[m2] = 0.95
    b[m2] = 1.0 - t2

    m3 = amp >= 0.70
    t3 = (amp[m3] - 0.70) / 0.30
    r[m3] = 1.0
    g[m3] = 0.95 * (1.0 - t3)
    b[m3] = 0.05 * (1.0 - t3)

    rgb = np.stack([r, g, b], axis=-1)
    rgb_u8 = np.ascontiguousarray(np.clip(rgb * 255.0, 0, 255).astype(np.uint8))
    qimg = QImage(
        rgb_u8.data,
        rgb_u8.shape[1],
        rgb_u8.shape[0],
        rgb_u8.shape[1] * 3,
        QImage.Format.Format_RGB888,
    ).copy()
    return QPixmap.fromImage(qimg), ssim_val


def _extract_ocr_word_boxes(doc: fitz.Document, page_index: int) -> list[tuple[float, float, float, float]]:
    """Return normalized [0..1] bounding boxes for selectable/invisible text words on a page."""
    try:
        page = doc[page_index]
        rect = page.rect
        pw = max(1.0, float(rect.width))
        ph = max(1.0, float(rect.height))
        words = page.get_text("words")
        boxes: list[tuple[float, float, float, float]] = []
        for w in words[:1500]:
            x0, y0, x1, y1 = float(w[0]), float(w[1]), float(w[2]), float(w[3])
            boxes.append(
                (
                    (x0 - rect.x0) / pw,
                    (y0 - rect.y0) / ph,
                    (x1 - rect.x0) / pw,
                    (y1 - rect.y0) / ph,
                )
            )
        return boxes
    except Exception:
        return []


class _AnalyzeWorker(QThread):
    finished_analysis = Signal(int, object, object)  # (generation, before_bd, after_bd)

    def __init__(
        self,
        generation: int,
        input_path: str,
        output_path: str,
        password: str,
        halftone_prot: float,
    ) -> None:
        super().__init__()
        self.generation = generation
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
        self.finished_analysis.emit(self.generation, before, after)


class _SinglePagePreviewWorker(QThread):
    # (request_id, page_index, pdf_bytes, cls, orig_b, comp_b, elapsed, err)
    preview_ready = Signal(int, int, bytes, object, int, int, float, str)

    def __init__(
        self,
        request_id: int,
        input_path: str,
        page_index: int,
        settings: CompressionSettings,
        tool_paths: ToolPaths,
        password: str,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.input_path = input_path
        self.page_index = page_index
        self.settings = settings
        self.tool_paths = tool_paths
        self.password = password
        self.token = CancellationToken()

    def cancel(self) -> None:
        self.token.cancel()

    def run(self) -> None:
        t0 = time.perf_counter()
        try:
            pdf_bytes, cls, orig_b, comp_b = compress_single_page_preview(
                self.input_path,
                self.page_index,
                self.settings,
                tool_paths=self.tool_paths,
                password=self.password,
                token=self.token,
            )
            if self.token.is_cancelled:
                return
            self.preview_ready.emit(
                self.request_id,
                self.page_index,
                pdf_bytes,
                cls,
                orig_b,
                comp_b,
                time.perf_counter() - t0,
                "",
            )
        except CancelledError:
            return
        except Exception as exc:
            if not self.token.is_cancelled:
                self.preview_ready.emit(
                    self.request_id,
                    self.page_index,
                    b"",
                    None,
                    0,
                    0,
                    time.perf_counter() - t0,
                    str(exc),
                )


class _EstimateWorker(QThread):
    progress_updated = Signal(int, float, str)
    estimate_ready = Signal(int, object, str)  # (generation, SizeEstimate | None, error_msg)

    def __init__(
        self,
        generation: int,
        input_path: str,
        settings: CompressionSettings,
        tool_paths: ToolPaths,
        password: str,
        existing_classifications: dict[int, PageClassification],
        *,
        max_sample_pages: int = 5,
        force_exact: bool = False,
    ) -> None:
        super().__init__()
        self.generation = generation
        self.input_path = input_path
        self.settings = settings
        self.tool_paths = tool_paths
        self.password = password
        self.existing_classifications = existing_classifications
        self.max_sample_pages = max_sample_pages
        self.force_exact = force_exact
        self.token = CancellationToken()

    def cancel(self) -> None:
        self.token.cancel()

    def run(self) -> None:
        try:
            est = estimate_output_size(
                self.input_path,
                self.settings,
                tool_paths=self.tool_paths,
                password=self.password,
                max_sample_pages=self.max_sample_pages,
                force_exact=self.force_exact,
                existing_classifications=self.existing_classifications,
                token=self.token,
                progress_cb=lambda frac, msg: self.progress_updated.emit(self.generation, frac, msg),
            )
            if self.token.is_cancelled:
                return
            self.estimate_ready.emit(self.generation, est, est.error)
        except CancelledError:
            return
        except Exception as exc:
            if not self.token.is_cancelled:
                self.estimate_ready.emit(self.generation, None, str(exc))


class StackedBarChartWidget(QWidget):
    """Custom QPainter stacked horizontal bar chart comparing Before vs After PDF byte categories."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(145)
        self.setMouseTracking(True)
        self._before: SizeBreakdown | None = None
        self._after: SizeBreakdown | None = None
        self._after_label: str = "After"
        self._is_estimated: bool = False
        self._is_exact_estimate: bool = False
        self._hit_regions: list[tuple[QRectF, str]] = []

    def set_breakdowns(
        self,
        before: SizeBreakdown | None,
        after: SizeBreakdown | None,
        *,
        after_label: str = "After",
        is_estimated: bool = False,
        is_exact_estimate: bool = False,
    ) -> None:
        self._before = before
        self._after = after
        self._after_label = after_label
        self._is_estimated = is_estimated
        self._is_exact_estimate = is_exact_estimate
        self._hit_regions.clear()
        self.update()

    def tooltip_at(self, pos: QPointF) -> str:
        """Return the rich hover tooltip for the bar segment or legend entry at `pos`."""
        for rect, tip in self._hit_regions:
            if rect.contains(pos):
                return tip
        if self._before:
            return format_tooltip(
                "PDF Size Breakdown Chart",
                "Hover over any colored bar segment or legend item below to inspect exact bytes, share percentage, Before/After change, and tips for reducing that category.",
            )
        return ""

    def event(self, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.ToolTip and isinstance(ev, QHelpEvent):
            tip = self.tooltip_at(QPointF(ev.pos()))
            if tip:
                QToolTip.showText(ev.globalPos(), tip, self, QRect(), TOOLTIP_PERSIST_MS)
            else:
                QToolTip.hideText()
                ev.ignore()
            return True
        return super().event(ev)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        self._hit_regions.clear()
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
            painter.drawText(
                QRectF(6, y, left_margin - 12, bar_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                label,
            )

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
                seg_rect = QRectF(x, y, seg_w, bar_h)
                color = QColor(CATEGORY_COLORS.get(cat, "#64748B"))
                painter.fillRect(seg_rect, color)
                assert self._before is not None
                tip = build_breakdown_category_tooltip(
                    cat,
                    self._before.categories.get(cat, 0),
                    self._before.file_size,
                    after_bytes=self._after.categories.get(cat, 0) if self._after else None,
                    total_after=self._after.file_size if self._after else None,
                    is_estimated=self._is_estimated,
                    is_exact_estimate=self._is_exact_estimate,
                    struct_tree_bytes=self._before.struct_tree_bytes,
                    bar_label=label,
                )
                self._hit_regions.append((seg_rect, tip))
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
            _draw_row(self._after_label, self._after, 50)
            legend_y = 92
        else:
            legend_y = 56

        lx = 12
        ly = legend_y
        small_font = QFont(self.font())
        small_font.setPointSizeF(8.2)
        painter.setFont(small_font)
        fm = painter.fontMetrics()
        for cat in BREAKDOWN_CATEGORIES:
            short = cat.replace("Private App Data (/PieceInfo)", "/PieceInfo").replace(
                "Page Content Streams", "Content"
            )
            tw = fm.horizontalAdvance(short) + 26
            if lx + tw > w - 10:
                lx = 12
                ly += 20
            painter.fillRect(QRectF(lx, ly + 3, 11, 11), QColor(CATEGORY_COLORS.get(cat, "#64748B")))
            painter.setPen(self.palette().text().color())
            painter.drawText(QRectF(lx + 15, ly, tw - 15, 18), Qt.AlignmentFlag.AlignVCenter, short)
            leg_tip = build_breakdown_category_tooltip(
                cat,
                self._before.categories.get(cat, 0),
                self._before.file_size,
                after_bytes=self._after.categories.get(cat, 0) if self._after else None,
                total_after=self._after.file_size if self._after else None,
                is_estimated=self._is_estimated,
                is_exact_estimate=self._is_exact_estimate,
                struct_tree_bytes=self._before.struct_tree_bytes,
            )
            self._hit_regions.append((QRectF(lx, ly, tw, 18), leg_tip))
            lx += tw


class VisualCompareCanvas(QWidget):
    """Interactive zoomable, pannable renderer supporting Split Curtain, Side-by-Side, Diff Heatmap, Hold-Original, and OCR Overlay."""

    zoom_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 380)
        self.setMouseTracking(True)
        self._before_pm: QPixmap | None = None
        self._after_pm: QPixmap | None = None
        self._diff_pm: QPixmap | None = None
        self._last_ssim: float | None = None
        self._view_mode: str = "split"  # "split" | "side_by_side" | "diff"
        self._diff_gain: int = 4
        self._hold_original: bool = False
        self._ocr_overlay: bool = False
        self._before_ocr_boxes: list[tuple[float, float, float, float]] = []
        self._after_ocr_boxes: list[tuple[float, float, float, float]] = []
        self._before_label: str = "BEFORE (Original)"
        self._after_label: str = "AFTER (Compressed)"
        self._split_pos = 0.5  # 0.0 - 1.0
        self._zoom = 1.0
        self._fit_mode = True
        self._pan = QPointF(0.0, 0.0)
        self._dragging_curtain = False
        self._dragging_pan = False
        self._last_mouse = QPointF()

    def set_images(
        self,
        before: QPixmap | None,
        after: QPixmap | None,
        reset_view: bool = False,
        *,
        before_label: str = "BEFORE (Original)",
        after_label: str = "AFTER (Compressed)",
        before_ocr_boxes: list[tuple[float, float, float, float]] | None = None,
        after_ocr_boxes: list[tuple[float, float, float, float]] | None = None,
    ) -> float | None:
        self._before_pm = before
        self._after_pm = after
        self._before_label = before_label
        self._after_label = after_label
        self._before_ocr_boxes = before_ocr_boxes or []
        self._after_ocr_boxes = after_ocr_boxes or []
        self._diff_pm = None
        self._last_ssim = None
        if before is not None and after is not None and not before.isNull() and not after.isNull():
            self._diff_pm, self._last_ssim = _compute_diff_heatmap_and_ssim(
                before, after, gain=self._diff_gain
            )
        if reset_view:
            self._pan = QPointF(0.0, 0.0)
            self._fit_mode = True
        self.update()
        return self._last_ssim

    @property
    def last_ssim(self) -> float | None:
        return self._last_ssim

    @property
    def is_fit_mode(self) -> bool:
        return self._fit_mode

    @property
    def zoom_factor(self) -> float:
        return self._zoom

    def set_view_mode(self, mode: str) -> None:
        self._view_mode = mode if mode in ("split", "side_by_side", "diff") else "split"
        self.update()

    def set_split_mode(self, split: bool) -> None:
        self.set_view_mode("split" if split else "side_by_side")

    def set_diff_gain(self, gain: int) -> None:
        self._diff_gain = max(1, int(gain))
        if (
            self._before_pm is not None
            and self._after_pm is not None
            and not self._before_pm.isNull()
            and not self._after_pm.isNull()
        ):
            self._diff_pm, self._last_ssim = _compute_diff_heatmap_and_ssim(
                self._before_pm, self._after_pm, gain=self._diff_gain
            )
        self.update()

    def set_hold_original(self, active: bool) -> None:
        if self._hold_original != active:
            self._hold_original = active
            self.update()

    def set_ocr_overlay(self, enabled: bool) -> None:
        if self._ocr_overlay != enabled:
            self._ocr_overlay = enabled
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
        single_pane = self._view_mode in ("split", "diff") or self._hold_original
        avail_w = max(40.0, (self.width() - 28.0) if single_pane else (self.width() - 36.0) / 2.0)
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
        dy = event.angleDelta().y() * 0.45
        self._pan = QPointF(self._pan.x(), self._pan.y() + dy)
        self.update()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._view_mode == "split" and not self._hold_original and self._after_pm is not None:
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
        if self._view_mode == "split" and not self._hold_original and self._after_pm is not None:
            curtain_x = self._split_pos * self.width()
            if abs(pos.x() - curtain_x) <= 12:
                self.setCursor(Qt.CursorShape.SplitHCursor)
                return
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._dragging_curtain = False
        self._dragging_pan = False
        self.setCursor(Qt.CursorShape.ArrowCursor)

    @staticmethod
    def _draw_ocr_boxes(
        painter: QPainter,
        target_rect: QRectF,
        boxes: list[tuple[float, float, float, float]],
        color: QColor,
    ) -> None:
        if not boxes:
            return
        fill = QColor(color)
        fill.setAlpha(45)
        pen = QPen(color, 1.0)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(fill)
        tx, ty, tw, th = target_rect.x(), target_rect.y(), target_rect.width(), target_rect.height()
        for u0, v0, u1, v1 in boxes:
            r = QRectF(tx + u0 * tw, ty + v0 * th, max(1.0, (u1 - u0) * tw), max(1.0, (v1 - v0) * th))
            painter.drawRect(r)
        painter.restore()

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

        # Hold-to-Peek Original overrides all modes cleanly
        if self._hold_original and self._before_pm is not None:
            cx = (self.width() - dw) / 2.0 + self._pan.x()
            cy = (self.height() - dh) / 2.0 + self._pan.y()
            target_rect = QRectF(cx, cy, dw, dh)
            painter.drawPixmap(target_rect, self._before_pm, QRectF(self._before_pm.rect()))
            if self._ocr_overlay:
                self._draw_ocr_boxes(painter, target_rect, self._before_ocr_boxes, QColor("#38BDF8"))
            self._draw_pill(painter, 12, 12, f"PEEKING: {self._before_label}")
            return

        if self._view_mode == "diff":
            cx = (self.width() - dw) / 2.0 + self._pan.x()
            cy = (self.height() - dh) / 2.0 + self._pan.y()
            target_rect = QRectF(cx, cy, dw, dh)
            if self._diff_pm is None or self._diff_pm.isNull():
                if self._before_pm:
                    painter.drawPixmap(target_rect, self._before_pm, QRectF(self._before_pm.rect()))
                self._draw_pill(painter, 12, 12, "ORIGINAL (Run Preview to view Diff Heatmap)")
                return
            painter.drawPixmap(target_rect, self._diff_pm, QRectF(self._diff_pm.rect()))
            if self._ocr_overlay:
                self._draw_ocr_boxes(painter, target_rect, self._after_ocr_boxes, QColor("#22C55E"))
            ssim_txt = f"  •  SSIM {self._last_ssim:.4f}" if self._last_ssim is not None else ""
            self._draw_pill(
                painter,
                12,
                12,
                f"DIFF HEATMAP ({self._diff_gain}× gain){ssim_txt}",
            )
            return

        if self._view_mode == "split":
            cx = (self.width() - dw) / 2.0 + self._pan.x()
            cy = (self.height() - dh) / 2.0 + self._pan.y()
            target_rect = QRectF(cx, cy, dw, dh)

            if self._after_pm is None:
                if self._before_pm:
                    painter.drawPixmap(target_rect, self._before_pm, QRectF(self._before_pm.rect()))
                    if self._ocr_overlay:
                        self._draw_ocr_boxes(painter, target_rect, self._before_ocr_boxes, QColor("#38BDF8"))
                self._draw_pill(painter, 12, 12, "ORIGINAL (Click 'Preview' or enable Auto to compare)")
                return

            split_x = self._split_pos * self.width()

            # Left half: BEFORE / BASELINE A
            painter.save()
            painter.setClipRect(QRectF(0, 0, split_x, self.height()))
            if self._before_pm:
                painter.drawPixmap(target_rect, self._before_pm, QRectF(self._before_pm.rect()))
                if self._ocr_overlay:
                    self._draw_ocr_boxes(painter, target_rect, self._before_ocr_boxes, QColor("#38BDF8"))
            painter.restore()

            # Right half: AFTER / B
            painter.save()
            painter.setClipRect(QRectF(split_x, 0, self.width() - split_x, self.height()))
            painter.drawPixmap(target_rect, self._after_pm, QRectF(self._after_pm.rect()))
            if self._ocr_overlay:
                self._draw_ocr_boxes(painter, target_rect, self._after_ocr_boxes, QColor("#22C55E"))
            painter.restore()

            # Curtain divider + grab handle
            painter.setPen(QPen(QColor("#3B82F6"), 2.0))
            painter.drawLine(QPointF(split_x, 0), QPointF(split_x, self.height()))
            mid_y = self.height() / 2.0
            painter.setBrush(QColor("#2563EB"))
            painter.drawRoundedRect(QRectF(split_x - 11, mid_y - 20, 22, 40), 6, 6)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(QRectF(split_x - 11, mid_y - 20, 22, 40), Qt.AlignmentFlag.AlignCenter, "⇔")

            self._draw_pill(painter, 12, 12, self._before_label)
            after_w = painter.fontMetrics().horizontalAdvance(self._after_label) + 18
            self._draw_pill(painter, max(12, self.width() - after_w - 12), 12, self._after_label)
        else:
            # Side-by-Side synchronized pan & zoom
            half_w = self.width() / 2.0
            left_clip = QRectF(0, 0, half_w - 2, self.height())
            right_clip = QRectF(half_w + 2, 0, half_w - 2, self.height())

            lx = (half_w - dw) / 2.0 + self._pan.x()
            ly = (self.height() - dh) / 2.0 + self._pan.y()
            rx = half_w + (half_w - dw) / 2.0 + self._pan.x()
            left_rect = QRectF(lx, ly, dw, dh)
            right_rect = QRectF(rx, ly, dw, dh)

            painter.save()
            painter.setClipRect(left_clip)
            if self._before_pm:
                painter.drawPixmap(left_rect, self._before_pm, QRectF(self._before_pm.rect()))
                if self._ocr_overlay:
                    self._draw_ocr_boxes(painter, left_rect, self._before_ocr_boxes, QColor("#38BDF8"))
            painter.restore()

            painter.save()
            painter.setClipRect(right_clip)
            if self._after_pm:
                painter.drawPixmap(right_rect, self._after_pm, QRectF(self._after_pm.rect()))
                if self._ocr_overlay:
                    self._draw_ocr_boxes(painter, right_rect, self._after_ocr_boxes, QColor("#22C55E"))
            else:
                painter.setPen(QColor("#94A3B8"))
                painter.drawText(
                    right_clip,
                    Qt.AlignmentFlag.AlignCenter,
                    "No compressed output yet.\nClick 'Preview' or enable Auto above.",
                )
            painter.restore()

            painter.setPen(QPen(QColor("#334155"), 2.0))
            painter.drawLine(QPointF(half_w, 0), QPointF(half_w, self.height()))
            self._draw_pill(painter, 12, 12, self._before_label)
            self._draw_pill(painter, int(half_w) + 12, 12, self._after_label)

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


class _LiveTuningDrawer(QWidget):
    """Collapsible compact compression settings sidebar inside the Inspector (supports Global or This-File-Only scope)."""

    settings_edited = Signal(object)  # CompressionSettings
    preset_selected = Signal(str)  # preset_id
    edit_scope_changed = Signal(str)  # "global" | "file"

    def __init__(self, presets: list[Preset], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._presets: list[Preset] = list(presets)
        self._base_settings = CompressionSettings()
        self._loading = False
        self.setMinimumWidth(320)
        self.setMaximumWidth(380)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(2, 0, 0, 0)
        outer.setSpacing(6)

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        # ---- Preset & Engine ----
        g_top = QGroupBox("Preset && Engine")
        set_tooltip(g_top, SETTINGS_TOOLTIPS["combo_preset"])
        ft = QFormLayout(g_top)
        ft.setContentsMargins(8, 8, 8, 8)
        _configure_form(ft)

        self.combo_edit_scope = QComboBox()
        self.combo_edit_scope.addItem("Global Settings", "global")
        self.combo_edit_scope.addItem("This File Only (Override)", "file")
        set_combo_item_tooltips(self.combo_edit_scope, EDIT_SCOPE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_edit_scope, min_chars=8)

        self.combo_preset = QComboBox()
        set_tooltip(self.combo_preset, SETTINGS_TOOLTIPS["combo_preset"])
        self.combo_engine = QComboBox()
        self.combo_engine.addItem("Auto (Ghostscript / Python)", EngineKind.AUTO)
        self.combo_engine.addItem("Acrobat-Style Maximum Hybrid", EngineKind.ACROBAT_MAX)
        self.combo_engine.addItem("Ghostscript (pdfwrite)", EngineKind.GHOSTSCRIPT)
        self.combo_engine.addItem("Python (pikepdf + Pillow)", EngineKind.PYTHON)
        set_combo_item_tooltips(self.combo_engine, ENGINE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_engine, min_chars=8)

        ft.addRow("Edit Scope:", self.combo_edit_scope)
        ft.addRow("Preset:", self.combo_preset)
        ft.addRow("Engine:", self.combo_engine)
        set_row_tooltip(ft, self.combo_edit_scope, INSPECTOR_TOOLTIPS["combo_edit_scope"])
        set_row_tooltip(ft, self.combo_preset, SETTINGS_TOOLTIPS["combo_preset"])
        set_row_tooltip(ft, self.combo_engine, SETTINGS_TOOLTIPS["engine"])
        lay.addWidget(g_top)

        # ---- Standard Image Controls ----
        g_img = QGroupBox("Images")
        set_tooltip(g_img, SETTINGS_TOOLTIPS["g_img_std"])
        fi = QFormLayout(g_img)
        fi.setContentsMargins(8, 8, 8, 8)
        _configure_form(fi)

        self.chk_downsample = QCheckBox("Enable image downsampling")
        set_tooltip(self.chk_downsample, SETTINGS_TOOLTIPS["chk_downsample"])

        self.spin_color_dpi = QSpinBox()
        self.spin_color_dpi.setRange(36, 1200)
        self.spin_color_dpi.setSingleStep(10)
        self.spin_color_dpi.setSuffix(" DPI")

        self.combo_img_codec = QComboBox()
        self.combo_img_codec.addItem("Auto (Photo JPEG / UI Indexed Shootout)", ImageCodec.AUTO)
        self.combo_img_codec.addItem("JPEG (/DCTDecode Progressive)", ImageCodec.JPEG)
        self.combo_img_codec.addItem("JPEG 2000 (/JPXDecode)", ImageCodec.JPX)
        self.combo_img_codec.addItem("Indexed Flate (UI / Diagrams)", ImageCodec.INDEXED_FLATE)
        self.combo_img_codec.addItem("Flate / Lossless (PNG Predictor 15)", ImageCodec.FLATE)
        self.combo_img_codec.addItem("JBIG2", ImageCodec.JBIG2)
        set_combo_item_tooltips(self.combo_img_codec, IMAGE_CODEC_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_img_codec, min_chars=8)

        q_row, self.slider_quality, self.spin_quality = _make_slider_row(1, 100, 75, spin_width=44)

        self.spin_ssim_floor = QDoubleSpinBox()
        self.spin_ssim_floor.setRange(0.0, 0.99)
        self.spin_ssim_floor.setSingleStep(0.02)
        self.spin_ssim_floor.setDecimals(2)
        self.spin_ssim_floor.setSpecialValueText("Off (Fixed)")

        self.combo_color_conv = QComboBox()
        self.combo_color_conv.addItem("Original (Unchanged)", ColorConversion.ORIGINAL)
        self.combo_color_conv.addItem("Convert to sRGB", ColorConversion.SRGB)
        self.combo_color_conv.addItem("Convert to Grayscale", ColorConversion.GRAYSCALE)
        self.combo_color_conv.addItem("Convert to Monochrome B&W", ColorConversion.MONOCHROME)
        set_combo_item_tooltips(self.combo_color_conv, COLOR_CONV_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_color_conv, min_chars=8)

        self.chk_auto_gray = QCheckBox("Auto-demote neutral RGB to Grayscale")
        set_tooltip(self.chk_auto_gray, SETTINGS_TOOLTIPS["chk_auto_gray"])

        fi.addRow(self.chk_downsample)
        fi.addRow("Image DPI:", self.spin_color_dpi)
        fi.addRow("Codec:", self.combo_img_codec)
        fi.addRow("Quality:", q_row)
        fi.addRow("SSIM Floor:", self.spin_ssim_floor)
        fi.addRow("Color:", self.combo_color_conv)
        fi.addRow(self.chk_auto_gray)

        set_row_tooltip(fi, self.spin_color_dpi, SETTINGS_TOOLTIPS["color_dpi"])
        set_row_tooltip(fi, self.combo_img_codec, SETTINGS_TOOLTIPS["img_codec"])
        set_row_tooltip(fi, q_row, SETTINGS_TOOLTIPS["quality"])
        set_row_tooltip(fi, self.spin_ssim_floor, SETTINGS_TOOLTIPS["ssim_floor"])
        set_row_tooltip(fi, self.combo_color_conv, SETTINGS_TOOLTIPS["color_conv"])
        lay.addWidget(g_img)

        # ---- Acrobat-Max Hybrid Controls ----
        self.group_hybrid = QGroupBox("Acrobat-Max (1-Bit, MRC && Photos)")
        set_tooltip(self.group_hybrid, SETTINGS_TOOLTIPS["g_bin"])
        fh = QFormLayout(self.group_hybrid)
        fh.setContentsMargins(8, 8, 8, 8)
        _configure_form(fh)

        self.combo_mono_mode = QComboBox()
        self.combo_mono_mode.addItem("Auto (Intelligent)", MonoConversionMode.AUTO)
        self.combo_mono_mode.addItem("Force All Scans", MonoConversionMode.FORCE_ALL_SCANS)
        self.combo_mono_mode.addItem("Off (Keep Color/Gray)", MonoConversionMode.OFF)
        set_combo_item_tooltips(self.combo_mono_mode, MONO_MODE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_mono_mode, min_chars=8)

        self.combo_mono_codec = QComboBox()
        self.combo_mono_codec.addItem("Auto (Smart 1-Bit)", MonoCodec.AUTO)
        self.combo_mono_codec.addItem("JBIG2", MonoCodec.JBIG2)
        self.combo_mono_codec.addItem("CCITT Group 4 Only", MonoCodec.CCITT)
        set_combo_item_tooltips(self.combo_mono_codec, MONO_CODEC_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_mono_codec, min_chars=8)

        self.spin_text_dpi = QSpinBox()
        self.spin_text_dpi.setRange(150, 600)
        self.spin_text_dpi.setSingleStep(50)
        self.spin_text_dpi.setSuffix(" DPI")

        self.combo_bin_method = QComboBox()
        self.combo_bin_method.addItem("Auto (Sauvola / Otsu)", BinarizeMethod.AUTO)
        self.combo_bin_method.addItem("Sauvola (Local Adaptive)", BinarizeMethod.SAUVOLA)
        self.combo_bin_method.addItem("Otsu (Global)", BinarizeMethod.OTSU)
        self.combo_bin_method.addItem("Fixed Threshold", BinarizeMethod.FIXED)
        set_combo_item_tooltips(self.combo_bin_method, BINARIZE_METHOD_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_bin_method, min_chars=8)

        ft_row, self.slider_fixed_thresh, self.spin_fixed_thresh = _make_slider_row(
            20, 240, 160, spin_width=44
        )
        bias_row, self.slider_darkness, self.spin_darkness = _make_slider_row(
            -100, 100, 0, suffix="%", signed=True, spin_width=50
        )
        hp_row, self.slider_halftone, self.spin_halftone = _make_slider_row(
            0, 100, 55, suffix="%", spin_width=46
        )

        self.combo_mixed_mode = QComboBox()
        self.combo_mixed_mode.addItem("Auto (Hybrid MRC / ROI Cutout)", MixedPageMode.AUTO)
        self.combo_mixed_mode.addItem("Hybrid 2/3-Layer MRC", MixedPageMode.MRC)
        self.combo_mixed_mode.addItem("1-Bit Base + Photo ROI Cutouts", MixedPageMode.ROI_CUTOUT)
        self.combo_mixed_mode.addItem("Off (Whole-Page Photo)", MixedPageMode.OFF)
        set_combo_item_tooltips(self.combo_mixed_mode, MIXED_MODE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_mixed_mode, min_chars=8)

        self.spin_mrc_bg_dpi = QSpinBox()
        self.spin_mrc_bg_dpi.setRange(72, 250)
        self.spin_mrc_bg_dpi.setSingleStep(10)
        self.spin_mrc_bg_dpi.setSuffix(" DPI")

        self.spin_photo_dpi = QSpinBox()
        self.spin_photo_dpi.setRange(72, 300)
        self.spin_photo_dpi.setSingleStep(10)
        self.spin_photo_dpi.setSuffix(" DPI")

        self.combo_photo_codec = QComboBox()
        self.combo_photo_codec.addItem("JPEG 2000 (/JPXDecode)", PhotoCodec.JPX)
        self.combo_photo_codec.addItem("JPEG (/DCTDecode)", PhotoCodec.JPEG)
        set_combo_item_tooltips(self.combo_photo_codec, PHOTO_CODEC_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_photo_codec, min_chars=8)

        pq_row, self.slider_photo_quality, self.spin_photo_quality = _make_slider_row(
            1, 100, 70, spin_width=44
        )

        fh.addRow("1-Bit Mode:", self.combo_mono_mode)
        fh.addRow("1-Bit Codec:", self.combo_mono_codec)
        fh.addRow("Text DPI:", self.spin_text_dpi)
        fh.addRow("Binarize:", self.combo_bin_method)
        fh.addRow("Fixed Thr:", ft_row)
        fh.addRow("Darkness:", bias_row)
        fh.addRow("Photo Prot:", hp_row)
        fh.addRow("Mixed Mode:", self.combo_mixed_mode)
        fh.addRow("MRC BG DPI:", self.spin_mrc_bg_dpi)
        fh.addRow("Photo DPI:", self.spin_photo_dpi)
        fh.addRow("Photo Codec:", self.combo_photo_codec)
        fh.addRow("Photo Qual:", pq_row)

        set_row_tooltip(fh, self.combo_mono_mode, SETTINGS_TOOLTIPS["mono_mode"])
        set_row_tooltip(fh, self.combo_mono_codec, SETTINGS_TOOLTIPS["mono_codec"])
        set_row_tooltip(fh, self.spin_text_dpi, SETTINGS_TOOLTIPS["text_dpi"])
        set_row_tooltip(fh, self.combo_bin_method, SETTINGS_TOOLTIPS["bin_method"])
        set_row_tooltip(fh, ft_row, SETTINGS_TOOLTIPS["fixed_thresh"])
        set_row_tooltip(fh, bias_row, SETTINGS_TOOLTIPS["darkness_bias"])
        set_row_tooltip(fh, hp_row, SETTINGS_TOOLTIPS["halftone_protect"])
        set_row_tooltip(fh, self.combo_mixed_mode, SETTINGS_TOOLTIPS["mixed_mode"])
        set_row_tooltip(fh, self.spin_mrc_bg_dpi, SETTINGS_TOOLTIPS["mrc_bg_dpi"])
        set_row_tooltip(fh, self.spin_photo_dpi, SETTINGS_TOOLTIPS["photo_dpi"])
        set_row_tooltip(fh, self.combo_photo_codec, SETTINGS_TOOLTIPS["photo_codec"])
        set_row_tooltip(fh, pq_row, SETTINGS_TOOLTIPS["photo_quality"])
        lay.addWidget(self.group_hybrid)
        lay.addStretch()

        outer.addWidget(_wrap_scroll(inner))

        self.set_presets(self._presets)
        self._connect_signals()

    def set_presets(self, presets: list[Preset]) -> None:
        self._presets = list(presets)
        cur_id = self.combo_preset.currentData()
        self._loading = True
        try:
            self.combo_preset.clear()
            for idx, p in enumerate(self._presets):
                label = p.name if p.builtin else f"{p.name} (Custom)"
                self.combo_preset.addItem(label, p.id)
                self.combo_preset.setItemData(idx, build_preset_tooltip(p), Qt.ItemDataRole.ToolTipRole)
            _make_combo_compact(self.combo_preset, min_chars=8)
            if cur_id:
                self._set_combo(self.combo_preset, cur_id)
        finally:
            self._loading = False

    def set_edit_scope(self, scope: str) -> None:
        self._loading = True
        try:
            self._set_combo(self.combo_edit_scope, "file" if scope == "file" else "global")
        finally:
            self._loading = False

    def edit_scope(self) -> str:
        return str(self.combo_edit_scope.currentData() or "global")

    def _connect_signals(self) -> None:
        self.combo_edit_scope.currentIndexChanged.connect(self._on_scope_changed)
        self.combo_preset.currentIndexChanged.connect(self._on_preset_changed)
        for combo in (
            self.combo_engine,
            self.combo_img_codec,
            self.combo_color_conv,
            self.combo_mono_mode,
            self.combo_mono_codec,
            self.combo_bin_method,
            self.combo_mixed_mode,
            self.combo_photo_codec,
        ):
            combo.currentIndexChanged.connect(self._on_control_edited)
        for spin in (
            self.spin_color_dpi,
            self.spin_ssim_floor,
            self.spin_text_dpi,
            self.spin_mrc_bg_dpi,
            self.spin_photo_dpi,
        ):
            spin.valueChanged.connect(self._on_control_edited)
        for slider in (
            self.slider_quality,
            self.slider_fixed_thresh,
            self.slider_darkness,
            self.slider_halftone,
            self.slider_photo_quality,
        ):
            slider.valueChanged.connect(self._on_control_edited)
        for chk in (self.chk_downsample, self.chk_auto_gray):
            chk.toggled.connect(self._on_control_edited)

    @staticmethod
    def _set_combo(combo: QComboBox, value: object) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def _sync_enabled(self) -> None:
        is_acrobat = (self.combo_engine.currentData() or EngineKind.AUTO) == EngineKind.ACROBAT_MAX
        self.group_hybrid.setEnabled(is_acrobat)
        self.spin_color_dpi.setEnabled(self.chk_downsample.isChecked())
        bin_fixed = is_acrobat and (self.combo_bin_method.currentData() == BinarizeMethod.FIXED)
        self.slider_fixed_thresh.setEnabled(bin_fixed)
        self.spin_fixed_thresh.setEnabled(bin_fixed)
        mrc_on = is_acrobat and (self.combo_mixed_mode.currentData() != MixedPageMode.OFF)
        self.spin_mrc_bg_dpi.setEnabled(mrc_on)

    def load_settings(self, s: CompressionSettings) -> None:
        self._base_settings = s.clone()
        self._loading = True
        try:
            self._set_combo(self.combo_preset, s.preset_id)
            self._set_combo(self.combo_engine, s.engine)
            self.chk_downsample.setChecked(s.images.enable_downsample)
            self.spin_color_dpi.setValue(s.images.color_dpi)
            self._set_combo(self.combo_img_codec, s.images.codec)
            self.slider_quality.setValue(s.images.quality)
            self.spin_ssim_floor.setValue(s.images.ssim_floor)
            self._set_combo(self.combo_color_conv, s.images.color_conversion)
            self.chk_auto_gray.setChecked(s.images.auto_grayscale_neutral)

            self._set_combo(self.combo_mono_mode, s.mono.mode)
            self._set_combo(self.combo_mono_codec, s.mono.mono_codec)
            self.spin_text_dpi.setValue(s.mono.text_dpi)
            self._set_combo(self.combo_bin_method, s.mono.binarize_method)
            self.slider_fixed_thresh.setValue(s.mono.fixed_threshold)
            self.slider_darkness.setValue(int(round(s.mono.darkness_bias * 100)))
            self.slider_halftone.setValue(int(round(s.mono.halftone_protection * 100)))
            self._set_combo(self.combo_mixed_mode, s.mono.mixed_mode)
            self.spin_mrc_bg_dpi.setValue(s.mono.mrc_bg_dpi)
            self.spin_photo_dpi.setValue(s.mono.photo_dpi)
            self._set_combo(self.combo_photo_codec, s.mono.photo_codec)
            self.slider_photo_quality.setValue(s.mono.photo_quality)
            self._sync_enabled()
        finally:
            self._loading = False

    def collect_merged_settings(self) -> CompressionSettings:
        s = self._base_settings.clone()
        s.engine = EngineKind(self.combo_engine.currentData() or EngineKind.AUTO)
        s.images.enable_downsample = self.chk_downsample.isChecked()
        new_dpi = int(self.spin_color_dpi.value())
        if new_dpi != s.images.color_dpi:
            s.images.color_dpi = new_dpi
            s.images.gray_dpi = new_dpi
            s.images.color_threshold_dpi = max(new_dpi, int(round(new_dpi * 1.5)))
            s.images.gray_threshold_dpi = max(new_dpi, int(round(new_dpi * 1.5)))
        s.images.codec = ImageCodec(self.combo_img_codec.currentData() or ImageCodec.AUTO)
        s.images.quality = int(self.slider_quality.value())
        s.images.ssim_floor = float(self.spin_ssim_floor.value())
        s.images.color_conversion = ColorConversion(
            self.combo_color_conv.currentData() or ColorConversion.ORIGINAL
        )
        s.images.auto_grayscale_neutral = self.chk_auto_gray.isChecked()

        s.mono.mode = MonoConversionMode(self.combo_mono_mode.currentData() or MonoConversionMode.AUTO)
        s.mono.mono_codec = MonoCodec(self.combo_mono_codec.currentData() or MonoCodec.AUTO)
        s.mono.text_dpi = int(self.spin_text_dpi.value())
        s.mono.binarize_method = BinarizeMethod(
            self.combo_bin_method.currentData() or BinarizeMethod.AUTO
        )
        s.mono.fixed_threshold = int(self.slider_fixed_thresh.value())
        s.mono.darkness_bias = self.slider_darkness.value() / 100.0
        s.mono.halftone_protection = self.slider_halftone.value() / 100.0
        s.mono.mixed_mode = MixedPageMode(self.combo_mixed_mode.currentData() or MixedPageMode.AUTO)
        s.mono.mrc_bg_dpi = int(self.spin_mrc_bg_dpi.value())
        s.mono.photo_dpi = int(self.spin_photo_dpi.value())
        s.mono.photo_codec = PhotoCodec(self.combo_photo_codec.currentData() or PhotoCodec.JPX)
        s.mono.photo_quality = int(self.slider_photo_quality.value())
        self._base_settings = s.clone()
        return s

    def _on_scope_changed(self) -> None:
        if self._loading:
            return
        self.edit_scope_changed.emit(self.edit_scope())

    def _on_preset_changed(self) -> None:
        if self._loading:
            return
        pid = self.combo_preset.currentData()
        if not pid:
            return
        for p in self._presets:
            if p.id == pid:
                self.load_settings(p.settings)
                self.preset_selected.emit(str(pid))
                self.settings_edited.emit(p.settings.clone())
                return

    def _on_control_edited(self, *_args: object) -> None:
        if self._loading:
            return
        self._sync_enabled()
        self.settings_edited.emit(self.collect_merged_settings())


class InspectorDialog(QDialog):
    """Before/After Size Breakdown & Interactive Visual Diff Inspector with Live Tuning, PDF Switcher, and Per-Page Overrides."""

    overrides_updated = Signal(str, dict)  # (job_id, page_overrides)
    file_override_updated = Signal(str, object, str)  # (job_id, CompressionSettings | None, override_label)
    settings_edited = Signal(object)  # CompressionSettings
    preset_selected = Signal(str)  # preset_id
    active_job_changed = Signal(str)  # job_id
    open_pdf_requested = Signal(str)  # file_path
    compress_job_requested = Signal(str)  # job_id

    def __init__(
        self,
        job: JobItem,
        settings: CompressionSettings,
        tool_paths: ToolPaths,
        parent: QWidget | None = None,
        *,
        jobs: list[JobItem] | None = None,
        presets: list[Preset] | None = None,
    ) -> None:
        super().__init__(parent)
        self.job = job
        self._jobs: list[JobItem] = list(jobs) if jobs else [job]
        if not any(j.id == job.id for j in self._jobs):
            self._jobs.insert(0, job)
        self._global_settings = settings.clone()
        self.settings = (
            job.settings_override.clone()
            if job.settings_override is not None
            else settings.clone()
        )
        self.tool_paths = tool_paths
        self.overrides: dict[int, PageOverride] = dict(job.page_overrides)
        self._classifications: dict[int, PageClassification] = {}
        self._populate_initial_classifications(job)

        self._generation = 0
        self._preview_req_id = 0
        self._before_doc: fitz.Document | None = None
        self._after_doc: fitz.Document | None = None
        self._preview_doc: fitz.Document | None = None
        self._preview_page_index: int = -1
        self._pinned_doc: fitz.Document | None = None
        self._pinned_page_index: int = -1
        self._pinned_desc: str = ""
        self._last_render_dpi: int = 150
        self._before_bd: SizeBreakdown | None = None
        self._after_bd: SizeBreakdown | None = None
        self._last_estimate: SizeEstimate | None = None
        self._analyze_worker: _AnalyzeWorker | None = None
        self._preview_worker: _SinglePagePreviewWorker | None = None
        self._estimate_worker: _EstimateWorker | None = None
        self._retired_workers: list[QThread] = []
        self._pending_preview: bool = False
        self._closing: bool = False
        self._updating_file_combo = False
        self._updating_filter_combo = False

        # Debounce timer for live Auto-Update Preview
        self._auto_preview_timer = QTimer(self)
        self._auto_preview_timer.setSingleShot(True)
        self._auto_preview_timer.setInterval(400)
        self._auto_preview_timer.timeout.connect(self._run_quick_preview)

        # Debounce timer for zoom-aware high-DPI re-render
        self._zoom_rerender_timer = QTimer(self)
        self._zoom_rerender_timer.setSingleShot(True)
        self._zoom_rerender_timer.setInterval(180)
        self._zoom_rerender_timer.timeout.connect(self._maybe_rerender_for_zoom)

        self.setWindowTitle(f"PDF Inspector — {Path(job.input_path).name}")
        self.resize(1200, 780)

        root = QVBoxLayout(self)
        root.setSpacing(6)

        root.addLayout(self._build_file_switcher_bar())
        root.addWidget(self._build_estimate_bar())

        # Main splitter: Left = Inspector Tabs, Right = Collapsible Live Settings Drawer
        self._main_splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_visual_tab(), "Visual Compare && Per-Page Overrides")
        self.tabs.addTab(self._build_breakdown_tab(), "Size Breakdown")
        self.tabs.tabBar().setToolTipDuration(TOOLTIP_PERSIST_MS)
        for idx, tip in INSPECTOR_TAB_TOOLTIPS.items():
            self.tabs.setTabToolTip(idx, tip)
        self._main_splitter.addWidget(self.tabs)

        self.live_drawer = _LiveTuningDrawer(presets or build_builtin_presets())
        self.live_drawer.set_edit_scope("file" if job.settings_override is not None else "global")
        self.live_drawer.load_settings(self.settings)
        self.live_drawer.settings_edited.connect(self._on_drawer_settings_edited)
        self.live_drawer.preset_selected.connect(self._on_drawer_preset_selected)
        self.live_drawer.edit_scope_changed.connect(self._on_drawer_scope_changed)
        self.live_drawer.setVisible(False)
        self._main_splitter.addWidget(self.live_drawer)
        self._main_splitter.setStretchFactor(0, 4)
        self._main_splitter.setStretchFactor(1, 1)
        root.addWidget(self._main_splitter, stretch=1)

        footer = QHBoxLayout()
        self.lbl_footer_status = QLabel("")
        self.lbl_footer_status.setObjectName("MutedLabel")
        self.btn_compress_now = QPushButton("Compress This PDF")
        self.btn_compress_now.setObjectName("PrimaryButton")
        set_tooltip(self.btn_compress_now, INSPECTOR_TOOLTIPS["btn_compress_now"])
        self.btn_compress_now.clicked.connect(lambda: self.compress_job_requested.emit(self.job.id))
        btn_close = QPushButton("Close")
        set_tooltip(btn_close, INSPECTOR_TOOLTIPS["btn_close"])
        btn_close.clicked.connect(self.close)
        footer.addWidget(self.lbl_footer_status, stretch=1)
        footer.addWidget(self.btn_compress_now)
        footer.addWidget(btn_close)
        root.addLayout(footer)

        self._refresh_file_combo()
        self._open_documents()
        self._start_analysis()
        self._load_current_page(reset_view=True)

    # ------------------------------------------------------------------
    # Header & Tab Builders
    # ------------------------------------------------------------------

    def _build_file_switcher_bar(self) -> QHBoxLayout:
        hl = QHBoxLayout()
        hl.setSpacing(6)

        lbl_file = QLabel("PDF:")
        set_tooltip(lbl_file, INSPECTOR_TOOLTIPS["combo_file"])
        hl.addWidget(lbl_file)

        self.btn_prev_file = QPushButton("◀")
        self.btn_prev_file.setObjectName("IconBtn")
        self.btn_prev_file.setFixedSize(26, 26)
        set_tooltip(self.btn_prev_file, INSPECTOR_TOOLTIPS["btn_prev_file"])
        self.btn_prev_file.clicked.connect(lambda: self._step_file(-1))
        hl.addWidget(self.btn_prev_file)

        self.btn_next_file = QPushButton("▶")
        self.btn_next_file.setObjectName("IconBtn")
        self.btn_next_file.setFixedSize(26, 26)
        set_tooltip(self.btn_next_file, INSPECTOR_TOOLTIPS["btn_next_file"])
        self.btn_next_file.clicked.connect(lambda: self._step_file(1))
        hl.addWidget(self.btn_next_file)

        self.combo_file = QComboBox()
        _make_combo_compact(self.combo_file, min_chars=14)
        set_tooltip(self.combo_file, INSPECTOR_TOOLTIPS["combo_file"])
        self.combo_file.currentIndexChanged.connect(self._on_file_combo_changed)
        hl.addWidget(self.combo_file, stretch=1)

        self.btn_open_pdf = QPushButton("Open PDF...")
        self.btn_open_pdf.setFixedHeight(26)
        set_tooltip(self.btn_open_pdf, INSPECTOR_TOOLTIPS["btn_open_pdf"])
        self.btn_open_pdf.clicked.connect(self._on_open_pdf_clicked)
        hl.addWidget(self.btn_open_pdf)

        self.btn_live_settings = QPushButton("Live Settings ▸")
        self.btn_live_settings.setCheckable(True)
        self.btn_live_settings.setChecked(False)
        self.btn_live_settings.setFixedHeight(26)
        set_tooltip(self.btn_live_settings, INSPECTOR_TOOLTIPS["btn_live_settings"])
        self.btn_live_settings.toggled.connect(self._on_live_drawer_toggled)
        hl.addWidget(self.btn_live_settings)
        return hl

    def _build_estimate_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("EstimateBar")
        hl = QHBoxLayout(bar)
        hl.setContentsMargins(10, 6, 10, 6)
        hl.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        self.lbl_estimate_summary = QLabel(
            "Output Size Estimate: Click 'Estimate Output Size' to project compressed size using sampled pages."
        )
        self.lbl_estimate_summary.setWordWrap(True)
        set_tooltip(self.lbl_estimate_summary, INSPECTOR_TOOLTIPS["estimate_summary"])
        text_col.addWidget(self.lbl_estimate_summary)

        self.lbl_estimate_detail = QLabel("")
        self.lbl_estimate_detail.setObjectName("MutedLabel")
        self.lbl_estimate_detail.setWordWrap(True)
        self.lbl_estimate_detail.setVisible(False)
        set_tooltip(self.lbl_estimate_detail, INSPECTOR_TOOLTIPS["estimate_summary"])
        text_col.addWidget(self.lbl_estimate_detail)

        hl.addLayout(text_col, stretch=1)

        self.combo_estimate_mode = QComboBox()
        self.combo_estimate_mode.addItem("Fast (5p)", "fast")
        self.combo_estimate_mode.addItem("Balanced (12p)", "balanced")
        self.combo_estimate_mode.addItem("Exact (All)", "exact")
        set_tooltip(self.combo_estimate_mode, INSPECTOR_TOOLTIPS["combo_estimate_mode"])
        set_combo_item_tooltips(self.combo_estimate_mode, ESTIMATE_MODE_ITEM_TOOLTIPS)
        self.combo_estimate_mode.setFixedWidth(122)
        hl.addWidget(self.combo_estimate_mode)

        self.btn_estimate = QPushButton("Estimate Output Size")
        self.btn_estimate.setObjectName("PrimaryButton")
        set_tooltip(self.btn_estimate, INSPECTOR_TOOLTIPS["btn_estimate"])
        self.btn_estimate.clicked.connect(self._on_estimate_clicked)
        hl.addWidget(self.btn_estimate)
        return bar

    def _build_visual_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(6)

        # Row 1: Navigation, Zoom, View Mode, Diff Gain, Render DPI, OCR Overlay, Pin A, Hold Original
        bar1 = QHBoxLayout()
        bar1.setSpacing(5)
        self.btn_prev = QPushButton("◀ Prev")
        self.btn_prev.setFixedHeight(26)
        set_tooltip(self.btn_prev, INSPECTOR_TOOLTIPS["btn_prev"])
        self.spin_page = QSpinBox()
        self.spin_page.setMinimum(1)
        self.spin_page.setPrefix("Page ")
        set_tooltip(self.spin_page, INSPECTOR_TOOLTIPS["spin_page"])
        self.lbl_total_pages = QLabel("/ 1")
        set_tooltip(self.lbl_total_pages, INSPECTOR_TOOLTIPS["spin_page"])
        self.btn_next = QPushButton("Next ▶")
        self.btn_next.setFixedHeight(26)
        set_tooltip(self.btn_next, INSPECTOR_TOOLTIPS["btn_next"])

        self.btn_prev.clicked.connect(lambda: self._step_filtered_page(-1))
        self.btn_next.clicked.connect(lambda: self._step_filtered_page(1))
        self.spin_page.valueChanged.connect(self._on_page_spin_changed)

        bar1.addWidget(self.btn_prev)
        bar1.addWidget(self.spin_page)
        bar1.addWidget(self.lbl_total_pages)
        bar1.addWidget(self.btn_next)
        bar1.addSpacing(6)

        zoom_specs = (
            ("Fit", None, "zoom_fit"),
            ("100%", 1.0, "zoom_100"),
            ("200%", 2.0, "zoom_200"),
            ("400%", 4.0, "zoom_400"),
        )
        for label, z, tip_key in zoom_specs:
            b = QPushButton(label)
            b.setFixedHeight(26)
            set_tooltip(b, INSPECTOR_TOOLTIPS[tip_key])
            if z is None:
                b.clicked.connect(lambda _=False: self.canvas.set_zoom_fit())
            else:
                b.clicked.connect(lambda _=False, val=z: self.canvas.set_zoom_factor(val))
            bar1.addWidget(b)

        bar1.addSpacing(6)
        self.combo_view_mode = QComboBox()
        self.combo_view_mode.addItem("Split Curtain", "split")
        self.combo_view_mode.addItem("Side-by-Side", "side_by_side")
        self.combo_view_mode.addItem("Diff Heatmap", "diff")
        set_tooltip(self.combo_view_mode, INSPECTOR_TOOLTIPS["combo_view_mode"])
        set_combo_item_tooltips(self.combo_view_mode, VIEW_MODE_ITEM_TOOLTIPS)
        self.combo_view_mode.currentIndexChanged.connect(self._on_view_mode_changed)
        bar1.addWidget(self.combo_view_mode)

        self.combo_diff_gain = QComboBox()
        self.combo_diff_gain.addItem("1×", 1)
        self.combo_diff_gain.addItem("4×", 4)
        self.combo_diff_gain.addItem("10×", 10)
        self.combo_diff_gain.setCurrentIndex(1)
        self.combo_diff_gain.setFixedWidth(56)
        set_tooltip(self.combo_diff_gain, INSPECTOR_TOOLTIPS["combo_diff_gain"])
        set_combo_item_tooltips(self.combo_diff_gain, DIFF_GAIN_ITEM_TOOLTIPS)
        self.combo_diff_gain.currentIndexChanged.connect(self._on_diff_gain_changed)
        self.combo_diff_gain.setVisible(False)
        bar1.addWidget(self.combo_diff_gain)

        self.combo_render_dpi = QComboBox()
        self.combo_render_dpi.addItem("Auto DPI", 0)
        self.combo_render_dpi.addItem("150 DPI", 150)
        self.combo_render_dpi.addItem("225 DPI", 225)
        self.combo_render_dpi.addItem("300 DPI", 300)
        set_tooltip(self.combo_render_dpi, INSPECTOR_TOOLTIPS["combo_render_dpi"])
        set_combo_item_tooltips(self.combo_render_dpi, RENDER_DPI_ITEM_TOOLTIPS)
        self.combo_render_dpi.currentIndexChanged.connect(lambda _: self._load_current_page(reset_view=False))
        bar1.addWidget(self.combo_render_dpi)

        self.btn_ocr_overlay = QPushButton("OCR")
        self.btn_ocr_overlay.setCheckable(True)
        self.btn_ocr_overlay.setFixedHeight(26)
        set_tooltip(self.btn_ocr_overlay, INSPECTOR_TOOLTIPS["btn_ocr_overlay"])
        self.btn_ocr_overlay.toggled.connect(self._on_ocr_overlay_toggled)
        bar1.addWidget(self.btn_ocr_overlay)

        self.btn_pin_baseline = QPushButton("Pin A")
        self.btn_pin_baseline.setCheckable(True)
        self.btn_pin_baseline.setFixedHeight(26)
        set_tooltip(self.btn_pin_baseline, INSPECTOR_TOOLTIPS["btn_pin_baseline"])
        self.btn_pin_baseline.toggled.connect(self._on_pin_baseline_toggled)
        bar1.addWidget(self.btn_pin_baseline)

        self.btn_hold_orig = QPushButton("Hold Orig")
        self.btn_hold_orig.setFixedHeight(26)
        set_tooltip(self.btn_hold_orig, INSPECTOR_TOOLTIPS["btn_hold_orig"])
        self.btn_hold_orig.pressed.connect(lambda: self.canvas.set_hold_original(True))
        self.btn_hold_orig.released.connect(lambda: self.canvas.set_hold_original(False))
        bar1.addWidget(self.btn_hold_orig)
        bar1.addStretch()

        lay.addLayout(bar1)

        # Row 2: Classification + Page Metrics + Page Filter + Per-Page Override + Bulk/Clear + Auto-Preview + Preview
        bar2 = QHBoxLayout()
        bar2.setSpacing(6)
        self.lbl_page_badge = QLabel("Classifying...")
        self.lbl_page_badge.setObjectName("BadgeLabel")

        self.lbl_cls_caption = QLabel("Class:")
        bar2.addWidget(self.lbl_cls_caption)
        bar2.addWidget(self.lbl_page_badge)

        self.lbl_page_metrics = QLabel("")
        self.lbl_page_metrics.setObjectName("MutedLabel")
        set_tooltip(self.lbl_page_metrics, INSPECTOR_TOOLTIPS["lbl_page_metrics"])
        bar2.addWidget(self.lbl_page_metrics)
        bar2.addSpacing(4)

        lbl_filt = QLabel("Filter:")
        set_tooltip(lbl_filt, INSPECTOR_TOOLTIPS["combo_page_filter"])
        bar2.addWidget(lbl_filt)
        self.combo_page_filter = QComboBox()
        self._init_page_filter_items()
        set_tooltip(self.combo_page_filter, INSPECTOR_TOOLTIPS["combo_page_filter"])
        set_combo_item_tooltips(self.combo_page_filter, PAGE_FILTER_ITEM_TOOLTIPS)
        self.combo_page_filter.currentIndexChanged.connect(self._on_page_filter_changed)
        bar2.addWidget(self.combo_page_filter)
        bar2.addSpacing(4)

        lbl_ov = QLabel("Override:")
        set_tooltip(lbl_ov, INSPECTOR_TOOLTIPS["combo_override"])
        bar2.addWidget(lbl_ov)
        self.combo_override = QComboBox()
        self.combo_override.addItem("Auto", PageOverride.AUTO)
        self.combo_override.addItem("Force 1-Bit JBIG2", PageOverride.FORCE_1BIT)
        self.combo_override.addItem("Force 1-Bit CCITT G4", PageOverride.FORCE_1BIT_CCITT)
        self.combo_override.addItem("Force Hybrid MRC", PageOverride.FORCE_MRC)
        self.combo_override.addItem("Force Grayscale", PageOverride.FORCE_GRAYSCALE)
        self.combo_override.addItem("Force Color", PageOverride.FORCE_COLOR)
        set_tooltip(self.combo_override, INSPECTOR_TOOLTIPS["combo_override"])
        set_combo_item_tooltips(self.combo_override, OVERRIDE_ITEM_TOOLTIPS)
        self.combo_override.currentIndexChanged.connect(self._on_override_changed)
        bar2.addWidget(self.combo_override)

        self.btn_bulk_override = QPushButton("Range...")
        self.btn_bulk_override.setFixedHeight(26)
        set_tooltip(self.btn_bulk_override, INSPECTOR_TOOLTIPS["btn_bulk_override"])
        self.btn_bulk_override.clicked.connect(self._on_bulk_override_clicked)
        bar2.addWidget(self.btn_bulk_override)

        self.btn_clear_overrides = QPushButton("Clear")
        self.btn_clear_overrides.setFixedHeight(26)
        set_tooltip(self.btn_clear_overrides, INSPECTOR_TOOLTIPS["btn_clear_overrides"])
        self.btn_clear_overrides.clicked.connect(self._on_clear_overrides_clicked)
        bar2.addWidget(self.btn_clear_overrides)

        bar2.addStretch()

        self.chk_auto_preview = QCheckBox("Auto Preview")
        self.chk_auto_preview.setChecked(True)
        set_tooltip(self.chk_auto_preview, INSPECTOR_TOOLTIPS["chk_auto_preview"])
        bar2.addWidget(self.chk_auto_preview)

        self.btn_quick_preview = QPushButton("Preview Page")
        self.btn_quick_preview.setObjectName("PrimaryButton")
        self.btn_quick_preview.setFixedHeight(26)
        set_tooltip(self.btn_quick_preview, INSPECTOR_TOOLTIPS["btn_quick_preview"])
        self.btn_quick_preview.clicked.connect(self._run_quick_preview)
        bar2.addWidget(self.btn_quick_preview)

        lay.addLayout(bar2)

        self.canvas = VisualCompareCanvas()
        self.canvas.zoom_changed.connect(self._on_canvas_zoom_changed)
        lay.addWidget(self.canvas, stretch=1)

        self.lbl_preview_info = QLabel(
            "Tip: Drag curtain handle to compare, drag to pan, Ctrl+Scroll to zoom, Space to peek original, ←/→ for pages, R to preview."
        )
        self.lbl_preview_info.setObjectName("MutedLabel")
        lay.addWidget(self.lbl_preview_info)
        return w

    def _build_breakdown_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        self.hint_frame = QFrame()
        self.hint_frame.setObjectName("NoticeBanner")
        set_tooltip(self.hint_frame, INSPECTOR_TOOLTIPS["hint_banner"])
        hl = QHBoxLayout(self.hint_frame)
        self.lbl_hint = QLabel("Analyzing PDF object graph...")
        self.lbl_hint.setWordWrap(True)
        set_tooltip(self.lbl_hint, INSPECTOR_TOOLTIPS["hint_banner"])
        hl.addWidget(self.lbl_hint)
        lay.addWidget(self.hint_frame)

        self.chart = StackedBarChartWidget()
        lay.addWidget(self.chart)

        self.bd_table = QTableWidget(len(BREAKDOWN_CATEGORIES) + 1, 5)
        self.bd_table.setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.bd_table.viewport().setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.bd_table.horizontalHeader().setToolTipDuration(TOOLTIP_PERSIST_MS)
        self.bd_table.setHorizontalHeaderLabels(["Category", "Before", "Before %", "After", "Delta"])
        for col, tip in BREAKDOWN_HEADER_TOOLTIPS.items():
            hdr_item = self.bd_table.horizontalHeaderItem(col)
            if hdr_item is not None:
                hdr_item.setToolTip(tip)
        self.bd_table.verticalHeader().setVisible(False)
        self.bd_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        hdr = self.bd_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 5):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.bd_table, stretch=1)
        return w

    # ------------------------------------------------------------------
    # Live Sync API (Called by MainWindow)
    # ------------------------------------------------------------------

    def set_jobs(self, jobs: list[JobItem], active_job_id: str | None = None) -> None:
        """Update the list of queued PDFs available in the Inspector's file switcher."""
        self._jobs = list(jobs)
        if not self._jobs:
            self._jobs = [self.job]
        self._refresh_file_combo()
        if active_job_id and active_job_id != self.job.id:
            for j in self._jobs:
                if j.id == active_job_id:
                    self.switch_job(j)
                    return

    def switch_job(self, job: JobItem) -> None:
        """Switch the open Inspector to a different queued PDF without closing the window."""
        if job.id == self.job.id and self._before_doc is not None:
            return
        self._auto_preview_timer.stop()
        self._zoom_rerender_timer.stop()
        self._pending_preview = False
        self._retire_all_workers()
        self._generation += 1
        self._preview_req_id += 1

        self.job = job
        if not any(j.id == job.id for j in self._jobs):
            self._jobs.append(job)
        self.overrides = dict(job.page_overrides)
        self.settings = (
            job.settings_override.clone()
            if job.settings_override is not None
            else self._global_settings.clone()
        )
        self.live_drawer.set_edit_scope("file" if job.settings_override is not None else "global")
        self.live_drawer.load_settings(self.settings)
        self._classifications = {}
        self._populate_initial_classifications(job)
        self._before_bd = None
        self._after_bd = None
        self._last_estimate = None

        self._close_preview_and_pinned_docs()
        self._close_main_docs()

        self.setWindowTitle(f"PDF Inspector — {Path(job.input_path).name}")
        self.lbl_estimate_summary.setText(
            "Output Size Estimate: Click 'Estimate Output Size' to project compressed size using sampled pages."
        )
        self.lbl_estimate_detail.setVisible(False)
        self.lbl_hint.setText("Analyzing PDF object graph...")
        self.chart.set_breakdowns(None, None)
        self.btn_pin_baseline.blockSignals(True)
        self.btn_pin_baseline.setChecked(False)
        self.btn_pin_baseline.setText("Pin A")
        self.btn_pin_baseline.blockSignals(False)

        self._refresh_file_combo()
        self._open_documents()
        self.spin_page.blockSignals(True)
        self.spin_page.setValue(1)
        self.spin_page.blockSignals(False)
        self._update_filter_counts()
        self._start_analysis()
        self._load_current_page(reset_view=True)
        self.active_job_changed.emit(job.id)

    def refresh_job_output(self, job: JobItem) -> None:
        """Reload compressed After document and breakdown when compression finishes on the inspected PDF."""
        if job.id != self.job.id:
            self._refresh_file_combo()
            return
        self.job = job
        if self._after_doc is not None:
            try:
                self._after_doc.close()
            except Exception:
                pass
            self._after_doc = None
        if self._preview_doc is not None:
            try:
                self._preview_doc.close()
            except Exception:
                pass
            self._preview_doc = None
            self._preview_page_index = -1

        if job.output_path and Path(job.output_path).is_file():
            try:
                self._after_doc = fitz.open(job.output_path)
            except Exception:
                self._after_doc = None
        if job.result and job.result.page_classifications:
            for c in job.result.page_classifications:
                self._classifications[c.page_index] = c
        self._update_filter_counts()
        self._start_analysis()
        self._load_current_page(reset_view=False)
        if job.result and job.result.compressed_size > 0:
            self.lbl_footer_status.setText(
                f"Compressed: {format_bytes(job.result.original_size)} -> "
                f"{format_bytes(job.result.compressed_size)} ({job.result.savings_percent:.1f}% saved)"
            )

    def sync_settings_from_main(
        self,
        settings: CompressionSettings,
        presets: list[Preset] | None = None,
        tool_paths: ToolPaths | None = None,
    ) -> None:
        """Receive live global settings updates from MainWindow's SettingsPanel."""
        self._global_settings = settings.clone()
        if tool_paths is not None:
            self.tool_paths = tool_paths
        if presets is not None:
            self.live_drawer.set_presets(presets)
        if self.job.settings_override is not None or self.live_drawer.edit_scope() == "file":
            return
        prev_halftone = self.settings.mono.halftone_protection
        self.settings = settings.clone()
        self.live_drawer.load_settings(self.settings)
        self._on_settings_mutated(
            halftone_changed=(abs(prev_halftone - self.settings.mono.halftone_protection) > 1e-6)
        )

    def sync_job_override_from_main(self, job: JobItem) -> None:
        """Sync when the inspected job's per-file override or page overrides changed on the main screen."""
        if job.id != self.job.id:
            return
        self.job = job
        self.overrides = dict(job.page_overrides)
        prev_halftone = self.settings.mono.halftone_protection
        if job.settings_override is not None:
            self.settings = job.settings_override.clone()
            self.live_drawer.set_edit_scope("file")
        else:
            self.settings = self._global_settings.clone()
            self.live_drawer.set_edit_scope("global")
        self.live_drawer.load_settings(self.settings)
        self._on_settings_mutated(
            halftone_changed=(abs(prev_halftone - self.settings.mono.halftone_protection) > 1e-6)
        )

    def set_compress_busy(self, busy: bool) -> None:
        self.btn_compress_now.setEnabled(not busy)
        self.btn_compress_now.setText("Compressing..." if busy else "Compress This PDF")

    # ------------------------------------------------------------------
    # Internal Helpers & Event Handlers
    # ------------------------------------------------------------------

    def _populate_initial_classifications(self, job: JobItem) -> None:
        if job.result and job.result.page_classifications:
            for c in job.result.page_classifications:
                self._classifications[c.page_index] = c

    def _init_page_filter_items(self) -> None:
        self._updating_filter_combo = True
        try:
            self.combo_page_filter.clear()
            self.combo_page_filter.addItem("All", "all")
            self.combo_page_filter.addItem("Mixed MRC", PageKind.MIXED_SCAN.value)
            self.combo_page_filter.addItem("Color Photo", PageKind.COLOR_PHOTO.value)
            self.combo_page_filter.addItem("Gray Photo", PageKind.GRAYSCALE_PHOTO.value)
            self.combo_page_filter.addItem("1-Bit Text", PageKind.SCANNED_TEXT.value)
            self.combo_page_filter.addItem("Vector", PageKind.BORN_DIGITAL.value)
            self.combo_page_filter.addItem("Overridden", "overridden")
        finally:
            self._updating_filter_combo = False

    def _update_filter_counts(self) -> None:
        total = len(self._before_doc) if self._before_doc is not None else max(1, self.job.page_count)
        counts: dict[str, int] = {
            "all": total,
            PageKind.MIXED_SCAN.value: 0,
            PageKind.COLOR_PHOTO.value: 0,
            PageKind.GRAYSCALE_PHOTO.value: 0,
            PageKind.SCANNED_TEXT.value: 0,
            PageKind.BORN_DIGITAL.value: 0,
            "overridden": len(self.overrides),
        }
        for cls in self._classifications.values():
            key = cls.kind.value
            if key in counts:
                counts[key] += 1
        labels = {
            "all": f"All ({counts['all']})",
            PageKind.MIXED_SCAN.value: f"Mixed MRC ({counts[PageKind.MIXED_SCAN.value]})",
            PageKind.COLOR_PHOTO.value: f"Color Photo ({counts[PageKind.COLOR_PHOTO.value]})",
            PageKind.GRAYSCALE_PHOTO.value: f"Gray Photo ({counts[PageKind.GRAYSCALE_PHOTO.value]})",
            PageKind.SCANNED_TEXT.value: f"1-Bit Text ({counts[PageKind.SCANNED_TEXT.value]})",
            PageKind.BORN_DIGITAL.value: f"Vector ({counts[PageKind.BORN_DIGITAL.value]})",
            "overridden": f"Overridden ({counts['overridden']})",
        }
        self._updating_filter_combo = True
        try:
            for i in range(self.combo_page_filter.count()):
                key = str(self.combo_page_filter.itemData(i))
                if key in labels:
                    self.combo_page_filter.setItemText(i, labels[key])
        finally:
            self._updating_filter_combo = False
        self.btn_clear_overrides.setEnabled(bool(self.overrides))

    def _matching_pages_for_filter(self) -> list[int]:
        total = len(self._before_doc) if self._before_doc is not None else 1
        filt = str(self.combo_page_filter.currentData() or "all")
        if filt == "all":
            return list(range(total))
        if filt == "overridden":
            return sorted(p for p in self.overrides if 0 <= p < total)
        return sorted(
            p for p, cls in self._classifications.items() if 0 <= p < total and cls.kind.value == filt
        )

    def _on_page_filter_changed(self) -> None:
        if self._updating_filter_combo:
            return
        pages = self._matching_pages_for_filter()
        if not pages:
            self.lbl_preview_info.setText("No classified pages match that filter yet.")
            return
        cur = self.spin_page.value() - 1
        if cur not in pages:
            self.spin_page.setValue(pages[0] + 1)

    def _step_filtered_page(self, delta: int) -> None:
        pages = self._matching_pages_for_filter()
        if not pages:
            return
        cur = self.spin_page.value() - 1
        if delta > 0:
            nxt = next((p for p in pages if p > cur), pages[-1])
        else:
            nxt = next((p for p in reversed(pages) if p < cur), pages[0])
        self.spin_page.setValue(nxt + 1)

    def _refresh_file_combo(self) -> None:
        self._updating_file_combo = True
        try:
            self.combo_file.clear()
            sel_idx = 0
            for idx, j in enumerate(self._jobs):
                name = Path(j.input_path).name
                pg_txt = f" ({j.page_count}p)" if j.page_count else ""
                self.combo_file.addItem(f"{name}{pg_txt}", j.id)
                self.combo_file.setItemData(
                    idx,
                    format_tooltip(name, str(j.input_path)),
                    Qt.ItemDataRole.ToolTipRole,
                )
                if j.id == self.job.id:
                    sel_idx = idx
            _make_combo_compact(self.combo_file, min_chars=14)
            self.combo_file.setCurrentIndex(sel_idx)
            multi = len(self._jobs) > 1
            self.btn_prev_file.setEnabled(multi)
            self.btn_next_file.setEnabled(multi)
        finally:
            self._updating_file_combo = False

    def _on_file_combo_changed(self) -> None:
        if self._updating_file_combo:
            return
        jid = self.combo_file.currentData()
        if not jid or jid == self.job.id:
            return
        for j in self._jobs:
            if j.id == jid:
                self.switch_job(j)
                return

    def _step_file(self, delta: int) -> None:
        if len(self._jobs) <= 1:
            return
        cur = self.combo_file.currentIndex()
        nxt = (cur + delta) % len(self._jobs)
        self.combo_file.setCurrentIndex(nxt)

    def _on_open_pdf_clicked(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open PDF in Inspector", "", "PDF Files (*.pdf)")
        if path:
            self.open_pdf_requested.emit(path)

    def _on_live_drawer_toggled(self, checked: bool) -> None:
        self.live_drawer.setVisible(checked)
        self.btn_live_settings.setText("Live Settings ◂" if checked else "Live Settings ▸")

    def _on_drawer_scope_changed(self, scope: str) -> None:
        prev_halftone = self.settings.mono.halftone_protection
        if scope == "file":
            self.job.settings_override = self.settings.clone()
            self.job.override_label = self.job.override_label or "Custom"
            self.file_override_updated.emit(
                self.job.id, self.job.settings_override.clone(), self.job.override_label
            )
            self.lbl_footer_status.setText(
                f"Editing per-file override ({self.job.override_label}) for {Path(self.job.input_path).name}."
            )
        else:
            self.job.settings_override = None
            self.job.override_label = ""
            self.file_override_updated.emit(self.job.id, None, "")
            self.settings = self._global_settings.clone()
            self.live_drawer.load_settings(self.settings)
            self.lbl_footer_status.setText("Switched back to Global Settings.")
            self._on_settings_mutated(
                halftone_changed=(abs(prev_halftone - self.settings.mono.halftone_protection) > 1e-6)
            )

    def _on_drawer_preset_selected(self, preset_id: str) -> None:
        if self.live_drawer.edit_scope() == "file":
            preset_name = "Custom"
            for p in self.live_drawer._presets:
                if p.id == preset_id:
                    preset_name = p.name
                    break
            self.job.override_label = preset_name
        else:
            self.preset_selected.emit(preset_id)

    def _on_drawer_settings_edited(self, new_settings: CompressionSettings) -> None:
        prev_halftone = self.settings.mono.halftone_protection
        self.settings = new_settings.clone()
        if self.live_drawer.edit_scope() == "file":
            self.job.settings_override = self.settings.clone()
            # Keep preset name only if settings match that preset untouched; otherwise label as Custom
            label = "Custom"
            for p in self.live_drawer._presets:
                if p.id == self.settings.preset_id and p.settings.to_dict() == self.settings.to_dict():
                    label = p.name
                    break
            self.job.override_label = label
            self.file_override_updated.emit(
                self.job.id, self.job.settings_override.clone(), self.job.override_label
            )
        else:
            self._global_settings = self.settings.clone()
            self.settings_edited.emit(self.settings.clone())
        self._on_settings_mutated(
            halftone_changed=(abs(prev_halftone - self.settings.mono.halftone_protection) > 1e-6)
        )

    def _on_settings_mutated(self, *, halftone_changed: bool = False) -> None:
        idx = self.spin_page.value() - 1
        if halftone_changed:
            self._classifications.clear()
        self._update_page_badge(idx)
        self._update_filter_counts()

        if self._last_estimate is not None and not (
            self._estimate_worker and self._estimate_worker.isRunning()
        ):
            self.lbl_estimate_detail.setText(
                "Settings changed — click 'Estimate Output Size' to refresh."
            )
            self.lbl_estimate_detail.setVisible(True)

        if self.chk_auto_preview.isChecked():
            self.lbl_preview_info.setText("Settings changed — updating preview...")
            self._auto_preview_timer.start()
        else:
            self.lbl_preview_info.setText(
                "Settings changed — click 'Preview Page' (or press R) to refresh preview."
            )

    def _on_page_spin_changed(self, _val: int) -> None:
        # Unpin Baseline A when changing pages so we never compare two different pages
        if self.btn_pin_baseline.isChecked():
            self.btn_pin_baseline.setChecked(False)
        self._load_current_page(reset_view=False)
        if self.chk_auto_preview.isChecked() and self._after_doc is None:
            self._auto_preview_timer.start()

    def _on_view_mode_changed(self) -> None:
        mode = str(self.combo_view_mode.currentData() or "split")
        self.canvas.set_view_mode(mode)
        self.combo_diff_gain.setVisible(mode == "diff")

    def _on_diff_gain_changed(self) -> None:
        gain = int(self.combo_diff_gain.currentData() or 4)
        self.canvas.set_diff_gain(gain)

    def _on_ocr_overlay_toggled(self, checked: bool) -> None:
        self.canvas.set_ocr_overlay(checked)
        if checked:
            self._load_current_page(reset_view=False)

    def _on_pin_baseline_toggled(self, checked: bool) -> None:
        if checked:
            src_doc = None
            src_page = 0
            idx = self.spin_page.value() - 1
            if self._preview_doc is not None and self._preview_page_index == idx:
                src_doc = self._preview_doc
                src_page = 0
            elif self._after_doc is not None and idx < len(self._after_doc):
                src_doc = self._after_doc
                src_page = idx
            if src_doc is None:
                self.btn_pin_baseline.blockSignals(True)
                self.btn_pin_baseline.setChecked(False)
                self.btn_pin_baseline.blockSignals(False)
                self.lbl_preview_info.setText("Run a preview first before pinning Baseline A.")
                return
            # Copy single page into standalone in-memory PDF so future previews don't overwrite it
            one = fitz.open()
            one.insert_pdf(src_doc, from_page=src_page, to_page=src_page)
            if self._pinned_doc is not None:
                try:
                    self._pinned_doc.close()
                except Exception:
                    pass
            self._pinned_doc = one
            self._pinned_page_index = idx
            eng_val = getattr(self.settings.engine, "value", str(self.settings.engine))
            self._pinned_desc = f"BASELINE A ({eng_val}, Q{self.settings.images.quality})"
            self.btn_pin_baseline.setText("Unpin A")
            self.lbl_preview_info.setText(
                f"Pinned Baseline A on page {idx + 1}. Tweak settings to compare A vs. B!"
            )
            self._load_current_page(reset_view=False)
        else:
            if self._pinned_doc is not None:
                try:
                    self._pinned_doc.close()
                except Exception:
                    pass
                self._pinned_doc = None
            self._pinned_page_index = -1
            self._pinned_desc = ""
            self.btn_pin_baseline.setText("Pin A")
            self._load_current_page(reset_view=False)

    def _effective_render_dpi(self) -> int:
        chosen = int(self.combo_render_dpi.currentData() or 0)
        if chosen > 0:
            return chosen
        if self.canvas.is_fit_mode:
            return 150
        z = self.canvas.zoom_factor
        if z >= 2.4:
            return 300
        if z >= 1.45:
            return 225
        return 150

    def _on_canvas_zoom_changed(self, _scale: float) -> None:
        if int(self.combo_render_dpi.currentData() or 0) == 0:
            if self._effective_render_dpi() != self._last_render_dpi:
                self._zoom_rerender_timer.start()

    def _maybe_rerender_for_zoom(self) -> None:
        if self._effective_render_dpi() != self._last_render_dpi:
            self._load_current_page(reset_view=False)

    def _on_bulk_override_clicked(self) -> None:
        if not self._before_doc:
            return
        total = len(self._before_doc)
        idx = self.spin_page.value() - 1
        ov = PageOverride(self.combo_override.currentData() or PageOverride.AUTO)
        ov_label = self.combo_override.currentText()
        cls = self._classifications.get(idx)
        cls_name = cls.kind.value.replace("_", " ").title() if cls else "this type"

        dlg = QDialog(self)
        dlg.setWindowTitle("Apply Per-Page Override in Bulk")
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(f"Apply override '{ov_label}' to:"))

        rb_range = QRadioButton(f"Page range (1–{total}, e.g. 1, 4-12, {total}):")
        rb_range.setChecked(True)
        edit_range = QLineEdit(f"{idx + 1}")
        edit_range.setPlaceholderText("e.g. 1, 4-12, 84")
        v.addWidget(rb_range)
        v.addWidget(edit_range)

        rb_kind = QRadioButton(f"All classified '{cls_name}' pages")
        rb_kind.setEnabled(cls is not None)
        v.addWidget(rb_kind)

        rb_all = QRadioButton(f"All {total} pages in this PDF")
        v.addWidget(rb_all)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        v.addWidget(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        targets: list[int] = []
        if rb_range.isChecked():
            targets = parse_page_range_text(edit_range.text(), total)
            if not targets:
                QMessageBox.warning(self, "Invalid Page Range", "No valid page numbers were found in that range.")
                return
        elif rb_kind.isChecked() and cls is not None:
            targets = [p for p, c in self._classifications.items() if c.kind == cls.kind]
        elif rb_all.isChecked():
            targets = list(range(total))

        for p in targets:
            if ov == PageOverride.AUTO:
                self.overrides.pop(p, None)
            else:
                self.overrides[p] = ov

        self.job.page_overrides = dict(self.overrides)
        self.overrides_updated.emit(self.job.id, dict(self.overrides))
        self._update_filter_counts()
        self._update_page_badge(idx)
        self.lbl_preview_info.setText(
            f"Applied '{ov_label}' to {len(targets)} page(s). Total overrides: {len(self.overrides)}."
        )
        if self.chk_auto_preview.isChecked() and idx in targets:
            self._auto_preview_timer.start()

    def _on_clear_overrides_clicked(self) -> None:
        if not self.overrides:
            return
        self.overrides.clear()
        self.job.page_overrides = {}
        self.overrides_updated.emit(self.job.id, {})
        self._update_filter_counts()
        self._load_current_page(reset_view=False)
        self.lbl_preview_info.setText("Cleared all per-page overrides for this PDF.")
        if self.chk_auto_preview.isChecked():
            self._auto_preview_timer.start()

    # ------------------------------------------------------------------
    # Keyboard Shortcuts
    # ------------------------------------------------------------------

    def _focus_in_text_widget(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QLineEdit, QSpinBox, QDoubleSpinBox))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._focus_in_text_widget():
            key = event.key()
            if key == Qt.Key.Key_Space and not event.isAutoRepeat():
                self.canvas.set_hold_original(True)
                event.accept()
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
                self._step_filtered_page(-1)
                event.accept()
                return
            if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown):
                self._step_filtered_page(1)
                event.accept()
                return
            if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.canvas.set_zoom_factor(self.canvas._effective_scale() * 1.25)
                event.accept()
                return
            if key == Qt.Key.Key_Minus:
                self.canvas.set_zoom_factor(self.canvas._effective_scale() / 1.25)
                event.accept()
                return
            if key == Qt.Key.Key_0:
                self.canvas.set_zoom_fit()
                event.accept()
                return
            if key == Qt.Key.Key_R:
                self._run_quick_preview()
                event.accept()
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self.canvas.set_hold_original(False)
            event.accept()
            return
        super().keyReleaseEvent(event)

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
        self._retire_worker(self._analyze_worker)
        gen = self._generation
        worker = _AnalyzeWorker(
            gen,
            self.job.input_path,
            self.job.output_path,
            self.job.password,
            self.settings.mono.halftone_protection,
        )
        worker.finished_analysis.connect(self._on_analysis_done)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        self._analyze_worker = worker
        worker.start()

    def _on_analysis_done(self, generation: int, before: SizeBreakdown, after: SizeBreakdown | None) -> None:
        if generation != self._generation:
            return
        self._before_bd = before
        self._after_bd = after
        self.job.before_breakdown = before
        self.job.after_breakdown = after
        for cls in before.page_classifications:
            if cls.page_index not in self._classifications:
                self._classifications[cls.page_index] = cls

        if before.error:
            self.lbl_hint.setText(f"Analysis note: {before.error}")
        else:
            self.lbl_hint.setText(f"Optimization Hint: {before.recommendation}")

        self._refresh_breakdown_view()
        self._update_filter_counts()
        self._update_page_badge(self.spin_page.value() - 1)

    def _refresh_breakdown_view(self) -> None:
        before = self._before_bd
        if before is None:
            return

        after = self._after_bd
        is_estimated_view = False
        est = self._last_estimate
        if after is None and est is not None and not est.error:
            after = est.to_projected_breakdown(self.job.input_path)
            is_estimated_view = True

        after_label = "After"
        is_exact_est = bool(is_estimated_view and est is not None and est.exact)
        if is_estimated_view and est is not None:
            after_label = "Est. (Exact)" if est.exact else "Est. After"
            self.bd_table.setHorizontalHeaderLabels(
                ["Category", "Before", "Before %", after_label, "Est. Delta"]
            )
        else:
            self.bd_table.setHorizontalHeaderLabels(
                ["Category", "Before", "Before %", "After", "Delta"]
            )
        for col, tip in BREAKDOWN_HEADER_TOOLTIPS.items():
            hdr_item = self.bd_table.horizontalHeaderItem(col)
            if hdr_item is not None:
                hdr_item.setToolTip(tip)

        self.chart.set_breakdowns(
            before,
            after,
            after_label=after_label,
            is_estimated=is_estimated_view,
            is_exact_estimate=is_exact_est,
        )

        b_total = max(1, before.file_size)
        for row, cat in enumerate(BREAKDOWN_CATEGORIES):
            bv = before.categories.get(cat, 0)
            av = after.categories.get(cat, 0) if after else None
            row_tip = build_breakdown_category_tooltip(
                cat,
                bv,
                before.file_size,
                after_bytes=av,
                total_after=after.file_size if after else None,
                is_estimated=is_estimated_view,
                is_exact_estimate=is_exact_est,
                struct_tree_bytes=before.struct_tree_bytes,
            )
            c0 = QTableWidgetItem(cat)
            c1 = QTableWidgetItem(format_bytes(bv))
            c2 = QTableWidgetItem(f"{(bv / b_total) * 100.0:.1f}%")
            if av is not None:
                prefix = "~" if (is_estimated_view and est is not None and not est.exact) else ""
                c3 = QTableWidgetItem(f"{prefix}{format_bytes(av)}")
                diff = av - bv
                sign = "+" if diff > 0 else ""
                c4 = QTableWidgetItem(f"{prefix}{sign}{format_bytes(diff)}")
                if diff < 0:
                    c4.setForeground(QColor("#22C55E"))
            else:
                c3 = QTableWidgetItem("—")
                c4 = QTableWidgetItem("—")
            for col_idx, cell in enumerate((c0, c1, c2, c3, c4)):
                cell.setToolTip(row_tip)
                self.bd_table.setItem(row, col_idx, cell)

        r_tot = len(BREAKDOWN_CATEGORIES)
        tot_tip = build_breakdown_total_tooltip(before, after, est if is_estimated_view else None)
        t0 = QTableWidgetItem("Total File Size")
        t1 = QTableWidgetItem(format_bytes(before.file_size))
        t2 = QTableWidgetItem("100.0%")
        if after:
            diff = after.file_size - before.file_size
            pct = (diff / max(1, before.file_size)) * 100.0
            if is_estimated_view and est is not None and not est.exact:
                tot_after_txt = (
                    f"~{format_bytes(est.estimated_bytes)} "
                    f"({format_bytes(est.low_bytes)}–{format_bytes(est.high_bytes)})"
                )
                tot_delta_txt = f"~{format_bytes(diff)} ({pct:+.1f}%)"
            else:
                tot_after_txt = format_bytes(after.file_size)
                tot_delta_txt = f"{format_bytes(diff)} ({pct:+.1f}%)"
            t3 = QTableWidgetItem(tot_after_txt)
            t4 = QTableWidgetItem(tot_delta_txt)
            if diff < 0:
                t4.setForeground(QColor("#22C55E"))
        else:
            t3 = QTableWidgetItem("—")
            t4 = QTableWidgetItem("—")
        for col_idx, cell in enumerate((t0, t1, t2, t3, t4)):
            cell.setToolTip(tot_tip)
            self.bd_table.setItem(r_tot, col_idx, cell)

    def _load_current_page(self, reset_view: bool = False) -> None:
        if not self._before_doc:
            return
        idx = self.spin_page.value() - 1
        if idx < 0 or idx >= len(self._before_doc):
            return

        dpi = self._effective_render_dpi()
        self._last_render_dpi = dpi

        use_pinned = (
            self.btn_pin_baseline.isChecked()
            and self._pinned_doc is not None
            and self._pinned_page_index == idx
        )
        if use_pinned:
            assert self._pinned_doc is not None
            before_pm = _render_fitz_page_to_pixmap(self._pinned_doc, 0, dpi=dpi)
            before_label = self._pinned_desc or "BASELINE A (Pinned)"
            after_label = "AFTER (New B)"
            before_ocr = _extract_ocr_word_boxes(self._pinned_doc, 0) if self.btn_ocr_overlay.isChecked() else []
        else:
            before_pm = _render_fitz_page_to_pixmap(self._before_doc, idx, dpi=dpi)
            before_label = "BEFORE (Original)"
            after_label = "AFTER (Compressed)"
            before_ocr = _extract_ocr_word_boxes(self._before_doc, idx) if self.btn_ocr_overlay.isChecked() else []

        after_pm = None
        after_ocr: list[tuple[float, float, float, float]] = []
        if self._preview_doc is not None and self._preview_page_index == idx:
            after_pm = _render_fitz_page_to_pixmap(self._preview_doc, 0, dpi=dpi)
            if self.btn_ocr_overlay.isChecked():
                after_ocr = _extract_ocr_word_boxes(self._preview_doc, 0)
        elif self._after_doc is not None and idx < len(self._after_doc):
            after_pm = _render_fitz_page_to_pixmap(self._after_doc, idx, dpi=dpi)
            if self.btn_ocr_overlay.isChecked():
                after_ocr = _extract_ocr_word_boxes(self._after_doc, idx)

        self.canvas.set_images(
            before_pm,
            after_pm,
            reset_view=reset_view,
            before_label=before_label,
            after_label=after_label,
            before_ocr_boxes=before_ocr,
            after_ocr_boxes=after_ocr,
        )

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
            badge = cls.badge_label(
                self.settings.mono.photo_codec,
                self.settings.mono.mono_codec,
                self.settings.mono.mixed_mode,
            )
            self.lbl_page_badge.setText(badge)
            cls_tip = build_page_classification_tooltip(cls)
            set_tooltip(self.lbl_page_badge, cls_tip)
            set_tooltip(self.lbl_cls_caption, cls_tip)

            parts: list[str] = []
            if cls.effective_dpi > 0:
                parts.append(f"{cls.effective_dpi:.0f} DPI")
            parts.append(f"Color {cls.color_ratio * 100:.0f}%")
            if cls.image_count > 0:
                parts.append(f"{cls.image_count} img")
            if cls.has_ocr_text:
                parts.append("OCR")
            self.lbl_page_metrics.setText(" • ".join(parts))
        else:
            self.lbl_page_badge.setText("Unknown")
            self.lbl_page_metrics.setText("")
            unknown_tip = format_tooltip(
                "Page Classification Unavailable",
                "Could not classify this page (the PDF may be encrypted or unreadable).",
            )
            set_tooltip(self.lbl_page_badge, unknown_tip)
            set_tooltip(self.lbl_cls_caption, unknown_tip)

    def _on_override_changed(self) -> None:
        idx = self.spin_page.value() - 1
        ov = PageOverride(self.combo_override.currentData() or PageOverride.AUTO)
        if ov == PageOverride.AUTO:
            self.overrides.pop(idx, None)
        else:
            self.overrides[idx] = ov
        self.job.page_overrides = dict(self.overrides)
        self.overrides_updated.emit(self.job.id, dict(self.overrides))
        self._update_page_badge(idx)
        self._update_filter_counts()
        if self._last_estimate is not None and not (
            self._estimate_worker and self._estimate_worker.isRunning()
        ):
            self.lbl_estimate_detail.setText(
                "Per-page overrides changed — click 'Estimate Output Size' to refresh."
            )
            self.lbl_estimate_detail.setVisible(True)
        if self.chk_auto_preview.isChecked():
            self._auto_preview_timer.start()

    def _on_estimate_clicked(self) -> None:
        if self._estimate_worker and self._estimate_worker.isRunning():
            self._estimate_worker.cancel()
            self.btn_estimate.setEnabled(False)
            self.lbl_estimate_summary.setText("Cancelling estimate...")
            return
        self._run_size_estimate()

    def _run_size_estimate(self) -> None:
        self.btn_estimate.setText("Cancel Estimate")
        self.btn_estimate.setObjectName("DangerButton")
        set_tooltip(self.btn_estimate, INSPECTOR_TOOLTIPS["btn_estimate_cancel"])
        self.btn_estimate.style().unpolish(self.btn_estimate)
        self.btn_estimate.style().polish(self.btn_estimate)
        self.lbl_estimate_summary.setText("Estimating output size — scanning PDF structure...")
        self.lbl_estimate_detail.setVisible(False)

        est_settings = self.settings.clone()
        est_settings.page_overrides = dict(self.overrides)

        mode = str(self.combo_estimate_mode.currentData() or "fast")
        max_samples = 12 if mode == "balanced" else 5
        force_exact = mode == "exact"

        self._retire_worker(self._estimate_worker)
        worker = _EstimateWorker(
            generation=self._generation,
            input_path=self.job.input_path,
            settings=est_settings,
            tool_paths=self.tool_paths,
            password=self.job.password,
            existing_classifications=dict(self._classifications),
            max_sample_pages=max_samples,
            force_exact=force_exact,
        )
        worker.progress_updated.connect(self._on_estimate_progress)
        worker.estimate_ready.connect(self._on_estimate_ready)
        worker.finished.connect(lambda w=worker: self._on_estimate_thread_finished(w))
        self._estimate_worker = worker
        worker.start()

    def _on_estimate_progress(self, generation: int, frac: float, msg: str) -> None:
        if generation != self._generation:
            return
        pct = int(round(max(0.0, min(1.0, frac)) * 100))
        self.lbl_estimate_summary.setText(f"Estimating ({pct}%): {msg}")

    def _reset_estimate_button(self) -> None:
        self.btn_estimate.setEnabled(True)
        self.btn_estimate.setText("Estimate Output Size")
        self.btn_estimate.setObjectName("PrimaryButton")
        set_tooltip(self.btn_estimate, INSPECTOR_TOOLTIPS["btn_estimate"])
        self.btn_estimate.style().unpolish(self.btn_estimate)
        self.btn_estimate.style().polish(self.btn_estimate)

    def _on_estimate_thread_finished(self, worker: _EstimateWorker) -> None:
        was_cancelled = bool(worker.token.is_cancelled)
        is_current = worker is self._estimate_worker
        self._on_worker_finished(worker)
        if not is_current:
            return
        self._reset_estimate_button()
        if was_cancelled and not self._closing:
            self.lbl_estimate_summary.setText(
                "Estimate cancelled — click 'Estimate Output Size' to run again."
            )

    def _on_estimate_ready(self, generation: int, est: SizeEstimate | None, err: str) -> None:
        if generation != self._generation:
            return
        self._reset_estimate_button()
        if err or est is None:
            self.lbl_estimate_summary.setText(f"Output Size Estimate failed: {err or 'Unknown error'}")
            self.lbl_estimate_detail.setVisible(False)
            return

        self._last_estimate = est
        saved_b = est.estimated_savings_bytes
        saved_pct = est.estimated_savings_percent
        if saved_b >= 0:
            sav_str = (
                f"~{saved_pct:.1f}% saved ({format_bytes(saved_b)})"
                if not est.exact
                else f"{saved_pct:.1f}% saved ({format_bytes(saved_b)})"
            )
        else:
            sav_str = f"+{format_bytes(-saved_b)} larger"

        if est.exact:
            summary = (
                f"Estimated Output (Exact): {format_bytes(est.original_size)} -> "
                f"{format_bytes(est.estimated_bytes)}  •  {sav_str}  •  "
                f"all {est.page_count} page(s) tested in {est.duration_sec:.1f}s"
            )
        else:
            summary = (
                f"Estimated Output: {format_bytes(est.original_size)} -> "
                f"~{format_bytes(est.estimated_bytes)} ({format_bytes(est.low_bytes)} – {format_bytes(est.high_bytes)})  •  "
                f"{sav_str}  •  {len(est.sampled_pages)}/{est.page_count} pages sampled in {est.duration_sec:.1f}s"
            )
        self.lbl_estimate_summary.setText(summary)

        detail_parts: list[str] = []
        if est.sampled_pages:
            pages_1b = ", ".join(str(p + 1) for p in est.sampled_pages)
            detail_parts.append(f"Sampled pages: {pages_1b}")
        if est.engine_used:
            detail_parts.append(f"Engine: {est.engine_used}")
        if est.stratum_summary and not est.exact:
            strata_txt = ", ".join(f"{k}: {v}" for k, v in est.stratum_summary.items())
            detail_parts.append(f"Pages: {strata_txt}")
        detail_parts.extend(est.notes)

        if detail_parts:
            self.lbl_estimate_detail.setText("  •  ".join(detail_parts))
            self.lbl_estimate_detail.setVisible(True)
        else:
            self.lbl_estimate_detail.setVisible(False)

        self._refresh_breakdown_view()

    def _run_quick_preview(self) -> None:
        self._auto_preview_timer.stop()
        if self._closing or not self._before_doc:
            return
        if self._preview_worker is not None and self._preview_worker.isRunning():
            # Cancel current preview and coalesce into a single follow-up run once it exits
            self._preview_worker.cancel()
            self._pending_preview = True
            idx = self.spin_page.value() - 1
            self.lbl_preview_info.setText(f"Updating preview for page {idx + 1}...")
            return

        self._pending_preview = False
        self._retire_worker(self._preview_worker)

        self._preview_req_id += 1
        req_id = self._preview_req_id
        idx = self.spin_page.value() - 1
        self.btn_quick_preview.setText("Previewing...")
        self.lbl_preview_info.setText(f"Compressing page {idx + 1} with live settings...")

        preview_settings = self.settings.clone()
        preview_settings.page_overrides = dict(self.overrides)

        worker = _SinglePagePreviewWorker(
            req_id,
            self.job.input_path,
            idx,
            preview_settings,
            self.tool_paths,
            self.job.password,
        )
        worker.preview_ready.connect(self._on_preview_ready)
        worker.finished.connect(lambda w=worker: self._on_preview_worker_finished(w))
        self._preview_worker = worker
        worker.start()

    def _on_preview_worker_finished(self, worker: _SinglePagePreviewWorker) -> None:
        is_current = worker is self._preview_worker
        self._on_worker_finished(worker)
        if not is_current:
            return
        if not self._pending_preview and not self._closing:
            self.btn_quick_preview.setText("Preview Page")
        if self._pending_preview and not self._closing and self._before_doc is not None:
            self._pending_preview = False
            self._run_quick_preview()

    def _on_preview_ready(
        self,
        request_id: int,
        page_index: int,
        pdf_bytes: bytes,
        cls: PageClassification | None,
        orig_b: int,
        comp_b: int,
        elapsed: float,
        err: str,
    ) -> None:
        if request_id != self._preview_req_id:
            return
        self.btn_quick_preview.setText("Preview Page")
        if err:
            self.lbl_preview_info.setText(f"Preview failed: {err}")
            return

        if self._preview_doc is not None:
            try:
                self._preview_doc.close()
            except Exception:
                pass
        self._preview_doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        self._preview_page_index = page_index
        if cls is not None:
            self._classifications[page_index] = cls
            self._update_filter_counts()

        self._load_current_page(reset_view=False)

        pct = ((orig_b - comp_b) / max(1, orig_b)) * 100.0
        ssim_txt = (
            f"  •  SSIM {self.canvas.last_ssim:.4f}" if self.canvas.last_ssim is not None else ""
        )
        dpi_txt = f"  •  {self._last_render_dpi} DPI render"
        self.lbl_preview_info.setText(
            f"Page {page_index + 1} preview in {elapsed:.2f}s: "
            f"{format_bytes(orig_b)} -> {format_bytes(comp_b)} ({pct:+.1f}% saved){ssim_txt}{dpi_txt}"
        )

    def _retire_worker(self, worker: QThread | None) -> None:
        """Keep a strong reference to any running QThread until Qt finishes it (prevents QThread abort)."""
        if worker is None:
            return
        if worker is self._analyze_worker:
            self._analyze_worker = None
        elif worker is self._preview_worker:
            self._preview_worker = None
        elif worker is self._estimate_worker:
            self._estimate_worker = None

        if worker.isRunning():
            if hasattr(worker, "cancel"):
                worker.cancel()  # type: ignore[attr-defined]
            if worker not in self._retired_workers:
                self._retired_workers.append(worker)
        else:
            worker.deleteLater()

    def _retire_all_workers(self) -> None:
        for w in (self._estimate_worker, self._preview_worker, self._analyze_worker):
            self._retire_worker(w)

    def _on_worker_finished(self, worker: QThread) -> None:
        if worker is self._analyze_worker:
            self._analyze_worker = None
        elif worker is self._preview_worker:
            self._preview_worker = None
        elif worker is self._estimate_worker:
            self._estimate_worker = None
        if worker in self._retired_workers:
            self._retired_workers.remove(worker)
        worker.deleteLater()

    def _cancel_active_workers(self) -> None:
        all_workers: list[QThread] = []
        for w in (self._estimate_worker, self._preview_worker, self._analyze_worker, *self._retired_workers):
            if w is not None and w not in all_workers:
                all_workers.append(w)
        for w in all_workers:
            if w.isRunning() and hasattr(w, "cancel"):
                w.cancel()  # type: ignore[attr-defined]
        for w in all_workers:
            if w.isRunning():
                w.wait(10000)
        self._retired_workers.clear()
        self._analyze_worker = None
        self._preview_worker = None
        self._estimate_worker = None

    def _close_preview_and_pinned_docs(self) -> None:
        for attr in ("_preview_doc", "_pinned_doc"):
            doc = getattr(self, attr, None)
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        self._preview_page_index = -1
        self._pinned_page_index = -1

    def _close_main_docs(self) -> None:
        for attr in ("_before_doc", "_after_doc"):
            doc = getattr(self, attr, None)
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
                setattr(self, attr, None)

    def closeEvent(self, event) -> None:
        self._closing = True
        self._pending_preview = False
        self._auto_preview_timer.stop()
        self._zoom_rerender_timer.stop()
        self._cancel_active_workers()
        self._close_preview_and_pinned_docs()
        self._close_main_docs()
        super().closeEvent(event)
