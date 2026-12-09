"""Sampled-page output file-size estimator for PDF Compressor.

Projects compressed PDF output size (point estimate, confidence range, and
per-category breakdown) before running a full compression job by:
1. Performing a fast pikepdf structural ownership scan separating page-unique
   payload from document-shared objects (fonts, shared XObjects, /PieceInfo,
   metadata, attachments, and structure overhead).
2. Running an exact dry-run when the document is small (<= `max_sample_pages`),
   or selecting a stratified sample of representative pages (by classification
   route for Acrobat-Max, and by page byte-size quantiles otherwise).
3. Compressing the sampled pages together in a single temporary PDF using the
   exact resolved engine (so multi-page JBIG2Globals, font subsetting, and
   shared XObjects behave realistically), then projecting per-stratum and
   document-level byte totals.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import fitz
import pikepdf

from pdf_compressor.core.analyzer import (
    _estimate_object_bytes,
    _infer_object_category,
    _obj_key,
    analyze_size_breakdown,
    classify_page,
)
from pdf_compressor.core.engine_acrobat_max import _resolve_page_route, compress_acrobat_max
from pdf_compressor.core.engine_gs import compress_ghostscript
from pdf_compressor.core.engine_py import compress_python
from pdf_compressor.core.models import (
    BREAKDOWN_CATEGORIES,
    CompressionSettings,
    EngineKind,
    FormHandling,
    ImageCodec,
    PageClassification,
    PageOverride,
    SizeEstimate,
    ToolPaths,
)
from pdf_compressor.core.tools import (
    CancellationToken,
    find_ghostscript,
    make_temp_pdf_path,
    safe_remove_path,
)

ProgressCallback = Callable[[float, str], None]

_SCALABLE_PAGE_CATS = ("Images", "Page Content Streams", "Annotations/Forms")
_FIXED_DPI_ROUTES = frozenset({"1bit", "1bit_ccitt", "mixed_mrc", "gray_photo", "color_photo"})

_ROUTE_LABELS: dict[str, str] = {
    "vector": "Vector",
    "1bit": "1-Bit Text (JBIG2/CCITT)",
    "1bit_ccitt": "1-Bit CCITT G4",
    "mixed_mrc": "Mixed Text+Color (Hybrid MRC)",
    "gray_photo": "Gray Photo",
    "color_photo": "Color Photo",
    "all": "All Pages",
}


@dataclass
class _PdfStructureScan:
    """Fast object-level ownership breakdown of a PDF."""

    file_size: int
    page_count: int
    page_unique_by_cat: list[dict[str, int]] = field(default_factory=list)
    shared_by_cat: dict[str, int] = field(default_factory=dict)
    doc_by_cat: dict[str, int] = field(default_factory=dict)
    jbig2_globals_bytes: int = 0
    jbig2_page_count: int = 0

    def page_unique_payload(self, page_index: int) -> int:
        cats = self.page_unique_by_cat[page_index]
        return sum(cats.get(c, 0) for c in _SCALABLE_PAGE_CATS)

    def total_category(self, category: str) -> int:
        return (
            self.doc_by_cat.get(category, 0)
            + self.shared_by_cat.get(category, 0)
            + sum(p.get(category, 0) for p in self.page_unique_by_cat)
        )


def _walk_collect_keys(
    obj: Any,
    category: str,
    obj_cat: dict[tuple[int, int], str],
    obj_size: dict[tuple[int, int], int],
    obj_pages: dict[tuple[int, int], set[int]],
    page_idx: int | None,
    seen_local: set[tuple[int, int]],
    jbig2_globals_keys: set[tuple[int, int]],
    depth: int = 0,
) -> None:
    """Walk an object subgraph recording size, category, and referencing page indices."""
    if depth > 22:
        return

    # Never cross into Page / Pages / Catalog dictionaries (e.g. via /Link /Dest or /A /D)
    if isinstance(obj, pikepdf.Dictionary):
        obj_type = str(obj.get("/Type", ""))
        if obj_type in ("/Page", "/Pages", "/Catalog"):
            return

    key = _obj_key(obj)
    if key is not None:
        if key in seen_local:
            return
        seen_local.add(key)
        if key not in obj_size:
            obj_size[key] = _estimate_object_bytes(obj)
        if key not in obj_cat:
            obj_cat[key] = category
        pages_set = obj_pages.setdefault(key, set())
        if page_idx is not None:
            pages_set.add(page_idx)

    d: pikepdf.Dictionary | None = None
    if isinstance(obj, pikepdf.Stream):
        d = obj.stream_dict
    elif isinstance(obj, pikepdf.Dictionary):
        d = obj

    if d is not None:
        # Detect JBIG2Globals stream reference on image XObjects
        if "/DecodeParms" in d:
            dp = d["/DecodeParms"]
            dp_dicts = list(dp) if isinstance(dp, pikepdf.Array) else [dp]
            for item in dp_dicts:
                if isinstance(item, pikepdf.Dictionary) and "/JBIG2Globals" in item:
                    gk = _obj_key(item["/JBIG2Globals"])
                    if gk is not None:
                        jbig2_globals_keys.add(gk)

        for k, v in d.items():
            ks = str(k)
            if ks in ("/Parent", "/P", "/Pg", "/Prev", "/Next"):
                continue
            sub_cat = "Private App Data (/PieceInfo)" if ks == "/PieceInfo" else category
            _walk_collect_keys(
                v,
                sub_cat,
                obj_cat,
                obj_size,
                obj_pages,
                page_idx,
                seen_local,
                jbig2_globals_keys,
                depth + 1,
            )
    elif isinstance(obj, pikepdf.Array):
        for item in obj:
            _walk_collect_keys(
                item,
                category,
                obj_cat,
                obj_size,
                obj_pages,
                page_idx,
                seen_local,
                jbig2_globals_keys,
                depth + 1,
            )


def _walk_page_resources(
    resources: pikepdf.Dictionary,
    obj_cat: dict[tuple[int, int], str],
    obj_size: dict[tuple[int, int], int],
    obj_pages: dict[tuple[int, int], set[int]],
    page_idx: int,
    seen_local: set[tuple[int, int]],
    jbig2_globals_keys: set[tuple[int, int]],
    depth: int = 0,
) -> bool:
    """Walk page `/Resources` categorizing Fonts, Images, and Form XObjects.

    Returns True if any JBIG2 image was encountered on this page.
    """
    if depth > 8:
        return False
    has_jbig2 = False

    fonts = resources.get("/Font")
    if isinstance(fonts, pikepdf.Dictionary):
        for _, fobj in fonts.items():
            _walk_collect_keys(
                fobj,
                "Fonts",
                obj_cat,
                obj_size,
                obj_pages,
                page_idx,
                seen_local,
                jbig2_globals_keys,
            )

    xobjs = resources.get("/XObject")
    if isinstance(xobjs, pikepdf.Dictionary):
        for _, xobj in xobjs.items():
            if isinstance(xobj, pikepdf.Stream):
                sdict = xobj.stream_dict
                subtype = str(sdict.get("/Subtype", ""))
                if subtype == "/Image":
                    flt = sdict.get("/Filter")
                    if flt is not None and "JBIG2Decode" in str(flt):
                        has_jbig2 = True
                    _walk_collect_keys(
                        xobj,
                        "Images",
                        obj_cat,
                        obj_size,
                        obj_pages,
                        page_idx,
                        seen_local,
                        jbig2_globals_keys,
                    )
                elif subtype == "/Form":
                    key = _obj_key(xobj)
                    if key is not None and key not in seen_local:
                        seen_local.add(key)
                        if key not in obj_size:
                            obj_size[key] = _estimate_object_bytes(xobj)
                        if key not in obj_cat:
                            obj_cat[key] = "Page Content Streams"
                        obj_pages.setdefault(key, set()).add(page_idx)
                    sub_res = sdict.get("/Resources")
                    if isinstance(sub_res, pikepdf.Dictionary):
                        if _walk_page_resources(
                            sub_res,
                            obj_cat,
                            obj_size,
                            obj_pages,
                            page_idx,
                            seen_local,
                            jbig2_globals_keys,
                            depth + 1,
                        ):
                            has_jbig2 = True
                    if "/PieceInfo" in sdict:
                        _walk_collect_keys(
                            sdict["/PieceInfo"],
                            "Private App Data (/PieceInfo)",
                            obj_cat,
                            obj_size,
                            obj_pages,
                            page_idx,
                            seen_local,
                            jbig2_globals_keys,
                        )
    return has_jbig2


def _scan_pdf_structure(pdf_path: Path, password: str = "") -> _PdfStructureScan:
    """Scan all indirect objects of `pdf_path` separating page-unique, shared, and doc-level bytes."""
    file_size = pdf_path.stat().st_size if pdf_path.exists() else 0
    obj_cat: dict[tuple[int, int], str] = {}
    obj_size: dict[tuple[int, int], int] = {}
    obj_pages: dict[tuple[int, int], set[int]] = {}
    jbig2_globals_keys: set[tuple[int, int]] = set()
    jbig2_page_count = 0

    with pikepdf.open(str(pdf_path), password=password) as pdf:
        page_count = len(pdf.pages)
        root = pdf.Root

        # 1. Document-level metadata, embedded files, AcroForm, root PieceInfo
        doc_seen: set[tuple[int, int]] = set()
        if "/PieceInfo" in root:
            _walk_collect_keys(
                root["/PieceInfo"],
                "Private App Data (/PieceInfo)",
                obj_cat,
                obj_size,
                obj_pages,
                None,
                doc_seen,
                jbig2_globals_keys,
            )
        if "/Metadata" in root:
            _walk_collect_keys(
                root["/Metadata"],
                "Metadata/XMP",
                obj_cat,
                obj_size,
                obj_pages,
                None,
                doc_seen,
                jbig2_globals_keys,
            )
        if "/Info" in pdf.trailer:
            _walk_collect_keys(
                pdf.trailer["/Info"],
                "Metadata/XMP",
                obj_cat,
                obj_size,
                obj_pages,
                None,
                doc_seen,
                jbig2_globals_keys,
            )
        names = root.get("/Names")
        if isinstance(names, pikepdf.Dictionary) and "/EmbeddedFiles" in names:
            _walk_collect_keys(
                names["/EmbeddedFiles"],
                "Embedded Files",
                obj_cat,
                obj_size,
                obj_pages,
                None,
                doc_seen,
                jbig2_globals_keys,
            )
        if "/AF" in root:
            _walk_collect_keys(
                root["/AF"],
                "Embedded Files",
                obj_cat,
                obj_size,
                obj_pages,
                None,
                doc_seen,
                jbig2_globals_keys,
            )
        if "/AcroForm" in root:
            _walk_collect_keys(
                root["/AcroForm"],
                "Annotations/Forms",
                obj_cat,
                obj_size,
                obj_pages,
                None,
                doc_seen,
                jbig2_globals_keys,
            )

        # 2. Per-page traversal (tracking which pages reference each indirect object)
        for idx, page in enumerate(pdf.pages):
            p_obj = page.obj
            seen_page: set[tuple[int, int]] = set()
            if "/PieceInfo" in p_obj:
                _walk_collect_keys(
                    p_obj["/PieceInfo"],
                    "Private App Data (/PieceInfo)",
                    obj_cat,
                    obj_size,
                    obj_pages,
                    idx,
                    seen_page,
                    jbig2_globals_keys,
                )
            if "/Metadata" in p_obj:
                _walk_collect_keys(
                    p_obj["/Metadata"],
                    "Metadata/XMP",
                    obj_cat,
                    obj_size,
                    obj_pages,
                    idx,
                    seen_page,
                    jbig2_globals_keys,
                )
            if "/Thumb" in p_obj:
                _walk_collect_keys(
                    p_obj["/Thumb"],
                    "Images",
                    obj_cat,
                    obj_size,
                    obj_pages,
                    idx,
                    seen_page,
                    jbig2_globals_keys,
                )
            if "/Annots" in p_obj:
                _walk_collect_keys(
                    p_obj["/Annots"],
                    "Annotations/Forms",
                    obj_cat,
                    obj_size,
                    obj_pages,
                    idx,
                    seen_page,
                    jbig2_globals_keys,
                )
            if "/Contents" in p_obj:
                _walk_collect_keys(
                    p_obj["/Contents"],
                    "Page Content Streams",
                    obj_cat,
                    obj_size,
                    obj_pages,
                    idx,
                    seen_page,
                    jbig2_globals_keys,
                )
            resources = p_obj.get("/Resources")
            if isinstance(resources, pikepdf.Dictionary):
                if _walk_page_resources(
                    resources,
                    obj_cat,
                    obj_size,
                    obj_pages,
                    idx,
                    seen_page,
                    jbig2_globals_keys,
                ):
                    jbig2_page_count += 1

        # 3. Sweep any remaining indirect objects not reached from document root or pages
        for obj in pdf.objects:
            key = _obj_key(obj)
            if key is None or key in obj_size:
                continue
            obj_size[key] = _estimate_object_bytes(obj)
            obj_cat[key] = _infer_object_category(obj)
            obj_pages.setdefault(key, set())

    page_unique_by_cat = [{cat: 0 for cat in BREAKDOWN_CATEGORIES} for _ in range(page_count)]
    shared_by_cat = {cat: 0 for cat in BREAKDOWN_CATEGORIES}
    doc_by_cat = {cat: 0 for cat in BREAKDOWN_CATEGORIES}
    jbig2_globals_bytes = 0

    for key, sz in obj_size.items():
        cat = obj_cat.get(key, "Structure/Other")
        if key in jbig2_globals_keys:
            jbig2_globals_bytes += sz
            # Keep JBIG2Globals separate from page-unique Images so it isn't multiplied per page
            continue
        pages = obj_pages.get(key, set())
        if len(pages) == 1:
            p_idx = next(iter(pages))
            page_unique_by_cat[p_idx][cat] = page_unique_by_cat[p_idx].get(cat, 0) + sz
        elif len(pages) >= 2:
            shared_by_cat[cat] = shared_by_cat.get(cat, 0) + sz
        else:
            doc_by_cat[cat] = doc_by_cat.get(cat, 0) + sz

    accounted = sum(obj_size.values())
    if file_size > accounted:
        doc_by_cat["Structure/Other"] += file_size - accounted

    return _PdfStructureScan(
        file_size=file_size,
        page_count=page_count,
        page_unique_by_cat=page_unique_by_cat,
        shared_by_cat=shared_by_cat,
        doc_by_cat=doc_by_cat,
        jbig2_globals_bytes=jbig2_globals_bytes,
        jbig2_page_count=jbig2_page_count,
    )


def _resolve_effective_engine(
    settings: CompressionSettings,
    tool_paths: ToolPaths | None,
) -> EngineKind:
    """Resolve `EngineKind.AUTO` identically to `worker.compress_pdf`."""
    if settings.engine in (EngineKind.ACROBAT_MAX, EngineKind.GHOSTSCRIPT, EngineKind.PYTHON):
        return settings.engine
    is_lossless = (not settings.images.enable_downsample) and settings.images.codec == ImageCodec.FLATE
    gs_avail = find_ghostscript(tool_paths.ghostscript_path if tool_paths else "").available
    if (
        not is_lossless
        and gs_avail
        and settings.images.codec not in (ImageCodec.JPX, ImageCodec.INDEXED_FLATE)
    ):
        return EngineKind.GHOSTSCRIPT
    return EngineKind.PYTHON


def _run_resolved_engine(
    engine: EngineKind,
    in_path: Path,
    out_path: Path,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None,
    password: str,
    token: CancellationToken | None,
    progress_cb: ProgressCallback | None = None,
) -> str:
    """Execute the resolved engine on `in_path` -> `out_path` and return the engine label."""
    if engine == EngineKind.ACROBAT_MAX:
        res = compress_acrobat_max(
            in_path,
            out_path,
            settings,
            tool_paths=tool_paths,
            password=password,
            token=token,
            progress_cb=progress_cb,
        )
        return res.engine_used or "acrobat_max"
    if engine == EngineKind.GHOSTSCRIPT:
        res = compress_ghostscript(
            in_path,
            out_path,
            settings,
            tool_paths=tool_paths,
            password=password,
            token=token,
            progress_cb=progress_cb,
        )
        return res.engine_used or "ghostscript"
    res = compress_python(
        in_path,
        out_path,
        settings,
        password=password,
        token=token,
        progress_cb=progress_cb,
    )
    return res.engine_used or "python"


def _pick_quantile_indices(candidates: list[int], count: int, scan: _PdfStructureScan) -> list[int]:
    """Pick `count` distinct page indices spread across quantiles of unique page payload size."""
    if count <= 0 or not candidates:
        return []
    ordered = sorted(candidates, key=lambda idx: (scan.page_unique_payload(idx), idx))
    n = len(ordered)
    if count >= n:
        return ordered
    chosen: list[int] = []
    used: set[int] = set()
    for r in range(count):
        pos = int(round(((r + 0.5) / count) * (n - 1)))
        pos = max(0, min(n - 1, pos))
        # Walk outward if collision
        offset = 0
        while pos in used and offset < n:
            offset += 1
            for cand_pos in (pos + offset, pos - offset):
                if 0 <= cand_pos < n and cand_pos not in used:
                    pos = cand_pos
                    break
        used.add(pos)
        chosen.append(ordered[pos])
    return sorted(chosen)


def _allocate_strata_samples(
    strata_candidates: dict[str, list[int]],
    strata_est_pages: dict[str, int],
    strata_est_bytes: dict[str, float],
    budget: int,
) -> dict[str, int]:
    """Allocate `budget` sample slots across non-empty page strata."""
    non_empty = [s for s, cands in strata_candidates.items() if cands]
    if not non_empty or budget <= 0:
        return {}

    # Order strata by estimated byte share descending
    non_empty.sort(key=lambda s: (strata_est_bytes.get(s, 0.0), strata_est_pages.get(s, 0)), reverse=True)
    alloc: dict[str, int] = {s: 0 for s in non_empty}
    remaining = budget

    # 1. Guarantee at least 1 sample per non-empty stratum (up to budget)
    for s in non_empty:
        if remaining <= 0:
            break
        alloc[s] = 1
        remaining -= 1

    # 2. If `1bit` stratum has >= 2 candidate pages, try to give it a 2nd sample so
    #    multi-page JBIG2Globals symbol dictionary sharing activates realistically.
    if remaining > 0 and "1bit" in alloc and alloc["1bit"] == 1 and len(strata_candidates["1bit"]) >= 2:
        alloc["1bit"] += 1
        remaining -= 1

    # 3. Distribute any remaining slots proportionally to estimated bytes
    while remaining > 0:
        eligible = [s for s in non_empty if alloc[s] < len(strata_candidates[s])]
        if not eligible:
            break
        # Pick stratum with highest (estimated bytes / (allocated + 0.5))
        best = max(
            eligible,
            key=lambda s: (strata_est_bytes.get(s, 1.0) / (alloc[s] + 0.5), strata_est_pages.get(s, 0)),
        )
        alloc[best] += 1
        remaining -= 1

    return {s: cnt for s, cnt in alloc.items() if cnt > 0}


def estimate_output_size(
    input_path: str | Path,
    settings: CompressionSettings,
    tool_paths: ToolPaths | None = None,
    password: str = "",
    *,
    max_sample_pages: int = 5,
    force_exact: bool = False,
    existing_classifications: dict[int, PageClassification] | None = None,
    token: CancellationToken | None = None,
    progress_cb: ProgressCallback | None = None,
) -> SizeEstimate:
    """Estimate compressed output file size via stratified sampled-page compression.

    For small PDFs (`page_count <= max_sample_pages`), runs an exact dry-run of the
    resolved engine into a temporary file. For larger PDFs, samples representative
    pages across document strata, compresses them together in one temporary PDF,
    and projects page-level + document-level byte totals with a confidence range.
    """
    t0 = time.perf_counter()
    in_path = Path(input_path)
    max_sample_pages = max(2, min(24, int(max_sample_pages)))

    if not in_path.is_file():
        return SizeEstimate(
            original_size=0,
            estimated_bytes=0,
            low_bytes=0,
            high_bytes=0,
            page_count=0,
            error=f"Input file not found: {in_path}",
            duration_sec=time.perf_counter() - t0,
        )

    orig_size = in_path.stat().st_size

    # Step 1: Validate PDF & run fast structural scan
    if progress_cb:
        progress_cb(0.08, "Scanning PDF structure...")
    if token:
        token.check()

    try:
        full_scan = _scan_pdf_structure(in_path, password=password)
    except pikepdf.PasswordError:
        return SizeEstimate(
            original_size=orig_size,
            estimated_bytes=0,
            low_bytes=0,
            high_bytes=0,
            page_count=0,
            error="Password required to estimate encrypted PDF.",
            duration_sec=time.perf_counter() - t0,
        )
    except Exception as exc:
        return SizeEstimate(
            original_size=orig_size,
            estimated_bytes=0,
            low_bytes=0,
            high_bytes=0,
            page_count=0,
            error=f"Unable to read PDF: {exc}",
            duration_sec=time.perf_counter() - t0,
        )

    total_pages = full_scan.page_count
    if total_pages <= 0:
        return SizeEstimate(
            original_size=orig_size,
            estimated_bytes=orig_size,
            low_bytes=orig_size,
            high_bytes=orig_size,
            page_count=0,
            error="PDF contains 0 pages.",
            duration_sec=time.perf_counter() - t0,
        )

    effective_engine = _resolve_effective_engine(settings, tool_paths)
    notes: list[str] = []
    if settings.target_size.enabled:
        notes.append(
            f"Target File-Size mode is enabled (<= {settings.target_size.target_mb:.2f} MB); "
            "estimate reflects your base settings before automatic DPI/quality search."
        )

    # ------------------------------------------------------------------
    # Case A: Small PDF -> Exact full-document dry-run
    # ------------------------------------------------------------------
    if force_exact or total_pages <= max_sample_pages:
        tmp_out = make_temp_pdf_path(prefix="pdfcomp_est_exact_")
        if token:
            token.register_temp(tmp_out)
        try:
            dry_cfg = settings.clone()
            dry_cfg.target_size.enabled = False
            if progress_cb:
                progress_cb(0.25, f"Running exact dry-run on all {total_pages} page(s)...")

            def _sub_prog(frac: float, msg: str) -> None:
                if progress_cb:
                    progress_cb(0.25 + 0.65 * frac, msg)

            engine_used = _run_resolved_engine(
                effective_engine,
                in_path,
                tmp_out,
                dry_cfg,
                tool_paths,
                password,
                token,
                progress_cb=_sub_prog,
            )
            if token:
                token.check()

            comp_size = tmp_out.stat().st_size
            out_bd = analyze_size_breakdown(tmp_out, classify_pages=False)
            cat_est = {cat: int(out_bd.categories.get(cat, 0)) for cat in BREAKDOWN_CATEGORIES}

            if comp_size >= orig_size:
                notes.append(
                    "Estimated output is not smaller than original; "
                    "with 'Keep original if larger' enabled, the original file will be preserved."
                )

            if progress_cb:
                progress_cb(1.0, "Exact estimate ready")

            return SizeEstimate(
                original_size=orig_size,
                estimated_bytes=comp_size,
                low_bytes=comp_size,
                high_bytes=comp_size,
                page_count=total_pages,
                sampled_pages=list(range(total_pages)),
                exact=True,
                engine_used=engine_used,
                duration_sec=time.perf_counter() - t0,
                stratum_summary={"All Pages (Exact)": total_pages},
                category_estimates=cat_est,
                notes=notes,
            )
        finally:
            if token:
                token.unregister_temp(tmp_out)
            safe_remove_path(tmp_out)

    # ------------------------------------------------------------------
    # Case B: Multi-page PDF -> Stratified sampled-page projection
    # ------------------------------------------------------------------
    if token:
        token.check()

    cls_map: dict[int, PageClassification] = dict(existing_classifications or {})
    strata_candidates: dict[str, list[int]] = {}
    strata_est_pages: dict[str, int] = {}
    strata_est_bytes: dict[str, float] = {}
    all_pages_classified = False

    if effective_engine == EngineKind.ACROBAT_MAX:
        # Classify all pages if <= 30, otherwise probe an evenly spaced spread of up to 24 pages
        if total_pages <= 30:
            probe_indices = list(range(total_pages))
            all_pages_classified = True
        else:
            probe_count = 24
            probe_indices = sorted(
                {int(round(i * (total_pages - 1) / (probe_count - 1))) for i in range(probe_count)}
            )
            # Include any pages with explicit user overrides so they're represented
            for ov_idx in settings.page_overrides:
                if 0 <= ov_idx < total_pages and ov_idx not in probe_indices:
                    probe_indices.append(ov_idx)
            probe_indices.sort()

        missing = [idx for idx in probe_indices if idx not in cls_map]
        if missing:
            if progress_cb:
                progress_cb(0.16, f"Classifying {len(missing)} probe page(s)...")
            with fitz.open(str(in_path)) as doc:
                if doc.is_encrypted and not doc.authenticate(password):
                    raise PermissionError("Invalid or missing PDF password.")
                for i, p_idx in enumerate(missing):
                    if token:
                        token.check()
                    cls_map[p_idx] = classify_page(
                        doc,
                        p_idx,
                        halftone_protection=settings.mono.halftone_protection,
                        override=settings.page_overrides.get(p_idx, PageOverride.AUTO),
                    )
                    if progress_cb and (i + 1) % 6 == 0:
                        progress_cb(0.16 + 0.14 * ((i + 1) / len(missing)), "Classifying pages...")

        for p_idx in probe_indices:
            route = _resolve_page_route(cls_map[p_idx], settings)
            strata_candidates.setdefault(route, []).append(p_idx)

        total_probe = max(1, len(probe_indices))
        if all_pages_classified:
            for route, idxs in strata_candidates.items():
                strata_est_pages[route] = len(idxs)
                strata_est_bytes[route] = float(sum(full_scan.page_unique_payload(i) for i in idxs))
        else:
            # Estimate total pages per stratum from probe proportions, keeping exact sum == total_pages
            raw_counts = {
                route: (len(idxs) / total_probe) * total_pages for route, idxs in strata_candidates.items()
            }
            floor_counts = {route: max(1, int(math.floor(val))) for route, val in raw_counts.items()}
            diff = total_pages - sum(floor_counts.values())
            if diff > 0:
                order = sorted(raw_counts, key=lambda r: raw_counts[r] - math.floor(raw_counts[r]), reverse=True)
                for i in range(diff):
                    floor_counts[order[i % len(order)]] += 1
            elif diff < 0:
                order = sorted(floor_counts, key=lambda r: floor_counts[r], reverse=True)
                for i in range(-diff):
                    r = order[i % len(order)]
                    if floor_counts[r] > 1:
                        floor_counts[r] -= 1
            strata_est_pages = floor_counts

            total_unique_payload = float(sum(full_scan.page_unique_payload(i) for i in range(total_pages)))
            raw_bytes: dict[str, float] = {}
            for route, idxs in strata_candidates.items():
                mean_p = sum(full_scan.page_unique_payload(i) for i in idxs) / max(1, len(idxs))
                raw_bytes[route] = strata_est_pages[route] * mean_p
            raw_sum = sum(raw_bytes.values())
            if raw_sum > 0 and total_unique_payload > 0:
                scale = total_unique_payload / raw_sum
                strata_est_bytes = {r: v * scale for r, v in raw_bytes.items()}
            else:
                strata_est_bytes = raw_bytes
    else:
        strata_candidates["all"] = list(range(total_pages))
        strata_est_pages["all"] = total_pages
        strata_est_bytes["all"] = float(sum(full_scan.page_unique_payload(i) for i in range(total_pages)))

    # Select stratified representative pages
    alloc = _allocate_strata_samples(strata_candidates, strata_est_pages, strata_est_bytes, max_sample_pages)
    sampled_by_stratum: dict[str, list[int]] = {}
    sampled_pages: list[int] = []
    for route, count in alloc.items():
        picks = _pick_quantile_indices(strata_candidates[route], count, full_scan)
        sampled_by_stratum[route] = picks
        sampled_pages.extend(picks)
    sampled_pages = sorted(set(sampled_pages))

    if not sampled_pages:
        sampled_pages = _pick_quantile_indices(list(range(total_pages)), min(max_sample_pages, total_pages), full_scan)
        sampled_by_stratum = {"all": sampled_pages}
        strata_est_pages = {"all": total_pages}
        strata_est_bytes = {"all": float(sum(full_scan.page_unique_payload(i) for i in range(total_pages)))}

    # Step 3: Build & compress the k-page sample PDF
    src_sample = make_temp_pdf_path(prefix="pdfcomp_est_in_")
    dst_sample = make_temp_pdf_path(prefix="pdfcomp_est_out_")
    if token:
        token.register_temp(src_sample)
        token.register_temp(dst_sample)

    try:
        if token:
            token.check()
        if progress_cb:
            progress_cb(
                0.35,
                f"Compressing {len(sampled_pages)} representative sample page(s) of {total_pages}...",
            )

        with pikepdf.open(str(in_path), password=password) as src_pdf:
            sample_pdf = pikepdf.new()
            for orig_idx in sampled_pages:
                sample_pdf.pages.append(src_pdf.pages[orig_idx])
            sample_pdf.save(str(src_sample))

        src_sample_scan = _scan_pdf_structure(src_sample)

        sample_cfg = settings.clone()
        sample_cfg.target_size.enabled = False
        sample_cfg.structure.linearize = False
        remapped_overrides: dict[int, PageOverride] = {}
        for sample_pos, orig_idx in enumerate(sampled_pages):
            ov = settings.page_overrides.get(orig_idx, PageOverride.AUTO)
            if ov != PageOverride.AUTO:
                remapped_overrides[sample_pos] = ov
        sample_cfg.page_overrides = remapped_overrides

        def _sample_prog(frac: float, msg: str) -> None:
            if progress_cb:
                progress_cb(0.38 + 0.48 * frac, f"Sampling ({len(sampled_pages)}/{total_pages} pp): {msg}")

        engine_used = _run_resolved_engine(
            effective_engine,
            src_sample,
            dst_sample,
            sample_cfg,
            tool_paths,
            "",
            token,
            progress_cb=_sample_prog,
        )
        if token:
            token.check()

        if progress_cb:
            progress_cb(0.90, "Projecting full document output size...")

        dst_sample_scan = _scan_pdf_structure(dst_sample)
    finally:
        if token:
            token.unregister_temp(src_sample)
            token.unregister_temp(dst_sample)
        safe_remove_path(src_sample)
        safe_remove_path(dst_sample)

    # Step 4: Project full-document category totals from compressed sample
    sample_pos_by_orig = {orig_idx: pos for pos, orig_idx in enumerate(sampled_pages)}
    cat_estimates: dict[str, float] = {cat: 0.0 for cat in BREAKDOWN_CATEGORIES}

    # 4a. Per-page scalable payload projection by stratum
    sample_ratios_for_cv: list[float] = []
    sample_outputs_for_cv: list[float] = []
    total_sample_in_payload = 0.0
    total_sample_out_payload = 0.0

    for route, s_pages in sampled_by_stratum.items():
        if not s_pages:
            continue
        n_s = strata_est_pages.get(route, 0)
        u_s = strata_est_bytes.get(route, 0.0)
        if n_s <= 0:
            continue

        in_vals: list[float] = []
        out_vals: list[float] = []
        out_cat_sums = {c: 0.0 for c in _SCALABLE_PAGE_CATS}

        for orig_idx in s_pages:
            pos = sample_pos_by_orig[orig_idx]
            in_p = float(full_scan.page_unique_payload(orig_idx))
            out_p = float(dst_sample_scan.page_unique_payload(pos))
            in_vals.append(in_p)
            out_vals.append(out_p)
            for c in _SCALABLE_PAGE_CATS:
                out_cat_sums[c] += float(dst_sample_scan.page_unique_by_cat[pos].get(c, 0))
            if in_p > 512:
                sample_ratios_for_cv.append(out_p / in_p)
            sample_outputs_for_cv.append(out_p)

        sum_in = sum(in_vals)
        sum_out = sum(out_vals)
        total_sample_in_payload += sum_in
        total_sample_out_payload += sum_out

        mean_out = sum_out / max(1, len(out_vals))
        mean_est = n_s * mean_out

        if effective_engine == EngineKind.ACROBAT_MAX and route in _FIXED_DPI_ROUTES:
            # Re-rendered at target DPI: per-page mean is more stable than input-byte ratio
            stratum_proj = mean_est
        elif sum_in > 1024.0 and u_s > 0.0:
            ratio_est = u_s * (sum_out / sum_in)
            stratum_proj = 0.70 * ratio_est + 0.30 * mean_est
        else:
            stratum_proj = mean_est

        cat_sum_total = sum(out_cat_sums.values())
        if cat_sum_total > 0.0:
            for c in _SCALABLE_PAGE_CATS:
                cat_estimates[c] += stratum_proj * (out_cat_sums[c] / cat_sum_total)
        else:
            cat_estimates["Page Content Streams"] += stratum_proj

    # 4b. Multi-page JBIG2Globals shared symbol dictionary projection
    if dst_sample_scan.jbig2_globals_bytes > 0:
        est_jb_pages = max(
            dst_sample_scan.jbig2_page_count,
            strata_est_pages.get("1bit", 0) + strata_est_pages.get("mixed_mrc", 0),
        )
        chunk_size = max(1, int(settings.mono.jbig2_chunk_size))
        num_chunks = max(1, math.ceil(est_jb_pages / chunk_size))
        avg_chunk_pages = est_jb_pages / num_chunks
        sample_jb_pages = max(1, dst_sample_scan.jbig2_page_count)
        # Symbol dictionaries grow sub-linearly with page count in a chunk
        globals_proj = num_chunks * dst_sample_scan.jbig2_globals_bytes * (
            (avg_chunk_pages / sample_jb_pages) ** 0.30
        )
        cat_estimates["Images"] += globals_proj

    # 4c. Fonts (shared across document; measure retention/subsetting ratio from sample)
    sample_in_fonts = src_sample_scan.total_category("Fonts")
    sample_out_fonts = dst_sample_scan.total_category("Fonts")
    if sample_in_fonts > 512:
        font_ratio = max(0.15, min(1.05, sample_out_fonts / float(sample_in_fonts)))
    else:
        font_ratio = 1.0
    total_input_fonts = full_scan.total_category("Fonts")
    cat_estimates["Fonts"] += total_input_fonts * font_ratio

    # 4d. Shared non-font page XObjects (logos, watermarks, form templates)
    # In Acrobat-Max, re-rendered pages (1-bit, MRC, photo) bake any shared XObjects
    # into their per-page output (already accounted for in Step 4a); only vector pages
    # preserve shared XObjects as separate streams.
    if effective_engine == EngineKind.ACROBAT_MAX:
        shared_keep_frac = strata_est_pages.get("vector", 0) / float(max(1, total_pages))
    else:
        shared_keep_frac = 1.0

    overall_payload_ratio = (
        max(0.05, min(1.05, total_sample_out_payload / total_sample_in_payload))
        if total_sample_in_payload > 1024.0
        else 0.85
    )
    if shared_keep_frac > 0.0 and full_scan.shared_by_cat.get("Images", 0) > 0:
        # Measure image ratio specifically if sample contained images
        s_in_img = src_sample_scan.total_category("Images")
        s_out_img = dst_sample_scan.total_category("Images")
        img_ratio = max(0.03, min(1.05, s_out_img / float(s_in_img))) if s_in_img > 512 else overall_payload_ratio
        cat_estimates["Images"] += full_scan.shared_by_cat["Images"] * img_ratio * shared_keep_frac
    if shared_keep_frac > 0.0 and full_scan.shared_by_cat.get("Page Content Streams", 0) > 0:
        cat_estimates["Page Content Streams"] += (
            full_scan.shared_by_cat["Page Content Streams"] * 0.85 * shared_keep_frac
        )

    # 4e. Document-level & cleanup-controlled categories
    strip_piece = settings.structure.strip_piece_info or settings.cleanup.strip_piece_info
    if not strip_piece:
        cat_estimates["Private App Data (/PieceInfo)"] += full_scan.total_category("Private App Data (/PieceInfo)")

    if not settings.cleanup.strip_metadata:
        cat_estimates["Metadata/XMP"] += full_scan.total_category("Metadata/XMP")

    if not settings.cleanup.strip_attachments:
        cat_estimates["Embedded Files"] += full_scan.total_category("Embedded Files")

    if not (settings.cleanup.strip_annotations or settings.cleanup.form_handling == FormHandling.REMOVE):
        cat_estimates["Annotations/Forms"] += (
            full_scan.doc_by_cat.get("Annotations/Forms", 0)
            + full_scan.shared_by_cat.get("Annotations/Forms", 0)
        )

    # 4f. Structural overhead (xref, catalog, page dicts, outlines, object streams, linearization)
    sample_struct_total = dst_sample_scan.total_category("Structure/Other")
    per_page_struct = min(max(100.0, sample_struct_total / max(1, len(sampled_pages))), 1500.0)
    struct_proj = max(1024.0, total_pages * per_page_struct)
    orig_struct = float(full_scan.total_category("Structure/Other"))
    if orig_struct > 0.0:
        # Blend lightly with compressed original structure when structure is unusually large (e.g. deep outlines)
        if (
            not settings.cleanup.strip_bookmarks
            and not settings.cleanup.strip_struct_tree
            and orig_struct > struct_proj * 2.5
        ):
            struct_proj = min(orig_struct * 0.65, struct_proj + orig_struct * 0.25)
    cat_estimates["Structure/Other"] += struct_proj

    subtotal = sum(cat_estimates.values())
    if settings.structure.linearize:
        lin_overhead = max(1024.0, min(65536.0, subtotal * 0.015))
        cat_estimates["Structure/Other"] += lin_overhead

    int_cats = {cat: max(0, int(round(cat_estimates.get(cat, 0.0)))) for cat in BREAKDOWN_CATEGORIES}
    estimated_bytes = max(512, sum(int_cats.values()))

    # Step 5: Compute calibrated confidence interval using finite-population correction & sample dispersion
    fpc = math.sqrt(max(0.0, 1.0 - (len(sampled_pages) / float(total_pages))))
    cv = 0.15
    dispersion_vals = sample_ratios_for_cv if len(sample_ratios_for_cv) >= 2 else sample_outputs_for_cv
    if len(dispersion_vals) >= 2:
        mean_v = sum(dispersion_vals) / len(dispersion_vals)
        if mean_v > 0:
            var_v = sum((x - mean_v) ** 2 for x in dispersion_vals) / (len(dispersion_vals) - 1)
            cv = math.sqrt(var_v) / mean_v

    # Standard error of mean scales with 1/sqrt(k), bounded cleanly for realistic user-facing ranges
    se_rel = (cv / math.sqrt(max(1, len(sampled_pages)))) * fpc
    rel_margin = max(0.06 * fpc, min(0.25, max(0.08 * fpc, 1.35 * se_rel)))
    low_bytes = max(512, int(round(estimated_bytes * (1.0 - rel_margin))))
    high_bytes = max(estimated_bytes, int(round(estimated_bytes * (1.0 + rel_margin))))

    if estimated_bytes >= orig_size:
        notes.append(
            "Estimated output is not smaller than original; "
            "with 'Keep original if larger' enabled, the original file will be preserved."
        )

    stratum_summary = {
        _ROUTE_LABELS.get(route, route): cnt
        for route, cnt in strata_est_pages.items()
        if cnt > 0
    }

    if progress_cb:
        progress_cb(1.0, "Estimate ready")

    return SizeEstimate(
        original_size=orig_size,
        estimated_bytes=estimated_bytes,
        low_bytes=low_bytes,
        high_bytes=high_bytes,
        page_count=total_pages,
        sampled_pages=sampled_pages,
        exact=False,
        engine_used=engine_used,
        duration_sec=time.perf_counter() - t0,
        stratum_summary=stratum_summary,
        category_estimates=int_cats,
        notes=notes,
    )
