# Development, Testing & Packaging

This guide covers setting up a local development environment, running the automated test suite, and building standalone Windows executables.

---

## 1. Development Environment Setup

Requires **Python 3.11+**.

```powershell
# Install core + dev dependencies (pytest, pyinstaller)
python -m pip install -r requirements.txt

# Editable install with optional accelerators and dev extras
python -m pip install -e ".[dev,accelerators]"
```

`pyproject.toml` configures `pytest` automatically (`testpaths = ["tests"]`, `pythonpath = ["src"]`).

---

## 2. Running the Test Suite

Run all automated tests from the repository root:

```powershell
python -m pytest -v
```

### Test Modules

- **`tests/test_core.py`**: Comprehensive unit and integration tests using synthetic PDFs and scan bitmaps covering:
  - Aged-paper de-yellowing, uneven lighting Sauvola vs. Otsu binarization, despeckling, margin/punch-hole cleanup, kFill stroke smoothing, deskew, and CCITT Group 4 encoding.
  - Intelligent page classification (`BORN_DIGITAL`, `SCANNED_TEXT`, `MIXED_SCAN`, `GRAYSCALE_PHOTO`, `COLOR_PHOTO`), sparse line-art routing, and halftone protection.
  - Hybrid 2/3-Layer MRC and ROI Photo Cutout composition, OCR layer preservation (`3 Tr`), and zero-byte invisible OCR font stripping.
  - Content-aware image XObject shootouts (`/Indexed` Predictor 15 Flate vs. JPEG vs. JPX), `/SMask` optimization, off-page pixel cropping, CMYK → sRGB, and SSIM floor checks.
  - Target File-Size mode binary search, `AcrobatMaxPassCache`, stratified Output Size Estimator (exact small-doc and multi-page sampled paths), `BatchRunner` per-file `settings_override` isolation, cancellation, anti-inflation protection, and portable vs. `%APPDATA%` `PresetStore` config resolution.
- **`tests/test_cli_and_ui.py`**:
  - End-to-end CLI `compress` and `analyze --json` tests (including PDF 1.3 CCITT G4 enforcement).
  - Real Ghostscript pipeline integration test (automatically skipped if Ghostscript is not installed).
  - Offscreen PySide6 GUI tests (`QT_QPA_PLATFORM=offscreen`, with `%APPDATA%` isolated to `tmp_path`) exercising `MainWindow`, `SettingsPanel` codec controls, the minimalist Preset bar (`[ Preset ▾ ] [ ⋯ ]` quick menu with `Update` / `Save as New Preset…`, `Revert`, dirty `•` state, and metadata-preserving rename), `PresetManagerDialog` (drag/`↑`/`↓` reordering, hiding built-in and custom presets down to manual `Custom Settings` mode, clone-and-hide built-in customization, printed-name single export, pack import/export, unclipped button geometry, and `remember_last_settings` launch restoration), sidebar horizontal fit without scrollbars, two-way keyboard-editable slider spinboxes, engine-aware auto-dimming and dynamic disabled-state hover tooltips, scope-based per-file overrides (`Global Defaults` vs. `Selected File` scope bar, inline dropdown, per-file Target File Size & Cleanup overrides, `Copy to Global`, `Reset to Global`, `Clear Page Overrides`), **Clear Selected** / `Delete` queue removal (skipping active jobs), modeless `InspectorDialog` (minimize/maximize window flags, live two-way settings sync with its full 4-tab `SettingsPanel` drawer & non-destructive scope switching, short-window unified scrolling via `_AutoHeightTabWidget` + tab-corner estimate controls, PDF switching, rapid page-flipping thread safety, Diff Heatmap + SSIM, OCR overlay, Baseline A pinning, dynamic Render DPI, `Exact` size estimation, and 3-bar Size Breakdown chart with stale-estimate indicators), and rich HTML hover tooltips.

Run a targeted subset:

```powershell
# Core tests only
python -m pytest tests/test_core.py -v

# CLI & offscreen GUI tests only
python -m pytest tests/test_cli_and_ui.py -v
```

---

## 3. Building Standalone Windows Executables (`build_exe.py`)

`build_exe.py` packages PDF Compressor into a lean windowed (`--windowed`, no console flash) Windows `.exe` via PyInstaller.

```powershell
# 1. Portable folder distribution (recommended — faster startup)
#    Output: dist\PDFCompressor\PDFCompressor.exe
python build_exe.py

# 2. Single-file executable
#    Output: dist\PDFCompressor.exe
python build_exe.py --onefile
```

### Packaging Details (`build_exe.py`)

- **Cloud-Sync Lock Avoidance**: Stages both PyInstaller `--workpath` (`PDFCompressor_pyi_build`) and `--distpath` (`PDFCompressor_pyi_dist`) inside `%LOCALAPPDATA%\Temp\` first, then copies the finished artifact into `dist\`. This avoids Windows `WinError 32` directory-lock failures when the repository lives inside Dropbox or OneDrive.
- **Bundle Trimming**: Explicitly excludes unused heavy packages (`cv2`, `scipy`, `matplotlib`, `pandas`, `tkinter`, `pytest`, etc.) and 50+ unused `PySide6` modules (keeping only `QtCore`, `QtGui`, and `QtWidgets`).
- **Native Binary Collection**: Collects `pymupdf` and `pikepdf` binaries/submodules, registers hidden imports (`PIL.Jpeg2KImagePlugin`, `PIL.TiffImagePlugin`, `pikepdf._core`, `pymupdf._mupdf`, etc.), embeds `src/pdf_compressor/assets/app_icon.ico`, and bundles `src/pdf_compressor/assets` under `pdf_compressor/assets`.

### Portable vs. AppData Config Behavior in Built Executables

- `--onedir` (`dist\PDFCompressor\PDFCompressor.exe`): Automatically detected as portable via `sys._MEIPASS` and stores `preferences.json` and `custom_presets.json` right next to `PDFCompressor.exe` (falling back to `%APPDATA%\PDFCompressor\` if the folder is read-only).
- `--onefile` (`dist\PDFCompressor.exe`): Uses `%APPDATA%\PDFCompressor\` by default. Create an empty `portable.txt` next to the `.exe` to store config files beside it instead.

---

## 4. Release Packaging & Checksums

When preparing a release (e.g., `releases/v1.1.4/`):

1. Bump `__version__` in `src/pdf_compressor/__init__.py` and `version` in `pyproject.toml`.
2. Run `python -m pytest -v` and confirm all tests pass.
3. Build both distributions (`python build_exe.py` and `python build_exe.py --onefile`), zip the clean `PDFCompressor` output folder (with `README.md`, excluding any local `preferences.json`/`custom_presets.json`) as `PDFCompressor-vX.Y.Z-win64-portable.zip`, and copy `dist\PDFCompressor.exe` as `PDFCompressor-vX.Y.Z-win64.exe`.
4. Generate SHA-256 verification checksums in PowerShell:

```powershell
Get-FileHash .\PDFCompressor-v1.1.4-win64-portable.zip, .\PDFCompressor-v1.1.4-win64.exe -Algorithm SHA256
```
