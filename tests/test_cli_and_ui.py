"""CLI, Ghostscript integration, and offscreen PySide6 GUI smoke tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import fitz
import pikepdf
import pytest

from pdf_compressor.cli import main as cli_main
from pdf_compressor.core.models import (
    ColorConversion,
    EngineKind,
    ImageCodec,
    JobItem,
    JobStatus,
    MixedPageMode,
    MonoCodec,
    PageOverride,
    get_builtin_preset,
)
from pdf_compressor.core.tools import find_ghostscript
from pdf_compressor.core.worker import compress_pdf
from tests.test_core import _insert_scanned_page_with_ocr, _make_color_photo_image, _make_text_scan_image


@pytest.fixture(autouse=True)
def _isolate_appdata_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure GUI tests never read or mutate the user's real %APPDATA%\\PDFCompressor config."""
    isolated = tmp_path / "isolated_appdata"
    isolated.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("APPDATA", str(isolated))


def test_cli_compress_and_analyze_mono_codec_ccitt(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "cli_scan.pdf"
    dst = tmp_path / "cli_scan_out.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="CLI OCR Preservation Test")
    doc.save(str(src))
    doc.close()

    rc = cli_main(
        [
            "compress",
            str(src),
            "-o",
            str(dst),
            "--preset",
            "acrobat-max",
            "--mono-codec",
            "ccitt",
            "--pdf-version",
            "1.3",
            "--despeckle",
        ]
    )
    assert rc == 0
    assert dst.is_file()

    with pikepdf.open(str(dst)) as pdf:
        assert float(pdf.pdf_version) <= 1.3
        im = next(iter(pdf.pages[0].obj["/Resources"]["/XObject"].values()))
        assert str(im.stream_dict["/Filter"]) == "/CCITTFaxDecode"

    rc_an = cli_main(["analyze", str(dst), "--json"])
    assert rc_an == 0
    captured = capsys.readouterr()
    # Extract the JSON object from stdout (compress printed lines before analyze)
    json_start = captured.out.find("{")
    data = json.loads(captured.out[json_start:])
    assert data["page_count"] == 1
    assert data["categories"]["Images"] > 0


def test_ghostscript_real_pipeline_when_installed(tmp_path: Path) -> None:
    gs = find_ghostscript()
    if not gs.available:
        pytest.skip("Ghostscript not installed in this environment.")

    src = tmp_path / "gs_input.pdf"
    dst = tmp_path / "gs_output.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_color_photo_image(900, 1200), ocr_text="GS Vector/OCR Check")
    doc.save(str(src), deflate=False)
    doc.close()

    settings = get_builtin_preset("ebook").settings
    settings.engine = EngineKind.GHOSTSCRIPT
    res = compress_pdf(src, dst, settings)
    assert res.status == JobStatus.DONE
    assert res.engine_used == "ghostscript"
    assert res.compressed_size < res.original_size


def test_pyside6_gui_startup_and_ccitt_controls(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from pdf_compressor.ui.inspector_dialog import InspectorDialog
    from pdf_compressor.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()

    # Verify 1-Bit Codec selector disables JBIG2 group ONLY when CCITT Group 4 Only is chosen
    sp = win.settings_panel
    orig_preset_idx = sp.combo_preset.currentIndex()
    for idx in range(sp.combo_preset.count()):
        sp.combo_preset.setCurrentIndex(idx)
        preset = sp.current_preset()
        if preset is not None and preset.builtin:
            assert sp.chk_auto_gray.isChecked() is False, preset.id
            assert sp.collect_settings().images.auto_grayscale_neutral is False, preset.id
    sp.combo_preset.setCurrentIndex(orig_preset_idx)
    sp._set_combo_by_data(sp.combo_mono_codec, MonoCodec.AUTO)
    assert sp.group_jbig2.isEnabled() is True

    sp._set_combo_by_data(sp.combo_mono_codec, MonoCodec.JBIG2)
    assert sp.group_jbig2.isEnabled() is True

    sp._set_combo_by_data(sp.combo_mono_codec, MonoCodec.CCITT)
    assert sp.group_jbig2.isEnabled() is False
    assert sp.collect_settings().mono.mono_codec == MonoCodec.CCITT

    # Verify InspectorDialog instantiates cleanly & contains Force 1-Bit CCITT G4 override
    pdf_path = tmp_path / "ui_inspect.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(400, 500), ocr_text="UI Inspector Page")
    doc.save(str(pdf_path))
    doc.close()

    job = JobItem(input_path=str(pdf_path), page_count=1, original_size=pdf_path.stat().st_size)
    dlg = InspectorDialog(job, sp.collect_settings(), sp.collect_tool_paths(), parent=win)
    override_values = [dlg.combo_override.itemData(i) for i in range(dlg.combo_override.count())]
    assert PageOverride.FORCE_1BIT_CCITT in override_values
    assert PageOverride.FORCE_1BIT in override_values
    assert PageOverride.FORCE_GRAYSCALE in override_values
    assert PageOverride.FORCE_COLOR in override_values

    # Stop background analysis thread cleanly before closing
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    app.processEvents()

    # Trigger Output Size Estimator inside Inspector and verify UI & Breakdown tab update
    assert dlg.btn_estimate.isEnabled() is True
    dlg.btn_estimate.click()
    assert dlg._estimate_worker is not None
    dlg._estimate_worker.wait(10000)
    app.processEvents()

    assert dlg._last_estimate is not None
    assert dlg._last_estimate.error == ""
    assert dlg._last_estimate.estimated_bytes > 0
    assert "Estimated Output" in dlg.lbl_estimate_summary.text()
    # Size Breakdown table should show projected column header when no actual compressed file exists
    hdr_item = dlg.bd_table.horizontalHeaderItem(3)
    assert hdr_item is not None and "Est." in hdr_item.text()

    dlg.close()
    win.close()
    app.processEvents()


def test_cli_and_gui_new_mrc_indexed_and_cleanup_controls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "cli_mrc.pdf"
    dst = tmp_path / "cli_mrc_out.pdf"
    mixed = _make_text_scan_image(600, 800)
    mixed.paste(_make_color_photo_image(260, 260), (300, 480))
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, mixed, ocr_text="CLI Hybrid MRC Check")
    doc.save(str(src))
    doc.close()

    rc = cli_main(
        [
            "compress",
            str(src),
            "-o",
            str(dst),
            "--preset",
            "acrobat-max",
            "--mono-codec",
            "ccitt",
            "--mixed-mode",
            "mrc",
            "--mrc-bg-dpi",
            "110",
            "--clean-margins",
            "--stroke-smooth",
            "--optimize-ocr-fonts",
            "--compact-vectors",
            "--strip-struct-tree",
        ]
    )
    assert rc == 0
    assert dst.is_file()

    rc_an = cli_main(["analyze", str(dst), "--json"])
    assert rc_an == 0
    out_txt = capsys.readouterr().out
    data = json.loads(out_txt[out_txt.find("{") :])
    assert "struct_tree_bytes" in data

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from pdf_compressor.ui.inspector_dialog import InspectorDialog
    from pdf_compressor.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    sp = win.settings_panel
    sp._set_combo_by_data(sp.combo_img_codec, ImageCodec.INDEXED_FLATE)
    sp._set_combo_by_data(sp.combo_mixed_mode, MixedPageMode.MRC)
    sp.chk_strip_struct_tree.setChecked(True)
    sp.chk_opt_ocr_fonts.setChecked(True)
    collected = sp.collect_settings()
    assert collected.images.codec == ImageCodec.INDEXED_FLATE
    assert collected.mono.mixed_mode == MixedPageMode.MRC
    assert collected.cleanup.strip_struct_tree is True
    assert collected.structure.optimize_ocr_fonts is True

    job = JobItem(input_path=str(src), page_count=1, original_size=src.stat().st_size)
    dlg = InspectorDialog(job, collected, sp.collect_tool_paths(), parent=win)
    override_values = [dlg.combo_override.itemData(i) for i in range(dlg.combo_override.count())]
    assert PageOverride.FORCE_MRC in override_values
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    dlg.close()
    win.close()
    app.processEvents()


def test_pyside6_detailed_hover_tooltips_coverage(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QFormLayout,
        QLabel,
        QLineEdit,
        QPushButton,
        QRadioButton,
        QSlider,
        QSpinBox,
        QWidget,
    )

    from pdf_compressor.ui.inspector_dialog import InspectorDialog
    from pdf_compressor.ui.main_window import MainWindow
    from pdf_compressor.ui.theme import DARK_QSS, LIGHT_QSS, apply_theme
    from pdf_compressor.ui.tooltips import TOOLTIP_PERSIST_MS

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    assert "QToolTip" in DARK_QSS and "QToolTip" in LIGHT_QSS
    apply_theme(app, dark=True)

    win = MainWindow()
    sp = win.settings_panel

    # Every interactive control in MainWindow & SettingsPanel must have a rich tooltip
    # and WA_AlwaysShowToolTips so disabled controls remain informative on hover.
    interactive_types = (
        QPushButton,
        QCheckBox,
        QRadioButton,
        QComboBox,
        QSpinBox,
        QDoubleSpinBox,
        QSlider,
        QLineEdit,
    )
    missing: list[str] = []
    for widget in win.findChildren(QWidget):
        if not isinstance(widget, interactive_types):
            continue
        # Skip internal spinbox child QLineEdit (inherits parent spinbox tooltip)
        if isinstance(widget, QLineEdit) and isinstance(widget.parent(), (QSpinBox, QDoubleSpinBox)):
            continue
        # Skip internal Qt toolbar extension button
        if widget.objectName() == "qt_toolbar_ext_button":
            continue
        tip = widget.toolTip()
        if not tip or "<qt>" not in tip:
            missing.append(f"{type(widget).__name__}(text={getattr(widget, 'text', lambda: '')()!r})")
        assert widget.testAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips), (
            f"Missing WA_AlwaysShowToolTips on {type(widget).__name__}"
        )
        assert widget.toolTipDuration() == TOOLTIP_PERSIST_MS, (
            f"Tooltip duration not persistent on {type(widget).__name__}"
        )
    assert not missing, f"MainWindow controls missing rich tooltips: {missing}"

    assert sp.tabs.tabBar().toolTipDuration() == TOOLTIP_PERSIST_MS
    assert win.queue_widget.table.toolTipDuration() == TOOLTIP_PERSIST_MS
    assert win.queue_widget.table.horizontalHeader().toolTipDuration() == TOOLTIP_PERSIST_MS

    # Every QComboBox item across SettingsPanel must have a per-item hover tooltip
    for combo in sp.findChildren(QComboBox):
        for i in range(combo.count()):
            item_tip = combo.itemData(i, Qt.ItemDataRole.ToolTipRole)
            assert item_tip and "<qt>" in str(item_tip), (
                f"Combo item {combo.itemText(i)!r} missing per-item tooltip"
            )

    # Every non-empty QFormLayout label in SettingsPanel must also show a tooltip on hover
    missing_labels: list[str] = []
    for form in sp.findChildren(QFormLayout):
        for row_idx in range(form.rowCount()):
            lbl_item = form.itemAt(row_idx, QFormLayout.ItemRole.LabelRole)
            if lbl_item is None:
                continue
            lbl_w = lbl_item.widget()
            if isinstance(lbl_w, QLabel) and lbl_w.text().strip():
                if not lbl_w.toolTip() or "<qt>" not in lbl_w.toolTip():
                    missing_labels.append(lbl_w.text())
    assert not missing_labels, f"Settings form labels missing tooltips: {missing_labels}"

    # Every Settings tab header and Queue table column header must have a rich tooltip
    for i in range(sp.tabs.count()):
        assert "<qt>" in sp.tabs.tabToolTip(i)
    for col in range(win.queue_widget.table.columnCount()):
        hdr = win.queue_widget.table.horizontalHeaderItem(col)
        assert hdr is not None and "<qt>" in hdr.toolTip()

    # Dynamic theme toggle updates theme button tooltip cleanly
    tip_before_theme = win.btn_theme.toolTip()
    win._toggle_theme()
    assert win.btn_theme.toolTip() != tip_before_theme
    assert "<qt>" in win.btn_theme.toolTip()
    win._toggle_theme()

    # Verify HTML special character escaping in format_tooltip
    from pdf_compressor.ui.tooltips import format_tooltip

    escaped = format_tooltip("A <B> & C", 'Check <tag> & "quotes"')
    assert "&lt;B&gt;" in escaped and "&amp;" in escaped and "&lt;tag&gt;" in escaped

    # Queue row tooltips escape HTML special characters safely and populate every column
    tricky_pdf = tmp_path / "Report & Draft.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(400, 500), ocr_text="Tooltip Test Page")
    doc.save(str(tricky_pdf))
    doc.close()

    job = JobItem(
        input_path=str(tricky_pdf),
        page_count=1,
        original_size=tricky_pdf.stat().st_size,
        page_overrides={0: PageOverride.FORCE_1BIT_CCITT},
    )
    win.queue_widget.add_job(job)
    for col in range(7):
        cell = win.queue_widget.table.item(0, col)
        assert cell is not None and "<qt>" in cell.toolTip()
    name_tip = win.queue_widget.table.item(0, 0).toolTip()
    assert "Report &amp; Draft.pdf" in name_tip

    # Verify InspectorDialog tooltips, per-option override tooltips, table tooltips & interactive chart hover
    dlg = InspectorDialog(job, sp.collect_settings(), sp.collect_tool_paths(), parent=win)
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    app.processEvents()

    missing_dlg: list[str] = []
    for widget in dlg.findChildren(QWidget):
        if not isinstance(widget, interactive_types):
            continue
        if isinstance(widget, QLineEdit) and isinstance(widget.parent(), (QSpinBox, QDoubleSpinBox)):
            continue
        tip = widget.toolTip()
        if not tip or "<qt>" not in tip:
            missing_dlg.append(f"{type(widget).__name__}(text={getattr(widget, 'text', lambda: '')()!r})")
    assert not missing_dlg, f"Inspector controls missing rich tooltips: {missing_dlg}"

    for i in range(dlg.combo_override.count()):
        ov_tip = dlg.combo_override.itemData(i, Qt.ItemDataRole.ToolTipRole)
        assert ov_tip and "<qt>" in str(ov_tip)

    for i in range(dlg.tabs.count()):
        assert "<qt>" in dlg.tabs.tabToolTip(i)

    assert "<qt>" in dlg.lbl_page_badge.toolTip()

    # All combo boxes inside InspectorDialog have per-item hover tooltips (including view mode & diff gain)
    for combo in dlg.findChildren(QComboBox):
        for i in range(combo.count()):
            item_tip = combo.itemData(i, Qt.ItemDataRole.ToolTipRole)
            assert item_tip and "<qt>" in str(item_tip), (
                f"Inspector combo item {combo.itemText(i)!r} missing per-item tooltip"
            )
    assert dlg.combo_view_mode.count() == 3
    dlg.combo_view_mode.setCurrentIndex(2)  # Diff Heatmap
    assert dlg.combo_diff_gain.isHidden() is False

    # Breakdown table cells and headers have detailed tooltips
    for col in range(dlg.bd_table.columnCount()):
        hdr = dlg.bd_table.horizontalHeaderItem(col)
        assert hdr is not None and "<qt>" in hdr.toolTip()
    for row in range(dlg.bd_table.rowCount()):
        item = dlg.bd_table.item(row, 0)
        assert item is not None and "<qt>" in item.toolTip()

    # StackedBarChartWidget renders hit regions and resolves segment hover tooltips
    dlg.chart.resize(700, 160)
    dlg.chart.grab()  # triggers paintEvent to populate _hit_regions
    assert len(dlg.chart._hit_regions) > 0
    first_rect, first_tip = dlg.chart._hit_regions[0]
    assert dlg.chart.tooltip_at(first_rect.center()) == first_tip
    assert "<qt>" in dlg.chart.tooltip_at(QPointF(2.0, 2.0))

    dlg.close()
    win.close()
    app.processEvents()


def test_settings_panel_reorganization_and_engine_dimming() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from pdf_compressor.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    sp = win.settings_panel

    # Verify relocated controls live in their new homes
    assert not hasattr(sp, "chk_struct_piece")
    assert sp.tabs.widget(0).isAncestorOf(sp.group_photo_mrc)
    assert sp.tabs.widget(1).isAncestorOf(sp.group_bin)
    assert sp.tabs.widget(1).isAncestorOf(sp.group_scan_clean)
    assert sp.tabs.widget(1).isAncestorOf(sp.group_jbig2)
    assert sp.tabs.widget(1).isAncestorOf(sp.chk_force_raster)
    assert not sp.tabs.widget(2).isAncestorOf(sp.combo_engine)

    # Single authoritative /PieceInfo checkbox syncs both cleanup & structure flags
    sp.chk_strip_piece.setChecked(False)
    s_unchecked = sp.collect_settings()
    assert s_unchecked.cleanup.strip_piece_info is False
    assert s_unchecked.structure.strip_piece_info is False

    sp.chk_strip_piece.setChecked(True)
    s_checked = sp.collect_settings()
    assert s_checked.cleanup.strip_piece_info is True
    assert s_checked.structure.strip_piece_info is True

    # Default acrobat-max preset enables Acrobat-Max groups & hides the engine hint
    assert sp.combo_engine.currentData() == EngineKind.ACROBAT_MAX
    assert sp.group_photo_mrc.isEnabled() is True
    assert sp.group_bin.isEnabled() is True
    assert sp.group_scan_clean.isEnabled() is True
    assert sp.group_jbig2.isEnabled() is True
    assert sp.lbl_mono_engine_hint.isHidden() is True
    base_photo_tip = sp.group_photo_mrc.toolTip()
    assert "Disabled:" not in base_photo_tip

    # Switching to Ghostscript auto-dims Acrobat-Max groups & explains why on hover
    sp._set_combo_by_data(sp.combo_engine, EngineKind.GHOSTSCRIPT)
    assert sp.group_photo_mrc.isEnabled() is False
    assert sp.group_bin.isEnabled() is False
    assert sp.group_scan_clean.isEnabled() is False
    assert sp.group_jbig2.isEnabled() is False
    assert sp.lbl_mono_engine_hint.isHidden() is False
    assert "Ghostscript" in sp.lbl_mono_engine_hint.text()
    for w in (sp.group_photo_mrc, sp.combo_mixed_mode, sp.group_bin, sp.group_scan_clean, sp.group_jbig2):
        tip = w.toolTip()
        assert "Disabled:" in tip and "Acrobat-Style Maximum Hybrid" in tip
    assert "Acrobat-Style Maximum Hybrid" in sp.tabs.tabToolTip(1)

    # Switching back to Acrobat-Max re-enables groups & restores base tooltips cleanly
    sp._set_combo_by_data(sp.combo_engine, EngineKind.ACROBAT_MAX)
    assert sp.group_photo_mrc.isEnabled() is True
    assert sp.group_bin.isEnabled() is True
    assert sp.group_scan_clean.isEnabled() is True
    assert sp.group_jbig2.isEnabled() is True
    assert sp.lbl_mono_engine_hint.isHidden() is True
    assert sp.group_photo_mrc.toolTip() == base_photo_tip
    assert "Disabled:" not in sp.combo_mixed_mode.toolTip()

    win.close()
    app.processEvents()


def test_pyside6_settings_sidebar_fits_without_horizontal_scrollbar() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QComboBox, QFormLayout, QScrollArea, QSizePolicy

    from pdf_compressor.ui.main_window import MainWindow
    from pdf_compressor.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    apply_theme(app, dark=True)

    win = MainWindow()
    win.resize(1360, 820)
    win.show()
    app.processEvents()

    sp = win.settings_panel
    assert sp.minimumWidth() >= 430

    # All combo boxes must be shrinkable so long option names never force horizontal overflow
    for combo in sp.findChildren(QComboBox):
        assert combo.sizeAdjustPolicy() == QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        assert combo.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding

    # All form layouts must allow fields to expand/shrink cleanly
    for form in sp.findChildren(QFormLayout):
        assert form.fieldGrowthPolicy() == QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow

    # Spanning rows must not be indented inside the right-hand field column with an empty label
    for form in sp.findChildren(QFormLayout):
        for spanning_widget in (
            sp.chk_force_raster,
            sp.chk_mirror_dirs,
            sp.chk_keep_orig,
            sp.chk_recursive,
            sp.lbl_gs_status,
            sp.lbl_jbig2_status,
            sp.btn_redetect,
        ):
            assert form.labelForField(spanning_widget) is None

    assert sp.lbl_gs_status.wordWrap() is True
    assert sp.lbl_jbig2_status.wordWrap() is True

    # Every tab scroll area disables horizontal scrollbars
    is_proportional_font = sp.fontMetrics().horizontalAdvance("a") <= 8
    for i in range(sp.tabs.count()):
        sp.tabs.setCurrentIndex(i)
        app.processEvents()
        sa = sp.tabs.widget(i)
        assert isinstance(sa, QScrollArea)
        assert sa.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert sa.horizontalScrollBar().isVisible() is False
        inner = sa.widget()
        assert inner is not None
        if is_proportional_font:
            assert inner.minimumSizeHint().width() <= sa.viewport().width(), sp.tabs.tabText(i)

    # Every slider + editable numeric readout stays inside its scroll inner widget
    # (and viewport on proportional fonts) and stays synced two-way
    slider_pairs = (
        (0, sp.slider_quality, sp.spin_quality, 88),
        (0, sp.slider_photo_quality, sp.spin_photo_quality, 62),
        (1, sp.slider_fixed_thresh, sp.spin_fixed_thresh, 185),
        (1, sp.slider_darkness, sp.spin_darkness, 25),
        (1, sp.slider_halftone, sp.spin_halftone, 70),
    )
    for tab_idx, slider, spin, new_val in slider_pairs:
        sp.tabs.setCurrentIndex(tab_idx)
        app.processEvents()
        sa = sp.tabs.widget(tab_idx)
        assert isinstance(sa, QScrollArea)
        inner = sa.widget()
        assert inner is not None
        assert slider.width() > 0
        assert spin.alignment() & Qt.AlignmentFlag.AlignRight
        spin_right = spin.mapTo(inner, spin.rect().topRight()).x()
        assert spin_right <= inner.width()
        if is_proportional_font:
            assert spin_right <= sa.viewport().width()

        # Manual edit via spinbox updates slider, and slider updates spinbox
        spin.setValue(new_val)
        assert slider.value() == new_val
        slider.setValue(new_val - 5)
        assert spin.value() == new_val - 5

    # Signed percentage formatting on Darkness / Bleed Bias
    sp.spin_darkness.setValue(15)
    assert sp.spin_darkness.text() == "+15%"
    sp.spin_darkness.setValue(-20)
    assert sp.spin_darkness.text() == "-20%"
    assert sp.slider_darkness.value() == -20
    assert sp.collect_settings().mono.darkness_bias == pytest.approx(-0.20)

    win.close()
    app.processEvents()


def test_pyside6_inspector_live_sync_file_switching_and_diff_tools(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from pdf_compressor.ui.inspector_dialog import parse_page_range_text
    from pdf_compressor.ui.main_window import MainWindow

    assert parse_page_range_text("1, 3-5, 2, 99", 6) == [0, 1, 2, 3, 4]
    assert parse_page_range_text("5-3", 6) == [2, 3, 4]

    pdf1 = tmp_path / "alpha.pdf"
    doc1 = fitz.open()
    _insert_scanned_page_with_ocr(doc1, _make_text_scan_image(400, 500), ocr_text="Alpha OCR Page 1")
    _insert_scanned_page_with_ocr(doc1, _make_color_photo_image(400, 500), ocr_text="Alpha Photo Page 2")
    doc1.save(str(pdf1))
    doc1.close()

    pdf2 = tmp_path / "beta.pdf"
    doc2 = fitz.open()
    _insert_scanned_page_with_ocr(doc2, _make_color_photo_image(400, 500), ocr_text="Beta Photo Page 1")
    doc2.save(str(pdf2))
    doc2.close()

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win._enqueue_paths([str(pdf1), str(pdf2)])
    jobs = win.queue_widget.jobs()
    assert len(jobs) == 2

    # Open Inspector modelessly (must not block) and verify both PDFs appear in file switcher
    win._open_inspector(jobs[0].id)
    dlg = win._inspector_dialog
    assert dlg is not None
    assert dlg.isVisible() is True
    assert dlg.combo_file.count() == 2
    assert dlg.job.id == jobs[0].id
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    app.processEvents()

    # Live two-way sync: changing quality in MainWindow updates open Inspector & schedules auto-preview
    win.settings_panel.slider_quality.setValue(61)
    app.processEvents()
    assert dlg.settings.images.quality == 61
    assert dlg.live_drawer.slider_quality.value() == 61
    assert dlg._auto_preview_timer.isActive() is True

    # Live two-way sync in reverse: toggling Live Settings drawer & adjusting slider updates MainWindow
    dlg.btn_live_settings.setChecked(True)
    assert dlg.live_drawer.isHidden() is False
    dlg.live_drawer.slider_quality.setValue(83)
    app.processEvents()
    assert win.settings_panel.slider_quality.value() == 83
    assert dlg.settings.images.quality == 83

    # Run single-page preview and verify SSIM, Diff Heatmap, OCR overlay, and Baseline A pinning
    dlg._auto_preview_timer.stop()
    dlg._run_quick_preview()
    assert dlg._preview_worker is not None
    dlg._preview_worker.wait(10000)
    app.processEvents()
    assert dlg.canvas.last_ssim is not None
    assert 0.0 <= dlg.canvas.last_ssim <= 1.0
    assert "SSIM" in dlg.lbl_preview_info.text()

    dlg.combo_view_mode.setCurrentIndex(2)  # Diff Heatmap
    assert dlg.combo_diff_gain.isHidden() is False
    dlg.combo_diff_gain.setCurrentIndex(2)  # 10x
    dlg.canvas.grab()

    dlg.btn_ocr_overlay.setChecked(True)
    assert len(dlg.canvas._before_ocr_boxes) > 0
    dlg.canvas.grab()

    dlg.btn_pin_baseline.setChecked(True)
    assert dlg._pinned_doc is not None
    assert dlg.btn_pin_baseline.text() == "Unpin A"
    dlg.canvas.grab()
    dlg.btn_pin_baseline.setChecked(False)
    assert dlg._pinned_doc is None

    # Zoom-aware dynamic Render DPI upgrades automatically when zoomed to 400%
    assert dlg.combo_render_dpi.currentData() == 0
    dlg.canvas.set_zoom_factor(4.0)
    assert dlg._effective_render_dpi() == 300

    # Switch to the second PDF right inside the open Inspector without closing it
    dlg.combo_file.setCurrentIndex(1)
    app.processEvents()
    assert dlg.job.id == jobs[1].id
    assert "beta.pdf" in dlg.windowTitle()
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    app.processEvents()

    # Exact estimate accuracy mode works via combo_estimate_mode
    dlg.combo_estimate_mode.setCurrentIndex(2)  # Exact (All)
    dlg.btn_estimate.click()
    assert dlg._estimate_worker is not None
    dlg._estimate_worker.wait(10000)
    app.processEvents()
    assert dlg._last_estimate is not None
    assert dlg._last_estimate.exact is True

    # Rapid page flipping while previews are in flight must never crash or leak QThreads
    pdf_multi = tmp_path / "rapid_pages.pdf"
    doc_m = fitz.open()
    for p_idx in range(6):
        _insert_scanned_page_with_ocr(
            doc_m, _make_color_photo_image(500, 650), ocr_text=f"Rapid Page {p_idx + 1}"
        )
    doc_m.save(str(pdf_multi))
    doc_m.close()

    win._enqueue_paths([str(pdf_multi)])
    multi_job = win.queue_widget.jobs()[-1]
    dlg.switch_job(multi_job)
    app.processEvents()
    for _ in range(5):
        dlg.btn_next.click()
        dlg._run_quick_preview()
        app.processEvents()
    for _ in range(100):
        app.processEvents()
        if dlg._preview_worker is None and not dlg._pending_preview and not dlg._retired_workers:
            break
        import time as _time
        _time.sleep(0.05)
    assert dlg.spin_page.value() == 6
    assert dlg._preview_page_index == 5
    assert not dlg._retired_workers

    dlg.close()
    win.close()
    app.processEvents()


def test_pyside6_main_screen_per_file_overrides_and_inspector_scope(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QComboBox

    from pdf_compressor.ui.main_window import MainWindow

    pdf1 = tmp_path / "doc_one.pdf"
    pdf2 = tmp_path / "doc_two.pdf"
    for p, txt in ((pdf1, "Doc One Page"), (pdf2, "Doc Two Page")):
        doc = fitz.open()
        _insert_scanned_page_with_ocr(doc, _make_text_scan_image(400, 500), ocr_text=txt)
        doc.save(str(p))
        doc.close()

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    win._enqueue_paths([str(pdf1), str(pdf2)])
    jobs = win.queue_widget.jobs()
    assert len(jobs) == 2

    # 1. Assign a preset override directly via row 0's inline Override dropdown
    wrap0 = win.queue_widget.table.cellWidget(0, win.queue_widget.COL_OVERRIDE)
    assert wrap0 is not None
    combo0 = wrap0.findChild(QComboBox)
    assert combo0 is not None
    web_idx = next(i for i in range(combo0.count()) if combo0.itemData(i) == "web")
    combo0.setCurrentIndex(web_idx)
    app.processEvents()

    j0 = win.queue_widget.get_job(jobs[0].id)
    j1 = win.queue_widget.get_job(jobs[1].id)
    assert j0 is not None and j0.settings_override is not None
    assert j0.settings_override.preset_id == "web"
    assert j0.override_label == "Web / Screen"
    assert j1 is not None and j1.settings_override is None

    # 2. Set Global quality to 91, select row 1 -> stays in Global Defaults until switched
    win.settings_panel.slider_quality.setValue(91)
    app.processEvents()
    assert win._global_settings.images.quality == 91

    win.queue_widget.table.selectRow(1)
    app.processEvents()
    assert win.settings_panel.edit_scope() == "global"
    assert win.settings_panel.btn_scope_file.isEnabled() is True

    # Switch SettingsPanel into Selected File scope and edit quality + Target File Size + Cleanup
    win.settings_panel.btn_scope_file.click()
    app.processEvents()
    assert win.settings_panel.edit_scope() == "file"
    assert win.settings_panel.override_banner.isHidden() is False
    assert "Batch" in win.settings_panel.tabs.tabText(4)

    win.settings_panel.slider_quality.setValue(42)
    win.settings_panel.rb_target_mode.setChecked(True)
    win.settings_panel.spin_target_mb.setValue(3.5)
    win.settings_panel.chk_strip_bookmarks.setChecked(True)
    app.processEvents()

    j1 = win.queue_widget.get_job(jobs[1].id)
    assert j1 is not None and j1.settings_override is not None
    assert j1.settings_override.images.quality == 42
    assert j1.settings_override.target_size.enabled is True
    assert j1.settings_override.target_size.target_mb == pytest.approx(3.5)
    assert j1.settings_override.cleanup.strip_bookmarks is True
    assert j1.override_label == "Custom"

    # Global Defaults must remain completely untouched
    assert win._global_settings.images.quality == 91
    assert win._global_settings.target_size.enabled is False
    assert win._global_settings.cleanup.strip_bookmarks is False

    # Switching back to Global Defaults restores untouched global values without losing row 1's override
    win.settings_panel.btn_scope_global.click()
    app.processEvents()
    assert win.settings_panel.edit_scope() == "global"
    assert win.settings_panel.override_banner.isHidden() is True
    assert win.settings_panel.slider_quality.value() == 91
    assert win.settings_panel.rb_target_mode.isChecked() is False
    assert j1.settings_override.images.quality == 42

    # 3. Open Inspector on row 1 -> loads full SettingsPanel drawer (4 tabs) in "file" scope
    win._open_inspector(j1.id)
    dlg = win._inspector_dialog
    assert dlg is not None
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    app.processEvents()
    assert dlg.live_drawer.tabs.count() == 4
    assert dlg.live_drawer.edit_scope() == "file"
    assert dlg.settings.images.quality == 42
    assert dlg.live_drawer.slider_quality.value() == 42
    assert dlg.live_drawer.rb_target_mode.isChecked() is True
    assert dlg.live_drawer.chk_strip_bookmarks.isChecked() is True

    # Editing quality in Inspector's "file" scope updates row 1's override without touching Global Defaults
    dlg.live_drawer.slider_quality.setValue(55)
    app.processEvents()
    assert j1.settings_override.images.quality == 55
    assert win._global_settings.images.quality == 91
    assert win.settings_panel.slider_quality.value() == 91

    # Switching Inspector scope to Global Defaults is NON-DESTRUCTIVE (preserves row 1's override!)
    dlg.live_drawer.btn_scope_global.click()
    app.processEvents()
    assert dlg.live_drawer.edit_scope() == "global"
    assert dlg.live_drawer.slider_quality.value() == 91
    assert j1.settings_override is not None
    assert j1.settings_override.images.quality == 55

    # Switching back to This File restores row 1's override (55), and explicit Reset to Global clears it
    dlg.live_drawer.btn_scope_file.click()
    app.processEvents()
    assert dlg.live_drawer.edit_scope() == "file"
    assert dlg.live_drawer.slider_quality.value() == 55

    dlg.live_drawer.btn_scope_reset.click()
    app.processEvents()
    assert j1.settings_override is None
    assert dlg.live_drawer.slider_quality.value() == 91

    # Copy to Global from File scope promotes file tweaks to Global Defaults
    dlg.live_drawer.slider_quality.setValue(64)
    app.processEvents()
    assert j1.settings_override is not None and j1.settings_override.images.quality == 64
    assert win._global_settings.images.quality == 91
    dlg.live_drawer.btn_scope_copy_global.click()
    app.processEvents()
    assert win._global_settings.images.quality == 64
    assert win.settings_panel.slider_quality.value() == 64

    # 4. Page overrides & Reset to Global via main-screen strip on row 0
    j0.page_overrides = {0: PageOverride.FORCE_1BIT_CCITT}
    win.queue_widget.update_job(j0)
    win.queue_widget.table.selectRow(0)
    app.processEvents()
    assert win.btn_clear_page_ov.isEnabled() is True
    assert win.btn_reset_override.isEnabled() is True

    win.btn_clear_page_ov.click()
    app.processEvents()
    assert j0.page_overrides == {}

    win.btn_reset_override.click()
    app.processEvents()
    assert j0.settings_override is None

    # 5. Clear Selected button, Delete shortcut, and skipping active jobs
    pdf3 = tmp_path / "doc_three.pdf"
    doc3 = fitz.open()
    _insert_scanned_page_with_ocr(doc3, _make_text_scan_image(400, 500), ocr_text="Doc Three Page")
    doc3.save(str(pdf3))
    doc3.close()
    win._enqueue_paths([str(pdf3)])
    assert len(win.queue_widget.jobs()) == 3

    # Mark row 1 as actively compressing -> must be skipped when clearing selected
    active_job = win.queue_widget.jobs()[1]
    active_job.status = JobStatus.COMPRESSING
    win.queue_widget.update_job(active_job)

    from PySide6.QtCore import QItemSelectionModel

    sel_model = win.queue_widget.table.selectionModel()
    sel_model.clearSelection()
    app.processEvents()
    assert win.btn_clear_selected.isEnabled() is False

    # Multi-select row 0 (Queued) and row 1 (Compressing) and click Clear Selected
    for r in (0, 1):
        sel_model.select(
            win.queue_widget.table.model().index(r, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
    app.processEvents()
    assert win.btn_clear_selected.isEnabled() is True
    win.btn_clear_selected.click()
    app.processEvents()
    remaining_ids = [j.id for j in win.queue_widget.jobs()]
    assert len(remaining_ids) == 2
    assert active_job.id in remaining_ids

    # Delete key shortcut removes newly selected non-active row cleanly
    win.queue_widget.table.selectRow(1)
    app.processEvents()
    win.queue_widget._on_delete_key()
    app.processEvents()
    assert len(win.queue_widget.jobs()) == 1
    assert win.queue_widget.jobs()[0].id == active_job.id

    # When only an active job is selected, Clear Selected button is disabled
    win.queue_widget.table.selectRow(0)
    app.processEvents()
    assert win.btn_clear_selected.isEnabled() is False

    # 6. Context menu includes Open File, Open Compressed File, and Open Folder, and visually demotes
    #    (disables with tooltips + QMenu::item:disabled QSS) any non-applicable options instead of hiding them
    from pdf_compressor.ui.theme import DARK_QSS, LIGHT_QSS

    assert "QMenu::item:disabled" in DARK_QSS and "QMenu::item:disabled:selected" in DARK_QSS
    assert "QMenu::item:disabled" in LIGHT_QSS and "QMenu::item:disabled:selected" in LIGHT_QSS

    menu_active = win.queue_widget._build_context_menu([active_job])
    assert menu_active.toolTipsVisible() is True
    actions_active = {a.text(): a for a in menu_active.actions() if a.text()}
    assert "Open File" in actions_active and actions_active["Open File"].isEnabled() is True
    assert "Open Compressed File" in actions_active and actions_active["Open Compressed File"].isEnabled() is False
    assert actions_active["Open Compressed File"].toolTip()
    assert "Open Folder" in actions_active and actions_active["Open Folder"].isEnabled() is True
    # Actively compressing job disables edit/assign/reset/clear options while keeping them visible
    assert actions_active["Assign Profile Override"].isEnabled() is False
    assert actions_active["Edit Custom Settings in Panel"].isEnabled() is False
    assert actions_active["Reset Selected File Override(s) to Global"].isEnabled() is False
    assert actions_active["Clear Per-Page Overrides"].isEnabled() is False
    assert actions_active["Clear Selected File"].isEnabled() is False

    # Multi-selection keeps single-file actions visible but disabled, and dims unset override actions
    idle_a = JobItem(input_path=str(pdf1), original_size=pdf1.stat().st_size, page_count=1)
    idle_b = JobItem(input_path=str(pdf2), original_size=pdf2.stat().st_size, page_count=1)
    menu_multi = win.queue_widget._build_context_menu([idle_a, idle_b])
    actions_multi = {a.text(): a for a in menu_multi.actions() if a.text()}
    assert actions_multi["Inspect / Compare..."].isEnabled() is False
    assert actions_multi["Open File"].isEnabled() is False
    assert actions_multi["Open Compressed File"].isEnabled() is False
    assert actions_multi["Open Folder"].isEnabled() is False
    assert actions_multi["Assign Profile Override"].isEnabled() is True
    assert actions_multi["Edit Custom Settings in Panel"].isEnabled() is True
    assert actions_multi["Reset Selected File Override(s) to Global"].isEnabled() is False
    assert actions_multi["Clear Per-Page Overrides"].isEnabled() is False
    assert actions_multi["Clear Selected Files (2)"].isEnabled() is True

    # Once compressed output exists, Open Compressed File becomes enabled and emits signal
    comp_out = tmp_path / "doc_two_compressed.pdf"
    comp_out.write_bytes(pdf2.read_bytes())
    active_job.output_path = str(comp_out)
    menu_with_out = win.queue_widget._build_context_menu([active_job])
    actions_with_out = {a.text(): a for a in menu_with_out.actions() if a.text()}
    assert actions_with_out["Open Compressed File"].isEnabled() is True

    emitted: list[tuple[str, str]] = []
    win.queue_widget.open_input_requested.disconnect(win._open_input)
    win.queue_widget.open_output_requested.disconnect(win._open_output)
    win.queue_widget.reveal_requested.disconnect(win._reveal_in_explorer)
    win.queue_widget.open_input_requested.connect(lambda jid: emitted.append(("in", jid)))
    win.queue_widget.open_output_requested.connect(lambda jid: emitted.append(("out", jid)))
    win.queue_widget.reveal_requested.connect(lambda jid: emitted.append(("dir", jid)))
    actions_with_out["Open File"].trigger()
    actions_with_out["Open Compressed File"].trigger()
    actions_with_out["Open Folder"].trigger()
    assert emitted == [("in", active_job.id), ("out", active_job.id), ("dir", active_job.id)]

    dlg.close()
    win.close()
    app.processEvents()


def test_pyside6_inspector_live_settings_unified_scroll_fits_short_window(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QScrollArea

    from pdf_compressor.ui.inspector_dialog import InspectorDialog
    from pdf_compressor.ui.main_window import MainWindow
    from pdf_compressor.ui.theme import apply_theme

    pdf_path = tmp_path / "short_win.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_color_photo_image(400, 500), ocr_text="Short Window Test")
    doc.save(str(pdf_path))
    doc.close()

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    apply_theme(app, dark=True)

    win = MainWindow()
    job = JobItem(
        input_path=str(pdf_path),
        page_count=1,
        original_size=pdf_path.stat().st_size,
        settings_override=win.settings_panel.collect_settings(),
        override_label="Custom",
    )
    dlg = InspectorDialog(
        job, win.settings_panel.collect_settings(), win.settings_panel.collect_tool_paths(), parent=win
    )
    dlg.resize(1280, 700)
    dlg.show()
    flags = dlg.windowFlags()
    assert bool(flags & Qt.WindowType.WindowMinimizeButtonHint)
    assert bool(flags & Qt.WindowType.WindowMaximizeButtonHint)
    dlg.btn_live_settings.setChecked(True)
    dlg.live_drawer.rb_target_mode.setChecked(True)
    app.processEvents()

    # Estimate bar stays unclipped in the left tab corner
    assert dlg.tabs.cornerWidget(Qt.Corner.TopRightCorner) is dlg._estimate_controls
    assert dlg._estimate_controls.height() >= 24
    assert dlg.btn_estimate.y() >= 0
    assert dlg.btn_estimate.y() + dlg.btn_estimate.height() <= dlg._estimate_controls.height()
    assert dlg.btn_estimate.height() >= dlg.btn_estimate.sizeHint().height()
    assert dlg.combo_estimate_mode.y() >= 0
    assert dlg.combo_estimate_mode.y() + dlg.combo_estimate_mode.height() <= dlg._estimate_controls.height()

    # Scope bar stays sticky & unclipped at top of live_drawer, above single unified QScrollArea
    ld = dlg.live_drawer
    assert ld._body_scroll is not None
    assert isinstance(ld._body_scroll, QScrollArea)
    assert ld._body_scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert ld.scope_bar.y() >= 0
    assert ld.scope_bar.height() >= 28
    assert ld._body_scroll.y() >= ld.scope_bar.y() + ld.scope_bar.height()
    assert ld._body_scroll.viewport().height() > 200

    # No nested QScrollAreas inside unified-scroll tabs
    for i in range(ld.tabs.count()):
        assert not isinstance(ld.tabs.widget(i), QScrollArea)

    # Switching from tall Images tab to shorter Structure tab shrinks tab widget height cleanly
    ld.tabs.setCurrentIndex(0)
    app.processEvents()
    images_h = ld.tabs.sizeHint().height()
    ld.tabs.setCurrentIndex(2)
    app.processEvents()
    structure_h = ld.tabs.sizeHint().height()
    assert images_h > structure_h + 100

    # Scrollable content fits horizontally without triggering horizontal overflow
    inner = ld._body_scroll.widget()
    assert inner is not None
    assert ld._body_scroll.horizontalScrollBar().isVisible() is False
    if ld.fontMetrics().horizontalAdvance("a") <= 8:
        assert inner.minimumSizeHint().width() <= ld._body_scroll.viewport().width()

    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    dlg.close()
    win.close()
    app.processEvents()


def test_stacked_bar_chart_three_bars_and_stale_estimate(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from pdf_compressor.core.models import (
        CompressionSettings,
        JobItem,
        SizeBreakdown,
        SizeEstimate,
        ToolPaths,
    )
    from pdf_compressor.ui.inspector_dialog import InspectorDialog, StackedBarChartWidget

    app = QApplication.instance() or QApplication([])

    before_bd = SizeBreakdown(
        file_path="orig.pdf",
        file_size=80_630_000,
        page_count=484,
        categories={"Images": 77_020_000, "Page Content Streams": 3_440_000, "Structure/Other": 170_000},
    )
    after_bd = SizeBreakdown(
        file_path="comp.pdf",
        file_size=71_920_000,
        page_count=484,
        categories={"Images": 68_520_000, "Page Content Streams": 3_360_000, "Structure/Other": 40_000},
    )
    est = SizeEstimate(
        original_size=80_630_000,
        estimated_bytes=34_890_000,
        low_bytes=31_770_000,
        high_bytes=38_020_000,
        page_count=484,
        sampled_pages=[87, 158, 294, 332, 483],
        exact=False,
        engine_used="ghostscript",
        duration_sec=3.0,
        category_estimates={"Images": 32_000_000, "Page Content Streams": 2_800_000, "Structure/Other": 90_000},
    )

    chart = StackedBarChartWidget()
    chart.resize(760, 220)

    # 1) 2-bar mode (Original + Estimated)
    chart.set_breakdowns(before_bd, None, estimate=est, estimate_stale=False)
    h_two = chart.minimumHeight()
    chart.grab()
    est_tips = [tip for _rect, tip in chart._hit_regions if "Estimated Output Size" in tip]
    assert len(est_tips) >= 1
    assert "Vs. Compressed" not in est_tips[0]

    # 2) 3-bar mode (Original + Compressed + Estimated) expands height and includes Vs. Compressed tooltip
    chart.set_breakdowns(before_bd, after_bd, estimate=est, estimate_stale=False)
    h_three = chart.minimumHeight()
    assert h_three > h_two
    chart.grab()
    est_regions = [(rect, tip) for rect, tip in chart._hit_regions if "Estimated Output Size" in tip]
    assert len(est_regions) >= 1
    assert "Vs. Compressed" in est_regions[0][1]
    assert chart.tooltip_at(est_regions[0][0].center()) == est_regions[0][1]

    # 3) Stale estimate mode surfaces stale wording in tooltip
    chart.set_breakdowns(before_bd, after_bd, estimate=est, estimate_stale=True)
    chart.grab()
    stale_tips = [tip for _rect, tip in chart._hit_regions if "Estimated Output Size (Stale)" in tip]
    assert len(stale_tips) >= 1

    # 4) InspectorDialog wires 3 bars + marks estimate stale on settings mutation
    src = tmp_path / "three_bar_src.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=500)
    page.insert_text((40, 60), "Three-bar chart test")
    doc.save(str(src))
    doc.close()

    job = JobItem(input_path=str(src))
    dlg = InspectorDialog(job, CompressionSettings(), ToolPaths())
    if dlg._analyze_worker is not None:
        dlg._analyze_worker.wait(5000)
    app.processEvents()

    dlg._before_bd = before_bd
    dlg._after_bd = after_bd
    dlg._last_estimate = est
    dlg._estimate_stale = False
    dlg._refresh_breakdown_view()

    assert dlg.chart._before is before_bd
    assert dlg.chart._after is after_bd
    assert dlg.chart._estimate is est
    assert dlg.chart._estimate_stale is False

    # Mutating settings marks estimate stale and updates chart
    dlg._on_settings_mutated()
    assert dlg._estimate_stale is True
    assert dlg.chart._estimate_stale is True

    dlg.close()
    app.processEvents()


def test_preset_store_visibility_reordering_pack_and_launch_state(tmp_path: Path) -> None:
    from pdf_compressor.core.models import (
        CUSTOM_MANUAL_PRESET_ID,
        PresetStore,
        build_builtin_presets,
    )

    store = PresetStore(config_dir=tmp_path / "cfg")
    assert store.remember_last_settings() is True
    assert len(store.list_presets()) == len(build_builtin_presets())

    # Non-destructive save_preferences preserves hidden built-ins and order
    store.set_builtin_visible("print", False)
    store.save_preferences({"dark_theme": False})
    assert "print" in store.hidden_builtin_ids()
    assert store.load_preferences()["dark_theme"] is False

    # Clone & hide built-in ("Customize") places editable custom preset in same slot
    clone = store.customize_builtin_preset("ebook")
    assert not clone.builtin
    assert "ebook" in store.hidden_builtin_ids()
    vis_ids = [p.id for p in store.list_presets()]
    assert "ebook" not in vis_ids
    assert clone.id in vis_ids
    assert vis_ids.index(clone.id) == 1  # lossless (0), print (hidden), clone (1)

    # Reorder custom preset to the very top above all built-ins
    new_order = [clone.id] + [pid for pid in store.preset_order() if pid != clone.id]
    store.set_preset_order(new_order)
    assert store.list_presets()[0].id == clone.id

    # Create a second custom preset and hide it -> excluded from list_presets(), included when include_hidden=True
    hidden_custom = store.customize_builtin_preset("web", name="Archived Web")
    store.set_preset_visible(hidden_custom.id, False)
    assert hidden_custom.id in store.hidden_custom_ids()
    assert hidden_custom.id in store.hidden_preset_ids()
    assert hidden_custom.id not in [p.id for p in store.list_presets()]
    assert hidden_custom.id in [p.id for p in store.list_presets(include_hidden=True)]

    # Export and re-import preset pack into a clean store (preserves hidden built-ins AND hidden custom presets)
    pack_file = tmp_path / "pack.json"
    exported_cnt = store.export_preset_pack(pack_file)
    assert exported_cnt == 2

    store2 = PresetStore(config_dir=tmp_path / "cfg2")
    imported = store2.import_presets(pack_file, apply_pack_layout=True)
    assert len(imported) == 2
    assert "ebook" in store2.hidden_builtin_ids()
    assert hidden_custom.id in store2.hidden_custom_ids()
    assert hidden_custom.id not in [p.id for p in store2.list_presets()]
    assert store2.list_presets()[0].id == clone.id

    # Hide all built-ins and hide remaining custom preset -> zero visible presets resolves cleanly to manual mode
    store2.set_all_builtins_hidden(True)
    store2.set_custom_visible(clone.id, False)
    assert store2.list_presets() == []
    assert len(store2.load_custom_presets()) == 2  # still saved, only hidden
    pid, launch_s = store2.resolve_launch_state()
    assert pid == CUSTOM_MANUAL_PRESET_ID
    assert launch_s.preset_id == "custom"

    # Deleting a hidden custom preset removes its ID from hidden_custom_presets
    store2.delete_custom_preset(hidden_custom.id)
    assert hidden_custom.id not in store2.hidden_custom_ids()
    assert hidden_custom.id not in store2.load_preferences().get("hidden_custom_presets", [])

    # Resetting order & visibility unhides remaining custom preset as well as built-ins
    store2.reset_order_and_visibility()
    assert store2.hidden_preset_ids() == set()
    assert clone.id in [p.id for p in store2.list_presets()]


def test_pyside6_minimalist_preset_bar_manager_dialog_and_startup_persistence(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QLineEdit,
        QListWidget,
        QPlainTextEdit,
        QPushButton,
        QWidget,
    )

    from pdf_compressor.core.models import CUSTOM_MANUAL_PRESET_ID, PresetStore
    from pdf_compressor.ui.main_window import MainWindow
    from pdf_compressor.ui.settings_panel import PresetManagerDialog
    from pdf_compressor.ui.theme import apply_theme
    from pdf_compressor.ui.tooltips import TOOLTIP_PERSIST_MS

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    apply_theme(app, dark=True)
    store = PresetStore(config_dir=tmp_path / "gui_cfg")
    win = MainWindow(preset_store=store)
    win.show()
    app.processEvents()
    sp = win.settings_panel

    # Enqueue a PDF and assign "Print / Prepress" override before hiding built-ins
    pdf_path = tmp_path / "override_check.pdf"
    doc = fitz.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((30, 50), "Preset Manager Queue Sync Test")
    doc.save(str(pdf_path))
    doc.close()
    win._enqueue_paths([str(pdf_path)])
    job = win.queue_widget.jobs()[0]
    win._on_row_override_preset_changed(job.id, "print")
    assert win.queue_widget.get_job(job.id).override_label == "Print / Prepress"

    # 1. Preset bar has no standalone Save/Update button; dirty tracking reveals Revert and updates ⋯ menu
    assert not hasattr(sp, "btn_save_preset")
    assert sp.is_preset_dirty() is False
    assert sp.btn_revert_preset.isHidden() is True
    orig_q = sp.slider_quality.value()

    # Built-in clean ⋯ menu assertions
    menu_bi_clean = sp._build_preset_quick_menu()
    assert menu_bi_clean.toolTipsVisible() is True
    acts_bi_clean = {a.text(): a for a in menu_bi_clean.actions() if not a.isSeparator()}
    assert acts_bi_clean["Update Custom Preset"].isEnabled() is False
    assert acts_bi_clean["Save as New Preset…"].isEnabled() is True
    assert acts_bi_clean["Revert Unsaved Changes"].isEnabled() is False
    assert acts_bi_clean["Rename / Edit Description…"].isEnabled() is False
    assert acts_bi_clean["Customize (Clone && Hide Built-in)"].isEnabled() is True
    cur_bi = sp.current_preset()
    assert cur_bi is not None and cur_bi.builtin
    assert acts_bi_clean[f'Hide "{cur_bi.name}"'].isEnabled() is True
    assert acts_bi_clean["Export Current Preset…"].isEnabled() is True
    for txt, act in acts_bi_clean.items():
        assert "<qt>" in act.toolTip(), f"Menu action {txt!r} missing rich tooltip"

    sp.slider_quality.setValue(44)
    app.processEvents()
    assert sp.is_preset_dirty() is True
    assert sp.btn_revert_preset.isHidden() is False
    assert "•" in sp.combo_preset.currentText()

    # Built-in dirty ⋯ menu: Update stays disabled, Revert becomes enabled
    menu_bi_dirty = sp._build_preset_quick_menu()
    acts_bi_dirty = {a.text(): a for a in menu_bi_dirty.actions() if not a.isSeparator()}
    assert acts_bi_dirty["Update Custom Preset"].isEnabled() is False
    assert acts_bi_dirty["Revert Unsaved Changes"].isEnabled() is True

    sp.btn_revert_preset.click()
    app.processEvents()
    assert sp.is_preset_dirty() is False
    assert sp.slider_quality.value() == orig_q
    assert sp.btn_revert_preset.isHidden() is True

    # 2. Customize built-in (clone & hide), then test Update & Rename/Edit Description in ⋯ menu
    sp.select_preset_by_id("ebook")
    sp._customize_current_builtin()
    app.processEvents()
    cur_custom = sp.current_preset()
    assert cur_custom is not None and not cur_custom.builtin
    assert "ebook" in store.hidden_builtin_ids()

    # Custom clean ⋯ menu: Update disabled, Rename enabled, Customize absent, Hide & Delete both enabled
    menu_cust_clean = sp._build_preset_quick_menu()
    acts_cust_clean = {a.text(): a for a in menu_cust_clean.actions() if not a.isSeparator()}
    assert acts_cust_clean[f'Update "{cur_custom.name}"'].isEnabled() is False
    assert acts_cust_clean["Rename / Edit Description…"].isEnabled() is True
    assert "Customize (Clone && Hide Built-in)" not in acts_cust_clean
    assert acts_cust_clean[f'Hide "{cur_custom.name}"'].isEnabled() is True
    assert acts_cust_clean[f'Delete "{cur_custom.name}"'].isEnabled() is True

    sp.slider_quality.setValue(61)
    app.processEvents()
    assert sp.is_preset_dirty() is True
    menu_cust_dirty = sp._build_preset_quick_menu()
    acts_cust_dirty = {a.text(): a for a in menu_cust_dirty.actions() if not a.isSeparator()}
    assert acts_cust_dirty[f'Update "{cur_custom.name}"'].isEnabled() is True
    acts_cust_dirty[f'Update "{cur_custom.name}"'].trigger()
    app.processEvents()
    assert sp.is_preset_dirty() is False
    assert sp.current_preset().settings.images.quality == 61

    menu_cust_after = sp._build_preset_quick_menu()
    acts_cust_after = {a.text(): a for a in menu_cust_after.actions() if not a.isSeparator()}
    assert acts_cust_after[f'Update "{cur_custom.name}"'].isEnabled() is False

    # Rename / Edit Description while dirty must NOT overwrite saved compression settings,
    # and '&' in preset name must be escaped as '&&' in QMenu labels.
    sp.slider_quality.setValue(48)
    app.processEvents()
    assert sp.is_preset_dirty() is True

    from PySide6.QtWidgets import QInputDialog

    orig_get_text = QInputDialog.getText
    orig_prompt_desc = sp._prompt_preset_description
    try:
        QInputDialog.getText = staticmethod(lambda *_a, **_kw: ("Books & Scans", True))  # type: ignore[assignment]
        sp._prompt_preset_description = lambda _init: ("Custom book & scan notes.", True)  # type: ignore[method-assign]
        acts_cust_after["Rename / Edit Description…"].trigger()
    finally:
        QInputDialog.getText = orig_get_text  # type: ignore[assignment]
        sp._prompt_preset_description = orig_prompt_desc  # type: ignore[method-assign]
    app.processEvents()

    renamed_custom = sp.current_preset()
    assert renamed_custom is not None
    assert renamed_custom.name == "Books & Scans"
    assert renamed_custom.description == "Custom book & scan notes."
    assert renamed_custom.settings.images.quality == 61  # preserved, NOT overwritten by 48
    assert sp.is_preset_dirty() is True
    menu_renamed = sp._build_preset_quick_menu()
    acts_renamed = {a.text(): a for a in menu_renamed.actions() if not a.isSeparator()}
    assert 'Update "Books && Scans"' in acts_renamed
    assert acts_renamed['Update "Books && Scans"'].isEnabled() is True
    assert 'Hide "Books && Scans"' in acts_renamed
    assert 'Delete "Books && Scans"' in acts_renamed
    sp.btn_revert_preset.click()
    app.processEvents()
    assert sp.is_preset_dirty() is False
    assert sp.slider_quality.value() == 61

    # 3. PresetManagerDialog tooltip coverage, reordering custom to top, inline rename, and hiding all built-ins
    mgr = PresetManagerDialog(
        store,
        sp,
        initial_select_id=cur_custom.id,
        current_settings_provider=sp.collect_settings,
        on_changed=lambda pref_id: (
            sp._populate_preset_combo(select_id=pref_id or sp.selected_preset_id()),
            sp.presets_changed.emit(),
            sp._refresh_preset_header_state(),
        ),
    )
    for widget in mgr.findChildren(QWidget):
        if isinstance(widget, (QPushButton, QCheckBox, QLineEdit, QPlainTextEdit, QListWidget)):
            tip = widget.toolTip()
            assert tip and "<qt>" in tip, f"PresetManagerDialog widget missing rich tooltip: {widget}"
            assert widget.toolTipDuration() == TOOLTIP_PERSIST_MS

    mgr.show()
    app.processEvents()
    for btn in mgr.findChildren(QPushButton):
        if btn.isVisible():
            assert btn.height() >= btn.sizeHint().height(), (
                f"Clipped button {btn.text()!r}: height={btn.height()} < sizeHint={btn.sizeHint().height()}"
            )
    # Also check Built-in detail page buttons are unclipped
    mgr.list_widget.setCurrentRow(0)
    app.processEvents()
    for btn in mgr.findChildren(QPushButton):
        if btn.isVisible():
            assert btn.height() >= btn.sizeHint().height(), (
                f"Clipped button {btn.text()!r}: height={btn.height()} < sizeHint={btn.sizeHint().height()}"
            )
    # Restore selection back to custom preset
    for i in range(mgr.list_widget.count()):
        if mgr.list_widget.item(i).data(Qt.ItemDataRole.UserRole) == cur_custom.id:
            mgr.list_widget.setCurrentRow(i)
            break
    app.processEvents()

    # Rename custom preset inline, verify BOTH export actions pre-fill the printed preset name, and move to row 0
    mgr.edit_custom_name.setText("My Studio Profile")
    mgr.edit_custom_desc.setPlainText("Custom high-efficiency studio profile.")
    mgr.btn_apply_meta.click()
    assert mgr.btn_export.isEnabled() is True
    single_export_path = tmp_path / "single_exported_from_mgr.json"
    menu_export_path = tmp_path / "single_exported_from_menu.json"
    suggested_names: list[str] = []
    from PySide6.QtWidgets import QFileDialog

    orig_save = QFileDialog.getSaveFileName
    try:
        def _fake_save_mgr(_parent, _title, default_path, _flt):
            suggested_names.append(default_path)
            return str(single_export_path), "JSON Files (*.json)"

        QFileDialog.getSaveFileName = staticmethod(_fake_save_mgr)  # type: ignore[assignment]
        mgr.btn_export.click()

        def _fake_save_menu(_parent, _title, default_path, _flt):
            suggested_names.append(default_path)
            return str(menu_export_path), "JSON Files (*.json)"

        QFileDialog.getSaveFileName = staticmethod(_fake_save_menu)  # type: ignore[assignment]
        sp._export_preset()
    finally:
        QFileDialog.getSaveFileName = orig_save  # type: ignore[assignment]
    assert suggested_names == ["My Studio Profile.json", "My Studio Profile.json"]
    assert single_export_path.is_file() and menu_export_path.is_file()
    exported_single = json.loads(single_export_path.read_text(encoding="utf-8"))
    exported_menu = json.loads(menu_export_path.read_text(encoding="utf-8"))
    assert exported_single["name"] == "My Studio Profile"
    assert exported_menu["name"] == "My Studio Profile"
    assert "presets" not in exported_single  # single preset JSON, not a pack

    while mgr.list_widget.currentRow() > 0:
        mgr.btn_move_up.click()
    app.processEvents()
    assert sp.presets()[0].name == "My Studio Profile"
    # While built-ins are visible, custom presets use "[Custom]" (not "(Custom)") in SettingsPanel & Queue Override combo
    assert "[Custom]" in sp.combo_preset.itemText(0)
    assert "(Custom)" not in sp.combo_preset.itemText(0)
    q_wrap_before = win.queue_widget.table.cellWidget(0, win.queue_widget.COL_OVERRIDE)
    q_combo_before = q_wrap_before.findChild(QComboBox)
    assert q_combo_before is not None
    assert any(
        q_combo_before.itemText(i) == "My Studio Profile [Custom]"
        for i in range(q_combo_before.count())
    )

    # Hide all built-ins -> custom preset omits "[Custom]" suffix in SettingsPanel & Queue Override combo
    mgr.btn_toggle_builtins.click()
    app.processEvents()
    assert all(not p.builtin for p in sp.presets())
    assert "[Custom]" not in sp.combo_preset.itemText(0)
    assert "(Custom)" not in sp.combo_preset.itemText(0)

    q_wrap = win.queue_widget.table.cellWidget(0, win.queue_widget.COL_OVERRIDE)
    q_combo = q_wrap.findChild(QComboBox)
    assert q_combo is not None
    # Row 0 previously had hidden "Print / Prepress" -> preserved as "Custom (Print / Prepress)"
    assert q_combo.currentText() == "Custom (Print / Prepress)"
    assert any(q_combo.itemText(i) == "My Studio Profile" for i in range(q_combo.count()))

    # Custom preset can be hidden/unhidden via PresetManagerDialog button & checkbox, AND via ⋯ menu
    assert mgr.selected_preset() is not None and mgr.selected_preset().id == cur_custom.id
    custom_row_item = mgr.list_widget.currentItem()
    assert custom_row_item is not None
    assert bool(custom_row_item.flags() & Qt.ItemFlag.ItemIsUserCheckable) is True
    assert custom_row_item.checkState() == Qt.CheckState.Checked
    assert mgr.btn_toggle_custom_vis.text() == "Hide Preset"
    assert "Shown" in mgr.lbl_custom_status.text()

    # Hide custom preset via detail button -> enters zero-preset manual mode while preserving preset in store
    mgr.btn_toggle_custom_vis.click()
    app.processEvents()
    assert cur_custom.id in store.hidden_custom_ids()
    assert sp.presets() == []
    assert sp.selected_preset_id() == CUSTOM_MANUAL_PRESET_ID
    assert sp.combo_preset.itemText(0) == "Custom Settings"
    assert mgr.btn_toggle_custom_vis.text() == "Show Preset"
    assert "Hidden" in mgr.lbl_custom_status.text()
    assert mgr.list_widget.currentItem().checkState() == Qt.CheckState.Unchecked
    # ⋯ menu hidden counter includes both hidden built-ins (6) and hidden custom preset (1) = 7
    menu_all_hidden = sp._build_preset_quick_menu()
    acts_all_hidden = {a.text(): a for a in menu_all_hidden.actions() if not a.isSeparator()}
    assert "Manage Compression Presets… (7 hidden)" in acts_all_hidden

    # Setting a hidden custom preset as Startup Default automatically unhides it
    mgr.btn_set_startup.click()
    app.processEvents()
    assert cur_custom.id not in store.hidden_custom_ids()
    assert mgr.btn_toggle_custom_vis.text() == "Hide Preset"
    assert any(p.id == cur_custom.id for p in sp.presets())
    # Startup default ★ appears at the end (after [Custom]), and dirty • goes after ★ at the very end
    assert mgr.list_widget.currentItem().text() == "My Studio Profile  [Custom] ★"
    assert sp.combo_preset.itemText(0) == "My Studio Profile ★"

    from pdf_compressor.core.models import get_builtin_preset
    from pdf_compressor.ui.settings_panel import format_preset_dropdown_label

    eb_preset = get_builtin_preset("ebook")
    active_custom = sp.current_preset()
    assert active_custom is not None
    assert format_preset_dropdown_label(
        eb_preset, any_builtins_visible=True, startup_default_id="ebook", dirty=False
    ) == "Ebook / Balanced ★"
    assert format_preset_dropdown_label(
        eb_preset, any_builtins_visible=True, startup_default_id="ebook", dirty=True
    ) == "Ebook / Balanced ★  •"
    assert format_preset_dropdown_label(
        active_custom, any_builtins_visible=True, startup_default_id=active_custom.id, dirty=False
    ) == "My Studio Profile [Custom] ★"
    assert format_preset_dropdown_label(
        active_custom, any_builtins_visible=True, startup_default_id=active_custom.id, dirty=True
    ) == "My Studio Profile [Custom] ★  •"
    assert format_preset_dropdown_label(
        active_custom, any_builtins_visible=False, startup_default_id=active_custom.id, dirty=True
    ) == "My Studio Profile ★  •"

    orig_studio_q = sp.slider_quality.value()
    sp.slider_quality.setValue(33 if orig_studio_q != 33 else 44)
    app.processEvents()
    assert sp.combo_preset.currentText() == "My Studio Profile ★  •"
    sp.btn_revert_preset.click()
    app.processEvents()
    assert sp.combo_preset.currentText() == "My Studio Profile ★"

    # Unchecking and re-checking the custom preset checkbox in the manager list hides & restores it
    mgr.list_widget.currentItem().setCheckState(Qt.CheckState.Unchecked)
    app.processEvents()
    assert cur_custom.id in store.hidden_custom_ids()
    assert sp.presets() == []
    mgr.list_widget.currentItem().setCheckState(Qt.CheckState.Checked)
    app.processEvents()
    assert cur_custom.id not in store.hidden_custom_ids()
    assert any(p.id == cur_custom.id for p in sp.presets())

    # Hide the remaining custom preset via ⋯ quick menu -> zero-preset manual "Custom Settings" mode preserves tab values
    menu_before_hide = sp._build_preset_quick_menu()
    acts_before_hide = {a.text(): a for a in menu_before_hide.actions() if not a.isSeparator()}
    acts_before_hide['Hide "My Studio Profile"'].trigger()
    app.processEvents()
    assert cur_custom.id in store.hidden_custom_ids()
    assert len(store.load_custom_presets()) == 1  # hidden, not deleted
    assert sp.presets() == []
    assert sp.selected_preset_id() == CUSTOM_MANUAL_PRESET_ID
    assert sp.combo_preset.itemText(0) == "Custom Settings"

    menu_manual = sp._build_preset_quick_menu()
    acts_manual = {a.text(): a for a in menu_manual.actions() if not a.isSeparator()}
    for disabled_lbl in (
        "Update Custom Preset",
        "Revert Unsaved Changes",
        "Rename / Edit Description…",
        "Duplicate Preset",
        "★ Set as Startup Default",
        "Hide / Delete Preset",
    ):
        assert acts_manual[disabled_lbl].isEnabled() is False
        assert "<qt>" in acts_manual[disabled_lbl].toolTip()
    assert acts_manual["Save as New Preset…"].isEnabled() is True
    assert acts_manual["Export Current Settings…"].isEnabled() is True

    sp.spin_color_dpi.setValue(222)
    sp.slider_quality.setValue(77)
    sp.edit_suffix.setText("_temporary_suffix")  # Output tab setting (must NOT persist per spec)
    app.processEvents()

    mgr.close()
    win.close()  # Saves last session settings into preferences.json
    app.processEvents()

    # 4. Re-launching MainWindow restores exact manual settings, while Output suffix resets to default
    win2 = MainWindow(preset_store=store)
    sp2 = win2.settings_panel
    assert sp2.selected_preset_id() == CUSTOM_MANUAL_PRESET_ID
    assert sp2.spin_color_dpi.value() == 222
    assert sp2.slider_quality.value() == 77
    assert sp2.edit_suffix.text() == "_compressed"
    win2.close()
    app.processEvents()

    # 5. Turning off remember_last_settings boots cleanly into pinned Startup Default (★)
    store.reset_order_and_visibility()
    store.set_startup_preset_id("web")
    store.set_remember_last_settings(False)
    win3 = MainWindow(preset_store=store)
    assert win3.settings_panel.selected_preset_id() == "web"
    assert win3.settings_panel.spin_color_dpi.value() == 100
    win3.close()
    app.processEvents()


def test_clone_and_duplicate_consistency_across_menus(tmp_path: Path) -> None:
    """Both ⋯ quick menu and Manage Compression Presets clone saved/default settings without wiping active overrides."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from pdf_compressor.core.models import PresetStore, get_builtin_preset
    from pdf_compressor.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    store = PresetStore(config_dir=tmp_path / "consistency_cfg")
    win = MainWindow(preset_store=store)
    sp = win.settings_panel
    app.processEvents()

    def _select_mgr_row(mgr, preset_id: str) -> None:
        for i in range(mgr.list_widget.count()):
            if mgr.list_widget.item(i).data(Qt.ItemDataRole.UserRole) == preset_id:
                mgr.list_widget.setCurrentRow(i)
                app.processEvents()
                return
        raise AssertionError(f"Preset {preset_id!r} not found in PresetManagerDialog")

    # 1. Customize (Clone & Hide) via ⋯ menu while active built-in ("ebook", Q=75) is dirty (Q=41)
    ebook_default_q = get_builtin_preset("ebook").settings.images.quality
    assert ebook_default_q == 75
    sp.select_preset_by_id("ebook")
    sp.slider_quality.setValue(41)
    app.processEvents()
    assert sp.is_preset_dirty() is True

    menu_ebook = sp._build_preset_quick_menu()
    acts_ebook = {a.text(): a for a in menu_ebook.actions() if not a.isSeparator()}
    acts_ebook["Customize (Clone && Hide Built-in)"].trigger()
    app.processEvents()

    ebook_clone = sp.current_preset()
    assert ebook_clone is not None and not ebook_clone.builtin
    assert "ebook" in store.hidden_builtin_ids()
    assert ebook_clone.settings.images.quality == ebook_default_q  # built-in default, NOT 41
    assert sp.slider_quality.value() == 41  # unsaved tab edit preserved
    assert sp.is_preset_dirty() is True
    assert win._global_settings.preset_id == ebook_clone.id
    assert win._global_settings.images.quality == 41
    menu_after_clone = sp._build_preset_quick_menu()
    acts_after_clone = {a.text(): a for a in menu_after_clone.actions() if not a.isSeparator()}
    assert acts_after_clone[f'Update "{ebook_clone.name}"'].isEnabled() is True

    # 2. Customize (Clone & Hide) via Manage Compression Presets while active built-in ("web", Q=65) is dirty (Q=38)
    web_default_q = get_builtin_preset("web").settings.images.quality
    assert web_default_q == 65
    sp.select_preset_by_id("web")
    sp.slider_quality.setValue(38)
    app.processEvents()
    assert sp.is_preset_dirty() is True

    mgr = sp._create_preset_manager_dialog()
    mgr.show()
    app.processEvents()
    assert mgr.selected_preset() is not None and mgr.selected_preset().id == "web"
    mgr.btn_customize_builtin.click()
    app.processEvents()

    web_clone = sp.current_preset()
    assert web_clone is not None and not web_clone.builtin
    assert "web" in store.hidden_builtin_ids()
    assert web_clone.settings.images.quality == web_default_q  # built-in default, NOT 38
    assert sp.slider_quality.value() == 38  # unsaved tab edit preserved
    assert sp.is_preset_dirty() is True
    assert win._global_settings.preset_id == web_clone.id
    assert win._global_settings.images.quality == 38

    # Renaming the newly customized active preset inline in Manager must also preserve unsaved tab edits
    mgr.edit_custom_name.setText("My Web Clone")
    mgr.btn_apply_meta.click()
    app.processEvents()
    assert sp.current_preset() is not None and sp.current_preset().name == "My Web Clone"
    assert sp.slider_quality.value() == 38
    assert sp.is_preset_dirty() is True

    # 3. Customize (Clone & Hide) a NON-active built-in ("print", Q=90) in Manager leaves active preset & overrides intact
    print_default_q = get_builtin_preset("print").settings.images.quality
    assert print_default_q == 90
    _select_mgr_row(mgr, "print")
    mgr.btn_customize_builtin.click()
    app.processEvents()

    print_clone = mgr.selected_preset()
    assert print_clone is not None and not print_clone.builtin
    assert "print" in store.hidden_builtin_ids()
    assert print_clone.settings.images.quality == print_default_q
    # Active panel preset stays on "My Web Clone" with Q=38 untouched
    assert sp.current_preset() is not None and sp.current_preset().id == web_clone.id
    assert sp.slider_quality.value() == 38
    assert sp.is_preset_dirty() is True

    # 4. Duplicate via ⋯ menu on dirty active preset ("My Web Clone", saved Q=65, current tab Q=38)
    menu_dup = sp._build_preset_quick_menu()
    acts_dup = {a.text(): a for a in menu_dup.actions() if not a.isSeparator()}
    acts_dup["Duplicate Preset"].trigger()
    app.processEvents()

    web_dup_menu = sp.current_preset()
    assert web_dup_menu is not None and not web_dup_menu.builtin
    assert web_dup_menu.id != web_clone.id
    assert web_dup_menu.name == "My Web Clone Copy"
    assert web_dup_menu.settings.images.quality == web_default_q  # saved preset value, NOT 38
    assert sp.slider_quality.value() == 38  # unsaved tab edit preserved
    assert sp.is_preset_dirty() is True
    assert win._global_settings.preset_id == web_dup_menu.id

    # 5. Duplicate via Manage Compression Presets on dirty active preset (saved Q=65, current tab Q=42)
    sp.slider_quality.setValue(42)
    app.processEvents()
    mgr.refresh_list(select_id=web_dup_menu.id)
    app.processEvents()
    mgr.btn_dup_custom.click()
    app.processEvents()

    web_dup_mgr = sp.current_preset()
    assert web_dup_mgr is not None and not web_dup_mgr.builtin
    assert web_dup_mgr.id != web_dup_menu.id
    assert web_dup_mgr.settings.images.quality == web_default_q  # saved preset value, NOT 42
    assert sp.slider_quality.value() == 42  # unsaved tab edit preserved
    assert sp.is_preset_dirty() is True
    assert win._global_settings.preset_id == web_dup_mgr.id

    # 6. Duplicate a NON-active preset ("lossless") in Manager leaves active preset & Q=42 overrides untouched
    _select_mgr_row(mgr, "lossless")
    mgr.btn_dup_builtin.click()
    app.processEvents()

    lossless_dup = mgr.selected_preset()
    assert lossless_dup is not None and not lossless_dup.builtin
    assert lossless_dup.name == "Lossless Optimize Copy"
    assert lossless_dup.settings.images.enable_downsample is False
    assert sp.current_preset() is not None and sp.current_preset().id == web_dup_mgr.id
    assert sp.slider_quality.value() == 42
    assert sp.is_preset_dirty() is True

    # Reverting snaps cleanly back to the duplicated preset's saved default (Q=65)
    sp.btn_revert_preset.click()
    app.processEvents()
    assert sp.slider_quality.value() == web_default_q
    assert sp.is_preset_dirty() is False

    mgr.close()
    win.close()
    app.processEvents()





