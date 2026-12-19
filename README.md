# PDF Compressor (Windows Desktop + Headless CLI)

A production-quality Windows desktop PDF Compressor (`v1.1.4`) built with **Python 3.11+**, **PySide6 (Qt 6)**, **pikepdf (QPDF)**, **PyMuPDF**, **Pillow (OpenJPEG + libtiff)**, and **NumPy**, with auto-detected **Ghostscript** and **`jbig2enc`** support and graceful built-in fallbacks.

## Key Features

- **Hybrid Compression Engine (`core/`)**:
  - **Lossless Optimize**: PDF 1.5+ object streams, Level-9 / Zopfli Flate stream recompression, lossless JPEG EXIF/APPn/thumbnail stripping, opaque `/SMask` elimination, duplicate image/font/ICC XObject deduplication, unreferenced `/Resources` pruning, and `/PieceInfo` & orphan cleanup with zero visual loss.
  - **Built-in & Fully Customizable Presets**: *Lossless Optimize*, *Print / Prepress*, *Ebook / Balanced*, *Web / Screen*, *Maximum Compression (Standard)*, and *Acrobat-Style Maximum Compression* — plus a minimalist `[ Preset ▾ ] [ ⋯ ]` bar (with Save/Update/Rename/Revert/Import/Export in the `⋯` quick menu) and **Manage Compression Presets** dialog to hide individual built-in or custom presets (or all built-ins down to pure manual `Custom Settings` mode), drag-reorder custom presets above built-ins, clone-and-hide built-ins in one click, import/export portable JSON preset packs, pin a `★` startup default, and automatically restore your last active preset and manual tweaks on launch.
  - **Acrobat-Style Maximum Compression**:
    - Intelligent automatic page classification (Born-Digital Vector vs. Scanned Text vs. **Compound Mixed Text+Color Scan** vs. Grayscale/Color Photo) with aged/yellowed paper normalization and configurable **Halftone & Photo Protection**.
    - **Hybrid 2/3-Layer MRC & ROI Photo Cutouts (`core/mrc.py`)**: Decomposes compound mixed pages into razor-sharp 300 DPI 1-bit text/stamp masks (sharing `JBIG2Globals` dictionaries with pure text pages) over a 120 DPI text-inpainted JPX/JPEG background, or tight-cropped 150 DPI photo overlays.
    - **Content-Aware Vector-Page Image Pipeline (`core/image_codecs.py`)**: Optimizes embedded graphics on born-digital pages via per-XObject byte shootouts (`4/8-bit /Indexed` PNG-Predictor-15 Flate for UI/screenshots/diagrams vs. Progressive JPEG vs. JPEG 2000), optional near-grayscale auto-demotion (off by default), `/SMask` cleanup, accurate `ImageCms` CMYK->sRGB, off-page pixel cropping, and optional perceptual SSIM floors.
    - **Scan Hygiene & Native Font Optimization (`core/binarize.py`, `core/fonts.py`)**: Scanner border-bar & binder punch-hole removal, topology-preserving kFill 1-px stroke notch smoothing, OCR-safe projection-profile deskew, direct 1-bit repacking, native `PyMuPDF` font subsetting, and **zero-byte invisible `3 Tr` OCR font substitution**.
    - **First-class 1-Bit Codec selector**: **Auto (Smart 1-Bit)**, **JBIG2** (`Lossless` with `-s -r` symbol refinement when supported, `Safe High-Threshold Symbol`, `Lossy Symbol + Multi-Page JBIG2Globals`), and **CCITT Group 4 Only** (`/CCITTFaxDecode`, `K=-1`, 100% lossless, universal PDF 1.2+ compatibility).
    - **Structural Compaction**: Optional `/StructTreeRoot` accessibility-tree stripping, hidden `OFF` Optional Content layer pruning, `/OutputIntents` ICC stripping, and `0.01 pt` vector coordinate precision compaction.
    - Preserves invisible OCR text layers (`Tr 3`), bookmarks/outlines, roman/arabic page labels, and clickable TOC/index links via in-place XObject & content-stream composition.
  - **Target File-Size Mode**: Lossless pre-pass + asset-cached monotonic binary search with live pass telemetry and configurable DPI/quality floor.
  - **Safety Guarantees**: Never rasterizes born-digital vector pages unless explicitly forced; atomic temp-file writes; anti-inflation *"Keep original if compressed is larger"* protection; clean subprocess termination on cancel.
- **Desktop GUI (`ui/`)**:
  - Light & Dark themes, HiDPI scaling, drag-and-drop files/folders, parallel batch queue with Pause/Resume/Cancel and **Clear Selected (`Delete`) / Clear Done / Clear All**, interactive encrypted-PDF password prompts, engine-aware auto-dimming with rich hover tooltips, compact horizontal-overflow-free settings tabs, and **keyboard-editable slider values**.
  - **Main-Screen Per-File Overrides**: Assign different presets or full custom settings to individual PDFs (or multi-selected batches) via the sticky **Global Defaults / Selected File** scope toggle bar at the top of the Settings Panel (with an accented Override Context Banner offering **Reset to Global** and **Copy to Global**, and non-destructive switching back to Global), inline per-row **Override** dropdowns (`Custom Override`), the **Edit Override / Reset to Global / Clear Page Overrides** strip below the queue, or the multi-select right-click context menu.
  - **Modeless Live Before/After Inspector**: Stays open alongside the main window (with minimize/maximize window controls) with a built-in **PDF switcher** (`◀` / `▶` + file dropdown + **Open PDF…**), collapsible full **Live Settings** drawer (embedding all 4 compression tabs, minimalist Preset bar & Manage Compression Presets synced live with the main window, Target File Size, non-destructive `Global Defaults` / `This File` scope bar, unified scrolling with auto-height tabs & wheel-scroll guard), debounced cancellable **Auto Preview**, **Split Curtain / Side-by-Side / Diff Heatmap (`1×/4×/10×`) + live SSIM**, zoom-aware **Render DPI**, **Pin A** A/B snapshot comparison, **OCR text-box overlay**, **Hold Original (`Space`)**, classification page filter, bulk **Range…** per-page overrides, compact tab-corner **Fast / Balanced / Exact** Output Size Estimator with dynamic footer readout, **Compress This PDF** button, and object-graph **3-bar Size Breakdown** chart (`Original`, `Compressed`, `Estimated Output`) & resizable table.

## Documentation & Releases

- Full documentation lives under [docs/](docs/README.md):
  - [Desktop GUI User Guide](docs/user-guide.md)
  - [CLI Reference](docs/cli-reference.md)
  - [Understanding PDF Compression](docs/pdf-compression-guide.md)
  - [Compression Pipeline & Presets](docs/compression-pipeline.md)
  - [Installation & External Tools](docs/installation.md)
  - [Architecture & Python API](docs/architecture.md)
  - [Development, Testing & Packaging](docs/development.md)
- Latest Windows release notes & checksums: [releases/v1.1.4/RELEASE_NOTES.md](releases/v1.1.4/RELEASE_NOTES.md)

## Quick Start (Windows)

```powershell
# 1. Install dependencies
pip install -r requirements.txt
pip install -e .

# 2. Launch the Desktop GUI
python -m pdf_compressor
# or
pdf-compressor gui
```

## Optional External Tools on Windows

The app works completely out of the box using `pikepdf`, `PyMuPDF`, `Pillow`, and `numpy`, and automatically upgrades capabilities when these optional CLI tools are installed:

1. **Ghostscript (`gswin64c.exe`)** — Enables full PostScript/PDF font subsetting and `pdfwrite` downsampling for standard presets:
   - Download the 64-bit Windows installer from [ghostscript.com](https://ghostscript.com/releases/gsdnld.html), or install via `winget install ArtifexSoftware.Ghostscript`.
   - Auto-detected on `PATH` and under `C:\Program Files\gs\gs*\bin\gswin64c.exe`, or configure manually in **Output & Tools**.
2. **`jbig2enc` (`jbig2.exe`)** — Enables multi-page JBIG2 symbol-dictionary compression (`JBIG2Globals`) for scanned text books:
   - Install via MSYS2 (`pacman -S mingw-w64-x86_64-jbig2enc`) or place a Windows build of `jbig2.exe` on `PATH` (or point to it directly in **Output & Tools**).
   - If `jbig2enc` is not installed, 1-bit scans automatically and losslessly encode using **CCITT Group 4 (`/CCITTFaxDecode`)** with no interruption.

## CLI Examples

```powershell
# Acrobat-Style Maximum Compression with Auto 1-Bit (JBIG2 + CCITT G4) & JPEG 2000 photos
pdf-compressor compress book.pdf --preset acrobat-max --mono-codec auto --binarize auto --despeckle --photo-codec jpx --photo-dpi 150

# Force 100% lossless CCITT Group 4 on all scanned pages for archival/PDF 1.3 compatibility
pdf-compressor compress scans/ --recursive --preset acrobat-max --mono-codec ccitt --pdf-version 1.3

# Compress to under 5 MB with a minimum quality floor
pdf-compressor compress report.pdf --target-size 5.0 --min-dpi 96 --min-quality 45

# Analyze PDF byte breakdown and page classifications
pdf-compressor analyze book.pdf
```

## Running Tests

```powershell
python -m pytest -v
```

## Building a Standalone Windows `.exe`

```powershell
# Portable folder distribution (faster startup; stores preferences.json & custom_presets.json alongside PDFCompressor.exe):
python build_exe.py

# Single-file executable (stores config in %APPDATA%\PDFCompressor\, or alongside the .exe if a portable.txt file is present):
python build_exe.py --onefile
```
