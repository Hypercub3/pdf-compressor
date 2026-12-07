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

