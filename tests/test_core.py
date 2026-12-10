"""Comprehensive automated pytest suite for PDF Compressor core engines, analyzer, and binarizer."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import fitz
import numpy as np
import pikepdf
import pytest
from PIL import Image, ImageDraw

from pdf_compressor.core.analyzer import analyze_size_breakdown, classify_document
from pdf_compressor.core.binarize import (
    binarize_image,
    despeckle_binary,
    encode_ccitt_g4_stream,
    estimate_background_nonuniformity,
)
from pdf_compressor.core.engine_acrobat_max import (
    compress_acrobat_max,
    compress_single_page_preview,
)
from pdf_compressor.core.estimator import estimate_output_size
from pdf_compressor.core.models import (
    BinarizeMethod,
    ColorConversion,
    CompressionSettings,
    EngineKind,
    ImageCodec,
    JBIG2Mode,
    JobStatus,
    MixedPageMode,
    MonoCodec,
    MonoConversionMode,
    OutputSettings,
    PageKind,
    PageOverride,
    PhotoCodec,
    PresetStore,
    ToolPaths,
    build_builtin_presets,
    get_builtin_preset,
    resolve_default_config_dir,
)
from pdf_compressor.core.tools import CancellationToken, ToolInfo
from pdf_compressor.core.worker import compress_pdf


# ---------------------------------------------------------------------------
# Synthetic realistic PDF / image builders
# ---------------------------------------------------------------------------

def _make_text_scan_image(
    width: int = 900,
    height: int = 1200,
    bg_rgb: tuple[int, int, int] = (248, 248, 246),
    ink_rgb: tuple[int, int, int] = (25, 25, 25),
    shadow_gradient: bool = False,
    dense_lines: int = 24,
) -> Image.Image:
    """Create a realistic synthetic scanned text page (optionally aged/yellowed or unevenly lit)."""
    arr = np.zeros((height, width, 3), dtype=np.float32)
    arr[:, :, 0] = bg_rgb[0]
    arr[:, :, 1] = bg_rgb[1]
    arr[:, :, 2] = bg_rgb[2]

    if shadow_gradient:
        # Simulate book-gutter dark shadow along left margin + gentle illumination gradient
        x = np.linspace(0.0, 1.0, width, dtype=np.float32)
        illum = 0.55 + 0.45 * np.clip(x * 1.4, 0.0, 1.0)
        arr *= illum[None, :, None]

    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(img)

    # Draw crisp dark glyph-like text rows (dense horizontal blocks mimicking printed paragraphs)
    y = 70
    row_step = max(24, (height - 140) // max(1, dense_lines))
    for r in range(dense_lines):
        if y + 18 >= height - 50:
            break
        x = 70
        while x < width - 90:
            word_w = 24 + ((r * 17 + x) % 55)
            # Draw vertical/horizontal strokes inside word box to mimic letters
            for gx in range(x, min(x + word_w, width - 80), 9):
                draw.rectangle([gx, y, gx + 5, y + 14], fill=ink_rgb)
                if (gx + r) % 2 == 0:
                    draw.rectangle([gx, y + 6, gx + 7, y + 9], fill=ink_rgb)
            x += word_w + 14
        y += row_step
    return img


def _make_sparse_line_art_image(width: int = 900, height: int = 1200) -> Image.Image:
    """Create a sparse schematic / engineering line-art scan (<2.5% ink)."""
    img = Image.new("RGB", (width, height), (252, 252, 252))
    draw = ImageDraw.Draw(img)
    # Clean box border + a few orthogonal schematic lines
    draw.rectangle([120, 180, 760, 520], outline=(15, 15, 15), width=3)
    draw.line([120, 350, 760, 350], fill=(15, 15, 15), width=2)
    draw.line([440, 180, 440, 920], fill=(15, 15, 15), width=2)
    draw.rectangle([280, 650, 600, 880], outline=(15, 15, 15), width=3)
    return img


def _make_grayscale_photo_image(width: int = 600, height: int = 800) -> Image.Image:
    """Create a continuous-tone grayscale photograph (smooth shaded sphere + gradient)."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    # Smooth gradient background + shaded radial dome
    bg = 95.0 + 75.0 * (yy / height)
    cx, cy = width * 0.5, height * 0.48
    dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    radius = min(width, height) * 0.36
    sphere = np.clip(1.0 - (dist / radius) ** 2, 0.0, 1.0)
    gray = np.where(dist < radius, 55.0 + 175.0 * np.sqrt(sphere), bg)
    u8 = np.clip(gray, 0, 255).astype(np.uint8)
    rgb = np.stack([u8, u8, u8], axis=-1)
    return Image.fromarray(rgb, mode="RGB")


def _make_color_photo_image(width: int = 600, height: int = 800) -> Image.Image:
    """Create a vibrant color photograph (sky, meadow, bright red/blue geometric blocks)."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    r = np.clip(40 + 180 * (xx / width), 0, 255)
    g = np.clip(60 + 160 * (yy / height), 0, 255)
    b = np.clip(220 - 150 * (yy / height), 0, 255)
    rgb = np.stack([r, g, b], axis=-1).astype(np.uint8)
    img = Image.fromarray(rgb, mode="RGB")
    draw = ImageDraw.Draw(img)
    draw.ellipse([150, 200, 450, 500], fill=(220, 45, 55))
    draw.rectangle([100, 560, 500, 720], fill=(30, 130, 220))
    return img


def _insert_scanned_page_with_ocr(
    doc: fitz.Document,
    pil_img: Image.Image,
    ocr_text: str = "",
    page_w: float = 595.0,
    page_h: float = 842.0,
) -> fitz.Page:
    """Insert a full-page raster scan with an optional invisible OCR text layer (render_mode=3)."""
    page = doc.new_page(width=page_w, height=page_h)
    buf = io.BytesIO()
    # Save as uncompressed PNG so it has significant compressible size
    pil_img.save(buf, format="PNG", compress_level=1)
    page.insert_image(fitz.Rect(0, 0, page_w, page_h), stream=buf.getvalue())
    if ocr_text:
        page.insert_text(
            fitz.Point(72, 120),
            ocr_text,
            fontsize=12,
            render_mode=3,  # Invisible searchable OCR text layer
        )
    return page


def _add_piece_info_bloat(pdf_path: Path, bloat_kb: int = 120) -> None:
    """Attach a bloated `/PieceInfo` dictionary to the PDF Catalog and first page."""
    from pdf_compressor.core.tools import atomic_replace

    tmp_out = pdf_path.with_suffix(".bloat_tmp.pdf")
    with pikepdf.open(str(pdf_path)) as pdf:
        blob = os.urandom(bloat_kb * 1024)
        pi_stream = pdf.make_indirect(pikepdf.Stream(pdf, blob))
        pdf.Root["/PieceInfo"] = pikepdf.Dictionary(
            {"/AdobePhotoshop": pikepdf.Dictionary({"/Private": pi_stream})}
        )
        if len(pdf.pages) > 0:
            pdf.pages[0].obj["/PieceInfo"] = pikepdf.Dictionary(
                {"/Illustrator": pikepdf.Dictionary({"/LastModified": pikepdf.String("D:20260101")})}
            )
        pdf.save(str(tmp_out), compress_streams=False)
    atomic_replace(tmp_out, pdf_path)


# ---------------------------------------------------------------------------
# 1. Lossless optimization tests
# ---------------------------------------------------------------------------

def test_lossless_reduces_size_and_preserves_text(tmp_path: Path) -> None:
    src = tmp_path / "vector_bloated.pdf"
    dst = tmp_path / "vector_opt.pdf"

    doc = fitz.open()
    expected_lines = [
        "Quarterly Engineering Specification 2026",
        "Lossless optimization must preserve selectable vector text verbatim.",
    ]
    for i in range(3):
        p = doc.new_page()
        p.insert_text((72, 100), f"Page {i + 1}: {expected_lines[0]}", fontsize=14)
        p.insert_text((72, 130), expected_lines[1], fontsize=11)
    doc.save(str(src), deflate=False)
    doc.close()

    # Add /PieceInfo bloat + duplicate identical images across pages
    img_bytes = _make_color_photo_image(200, 200).tobytes()
    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        for page in pdf.pages:
            dup_im = pdf.make_indirect(pikepdf.Stream(pdf, img_bytes))
            dup_im["/Type"] = pikepdf.Name("/XObject")
            dup_im["/Subtype"] = pikepdf.Name("/Image")
            dup_im["/Width"] = 200
            dup_im["/Height"] = 200
            dup_im["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
            dup_im["/BitsPerComponent"] = 8
            res = page.obj.get("/Resources") or pikepdf.Dictionary()
            page.obj["/Resources"] = res
            xobjs = res.get("/XObject") or pikepdf.Dictionary()
            res["/XObject"] = xobjs
            xobjs["/DupLogo"] = dup_im
        pdf.save(str(src), compress_streams=False)
    _add_piece_info_bloat(src, bloat_kb=80)

    settings = get_builtin_preset("lossless").settings
    res = compress_pdf(src, dst, settings)

    assert res.status == JobStatus.DONE
    assert res.compressed_size < res.original_size
    assert res.savings_percent > 30.0

    # Verify selectable text is 100% preserved and /PieceInfo is gone
    with fitz.open(str(dst)) as out_doc:
        assert len(out_doc) == 3
        for i, page in enumerate(out_doc):
            txt = page.get_text("text")
            assert f"Page {i + 1}: {expected_lines[0]}" in txt
            assert expected_lines[1] in txt

    with pikepdf.open(str(dst)) as out_pdf:
        assert "/PieceInfo" not in out_pdf.Root
        assert "/PieceInfo" not in out_pdf.pages[0].obj


# ---------------------------------------------------------------------------
# 2. Binarization, Sauvola auto-selection, despeckle & CCITT G4 polarity tests
# ---------------------------------------------------------------------------

def test_binarizer_sauvola_on_uneven_lighting_and_despeckle() -> None:
    # Unevenly shadowed yellowed scan -> AUTO must select SAUVOLA and preserve ink
    shadow_img = _make_text_scan_image(
        width=600, height=800, bg_rgb=(240, 224, 185), shadow_gradient=True
    )
    arr = np.asarray(shadow_img)
    bg_var = estimate_background_nonuniformity(
        0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
    )
    assert bg_var >= 11.0

    res = binarize_image(
        shadow_img,
        method=BinarizeMethod.AUTO,
        background_normalize=True,
        auto_despeckle=True,
    )
    assert res.method_used == BinarizeMethod.SAUVOLA
    assert set(np.unique(res.binary).tolist()).issubset({0, 255})
    ink_ratio = float(np.mean(res.binary == 0))
    # Should retain clear text strokes without turning shadowed margin solid black
    assert 0.02 < ink_ratio < 0.35

    # Despeckle removes isolated 1-2 px dust specks while preserving a real text block
    clean = np.full((120, 120), 255, dtype=np.uint8)
    clean[40:70, 40:50] = 0  # real vertical stroke (300 px)
    clean[10, 10] = 0  # 1-px dust speck
    clean[15, 95] = 0
    clean[15, 96] = 0  # 2-px dust speck
    clean[100, 20] = 0  # 1-px dust speck

    cleaned, removed = despeckle_binary(clean, max_speck_pixels=3)
    assert removed >= 3
    assert cleaned[10, 10] == 255
    assert cleaned[15, 95] == 255 and cleaned[15, 96] == 255
    assert cleaned[100, 20] == 255
    # Real stroke untouched
    assert np.all(cleaned[40:70, 40:50] == 0)


def test_ccitt_g4_embeds_validly_and_renders_correct_polarity(tmp_path: Path) -> None:
    """Verify /CCITTFaxDecode (K=-1) renders white background (255) and black ink (0) — NOT inverted."""
    src = tmp_path / "scan_text.pdf"
    dst = tmp_path / "scan_ccitt.pdf"

    # High-contrast scan: large white borders + crisp black center rectangle & text
    img = Image.new("RGB", (600, 800), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([150, 250, 450, 420], fill=(0, 0, 0))
    for y in range(470, 700, 28):
        draw.rectangle([80, y, 520, y + 10], fill=(10, 10, 10))

    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, img, ocr_text="Polarity Verification Document")
    doc.save(str(src))
    doc.close()

    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.mono_codec = MonoCodec.CCITT
    res = compress_acrobat_max(src, dst, settings)

    assert res.status == JobStatus.DONE
    assert res.page_classifications[0].resolved_1bit_codec == "ccitt"

    # Inspect PDF XObject dictionary for spec-compliant CCITT Group 4
    with pikepdf.open(str(dst)) as pdf:
        xobjs = pdf.pages[0].obj["/Resources"]["/XObject"]
        im_stream = next(iter(xobjs.values()))
        sd = im_stream.stream_dict
        assert str(sd["/Filter"]) == "/CCITTFaxDecode"
        assert int(sd["/BitsPerComponent"]) == 1
        assert str(sd["/ColorSpace"]) == "/DeviceGray"
        dp = sd["/DecodeParms"]
        assert int(dp["/K"]) == -1
        assert int(dp["/Columns"]) == int(sd["/Width"])
        assert int(dp["/Rows"]) == int(sd["/Height"])

    # Render in PyMuPDF and verify white background & black ink (NOT inverted!)
    with fitz.open(str(dst)) as out_doc:
        pix = out_doc[0].get_pixmap(dpi=72, colorspace=fitz.csRGB, alpha=False)
        rendered = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        # Corner margin must be white (> 230)
        bg_val = float(np.mean(rendered[10:30, 10:30]))
        # Center of black rectangle (x: 25%..75%, y: 31%..52%) must be black (< 30)
        h, w = rendered.shape[:2]
        fg_val = float(np.mean(rendered[int(h * 0.36) : int(h * 0.46), int(w * 0.35) : int(w * 0.65)]))
        assert bg_val > 230.0, f"Background inverted or dark! Got {bg_val}"
        assert fg_val < 30.0, f"Foreground ink inverted or washed out! Got {fg_val}"
        # OCR text preserved
        assert "Polarity Verification Document" in out_doc[0].get_text("text")


# ---------------------------------------------------------------------------
# 3. Intelligent page classification & per-page overrides
# ---------------------------------------------------------------------------

def test_page_classification_aged_yellow_photo_protection_and_overrides(tmp_path: Path) -> None:
    pdf_path = tmp_path / "mixed_doc.pdf"
    doc = fitz.open()

    # Page 0: Born-digital vector page
    p0 = doc.new_page()
    p0.insert_text((72, 100), "Pure born-digital vector heading and paragraph.", fontsize=14)
    p0.draw_rect(fitz.Rect(72, 140, 300, 220), color=(0, 0, 1), width=2)

    # Page 1: Aged / yellowed paper text scan -> MUST classify as SCANNED_TEXT (NOT color photo!)
    aged_text = _make_text_scan_image(bg_rgb=(238, 220, 172), ink_rgb=(42, 36, 28))
    _insert_scanned_page_with_ocr(doc, aged_text, ocr_text="Aged book page OCR text")

    # Page 2: Continuous-tone grayscale photo -> MUST be protected as GRAYSCALE_PHOTO
    gray_photo = _make_grayscale_photo_image()
    _insert_scanned_page_with_ocr(doc, gray_photo, ocr_text="Figure 1 Grayscale portrait")

    # Page 3: True color photo -> MUST classify as COLOR_PHOTO
    color_photo = _make_color_photo_image()
    _insert_scanned_page_with_ocr(doc, color_photo, ocr_text="Figure 2 Color chart")

    doc.save(str(pdf_path))
    doc.close()

    cls_list = classify_document(pdf_path, halftone_protection=0.6)
    assert len(cls_list) == 4
    assert cls_list[0].kind == PageKind.BORN_DIGITAL
    assert cls_list[1].kind == PageKind.SCANNED_TEXT
    assert cls_list[2].kind == PageKind.GRAYSCALE_PHOTO
    assert cls_list[3].kind == PageKind.COLOR_PHOTO

    # Test per-page overrides: force Page 2 (gray photo) -> 1-Bit CCITT G4, and Page 1 -> Color JPX
    out_pdf = tmp_path / "mixed_overridden.pdf"
    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.photo_codec = PhotoCodec.JPX
    settings.page_overrides = {
        1: PageOverride.FORCE_COLOR,
        2: PageOverride.FORCE_1BIT_CCITT,
    }
    res = compress_acrobat_max(pdf_path, out_pdf, settings)
    assert res.status == JobStatus.DONE
    assert res.page_classifications[2].resolved_1bit_codec == "ccitt"

    with pikepdf.open(str(out_pdf)) as pdf:
        # Page 1 forced to Color JPXDecode
        p1_im = next(iter(pdf.pages[1].obj["/Resources"]["/XObject"].values()))
        assert str(p1_im.stream_dict["/Filter"]) == "/JPXDecode"
        assert str(p1_im.stream_dict["/ColorSpace"]) == "/DeviceRGB"
        # Page 2 forced to 1-Bit CCITTFaxDecode
        p2_im = next(iter(pdf.pages[2].obj["/Resources"]["/XObject"].values()))
        assert str(p2_im.stream_dict["/Filter"]) == "/CCITTFaxDecode"
        assert int(p2_im.stream_dict["/BitsPerComponent"]) == 1
        # Page 3 auto photo -> JPXDecode
        p3_im = next(iter(pdf.pages[3].obj["/Resources"]["/XObject"].values()))
        assert str(p3_im.stream_dict["/Filter"]) == "/JPXDecode"

    # Verify JPXDecode color page renders accurate RGB in PyMuPDF and vector/OCR text intact
    with fitz.open(str(out_pdf)) as check_doc:
        assert "Pure born-digital vector heading" in check_doc[0].get_text("text")
        assert "Aged book page OCR text" in check_doc[1].get_text("text")
        assert "Figure 1 Grayscale portrait" in check_doc[2].get_text("text")
        assert "Figure 2 Color chart" in check_doc[3].get_text("text")
        pix3 = check_doc[3].get_pixmap(dpi=72, colorspace=fitz.csRGB, alpha=False)
        arr3 = np.frombuffer(pix3.samples, dtype=np.uint8).reshape(pix3.height, pix3.width, 3)
        # Red ellipse in center should have R >> G, B
        cy, cx = arr3.shape[0] * 350 // 800, arr3.shape[1] // 2
        r_v, g_v, b_v = int(arr3[cy, cx, 0]), int(arr3[cy, cx, 1]), int(arr3[cy, cx, 2])
        assert r_v > 180 and r_v > g_v + 80 and r_v > b_v + 80


# ---------------------------------------------------------------------------
# 4. Acrobat-Max: OCR, bookmarks, /PieceInfo, mocked jbig2enc + JBIG2Globals,
#    and AUTO CCITT vs JBIG2 smart routing
# ---------------------------------------------------------------------------

def _create_fake_jbig2_script(tmp_path: Path, *, write_sym: bool = True, fragment_size: int = 128) -> Path:
    """Create a cross-platform fake jbig2enc executable wrapper (.bat on Windows) for deterministic testing."""
    py_worker = tmp_path / "fake_jbig2_worker.py"
    py_worker.write_text(
        f"""import sys
from pathlib import Path

args = sys.argv[1:]
base = "out"
inputs = []
i = 0
while i < len(args):
    a = args[i]
    if a == "-b":
        base = args[i + 1]
        i += 2
    elif a in ("-t",):
        i += 2
    elif a.startswith("-"):
        i += 1
    else:
        inputs.append(a)
        i += 1

if {write_sym!r} and "-s" in args:
    Path(base + ".sym").write_bytes(b"FAKE_JBIG2_GLOBALS_SYMBOL_DICT_PAYLOAD" * 4)

for idx, _ in enumerate(inputs):
    Path(f"{{base}}.{{idx:04d}}").write_bytes(b"JBIG2_PAGE_FRAG_" + str(idx).encode() + (b"X" * {fragment_size}))
""",
        encoding="utf-8",
    )
    if os.name == "nt":
        bat = tmp_path / "fake_jbig2.bat"
        bat.write_text(f'@"{sys.executable}" "{py_worker}" %*\r\n', encoding="utf-8")
        return bat
    sh = tmp_path / "fake_jbig2.sh"
    sh.write_text(f'#!/bin/sh\n"{sys.executable}" "{py_worker}" "$@"\n', encoding="utf-8")
    sh.chmod(0o755)
    return sh


def test_acrobat_max_jbig2_globals_ocr_bookmarks_pieceinfo_and_auto_ccitt_routing(tmp_path: Path) -> None:
    src = tmp_path / "book_with_ocr_and_bookmarks.pdf"
    dst = tmp_path / "book_jbig2.pdf"

    doc = fitz.open()
    # Page 0 & Page 1: Dense text scans (eligible for multi-page JBIG2 symbol dict)
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="Chapter One OCR Body Text")
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="Chapter Two OCR Body Text")
    # Page 2: Sparse line-art schematic -> AUTO mode should route this to CCITT Group 4!
    _insert_scanned_page_with_ocr(doc, _make_sparse_line_art_image(), ocr_text="Schematic Diagram Page")
    # Page 3: Dense text scan with explicit per-page Force 1-Bit CCITT G4 override
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="Appendix CCITT Override Text")

    # Add bookmarks / TOC
    doc.set_toc(
        [
            [1, "Chapter 1", 1],
            [1, "Chapter 2", 2],
            [1, "Schematic", 3],
            [1, "Appendix", 4],
        ]
    )
    doc.save(str(src))
    doc.close()
    _add_piece_info_bloat(src, bloat_kb=60)

    fake_jbig2 = _create_fake_jbig2_script(tmp_path, write_sym=True)
    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.mono_codec = MonoCodec.AUTO
    settings.mono.jbig2_mode = JBIG2Mode.LOSSY_GLOBALS
    settings.page_overrides = {3: PageOverride.FORCE_1BIT_CCITT}

    res = compress_acrobat_max(
        src,
        dst,
        settings,
        tool_paths=ToolPaths(jbig2enc_path=str(fake_jbig2)),
    )
    assert res.status == JobStatus.DONE
    assert res.page_classifications[0].resolved_1bit_codec == "jbig2"
    assert res.page_classifications[1].resolved_1bit_codec == "jbig2"
    # Page 2 (sparse schematic) auto-routed to CCITT Group 4!
    assert res.page_classifications[2].resolved_1bit_codec == "ccitt"
    # Page 3 (explicit Force 1-Bit CCITT G4 override) encoded as CCITT Group 4!
    assert res.page_classifications[3].resolved_1bit_codec == "ccitt"

    with pikepdf.open(str(dst)) as pdf:
        # /PieceInfo stripped
        assert "/PieceInfo" not in pdf.Root
        assert "/PieceInfo" not in pdf.pages[0].obj

        # Pages 0 & 1 use /JBIG2Decode and SHARE the exact same indirect /JBIG2Globals object!
        im0 = next(iter(pdf.pages[0].obj["/Resources"]["/XObject"].values()))
        im1 = next(iter(pdf.pages[1].obj["/Resources"]["/XObject"].values()))
        assert str(im0.stream_dict["/Filter"]) == "/JBIG2Decode"
        assert str(im1.stream_dict["/Filter"]) == "/JBIG2Decode"
        assert int(im0.stream_dict["/BitsPerComponent"]) == 1
        assert str(im0.stream_dict["/ColorSpace"]) == "/DeviceGray"
        g0 = im0.stream_dict["/DecodeParms"]["/JBIG2Globals"]
        g1 = im1.stream_dict["/DecodeParms"]["/JBIG2Globals"]
        assert g0.is_indirect and g1.is_indirect
        assert g0.objgen == g1.objgen

        # Pages 2 & 3 use /CCITTFaxDecode
        im2 = next(iter(pdf.pages[2].obj["/Resources"]["/XObject"].values()))
        im3 = next(iter(pdf.pages[3].obj["/Resources"]["/XObject"].values()))
        assert str(im2.stream_dict["/Filter"]) == "/CCITTFaxDecode"
        assert str(im3.stream_dict["/Filter"]) == "/CCITTFaxDecode"

    # Verify OCR text layer and bookmarks preserved verbatim across all 4 pages
    with fitz.open(str(dst)) as out_doc:
        assert "Chapter One OCR Body Text" in out_doc[0].get_text("text")
        assert "Chapter Two OCR Body Text" in out_doc[1].get_text("text")
        assert "Schematic Diagram Page" in out_doc[2].get_text("text")
        assert "Appendix CCITT Override Text" in out_doc[3].get_text("text")
        toc = out_doc.get_toc()
        assert [row[1] for row in toc] == ["Chapter 1", "Chapter 2", "Schematic", "Appendix"]


def test_auto_mono_codec_picks_ccitt_on_single_page_and_when_smaller(tmp_path: Path) -> None:
    # (a) Single-page scan in AUTO mode picks CCITT G4 even when jbig2enc is available
    single_src = tmp_path / "single_text.pdf"
    single_dst = tmp_path / "single_out.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="Single Page Scan")
    doc.save(str(single_src))
    doc.close()

    fake_jbig2 = _create_fake_jbig2_script(tmp_path, write_sym=True, fragment_size=50000)
    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.mono_codec = MonoCodec.AUTO
    res = compress_acrobat_max(
        single_src, single_dst, settings, tool_paths=ToolPaths(jbig2enc_path=str(fake_jbig2))
    )
    assert res.page_classifications[0].resolved_1bit_codec == "ccitt"

    # (b) Multi-page LOSSLESS JBIG2 in AUTO mode picks CCITT G4 when CCITT G4 is smaller
    multi_src = tmp_path / "multi_text.pdf"
    multi_dst = tmp_path / "multi_out.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="P1")
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="P2")
    doc.save(str(multi_src))
    doc.close()

    settings_ll = get_builtin_preset("acrobat-max").settings
    settings_ll.mono.mono_codec = MonoCodec.AUTO
    settings_ll.mono.jbig2_mode = JBIG2Mode.LOSSLESS
    res_ll = compress_acrobat_max(
        multi_src, multi_dst, settings_ll, tool_paths=ToolPaths(jbig2enc_path=str(fake_jbig2))
    )
    assert all(c.resolved_1bit_codec == "ccitt" for c in res_ll.page_classifications)

    # (c) Graceful fallback to CCITT G4 with clear warning when jbig2enc is unavailable
    fb_dst = tmp_path / "fallback_out.pdf"
    settings_jb = get_builtin_preset("acrobat-max").settings
    settings_jb.mono.mono_codec = MonoCodec.JBIG2
    with patch(
        "pdf_compressor.core.engine_acrobat_max.find_jbig2enc",
        return_value=ToolInfo(name="jbig2enc", path=None, available=False),
    ):
        res_fb = compress_acrobat_max(multi_src, fb_dst, settings_jb)
    assert res_fb.status == JobStatus.DONE
    assert any("CCITT Group 4" in w for w in res_fb.warnings)
    assert all(c.resolved_1bit_codec == "ccitt" for c in res_fb.page_classifications)


def test_quick_single_page_preview(tmp_path: Path) -> None:
    src = tmp_path / "preview_src.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(), ocr_text="Page 1")
    _insert_scanned_page_with_ocr(doc, _make_color_photo_image(), ocr_text="Page 2")
    doc.save(str(src))
    doc.close()

    settings = get_builtin_preset("acrobat-max").settings
    pdf_bytes, cls, orig_b, comp_b = compress_single_page_preview(src, 1, settings)
    assert len(pdf_bytes) == comp_b and comp_b > 0 and orig_b > 0
    assert cls is not None and cls.page_index == 1 and cls.kind == PageKind.COLOR_PHOTO
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdoc:
        assert len(pdoc) == 1
        assert "Page 2" in pdoc[0].get_text("text")


# ---------------------------------------------------------------------------
# 5. Target File-Size mode convergence & quality floor
# ---------------------------------------------------------------------------

def test_target_size_converges_and_respects_floor(tmp_path: Path) -> None:
    src = tmp_path / "large_photos.pdf"
    dst_hit = tmp_path / "target_hit.pdf"
    dst_floor = tmp_path / "target_floor.pdf"

    # Build a multi-page uncompressed color photo PDF (~1.5-2.5 MB)
    doc = fitz.open()
    for _ in range(4):
        _insert_scanned_page_with_ocr(doc, _make_color_photo_image(900, 1200))
    doc.save(str(src), deflate=False)
    doc.close()
    orig_mb = src.stat().st_size / (1024 * 1024)
    assert orig_mb > 0.3

    # (a) Achievable target: ~35% of original size
    target_mb = max(0.08, orig_mb * 0.35)
    settings = get_builtin_preset("ebook").settings
    settings.engine = EngineKind.PYTHON  # fast deterministic test
    settings.target_size.enabled = True
    settings.target_size.target_mb = target_mb
    settings.target_size.min_dpi = 72
    settings.target_size.min_quality = 30
    settings.target_size.max_passes = 6

    telemetry_lines: list[str] = []
    res = compress_pdf(
        src,
        dst_hit,
        settings,
        telemetry_cb=lambda tel: telemetry_lines.append(tel.format_line()),
    )
    assert res.status == JobStatus.DONE
    assert len(res.pass_history) >= 1
    assert len(telemetry_lines) == len(res.pass_history)
    assert res.compressed_size <= int(target_mb * 1024 * 1024)

    # (b) Unreachably tiny target (0.002 MB = 2 KB) -> respects floor & warns clearly
    settings_tiny = settings.clone()
    settings_tiny.target_size.target_mb = 0.002
    settings_tiny.target_size.min_dpi = 96
    settings_tiny.target_size.min_quality = 50
    res_floor = compress_pdf(src, dst_floor, settings_tiny)
    assert res_floor.status == JobStatus.DONE
    assert dst_floor.exists() and dst_floor.stat().st_size > 0
    assert any("unreachable" in w.lower() for w in res_floor.warnings)


# ---------------------------------------------------------------------------
# 6. Size Breakdown Analyzer: shared object deduplication, encrypted & malformed
# ---------------------------------------------------------------------------

def test_size_breakdown_no_double_counting_and_error_resilience(tmp_path: Path) -> None:
    # (a) Shared image referenced on 5 pages must NOT be counted 5 times!
    shared_pdf = tmp_path / "shared_xobj.pdf"
    pdf = pikepdf.new()
    raw_img = os.urandom(120 * 1024)  # ~120 KB single shared image
    shared_stream = pdf.make_indirect(pikepdf.Stream(pdf, raw_img))
    shared_stream["/Type"] = pikepdf.Name("/XObject")
    shared_stream["/Subtype"] = pikepdf.Name("/Image")
    shared_stream["/Width"] = 200
    shared_stream["/Height"] = 200
    shared_stream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    shared_stream["/BitsPerComponent"] = 8
    for _ in range(5):
        p = pdf.add_blank_page(page_size=(595, 842))
        p.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/SharedIm": shared_stream})})
        p.Contents = pdf.make_stream(b"q 200 0 0 200 50 50 cm /SharedIm Do Q")
    pdf.save(str(shared_pdf), compress_streams=False)
    pdf.close()

    bd = analyze_size_breakdown(shared_pdf, classify_pages=False)
    assert not bd.error
    assert bd.page_count == 5
    # Images category should be close to 1x 120 KB, NEVER 5x 120 KB (~600 KB)
    assert bd.categories["Images"] < 200 * 1024
    # Total categorized must stay consistent with file_size (within small serialization overhead)
    assert bd.categorized_total <= bd.file_size * 1.15

    # (b) Encrypted PDF without password does not crash
    enc_pdf = tmp_path / "encrypted.pdf"
    with pikepdf.open(str(shared_pdf)) as p_in:
        p_in.save(
            str(enc_pdf),
            encryption=pikepdf.Encryption(user="secret123", owner="owner123"),
        )
    bd_enc = analyze_size_breakdown(enc_pdf, classify_pages=False)
    assert bd_enc.encrypted is True
    assert "Password" in bd_enc.error

    # With correct password it succeeds
    bd_ok = analyze_size_breakdown(enc_pdf, password="secret123", classify_pages=False)
    assert bd_ok.encrypted is False and not bd_ok.error and bd_ok.page_count == 5

    # (c) Malformed/corrupt file does not crash
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"NOT A VALID PDF FILE 12345")
    bd_bad = analyze_size_breakdown(bad_pdf, classify_pages=False)
    assert bd_bad.error != ""


# ---------------------------------------------------------------------------
# 7. Subprocess cancellation, temp cleanup, anti-inflation & PresetStore JSON
# ---------------------------------------------------------------------------

def test_cancellation_terminates_subprocess_and_leaves_no_orphan_temps(tmp_path: Path) -> None:
    token = CancellationToken()
    temp_file = tmp_path / "orphan_check.tmp"
    temp_file.write_text("temporary", encoding="utf-8")
    token.register_temp(temp_file)

    # Spawn a real sleeping child process and verify cancel() kills it promptly
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    token.register_process(proc)
    assert proc.poll() is None

    def _trigger_cancel() -> None:
        time.sleep(0.15)
        token.cancel()
        token.cleanup_temps()

    t = threading.Thread(target=_trigger_cancel)
    t.start()
    t.join(timeout=5.0)

    assert proc.wait(timeout=3.0) is not None
    assert not temp_file.exists()


def test_keep_original_if_compressed_is_larger_and_preset_store(tmp_path: Path) -> None:
    # Already ultra-tiny 1-page PDF where adding overhead shouldn't inflate output
    src = tmp_path / "tiny.pdf"
    dst = tmp_path / "tiny_out.pdf"
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.save(str(src), object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True)
    pdf.close()

    settings = get_builtin_preset("lossless").settings
    out_cfg = OutputSettings(keep_original_if_larger=True)
    res = compress_pdf(src, dst, settings, output_settings=out_cfg)
    assert res.status == JobStatus.DONE
    assert res.compressed_size <= res.original_size

    # Verify custom preset save / import / export round-trip including mono_codec
    store = PresetStore(config_dir=tmp_path / "cfg")
    custom = get_builtin_preset("acrobat-max")
    custom.id = "custom-ccitt-archival"
    custom.name = "Archival CCITT G4"
    custom.builtin = False
    custom.settings.mono.mono_codec = MonoCodec.CCITT
    store.upsert_custom_preset(custom)

    exported = tmp_path / "exported.json"
    store.export_preset(custom, exported)
    imported = store.import_preset(exported)
    assert imported.settings.mono.mono_codec == MonoCodec.CCITT
    assert any(p.name == "Archival CCITT G4" for p in store.list_presets())


def test_preset_store_portable_vs_appdata_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    appdata = tmp_path / "RoamingAppData"
    appdata.mkdir()
    monkeypatch.setenv("APPDATA", str(appdata))

    # 1. Source (non-frozen) run -> %APPDATA%/PDFCompressor
    monkeypatch.delattr("sys.frozen", raising=False)
    monkeypatch.delattr("sys._MEIPASS", raising=False)
    assert resolve_default_config_dir() == appdata / "PDFCompressor"

    # 2. Portable (--onedir, PyInstaller 6 _internal layout) -> alongside PDFCompressor.exe
    portable_dir = tmp_path / "PortableApp"
    (portable_dir / "_internal").mkdir(parents=True)
    fake_exe = portable_dir / "PDFCompressor.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(fake_exe))
    monkeypatch.setattr("sys._MEIPASS", str(portable_dir / "_internal"), raising=False)
    store = PresetStore()
    assert store.config_dir == portable_dir.resolve()
    assert store.prefs_file == portable_dir.resolve() / "preferences.json"
    assert store.presets_file == portable_dir.resolve() / "custom_presets.json"
    store.save_preferences({"dark_theme": False})
    assert (portable_dir / "preferences.json").is_file()

    # 3. Standalone (--onefile) unpacked to _MEI* temp dir -> %APPDATA%/PDFCompressor
    #    (even if the .exe itself sits inside the same parent Temp directory)
    onefile_dir = tmp_path / "TempFolder"
    mei_dir = onefile_dir / "_MEI987654"
    mei_dir.mkdir(parents=True)
    onefile_exe = onefile_dir / "PDFCompressor-v1.0.0-win64.exe"
    onefile_exe.write_bytes(b"")
    monkeypatch.setattr("sys.executable", str(onefile_exe))
    monkeypatch.setattr("sys._MEIPASS", str(mei_dir), raising=False)
    assert resolve_default_config_dir() == appdata / "PDFCompressor"

    # 4. Standalone (--onefile) with explicit portable.txt marker -> alongside the .exe
    (onefile_dir / "portable.txt").write_text("", encoding="utf-8")
    assert resolve_default_config_dir() == onefile_dir.resolve()

    # 5. Unwritable portable directory -> gracefully falls back to %APPDATA%/PDFCompressor
    monkeypatch.setattr("sys.executable", str(fake_exe))
    monkeypatch.setattr("sys._MEIPASS", str(portable_dir / "_internal"), raising=False)
    monkeypatch.setattr("pdf_compressor.core.models._is_writable_dir", lambda _p: False)
    assert resolve_default_config_dir() == appdata / "PDFCompressor"


# ---------------------------------------------------------------------------
# 8. Sampled-Page Output Size Estimator
# ---------------------------------------------------------------------------

def test_estimator_exact_dry_run_on_small_pdf(tmp_path: Path) -> None:
    src = tmp_path / "small_2p.pdf"
    dst = tmp_path / "small_2p_out.pdf"
    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(600, 800), ocr_text="Page 1 text")
    _insert_scanned_page_with_ocr(doc, _make_color_photo_image(600, 800), ocr_text="Page 2 photo")
    doc.save(str(src), deflate=False)
    doc.close()

    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.mono_codec = MonoCodec.CCITT
    settings.structure.linearize = False

    est = estimate_output_size(src, settings, max_sample_pages=5)
    assert est.error == ""
    assert est.exact is True
    assert est.page_count == 2
    assert est.sampled_pages == [0, 1]
    assert est.low_bytes == est.estimated_bytes == est.high_bytes
    assert est.estimated_bytes < est.original_size

    res = compress_pdf(src, dst, settings)
    assert res.status == JobStatus.DONE
    # Exact dry-run on <= max_sample_pages should match real output within tiny tolerance
    assert abs(est.estimated_bytes - res.compressed_size) <= max(512, int(res.compressed_size * 0.02))


def test_estimator_stratified_sampling_mixed_pdf_and_pieceinfo(tmp_path: Path) -> None:
    src = tmp_path / "mixed_10p.pdf"
    dst = tmp_path / "mixed_10p_out.pdf"
    doc = fitz.open()
    # 6 distinct scanned text pages + 2 distinct color photo pages + 2 born-digital vector pages
    for i in range(6):
        _insert_scanned_page_with_ocr(
            doc,
            _make_text_scan_image(600, 800, dense_lines=16 + i * 2),
            ocr_text=f"Scanned page {i + 1}",
        )
    for i in range(2):
        photo_img = _make_color_photo_image(600, 800)
        draw = ImageDraw.Draw(photo_img)
        draw.rectangle([40 + i * 80, 40, 220 + i * 80, 220], fill=(30 + i * 100, 180, 60))
        _insert_scanned_page_with_ocr(
            doc,
            photo_img,
            ocr_text=f"Photo page {i + 1}",
        )
    for i in range(2):
        p = doc.new_page(width=595, height=842)
        p.insert_text((72, 100), f"Born-digital vector page {i + 1}", fontsize=16)
    doc.save(str(src), deflate=False)
    doc.close()

    # Inject substantial /PieceInfo bloat (should be predicted as stripped -> 0 bytes)
    with pikepdf.open(str(src), allow_overwriting_input=True) as pdf:
        pdf.Root["/PieceInfo"] = pikepdf.Dictionary(
            Photoshop=pikepdf.Dictionary(Private=pdf.make_indirect(pikepdf.Stream(pdf, b"X" * 200_000)))
        )
        pdf.save(str(src))

    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.mono_codec = MonoCodec.CCITT
    settings.structure.linearize = False

    est = estimate_output_size(src, settings, max_sample_pages=4)
    assert est.error == ""
    assert est.exact is False
    assert est.page_count == 10
    assert 3 <= len(est.sampled_pages) <= 4
    assert est.low_bytes < est.estimated_bytes < est.high_bytes
    assert est.category_estimates.get("Private App Data (/PieceInfo)", 0) == 0
    assert len(est.stratum_summary) >= 2
    assert sum(est.stratum_summary.values()) == 10

    res = compress_pdf(src, dst, settings)
    assert res.status == JobStatus.DONE
    # Projection should be close to actual compressed output (not off by large factor)
    rel_err = abs(est.estimated_bytes - res.compressed_size) / max(1, res.compressed_size)
    assert rel_err < 0.35, f"Estimate {est.estimated_bytes} vs actual {res.compressed_size} (rel_err={rel_err:.2%})"


def test_estimator_shared_objects_not_multiplied_and_error_handling(tmp_path: Path) -> None:
    # Build a 10-page PDF that shares ONE large image XObject across all 10 pages
    src = tmp_path / "shared_10p.pdf"
    dst = tmp_path / "shared_10p_out.pdf"
    shared_img = _make_color_photo_image(700, 900)
    buf = io.BytesIO()
    shared_img.save(buf, format="JPEG", quality=92)
    jpeg_bytes = buf.getvalue()

    pdf = pikepdf.new()
    shared_xobj = pdf.make_indirect(
        pikepdf.Stream(
            pdf,
            jpeg_bytes,
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Image,
            Width=700,
            Height=900,
            ColorSpace=pikepdf.Name.DeviceRGB,
            BitsPerComponent=8,
            Filter=pikepdf.Name.DCTDecode,
        )
    )
    for _ in range(10):
        page = pdf.add_blank_page(page_size=(595, 842))
        page.obj["/Resources"] = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=shared_xobj))
        page.obj["/Contents"] = pdf.make_indirect(pikepdf.Stream(pdf, b"q 595 0 0 842 0 0 cm /Im0 Do Q"))
    pdf.save(str(src))
    pdf.close()

    settings = get_builtin_preset("lossless").settings
    settings.structure.linearize = False
    est = estimate_output_size(src, settings, max_sample_pages=4)
    assert est.error == ""
    assert est.exact is False
    # Because the image is shared, estimated output must stay near original (NOT 10x original!)
    assert est.estimated_bytes < est.original_size * 1.6

    # Encrypted PDF without password returns clean error
    enc = tmp_path / "enc_est.pdf"
    with pikepdf.open(str(src)) as p_in:
        p_in.save(str(enc), encryption=pikepdf.Encryption(user="pw123", owner="own123"))
    est_enc = estimate_output_size(enc, settings)
    assert "Password" in est_enc.error

    # Pre-cancelled token raises CancelledError cleanly
    tok = CancellationToken()
    tok.cancel()
    from pdf_compressor.core.tools import CancelledError

    with pytest.raises(CancelledError):
        estimate_output_size(src, settings, token=tok)


def test_estimator_and_breakdown_ignore_cross_page_link_annotations(tmp_path: Path) -> None:
    """Internal /Link annotations (/Dest or /A /GoTo) pointing to other pages must NOT
    cause target pages' images to be misattributed to Annotations/Forms or shared_by_cat.
    """
    src = tmp_path / "linked_book_8p.pdf"
    dst = tmp_path / "linked_book_8p_out.pdf"
    doc = fitz.open()
    for i in range(8):
        _insert_scanned_page_with_ocr(
            doc,
            _make_text_scan_image(600, 800, dense_lines=16 + i),
            ocr_text=f"Book page {i + 1}",
        )
    # TOC on page 0 links forward to pages 1..6; Index on page 7 links back to pages 1..6
    for target in range(1, 7):
        doc[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(50, 50 + target * 25, 250, 70 + target * 25), "page": target})
        doc[7].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(50, 50 + target * 25, 250, 70 + target * 25), "page": target})
    doc.save(str(src), deflate=False)
    doc.close()

    # 1. Size breakdown must attribute scanned pages to Images, NOT Annotations/Forms
    bd = analyze_size_breakdown(src, classify_pages=False)
    assert bd.categories["Images"] > bd.file_size * 0.70
    assert bd.categories["Annotations/Forms"] < 32 * 1024

    # 2. Estimator must stay close to actual Acrobat-Max compressed size
    settings = get_builtin_preset("acrobat-max").settings
    settings.mono.mono_codec = MonoCodec.CCITT
    settings.structure.linearize = False

    est = estimate_output_size(src, settings, max_sample_pages=4)
    assert est.error == ""
    assert est.category_estimates.get("Annotations/Forms", 0) < 32 * 1024

    res = compress_pdf(src, dst, settings)
    assert res.status == JobStatus.DONE
    rel_err = abs(est.estimated_bytes - res.compressed_size) / max(1, res.compressed_size)
    assert rel_err < 0.35, f"Estimate {est.estimated_bytes} vs actual {res.compressed_size} (rel_err={rel_err:.2%})"


# ---------------------------------------------------------------------------
# 9. Phase 1-5 Maximum Compression Suite Tests
# ---------------------------------------------------------------------------

def _find_any_system_ttf() -> Path | None:
    candidates = [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/calibri.ttf"),
        Path("C:/Windows/Fonts/tahoma.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def test_phase1_vector_embedded_images_font_subsetting_and_ocr_font_zeroing(tmp_path: Path) -> None:
    # (a) Born-digital vector page with oversized embedded photo in Acrobat-Max must optimize the photo
    src_vec = tmp_path / "vec_with_photo.pdf"
    dst_vec = tmp_path / "vec_with_photo_out.pdf"
    doc = fitz.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((72, 80), "Vector Title Preserved", fontsize=18)
    p.draw_rect(fitz.Rect(60, 60, 535, 110), color=(0.1, 0.2, 0.6), width=1.5)
    # Place 1000x800 photo into small 200x160 pt box (~360 DPI -> above 180 DPI threshold)
    big_photo = _make_color_photo_image(1000, 800)
    buf = io.BytesIO()
    big_photo.save(buf, format="PNG", compress_level=1)
    p.insert_image(fitz.Rect(72, 150, 272, 310), stream=buf.getvalue())
    doc.save(str(src_vec), deflate=False)
    doc.close()

    settings = get_builtin_preset("acrobat-max").settings
    res = compress_acrobat_max(src_vec, dst_vec, settings)
    assert res.status == JobStatus.DONE
    assert res.page_classifications[0].kind == PageKind.BORN_DIGITAL
    assert res.compressed_size < res.original_size * 0.35

    with pikepdf.open(str(dst_vec)) as pdf:
        im = next(iter(pdf.pages[0].obj["/Resources"]["/XObject"].values()))
        # Downsampled from 1000 px to ~417 px (150 DPI over 200 pt)
        assert int(im.stream_dict["/Width"]) < 600
    with fitz.open(str(dst_vec)) as out_doc:
        assert "Vector Title Preserved" in out_doc[0].get_text("text")

    # (b) Native font subsetting & zero-byte 3-Tr invisible OCR font stripping
    ttf = _find_any_system_ttf()
    if ttf is not None:
        src_ocr = tmp_path / "ocr_heavy_font.pdf"
        dst_ocr = tmp_path / "ocr_zeroed_font.pdf"
        doc2 = fitz.open()
        pg = doc2.new_page(width=595, height=842)
        buf_scan = io.BytesIO()
        _make_text_scan_image(600, 800).save(buf_scan, format="PNG", compress_level=1)
        pg.insert_image(fitz.Rect(0, 0, 595, 842), stream=buf_scan.getvalue())
        pg.insert_text(
            (72, 140),
            "Searchable Invisible OCR Layer 12345",
            fontsize=12,
            fontfile=str(ttf),
            fontname="F_OCR_TTF",
            render_mode=3,
        )
        # Save without subsetting first so full TTF is embedded
        doc2.save(str(src_ocr))
        doc2.close()
        assert src_ocr.stat().st_size > 200_000

        s_ocr = get_builtin_preset("acrobat-max").settings
        s_ocr.mono.mono_codec = MonoCodec.CCITT
        s_ocr.structure.subset_fonts = False  # isolate 3-Tr font zeroing directly
        s_ocr.structure.optimize_ocr_fonts = True
        res_ocr = compress_acrobat_max(src_ocr, dst_ocr, s_ocr)
        assert res_ocr.status == JobStatus.DONE
        assert res_ocr.compressed_size < 45_000

        with fitz.open(str(dst_ocr)) as check_ocr:
            extracted_txt = check_ocr[0].get_text("text").replace("\xa0", " ")
            assert "Searchable Invisible OCR Layer 12345" in extracted_txt
            assert len(check_ocr[0].get_text("words")) >= 5


def test_phase2_indexed_flate_lossless_jpeg_smask_and_offpage_crop(tmp_path: Path) -> None:
    # (a) UI Screenshot / flat-color chart -> AUTO selects /Indexed Flate with /Predictor 15
    ui_pdf = tmp_path / "ui_screenshot.pdf"
    ui_out = tmp_path / "ui_screenshot_out.pdf"
    ui_img = Image.new("RGB", (600, 450), (245, 247, 250))
    dr = ImageDraw.Draw(ui_img)
    dr.rectangle([30, 30, 570, 110], fill=(30, 64, 175))
    dr.rectangle([30, 140, 280, 410], fill=(22, 163, 74))
    dr.rectangle([310, 140, 570, 410], fill=(234, 179, 8))

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(600, 450))
    im_obj = pdf.make_indirect(pikepdf.Stream(pdf, ui_img.tobytes()))
    im_obj["/Type"] = pikepdf.Name("/XObject")
    im_obj["/Subtype"] = pikepdf.Name("/Image")
    im_obj["/Width"] = 600
    im_obj["/Height"] = 450
    im_obj["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    im_obj["/BitsPerComponent"] = 8
    page.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/ImUI": im_obj})})
    page.Contents = pdf.make_stream(b"q 600 0 0 450 0 0 cm /ImUI Do Q")
    pdf.save(str(ui_pdf), compress_streams=False)
    pdf.close()

    s_auto = get_builtin_preset("ebook").settings
    s_auto.engine = EngineKind.PYTHON
    s_auto.images.enable_downsample = False
    s_auto.images.codec = ImageCodec.AUTO
    res_ui = compress_pdf(ui_pdf, ui_out, s_auto)
    assert res_ui.status == JobStatus.DONE
    assert res_ui.compressed_size < 12_000
    with pikepdf.open(str(ui_out)) as p_check:
        out_im = p_check.pages[0].obj["/Resources"]["/XObject"]["/ImUI"]
        assert str(out_im.stream_dict["/Filter"]) == "/FlateDecode"
        cs = out_im.stream_dict["/ColorSpace"]
        assert isinstance(cs, pikepdf.Array) and str(cs[0]) == "/Indexed"
        assert int(out_im.stream_dict["/DecodeParms"]["/Predictor"]) == 15

    # (b) Lossless JPEG EXIF / APPn bloat stripping preserves 100% bit-exact pixels
    jpeg_buf = io.BytesIO()
    _make_color_photo_image(320, 240).save(jpeg_buf, format="JPEG", quality=88)
    clean_jpeg = jpeg_buf.getvalue()
    # Inject 60 KB fake APP1 (EXIF) + COM marker right after SOI (FF D8)
    app1_payload = b"Exif\x00\x00" + (b"M" * 40_000)
    app1_seg = b"\xff\xe1" + (len(app1_payload) + 2).to_bytes(2, "big") + app1_payload
    com_payload = b"C" * 20_000
    com_seg = b"\xff\xfe" + (len(com_payload) + 2).to_bytes(2, "big") + com_payload
    bloated_jpeg = clean_jpeg[:2] + app1_seg + com_seg + clean_jpeg[2:]

    jpg_pdf = tmp_path / "bloated_jpeg.pdf"
    jpg_out = tmp_path / "stripped_jpeg.pdf"
    p_jpg = pikepdf.new()
    pg_j = p_jpg.add_blank_page(page_size=(320, 240))
    j_stream = p_jpg.make_indirect(pikepdf.Stream(p_jpg, b""))
    j_stream.write(bloated_jpeg, filter=pikepdf.Name("/DCTDecode"))
    j_stream["/Type"] = pikepdf.Name("/XObject")
    j_stream["/Subtype"] = pikepdf.Name("/Image")
    j_stream["/Width"] = 320
    j_stream["/Height"] = 240
    j_stream["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    j_stream["/BitsPerComponent"] = 8
    pg_j.Resources = pikepdf.Dictionary({"/XObject": pikepdf.Dictionary({"/ImJ": j_stream})})
    pg_j.Contents = p_jpg.make_stream(b"q 320 0 0 240 0 0 cm /ImJ Do Q")
    p_jpg.save(str(jpg_pdf))
    p_jpg.close()

    s_ll = get_builtin_preset("lossless").settings
    s_ll.structure.linearize = False
    res_ll = compress_pdf(jpg_pdf, jpg_out, s_ll)
    assert res_ll.status == JobStatus.DONE
    assert (res_ll.original_size - res_ll.compressed_size) >= 55_000

    with pikepdf.open(str(jpg_out)) as p_after:
        after_raw = p_after.pages[0].obj["/Resources"]["/XObject"]["/ImJ"].read_raw_bytes()
    arr_orig = np.asarray(Image.open(io.BytesIO(bloated_jpeg)))
    arr_after = np.asarray(Image.open(io.BytesIO(after_raw)))
    assert np.array_equal(arr_orig, arr_after)

    # (c) Opaque /SMask deletion + Near-grayscale RGB auto-demotion + Off-page image cropping
    sm_pdf = tmp_path / "smask_offpage.pdf"
    sm_out = tmp_path / "smask_offpage_out.pdf"
    gray_vals = np.linspace(40, 220, 400 * 400, dtype=np.uint8).reshape(400, 400)
    neutral_rgb = np.stack([gray_vals, gray_vals, gray_vals], axis=-1)

    p_sm = pikepdf.new()
    pg_s = p_sm.add_blank_page(page_size=(200, 400))
    opaque_mask = p_sm.make_indirect(pikepdf.Stream(p_sm, bytes([255]) * (400 * 400)))
    opaque_mask["/Type"] = pikepdf.Name("/XObject")
    opaque_mask["/Subtype"] = pikepdf.Name("/Image")
    opaque_mask["/Width"] = 400
    opaque_mask["/Height"] = 400
    opaque_mask["/ColorSpace"] = pikepdf.Name("/DeviceGray")
    opaque_mask["/BitsPerComponent"] = 8

    im_neutral = p_sm.make_indirect(pikepdf.Stream(p_sm, neutral_rgb.tobytes()))
    im_neutral["/Type"] = pikepdf.Name("/XObject")
    im_neutral["/Subtype"] = pikepdf.Name("/Image")
    im_neutral["/Width"] = 400
    im_neutral["/Height"] = 400
    im_neutral["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    im_neutral["/BitsPerComponent"] = 8
    im_neutral["/SMask"] = opaque_mask

    # Separate off-page image: 400pt wide placed at x=-300pt on a 200pt wide page (only 25% visible!)
    im_off = p_sm.make_indirect(pikepdf.Stream(p_sm, _make_color_photo_image(400, 400).tobytes()))
    im_off["/Type"] = pikepdf.Name("/XObject")
    im_off["/Subtype"] = pikepdf.Name("/Image")
    im_off["/Width"] = 400
    im_off["/Height"] = 400
    im_off["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
    im_off["/BitsPerComponent"] = 8

    pg_s.Resources = pikepdf.Dictionary(
        {"/XObject": pikepdf.Dictionary({"/ImN": im_neutral, "/ImOff": im_off})}
    )
    pg_s.Contents = p_sm.make_stream(
        b"q 200 0 0 200 0 200 cm /ImN Do Q\nq 400 0 0 200 -300 0 cm /ImOff Do Q"
    )
    p_sm.save(str(sm_pdf), compress_streams=False)
    p_sm.close()

    assert CompressionSettings().images.auto_grayscale_neutral is False
    assert CompressionSettings().structure.optimize_ocr_fonts is False
    for preset in build_builtin_presets():
        assert preset.settings.images.auto_grayscale_neutral is False, preset.id
        assert preset.settings.structure.optimize_ocr_fonts is False, preset.id

    s_py_default = get_builtin_preset("ebook").settings
    s_py_default.engine = EngineKind.PYTHON
    s_py_default.images.color_conversion = ColorConversion.ORIGINAL
    sm_out_default = tmp_path / "smask_offpage_default_out.pdf"
    res_sm_def = compress_pdf(sm_pdf, sm_out_default, s_py_default)
    assert res_sm_def.status == JobStatus.DONE
    with pikepdf.open(str(sm_out_default)) as p_chk_def:
        xo_def = p_chk_def.pages[0].obj["/Resources"]["/XObject"]
        assert str(xo_def["/ImN"].stream_dict["/ColorSpace"]) != "/DeviceGray"

    s_py = get_builtin_preset("ebook").settings
    s_py.engine = EngineKind.PYTHON
    s_py.images.color_conversion = ColorConversion.ORIGINAL
    s_py.images.auto_grayscale_neutral = True
    res_sm = compress_pdf(sm_pdf, sm_out, s_py)
    assert res_sm.status == JobStatus.DONE
    with pikepdf.open(str(sm_out)) as p_chk:
        xo = p_chk.pages[0].obj["/Resources"]["/XObject"]
        assert "/SMask" not in xo["/ImN"].stream_dict
        assert str(xo["/ImN"].stream_dict["/ColorSpace"]) == "/DeviceGray"
        assert int(xo["/ImOff"].stream_dict["/Width"]) < 140


def test_phase3_compound_mixed_scan_mrc_2layer_3layer_and_navigation_preservation(tmp_path: Path) -> None:
    # Build a 2-page book scan:
    # Page 0: Pure scanned text
    # Page 1: Mixed compound scan (top half dense black text + red stamp + bottom-right color photo)
    # Plus roman/arabic PageLabels and a clickable GoTo /Link annotation from Page 0 -> Page 1!
    src = tmp_path / "compound_book.pdf"
    dst_mrc = tmp_path / "compound_book_mrc.pdf"
    dst_off = tmp_path / "compound_book_photo_off.pdf"

    mixed_img = _make_text_scan_image(900, 1200, dense_lines=22)
    # Paste vibrant color photo in bottom-right quadrant [420:840, 680:1120]
    sub_photo = _make_color_photo_image(420, 440)
    mixed_img.paste(sub_photo, (420, 680))
    # Add bright red editorial stamp strokes on white margin [80:320, 760:830]
    dr = ImageDraw.Draw(mixed_img)
    dr.rectangle([80, 760, 320, 830], outline=(225, 20, 30), width=6)
    dr.rectangle([100, 785, 300, 805], fill=(225, 20, 30))

    doc = fitz.open()
    _insert_scanned_page_with_ocr(doc, _make_text_scan_image(900, 1200), ocr_text="Table of Contents Link")
    _insert_scanned_page_with_ocr(doc, mixed_img, ocr_text="Illustrated Chapter Figure 1")
    # Insert clickable internal GoTo link on Page 0 jumping to Page 1
    doc[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(70, 100, 260, 140), "page": 1})
    doc.set_page_labels(
        [
            {"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
            {"startpage": 1, "prefix": "", "style": "D", "firstpagenum": 1},
        ]
    )
    doc.save(str(src))
    doc.close()

    cls_list = classify_document(src)
    assert cls_list[0].kind == PageKind.SCANNED_TEXT
    assert cls_list[1].kind == PageKind.MIXED_SCAN

    fake_jbig2 = _create_fake_jbig2_script(tmp_path, write_sym=True, fragment_size=96)

    # Run with Hybrid 3-Layer MRC + CCITT (so we can also render & verify real pixel fidelity in PyMuPDF!)
    s_mrc = get_builtin_preset("acrobat-max").settings
    s_mrc.mono.mono_codec = MonoCodec.CCITT
    s_mrc.mono.mixed_mode = MixedPageMode.MRC
    res_mrc = compress_acrobat_max(src, dst_mrc, s_mrc)
    assert res_mrc.status == JobStatus.DONE
    assert res_mrc.page_classifications[1].resolved_mixed_mode == "mrc"

    # Compare against legacy whole-page photo mode (MixedPageMode.OFF)
    s_off = s_mrc.clone()
    s_off.mono.mixed_mode = MixedPageMode.OFF
    res_off = compress_acrobat_max(src, dst_off, s_off)
    assert res_mrc.compressed_size < res_off.compressed_size

    # Verify visual colors (white paper, red stamp, vibrant photo), OCR, PageLabels, and clickable GoTo link!
    with fitz.open(str(dst_mrc)) as out_doc:
        assert out_doc[0].get_label() == "i"
        assert out_doc[1].get_label() == "1"
        links = out_doc[0].get_links()
        assert len(links) == 1 and links[0]["page"] == 1
        assert "Illustrated Chapter Figure 1" in out_doc[1].get_text("text")

        pix = out_doc[1].get_pixmap(dpi=96, colorspace=fitz.csRGB, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        ph, pw = arr.shape[:2]
        # Top-left margin is clean white
        assert float(np.mean(arr[10:25, 10:25])) > 230.0
        # Red stamp bar center [x ~ 200/900, y ~ 795/1200] retains strong red color (R >> G, B)
        sy, sx = int(ph * (795 / 1200)), int(pw * (200 / 900))
        r_v, g_v, b_v = int(arr[sy, sx, 0]), int(arr[sy, sx, 1]), int(arr[sy, sx, 2])
        assert r_v > 150 and r_v > g_v + 60 and r_v > b_v + 60

    # Also verify MRC 1-bit mask shares the exact same JBIG2Globals dictionary with Page 0 pure text scan!
    dst_jb = tmp_path / "compound_book_jbig2.pdf"
    s_jb = get_builtin_preset("acrobat-max").settings
    s_jb.mono.mono_codec = MonoCodec.JBIG2
    s_jb.mono.jbig2_mode = JBIG2Mode.LOSSY_GLOBALS
    s_jb.mono.mixed_mode = MixedPageMode.MRC
    res_jb = compress_acrobat_max(src, dst_jb, s_jb, tool_paths=ToolPaths(jbig2enc_path=str(fake_jbig2)))
    assert res_jb.status == JobStatus.DONE
    with pikepdf.open(str(dst_jb)) as pdf_jb:
        im_p0 = next(iter(pdf_jb.pages[0].obj["/Resources"]["/XObject"].values()))
        g0 = im_p0.stream_dict["/DecodeParms"]["/JBIG2Globals"]
        # Find the 1-bit JBIG2 ImageMask on Page 1 (either direct XObject or /Mask on /ImMrcFg)
        p1_xobjs = pdf_jb.pages[1].obj["/Resources"]["/XObject"]
        jb_masks = []
        for _, xo in p1_xobjs.items():
            if isinstance(xo, pikepdf.Stream):
                if str(xo.stream_dict.get("/Filter", "")) == "/JBIG2Decode":
                    jb_masks.append(xo)
                elif "/Mask" in xo.stream_dict and isinstance(xo.stream_dict["/Mask"], pikepdf.Stream):
                    jb_masks.append(xo.stream_dict["/Mask"])
        assert len(jb_masks) == 1
        assert jb_masks[0].stream_dict["/ImageMask"] == True  # noqa: E712
        g1 = jb_masks[0].stream_dict["/DecodeParms"]["/JBIG2Globals"]
        assert g0.objgen == g1.objgen


def test_phase4_scan_hygiene_margins_smoothing_deskew_and_jbig2_refinement(tmp_path: Path) -> None:
    from pdf_compressor.core.binarize import (
        clean_scan_margins,
        estimate_and_deskew,
        smooth_binary_strokes,
    )
    from pdf_compressor.core.engine_acrobat_max import encode_jbig2_chunk

    # (a) Margin border bar & punch-hole cleanup
    scan = np.asarray(_make_text_scan_image(600, 800)).copy()
    scan[:6, :, :] = 10  # dark top scanner bar
    scan[:, :5, :] = 10  # dark left scanner bar
    scan[380:410, 10:22, :] = 15  # outer left binder punch hole (separated from x>=70 text by white gutter)
    cleaned, count = clean_scan_margins(scan)
    assert count > 4000
    assert float(np.mean(cleaned[:6, :])) > 220.0
    assert float(np.mean(cleaned[380:410, 10:22])) > 220.0

    # (b) kFill 1-px spur/pinhole smoothing reduces CCITT G4 bytes without erasing strokes
    bin_base = binarize_image(_make_text_scan_image(600, 800), auto_despeckle=False).binary
    # Add artificial 1-px spurs above horizontal bars
    noisy = bin_base.copy()
    for y in range(70, 700, 29):
        for x in range(80, 500, 18):
            if noisy[y, x] == 0 and y > 2 and np.all(noisy[y - 2 : y, x - 1 : x + 2] == 255):
                noisy[y - 1, x] = 0
    smoothed, n_changed = smooth_binary_strokes(noisy)
    assert n_changed > 0
    g4_noisy, _ = encode_ccitt_g4_stream(noisy)
    g4_smooth, _ = encode_ccitt_g4_stream(smoothed)
    assert len(g4_smooth) <= len(g4_noisy)

    # (c) Projection-profile deskew detects and straightens tilted scan
    straight = _make_text_scan_image(700, 900, dense_lines=20)
    tilted = straight.rotate(-2.5, resample=Image.Resampling.BICUBIC, fillcolor=(248, 248, 246))
    _, est_angle = estimate_and_deskew(tilted)
    assert 1.7 <= est_angle <= 3.3

    # (d) jbig2enc lossless refinement (-s -r) flag passed when supports_refinement=True
    rec_args_file = tmp_path / "jb_args.txt"
    py_rec = tmp_path / "jb_rec.py"
    py_rec.write_text(
        f"""import sys
from pathlib import Path
args = sys.argv[1:]
Path({str(rec_args_file)!r}).write_text(" ".join(args), encoding="utf-8")
base = args[args.index("-b") + 1]
inputs = [a for a in args if not a.startswith("-") and a != base]
if "-s" in args:
    Path(base + ".sym").write_bytes(b"SYM")
for i, _ in enumerate(inputs):
    Path(f"{{base}}.{{i:04d}}").write_bytes(b"FRAG")
""",
        encoding="utf-8",
    )
    if os.name == "nt":
        exe = tmp_path / "jb_rec.bat"
        exe.write_text(f'@"{sys.executable}" "{py_rec}" %*\r\n', encoding="utf-8")
    else:
        exe = tmp_path / "jb_rec.sh"
        exe.write_text(f'#!/bin/sh\n"{sys.executable}" "{py_rec}" "$@"\n', encoding="utf-8")
        exe.chmod(0o755)

    streams, globs = encode_jbig2_chunk(
        [bin_base, bin_base],
        str(exe),
        mode=JBIG2Mode.LOSSLESS,
        supports_refinement=True,
    )
    assert len(streams) == 2 and globs == b"SYM"
    recorded = rec_args_file.read_text(encoding="utf-8")
    assert "-s" in recorded and "-r" in recorded


def test_phase5_struct_tree_hidden_ocg_vector_precision_and_legacy_json(tmp_path: Path) -> None:
    src = tmp_path / "bloated_structure.pdf"
    dst = tmp_path / "clean_structure.pdf"

    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))

    # 1.Hidden OFF Optional Content Group + 1,000 excessive-precision vector line segments
    ocg_off = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name="HiddenDraftLayer"))
    ocg_on = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name="VisibleMainLayer"))
    pdf.Root["/OCProperties"] = pikepdf.Dictionary(
        OCGs=pikepdf.Array([ocg_off, ocg_on]),
        D=pikepdf.Dictionary(ON=pikepdf.Array([ocg_on]), OFF=pikepdf.Array([ocg_off])),
    )
    unused_xobj = pdf.make_indirect(pikepdf.Stream(pdf, b"U" * 40_000))
    unused_xobj["/Type"] = pikepdf.Name.XObject
    unused_xobj["/Subtype"] = pikepdf.Name.Image
    unused_xobj["/Width"] = 100
    unused_xobj["/Height"] = 100
    unused_xobj["/ColorSpace"] = pikepdf.Name.DeviceGray
    unused_xobj["/BitsPerComponent"] = 8

    page.Resources = pikepdf.Dictionary(
        Properties=pikepdf.Dictionary(MC_OFF=ocg_off, MC_ON=ocg_on),
        XObject=pikepdf.Dictionary(UnusedIm=unused_xobj),
    )

    lines = ["/OC /MC_OFF BDC", "0 0 0 rg 10 10 500 500 re f", "EMC", "/OC /MC_ON BDC", "50.123456 50.654321 m"]
    for i in range(600):
        x = 50.123456 + (i % 40) * 10.987654
        y = 60.234567 + (i // 40) * 12.876543
        lines.append(f"{x:.6f} {y:.6f} l")
    lines.extend(["S", "EMC"])
    page.Contents = pdf.make_stream("\n".join(lines).encode("ascii"))

    # 2. Bloated /StructTreeRoot accessibility tree
    elems = pikepdf.Array()
    for i in range(150):
        elems.append(
            pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.StructElem,
                    S=pikepdf.Name.P,
                    T=f"Paragraph tag payload padding string {i:04d} " + ("T" * 300),
                )
            )
        )
    pdf.Root["/StructTreeRoot"] = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot, K=elems)
    )
    pdf.Root["/MarkInfo"] = pikepdf.Dictionary(Marked=True)
    pdf.save(str(src), compress_streams=False)
    pdf.close()

    bd = analyze_size_breakdown(src, classify_pages=False)
    assert bd.struct_tree_bytes > 40_000
    assert "StructTreeRoot" in bd.recommendation

    s = get_builtin_preset("max-standard").settings
    s.engine = EngineKind.PYTHON
    res = compress_pdf(src, dst, s)
    assert res.status == JobStatus.DONE
    assert res.compressed_size < res.original_size * 0.25

    with pikepdf.open(str(dst)) as out_pdf:
        assert "/StructTreeRoot" not in out_pdf.Root
        p_res = out_pdf.pages[0].obj["/Resources"]
        assert "/UnusedIm" not in p_res.get("/XObject", {})
        raw_content = out_pdf.pages[0].obj["/Contents"].read_bytes().decode("ascii")
        assert "/MC_OFF" not in raw_content
        assert "50.123456" not in raw_content
        assert "50.12" in raw_content

    # Backward-compatible v1.0 JSON preset deserialization (missing Phase 1-5 keys + extra unknown key)
    legacy_dict = {
        "engine": "acrobat_max",
        "preset_id": "legacy-v1",
        "images": {"color_dpi": 140, "codec": "jpeg", "obsolete_v0_flag": True},
        "mono": {"text_dpi": 300, "mono_codec": "ccitt"},
        "structure": {"subset_fonts": True},
        "cleanup": {"strip_piece_info": True},
    }
    loaded = CompressionSettings.from_dict(legacy_dict)
    assert loaded.images.color_dpi == 140
    assert loaded.mono.mixed_mode == MixedPageMode.AUTO
    assert loaded.structure.optimize_ocr_fonts is False


def test_batch_runner_respects_per_file_settings_override(tmp_path: Path) -> None:
    from pdf_compressor.core.models import JobItem, OutputMode
    from pdf_compressor.core.worker import BatchRunner

    img = _make_color_photo_image(1400, 1800)
    pdf_global = tmp_path / "use_global.pdf"
    pdf_override = tmp_path / "use_override.pdf"
    for p in (pdf_global, pdf_override):
        doc = fitz.open()
        _insert_scanned_page_with_ocr(doc, img, ocr_text="Per-File Override Test")
        doc.save(str(p), deflate=False)
        doc.close()

    base_settings = get_builtin_preset("web").settings
    base_settings.engine = EngineKind.PYTHON

    lossless_override = get_builtin_preset("lossless").settings
    lossless_override.engine = EngineKind.PYTHON

    job_a = JobItem(input_path=str(pdf_global), original_size=pdf_global.stat().st_size, page_count=1)
    job_b = JobItem(
        input_path=str(pdf_override),
        original_size=pdf_override.stat().st_size,
        page_count=1,
        settings_override=lossless_override,
        override_label="Lossless Optimize",
    )

    out_dir = tmp_path / "out"
    out_cfg = OutputSettings(
        mode=OutputMode.CUSTOM_DIR,
        output_dir=str(out_dir),
        keep_original_if_larger=False,
    )

    results: dict[str, object] = {}
    done_ev = threading.Event()
    runner = BatchRunner(max_workers=2)
    runner.run_batch(
        jobs=[job_a, job_b],
        settings=base_settings,
        output_settings=out_cfg,
        tool_paths=ToolPaths(),
        max_workers=2,
        on_finished=lambda jid, res: results.__setitem__(jid, res),
        on_batch_done=done_ev.set,
    )
    assert done_ev.wait(timeout=30.0)
    res_a = results[job_a.id]
    res_b = results[job_b.id]
    assert res_a.status == JobStatus.DONE
    assert res_b.status == JobStatus.DONE

    # job_a used global web settings (100 DPI downsample), job_b used lossless override (full 1400px width)
    with pikepdf.open(res_a.output_path) as pa, pikepdf.open(res_b.output_path) as pb:
        im_a = next(iter(pa.pages[0].obj["/Resources"]["/XObject"].values()))
        im_b = next(iter(pb.pages[0].obj["/Resources"]["/XObject"].values()))
        assert int(im_a.stream_dict["/Width"]) < 1000
        assert int(im_b.stream_dict["/Width"]) == 1400



