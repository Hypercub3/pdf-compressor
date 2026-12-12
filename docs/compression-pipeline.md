# Compression Pipeline & Presets

This document details the six built-in presets and the algorithms behind PDF Compressor's hybrid engines.

> **New to PDF compression concepts?** Start with [Understanding PDF Compression](pdf-compression-guide.md) for a guide to PDF structure, scanned vs. born-digital documents, vector text, engine trade-offs, image codecs, and choosing the best strategy by content type.

---

## 1. Built-In Presets Comparison

All presets are defined in `src/pdf_compressor/core/models.py:build_builtin_presets()`.

| Preset ID | Display Name | Engine | Image Downsampling (Color / Gray / Mono DPI) | Image Codec & Quality | Color Conversion | 1-Bit / MRC Pipeline | Key Structure & Cleanup Defaults |
|---|---|---|---|---|---|---|---|
| `lossless` | **Lossless Optimize** | `python` | Disabled | `flate` (Q100) + lossless JPEG EXIF/APPn strip + opaque `/SMask` drop | `original` | Off | Object streams, Zopfli/L9 Flate, XObject & ICC dedup, `/PieceInfo` & thumbnails stripped, linearized. Zero visual loss. |
| `print` | **Print / Prepress** | `auto` | `300/450` · `300/450` · `600/900` (Bicubic) | `jpeg` (Q90) | `original` | Off | Font subsetting, object streams, dedup; preserves `/PieceInfo`, metadata, thumbnails, non-linearized. |
| `ebook` | **Ebook / Balanced** | `auto` | `150/225` · `150/225` · `300/450` (Bicubic) | `jpeg` (Q75) | `srgb` | Off | Font subsetting, object streams, dedup, `/PieceInfo` & thumbnails stripped, linearized. |
| `web` | **Web / Screen** | `auto` | `100/150` · `100/150` · `200/300` (Bicubic) | `jpeg` (Q65) | `srgb` | Off | Same as `ebook`, plus strips metadata & `/OutputIntents`. |
| `max-standard` | **Maximum Compression (Standard)** | `auto` | `85/110` · `85/110` · `150/200` (Average) | `jpeg` (Q50) | `srgb` | Off | Font subsetting, vector coordinate compaction (`0.01 pt`), strips metadata, annotations, `/StructTreeRoot`, hidden OCG layers, `/OutputIntents`; non-linearized. |
| `acrobat-max` | **Acrobat-Style Maximum Compression** | `acrobat_max` | Vector XObjects: `150/180` · `150/180` · `300/350` (Bicubic) | Vector XObjects: `auto` shootout (Q70). Photos/MRC: `jpx` @ `150 DPI` / Q70 | `original` | **Auto** (`300 DPI` text, Auto Sauvola/Otsu, Safe Symbol JBIG2 `t=0.92` chunk `75` / Auto CCITT G4, Auto Hybrid MRC `120 DPI` bg) | Native PyMuPDF font subsetting, vector compaction, object streams, dedup, `/PieceInfo`, thumbnails, `/OutputIntents` stripped; preserves metadata, bookmarks, links, and OCR text. |

---

## 2. Engine Resolution (`EngineKind`)

`core/worker.py:compress_pdf` resolves the active engine as follows:

- `target_size.enabled == True` → Routes to **Target File-Size Controller** (`core/target_size.py`), which runs a lossless Pass 1 and then binary-searches with the selected underlying engine.
- `EngineKind.ACROBAT_MAX` → Runs `compress_acrobat_max` (`core/engine_acrobat_max.py`).
- `EngineKind.GHOSTSCRIPT` → Runs `compress_ghostscript` (`core/engine_gs.py`) followed by a `pikepdf` post-cleanup/object-stream/linearization pass. Automatically falls back to `compress_python` if Ghostscript is missing, fails, or if `JPX`, `INDEXED_FLATE`, or `MONOCHROME` conversion is requested.
- `EngineKind.PYTHON` → Runs `compress_python` (`core/engine_py.py`).
- `EngineKind.AUTO` → Uses **Python** for lossless (`!enable_downsample` + `FLATE`), `JPX`, or `INDEXED_FLATE`; uses **Ghostscript** when available for lossy JPEG + font subsetting, otherwise **Python**.

---

## 3. Intelligent Page Classification (`core/analyzer.py`)

In **Acrobat-Style Maximum Compression**, every page is inspected and assigned a `PageKind` before compression:

1. **Born-Digital Vector Detection (`BORN_DIGITAL`)**:
   - Inspects image bounding-box coverage, drawing primitives, and visible vs. invisible (`3 Tr`) text streams.
   - Pages with no images, visible vector text and `< 65%` image coverage, or `> 5` vector drawings and `< 50%` image coverage are classified as `BORN_DIGITAL` and **never rasterized** (unless `force_rasterize=True`).
   - Instead, embedded raster XObjects on born-digital pages are individually optimized in-place via `recompress_image_xobject`.
2. **Scanned Page Pixel Analysis (90 DPI lightweight render)**:
   - First runs **aged-paper tint normalization** (`normalize_background_color`) so yellowed book paper does not trigger false color detection.
   - Measures:
     - `color_ratio`: True chromatic pixel fraction (`chroma > 34`, `sat > 0.22`, `cmax > 45`).
     - `halftone_score`: Smooth mid-tone and high-frequency halftone tile density.
     - `paper_ratio`, `text_tile_ratio`, and `visual_tile_ratio` on tiled luminance/chroma grids.
     - `is_sparse_line_art`: Low ink density (`< 1.8%`) or low average horizontal ink transition counts (diagrams/schematics).
   - Thresholds scale with the user's **Halftone & Photo Protection** slider `hp ∈ [0.0, 1.0]`:
     - `photo_threshold = 0.28 - 0.22 * hp` (`0.16` at default `0.55`).
     - `color_threshold = 0.045 - 0.025 * hp` (`0.031` at default `0.55`).
   - Routing decision:
     - **`MIXED_SCAN`** → Has color/photo content **and** `paper_ratio >= 0.36`, `text_tile_ratio >= 0.14`, `visual_tile_ratio <= 0.72` → **Hybrid MRC / ROI Cutout**.
     - **`COLOR_PHOTO`** → `color_ratio >= color_threshold` → Full-page color `JPX`/`JPEG` at `photo_dpi`.
     - **`GRAYSCALE_PHOTO`** → `halftone_score >= photo_threshold` → Full-page grayscale `JPX`/`JPEG` at `photo_dpi`.
     - **`SCANNED_TEXT`** → Otherwise → 300 DPI 1-bit `JBIG2` or `CCITT Group 4`.

Per-page manual overrides (`PageOverride`) always take precedence over automatic classification.

---

## 4. Hybrid 2/3-Layer MRC & ROI Photo Cutouts (`core/mrc.py`)

Compound scanned pages (`MIXED_SCAN`, or overridden via `FORCE_MRC`) combine crisp text/stamps with continuous-tone photos or colored fills. `decompose_mixed_page` supports three native PDF 1.4+ compositions:

1. **2-Layer Monochrome-Foreground MRC (`mrc_2layer`)**:
   - **Background layer** (`mrc_bg_dpi`, default `120 DPI`, `JPX` or progressive `JPEG`): Dilates the 1-bit text mask by 2 px and smoothly inpaints masked text holes from surrounding paper/background pixels (`_inpaint_masked_rgb`), eliminating JPEG/JPX ringing around sharp glyphs. Auto-demotes to grayscale (`DeviceGray`) when chroma is negligible.
   - **Mask layer** (`text_dpi`, default `300 DPI`, 1-bit `/ImageMask true`): Encoded alongside pure text pages so it **shares the same multi-page `JBIG2Globals` symbol dictionary** (or encodes with CCITT Group 4).
   - **Zero-byte foreground**: When all masked ink is neutral dark, the foreground color is painted via a single PDF `r g b rg` non-stroking color operator instead of storing a third raster stream.
2. **3-Layer Colored-Foreground MRC (`mrc_3layer`)**:
   - Activated automatically when masked ink contains chromatic pixels (e.g., red stamps, blue signatures, highlighted headings).
   - Adds a smooth ink-inpainted **Foreground layer** (`mrc_fg_dpi`, default `100 DPI`) explicitly masked (`/Mask`) by the 300 DPI 1-bit `/ImageMask`.
3. **ROI Photo Cutout (`roi_cutout`)**:
   - Evaluated automatically in `MixedPageMode.AUTO` (or forced via `ROI_CUTOUT`) when continuous-tone regions cluster into `1..3` compact rectangular bounding boxes covering `< 52%` of page area and all text outside those boxes is neutral dark.
   - Places a 300 DPI white-masked 1-bit base layer underneath `1..3` tight-cropped `photo_dpi` (`150 DPI`) photo XObjects. In `AUTO` mode, chosen automatically whenever its photo bytes beat MRC raster bytes by `> 8%`.

In all cases, existing invisible OCR (`BT ... ET`) operators are preserved verbatim on top of the composited image layers.

---

## 5. 1-Bit Binarization & Scan Hygiene (`core/binarize.py`)

Text scans pass through a vectorized NumPy pipeline (with a **Direct 1-Bit Fast Path** when `direct_1bit_repack=True`, `auto_deskew=False`, and the source XObject is already 1-bit at `<= text_dpi * 1.08`):

1. **OCR-Safe Auto-Deskew** (`estimate_and_deskew`, optional): Coarse-to-fine (`0.5°` → `0.1°`) horizontal projection-profile variance sweep across `±5°`; rotates only when `|angle| >= 0.35°` and projection sharpness improves by `>= 16%`. Automatically skipped on pages with invisible OCR text so text selection boxes remain aligned.
2. **Margin & Punch-Hole Cleanup** (`clean_scan_margins`): Removes solid dark scanner lid bars within the outer `2.2%` page edges and binder punch holes inside the outer `4.5%` left/right margins when separated from body text by a clean white gutter strip (`4.5%–6.5%`).
3. **Background Normalization & De-Yellowing** (`normalize_background_color`, `normalize_background_illumination`): Divides out global yellowed paper cast and coarse-grid (`85th` percentile) uneven illumination/gutter shadows.
4. **Adaptive / Global Thresholding**:
   - `AUTO`: Measures illumination nonuniformity (`estimate_background_nonuniformity`); selects **Sauvola** when nonuniformity `>= 11.0`, otherwise **Otsu**.
   - `SAUVOLA`: Integral-image (`O(N)`) local adaptive threshold $T(x, y) = \mu \cdot (1 + k \cdot (\sigma / R - 1))$, modulated by `darkness_bias`.
   - `OTSU`: Vectorized 256-bin between-class variance midpoint with blank-page noise guard.
   - `FIXED`: Direct luminance threshold (`fixed_threshold`, default `160`) adjusted by `darkness_bias`.
5. **Auto-Despeckle** (`despeckle_binary`): Vectorized removal of isolated 1 px specks followed by bounded BFS removal of isolated 2–3 px scanner dust components separated by at least 2 px from larger strokes.
6. **Topology-Preserving Stroke Smoothing** (`smooth_binary_strokes`): kFill-style filter that fills 1 px white pinholes surrounded by 8 ink neighbors and strips 1 px orthogonal staircase spurs along flat edges without thinning 1 px lines or deleting punctuation dots.

---

## 6. 1-Bit Codec Routing: JBIG2 vs. CCITT Group 4

In `engine_acrobat_max.py`, all prepared 1-bit text pages and MRC 1-bit masks are partitioned into `jbig2_bucket` and `ccitt_bucket`:

- **Forced to CCITT Group 4 (`/CCITTFaxDecode`, `/K -1`)** when:
  - Page override is `FORCE_1BIT_CCITT`, or global `mono_codec == CCITT`.
  - Target PDF version `< 1.4` (JBIG2 requires PDF 1.4+).
  - `jbig2enc` is not installed.
  - `mono_codec == AUTO` and the page is sparse line art (`is_sparse_line_art`) or only a single 1-bit page exists in the document (where CCITT G4 avoids JBIG2 dictionary overhead).
- **JBIG2 Encoding Modes** (`encode_jbig2_chunk`, chunked by `jbig2_chunk_size`, default `75` pages):
  - `LOSSLESS`: Generic region coding, or symbol mode + lossless refinement (`-s -r`) on multi-page chunks when `jbig2enc` reports `-r` support. In `AUTO + LOSSLESS`, runs a byte-size shootout against CCITT Group 4 and keeps whichever is smaller.
  - `SAFE_SYMBOL`: Symbol mode (`-s -t <threshold>`, `0.90`–`0.98`, default `0.92`) with shared `JBIG2Globals` dictionary to maximize compression while guarding against character substitution.
  - `LOSSY_GLOBALS`: Aggressive symbol dictionary sharing (`-s -t 0.85`).
- If `jbig2enc` fails on a chunk for any reason, that chunk gracefully falls back to lossless CCITT Group 4 and records a warning.

---

## 7. Content-Aware Image XObject Pipeline (`core/image_codecs.py`, `core/engine_py.py`)

For standard Python compression and for embedded raster graphics on born-digital vector pages:

- **Off-Page Pixel Cropping** (`crop_offpage_xobjects`): Trims unshared, unrotated axis-aligned images when `> 30%` of the image falls outside the page `CropBox`/`MediaBox` (`+2%` bleed), snapping to integer pixel coordinates and rewriting the exact `cm` placement matrix with zero sub-point drift.
- **`/SMask` Optimization** (`optimize_smask_xobject`): Deletes redundant 100%-opaque `/SMask` streams, encodes binary `{0, 255}` masks with 1-bit CCITT Group 4, and downsamples/recompresses continuous-tone soft masks with PNG `/Predictor 15` Flate.
- **Lossless JPEG Stripping** (`strip_jpeg_bloat_lossless`): In lossless mode, strips `COM`, `APP1` (EXIF/XMP), `APP3`–`APP13`, and `APP15` segments while strictly preserving `APP0` (JFIF), `APP2` (ICC), `APP14` (Adobe CMYK), and entropy-coded scan bytes (`SOS` onward), optionally followed by MozJPEG lossless Huffman optimization.
- **ICC-Accurate CMYK → sRGB** (`convert_cmyk_to_srgb_accurate`): Converts CMYK images using their embedded `/ICCBased` profile via `PIL.ImageCms`, or a calibrated nonlinear colorimetric fallback.
- **Near-Grayscale Demotion** (`profile_image_content`): Optional setting (`auto_grayscale_neutral`, off by default in all profiles) that converts neutral RGB images (`99th`-percentile chroma `< 6.0`) to 1-channel `DeviceGray`.
- **Multi-Codec Byte Shootout (`ImageCodec.AUTO`)**:
  - Evaluates progressive/Huffman-optimized JPEG (`4:4:4` chroma for Q >= 90 or sharp UI/diagrams; `4:2:0` for continuous-tone photos; baseline fallback for tiny `< 12 KB` images).
  - For UI screenshots, charts, and palette graphics (`unique_colors <= 256` or `<= 1400` with `>= 72%` flat adjacent pixels), also builds a `/Indexed` PNG `/Predictor 15` Flate candidate (optionally Zopfli-tightened) and writes whichever is smaller—never replacing an XObject unless the new stream is strictly smaller than the original.
- **Perceptual SSIM Floor** (`compute_fast_ssim`): Optional 8×8 block luminance SSIM check (downsampled to `<= 384 px` for `< 3 ms` evaluation) that raises quality in `+8` steps up to `95` if quality drops below the configured threshold.

---

## 8. Font Subsetting, Zero-Byte OCR Fonts & Structural Compaction

- **Native PyMuPDF Font Subsetting** (`core/fonts.py:subset_fonts_prepass`): Runs `fitz.Document.subset_fonts()` as a pre-pass whenever unsubsetted or sizable (`> 24 KB`) embedded font streams exist, keeping the subsetted file only if it strictly reduces file size.
- **Zero-Byte Invisible `3 Tr` OCR Font Optimization** (`core/fonts.py:zero_invisible_ocr_fonts`, optional — `optimize_ocr_fonts` is off by default across built-in presets): Traces `q`/`Q`, `Tr`, `Tf`, `Tj`/`TJ`/`'`/`"`, and nested Form `Do` operators across every page (while protecting AcroForm `/DR` and annotation `/AP` fonts). Any font used **exclusively** under `3 Tr` (invisible text rendering mode) has its embedded `/FontFile*` payload stripped while retaining `/ToUnicode`, `/Encoding`, `/Widths`/`/W`, and `/FontDescriptor` metrics—preserving 100% of search and copy/paste functionality at zero font-stream byte cost.
- **Vector Coordinate Compaction** (`compact_vector_content_streams`): On content streams `>= 4 KB`, quantizes path coordinates (`m`, `l`, `c`, `v`, `y`, `re`) with `> 2` decimal places to `0.01 pt`.
- **Stream & Structure Tightening** (`save_pikepdf_atomic`): Deduplicates identical Image, Font, and ICC streams via SHA-256; prunes unused per-page `/Resources` entries on unshared resource dicts; strips `/PieceInfo`, `/StructTreeRoot`, hidden `OFF` OCG `BDC...EMC` blocks, and other configured cleanup items; tightens `/FlateDecode` streams (preserving `/Predictor` `/DecodeParms`) with Zopfli or zlib level 9; enables PDF 1.5+ object streams; and optionally linearizes for Fast Web View.

---

## 9. Target File-Size Mode (`core/target_size.py`)

When Target File-Size mode is enabled:

1. **Pass 1 (Lossless Pre-Pass)**: Runs pure lossless optimization first. If the lossless result already satisfies `size <= target_bytes`, it finishes immediately with zero visual degradation.
2. **Monotonic Quality Ladder Binary Search**: Searches a 16-rung ladder from `(300 DPI, Q95)` down to `(56 DPI, Q25)` clamped to the user's `(min_dpi, min_quality)` floor:
   - Tracks the highest-quality result `<= target_bytes` and stops early once a pass lands in the **90%–100% sweet spot** of the target size.
   - When using `EngineKind.ACROBAT_MAX`, shares an `AcrobatMaxPassCache` across passes so page classification and per-DPI 1-bit binarizations are never recomputed.
   - Emits live `PassTelemetry` after every pass.
   - If the target is unreachable above the user's floor, saves the smallest valid result above the floor and emits a clear warning.

---

## 10. Output Size Estimator (`core/estimator.py`)

`estimate_output_size` projects compressed file size before committing to a full compression run:

- **Small PDFs (`<= max_sample_pages`, default 5, configurable up to 24; or `force_exact=True`)**: Executes an exact full-document dry-run into a temporary file (`exact=True`). In the GUI Inspector, this maps to **Fast (5p)**, **Balanced (12p)**, and **Exact (All)** accuracy modes.
- **Larger PDFs**:
  1. Scans the entire PDF object graph with `pikepdf`, separating **page-unique** bytes, **multi-page shared** bytes, **document-level** bytes, and `JBIG2Globals`.
  2. For `ACROBAT_MAX`, classifies all pages (if `<= 30` pages) or 24 evenly spaced probe pages (plus any user-overridden pages) and allocates the sample budget across non-empty page strata (guaranteeing at least 1 sample per stratum and favoring `>= 2` samples in the `1bit` stratum so multi-page `JBIG2Globals` sharing activates realistically).
  3. Extracts the representative quantile pages into one temporary PDF, compresses it with the resolved engine, and projects:
     - Per-stratum scalable page payloads (mean-based for fixed-DPI re-rendered routes; 70/30 ratio/mean blend for standard routes).
     - Sub-linear `JBIG2Globals` dictionary growth (`(avg_chunk_pages / sample_jb_pages) ** 0.30` per chunk).
     - Font subsetting retention ratio, shared XObjects, cleanup-controlled document categories, and structural/linearization overhead.
     - Finite-population-corrected confidence interval (`low_bytes` – `high_bytes`).
