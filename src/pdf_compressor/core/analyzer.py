"""PDF object-graph size breakdown analyzer and intelligent page classifier."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import fitz
import numpy as np
import pikepdf

from pdf_compressor.core.binarize import (
    estimate_background_nonuniformity,
    normalize_background_color,
    to_grayscale,
)
from pdf_compressor.core.models import (
    BREAKDOWN_CATEGORIES,
    PageClassification,
    PageKind,
    PageOverride,
    SizeBreakdown,
)


def _obj_key(obj: Any) -> tuple[int, int] | None:
    """Return `(objnum, gen)` if `obj` is an indirect pikepdf object, else None."""
    try:
        if isinstance(obj, pikepdf.Object) and obj.is_indirect:
            return tuple(obj.objgen)
    except Exception:
        return None
    return None


def _estimate_object_bytes(obj: pikepdf.Object) -> int:
    """Estimate serialized byte contribution of a single indirect PDF object."""
    try:
        if isinstance(obj, pikepdf.Stream):
            raw = obj.read_raw_bytes()
            dict_est = len(bytes(obj.stream_dict.unparse(resolved=True))) if hasattr(obj, "stream_dict") else 48
            return len(raw) + dict_est + 24
        return len(bytes(obj.unparse(resolved=True))) + 16
    except Exception:
        try:
            return len(str(obj).encode("utf-8", errors="ignore")) + 16
        except Exception:
            return 32


def _collect_subtree(
    obj: Any,
    category: str,
    categories: dict[str, int],
    visited: set[tuple[int, int]],
    depth: int = 0,
) -> None:
    """Walk an object subgraph and attribute each unvisited indirect object to `category`."""
    if depth > 24:
        return

    # Never cross into Page / Pages / Catalog dictionaries (e.g. via /Link /Dest or /A /D)
    if isinstance(obj, pikepdf.Dictionary):
        obj_type = str(obj.get("/Type", ""))
        if obj_type in ("/Page", "/Pages", "/Catalog"):
            return

    key = _obj_key(obj)
    if key is not None:
        if key in visited:
            return
        visited.add(key)
        categories[category] = categories.get(category, 0) + _estimate_object_bytes(obj)

    if isinstance(obj, pikepdf.Stream):
        sdict = obj.stream_dict
        for k, v in sdict.items():
            if str(k) in ("/Parent", "/P", "/Pg"):
                continue
            _collect_subtree(v, category, categories, visited, depth + 1)
    elif isinstance(obj, pikepdf.Dictionary):
        for k, v in obj.items():
            if str(k) in ("/Parent", "/P", "/Pg", "/Prev", "/Next"):
                continue
            _collect_subtree(v, category, categories, visited, depth + 1)
    elif isinstance(obj, pikepdf.Array):
        for item in obj:
            _collect_subtree(item, category, categories, visited, depth + 1)


def _walk_for_piece_info(
    obj: Any,
    categories: dict[str, int],
    visited: set[tuple[int, int]],
    seen_containers: set[tuple[int, int]],
    depth: int = 0,
) -> bool:
    """Find and account for any `/PieceInfo` dictionaries anywhere in the document."""
    if depth > 20:
        return False
    found = False
    key = _obj_key(obj)
    if key is not None:
        if key in seen_containers:
            return False
        seen_containers.add(key)

    d: pikepdf.Dictionary | None = None
    if isinstance(obj, pikepdf.Stream):
        d = obj.stream_dict
    elif isinstance(obj, pikepdf.Dictionary):
        d = obj

    if d is not None:
        for k, v in d.items():
            ks = str(k)
            if ks in ("/Parent", "/P", "/Prev", "/Next"):
                continue
            if ks == "/PieceInfo":
                found = True
                _collect_subtree(v, "Private App Data (/PieceInfo)", categories, visited)
            else:
                if _walk_for_piece_info(v, categories, visited, seen_containers, depth + 1):
                    found = True
    elif isinstance(obj, pikepdf.Array):
        for item in obj:
            if _walk_for_piece_info(item, categories, visited, seen_containers, depth + 1):
                found = True
    return found


def analyze_size_breakdown(
    pdf_path: str | Path,
    password: str = "",
    classify_pages: bool = True,
    halftone_protection: float = 0.55,
    max_classify_pages: int | None = None,
) -> SizeBreakdown:
    """Analyze a PDF's byte breakdown without double-counting shared indirect objects.

    Gracefully handles encrypted or malformed PDFs without raising unhandled exceptions.
    """
    path = Path(pdf_path)
    file_size = path.stat().st_size if path.exists() else 0
    categories = {cat: 0 for cat in BREAKDOWN_CATEGORIES}

    try:
        pdf = pikepdf.open(str(path), password=password)
    except pikepdf.PasswordError:
        return SizeBreakdown(
            file_path=str(path),
            file_size=file_size,
            page_count=0,
            categories=categories,
            encrypted=True,
            error="Password required to analyze encrypted PDF.",
        )
    except Exception as exc:
        return SizeBreakdown(
            file_path=str(path),
            file_size=file_size,
            page_count=0,
            categories=categories,
            error=f"Malformed or unreadable PDF: {exc}",
        )

    visited: set[tuple[int, int]] = set()
    has_piece_info = False
    struct_tree_bytes = 0

    with pdf:
        page_count = len(pdf.pages)
        root = pdf.Root

        # 1. Private App Data (/PieceInfo) first so it's cleanly separated
        has_piece_info = _walk_for_piece_info(root, categories, visited, set())

        # 2. Metadata / XMP & DocInfo
        if "/Metadata" in root:
            _collect_subtree(root["/Metadata"], "Metadata/XMP", categories, visited)
        if "/Info" in pdf.trailer:
            _collect_subtree(pdf.trailer["/Info"], "Metadata/XMP", categories, visited)

        # 3. Embedded files
        names = root.get("/Names")
        if isinstance(names, pikepdf.Dictionary) and "/EmbeddedFiles" in names:
            _collect_subtree(names["/EmbeddedFiles"], "Embedded Files", categories, visited)
        if "/AF" in root:
            _collect_subtree(root["/AF"], "Embedded Files", categories, visited)

        # 4. AcroForm
        if "/AcroForm" in root:
            _collect_subtree(root["/AcroForm"], "Annotations/Forms", categories, visited)

        # 5. Per-page traversal: Images, Fonts, Content Streams, Annotations, Metadata, Thumbnails
        for page in pdf.pages:
            p_obj = page.obj
            if "/Metadata" in p_obj:
                _collect_subtree(p_obj["/Metadata"], "Metadata/XMP", categories, visited)
            if "/Thumb" in p_obj:
                _collect_subtree(p_obj["/Thumb"], "Images", categories, visited)
            if "/Annots" in p_obj:
                _collect_subtree(p_obj["/Annots"], "Annotations/Forms", categories, visited)
            if "/Contents" in p_obj:
                _collect_subtree(p_obj["/Contents"], "Page Content Streams", categories, visited)

            resources = p_obj.get("/Resources")
            if isinstance(resources, pikepdf.Dictionary):
                _classify_resources(resources, categories, visited)

        # 5b. Measure /StructTreeRoot accessibility tree overhead (after page resources so pages aren't swallowed)
        if "/StructTreeRoot" in root:
            before_struct = categories.get("Structure/Other", 0)
            _collect_subtree(root["/StructTreeRoot"], "Structure/Other", categories, visited)
            struct_tree_bytes = max(0, categories.get("Structure/Other", 0) - before_struct)

        # 6. Sweep every remaining indirect object in the PDF so no byte is missed and none double-counted
        object_count = 0
        for obj in pdf.objects:
            object_count += 1
            key = _obj_key(obj)
            if key is None or key in visited:
                continue
            cat = _infer_object_category(obj)
            visited.add(key)
            categories[cat] = categories.get(cat, 0) + _estimate_object_bytes(obj)

    # Account for cross-reference table / PDF header / object stream container overhead
    categorized = sum(categories.values())
    if file_size > categorized:
        categories["Structure/Other"] += file_size - categorized

    classifications: list[PageClassification] = []
    if classify_pages and page_count > 0:
        try:
            classifications = classify_document(
                path,
                password=password,
                halftone_protection=halftone_protection,
                max_pages=max_classify_pages,
            )
        except Exception:
            classifications = []

    rec = _build_recommendation(
        file_size,
        categories,
        has_piece_info,
        classifications,
        struct_tree_bytes=struct_tree_bytes,
    )

    return SizeBreakdown(
        file_path=str(path),
        file_size=file_size,
        page_count=page_count,
        categories=categories,
        object_count=object_count,
        struct_tree_bytes=struct_tree_bytes,
        has_piece_info=has_piece_info,
        page_classifications=classifications,
        recommendation=rec,
    )


def _classify_resources(
    resources: pikepdf.Dictionary,
    categories: dict[str, int],
    visited: set[tuple[int, int]],
    depth: int = 0,
) -> None:
    if depth > 8:
        return
    fonts = resources.get("/Font")
    if isinstance(fonts, pikepdf.Dictionary):
        for _, fobj in fonts.items():
            _collect_subtree(fobj, "Fonts", categories, visited)

    xobjs = resources.get("/XObject")
    if isinstance(xobjs, pikepdf.Dictionary):
        for _, xobj in xobjs.items():
            if isinstance(xobj, pikepdf.Stream):
                subtype = str(xobj.stream_dict.get("/Subtype", ""))
                if subtype == "/Image":
                    _collect_subtree(xobj, "Images", categories, visited)
                elif subtype == "/Form":
                    key = _obj_key(xobj)
                    if key is not None and key not in visited:
                        visited.add(key)
                        categories["Page Content Streams"] += _estimate_object_bytes(xobj)
                    sub_res = xobj.stream_dict.get("/Resources")
                    if isinstance(sub_res, pikepdf.Dictionary):
                        _classify_resources(sub_res, categories, visited, depth + 1)
                    if "/PieceInfo" in xobj.stream_dict:
                        _collect_subtree(
                            xobj.stream_dict["/PieceInfo"],
                            "Private App Data (/PieceInfo)",
                            categories,
                            visited,
                        )


def _infer_object_category(obj: pikepdf.Object) -> str:
    """Fallback category inference for indirect objects not directly reached from page roots."""
    d: pikepdf.Dictionary | None = None
    if isinstance(obj, pikepdf.Stream):
        d = obj.stream_dict
    elif isinstance(obj, pikepdf.Dictionary):
        d = obj

    if d is not None:
        subtype = str(d.get("/Subtype", ""))
        otype = str(d.get("/Type", ""))
        if subtype == "/Image":
            return "Images"
        if otype in ("/Font", "/FontDescriptor", "/CMap") or "/FontFile" in d or "/FontFile2" in d or "/FontFile3" in d:
            return "Fonts"
        if subtype == "/XML" or otype == "/Metadata":
            return "Metadata/XMP"
        if otype == "/Filespec" or subtype == "/EmbeddedFile":
            return "Embedded Files"
        if otype == "/Annot" or "/FT" in d:
            return "Annotations/Forms"
    return "Structure/Other"


def _build_recommendation(
    file_size: int,
    categories: dict[str, int],
    has_piece_info: bool,
    classifications: list[PageClassification],
    *,
    struct_tree_bytes: int = 0,
) -> str:
    if file_size <= 0:
        return "Empty PDF file."
    total = max(file_size, sum(categories.values()), 1)
    img_pct = (categories.get("Images", 0) / total) * 100.0
    piece_pct = (categories.get("Private App Data (/PieceInfo)", 0) / total) * 100.0
    font_pct = (categories.get("Fonts", 0) / total) * 100.0
    struct_pct = (struct_tree_bytes / total) * 100.0

    text_scans = sum(1 for c in classifications if c.kind == PageKind.SCANNED_TEXT)
    mixed_scans = sum(1 for c in classifications if c.kind == PageKind.MIXED_SCAN)
    photo_pages = sum(
        1 for c in classifications if c.kind in (PageKind.COLOR_PHOTO, PageKind.GRAYSCALE_PHOTO)
    )
    vector_pages = sum(1 for c in classifications if c.kind == PageKind.BORN_DIGITAL)

    hints: list[str] = []
    if piece_pct >= 10.0:
        hints.append(
            f"Private app data (/PieceInfo) uses {piece_pct:.0f}% of this file — stripping it alone saves significant space."
        )
    if struct_pct >= 12.0:
        hints.append(
            f"Tagged structure tree (/StructTreeRoot) uses {struct_pct:.0f}% — enabling 'Strip structure tags' in Cleanup will cut substantial overhead."
        )
    if img_pct >= 55.0 and (text_scans > 0 or mixed_scans > 0):
        mixed_note = f" and {mixed_scans} mixed text+graphic page(s) (Hybrid MRC)" if mixed_scans > 0 else ""
        hints.append(
            f"Images make up {img_pct:.0f}% of this file ({text_scans} text scan(s){mixed_note}) — "
            "try Acrobat-Style Maximum Compression."
        )
    elif img_pct >= 60.0 and photo_pages > 0:
        hints.append(
            f"Images make up {img_pct:.0f}% of this file ({photo_pages} photo/continuous-tone page(s)) — "
            "try Ebook / Balanced or Acrobat-Style Maximum (JPEG 2000)."
        )
    elif vector_pages > 0 and img_pct < 25.0:
        if font_pct >= 40.0:
            hints.append(
                f"Mostly born-digital vector pages with {font_pct:.0f}% fonts — try Lossless Optimize or Ebook (font subsetting)."
            )
        else:
            hints.append(
                "Mostly born-digital vector content — Lossless Optimize will shrink structure with zero quality loss."
            )
    elif has_piece_info:
        hints.append("Contains /PieceInfo private application data that can be safely stripped.")

    return " ".join(hints) if hints else "Standard optimization (Ebook / Balanced) is recommended."


def _page_has_invisible_ocr(page: fitz.Page) -> tuple[bool, bool]:
    """Detect whether a page contains visible text and/or invisible OCR text (Tr 3).

    Returns:
        (has_visible_text, has_invisible_ocr_text)
    """
    has_visible = False
    has_invisible = False
    try:
        # Check rawdict spans for render mode 3 (invisible text) or general text presence
        text = page.get_text("text").strip()
        if not text:
            return False, False

        # Inspect content stream for `3 Tr` (invisible text rendering mode)
        raw_stream = page.read_contents()
        has_tr3 = b"3 Tr" in raw_stream or b"3\nTr" in raw_stream or b"3\rTr" in raw_stream
        has_tr0 = b"0 Tr" in raw_stream or b"0\nTr" in raw_stream

        if has_tr3 and not has_tr0:
            has_invisible = True
        elif has_tr3:
            # Mixed stream: check trace via textpage/rawdict or assume OCR overlay if large scan present
            has_invisible = True
            has_visible = True
        else:
            has_visible = True
    except Exception:
        pass
    return has_visible, has_invisible


def _measure_page_image_metrics(
    rgb: np.ndarray,
) -> tuple[float, float, float, float, bool, float, float, float]:
    """Analyze a rendered page bitmap for aged-paper-robust color, halftone/midtone, bg variance, and mixed regions.

    Returns:
        (color_ratio, halftone_score, bg_variance, bimodal_score, is_sparse_line_art,
         paper_ratio, text_tile_ratio, visual_tile_ratio)
    """
    # Normalize aged/yellowed paper tint BEFORE measuring saturation!
    norm_rgb, _ = normalize_background_color(rgb)
    r = norm_rgb[..., 0].astype(np.float32)
    g = norm_rgb[..., 1].astype(np.float32)
    b = norm_rgb[..., 2].astype(np.float32)

    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    chroma = cmax - cmin
    lum = 0.299 * r + 0.587 * g + 0.114 * b

    # True chromatic pixel: significant chroma after paper-tint removal AND not near-black noise
    # Requiring chroma > 32 and saturation > 0.22 filters out scanner RGB channel fringe & yellowed paper.
    sat = np.where(cmax > 1.0, chroma / np.maximum(cmax, 1.0), 0.0)
    chromatic = (chroma > 34.0) & (sat > 0.22) & (cmax > 45.0)
    color_ratio = float(np.mean(chromatic))

    # Neutral bright paper ratio (after aged-paper normalization)
    paper_mask_full = (lum > 205.0) & (~chromatic)
    paper_ratio = float(np.mean(paper_mask_full))

    # Background nonuniformity on raw grayscale
    gray_raw = to_grayscale(rgb)
    bg_var = estimate_background_nonuniformity(gray_raw)

    # Compute local mid-tone / continuous-tone photo density on normalized luminance
    h, w = lum.shape
    stride = max(1, w // 260)
    small = lum[::stride, ::stride]
    chrom_small = chromatic[::stride, ::stride]
    sh, sw = small.shape

    mid_mask = (small >= 65.0) & (small <= 205.0)
    text_tile_ratio = 0.0
    visual_tile_ratio = 0.0

    if sh >= 8 and sw >= 8:
        gx = np.abs(np.diff(small, axis=1, prepend=small[:, :1]))
        gy = np.abs(np.diff(small, axis=0, prepend=small[:1, :]))
        grad = np.maximum(gx, gy)
        smooth_mid = mid_mask & (grad < 28.0)

        tile = max(6, min(14, min(sh, sw) // 20))
        ty = sh // tile
        tx = sw // tile
        photo_tiles = 0
        total_tiles = max(1, ty * tx)
        if ty > 0 and tx > 0:
            cropped = small[: ty * tile, : tx * tile].reshape(ty, tile, tx, tile)
            sm_crop = smooth_mid[: ty * tile, : tx * tile].reshape(ty, tile, tx, tile)
            ch_crop = chrom_small[: ty * tile, : tx * tile].reshape(ty, tile, tx, tile)
            tile_smooth_mid = np.mean(sm_crop, axis=(1, 3))
            tile_chroma_frac = np.mean(ch_crop, axis=(1, 3))
            tile_mean = np.mean(cropped, axis=(1, 3))
            tile_std = np.std(cropped, axis=(1, 3))

            tile_dark_frac = np.mean(cropped < 110.0, axis=(1, 3))
            tile_light_frac = np.mean(cropped > 200.0, axis=(1, 3))
            dx = np.abs(np.diff(cropped, axis=3))
            dy = np.abs(np.diff(cropped, axis=1))
            hf_activity = (np.mean(dx > 35.0, axis=(1, 3)) + np.mean(dy > 35.0, axis=(1, 3))) * 0.5
            is_continuous_tile = tile_smooth_mid >= 0.40
            is_halftone_tile = (
                (tile_mean >= 75.0)
                & (tile_mean <= 195.0)
                & (tile_std >= 25.0)
                & (np.mean(cropped < 90.0, axis=(1, 3)) >= 0.15)
                & (np.mean(cropped > 180.0, axis=(1, 3)) >= 0.15)
                & (hf_activity >= 0.28)
            )
            is_photo_tile = is_continuous_tile | is_halftone_tile
            photo_tiles = int(np.count_nonzero(is_photo_tile))

            # Clean bimodal text tile: white paper background, dark crisp strokes, low smooth-midtone, low color
            is_text_tile = (
                (tile_light_frac >= 0.48)
                & (tile_dark_frac >= 0.025)
                & (tile_dark_frac <= 0.48)
                & (tile_smooth_mid < 0.24)
                & (tile_chroma_frac < 0.05)
                & (~is_photo_tile)
            )
            is_visual_tile = is_photo_tile | (tile_chroma_frac >= 0.06)
            text_tile_ratio = int(np.count_nonzero(is_text_tile)) / float(total_tiles)
            visual_tile_ratio = int(np.count_nonzero(is_visual_tile)) / float(total_tiles)

        smooth_mid_ratio = float(np.mean(smooth_mid))
        photo_tile_ratio = photo_tiles / float(total_tiles)
        halftone_score = float(np.clip(max(smooth_mid_ratio * 2.2, photo_tile_ratio * 1.4), 0.0, 1.0))
    else:
        halftone_score = 0.0

    # Bimodal score: fraction of pixels cleanly in paper (>205) or ink (<80)
    bimodal_score = float(np.mean((small > 205.0) | (small < 80.0)))

    ink = small < 140.0
    ink_ratio = float(np.mean(ink))
    is_sparse_line_art = False
    if ink_ratio < 0.018:
        is_sparse_line_art = True
    elif ink_ratio < 0.08 and sh >= 16 and sw >= 16:
        row_transitions = np.sum(ink[:, 1:] != ink[:, :-1], axis=1)
        active_rows = np.any(ink, axis=1)
        if np.any(active_rows):
            mean_trans = float(np.mean(row_transitions[active_rows]))
            if mean_trans < 14.0:
                is_sparse_line_art = True

    return (
        color_ratio,
        halftone_score,
        bg_var,
        bimodal_score,
        is_sparse_line_art,
        paper_ratio,
        text_tile_ratio,
        visual_tile_ratio,
    )


def classify_page(
    doc: fitz.Document,
    page_index: int,
    halftone_protection: float = 0.55,
    override: PageOverride = PageOverride.AUTO,
) -> PageClassification:
    """Classify a single PDF page as Born-Digital Vector, Scanned Text, Grayscale Photo, or Color Photo."""
    page = doc[page_index]
    rect = page.rect
    page_area = max(1.0, rect.width * rect.height)

    images = page.get_images(full=True)
    img_infos = page.get_image_info(xrefs=True)
    drawings = page.get_drawings()
    has_visible_text, has_invisible_ocr = _page_has_invisible_ocr(page)

    # Calculate max & total image coverage and effective DPI
    covered_area = 0.0
    max_single_coverage = 0.0
    effective_dpi = 0.0
    for info in img_infos:
        bbox = fitz.Rect(info["bbox"]) & rect
        if bbox.is_empty:
            continue
        area = bbox.width * bbox.height
        cov = area / page_area
        covered_area += cov
        if cov > max_single_coverage:
            max_single_coverage = cov
            iw = info.get("width", 0)
            ih = info.get("height", 0)
            if bbox.width > 1.0 and bbox.height > 1.0 and iw > 0 and ih > 0:
                effective_dpi = max(iw / (bbox.width / 72.0), ih / (bbox.height / 72.0))

    covered_area = min(1.0, covered_area)
    is_full_scan = covered_area >= 0.65 and not (has_visible_text and not has_invisible_ocr)

    # True born-digital vector page: no dominant full-page scan bitmap, OR visible vector text with small embedded graphics
    if not is_full_scan:
        if len(images) == 0 or (has_visible_text and covered_area < 0.65) or (len(drawings) > 5 and covered_area < 0.5):
            return PageClassification(
                page_index=page_index,
                kind=PageKind.BORN_DIGITAL,
                confidence=0.95,
                effective_dpi=effective_dpi,
                is_scanned=False,
                has_ocr_text=has_invisible_ocr,
                image_count=len(images),
                reason=(
                    f"Born-digital vector page ({len(images)} image(s), "
                    f"{covered_area * 100:.0f}% image coverage)."
                ),
                applied_override=override,
            )

    # Render page at lightweight classification DPI (~72-96 DPI) for pixel analysis
    cls_dpi = 90
    pix = page.get_pixmap(dpi=cls_dpi, colorspace=fitz.csRGB, alpha=False)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

    (
        color_ratio,
        halftone_score,
        bg_var,
        bimodal_score,
        is_sparse_line_art,
        paper_ratio,
        text_tile_ratio,
        visual_tile_ratio,
    ) = _measure_page_image_metrics(rgb)

    # Halftone & photo protection threshold derived from user slider [0.0..1.0]
    # Higher slider = lower threshold = easier to protect photos from 1-bit conversion
    hp = float(np.clip(halftone_protection, 0.0, 1.0))
    photo_threshold = 0.28 - hp * 0.22  # at 0.55 -> ~0.16; at 1.0 -> 0.06; at 0.0 -> 0.28
    color_threshold = 0.045 - hp * 0.025  # at 0.55 -> ~0.031

    has_color_or_photo = (color_ratio >= color_threshold) or (halftone_score >= photo_threshold)
    # Compound mixed scan: significant paper background + distinct bimodal text regions + localized color/photo
    is_compound_mixed = (
        has_color_or_photo
        and paper_ratio >= 0.36
        and text_tile_ratio >= 0.14
        and visual_tile_ratio <= 0.72
    )

    if is_compound_mixed:
        kind = PageKind.MIXED_SCAN
        conf = min(0.97, 0.70 + text_tile_ratio * 0.5)
        reason = (
            f"Compound mixed text + color/photo scan ({text_tile_ratio * 100:.0f}% text tiles, "
            f"color {color_ratio * 100:.1f}%, halftone {halftone_score:.2f}) -> Hybrid MRC."
        )
    elif color_ratio >= color_threshold:
        kind = PageKind.COLOR_PHOTO
        conf = min(0.99, 0.65 + color_ratio * 2.0)
        reason = f"True color content detected ({color_ratio * 100:.1f}% chromatic pixels after paper-tint normalization)."
    elif halftone_score >= photo_threshold:
        kind = PageKind.GRAYSCALE_PHOTO
        conf = min(0.98, 0.60 + halftone_score)
        reason = (
            f"Continuous-tone / halftone photo content protected "
            f"(score {halftone_score:.2f} >= threshold {photo_threshold:.2f})."
        )
    else:
        kind = PageKind.SCANNED_TEXT
        conf = min(0.98, max(0.65, bimodal_score))
        reason = (
            f"Scanned text/line-art page (bimodal {bimodal_score * 100:.0f}%, "
            f"color {color_ratio * 100:.1f}%, halftone {halftone_score:.2f})."
        )

    return PageClassification(
        page_index=page_index,
        kind=kind,
        confidence=conf,
        effective_dpi=effective_dpi,
        background_variance=bg_var,
        color_ratio=color_ratio,
        halftone_score=halftone_score,
        text_tile_ratio=text_tile_ratio,
        photo_tile_ratio=visual_tile_ratio,
        is_scanned=True,
        has_ocr_text=has_invisible_ocr,
        is_sparse_line_art=is_sparse_line_art and kind == PageKind.SCANNED_TEXT,
        image_count=len(images),
        reason=reason,
        applied_override=override,
    )


def classify_document(
    pdf_path: str | Path,
    password: str = "",
    halftone_protection: float = 0.55,
    overrides: dict[int, PageOverride] | None = None,
    max_pages: int | None = None,
) -> list[PageClassification]:
    """Classify all pages (or up to `max_pages`) of a PDF document."""
    results: list[PageClassification] = []
    ov_map = overrides or {}
    with fitz.open(str(pdf_path)) as doc:
        if doc.is_encrypted and not doc.authenticate(password):
            raise PermissionError("Invalid or missing PDF password.")
        count = len(doc) if max_pages is None else min(len(doc), max_pages)
        for idx in range(count):
            results.append(
                classify_page(
                    doc,
                    idx,
                    halftone_protection=halftone_protection,
                    override=ov_map.get(idx, PageOverride.AUTO),
                )
            )
    return results
