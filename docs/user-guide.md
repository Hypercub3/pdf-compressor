# Desktop GUI User Guide

Launch the PySide6 desktop application with `PDFCompressor.exe`, `python -m pdf_compressor`, or `pdf-compressor gui`.

---

## 1. Main Window Overview

The main window is split into three areas:

1. **Top Toolbar**:
   - **Add PDFs / Add Folder**: Add individual `.pdf` files or entire directory trees (respects the *Scan dropped/added folders recursively* option in **Output & Tools**).
   - **Compress Queue**: Starts processing all `Queued` and `Cancelled` items using the current settings.
   - **Pause / Resume**: Pauses dispatch of queued jobs while letting currently running files finish cleanly.
   - **Cancel**: Cancels queued jobs and immediately terminates active external subprocesses (`Ghostscript` / `jbig2enc`) while cleaning up temporary files.
   - **Inspect / Compare**: Opens the **Before/After Inspector** for the currently selected queue row (also accessible by double-clicking a row or clicking its **Inspect** button).
   - **Clear Done / Clear All**: Removes completed/skipped rows or resets the entire queue (blocked while a batch is active).
   - **Workers**: Sets parallel batch concurrency (`1` up to logical CPU count; defaults to `cpu_count // 2`).
   - **Light Theme / Dark Theme**: Toggles between Fusion Dark and Fusion Light themes and persists the choice in `preferences.json`.
2. **Left Pane — Batch Queue, Overall Progress & Activity Log**:
   - Supports **drag-and-drop** of files and folders directly onto the queue table.
   - Displays **Filename**, **Pages**, **Original**, **Compressed**, **Savings** (green when reduced), **Status** (inline progress bar while active; `Done (Kept Orig)` when anti-inflation protection preserves the original), and per-row **Actions** (`Inspect`, `Open`, `Folder`, `Retry`, `×`).
   - **Encrypted PDFs**: If a queued PDF requires a password, an interactive password dialog prompts for it and re-queues the file automatically when submitted.
   - The bottom **Telemetry Log** records per-file compression summaries, warnings (such as fallback notices or unreachable target-size floors), and live Target File-Size pass telemetry.
3. **Right Pane — Preset & Granular Settings Panel**:
   - **Preset & Compression Mode** card at the top, followed by five tabbed sections: **Images**, **1-Bit & JBIG2**, **Structure**, **Cleanup**, and **Output & Tools**.
   - Every control, dropdown item, table cell, and chart segment provides rich hover tooltips explaining what it does and when to adjust it.

---

## 2. Presets & Compression Mode

### Preset Management

The preset dropdown lists the 6 built-in presets (defaulting to **Acrobat-Style Maximum Compression** on startup) followed by your saved custom presets:

- **Save**: Saves the current control values as a new custom preset in `custom_presets.json`.
- **Update**: Overwrites the currently selected custom preset (disabled for built-in presets).
- **Duplicate**: Clones any built-in or custom preset into a new editable custom preset.
- **Delete**: Deletes the currently selected custom preset.
- **Import / Export**: Imports or exports standalone `.json` preset files that can also be passed directly to the CLI via `--preset path\to\preset.json`.

### Compression Mode Radio Toggle

- **Preset / Custom Settings**: Runs the configured engine and tab settings directly.
- **Target File Size**: Reveals the **Target File-Size Limits** box:
  - **Target Max Size (MB)**: Desired upper bound (`0.05` – `2000.00 MB`, default `5.00 MB`).
  - **Min Quality Floor (DPI)**: Lowest raster DPI allowed (`36` – `300 DPI`, default `72 DPI`).
  - **Min JPEG/JP2 Quality**: Lowest encoder quality allowed (`10` – `95`, default `35`).
  - **Max Search Passes**: Pass budget including the lossless Pass 1 (`2` – `12`, default `6`).

---

## 3. Settings Panel Tabs

### Tab 1: Images

Controls downsampling and recompression for standard engines and for embedded graphics on born-digital vector pages in Acrobat-Max mode:

- **Enable Image Downsampling**: Master toggle for DPI downsampling.
- **Color / Gray / Mono Target & Threshold DPI**: An image is only downsampled when its effective rendered DPI exceeds the **Threshold DPI** (e.g., `150 / 225 DPI` downsamples images above 225 DPI down to 150 DPI).
- **Downsample Filter**: `Bicubic` (smooth, best for photos), `Average` (box filter, reduces moiré), or `Subsample` (nearest-neighbor, fastest).
- **Image Codec**:
  - `Auto (Photo JPEG / UI Indexed Shootout)` — Evaluates progressive JPEG vs. `/Indexed` PNG-Predictor-15 Flate for UI/diagrams/screenshots and picks the smallest stream.
  - `JPEG (/DCTDecode Progressive)` — Progressive/Huffman-optimized JPEG.
  - `JPEG 2000 (/JPXDecode)` — OpenJPEG JP2 streams.
  - `Indexed Flate (UI / Diagrams)` — Quantized palette-indexed Flate with PNG Predictor 15.
  - `Flate / Lossless (PNG Predictor 15)` — Lossless Flate compression.
  - `JBIG2` — Monochrome JBIG2 codec selection.
- **JPEG / JP2 Quality**: `1`–`100` slider (mapped to JPEG quality, Ghostscript Distiller QFactor, or OpenJPEG PSNR dB `25–49 dB`, with `99–100` triggering lossless JP2).
- **Perceptual SSIM Floor**: `Off (Fixed Quality)` or `0.51`–`0.99` (e.g., `0.96`). When enabled, automatically steps encoder quality upward in increments of `+8` (up to `95`) whenever fast 8×8 luminance SSIM falls below the floor.
- **Color Conversion**: `Original`, `Convert to sRGB` (ICC-accurate CMYK → sRGB via `ImageCms`), `Convert to Grayscale`, or `Convert to Monochrome B&W`.
- **Image Cleanup Checkboxes**:
  - *Auto-demote neutral RGB images to Grayscale*
  - *Optimize `/SMask` alpha & drop all-opaque masks*
  - *Trim hidden off-page pixels on unshared images*
  - *Losslessly strip JPEG EXIF/APPn bloat in Lossless mode*

### Tab 2: 1-Bit & JBIG2

Controls the **Acrobat-Style Maximum Compression** scan pipeline:

- **1-Bit Monochrome & Binarization**:
  - **1-Bit Mode**: `Auto (Intelligent)`, `Force All Scans`, or `Off (Keep Color/Gray)`.
  - **1-Bit Codec**: `Auto (Smart 1-Bit)` (JBIG2 for dense text + CCITT G4 for sparse line art/single pages), `JBIG2`, or `CCITT Group 4 Only` (disables the JBIG2 sub-mode group and guarantees universal lossless `/CCITTFaxDecode`).
  - **Text Scan DPI**: `150`–`600 DPI` (default `300 DPI`).
  - **Binarization**: `Auto (Sauvola / Otsu)`, `Sauvola (Local Adaptive)`, `Otsu (Global)`, or `Fixed Threshold` (`20`–`240`, default `160`).
  - **Darkness / Bleed Bias**: `-100%` (lighter, suppresses page bleed-through) to `+100%` (darker ink for faint scans).
  - **Scan Hygiene Toggles**:
    - *Background Normalization / De-yellowing* (removes yellowed paper cast and uneven lighting/gutter shadows)
    - *Auto-Despeckle* (removes isolated 1–3 px scanner dust)
    - *Clean scanner border bars & margin punch holes*
    - *Smooth 1-px stroke notches* (topology-preserving kFill smoother that boosts JBIG2/CCITT ratios)
    - *Auto-deskew tilted scans* (automatically skipped on pages with invisible OCR text so selectable text boxes stay aligned)
  - **Halftone/Photo Protect**: `0%` (aggressive 1-bit) to `100%` (strict protection of continuous-tone photos and halftones; default `55%`).
- **JBIG2 Symbol Encoding Options**:
  - **JBIG2 Mode**: `Lossless (Exact, No Substitution)`, `Safe High-Threshold Symbol`, or `Lossy Symbol + Multi-Page JBIG2Globals`.
  - **Safe Symbol Threshold**: `0.90`–`0.98` (default `0.92`, active in Safe Symbol mode).
  - **JBIG2Globals Chunk**: `10`–`300` pages per shared symbol dictionary (default `75`).
- **Mixed MRC & Photo Pages (Acrobat-Max)**:
  - **Mixed Text+Color Pages**: `Auto (Hybrid MRC / ROI Cutout)`, `Hybrid 2/3-Layer MRC`, `1-Bit Base + Photo ROI Cutouts`, or `Off (Whole-Page Photo)`.
  - **MRC Background DPI**: `72`–`250 DPI` (default `120 DPI`).
  - **Photo Target DPI**: `72`–`300 DPI` (default `150 DPI`).
  - **Photo / MRC Codec**: `JPEG 2000 (/JPXDecode)` or `JPEG (/DCTDecode)`.
  - **Photo / MRC Quality**: `1`–`100` (default `70`).

### Tab 3: Structure

- **Compression Engine**: `Auto (Ghostscript / Python)`, `Acrobat-Style Maximum Hybrid`, `Ghostscript (pdfwrite)`, or `Python (pikepdf + Pillow)`.
- **Target PDF Version**: `1.5` (default; enables compressed object streams), `1.4`, `1.3`, `1.2`, or `1.7`. Setting `< 1.4` automatically disables JBIG2 in favor of CCITT Group 4; setting `< 1.5` disables object streams.
- **Structural Optimizations**:
  - *Subset embedded fonts (PyMuPDF & Ghostscript)*
  - *Zero-byte embedded fonts used solely for invisible OCR (`3 Tr`)*
  - *Compress & recompress Flate content streams*
  - *Compact vector path coordinate precision (`0.01 pt`)*
  - *Prune unused per-page font & XObject resource entries*
  - *Enable PDF 1.5+ compressed object streams*
  - *Deduplicate identical image, font & ICC XObjects*
  - *Strip `/PieceInfo` private application data*
  - *Remove unreferenced / orphaned objects*
  - *Linearize for Fast Web View*
  - *Force rasterize born-digital vector pages (not recommended)*

### Tab 4: Cleanup

Granular stripping of non-essential and privacy-sensitive PDF data:

- Strip Document Info & XMP metadata
- Strip `/PieceInfo` private app data
- Strip embedded page thumbnails (`/Thumb`)
- Strip annotations & comments (preserves `/Link` and `/Widget` unless those options are also enabled)
- Strip bookmarks / outlines (`/Outlines`)
- Strip hyperlinks (`/Link` annotations)
- Strip JavaScript & document/page/annotation actions (`/OpenAction`, `/AA`, `/Names/JavaScript`)
- Strip embedded file attachments (`/AF`, `/Names/EmbeddedFiles`)
- Strip accessibility structure tags (`/StructTreeRoot`, `/MarkInfo`, `/StructParents`)
- Strip hidden Optional Content layers (permanently `OFF` OCGs)
- Strip `/OutputIntents` CMYK ICC profiles
- **AcroForm Fields**: `Keep Form Fields`, `Flatten Form Fields` (bakes widget appearances into page content via PyMuPDF), or `Remove Form Fields`.

### Tab 5: Output & Tools

- **Output Rules & Safety**:
  - **Destination**: *Same folder as input* or *Custom output directory* (with optional *Mirror subfolder hierarchy*).
  - **Filename Suffix**: Default `_compressed`.
  - **If File Exists**: `Auto-rename (add numbering)`, `Skip existing output`, or `Overwrite existing file`.
  - **Keep original if compressed file is larger**: Anti-inflation safety guarantee (enabled by default).
  - **Scan dropped/added folders recursively**: Controls folder discovery depth.
- **External CLI Tools**: View detected versions/paths for **Ghostscript** and **`jbig2enc`**, browse manually for executables, or click **Re-Detect Tools**.

---

## 4. Before / After Inspector Dialog

Open the Inspector by double-clicking any queued or completed PDF (or clicking **Inspect** / **Inspect / Compare**).

### Output Size Estimator Bar

At the top of the Inspector, click **Estimate Output Size** (cancellable while running) to project the compressed output size with your current settings **before** compressing the full file:

- Small PDFs (`<= 5` pages) run an **exact full-document dry-run**.
- Larger PDFs run a **stratified sampled-page compression** (up to 5 representative pages) and display the point estimate, confidence range (`low – high`), estimated savings, sampled page numbers, and per-stratum page counts.
- If no actual compressed output exists yet, the **Size Breakdown** tab automatically switches to show the projected **Est. After** bar and **Est. Delta** column.

### Tab 1: Visual Diff & Page Overrides

- **Navigation & Zoom**: `Prev` / `Next`, page spinner, `Fit`, `100%`, `200%`, `400%`, `Ctrl+Scroll` to zoom, and click-drag to pan.
- **View Modes**:
  - **Split Curtain** (default): Drag the blue vertical divider left/right to reveal Original vs. Compressed/Preview side-by-side in place.
  - **Side-by-Side**: Synchronized dual viewport with matched zoom and pan.
- **Classification Badge**: Shows the automatic classification and resolved route (e.g., `Vector`, `Text -> 1-Bit JBIG2`, `Mixed -> Hybrid MRC`, `Photo -> JPX`). Hover for detailed page metrics.
- **Per-Page Override**: Override any individual page with `Auto`, `Force 1-Bit JBIG2`, `Force 1-Bit CCITT G4`, `Force Hybrid MRC`, `Force Grayscale`, or `Force Color`. Overrides immediately persist onto the job item for the next batch run.
- **Quick Single-Page Preview**: Compresses **only the currently viewed page** into an in-memory 1-page PDF (typically under 1–2 seconds) so you can tune binarization, MRC, quality, or overrides interactively before running a full document.

### Tab 2: Size Breakdown

- **Optimization Hint Banner**: Displays actionable recommendations generated from the document's byte composition and page types (e.g., high `/PieceInfo`, large `/StructTreeRoot`, scanned text vs. vector content).
- **Stacked Horizontal Bar Chart**: Color-coded comparison of **Before** vs. **After** (or **Est. After**) across 8 non-overlapping categories (`Images`, `Fonts`, `Page Content Streams`, `Metadata/XMP`, `Private App Data (/PieceInfo)`, `Embedded Files`, `Annotations/Forms`, `Structure/Other`). Hover any bar segment or legend swatch for detailed statistics.
- **Breakdown Table**: Exact byte totals, percentage share, after bytes, and delta for every category plus **Total File Size**.
