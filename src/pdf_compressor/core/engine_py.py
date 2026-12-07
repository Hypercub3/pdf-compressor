"""Pure-Python pikepdf + PyMuPDF + Pillow compression, lossless optimization, and cleanup engine."""

from __future__ import annotations

import hashlib
import io
import time
import zlib
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import fitz
import numpy as np
import pikepdf
from PIL import Image

from pdf_compressor.core.binarize import binarize_image, encode_ccitt_g4_stream
from pdf_compressor.core.fonts import subset_fonts_prepass, zero_invisible_ocr_fonts
from pdf_compressor.core.image_codecs import (
    _zopfli_zlib,
    compute_fast_ssim,
    convert_cmyk_to_srgb_accurate,
    crop_offpage_xobjects,
    deduplicate_icc_profiles,
    encode_indexed_or_predicted_flate,
    encode_jpeg_smart,
    extract_embedded_icc_bytes,
    optimize_smask_xobject,
    profile_image_content,
    strip_jpeg_bloat_lossless,
    write_indexed_flate_to_xobject,
)
from pdf_compressor.core.models import (
    CleanupSettings,
    ColorConversion,
    CompressionResult,
    CompressionSettings,
    DownsampleFilter,
    FormHandling,
    ImageCodec,
    JobStatus,
    StructureSettings,
)
from pdf_compressor.core.tools import (
    CancellationToken,
    atomic_replace,
    make_temp_pdf_path,
    safe_remove_path,
)

ProgressCallback = Callable[[float, str], None]

_PATH_COORD_OPS = frozenset(
    {
        pikepdf.Operator("m"),
        pikepdf.Operator("l"),
        pikepdf.Operator("c"),
        pikepdf.Operator("v"),
        pikepdf.Operator("y"),
        pikepdf.Operator("re"),
    }
)


def _resample_mode(flt: DownsampleFilter) -> Image.Resampling:
    if flt == DownsampleFilter.SUBSAMPLE:
        return Image.Resampling.NEAREST
    if flt == DownsampleFilter.AVERAGE:
        return Image.Resampling.BOX
    return Image.Resampling.BICUBIC


def encode_jpeg_bytes(img: Image.Image, quality: int, *, sharp_graphics: bool = False) -> bytes:
    """Encode an RGB or grayscale Pillow Image to progressive/Huffman-optimized JPEG."""
    return encode_jpeg_smart(img, quality, sharp_graphics=sharp_graphics)


def encode_jpx_bytes(img: Image.Image, quality: int) -> bytes:
    """Encode an RGB or grayscale Pillow Image to spec-compliant JPEG 2000 (JP2 container) bytes.

    Produces a valid JP2 box format with OpenJPEG codestream headers so Acrobat, Chrome,
    and PyMuPDF render colors accurately under `/JPXDecode`.
    """
    q = max(1, min(100, int(quality)))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    if q >= 99:
        img.save(buf, format="JPEG2000", irreversible=False)
    else:
        # Map quality 1..98 -> PSNR dB 25..49 dB (clean monotonic visual quality ladder)
        db = 25.0 + (q / 98.0) * 24.0
        img.save(buf, format="JPEG2000", quality_mode="dB", quality_layers=[db], irreversible=True)
    return buf.getvalue()


def _encode_with_ssim_floor(
    pil_img: Image.Image,
    base_quality: int,
    ssim_floor: float,
    encoder_fn: Callable[[Image.Image, int], bytes],
) -> bytes:
    data = encoder_fn(pil_img, base_quality)
    if ssim_floor <= 0.50:
        return data
    cur_q = max(15, int(base_quality))
    while cur_q < 95:
        if compute_fast_ssim(pil_img, data) >= ssim_floor:
            break
        cur_q = min(96, cur_q + 8)
        data = encoder_fn(pil_img, cur_q)
        if cur_q >= 95:
            break
    return data


def strip_piece_info_recursive(pdf: pikepdf.Pdf) -> int:
    """Recursively remove `/PieceInfo` dictionaries from Catalog, Pages, Form XObjects, and Resources."""
    removed = 0
    visited: set[tuple[int, int]] = set()

    def _walk(obj: Any, depth: int = 0) -> None:
        nonlocal removed
        if depth > 24:
            return
        try:
            if isinstance(obj, pikepdf.Object) and obj.is_indirect:
                key = tuple(obj.objgen)
                if key in visited:
                    return
                visited.add(key)
        except Exception:
            pass

        d: pikepdf.Dictionary | None = None
        if isinstance(obj, pikepdf.Stream):
            d = obj.stream_dict
        elif isinstance(obj, pikepdf.Dictionary):
            d = obj

        if d is not None:
            if "/PieceInfo" in d:
                del d["/PieceInfo"]
                removed += 1
            for k in list(d.keys()):
                ks = str(k)
                if ks in ("/Parent", "/P", "/Prev", "/Next"):
                    continue
                try:
                    _walk(d[k], depth + 1)
                except Exception:
                    continue
        elif isinstance(obj, pikepdf.Array):
            for item in obj:
                try:
                    _walk(item, depth + 1)
                except Exception:
                    continue

    _walk(pdf.Root)
    for obj in pdf.objects:
        d = obj.stream_dict if isinstance(obj, pikepdf.Stream) else (obj if isinstance(obj, pikepdf.Dictionary) else None)
        if d is not None and "/PieceInfo" in d:
            del d["/PieceInfo"]
            removed += 1

    return removed


def deduplicate_xobjects(pdf: pikepdf.Pdf) -> int:
    """Deduplicate identical Image and Font streams across all page and Form XObject resources."""
    canonical_images: dict[str, pikepdf.Object] = {}
    canonical_fonts: dict[str, pikepdf.Object] = {}
    deduped = 0
    visited_res: set[tuple[int, int]] = set()

    def _stream_hash(stream: pikepdf.Stream) -> str | None:
        try:
            h = hashlib.sha256()
            h.update(stream.read_raw_bytes())
            sd = stream.stream_dict
            for key in (
                "/Subtype",
                "/Width",
                "/Height",
                "/BitsPerComponent",
                "/ColorSpace",
                "/Filter",
                "/DecodeParms",
                "/Decode",
                "/ImageMask",
            ):
                if key in sd:
                    h.update(key.encode("ascii"))
                    h.update(str(sd[key]).encode("utf-8", errors="ignore"))
            return h.hexdigest()
        except Exception:
            return None

    def _process_resources(res: pikepdf.Dictionary, depth: int = 0) -> None:
        nonlocal deduped
        if depth > 8:
            return
        if res.is_indirect:
            rk = tuple(res.objgen)
            if rk in visited_res:
                return
            visited_res.add(rk)

        xobjs = res.get("/XObject")
        if isinstance(xobjs, pikepdf.Dictionary):
            for name in list(xobjs.keys()):
                obj = xobjs[name]
                if not isinstance(obj, pikepdf.Stream):
                    continue
                subtype = str(obj.stream_dict.get("/Subtype", ""))
                if subtype == "/Image":
                    if "/SMask" in obj.stream_dict or "/Mask" in obj.stream_dict:
                        continue
                    digest = _stream_hash(obj)
                    if digest is None:
                        continue
                    if digest in canonical_images:
                        if obj.objgen != canonical_images[digest].objgen:
                            xobjs[name] = canonical_images[digest]
                            deduped += 1
                    else:
                        canonical_images[digest] = obj
                elif subtype == "/Form":
                    sub_res = obj.stream_dict.get("/Resources")
                    if isinstance(sub_res, pikepdf.Dictionary):
                        _process_resources(sub_res, depth + 1)

        fonts = res.get("/Font")
        if isinstance(fonts, pikepdf.Dictionary):
            for name in list(fonts.keys()):
                fobj = fonts[name]
                if not isinstance(fobj, pikepdf.Dictionary):
                    continue
                fd = fobj.get("/FontDescriptor")
                if not isinstance(fd, pikepdf.Dictionary):
                    continue
                for ff_key in ("/FontFile", "/FontFile2", "/FontFile3"):
                    ff = fd.get(ff_key)
                    if isinstance(ff, pikepdf.Stream):
                        digest = _stream_hash(ff)
                        if digest is None:
                            continue
                        if digest in canonical_fonts:
                            if ff.objgen != canonical_fonts[digest].objgen:
                                fd[ff_key] = canonical_fonts[digest]
                                deduped += 1
                        else:
                            canonical_fonts[digest] = ff

    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if isinstance(res, pikepdf.Dictionary):
            _process_resources(res)

    return deduped


def strip_tagged_structure_tree(pdf: pikepdf.Pdf) -> bool:
    """Remove `/StructTreeRoot`, `/MarkInfo`, and `/StructParents` accessibility tag overhead."""
    removed = False
    root = pdf.Root
    for key in ("/StructTreeRoot", "/MarkInfo"):
        if key in root:
            del root[key]
            removed = True
    for obj in pdf.objects:
        d = obj.stream_dict if isinstance(obj, pikepdf.Stream) else (obj if isinstance(obj, pikepdf.Dictionary) else None)
        if d is not None:
            for sk in ("/StructParents", "/StructParent"):
                if sk in d:
                    del d[sk]
                    removed = True
    return removed


def strip_hidden_optional_content(pdf: pikepdf.Pdf) -> int:
    """Prune permanently `OFF` Optional Content Groups (`/OCProperties`) and hidden `BDC...EMC` blocks."""
    root = pdf.Root
    ocp = root.get("/OCProperties")
    if not isinstance(ocp, pikepdf.Dictionary):
        return 0
    d_cfg = ocp.get("/D")
    if not isinstance(d_cfg, pikepdf.Dictionary):
        return 0
    off_arr = d_cfg.get("/OFF")
    if not isinstance(off_arr, pikepdf.Array) or len(off_arr) == 0:
        return 0

    on_keys: set[tuple[int, int]] = set()
    on_arr = d_cfg.get("/ON")
    if isinstance(on_arr, pikepdf.Array):
        for item in on_arr:
            if isinstance(item, pikepdf.Object) and item.is_indirect:
                on_keys.add(tuple(item.objgen))

    off_keys: set[tuple[int, int]] = set()
    for item in off_arr:
        if isinstance(item, pikepdf.Object) and item.is_indirect:
            k = tuple(item.objgen)
            if k not in on_keys:
                off_keys.add(k)
    if not off_keys:
        return 0

    op_bdc = pikepdf.Operator("BDC")
    op_bmc = pikepdf.Operator("BMC")
    op_emc = pikepdf.Operator("EMC")
    pruned = 0

    for page in pdf.pages:
        if "/Contents" not in page.obj:
            continue
        res = page.obj.get("/Resources")
        props = res.get("/Properties") if isinstance(res, pikepdf.Dictionary) else None
        if not isinstance(props, pikepdf.Dictionary):
            continue
        off_prop_names = {
            str(pk)
            for pk, pv in props.items()
            if isinstance(pv, pikepdf.Object) and pv.is_indirect and tuple(pv.objgen) in off_keys
        }
        if not off_prop_names:
            continue
        try:
            ops = list(pikepdf.parse_content_stream(page))
        except Exception:
            continue

        kept: list[tuple[list, pikepdf.Operator]] = []
        skip_depth = 0
        changed = False
        for operands, op in ops:
            if skip_depth > 0:
                if op in (op_bdc, op_bmc):
                    skip_depth += 1
                elif op == op_emc:
                    skip_depth -= 1
                continue
            if op == op_bdc and len(operands) >= 2 and str(operands[0]) == "/OC" and str(operands[1]) in off_prop_names:
                skip_depth = 1
                changed = True
                pruned += 1
                continue
            kept.append((operands, op))

        if changed and skip_depth == 0:
            page.obj["/Contents"] = pdf.make_stream(pikepdf.unparse_content_stream(kept))
            for opn in off_prop_names:
                if opn in props:
                    del props[opn]

    return pruned


def prune_unused_page_resources(pdf: pikepdf.Pdf) -> int:
    """Remove unreferenced `/Font` and `/XObject` entries from exclusive per-page `/Resources` dicts."""
    # Count indirect /Resources dictionary sharing so shared resource dicts are never mutated unsafely
    res_refs: dict[tuple[int, int], int] = {}
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if isinstance(res, pikepdf.Dictionary) and res.is_indirect:
            rk = tuple(res.objgen)
            res_refs[rk] = res_refs.get(rk, 0) + 1

    op_tf = pikepdf.Operator("Tf")
    op_do = pikepdf.Operator("Do")
    removed = 0

    for page in pdf.pages:
        if "/Contents" not in page.obj:
            continue
        res = page.obj.get("/Resources")
        if not isinstance(res, pikepdf.Dictionary):
            continue
        if res.is_indirect and res_refs.get(tuple(res.objgen), 1) > 1:
            continue
        # Skip pages that also have annotations (annotations may reference page resources in older PDFs)
        if "/Annots" in page.obj:
            continue

        try:
            ops = pikepdf.parse_content_stream(page)
        except Exception:
            continue

        used_fonts: set[str] = set()
        used_xobjs: set[str] = set()
        has_inline_or_unknown = False
        for operands, op in ops:
            if op == op_tf and operands:
                used_fonts.add(str(operands[0]))
            elif op == op_do and operands:
                used_xobjs.add(str(operands[0]))
            elif str(op) == "BI":
                has_inline_or_unknown = True

        if has_inline_or_unknown:
            continue

        # If any referenced XObject is a Form XObject without its own /Resources, it may inherit page resources
        xobjs = res.get("/XObject")
        inherits_page_res = False
        if isinstance(xobjs, pikepdf.Dictionary):
            for xk in used_xobjs:
                xo = xobjs.get(xk)
                if isinstance(xo, pikepdf.Stream) and str(xo.stream_dict.get("/Subtype", "")) == "/Form":
                    if "/Resources" not in xo.stream_dict:
                        inherits_page_res = True
                        break
        if inherits_page_res:
            continue

        if isinstance(xobjs, pikepdf.Dictionary):
            for xk in list(xobjs.keys()):
                if str(xk) not in used_xobjs:
                    del xobjs[xk]
                    removed += 1

        fonts = res.get("/Font")
        if isinstance(fonts, pikepdf.Dictionary):
            for fk in list(fonts.keys()):
                if str(fk) not in used_fonts:
                    del fonts[fk]
                    removed += 1

    return removed


def compact_vector_content_streams(pdf: pikepdf.Pdf) -> int:
    """Round excessive float coordinate precision (>2 decimals -> 2 decimals, 0.01 pt) on vector path ops."""
    compacted = 0
    quant = Decimal("0.01")

    for page in pdf.pages:
        contents = page.obj.get("/Contents")
        if contents is None:
            continue
        # Only parse sizable content streams (>8 KB) where vector plot/CAD bloat actually lives
        try:
            if isinstance(contents, pikepdf.Stream):
                orig_raw = len(contents.read_raw_bytes())
                orig_plain = len(contents.read_bytes())
            elif isinstance(contents, pikepdf.Array):
                orig_raw = sum(len(s.read_raw_bytes()) for s in contents if isinstance(s, pikepdf.Stream))
                orig_plain = sum(len(s.read_bytes()) for s in contents if isinstance(s, pikepdf.Stream))
            else:
                continue
        except Exception:
            continue

        if orig_plain < 4096:
            continue

        try:
            ops = list(pikepdf.parse_content_stream(page))
        except Exception:
            continue

        changed = False
        new_ops: list[tuple[list, pikepdf.Operator]] = []
        for operands, op in ops:
            if op in _PATH_COORD_OPS and operands:
                rounded_args = []
                for val in operands:
                    if isinstance(val, Decimal):
                        t = val.as_tuple()
                        if isinstance(t.exponent, int) and t.exponent < -2:
                            val = val.quantize(quant).normalize()
                            changed = True
                    rounded_args.append(val)
                new_ops.append((rounded_args, op))
            else:
                new_ops.append((operands, op))

        if changed:
            new_bytes = pikepdf.unparse_content_stream(new_ops)
            if len(new_bytes) < int(orig_plain * 0.96) and len(zlib.compress(new_bytes, 9)) < orig_raw or orig_raw > orig_plain * 0.8:
                if len(new_bytes) < orig_plain:
                    page.obj["/Contents"] = pdf.make_stream(new_bytes)
                    compacted += 1

    return compacted


def apply_cleanup(
    pdf: pikepdf.Pdf,
    cleanup: CleanupSettings,
    structure: StructureSettings,
) -> None:
    """Apply privacy, metadata, annotations, forms, bookmarks, JS, attachments, fonts, and bloat stripping."""
    root = pdf.Root

    if structure.strip_piece_info or cleanup.strip_piece_info:
        strip_piece_info_recursive(pdf)

    if cleanup.strip_struct_tree:
        strip_tagged_structure_tree(pdf)

    if cleanup.strip_hidden_layers:
        strip_hidden_optional_content(pdf)

    if cleanup.strip_output_intents and "/OutputIntents" in root:
        del root["/OutputIntents"]

    if cleanup.strip_metadata:
        if "/Metadata" in root:
            del root["/Metadata"]
        if "/Info" in pdf.trailer:
            del pdf.trailer["/Info"]
        for page in pdf.pages:
            if "/Metadata" in page.obj:
                del page.obj["/Metadata"]

    if cleanup.strip_thumbnails:
        for page in pdf.pages:
            if "/Thumb" in page.obj:
                del page.obj["/Thumb"]

    if cleanup.strip_bookmarks and "/Outlines" in root:
        del root["/Outlines"]

    if cleanup.strip_javascript:
        for key in ("/OpenAction", "/AA"):
            if key in root:
                del root[key]
        names = root.get("/Names")
        if isinstance(names, pikepdf.Dictionary) and "/JavaScript" in names:
            del names["/JavaScript"]
        for page in pdf.pages:
            if "/AA" in page.obj:
                del page.obj["/AA"]

    if cleanup.strip_attachments:
        if "/AF" in root:
            del root["/AF"]
        names = root.get("/Names")
        if isinstance(names, pikepdf.Dictionary) and "/EmbeddedFiles" in names:
            del names["/EmbeddedFiles"]

    if cleanup.form_handling == FormHandling.REMOVE and "/AcroForm" in root:
        del root["/AcroForm"]

    # Page-level annotations, hyperlinks, widgets, and JS actions
    if (
        cleanup.strip_annotations
        or cleanup.strip_hyperlinks
        or cleanup.form_handling == FormHandling.REMOVE
        or cleanup.strip_javascript
    ):
        for page in pdf.pages:
            annots = page.obj.get("/Annots")
            if not isinstance(annots, pikepdf.Array):
                continue
            kept = pikepdf.Array()
            for annot in annots:
                if not isinstance(annot, pikepdf.Dictionary):
                    continue
                subtype = str(annot.get("/Subtype", ""))
                if cleanup.strip_javascript:
                    if "/AA" in annot:
                        del annot["/AA"]
                    act = annot.get("/A")
                    if isinstance(act, pikepdf.Dictionary) and str(act.get("/S", "")) == "/JavaScript":
                        del annot["/A"]
                if subtype == "/Link" and cleanup.strip_hyperlinks:
                    continue
                if subtype == "/Widget" and cleanup.form_handling == FormHandling.REMOVE:
                    continue
                if cleanup.strip_annotations and subtype not in ("/Link", "/Widget"):
                    continue
                if cleanup.strip_annotations and cleanup.strip_hyperlinks and subtype == "/Link":
                    continue
                kept.append(annot)
            if len(kept) == 0:
                del page.obj["/Annots"]
            else:
                page.obj["/Annots"] = kept

    if structure.optimize_ocr_fonts:
        zero_invisible_ocr_fonts(pdf)

    if structure.compact_vector_streams:
        compact_vector_content_streams(pdf)

    if structure.prune_page_resources:
        prune_unused_page_resources(pdf)

    if structure.deduplicate_xobjects:
        deduplicate_icc_profiles(pdf)
        deduplicate_xobjects(pdf)

    if structure.remove_unused_objects:
        try:
            pdf.remove_unreferenced_resources()
        except Exception:
            pass


def _tighten_pdf_flate_streams(pdf: pikepdf.Pdf, use_zopfli: bool = True) -> None:
    """Recompress `/FlateDecode` streams at max Deflate/Zopfli level while preserving `/Predictor` `/DecodeParms`."""
    use_z = use_zopfli and (_zopfli_zlib is not None)
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Stream):
            continue
        sd = obj.stream_dict
        flt = sd.get("/Filter")
        if flt is not None and str(flt) != "/FlateDecode":
            continue
        try:
            if flt is None:
                continue
            raw_comp = obj.read_raw_bytes()
            if len(raw_comp) < 64 or len(raw_comp) > 8 * 1024 * 1024:
                continue
            if "/DecodeParms" in sd:
                # Re-pack the raw zlib wrapper around Predictor-filtered bytes without stripping /DecodeParms!
                filtered_rows = zlib.decompress(raw_comp)
                if len(filtered_rows) > 12 * 1024 * 1024:
                    continue
                better = _zopfli_zlib.compress(filtered_rows) if use_z else zlib.compress(filtered_rows, 9)
                if len(better) < len(raw_comp):
                    dp = sd["/DecodeParms"]
                    obj.write(better, filter=pikepdf.Name("/FlateDecode"), decode_parms=dp)
            else:
                plain = obj.read_bytes()
                if len(plain) > 12 * 1024 * 1024:
                    continue
                better = _zopfli_zlib.compress(plain) if use_z else zlib.compress(plain, 9)
                if len(better) < len(raw_comp):
                    obj.write(better, filter=pikepdf.Name("/FlateDecode"))
        except Exception:
            continue


def save_pikepdf_atomic(
    pdf: pikepdf.Pdf,
    dest_path: Path,
    structure: StructureSettings,
    token: CancellationToken | None = None,
) -> None:
    """Save a pikepdf.Pdf to a temp file first and atomically move into place."""
    if token:
        token.check()
    tmp = make_temp_pdf_path(near=dest_path, prefix=".pike_")
    if token:
        token.register_temp(tmp)
    try:
        if structure.compress_streams and hasattr(pikepdf.settings, "set_flate_compression_level"):
            try:
                pikepdf.settings.set_flate_compression_level(9)
            except Exception:
                pass

        if structure.compress_streams:
            _tighten_pdf_flate_streams(pdf, use_zopfli=structure.use_zopfli)

        try:
            ver_num = float(structure.target_pdf_version or "1.5")
        except ValueError:
            ver_num = 1.5
        use_obj_streams = structure.object_streams and ver_num >= 1.5
        obj_mode = (
            pikepdf.ObjectStreamMode.generate
            if use_obj_streams
            else pikepdf.ObjectStreamMode.disable if ver_num < 1.5 else pikepdf.ObjectStreamMode.preserve
        )
        save_kwargs: dict[str, Any] = {
            "compress_streams": structure.compress_streams,
            "object_stream_mode": obj_mode,
            # Keep PNG /Predictor 15 DecodeParms & Zopfli/level-9 streams intact!
            "recompress_flate": False,
            "linearize": structure.linearize,
            "normalize_content": False,
        }
        if ver_num < 1.5:
            save_kwargs["force_version"] = structure.target_pdf_version
        pdf.save(str(tmp), **save_kwargs)
        if token:
            token.check()
        atomic_replace(tmp, dest_path)
    finally:
        if token:
            token.unregister_temp(tmp)
        safe_remove_path(tmp)


def compute_image_display_dpi(fitz_doc: fitz.Document) -> dict[int, float]:
    """Compute the maximum rendered DPI of every image xref across all pages."""
    xref_dpi: dict[int, float] = {}
    for page in fitz_doc:
        for info in page.get_image_info(xrefs=True):
            xref = int(info.get("xref", 0))
            if xref <= 0:
                continue
            bbox = fitz.Rect(info["bbox"])
            iw = int(info.get("width", 0))
            ih = int(info.get("height", 0))
            if bbox.width > 1.0 and bbox.height > 1.0 and iw > 0 and ih > 0:
                dpi = max(iw / (bbox.width / 72.0), ih / (bbox.height / 72.0))
                if dpi > xref_dpi.get(xref, 0.0):
                    xref_dpi[xref] = dpi
    return xref_dpi


def collect_page_image_xobjects(
    page_or_res: pikepdf.Page | pikepdf.Dictionary,
    out_map: dict[tuple[int, int], pikepdf.Stream],
    visited_forms: set[tuple[int, int]] | None = None,
    depth: int = 0,
) -> None:
    """Collect indirect `/Image` XObjects referenced by a page (including nested `/Form` XObjects)."""
    if depth > 8:
        return
    if visited_forms is None:
        visited_forms = set()

    res = (
        page_or_res.obj.get("/Resources")
        if isinstance(page_or_res, pikepdf.Page)
        else page_or_res
    )
    if not isinstance(res, pikepdf.Dictionary):
        return
    xobjs = res.get("/XObject")
    if not isinstance(xobjs, pikepdf.Dictionary):
        return

    for _, xobj in xobjs.items():
        if not isinstance(xobj, pikepdf.Stream):
            continue
        subtype = str(xobj.stream_dict.get("/Subtype", ""))
        if subtype == "/Image" and xobj.is_indirect:
            out_map[tuple(xobj.objgen)] = xobj
        elif subtype == "/Form":
            if xobj.is_indirect:
                fk = tuple(xobj.objgen)
                if fk in visited_forms:
                    continue
                visited_forms.add(fk)
            sub_res = xobj.stream_dict.get("/Resources")
            if isinstance(sub_res, pikepdf.Dictionary):
                collect_page_image_xobjects(sub_res, out_map, visited_forms, depth + 1)


def _flatten_forms_if_requested(
    input_path: Path,
    password: str,
    cleanup: CleanupSettings,
    token: CancellationToken | None,
) -> tuple[Path, Path | None]:
    """Flatten AcroForm widgets into page content via PyMuPDF if FormHandling.FLATTEN is enabled."""
    if cleanup.form_handling != FormHandling.FLATTEN:
        return input_path, None
    tmp = make_temp_pdf_path(near=input_path, prefix=".flatten_")
    if token:
        token.register_temp(tmp)
    try:
        with fitz.open(str(input_path)) as doc:
            if doc.is_encrypted and not doc.authenticate(password):
                raise PermissionError("Password required.")
            if hasattr(doc, "bake"):
                doc.bake(annots=False, widgets=True)
            doc.save(str(tmp), garbage=3, deflate=True)
        return tmp, tmp
    except Exception:
        safe_remove_path(tmp)
        if token:
            token.unregister_temp(tmp)
        return input_path, None


def recompress_image_xobject(
    pdf: pikepdf.Pdf,
    img_obj: pikepdf.Stream,
    display_dpi: float,
    settings: CompressionSettings,
) -> bool:
    """Downsample and recompress a single PDF Image XObject in place using content-aware codec shootouts."""
    sd = img_obj.stream_dict
    if sd.get("/ImageMask") == True:  # noqa: E712
        return False

    try:
        w = int(sd.get("/Width", 0))
        h = int(sd.get("/Height", 0))
        bpc = int(sd.get("/BitsPerComponent", 8))
    except Exception:
        return False

    if w < 24 or h < 24:
        return False

    img_cfg = settings.images
    is_lossless_mode = (
        not img_cfg.enable_downsample
        and img_cfg.codec == ImageCodec.FLATE
        and img_cfg.color_conversion == ColorConversion.ORIGINAL
    )

    # Optimize / eliminate all-opaque /SMask streams even in lossless mode
    smask_changed = False
    if img_cfg.optimize_smask and "/SMask" in sd:
        smask_changed = optimize_smask_xobject(
            pdf,
            img_obj,
            target_size=None,
            lossless_only=is_lossless_mode,
            use_zopfli=settings.structure.use_zopfli,
        )

    orig_raw_bytes = img_obj.read_raw_bytes()
    orig_raw_len = len(orig_raw_bytes)

    if is_lossless_mode:
        # Lossless JPEG APPn / EXIF / thumbnail stripping & Huffman optimization
        flt_str = str(sd.get("/Filter", ""))
        if img_cfg.lossless_jpeg_optimize and flt_str == "/DCTDecode":
            stripped = strip_jpeg_bloat_lossless(orig_raw_bytes)
            if len(stripped) < orig_raw_len:
                img_obj.write(stripped, filter=pikepdf.Name("/DCTDecode"))
                return True
        return smask_changed

    raw_icc = extract_embedded_icc_bytes(img_obj)
    try:
        pdf_img = pikepdf.PdfImage(img_obj)
        pil_img = pdf_img.as_pil_image()
    except Exception:
        return smask_changed

    # Separate alpha if PdfImage merged an /SMask into RGBA/LA while /SMask remains on stream_dict
    if pil_img.mode == "RGBA":
        pil_img = pil_img.convert("RGB")
    elif pil_img.mode == "LA":
        pil_img = pil_img.convert("L")

    is_mono = bpc == 1 or pil_img.mode == "1"
    is_gray = (not is_mono) and pil_img.mode == "L"

    if is_mono:
        target_dpi = img_cfg.mono_dpi
        thresh_dpi = img_cfg.mono_threshold_dpi
    elif is_gray:
        target_dpi = img_cfg.gray_dpi
        thresh_dpi = img_cfg.gray_threshold_dpi
    else:
        target_dpi = img_cfg.color_dpi
        thresh_dpi = img_cfg.color_threshold_dpi

    # Downsample only if effective DPI exceeds threshold
    new_w, new_h = pil_img.size
    if img_cfg.enable_downsample and display_dpi > thresh_dpi and target_dpi > 0:
        scale = target_dpi / display_dpi
        if scale < 0.96:
            new_w = max(16, int(round(w * scale)))
            new_h = max(16, int(round(h * scale)))
            resample = _resample_mode(img_cfg.downsample_filter)
            work_img = pil_img.convert("L") if pil_img.mode == "1" else pil_img
            pil_img = work_img.resize((new_w, new_h), resample=resample)
            if img_cfg.optimize_smask and "/SMask" in sd:
                optimize_smask_xobject(
                    pdf,
                    img_obj,
                    target_size=(new_w, new_h),
                    lossless_only=False,
                    use_zopfli=settings.structure.use_zopfli,
                )

    # Apply color conversion (including ICC-accurate CMYK -> sRGB)
    if img_cfg.color_conversion == ColorConversion.MONOCHROME:
        bin_res = binarize_image(
            pil_img,
            method=settings.mono.binarize_method,
            fixed_threshold=settings.mono.fixed_threshold,
            darkness_bias=settings.mono.darkness_bias,
            background_normalize=settings.mono.background_normalize,
            auto_despeckle=settings.mono.auto_despeckle,
            clean_margins=settings.mono.clean_margins,
            stroke_smooth=settings.mono.stroke_smooth,
        )
        g4_bytes, black_is_1 = encode_ccitt_g4_stream(bin_res.binary)
        if len(g4_bytes) < orig_raw_len:
            _write_ccitt_to_xobject(img_obj, g4_bytes, new_w, new_h, black_is_1, keep_smask=("/SMask" in sd))
            return True
        return smask_changed

    if pil_img.mode == "CMYK":
        pil_img = convert_cmyk_to_srgb_accurate(pil_img, raw_icc)

    if img_cfg.color_conversion == ColorConversion.GRAYSCALE:
        pil_img = pil_img.convert("L")
        is_mono = False
        is_gray = True
    elif img_cfg.color_conversion == ColorConversion.SRGB and not is_mono and not is_gray:
        pil_img = pil_img.convert("RGB")
    elif pil_img.mode not in ("RGB", "L", "1"):
        pil_img = pil_img.convert("RGB")

    # Handle 1-bit monochrome images with CCITT G4
    if is_mono and img_cfg.color_conversion == ColorConversion.ORIGINAL:
        arr = np.asarray(pil_img.convert("L"))
        binary = np.where(arr < 128, 0, 255).astype(np.uint8)
        g4_bytes, black_is_1 = encode_ccitt_g4_stream(binary)
        if len(g4_bytes) < orig_raw_len:
            _write_ccitt_to_xobject(img_obj, g4_bytes, new_w, new_h, black_is_1, keep_smask=("/SMask" in sd))
            return True
        return smask_changed

    # Profile image content for near-grayscale demotion and UI/palette vs photo shootout
    prof = profile_image_content(pil_img)
    if img_cfg.auto_grayscale_neutral and prof.is_near_grayscale and pil_img.mode != "L":
        pil_img = pil_img.convert("L")
        is_gray = True

    codec = img_cfg.codec
    use_zopfli = settings.structure.use_zopfli

    if codec == ImageCodec.FLATE:
        payload = encode_indexed_or_predicted_flate(
            pil_img, allow_quantize=False, use_zopfli=use_zopfli
        )
        if payload is not None and payload.total_bytes < orig_raw_len:
            write_indexed_flate_to_xobject(pdf, img_obj, payload)
            return True
        return smask_changed

    if codec == ImageCodec.INDEXED_FLATE:
        payload = encode_indexed_or_predicted_flate(
            pil_img, allow_quantize=True, use_zopfli=use_zopfli
        )
        if payload is not None and payload.total_bytes < orig_raw_len:
            write_indexed_flate_to_xobject(pdf, img_obj, payload)
            return True
        return smask_changed

    if codec == ImageCodec.JPX:
        encoded = _encode_with_ssim_floor(pil_img, img_cfg.quality, img_cfg.ssim_floor, encode_jpx_bytes)
        if len(encoded) < orig_raw_len:
            _write_encoded_raster_to_xobject(
                img_obj, encoded, new_w, new_h, pil_img.mode, pikepdf.Name("/JPXDecode")
            )
            return True
        return smask_changed

    if codec == ImageCodec.JPEG:
        encoded = _encode_with_ssim_floor(
            pil_img,
            img_cfg.quality,
            img_cfg.ssim_floor,
            lambda im, q: encode_jpeg_smart(im, q, sharp_graphics=prof.is_ui_or_palette_graphic),
        )
        if len(encoded) < orig_raw_len:
            _write_encoded_raster_to_xobject(
                img_obj, encoded, new_w, new_h, pil_img.mode, pikepdf.Name("/DCTDecode")
            )
            return True
        return smask_changed

    # ImageCodec.AUTO: Multi-codec byte shootout!
    # Always evaluate smart progressive JPEG, and for UI/screenshots/diagrams/palette graphics also evaluate /Indexed Predictor-15 Flate
    jpeg_bytes = _encode_with_ssim_floor(
        pil_img,
        img_cfg.quality,
        img_cfg.ssim_floor,
        lambda im, q: encode_jpeg_smart(im, q, sharp_graphics=prof.is_ui_or_palette_graphic),
    )

    idx_payload = None
    if prof.is_ui_or_palette_graphic:
        idx_payload = encode_indexed_or_predicted_flate(
            pil_img,
            allow_quantize=(prof.unique_colors_sampled <= 512),
            use_zopfli=use_zopfli,
        )

    if idx_payload is not None and idx_payload.total_bytes <= len(jpeg_bytes):
        if idx_payload.total_bytes < orig_raw_len:
            write_indexed_flate_to_xobject(pdf, img_obj, idx_payload)
            return True
        return smask_changed

    if len(jpeg_bytes) < orig_raw_len:
        _write_encoded_raster_to_xobject(
            img_obj, jpeg_bytes, new_w, new_h, pil_img.mode, pikepdf.Name("/DCTDecode")
        )
        return True
    return smask_changed


# Backward-compatible alias
_recompress_image_xobject = recompress_image_xobject


def _write_ccitt_to_xobject(
    img_obj: pikepdf.Stream,
    g4_bytes: bytes,
    width: int,
    height: int,
    black_is_1: bool,
    *,
    keep_smask: bool = False,
) -> None:
    decode_parms = pikepdf.Dictionary(
        {
            "/K": -1,
            "/Columns": width,
            "/Rows": height,
            "/BlackIs1": black_is_1,
        }
    )
    img_obj.write(g4_bytes, filter=pikepdf.Name("/CCITTFaxDecode"), decode_parms=decode_parms)
    sd = img_obj.stream_dict
    sd["/Type"] = pikepdf.Name("/XObject")
    sd["/Subtype"] = pikepdf.Name("/Image")
    sd["/Width"] = width
    sd["/Height"] = height
    sd["/ColorSpace"] = pikepdf.Name("/DeviceGray")
    sd["/BitsPerComponent"] = 1
    drop_keys = ("/Decode", "/Mask") if keep_smask else ("/Decode", "/SMask", "/Mask")
    for k in drop_keys:
        if k in sd:
            del sd[k]


def _write_encoded_raster_to_xobject(
    img_obj: pikepdf.Stream,
    data: bytes,
    width: int,
    height: int,
    mode: str,
    filter_name: pikepdf.Name,
) -> None:
    img_obj.write(data, filter=filter_name)
    sd = img_obj.stream_dict
    sd["/Type"] = pikepdf.Name("/XObject")
    sd["/Subtype"] = pikepdf.Name("/Image")
    sd["/Width"] = width
    sd["/Height"] = height
    sd["/BitsPerComponent"] = 8
    sd["/ColorSpace"] = pikepdf.Name("/DeviceGray") if mode == "L" else pikepdf.Name("/DeviceRGB")
    for k in ("/Decode", "/DecodeParms"):
        if k in sd:
            del sd[k]


def compress_python(
    input_path: str | Path,
    output_path: str | Path,
    settings: CompressionSettings,
    password: str = "",
    token: CancellationToken | None = None,
    progress_cb: ProgressCallback | None = None,
) -> CompressionResult:
    """Run pure-Python pikepdf + PyMuPDF + Pillow compression without rasterizing vector pages."""
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_path = Path(output_path)
    orig_size = in_path.stat().st_size
    warnings: list[str] = []

    if progress_cb:
        progress_cb(0.05, "Opening PDF...")

    work_input, flatten_tmp = _flatten_forms_if_requested(in_path, password, settings.cleanup, token)
    subset_tmp: Path | None = None
    try:
        if token:
            token.check()

        # Native PyMuPDF font subsetting pre-pass when embedded fonts are present
        if settings.structure.subset_fonts:
            sub_pw = "" if flatten_tmp is not None else password
            subset_tmp = subset_fonts_prepass(work_input, password=sub_pw, token=token)
            if subset_tmp is not None:
                work_input = subset_tmp

        open_pw = "" if (flatten_tmp is not None or subset_tmp is not None) else password

        xref_dpi: dict[int, float] = {}
        need_images = (
            settings.images.enable_downsample
            or settings.images.codec != ImageCodec.FLATE
            or settings.images.color_conversion != ColorConversion.ORIGINAL
            or settings.images.optimize_smask
            or settings.images.lossless_jpeg_optimize
        )
        if need_images:
            with fitz.open(str(work_input)) as fdoc:
                if fdoc.is_encrypted and not fdoc.authenticate(open_pw):
                    raise PermissionError("Invalid or missing PDF password.")
                xref_dpi = compute_image_display_dpi(fdoc)

        with pikepdf.open(str(work_input), password=open_pw) as pdf:
            if token:
                token.check()

            if settings.images.enable_downsample and settings.images.crop_clipped_images:
                crop_offpage_xobjects(pdf)

            if need_images:
                img_objs: dict[tuple[int, int], pikepdf.Stream] = {}
                visited_forms: set[tuple[int, int]] = set()
                for page in pdf.pages:
                    collect_page_image_xobjects(page, img_objs, visited_forms)

                total_imgs = len(img_objs)
                for idx, ((objnum, _), img_stream) in enumerate(img_objs.items()):
                    if token:
                        token.check()
                    dpi = xref_dpi.get(objnum, 150.0)
                    recompress_image_xobject(pdf, img_stream, dpi, settings)
                    if progress_cb and total_imgs > 0:
                        progress_cb(
                            0.10 + 0.65 * ((idx + 1) / total_imgs),
                            f"Optimizing image {idx + 1}/{total_imgs}...",
                        )

            if progress_cb:
                progress_cb(0.80, "Cleaning structure & objects...")
            apply_cleanup(pdf, settings.cleanup, settings.structure)

            if progress_cb:
                progress_cb(0.92, "Writing optimized PDF...")
            save_pikepdf_atomic(pdf, out_path, settings.structure, token=token)

        comp_size = out_path.stat().st_size
        if progress_cb:
            progress_cb(1.0, "Done")
        return CompressionResult(
            input_path=str(in_path),
            output_path=str(out_path),
            original_size=orig_size,
            compressed_size=comp_size,
            status=JobStatus.DONE,
            message="Optimized with Python engine (pikepdf + PyMuPDF + Pillow).",
            engine_used="python",
            warnings=warnings,
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        for tmp_p in (subset_tmp, flatten_tmp):
            if tmp_p is not None:
                if token:
                    token.unregister_temp(tmp_p)
                safe_remove_path(tmp_p)
