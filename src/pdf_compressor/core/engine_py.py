"""Pure-Python pikepdf + PyMuPDF + Pillow compression, lossless optimization, and cleanup engine."""

from __future__ import annotations

import hashlib
import io
import time
from pathlib import Path
from typing import Any, Callable

import fitz
import numpy as np
import pikepdf
from PIL import Image

from pdf_compressor.core.binarize import binarize_image, encode_ccitt_g4_stream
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


def _resample_mode(flt: DownsampleFilter) -> Image.Resampling:
    if flt == DownsampleFilter.SUBSAMPLE:
        return Image.Resampling.NEAREST
    if flt == DownsampleFilter.AVERAGE:
        return Image.Resampling.BOX
    return Image.Resampling.BICUBIC


def encode_jpeg_bytes(img: Image.Image, quality: int) -> bytes:
    """Encode an RGB or grayscale Pillow Image to optimized baseline JPEG."""
    q = max(1, min(100, int(quality)))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=q, optimize=True)
    return buf.getvalue()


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
    # Also scan every indirect object to catch any detached PieceInfo dictionaries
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
            for key in ("/Subtype", "/Width", "/Height", "/BitsPerComponent", "/ColorSpace", "/Filter", "/DecodeParms", "/Decode", "/ImageMask"):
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
                    # Avoid deduplicating images with soft masks that differ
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


def apply_cleanup(
    pdf: pikepdf.Pdf,
    cleanup: CleanupSettings,
    structure: StructureSettings,
) -> None:
    """Apply privacy, metadata, annotations, forms, bookmarks, JS, attachments, and bloat stripping."""
    root = pdf.Root

    if structure.strip_piece_info or cleanup.strip_piece_info:
        strip_piece_info_recursive(pdf)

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
    if cleanup.strip_annotations or cleanup.strip_hyperlinks or cleanup.form_handling == FormHandling.REMOVE or cleanup.strip_javascript:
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

    if structure.deduplicate_xobjects:
        deduplicate_xobjects(pdf)

    if structure.remove_unused_objects:
        try:
            pdf.remove_unreferenced_resources()
        except Exception:
            pass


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
            "recompress_flate": structure.compress_streams,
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


def _compute_image_display_dpi(fitz_doc: fitz.Document) -> dict[int, float]:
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


def _recompress_image_xobject(
    pdf: pikepdf.Pdf,
    img_obj: pikepdf.Stream,
    display_dpi: float,
    settings: CompressionSettings,
) -> bool:
    """Downsample and recompress a single PDF Image XObject in place if beneficial."""
    sd = img_obj.stream_dict
    if sd.get("/ImageMask") == True:  # noqa: E712
        return False

    try:
        w = int(sd.get("/Width", 0))
        h = int(sd.get("/Height", 0))
        bpc = int(sd.get("/BitsPerComponent", 8))
    except Exception:
        return False

    if w < 32 or h < 32:
        return False

    orig_raw_len = len(img_obj.read_raw_bytes())
    img_cfg = settings.images

    # Skip lossless image re-encoding when downsample is off and codec is FLATE
    if not img_cfg.enable_downsample and img_cfg.codec == ImageCodec.FLATE and img_cfg.color_conversion == ColorConversion.ORIGINAL:
        return False

    try:
        pdf_img = pikepdf.PdfImage(img_obj)
        pil_img = pdf_img.as_pil_image()
    except Exception:
        return False

    is_mono = bpc == 1 or pil_img.mode == "1"
    is_gray = (not is_mono) and pil_img.mode in ("L", "LA")

    # Determine target DPI & threshold for this image class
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

    # Apply color conversion
    if img_cfg.color_conversion == ColorConversion.MONOCHROME:
        bin_res = binarize_image(
            pil_img,
            method=settings.mono.binarize_method,
            fixed_threshold=settings.mono.fixed_threshold,
            darkness_bias=settings.mono.darkness_bias,
            background_normalize=settings.mono.background_normalize,
            auto_despeckle=settings.mono.auto_despeckle,
        )
        g4_bytes, black_is_1 = encode_ccitt_g4_stream(bin_res.binary)
        if len(g4_bytes) < orig_raw_len:
            _write_ccitt_to_xobject(img_obj, g4_bytes, new_w, new_h, black_is_1)
            return True
        return False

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
            _write_ccitt_to_xobject(img_obj, g4_bytes, new_w, new_h, black_is_1)
            return True
        return False

    # Select codec for color/grayscale image
    codec = img_cfg.codec
    if codec == ImageCodec.FLATE:
        # Re-encode lossless raw Flate only if downsampled
        if (new_w, new_h) == (w, h):
            return False
        raw = pil_img.tobytes()
        cs = pikepdf.Name("/DeviceGray") if pil_img.mode == "L" else pikepdf.Name("/DeviceRGB")
        img_obj.write(raw)
        sd["/Width"] = new_w
        sd["/Height"] = new_h
        sd["/BitsPerComponent"] = 8
        sd["/ColorSpace"] = cs
        for k in ("/Decode", "/DecodeParms"):
            if k in sd:
                del sd[k]
        return True

    if codec == ImageCodec.JPX:
        encoded = encode_jpx_bytes(pil_img, img_cfg.quality)
        if len(encoded) < orig_raw_len or (new_w, new_h) != (w, h):
            if len(encoded) < orig_raw_len:
                _write_encoded_raster_to_xobject(
                    img_obj, encoded, new_w, new_h, pil_img.mode, pikepdf.Name("/JPXDecode")
                )
                return True
        return False

    # Default / AUTO / JPEG -> DCTDecode
    encoded = encode_jpeg_bytes(pil_img, img_cfg.quality)
    if len(encoded) < orig_raw_len:
        _write_encoded_raster_to_xobject(
            img_obj, encoded, new_w, new_h, pil_img.mode, pikepdf.Name("/DCTDecode")
        )
        return True
    return False


def _write_ccitt_to_xobject(
    img_obj: pikepdf.Stream,
    g4_bytes: bytes,
    width: int,
    height: int,
    black_is_1: bool,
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
    for k in ("/Decode", "/SMask", "/Mask"):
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
    try:
        if token:
            token.check()

        # Measure rendered DPI of images using PyMuPDF
        xref_dpi: dict[int, float] = {}
        need_images = (
            settings.images.enable_downsample
            or settings.images.codec != ImageCodec.FLATE
            or settings.images.color_conversion != ColorConversion.ORIGINAL
        )
        if need_images:
            with fitz.open(str(work_input)) as fdoc:
                if fdoc.is_encrypted and not fdoc.authenticate(password):
                    raise PermissionError("Invalid or missing PDF password.")
                xref_dpi = _compute_image_display_dpi(fdoc)

        with pikepdf.open(str(work_input), password=password) as pdf:
            if token:
                token.check()

            if need_images:
                # Collect unique image objects referenced across pages
                img_objs: dict[tuple[int, int], pikepdf.Stream] = {}
                for page in pdf.pages:
                    res = page.obj.get("/Resources")
                    if not isinstance(res, pikepdf.Dictionary):
                        continue
                    xobjs = res.get("/XObject")
                    if not isinstance(xobjs, pikepdf.Dictionary):
                        continue
                    for _, xobj in xobjs.items():
                        if isinstance(xobj, pikepdf.Stream) and str(xobj.stream_dict.get("/Subtype", "")) == "/Image":
                            if xobj.is_indirect:
                                img_objs[tuple(xobj.objgen)] = xobj

                total_imgs = len(img_objs)
                for idx, ((objnum, _), img_stream) in enumerate(img_objs.items()):
                    if token:
                        token.check()
                    dpi = xref_dpi.get(objnum, 150.0)
                    _recompress_image_xobject(pdf, img_stream, dpi, settings)
                    if progress_cb and total_imgs > 0:
                        progress_cb(0.10 + 0.65 * ((idx + 1) / total_imgs), f"Optimizing image {idx + 1}/{total_imgs}...")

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
            message="Optimized with Python engine (pikepdf + Pillow).",
            engine_used="python",
            warnings=warnings,
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        if flatten_tmp is not None:
            if token:
                token.unregister_temp(flatten_tmp)
            safe_remove_path(flatten_tmp)
