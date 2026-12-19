# Installation & External Tools

PDF Compressor runs on **Windows** (with cross-platform Python core compatibility) using **Python 3.11+**, or as a prebuilt standalone Windows x64 executable.

---

## 1. Running a Prebuilt Windows Release

Each GitHub release ships two Windows x64 distributions:

| Distribution | Recommended Use | Config Storage |
|---|---|---|
| `PDFCompressor-vX.Y.Z-win64-portable.zip` (`--onedir`) | **Recommended** — faster startup; extract anywhere (folder, USB drive, cloud sync) and run `PDFCompressor.exe`. | Stored locally alongside `PDFCompressor.exe` (falls back to `%APPDATA%\PDFCompressor\` if the folder is read-only, e.g., `Program Files`). |
| `PDFCompressor-vX.Y.Z-win64.exe` (`--onefile`) | Single-file executable with no extracted folder. | Stored in `%APPDATA%\PDFCompressor\` by default. Place an empty `portable.txt` file next to the `.exe` to opt into local portable storage. |

---

## 2. Installing from Source (Python 3.11+)

### Required Dependencies

Core runtime packages declared in `pyproject.toml`:

- `PySide6 >= 6.6.0` — Qt 6 desktop GUI framework
- `pikepdf >= 8.10.0` — QPDF-backed PDF object manipulation, object streams, and linearization
- `PyMuPDF >= 1.24.0` (`fitz`) — Fast PDF rendering, image/text inspection, form baking, and native C font subsetting
- `Pillow >= 10.2.0` — Image resampling, OpenJPEG (`/JPXDecode`), libtiff CCITT Group 4, PNG Predictor 15, and `ImageCms` ICC transforms
- `numpy >= 1.26.0` — Vectorized binarization, background illumination normalization, MRC inpainting, and SSIM computation

Install and register the `pdf-compressor` CLI entry point:

```powershell
# Install runtime & dev dependencies
python -m pip install -r requirements.txt

# Install the package in editable mode (registers the `pdf-compressor` command)
python -m pip install -e .
```

### Optional Python Accelerators

Install optional native accelerators for slightly smaller lossless Flate and JPEG outputs:

```powershell
python -m pip install -e ".[accelerators]"
```

| Package | Effect | Behavior When Missing |
|---|---|---|
| `zopfli >= 0.2.3` | Tightens `/FlateDecode` streams and PNG `/Predictor 15` IDAT payloads (streams `<= 8 MB`, IDAT `<= 4 MB`) when smaller than zlib level 9. | Automatically uses standard `zlib.compress(..., level=9)`. |
| `mozjpeg-lossless-optimization >= 1.1.3` | Runs lossless progressive/Huffman optimization on encoded and stripped JPEG streams (skips 4-channel Adobe CMYK JPEGs for safety). | Uses Pillow's `optimize=True, progressive=True` encoder. |

---

## 3. Optional External CLI Tools on Windows

PDF Compressor works completely out of the box without any external binaries, and automatically upgrades specific pipelines when these CLI tools are present.

### Ghostscript (`gswin64c.exe`)

- **What it unlocks**: Full PostScript/PDF `pdfwrite` font subsetting and downsampling for standard lossy presets (*Print / Prepress*, *Ebook / Balanced*, *Web / Screen*, *Maximum Compression (Standard)*) when Engine is set to `Auto` or `Ghostscript`.
- **Fallback**: If Ghostscript is not installed (or returns an error), PDF Compressor automatically falls back to its pure-Python `pikepdf + PyMuPDF + Pillow` engine (which still performs native PyMuPDF font subsetting, image shootouts, and full structural cleanup).
- **Installation**:
  - Winget: `winget install ArtifexSoftware.Ghostscript`
  - Or download the 64-bit Windows installer from https://ghostscript.com/releases/gsdnld.html
- **Auto-Detection Order** (`core/tools.py:find_ghostscript`):
  1. Custom path configured in **Output & Tools** (or `--gs-path` on CLI).
  2. `PATH` lookup for `gswin64c`, `gswin32c`, or `gs`.
  3. `%ProgramFiles%\gs\gs*\bin\` and `%ProgramFiles(x86)%\gs\gs*\bin\` (newest version first).

### `jbig2enc` (`jbig2.exe`)

- **What it unlocks**: Multi-page **JBIG2** (`/JBIG2Decode`) symbol-dictionary compression (`JBIG2Globals`) for 1-bit scanned text pages and Hybrid MRC 1-bit foreground masks in **Acrobat-Style Maximum Compression**. Also automatically probes `--help` for `-r` lossless symbol refinement support.
- **Fallback**: If `jbig2enc` is not installed, 1-bit text pages and MRC masks automatically and losslessly encode with **CCITT Group 4 (`/CCITTFaxDecode`, `/K -1`)** via Pillow/libtiff with zero interruption.
- **Installation**:
  - MSYS2: `pacman -S mingw-w64-x86_64-jbig2enc`
  - Or place a Windows build of `jbig2.exe` on `PATH`, or select it manually in **Output & Tools** (or pass `--jbig2-path`).
- **Auto-Detection Order** (`core/tools.py:find_jbig2enc`):
  1. Custom path configured in **Output & Tools** (or `--jbig2-path` on CLI).
  2. `PATH` lookup for `jbig2`, `jbig2.exe`, `jbig2enc`, or `jbig2enc.exe`.
  3. Common Windows install directories:
     - `C:\Program Files\jbig2enc\`
     - `C:\Program Files\jbig2\`
     - `%LOCALAPPDATA%\Programs\jbig2enc\`
     - `~\scoop\shims\`
     - `C:\ProgramData\chocolatey\bin\`

> **Non-blocking notice banner**: In the Desktop GUI, if Ghostscript or `jbig2enc` is not detected, a dismissible banner explains the active fallback and provides a **Configure Tools** button that jumps straight to **Output & Tools**.

---

## 4. Configuration Files & Portable Storage

Application preferences and user presets are stored as human-readable JSON via `PresetStore` (`core/models.py`):

- `preferences.json` — Theme (`dark_theme`), worker count (`workers`), configured `ghostscript_path` / `jbig2enc_path`, preset visibility & ordering (`hidden_builtin_presets`, `hidden_custom_presets`, `preset_order`), startup default (`startup_preset_id`), and last-session launch restoration (`remember_last_settings`, `last_selected_preset_id`, `last_global_settings`).
- `custom_presets.json` — Array of user-saved/imported custom `Preset` objects.

### Config Directory Resolution (`resolve_default_config_dir`)

1. **Frozen portable build (`--onedir`)** or **any frozen build with a `portable.txt` marker file** next to the `.exe`:
   - Uses the executable's directory if it is writable.
   - Automatically falls back to `%APPDATA%\PDFCompressor\` if the directory is read-only (for example, inside `C:\Program Files`).
2. **Frozen single-file build (`--onefile` without `portable.txt`)** or **running from Python source**:
   - Uses `%APPDATA%\PDFCompressor\` (or `~\PDFCompressor\` if `APPDATA` is unset).

---

## 5. Launching the Application

```powershell
# Launch Desktop GUI
python -m pdf_compressor
# or
pdf-compressor gui

# Verify CLI help
pdf-compressor --help
```
