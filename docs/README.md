# PDF Compressor Documentation

Welcome to the documentation for **PDF Compressor** (`v1.1.4`), a Windows desktop (PySide6 / Qt 6) and headless CLI PDF optimization utility powered by a hybrid **pikepdf (QPDF)**, **PyMuPDF**, **Pillow (OpenJPEG + libtiff)**, **NumPy**, **Ghostscript**, and **`jbig2enc`** pipeline.

## Documentation Index

| Guide | Description |
|---|---|
| [Installation & External Tools](installation.md) | Requirements, Python/source install, optional accelerators (`zopfli`, `mozjpeg-lossless-optimization`), Ghostscript and `jbig2enc` setup on Windows, and portable vs. `%APPDATA%` configuration storage. |
| [Desktop GUI User Guide](user-guide.md) | Walkthrough of the batch queue, scope-based Per-File Overrides (`Global Defaults` vs. `Selected File`), minimalist Preset bar & **Manage Compression Presets** (hide/reorder built-in & custom presets, preset packs, launch persistence), Settings Panel tabs, Target File-Size mode, and the modeless live Before/After Inspector (3-bar Size Breakdown, tab-corner Fast/Balanced/Exact Output Size Estimator, Split Curtain / Side-by-Side / Diff Heatmap + SSIM, full unified-scroll Live Settings drawer, OCR overlay, Pin A baseline, and Per-Page/Range Overrides). |
| [CLI Reference](cli-reference.md) | Full reference for `pdf-compressor` (`gui`, `analyze`, `compress`), all flags, defaults, JSON output schema, exit codes, and ready-to-use PowerShell examples. |
| [Understanding PDF Compression](pdf-compression-guide.md) | Conceptual and practical guide to PDF compression: PDF anatomy and bloat sources, scanned vs. born-digital PDFs, vector text and font/OCR optimization, compression engine architectures, image codecs (JPEG, JPEG 2000, Flate/Indexed, CCITT G4, JBIG2, MRC), and a content-type decision matrix. |
| [Compression Pipeline & Presets](compression-pipeline.md) | Detailed comparison of the 6 built-in presets and technical explanations of page classification, Hybrid 2/3-Layer MRC & ROI Photo Cutouts, 1-bit binarization, JBIG2 vs. CCITT Group 4 routing, content-aware image shootouts, OCR font zeroing, Target File-Size search, and Output Size Estimation. |
| [Architecture & Python API](architecture.md) | Package layout, module responsibilities, data-flow diagrams, threading/cancellation model, safety guarantees, and programmatic Python API examples. |
| [Development, Testing & Packaging](development.md) | Running the `pytest` suite (including offscreen PySide6 GUI tests), building portable and single-file Windows `.exe` bundles via `build_exe.py`, and release checksum verification. |

## Highlights at a Glance

- **Zero External Requirements Out of the Box**: Works immediately with pure Python dependencies (`PySide6`, `pikepdf`, `PyMuPDF`, `Pillow`, `numpy`), automatically upgrading capabilities when **Ghostscript** (`gswin64c.exe`) and/or **`jbig2enc`** (`jbig2.exe`) are installed.
- **Six Built-In Presets + Fully Customizable Preset Manager**: *Lossless Optimize*, *Print / Prepress*, *Ebook / Balanced*, *Web / Screen*, *Maximum Compression (Standard)*, and *Acrobat-Style Maximum Compression* — hide individual built-in or custom presets (or all built-ins), reorder custom presets above built-ins, clone-and-hide built-ins, export individual presets or multi-preset packs, and automatically restore your last active preset and manual tweaks on launch.
- **Acrobat-Style Hybrid Engine**: Automatically classifies every page (Born-Digital Vector, Scanned Text, Compound Mixed Text+Color Scan, Grayscale Photo, Color Photo), preserves invisible `3 Tr` OCR layers, bookmarks, page labels, and clickable links, and never rasterizes vector pages unless explicitly forced.
- **Built-In Safety Guarantees**: Atomic temporary-file writes (`os.replace`), anti-inflation *"Keep original if compressed is larger"* protection, shared indirect XObject reference tracking, and clean subprocess termination on cancel.
