# Architecture & Python API

PDF Compressor is structured as a decoupled **`core/`** compression library and a **`ui/`** PySide6 desktop frontend sharing a single headless entry point in `cli.py`.

---

## 1. Repository & Package Layout

```text
PDF Compressor/
├── pyproject.toml                  # Build metadata, dependencies, `pdf-compressor` script entry point
├── requirements.txt                # Runtime + pytest + PyInstaller requirements
├── build_exe.py                    # PyInstaller Windows packager (--onedir / --onefile)
├── PDFCompressor.spec              # Generated PyInstaller spec
├── docs/                           # Project documentation
├── tests/
│   ├── test_core.py                # Unit & integration tests for core engines, analyzer, binarizer, estimator
│   └── test_cli_and_ui.py          # CLI, Ghostscript integration, and offscreen PySide6 GUI smoke tests
└── src/pdf_compressor/
    ├── __init__.py                 # Package version (`__version__`)
    ├── __main__.py                 # `python -m pdf_compressor` entry point
    ├── cli.py                      # Argparse CLI (`gui`, `analyze`, `compress`)
    ├── assets/
    │   ├── app_icon.ico
    │   └── app_icon.png
    ├── core/
    │   ├── models.py               # Enums, settings dataclasses, 6 built-in presets, JSON PresetStore (visibility, ordering, packs, launch state)
    │   ├── tools.py                # Ghostscript/jbig2enc discovery, CancellationToken, atomic_replace, path utils
    │   ├── worker.py               # `compress_pdf()` unified entry point & `BatchRunner` parallel thread pool
    │   ├── analyzer.py             # Object-graph `SizeBreakdown` & intelligent `classify_document()`
    │   ├── estimator.py            # Stratified sampled-page `estimate_output_size()`
    │   ├── target_size.py          # Lossless pre-pass + binary-search `compress_to_target_size()`
    │   ├── engine_py.py            # Pure-Python pikepdf + PyMuPDF + Pillow compression & structural cleanup
    │   ├── engine_gs.py            # Ghostscript `pdfwrite` wrapper + pikepdf post-pass + Python fallback
    │   ├── engine_acrobat_max.py   # Hybrid Acrobat-Style engine & `compress_single_page_preview()`
    │   ├── binarize.py             # Vectorized Sauvola/Otsu/Fixed, de-yellowing, despeckle, kFill, deskew, CCITT G4
    │   ├── mrc.py                  # 2/3-Layer Inpainted Hybrid MRC & ROI Photo Cutout composer
    │   ├── image_codecs.py         # Content profiling, JPEG/Indexed Flate shootouts, SMask, CMYK->sRGB, SSIM, off-page crop
    │   └── fonts.py                # PyMuPDF native font subsetting & zero-byte `3 Tr` OCR font stripping
    └── ui/
        ├── main_window.py          # Main PySide6 window, toolbar, Global/File scope controller, override strip, modeless Inspector sync
        ├── queue_widget.py         # Drag-and-drop batch queue with resizable columns, inline Override dropdowns, multi-select menu & progress
        ├── settings_panel.py       # Reusable settings panel (Global/File scope bar, minimalist Preset bar + ⋯ menu, PresetManagerDialog, Engine/Target card, sliders, unified-scroll & 4–5 tabs)
        ├── inspector_dialog.py     # Modeless live Inspector (minimize/maximize window, PDF switcher, tab-corner Estimator, full SettingsPanel Live drawer, Diff Heatmap/SSIM, OCR overlay, 3-bar Size Breakdown)
        ├── theme.py                # Fusion Dark & Light QSS stylesheets and category chart color tokens
        └── tooltips.py             # Rich HTML hover tooltip builders for all controls, cells, and chart segments
```

---

## 2. High-Level Compression Data Flow

```mermaid
flowchart TD
    Entry["CLI (cli.py) or GUI (MainWindow / BatchRunner)"] --> Worker["core/worker.py: compress_pdf()"]
    Worker --> Validate["Validate PDF & password via pikepdf; resolve output path"]
    Validate --> Stage["Create staged temp PDF near output"]
    Stage --> ModeCheck{"target_size.enabled?"}

    ModeCheck -- Yes --> TS["core/target_size.py: Lossless Pass 1 + Binary Search"]
    ModeCheck -- No --> Engine{"Resolved EngineKind"}

    TS --> Engine

    Engine -- ACROBAT_MAX --> Acro["core/engine_acrobat_max.py"]
    Engine -- GHOSTSCRIPT --> GS["core/engine_gs.py (gs pdfwrite + pikepdf cleanup)"]
    Engine -- PYTHON --> Py["core/engine_py.py (pikepdf + PyMuPDF + Pillow)"]

    Acro --> Cls["core/analyzer.py: classify_document()"]
    Cls --> Vec["BORN_DIGITAL: Recompress embedded XObjects in-place"]
    Cls --> Text["SCANNED_TEXT: 300 DPI binarize.py -> JBIG2 / CCITT G4"]
    Cls --> Mixed["MIXED_SCAN: mrc.py (2/3-Layer MRC or ROI Cutout) + shared JBIG2/CCITT"]
    Cls --> Photo["COLOR/GRAY_PHOTO: 150 DPI JPX or Progressive JPEG"]
    Vec & Text & Mixed & Photo --> Cleanup["apply_cleanup() + zero_invisible_ocr_fonts() + save_pikepdf_atomic()"]

    GS --> AntiInflate
    Py --> AntiInflate
    Cleanup --> AntiInflate["Anti-inflation check (keep_original_if_larger)"]
    AntiInflate --> Atomic["core/tools.py: atomic_replace() -> final output"]
```

---

## 3. Threading, Cancellation & Subprocess Lifecycle

- **Batch Concurrency (`core/worker.py:BatchRunner`)**:
  - Runs a lightweight coordinator daemon thread managing a `ThreadPoolExecutor` (`max_workers`).
  - Resolves per-file `JobItem.settings_override` ahead of global batch settings (merging `JobItem.page_overrides` on top).
  - Supports **Pause / Resume** via a `threading.Event` checked between queued items, and **Cancel All** via per-job `CancellationToken` instances.
  - Emits progress, status, telemetry, and completion callbacks which `MainWindow` marshals onto the Qt main thread via `Signal` objects (`sig_job_status`, `sig_job_progress`, `sig_job_telemetry`, `sig_job_finished`, `sig_batch_done`).
- **Inspector Background Workers (`ui/inspector_dialog.py`)**:
  - Uses dedicated `QThread` subclasses (`_AnalyzeWorker`, `_SinglePagePreviewWorker`, `_EstimateWorker`) so analysis, size estimation, and debounced 1-page previews never block the UI event loop.
  - Both `_EstimateWorker` and `_SinglePagePreviewWorker` support cooperative cancellation via `CancellationToken`; rapid page/settings updates coalesce into a single pending preview while retired threads remain strongly referenced until `finished` so Qt never destroys a live thread.
- **Subprocess & Temp-File Cleanup (`core/tools.py:CancellationToken`)**:
  - All external subprocesses (`Ghostscript`, `jbig2enc`) are spawned with `CREATE_NO_WINDOW` on Windows and registered with the active `CancellationToken`.
  - Calling `token.cancel()` sets the cancel flag and terminates active processes (`terminate()`, escalating to `kill()` after 2s).
  - Temporary files/directories are registered with the token and removed in `finally` blocks (`safe_remove_path`).

---

## 4. Core Safety Guarantees

1. **Atomic Writes (`core/tools.py:atomic_replace`)**: Engines always write to a temporary file near the destination first and move it into place with `os.replace` (with brief retries for transient Windows file locks and cross-device staging fallback). Input files are never partially overwritten.
2. **Anti-Inflation Protection**: When `OutputSettings.keep_original_if_larger=True` (default), if the compressed output is `>= original_size`, `compress_pdf` copies/preserves the original file, sets `CompressionResult.kept_original = True`, and attaches a warning.
3. **Vector Preservation**: Born-digital vector pages are never rasterized unless `CompressionSettings.force_rasterize=True`.
4. **Shared Object Safety**:
   - `analyzer.py` tracks visited `(objnum, gen)` tuples so shared fonts/images are never double-counted.
   - `engine_acrobat_max.py` counts XObject references across pages (`_count_xobject_refs`) and clones shared streams before per-page replacement.
   - `crop_offpage_xobjects` and `prune_unused_page_resources` skip shared resource dictionaries/XObjects and pages with form/annotation resource inheritance.
   - `zero_invisible_ocr_fonts` marks all fonts in visible text runs, AcroForm `/DR`, and annotation `/AP` streams as protected before stripping any `3 Tr`-only font streams.
5. **Collision Protection**: `resolve_output_path` prevents accidental in-place overwriting of the input file when `suffix == ""` unless `CollisionPolicy.OVERWRITE` is explicitly chosen.

---

## 5. Programmatic Python API

The `pdf_compressor.core` package can be used directly from Python scripts without launching Qt.

### Compressing a Single PDF

```python
from pdf_compressor.core.models import (
    MonoCodec,
    OutputSettings,
    ToolPaths,
    get_builtin_preset,
)
from pdf_compressor.core.worker import compress_pdf

settings = get_builtin_preset("acrobat-max").settings
settings.mono.mono_codec = MonoCodec.AUTO
settings.mono.photo_dpi = 150

result = compress_pdf(
    input_path="book.pdf",
    output_path="book_compressed.pdf",
    settings=settings,
    output_settings=OutputSettings(keep_original_if_larger=True),
    tool_paths=ToolPaths(),
    progress_cb=lambda frac, msg: print(f"{frac*100:5.1f}%  {msg}"),
)

print(result.status, result.original_size, "->", result.compressed_size, f"({result.savings_percent:.1f}% saved)")
```

### Analyzing a PDF

```python
from pdf_compressor.core.analyzer import analyze_size_breakdown

bd = analyze_size_breakdown("book.pdf", classify_pages=True)
print("Total:", bd.file_size, "Pages:", bd.page_count)
print("Categories:", bd.categories)
print("Recommendation:", bd.recommendation)
for cls in bd.page_classifications:
    print(cls.page_index + 1, cls.kind.value, cls.badge_label())
```

### Estimating Output Size Before Compressing

```python
from pdf_compressor.core.estimator import estimate_output_size
from pdf_compressor.core.models import get_builtin_preset

settings = get_builtin_preset("acrobat-max").settings
est = estimate_output_size("book.pdf", settings, max_sample_pages=5)  # or max_sample_pages=12 / force_exact=True
print(
    f"Estimated: {est.estimated_bytes:,} B "
    f"(range {est.low_bytes:,} - {est.high_bytes:,} B, "
    f"exact={est.exact}, sampled={est.sampled_pages})"
)
```

### Quick Single-Page Preview

```python
from pdf_compressor.core.engine_acrobat_max import compress_single_page_preview
from pdf_compressor.core.models import get_builtin_preset

settings = get_builtin_preset("acrobat-max").settings
pdf_bytes, page_cls, orig_b, comp_b = compress_single_page_preview("book.pdf", page_index=0, settings=settings)
print(f"Page 1 preview: {orig_b:,} B -> {comp_b:,} B ({page_cls.badge_label() if page_cls else 'n/a'})")
```

### Serializing & Loading Presets

```python
from pathlib import Path
from pdf_compressor.core.models import CompressionSettings, Preset, PresetStore

store = PresetStore()  # Uses resolve_default_config_dir()
all_presets = store.list_presets()

# Export & re-import JSON
store.export_preset(all_presets[0], Path("my_preset.json"))
custom = store.import_preset(Path("my_preset.json"))

# Dict round-trip (unknown legacy keys are safely ignored)
raw = custom.settings.to_dict()
restored = CompressionSettings.from_dict(raw)
```
