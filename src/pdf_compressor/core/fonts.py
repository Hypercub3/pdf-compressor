"""Native PyMuPDF font subsetting and zero-byte invisible OCR (3 Tr) font optimization."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import fitz
import pikepdf

from pdf_compressor.core.tools import (
    CancellationToken,
    make_temp_pdf_path,
    safe_remove_path,
)

_SUBSET_PREFIX_RE = re.compile(r"^/?[A-Z]{6}\+")
_TEXT_SHOW_OPS = frozenset(
    {
        pikepdf.Operator("Tj"),
        pikepdf.Operator("TJ"),
        pikepdf.Operator("'"),
        pikepdf.Operator('"'),
    }
)
_OP_Q_PUSH = pikepdf.Operator("q")
_OP_Q_POP = pikepdf.Operator("Q")
_OP_TR = pikepdf.Operator("Tr")
_OP_TF = pikepdf.Operator("Tf")
_OP_DO = pikepdf.Operator("Do")


def _obj_key(obj: Any) -> tuple[int, int] | None:
    try:
        if isinstance(obj, pikepdf.Object) and obj.is_indirect:
            return tuple(obj.objgen)
    except Exception:
        return None
    return None


def pdf_has_subsettable_fonts(pdf_path: Path, password: str = "") -> bool:
    """Return True if `pdf_path` embeds any unsubsetted or sizable (>24 KB) font program."""
    try:
        with pikepdf.open(str(pdf_path), password=password) as pdf:
            for obj in pdf.objects:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if str(obj.get("/Type", "")) != "/FontDescriptor":
                    continue
                font_name = str(obj.get("/FontName", ""))
                for ff_key in ("/FontFile", "/FontFile2", "/FontFile3"):
                    ff = obj.get(ff_key)
                    if isinstance(ff, pikepdf.Stream):
                        raw_len = len(ff.read_raw_bytes())
                        if raw_len > 24_576:
                            return True
                        if raw_len > 4_096 and not _SUBSET_PREFIX_RE.match(font_name):
                            return True
    except Exception:
        return False
    return False


def subset_fonts_prepass(
    input_path: Path,
    password: str = "",
    token: CancellationToken | None = None,
) -> Path | None:
    """Run PyMuPDF native C font subsetting into a temporary PDF when beneficial.

    Returns a temporary PDF path (registered with `token` if provided) when font subsetting
    succeeds, or `None` if no embedded subsettable fonts exist or subsetting yields no reduction.
    """
    if token:
        token.check()
    if not pdf_has_subsettable_fonts(input_path, password=password):
        return None

    tmp = make_temp_pdf_path(near=input_path, prefix=".fsub_")
    if token:
        token.register_temp(tmp)
    try:
        orig_size = input_path.stat().st_size
        with fitz.open(str(input_path)) as doc:
            if doc.is_encrypted and not doc.authenticate(password):
                raise PermissionError("Password required.")
            doc.subset_fonts()
            doc.save(str(tmp), garbage=2, deflate=True)
        if not tmp.exists() or tmp.stat().st_size == 0 or tmp.stat().st_size >= orig_size:
            safe_remove_path(tmp)
            if token:
                token.unregister_temp(tmp)
            return None
        return tmp
    except PermissionError:
        safe_remove_path(tmp)
        if token:
            token.unregister_temp(tmp)
        raise
    except Exception:
        safe_remove_path(tmp)
        if token:
            token.unregister_temp(tmp)
        return None


def _collect_font_descriptors(font_obj: pikepdf.Object) -> list[pikepdf.Dictionary]:
    """Return all `/FontDescriptor` dictionaries owned by `font_obj` (including Type0 CID descendants)."""
    descriptors: list[pikepdf.Dictionary] = []
    if not isinstance(font_obj, pikepdf.Dictionary):
        return descriptors

    fd = font_obj.get("/FontDescriptor")
    if isinstance(fd, pikepdf.Dictionary):
        descriptors.append(fd)

    descendants = font_obj.get("/DescendantFonts")
    if isinstance(descendants, pikepdf.Array):
        for desc in descendants:
            if isinstance(desc, pikepdf.Dictionary):
                dfd = desc.get("/FontDescriptor")
                if isinstance(dfd, pikepdf.Dictionary):
                    descriptors.append(dfd)
    return descriptors


def _mark_all_resources_fonts_visible(
    res: Any,
    visible_fonts: set[tuple[int, int]],
    visible_descriptors: set[tuple[int, int]],
    depth: int = 0,
) -> None:
    if depth > 8 or not isinstance(res, pikepdf.Dictionary):
        return
    fonts = res.get("/Font")
    if isinstance(fonts, pikepdf.Dictionary):
        for _, fobj in fonts.items():
            fk = _obj_key(fobj)
            if fk is not None:
                visible_fonts.add(fk)
            for fd in _collect_font_descriptors(fobj):
                fdk = _obj_key(fd)
                if fdk is not None:
                    visible_descriptors.add(fdk)
    xobjs = res.get("/XObject")
    if isinstance(xobjs, pikepdf.Dictionary):
        for _, xobj in xobjs.items():
            if isinstance(xobj, pikepdf.Stream) and str(xobj.stream_dict.get("/Subtype", "")) == "/Form":
                _mark_all_resources_fonts_visible(
                    xobj.stream_dict.get("/Resources"),
                    visible_fonts,
                    visible_descriptors,
                    depth + 1,
                )


def _scan_stream_font_visibility(
    content_owner: pikepdf.Page | pikepdf.Stream,
    resources: pikepdf.Dictionary | None,
    visible_fonts: set[tuple[int, int]],
    invisible_fonts: set[tuple[int, int]],
    visible_descriptors: set[tuple[int, int]],
    visited_forms: set[tuple[int, int]],
    initial_tr: int = 0,
    depth: int = 0,
) -> None:
    """Trace graphics-state `Tr` and `Tf` operators to classify fonts as visible vs. 3-Tr invisible."""
    if depth > 8:
        if resources is not None:
            _mark_all_resources_fonts_visible(resources, visible_fonts, visible_descriptors)
        return

    fonts_dict = resources.get("/Font") if isinstance(resources, pikepdf.Dictionary) else None
    xobjs_dict = resources.get("/XObject") if isinstance(resources, pikepdf.Dictionary) else None

    try:
        ops = pikepdf.parse_content_stream(content_owner)
    except Exception:
        # Fail-safe: never strip fonts on unparseable content streams
        if resources is not None:
            _mark_all_resources_fonts_visible(resources, visible_fonts, visible_descriptors)
        return

    tr_mode = initial_tr
    cur_font: pikepdf.Object | None = None
    state_stack: list[tuple[int, pikepdf.Object | None]] = []

    for operands, op in ops:
        if op == _OP_Q_PUSH:
            state_stack.append((tr_mode, cur_font))
        elif op == _OP_Q_POP:
            if state_stack:
                tr_mode, cur_font = state_stack.pop()
        elif op == _OP_TR and operands:
            try:
                tr_mode = int(operands[0])
            except Exception:
                tr_mode = 0
        elif op == _OP_TF and operands and isinstance(fonts_dict, pikepdf.Dictionary):
            fname = str(operands[0])
            cur_font = fonts_dict.get(fname)
        elif op in _TEXT_SHOW_OPS and cur_font is not None:
            fk = _obj_key(cur_font)
            if tr_mode == 3:
                if fk is not None:
                    invisible_fonts.add(fk)
            else:
                if fk is not None:
                    visible_fonts.add(fk)
                for fd in _collect_font_descriptors(cur_font):
                    fdk = _obj_key(fd)
                    if fdk is not None:
                        visible_descriptors.add(fdk)
        elif op == _OP_DO and operands and isinstance(xobjs_dict, pikepdf.Dictionary):
            xname = str(operands[0])
            xobj = xobjs_dict.get(xname)
            if isinstance(xobj, pikepdf.Stream) and str(xobj.stream_dict.get("/Subtype", "")) == "/Form":
                xk = _obj_key(xobj)
                visit_tag = (xk[0], tr_mode) if xk is not None else None
                if visit_tag is not None and visit_tag in visited_forms:
                    continue
                if visit_tag is not None:
                    visited_forms.add(visit_tag)
                sub_res = xobj.stream_dict.get("/Resources")
                eff_res = sub_res if isinstance(sub_res, pikepdf.Dictionary) else resources
                _scan_stream_font_visibility(
                    xobj,
                    eff_res,
                    visible_fonts,
                    invisible_fonts,
                    visible_descriptors,
                    visited_forms,
                    initial_tr=tr_mode,
                    depth=depth + 1,
                )


def zero_invisible_ocr_fonts(pdf: pikepdf.Pdf) -> int:
    """Strip embedded `/FontFile*` payloads from fonts used EXCLUSIVELY for invisible `3 Tr` OCR text.

    Preserves `/ToUnicode`, `/Encoding`, `/W` / `/Widths`, and `/FontDescriptor` metrics so text
    search, copy/paste, and word-selection bounding boxes remain 100% intact at zero font-stream cost.

    Returns:
        Number of embedded font programs stripped.
    """
    visible_fonts: set[tuple[int, int]] = set()
    invisible_fonts: set[tuple[int, int]] = set()
    visible_descriptors: set[tuple[int, int]] = set()
    font_map: dict[tuple[int, int], pikepdf.Object] = {}

    # Protect any fonts referenced by AcroForm default resources or annotation appearance streams
    acro = pdf.Root.get("/AcroForm")
    if isinstance(acro, pikepdf.Dictionary):
        _mark_all_resources_fonts_visible(acro.get("/DR"), visible_fonts, visible_descriptors)

    visited_forms: set[tuple[int, int]] = set()
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        res_dict = res if isinstance(res, pikepdf.Dictionary) else None
        if res_dict is not None:
            fonts = res_dict.get("/Font")
            if isinstance(fonts, pikepdf.Dictionary):
                for _, fobj in fonts.items():
                    fk = _obj_key(fobj)
                    if fk is not None:
                        font_map[fk] = fobj

        # Protect annotation appearance stream fonts
        annots = page.obj.get("/Annots")
        if isinstance(annots, pikepdf.Array):
            for annot in annots:
                if isinstance(annot, pikepdf.Dictionary):
                    ap = annot.get("/AP")
                    if isinstance(ap, pikepdf.Dictionary):
                        for _, ap_val in ap.items():
                            if isinstance(ap_val, pikepdf.Stream):
                                _mark_all_resources_fonts_visible(
                                    ap_val.stream_dict.get("/Resources"),
                                    visible_fonts,
                                    visible_descriptors,
                                )

        if "/Contents" in page.obj:
            _scan_stream_font_visibility(
                page,
                res_dict,
                visible_fonts,
                invisible_fonts,
                visible_descriptors,
                visited_forms,
            )

    ocr_only_keys = invisible_fonts - visible_fonts
    if not ocr_only_keys:
        return 0

    stripped = 0
    for fk in ocr_only_keys:
        fobj = font_map.get(fk)
        if fobj is None:
            continue
        for fd in _collect_font_descriptors(fobj):
            fdk = _obj_key(fd)
            if fdk is not None and fdk in visible_descriptors:
                continue
            for ff_key in ("/FontFile", "/FontFile2", "/FontFile3"):
                if ff_key in fd:
                    del fd[ff_key]
                    stripped += 1
    return stripped
