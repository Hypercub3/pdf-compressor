# PDF Compressor (Windows Desktop + Headless CLI)

A production-quality Windows desktop PDF Compressor built with **Python 3.11+**, **PySide6 (Qt 6)**, **pikepdf (QPDF)**, **PyMuPDF**, **Pillow (OpenJPEG + libtiff)**, and **NumPy**, with auto-detected **Ghostscript** and **`jbig2enc`** support and graceful built-in fallbacks.

## Key Features

- **Hybrid Compression Engine (`core/`)**:
  - **Lossless Optimize**: PDF 1.5+ object streams, Flate stream recompression, duplicate image/font XObject deduplication, `/PieceInfo` & orphan cleanup with zero visual loss.
  - **Built-in Presets**: *Lossless Optimize*, *Print / Prepress*, *Ebook / Balanced*, *Web / Screen*, *Maximum Compression (Standard)*, and *Acrobat-Style Maximum Compression* — plus custom JSON preset save/duplicate/import/export.
  - **Acrobat-Style Maximum Compression**:
    - Intelligent automatic page classification (Born-Digital Vector vs. Scanned Text vs. Grayscale/Color Photo) with aged/yellowed paper normalization and configurable **Halftone & Photo Protection**.
    - Vectorized `numpy` 1-bit binarization: Background Normalization/De-yellowing, auto Sauvola (integral-image local adaptive) vs. Otsu global thresholding, Fixed Threshold, Darkness/Bleed-Through Bias, and isolated-speck Auto-Despeckle.
    - First-class **1-Bit Codec** selector: **Auto (Smart 1-Bit)**, **JBIG2** (`Lossless`, `Safe High-Threshold Symbol`, `Lossy Symbol + Multi-Page JBIG2Globals`), and **CCITT Group 4 Only** (`/CCITTFaxDecode`, `K=-1`, 100% lossless, universal PDF 1.2+ compatibility).
    - Photo pages encoded at configurable DPI (default 150 DPI) with **JPEG 2000 (`/JPXDecode`)** or **JPEG (`/DCTDecode`)**.
    - Preserves invisible OCR text layers (`Tr 3`), bookmarks/outlines, page labels, and internal links via in-place XObject replacement.
  - **Target File-Size Mode**: Lossless pre-pass + monotonic binary search with live pass telemetry and configurable DPI/quality floor.
  - **Safety Guarantees**: Never rasterizes born-digital vector pages unless explicitly forced; atomic temp-file writes; anti-inflation *"Keep original if compressed is larger"* protection; clean subprocess termination on cancel.
- **Desktop GUI (`ui/`)**:
  - Light & Dark themes, HiDPI scaling, drag-and-drop files/folders, parallel batch queue with Pause/Resume/Cancel, and interactive encrypted-PDF password prompts.
  - **Before/After Inspector**: Object-graph Size Breakdown (no double-counting of shared indirect objects) with stacked bar chart & optimization hints, plus interactive **Split Curtain** / **Side-by-Side** visual diff, synchronized zoom/pan, **Per-Page Overrides** (`Auto`, `Force 1-Bit JBIG2`, `Force 1-Bit CCITT G4`, `Force Grayscale`, `Force Color`), and **Quick Single-Page Preview** (<1–2s).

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
# Folder distribution (faster startup):
python build_exe.py

# Single-file executable:
python build_exe.py --onefile
```
