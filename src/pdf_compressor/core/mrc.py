"""Mixed Raster Content (2/3-Layer Inpainted MRC) and ROI Photo Cutout decomposition engine.

Decomposes compound scanned pages (crisp text/math/stamps + continuous-tone photos or colored fills)
into native PDF 1.4+ multi-layer compositions:
- 300 DPI 1-bit `/ImageMask` selector layer (participating in shared `JBIG2Globals` or `CCITT G4`)
- 100-150 DPI text-inpainted Background layer (`JPX` or progressive `JPEG` with zero text-edge ringing)
- Optional 75-100 DPI Foreground color layer (omitted automatically when all masked ink is neutral dark,
  using a zero-byte `r g b rg` PDF fill instead!)
- Optional ROI Cutout shootout (1-bit white-masked base + tight-cropped 150 DPI photo overlays) when
  continuous-tone graphics occupy compact rectangular regions on clean white paper.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np
import pikepdf
from PIL import Image

from pdf_compressor.core.binarize import (
    _box_mean,
    binarize_image,
    clean_scan_margins,
    estimate_and_deskew,
    normalize_background_color,
)
from pdf_compressor.core.image_codecs import compute_fast_ssim, encode_jpeg_smart
from pdf_compressor.core.models import (
    MixedPageMode,
    MonoBinarizationSettings,
    PhotoCodec,
)


@dataclass
class RoiPhotoBox:
    """Cropped continuous-tone photo overlay placed over a white-masked 1-bit base page."""

    norm_bbox: tuple[float, float, float, float]  # (u0, v0_bottom, u1, v1_top) in [0..1] page space
    encoded_bytes: bytes
    width: int
    height: int
    mode: str  # "RGB" or "L"
    filter_name: pikepdf.Name


@dataclass
class PreparedMrcPage:
    """Prepared hybrid decomposition for a single compound scanned page."""

    page_index: int
    strategy: str  # "mrc_2layer", "mrc_3layer", or "roi_cutout"
    mask_binary: np.ndarray  # uint8 0 (ink / foreground) and 255 (transparent / paper)
    mask_width: int
    mask_height: int
    is_image_mask: bool  # True for MRC (/ImageMask true); False for ROI Cutout (opaque 1-bit base)
    # MRC layers
    bg_bytes: bytes = b""
    bg_width: int = 0
    bg_height: int = 0
    bg_mode: str = "RGB"
    bg_filter: pikepdf.Name = field(default_factory=lambda: pikepdf.Name("/JPXDecode"))
    fg_bytes: bytes | None = None
    fg_width: int = 0
    fg_height: int = 0
    fg_filter: pikepdf.Name = field(default_factory=lambda: pikepdf.Name("/JPXDecode"))
    mono_ink_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    # ROI Cutout overlays
    roi_boxes: list[RoiPhotoBox] = field(default_factory=list)


def _dilate_mask_2px(mask: np.ndarray) -> np.ndarray:
    """Fast vectorized 5x5 morphological dilation (`radius=2`) of a boolean mask."""
    h, w = mask.shape
    p = np.pad(mask.astype(np.uint8), ((2, 2), (2, 2)), mode="edge")
    # 5x5 sum via integral-style separable window
    row_sum = p[:, 0:w] + p[:, 1 : w + 1] + p[:, 2 : w + 2] + p[:, 3 : w + 3] + p[:, 4 : w + 4]
    box_sum = (
        row_sum[0:h, :]
        + row_sum[1 : h + 1, :]
        + row_sum[2 : h + 2, :]
        + row_sum[3 : h + 3, :]
        + row_sum[4 : h + 4, :]
    )
    return box_sum > 0


def _inpaint_masked_rgb(rgb: np.ndarray, hole_mask: np.ndarray, tile_px: int = 16) -> np.ndarray:
    """Smoothly inpaint `hole_mask` pixels in `rgb` from surrounding unmasked pixels.

    Eliminates sharp text/line transitions from the MRC background (or fills non-ink gaps in the
    MRC foreground) in <25 ms pure vectorized NumPy + Pillow bilinear interpolation.
    """
    h, w = rgb.shape[:2]
    valid = (~hole_mask).astype(np.float32)
    if not np.any(hole_mask) or not np.any(valid > 0):
        return rgb.copy()

    gh = max(4, h // max(4, tile_px))
    gw = max(4, w // max(4, tile_px))

    # Downsample weighted RGB and valid weights onto coarse grid via Pillow BOX averaging
    w_img = Image.fromarray((valid * 255.0).astype(np.uint8), mode="L").resize(
        (gw, gh), resample=Image.Resampling.BOX
    )
    w_grid = np.asarray(w_img, dtype=np.float32) / 255.0

    premult = (rgb.astype(np.float32) * valid[..., None]).astype(np.uint8)
    pm_img = Image.fromarray(premult, mode="RGB").resize((gw, gh), resample=Image.Resampling.BOX)
    pm_grid = np.asarray(pm_img, dtype=np.float32)

    # Propagate colors into any 100%-masked grid cells via 3 passes of 3x3 weighted box smoothing
    cur_pm = pm_grid
    cur_w = w_grid
    for _ in range(3):
        if not np.any(cur_w < 1e-3):
            break
        sm_w = _box_mean(cur_w, radius=2)
        sm_pm = np.stack([_box_mean(cur_pm[..., c], radius=2) for c in range(3)], axis=-1)
        empty = cur_w < 1e-3
        cur_w = np.where(empty, sm_w, cur_w)
        cur_pm = np.where(empty[..., None], sm_pm, cur_pm)

    denom = np.maximum(cur_w[..., None], 1e-3)
    coarse_rgb = np.clip(cur_pm / denom, 0.0, 255.0).astype(np.uint8)
    smooth_full = np.asarray(
        Image.fromarray(coarse_rgb, mode="RGB").resize((w, h), resample=Image.Resampling.BILINEAR)
    )
    return np.where(hole_mask[..., None], smooth_full, rgb)


def _detect_photo_tile_grid(norm_rgb: np.ndarray, tile_px: int = 32) -> tuple[np.ndarray, int, int]:
    """Identify coarse grid tiles containing continuous-tone photos, halftones, or solid color fills."""
    h, w = norm_rgb.shape[:2]
    ty = max(1, h // tile_px)
    tx = max(1, w // tile_px)
    ch_h = ty * tile_px
    ch_w = tx * tile_px

    crop = norm_rgb[:ch_h, :ch_w, :3].astype(np.float32)
    r, g, b = crop[..., 0], crop[..., 1], crop[..., 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    chroma = cmax - cmin
    sat = np.where(cmax > 1.0, chroma / np.maximum(cmax, 1.0), 0.0)
    chromatic = (chroma > 32.0) & (sat > 0.20) & (cmax > 45.0)

    gx = np.abs(np.diff(lum, axis=1, prepend=lum[:, :1]))
    gy = np.abs(np.diff(lum, axis=0, prepend=lum[:1, :]))
    smooth_mid = (lum >= 58.0) & (lum <= 208.0) & (np.maximum(gx, gy) < 26.0)

    lum_t = lum.reshape(ty, tile_px, tx, tile_px)
    sm_t = smooth_mid.reshape(ty, tile_px, tx, tile_px)
    ch_t = chromatic.reshape(ty, tile_px, tx, tile_px)

    sm_frac = np.mean(sm_t, axis=(1, 3))
    ch_frac = np.mean(ch_t, axis=(1, 3))
    t_mean = np.mean(lum_t, axis=(1, 3))
    t_std = np.std(lum_t, axis=(1, 3))
    paper_frac = np.mean((lum_t > 205.0) & (~ch_t), axis=(1, 3))

    # A tile is continuous-tone / color graphic interior (belongs to Background, NOT 1-bit text mask)
    # when it is dominated by smooth midtones, dense color fill (>45% chromatic), or dark non-paper fill.
    # Note: thin colored pen strokes or stamps on white paper have ch_frac < 0.40 and paper_frac >= 0.45,
    # so they stay in the 300-DPI 1-bit Mask + Foreground color layer!
    photo_grid = (
        (sm_frac >= 0.34)
        | (ch_frac >= 0.45)
        | ((paper_frac < 0.25) & (t_mean < 185.0))
        | ((t_mean >= 70.0) & (t_mean <= 195.0) & (t_std >= 26.0) & (paper_frac < 0.40))
    )
    return photo_grid, ty, tx


def _encode_photo_layer(
    pil_img: Image.Image,
    codec: PhotoCodec,
    quality: int,
    encode_jpx_fn,
    ssim_floor: float = 0.0,
) -> tuple[bytes, pikepdf.Name]:
    """Encode an RGB or L MRC layer / ROI photo with JPX or Progressive JPEG (respecting optional SSIM floor)."""
    q = max(15, min(98, int(quality)))

    def _enc(q_val: int) -> tuple[bytes, pikepdf.Name]:
        if codec == PhotoCodec.JPX:
            return encode_jpx_fn(pil_img, q_val), pikepdf.Name("/JPXDecode")
        return encode_jpeg_smart(pil_img, q_val, sharp_graphics=False), pikepdf.Name("/DCTDecode")

    data, flt = _enc(q)
    if ssim_floor > 0.50:
        cur_q = q
        while cur_q < 94:
            sc = compute_fast_ssim(pil_img, data)
            if sc >= ssim_floor:
                break
            cur_q = min(95, cur_q + 8)
            data, flt = _enc(cur_q)
            if cur_q >= 94:
                break
    return data, flt


def _try_build_roi_cutout(
    work_rgb: np.ndarray,
    full_ink_mask: np.ndarray,
    photo_grid: np.ndarray,
    tile_px: int,
    text_dpi: int,
    mono_cfg: MonoBinarizationSettings,
    encode_jpx_fn,
    ssim_floor: float,
) -> tuple[np.ndarray, list[RoiPhotoBox], int] | None:
    """Attempt clean rectangular ROI photo cutouts over a 300-DPI 1-bit base when suitable.

    Suitable only when:
    - Paper background is uniform white/normalized,
    - All text outside the photo bounding boxes is neutral dark ink (no colored pen/stamps outside ROIs),
    - Visual photo/color tiles cluster into 1..3 compact bounding boxes covering <52% of page area.
    """
    h, w = work_rgb.shape[:2]
    ty, tx = photo_grid.shape

    # Find connected components on `photo_grid` (including any chromatic tiles)
    r, g, b = work_rgb[..., 0].astype(np.float32), work_rgb[..., 1].astype(np.float32), work_rgb[..., 2].astype(np.float32)
    cmax = np.maximum(np.maximum(r, g), b)
    chroma = cmax - np.minimum(np.minimum(r, g), b)
    sat = np.where(cmax > 1.0, chroma / np.maximum(cmax, 1.0), 0.0)
    chromatic = (chroma > 34.0) & (sat > 0.22) & (cmax > 45.0)
    ch_crop = chromatic[: ty * tile_px, : tx * tile_px].reshape(ty, tile_px, tx, tile_px)
    roi_grid = photo_grid | (np.mean(ch_crop, axis=(1, 3)) >= 0.025)

    if not np.any(roi_grid):
        return None

    visited = np.zeros_like(roi_grid, dtype=np.bool_)
    boxes_px: list[tuple[int, int, int, int]] = []

    for sy in range(ty):
        for sx in range(tx):
            if not roi_grid[sy, sx] or visited[sy, sx]:
                continue
            q: deque[tuple[int, int]] = deque([(sy, sx)])
            visited[sy, sx] = True
            min_y = max_y = sy
            min_x = max_x = sx
            while q:
                cy, cx = q.popleft()
                min_y, max_y = min(min_y, cy), max(max_y, cy)
                min_x, max_x = min(min_x, cx), max(max_x, cx)
                for ny in range(max(0, cy - 1), min(ty, cy + 2)):
                    for nx in range(max(0, cx - 1), min(tx, cx + 2)):
                        if roi_grid[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))
            # Convert tile box -> pixel box with 4px padding
            px0 = max(0, min_x * tile_px - 4)
            py0 = max(0, min_y * tile_px - 4)
            px1 = min(w, (max_x + 1) * tile_px + 4)
            py1 = min(h, (max_y + 1) * tile_px + 4)
            if (px1 - px0) >= 32 and (py1 - py0) >= 32:
                boxes_px.append((px0, py0, px1, py1))

    if not (1 <= len(boxes_px) <= 3):
        return None

    total_box_area = sum((x1 - x0) * (y1 - y0) for (x0, y0, x1, y1) in boxes_px)
    if total_box_area > int(w * h * 0.52):
        return None

    # Verify ink OUTSIDE the ROI boxes has negligible color (otherwise colored text outside ROI loses color!)
    outside_ink = full_ink_mask.copy()
    for x0, y0, x1, y1 in boxes_px:
        outside_ink[y0:y1, x0:x1] = False
    if np.any(outside_ink):
        outside_chroma = chroma[outside_ink]
        if float(np.percentile(outside_chroma, 98)) > 34.0:
            return None

    # Build white-masked 1-bit base + cropped ROI photo streams
    base_binary = np.where(outside_ink, 0, 255).astype(np.uint8)
    photo_scale = min(1.0, float(mono_cfg.photo_dpi) / max(72.0, float(text_dpi)))
    roi_results: list[RoiPhotoBox] = []
    photo_bytes_sum = 0

    for x0, y0, x1, y1 in boxes_px:
        crop_pil = Image.fromarray(work_rgb[y0:y1, x0:x1], mode="RGB")
        cw, ch = crop_pil.size
        if photo_scale < 0.96:
            nw = max(16, int(round(cw * photo_scale)))
            nh = max(16, int(round(ch * photo_scale)))
            crop_pil = crop_pil.resize((nw, nh), resample=Image.Resampling.LANCZOS)
        # Auto-demote grayscale photo cutout to 'L'
        c_sub = chroma[y0:y1, x0:x1]
        if float(np.percentile(c_sub, 99)) < 18.0:
            crop_pil = crop_pil.convert("L")
        enc_bytes, flt = _encode_photo_layer(
            crop_pil,
            mono_cfg.photo_codec,
            mono_cfg.photo_quality,
            encode_jpx_fn,
            ssim_floor=ssim_floor,
        )
        photo_bytes_sum += len(enc_bytes)
        u0 = x0 / float(w)
        u1 = x1 / float(w)
        v0_bot = (h - y1) / float(h)
        v1_top = (h - y0) / float(h)
        roi_results.append(
            RoiPhotoBox(
                norm_bbox=(u0, v0_bot, u1, v1_top),
                encoded_bytes=enc_bytes,
                width=crop_pil.width,
                height=crop_pil.height,
                mode=crop_pil.mode,
                filter_name=flt,
            )
        )

    return base_binary, roi_results, photo_bytes_sum


def decompose_mixed_page(
    page_index: int,
    pil_img: Image.Image,
    mono_cfg: MonoBinarizationSettings,
    encode_jpx_fn,
    *,
    has_ocr_text: bool = False,
    ssim_floor: float = 0.0,
) -> PreparedMrcPage:
    """Decompose a compound scanned page bitmap into 2/3-Layer MRC or ROI Cutout overlays."""
    rgb_pil = pil_img if pil_img.mode == "RGB" else pil_img.convert("RGB")
    if mono_cfg.auto_deskew and not has_ocr_text:
        rgb_pil, _ = estimate_and_deskew(rgb_pil)

    raw_rgb = np.asarray(rgb_pil)
    if mono_cfg.clean_margins:
        raw_rgb, _ = clean_scan_margins(raw_rgb)

    if mono_cfg.background_normalize:
        work_rgb, _ = normalize_background_color(raw_rgb)
    else:
        work_rgb = raw_rgb

    h, w = work_rgb.shape[:2]
    r = work_rgb[..., 0].astype(np.float32)
    g = work_rgb[..., 1].astype(np.float32)
    b = work_rgb[..., 2].astype(np.float32)
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    cmax = np.maximum(np.maximum(r, g), b)
    chroma = cmax - np.minimum(np.minimum(r, g), b)

    # Effective ink darkness ensures bright saturated red/blue stamps & pen ink on paper are captured by the 1-bit mask
    ink_darkness = np.clip(np.minimum(lum, 255.0 - chroma * 0.85), 0.0, 255.0).astype(np.uint8)
    bin_res = binarize_image(
        ink_darkness,
        method=mono_cfg.binarize_method,
        fixed_threshold=mono_cfg.fixed_threshold,
        darkness_bias=mono_cfg.darkness_bias,
        background_normalize=mono_cfg.background_normalize,
        auto_despeckle=mono_cfg.auto_despeckle,
        clean_margins=False,
        stroke_smooth=mono_cfg.stroke_smooth,
        auto_deskew=False,
    )
    raw_ink_mask = bin_res.binary == 0

    # Suppress 1-bit mask inside continuous-tone photo/color-fill interiors (keep photos in Background!)
    tile_px = max(16, min(48, min(h, w) // 36))
    photo_grid, ty, tx = _detect_photo_tile_grid(work_rgb, tile_px=tile_px)
    photo_mask_full = np.zeros((h, w), dtype=np.bool_)
    if np.any(photo_grid):
        up_photo = np.repeat(np.repeat(photo_grid, tile_px, axis=0), tile_px, axis=1)
        photo_mask_full[: up_photo.shape[0], : up_photo.shape[1]] = up_photo

    # Inside photo tiles, only keep ultra-sharp near-black text labels overlaid on light areas
    gx = np.abs(np.diff(lum, axis=1, prepend=lum[:, :1]))
    gy = np.abs(np.diff(lum, axis=0, prepend=lum[:1, :]))
    sharp_overlay = (lum < 48.0) & (np.maximum(gx, gy) > 55.0)
    mrc_ink_mask = raw_ink_mask & ((~photo_mask_full) | sharp_overlay)
    mask_binary = np.where(mrc_ink_mask, 0, 255).astype(np.uint8)

    # Build text-inpainted Background layer
    dilated_ink = _dilate_mask_2px(mrc_ink_mask)
    inpainted_bg = _inpaint_masked_rgb(work_rgb, dilated_ink, tile_px=max(12, tile_px // 2))
    bg_scale = min(1.0, float(mono_cfg.mrc_bg_dpi) / max(72.0, float(mono_cfg.text_dpi)))
    bg_w = max(16, int(round(w * bg_scale)))
    bg_h = max(16, int(round(h * bg_scale)))
    bg_pil = Image.fromarray(inpainted_bg, mode="RGB")
    if (bg_w, bg_h) != (w, h):
        bg_pil = bg_pil.resize((bg_w, bg_h), resample=Image.Resampling.BILINEAR)

    # If background has near-zero chroma everywhere (e.g. grayscale photo + black text), encode bg as 'L'
    bg_arr_small = np.asarray(bg_pil, dtype=np.float32)
    bg_ch_p99 = float(
        np.percentile(
            np.max(bg_arr_small, axis=-1) - np.min(bg_arr_small, axis=-1),
            99.5,
        )
    )
    if bg_ch_p99 < 14.0:
        bg_pil = bg_pil.convert("L")

    bg_bytes, bg_flt = _encode_photo_layer(
        bg_pil,
        mono_cfg.photo_codec,
        mono_cfg.photo_quality,
        encode_jpx_fn,
        ssim_floor=ssim_floor,
    )

    # Check if masked foreground ink contains color (3-layer MRC) or is purely neutral dark (2-layer MRC!)
    fg_bytes: bytes | None = None
    fg_w = fg_h = 0
    fg_flt = bg_flt
    mono_rgb = (0.0, 0.0, 0.0)
    strategy = "mrc_2layer"

    if np.any(mrc_ink_mask):
        ink_chroma = chroma[mrc_ink_mask]
        ink_lum = lum[mrc_ink_mask]
        has_colored_ink = float(np.percentile(ink_chroma, 98.5)) >= 36.0 or (
            int(np.count_nonzero(ink_chroma >= 38.0)) >= max(40, int(mrc_ink_mask.sum() * 0.004))
        )
        if has_colored_ink:
            strategy = "mrc_3layer"
            fg_smooth = _inpaint_masked_rgb(work_rgb, ~mrc_ink_mask, tile_px=max(12, tile_px // 2))
            fg_scale = min(1.0, float(mono_cfg.mrc_fg_dpi) / max(72.0, float(mono_cfg.text_dpi)))
            fg_w = max(16, int(round(w * fg_scale)))
            fg_h = max(16, int(round(h * fg_scale)))
            fg_pil = Image.fromarray(fg_smooth, mode="RGB")
            if (fg_w, fg_h) != (w, h):
                fg_pil = fg_pil.resize((fg_w, fg_h), resample=Image.Resampling.BILINEAR)
            fg_bytes, fg_flt = _encode_photo_layer(
                fg_pil,
                mono_cfg.photo_codec,
                max(55, mono_cfg.photo_quality - 5),
                encode_jpx_fn,
                ssim_floor=0.0,
            )
        else:
            med_gray = float(np.clip(np.median(ink_lum) / 255.0, 0.0, 0.22))
            if med_gray < 0.14:
                med_gray = 0.0
            mono_rgb = (round(med_gray, 3), round(med_gray, 3), round(med_gray, 3))

    mrc_raster_bytes = len(bg_bytes) + (len(fg_bytes) if fg_bytes else 0)

    # Evaluate ROI Photo Cutout alternative when requested or in AUTO shootout mode
    if mono_cfg.mixed_mode in (MixedPageMode.AUTO, MixedPageMode.ROI_CUTOUT):
        roi_cand = _try_build_roi_cutout(
            work_rgb,
            raw_ink_mask,
            photo_grid,
            tile_px,
            mono_cfg.text_dpi,
            mono_cfg,
            encode_jpx_fn,
            ssim_floor,
        )
        if roi_cand is not None:
            roi_binary, roi_boxes, roi_photo_bytes = roi_cand
            if mono_cfg.mixed_mode == MixedPageMode.ROI_CUTOUT or roi_photo_bytes < int(mrc_raster_bytes * 0.92):
                return PreparedMrcPage(
                    page_index=page_index,
                    strategy="roi_cutout",
                    mask_binary=roi_binary,
                    mask_width=w,
                    mask_height=h,
                    is_image_mask=False,
                    roi_boxes=roi_boxes,
                )

    return PreparedMrcPage(
        page_index=page_index,
        strategy=strategy,
        mask_binary=mask_binary,
        mask_width=w,
        mask_height=h,
        is_image_mask=True,
        bg_bytes=bg_bytes,
        bg_width=bg_w,
        bg_height=bg_h,
        bg_mode=bg_pil.mode,
        bg_filter=bg_flt,
        fg_bytes=fg_bytes,
        fg_width=fg_w,
        fg_height=fg_h,
        fg_filter=fg_flt,
        mono_ink_rgb=mono_rgb,
    )


def install_mrc_or_roi_on_page(
    pdf: pikepdf.Pdf,
    pike_page: pikepdf.Page,
    prep: PreparedMrcPage,
    mask_stream: pikepdf.Stream,
) -> None:
    """Compose an MRC (2-layer or 3-layer) or ROI-Cutout page underneath existing `BT...ET` OCR operators."""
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

    def _alloc_name(base: str) -> str:
        nm = base
        i = 0
        while nm in xobjs or nm in old_image_names:
            i += 1
            nm = f"{base}{i}"
        return nm

    # Filter out old raster `Do` calls while preserving OCR `BT...ET` and any vector overlays
    kept_ops: list[tuple[list, pikepdf.Operator]] = []
    try:
        for operands, operator in pikepdf.parse_content_stream(pike_page):
            if operator == pikepdf.Operator("Do") and operands and str(operands[0]) in old_image_names:
                continue
            kept_ops.append((operands, operator))
    except Exception:
        kept_ops = []

    cmds: list[str] = []

    if prep.strategy == "roi_cutout":
        base_name = _alloc_name("/ImBase")
        xobjs[base_name] = pdf.make_indirect(mask_stream)
        cmds.append(f"q {pw:.4f} 0 0 {ph:.4f} {x0:.4f} {y0:.4f} cm {base_name} Do Q")

        for r_idx, rbox in enumerate(prep.roi_boxes):
            r_stream = pdf.make_indirect(pikepdf.Stream(pdf, b""))
            r_stream.write(rbox.encoded_bytes, filter=rbox.filter_name)
            rsd = r_stream.stream_dict
            rsd["/Type"] = pikepdf.Name("/XObject")
            rsd["/Subtype"] = pikepdf.Name("/Image")
            rsd["/Width"] = rbox.width
            rsd["/Height"] = rbox.height
            rsd["/BitsPerComponent"] = 8
            rsd["/ColorSpace"] = (
                pikepdf.Name("/DeviceGray") if rbox.mode == "L" else pikepdf.Name("/DeviceRGB")
            )
            r_name = _alloc_name(f"/ImRoi{r_idx}")
            xobjs[r_name] = r_stream
            u0, v0, u1, v1 = rbox.norm_bbox
            rx = x0 + u0 * pw
            ry = y0 + v0 * ph
            rw = max(1.0, (u1 - u0) * pw)
            rh = max(1.0, (v1 - v0) * ph)
            cmds.append(f"q {rw:.4f} 0 0 {rh:.4f} {rx:.4f} {ry:.4f} cm {r_name} Do Q")
    else:
        # 2-Layer or 3-Layer MRC
        # Configure 1-bit mask stream as `/ImageMask true` (ISO 32000-1: no /ColorSpace on ImageMask!)
        msd = mask_stream.stream_dict
        msd["/ImageMask"] = True
        if "/ColorSpace" in msd:
            del msd["/ColorSpace"]
        ind_mask = pdf.make_indirect(mask_stream)

        bg_stream = pdf.make_indirect(pikepdf.Stream(pdf, b""))
        bg_stream.write(prep.bg_bytes, filter=prep.bg_filter)
        bsd = bg_stream.stream_dict
        bsd["/Type"] = pikepdf.Name("/XObject")
        bsd["/Subtype"] = pikepdf.Name("/Image")
        bsd["/Width"] = prep.bg_width
        bsd["/Height"] = prep.bg_height
        bsd["/BitsPerComponent"] = 8
        bsd["/ColorSpace"] = (
            pikepdf.Name("/DeviceGray") if prep.bg_mode == "L" else pikepdf.Name("/DeviceRGB")
        )
        bg_name = _alloc_name("/ImMrcBg")
        xobjs[bg_name] = bg_stream
        cmds.append(f"q {pw:.4f} 0 0 {ph:.4f} {x0:.4f} {y0:.4f} cm {bg_name} Do Q")

        if prep.fg_bytes is not None:
            # 3-Layer Colored-Foreground MRC via Explicit Masking (/Mask -> 300 DPI ImageMask)
            fg_stream = pdf.make_indirect(pikepdf.Stream(pdf, b""))
            fg_stream.write(prep.fg_bytes, filter=prep.fg_filter)
            fsd = fg_stream.stream_dict
            fsd["/Type"] = pikepdf.Name("/XObject")
            fsd["/Subtype"] = pikepdf.Name("/Image")
            fsd["/Width"] = prep.fg_width
            fsd["/Height"] = prep.fg_height
            fsd["/BitsPerComponent"] = 8
            fsd["/ColorSpace"] = pikepdf.Name("/DeviceRGB")
            fsd["/Mask"] = ind_mask
            fg_name = _alloc_name("/ImMrcFg")
            xobjs[fg_name] = fg_stream
            cmds.append(f"q {pw:.4f} 0 0 {ph:.4f} {x0:.4f} {y0:.4f} cm {fg_name} Do Q")
        else:
            # 2-Layer Monochrome-Foreground MRC (0-byte foreground raster via PDF non-stroking rg fill!)
            mask_name = _alloc_name("/ImMrcMsk")
            xobjs[mask_name] = ind_mask
            mr, mg, mb = prep.mono_ink_rgb
            cmds.append(
                f"q {mr:.3f} {mg:.3f} {mb:.3f} rg {pw:.4f} 0 0 {ph:.4f} {x0:.4f} {y0:.4f} cm {mask_name} Do Q"
            )

    prefix_bytes = ("\n".join(cmds) + "\n").encode("ascii")
    kept_bytes = pikepdf.unparse_content_stream(kept_ops) if kept_ops else b""
    pike_page.obj["/Contents"] = pdf.make_stream(prefix_bytes + kept_bytes)

    for old_k in old_image_names:
        if old_k in xobjs:
            del xobjs[old_k]
