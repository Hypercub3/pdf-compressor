"""Preset manager, Target File-Size mode, and granular compression settings panel."""

from __future__ import annotations

from collections.abc import Callable
import re
import uuid
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QColor, QValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QButtonGroup,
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
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_compressor.core.models import (
    CUSTOM_MANUAL_PRESET_ID,
    DEFAULT_STARTUP_PRESET_ID,
    BinarizeMethod,
    CollisionPolicy,
    ColorConversion,
    CompressionSettings,
    DownsampleFilter,
    EngineKind,
    FormHandling,
    ImageCodec,
    JBIG2Mode,
    MixedPageMode,
    MonoCodec,
    MonoConversionMode,
    OutputMode,
    OutputSettings,
    PhotoCodec,
    Preset,
    PresetStore,
    ToolPaths,
)
from pdf_compressor.core.tools import detect_all_tools
from pdf_compressor.ui.tooltips import (
    BINARIZE_METHOD_ITEM_TOOLTIPS,
    COLLISION_ITEM_TOOLTIPS,
    COLOR_CONV_ITEM_TOOLTIPS,
    DOWNSAMPLE_FILTER_ITEM_TOOLTIPS,
    ENGINE_ITEM_TOOLTIPS,
    FORM_HANDLING_ITEM_TOOLTIPS,
    IMAGE_CODEC_ITEM_TOOLTIPS,
    JBIG2_MODE_ITEM_TOOLTIPS,
    MIXED_MODE_ITEM_TOOLTIPS,
    MONO_CODEC_ITEM_TOOLTIPS,
    MONO_MODE_ITEM_TOOLTIPS,
    OUTPUT_MODE_ITEM_TOOLTIPS,
    PDF_VERSION_ITEM_TOOLTIPS,
    PHOTO_CODEC_ITEM_TOOLTIPS,
    SETTINGS_TAB_TOOLTIPS,
    SETTINGS_TOOLTIPS,
    TOOLTIP_PERSIST_MS,
    append_tooltip_note,
    build_manual_custom_settings_tooltip,
    build_preset_tooltip,
    format_tooltip,
    set_combo_item_tooltips,
    set_row_tooltip,
    set_tooltip,
)


class _SignedPercentSpinBox(QSpinBox):
    """Compact integer percentage spinbox that shows a leading '+' for positive values."""

    def textFromValue(self, val: int) -> str:
        return f"{val:+d}" if val > 0 else str(val)

    def valueFromText(self, text: str) -> int:
        cleaned = text.strip().rstrip("%").strip()
        if cleaned.startswith("+"):
            cleaned = cleaned[1:].strip()
        return int(cleaned) if cleaned else 0

    def validate(self, text: str, pos: int) -> tuple[QValidator.State, str, int]:
        cleaned = text.strip()
        if cleaned.endswith("%"):
            cleaned = cleaned[:-1].strip()
        if cleaned in ("", "+", "-"):
            return (QValidator.State.Intermediate, text, pos)
        try:
            val = int(cleaned)
        except ValueError:
            return (QValidator.State.Invalid, text, pos)
        if self.minimum() <= val <= self.maximum():
            return (QValidator.State.Acceptable, text, pos)
        return (QValidator.State.Intermediate, text, pos)


def _make_slider_row(
    low: int,
    high: int,
    value: int,
    *,
    suffix: str = "",
    signed: bool = False,
    spin_width: int = 48,
) -> tuple[QHBoxLayout, QSlider, QSpinBox]:
    """Create a horizontal slider paired with a compact keyboard-editable numeric field."""
    row = QHBoxLayout()
    row.setSpacing(6)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(low, high)
    slider.setValue(value)

    spin: QSpinBox = _SignedPercentSpinBox() if signed else QSpinBox()
    spin.setRange(low, high)
    spin.setValue(value)
    if suffix:
        spin.setSuffix(suffix)
    spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    spin.setFixedWidth(spin_width)
    spin.setCorrectionMode(QAbstractSpinBox.CorrectionMode.CorrectToNearestValue)

    slider.valueChanged.connect(spin.setValue)
    spin.valueChanged.connect(slider.setValue)

    row.addWidget(slider, stretch=1)
    row.addWidget(spin)
    return row, slider, spin


def _wrap_scroll(inner: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(inner)
    return scroll


class _WheelScrollGuard(QObject):
    """Prevent unfocused combos, spinboxes, and sliders from hijacking mouse-wheel scrolling."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(watched, QWidget):
            if not watched.hasFocus():
                event.ignore()
                return True
        return super().eventFilter(watched, event)


class _AutoHeightTabWidget(QTabWidget):
    """QTabWidget whose height tracks only the active tab so it fits cleanly inside an outer QScrollArea."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.currentChanged.connect(self._sync_page_policies)

    def addTab(self, widget: QWidget, label: str) -> int:  # type: ignore[override]
        idx = super().addTab(widget, label)
        self._sync_page_policies()
        return idx

    def _sync_page_policies(self, *_args: object) -> None:
        cur = self.currentIndex()
        for i in range(self.count()):
            page = self.widget(i)
            if page is None:
                continue
            if i == cur:
                page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            else:
                page.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            page.updateGeometry()
        self.updateGeometry()

    def _active_size(self, minimum: bool = False) -> QSize:
        base = super().minimumSizeHint() if minimum else super().sizeHint()
        page = self.currentWidget()
        if page is None:
            return base
        bar_h = self.tabBar().sizeHint().height() if self.tabBar() is not None else 28
        page_sz = page.minimumSizeHint() if minimum else page.sizeHint()
        # Account for QTabWidget pane border/frame padding (~10 px)
        h = max(bar_h + page_sz.height() + 10, bar_h + 40)
        return QSize(base.width(), h)

    def sizeHint(self) -> QSize:
        return self._active_size(minimum=False)

    def minimumSizeHint(self) -> QSize:
        return self._active_size(minimum=True)


def _configure_form(form: QFormLayout) -> None:
    """Ensure QFormLayout fields expand/shrink cleanly to fit the sidebar width."""
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setHorizontalSpacing(8)


def _make_combo_compact(combo: QComboBox, min_chars: int = 10) -> None:
    """Allow a QComboBox to shrink inside narrow columns while keeping its popup readable."""
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(min_chars)
    combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    view = combo.view()
    if view is not None and combo.count() > 0:
        fm = combo.fontMetrics()
        max_w = max(fm.horizontalAdvance(combo.itemText(i)) for i in range(combo.count()))
        if max_w > 0:
            view.setMinimumWidth(max_w + 36)


def format_preset_dropdown_label(
    preset: Preset,
    *,
    any_builtins_visible: bool,
    startup_default_id: str = "",
    dirty: bool = False,
) -> str:
    """Format a preset's dropdown label, omitting `[Custom]` when all built-ins are hidden."""
    base = (
        preset.name
        if (preset.builtin or not any_builtins_visible)
        else f"{preset.name} [Custom]"
    )
    if startup_default_id and preset.id == startup_default_id:
        base = f"{base} ★"
    if dirty:
        base = f"{base}  •"
    return base


def _preset_export_filename(name: str, *, fallback: str = "Preset") -> str:
    """Build a Windows-safe `<Preset Name>.json` default filename from a preset's printed name."""
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", name).strip().rstrip(".")
    stem = cleaned or re.sub(r'[<>:"/\\|?*]+', "_", fallback).strip().rstrip(".") or "Preset"
    return f"{stem}.json"


def _escape_menu_text(text: str) -> str:
    """Escape literal ampersands for Qt QMenu action labels so they aren't treated as mnemonics."""
    return text.replace("&", "&&")


class PresetManagerDialog(QDialog):
    """Modal dialog to reorder, hide/show, customize, edit, and bulk import/export compression presets."""

    def __init__(
        self,
        preset_store: PresetStore,
        parent: QWidget | None = None,
        *,
        initial_select_id: str | None = None,
        active_preset_id_provider: Callable[[], str | None] | None = None,
        current_settings_provider: Callable[[], CompressionSettings] | None = None,
        on_changed: Callable[..., None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.preset_store = preset_store
        self._active_preset_id = initial_select_id
        self._active_preset_id_provider = active_preset_id_provider
        self._current_settings_provider = current_settings_provider
        self._on_changed = on_changed
        self._rebuilding_list = False
        self._all_presets: list[Preset] = []

        self.setWindowTitle("Manage Compression Presets")
        self.setSizeGripEnabled(True)
        self.setMinimumSize(660, 420)
        self.resize(720, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        subtitle = QLabel(
            "Drag rows or use ↑/↓ to reorder presets (custom presets can sit above built-ins). "
            "Uncheck any preset to hide it from dropdowns."
        )
        subtitle.setObjectName("MutedLabel")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        # ---- Top Toolbar ----
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.btn_move_up = QPushButton("↑ Up")
        self.btn_move_up.setObjectName("ActionBtn")
        self.btn_move_up.setFixedHeight(26)
        set_tooltip(self.btn_move_up, SETTINGS_TOOLTIPS["mgr_move_up"])
        self.btn_move_up.clicked.connect(lambda: self._move_selected(-1))

        self.btn_move_down = QPushButton("↓ Down")
        self.btn_move_down.setObjectName("ActionBtn")
        self.btn_move_down.setFixedHeight(26)
        set_tooltip(self.btn_move_down, SETTINGS_TOOLTIPS["mgr_move_down"])
        self.btn_move_down.clicked.connect(lambda: self._move_selected(1))

        self.btn_toggle_builtins = QPushButton("Hide All Built-ins")
        self.btn_toggle_builtins.setObjectName("ActionBtn")
        self.btn_toggle_builtins.setFixedHeight(26)
        set_tooltip(self.btn_toggle_builtins, SETTINGS_TOOLTIPS["mgr_toggle_builtins"])
        self.btn_toggle_builtins.clicked.connect(self._toggle_all_builtins)

        self.btn_reset_order = QPushButton("Reset Order && Visibility")
        self.btn_reset_order.setObjectName("ActionBtn")
        self.btn_reset_order.setFixedHeight(26)
        set_tooltip(self.btn_reset_order, SETTINGS_TOOLTIPS["mgr_reset_order"])
        self.btn_reset_order.clicked.connect(self._reset_order_and_visibility)

        self.btn_import = QPushButton("Import…")
        self.btn_import.setObjectName("ActionBtn")
        self.btn_import.setFixedHeight(26)
        set_tooltip(self.btn_import, SETTINGS_TOOLTIPS["mgr_import"])
        self.btn_import.clicked.connect(self._import_presets_dialog)

        self.btn_export = QPushButton("Export…")
        self.btn_export.setObjectName("ActionBtn")
        self.btn_export.setFixedHeight(26)
        set_tooltip(self.btn_export, SETTINGS_TOOLTIPS["mgr_export"])
        self.btn_export.clicked.connect(self._export_selected_dialog)

        self.btn_export_pack = QPushButton("Export Pack…")
        self.btn_export_pack.setObjectName("ActionBtn")
        self.btn_export_pack.setFixedHeight(26)
        set_tooltip(self.btn_export_pack, SETTINGS_TOOLTIPS["mgr_export_pack"])
        self.btn_export_pack.clicked.connect(self._export_pack_dialog)

        toolbar.addWidget(self.btn_move_up)
        toolbar.addWidget(self.btn_move_down)
        toolbar.addSpacing(4)
        toolbar.addWidget(self.btn_toggle_builtins)
        toolbar.addWidget(self.btn_reset_order)
        toolbar.addStretch()
        toolbar.addWidget(self.btn_import)
        toolbar.addWidget(self.btn_export)
        toolbar.addWidget(self.btn_export_pack)
        root.addLayout(toolbar)

        # ---- Master-Detail Body ----
        body = QHBoxLayout()
        body.setSpacing(10)

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list_widget.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list_widget.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list_widget.setToolTipDuration(TOOLTIP_PERSIST_MS)
        if self.list_widget.viewport() is not None:
            self.list_widget.viewport().setToolTipDuration(TOOLTIP_PERSIST_MS)
        set_tooltip(self.list_widget, SETTINGS_TOOLTIPS["mgr_list"])
        self.list_widget.currentRowChanged.connect(self._on_selection_changed)
        self.list_widget.itemChanged.connect(self._on_item_checked)
        self.list_widget.model().rowsMoved.connect(self._on_rows_moved)
        body.addWidget(self.list_widget, stretch=6)

        # Right Detail / Editor Pane
        self.detail_box = QGroupBox("Preset Details")
        detail_lay = QVBoxLayout(self.detail_box)
        detail_lay.setSpacing(8)

        self.btn_set_startup = QPushButton("★ Set as Startup Default")
        self.btn_set_startup.setObjectName("ActionBtn")
        self.btn_set_startup.setFixedHeight(26)
        set_tooltip(self.btn_set_startup, SETTINGS_TOOLTIPS["mgr_set_startup"])
        self.btn_set_startup.clicked.connect(self._set_selected_as_startup)
        detail_lay.addWidget(self.btn_set_startup)

        self.detail_stack = QStackedWidget()
        self.detail_stack.setObjectName("TransparentContainer")

        # Page 0: Built-in Preset Inspector
        page_builtin = QWidget()
        page_builtin.setObjectName("TransparentContainer")
        pb_lay = QVBoxLayout(page_builtin)
        pb_lay.setContentsMargins(0, 0, 0, 0)
        pb_lay.setSpacing(8)

        self.lbl_builtin_title = QLabel("")
        self.lbl_builtin_title.setWordWrap(True)
        self.lbl_builtin_title.setStyleSheet("font-weight: 600;")
        pb_lay.addWidget(self.lbl_builtin_title)

        self.lbl_builtin_desc = QLabel("")
        self.lbl_builtin_desc.setObjectName("MutedLabel")
        self.lbl_builtin_desc.setWordWrap(True)
        pb_lay.addWidget(self.lbl_builtin_desc)

        self.lbl_builtin_status = QLabel("")
        self.lbl_builtin_status.setObjectName("MutedLabel")
        pb_lay.addWidget(self.lbl_builtin_status)
        pb_lay.addStretch()

        self.btn_customize_builtin = QPushButton("Customize (Clone && Hide)")
        self.btn_customize_builtin.setObjectName("PrimaryActionBtn")
        self.btn_customize_builtin.setFixedHeight(28)
        set_tooltip(self.btn_customize_builtin, SETTINGS_TOOLTIPS["mgr_customize_builtin"])
        self.btn_customize_builtin.clicked.connect(self._customize_selected_builtin)
        pb_lay.addWidget(self.btn_customize_builtin)

        pb_btns = QHBoxLayout()
        pb_btns.setSpacing(6)
        self.btn_toggle_single_vis = QPushButton("Hide Built-in")
        self.btn_toggle_single_vis.setObjectName("ActionBtn")
        self.btn_toggle_single_vis.setFixedHeight(28)
        set_tooltip(self.btn_toggle_single_vis, SETTINGS_TOOLTIPS["mgr_toggle_single_vis"])
        self.btn_toggle_single_vis.clicked.connect(self._toggle_selected_preset_visibility)

        self.btn_dup_builtin = QPushButton("Duplicate")
        self.btn_dup_builtin.setObjectName("ActionBtn")
        self.btn_dup_builtin.setFixedHeight(28)
        set_tooltip(self.btn_dup_builtin, SETTINGS_TOOLTIPS["btn_dup_preset"])
        self.btn_dup_builtin.clicked.connect(self._duplicate_selected)

        pb_btns.addWidget(self.btn_toggle_single_vis)
        pb_btns.addWidget(self.btn_dup_builtin)
        pb_lay.addLayout(pb_btns)

        # Page 1: Custom Preset Inline Editor
        page_custom = QWidget()
        page_custom.setObjectName("TransparentContainer")
        pc_lay = QVBoxLayout(page_custom)
        pc_lay.setContentsMargins(0, 0, 0, 0)
        pc_lay.setSpacing(6)

        lbl_name = QLabel("Preset Name:")
        lbl_name.setObjectName("MutedLabel")
        self.edit_custom_name = QLineEdit()
        set_tooltip(self.edit_custom_name, SETTINGS_TOOLTIPS["mgr_edit_name"])

        lbl_desc = QLabel("Description / Tooltip Notes:")
        lbl_desc.setObjectName("MutedLabel")
        self.edit_custom_desc = QPlainTextEdit()
        self.edit_custom_desc.setMinimumHeight(72)
        set_tooltip(self.edit_custom_desc, SETTINGS_TOOLTIPS["mgr_edit_desc"])

        self.lbl_custom_status = QLabel("")
        self.lbl_custom_status.setObjectName("MutedLabel")

        pc_lay.addWidget(lbl_name)
        pc_lay.addWidget(self.edit_custom_name)
        pc_lay.addWidget(lbl_desc)
        pc_lay.addWidget(self.edit_custom_desc, stretch=1)
        pc_lay.addWidget(self.lbl_custom_status)

        pc_btns = QHBoxLayout()
        pc_btns.setSpacing(6)
        self.btn_apply_meta = QPushButton("Apply Name && Notes")
        self.btn_apply_meta.setObjectName("PrimaryActionBtn")
        self.btn_apply_meta.setFixedHeight(28)
        set_tooltip(self.btn_apply_meta, SETTINGS_TOOLTIPS["mgr_apply_meta"])
        self.btn_apply_meta.clicked.connect(self._apply_custom_metadata)

        self.btn_dup_custom = QPushButton("Duplicate")
        self.btn_dup_custom.setObjectName("ActionBtn")
        self.btn_dup_custom.setFixedHeight(28)
        set_tooltip(self.btn_dup_custom, SETTINGS_TOOLTIPS["btn_dup_preset"])
        self.btn_dup_custom.clicked.connect(self._duplicate_selected)

        pc_btns.addWidget(self.btn_apply_meta, stretch=1)
        pc_btns.addWidget(self.btn_dup_custom)
        pc_lay.addLayout(pc_btns)

        pc_vis_del = QHBoxLayout()
        pc_vis_del.setSpacing(6)
        self.btn_toggle_custom_vis = QPushButton("Hide Preset")
        self.btn_toggle_custom_vis.setObjectName("ActionBtn")
        self.btn_toggle_custom_vis.setFixedHeight(28)
        set_tooltip(self.btn_toggle_custom_vis, SETTINGS_TOOLTIPS["mgr_toggle_custom_vis"])
        self.btn_toggle_custom_vis.clicked.connect(self._toggle_selected_preset_visibility)

        self.btn_delete_custom = QPushButton("Delete Preset")
        self.btn_delete_custom.setObjectName("DangerActionBtn")
        self.btn_delete_custom.setFixedHeight(28)
        set_tooltip(self.btn_delete_custom, SETTINGS_TOOLTIPS["btn_del_preset"])
        self.btn_delete_custom.clicked.connect(self._delete_selected_custom)

        pc_vis_del.addWidget(self.btn_toggle_custom_vis, stretch=1)
        pc_vis_del.addWidget(self.btn_delete_custom, stretch=1)
        pc_lay.addLayout(pc_vis_del)

        self.detail_stack.addWidget(page_builtin)
        self.detail_stack.addWidget(page_custom)
        detail_lay.addWidget(self.detail_stack, stretch=1)
        body.addWidget(self.detail_box, stretch=5)
        root.addLayout(body, stretch=1)

        # ---- Footer: Startup Preference & Done ----
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.chk_remember_last = QCheckBox(
            "Remember last active preset && manual tweaks on launch"
        )
        self.chk_remember_last.setChecked(self.preset_store.remember_last_settings())
        set_tooltip(self.chk_remember_last, SETTINGS_TOOLTIPS["mgr_remember_last"])
        self.chk_remember_last.toggled.connect(self._on_remember_last_toggled)

        self.btn_done = QPushButton("Done")
        self.btn_done.setObjectName("PrimaryButton")
        self.btn_done.setMinimumWidth(84)
        set_tooltip(self.btn_done, SETTINGS_TOOLTIPS["mgr_done"])
        self.btn_done.clicked.connect(self.accept)

        footer.addWidget(self.chk_remember_last, stretch=1)
        footer.addWidget(self.btn_done)
        root.addLayout(footer)

        self.refresh_list(select_id=initial_select_id)

    def _current_active_preset_id(self) -> str | None:
        if self._active_preset_id_provider is not None:
            return self._active_preset_id_provider()
        return self._active_preset_id

    def _notify_changed(
        self,
        select_id: str | None = None,
        *,
        preserve_tab_settings: bool = False,
    ) -> None:
        if self._on_changed is None:
            return
        if preserve_tab_settings:
            try:
                self._on_changed(select_id, preserve_tab_settings=True)
                return
            except TypeError:
                pass
        self._on_changed(select_id)

    def selected_preset(self) -> Preset | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        pid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        for p in self._all_presets:
            if p.id == pid:
                return p
        return None

    def refresh_list(self, *, select_id: str | None = None) -> None:
        target_id = select_id
        if not target_id:
            cur = self.selected_preset()
            target_id = cur.id if cur is not None else ""

        self._all_presets = self.preset_store.list_presets(include_hidden=True)
        hidden = self.preset_store.hidden_preset_ids()
        startup_id = self.preset_store.startup_preset_id()

        self._rebuilding_list = True
        try:
            self.list_widget.clear()
            sel_row = 0
            for idx, p in enumerate(self._all_presets):
                is_visible = p.id not in hidden
                tag = "[Built-in]" if p.builtin else "[Custom]"
                star = " ★" if p.id == startup_id else ""
                item = QListWidgetItem(f"{p.name}  {tag}{star}")
                item.setData(Qt.ItemDataRole.UserRole, p.id)
                item.setToolTip(build_preset_tooltip(p))

                flags = (
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsDragEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                item.setFlags(flags)
                item.setCheckState(
                    Qt.CheckState.Checked if is_visible else Qt.CheckState.Unchecked
                )
                if not is_visible:
                    item.setForeground(QColor("#64748B"))

                self.list_widget.addItem(item)
                if target_id and p.id == target_id:
                    sel_row = idx

            if self.list_widget.count() > 0:
                self.list_widget.setCurrentRow(sel_row)
        finally:
            self._rebuilding_list = False

        any_vis_builtins = any(
            p.builtin and p.id not in hidden for p in self._all_presets
        )
        self.btn_toggle_builtins.setText(
            "Hide All Built-ins" if any_vis_builtins else "Show All Built-ins"
        )
        self._sync_detail_pane()

    def _sync_detail_pane(self) -> None:
        row = self.list_widget.currentRow()
        count = self.list_widget.count()
        self.btn_move_up.setEnabled(row > 0)
        self.btn_move_down.setEnabled(0 <= row < count - 1)

        preset = self.selected_preset()
        self.btn_export.setEnabled(preset is not None)
        if preset is None:
            self.detail_box.setEnabled(False)
            return
        self.detail_box.setEnabled(True)

        is_startup = preset.id == self.preset_store.startup_preset_id()
        self.btn_set_startup.setEnabled(not is_startup)
        self.btn_set_startup.setText(
            "★ Startup Default" if is_startup else "★ Set as Startup Default"
        )

        if preset.builtin:
            self.detail_box.setTitle("Built-in Preset (Read-Only)")
            self.detail_stack.setCurrentIndex(0)
            self.lbl_builtin_title.setText(preset.name)
            self.lbl_builtin_desc.setText(preset.description)
            hidden = preset.id in self.preset_store.hidden_preset_ids()
            self.lbl_builtin_status.setText(
                "Visibility: Hidden from dropdowns"
                if hidden
                else "Visibility: Shown in dropdowns"
            )
            self.btn_toggle_single_vis.setText(
                "Show Built-in" if hidden else "Hide Built-in"
            )
        else:
            self.detail_box.setTitle("Edit Custom Preset")
            self.detail_stack.setCurrentIndex(1)
            self.edit_custom_name.setText(preset.name)
            self.edit_custom_desc.setPlainText(preset.description)
            hidden = preset.id in self.preset_store.hidden_preset_ids()
            self.lbl_custom_status.setText(
                "Visibility: Hidden from dropdowns"
                if hidden
                else "Visibility: Shown in dropdowns"
            )
            self.btn_toggle_custom_vis.setText(
                "Show Preset" if hidden else "Hide Preset"
            )

    def _on_selection_changed(self, _row: int) -> None:
        if not self._rebuilding_list:
            self._sync_detail_pane()

    def _on_item_checked(self, item: QListWidgetItem) -> None:
        if self._rebuilding_list:
            return
        pid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        preset = next((p for p in self._all_presets if p.id == pid), None)
        if preset is None:
            return
        visible = item.checkState() == Qt.CheckState.Checked
        self.preset_store.set_preset_visible(pid, visible)
        self.refresh_list(select_id=pid)
        self._notify_changed(pid if visible else None)

    def _persist_current_list_order(self) -> None:
        ordered_ids: list[str] = []
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it is not None:
                ordered_ids.append(str(it.data(Qt.ItemDataRole.UserRole) or ""))
        self.preset_store.set_preset_order(ordered_ids)

    def _on_rows_moved(self, *_args: object) -> None:
        if self._rebuilding_list:
            return
        cur = self.selected_preset()
        cur_id = cur.id if cur is not None else None
        self._persist_current_list_order()
        self.refresh_list(select_id=cur_id)
        self._notify_changed(None)

    def _move_selected(self, delta: int) -> None:
        row = self.list_widget.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self.list_widget.count():
            return
        cur = self.selected_preset()
        if cur is None:
            return
        ids = [p.id for p in self._all_presets]
        ids[row], ids[target] = ids[target], ids[row]
        self.preset_store.set_preset_order(ids)
        self.refresh_list(select_id=cur.id)
        self._notify_changed(None)

    def _toggle_all_builtins(self) -> None:
        any_vis = self.preset_store.any_builtins_visible()
        self.preset_store.set_all_builtins_hidden(any_vis)
        cur = self.selected_preset()
        self.refresh_list(select_id=cur.id if cur is not None else None)
        self._notify_changed(None)

    def _reset_order_and_visibility(self) -> None:
        self.preset_store.reset_order_and_visibility()
        cur = self.selected_preset()
        self.refresh_list(select_id=cur.id if cur is not None else DEFAULT_STARTUP_PRESET_ID)
        self._notify_changed(None)

    def _set_selected_as_startup(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        self.preset_store.set_preset_visible(preset.id, True)
        self.preset_store.set_startup_preset_id(preset.id)
        self.refresh_list(select_id=preset.id)
        self._notify_changed(None)

    def _toggle_selected_preset_visibility(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        currently_hidden = preset.id in self.preset_store.hidden_preset_ids()
        new_vis = currently_hidden
        self.preset_store.set_preset_visible(preset.id, new_vis)
        self.refresh_list(select_id=preset.id)
        self._notify_changed(preset.id if new_vis else None)

    def _toggle_selected_builtin_visibility(self) -> None:
        """Backwards-compatible alias for toggling the selected preset's visibility."""
        self._toggle_selected_preset_visibility()

    def _customize_selected_builtin(self) -> None:
        preset = self.selected_preset()
        if preset is None or not preset.builtin:
            return
        was_active = preset.id == self._current_active_preset_id()
        clone = self.preset_store.customize_builtin_preset(preset.id)
        if was_active:
            self._active_preset_id = clone.id
        self.refresh_list(select_id=clone.id)
        if was_active:
            self._notify_changed(clone.id, preserve_tab_settings=True)
        else:
            self._notify_changed(None)

    def _duplicate_selected(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        was_active = preset.id == self._current_active_preset_id()
        dup = self.preset_store.duplicate_preset(preset.id)
        if was_active:
            self._active_preset_id = dup.id
        self.refresh_list(select_id=dup.id)
        if was_active:
            self._notify_changed(dup.id, preserve_tab_settings=True)
        else:
            self._notify_changed(None)

    def _apply_custom_metadata(self) -> None:
        preset = self.selected_preset()
        if preset is None or preset.builtin:
            return
        new_name = self.edit_custom_name.text().strip()
        if not new_name:
            QMessageBox.warning(self, "Invalid Name", "Preset name cannot be empty.")
            return
        new_desc = self.edit_custom_desc.toPlainText().strip()
        updated = Preset(
            id=preset.id,
            name=new_name,
            description=new_desc or "User-defined custom compression preset.",
            builtin=False,
            settings=preset.settings.clone(),
        )
        was_active = preset.id == self._current_active_preset_id()
        self.preset_store.upsert_custom_preset(updated)
        is_visible = preset.id not in self.preset_store.hidden_preset_ids()
        self.refresh_list(select_id=preset.id)
        if was_active and is_visible:
            self._notify_changed(preset.id, preserve_tab_settings=True)
        else:
            self._notify_changed(None)

    def _delete_selected_custom(self) -> None:
        preset = self.selected_preset()
        if preset is None or preset.builtin:
            return
        ans = QMessageBox.question(
            self,
            "Delete Custom Preset",
            f"Delete custom preset '{preset.name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.preset_store.delete_custom_preset(preset.id)
        self.refresh_list()
        self._notify_changed(None)

    def _import_presets_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Preset or Pack JSON", "", "JSON Files (*.json)"
        )
        if not path:
            return
        try:
            imported = self.preset_store.import_presets(Path(path), apply_pack_layout=True)
            last_id = imported[-1].id
            hidden = self.preset_store.hidden_preset_ids()
            preferred_vis = next(
                (p.id for p in reversed(imported) if p.id not in hidden),
                None,
            )
            self.refresh_list(select_id=last_id)
            self._notify_changed(preferred_vis)
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", f"Could not load preset JSON:\n{exc}")

    def _export_selected_dialog(self) -> None:
        preset = self.selected_preset()
        if preset is None:
            return
        export_obj = Preset(
            id=preset.id,
            name=preset.name,
            description=preset.description,
            builtin=False,
            settings=preset.settings.clone(),
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Preset JSON",
            _preset_export_filename(preset.name, fallback=preset.id),
            "JSON Files (*.json)",
        )
        if not path:
            return
        try:
            self.preset_store.export_preset(export_obj, Path(path))
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _export_pack_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Custom Preset Pack JSON",
            "pdf_compressor_presets_pack.json",
            "JSON Files (*.json)",
        )
        if not path:
            return
        try:
            self.preset_store.export_preset_pack(Path(path))
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _on_remember_last_toggled(self, checked: bool) -> None:
        self.preset_store.set_remember_last_settings(checked)
        if checked and self._current_settings_provider is not None:
            cur_s = self._current_settings_provider()
            self.preset_store.save_last_session_settings(cur_s, cur_s.preset_id)


class SettingsPanel(QWidget):
    """Granular compression settings panel with Presets, Target File Size, 1-Bit/JBIG2/CCITT, and Tools."""

    settings_changed = Signal()
    tools_changed = Signal()
    presets_changed = Signal()
    scope_requested = Signal(str)  # "global" | "file"
    reset_override_requested = Signal()
    copy_to_global_requested = Signal()

    def __init__(
        self,
        preset_store: PresetStore,
        parent: QWidget | None = None,
        *,
        include_output_tools: bool = True,
        show_scope_bar: bool = True,
        unified_scroll: bool = False,
    ) -> None:
        super().__init__(parent)
        self.preset_store = preset_store
        self._include_output_tools = include_output_tools
        self._show_scope_bar = show_scope_bar
        self._unified_scroll = unified_scroll
        self._edit_scope: str = "global"
        self._presets: list[Preset] = []
        self._loading = False
        self._acrobat_base_tooltips: dict[QWidget, str] = {}
        self._body_scroll: QScrollArea | None = None
        self._wheel_guard: _WheelScrollGuard | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 0, 0, 0)
        root.setSpacing(8)

        # ---- Scope Toggle & Override Context Banner ----
        self.scope_bar = QFrame()
        self.scope_bar.setObjectName("ScopeToggleBar")
        self.scope_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sb_lay = QHBoxLayout(self.scope_bar)
        sb_lay.setContentsMargins(3, 3, 3, 3)
        sb_lay.setSpacing(3)

        self.btn_scope_global = QPushButton("Global Defaults")
        self.btn_scope_global.setObjectName("ScopeBtnGlobal")
        self.btn_scope_global.setCheckable(True)
        self.btn_scope_global.setChecked(True)
        self.btn_scope_global.setFixedHeight(28)
        set_tooltip(self.btn_scope_global, SETTINGS_TOOLTIPS["btn_scope_global"])

        self.btn_scope_file = QPushButton("Selected File")
        self.btn_scope_file.setObjectName("ScopeBtnFile")
        self.btn_scope_file.setCheckable(True)
        self.btn_scope_file.setEnabled(False)
        self.btn_scope_file.setFixedHeight(28)
        set_tooltip(self.btn_scope_file, SETTINGS_TOOLTIPS["btn_scope_file"])

        self._scope_group = QButtonGroup(self)
        self._scope_group.setExclusive(True)
        self._scope_group.addButton(self.btn_scope_global)
        self._scope_group.addButton(self.btn_scope_file)
        self.btn_scope_global.clicked.connect(lambda: self._on_scope_button_clicked("global"))
        self.btn_scope_file.clicked.connect(lambda: self._on_scope_button_clicked("file"))

        sb_lay.addWidget(self.btn_scope_global, stretch=1)
        sb_lay.addWidget(self.btn_scope_file, stretch=1)
        self.scope_bar.setVisible(show_scope_bar)
        root.addWidget(self.scope_bar)

        if self._unified_scroll:
            body_host = QWidget()
            body_lay = QVBoxLayout(body_host)
            body_lay.setContentsMargins(0, 0, 2, 4)
            body_lay.setSpacing(8)
            self._body_scroll = _wrap_scroll(body_host)
            root.addWidget(self._body_scroll, stretch=1)
        else:
            body_lay = root

        self.override_banner = QFrame()
        self.override_banner.setObjectName("OverrideBanner")
        ob_lay = QHBoxLayout(self.override_banner)
        ob_lay.setContentsMargins(10, 6, 8, 6)
        ob_lay.setSpacing(6)

        ob_text = QVBoxLayout()
        ob_text.setContentsMargins(0, 0, 0, 0)
        ob_text.setSpacing(2)
        self.lbl_override_title = QLabel("Editing Override")
        self.lbl_override_title.setWordWrap(True)
        self.lbl_override_title.setStyleSheet("font-weight: 600;")
        self.lbl_override_subtitle = QLabel("Global Defaults are preserved.")
        self.lbl_override_subtitle.setObjectName("MutedLabel")
        self.lbl_override_subtitle.setWordWrap(True)
        ob_text.addWidget(self.lbl_override_title)
        ob_text.addWidget(self.lbl_override_subtitle)
        ob_lay.addLayout(ob_text, stretch=1)

        ob_btns = QVBoxLayout()
        ob_btns.setContentsMargins(0, 0, 0, 0)
        ob_btns.setSpacing(4)
        self.btn_scope_reset = QPushButton("Reset to Global")
        self.btn_scope_reset.setObjectName("ActionBtn")
        self.btn_scope_reset.setFixedHeight(24)
        set_tooltip(self.btn_scope_reset, SETTINGS_TOOLTIPS["btn_scope_reset"])
        self.btn_scope_reset.clicked.connect(self.reset_override_requested.emit)

        self.btn_scope_copy_global = QPushButton("Copy to Global")
        self.btn_scope_copy_global.setObjectName("ActionBtn")
        self.btn_scope_copy_global.setFixedHeight(24)
        set_tooltip(self.btn_scope_copy_global, SETTINGS_TOOLTIPS["btn_scope_copy_global"])
        self.btn_scope_copy_global.clicked.connect(self.copy_to_global_requested.emit)

        ob_btns.addWidget(self.btn_scope_reset)
        ob_btns.addWidget(self.btn_scope_copy_global)
        ob_lay.addLayout(ob_btns)
        self.override_banner.setVisible(False)
        body_lay.addWidget(self.override_banner)

        self.override_accent_line = QFrame()
        self.override_accent_line.setObjectName("OverrideAccentLine")
        self.override_accent_line.setFixedHeight(2)
        self.override_accent_line.setVisible(False)
        body_lay.addWidget(self.override_accent_line)

        # ---- Preset & Mode Card (Minimalist Single-Row Bar + ⋯ Menu) ----
        preset_box = QGroupBox("Preset && Compression Mode")
        p_lay = QVBoxLayout(preset_box)
        p_lay.setSpacing(6)

        row_preset = QHBoxLayout()
        row_preset.setSpacing(5)
        self.combo_preset = QComboBox()
        self.combo_preset.currentIndexChanged.connect(self._on_preset_selected)
        set_tooltip(self.combo_preset, SETTINGS_TOOLTIPS["combo_preset"])
        if self.combo_preset.view() is not None:
            self.combo_preset.view().setToolTipDuration(TOOLTIP_PERSIST_MS)
            if self.combo_preset.view().viewport() is not None:
                self.combo_preset.view().viewport().setToolTipDuration(TOOLTIP_PERSIST_MS)
        row_preset.addWidget(self.combo_preset, stretch=1)

        self.btn_preset_menu = QPushButton("⋯")
        self.btn_preset_menu.setObjectName("IconBtn")
        self.btn_preset_menu.setFixedSize(28, 26)
        set_tooltip(self.btn_preset_menu, SETTINGS_TOOLTIPS["btn_preset_menu"])
        self.btn_preset_menu.clicked.connect(self._show_preset_quick_menu)
        row_preset.addWidget(self.btn_preset_menu)
        p_lay.addLayout(row_preset)

        desc_row = QHBoxLayout()
        desc_row.setSpacing(6)
        self.lbl_preset_desc = QLabel("")
        self.lbl_preset_desc.setWordWrap(True)
        self.lbl_preset_desc.setObjectName("MutedLabel")
        desc_row.addWidget(self.lbl_preset_desc, stretch=1)

        self.btn_revert_preset = QPushButton("Revert")
        self.btn_revert_preset.setObjectName("ActionBtn")
        self.btn_revert_preset.setFixedHeight(22)
        self.btn_revert_preset.setVisible(False)
        set_tooltip(self.btn_revert_preset, SETTINGS_TOOLTIPS["btn_revert_preset"])
        self.btn_revert_preset.clicked.connect(self._revert_to_current_preset)
        desc_row.addWidget(self.btn_revert_preset, alignment=Qt.AlignmentFlag.AlignTop)
        p_lay.addLayout(desc_row)

        # Compression Engine (top-level pipeline switch promoted from Structure tab)
        engine_form = QFormLayout()
        _configure_form(engine_form)
        engine_form.setContentsMargins(0, 2, 0, 0)
        self.combo_engine = QComboBox()
        self.combo_engine.addItem("Auto (Ghostscript / Python)", EngineKind.AUTO)
        self.combo_engine.addItem("Acrobat-Style Maximum Hybrid", EngineKind.ACROBAT_MAX)
        self.combo_engine.addItem("Ghostscript (pdfwrite)", EngineKind.GHOSTSCRIPT)
        self.combo_engine.addItem("Python (pikepdf + Pillow)", EngineKind.PYTHON)
        set_combo_item_tooltips(self.combo_engine, ENGINE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_engine)
        engine_form.addRow("Compression Engine:", self.combo_engine)
        set_row_tooltip(engine_form, self.combo_engine, SETTINGS_TOOLTIPS["engine"])
        p_lay.addLayout(engine_form)
        self.combo_engine.currentIndexChanged.connect(self._on_engine_changed)

        # Mode toggle: Preset/Custom vs Target File Size
        mode_row = QHBoxLayout()
        self.rb_preset_mode = QRadioButton("Preset / Custom Settings")
        self.rb_target_mode = QRadioButton("Target File Size")
        set_tooltip(self.rb_preset_mode, SETTINGS_TOOLTIPS["rb_preset_mode"])
        set_tooltip(self.rb_target_mode, SETTINGS_TOOLTIPS["rb_target_mode"])
        self.rb_preset_mode.setChecked(True)
        self.rb_preset_mode.toggled.connect(self._on_mode_toggled)
        mode_row.addWidget(self.rb_preset_mode)
        mode_row.addWidget(self.rb_target_mode)
        mode_row.addStretch()
        p_lay.addLayout(mode_row)

        # Target File-Size panel (shown when Target File Size mode is active)
        self.target_box = QGroupBox("Target File-Size Limits")
        tf = QFormLayout(self.target_box)
        _configure_form(tf)
        self.spin_target_mb = QDoubleSpinBox()
        self.spin_target_mb.setRange(0.05, 2000.0)
        self.spin_target_mb.setSingleStep(0.5)
        self.spin_target_mb.setDecimals(2)
        self.spin_target_mb.setSuffix(" MB")
        self.spin_target_mb.setValue(5.0)

        self.spin_min_dpi = QSpinBox()
        self.spin_min_dpi.setRange(36, 300)
        self.spin_min_dpi.setValue(72)
        self.spin_min_dpi.setSuffix(" DPI")

        self.spin_min_quality = QSpinBox()
        self.spin_min_quality.setRange(10, 95)
        self.spin_min_quality.setValue(35)

        self.spin_max_passes = QSpinBox()
        self.spin_max_passes.setRange(2, 12)
        self.spin_max_passes.setValue(6)

        tf.addRow("Target Max Size:", self.spin_target_mb)
        tf.addRow("Min Quality Floor (DPI):", self.spin_min_dpi)
        tf.addRow("Min JPEG/JP2 Quality:", self.spin_min_quality)
        tf.addRow("Max Search Passes:", self.spin_max_passes)
        set_row_tooltip(tf, self.spin_target_mb, SETTINGS_TOOLTIPS["target_mb"])
        set_row_tooltip(tf, self.spin_min_dpi, SETTINGS_TOOLTIPS["min_dpi"])
        set_row_tooltip(tf, self.spin_min_quality, SETTINGS_TOOLTIPS["min_quality"])
        set_row_tooltip(tf, self.spin_max_passes, SETTINGS_TOOLTIPS["max_passes"])
        self.target_box.setVisible(False)
        p_lay.addWidget(self.target_box)

        body_lay.addWidget(preset_box)

        # ---- Granular Settings Tabs ----
        if self._unified_scroll:
            self.tabs: QTabWidget = _AutoHeightTabWidget()
            wrap_tab = lambda page: page
        else:
            self.tabs = QTabWidget()
            wrap_tab = _wrap_scroll
        self.tabs.addTab(wrap_tab(self._build_images_tab()), "Images")
        self.tabs.addTab(wrap_tab(self._build_mono_tab()), "1-Bit && JBIG2")
        self.tabs.addTab(wrap_tab(self._build_structure_tab()), "Structure")
        self.tabs.addTab(wrap_tab(self._build_cleanup_tab()), "Cleanup")
        if self._include_output_tools:
            self.tabs.addTab(wrap_tab(self._build_output_tools_tab()), "Output && Tools")
        self.tabs.tabBar().setToolTipDuration(TOOLTIP_PERSIST_MS)
        for idx, tip in SETTINGS_TAB_TOOLTIPS.items():
            if idx < self.tabs.count():
                self.tabs.setTabToolTip(idx, tip)
        if self._unified_scroll:
            body_lay.addWidget(self.tabs)
            body_lay.addStretch()
            self._install_unified_wheel_guard()
        else:
            body_lay.addWidget(self.tabs, stretch=1)

        self._register_acrobat_tooltips(
            self.group_photo_mrc,
            self.group_bin,
            self.group_scan_clean,
            self.group_jbig2,
        )

        self._connect_live_change_signals()
        launch_pid, launch_settings = self.preset_store.resolve_launch_state()
        self._reload_presets(select_id=launch_pid, load_selected=False)
        self.load_settings(launch_settings)
        self._refresh_preset_header_state()
        if self._include_output_tools:
            self.refresh_tool_status()

    # ------------------------------------------------------------------
    # Tab Builders
    # ------------------------------------------------------------------

    def _build_images_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        # Standard & Born-Digital Images group
        g_std = QGroupBox("Standard && Born-Digital Images")
        set_tooltip(g_std, SETTINGS_TOOLTIPS["g_img_std"])
        std_lay = QVBoxLayout(g_std)
        std_lay.setContentsMargins(8, 8, 8, 8)
        std_lay.setSpacing(6)

        self.chk_downsample = QCheckBox("Enable Image Downsampling")
        self.chk_downsample.setChecked(True)
        set_tooltip(self.chk_downsample, SETTINGS_TOOLTIPS["chk_downsample"])
        std_lay.addWidget(self.chk_downsample)

        form = QFormLayout()
        _configure_form(form)
        self.spin_color_dpi = self._dpi_spin(150)
        self.spin_color_thresh = self._dpi_spin(225)
        self.spin_gray_dpi = self._dpi_spin(150)
        self.spin_gray_thresh = self._dpi_spin(225)
        self.spin_mono_dpi = self._dpi_spin(300)
        self.spin_mono_thresh = self._dpi_spin(450)

        self.combo_filter = QComboBox()
        self.combo_filter.addItem("Bicubic", DownsampleFilter.BICUBIC)
        self.combo_filter.addItem("Average", DownsampleFilter.AVERAGE)
        self.combo_filter.addItem("Subsample", DownsampleFilter.SUBSAMPLE)
        set_combo_item_tooltips(self.combo_filter, DOWNSAMPLE_FILTER_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_filter)

        self.combo_img_codec = QComboBox()
        self.combo_img_codec.addItem("Auto (Photo JPEG / UI Indexed Shootout)", ImageCodec.AUTO)
        self.combo_img_codec.addItem("JPEG (/DCTDecode Progressive)", ImageCodec.JPEG)
        self.combo_img_codec.addItem("JPEG 2000 (/JPXDecode)", ImageCodec.JPX)
        self.combo_img_codec.addItem("Indexed Flate (UI / Diagrams)", ImageCodec.INDEXED_FLATE)
        self.combo_img_codec.addItem("Flate / Lossless (PNG Predictor 15)", ImageCodec.FLATE)
        self.combo_img_codec.addItem("JBIG2", ImageCodec.JBIG2)
        set_combo_item_tooltips(self.combo_img_codec, IMAGE_CODEC_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_img_codec)

        q_row, self.slider_quality, self.spin_quality = _make_slider_row(
            1, 100, 75, spin_width=46
        )

        self.combo_color_conv = QComboBox()
        self.combo_color_conv.addItem("Original (Unchanged)", ColorConversion.ORIGINAL)
        self.combo_color_conv.addItem("Convert to sRGB", ColorConversion.SRGB)
        self.combo_color_conv.addItem("Convert to Grayscale", ColorConversion.GRAYSCALE)
        self.combo_color_conv.addItem("Convert to Monochrome B&W", ColorConversion.MONOCHROME)
        set_combo_item_tooltips(self.combo_color_conv, COLOR_CONV_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_color_conv)

        self.spin_ssim_floor = QDoubleSpinBox()
        self.spin_ssim_floor.setRange(0.0, 0.99)
        self.spin_ssim_floor.setSingleStep(0.02)
        self.spin_ssim_floor.setDecimals(2)
        self.spin_ssim_floor.setSpecialValueText("Off (Fixed Quality)")
        self.spin_ssim_floor.setValue(0.0)

        pair_color = self._pair(self.spin_color_dpi, self.spin_color_thresh)
        pair_gray = self._pair(self.spin_gray_dpi, self.spin_gray_thresh)
        pair_mono = self._pair(self.spin_mono_dpi, self.spin_mono_thresh)

        form.addRow("Color DPI / Threshold:", pair_color)
        form.addRow("Gray DPI / Threshold:", pair_gray)
        form.addRow("Mono DPI / Threshold:", pair_mono)
        form.addRow("Downsample Filter:", self.combo_filter)
        form.addRow("Image Codec:", self.combo_img_codec)
        form.addRow("JPEG / JP2 Quality:", q_row)
        form.addRow("SSIM Floor:", self.spin_ssim_floor)
        form.addRow("Color Conversion:", self.combo_color_conv)

        set_row_tooltip(form, pair_color, SETTINGS_TOOLTIPS["color_dpi_row"], apply_to_field=False)
        set_tooltip(pair_color, SETTINGS_TOOLTIPS["color_dpi_row"])
        set_tooltip(self.spin_color_dpi, SETTINGS_TOOLTIPS["color_dpi"])
        set_tooltip(self.spin_color_thresh, SETTINGS_TOOLTIPS["color_thresh"])

        set_row_tooltip(form, pair_gray, SETTINGS_TOOLTIPS["gray_dpi_row"], apply_to_field=False)
        set_tooltip(pair_gray, SETTINGS_TOOLTIPS["gray_dpi_row"])
        set_tooltip(self.spin_gray_dpi, SETTINGS_TOOLTIPS["gray_dpi"])
        set_tooltip(self.spin_gray_thresh, SETTINGS_TOOLTIPS["gray_thresh"])

        set_row_tooltip(form, pair_mono, SETTINGS_TOOLTIPS["mono_dpi_row"], apply_to_field=False)
        set_tooltip(pair_mono, SETTINGS_TOOLTIPS["mono_dpi_row"])
        set_tooltip(self.spin_mono_dpi, SETTINGS_TOOLTIPS["mono_dpi"])
        set_tooltip(self.spin_mono_thresh, SETTINGS_TOOLTIPS["mono_thresh"])

        set_row_tooltip(form, self.combo_filter, SETTINGS_TOOLTIPS["downsample_filter"])
        set_row_tooltip(form, self.combo_img_codec, SETTINGS_TOOLTIPS["img_codec"])
        set_row_tooltip(form, q_row, SETTINGS_TOOLTIPS["quality"])
        set_row_tooltip(form, self.spin_ssim_floor, SETTINGS_TOOLTIPS["ssim_floor"])
        set_row_tooltip(form, self.combo_color_conv, SETTINGS_TOOLTIPS["color_conv"])

        std_lay.addLayout(form)
        lay.addWidget(g_std)

        # Image Optimizations group
        g_opt = QGroupBox("Image Optimizations")
        set_tooltip(g_opt, SETTINGS_TOOLTIPS["g_img_opt"])
        opt_lay = QVBoxLayout(g_opt)
        opt_lay.setContentsMargins(8, 8, 8, 8)
        opt_lay.setSpacing(6)

        self.chk_auto_gray = QCheckBox("Auto-demote neutral RGB images to Grayscale")
        self.chk_opt_smask = QCheckBox("Optimize /SMask alpha & drop all-opaque masks")
        self.chk_crop_clipped = QCheckBox("Trim hidden off-page pixels on unshared images")
        self.chk_lossless_jpeg = QCheckBox("Losslessly strip JPEG EXIF/APPn metadata")
        set_tooltip(self.chk_auto_gray, SETTINGS_TOOLTIPS["chk_auto_gray"])
        set_tooltip(self.chk_opt_smask, SETTINGS_TOOLTIPS["chk_opt_smask"])
        set_tooltip(self.chk_crop_clipped, SETTINGS_TOOLTIPS["chk_crop_clipped"])
        set_tooltip(self.chk_lossless_jpeg, SETTINGS_TOOLTIPS["chk_lossless_jpeg"])
        self.chk_auto_gray.setChecked(False)
        opt_lay.addWidget(self.chk_auto_gray)
        for chk in (
            self.chk_opt_smask,
            self.chk_crop_clipped,
            self.chk_lossless_jpeg,
        ):
            chk.setChecked(True)
            opt_lay.addWidget(chk)
        lay.addWidget(g_opt)

        # Scanned Photo & Mixed MRC Pages (Acrobat-Max only; auto-dimmed otherwise)
        self.group_photo_mrc = QGroupBox("Scanned Photo && Mixed MRC Pages (Acrobat-Max)")
        set_tooltip(self.group_photo_mrc, SETTINGS_TOOLTIPS["g_photo"])
        fp = QFormLayout(self.group_photo_mrc)
        fp.setContentsMargins(8, 8, 8, 8)
        _configure_form(fp)

        self.combo_mixed_mode = QComboBox()
        self.combo_mixed_mode.addItem("Auto (Hybrid MRC / ROI Cutout)", MixedPageMode.AUTO)
        self.combo_mixed_mode.addItem("Hybrid 2/3-Layer MRC", MixedPageMode.MRC)
        self.combo_mixed_mode.addItem("1-Bit Base + Photo ROI Cutouts", MixedPageMode.ROI_CUTOUT)
        self.combo_mixed_mode.addItem("Off (Whole-Page Photo)", MixedPageMode.OFF)
        set_combo_item_tooltips(self.combo_mixed_mode, MIXED_MODE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_mixed_mode)

        self.spin_mrc_bg_dpi = QSpinBox()
        self.spin_mrc_bg_dpi.setRange(72, 250)
        self.spin_mrc_bg_dpi.setSingleStep(10)
        self.spin_mrc_bg_dpi.setValue(120)
        self.spin_mrc_bg_dpi.setSuffix(" DPI")

        self.spin_photo_dpi = QSpinBox()
        self.spin_photo_dpi.setRange(72, 300)
        self.spin_photo_dpi.setSingleStep(10)
        self.spin_photo_dpi.setValue(150)
        self.spin_photo_dpi.setSuffix(" DPI")

        self.combo_photo_codec = QComboBox()
        self.combo_photo_codec.addItem("JPEG 2000 (/JPXDecode)", PhotoCodec.JPX)
        self.combo_photo_codec.addItem("JPEG (/DCTDecode)", PhotoCodec.JPEG)
        set_combo_item_tooltips(self.combo_photo_codec, PHOTO_CODEC_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_photo_codec)

        pq_row, self.slider_photo_quality, self.spin_photo_quality = _make_slider_row(
            1, 100, 70, spin_width=46
        )

        fp.addRow("Mixed Pages:", self.combo_mixed_mode)
        fp.addRow("MRC Background DPI:", self.spin_mrc_bg_dpi)
        fp.addRow("Photo Target DPI:", self.spin_photo_dpi)
        fp.addRow("Photo / MRC Codec:", self.combo_photo_codec)
        fp.addRow("Photo / MRC Quality:", pq_row)
        set_row_tooltip(fp, self.combo_mixed_mode, SETTINGS_TOOLTIPS["mixed_mode"])
        set_row_tooltip(fp, self.spin_mrc_bg_dpi, SETTINGS_TOOLTIPS["mrc_bg_dpi"])
        set_row_tooltip(fp, self.spin_photo_dpi, SETTINGS_TOOLTIPS["photo_dpi"])
        set_row_tooltip(fp, self.combo_photo_codec, SETTINGS_TOOLTIPS["photo_codec"])
        set_row_tooltip(fp, pq_row, SETTINGS_TOOLTIPS["photo_quality"])
        lay.addWidget(self.group_photo_mrc)

        if not self._unified_scroll:
            lay.addStretch()

        self.chk_downsample.toggled.connect(self._sync_enabled_states)
        self.combo_mixed_mode.currentIndexChanged.connect(self._sync_enabled_states)
        return w

    def _build_mono_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        # Subtle notice shown whenever Compression Engine != Acrobat-Max
        self.lbl_mono_engine_hint = QLabel("")
        self.lbl_mono_engine_hint.setWordWrap(True)
        self.lbl_mono_engine_hint.setObjectName("MutedLabel")
        set_tooltip(self.lbl_mono_engine_hint, SETTINGS_TOOLTIPS["acrobat_engine_hint"])
        self.lbl_mono_engine_hint.setVisible(False)
        lay.addWidget(self.lbl_mono_engine_hint)

        # 1-Bit Routing & Binarization group
        self.group_bin = QGroupBox("1-Bit Routing && Binarization")
        set_tooltip(self.group_bin, SETTINGS_TOOLTIPS["g_bin"])
        fb = QFormLayout(self.group_bin)
        fb.setContentsMargins(8, 8, 8, 8)
        _configure_form(fb)

        self.combo_mono_mode = QComboBox()
        self.combo_mono_mode.addItem("Auto (Intelligent)", MonoConversionMode.AUTO)
        self.combo_mono_mode.addItem("Force All Scans", MonoConversionMode.FORCE_ALL_SCANS)
        self.combo_mono_mode.addItem("Off (Keep Color/Gray)", MonoConversionMode.OFF)
        set_combo_item_tooltips(self.combo_mono_mode, MONO_MODE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_mono_mode)

        self.combo_mono_codec = QComboBox()
        self.combo_mono_codec.addItem("Auto (Smart 1-Bit)", MonoCodec.AUTO)
        self.combo_mono_codec.addItem("JBIG2", MonoCodec.JBIG2)
        self.combo_mono_codec.addItem("CCITT Group 4 Only", MonoCodec.CCITT)
        set_combo_item_tooltips(self.combo_mono_codec, MONO_CODEC_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_mono_codec)

        self.spin_text_dpi = QSpinBox()
        self.spin_text_dpi.setRange(150, 600)
        self.spin_text_dpi.setSingleStep(50)
        self.spin_text_dpi.setValue(300)
        self.spin_text_dpi.setSuffix(" DPI")

        self.combo_bin_method = QComboBox()
        self.combo_bin_method.addItem("Auto (Sauvola / Otsu)", BinarizeMethod.AUTO)
        self.combo_bin_method.addItem("Sauvola (Local Adaptive)", BinarizeMethod.SAUVOLA)
        self.combo_bin_method.addItem("Otsu (Global)", BinarizeMethod.OTSU)
        self.combo_bin_method.addItem("Fixed Threshold", BinarizeMethod.FIXED)
        set_combo_item_tooltips(self.combo_bin_method, BINARIZE_METHOD_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_bin_method)

        ft_row, self.slider_fixed_thresh, self.spin_fixed_thresh = _make_slider_row(
            20, 240, 160, spin_width=46
        )
        bias_row, self.slider_darkness, self.spin_darkness = _make_slider_row(
            -100, 100, 0, suffix="%", signed=True, spin_width=54
        )
        hp_row, self.slider_halftone, self.spin_halftone = _make_slider_row(
            0, 100, 55, suffix="%", spin_width=50
        )

        self.chk_force_raster = QCheckBox("Force rasterize vector pages (not recommended)")
        set_tooltip(self.chk_force_raster, SETTINGS_TOOLTIPS["chk_force_raster"])

        fb.addRow("1-Bit Mode:", self.combo_mono_mode)
        fb.addRow("1-Bit Codec:", self.combo_mono_codec)
        fb.addRow("Text Scan DPI:", self.spin_text_dpi)
        fb.addRow("Binarization:", self.combo_bin_method)
        fb.addRow("Fixed Threshold:", ft_row)
        fb.addRow("Darkness / Bleed Bias:", bias_row)
        fb.addRow("Halftone/Photo Protect:", hp_row)
        fb.addRow(self.chk_force_raster)

        set_row_tooltip(fb, self.combo_mono_mode, SETTINGS_TOOLTIPS["mono_mode"])
        set_row_tooltip(fb, self.combo_mono_codec, SETTINGS_TOOLTIPS["mono_codec"])
        set_row_tooltip(fb, self.spin_text_dpi, SETTINGS_TOOLTIPS["text_dpi"])
        set_row_tooltip(fb, self.combo_bin_method, SETTINGS_TOOLTIPS["bin_method"])
        set_row_tooltip(fb, ft_row, SETTINGS_TOOLTIPS["fixed_thresh"])
        set_row_tooltip(fb, bias_row, SETTINGS_TOOLTIPS["darkness_bias"])
        set_row_tooltip(fb, hp_row, SETTINGS_TOOLTIPS["halftone_protect"])
        lay.addWidget(self.group_bin)

        # Scan Cleanup & Preprocessing group
        self.group_scan_clean = QGroupBox("Scan Cleanup && Preprocessing")
        set_tooltip(self.group_scan_clean, SETTINGS_TOOLTIPS["g_scan_clean"])
        sc_lay = QVBoxLayout(self.group_scan_clean)
        sc_lay.setContentsMargins(8, 8, 8, 8)
        sc_lay.setSpacing(6)

        self.chk_bg_norm = QCheckBox("Background Normalization / De-yellowing")
        self.chk_bg_norm.setChecked(True)
        set_tooltip(self.chk_bg_norm, SETTINGS_TOOLTIPS["chk_bg_norm"])
        self.chk_despeckle = QCheckBox("Auto-Despeckle (Remove 1-3 px scanner dust)")
        self.chk_despeckle.setChecked(True)
        set_tooltip(self.chk_despeckle, SETTINGS_TOOLTIPS["chk_despeckle"])
        self.chk_clean_margins = QCheckBox("Clean scanner border bars && margin punch holes")
        self.chk_clean_margins.setChecked(True)
        set_tooltip(self.chk_clean_margins, SETTINGS_TOOLTIPS["chk_clean_margins"])
        self.chk_stroke_smooth = QCheckBox("Smooth 1-px stroke notches (boosts JBIG2/CCITT)")
        self.chk_stroke_smooth.setChecked(True)
        set_tooltip(self.chk_stroke_smooth, SETTINGS_TOOLTIPS["chk_stroke_smooth"])
        self.chk_auto_deskew = QCheckBox("Auto-deskew tilted scans (skips pages with OCR)")
        self.chk_auto_deskew.setChecked(False)
        set_tooltip(self.chk_auto_deskew, SETTINGS_TOOLTIPS["chk_auto_deskew"])

        for chk in (
            self.chk_bg_norm,
            self.chk_despeckle,
            self.chk_clean_margins,
            self.chk_stroke_smooth,
            self.chk_auto_deskew,
        ):
            sc_lay.addWidget(chk)
        lay.addWidget(self.group_scan_clean)

        # JBIG2 Sub-Mode Group (disabled when CCITT Group 4 Only is selected or Engine != Acrobat-Max)
        self.group_jbig2 = QGroupBox("JBIG2 Symbol Encoding Options")
        set_tooltip(self.group_jbig2, SETTINGS_TOOLTIPS["group_jbig2"])
        fj = QFormLayout(self.group_jbig2)
        fj.setContentsMargins(8, 8, 8, 8)
        _configure_form(fj)
        self.combo_jbig2_mode = QComboBox()
        self.combo_jbig2_mode.addItem("Lossless (Exact, No Substitution)", JBIG2Mode.LOSSLESS)
        self.combo_jbig2_mode.addItem("Safe High-Threshold Symbol", JBIG2Mode.SAFE_SYMBOL)
        self.combo_jbig2_mode.addItem("Lossy Symbol + Multi-Page JBIG2Globals", JBIG2Mode.LOSSY_GLOBALS)
        set_combo_item_tooltips(self.combo_jbig2_mode, JBIG2_MODE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_jbig2_mode)

        self.spin_jbig2_thresh = QDoubleSpinBox()
        self.spin_jbig2_thresh.setRange(0.90, 0.98)
        self.spin_jbig2_thresh.setSingleStep(0.01)
        self.spin_jbig2_thresh.setDecimals(2)
        self.spin_jbig2_thresh.setValue(0.92)

        self.spin_jbig2_chunk = QSpinBox()
        self.spin_jbig2_chunk.setRange(10, 300)
        self.spin_jbig2_chunk.setSingleStep(10)
        self.spin_jbig2_chunk.setValue(75)
        self.spin_jbig2_chunk.setSuffix(" pages")

        fj.addRow("JBIG2 Mode:", self.combo_jbig2_mode)
        fj.addRow("Safe Symbol Threshold:", self.spin_jbig2_thresh)
        fj.addRow("JBIG2Globals Chunk:", self.spin_jbig2_chunk)
        set_row_tooltip(fj, self.combo_jbig2_mode, SETTINGS_TOOLTIPS["jbig2_mode"])
        set_row_tooltip(fj, self.spin_jbig2_thresh, SETTINGS_TOOLTIPS["jbig2_thresh"])
        set_row_tooltip(fj, self.spin_jbig2_chunk, SETTINGS_TOOLTIPS["jbig2_chunk"])
        lay.addWidget(self.group_jbig2)
        if not self._unified_scroll:
            lay.addStretch()

        self.combo_mono_codec.currentIndexChanged.connect(self._sync_enabled_states)
        self.combo_bin_method.currentIndexChanged.connect(self._sync_enabled_states)
        self.combo_jbig2_mode.currentIndexChanged.connect(self._sync_enabled_states)
        return w

    def _build_structure_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        # PDF Format & Fonts group
        g_fmt = QGroupBox("PDF Format && Fonts")
        set_tooltip(g_fmt, SETTINGS_TOOLTIPS["g_struct_fmt"])
        fmt_lay = QVBoxLayout(g_fmt)
        fmt_lay.setContentsMargins(8, 8, 8, 8)
        fmt_lay.setSpacing(6)

        form = QFormLayout()
        _configure_form(form)
        self.combo_pdf_ver = QComboBox()
        for ver in ("1.5", "1.4", "1.3", "1.2", "1.7"):
            self.combo_pdf_ver.addItem(f"PDF {ver}", ver)
        set_combo_item_tooltips(self.combo_pdf_ver, PDF_VERSION_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_pdf_ver)

        form.addRow("Target PDF Version:", self.combo_pdf_ver)
        set_row_tooltip(form, self.combo_pdf_ver, SETTINGS_TOOLTIPS["pdf_ver"])
        fmt_lay.addLayout(form)

        self.chk_subset_fonts = QCheckBox("Subset embedded fonts (PyMuPDF & Ghostscript)")
        self.chk_opt_ocr_fonts = QCheckBox("Zero-byte invisible OCR fonts (3 Tr)")
        set_tooltip(self.chk_subset_fonts, SETTINGS_TOOLTIPS["chk_subset_fonts"])
        set_tooltip(self.chk_opt_ocr_fonts, SETTINGS_TOOLTIPS["chk_opt_ocr_fonts"])
        fmt_lay.addWidget(self.chk_subset_fonts)
        fmt_lay.addWidget(self.chk_opt_ocr_fonts)
        lay.addWidget(g_fmt)

        # Streams & Object Optimization group
        g_opt = QGroupBox("Streams && Object Optimization")
        set_tooltip(g_opt, SETTINGS_TOOLTIPS["g_struct_opt"])
        opt_lay = QVBoxLayout(g_opt)
        opt_lay.setContentsMargins(8, 8, 8, 8)
        opt_lay.setSpacing(6)

        self.chk_compress_streams = QCheckBox("Compress & recompress Flate content streams")
        self.chk_compact_vectors = QCheckBox("Compact vector path coordinate precision (0.01 pt)")
        self.chk_prune_res = QCheckBox("Prune unused per-page font & XObject resources")
        self.chk_obj_streams = QCheckBox("Enable PDF 1.5+ compressed object streams")
        self.chk_dedup_xobj = QCheckBox("Deduplicate identical image, font & ICC XObjects")
        self.chk_remove_unused = QCheckBox("Remove unreferenced / orphaned objects")
        self.chk_linearize = QCheckBox("Linearize for Fast Web View")

        set_tooltip(self.chk_compress_streams, SETTINGS_TOOLTIPS["chk_compress_streams"])
        set_tooltip(self.chk_compact_vectors, SETTINGS_TOOLTIPS["chk_compact_vectors"])
        set_tooltip(self.chk_prune_res, SETTINGS_TOOLTIPS["chk_prune_res"])
        set_tooltip(self.chk_obj_streams, SETTINGS_TOOLTIPS["chk_obj_streams"])
        set_tooltip(self.chk_dedup_xobj, SETTINGS_TOOLTIPS["chk_dedup_xobj"])
        set_tooltip(self.chk_remove_unused, SETTINGS_TOOLTIPS["chk_remove_unused"])
        set_tooltip(self.chk_linearize, SETTINGS_TOOLTIPS["chk_linearize"])

        for chk in (
            self.chk_compress_streams,
            self.chk_compact_vectors,
            self.chk_prune_res,
            self.chk_obj_streams,
            self.chk_dedup_xobj,
            self.chk_remove_unused,
            self.chk_linearize,
        ):
            opt_lay.addWidget(chk)
        lay.addWidget(g_opt)
        if not self._unified_scroll:
            lay.addStretch()
        return w

    def _build_cleanup_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        # Metadata & Private Data group
        g_meta = QGroupBox("Metadata && Private Data")
        set_tooltip(g_meta, SETTINGS_TOOLTIPS["g_clean_meta"])
        meta_lay = QVBoxLayout(g_meta)
        meta_lay.setContentsMargins(8, 8, 8, 8)
        meta_lay.setSpacing(6)

        self.chk_strip_meta = QCheckBox("Strip Document Info & XMP metadata")
        self.chk_strip_piece = QCheckBox("Strip /PieceInfo private app data")
        self.chk_strip_thumbs = QCheckBox("Strip embedded page thumbnails")
        self.chk_strip_output_intents = QCheckBox("Strip /OutputIntents CMYK ICC profiles")

        set_tooltip(self.chk_strip_meta, SETTINGS_TOOLTIPS["chk_strip_meta"])
        set_tooltip(self.chk_strip_piece, SETTINGS_TOOLTIPS["chk_strip_piece"])
        set_tooltip(self.chk_strip_thumbs, SETTINGS_TOOLTIPS["chk_strip_thumbs"])
        set_tooltip(self.chk_strip_output_intents, SETTINGS_TOOLTIPS["chk_strip_output_intents"])

        for chk in (
            self.chk_strip_meta,
            self.chk_strip_piece,
            self.chk_strip_thumbs,
            self.chk_strip_output_intents,
        ):
            meta_lay.addWidget(chk)
        lay.addWidget(g_meta)

        # Interactive & Document Elements group
        g_elem = QGroupBox("Interactive && Document Elements")
        set_tooltip(g_elem, SETTINGS_TOOLTIPS["g_clean_elem"])
        elem_lay = QVBoxLayout(g_elem)
        elem_lay.setContentsMargins(8, 8, 8, 8)
        elem_lay.setSpacing(6)

        self.chk_strip_annots = QCheckBox("Strip annotations & comments")
        self.chk_strip_bookmarks = QCheckBox("Strip bookmarks / outlines")
        self.chk_strip_links = QCheckBox("Strip hyperlinks")
        self.chk_strip_js = QCheckBox("Strip JavaScript & document actions")
        self.chk_strip_attach = QCheckBox("Strip embedded file attachments")
        self.chk_strip_struct_tree = QCheckBox("Strip accessibility structure tags (/StructTreeRoot)")
        self.chk_strip_hidden_layers = QCheckBox("Strip hidden Optional Content layers (OFF OCGs)")

        set_tooltip(self.chk_strip_annots, SETTINGS_TOOLTIPS["chk_strip_annots"])
        set_tooltip(self.chk_strip_bookmarks, SETTINGS_TOOLTIPS["chk_strip_bookmarks"])
        set_tooltip(self.chk_strip_links, SETTINGS_TOOLTIPS["chk_strip_links"])
        set_tooltip(self.chk_strip_js, SETTINGS_TOOLTIPS["chk_strip_js"])
        set_tooltip(self.chk_strip_attach, SETTINGS_TOOLTIPS["chk_strip_attach"])
        set_tooltip(self.chk_strip_struct_tree, SETTINGS_TOOLTIPS["chk_strip_struct_tree"])
        set_tooltip(self.chk_strip_hidden_layers, SETTINGS_TOOLTIPS["chk_strip_hidden_layers"])

        form = QFormLayout()
        _configure_form(form)
        self.combo_forms = QComboBox()
        self.combo_forms.addItem("Keep Form Fields", FormHandling.KEEP)
        self.combo_forms.addItem("Flatten Form Fields", FormHandling.FLATTEN)
        self.combo_forms.addItem("Remove Form Fields", FormHandling.REMOVE)
        set_combo_item_tooltips(self.combo_forms, FORM_HANDLING_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_forms)
        form.addRow("AcroForm Fields:", self.combo_forms)
        set_row_tooltip(form, self.combo_forms, SETTINGS_TOOLTIPS["combo_forms"])

        for chk in (
            self.chk_strip_annots,
            self.chk_strip_bookmarks,
            self.chk_strip_links,
            self.chk_strip_js,
            self.chk_strip_attach,
            self.chk_strip_struct_tree,
            self.chk_strip_hidden_layers,
        ):
            elem_lay.addWidget(chk)
        elem_lay.addLayout(form)
        lay.addWidget(g_elem)
        if not self._unified_scroll:
            lay.addStretch()
        return w

    def _build_output_tools_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(10)

        # Output rules
        g_out = QGroupBox("Output Rules && Safety")
        set_tooltip(g_out, SETTINGS_TOOLTIPS["g_out"])
        fo = QFormLayout(g_out)
        fo.setContentsMargins(8, 8, 8, 8)
        _configure_form(fo)
        self.combo_out_mode = QComboBox()
        self.combo_out_mode.addItem("Same folder as input", OutputMode.SAME_FOLDER)
        self.combo_out_mode.addItem("Custom output directory", OutputMode.CUSTOM_DIR)
        set_combo_item_tooltips(self.combo_out_mode, OUTPUT_MODE_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_out_mode)

        self.edit_suffix = QLineEdit("_compressed")

        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.edit_out_dir = QLineEdit()
        self.edit_out_dir.setPlaceholderText("Select custom output folder...")
        self.btn_browse_out = QPushButton("Browse")
        self.btn_browse_out.clicked.connect(self._browse_out_dir)
        dir_row.addWidget(self.edit_out_dir, stretch=1)
        dir_row.addWidget(self.btn_browse_out)

        self.chk_mirror_dirs = QCheckBox("Mirror subfolder hierarchy in custom output dir")
        self.chk_mirror_dirs.setChecked(True)
        set_tooltip(self.chk_mirror_dirs, SETTINGS_TOOLTIPS["chk_mirror_dirs"])

        self.combo_collision = QComboBox()
        self.combo_collision.addItem("Auto-rename (add numbering)", CollisionPolicy.AUTO_RENAME)
        self.combo_collision.addItem("Skip existing output", CollisionPolicy.SKIP)
        self.combo_collision.addItem("Overwrite existing file", CollisionPolicy.OVERWRITE)
        set_combo_item_tooltips(self.combo_collision, COLLISION_ITEM_TOOLTIPS)
        _make_combo_compact(self.combo_collision)

        self.chk_keep_orig = QCheckBox("Keep original if compressed file is larger")
        self.chk_keep_orig.setChecked(True)
        set_tooltip(self.chk_keep_orig, SETTINGS_TOOLTIPS["chk_keep_orig"])

        self.chk_recursive = QCheckBox("Scan dropped/added folders recursively")
        self.chk_recursive.setChecked(True)
        set_tooltip(self.chk_recursive, SETTINGS_TOOLTIPS["chk_recursive"])

        fo.addRow("Destination:", self.combo_out_mode)
        fo.addRow("Filename Suffix:", self.edit_suffix)
        fo.addRow("Output Folder:", dir_row)
        fo.addRow(self.chk_mirror_dirs)
        fo.addRow("If File Exists:", self.combo_collision)
        fo.addRow(self.chk_keep_orig)
        fo.addRow(self.chk_recursive)

        set_row_tooltip(fo, self.combo_out_mode, SETTINGS_TOOLTIPS["out_mode"])
        set_row_tooltip(fo, self.edit_suffix, SETTINGS_TOOLTIPS["suffix"])
        set_row_tooltip(fo, dir_row, SETTINGS_TOOLTIPS["out_dir"], apply_to_field=False)
        set_tooltip(self.edit_out_dir, SETTINGS_TOOLTIPS["out_dir"])
        set_tooltip(self.btn_browse_out, SETTINGS_TOOLTIPS["btn_browse_out"])
        set_row_tooltip(fo, self.combo_collision, SETTINGS_TOOLTIPS["collision"])
        lay.addWidget(g_out)

        # External CLI Tools
        g_tools = QGroupBox("External CLI Tools (Auto-Detected)")
        set_tooltip(g_tools, SETTINGS_TOOLTIPS["g_tools"])
        ft = QFormLayout(g_tools)
        ft.setContentsMargins(8, 8, 8, 8)
        _configure_form(ft)

        gs_row = QHBoxLayout()
        gs_row.setSpacing(6)
        self.edit_gs_path = QLineEdit()
        self.edit_gs_path.setPlaceholderText("Auto-detect gswin64c.exe / gs")
        self.btn_gs_browse = QPushButton("Browse")
        self.btn_gs_browse.clicked.connect(lambda: self._browse_exe(self.edit_gs_path, "Select Ghostscript (gswin64c.exe)"))
        gs_row.addWidget(self.edit_gs_path, stretch=1)
        gs_row.addWidget(self.btn_gs_browse)
        self.lbl_gs_status = QLabel("Detecting...")
        self.lbl_gs_status.setObjectName("MutedLabel")
        self.lbl_gs_status.setWordWrap(True)
        self.lbl_gs_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        jb_row = QHBoxLayout()
        jb_row.setSpacing(6)
        self.edit_jbig2_path = QLineEdit()
        self.edit_jbig2_path.setPlaceholderText("Auto-detect jbig2.exe (optional)")
        self.btn_jbig2_browse = QPushButton("Browse")
        self.btn_jbig2_browse.clicked.connect(lambda: self._browse_exe(self.edit_jbig2_path, "Select jbig2enc (jbig2.exe)"))
        jb_row.addWidget(self.edit_jbig2_path, stretch=1)
        jb_row.addWidget(self.btn_jbig2_browse)
        self.lbl_jbig2_status = QLabel("Detecting...")
        self.lbl_jbig2_status.setObjectName("MutedLabel")
        self.lbl_jbig2_status.setWordWrap(True)
        self.lbl_jbig2_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.btn_redetect = QPushButton("Re-Detect Tools")
        set_tooltip(self.btn_redetect, SETTINGS_TOOLTIPS["btn_redetect"])
        self.btn_redetect.clicked.connect(self.refresh_tool_status)

        ft.addRow("Ghostscript:", gs_row)
        ft.addRow(self.lbl_gs_status)
        ft.addRow("jbig2enc:", jb_row)
        ft.addRow(self.lbl_jbig2_status)
        ft.addRow(self.btn_redetect)

        set_row_tooltip(ft, gs_row, SETTINGS_TOOLTIPS["gs_path"], apply_to_field=False)
        set_tooltip(self.edit_gs_path, SETTINGS_TOOLTIPS["gs_path"])
        set_tooltip(self.btn_gs_browse, SETTINGS_TOOLTIPS["btn_gs_browse"])
        set_row_tooltip(ft, jb_row, SETTINGS_TOOLTIPS["jbig2_path"], apply_to_field=False)
        set_tooltip(self.edit_jbig2_path, SETTINGS_TOOLTIPS["jbig2_path"])
        set_tooltip(self.btn_jbig2_browse, SETTINGS_TOOLTIPS["btn_jbig2_browse"])
        lay.addWidget(g_tools)
        if not self._unified_scroll:
            lay.addStretch()

        self.combo_out_mode.currentIndexChanged.connect(self._sync_enabled_states)
        return w

    @staticmethod
    def _dpi_spin(val: int) -> QSpinBox:
        s = QSpinBox()
        s.setRange(36, 1200)
        s.setSingleStep(10)
        s.setValue(val)
        s.setSuffix(" DPI")
        s.setMinimumWidth(82)
        s.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return s

    @staticmethod
    def _pair(a: QWidget, b: QWidget) -> QWidget:
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(4)
        hl.addWidget(a, stretch=1)
        hl.addWidget(QLabel("/"))
        hl.addWidget(b, stretch=1)
        return w

    # ------------------------------------------------------------------
    # State Sync & Serialization
    # ------------------------------------------------------------------

    def _register_acrobat_tooltips(self, *groups: QGroupBox) -> None:
        """Snapshot base rich tooltips for Acrobat-Max-only sections so disabled reasons can be toggled cleanly."""
        for grp in groups:
            if grp.toolTip():
                self._acrobat_base_tooltips[grp] = grp.toolTip()
            for child in grp.findChildren(QWidget):
                if isinstance(child, QLineEdit) and isinstance(child.parent(), (QSpinBox, QDoubleSpinBox)):
                    continue
                tip = child.toolTip()
                if tip:
                    self._acrobat_base_tooltips[child] = tip

    def _emit_settings_changed(self, *_args: object) -> None:
        if not self._loading:
            self._refresh_preset_header_state()
            self.settings_changed.emit()

    def _install_unified_wheel_guard(self) -> None:
        """Prevent unfocused wheel-interactive controls from stealing scroll gestures inside unified scroll."""
        if self._body_scroll is None or self._body_scroll.widget() is None:
            return
        self._wheel_guard = _WheelScrollGuard(self)
        wheel_types = (QComboBox, QSpinBox, QDoubleSpinBox, QSlider)
        for child in self._body_scroll.widget().findChildren(QWidget):
            if isinstance(child, wheel_types):
                child.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                child.installEventFilter(self._wheel_guard)

    def _connect_live_change_signals(self) -> None:
        """Connect all compression-settings controls to emit `settings_changed` live."""
        # Skip Output & Tools tab (index 4) and top-level controls that already emit explicitly
        output_tab = self.tabs.widget(4) if self._include_output_tools else None
        skip_widgets: set[QWidget] = {
            self.combo_preset,
            self.combo_engine,
            self.rb_preset_mode,
            self.rb_target_mode,
        }
        for child in self.findChildren(QWidget):
            if child in skip_widgets:
                continue
            if output_tab is not None and output_tab.isAncestorOf(child):
                continue
            if isinstance(child, QComboBox):
                child.currentIndexChanged.connect(self._emit_settings_changed)
            elif isinstance(child, (QSpinBox, QDoubleSpinBox)):
                child.valueChanged.connect(self._emit_settings_changed)
            elif isinstance(child, QSlider):
                child.valueChanged.connect(self._emit_settings_changed)
            elif isinstance(child, QCheckBox):
                child.toggled.connect(self._emit_settings_changed)

    # ------------------------------------------------------------------
    # Scope Management API (Global Defaults vs. Per-File Override)
    # ------------------------------------------------------------------

    def edit_scope(self) -> str:
        """Return active editing scope: 'global' or 'file'."""
        return self._edit_scope

    def _on_scope_button_clicked(self, scope: str) -> None:
        if self._loading:
            return
        normalized = "file" if scope == "file" else "global"
        self.scope_requested.emit(normalized)

    def set_scope_ui(
        self,
        scope: str,
        *,
        file_tab_text: str = "Selected File",
        banner_title: str = "",
        banner_subtitle: str = "",
        file_enabled: bool = True,
        has_override: bool = False,
        can_reset: bool = True,
        can_copy_global: bool = True,
    ) -> None:
        """Update the scope toggle bar and amber override banner without emitting `scope_requested`."""
        normalized = "file" if scope == "file" else "global"
        self._edit_scope = normalized
        self.btn_scope_global.blockSignals(True)
        self.btn_scope_file.blockSignals(True)
        try:
            self.btn_scope_file.setText(file_tab_text)
            self.btn_scope_file.setEnabled(file_enabled)
            self.btn_scope_global.setChecked(normalized == "global")
            self.btn_scope_file.setChecked(normalized == "file")
        finally:
            self.btn_scope_global.blockSignals(False)
            self.btn_scope_file.blockSignals(False)

        in_file = normalized == "file"
        self.override_banner.setVisible(self._show_scope_bar and in_file)
        self.override_accent_line.setVisible(self._show_scope_bar and in_file)
        if in_file:
            self.lbl_override_title.setText(banner_title or "Editing File Override")
            self.lbl_override_subtitle.setText(
                banner_subtitle or "Global Defaults are preserved — changes apply only to this file."
            )
            self.btn_scope_reset.setEnabled(has_override and can_reset)
            self.btn_scope_copy_global.setEnabled(can_copy_global)

        if self._include_output_tools and self.tabs.count() > 4:
            self.tabs.setTabText(4, "Output && Tools (Batch)" if in_file else "Output && Tools")

    def sync_presets_from_store(self) -> None:
        """Refresh preset dropdown choices from `PresetStore` without overwriting current widget values."""
        cur_id = str(self.combo_preset.currentData() or "")
        self._populate_preset_combo(select_id=cur_id or None)
        self._refresh_preset_header_state()

    def _on_mode_toggled(self) -> None:
        self.target_box.setVisible(self.rb_target_mode.isChecked())
        if not self._loading:
            self._refresh_preset_header_state()
            self.settings_changed.emit()

    def _on_engine_changed(self) -> None:
        self._sync_enabled_states()
        if not self._loading:
            self._refresh_preset_header_state()
            self.settings_changed.emit()

    def _sync_enabled_states(self) -> None:
        ds = self.chk_downsample.isChecked()
        for w in (
            self.spin_color_dpi,
            self.spin_color_thresh,
            self.spin_gray_dpi,
            self.spin_gray_thresh,
            self.spin_mono_dpi,
            self.spin_mono_thresh,
            self.combo_filter,
        ):
            w.setEnabled(ds)

        engine = self.combo_engine.currentData() or EngineKind.AUTO
        is_acrobat = engine == EngineKind.ACROBAT_MAX
        engine_label = self.combo_engine.currentText() or str(engine.value)

        # Auto-dim Acrobat-Max-only sections when a different compression engine is active
        self.group_photo_mrc.setEnabled(is_acrobat)
        self.group_bin.setEnabled(is_acrobat)
        self.group_scan_clean.setEnabled(is_acrobat)

        # Disable JBIG2 sub-mode group when Engine != Acrobat-Max or CCITT Group 4 Only is selected
        mono_codec = self.combo_mono_codec.currentData()
        self.group_jbig2.setEnabled(is_acrobat and mono_codec != MonoCodec.CCITT)

        jbig2_mode = self.combo_jbig2_mode.currentData()
        self.spin_jbig2_thresh.setEnabled(
            is_acrobat and mono_codec != MonoCodec.CCITT and jbig2_mode == JBIG2Mode.SAFE_SYMBOL
        )
        self.spin_jbig2_chunk.setEnabled(
            is_acrobat and mono_codec != MonoCodec.CCITT and jbig2_mode != JBIG2Mode.LOSSLESS
        )

        bin_method = self.combo_bin_method.currentData()
        fixed_enabled = is_acrobat and bin_method == BinarizeMethod.FIXED
        self.slider_fixed_thresh.setEnabled(fixed_enabled)
        self.spin_fixed_thresh.setEnabled(fixed_enabled)

        mixed_mode = self.combo_mixed_mode.currentData()
        self.spin_mrc_bg_dpi.setEnabled(is_acrobat and mixed_mode != MixedPageMode.OFF)

        # Show concise engine scope hint and attach dynamic hover explanations when dimmed
        self.lbl_mono_engine_hint.setVisible(not is_acrobat)
        if not is_acrobat:
            disabled_msg = (
                f"Compression Engine is currently set to '{engine_label}'. "
                "Switch Compression Engine in Preset & Compression Mode to "
                "'Acrobat-Style Maximum Hybrid' to enable this setting."
            )
            self.lbl_mono_engine_hint.setText(
                f"Dimmed because Compression Engine is '{engine_label}'. "
                "Select 'Acrobat-Style Maximum Hybrid' above to enable 1-bit & JBIG2 options."
            )
            self.tabs.setTabToolTip(
                1,
                append_tooltip_note(
                    SETTINGS_TAB_TOOLTIPS[1],
                    "Inactive with current engine",
                    disabled_msg,
                ),
            )
            for widget, base_tip in self._acrobat_base_tooltips.items():
                set_tooltip(
                    widget,
                    append_tooltip_note(base_tip, "Disabled", disabled_msg),
                )
        else:
            self.tabs.setTabToolTip(1, SETTINGS_TAB_TOOLTIPS[1])
            for widget, base_tip in self._acrobat_base_tooltips.items():
                set_tooltip(widget, base_tip)

        if self._include_output_tools:
            is_custom_dir = self.combo_out_mode.currentData() == OutputMode.CUSTOM_DIR
            self.edit_out_dir.setEnabled(is_custom_dir)
            self.btn_browse_out.setEnabled(is_custom_dir)
            self.chk_mirror_dirs.setEnabled(is_custom_dir)

        if isinstance(self.tabs, _AutoHeightTabWidget):
            self.tabs._sync_page_policies()

    def _set_combo_by_data(self, combo: QComboBox, value: object) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return

    def load_settings(self, s: CompressionSettings) -> None:
        """Populate UI widgets from a `CompressionSettings` instance."""
        self._loading = True
        try:
            self.rb_target_mode.setChecked(s.target_size.enabled)
            self.rb_preset_mode.setChecked(not s.target_size.enabled)
            self.target_box.setVisible(s.target_size.enabled)
            self.spin_target_mb.setValue(s.target_size.target_mb)
            self.spin_min_dpi.setValue(s.target_size.min_dpi)
            self.spin_min_quality.setValue(s.target_size.min_quality)
            self.spin_max_passes.setValue(s.target_size.max_passes)

            self.chk_downsample.setChecked(s.images.enable_downsample)
            self.spin_color_dpi.setValue(s.images.color_dpi)
            self.spin_color_thresh.setValue(s.images.color_threshold_dpi)
            self.spin_gray_dpi.setValue(s.images.gray_dpi)
            self.spin_gray_thresh.setValue(s.images.gray_threshold_dpi)
            self.spin_mono_dpi.setValue(s.images.mono_dpi)
            self.spin_mono_thresh.setValue(s.images.mono_threshold_dpi)
            self._set_combo_by_data(self.combo_filter, s.images.downsample_filter)
            self._set_combo_by_data(self.combo_img_codec, s.images.codec)
            self.slider_quality.setValue(s.images.quality)
            self.spin_ssim_floor.setValue(s.images.ssim_floor)
            self._set_combo_by_data(self.combo_color_conv, s.images.color_conversion)
            self.chk_auto_gray.setChecked(s.images.auto_grayscale_neutral)
            self.chk_opt_smask.setChecked(s.images.optimize_smask)
            self.chk_crop_clipped.setChecked(s.images.crop_clipped_images)
            self.chk_lossless_jpeg.setChecked(s.images.lossless_jpeg_optimize)

            self._set_combo_by_data(self.combo_mono_mode, s.mono.mode)
            self._set_combo_by_data(self.combo_mono_codec, s.mono.mono_codec)
            self.spin_text_dpi.setValue(s.mono.text_dpi)
            self._set_combo_by_data(self.combo_bin_method, s.mono.binarize_method)
            self.slider_fixed_thresh.setValue(s.mono.fixed_threshold)
            self.slider_darkness.setValue(int(round(s.mono.darkness_bias * 100)))
            self.chk_bg_norm.setChecked(s.mono.background_normalize)
            self.chk_despeckle.setChecked(s.mono.auto_despeckle)
            self.chk_clean_margins.setChecked(s.mono.clean_margins)
            self.chk_stroke_smooth.setChecked(s.mono.stroke_smooth)
            self.chk_auto_deskew.setChecked(s.mono.auto_deskew)
            self.slider_halftone.setValue(int(round(s.mono.halftone_protection * 100)))
            self._set_combo_by_data(self.combo_jbig2_mode, s.mono.jbig2_mode)
            self.spin_jbig2_thresh.setValue(s.mono.jbig2_threshold)
            self.spin_jbig2_chunk.setValue(s.mono.jbig2_chunk_size)
            self._set_combo_by_data(self.combo_mixed_mode, s.mono.mixed_mode)
            self.spin_mrc_bg_dpi.setValue(s.mono.mrc_bg_dpi)
            self.spin_photo_dpi.setValue(s.mono.photo_dpi)
            self._set_combo_by_data(self.combo_photo_codec, s.mono.photo_codec)
            self.slider_photo_quality.setValue(s.mono.photo_quality)

            self._set_combo_by_data(self.combo_engine, s.engine)
            self._set_combo_by_data(self.combo_pdf_ver, s.structure.target_pdf_version)
            self.chk_subset_fonts.setChecked(s.structure.subset_fonts)
            self.chk_opt_ocr_fonts.setChecked(s.structure.optimize_ocr_fonts)
            self.chk_compress_streams.setChecked(s.structure.compress_streams)
            self.chk_compact_vectors.setChecked(s.structure.compact_vector_streams)
            self.chk_prune_res.setChecked(s.structure.prune_page_resources)
            self.chk_obj_streams.setChecked(s.structure.object_streams)
            self.chk_dedup_xobj.setChecked(s.structure.deduplicate_xobjects)
            self.chk_remove_unused.setChecked(s.structure.remove_unused_objects)
            self.chk_linearize.setChecked(s.structure.linearize)
            self.chk_force_raster.setChecked(s.force_rasterize)

            self.chk_strip_meta.setChecked(s.cleanup.strip_metadata)
            self.chk_strip_piece.setChecked(
                bool(s.cleanup.strip_piece_info or s.structure.strip_piece_info)
            )
            self.chk_strip_thumbs.setChecked(s.cleanup.strip_thumbnails)
            self.chk_strip_annots.setChecked(s.cleanup.strip_annotations)
            self._set_combo_by_data(self.combo_forms, s.cleanup.form_handling)
            self.chk_strip_bookmarks.setChecked(s.cleanup.strip_bookmarks)
            self.chk_strip_links.setChecked(s.cleanup.strip_hyperlinks)
            self.chk_strip_js.setChecked(s.cleanup.strip_javascript)
            self.chk_strip_attach.setChecked(s.cleanup.strip_attachments)
            self.chk_strip_struct_tree.setChecked(s.cleanup.strip_struct_tree)
            self.chk_strip_hidden_layers.setChecked(s.cleanup.strip_hidden_layers)
            self.chk_strip_output_intents.setChecked(s.cleanup.strip_output_intents)

            self._sync_enabled_states()
        finally:
            self._loading = False

    def collect_settings(self) -> CompressionSettings:
        """Read current UI widget values into a `CompressionSettings` instance."""
        s = CompressionSettings()
        cur_preset = self.current_preset()
        s.preset_id = cur_preset.id if cur_preset else "custom"
        s.engine = EngineKind(self.combo_engine.currentData() or EngineKind.AUTO)
        s.force_rasterize = self.chk_force_raster.isChecked()

        s.target_size.enabled = self.rb_target_mode.isChecked()
        s.target_size.target_mb = float(self.spin_target_mb.value())
        s.target_size.min_dpi = int(self.spin_min_dpi.value())
        s.target_size.min_quality = int(self.spin_min_quality.value())
        s.target_size.max_passes = int(self.spin_max_passes.value())

        s.images.enable_downsample = self.chk_downsample.isChecked()
        s.images.color_dpi = int(self.spin_color_dpi.value())
        s.images.color_threshold_dpi = int(self.spin_color_thresh.value())
        s.images.gray_dpi = int(self.spin_gray_dpi.value())
        s.images.gray_threshold_dpi = int(self.spin_gray_thresh.value())
        s.images.mono_dpi = int(self.spin_mono_dpi.value())
        s.images.mono_threshold_dpi = int(self.spin_mono_thresh.value())
        s.images.downsample_filter = DownsampleFilter(
            self.combo_filter.currentData() or DownsampleFilter.BICUBIC
        )
        s.images.codec = ImageCodec(self.combo_img_codec.currentData() or ImageCodec.AUTO)
        s.images.quality = int(self.slider_quality.value())
        s.images.ssim_floor = float(self.spin_ssim_floor.value())
        s.images.color_conversion = ColorConversion(
            self.combo_color_conv.currentData() or ColorConversion.ORIGINAL
        )
        s.images.auto_grayscale_neutral = self.chk_auto_gray.isChecked()
        s.images.optimize_smask = self.chk_opt_smask.isChecked()
        s.images.crop_clipped_images = self.chk_crop_clipped.isChecked()
        s.images.lossless_jpeg_optimize = self.chk_lossless_jpeg.isChecked()

        s.mono.mode = MonoConversionMode(self.combo_mono_mode.currentData() or MonoConversionMode.AUTO)
        s.mono.mono_codec = MonoCodec(self.combo_mono_codec.currentData() or MonoCodec.AUTO)
        s.mono.text_dpi = int(self.spin_text_dpi.value())
        s.mono.binarize_method = BinarizeMethod(
            self.combo_bin_method.currentData() or BinarizeMethod.AUTO
        )
        s.mono.fixed_threshold = int(self.slider_fixed_thresh.value())
        s.mono.darkness_bias = self.slider_darkness.value() / 100.0
        s.mono.background_normalize = self.chk_bg_norm.isChecked()
        s.mono.auto_despeckle = self.chk_despeckle.isChecked()
        s.mono.clean_margins = self.chk_clean_margins.isChecked()
        s.mono.stroke_smooth = self.chk_stroke_smooth.isChecked()
        s.mono.auto_deskew = self.chk_auto_deskew.isChecked()
        s.mono.halftone_protection = self.slider_halftone.value() / 100.0
        s.mono.jbig2_mode = JBIG2Mode(self.combo_jbig2_mode.currentData() or JBIG2Mode.SAFE_SYMBOL)
        s.mono.jbig2_threshold = float(self.spin_jbig2_thresh.value())
        s.mono.jbig2_chunk_size = int(self.spin_jbig2_chunk.value())
        s.mono.mixed_mode = MixedPageMode(self.combo_mixed_mode.currentData() or MixedPageMode.AUTO)
        s.mono.mrc_bg_dpi = int(self.spin_mrc_bg_dpi.value())
        s.mono.photo_dpi = int(self.spin_photo_dpi.value())
        s.mono.photo_codec = PhotoCodec(self.combo_photo_codec.currentData() or PhotoCodec.JPX)
        s.mono.photo_quality = int(self.slider_photo_quality.value())

        s.structure.target_pdf_version = str(self.combo_pdf_ver.currentData() or "1.5")
        s.structure.subset_fonts = self.chk_subset_fonts.isChecked()
        s.structure.optimize_ocr_fonts = self.chk_opt_ocr_fonts.isChecked()
        s.structure.compress_streams = self.chk_compress_streams.isChecked()
        s.structure.compact_vector_streams = self.chk_compact_vectors.isChecked()
        s.structure.prune_page_resources = self.chk_prune_res.isChecked()
        s.structure.object_streams = self.chk_obj_streams.isChecked()
        strip_piece = self.chk_strip_piece.isChecked()
        s.structure.deduplicate_xobjects = self.chk_dedup_xobj.isChecked()
        s.structure.strip_piece_info = strip_piece
        s.structure.remove_unused_objects = self.chk_remove_unused.isChecked()
        s.structure.linearize = self.chk_linearize.isChecked()

        s.cleanup.strip_metadata = self.chk_strip_meta.isChecked()
        s.cleanup.strip_piece_info = strip_piece
        s.cleanup.strip_thumbnails = self.chk_strip_thumbs.isChecked()
        s.cleanup.strip_annotations = self.chk_strip_annots.isChecked()
        s.cleanup.form_handling = FormHandling(self.combo_forms.currentData() or FormHandling.KEEP)
        s.cleanup.strip_bookmarks = self.chk_strip_bookmarks.isChecked()
        s.cleanup.strip_hyperlinks = self.chk_strip_links.isChecked()
        s.cleanup.strip_javascript = self.chk_strip_js.isChecked()
        s.cleanup.strip_attachments = self.chk_strip_attach.isChecked()
        s.cleanup.strip_struct_tree = self.chk_strip_struct_tree.isChecked()
        s.cleanup.strip_hidden_layers = self.chk_strip_hidden_layers.isChecked()
        s.cleanup.strip_output_intents = self.chk_strip_output_intents.isChecked()
        return s

    def collect_output_settings(self) -> OutputSettings:
        return OutputSettings(
            mode=OutputMode(self.combo_out_mode.currentData() or OutputMode.SAME_FOLDER),
            suffix=self.edit_suffix.text().strip(),
            output_dir=self.edit_out_dir.text().strip(),
            mirror_subfolders=self.chk_mirror_dirs.isChecked(),
            collision_policy=CollisionPolicy(
                self.combo_collision.currentData() or CollisionPolicy.AUTO_RENAME
            ),
            keep_original_if_larger=self.chk_keep_orig.isChecked(),
        )

    def collect_tool_paths(self) -> ToolPaths:
        return ToolPaths(
            ghostscript_path=self.edit_gs_path.text().strip(),
            jbig2enc_path=self.edit_jbig2_path.text().strip(),
        )

    def set_tool_paths(self, tp: ToolPaths) -> None:
        self.edit_gs_path.setText(tp.ghostscript_path)
        self.edit_jbig2_path.setText(tp.jbig2enc_path)
        self.refresh_tool_status()

    def recursive_scan_enabled(self) -> bool:
        return self.chk_recursive.isChecked()

    def show_tools_tab(self) -> None:
        if self._include_output_tools and self.tabs.count() > 4:
            self.tabs.setCurrentIndex(4)

    # ------------------------------------------------------------------
    # Presets CRUD, Minimalist Quick Menu & Preset Manager Dialog
    # ------------------------------------------------------------------

    def _fallback_select_id(self, requested_id: str | None = None) -> str:
        ids = {p.id for p in self._presets}
        if not ids:
            return CUSTOM_MANUAL_PRESET_ID
        if requested_id and requested_id in ids:
            return requested_id
        startup_id = self.preset_store.startup_preset_id()
        if startup_id in ids:
            return startup_id
        if DEFAULT_STARTUP_PRESET_ID in ids:
            return DEFAULT_STARTUP_PRESET_ID
        return self._presets[0].id

    def _populate_preset_combo(self, select_id: str | None = None) -> int:
        self._presets = self.preset_store.list_presets()
        any_builtins = any(p.builtin for p in self._presets)
        startup_id = self.preset_store.startup_preset_id()
        target_id = self._fallback_select_id(select_id)

        self.combo_preset.blockSignals(True)
        sel_idx = 0
        try:
            self.combo_preset.clear()
            if not self._presets:
                self.combo_preset.addItem("Custom Settings", CUSTOM_MANUAL_PRESET_ID)
                self.combo_preset.setItemData(
                    0,
                    build_manual_custom_settings_tooltip(),
                    Qt.ItemDataRole.ToolTipRole,
                )
                sel_idx = 0
            else:
                for idx, p in enumerate(self._presets):
                    label = format_preset_dropdown_label(
                        p,
                        any_builtins_visible=any_builtins,
                        startup_default_id=startup_id,
                    )
                    self.combo_preset.addItem(label, p.id)
                    self.combo_preset.setItemData(
                        idx, build_preset_tooltip(p), Qt.ItemDataRole.ToolTipRole
                    )
                    if p.id == target_id:
                        sel_idx = idx
            self.combo_preset.setCurrentIndex(sel_idx)
            _make_combo_compact(self.combo_preset)
        finally:
            self.combo_preset.blockSignals(False)
        return sel_idx

    def _reload_presets(
        self, select_id: str | None = None, *, load_selected: bool = True
    ) -> None:
        sel_idx = self._populate_preset_combo(select_id=select_id)
        self.presets_changed.emit()
        if load_selected and self._presets:
            self._on_preset_selected(sel_idx)
        else:
            self._refresh_preset_header_state()

    def presets(self) -> list[Preset]:
        """Return currently visible presets in user-configured order."""
        return list(self._presets)

    def selected_preset_id(self) -> str:
        """Return active dropdown preset ID, or `CUSTOM_MANUAL_PRESET_ID` when in zero-preset manual mode."""
        return str(self.combo_preset.currentData() or CUSTOM_MANUAL_PRESET_ID)

    def is_preset_dirty(self) -> bool:
        """Return True when current tab controls differ from the selected preset's saved settings."""
        cur = self.current_preset()
        if cur is None:
            return False
        cur_d = cur.settings.to_dict()
        snap_d = self.collect_settings().to_dict()
        cur_d.pop("preset_id", None)
        cur_d.pop("page_overrides", None)
        snap_d.pop("preset_id", None)
        snap_d.pop("page_overrides", None)
        return cur_d != snap_d

    def _refresh_preset_header_state(self) -> None:
        cur = self.current_preset()
        dirty = self.is_preset_dirty()
        any_builtins = any(p.builtin for p in self._presets)
        startup_id = self.preset_store.startup_preset_id()

        # Keep combo item labels synced with dirty indicator `•` without firing selection change
        self.combo_preset.blockSignals(True)
        try:
            for idx, p in enumerate(self._presets):
                if idx < self.combo_preset.count():
                    lbl = format_preset_dropdown_label(
                        p,
                        any_builtins_visible=any_builtins,
                        startup_default_id=startup_id,
                        dirty=(dirty and cur is not None and p.id == cur.id),
                    )
                    if self.combo_preset.itemText(idx) != lbl:
                        self.combo_preset.setItemText(idx, lbl)
        finally:
            self.combo_preset.blockSignals(False)

        if cur is None:
            self.lbl_preset_desc.setText(
                "Manual compression settings — adjust any tab below or open ⋯ to save as a preset."
            )
            set_tooltip(self.lbl_preset_desc, build_manual_custom_settings_tooltip())
            self.btn_revert_preset.setVisible(False)
            return

        desc = f"(Modified) {cur.description}" if dirty else cur.description
        self.lbl_preset_desc.setText(desc)
        set_tooltip(self.lbl_preset_desc, build_preset_tooltip(cur))
        self.btn_revert_preset.setVisible(dirty)

    def select_preset_by_id(self, preset_id: str) -> bool:
        """Select a preset in the dropdown by ID (triggers preset load & `settings_changed`)."""
        for i in range(self.combo_preset.count()):
            if self.combo_preset.itemData(i) == preset_id:
                self.combo_preset.setCurrentIndex(i)
                return True
        return False

    def apply_external_settings(self, s: CompressionSettings) -> None:
        """Apply settings edited externally (e.g. from the Inspector) without echoing `settings_changed`."""
        self.load_settings(s)
        if s.preset_id and self._presets:
            self.combo_preset.blockSignals(True)
            try:
                for i in range(self.combo_preset.count()):
                    if self.combo_preset.itemData(i) == s.preset_id:
                        self.combo_preset.setCurrentIndex(i)
                        break
            finally:
                self.combo_preset.blockSignals(False)
        self._refresh_preset_header_state()

    def current_preset(self) -> Preset | None:
        idx = self.combo_preset.currentIndex()
        if 0 <= idx < len(self._presets):
            return self._presets[idx]
        return None

    def _on_preset_selected(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._presets):
            self._refresh_preset_header_state()
            return
        preset = self._presets[idx]
        self.load_settings(preset.settings)
        self._refresh_preset_header_state()
        self.settings_changed.emit()

    def _revert_to_current_preset(self) -> None:
        cur = self.current_preset()
        if cur is None:
            return
        self.load_settings(cur.settings)
        self._refresh_preset_header_state()
        self.settings_changed.emit()

    def _build_preset_quick_menu(self) -> QMenu:
        cur = self.current_preset()
        dirty = self.is_preset_dirty()
        is_custom = bool(cur is not None and not cur.builtin)
        is_builtin = bool(cur is not None and cur.builtin)
        safe_name = _escape_menu_text(cur.name) if cur is not None else ""
        startup_id = self.preset_store.startup_preset_id()
        hidden_cnt = len(self.preset_store.hidden_preset_ids())

        menu = QMenu(self)
        menu.setToolTipsVisible(True)

        # Group 1 — Save / Update / Revert (current settings)
        update_lbl = f'Update "{safe_name}"' if is_custom and cur is not None else "Update Custom Preset"
        act_update = menu.addAction(update_lbl)
        act_update.setEnabled(bool(is_custom and dirty))
        if is_custom and dirty:
            act_update.setToolTip(SETTINGS_TOOLTIPS["btn_update_preset"])
        elif is_custom:
            act_update.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_update_preset"],
                    "Disabled",
                    "Current settings already match this saved preset.",
                )
            )
        elif is_builtin:
            act_update.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_update_preset"],
                    "Disabled",
                    "Built-in presets are read-only. Use 'Save as New Preset…' to save your current overrides directly, or 'Customize (Clone & Hide Built-in)' to create an editable clone and then update it.",
                )
            )
        else:
            act_update.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_update_preset"],
                    "Disabled",
                    "No custom preset is selected. Use 'Save as New Preset…' to create one.",
                )
            )
        act_update.triggered.connect(self._update_active_custom_preset_settings)

        act_save_new = menu.addAction("Save as New Preset…")
        act_save_new.setToolTip(SETTINGS_TOOLTIPS["btn_save_preset"])
        act_save_new.triggered.connect(self._save_as_new_preset)

        act_revert = menu.addAction("Revert Unsaved Changes")
        act_revert.setEnabled(bool(cur is not None and dirty))
        if cur is not None and dirty:
            act_revert.setToolTip(SETTINGS_TOOLTIPS["btn_revert_preset"])
        elif cur is None:
            act_revert.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_revert_preset"],
                    "Disabled",
                    "No saved preset is currently selected.",
                )
            )
        else:
            act_revert.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_revert_preset"],
                    "Disabled",
                    "Current settings already match this saved preset.",
                )
            )
        act_revert.triggered.connect(self._revert_to_current_preset)

        menu.addSeparator()

        # Group 2 — Active Preset Management
        act_edit_meta = menu.addAction("Rename / Edit Description…")
        act_edit_meta.setEnabled(is_custom)
        if is_custom:
            act_edit_meta.setToolTip(SETTINGS_TOOLTIPS["menu_rename_preset"])
        elif is_builtin:
            act_edit_meta.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["menu_rename_preset"],
                    "Disabled",
                    "Built-in presets are read-only.",
                )
            )
        else:
            act_edit_meta.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["menu_rename_preset"],
                    "Disabled",
                    "No custom preset is currently selected.",
                )
            )
        act_edit_meta.triggered.connect(self._rename_custom_preset_dialog)

        act_dup = menu.addAction("Duplicate Preset")
        act_dup.setEnabled(cur is not None)
        if cur is not None:
            act_dup.setToolTip(SETTINGS_TOOLTIPS["btn_dup_preset"])
        else:
            act_dup.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_dup_preset"],
                    "Disabled",
                    "No saved preset is selected. Use 'Save as New Preset…' instead.",
                )
            )
        act_dup.triggered.connect(self._duplicate_preset)

        if is_builtin:
            act_customize = menu.addAction("Customize (Clone && Hide Built-in)")
            act_customize.setToolTip(SETTINGS_TOOLTIPS["mgr_customize_builtin"])
            act_customize.triggered.connect(self._customize_current_builtin)

        is_cur_startup = bool(cur is not None and cur.id == startup_id)
        act_startup = menu.addAction(
            "★ Startup Default" if is_cur_startup else "★ Set as Startup Default"
        )
        act_startup.setEnabled(bool(cur is not None and not is_cur_startup))
        if cur is None:
            act_startup.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["mgr_set_startup"],
                    "Disabled",
                    "No saved preset is currently selected.",
                )
            )
        elif is_cur_startup:
            act_startup.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["mgr_set_startup"],
                    "Active",
                    "This preset is already your pinned Startup Default.",
                )
            )
        else:
            act_startup.setToolTip(SETTINGS_TOOLTIPS["mgr_set_startup"])
        act_startup.triggered.connect(self._set_current_as_startup_default)

        if cur is None:
            act_hide_del = menu.addAction("Hide / Delete Preset")
            act_hide_del.setEnabled(False)
            act_hide_del.setToolTip(
                append_tooltip_note(
                    SETTINGS_TOOLTIPS["btn_del_preset"],
                    "Disabled",
                    "No saved preset is currently selected.",
                )
            )
        elif cur.builtin:
            act_hide_del = menu.addAction(f'Hide "{safe_name}"')
            act_hide_del.setToolTip(SETTINGS_TOOLTIPS["btn_hide_preset"])
            act_hide_del.triggered.connect(self._hide_current_preset)
        else:
            act_hide = menu.addAction(f'Hide "{safe_name}"')
            act_hide.setToolTip(SETTINGS_TOOLTIPS["btn_hide_custom_preset"])
            act_hide.triggered.connect(self._hide_current_preset)

            act_del = menu.addAction(f'Delete "{safe_name}"')
            act_del.setToolTip(SETTINGS_TOOLTIPS["btn_del_preset"])
            act_del.triggered.connect(self._delete_preset)

        menu.addSeparator()

        # Group 3 — Import / Export
        act_imp = menu.addAction("Import Preset / Pack…")
        act_imp.setToolTip(SETTINGS_TOOLTIPS["btn_imp_preset"])
        act_imp.triggered.connect(self._import_preset)

        exp_lbl = "Export Current Preset…" if cur is not None else "Export Current Settings…"
        act_exp = menu.addAction(exp_lbl)
        act_exp.setToolTip(SETTINGS_TOOLTIPS["btn_exp_preset"])
        act_exp.triggered.connect(self._export_preset)

        menu.addSeparator()

        # Group 4 — Preset Manager
        mgr_lbl = (
            f"Manage Compression Presets… ({hidden_cnt} hidden)"
            if hidden_cnt > 0
            else "Manage Compression Presets…"
        )
        act_mgr = menu.addAction(mgr_lbl)
        act_mgr.setToolTip(SETTINGS_TOOLTIPS["menu_manage_presets"])
        act_mgr.triggered.connect(self.open_preset_manager)
        return menu

    def _show_preset_quick_menu(self) -> None:
        menu = self._build_preset_quick_menu()
        pos = self.btn_preset_menu.mapToGlobal(QPoint(0, self.btn_preset_menu.height() + 2))
        menu.exec(pos)

    def _create_preset_manager_dialog(self) -> PresetManagerDialog:
        """Construct the `Manage Compression Presets` dialog wired to this SettingsPanel."""
        cur = self.current_preset()
        initial_id = cur.id if cur is not None else None

        def _on_mgr_changed(
            preferred_select_id: str | None,
            *,
            preserve_tab_settings: bool = False,
        ) -> None:
            keep_id = preferred_select_id or str(self.combo_preset.currentData() or "")
            prev_preset = self.current_preset()
            self._populate_preset_combo(select_id=keep_id)
            self.presets_changed.emit()
            new_cur = self.current_preset()
            if preserve_tab_settings:
                self._refresh_preset_header_state()
                self.settings_changed.emit()
            elif preferred_select_id and new_cur is not None and new_cur.id == preferred_select_id:
                self.load_settings(new_cur.settings)
                self._refresh_preset_header_state()
                self.settings_changed.emit()
            elif prev_preset is not None and new_cur is not None and prev_preset.id != new_cur.id:
                self.load_settings(new_cur.settings)
                self._refresh_preset_header_state()
                self.settings_changed.emit()
            else:
                self._refresh_preset_header_state()

        return PresetManagerDialog(
            self.preset_store,
            self,
            initial_select_id=initial_id,
            active_preset_id_provider=lambda: (
                c.id if (c := self.current_preset()) is not None else None
            ),
            current_settings_provider=self.collect_settings,
            on_changed=_on_mgr_changed,
        )

    def open_preset_manager(self) -> None:
        """Open the modal `Manage Compression Presets` dialog."""
        dlg = self._create_preset_manager_dialog()
        dlg.exec()

    def _save_as_new_preset(self) -> None:
        cur = self.current_preset()
        default_name = f"{cur.name} Custom" if (cur and cur.builtin) else (cur.name if cur else "My Custom Preset")
        name, ok = QInputDialog.getText(self, "Save as New Preset", "Preset Name:", text=default_name)
        if not ok or not name.strip():
            return
        desc, ok = self._prompt_preset_description(
            cur.description if (cur and not cur.builtin) else ""
        )
        if not ok:
            return
        pid = f"custom-{uuid.uuid4().hex[:8]}"
        snap = self.collect_settings()
        snap.preset_id = pid
        new_preset = Preset(
            id=pid,
            name=name.strip(),
            description=desc.strip() or "User-defined custom compression preset.",
            builtin=False,
            settings=snap,
        )
        self.preset_store.upsert_custom_preset(
            new_preset, insert_after_id=(cur.id if cur is not None else None)
        )
        self._reload_presets(select_id=pid)

    def _save_custom_preset(self) -> None:
        """Backwards-compatible alias for saving a new custom preset."""
        self._save_as_new_preset()

    def _update_active_custom_preset_settings(self) -> None:
        cur = self.current_preset()
        if not cur or cur.builtin:
            return
        snap = self.collect_settings()
        snap.preset_id = cur.id
        updated = Preset(
            id=cur.id,
            name=cur.name,
            description=cur.description,
            builtin=False,
            settings=snap,
        )
        self.preset_store.upsert_custom_preset(updated)
        self._reload_presets(select_id=cur.id, load_selected=False)
        self.settings_changed.emit()

    def _rename_custom_preset_dialog(self) -> None:
        cur = self.current_preset()
        if not cur or cur.builtin:
            return
        name, ok = QInputDialog.getText(
            self,
            "Rename Custom Preset",
            "Preset Name:",
            text=cur.name,
        )
        if not ok or not name.strip():
            return
        desc, ok = self._prompt_preset_description(cur.description)
        if not ok:
            return
        saved_settings = cur.settings.clone()
        saved_settings.preset_id = cur.id
        updated_preset = Preset(
            id=cur.id,
            name=name.strip(),
            description=desc.strip() or "User-defined custom compression preset.",
            builtin=False,
            settings=saved_settings,
        )
        self.preset_store.upsert_custom_preset(updated_preset)
        self._reload_presets(select_id=cur.id, load_selected=False)

    def _prompt_preset_description(self, initial_text: str) -> tuple[str, bool]:
        dlg = QDialog(self)
        dlg.setWindowTitle("Preset Description")
        dlg.setSizeGripEnabled(True)
        dlg.setMinimumSize(320, 180)
        dlg.resize(480, 240)

        layout = QVBoxLayout(dlg)
        label = QLabel("Description (optional):", dlg)
        layout.addWidget(label)

        editor = QPlainTextEdit(dlg)
        editor.setPlainText(initial_text)
        editor.selectAll()
        layout.addWidget(editor, stretch=1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            dlg,
        )
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            return editor.toPlainText(), True
        return "", False

    def _duplicate_preset(self) -> None:
        cur = self.current_preset()
        if cur is None:
            return
        dup = self.preset_store.duplicate_preset(cur.id)
        self._reload_presets(select_id=dup.id, load_selected=False)
        self.settings_changed.emit()

    def _customize_current_builtin(self) -> None:
        cur = self.current_preset()
        if cur is None or not cur.builtin:
            return
        clone = self.preset_store.customize_builtin_preset(cur.id)
        self._reload_presets(select_id=clone.id, load_selected=False)
        self.settings_changed.emit()

    def _set_current_as_startup_default(self) -> None:
        cur = self.current_preset()
        if cur is None:
            return
        self.preset_store.set_startup_preset_id(cur.id)
        self._refresh_preset_header_state()
        self.presets_changed.emit()

    def _hide_current_preset(self) -> None:
        cur = self.current_preset()
        if cur is None:
            return
        self.preset_store.set_preset_visible(cur.id, False)
        remaining = self.preset_store.list_presets()
        # Only load next preset if one remains; in zero-preset mode, keep current manual settings intact
        self._reload_presets(select_id=None, load_selected=bool(remaining))

    def _hide_current_builtin(self) -> None:
        """Backwards-compatible alias for hiding the currently selected built-in preset."""
        cur = self.current_preset()
        if cur is None or not cur.builtin:
            return
        self._hide_current_preset()

    def _delete_preset(self) -> None:
        cur = self.current_preset()
        if not cur or cur.builtin:
            return
        ans = QMessageBox.question(
            self,
            "Delete Custom Preset",
            f"Delete custom preset '{cur.name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.preset_store.delete_custom_preset(cur.id)
            remaining = self.preset_store.list_presets()
            self._reload_presets(select_id=None, load_selected=bool(remaining))

    def _export_preset(self) -> None:
        cur = self.current_preset()
        preset = Preset(
            id=cur.id if cur else f"custom-{uuid.uuid4().hex[:8]}",
            name=cur.name if cur else "Custom Settings",
            description=cur.description if cur else "",
            builtin=False,
            settings=self.collect_settings(),
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Preset JSON",
            _preset_export_filename(preset.name, fallback=preset.id),
            "JSON Files (*.json)",
        )
        if path:
            try:
                self.preset_store.export_preset(preset, Path(path))
            except Exception as exc:
                QMessageBox.warning(self, "Export Failed", str(exc))

    def _import_preset(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Preset or Pack JSON", "", "JSON Files (*.json)"
        )
        if path:
            try:
                imported = self.preset_store.import_presets(Path(path), apply_pack_layout=True)
                hidden = self.preset_store.hidden_preset_ids()
                preferred = next(
                    (p.id for p in reversed(imported) if p.id not in hidden),
                    None,
                )
                self._reload_presets(select_id=preferred)
            except Exception as exc:
                QMessageBox.warning(self, "Import Failed", f"Could not load preset JSON:\n{exc}")

    # ------------------------------------------------------------------
    # File Browsers & External Tool Detection
    # ------------------------------------------------------------------

    def _browse_out_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select Output Directory", self.edit_out_dir.text())
        if d:
            self.edit_out_dir.setText(d)

    def _browse_exe(self, line_edit: QLineEdit, title: str) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self, title, line_edit.text(), "Executables (*.exe *.bat);;All Files (*)"
        )
        if f:
            line_edit.setText(f)
            self.refresh_tool_status()

    def refresh_tool_status(self) -> None:
        info = detect_all_tools(self.collect_tool_paths())
        gs = info["ghostscript"]
        jb = info["jbig2enc"]
        if gs.available:
            self.lbl_gs_status.setText(f"Detected: {gs.version} ({gs.path})")
            self.lbl_gs_status.setStyleSheet("color: #22C55E;")
            set_tooltip(
                self.lbl_gs_status,
                format_tooltip(
                    "Ghostscript Detected",
                    "Ghostscript is ready for pdfwrite compression and distiller font subsetting.",
                    bullets=[("Version", gs.version), ("Executable", gs.path)],
                ),
            )
        else:
            self.lbl_gs_status.setText("Not found — using pure-Python pikepdf/Pillow fallback.")
            self.lbl_gs_status.setStyleSheet("color: #F59E0B;")
            set_tooltip(
                self.lbl_gs_status,
                format_tooltip(
                    "Ghostscript Not Found",
                    "Ghostscript was not found on PATH or in standard Program Files folders. Standard presets automatically use the pure-Python pikepdf/Pillow engine.",
                    tip="Install Ghostscript or click Browse above to select gswin64c.exe manually.",
                ),
            )

        if jb.available:
            self.lbl_jbig2_status.setText(f"Detected: {jb.version} ({jb.path})")
            self.lbl_jbig2_status.setStyleSheet("color: #22C55E;")
            set_tooltip(
                self.lbl_jbig2_status,
                format_tooltip(
                    "jbig2enc Detected",
                    "jbig2enc is ready for JBIG2 symbol-dictionary compression and multi-page JBIG2Globals.",
                    bullets=[("Version", jb.version), ("Executable", jb.path)],
                ),
            )
        else:
            self.lbl_jbig2_status.setText(
                "Not found — 1-bit scans will use CCITT Group 4 (/CCITTFaxDecode)."
            )
            self.lbl_jbig2_status.setStyleSheet("color: #F59E0B;")
            set_tooltip(
                self.lbl_jbig2_status,
                format_tooltip(
                    "jbig2enc Not Found (Optional)",
                    "jbig2enc was not detected. 1-bit monochrome scans and Hybrid MRC masks automatically use lossless CCITT Group 4 (/CCITTFaxDecode).",
                    tip="Install jbig2enc or click Browse above to select jbig2.exe to enable JBIG2 symbol dictionaries.",
                ),
            )
        self.tools_changed.emit()
