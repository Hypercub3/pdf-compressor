# CLI Reference

PDF Compressor provides a full headless CLI via the `pdf-compressor` command (or `python -m pdf_compressor`).

```powershell
pdf-compressor [gui | analyze | compress] [OPTIONS]
```

Running `pdf-compressor` with no subcommand launches the Desktop GUI (`gui`).

---

## Subcommands

### 1. `gui`

Launches the PySide6 desktop application.

```powershell
pdf-compressor gui
```

---

### 2. `analyze`

Inspects a PDF's object-graph byte breakdown (without double-counting shared indirect objects) and classifies each page.

```powershell
pdf-compressor analyze <input> [OPTIONS]
```

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `input` | Positional path | *(required)* | Path to the PDF file to inspect. |
| `--password` | `str` | `""` | Password for an encrypted PDF. |
| `--no-classify` | Flag | `False` | Skip per-page bitmap rendering and classification (faster structural breakdown only). |
| `--halftone-protection` | `float` (`0.0`–`1.0`) | `0.55` | Photo/halftone protection sensitivity used during page classification. |
| `--json` | Flag | `False` | Emit machine-readable JSON to stdout instead of a formatted table. |

#### JSON Output Schema (`--json`)

```json
{
  "file_path": "book.pdf",
  "file_size": 12458910,
  "page_count": 120,
  "object_count": 842,
  "struct_tree_bytes": 0,
  "has_piece_info": false,
  "encrypted": false,
  "error": "",
  "categories": {
    "Images": 11800000,
    "Fonts": 210000,
    "Page Content Streams": 180000,
    "Metadata/XMP": 4200,
    "Private App Data (/PieceInfo)": 0,
    "Embedded Files": 0,
    "Annotations/Forms": 12000,
    "Structure/Other": 252710
  },
  "recommendation": "Images make up 95% of this file (118 text scan(s)) — try Acrobat-Style Maximum Compression.",
  "pages": [
    {
      "page": 1,
      "kind": "scanned_text",
      "badge": "Text -> 1-Bit JBIG2",
      "sparse_line_art": false,
      "effective_dpi": 300.0,
      "has_ocr": true
    }
  ]
}
```

- **Exit code**: `0` on success, `1` if the PDF is unreadable/encrypted without a valid password.

---

### 3. `compress`

Compresses one or more PDF files or folders headlessly in parallel.

```powershell
pdf-compressor compress <inputs...> [OPTIONS]
```

#### Input, Output & Batch Options

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `inputs` | One or more paths | *(required)* | Input `.pdf` file(s) and/or directory path(s). |
| `-o`, `--output` | `path` | `""` | Explicit output `.pdf` file path (when compressing a single file) or output directory (for folders/multiple files). When omitted, saves next to each input using `--suffix`. |
| `--suffix` | `str` | `_compressed` | Filename suffix used when saving in the same folder (or custom directory). |
| `--recursive` / `--no-recursive` | Boolean flag | `--recursive` | Recursively scan input folders for `.pdf` files. |
| `--collision` | `auto-rename`, `skip`, `overwrite` | `auto-rename` | Action when the destination file already exists. |
| `--keep-original-if-larger` / `--no-keep-original-if-larger` | Boolean flag | `--keep-original-if-larger` | Preserve the original file if compressed output is not smaller. |
| `--workers` | `int` | `max(1, cpu_count // 2)` | Parallel worker thread count for batch jobs. |
| `--password` | `str` | `""` | Password for encrypted input PDFs. |
| `--gs-path` | `path` | `""` | Explicit path to Ghostscript (`gswin64c.exe` / `gs`). |
| `--jbig2-path` | `path` | `""` | Explicit path to `jbig2enc` (`jbig2.exe` / `jbig2`). |

#### Preset Selection

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `--preset` | Built-in ID or `.json` file path | `ebook` | Built-in ID (`lossless`, `print`, `ebook`, `web`, `max-standard`, `acrobat-max`) or path to an exported custom preset JSON file. Any explicit flags below override the loaded preset. |

#### 1-Bit Monochrome, Binarization & JBIG2 Options

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `--mono-mode` | `auto`, `force`, `off` | *(preset)* | Route scanned pages automatically (`auto`), force all scans to 1-bit (`force`), or keep color/grayscale (`off`). |
| `--mono-codec` | `auto`, `jbig2`, `ccitt` | *(preset)* | Select 1-bit codec: smart auto (`auto`), JBIG2 (`jbig2`), or 100% lossless CCITT Group 4 (`ccitt`). |
| `--binarize` | `auto`, `sauvola`, `otsu`, `fixed` | *(preset)* | Binarization thresholding algorithm. |
| `--fixed-threshold` | `int` (`0`–`255`) | *(preset)* | Luminance cutoff used with `--binarize fixed`. |
| `--darkness-bias` | `float` (`-1.0` to `+1.0`) | *(preset)* | Negative suppresses bleed-through / makes ink lighter; positive strengthens faint ink. |
| `--despeckle` / `--no-despeckle` | Boolean flag | *(preset)* | Remove isolated 1–3 px scanner dust specks. |
| `--bg-normalize` / `--no-bg-normalize` | Boolean flag | *(preset)* | Remove aged/yellowed paper cast and uneven lighting before thresholding. |
| `--clean-margins` / `--no-clean-margins` | Boolean flag | *(preset)* | Remove dark scanner edge bars and outer-margin binder punch holes. |
| `--stroke-smooth` / `--no-stroke-smooth` | Boolean flag | *(preset)* | Topology-preserving kFill 1-px notch/pinhole smoothing. |
| `--deskew` / `--no-deskew` | Boolean flag | *(preset)* | Projection-profile deskew (automatically skipped on pages with invisible OCR text). |
| `--halftone-protection` | `float` (`0.0`–`1.0`) | *(preset)* | Continuous-tone / halftone photo protection strength. |
| `--text-dpi` | `int` | *(preset, 300)* | Target DPI for 1-bit scanned text pages and MRC masks. |
| `--jbig2-mode` | `lossless`, `safe`, `lossy-globals` | *(preset)* | JBIG2 fidelity vs. compression mode. |
| `--jbig2-threshold` | `float` (`0.90`–`0.98`) | *(preset, 0.92)* | Symbol similarity threshold for `--jbig2-mode safe`. |
| `--jbig2-chunk-size` | `int` | *(preset, 75)* | Number of pages sharing each `JBIG2Globals` symbol dictionary. |

#### Mixed MRC, Photo & Perceptual Quality Options

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `--mixed-mode` | `auto`, `mrc`, `cutout`, `off` | *(preset)* | Decomposition strategy for compound mixed text + color/photo scans. |
| `--mrc-bg-dpi` | `int` | *(preset, 120)* | Background layer DPI for Hybrid MRC. |
| `--photo-codec` | `jpx`, `jpeg` | *(preset)* | Codec for photo pages and MRC layers (`jpx` = JPEG 2000, `jpeg` = progressive JPEG). |
| `--photo-dpi` | `int` | *(preset, 150)* | Target DPI for full-bleed color/grayscale photo pages. |
| `--photo-quality` | `int` (`1`–`100`) | *(preset, 70)* | Quality setting for photo pages and MRC layers. |
| `--ssim-floor` | `float` (`0.0` or `0.51`–`0.99`) | *(preset, 0.0)* | Optional perceptual luminance SSIM guardrail (e.g., `0.96`). |

#### Structure & Cleanup Overrides

| Option | Type / Choices | Default | Description |
|---|---|---|---|
| `--optimize-ocr-fonts` / `--no-optimize-ocr-fonts` | Boolean flag | *(preset)* | Strip embedded font programs from fonts used exclusively for invisible `3 Tr` OCR text. |
| `--compact-vectors` / `--no-compact-vectors` | Boolean flag | *(preset)* | Round vector path coordinates to `0.01 pt` precision on sizable content streams. |
| `--strip-struct-tree` / `--no-strip-struct-tree` | Boolean flag | *(preset)* | Strip `/StructTreeRoot`, `/MarkInfo`, and `/StructParents` accessibility tags. |
| `--strip-hidden-layers` / `--no-strip-hidden-layers` | Boolean flag | *(preset)* | Prune permanently `OFF` Optional Content Groups (`/OCProperties`). |
| `--strip-output-intents` / `--no-strip-output-intents` | Boolean flag | *(preset)* | Strip `/OutputIntents` CMYK ICC profiles. |
| `--pdf-version` | `str` (`1.2`, `1.3`, `1.4`, `1.5`, `1.7`) | *(preset, 1.5)* | Target output PDF version (`< 1.4` forces CCITT G4; `< 1.5` disables object streams). |

#### Target File-Size Mode Options

| Option | Type | Default | Description |
|---|---|---|---|
| `--target-size` | `float` (MB) | `None` (disabled) | Enable Target File-Size mode and aim for output `<=` this size in megabytes. |
| `--min-dpi` | `int` | `72` | Minimum raster DPI quality floor during binary search. |
| `--min-quality` | `int` | `35` | Minimum JPEG/JPX quality floor during binary search. |
| `--max-passes` | `int` | `6` | Maximum search passes (including Pass 1 lossless pre-pass). |

---

## Exit Codes

- `0` — All discovered files succeeded (or were skipped due to `--collision skip`).
- `1` — No PDFs found in input paths, or one or more files failed with an error.
- `2` — Invalid CLI arguments.

---

## Practical Examples

```powershell
# 1. Inspect a PDF's byte breakdown and per-page classifications
pdf-compressor analyze book.pdf

# 2. Export analysis as JSON for scripting
pdf-compressor analyze book.pdf --json | Out-File breakdown.json

# 3. Acrobat-Style Maximum Compression for a scanned book (Auto 1-bit + JPX photos)
pdf-compressor compress book.pdf -o book_small.pdf --preset acrobat-max --mono-codec auto --binarize auto --despeckle --photo-codec jpx --photo-dpi 150

# 4. Archival 100% lossless CCITT Group 4 across a directory tree (PDF 1.3 compatible)
pdf-compressor compress .\scans\ -o .\scans_out\ --recursive --preset acrobat-max --mono-codec ccitt --pdf-version 1.3

# 5. Compress a report to land under 5 MB without dropping below 96 DPI / Q45
pdf-compressor compress report.pdf --target-size 5.0 --min-dpi 96 --min-quality 45

# 6. Lossless structural & stream optimization with zero visual loss
pdf-compressor compress slides.pdf --preset lossless

# 7. Use an exported custom GUI preset JSON with 4 parallel workers
pdf-compressor compress .\inbox\ -o .\compressed\ --preset .\my_preset.json --workers 4
```
