"""Vectorized NumPy binarization, background normalization, despeckling, and CCITT G4 encoding."""

from __future__ import annotations

import io
from collections import deque
from dataclasses import dataclass

import numpy as np
from PIL import Image

from pdf_compressor.core.models import BinarizeMethod


@dataclass
class BinarizeResult:
    """Result of 1-bit binarization."""

    binary: np.ndarray  # uint8 array with values 0 (black ink) and 255 (white paper)
    method_used: BinarizeMethod
    background_variance: float
    specks_removed: int = 0
    margin_pixels_cleaned: int = 0
    notches_smoothed: int = 0
    deskew_angle_deg: float = 0.0


def to_grayscale(rgb_or_gray: np.ndarray) -> np.ndarray:
    """Convert an RGB/RGBA/L uint8 array to float32 grayscale [0, 255]."""
    if rgb_or_gray.ndim == 2:
        return rgb_or_gray.astype(np.float32)
    rgb = rgb_or_gray[..., :3].astype(np.float32)
    return 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]


def _box_mean(img: np.ndarray, radius: int) -> np.ndarray:
    """Exact O(N) 2D box filter using padded integral images (summed-area table)."""
    h, w = img.shape
    r = max(1, min(radius, min(h, w) // 2))
    padded = np.pad(img.astype(np.float64), ((r, r), (r, r)), mode="edge")
    # Integral image with leading zero row and col
    sat = np.zeros((padded.shape[0] + 1, padded.shape[1] + 1), dtype=np.float64)
    np.cumsum(padded, axis=0, out=sat[1:, 1:])
    np.cumsum(sat[1:, 1:], axis=1, out=sat[1:, 1:])

    win = 2 * r + 1
    total = (
        sat[win : win + h, win : win + w]
        - sat[0:h, win : win + w]
        - sat[win : win + h, 0:w]
        + sat[0:h, 0:w]
    )
    return (total / float(win * win)).astype(np.float32)


def normalize_background_color(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Estimate smooth page-background tint and normalize RGB so aged/yellowed paper becomes white.

    Returns:
        (normalized_rgb_uint8, background_tint_rgb_float32)
    """
    arr = rgb[..., :3].astype(np.float32)
    h, w = arr.shape[:2]
    # Estimate dominant paper tint via coarse grid 85th percentile (robust against dark text)
    step = max(1, min(h, w) // 128)
    sample = arr[::step, ::step, :]
    lum = 0.299 * sample[..., 0] + 0.587 * sample[..., 1] + 0.114 * sample[..., 2]
    thresh = np.percentile(lum, 70)
    paper_pixels = sample[lum >= thresh]
    if paper_pixels.size == 0:
        bg_tint = np.array([255.0, 255.0, 255.0], dtype=np.float32)
    else:
        bg_tint = np.percentile(paper_pixels, 80, axis=0).astype(np.float32)

    bg_tint = np.clip(bg_tint, 80.0, 255.0)
    scale = 250.0 / bg_tint
    normalized = np.clip(arr * scale[None, None, :], 0.0, 255.0).astype(np.uint8)
    return normalized, bg_tint


def normalize_background_illumination(gray: np.ndarray) -> np.ndarray:
    """Flatten uneven lighting, aged yellowing, and book-gutter shadows on a grayscale scan.

    Uses a coarse local high-percentile background surface upsampled smoothly so ink strokes
    remain sharp while slow illumination gradients are divided out.
    """
    g = gray.astype(np.float32)
    h, w = g.shape
    if h < 16 or w < 16:
        return g

    # Compute local 85th-percentile background on a coarse tile grid (~24x24 tiles)
    grid_h = max(4, min(32, h // 48))
    grid_w = max(4, min(32, w // 48))
    ys = np.linspace(0, h, grid_h + 1, dtype=np.int32)
    xs = np.linspace(0, w, grid_w + 1, dtype=np.int32)

    bg_grid = np.empty((grid_h, grid_w), dtype=np.float32)
    for iy in range(grid_h):
        y0, y1 = int(ys[iy]), int(ys[iy + 1])
        for ix in range(grid_w):
            x0, x1 = int(xs[ix]), int(xs[ix + 1])
            patch = g[y0:y1, x0:x1]
            if patch.size:
                bg_grid[iy, ix] = float(np.percentile(patch, 85))
            else:
                bg_grid[iy, ix] = 255.0

    # Smooth the coarse grid slightly with a 3x3 box pass to suppress large dark-block dips
    bg_grid = _box_mean(bg_grid, radius=1)
    bg_grid = np.clip(bg_grid, 60.0, 255.0)

    # Upsample background field smoothly via Pillow bilinear resize
    bg_img = Image.fromarray(bg_grid, mode="F").resize((w, h), resample=Image.Resampling.BILINEAR)
    bg_full = np.asarray(bg_img, dtype=np.float32)
    bg_full = np.clip(bg_full, 60.0, 255.0)

    # Normalize against local background (paper -> ~250, ink preserves relative contrast)
    norm = (g / bg_full) * 250.0
    return np.clip(norm, 0.0, 255.0).astype(np.float32)


def estimate_background_nonuniformity(gray: np.ndarray) -> float:
    """Measure illumination unevenness across the page (std of local tile 85th-percentile luminance).

    Clean flatbed scans have nonuniformity < ~10; shadowed book/phone scans are typically > 14.
    """
    g = gray.astype(np.float32)
    h, w = g.shape
    if h < 32 or w < 32:
        return 0.0

    grid = 8
    ys = np.linspace(0, h, grid + 1, dtype=np.int32)
    xs = np.linspace(0, w, grid + 1, dtype=np.int32)
    vals: list[float] = []
    for iy in range(grid):
        for ix in range(grid):
            patch = g[ys[iy] : ys[iy + 1], xs[ix] : xs[ix + 1]]
            if patch.size:
                vals.append(float(np.percentile(patch, 85)))
    if len(vals) < 4:
        return 0.0
    arr = np.array(vals, dtype=np.float32)
    # Combine std and robust spread (90th - 10th percentile)
    spread = float(np.percentile(arr, 90) - np.percentile(arr, 10))
    std = float(np.std(arr))
    return max(std, spread * 0.45)


def otsu_threshold(gray: np.ndarray) -> float:
    """Compute global Otsu threshold in [0, 255] via vectorized 256-bin histogram."""
    g_u8 = np.clip(gray, 0, 255).astype(np.uint8)
    hist = np.bincount(g_u8.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total <= 0:
        return 128.0

    prob = hist / total
    bins = np.arange(256, dtype=np.float64)
    omega = np.cumsum(prob)
    mu = np.cumsum(prob * bins)
    mu_total = mu[-1]

    denom = omega * (1.0 - omega)
    valid = denom > 1e-12
    sigma_b2 = np.zeros(256, dtype=np.float64)
    sigma_b2[valid] = ((mu_total * omega[valid] - mu[valid]) ** 2) / denom[valid]
    max_val = float(np.max(sigma_b2))
    if max_val <= 0.0:
        return 128.0
    # Use the midpoint of all bins attaining the maximum variance so clean bimodal scans
    # with an empty valley between ink and paper place the threshold squarely in the valley.
    best_bins = np.flatnonzero(sigma_b2 >= max_val * (1.0 - 1e-9))
    return float(0.5 * (best_bins[0] + best_bins[-1])) + 0.5


def sauvola_threshold(
    gray: np.ndarray,
    window_radius: int | None = None,
    k: float = 0.28,
    r_dynamic: float = 128.0,
) -> np.ndarray:
    """Vectorized integral-image Sauvola local adaptive threshold map.

    T(x, y) = mean(x, y) * (1 + k * (std(x, y) / R - 1))
    """
    h, w = gray.shape
    if window_radius is None:
        # Adaptive window (~1.5% of shortest side, clamped to [11, 31] px)
        window_radius = max(11, min(31, int(min(h, w) * 0.015)))

    g = gray.astype(np.float64)
    mean = _box_mean(g, window_radius).astype(np.float64)
    mean_sq = _box_mean(g * g, window_radius).astype(np.float64)
    var = np.maximum(mean_sq - mean * mean, 0.0)
    std = np.sqrt(var)

    thresh = mean * (1.0 + k * ((std / r_dynamic) - 1.0))
    return thresh.astype(np.float32)


def despeckle_binary(binary: np.ndarray, max_speck_pixels: int = 3) -> tuple[np.ndarray, int]:
    """Remove isolated 1-3 px scanner dust specks while keeping text strokes & punctuation intact.

    Args:
        binary: uint8 image with 0 = black ink, 255 = white paper.
        max_speck_pixels: Connected foreground components with <= this pixel count AND isolated
            from nearby strokes are removed.

    Returns:
        (cleaned_binary, specks_removed_count)
    """
    ink = binary == 0
    h, w = ink.shape
    if h < 5 or w < 5 or not np.any(ink):
        return binary.copy(), 0

    out = binary.copy()
    removed = 0

    # Fast vectorized pass 1: remove strictly isolated 1-pixel specks (0 black 8-neighbors)
    padded = np.pad(ink.astype(np.uint8), ((1, 1), (1, 1)), mode="constant", constant_values=0)
    neighbors = (
        padded[0:h, 0:w]
        + padded[0:h, 1 : w + 1]
        + padded[0:h, 2 : w + 2]
        + padded[1 : h + 1, 0:w]
        + padded[1 : h + 1, 2 : w + 2]
        + padded[2 : h + 2, 0:w]
        + padded[2 : h + 2, 1 : w + 1]
        + padded[2 : h + 2, 2 : w + 2]
    )
    isolated_1px = ink & (neighbors == 0)
    cnt1 = int(np.count_nonzero(isolated_1px))
    if cnt1 > 0:
        out[isolated_1px] = 255
        ink = out == 0
        removed += cnt1

    if max_speck_pixels <= 1 or not np.any(ink):
        return out, removed

    # Fast candidate filter for tiny 2-3 px specks: only inspect ink pixels with <= 2 neighbors
    padded = np.pad(ink.astype(np.uint8), ((1, 1), (1, 1)), mode="constant", constant_values=0)
    neighbors = (
        padded[0:h, 0:w]
        + padded[0:h, 1 : w + 1]
        + padded[0:h, 2 : w + 2]
        + padded[1 : h + 1, 0:w]
        + padded[1 : h + 1, 2 : w + 2]
        + padded[2 : h + 2, 0:w]
        + padded[2 : h + 2, 1 : w + 1]
        + padded[2 : h + 2, 2 : w + 2]
    )
    candidates = np.argwhere(ink & (neighbors <= 2))
    if candidates.size == 0:
        return out, removed

    visited = np.zeros((h, w), dtype=np.bool_)
    # Cap work on extremely noisy dithered images to keep despeckle fast (<50 ms)
    max_checks = 40000
    for idx in range(min(len(candidates), max_checks)):
        sy, sx = int(candidates[idx, 0]), int(candidates[idx, 1])
        if visited[sy, sx] or not ink[sy, sx]:
            continue
        # BFS up to max_speck_pixels + 1 pixels
        comp: list[tuple[int, int]] = []
        queue: deque[tuple[int, int]] = deque([(sy, sx)])
        visited[sy, sx] = True
        too_big = False
        while queue:
            cy, cx = queue.popleft()
            comp.append((cy, cx))
            if len(comp) > max_speck_pixels:
                too_big = True
                break
            y0, y1 = max(0, cy - 1), min(h, cy + 2)
            x0, x1 = max(0, cx - 1), min(w, cx + 2)
            for ny in range(y0, y1):
                for nx in range(x0, x1):
                    if ink[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        queue.append((ny, nx))
        if not too_big and len(comp) <= max_speck_pixels:
            # Verify the speck is not immediately adjacent (within 2px) to a larger stroke
            ys = [p[0] for p in comp]
            xs = [p[1] for p in comp]
            by0, by1 = max(0, min(ys) - 2), min(h, max(ys) + 3)
            bx0, bx1 = max(0, min(xs) - 2), min(w, max(xs) + 3)
            local_ink = int(np.count_nonzero(ink[by0:by1, bx0:bx1]))
            if local_ink == len(comp):
                for cy, cx in comp:
                    out[cy, cx] = 255
                    ink[cy, cx] = False
                removed += 1

    return out, removed


def clean_scan_margins(arr: np.ndarray) -> tuple[np.ndarray, int]:
    """Remove dark scanner border bars and isolated outer-margin punch holes before thresholding.

    Operates strictly within the outer 2.5% edge bands (for solid scanner lid bars) and outer 4.5%
    left/right margin gutters (for punch holes separated from body text by a clean white gap).
    """
    h, w = arr.shape[:2]
    if h < 80 or w < 80:
        return arr, 0

    gray = to_grayscale(arr)
    paper_val = float(np.percentile(gray, 85))
    if paper_val < 150.0:
        return arr, 0

    out = arr.copy()
    fill_val: Any = (
        np.percentile(arr.reshape(-1, arr.shape[2]), 85, axis=0).astype(arr.dtype)
        if arr.ndim == 3
        else np.uint8(min(255, int(round(paper_val))))
    )
    cleaned = 0

    # 1. Outer 2.2% solid dark scanner border lines (top, bottom, left, right)
    bh = max(2, int(round(h * 0.022)))
    bw = max(2, int(round(w * 0.022)))
    dark = gray < (paper_val * 0.52)

    # Top rows
    for y in range(bh):
        if float(np.mean(dark[y, :])) >= 0.52:
            cleaned += int(np.count_nonzero(dark[y, :]))
            out[y, :] = fill_val
        else:
            break
    # Bottom rows
    for y in range(h - 1, h - 1 - bh, -1):
        if float(np.mean(dark[y, :])) >= 0.52:
            cleaned += int(np.count_nonzero(dark[y, :]))
            out[y, :] = fill_val
        else:
            break
    # Left cols
    for x in range(bw):
        if float(np.mean(dark[:, x])) >= 0.52:
            cleaned += int(np.count_nonzero(dark[:, x]))
            out[:, x] = fill_val
        else:
            break
    # Right cols
    for x in range(w - 1, w - 1 - bw, -1):
        if float(np.mean(dark[:, x])) >= 0.52:
            cleaned += int(np.count_nonzero(dark[:, x]))
            out[:, x] = fill_val
        else:
            break

    # 2. Outer left/right binder punch holes: dark blob inside outer 4.5% strip followed by a clean
    #    vertical white gutter strip [4.5%..6.5%] (so flush-to-edge body text is never touched)
    pw = max(4, int(round(w * 0.045)))
    gw = max(3, int(round(w * 0.02)))
    if pw + gw < w // 4:
        gray2 = to_grayscale(out)
        dark2 = gray2 < (paper_val * 0.50)
        # Check left gutter separation
        if float(np.mean(dark2[:, pw : pw + gw])) < 0.015:
            left_dark = int(np.count_nonzero(dark2[:, :pw]))
            # Punch holes cover a small fraction (<25%) of the margin strip, unlike full sidebars
            if 0 < left_dark < int(h * pw * 0.25):
                out[:, :pw][dark2[:, :pw]] = fill_val
                cleaned += left_dark
        # Check right gutter separation
        if float(np.mean(dark2[:, w - pw - gw : w - pw])) < 0.015:
            right_dark = int(np.count_nonzero(dark2[:, w - pw :]))
            if 0 < right_dark < int(h * pw * 0.25):
                out[:, w - pw :][dark2[:, w - pw :]] = fill_val
                cleaned += right_dark

    return out, cleaned


def smooth_binary_strokes(binary: np.ndarray) -> tuple[np.ndarray, int]:
    """Topology-preserving kFill 1-pixel staircase spur & pinhole smoother.

    Strips single-pixel orthogonal protrusions along otherwise flat horizontal/vertical stroke edges
    and fills isolated 1-pixel white pinholes inside solid black stems. Never thins 1-px lines,
    never breaks connectivity, and never deletes punctuation periods/dots.
    """
    h, w = binary.shape[:2]
    if h < 5 or w < 5:
        return binary, 0

    out = binary.copy()
    ink = (out == 0).astype(np.uint8)
    p = np.pad(ink, ((1, 1), (1, 1)), mode="constant", constant_values=0)

    nw, n, ne = p[0:h, 0:w], p[0:h, 1 : w + 1], p[0:h, 2 : w + 2]
    w_n, c, e_n = p[1 : h + 1, 0:w], p[1 : h + 1, 1 : w + 1], p[1 : h + 1, 2 : w + 2]
    sw, s, se = p[2 : h + 2, 0:w], p[2 : h + 2, 1 : w + 1], p[2 : h + 2, 2 : w + 2]

    # 1. Fill isolated 1-px white pinholes completely surrounded by 8 black ink pixels
    pinhole = (c == 0) & ((nw + n + ne + w_n + e_n + sw + s + se) == 8)

    # 2. Remove 1-px orthogonal spurs protruding from a flat >=2-px stroke edge
    spur_top = (c == 1) & ((nw + n + ne + w_n + e_n) == 0) & (s == 1) & ((sw + se) >= 1)
    spur_bot = (c == 1) & ((sw + s + se + w_n + e_n) == 0) & (n == 1) & ((nw + ne) >= 1)
    spur_left = (c == 1) & ((nw + w_n + sw + n + s) == 0) & (e_n == 1) & ((ne + se) >= 1)
    spur_right = (c == 1) & ((ne + e_n + se + n + s) == 0) & (w_n == 1) & ((nw + sw) >= 1)

    spurs = spur_top | spur_bot | spur_left | spur_right
    changed = int(np.count_nonzero(pinhole)) + int(np.count_nonzero(spurs))
    if changed > 0:
        out[pinhole] = 0
        out[spurs] = 255
    return out, changed


def estimate_and_deskew(
    image: Image.Image,
    max_angle: float = 5.0,
) -> tuple[Image.Image, float]:
    """Estimate text-line skew via horizontal projection variance and rotate if confident."""
    w, h = image.size
    if w < 120 or h < 120:
        return image, 0.0

    # Downsample to ~550 px tall for fast (<25 ms) coarse-to-fine angle sweep
    scale = min(1.0, 550.0 / max(w, h))
    sw, sh = max(64, int(round(w * scale))), max(64, int(round(h * scale)))
    small_gray = image.convert("L").resize((sw, sh), resample=Image.Resampling.BILINEAR)
    g_arr = np.asarray(small_gray, dtype=np.float32)
    thresh = min(180.0, float(np.percentile(g_arr, 25)) + 25.0)
    ink_small = Image.fromarray(np.where(g_arr < thresh, 255, 0).astype(np.uint8), mode="L")

    def _score_angle(ang: float) -> float:
        rot = ink_small.rotate(ang, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=0)
        r_arr = np.asarray(rot, dtype=np.float32)
        # Focus on interior 80% to ignore border rotation triangles
        cy0, cy1 = int(sh * 0.1), int(sh * 0.9)
        cx0, cx1 = int(sw * 0.1), int(sw * 0.9)
        row_sums = np.sum(r_arr[cy0:cy1, cx0:cx1], axis=1)
        return float(np.var(row_sums))

    zero_score = _score_angle(0.0)
    if zero_score <= 1e-3:
        return image, 0.0

    coarse_angles = np.arange(-max_angle, max_angle + 0.01, 0.5)
    best_ang = 0.0
    best_score = zero_score
    for ang in coarse_angles:
        if abs(ang) < 1e-6:
            continue
        sc = _score_angle(float(ang))
        if sc > best_score:
            best_score = sc
            best_ang = float(ang)

    for ang in np.arange(best_ang - 0.4, best_ang + 0.41, 0.1):
        sc = _score_angle(float(ang))
        if sc > best_score:
            best_score = sc
            best_ang = float(ang)

    # Require meaningful skew (>= 0.35 deg) and clear projection sharpness gain (>= 16%)
    if abs(best_ang) < 0.35 or best_score < zero_score * 1.16:
        return image, 0.0

    if image.mode == "RGB":
        arr = np.asarray(image)
        fill_tuple = tuple(int(v) for v in np.percentile(arr.reshape(-1, 3), 85, axis=0))
        rotated = image.rotate(best_ang, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=fill_tuple)
    else:
        gray_img = image.convert("L")
        fill_g = int(np.percentile(np.asarray(gray_img), 85))
        rotated = gray_img.rotate(best_ang, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=fill_g)
    return rotated, round(best_ang, 2)


def binarize_image(
    image: Image.Image | np.ndarray,
    method: BinarizeMethod = BinarizeMethod.AUTO,
    fixed_threshold: int = 160,
    darkness_bias: float = 0.0,
    background_normalize: bool = True,
    auto_despeckle: bool = True,
    *,
    clean_margins: bool = False,
    stroke_smooth: bool = False,
    auto_deskew: bool = False,
) -> BinarizeResult:
    """Run the complete pre-binarization cleanup, adaptive/global thresholding, and despeckle pipeline.

    Args:
        image: Input Pillow Image or NumPy uint8 array (RGB or grayscale).
        method: AUTO (picks Sauvola on uneven illumination, Otsu on clean scans), SAUVOLA, OTSU, or FIXED.
        fixed_threshold: Threshold [0..255] used when method is FIXED.
        darkness_bias: [-1.0..+1.0]. Negative suppresses bleed-through/makes lighter; positive strengthens faint ink.
        background_normalize: Whether to remove aged paper cast & uneven lighting before thresholding.
        auto_despeckle: Whether to strip isolated 1-3 px scanner dust specks after binarization.
        clean_margins: Whether to remove thin dark scanner edge borders and outer punch holes.
        stroke_smooth: Whether to apply kFill 1-px staircase spur/pinhole smoothing.
        auto_deskew: Whether to estimate and correct page skew prior to thresholding.
    """
    deskew_deg = 0.0
    if auto_deskew:
        pil_in = image if isinstance(image, Image.Image) else Image.fromarray(image)
        pil_in, deskew_deg = estimate_and_deskew(pil_in)
        arr = np.asarray(pil_in)
    else:
        arr = np.asarray(image)

    margin_cleaned = 0
    if clean_margins:
        arr, margin_cleaned = clean_scan_margins(arr)

    if arr.ndim == 3 and background_normalize:
        arr, _ = normalize_background_color(arr)
    gray_raw = to_grayscale(arr)
    bg_var = estimate_background_nonuniformity(gray_raw)

    if method == BinarizeMethod.AUTO:
        chosen = BinarizeMethod.SAUVOLA if bg_var >= 11.0 else BinarizeMethod.OTSU
    else:
        chosen = method

    # Apply smooth background illumination flattening when requested
    if background_normalize:
        gray = normalize_background_illumination(gray_raw)
    else:
        gray = gray_raw

    bias = float(np.clip(darkness_bias, -1.0, 1.0))

    if chosen == BinarizeMethod.SAUVOLA:
        # Higher k lowers threshold (lighter / less bleed-through); lower k raises threshold (darker ink)
        k = float(np.clip(0.28 - bias * 0.16, 0.08, 0.55))
        t_map = sauvola_threshold(gray, k=k)
        # Also apply a gentle additive shift so darkness_bias works smoothly even on clean areas
        t_map = np.clip(t_map + bias * 18.0, 10.0, 245.0)
        ink_mask = gray < t_map
    elif chosen == BinarizeMethod.OTSU:
        t = otsu_threshold(gray)
        # Guard against nearly blank pages where Otsu sits on paper noise
        p5, p95 = float(np.percentile(gray, 5)), float(np.percentile(gray, 95))
        if p95 - p5 < 25.0:
            t = min(t, p5 - 10.0) if p95 > 180.0 else 128.0
        t = float(np.clip(t + bias * 35.0, 5.0, 250.0))
        ink_mask = gray < t
    else:
        t = float(np.clip(float(fixed_threshold) + bias * 35.0, 1.0, 254.0))
        ink_mask = gray < t

    binary = np.where(ink_mask, 0, 255).astype(np.uint8)
    specks = 0
    if auto_despeckle:
        binary, specks = despeckle_binary(binary, max_speck_pixels=3)
    notches = 0
    if stroke_smooth:
        binary, notches = smooth_binary_strokes(binary)

    return BinarizeResult(
        binary=binary,
        method_used=chosen,
        background_variance=bg_var,
        specks_removed=specks,
        margin_pixels_cleaned=margin_cleaned,
        notches_smoothed=notches,
        deskew_angle_deg=deskew_deg,
    )


def encode_ccitt_g4_stream(binary: np.ndarray) -> tuple[bytes, bool]:
    """Encode a 1-bit binary array (0=black, 255=white) into raw CCITT Group 4 PDF stream bytes.

    Returns:
        (raw_g4_bytes, black_is_1) suitable for PDF `/CCITTFaxDecode` with `/K -1`.
    """
    h, w = binary.shape[:2]
    img_1bit = Image.fromarray(binary, mode="L").convert("1", dither=Image.Dither.NONE)
    buf = io.BytesIO()
    # Force single strip by setting RowsPerStrip (TIFF tag 278) == image height
    img_1bit.save(buf, format="TIFF", compression="group4", tiffinfo={278: h})
    raw_tiff = buf.getvalue()
    buf.seek(0)
    with Image.open(buf) as tiff:
        tiff.load()
        offsets = tiff.tag_v2.get(273)
        counts = tiff.tag_v2.get(279)
        photometric = int(tiff.tag_v2.get(262, 1))
        if isinstance(offsets, int):
            offsets = (offsets,)
        if isinstance(counts, int):
            counts = (counts,)
        if not offsets or not counts or len(offsets) != 1:
            raise RuntimeError("Unexpected multi-strip TIFF output from CCITT Group 4 encoder.")
        off = int(offsets[0])
        cnt = int(counts[0])
        g4_bytes = raw_tiff[off : off + cnt]

    # Empirically verified with PyMuPDF & PDF spec:
    # TIFF PhotometricInterpretation 1 (BlackIsZero) maps to PDF /BlackIs1 true;
    # PhotometricInterpretation 0 (WhiteIsZero) maps to PDF /BlackIs1 false.
    black_is_1 = photometric == 1
    return g4_bytes, black_is_1
