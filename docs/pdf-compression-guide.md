# Understanding PDF Compression: Engines, Methods & Content Strategies

This guide explains how PDF files store data, why they become large, how different compression engines and codecs work, and which strategy produces the best quality-to-size ratio for each kind of document.

> **Looking for exact preset tables or algorithm parameters?** See [Compression Pipeline & Presets](compression-pipeline.md).  
> **Looking for GUI controls or CLI flags?** See the [Desktop GUI User Guide](user-guide.md) and [CLI Reference](cli-reference.md).

---

## 1. Anatomy of a PDF & Why Files Get Bloated

A PDF is not a single flat image or text document—it is a **container and object graph** made up of indirect objects (dictionaries, arrays, and compressed binary streams) linked by a cross-reference (`xref`) table. A typical PDF stores several distinct categories of data:

- **Raster Image XObjects**: Bitmaps embedded inside pages (photographs, screenshots, or full-page scans). In most bloated PDFs, images account for **70%–98%** of the total file size.
- **Content Streams**: Sequences of drawing operators that place vector text, lines, Bézier curves, shading, and images on each page.
- **Embedded Font Programs**: TrueType, OpenType/CFF, Type 1, or CID font binaries embedded so the document renders identically on every machine.
- **Transparency & Alpha Masks (`/SMask`)**: Separate grayscale raster streams controlling per-pixel opacity.
- **Color Profiles (`/ICCBased`, `/OutputIntents`)**: Embedded ICC lookup tables defining CMYK or calibrated RGB color reproduction.
- **Structural & Application Metadata**: Bookmarks, links, forms, XMP metadata, page thumbnails, accessibility tag trees (`/StructTreeRoot`), Optional Content Groups (OCG layers), private editor data (`/PieceInfo` saved by Illustrator, InDesign, or Photoshop), and **incremental update history** from repeated "Save" operations.

### Common Causes of Unexpected PDF Bloat

1. **Full-page RGB scans of black-and-white text**: Scanning a 300-page paperback as 24-bit color JPEG at 300 DPI easily produces a 300 MB file when the actual text information fits in 3–8 MB as 1-bit monochrome.
2. **Oversized or uncropped embedded images**: Dropping a 12-megapixel camera photo (4000×3000 px) into a 2-inch box in a slide or report yields an effective resolution of 2000 DPI—more than 10× higher than needed for screen or standard print. Often, cropped layout frames still embed the hidden off-page pixels.
3. **Wrong codec for the image type**: Saving screenshots or charts as JPEG creates fuzzy artifacts while remaining large; saving photographs as lossless Flate (ZIP) balloons file size 10×–20× compared to JPEG or JPEG 2000.
4. **Unsubstituted or duplicated fonts**: Embedding complete Unicode or CJK font families (5–25 MB each), or merging separately exported PDF chapters that each carry a separate copy of the same font.
5. **Invisible OCR font payloads**: Many OCR engines attach a full glyph outline font to invisible searchable text (`3 Tr`) even though those glyph shapes are never painted on screen.
6. **Private editing data & unoptimized structure**: Illustrator/Photoshop `/PieceInfo` round-trip blobs, uncompressed streams, PDF 1.4 cross-reference tables without object streams, and duplicate image/ICC streams repeated on every page (such as a company logo or header graphic).

> **Tip — Always inspect before compressing:** Run `pdf-compressor analyze file.pdf` or open the **Before/After Inspector → Size Breakdown** tab first. Compressing images will barely change a PDF whose bytes are mostly embedded fonts or `/PieceInfo` editor metadata.

---

## 2. Scanned vs. Born-Digital PDFs

The single most important distinction in PDF compression is whether a page is **born-digital**, **scanned**, or **a hybrid of both**. Choosing the wrong strategy across this boundary is the #1 cause of either disappointing compression or ruined readability.

| Dimension | Born-Digital PDF | Scanned (Image-Only) PDF | OCR'd Scanned PDF | Hybrid / Mixed PDF |
|---|---|---|---|---|
| **Origin** | Exported directly from Word, LaTeX, InDesign, PowerPoint, Chrome, CAD | Digitized from paper via scanner or phone camera | Scanned image + invisible searchable text layer (`3 Tr`) | Born-digital pages mixed with scanned pages (e.g., signed contracts, appendices) |
| **How text is stored** | **Vector text** (character codes + mathematical font outlines) | **Pixels** baked into a full-page raster image | **Pixels** (visible) + invisible **vector text** (`3 Tr`) aligned behind/over them | Vector on born-digital pages; pixels on scanned pages |
| **Sharpness when zoomed** | Infinite (curves re-rasterize crisply at any zoom) | Limited by scan DPI and image codec | Limited by scan DPI and image codec | Varies per page |
| **Typical size bottleneck** | Embedded photos, unsubsetted fonts, duplicate assets, `/PieceInfo`, dense vector paths | Full-page 24-bit color/gray scans stored as JPEG or Flate | Same as scanned + sometimes bloated invisible OCR font files | Usually dominated by the scanned pages |
| **Core compression strategy** | **Never rasterize**; subset fonts, compact/dedup structure, and optimize embedded raster XObjects in-place | Classify each page → 1-bit JBIG2/CCITT for text, MRC for mixed text+color, JPX/JPEG for photos | Same as scanned, while **preserving `BT...ET` OCR streams**, avoiding destructive deskew, and zeroing invisible OCR font binaries | **Page-level classification** (`Acrobat-Style Maximum Hybrid`) so each page gets its own optimal pipeline |

### Why You Should Almost Never Rasterize a Born-Digital Page

Converting a born-digital page to a bitmap ("Print to Image PDF" or enabling *Force rasterize vector pages*) is almost always counterproductive:

- **Larger files**: A full page of born-digital vector text typically takes **2–10 KB** of content stream data. Rasterizing that same page at 300 DPI turns it into a **50–500 KB** image.
- **Worse quality**: Crisp mathematical font curves and hairline diagrams become fixed-resolution pixels with anti-aliasing blur or JPEG ringing.
- **Lost interactivity**: Searchability, copy/paste, hyperlinks, and accessibility structure are destroyed unless reconstructed with OCR.

The rare exception is a **pathological vector bomb**—for example, a CAD blueprint or GIS map containing millions of tiny overlapping shading triangles on a single page that takes 20 MB of vector operators and stalls PDF viewers. In those isolated cases, selectively rasterizing *only* the problematic page can shrink the file and speed up rendering.

---

## 3. Compression Engines: Architectural Approaches & Trade-Offs

Not all PDF compressors work the same way. Across the PDF ecosystem—and within PDF Compressor—engines fall into three primary architectures, plus hybrid orchestration modes.

### 3.1 Re-Distillation / Interpreter Engines (Ghostscript `pdfwrite`, Adobe Distiller)

**How they work:** A distillation engine runs a full PostScript/PDF graphics interpreter over every page, executes all drawing commands, resolves color spaces and fonts, and writes a brand-new PDF from scratch.

- **Strengths**:
  - Mature, thorough **font subsetting and font merging** across concatenated documents.
  - Reliable **color-space conversion** (e.g., CMYK → sRGB or Grayscale) across both images and vector paint operators.
  - Normalizes quirky, malformed, or verbose producer PDFs into clean, uniform page streams.
  - Predictable standard downsampling (`Bicubic`, `Average`, `Subsample`) and JPEG recompression.
- **Limitations**:
  - Because it rewrites the entire graphics stream, subtle edge cases can arise with complex transparency blending, custom overprint, or certain interactive/structural metadata.
  - Does **not** classify scanned pages into text vs. photo vs. mixed MRC layers, nor does it encode multi-page `JBIG2Globals` dictionaries.
  - Ghostscript `pdfwrite` does not perform per-XObject JPEG vs. `/Indexed` Flate shootouts or OpenJPEG `/JPXDecode` encoding (PDF Compressor automatically routes those to its Python engine).

### 3.2 In-Place Object-Graph Optimizers (`pikepdf` / QPDF + PyMuPDF + Pillow)

**How they work:** Instead of re-interpreting vector graphics, an object-graph optimizer parses the PDF's dictionary/stream structure directly, leaves vector drawing operators intact, and surgically optimizes individual objects in place.

- **Strengths**:
  - **100% vector-safe and lossless-capable**: Vector text, curves, bookmarks, links, page labels, forms, and OCR streams remain structurally faithful.
  - Supports **pure lossless optimization** (PDF 1.5+ object streams, Flate level-9 / Zopfli recompression, SHA-256 XObject/font/ICC deduplication, lossless JPEG EXIF/APPn stripping + MozJPEG Huffman packing, opaque `/SMask` removal).
  - Enables **modern, content-aware image codecs** per XObject: progressive JPEG (`4:4:4` vs. `4:2:0`), JPEG 2000 (`/JPXDecode`), 4/8-bit `/Indexed` PNG-Predictor-15 Flate shootouts for UI/screenshots, ICC-accurate CMYK→sRGB via `ImageCms`, off-page pixel cropping, and fast perceptual **SSIM quality floors**.
  - Pairs cleanly with **PyMuPDF native font subsetting** and **zero-byte invisible `3 Tr` OCR font stripping**.
  - Zero external binary dependencies.
- **Limitations**:
  - Operates on images as they exist in the PDF; by itself it does not separate a scanned compound page into separate text and background layers or run multi-page JBIG2 symbol compression.

### 3.3 Hybrid Page-Aware & MRC Engines (Acrobat-Style Maximum Hybrid)

**How they work:** A hybrid engine inspects and **classifies every page individually** before choosing a pipeline:

1. **Born-Digital Vector Pages** → Stay 100% vector; only embedded raster XObjects are optimized in-place via the content-aware Python image pipeline.
2. **Scanned Text Pages** → Cleaned (de-yellowing, margin/punch-hole removal, despeckle, optional kFill stroke smoothing, OCR-safe deskew), binarized at high resolution (default 300 DPI) to 1-bit monochrome, and compressed with **multi-page JBIG2 (`JBIG2Globals`)** or **CCITT Group 4**.
3. **Mixed Scanned Pages (Text + Color/Photos)** → Decomposed via **Hybrid 2/3-Layer MRC** (crisp 300 DPI 1-bit text mask over a 120 DPI text-inpainted JPX/JPEG background, plus a 100 DPI foreground layer when colored stamps/ink are present) or **ROI Photo Cutouts** (300 DPI 1-bit base + tight-cropped 150 DPI photo regions).
4. **Scanned Photo Pages (Color or Halftone Grayscale)** → Preserved as continuous-tone 150 DPI **JPEG 2000 (`/JPXDecode`)** or progressive JPEG rather than degraded by 1-bit thresholding.
5. **Final Structural Pass** → Preserves invisible `3 Tr` OCR text, bookmarks, page labels, and links; strips invisible OCR font binaries; deduplicates shared assets; and writes compact PDF 1.5+ object streams.

- **Strengths**:
  - Achieves **5×–30× compression** on scanned books and mixed documents—often rivaling or beating Adobe Acrobat Pro—while making text *more* legible than low-quality JPEG.
  - Handles hybrid PDFs (born-digital + scanned pages in one file) seamlessly without manual splitting.
- **Trade-offs**:
  - Scanned pages undergo classification and binarization/decomposition, so tuning **Halftone & Photo Protection**, **Darkness / Bleed Bias**, or **JBIG2 Mode** (and spot-checking in the live Inspector) pays off on tricky archival scans.

### Engine Comparison in PDF Compressor

| Engine | Best For | External Tools Used | Vector Safety | Lossless Mode | 1-Bit JBIG2 / CCITT & MRC |
|---|---|---|---|---|---|
| **`Python` (`pikepdf` + PyMuPDF + Pillow)** | Lossless optimization, born-digital docs with screenshots/diagrams, JPEG 2000, SSIM-guarded compression | None (optional `zopfli`, `mozjpeg`) | Native (in-place) | Yes (zero visual loss) | Embedded XObjects only |
| **`Ghostscript` (`pdfwrite`)** | Born-digital PDFs with heavy/messy fonts, CMYK→sRGB print normalization, standard JPEG downsampling | `gswin64c.exe` (falls back to Python) | Re-distilled | Flate only (re-distilled) | No |
| **`Auto` (Ghostscript / Python)** | General-purpose standard presets (`Print`, `Ebook`, `Web`, `Max Standard`) | Uses Ghostscript for JPEG+fonts when available; Python for lossless, JPX, Indexed | High | Routes to Python | No |
| **`Acrobat-Style Maximum Hybrid`** | Scanned books, OCR'd scans, mixed text+color scans, hybrid born-digital+scanned PDFs, maximum size reduction | Optional `jbig2.exe` (falls back losslessly to CCITT G4) | Native (never rasterizes vector pages) | Vector/structural lossless; scan pipeline is adaptive | **Yes (Full)** |

> **Target File-Size Mode** works on top of whichever engine you choose: it always runs a pure **Lossless Pass 1** first (stopping immediately if lossless already meets your MB target), then performs a monotonic quality/DPI binary search clamped to your configured quality floor.

---

## 4. The Four Levels of PDF Compression

Every PDF compression technique belongs to one of four progressively stronger levels:

```mermaid
flowchart LR
    L1["1. Structural & Stream<br/>(100% Lossless)"] --> L2["2. Visual-Lossless Media<br/>(0 Visual Change)"]
    L2 --> L3["3. Lossy Raster Optimization<br/>(DPI, Color Space, Codecs)"]
    L3 --> L4["4. Page Decomposition<br/>(Binarization, JBIG2, MRC)"]
```

1. **Structural & Stream Optimization (100% Lossless)**
   - **PDF 1.5+ Object Streams (`/ObjStm`) & Cross-Reference Streams**: Older PDFs (1.4 and earlier) store thousands of small object dictionaries and the `xref` table as uncompressed ASCII text. Packing them into compressed object streams eliminates structural bloat.
   - **Flate Level 9 / Zopfli Recompression**: Re-deflating all `/FlateDecode` streams (preserving `/Predictor` parameters) using maximum zlib effort or Zopfli yields 3%–12% tighter streams with identical decoded bytes.
   - **Resource Deduplication**: Hashing Image XObjects, Font streams, and ICC color profiles (SHA-256) so repeated logos, watermarks, headers, and profiles are stored once and referenced everywhere.
   - **Dead-Weight Removal**: Garbage-collecting unreferenced orphan objects, pruning unused per-page `/Resources`, discarding incremental save history, and stripping non-essential bloat (`/PieceInfo` editor data, embedded page thumbnails, optional XMP metadata, unused `/StructTreeRoot` accessibility trees, hidden `OFF` OCG layers, redundant `/OutputIntents`).
   - **Linearization (Fast Web View) Trade-Off**: Linearization reorders objects so page 1 streams first over HTTP, which is great for web-hosted PDFs, but adds a small hint-table overhead. Disable linearization when chasing the absolute smallest archival or email file size.
2. **Visual-Lossless Media Optimization (Zero Perceived Loss)**
   - Losslessly stripping JPEG `COM` and `APP1`/`APP3`–`APP13` segments (camera EXIF, Photoshop thumbnails, XMP) while keeping JFIF, ICC, Adobe CMYK, and entropy-coded pixel data intact—optionally optimizing JPEG Huffman tables (MozJPEG).
   - Deleting 100%-opaque `/SMask` alpha streams and losslessly compressing binary masks with CCITT Group 4.
   - Cropping invisible off-page image pixels hidden outside the page `CropBox`/`MediaBox`.
   - Re-encoding uncompressed or Flate-encoded 1-bit scans directly with lossless CCITT Group 4 or lossless JBIG2.
3. **Lossy Raster Optimization**
   - Downsampling oversized images to match the target viewing medium (print vs. screen), converting color spaces (CMYK→sRGB, RGB→Grayscale), and applying perceptual codecs (JPEG, JPEG 2000, quantized Indexed Flate) optionally guarded by an **SSIM quality floor**.
4. **Content-Aware Page Decomposition (Scanned Pages)**
   - Thresholding clean text scans to 1-bit monochrome (300 DPI) for JBIG2 or CCITT Group 4, and splitting compound pages into **MRC layers** or **ROI photo cutouts**.

---

## 5. Methods for Compressing Images

Because raster graphics dominate most PDF file sizes, understanding how image compression decisions interact is essential.

### 5.1 Resolution, Downsampling Thresholds & Resampling Filters

- **Effective DPI**: What matters is not an image's raw pixel count, but its **rendered DPI** (`pixel_width / drawn_width_in_inches`). A 1200×900 image drawn 4 inches wide is 300 DPI; drawn 1 inch wide, it is 1200 DPI.
- **Downsample Thresholds**: Avoid re-sampling an image that is already close to your target DPI (e.g., resampling a 165 DPI JPEG down to 150 DPI degrades sharpness for negligible byte savings). Using a **1.5× threshold** (such as `150 DPI` when above `225 DPI`) ensures only genuinely oversized images are resized.
- **Practical DPI Targets**:
  - **300 DPI (Color/Gray) / 600 DPI (1-Bit)**: Commercial printing and archival prepress.
  - **150 DPI (Color/Gray) / 300 DPI (1-Bit)**: E-books, tablets, office laser printing, and general reading—the sweet spot for most documents.
  - **96–120 DPI (Color/Gray) / 200–300 DPI (1-Bit)**: Screen-only viewing, web downloads, and email attachments.
  - **100–120 DPI (MRC Background) + 300 DPI (MRC Text Mask)**: Compound scans—human vision needs high resolution for sharp black text edges, not for smooth paper tint or background shading.
- **Resampling Filters**:
  - **Bicubic**: Smooth tonal interpolation; best default for photographs and continuous-tone graphics.
  - **Average (Box)**: Averages pixel blocks; reduces aliasing and moiré shimmer when shrinking halftone scans or fine patterns.
  - **Subsample (Nearest-Neighbor)**: Fastest and introduces no intermediate grays, but can cause jagged edges; rarely preferred for photos.
- **Off-Page Pixel Cropping**: Layout tools often mask or bleed images far outside the visible page box. Trimming hidden pixels outside `CropBox`/`MediaBox` (with a small bleed margin) reduces image bytes *without lowering visible DPI at all*.

### 5.2 Color Space Reduction

Each color channel adds proportional raw data and compression entropy:

- **CMYK (4 channels) → sRGB (3 channels)**: Immediately cuts raw pixel data by **25%** and removes heavy CMYK ICC profiles. Converting via ICC color management (`ImageCms`) preserves accurate screen appearance, unlike naive linear math that shifts reds and blues. Keep CMYK only for commercial offset printing.
- **RGB (3 channels) → Grayscale (`DeviceGray`, 1 channel)**: Cuts raw pixel data by **67%**. Ideal when color carries no meaning (black-and-white scans saved as RGB, monochrome handouts). PDF Compressor also offers an optional neutral-RGB auto-demotion check for grayscale images accidentally stored in 3-channel RGB.
- **Grayscale / RGB → 1-Bit Monochrome (1 bit/pixel)**: Cuts raw pixel data by **8× vs. grayscale** and **24× vs. RGB** *before* entropy coding—the foundation of high-ratio text scan compression.

### 5.3 Continuous-Tone Image Codecs: JPEG vs. JPEG 2000

| Codec | PDF Filter | Underlying Method | Strengths | Weaknesses / Best Use |
|---|---|---|---|---|
| **JPEG** | `/DCTDecode` | 8×8 Discrete Cosine Transform + quantization + Huffman | Universal (PDF 1.1+), fast decode, progressive scans & optimized Huffman tables shrink size further. Use `4:4:4` chroma for Q≥90 or sharp graphics; `4:2:0` for photos. | Produces blocky artifacts and "mosquito noise" ringing around sharp text, thin lines, and flat UI backgrounds. **Best for general photographs.** |
| **JPEG 2000** | `/JPXDecode` | Discrete Wavelet Transform (DWT) | No 8×8 block boundaries; much smoother, cleaner detail retention at low bitrates/DPIs; supports both lossy (PSNR dB) and mathematically lossless modes. | Requires PDF 1.5+; slightly slower CPU decode than JPEG. **Best for 120–150 DPI scanned photos and MRC background layers.** |

### 5.4 Flat Graphics, Screenshots & Diagrams: Flate & Indexed Palettes

Photographs have smooth gradients and subtle noise, which JPEG exploits. **Screenshots, software UI captures, bar charts, logos, and presentation diagrams** are the opposite: they have razor-sharp 1-pixel edges and large regions of exact flat color.

- **Flate with PNG Predictors (`/FlateDecode` + `/Predictor 15`)**: Applies per-row differential prediction (Sub, Up, Average, Paeth) before Deflate/Zopfli. Completely lossless and dramatically cleaner than JPEG on sharp graphics.
- **Indexed Palette Flate (`/Indexed` 4-bit or 8-bit + `/Predictor 15`)**: When a screenshot or diagram uses ≤ 256 colors (or quantizes cleanly from a flat-dominant graphic), storing a compact color palette plus 4-bit or 8-bit indices compressed with PNG-Predictor-15 Flate often produces a file **smaller than JPEG** with crisp, artifact-free text and edges.
- **Automatic Shootout**: PDF Compressor's `Auto` image codec profiles each embedded XObject's unique color count and flat-pixel ratio, races Progressive JPEG against Indexed Flate, and writes whichever stream is strictly smaller (never replacing an image if the original stream is already smaller).

### 5.5 1-Bit Monochrome Codecs: CCITT Group 4 vs. JBIG2

Once a scanned text page is cleanly binarized to 1-bit black-and-white (typically at **300 DPI**), two PDF-native codecs dominate:

- **CCITT Group 4 (`/CCITTFaxDecode`, `/K -1`)**:
  - Uses 2D Modified Modified READ (MMR) coding to encode edges relative to the previous scanline.
  - **100% mathematically lossless**—every single pixel decodes identically to the binarized input.
  - **Universal compatibility** (PDF 1.2+, every viewer and archival standard).
  - Beats JBIG2 on **single-page documents** and **sparse line art / schematics / CAD scans**, where JBIG2's dictionary overhead outweighs symbol reuse.
- **JBIG2 (`/JBIG2Decode`, PDF 1.4+)**:
  - Uses context-based arithmetic coding and, crucially, **symbol dictionary coding**: it segments connected components (letters, digits, punctuation), builds a shared dictionary (`JBIG2Globals`) across chunks of pages (e.g., 75 pages at a time), and encodes each occurrence on a page as a tiny `(symbol_id, dx, dy)` reference.
  - On multi-page scanned books, JBIG2 typically achieves **2×–5× smaller files than CCITT Group 4**—often shrinking a 300 DPI page of dense book text to **5–15 KB**.

#### Critical Trade-Off: JBIG2 Fidelity Modes & Character Substitution

JBIG2 is famous for both its extraordinary compression and a well-documented hazard in **aggressive lossy mode** (the infamous Xerox copier bug): if the symbol-matching similarity threshold is too loose, a slightly smudged `6` can be matched to an `8`, or an `e` to a `c`, silently altering numbers or letters while looking visually crisp!

PDF Compressor addresses this with three explicit JBIG2 modes:

1. **Lossless (`LOSSLESS`)**: Uses generic coding or symbol matching with **lossless refinement (`-s -r`)**, storing exact pixel-difference residuals for every glyph. **Zero character substitution is possible.**
2. **Safe High-Threshold Symbol (`SAFE_SYMBOL`, default in Acrobat-Max)**: Requires a very high similarity threshold (`0.90`–`0.98`, default `0.92`) before merging two glyphs into one shared symbol. Delivers strong multi-page compression while guarding against digit/letter swaps.
3. **Lossy Symbol + Multi-Page `JBIG2Globals` (`LOSSY_GLOBALS`)**: Uses an aggressive threshold (`0.85`) for maximum shrinkage on casual reading scans where absolute character-for-character fidelity is less critical than minimal file size.

> **Rule of thumb:** For **financial statements, tax records, invoices, contracts, medical charts, or engineering specs**, always use **CCITT Group 4** or **JBIG2 Lossless**—never lossy symbol matching.

### 5.6 Binarization & Scan Preprocessing (Why Cleanup Improves Compression)

Before 1-bit encoding, raw scans usually contain yellowed paper tint, book-spine gutter shadows, show-through from the reverse page, dark scanner lid borders, binder punch holes, and stray 1–3 px dust specks. Every stray speck interrupts CCITT run lengths and creates junk entries in a JBIG2 symbol dictionary.

Key preprocessing steps directly improve both legibility and compression ratio:

- **Background Normalization / De-yellowing**: Divides out global paper tint and coarse uneven lighting so aged paper becomes uniform white.
- **Adaptive vs. Global Thresholding**:
  - **Otsu (Global)**: Finds one optimal luminance cutoff for the entire page; fast and clean on evenly lit office scans.
  - **Sauvola (Local Adaptive)**: Computes a local mean and standard deviation window around every pixel ($T(x, y) = \mu \cdot (1 + k \cdot (\sigma / R - 1))$), rescuing text trapped inside dark spine shadows or stained paper.
  - **Fixed Threshold + Darkness / Bleed Bias**: Useful when tuning faint pencil/carbon scans (darker bias) or thin paper with heavy reverse-side bleed-through (lighter bias).
- **Margin & Punch-Hole Cleanup**: Strips solid black scanner edges and binder holes separated from body text by a clean margin.
- **Auto-Despeckle & Topology-Preserving Stroke Smoothing (kFill)**: Removes isolated 1–3 px scanner dust and smooths 1-px stair-step notches along glyph edges without erasing punctuation dots or thinning 1-px hairlines—making glyph shapes more consistent for JBIG2 and CCITT.
- **OCR-Safe Auto-Deskew**: Straightens tilted scans (improving horizontal scanline coherence), while **automatically skipping pages that already have invisible OCR text** so selectable text boxes never drift out of alignment with the visible letters.

### 5.7 Transparency & Soft Masks (`/SMask`)

PDF images with transparency store a second grayscale stream in `/SMask`. Many exporters attach a full-resolution `/SMask` even when every pixel is 100% opaque, or store a simple cutout mask as uncompressed 8-bit data:

- **100%-opaque `/SMask`**: Delete completely (zero visual change, immediate savings).
- **Purely binary `{0, 255}` mask**: Re-encode as 1-bit CCITT Group 4 (often 10×–30× smaller).
- **Continuous-tone feathered alpha**: Downsample to match the base image and compress with PNG-Predictor-15 Flate.

### 5.8 Mixed Raster Content (MRC) & ROI Photo Cutouts

What happens when a scanned page contains **both sharp black text and color photos, charts, or red ink stamps**?

- Encoding the whole page as **JPEG** blurs the text and adds ugly ringing unless quality and DPI are kept very high (huge file).
- Encoding the whole page as **1-bit JBIG2/CCITT** destroys the color and turns photographs into unrecognizable black-and-white blobs.

**MRC (Mixed Raster Content)** solves this by splitting the page into specialized layers natively inside PDF:

```mermaid
flowchart TD
    Scan["Compound Scanned Page<br/>(Text + Color/Photos)"] --> Mode{"Layout Analysis"}
    Mode -- "Compact photo boxes<br/>+ neutral dark text" --> ROI["ROI Photo Cutout<br/>• 300 DPI 1-bit text base (JBIG2/CCITT)<br/>• 1–3 tight-cropped 150 DPI photo XObjects"]
    Mode -- "General colored/shaded<br/>mixed page" --> MRC["Hybrid 2/3-Layer MRC<br/>• 120 DPI inpainted JPX/JPEG Background<br/>• 300 DPI 1-bit Text Mask (shared JBIG2Globals)<br/>• Zero-byte color operator (2-layer) OR<br/>  100 DPI Foreground for colored ink/stamps (3-layer)"]
```

- **2-Layer MRC**: A 300 DPI 1-bit `/ImageMask` (sharing the same multi-page `JBIG2Globals` dictionary as pure text pages!) painted with a single zero-byte PDF color operator (`r g b rg`) on top of a **120 DPI text-inpainted background** (where masked text holes are smoothly filled from surrounding paper pixels so JPEG/JPX doesn't waste bits or create halos around letter edges).
- **3-Layer MRC**: Automatically adds a **100 DPI foreground image** masked by the 300 DPI text mask whenever masked strokes contain color (red stamps, blue signatures, highlighted headings).
- **ROI Photo Cutouts**: When photos sit in 1–3 clean rectangular boxes surrounded by neutral dark text, placing tight-cropped 150 DPI photo overlays over a 300 DPI 1-bit base avoids encoding a full-page background layer at all.

---

## 6. Vector Text & Methods for Compressing Text and Vector Graphics

### 6.1 How Vector Text Works in PDF

In a born-digital PDF, text is stored as **instructions + mathematical outlines**, not pixels:

1. **Page Content Stream**: Compact PDF operators enter a text block (`BT`), pick a font and point size (`/F1 10.5 Tf`), set position (`72 720 Td`), and emit character codes with optional kerning offsets (`[(Compres) -15 (sion)] TJ`), then end the block (`ET`).
2. **Font Dictionary & Encoding / `/ToUnicode` CMap**: Maps character codes to glyph IDs (for rendering) and to Unicode code points (for search, copy/paste, and screen readers).
3. **Embedded Font Program (`/FontFile`, `/FontFile2`, `/FontFile3`)**: Contains the actual vector curve definitions—cubic Bézier curves for Type 1 / CFF / OpenType, or quadratic Bézier curves for TrueType—so every glyph renders razor-sharp at 72 DPI on a phone or 2400 DPI on an offset press.

Because a single glyph curve for `"e"` is defined once and referenced hundreds of times per page by a 1-byte or 2-byte character code, **vector text is already astonishingly compact**—often 10×–100× smaller than an equivalent raster scan.

### 6.2 Why Text-Heavy PDFs Still Bloat—and How to Compress Them

When a born-digital text PDF is unexpectedly large (megabytes instead of tens of kilobytes), one of six mechanisms is usually responsible:

1. **Unsubstituted Embedded Fonts → Fix: Font Subsetting**
   - A full TrueType/OpenType font can contain 1,000 to 65,000 glyphs (especially international/CJK fonts like Arial Unicode MS, Noto Sans CJK, or Source Han). A 5-page contract might use only 75 distinct glyphs.
   - **Font subsetting** removes every unused glyph outline and updates glyph tables, renaming the subset with a standard 6-letter tag (e.g., `ABCDEF+TimesNewRoman`). This routinely cuts font overhead by **80%–98%** with **zero visual change** (the only trade-off is that editing the PDF later to type brand-new characters requires the font to be installed locally).
   - Both **Ghostscript (`-dSubsetFonts=true`)** and **PyMuPDF (`doc.subset_fonts()`, used by PDF Compressor's Python and Acrobat-Max engines)** perform native font subsetting.

2. **Duplicate Font Subsets & Resources → Fix: Stream Deduplication & Merging**
   - Concatenating 20 PDFs exported separately often embeds 20 identical copies of the same fonts or standard graphics.
   - SHA-256 stream deduplication collapses identical font and resource streams immediately; Ghostscript distillation can also re-merge fragmented subsets across pages.

3. **Invisible `3 Tr` OCR Font Binaries → Fix: Zero-Byte OCR Font Stripping**
   - Searchable scanned PDFs store OCR text using PDF text rendering mode `3 Tr` (*neither fill nor stroke*—completely invisible). Yet many OCR pipelines still embed a full TrueType or CID font binary (`/FontFile2`/`/FontFile3`, sometimes hundreds of KB to several MB) solely for character advance widths.
   - PDF Compressor traces every page's graphics state (`q`/`Q`, `Tr`, `Tf`, text-show operators, and nested Form XObjects while safeguarding AcroForm `/DR` and annotation `/AP` fonts). For any font used **exclusively** in invisible `3 Tr` mode, it strips the embedded `/FontFile*` glyph outline stream while keeping `/ToUnicode`, `/Encoding`, `/Widths`/`/W`, and `/FontDescriptor` intact.
   - Result: **100% intact search, selection, and copy/paste at zero font-stream bytes.**

4. **Uncompressed or Weakly Compressed Content Streams → Fix: Flate Level-9 / Zopfli + Object Streams**
   - Text operators (`BT`, `Tf`, `Td`, `TJ`) and repeated phrasing are highly redundant ASCII/byte sequences that respond exceptionally well to Deflate compression.
   - Recompressing content streams with zlib Level 9 or **Zopfli** and enabling **PDF 1.5+ object streams (`/ObjStm`)** squeezes every remaining structural byte out of text-heavy PDFs with zero loss.

5. **Over-Precise Vector Paths (CAD, GIS, Scientific Plots) → Fix: Vector Coordinate Compaction**
   - Plotting libraries (Matplotlib, R, AutoCAD, Illustrator) frequently emit 5–6 decimal places for millions of vector path vertices (`m`, `l`, `c`, `v`, `y`, `re`). One PDF point is `1/72` inch, so `0.00001 pt` is **3.5 nanometers**—thousands of times smaller than a physical pixel or printer dot.
   - Quantizing path coordinates to **`0.01 pt`** (`1/7200` inch) is visually indistinguishable even at commercial print resolution while making coordinates far shorter and much more compressible under Flate.

6. **Outlined Text ("Text Converted to Curves")**
   - Some graphic designers or legacy print drivers convert vector text into raw Bézier drawing paths (`m`/`l`/`c`/`f`) so no font needs to be embedded. Every single `"e"` on the page now repeats all its Bézier control points instead of a 1-byte glyph index, inflating file size **10×–50×** and destroying text searchability.
   - *Best practice*: Avoid outlining text when exporting PDFs; embed subsetted fonts instead. On an already-outlined PDF, vector coordinate compaction + Zopfli Flate + object streams will recover meaningful space losslessly.

---

## 7. What Works Best by Content Type (Decision Matrix)

Use this matrix to match your document type to the best compression approach and PDF Compressor settings:

| Document / Content Type | Dominant Byte Consumer | Best Compression Strategy | Recommended PDF Compressor Preset / Settings |
|---|---|---|---|
| **Born-digital text docs** (LaTeX papers, Word reports, legal briefs, e-books with minimal images) | Embedded fonts, content streams, structure, metadata | Preserve all vector text; subset & dedup fonts; level-9/Zopfli Flate + PDF 1.5+ object streams; strip `/PieceInfo` & thumbnails. | **`Lossless Optimize`** (for zero change) or **`Ebook / Balanced`** (if a few large images exist). |
| **Slide decks, technical manuals & UI docs** (born-digital text + screenshots, charts, diagrams) | Embedded PNG/JPEG screenshots & uncropped graphics | Keep vector text untouched; optimize embedded rasters with **Indexed Flate vs. JPEG shootout** (avoids JPEG ringing on UI text); crop off-page pixels; optimize `/SMask`. | **`Acrobat-Style Maximum`** or **`Python` engine** with `Image Codec = Auto` (`150 DPI`, Q70–80). |
| **Photo-heavy brochures, portfolios & CMYK print proofs** (for screen/email sharing) | High-DPI CMYK photos, ICC profiles | Convert CMYK → sRGB (ICC-accurate); downsample photos to `150 DPI` (threshold `225`) with `Bicubic`; progressive JPEG or JPEG 2000; optional SSIM floor (`0.95–0.97`). | **`Ebook / Balanced`** (screen/reading) or **`Web / Screen`** (email); keep **`Print / Prepress`** (`300 DPI`, Q90, Original color) if going to commercial print. |
| **CAD blueprints, GIS maps & dense vector plots** | Millions of high-precision vector path coordinates | Never rasterize normal vector drawings; enable **Vector Coordinate Compaction (`0.01 pt`)**, Flate/Zopfli stream recompression, hidden OCG layer pruning, and object streams. | **`Python` engine** or **`Acrobat-Style Maximum`** with *Vector coordinate compaction* enabled (only consider per-page rasterization if a single map page is a multi-million-path viewer-stalling bomb). |
| **Pure black-and-white / yellowed scanned books & articles** (with or without OCR) | Full-page RGB/gray scans + invisible OCR fonts | Classify as scanned text → de-yellow & normalize background → 300 DPI adaptive Sauvola/Otsu binarization → despeckle + kFill smoothing → **JBIG2 (`Safe Symbol`)** with multi-page `JBIG2Globals` → zero invisible `3 Tr` OCR fonts. | **`Acrobat-Style Maximum`** (`Mono Codec = Auto` or `JBIG2`, `JBIG2 Mode = Safe Symbol`, `Text DPI = 300`). |
| **Scanned invoices, legal contracts, tax, medical & financial records** | Full-page scans where **exact digit fidelity is mandatory** | Same 300 DPI scan cleanup + 1-bit binarization, but **forbid lossy JBIG2 symbol matching** so digits (`6`/`8`, `3`/`5`) can never be substituted. | **`Acrobat-Style Maximum`** with **`1-Bit Codec = CCITT Group 4 Only`** (100% lossless, PDF 1.2+ compatible) or **`JBIG2 = Lossless`**. |
| **Mixed scanned documents** (forms with red stamps/blue signatures, highlighted textbooks, articles with photos) | Full-page color/gray scans mixing text and graphics | **Hybrid 2/3-Layer MRC** or **ROI Photo Cutouts**: 300 DPI 1-bit text mask + 120 DPI inpainted JPX/JPEG background (+ 100 DPI colored foreground when needed). | **`Acrobat-Style Maximum`** with `Mixed Pages = Auto (Hybrid MRC / ROI Cutout)` and `Photo / MRC Codec = JPEG 2000`. |
| **Scanned photo albums, art books, halftone magazines** | Continuous-tone color or screened halftone photography | Protect from 1-bit binarization; compress as 150 DPI continuous-tone **JPEG 2000** (or progressive JPEG) using `Bicubic` or `Average` filter (to tame halftone moiré). | **`Acrobat-Style Maximum`** with **Halftone/Photo Protect** raised (`70%–100%`) or `1-Bit Mode = Off`, `Photo Codec = JPEG 2000`, `150 DPI`, Q70–80. |
| **Hybrid PDFs** (e.g., born-digital report + scanned signed pages at the end) | Scanned pages inflate an otherwise small born-digital file | Per-page automatic classification: leave born-digital pages 100% vector while compressing only the appended scanned pages with 1-bit/MRC. | **`Acrobat-Style Maximum`** (use the Inspector's **Per-Page / Range Overrides** if any single page needs manual forcing). |
| **Strict upload / email portal size limits** (e.g., "Must be under 5 MB") | Mixed | Start with lossless optimization; if still over budget, binary-search down to the highest DPI/quality that fits the target without breaching a readable floor. | Enable **Target File Size** mode (e.g., `5.0 MB`, `Min DPI = 96`, `Min Quality = 45`) paired with `Acrobat-Style Maximum` (for scans/hybrid) or `Auto` (for born-digital). |
| **Archival preservation & legacy PDF compatibility** | Structural bloat, uncompressed streams, redundant metadata | Zero visual loss, no PDF 1.5+ features if targeting legacy readers, lossless CCITT G4 for 1-bit scans. | **`Lossless Optimize`** (for born-digital) or **`Acrobat-Style Maximum`** with `--mono-codec ccitt --pdf-version 1.3`. |

---

## 8. Practical Workflow & Verification Tips

1. **Diagnose Before Tuning**: Open the PDF in the **Before/After Inspector** (or run `pdf-compressor analyze`) to see the byte breakdown (`Images`, `Fonts`, `Content Streams`, `Metadata`, `Structure / Other`) and automatic page classifications.
2. **Respect the Diminishing-Returns Curve**: Most visual quality loss happens when pushing JPEG quality below `50` or downsampling color images below `96 DPI`, yet switching a *scanned text* PDF from RGB JPEG to 300 DPI 1-bit JBIG2/CCITT simultaneously cuts file size by **80%–95%** *and* improves text crispness. Always fix the **representation** (codec, color space, MRC decomposition, font subsetting) before cranking down quality sliders.
3. **Spot-Check Visually with Diff & SSIM**: In the live Inspector, compare **Split Curtain** and **Diff Heatmap (`4×`/`10×`) + SSIM** on representative pages (one text page, one mixed page, one photo/diagram page), and toggle the **OCR Text Overlay** to confirm searchable text remains intact and aligned.
4. **Use Per-Page Overrides Instead of Global Compromises**: If 198 pages of a 200-page scanned book are pure text and 2 pages are faded pencil sketches that shouldn't be binarized, keep the global preset aggressive for text and override just those 2 pages to `Force Grayscale Photo` or `Force Color Photo`.
5. **Rely on Anti-Inflation Protection**: Already well-optimized PDFs (e.g., a LaTeX paper with subsetted fonts and no images) often cannot shrink further. Keep *"Keep original if compressed is larger"* enabled so an already-compact file is never replaced by a larger output.
