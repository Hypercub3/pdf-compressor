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
    for col in range(6):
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

    # Toggle Split Curtain <-> Side-by-Side updates tooltip dynamically
    split_tip = dlg.btn_view_mode.toolTip()
    dlg.btn_view_mode.setChecked(False)
    assert dlg.btn_view_mode.toolTip() != split_tip
    assert "<qt>" in dlg.btn_view_mode.toolTip()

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


