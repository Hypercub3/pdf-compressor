"""Acrobat-Style Maximum Compression hybrid pipeline for scanned and mixed PDFs.

Combines:
- Intelligent automatic page classification (Vector vs Scanned Text vs Color/Grayscale Photo)
  with aged-paper tint normalization and halftone/photo protection
- 300 DPI intelligent 1-bit binarization + `jbig2enc` JBIG2 (Lossless / Safe Symbol /
  Lossy Multi-Page JBIG2Globals) with graceful CCITT Group 4 fallback
- 150 DPI JPEG 2000 (/JPXDecode) or JPEG (/DCTDecode) photo page encoding
- In-place XObject replacement / non-destructive content composition preserving OCR text,
  bookmarks, page labels, and internal links
- Recursive /PieceInfo stripping, XObject deduplication, and PDF 1.5+ object streams
"""

from __future__ import annotations

import io
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import fitz
import numpy as np
import pikepdf
from PIL import Image

from pdf_compressor.core.analyzer import classify_document
from pdf_compressor.core.binarize import binarize_image, encode_ccitt_g4_stream
from pdf_compressor.core.engine_py import (
    _write_ccitt_to_xobject,
    _write_encoded_raster_to_xobject,
    apply_cleanup,
    encode_jpeg_bytes,
    encode_jpx_bytes,
    save_pikepdf_atomic,
)
from pdf_compressor.core.models import (
    CompressionResult,
    CompressionSettings,
    JBIG2Mode,
    JobStatus,
    MonoCodec,
    MonoConversionMode,
    PageClassification,
    PageKind,
    PageOverride,
    PhotoCodec,
    ToolPaths,
)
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
    """Prepared 1-bit binarized page ready for JBIG2 or CCITT G4 encoding."""

    page_index: int
    binary: np.ndarray  # uint8 0 (black) / 255 (white)
    width: int
    height: int
    target_xobject_name: str | None  # Existing dominant image XObject key on page, if replaceable in-place
    target_objgen: tuple[int, int] | None
    force_ccitt: bool = False
    is_sparse_line_art: bool = False


def _resolve_page_route(
    cls: PageClassification,
    settings: CompressionSettings,
) -> str:
    """Decide exact processing route for a page: 'vector', '1bit', '1bit_ccitt', 'gray_photo', or 'color_photo'."""
    override = settings.page_overrides.get(cls.page_index, PageOverride.AUTO)
    cls.applied_override = override

    if override == PageOverride.FORCE_1BIT_CCITT:
        return "1bit_ccitt"
    if override == PageOverride.FORCE_1BIT:
        return "1bit"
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
        if cls.kind == PageKind.COLOR_PHOTO:
            return "color_photo"
        return "gray_photo"

    # AUTO intelligent routing
    if cls.kind == PageKind.SCANNED_TEXT:
        return "1bit"
    if cls.kind == PageKind.GRAYSCALE_PHOTO:
        return "gray_photo"
    if cls.kind == PageKind.COLOR_PHOTO:
        return "color_photo"
    # Fallback when force_rasterize=True on a born-digital page
    return "color_photo"


def _find_dominant_scan_xobject(
    fitz_page: fitz.Page,
    pike_page: pikepdf.Page,
) -> tuple[str | None, int | None, tuple[int, int] | None]:
    """Find a single dominant image XObject covering >=60% of the page for lossless in-place replacement.

    Returns:
        (xobject_resource_name, fitz_xref, pike_objgen) or (None, None, None)
    """
    rect = fitz_page.rect
    page_area = max(1.0, rect.width * rect.height)
    infos = fitz_page.get_image_info(xrefs=True)
    if not infos:
        return None, None, None

    best_xref: int | None = None
    best_cov = 0.0
    total_cov = 0.0
    for info in infos:
        xref = int(info.get("xref", 0))
        if xref <= 0:
            continue
        bbox = fitz.Rect(info["bbox"]) & rect
        if bbox.is_empty:
            continue
        cov = (bbox.width * bbox.height) / page_area
        total_cov += cov
        if cov > best_cov:
            best_cov = cov
            best_xref = xref

    # Must be a single dominant image (not multiple tiled strips)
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
                # Avoid replacing images with complex transparency masks in place
                if "/SMask" in obj.stream_dict:
                    return None, None, None
                return str(name), best_xref, tuple(obj.objgen)

    return None, None, None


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

    # If we have a single dominant scan XObject, extract its raw image directly so invisible
    # or overlaid text never bleeds into the bitmap, and respect its native orientation.
    if dominant_xref is not None:
        try:
            extracted = fitz_doc.extract_image(dominant_xref)
            if extracted and extracted.get("image"):
                pil_img = Image.open(io.BytesIO(extracted["image"]))
                pil_img.load()
                if pil_img.mode not in ("RGB", "L", "1"):
                    pil_img = pil_img.convert("RGB")
                # Check if image aspect matches page or is rotated 90 deg; scale down only if larger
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

    # Fallback: render page at target_dpi (note: invisible `3 Tr` OCR text does not paint pixels)
    pix = fitz_page.get_pixmap(dpi=target_dpi, colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def encode_jbig2_chunk(
    binaries: list[np.ndarray],
    jbig2_exe: str,
    mode: JBIG2Mode,
    threshold: float = 0.92,
    token: CancellationToken | None = None,
) -> tuple[list[bytes], bytes | None]:
    """Encode a chunk of 1-bit pages using `jbig2enc` (`-p` PDF fragment mode).

    Args:
        binaries: List of uint8 arrays (0=black ink, 255=white paper).
        jbig2_exe: Path to `jbig2` / `jbig2.exe`.
        mode: LOSSLESS, SAFE_SYMBOL, or LOSSY_GLOBALS.
        threshold: Similarity threshold (0.90-0.98) for SAFE_SYMBOL mode.
        token: Optional cancellation token for clean subprocess termination.

    Returns:
        (per_page_jbig2_streams, shared_globals_stream_or_None)
    """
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
        # LOSSLESS: `-p` only, no `-s` symbol substitution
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

        # Collect page fragments `out.0000`, `out.0001`, ... in numeric order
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
    # Clone into a brand-new indirect stream so other pages sharing the original are untouched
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

    # Identify old image XObjects so we can strip only their `Do` calls while preserving OCR `BT...ET`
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

    # Parse existing content stream and filter out only old image `Do` operators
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

    # Remove now-unused old image references from page Resources
    for old_k in old_image_names:
        if old_k in xobjs:
            del xobjs[old_k]


def _count_xobject_refs(pdf: pikepdf.Pdf) -> dict[tuple[int, int], int]:
    """Count how many pages reference each indirect XObject so we never mutate shared objects unexpectedly."""
    counts: dict[tuple[int, int], int] = {}
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if not isinstance(res, pikepdf.Dictionary):
            continue
        xobjs = res.get("/XObject")
        if not isinstance(xobjs, pikepdf.Dictionary):
            continue
        seen_on_page: set[tuple[int, int]] = set()
        for _, obj in xobjs.items():
            if isinstance(obj, pikepdf.Stream) and obj.is_indirect:
                key = tuple(obj.objgen)
                if key not in seen_on_page:
                    seen_on_page.add(key)
                    counts[key] = counts.get(key, 0) + 1
    return counts


def compress_acrobat_max(
    input_path: str | Path,
    output_path: str | Path,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    token: CancellationToken | None = None,
    progress_cb: ProgressCallback | None = None,
) -> CompressionResult:
    """Run the Acrobat-Style Maximum Compression hybrid pipeline."""
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_path = Path(output_path)
    orig_size = in_path.stat().st_size
    warnings: list[str] = []

    if token:
        token.check()
    if progress_cb:
        progress_cb(0.05, "Classifying pages...")

    classifications = classify_document(
        in_path,
        password=password,
        halftone_protection=settings.mono.halftone_protection,
        overrides=settings.page_overrides,
    )
    total_pages = max(1, len(classifications))
    jbig2_info = find_jbig2enc(tool_paths.jbig2enc_path if tool_paths else "")

    prepared_mono: list[_PreparedMonoPage] = []
    photo_count = 0
    vector_count = 0

    with fitz.open(str(in_path)) as fdoc, pikepdf.open(str(in_path), password=password) as pdf:
        if fdoc.is_encrypted and not fdoc.authenticate(password):
            raise PermissionError("Invalid or missing PDF password.")

        xobj_ref_counts = _count_xobject_refs(pdf)

        for idx, cls in enumerate(classifications):
            if token:
                token.check()

            route = _resolve_page_route(cls, settings)
            if route == "vector":
                vector_count += 1
                if progress_cb:
                    progress_cb(
                        0.10 + 0.55 * ((idx + 1) / total_pages),
                        f"Page {idx + 1}/{total_pages}: Keeping vector intact",
                    )
                continue

            fpage = fdoc[idx]
            ppage = pdf.pages[idx]
            dom_name, dom_xref, dom_objgen = _find_dominant_scan_xobject(fpage, ppage)

            if route in ("1bit", "1bit_ccitt"):
                if progress_cb:
                    progress_cb(
                        0.10 + 0.55 * ((idx + 1) / total_pages),
                        f"Page {idx + 1}/{total_pages}: Binarizing text scan ({settings.mono.text_dpi} DPI)...",
                    )
                pil_img = _extract_page_bitmap(fdoc, fpage, settings.mono.text_dpi, dom_xref)
                bin_res = binarize_image(
                    pil_img,
                    method=settings.mono.binarize_method,
                    fixed_threshold=settings.mono.fixed_threshold,
                    darkness_bias=settings.mono.darkness_bias,
                    background_normalize=settings.mono.background_normalize,
                    auto_despeckle=settings.mono.auto_despeckle,
                )
                bh, bw = bin_res.binary.shape[:2]
                ink_density = float(np.mean(bin_res.binary == 0))
                sparse_flag = cls.is_sparse_line_art or (ink_density < 0.015)
                if sparse_flag and cls.kind == PageKind.SCANNED_TEXT:
                    cls.is_sparse_line_art = True
                prepared_mono.append(
                    _PreparedMonoPage(
                        page_index=idx,
                        binary=bin_res.binary,
                        width=bw,
                        height=bh,
                        target_xobject_name=dom_name,
                        target_objgen=dom_objgen,
                        force_ccitt=(route == "1bit_ccitt"),
                        is_sparse_line_art=sparse_flag,
                    )
                )
            else:
                # Color or Grayscale Photo page -> Photo DPI + JPX or JPEG
                photo_count += 1
                codec_label = "JPX" if settings.mono.photo_codec == PhotoCodec.JPX else "JPEG"
                if progress_cb:
                    progress_cb(
                        0.10 + 0.55 * ((idx + 1) / total_pages),
                        f"Page {idx + 1}/{total_pages}: Encoding photo ({settings.mono.photo_dpi} DPI {codec_label})...",
                    )
                pil_img = _extract_page_bitmap(fdoc, fpage, settings.mono.photo_dpi, dom_xref)
                if route == "gray_photo":
                    pil_img = pil_img.convert("L")
                else:
                    pil_img = pil_img.convert("RGB")

                pw, ph = pil_img.size
                if settings.mono.photo_codec == PhotoCodec.JPX:
                    encoded = encode_jpx_bytes(pil_img, settings.mono.photo_quality)
                    flt_name = pikepdf.Name("/JPXDecode")
                else:
                    encoded = encode_jpeg_bytes(pil_img, settings.mono.photo_quality)
                    flt_name = pikepdf.Name("/DCTDecode")

                if dom_name is not None:
                    img_stream = _get_or_clone_page_xobject(pdf, ppage, dom_name, xobj_ref_counts)
                    _write_encoded_raster_to_xobject(img_stream, encoded, pw, ph, pil_img.mode, flt_name)
                else:
                    new_stream = pikepdf.Stream(pdf, b"")
                    _write_encoded_raster_to_xobject(new_stream, encoded, pw, ph, pil_img.mode, flt_name)
                    _install_composite_page_image(pdf, ppage, new_stream)

        # Route prepared 1-bit pages intelligently between JBIG2 and CCITT Group 4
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

            # In AUTO mode, a single binarized page does not benefit from multi-page JBIG2 symbol
            # dictionaries (and CCITT G4 is 100% lossless with universal compatibility).
            if mono_codec == MonoCodec.AUTO and len(jbig2_bucket) == 1:
                ccitt_bucket.extend(jbig2_bucket)
                jbig2_bucket.clear()

            if (
                not (jbig2_info.available and jbig2_info.path)
                and mono_codec in (MonoCodec.AUTO, MonoCodec.JBIG2)
                and any(not p.force_ccitt for p in ccitt_bucket)
            ):
                warnings.append(
                    "jbig2enc was not found; encoded 1-bit text pages with CCITT Group 4 (/CCITTFaxDecode). "
                    "Configure jbig2.exe in Settings for JBIG2 symbol-dictionary compression."
                )
            elif not pdf_supports_jbig2 and mono_codec == MonoCodec.JBIG2:
                warnings.append(
                    f"Target PDF version {settings.structure.target_pdf_version} is < 1.4 (JBIG2 requires PDF 1.4+); "
                    "encoded 1-bit pages with CCITT Group 4 (/CCITTFaxDecode)."
                )

            # Encode CCITT Group 4 bucket
            if ccitt_bucket:
                if progress_cb:
                    progress_cb(
                        0.70,
                        f"Encoding {len(ccitt_bucket)} 1-bit page(s) with CCITT Group 4...",
                    )
                _apply_ccitt_chunk(pdf, ccitt_bucket, xobj_ref_counts, token)
                for prep in ccitt_bucket:
                    classifications[prep.page_index].resolved_1bit_codec = "ccitt"
                ccitt_pages_encoded += len(ccitt_bucket)

            # Encode JBIG2 bucket in chunks (with lossless size shootout against CCITT G4 in AUTO mode)
            if jbig2_bucket and jbig2_info.path:
                chunk_size = max(1, int(settings.mono.jbig2_chunk_size))
                for start in range(0, len(jbig2_bucket), chunk_size):
                    if token:
                        token.check()
                    chunk = jbig2_bucket[start : start + chunk_size]
                    if progress_cb:
                        progress_cb(
                            0.72 + 0.14 * (min(start + chunk_size, len(jbig2_bucket)) / len(jbig2_bucket)),
                            f"Encoding JBIG2 chunk ({start + 1}-{start + len(chunk)} of {len(jbig2_bucket)} text pages)...",
                        )
                    try:
                        streams, globals_bytes = encode_jbig2_chunk(
                            [p.binary for p in chunk],
                            jbig2_exe=jbig2_info.path,
                            mode=settings.mono.jbig2_mode,
                            threshold=settings.mono.jbig2_threshold,
                            token=token,
                        )
                        # In AUTO + LOSSLESS JBIG2 mode, compare each page against CCITT G4 and pick smaller!
                        compare_ccitt = (
                            mono_codec == MonoCodec.AUTO
                            and settings.mono.jbig2_mode == JBIG2Mode.LOSSLESS
                            and globals_bytes is None
                        )
                        globals_ref = (
                            pdf.make_indirect(pikepdf.Stream(pdf, globals_bytes))
                            if globals_bytes is not None
                            else None
                        )
                        for prep, jb_bytes in zip(chunk, streams):
                            ppage = pdf.pages[prep.page_index]
                            if compare_ccitt:
                                g4_bytes, black_is_1 = encode_ccitt_g4_stream(prep.binary)
                                if len(g4_bytes) <= len(jb_bytes):
                                    if prep.target_xobject_name is not None:
                                        img_stream = _get_or_clone_page_xobject(
                                            pdf, ppage, prep.target_xobject_name, xobj_ref_counts
                                        )
                                        _write_ccitt_to_xobject(
                                            img_stream, g4_bytes, prep.width, prep.height, black_is_1
                                        )
                                    else:
                                        new_stream = pikepdf.Stream(pdf, b"")
                                        _write_ccitt_to_xobject(
                                            new_stream, g4_bytes, prep.width, prep.height, black_is_1
                                        )
                                        _install_composite_page_image(pdf, ppage, new_stream)
                                    classifications[prep.page_index].resolved_1bit_codec = "ccitt"
                                    ccitt_pages_encoded += 1
                                    continue

                            if prep.target_xobject_name is not None:
                                img_stream = _get_or_clone_page_xobject(
                                    pdf, ppage, prep.target_xobject_name, xobj_ref_counts
                                )
                                _write_jbig2_to_xobject(img_stream, jb_bytes, prep.width, prep.height, globals_ref)
                            else:
                                new_stream = pikepdf.Stream(pdf, b"")
                                _write_jbig2_to_xobject(new_stream, jb_bytes, prep.width, prep.height, globals_ref)
                                _install_composite_page_image(pdf, ppage, new_stream)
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

        # Aggressive bloat cleanup (/PieceInfo, orphan pruning, XObject dedup, PDF 1.5+ object streams)
        if progress_cb:
            progress_cb(0.88, "Stripping /PieceInfo & optimizing PDF structure...")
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
    msg = (
        f"Acrobat-Max: {vector_count} vector, {len(prepared_mono)} 1-bit ({codec_summary}), "
        f"{photo_count} photo ({photo_lbl})."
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


def _apply_ccitt_chunk(
    pdf: pikepdf.Pdf,
    chunk: list[_PreparedMonoPage],
    xobj_ref_counts: dict[tuple[int, int], int],
    token: CancellationToken | None,
) -> None:
    for prep in chunk:
        if token:
            token.check()
        g4_bytes, black_is_1 = encode_ccitt_g4_stream(prep.binary)
        ppage = pdf.pages[prep.page_index]
        if prep.target_xobject_name is not None:
            img_stream = _get_or_clone_page_xobject(
                pdf, ppage, prep.target_xobject_name, xobj_ref_counts
            )
            _write_ccitt_to_xobject(img_stream, g4_bytes, prep.width, prep.height, black_is_1)
        else:
            new_stream = pikepdf.Stream(pdf, b"")
            _write_ccitt_to_xobject(new_stream, g4_bytes, prep.width, prep.height, black_is_1)
            _install_composite_page_image(pdf, ppage, new_stream)


def compress_single_page_preview(
    input_path: str | Path,
    page_index: int,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    token: CancellationToken | None = None,
) -> tuple[bytes, PageClassification | None, int, int]:
    """Compress ONLY `page_index` into an in-memory 1-page PDF for fast (<1-2s) visual tuning.

    Returns:
        (compressed_single_page_pdf_bytes, page_classification, single_page_orig_bytes, single_page_comp_bytes)
    """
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
        # Extract only the target page using pikepdf so its XObjects and OCR layer stay exact
        with pikepdf.open(str(in_path), password=password) as src_pdf:
            if page_index < 0 or page_index >= len(src_pdf.pages):
                raise IndexError(f"Page index {page_index} out of range.")
            one = pikepdf.new()
            one.pages.append(src_pdf.pages[page_index])
            one.save(str(src_single))

        orig_single_bytes = src_single.stat().st_size

        # Remap page_override for page_index -> 0 in the 1-page PDF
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
