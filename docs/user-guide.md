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
   - **Clear Selected / Clear Done / Clear All**: Removes selected non-active rows (also triggered by pressing `Delete` in the queue or via right-click → *Clear Selected File(s)*), removes completed/skipped rows, or resets the entire queue (blocked while a batch is active). Never deletes PDF files on disk.
   - **Workers**: Sets parallel batch concurrency (`1` up to logical CPU count; defaults to `cpu_count // 2`).
   - **Light Theme / Dark Theme**: Toggles between Fusion Dark and Fusion Light themes and persists the choice in `preferences.json`.
2. **Left Pane — Batch Queue, Per-File Override Strip, Overall Progress & Activity Log**:
   - Supports **drag-and-drop** of files and folders directly onto the queue table and **multi-row selection** (`Ctrl`-click / `Shift`-click) with a right-click context menu.
   - Displays **Filename**, **Pages** (with `(Nov)` when per-page overrides exist), **Override** (inline per-row dropdown to choose `Global (Default)`, any built-in/custom preset, or `Custom Override`), **Original**, **Compressed**, **Savings** (green when reduced), **Status** (inline progress bar while active; `Done (Kept Orig)` when anti-inflation protection preserves the original), and per-row **Actions** (`Inspect`, `Open`, `Folder`, `Retry`, `×`). All columns except **Actions** are interactively resizable.
   - **Selected-File Override Strip** below the queue table: shows the selected file(s)' override status and provides one-click **Edit Override** (toggles to **Back to Global** while editing in file scope), **Reset to Global**, and **Clear Page Overrides** actions so different PDFs in the same batch can use distinct settings without creating named presets.
   - **Encrypted PDFs**: If a queued PDF requires a password, an interactive password dialog prompts for it and re-queues the file automatically when submitted.
   - The bottom **Telemetry Log** records per-file compression summaries, override assignments, warnings (such as fallback notices or unreachable target-size floors), and live Target File-Size pass telemetry.
3. **Right Pane — Preset & Granular Settings Panel**:
   - Sticky **Scope Toggle Bar** (`Global Defaults` | `Selected File`) at the top—when editing a file override, displays an accented **Override Context Banner** with **Reset to Global** and **Copy to Global** actions while leaving your Global Defaults untouched.
   - **Preset & Compression Mode** card (Preset selector & actions, **Compression Engine**, and Preset vs. Target File Size toggle), followed by five tabbed sections: **Images**, **1-Bit & JBIG2**, **Structure**, **Cleanup**, and **Output & Tools** (relabeled **Output & Tools (Batch)** while in File scope; all sized cleanly to fit horizontally without horizontal scrollbars).
   - Every slider (**JPEG / JP2 Quality**, **Photo / MRC Quality**, **Fixed Threshold**, **Darkness / Bleed Bias**, **Halftone/Photo Protect**) features a clickable, **keyboard-editable numeric field** synchronized two-way with the slider track.
   - Every control, dropdown item, table cell, and chart segment provides rich hover tooltips explaining what it does and when to adjust it — including dynamic explanations on dimmed controls when a non-Acrobat-Max engine is selected.

---

## 2. Presets & Compression Mode

### Preset Management & Manage Compression Presets

The **Preset & Compression Mode** card uses a minimalist single-row bar (`[ Preset ▾ ] [ ⋯ ]`):

- **`⋯` Quick Menu**: Provides one-click access to **Update "&lt;name&gt;"** (when modifying a custom preset in place), **Save as New Preset…**, **Revert Unsaved Changes**, **Rename / Edit Description…**, **Duplicate Preset**, **Customize (Clone & Hide Built-in)**, **★ Set as Startup Default**, **Hide "&lt;name&gt;"** / **Delete "&lt;name&gt;"**, **Import Preset / Pack…**, **Export Current Preset…** / **Export Current Settings…**, and **Manage Compression Presets…**.
- **Revert**: Appears inline beside the preset description whenever you tweak controls away from the selected preset (`•` indicator), snapping all tabs back to the saved preset values.
- **Manage Compression Presets Dialog**:
  - **Unified Reordering**: Drag rows or click **↑ Up / ↓ Down** to arrange presets in any order across both the Settings Panel and Queue **Override** dropdowns (including placing custom presets above built-ins).
  - **Hide Built-in & Custom Presets**: Uncheck any built-in or custom preset in the list (or use **Hide Preset** / **Show Preset** or **`⋯` → Hide "&lt;name&gt;"**) to hide it without deleting it, or click **Hide All Built-ins** for a 100% user-defined workflow (automatically dropping the `[Custom]` dropdown suffix when all built-ins are hidden, and running cleanly in manual **`Custom Settings`** mode when zero presets are visible; hidden built-ins remain usable via CLI `--preset`, and **Reset Order & Visibility** restores all hidden built-in and custom presets).
  - **Customize (Clone & Hide) & Duplicate**: Both the **`⋯` Quick Menu** and **Manage Compression Presets** always clone the source preset's saved/default settings into a new editable custom preset (**Customize** also hides the original built-in in the same slot). Any unsaved tab overrides on the active preset are preserved intact as modified (`•`) so you can immediately click **Update "&lt;name&gt;"** to save them or **Revert** to snap to the cloned defaults, and cloning/duplicating a different preset in the Manager leaves your active preset untouched.
  - **Inline Custom Editor, Individual Export & Portable Packs**: Edit custom preset names and descriptions directly, click **Export…** (or **`⋯` → Export Current Preset…**) to export a single preset pre-filled with its printed name (`<Preset Name>.json`, or `Custom Settings.json` in manual mode), or click **Export Pack…** / **Import…** to share multi-preset JSON bundles.
  - **Startup Behavior**: **Remember last active preset & manual tweaks on launch** (enabled by default) restores your exact last compression configuration across restarts; uncheck it to always boot cleanly into your pinned **★ Startup Default** preset.

### Compression Engine

> For a deeper explanation of how these engines differ and which strategy works best for scanned, born-digital, and mixed PDFs, see [Understanding PDF Compression](pdf-compression-guide.md).

- **Compression Engine**: Top-level pipeline selector always visible across every settings tab:
  - `Auto (Ghostscript / Python)` — Uses Ghostscript `pdfwrite` when installed, or falls back to the pure-Python `pikepdf`/`Pillow` engine.
  - `Acrobat-Style Maximum Hybrid` — Intelligent page-by-page pipeline (vector preservation, 1-bit JBIG2/CCITT text scans, Hybrid MRC / ROI cutouts, and JPX/JPEG photo routing).
  - `Ghostscript (pdfwrite)` — Forces Ghostscript distiller compression plus `pikepdf` post-cleanup.
  - `Python (pikepdf + Pillow)` — Pure-Python structural and in-place XObject optimizer (no external CLI tools required).
- When **Compression Engine** is set to anything other than `Acrobat-Style Maximum Hybrid`, Acrobat-Max-only sections (**Scanned Photo & Mixed MRC Pages** in **Images** and all groups in **1-Bit & JBIG2**) automatically dim visually in both Dark and Light themes, and hovering any dimmed group, control, label, or tab header explains why it is inactive and which engine enables it.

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

Organized into three groups covering standard/born-digital raster optimization and Acrobat-Max scanned photo & Hybrid MRC routing:

- **Standard & Born-Digital Images** *(applies to Ghostscript/Python pipelines and embedded graphics on born-digital pages in Acrobat-Max)*:
  - **Enable Image Downsampling**: Master toggle for DPI downsampling.
  - **Color / Gray / Mono DPI / Threshold**: An image is only downsampled when its effective rendered DPI exceeds the **Threshold DPI** (e.g., `150 / 225 DPI` downsamples images above 225 DPI down to 150 DPI).
  - **Downsample Filter**: `Bicubic` (smooth, best for photos), `Average` (box filter, reduces moiré), or `Subsample` (nearest-neighbor, fastest).
  - **Image Codec**:
    - `Auto (Photo JPEG / UI Indexed Shootout)` — Evaluates progressive JPEG vs. `/Indexed` PNG-Predictor-15 Flate for UI/diagrams/screenshots and picks the smallest stream.
    - `JPEG (/DCTDecode Progressive)` — Progressive/Huffman-optimized JPEG.
    - `JPEG 2000 (/JPXDecode)` — OpenJPEG JP2 streams.
    - `Indexed Flate (UI / Diagrams)` — Quantized palette-indexed Flate with PNG Predictor 15.
    - `Flate / Lossless (PNG Predictor 15)` — Lossless Flate compression.
    - `JBIG2` — Monochrome JBIG2 codec selection.
  - **JPEG / JP2 Quality**: `1`–`100` slider + clickable keyboard-editable numeric box (mapped to JPEG quality, Ghostscript Distiller QFactor, or OpenJPEG PSNR dB `25–49 dB`, with `99–100` triggering lossless JP2).
  - **SSIM Floor**: `Off (Fixed Quality)` or `0.51`–`0.99` (e.g., `0.96`). When enabled, automatically steps encoder quality upward in increments of `+8` (up to `95`) whenever fast 8×8 luminance SSIM falls below the floor.
  - **Color Conversion**: `Original`, `Convert to sRGB` (ICC-accurate CMYK → sRGB via `ImageCms`), `Convert to Grayscale`, or `Convert to Monochrome B&W`.
- **Image Optimizations**:
  - *Auto-demote neutral RGB images to Grayscale* *(off by default in all built-in profiles)*
  - *Optimize `/SMask` alpha & drop all-opaque masks*
  - *Trim hidden off-page pixels on unshared images*
  - *Losslessly strip JPEG EXIF/APPn metadata*
- **Scanned Photo & Mixed MRC Pages (Acrobat-Max)** *(auto-dimmed with hover explanations when `Compression Engine ≠ Acrobat-Style Maximum Hybrid`)*:
  - **Mixed Pages**: `Auto (Hybrid MRC / ROI Cutout)`, `Hybrid 2/3-Layer MRC`, `1-Bit Base + Photo ROI Cutouts`, or `Off (Whole-Page Photo)`.
  - **MRC Background DPI**: `72`–`250 DPI` (default `120 DPI`; disabled when Mixed Pages is `Off`).
  - **Photo Target DPI**: `72`–`300 DPI` (default `150 DPI`).
  - **Photo / MRC Codec**: `JPEG 2000 (/JPXDecode)` or `JPEG (/DCTDecode)`.
  - **Photo / MRC Quality**: `1`–`100` (default `70`).

### Tab 2: 1-Bit & JBIG2

Controls the **Acrobat-Style Maximum Compression** 1-bit monochrome scan pipeline (displays an engine-scope hint and auto-dims all groups with hover explanations whenever `Compression Engine ≠ Acrobat-Style Maximum Hybrid`):

- **1-Bit Routing & Binarization**:
  - **1-Bit Mode**: `Auto (Intelligent)`, `Force All Scans`, or `Off (Keep Color/Gray)`.
  - **1-Bit Codec**: `Auto (Smart 1-Bit)` (JBIG2 for dense text + CCITT G4 for sparse line art/single pages), `JBIG2`, or `CCITT Group 4 Only` (disables the JBIG2 sub-mode group and guarantees universal lossless `/CCITTFaxDecode`).
  - **Text Scan DPI**: `150`–`600 DPI` (default `300 DPI`).
  - **Binarization**: `Auto (Sauvola / Otsu)`, `Sauvola (Local Adaptive)`, `Otsu (Global)`, or `Fixed Threshold` (`20`–`240`, default `160`).
  - **Darkness / Bleed Bias**: `-100%` (lighter, suppresses page bleed-through) to `+100%` (darker ink for faint scans).
  - **Halftone/Photo Protect**: `0%` (aggressive 1-bit) to `100%` (strict protection of continuous-tone photos and halftones; default `55%`).
  - *Force rasterize vector pages (not recommended)* — Routes even clean born-digital vector pages into the scan rasterization pipeline.
- **Scan Cleanup & Preprocessing**:
  - *Background Normalization / De-yellowing* (removes yellowed paper cast and uneven lighting/gutter shadows)
  - *Auto-Despeckle* (removes isolated 1–3 px scanner dust)
  - *Clean scanner border bars & margin punch holes*
  - *Smooth 1-px stroke notches* (topology-preserving kFill smoother that boosts JBIG2/CCITT ratios)
  - *Auto-deskew tilted scans* (automatically skipped on pages with invisible OCR text so selectable text boxes stay aligned)
- **JBIG2 Symbol Encoding Options**:
  - **JBIG2 Mode**: `Lossless (Exact, No Substitution)`, `Safe High-Threshold Symbol`, or `Lossy Symbol + Multi-Page JBIG2Globals`.
  - **Safe Symbol Threshold**: `0.90`–`0.98` (default `0.92`, active in Safe Symbol mode).
  - **JBIG2Globals Chunk**: `10`–`300` pages per shared symbol dictionary (default `75`).

### Tab 3: Structure

- **PDF Format & Fonts**:
  - **Target PDF Version**: `1.5` (default; enables compressed object streams), `1.4`, `1.3`, `1.2`, or `1.7`. Setting `< 1.4` automatically disables JBIG2 in favor of CCITT Group 4; setting `< 1.5` disables object streams.
  - *Subset embedded fonts (PyMuPDF & Ghostscript)*
  - *Zero-byte invisible OCR fonts (`3 Tr`)* *(optional; off by default in all built-in presets)*
- **Streams & Object Optimization**:
  - *Compress & recompress Flate content streams*
  - *Compact vector path coordinate precision (`0.01 pt`)*
  - *Prune unused per-page font & XObject resources*
  - *Enable PDF 1.5+ compressed object streams*
  - *Deduplicate identical image, font & ICC XObjects*
  - *Remove unreferenced / orphaned objects*
  - *Linearize for Fast Web View*

### Tab 4: Cleanup

Granular stripping of non-essential and privacy-sensitive PDF data, organized into two groups:

- **Metadata & Private Data**:
  - Strip Document Info & XMP metadata
  - Strip `/PieceInfo` private app data *(single authoritative toggle controlling `/PieceInfo` removal)*
  - Strip embedded page thumbnails (`/Thumb`)
  - Strip `/OutputIntents` CMYK ICC profiles
- **Interactive & Document Elements**:
  - Strip annotations & comments (preserves `/Link` and `/Widget` unless those options are also enabled)
  - Strip bookmarks / outlines (`/Outlines`)
  - Strip hyperlinks (`/Link` annotations)
  - Strip JavaScript & document/page/annotation actions (`/OpenAction`, `/AA`, `/Names/JavaScript`)
  - Strip embedded file attachments (`/AF`, `/Names/EmbeddedFiles`)
  - Strip accessibility structure tags (`/StructTreeRoot`, `/MarkInfo`, `/StructParents`)
  - Strip hidden Optional Content layers (permanently `OFF` OCGs)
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

## 4. Per-File Overrides (Main Screen)

Different PDFs in the same batch queue can use completely different presets or full custom compression settings without modifying your **Global Defaults**:

- **Per-Row Override Dropdown**: Every row in the queue has an **Override** dropdown defaulting to `Global (Default)` (inherits Global Defaults). Pick any built-in or custom preset to override that individual PDF, or see `Custom Override` when custom settings are active.
- **Scope Toggle Bar (`Global Defaults` vs. `Selected File`) & `Edit Override`**: Select one or more queue rows and click the **`Selected File`** (dynamically labeled `File: <name>` or `N Selected Files`) button at the top of the right-hand Settings Panel—or click **Edit Override** below the queue (or right-click → *Edit Custom Settings in Panel*).
  - An accented **Override Context Banner** appears above the Preset card, and tab 5 relabels to **Output & Tools (Batch)** to show that output paths and CLI tool paths remain batch-wide.
  - Any edit you make across **Images**, **1-Bit & JBIG2**, **Structure**, **Cleanup**, or **Target File Size** applies immediately to the selected file(s) while your **Global Defaults** remain completely untouched.
- **Non-Destructive Switching, `Copy to Global`, & `Reset to Global`**:
  - Clicking **Global Defaults** (or **Back to Global** below the queue) returns the panel to Global Defaults **without deleting** any per-file overrides.
  - Click **Copy to Global** inside the Override Context Banner to promote the currently displayed file override settings to become your new Global Defaults.
  - Click **Reset to Global** (in the banner or below the queue) or **Clear Page Overrides** to clear file/page overrides on the selected row(s).
- **Right-Click Context Menu**: Right-click a single row or multi-selected rows (`Ctrl` / `Shift`) to **Inspect / Compare…**, **Open File**, **Open Compressed File**, **Open Folder**, assign a preset override, **Edit Custom Settings in Panel**, **Reset Selected File Override(s) to Global**, **Clear Per-Page Overrides**, or **Clear Selected File(s)** (also bound to the `Delete` key while focus is in the queue). Non-applicable actions (such as *Open Compressed File* before compression, single-file actions during multi-select, or edits on actively compressing jobs) remain visible in a dimmed disabled state with explanatory hover tooltips.

---

## 5. Before / After Inspector (Modeless & Live-Synced)

Open the Inspector by double-clicking any queued or completed PDF (or clicking **Inspect** / **Inspect / Compare**). The Inspector opens as a **modeless window** with full minimize and maximize controls that stays open while you use the main window, switch PDFs, or tweak settings.

### Top PDF Switcher & Full Live Settings Drawer

- **PDF Switcher (`◀` / `▶`, file dropdown, and `Open PDF…`)**: Switch between any queued PDF—or add and open a new PDF—without closing the Inspector. Clicking a different row in the main window's queue also switches the open Inspector immediately.
- **Live Settings ▸ Drawer**: Toggle the collapsible sidebar inside the Inspector to access the **full compression Settings Panel** directly beside the preview—including full Preset CRUD + JSON Import/Export (synced live with the main window), **Target File Size** mode, and all four compression tabs (**Images**, **1-Bit & JBIG2**, **Structure**, and **Cleanup**):
  - **Sticky Scope Toggle Bar (`Global Defaults` vs. `This File` / `This File (Override)`)**: Choose whether edits sync two-way with Global Defaults or apply exclusively as a per-file override on the currently inspected PDF. Switching back to **Global Defaults** is **non-destructive**—it lets you view or edit Global Defaults without deleting the file's override. Use **Reset to Global** or **Copy to Global** in the Override Context Banner to clear or promote the override explicitly.
  - **Unified Vertical Scrolling**: Below the sticky scope bar, the drawer scrolls smoothly in one unified scroll area with auto-height tab sizing (no nested scrollbars or wasted vertical space on shorter tabs) and wheel-scroll protection so unfocused dropdowns, spinboxes, and sliders never steal scroll gestures.

### Output Size Estimator (Tab-Corner Controls & Footer Readout)

In the **top-right corner of the Inspector tab bar**, choose an **Estimate Accuracy Mode** and click **Estimate Output Size** (cancellable while running) to project compressed size **before** compressing the full file:

- **Fast (5p)**: Exact dry-run on `<= 5`-page PDFs, or 5-page stratified sample on larger documents.
- **Balanced (12p)**: Samples up to 12 stratified pages for tighter confidence bounds on long books and magazines.
- **Exact (All)**: Runs a full temporary dry-run compression of every page for an exact final byte count.
- Live progress, projected file size/savings range, and sampling details appear in the **Inspector footer** when an estimate is running or complete (keeping the main preview area uncluttered when idle). If no actual compressed output exists yet, the **Size Breakdown** tab automatically shows the projected **Est. After** bar and **Est. Delta** column. Whenever settings or overrides change, any existing estimate is flagged as out of date.

### Tab 1: Visual Compare & Per-Page Overrides

- **Navigation, Zoom & Keyboard Shortcuts**: `◀ Prev` / `Next ▶`, page spinner, `Fit`, `100%`, `200%`, `400%`, `Ctrl+Scroll` to zoom, and click-drag to pan.
  - Keyboard shortcuts: `←` / `→` (or `PgUp` / `PgDn`) for filtered pages, `+` / `-` / `0` for zoom, hold `Space` to peek at the untouched original, and `R` to refresh the preview.
- **View Modes**:
  - **Split Curtain** (default): Drag the blue vertical divider left/right to compare Before (or pinned Baseline A) vs. After in place.
  - **Side-by-Side**: Synchronized dual viewport with linked zoom and pan.
  - **Diff Heatmap** (`1×`, `4×`, `10×` gain): Color-coded pixel difference map (dark navy → cyan → yellow → red) highlighting JPEG/JP2 ringing, color shift, or 1-bit stroke changes alongside the page's computed **SSIM** score.
- **Preview Render DPI**: `Auto DPI` (renders fast at 150 DPI for whole-page fit and automatically sharpens to 225–300 DPI when zoomed in to 200%–400%) or fixed `150`, `225`, or `300 DPI`.
- **OCR**, **Pin A**, and **Hold Orig**:
  - **OCR**: Draws translucent word bounding boxes over selectable and invisible (`3 Tr`) text on both Before and After pages to verify OCR survival and alignment.
  - **Pin A / Unpin A**: Locks the current compressed preview as *Baseline A* so you can tweak settings or switch presets and directly compare *Baseline A* vs. *New Preview B*.
  - **Hold Orig**: Press and hold (or hold `Space`) to temporarily flash the untouched original.
- **Classification Badge, Page Metrics & Page Filter**:
  - Shows the detected classification & route (e.g., `Mixed -> Hybrid MRC`) plus inline page metrics (`DPI • Color % • img count • OCR`).
  - **Filter** dropdown (`All`, `Mixed MRC`, `Color Photo`, `Gray Photo`, `1-Bit Text`, `Vector`, `Overridden`) with live counts lets `Prev` / `Next` jump directly through pages of a specific type or review only overridden pages.
- **Per-Page & Bulk Range Overrides**:
  - Override any individual page with `Auto`, `Force 1-Bit JBIG2`, `Force 1-Bit CCITT G4`, `Force Hybrid MRC`, `Force Grayscale`, or `Force Color`.
  - Click **Range…** to apply the selected override to a custom page range (e.g., `1, 4-12, 84`), all pages sharing the current page's classification, or all pages in the PDF; click **Clear** to reset all page overrides on this file.
- **Auto Preview & Preview Page**:
  - **Auto Preview** (enabled by default) automatically cancels superseded previews and refreshes the current page ~400 ms after any setting, preset, override, or page change. Uncheck it if you prefer manual refreshes via **Preview Page** (`R`).
  - Displays original → preview byte size, savings percentage, per-page **SSIM**, and active render DPI.

### Tab 2: Size Breakdown & Direct Compression

- **Optimization Hint Banner**: Displays actionable recommendations generated from the document's byte composition and page types (e.g., high `/PieceInfo`, large `/StructTreeRoot`, scanned text vs. vector content).
- **Stacked Horizontal Bar Chart (2-Bar / 3-Bar)**: Color-coded comparison across 8 non-overlapping categories (`Images`, `Fonts`, `Page Content Streams`, `Metadata/XMP`, `Private App Data (/PieceInfo)`, `Embedded Files`, `Annotations/Forms`, `Structure/Other`). Displays **Original** and **Compressed** (or **Estimated Output** before compressing), and automatically expands to a dedicated **3-bar** view (**Original**, **Compressed**, and **Estimated Output**) whenever both an actual compressed file and a live estimate are present—with `Vs. Compressed` comparison tooltips and stale-estimate indicators when settings change. Hover any bar segment or legend swatch for detailed statistics.
- **Breakdown Table**: Exact byte totals, percentage share, after bytes, and delta for every category plus **Total File Size** (all columns are interactively resizable).
- **Compress This PDF** (footer button): Compresses the currently inspected PDF using its active settings and per-page overrides, updates the queue row, and reloads the real compressed output into both *Visual Compare* and *Size Breakdown*.
