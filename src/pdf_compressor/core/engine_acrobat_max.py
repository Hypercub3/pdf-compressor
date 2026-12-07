"""Acrobat-Style Maximum Compression hybrid pipeline for scanned and mixed PDFs.

Combines:
- Intelligent automatic page classification (Vector vs Scanned Text vs Mixed Text+Color vs Photo)
  with aged-paper tint normalization and halftone/photo protection
- Per-XObject optimization on Born-Digital vector pages (no skipped embedded photos/screenshots)
- 2/3-Layer Inpainted Hybrid MRC & ROI Photo Cutouts on compound mixed pages (sharing `JBIG2Globals`
  with text pages!)
- 300 DPI intelligent 1-bit binarization + scan hygiene (margin/punch-hole cleanup, kFill smoothing,
  OCR-safe deskew, direct 1-bit repacking) + `jbig2enc` JBIG2 (Lossless/Refinement, Safe Symbol,
  Lossy Multi-Page `JBIG2Globals`) with graceful CCITT Group 4 fallback
- 150 DPI JPEG 2000 (`/JPXDecode`) or Progressive JPEG (`/DCTDecode`) photo page encoding
- Native PyMuPDF font subsetting, zero-byte invisible `3 Tr` OCR font stripping, vector stream
  compaction, `/PieceInfo` stripping, XObject/ICC deduplication, and PDF 1.5+ object streams
"""

from __future__ import annotations

import io
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import fitz
import numpy as np
import pikepdf
from PIL import Image

from pdf_compressor.core.analyzer import classify_document
from pdf_compressor.core.binarize import (
    binarize_image,
    clean_scan_margins,
    despeckle_binary,
    encode_ccitt_g4_stream,
    smooth_binary_strokes,
)
from pdf_compressor.core.engine_py import (
    _write_ccitt_to_xobject,
    _write_encoded_raster_to_xobject,
    apply_cleanup,
    collect_page_image_xobjects,
    compute_image_display_dpi,
    encode_jpeg_bytes,
    encode_jpx_bytes,
    recompress_image_xobject,
    save_pikepdf_atomic,
)
from pdf_compressor.core.fonts import subset_fonts_prepass
from pdf_compressor.core.image_codecs import compute_fast_ssim, crop_offpage_xobjects
from pdf_compressor.core.models import (
    CompressionResult,
    CompressionSettings,
    JBIG2Mode,
    JobStatus,
    MixedPageMode,
    MonoCodec,
    MonoConversionMode,
    PageClassification,
    PageKind,
    PageOverride,
    PhotoCodec,
    ToolPaths,
)
from pdf_compressor.core.mrc import PreparedMrcPage, decompose_mixed_page, install_mrc_or_roi_on_page
from pdf_compressor.core.tools import (
    CancellationToken,
    CancelledError,
    find_jbig2enc,
    make_temp_pdf_path,
    safe_remove_path,
    subprocess_creation_flags,
)

ProgressCallback = Callable[[float, str], None]


@dataclass
class _PreparedMonoPage:
    """Prepared 1-bit binarized page (or MRC 1-bit mask) ready for JBIG2 or CCITT G4 encoding."""

    page_index: int
    binary: np.ndarray  # uint8 0 (black ink) / 255 (white paper)
    width: int
    height: int
    target_xobject_name: str | None
    target_objgen: tuple[int, int] | None
    force_ccitt: bool = False
    is_sparse_line_art: bool = False
    mrc_payload: PreparedMrcPage | None = None


@dataclass
class AcrobatMaxPassCache:
    """Reusable classification and 1-bit JBIG2/CCITT cache across Target-Size search passes."""

    classifications: list[PageClassification] | None = None
    # Keyed by (text_dpi, mono_codec, jbig2_mode, jbig2_threshold) -> (page_streams_by_idx, globals_bytes_list, codec_by_idx)
    mono_binaries_by_dpi: dict[int, dict[int, tuple[np.ndarray, bool]]] = field(default_factory=dict)


def _resolve_page_route(
    cls: PageClassification,
    settings: CompressionSettings,
) -> str:
    """Decide processing route: 'vector', '1bit', '1bit_ccitt', 'mixed_mrc', 'gray_photo', or 'color_photo'."""
    override = settings.page_overrides.get(cls.page_index, PageOverride.AUTO)
    cls.applied_override = override

    if override == PageOverride.FORCE_1BIT_CCITT:
        return "1bit_ccitt"
    if override == PageOverride.FORCE_1BIT:
        return "1bit"
    if override == PageOverride.FORCE_MRC:
        return "mixed_mrc"
    if override == PageOverride.FORCE_GRAYSCALE:
        return "gray_photo"
    if override == PageOverride.FORCE_COLOR:
        return "color_photo"

    if cls.kind == PageKind.BORN_DIGITAL and not settings.force_rasterize:
        return "vector"

    mono_mode = settings.mono.mode
    if mono_mode == MonoConversionMode.FORCE_ALL_SCANS:
        return "1bit"
    if mono_mode == MonoConversionMode.OFF:
        if cls.kind == PageKind.COLOR_PHOTO or (cls.kind == PageKind.MIXED_SCAN and cls.color_ratio >= 0.025):
            return "color_photo"
        return "gray_photo"

    # AUTO intelligent routing
    if cls.kind == PageKind.SCANNED_TEXT:
        return "1bit"
    if cls.kind == PageKind.MIXED_SCAN:
        if settings.mono.mixed_mode == MixedPageMode.OFF:
            return "color_photo" if cls.color_ratio >= 0.025 else "gray_photo"
        return "mixed_mrc"
    if cls.kind == PageKind.GRAYSCALE_PHOTO:
        return "gray_photo"
    if cls.kind == PageKind.COLOR_PHOTO:
        return "color_photo"
    return "color_photo"


def _find_dominant_scan_xobject(
    fitz_page: fitz.Page,
    pike_page: pikepdf.Page,
) -> tuple[str | None, int | None, tuple[int, int] | None]:
    """Find a single dominant image XObject covering >=60% of the page for lossless in-place replacement."""
    rect = fitz_page.rect
    page_area = max(1.0, rect.width * rect.height)
    infos = fitz_page.get_image_info(xrefs=True)
    if not infos:
        return None, None, None

    best_xref: int | None = None
    best_cov = 0.0
    for info in infos:
        xref = int(info.get("xref", 0))
        if xref <= 0:
            continue
        bbox = fitz.Rect(info["bbox"]) & rect
        if bbox.is_empty:
            continue
        cov = (bbox.width * bbox.height) / page_area
        if cov > best_cov:
            best_cov = cov
            best_xref = xref

    # Single dominant scan image (tiled multi-strip pages return None -> cleanly composited via _install_composite_page_image)
    if best_xref is None or best_cov < 0.60 or len(infos) > 2:
        return None, None, None

    res = pike_page.obj.get("/Resources")
    if not isinstance(res, pikepdf.Dictionary):
        return None, None, None
    xobjs = res.get("/XObject")
    if not isinstance(xobjs, pikepdf.Dictionary):
        return None, None, None

    for name, obj in xobjs.items():
        if isinstance(obj, pikepdf.Stream) and obj.is_indirect:
            if obj.objgen[0] == best_xref and str(obj.stream_dict.get("/Subtype", "")) == "/Image":
                if "/SMask" in obj.stream_dict:
                    return None, None, None
                return str(name), best_xref, tuple(obj.objgen)

    return None, None, None


def _try_extract_direct_1bit_array(
    pike_page: pikepdf.Page,
    dom_name: str | None,
    effective_dpi: float,
    target_dpi: int,
) -> np.ndarray | None:
    """Extract an existing 1-bit scan XObject directly as uint8 {0, 255} without RGB rendering/re-thresholding."""
    if dom_name is None or (effective_dpi > target_dpi * 1.08 and effective_dpi > 72.0):
        return None
    try:
        xobj = pike_page.obj["/Resources"]["/XObject"][dom_name]
        if not isinstance(xobj, pikepdf.Stream):
            return None
        if int(xobj.stream_dict.get("/BitsPerComponent", 8)) != 1:
            return None
        if "/SMask" in xobj.stream_dict or "/Mask" in xobj.stream_dict:
            return None
        pil_1b = pikepdf.PdfImage(xobj).as_pil_image()
        gray = np.asarray(pil_1b.convert("L"))
        return np.where(gray < 128, 0, 255).astype(np.uint8)
    except Exception:
        return None


def _extract_page_bitmap(
    fitz_doc: fitz.Document,
    fitz_page: fitz.Page,
    target_dpi: int,
    dominant_xref: int | None,
) -> Image.Image:
    """Extract the underlying scan image or render the page cleanly at `target_dpi` (never upscaling)."""
    rect = fitz_page.rect
    target_w = max(16, int(round((rect.width / 72.0) * target_dpi)))
    target_h = max(16, int(round((rect.height / 72.0) * target_dpi)))

    if dominant_xref is not None:
        try:
            extracted = fitz_doc.extract_image(dominant_xref)
            if extracted and extracted.get("image"):
                pil_img = Image.open(io.BytesIO(extracted["image"]))
                pil_img.load()
                if pil_img.mode not in ("RGB", "L", "1"):
                    pil_img = pil_img.convert("RGB")
                iw, ih = pil_img.size
                same_orient = (iw >= ih) == (target_w >= target_h)
                exp_w, exp_h = (target_w, target_h) if same_orient else (target_h, target_w)
                if iw > exp_w * 1.04 or ih > exp_h * 1.04:
                    scale = min(exp_w / iw, exp_h / ih)
                    nw = max(16, int(round(iw * scale)))
                    nh = max(16, int(round(ih * scale)))
                    work = pil_img.convert("L") if pil_img.mode == "1" else pil_img
                    pil_img = work.resize((nw, nh), resample=Image.Resampling.LANCZOS)
                return pil_img
        except Exception:
            pass

    pix = fitz_page.get_pixmap(dpi=target_dpi, colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def encode_jbig2_chunk(
    binaries: list[np.ndarray],
    jbig2_exe: str,
    mode: JBIG2Mode,
    threshold: float = 0.92,
    token: CancellationToken | None = None,
    *,
    supports_refinement: bool = False,
) -> tuple[list[bytes], bytes | None]:
    """Encode a chunk of 1-bit pages using `jbig2enc` (`-p` PDF fragment mode)."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="pdfcomp_jbig2_"))
    if token:
        token.register_temp(tmp_dir)
    try:
        img_paths: list[str] = []
        for idx, bin_arr in enumerate(binaries):
            img_path = tmp_dir / f"page_{idx:04d}.png"
            pil_1bit = Image.fromarray(bin_arr, mode="L").convert("1", dither=Image.Dither.NONE)
            pil_1bit.save(str(img_path), format="PNG")
            img_paths.append(str(img_path))

        out_base = str(tmp_dir / "out")
        cmd = [jbig2_exe, "-p", "-b", out_base]
        if mode == JBIG2Mode.SAFE_SYMBOL:
            t_val = max(0.90, min(0.98, float(threshold)))
            cmd.extend(["-s", "-t", f"{t_val:.2f}"])
        elif mode == JBIG2Mode.LOSSY_GLOBALS:
            cmd.extend(["-s", "-t", "0.85"])
        elif mode == JBIG2Mode.LOSSLESS and supports_refinement and len(binaries) > 1:
            # Symbol mode + lossless refinement: cross-page JBIG2Globals dictionary with 100% exact pixels
            cmd.extend(["-s", "-r"])
        cmd.extend(img_paths)

        if token:
            token.check()

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(tmp_dir),
            creationflags=subprocess_creation_flags(),
        )
        if token:
            token.register_process(proc)
        try:
            _, stderr = proc.communicate()
        finally:
            if token:
                token.unregister_process(proc)

        if token and token.is_cancelled:
            raise CancelledError("jbig2enc cancelled by user.")

        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="replace").strip() if stderr else f"exit code {proc.returncode}"
            raise RuntimeError(f"jbig2enc failed: {err_msg}")

        sym_file = tmp_dir / "out.sym"
        globals_bytes = sym_file.read_bytes() if sym_file.exists() and sym_file.stat().st_size > 0 else None

        frag_re = re.compile(r"^out\.(\d+)$")
        fragments: list[tuple[int, Path]] = []
        for f in tmp_dir.iterdir():
            m = frag_re.match(f.name)
            if m and f.is_file():
                fragments.append((int(m.group(1)), f))
        fragments.sort(key=lambda item: item[0])

        if len(fragments) != len(binaries):
            raise RuntimeError(
                f"jbig2enc produced {len(fragments)} page fragment(s) for {len(binaries)} input page(s)."
            )

        page_streams = [f.read_bytes() for _, f in fragments]
        return page_streams, globals_bytes
    finally:
        if token:
            token.unregister_temp(tmp_dir)
        safe_remove_path(tmp_dir)


def _write_jbig2_to_xobject(
    img_obj: pikepdf.Stream,
    jbig2_bytes: bytes,
    width: int,
    height: int,
    globals_ref: pikepdf.Object | None,
) -> None:
    """Populate a PDF Image XObject with spec-compliant `/JBIG2Decode` attributes."""
    decode_parms = (
        pikepdf.Dictionary({"/JBIG2Globals": globals_ref}) if globals_ref is not None else None
    )
    if decode_parms is not None:
        img_obj.write(jbig2_bytes, filter=pikepdf.Name("/JBIG2Decode"), decode_parms=decode_parms)
    else:
        img_obj.write(jbig2_bytes, filter=pikepdf.Name("/JBIG2Decode"))

    sd = img_obj.stream_dict
    sd["/Type"] = pikepdf.Name("/XObject")
    sd["/Subtype"] = pikepdf.Name("/Image")
    sd["/Width"] = width
    sd["/Height"] = height
    sd["/ColorSpace"] = pikepdf.Name("/DeviceGray")
    sd["/BitsPerComponent"] = 1
    for k in ("/Decode", "/SMask", "/Mask", "/ImageMask"):
        if k in sd:
            del sd[k]


def _get_or_clone_page_xobject(
    pdf: pikepdf.Pdf,
    pike_page: pikepdf.Page,
    xobj_name: str,
    xobj_ref_counts: dict[tuple[int, int], int],
) -> pikepdf.Stream:
    """Return an exclusive indirect Image XObject for this page (cloning if shared across pages)."""
    xobjs = pike_page.obj["/Resources"]["/XObject"]
    existing = xobjs[xobj_name]
    if isinstance(existing, pikepdf.Stream) and existing.is_indirect:
        if xobj_ref_counts.get(tuple(existing.objgen), 1) <= 1:
            return existing
    fresh = pdf.make_indirect(pikepdf.Stream(pdf, b""))
    xobjs[xobj_name] = fresh
    return fresh


def _install_composite_page_image(
    pdf: pikepdf.Pdf,
    pike_page: pikepdf.Page,
    new_stream: pikepdf.Stream,
) -> None:
    """Place `new_stream` underneath existing text/OCR operators when a page has multiple image strips."""
    mbox = [float(v) for v in pike_page.mediabox]
    x0, y0, x1, y1 = mbox[0], mbox[1], mbox[2], mbox[3]
    pw = max(1.0, x1 - x0)
    ph = max(1.0, y1 - y0)

    res = pike_page.obj.get("/Resources")
    if not isinstance(res, pikepdf.Dictionary):
        res = pikepdf.Dictionary()
        pike_page.obj["/Resources"] = res
    xobjs = res.get("/XObject")
    if not isinstance(xobjs, pikepdf.Dictionary):
        xobjs = pikepdf.Dictionary()
        res["/XObject"] = xobjs

    old_image_names: set[str] = set()
    for k, v in list(xobjs.items()):
        if isinstance(v, pikepdf.Stream) and str(v.stream_dict.get("/Subtype", "")) == "/Image":
            old_image_names.add(str(k))

    new_name = "/ImAcroMax"
    idx = 0
    while new_name in xobjs:
        idx += 1
        new_name = f"/ImAcroMax{idx}"
    xobjs[new_name] = pdf.make_indirect(new_stream)

    kept_ops: list[tuple[list, pikepdf.Operator]] = []
    try:
        parsed = pikepdf.parse_content_stream(pike_page)
        for operands, operator in parsed:
            if operator == pikepdf.Operator("Do") and operands and str(operands[0]) in old_image_names:
                continue
            kept_ops.append((operands, operator))
    except Exception:
        kept_ops = []

    bg_prefix = f"q {pw:.4f} 0 0 {ph:.4f} {x0:.4f} {y0:.4f} cm {new_name} Do Q\n".encode("ascii")
    kept_bytes = pikepdf.unparse_content_stream(kept_ops) if kept_ops else b""
    pike_page.obj["/Contents"] = pdf.make_stream(bg_prefix + kept_bytes)

    for old_k in old_image_names:
        if old_k in xobjs:
            del xobjs[old_k]


def _count_xobject_refs(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    """Count how many pages reference each indirect XObject so we never mutate shared objects unexpectedly."""
    counts: dict[tuple[int, int], int] = {}
    for page in pdf.pages:
        page_imgs: dict[tuple[int, int], pikepdf.Stream] = {}
        collect_page_image_xobjects(page, page_imgs)
        for key in page_imgs:
            counts[key] = counts.get(key, 0) + 1
    return counts


def _install_1bit_on_prepared_page(
    pdf: pikepdf.Pdf,
    ppage: pikepdf.Page,
    prep: _PreparedMonoPage,
    xobj_ref_counts: dict[tuple[int, int], int],
    *,
    ccitt_data: tuple[bytes, bool] | None = None,
    jbig2_data: tuple[bytes, pikepdf.Object | None] | None = None,
) -> None:
    """Write an encoded 1-bit CCITT G4 or JBIG2 stream into either a pure 1-bit page or an MRC/ROI page."""
    if prep.mrc_payload is not None:
        mask_stream = pikepdf.Stream(pdf, b"")
        if ccitt_data is not None:
            _write_ccitt_to_xobject(mask_stream, ccitt_data[0], prep.width, prep.height, ccitt_data[1])
        elif jbig2_data is not None:
            _write_jbig2_to_xobject(mask_stream, jbig2_data[0], prep.width, prep.height, jbig2_data[1])
        install_mrc_or_roi_on_page(pdf, ppage, prep.mrc_payload, mask_stream)
        return

    if prep.target_xobject_name is not None:
        img_stream = _get_or_clone_page_xobject(pdf, ppage, prep.target_xobject_name, xobj_ref_counts)
        if ccitt_data is not None:
            _write_ccitt_to_xobject(img_stream, ccitt_data[0], prep.width, prep.height, ccitt_data[1])
        elif jbig2_data is not None:
            _write_jbig2_to_xobject(img_stream, jbig2_data[0], prep.width, prep.height, jbig2_data[1])
    else:
        new_stream = pikepdf.Stream(pdf, b"")
        if ccitt_data is not None:
            _write_ccitt_to_xobject(new_stream, ccitt_data[0], prep.width, prep.height, ccitt_data[1])
        elif jbig2_data is not None:
            _write_jbig2_to_xobject(new_stream, jbig2_data[0], prep.width, prep.height, jbig2_data[1])
        _install_composite_page_image(pdf, ppage, new_stream)


def compress_acrobat_max(
    input_path: str | Path,
    output_path: str | Path,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    token: CancellationToken | None = None,
    progress_cb: ProgressCallback | None = None,
    *,
    pass_cache: AcrobatMaxPassCache | None = None,
) -> CompressionResult:
    """Run the Acrobat-Style Maximum Compression hybrid pipeline."""
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_path = Path(output_path)
    orig_size = in_path.stat().st_size
    warnings: list[str] = []

    if token:
        token.check()

    subset_tmp: Path | None = None
    work_input = in_path
    open_pw = password

    try:
        # Native PyMuPDF font subsetting pre-pass when embedded fonts exist
        if settings.structure.subset_fonts:
            subset_tmp = subset_fonts_prepass(in_path, password=password, token=token)
            if subset_tmp is not None:
                work_input = subset_tmp
                open_pw = ""

        if progress_cb:
            progress_cb(0.05, "Classifying pages...")

        if pass_cache is not None and pass_cache.classifications is not None:
            classifications = [
                PageClassification(
                    page_index=c.page_index,
                    kind=c.kind,
                    confidence=c.confidence,
                    effective_dpi=c.effective_dpi,
                    background_variance=c.background_variance,
                    color_ratio=c.color_ratio,
                    halftone_score=c.halftone_score,
                    text_tile_ratio=c.text_tile_ratio,
                    photo_tile_ratio=c.photo_tile_ratio,
                    is_scanned=c.is_scanned,
                    has_ocr_text=c.has_ocr_text,
                    is_sparse_line_art=c.is_sparse_line_art,
                    image_count=c.image_count,
                    reason=c.reason,
                    applied_override=settings.page_overrides.get(c.page_index, PageOverride.AUTO),
                )
                for c in pass_cache.classifications
            ]
        else:
            classifications = classify_document(
                work_input,
                password=open_pw,
                halftone_protection=settings.mono.halftone_protection,
                overrides=settings.page_overrides,
            )
            if pass_cache is not None:
                pass_cache.classifications = [
                    PageClassification(
                        page_index=c.page_index,
                        kind=c.kind,
                        confidence=c.confidence,
                        effective_dpi=c.effective_dpi,
                        background_variance=c.background_variance,
                        color_ratio=c.color_ratio,
                        halftone_score=c.halftone_score,
                        text_tile_ratio=c.text_tile_ratio,
                        photo_tile_ratio=c.photo_tile_ratio,
                        is_scanned=c.is_scanned,
                        has_ocr_text=c.has_ocr_text,
                        is_sparse_line_art=c.is_sparse_line_art,
                        image_count=c.image_count,
                        reason=c.reason,
                        applied_override=c.applied_override,
                    )
                    for c in classifications
                ]

        total_pages = max(1, len(classifications))
        jbig2_info = find_jbig2enc(tool_paths.jbig2enc_path if tool_paths else "")
        dpi_bin_cache = (
            pass_cache.mono_binaries_by_dpi.setdefault(settings.mono.text_dpi, {})
            if pass_cache is not None
            else None
        )

        prepared_mono: list[_PreparedMonoPage] = []
        vector_page_indices: list[int] = []
        scan_page_objgens: set[tuple[int, int]] = set()
        photo_count = 0
        mixed_count = 0
        vector_count = 0

        with fitz.open(str(work_input)) as fdoc, pikepdf.open(str(work_input), password=open_pw) as pdf:
            if fdoc.is_encrypted and not fdoc.authenticate(open_pw):
                raise PermissionError("Invalid or missing PDF password.")

            xobj_ref_counts = _count_xobject_refs(pdf)
            xref_dpi = compute_image_display_dpi(fdoc)

            for idx, cls in enumerate(classifications):
                if token:
                    token.check()

                route = _resolve_page_route(cls, settings)
                if route == "vector":
                    vector_count += 1
                    vector_page_indices.append(idx)
                    if progress_cb:
                        progress_cb(
                            0.10 + 0.50 * ((idx + 1) / total_pages),
                            f"Page {idx + 1}/{total_pages}: Preserving vector & queuing embedded images",
                        )
                    continue

                fpage = fdoc[idx]
                ppage = pdf.pages[idx]
                dom_name, dom_xref, dom_objgen = _find_dominant_scan_xobject(fpage, ppage)
                if dom_objgen is not None:
                    scan_page_objgens.add(dom_objgen)

                if route in ("1bit", "1bit_ccitt"):
                    if progress_cb:
                        progress_cb(
                            0.10 + 0.50 * ((idx + 1) / total_pages),
                            f"Page {idx + 1}/{total_pages}: Binarizing text scan ({settings.mono.text_dpi} DPI)...",
                        )

                    if dpi_bin_cache is not None and idx in dpi_bin_cache:
                        binary_arr, sparse_flag = dpi_bin_cache[idx]
                    else:
                        # Direct 1-bit fast path when input scan is already 1-bit at <= target DPI
                        direct_bin = (
                            _try_extract_direct_1bit_array(ppage, dom_name, cls.effective_dpi, settings.mono.text_dpi)
                            if (settings.mono.direct_1bit_repack and not settings.mono.auto_deskew)
                            else None
                        )
                        if direct_bin is not None:
                            if settings.mono.clean_margins:
                                direct_bin, _ = clean_scan_margins(direct_bin)
                            if settings.mono.auto_despeckle:
                                direct_bin, _ = despeckle_binary(direct_bin, max_speck_pixels=3)
                            if settings.mono.stroke_smooth:
                                direct_bin, _ = smooth_binary_strokes(direct_bin)
                            binary_arr = direct_bin
                        else:
                            pil_img = _extract_page_bitmap(fdoc, fpage, settings.mono.text_dpi, dom_xref)
                            bin_res = binarize_image(
                                pil_img,
                                method=settings.mono.binarize_method,
                                fixed_threshold=settings.mono.fixed_threshold,
                                darkness_bias=settings.mono.darkness_bias,
                                background_normalize=settings.mono.background_normalize,
                                auto_despeckle=settings.mono.auto_despeckle,
                                clean_margins=settings.mono.clean_margins,
                                stroke_smooth=settings.mono.stroke_smooth,
                                auto_deskew=(settings.mono.auto_deskew and not cls.has_ocr_text),
                            )
                            binary_arr = bin_res.binary

                        ink_density = float(np.mean(binary_arr == 0))
                        sparse_flag = cls.is_sparse_line_art or (ink_density < 0.015)
                        if dpi_bin_cache is not None:
                            dpi_bin_cache[idx] = (binary_arr, sparse_flag)

                    bh, bw = binary_arr.shape[:2]
                    if sparse_flag and cls.kind == PageKind.SCANNED_TEXT:
                        cls.is_sparse_line_art = True
                    prepared_mono.append(
                        _PreparedMonoPage(
                            page_index=idx,
                            binary=binary_arr,
                            width=bw,
                            height=bh,
                            target_xobject_name=dom_name,
                            target_objgen=dom_objgen,
                            force_ccitt=(route == "1bit_ccitt"),
                            is_sparse_line_art=sparse_flag,
                        )
                    )

                elif route == "mixed_mrc":
                    mixed_count += 1
                    if progress_cb:
                        progress_cb(
                            0.10 + 0.50 * ((idx + 1) / total_pages),
                            f"Page {idx + 1}/{total_pages}: Decomposing Hybrid MRC ({settings.mono.text_dpi}/{settings.mono.mrc_bg_dpi} DPI)...",
                        )
                    pil_img = _extract_page_bitmap(fdoc, fpage, settings.mono.text_dpi, dom_xref)
                    mrc_prep = decompose_mixed_page(
                        idx,
                        pil_img,
                        settings.mono,
                        encode_jpx_bytes,
                        has_ocr_text=cls.has_ocr_text,
                        ssim_floor=settings.images.ssim_floor,
                    )
                    cls.resolved_mixed_mode = "roi_cutout" if mrc_prep.strategy == "roi_cutout" else "mrc"
                    ink_density = float(np.mean(mrc_prep.mask_binary == 0))
                    prepared_mono.append(
                        _PreparedMonoPage(
                            page_index=idx,
                            binary=mrc_prep.mask_binary,
                            width=mrc_prep.mask_width,
                            height=mrc_prep.mask_height,
                            target_xobject_name=None,
                            target_objgen=None,
                            force_ccitt=False,
                            is_sparse_line_art=(ink_density < 0.012),
                            mrc_payload=mrc_prep,
                        )
                    )

                else:
                    # Full-bleed Color or Grayscale Photo page -> Photo DPI + JPX or JPEG
                    photo_count += 1
                    codec_label = "JPX" if settings.mono.photo_codec == PhotoCodec.JPX else "JPEG"
                    if progress_cb:
                        progress_cb(
                            0.10 + 0.50 * ((idx + 1) / total_pages),
                            f"Page {idx + 1}/{total_pages}: Encoding photo ({settings.mono.photo_dpi} DPI {codec_label})...",
                        )
                    pil_img = _extract_page_bitmap(fdoc, fpage, settings.mono.photo_dpi, dom_xref)
                    pil_img = pil_img.convert("L") if route == "gray_photo" else pil_img.convert("RGB")
                    pw, ph = pil_img.size

                    def _enc_photo(im: Image.Image, q: int) -> bytes:
                        if settings.mono.photo_codec == PhotoCodec.JPX:
                            return encode_jpx_bytes(im, q)
                        return encode_jpeg_bytes(im, q)

                    encoded = _enc_photo(pil_img, settings.mono.photo_quality)
                    if settings.images.ssim_floor > 0.50:
                        cq = max(15, int(settings.mono.photo_quality))
                        while cq < 95 and compute_fast_ssim(pil_img, encoded) < settings.images.ssim_floor:
                            cq = min(96, cq + 8)
                            encoded = _enc_photo(pil_img, cq)
                            if cq >= 95:
                                break

                    flt_name = (
                        pikepdf.Name("/JPXDecode")
                        if settings.mono.photo_codec == PhotoCodec.JPX
                        else pikepdf.Name("/DCTDecode")
                    )

                    if dom_name is not None:
                        img_stream = _get_or_clone_page_xobject(pdf, ppage, dom_name, xobj_ref_counts)
                        _write_encoded_raster_to_xobject(img_stream, encoded, pw, ph, pil_img.mode, flt_name)
                    else:
                        new_stream = pikepdf.Stream(pdf, b"")
                        _write_encoded_raster_to_xobject(new_stream, encoded, pw, ph, pil_img.mode, flt_name)
                        _install_composite_page_image(pdf, ppage, new_stream)

            # Optimize embedded raster XObjects on Born-Digital Vector pages!
            if vector_page_indices:
                if settings.images.enable_downsample and settings.images.crop_clipped_images and len(vector_page_indices) == total_pages:
                    crop_offpage_xobjects(pdf)

                vec_imgs: dict[tuple[int, int], pikepdf.Stream] = {}
                visited_forms: set[tuple[int, int]] = set()
                for v_idx in vector_page_indices:
                    collect_page_image_xobjects(pdf.pages[v_idx], vec_imgs, visited_forms)

                for obj_key, img_stream in vec_imgs.items():
                    if token:
                        token.check()
                    # Never overwrite an XObject also acting as a scan page's dominant raster
                    if obj_key in scan_page_objgens:
                        continue
                    dpi = xref_dpi.get(obj_key[0], 150.0)
                    recompress_image_xobject(pdf, img_stream, dpi, settings)

            # Route prepared 1-bit pages AND MRC 1-bit masks together between JBIG2 and CCITT Group 4
            jbig2_pages_encoded = 0
            ccitt_pages_encoded = 0
            if prepared_mono:
                try:
                    target_ver = float(settings.structure.target_pdf_version or "1.5")
                except ValueError:
                    target_ver = 1.5
                mono_codec = settings.mono.mono_codec
                pdf_supports_jbig2 = target_ver >= 1.4

                ccitt_bucket: list[_PreparedMonoPage] = []
                jbig2_bucket: list[_PreparedMonoPage] = []

                for prep in prepared_mono:
                    if prep.force_ccitt or mono_codec == MonoCodec.CCITT:
                        ccitt_bucket.append(prep)
                    elif not pdf_supports_jbig2:
                        ccitt_bucket.append(prep)
                    elif not (jbig2_info.available and jbig2_info.path):
                        ccitt_bucket.append(prep)
                    elif mono_codec == MonoCodec.AUTO and prep.is_sparse_line_art:
                        ccitt_bucket.append(prep)
                    else:
                        jbig2_bucket.append(prep)

                if mono_codec == MonoCodec.AUTO and len(jbig2_bucket) == 1:
                    ccitt_bucket.extend(jbig2_bucket)
                    jbig2_bucket.clear()

                if (
                    not (jbig2_info.available and jbig2_info.path)
                    and mono_codec in (MonoCodec.AUTO, MonoCodec.JBIG2)
                    and any(not p.force_ccitt for p in ccitt_bucket)
                ):
                    warnings.append(
                        "jbig2enc was not found; encoded 1-bit text/MRC masks with CCITT Group 4 (/CCITTFaxDecode). "
                        "Configure jbig2.exe in Settings for JBIG2 symbol-dictionary compression."
                    )
                elif not pdf_supports_jbig2 and mono_codec == MonoCodec.JBIG2:
                    warnings.append(
                        f"Target PDF version {settings.structure.target_pdf_version} is < 1.4 (JBIG2 requires PDF 1.4+); "
                        "encoded 1-bit pages with CCITT Group 4 (/CCITTFaxDecode)."
                    )

                if ccitt_bucket:
                    if progress_cb:
                        progress_cb(
                            0.70,
                            f"Encoding {len(ccitt_bucket)} 1-bit page(s)/mask(s) with CCITT Group 4...",
                        )
                    _apply_ccitt_chunk(pdf, ccitt_bucket, xobj_ref_counts, token)
                    for prep in ccitt_bucket:
                        classifications[prep.page_index].resolved_1bit_codec = "ccitt"
                    ccitt_pages_encoded += len(ccitt_bucket)

                if jbig2_bucket and jbig2_info.path:
                    chunk_size = max(1, int(settings.mono.jbig2_chunk_size))
                    for start in range(0, len(jbig2_bucket), chunk_size):
                        if token:
                            token.check()
                        chunk = jbig2_bucket[start : start + chunk_size]
                        if progress_cb:
                            progress_cb(
                                0.72 + 0.14 * (min(start + chunk_size, len(jbig2_bucket)) / len(jbig2_bucket)),
                                f"Encoding JBIG2 chunk ({start + 1}-{start + len(chunk)} of {len(jbig2_bucket)} pages)...",
                            )
                        try:
                            streams, globals_bytes = encode_jbig2_chunk(
                                [p.binary for p in chunk],
                                jbig2_exe=jbig2_info.path,
                                mode=settings.mono.jbig2_mode,
                                threshold=settings.mono.jbig2_threshold,
                                token=token,
                                supports_refinement=jbig2_info.supports_refinement,
                            )
                            # In AUTO + LOSSLESS mode, compare chunk/page JBIG2 bytes vs CCITT G4 and pick smaller!
                            if mono_codec == MonoCodec.AUTO and settings.mono.jbig2_mode == JBIG2Mode.LOSSLESS:
                                g4_list = [encode_ccitt_g4_stream(p.binary) for p in chunk]
                                total_g4 = sum(len(g[0]) for g in g4_list)
                                total_jb = sum(len(s) for s in streams) + (len(globals_bytes) if globals_bytes else 0)
                                if globals_bytes is not None and total_g4 <= total_jb:
                                    for prep, g4_pair in zip(chunk, g4_list):
                                        _install_1bit_on_prepared_page(
                                            pdf,
                                            pdf.pages[prep.page_index],
                                            prep,
                                            xobj_ref_counts,
                                            ccitt_data=g4_pair,
                                        )
                                        classifications[prep.page_index].resolved_1bit_codec = "ccitt"
                                        ccitt_pages_encoded += 1
                                    continue

                                globals_ref = (
                                    pdf.make_indirect(pikepdf.Stream(pdf, globals_bytes))
                                    if globals_bytes is not None
                                    else None
                                )
                                for prep, jb_bytes, g4_pair in zip(chunk, streams, g4_list):
                                    if globals_ref is None and len(g4_pair[0]) <= len(jb_bytes):
                                        _install_1bit_on_prepared_page(
                                            pdf,
                                            pdf.pages[prep.page_index],
                                            prep,
                                            xobj_ref_counts,
                                            ccitt_data=g4_pair,
                                        )
                                        classifications[prep.page_index].resolved_1bit_codec = "ccitt"
                                        ccitt_pages_encoded += 1
                                    else:
                                        _install_1bit_on_prepared_page(
                                            pdf,
                                            pdf.pages[prep.page_index],
                                            prep,
                                            xobj_ref_counts,
                                            jbig2_data=(jb_bytes, globals_ref),
                                        )
                                        classifications[prep.page_index].resolved_1bit_codec = "jbig2"
                                        jbig2_pages_encoded += 1
                                continue

                            globals_ref = (
                                pdf.make_indirect(pikepdf.Stream(pdf, globals_bytes))
                                if globals_bytes is not None
                                else None
                            )
                            for prep, jb_bytes in zip(chunk, streams):
                                _install_1bit_on_prepared_page(
                                    pdf,
                                    pdf.pages[prep.page_index],
                                    prep,
                                    xobj_ref_counts,
                                    jbig2_data=(jb_bytes, globals_ref),
                                )
                                classifications[prep.page_index].resolved_1bit_codec = "jbig2"
                                jbig2_pages_encoded += 1
                        except CancelledError:
                            raise
                        except Exception as exc:
                            warnings.append(f"jbig2enc failed on chunk ({exc}); fell back to CCITT Group 4.")
                            _apply_ccitt_chunk(pdf, chunk, xobj_ref_counts, token)
                            for prep in chunk:
                                classifications[prep.page_index].resolved_1bit_codec = "ccitt"
                            ccitt_pages_encoded += len(chunk)

            if progress_cb:
                progress_cb(0.88, "Stripping bloat, zeroing OCR fonts & optimizing PDF structure...")
            apply_cleanup(pdf, settings.cleanup, settings.structure)

            if progress_cb:
                progress_cb(0.94, "Writing compressed PDF...")
            save_pikepdf_atomic(pdf, out_path, settings.structure, token=token)

        comp_size = out_path.stat().st_size
        if jbig2_pages_encoded > 0 and ccitt_pages_encoded > 0:
            codec_summary = f"{jbig2_pages_encoded} JBIG2 + {ccitt_pages_encoded} CCITT-G4"
        elif jbig2_pages_encoded > 0:
            codec_summary = "JBIG2"
        else:
            codec_summary = "CCITT-G4"
        photo_lbl = "JPX" if settings.mono.photo_codec == PhotoCodec.JPX else "JPEG"
        pure_1bit_cnt = len(prepared_mono) - mixed_count
        mixed_part = f", {mixed_count} hybrid MRC" if mixed_count > 0 else ""
        msg = (
            f"Acrobat-Max: {vector_count} vector, {pure_1bit_cnt} 1-bit ({codec_summary})"
            f"{mixed_part}, {photo_count} photo ({photo_lbl})."
        )
        if progress_cb:
            progress_cb(1.0, "Done")

        return CompressionResult(
            input_path=str(in_path),
            output_path=str(out_path),
            original_size=orig_size,
            compressed_size=comp_size,
            status=JobStatus.DONE,
            message=msg,
            engine_used="acrobat_max",
            warnings=warnings,
            page_classifications=classifications,
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        if subset_tmp is not None:
            if token:
                token.unregister_temp(subset_tmp)
            safe_remove_path(subset_tmp)


def _apply_ccitt_chunk(
    pdf: pikepdf.Pdf,
    chunk: list[_PreparedMonoPage],
    xobj_ref_counts: dict[tuple[int, int], int],
    token: CancellationToken | None,
) -> None:
    for prep in chunk:
        if token:
            token.check()
        g4_pair = encode_ccitt_g4_stream(prep.binary)
        _install_1bit_on_prepared_page(
            pdf,
            pdf.pages[prep.page_index],
            prep,
            xobj_ref_counts,
            ccitt_data=g4_pair,
        )


def compress_single_page_preview(
    input_path: str | Path,
    page_index: int,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    token: CancellationToken | None = None,
) -> tuple[bytes, PageClassification | None, int, int]:
    """Compress ONLY `page_index` into an in-memory 1-page PDF for fast (<1-2s) visual tuning."""
    from pdf_compressor.core.engine_gs import compress_ghostscript
    from pdf_compressor.core.engine_py import compress_python
    from pdf_compressor.core.models import EngineKind

    in_path = Path(input_path)
    src_single = make_temp_pdf_path(prefix="pdfcomp_prev_in_")
    dst_single = make_temp_pdf_path(prefix="pdfcomp_prev_out_")
    if token:
        token.register_temp(src_single)
        token.register_temp(dst_single)

    try:
        with pikepdf.open(str(in_path), password=password) as src_pdf:
            if page_index < 0 or page_index >= len(src_pdf.pages):
                raise IndexError(f"Page index {page_index} out of range.")
            one = pikepdf.new()
            one.pages.append(src_pdf.pages[page_index])
            one.save(str(src_single))

        orig_single_bytes = src_single.stat().st_size

        single_settings = settings.clone()
        single_settings.target_size.enabled = False
        single_settings.structure.linearize = False
        override = settings.page_overrides.get(page_index, PageOverride.AUTO)
        single_settings.page_overrides = {0: override} if override != PageOverride.AUTO else {}

        if single_settings.engine == EngineKind.ACROBAT_MAX:
            res = compress_acrobat_max(src_single, dst_single, single_settings, tool_paths=tool_paths, token=token)
        elif single_settings.engine == EngineKind.GHOSTSCRIPT:
            res = compress_ghostscript(src_single, dst_single, single_settings, tool_paths=tool_paths, token=token)
        else:
            res = compress_python(src_single, dst_single, single_settings, token=token)

        out_bytes = dst_single.read_bytes()
        cls = res.page_classifications[0] if res.page_classifications else None
        if cls is not None:
            cls.page_index = page_index
        return out_bytes, cls, orig_single_bytes, len(out_bytes)
    finally:
        if token:
            token.unregister_temp(src_single)
            token.unregister_temp(dst_single)
        safe_remove_path(src_single)
        safe_remove_path(dst_single)
