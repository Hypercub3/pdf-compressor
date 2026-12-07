"""Content-aware image XObject encoders, multi-codec byte shootouts, SMask/CMYK cleanup, and SSIM."""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from dataclasses import dataclass
from typing import Any

import numpy as np
import pikepdf
from PIL import Image, ImageCms

from pdf_compressor.core.binarize import encode_ccitt_g4_stream

try:
    import zopfli.zlib as _zopfli_zlib  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional accelerator
    _zopfli_zlib = None

try:
    import mozjpeg_lossless_optimization as _mozjpeg_opt  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional accelerator
    _mozjpeg_opt = None


@dataclass
class ImageContentProfile:
    """Lightweight visual characteristics of a raster image XObject."""

    is_near_grayscale: bool
    is_ui_or_palette_graphic: bool
    unique_colors_sampled: int
    sharp_edge_ratio: float
    max_chroma_p99: float


def compress_flate_bytes(raw: bytes, use_zopfli: bool = True) -> bytes:
    """Compress raw bytes into an RFC-1950 zlib/Flate stream (using Zopfli when available and <=8 MB)."""
    if use_zopfli and _zopfli_zlib is not None and len(raw) <= 8 * 1024 * 1024:
        try:
            z_bytes = _zopfli_zlib.compress(raw)
            if len(z_bytes) < len(raw):
                return z_bytes
        except Exception:
            pass
    return zlib.compress(raw, level=9)


def recompress_zlib_with_zopfli(zlib_stream: bytes, use_zopfli: bool = True) -> bytes:
    """Optionally tighten an existing zlib stream (e.g. PNG IDAT) with Zopfli if smaller."""
    if not use_zopfli or _zopfli_zlib is None or len(zlib_stream) > 4 * 1024 * 1024:
        return zlib_stream
    try:
        raw = zlib.decompress(zlib_stream)
        if len(raw) > 8 * 1024 * 1024:
            return zlib_stream
        tighter = _zopfli_zlib.compress(raw)
        return tighter if len(tighter) < len(zlib_stream) else zlib_stream
    except Exception:
        return zlib_stream


def profile_image_content(pil_img: Image.Image) -> ImageContentProfile:
    """Classify an image for near-grayscale demotion, palette-indexed Flate, and chroma subsampling."""
    w, h = pil_img.size
    stride = max(1, max(w, h) // 256)
    rgb_img = pil_img if pil_img.mode in ("RGB", "L") else pil_img.convert("RGB")
    arr = np.asarray(rgb_img)

    if arr.ndim == 2:
        sample_gray = arr[::stride, ::stride].astype(np.float32)
        unique_cnt = int(len(np.unique(arr[::stride, ::stride])))
        chroma_p99 = 0.0
        near_gray = True
    else:
        sample = arr[::stride, ::stride, :3]
        r = sample[..., 0].astype(np.float32)
        g = sample[..., 1].astype(np.float32)
        b = sample[..., 2].astype(np.float32)
        chroma = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
        chroma_p99 = float(np.percentile(chroma, 99)) if chroma.size else 0.0
        near_gray = chroma_p99 < 6.0
        sample_gray = 0.299 * r + 0.587 * g + 0.114 * b
        # Pack RGB into uint32 to count distinct sampled colors quickly
        packed = (
            (sample[..., 0].astype(np.uint32) << 16)
            | (sample[..., 1].astype(np.uint32) << 8)
            | sample[..., 2].astype(np.uint32)
        )
        unique_cnt = int(len(np.unique(packed)))

    # Measure ratio of exact flat adjacent pixels vs sharp step edges (characteristic of UI/charts/diagrams)
    if sample_gray.shape[0] >= 4 and sample_gray.shape[1] >= 4:
        dx = np.abs(np.diff(sample_gray, axis=1))
        dy = np.abs(np.diff(sample_gray, axis=0))
        flat_frac = 0.5 * (float(np.mean(dx <= 1.0)) + float(np.mean(dy <= 1.0)))
        sharp_frac = 0.5 * (float(np.mean(dx >= 32.0)) + float(np.mean(dy >= 32.0)))
    else:
        flat_frac = 1.0
        sharp_frac = 0.0

    is_ui_graphic = unique_cnt <= 256 or (unique_cnt <= 1400 and flat_frac >= 0.72)
    return ImageContentProfile(
        is_near_grayscale=near_gray,
        is_ui_or_palette_graphic=is_ui_graphic,
        unique_colors_sampled=unique_cnt,
        sharp_edge_ratio=sharp_frac,
        max_chroma_p99=chroma_p99,
    )


def encode_jpeg_smart(
    img: Image.Image,
    quality: int,
    *,
    sharp_graphics: bool = False,
) -> bytes:
    """Encode RGB or L image to progressive Huffman-optimized JPEG (with optional MozJPEG lossless pass)."""
    q = max(1, min(100, int(quality)))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    # Use 4:4:4 chroma on high-quality or sharp colored diagrams/text; 4:2:0 on continuous-tone photos
    subsampling = 0 if (q >= 90 or sharp_graphics) else 2

    buf_prog = io.BytesIO()
    save_kwargs: dict[str, Any] = {
        "format": "JPEG",
        "quality": q,
        "optimize": True,
        "progressive": True,
    }
    if img.mode == "RGB":
        save_kwargs["subsampling"] = subsampling
    img.save(buf_prog, **save_kwargs)
    best = buf_prog.getvalue()

    # On tiny images (<8 KB), baseline Huffman can occasionally beat multi-scan progressive headers
    if len(best) < 12_288:
        buf_base = io.BytesIO()
        save_kwargs["progressive"] = False
        img.save(buf_base, **save_kwargs)
        cand = buf_base.getvalue()
        if len(cand) < len(best):
            best = cand

    if _mozjpeg_opt is not None:
        try:
            moz = _mozjpeg_opt.optimize(best)
            if moz and len(moz) < len(best):
                best = moz
        except Exception:
            pass

    return best


def strip_jpeg_bloat_lossless(jpeg_bytes: bytes) -> bytes:
    """Losslessly strip EXIF, XMP, Photoshop IRB, comments, and embedded thumbnails from a JPEG stream.

    Strictly preserves `APP0` (JFIF), `APP2` (ICC_PROFILE), `APP14` (Adobe CMYK/YCCK color transform),
    quantization/Huffman tables, and entropy-coded scan data (`SOS` onward) so decoded pixels are
    100% bit-exact.
    """
    n = len(jpeg_bytes)
    if n < 4 or jpeg_bytes[0] != 0xFF or jpeg_bytes[1] != 0xD8:
        return jpeg_bytes

    # Markers safe to strip before SOS: COM (0xFE), APP1 (EXIF/XMP), APP3..APP13, APP15
    strip_markers = frozenset({0xFE, 0xE1, *range(0xE3, 0xEE), 0xEF})

    out = bytearray(b"\xff\xd8")
    pos = 2
    stripped_any = False

    while pos < n:
        if jpeg_bytes[pos] != 0xFF:
            # Unexpected non-marker byte before SOS -> abort safely and return original
            return jpeg_bytes
        # Skip fill 0xFF bytes
        while pos < n and jpeg_bytes[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = jpeg_bytes[pos]
        pos += 1

        # SOS (0xDA) or EOI (0xD9): copy marker + all remaining entropy-coded scan bytes verbatim
        if marker in (0xDA, 0xD9):
            out.extend(b"\xff" + bytes([marker]))
            out.extend(jpeg_bytes[pos:])
            break

        # Standalone markers without length payload
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            out.extend(b"\xff" + bytes([marker]))
            continue

        if pos + 2 > n:
            return jpeg_bytes
        seg_len = (jpeg_bytes[pos] << 8) | jpeg_bytes[pos + 1]
        if seg_len < 2 or pos + seg_len > n:
            return jpeg_bytes

        if marker in strip_markers:
            stripped_any = True
        else:
            out.extend(b"\xff" + bytes([marker]))
            out.extend(jpeg_bytes[pos : pos + seg_len])
        pos += seg_len

    candidate = bytes(out) if stripped_any and len(out) < n else jpeg_bytes

    # Optional lossless Huffman/progressive optimization via MozJPEG (skip CMYK/4-channel APP14 safety)
    if _mozjpeg_opt is not None and b"Adobe" not in candidate[:256]:
        try:
            moz = _mozjpeg_opt.optimize(candidate)
            if moz and len(moz) < len(candidate):
                candidate = moz
        except Exception:
            pass

    return candidate if len(candidate) < n else jpeg_bytes


@dataclass
class IndexedFlatePayload:
    """Encoded PDF `/Indexed` or PNG-predicted `/FlateDecode` payload."""

    flate_bytes: bytes
    palette_bytes: bytes | None  # None when grayscale / non-indexed
    hival: int
    bits_per_component: int
    colors: int  # 1 for Indexed or DeviceGray, 3 for DeviceRGB
    width: int
    height: int

    @property
    def total_bytes(self) -> int:
        return len(self.flate_bytes) + (len(self.palette_bytes) if self.palette_bytes else 0)


def _extract_png_chunks(png_bytes: bytes) -> tuple[int, int, bytes | None, bytes]:
    """Extract `(bit_depth, color_type, plte_or_none, concatenated_idat)` from a Pillow PNG buffer."""
    if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Invalid PNG header.")
    pos = 8
    bpc = 8
    color_type = 2
    plte: bytes | None = None
    idat = bytearray()
    while pos + 8 <= len(png_bytes):
        ln, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        chunk = png_bytes[pos + 8 : pos + 8 + ln]
        if ctype == b"IHDR":
            bpc = int(chunk[8])
            color_type = int(chunk[9])
        elif ctype == b"PLTE":
            plte = bytes(chunk)
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
        pos += 12 + ln
    return bpc, color_type, plte, bytes(idat)


def encode_indexed_or_predicted_flate(
    img: Image.Image,
    *,
    allow_quantize: bool = True,
    max_colors: int = 256,
    use_zopfli: bool = True,
) -> IndexedFlatePayload | None:
    """Encode an RGB or L image using PNG `/Predictor 15` Flate (and `/Indexed` palette when beneficial)."""
    w, h = img.size
    if img.mode == "L":
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        bpc, ctype, _, idat = _extract_png_chunks(buf.getvalue())
        if ctype != 0 or not idat:
            return None
        idat = recompress_zlib_with_zopfli(idat, use_zopfli=use_zopfli)
        return IndexedFlatePayload(
            flate_bytes=idat,
            palette_bytes=None,
            hival=0,
            bits_per_component=bpc,
            colors=1,
            width=w,
            height=h,
        )

    rgb = img if img.mode == "RGB" else img.convert("RGB")
    candidates: list[IndexedFlatePayload] = []

    # Candidate A: Palette-indexed PNG (/Indexed /DeviceRGB)
    try:
        # Check exact color count on small/medium images before lossy octree quantization
        arr = np.asarray(rgb)
        if w * h <= 1_500_000:
            packed = (
                (arr[..., 0].astype(np.uint32) << 16)
                | (arr[..., 1].astype(np.uint32) << 8)
                | arr[..., 2].astype(np.uint32)
            )
            uniq = np.unique(packed)
            exact_colors = len(uniq)
        else:
            exact_colors = max_colors + 1

        if exact_colors <= max_colors or allow_quantize:
            target_c = min(max_colors, max(2, exact_colors)) if exact_colors <= max_colors else max_colors
            q_img = rgb.quantize(
                colors=target_c,
                method=Image.Quantize.FASTOCTREE,
                dither=Image.Dither.NONE,
            )
            buf = io.BytesIO()
            q_img.save(buf, format="PNG", optimize=True)
            bpc, ctype, plte, idat = _extract_png_chunks(buf.getvalue())
            if ctype == 3 and plte and idat:
                idat = recompress_zlib_with_zopfli(idat, use_zopfli=use_zopfli)
                hival = max(0, (len(plte) // 3) - 1)
                candidates.append(
                    IndexedFlatePayload(
                        flate_bytes=idat,
                        palette_bytes=plte,
                        hival=hival,
                        bits_per_component=bpc,
                        colors=1,
                        width=w,
                        height=h,
                    )
                )
    except Exception:
        pass

    # Candidate B: Lossless 24-bit RGB PNG Predictor 15 (when quantization is disallowed)
    if not allow_quantize:
        try:
            buf_rgb = io.BytesIO()
            rgb.save(buf_rgb, format="PNG", optimize=True)
            bpc, ctype, _, idat = _extract_png_chunks(buf_rgb.getvalue())
            if ctype == 2 and idat:
                idat = recompress_zlib_with_zopfli(idat, use_zopfli=use_zopfli)
                candidates.append(
                    IndexedFlatePayload(
                        flate_bytes=idat,
                        palette_bytes=None,
                        hival=0,
                        bits_per_component=bpc,
                        colors=3,
                        width=w,
                        height=h,
                    )
                )
        except Exception:
            pass

    if not candidates:
        return None
    return min(candidates, key=lambda c: c.total_bytes)


def write_indexed_flate_to_xobject(
    pdf: pikepdf.Pdf,
    img_obj: pikepdf.Stream,
    payload: IndexedFlatePayload,
) -> None:
    """Write an `IndexedFlatePayload` into `img_obj` with spec-compliant `/Predictor 15` `/DecodeParms`."""
    dp = pikepdf.Dictionary(
        {
            "/Predictor": 15,
            "/Colors": payload.colors,
            "/BitsPerComponent": payload.bits_per_component,
            "/Columns": payload.width,
        }
    )
    img_obj.write(payload.flate_bytes, filter=pikepdf.Name("/FlateDecode"), decode_parms=dp)
    sd = img_obj.stream_dict
    sd["/Type"] = pikepdf.Name("/XObject")
    sd["/Subtype"] = pikepdf.Name("/Image")
    sd["/Width"] = payload.width
    sd["/Height"] = payload.height
    sd["/BitsPerComponent"] = payload.bits_per_component

    if payload.palette_bytes is not None:
        lut_stream = pdf.make_indirect(pikepdf.Stream(pdf, payload.palette_bytes))
        sd["/ColorSpace"] = pikepdf.Array(
            [pikepdf.Name("/Indexed"), pikepdf.Name("/DeviceRGB"), payload.hival, lut_stream]
        )
    elif payload.colors == 1:
        sd["/ColorSpace"] = pikepdf.Name("/DeviceGray")
    else:
        sd["/ColorSpace"] = pikepdf.Name("/DeviceRGB")

    for k in ("/Decode",):
        if k in sd:
            del sd[k]


def convert_cmyk_to_srgb_accurate(pil_img: Image.Image, raw_icc_profile: bytes | None = None) -> Image.Image:
    """Convert a CMYK Pillow Image to sRGB using embedded ICC profile (or perceptual Colorimetric fallback)."""
    if pil_img.mode != "CMYK":
        return pil_img.convert("RGB")
    if raw_icc_profile:
        try:
            src_prof = ImageCms.ImageCmsProfile(io.BytesIO(raw_icc_profile))
            dst_prof = ImageCms.createProfile("sRGB")
            converted = ImageCms.profileToProfile(pil_img, src_prof, dst_prof, outputMode="RGB")
            if converted is not None:
                return converted
        except Exception:
            pass
    # Clean calibrated nonlinear CMYK -> sRGB approximation (avoids Pillow's overly dark naive 255-C)
    arr = np.asarray(pil_img, dtype=np.float32) / 255.0
    c, m, y, k = arr[..., 0], arr[..., 1], arr[..., 2], arr[..., 3]
    inv_k = 1.0 - k
    r = (1.0 - np.minimum(1.0, c * inv_k + k)) ** 0.92
    g = (1.0 - np.minimum(1.0, m * inv_k + k)) ** 0.92
    b = (1.0 - np.minimum(1.0, y * inv_k + k)) ** 0.92
    rgb = np.clip(np.stack([r, g, b], axis=-1) * 255.0, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB")


def extract_embedded_icc_bytes(img_obj: pikepdf.Stream) -> bytes | None:
    """Extract raw ICC profile bytes if `img_obj` uses `[/ICCBased <stream>]`."""
    try:
        cs = img_obj.stream_dict.get("/ColorSpace")
        if isinstance(cs, pikepdf.Array) and len(cs) >= 2 and str(cs[0]) == "/ICCBased":
            icc_stream = cs[1]
            if isinstance(icc_stream, pikepdf.Stream):
                return icc_stream.read_bytes()
    except Exception:
        return None
    return None


def optimize_smask_xobject(
    pdf: pikepdf.Pdf,
    img_obj: pikepdf.Stream,
    target_size: tuple[int, int] | None = None,
    *,
    lossless_only: bool = False,
    use_zopfli: bool = True,
) -> bool:
    """Optimize or eliminate an Image XObject's `/SMask` soft-mask stream.

    - Deletes `/SMask` completely if every pixel is `255` (100% opaque).
    - Converts binary `{0, 255}` masks to 1-bit `/CCITTFaxDecode` when smaller.
    - Downsamples continuous-tone soft masks alongside `target_size` (when `lossless_only=False`)
      and recompresses with PNG `/Predictor 15` Flate.

    Returns:
        True if `/SMask` was deleted or recompressed smaller.
    """
    sd = img_obj.stream_dict
    smask = sd.get("/SMask")
    if not isinstance(smask, pikepdf.Stream):
        return False

    # Do not delete /Matte pre-multiplied soft masks without un-matting; only lossless-compress them
    has_matte = "/Matte" in smask.stream_dict

    try:
        sm_img = pikepdf.PdfImage(smask).as_pil_image().convert("L")
    except Exception:
        return False

    arr = np.asarray(sm_img)
    # 1. All-opaque soft mask -> completely redundant!
    if not has_matte and int(np.min(arr)) == 255:
        del sd["/SMask"]
        return True

    orig_raw_len = len(smask.read_raw_bytes())
    work_sm = sm_img
    if not lossless_only and target_size is not None and work_sm.size != target_size and not has_matte:
        work_sm = work_sm.resize(target_size, resample=Image.Resampling.BILINEAR)
        arr = np.asarray(work_sm)

    # 2. Binary hard mask ({0, 255} only) -> try 1-bit CCITT Group 4!
    uniq = np.unique(arr)
    if not has_matte and len(uniq) <= 2 and set(uniq.tolist()).issubset({0, 255}):
        try:
            g4_bytes, black_is_1 = encode_ccitt_g4_stream(arr)
            if len(g4_bytes) < orig_raw_len:
                w, h = work_sm.size
                dp = pikepdf.Dictionary(
                    {"/K": -1, "/Columns": w, "/Rows": h, "/BlackIs1": black_is_1}
                )
                smask.write(g4_bytes, filter=pikepdf.Name("/CCITTFaxDecode"), decode_parms=dp)
                smd = smask.stream_dict
                smd["/Width"] = w
                smd["/Height"] = h
                smd["/BitsPerComponent"] = 1
                smd["/ColorSpace"] = pikepdf.Name("/DeviceGray")
                return True
        except Exception:
            pass

    # 3. Continuous-tone soft mask -> PNG Predictor 15 Flate
    payload = encode_indexed_or_predicted_flate(work_sm, allow_quantize=False, use_zopfli=use_zopfli)
    if payload is not None and (payload.total_bytes < orig_raw_len or work_sm.size != sm_img.size):
        write_indexed_flate_to_xobject(pdf, smask, payload)
        return True
    return False


def deduplicate_icc_profiles(pdf: pikepdf.Pdf) -> int:
    """Deduplicate identical `/ICCBased` color profile streams across the PDF."""
    canonical: dict[str, pikepdf.Stream] = {}
    deduped = 0

    for obj in pdf.objects:
        d = obj.stream_dict if isinstance(obj, pikepdf.Stream) else (obj if isinstance(obj, pikepdf.Dictionary) else None)
        if d is None:
            continue
        cs = d.get("/ColorSpace")
        if isinstance(cs, pikepdf.Array) and len(cs) >= 2 and str(cs[0]) == "/ICCBased":
            icc = cs[1]
            if isinstance(icc, pikepdf.Stream) and icc.is_indirect:
                try:
                    digest = hashlib.sha256(icc.read_bytes()).hexdigest()
                except Exception:
                    continue
                if digest in canonical:
                    if icc.objgen != canonical[digest].objgen:
                        cs[1] = canonical[digest]
                        deduped += 1
                else:
                    canonical[digest] = icc
    return deduped


def compute_fast_ssim(ref_img: Image.Image, cand_bytes: bytes) -> float:
    """Compute fast luminance SSIM in [0, 1] between `ref_img` and encoded JPEG/JPX `cand_bytes`."""
    try:
        with Image.open(io.BytesIO(cand_bytes)) as dec_img:
            dec_gray = dec_img.convert("L")
    except Exception:
        return 1.0

    ref_gray = ref_img.convert("L")
    w, h = ref_gray.size
    if dec_gray.size != (w, h):
        dec_gray = dec_gray.resize((w, h), resample=Image.Resampling.BILINEAR)

    # Downsample to <= 384 px wide for <3ms vectorized SSIM evaluation
    if max(w, h) > 384:
        scale = 384.0 / max(w, h)
        sw, sh = max(16, int(round(w * scale))), max(16, int(round(h * scale)))
        ref_gray = ref_gray.resize((sw, sh), resample=Image.Resampling.BOX)
        dec_gray = dec_gray.resize((sw, sh), resample=Image.Resampling.BOX)

    x = np.asarray(ref_gray, dtype=np.float64)
    y = np.asarray(dec_gray, dtype=np.float64)
    if x.shape[0] < 8 or x.shape[1] < 8:
        return 1.0

    # 8x8 non-overlapping block SSIM
    bh = (x.shape[0] // 8) * 8
    bw = (x.shape[1] // 8) * 8
    xb = x[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8)
    yb = y[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8)

    mux = xb.mean(axis=(1, 3))
    muy = yb.mean(axis=(1, 3))
    vx = xb.var(axis=(1, 3))
    vy = yb.var(axis=(1, 3))
    cov = ((xb - mux[:, None, :, None]) * (yb - muy[:, None, :, None])).mean(axis=(1, 3))

    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    num = (2.0 * mux * muy + c1) * (2.0 * cov + c2)
    den = (mux * mux + muy * muy + c1) * (vx + vy + c2)
    return float(np.mean(num / np.maximum(den, 1e-9)))


def crop_offpage_xobjects(pdf: pikepdf.Pdf) -> int:
    """Trim off-page pixels from exclusive axis-aligned Image XObjects when >30% lies outside page bounds.

    Recomputes the exact `cm` placement matrix from snapped integer pixel boundaries so visible
    pixels retain 0.0 sub-point positional shift.
    """
    op_q_push = pikepdf.Operator("q")
    op_q_pop = pikepdf.Operator("Q")
    op_cm = pikepdf.Operator("cm")
    op_do = pikepdf.Operator("Do")

    # Count total `Do` references across all pages & Form XObjects so shared images are never mutated
    ref_counts: dict[tuple[int, int], int] = {}
    for page in pdf.pages:
        res = page.obj.get("/Resources")
        if not isinstance(res, pikepdf.Dictionary):
            continue
        xobjs = res.get("/XObject")
        if not isinstance(xobjs, pikepdf.Dictionary):
            continue
        for _, xobj in xobjs.items():
            if isinstance(xobj, pikepdf.Stream) and xobj.is_indirect:
                key = tuple(xobj.objgen)
                ref_counts[key] = ref_counts.get(key, 0) + 1
                if str(xobj.stream_dict.get("/Subtype", "")) == "/Form":
                    sub_res = xobj.stream_dict.get("/Resources")
                    if isinstance(sub_res, pikepdf.Dictionary) and isinstance(sub_res.get("/XObject"), pikepdf.Dictionary):
                        for _, sx in sub_res["/XObject"].items():
                            if isinstance(sx, pikepdf.Stream) and sx.is_indirect:
                                sk = tuple(sx.objgen)
                                ref_counts[sk] = ref_counts.get(sk, 0) + 2

    cropped_count = 0
    for page in pdf.pages:
        if "/Contents" not in page.obj:
            continue
        res = page.obj.get("/Resources")
        if not isinstance(res, pikepdf.Dictionary):
            continue
        xobjs = res.get("/XObject")
        if not isinstance(xobjs, pikepdf.Dictionary):
            continue

        # Visible box = CropBox intersected with MediaBox (+ 2% safety bleed)
        mbox = [float(v) for v in page.mediabox]
        vx0, vy0, vx1, vy1 = min(mbox[0], mbox[2]), min(mbox[1], mbox[3]), max(mbox[0], mbox[2]), max(mbox[1], mbox[3])
        if "/CropBox" in page.obj:
            try:
                cb = [float(v) for v in page.cropbox]
                vx0 = max(vx0, min(cb[0], cb[2]))
                vy0 = max(vy0, min(cb[1], cb[3]))
                vx1 = min(vx1, max(cb[0], cb[2]))
                vy1 = min(vy1, max(cb[1], cb[3]))
            except Exception:
                pass
        bleed_x = (vx1 - vx0) * 0.02
        bleed_y = (vy1 - vy0) * 0.02
        bx0, by0, bx1, by1 = vx0 - bleed_x, vy0 - bleed_y, vx1 + bleed_x, vy1 + bleed_y

        try:
            ops = list(pikepdf.parse_content_stream(page))
        except Exception:
            continue

        # Count `Do` invocations on this page so multi-drawn images on the same page are skipped
        do_counts: dict[str, int] = {}
        for operands, op in ops:
            if op == op_do and operands:
                nm = str(operands[0])
                do_counts[nm] = do_counts.get(nm, 0) + 1

        # Track pure CTM stack (1,0,0,1,0,0) for simple `q a 0 0 d e f cm /Im Do Q` blocks
        ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        stack: list[tuple[float, float, float, float, float, float]] = []
        last_cm_idx: int | None = None
        modified_page = False

        for idx, (operands, op) in enumerate(ops):
            if op == op_q_push:
                stack.append(ctm)
                last_cm_idx = None
            elif op == op_q_pop:
                if stack:
                    ctm = stack.pop()
                last_cm_idx = None
            elif op == op_cm and len(operands) == 6:
                try:
                    a, b, c, d, e, f = (float(x) for x in operands)
                except Exception:
                    last_cm_idx = None
                    continue
                # Multiply CTM: M_new = M_op * CTM
                ca, cb, cc, cd, ce, cf = ctm
                ctm = (
                    a * ca + b * cc,
                    a * cb + b * cd,
                    c * ca + d * cc,
                    c * cb + d * cd,
                    e * ca + f * cc + ce,
                    e * cb + f * cd + cf,
                )
                # Only rewrite direct top-level unrotated positive-scale `cm` matrices
                parent_ctm = stack[-1] if stack else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                if parent_ctm == (1.0, 0.0, 0.0, 1.0, 0.0, 0.0) and abs(b) < 1e-6 and abs(c) < 1e-6 and a > 1.0 and d > 1.0:
                    last_cm_idx = idx
                else:
                    last_cm_idx = None
            elif op == op_do and operands and last_cm_idx is not None:
                im_name = str(operands[0])
                if do_counts.get(im_name, 0) != 1:
                    last_cm_idx = None
                    continue
                xobj = xobjs.get(im_name)
                if not (isinstance(xobj, pikepdf.Stream) and xobj.is_indirect):
                    last_cm_idx = None
                    continue
                if str(xobj.stream_dict.get("/Subtype", "")) != "/Image":
                    last_cm_idx = None
                    continue
                if ref_counts.get(tuple(xobj.objgen), 2) != 1:
                    last_cm_idx = None
                    continue
                if "/SMask" in xobj.stream_dict or "/Mask" in xobj.stream_dict or xobj.stream_dict.get("/ImageMask") == True:  # noqa: E712
                    last_cm_idx = None
                    continue

                cm_ops = ops[last_cm_idx][0]
                w_pt, h_pt, x_pt, y_pt = float(cm_ops[0]), float(cm_ops[3]), float(cm_ops[4]), float(cm_ops[5])
                ix0, iy0 = max(bx0, x_pt), max(by0, y_pt)
                ix1, iy1 = min(bx1, x_pt + w_pt), min(by1, y_pt + h_pt)
                if ix1 <= ix0 + 4.0 or iy1 <= iy0 + 4.0:
                    last_cm_idx = None
                    continue
                vis_frac = ((ix1 - ix0) * (iy1 - iy0)) / max(1.0, w_pt * h_pt)
                if vis_frac >= 0.70:
                    last_cm_idx = None
                    continue

                try:
                    pil_img = pikepdf.PdfImage(xobj).as_pil_image()
                except Exception:
                    last_cm_idx = None
                    continue
                iw, ih = pil_img.size
                if iw < 64 or ih < 64:
                    last_cm_idx = None
                    continue

                u0 = max(0.0, (ix0 - x_pt) / w_pt)
                u1 = min(1.0, (ix1 - x_pt) / w_pt)
                v0 = max(0.0, (iy0 - y_pt) / h_pt)
                v1 = min(1.0, (iy1 - y_pt) / h_pt)

                px0 = max(0, int(np.floor(u0 * iw)))
                px1 = min(iw, int(np.ceil(u1 * iw)))
                py0 = max(0, int(np.floor((1.0 - v1) * ih)))
                py1 = min(ih, int(np.ceil((1.0 - v0) * ih)))
                if (px1 - px0) < 16 or (py1 - py0) < 16 or ((px1 - px0) * (py1 - py0)) >= int(iw * ih * 0.75):
                    last_cm_idx = None
                    continue

                cropped_img = pil_img.crop((px0, py0, px1, py1))
                if cropped_img.mode not in ("RGB", "L"):
                    cropped_img = cropped_img.convert("RGB")
                payload = encode_indexed_or_predicted_flate(cropped_img, allow_quantize=False)
                if payload is None or payload.total_bytes >= len(xobj.read_raw_bytes()):
                    last_cm_idx = None
                    continue

                write_indexed_flate_to_xobject(pdf, xobj, payload)
                new_x = x_pt + (px0 / iw) * w_pt
                new_w = ((px1 - px0) / iw) * w_pt
                new_y = y_pt + ((ih - py1) / ih) * h_pt
                new_h = ((py1 - py0) / ih) * h_pt
                ops[last_cm_idx] = (
                    [round(new_w, 4), 0, 0, round(new_h, 4), round(new_x, 4), round(new_y, 4)],
                    op_cm,
                )
                modified_page = True
                cropped_count += 1
                last_cm_idx = None

        if modified_page:
            page.obj["/Contents"] = pdf.make_stream(pikepdf.unparse_content_stream(ops))

    return cropped_count

