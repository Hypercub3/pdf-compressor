"""Data models, enums, presets, and JSON serialization for PDF Compressor."""

from __future__ import annotations

import copy
import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import Any


class EngineKind(str, Enum):
    """Compression engine selection."""

    AUTO = "auto"
    GHOSTSCRIPT = "ghostscript"
    PYTHON = "python"
    ACROBAT_MAX = "acrobat_max"


class DownsampleFilter(str, Enum):
    """Resampling filter used when downsampling raster images."""

    BICUBIC = "bicubic"
    AVERAGE = "average"
    SUBSAMPLE = "subsample"


class ImageCodec(str, Enum):
    """Image compression codec for standard pipelines."""

    AUTO = "auto"
    JPEG = "jpeg"
    JPX = "jpx"
    FLATE = "flate"
    INDEXED_FLATE = "indexed_flate"
    JBIG2 = "jbig2"


class ColorConversion(str, Enum):
    """Color space conversion strategy."""

    ORIGINAL = "original"
    SRGB = "srgb"
    GRAYSCALE = "grayscale"
    MONOCHROME = "monochrome"


class MonoConversionMode(str, Enum):
    """How scanned pages are routed to 1-bit monochrome compression."""

    AUTO = "auto"
    FORCE_ALL_SCANS = "force_all_scans"
    OFF = "off"


class BinarizeMethod(str, Enum):
    """Thresholding method for 1-bit binarization."""

    AUTO = "auto"
    SAUVOLA = "sauvola"
    OTSU = "otsu"
    FIXED = "fixed"


class MonoCodec(str, Enum):
    """1-bit monochrome image codec selection."""

    AUTO = "auto"
    JBIG2 = "jbig2"
    CCITT = "ccitt"


class JBIG2Mode(str, Enum):
    """JBIG2 encoding fidelity vs compression ratio."""

    LOSSLESS = "lossless"
    SAFE_SYMBOL = "safe_symbol"
    LOSSY_GLOBALS = "lossy_globals"


class PhotoCodec(str, Enum):
    """Codec used for continuous-tone color/grayscale photo pages in Acrobat-Max mode."""

    JPX = "jpx"
    JPEG = "jpeg"


class MixedPageMode(str, Enum):
    """How compound scanned pages (text + color/photo regions) are decomposed."""

    AUTO = "auto"
    MRC = "mrc"
    ROI_CUTOUT = "roi_cutout"
    OFF = "off"


class FormHandling(str, Enum):
    """How PDF AcroForm fields are handled."""

    KEEP = "keep"
    FLATTEN = "flatten"
    REMOVE = "remove"


class CollisionPolicy(str, Enum):
    """Action when an output file already exists."""

    AUTO_RENAME = "auto_rename"
    SKIP = "skip"
    OVERWRITE = "overwrite"


class OutputMode(str, Enum):
    """Where compressed outputs are written."""

    SAME_FOLDER = "same_folder"
    CUSTOM_DIR = "custom_dir"


class PageKind(str, Enum):
    """Automatic page content classification."""

    BORN_DIGITAL = "born_digital"
    SCANNED_TEXT = "scanned_text"
    MIXED_SCAN = "mixed_scan"
    COLOR_PHOTO = "color_photo"
    GRAYSCALE_PHOTO = "grayscale_photo"


class PageOverride(str, Enum):
    """Per-page manual processing override set by the user."""

    AUTO = "auto"
    FORCE_1BIT = "force_1bit"
    FORCE_1BIT_CCITT = "force_1bit_ccitt"
    FORCE_MRC = "force_mrc"
    FORCE_GRAYSCALE = "force_grayscale"
    FORCE_COLOR = "force_color"


class JobStatus(str, Enum):
    """Execution status of a queued PDF job."""

    QUEUED = "Queued"
    ANALYZING = "Analyzing"
    COMPRESSING = "Compressing"
    DONE = "Done"
    SKIPPED = "Skipped"
    ERROR = "Error"
    CANCELLED = "Cancelled"


@dataclass
class ImageSettings:
    """Image downsampling and recompression controls."""

    enable_downsample: bool = True
    color_dpi: int = 150
    color_threshold_dpi: int = 225
    gray_dpi: int = 150
    gray_threshold_dpi: int = 225
    mono_dpi: int = 300
    mono_threshold_dpi: int = 450
    downsample_filter: DownsampleFilter = DownsampleFilter.BICUBIC
    codec: ImageCodec = ImageCodec.AUTO
    quality: int = 75  # 1-100
    color_conversion: ColorConversion = ColorConversion.ORIGINAL
    auto_grayscale_neutral: bool = False
    optimize_smask: bool = True
    crop_clipped_images: bool = True
    lossless_jpeg_optimize: bool = True
    ssim_floor: float = 0.0  # 0.0 = off; e.g. 0.96 = perceptual SSIM auto-quality guardrail


@dataclass
class MonoBinarizationSettings:
    """1-bit monochrome binarization, JBIG2, MRC, and photo routing controls."""

    mode: MonoConversionMode = MonoConversionMode.AUTO
    text_dpi: int = 300
    binarize_method: BinarizeMethod = BinarizeMethod.AUTO
    fixed_threshold: int = 160  # 0-255
    darkness_bias: float = 0.0  # -1.0 (lighter / suppress bleed-through) to +1.0 (darker ink)
    background_normalize: bool = True
    auto_despeckle: bool = True
    clean_margins: bool = True
    stroke_smooth: bool = True
    auto_deskew: bool = False
    direct_1bit_repack: bool = True
    halftone_protection: float = 0.55  # 0.0 (aggressive 1-bit) to 1.0 (strict photo protection)
    mono_codec: MonoCodec = MonoCodec.AUTO
    jbig2_mode: JBIG2Mode = JBIG2Mode.SAFE_SYMBOL
    jbig2_threshold: float = 0.92  # 0.90-0.98 for SAFE_SYMBOL
    jbig2_chunk_size: int = 75  # pages per shared JBIG2Globals dictionary
    mixed_mode: MixedPageMode = MixedPageMode.AUTO
    mrc_bg_dpi: int = 120
    mrc_fg_dpi: int = 100
    photo_dpi: int = 150
    photo_codec: PhotoCodec = PhotoCodec.JPX
    photo_quality: int = 70  # 1-100 (mapped to OpenJPEG dB or JPEG Q)


@dataclass
class StructureSettings:
    """PDF internal structure and font optimization settings."""

    subset_fonts: bool = True
    optimize_ocr_fonts: bool = False
    compress_streams: bool = True
    use_zopfli: bool = True
    compact_vector_streams: bool = False
    prune_page_resources: bool = True
    object_streams: bool = True
    deduplicate_xobjects: bool = True
    strip_piece_info: bool = True
    remove_unused_objects: bool = True
    linearize: bool = True
    target_pdf_version: str = "1.5"


@dataclass
class CleanupSettings:
    """Metadata, privacy, and non-essential content stripping controls."""

    strip_metadata: bool = False
    strip_piece_info: bool = True
    strip_thumbnails: bool = True
    strip_annotations: bool = False
    form_handling: FormHandling = FormHandling.KEEP
    strip_bookmarks: bool = False
    strip_hyperlinks: bool = False
    strip_javascript: bool = False
    strip_attachments: bool = False
    strip_struct_tree: bool = False
    strip_hidden_layers: bool = False
    strip_output_intents: bool = False


@dataclass
class TargetSizeSettings:
    """Target file-size compression controls."""

    enabled: bool = False
    target_mb: float = 5.0
    min_dpi: int = 72
    min_quality: int = 35
    max_passes: int = 6


@dataclass
class OutputSettings:
    """File naming, directory routing, and safety controls."""

    mode: OutputMode = OutputMode.SAME_FOLDER
    suffix: str = "_compressed"
    output_dir: str = ""
    mirror_subfolders: bool = True
    collision_policy: CollisionPolicy = CollisionPolicy.AUTO_RENAME
    keep_original_if_larger: bool = True


@dataclass
class ToolPaths:
    """User-overridable paths to external CLI binaries."""

    ghostscript_path: str = ""
    jbig2enc_path: str = ""


@dataclass
class CompressionSettings:
    """Complete compression configuration passed to the core engine."""

    engine: EngineKind = EngineKind.AUTO
    preset_id: str = "ebook"
    images: ImageSettings = field(default_factory=ImageSettings)
    mono: MonoBinarizationSettings = field(default_factory=MonoBinarizationSettings)
    structure: StructureSettings = field(default_factory=StructureSettings)
    cleanup: CleanupSettings = field(default_factory=CleanupSettings)
    target_size: TargetSizeSettings = field(default_factory=TargetSizeSettings)
    force_rasterize: bool = False
    page_overrides: dict[int, PageOverride] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize settings into JSON-compatible primitives."""
        raw = asdict(self)

        def _convert(obj: Any) -> Any:
            if isinstance(obj, Enum):
                return obj.value
            if isinstance(obj, dict):
                return {str(k): _convert(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_convert(v) for v in obj]
            return obj

        return _convert(raw)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompressionSettings:
        """Deserialize settings from a JSON-compatible dictionary (ignoring unknown legacy keys)."""

        def _filter_fields(d: dict[str, Any], dc_type: type) -> dict[str, Any]:
            valid = {f.name for f in fields(dc_type)}
            return {k: v for k, v in d.items() if k in valid}

        img_d = _filter_fields(dict(data.get("images", {})), ImageSettings)
        if "downsample_filter" in img_d:
            img_d["downsample_filter"] = DownsampleFilter(img_d["downsample_filter"])
        if "codec" in img_d:
            img_d["codec"] = ImageCodec(img_d["codec"])
        if "color_conversion" in img_d:
            img_d["color_conversion"] = ColorConversion(img_d["color_conversion"])

        mono_d = _filter_fields(dict(data.get("mono", {})), MonoBinarizationSettings)
        if "mode" in mono_d:
            mono_d["mode"] = MonoConversionMode(mono_d["mode"])
        if "binarize_method" in mono_d:
            mono_d["binarize_method"] = BinarizeMethod(mono_d["binarize_method"])
        if "mono_codec" in mono_d:
            mono_d["mono_codec"] = MonoCodec(mono_d["mono_codec"])
        if "jbig2_mode" in mono_d:
            mono_d["jbig2_mode"] = JBIG2Mode(mono_d["jbig2_mode"])
        if "mixed_mode" in mono_d:
            mono_d["mixed_mode"] = MixedPageMode(mono_d["mixed_mode"])
        if "photo_codec" in mono_d:
            mono_d["photo_codec"] = PhotoCodec(mono_d["photo_codec"])

        struct_d = _filter_fields(dict(data.get("structure", {})), StructureSettings)

        clean_d = _filter_fields(dict(data.get("cleanup", {})), CleanupSettings)
        if "form_handling" in clean_d:
            clean_d["form_handling"] = FormHandling(clean_d["form_handling"])

        target_d = _filter_fields(dict(data.get("target_size", {})), TargetSizeSettings)

        overrides_raw = data.get("page_overrides", {})
        overrides: dict[int, PageOverride] = {}
        for k, v in overrides_raw.items():
            try:
                overrides[int(k)] = PageOverride(v)
            except (ValueError, TypeError):
                continue

        return cls(
            engine=EngineKind(data.get("engine", EngineKind.AUTO.value)),
            preset_id=str(data.get("preset_id", "custom")),
            images=ImageSettings(**img_d),
            mono=MonoBinarizationSettings(**mono_d),
            structure=StructureSettings(**struct_d),
            cleanup=CleanupSettings(**clean_d),
            target_size=TargetSizeSettings(**target_d),
            force_rasterize=bool(data.get("force_rasterize", False)),
            page_overrides=overrides,
        )

    def clone(self) -> CompressionSettings:
        """Return a deep copy of these settings."""
        return copy.deepcopy(self)


@dataclass
class Preset:
    """Named compression preset profile."""

    id: str
    name: str
    description: str
    builtin: bool
    settings: CompressionSettings

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "builtin": self.builtin,
            "settings": self.settings.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, force_custom: bool = False) -> Preset:
        return cls(
            id=str(data.get("id") or f"custom-{uuid.uuid4().hex[:8]}"),
            name=str(data.get("name", "Custom Preset")),
            description=str(data.get("description", "")),
            builtin=False if force_custom else bool(data.get("builtin", False)),
            settings=CompressionSettings.from_dict(data.get("settings", {})),
        )


@dataclass
class PageClassification:
    """Analysis result describing a single PDF page."""

    page_index: int
    kind: PageKind
    confidence: float = 0.0
    effective_dpi: float = 0.0
    background_variance: float = 0.0
    color_ratio: float = 0.0
    halftone_score: float = 0.0
    text_tile_ratio: float = 0.0
    photo_tile_ratio: float = 0.0
    is_scanned: bool = False
    has_ocr_text: bool = False
    is_sparse_line_art: bool = False
    image_count: int = 0
    reason: str = ""
    applied_override: PageOverride = PageOverride.AUTO
    resolved_1bit_codec: str = ""  # "jbig2" or "ccitt" when routed to 1-bit / MRC mask
    resolved_mixed_mode: str = ""  # "mrc" or "roi_cutout" when routed to hybrid mixed

    def badge_label(
        self,
        photo_codec: PhotoCodec = PhotoCodec.JPX,
        mono_codec: MonoCodec = MonoCodec.AUTO,
        mixed_mode: MixedPageMode = MixedPageMode.AUTO,
    ) -> str:
        """Human-readable classification badge for UI display."""
        if self.applied_override == PageOverride.FORCE_1BIT_CCITT:
            return "Override -> 1-Bit CCITT G4"
        if self.applied_override == PageOverride.FORCE_1BIT:
            c = "CCITT G4" if self.resolved_1bit_codec == "ccitt" or mono_codec == MonoCodec.CCITT else "JBIG2"
            return f"Override -> 1-Bit {c}"
        if self.applied_override == PageOverride.FORCE_MRC:
            return "Override -> Hybrid MRC"
        if self.applied_override == PageOverride.FORCE_GRAYSCALE:
            codec_lbl = "JPX" if photo_codec == PhotoCodec.JPX else "JPEG"
            return f"Override -> Gray {codec_lbl}"
        if self.applied_override == PageOverride.FORCE_COLOR:
            codec_lbl = "JPX" if photo_codec == PhotoCodec.JPX else "JPEG"
            return f"Override -> Color {codec_lbl}"

        if self.kind == PageKind.BORN_DIGITAL:
            return "Vector"
        if self.kind == PageKind.MIXED_SCAN:
            codec_lbl = "JPX" if photo_codec == PhotoCodec.JPX else "JPEG"
            if mixed_mode == MixedPageMode.OFF:
                return f"Mixed -> Photo {codec_lbl}"
            if self.resolved_mixed_mode == "roi_cutout" or mixed_mode == MixedPageMode.ROI_CUTOUT:
                return "Mixed -> 1-Bit + Photo ROI"
            return "Mixed -> Hybrid MRC"
        if self.kind == PageKind.SCANNED_TEXT:
            if self.resolved_1bit_codec == "ccitt" or mono_codec == MonoCodec.CCITT:
                prefix = "Line Art" if self.is_sparse_line_art else "Text"
                return f"{prefix} -> 1-Bit CCITT G4"
            if self.resolved_1bit_codec == "jbig2" or mono_codec == MonoCodec.JBIG2:
                return "Text -> 1-Bit JBIG2"
            if self.is_sparse_line_art:
                return "Line Art -> 1-Bit CCITT G4"
            return "Text -> 1-Bit JBIG2"
        codec_lbl = "JPX" if photo_codec == PhotoCodec.JPX else "JPEG"
        if self.kind == PageKind.GRAYSCALE_PHOTO:
            return f"Gray Photo -> {codec_lbl}"
        return f"Photo -> {codec_lbl}"


BREAKDOWN_CATEGORIES = (
    "Images",
    "Fonts",
    "Page Content Streams",
    "Metadata/XMP",
    "Private App Data (/PieceInfo)",
    "Embedded Files",
    "Annotations/Forms",
    "Structure/Other",
)


@dataclass
class SizeBreakdown:
    """Byte-size breakdown of a PDF document across object categories."""

    file_path: str
    file_size: int
    page_count: int
    categories: dict[str, int] = field(default_factory=dict)
    object_count: int = 0
    struct_tree_bytes: int = 0
    has_piece_info: bool = False
    encrypted: bool = False
    error: str = ""
    page_classifications: list[PageClassification] = field(default_factory=list)
    recommendation: str = ""

    @property
    def categorized_total(self) -> int:
        return sum(self.categories.values())


@dataclass
class SizeEstimate:
    """Projected compressed output size from sampled-page compression."""

    original_size: int
    estimated_bytes: int
    low_bytes: int
    high_bytes: int
    page_count: int
    sampled_pages: list[int] = field(default_factory=list)  # 0-based page indices
    exact: bool = False
    engine_used: str = ""
    duration_sec: float = 0.0
    stratum_summary: dict[str, int] = field(default_factory=dict)
    category_estimates: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def estimated_savings_bytes(self) -> int:
        return self.original_size - self.estimated_bytes

    @property
    def estimated_savings_percent(self) -> float:
        if self.original_size <= 0:
            return 0.0
        return (self.estimated_savings_bytes / self.original_size) * 100.0

    def to_projected_breakdown(self, file_path: str = "") -> SizeBreakdown:
        """Convert category estimates into a `SizeBreakdown` for charting/table display."""
        cats = {cat: int(self.category_estimates.get(cat, 0)) for cat in BREAKDOWN_CATEGORIES}
        return SizeBreakdown(
            file_path=file_path,
            file_size=self.estimated_bytes,
            page_count=self.page_count,
            categories=cats,
        )


@dataclass
class PassTelemetry:
    """Single iteration telemetry emitted by Target File-Size mode."""

    pass_index: int
    max_passes: int
    dpi: int
    quality: int
    size_bytes: int
    target_bytes: int
    met_target: bool
    note: str = ""

    def format_line(self) -> str:
        mb = self.size_bytes / (1024 * 1024)
        mark = "OK" if self.met_target else ">"
        if self.note:
            return f"Pass {self.pass_index}/{self.max_passes}: {self.note} -> {mb:.2f} MB ({mark})"
        return f"Pass {self.pass_index}/{self.max_passes}: {self.dpi} DPI @ Q{self.quality} -> {mb:.2f} MB ({mark})"


@dataclass
class CompressionResult:
    """Outcome of compressing a single PDF file."""

    input_path: str
    output_path: str
    original_size: int
    compressed_size: int
    kept_original: bool = False
    status: JobStatus = JobStatus.DONE
    message: str = ""
    engine_used: str = ""
    warnings: list[str] = field(default_factory=list)
    page_classifications: list[PageClassification] = field(default_factory=list)
    pass_history: list[PassTelemetry] = field(default_factory=list)
    duration_sec: float = 0.0

    @property
    def bytes_saved(self) -> int:
        return self.original_size - self.compressed_size

    @property
    def savings_percent(self) -> float:
        if self.original_size <= 0:
            return 0.0
        return (self.bytes_saved / self.original_size) * 100.0


@dataclass
class JobItem:
    """Queue item representing one PDF file in the batch processor."""

    input_path: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    output_path: str = ""
    relative_root: str = ""
    page_count: int = 0
    original_size: int = 0
    compressed_size: int = 0
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0  # 0.0 - 1.0
    status_detail: str = ""
    password: str = ""
    page_overrides: dict[int, PageOverride] = field(default_factory=dict)
    settings_override: CompressionSettings | None = None
    override_label: str = ""
    result: CompressionResult | None = None
    before_breakdown: SizeBreakdown | None = None
    after_breakdown: SizeBreakdown | None = None


def build_builtin_presets() -> list[Preset]:
    """Construct the six built-in compression presets."""
    return [
        Preset(
            id="lossless",
            name="Lossless Optimize",
            description=(
                "Object streams, Flate recompression, XObject deduplication, /PieceInfo "
                "& orphan cleanup with zero visual quality loss."
            ),
            builtin=True,
            settings=CompressionSettings(
                engine=EngineKind.PYTHON,
                preset_id="lossless",
                images=ImageSettings(
                    enable_downsample=False,
                    codec=ImageCodec.FLATE,
                    quality=100,
                    color_conversion=ColorConversion.ORIGINAL,
                ),
                mono=MonoBinarizationSettings(mode=MonoConversionMode.OFF),
                structure=StructureSettings(
                    subset_fonts=False,
                    optimize_ocr_fonts=False,
                    compress_streams=True,
                    object_streams=True,
                    deduplicate_xobjects=True,
                    strip_piece_info=True,
                    remove_unused_objects=True,
                    linearize=True,
                ),
                cleanup=CleanupSettings(
                    strip_metadata=False,
                    strip_piece_info=True,
                    strip_thumbnails=True,
                ),
            ),
        ),
        Preset(
            id="print",
            name="Print / Prepress",
            description="300 DPI images, high JPEG quality (90), preserves color profile and metadata.",
            builtin=True,
            settings=CompressionSettings(
                engine=EngineKind.AUTO,
                preset_id="print",
                images=ImageSettings(
                    enable_downsample=True,
                    color_dpi=300,
                    color_threshold_dpi=450,
                    gray_dpi=300,
                    gray_threshold_dpi=450,
                    mono_dpi=600,
                    mono_threshold_dpi=900,
                    downsample_filter=DownsampleFilter.BICUBIC,
                    codec=ImageCodec.JPEG,
                    quality=90,
                    color_conversion=ColorConversion.ORIGINAL,
                ),
                mono=MonoBinarizationSettings(mode=MonoConversionMode.OFF),
                structure=StructureSettings(
                    subset_fonts=True,
                    compress_streams=True,
                    object_streams=True,
                    deduplicate_xobjects=True,
                    strip_piece_info=False,
                    remove_unused_objects=True,
                    linearize=False,
                ),
                cleanup=CleanupSettings(
                    strip_metadata=False,
                    strip_piece_info=False,
                    strip_thumbnails=False,
                ),
            ),
        ),
        Preset(
            id="ebook",
            name="Ebook / Balanced",
            description="150 DPI images, JPEG quality 75, font subsetting, and Fast Web View linearization.",
            builtin=True,
            settings=CompressionSettings(
                engine=EngineKind.AUTO,
                preset_id="ebook",
                images=ImageSettings(
                    enable_downsample=True,
                    color_dpi=150,
                    color_threshold_dpi=225,
                    gray_dpi=150,
                    gray_threshold_dpi=225,
                    mono_dpi=300,
                    mono_threshold_dpi=450,
                    downsample_filter=DownsampleFilter.BICUBIC,
                    codec=ImageCodec.JPEG,
                    quality=75,
                    color_conversion=ColorConversion.SRGB,
                ),
                mono=MonoBinarizationSettings(mode=MonoConversionMode.OFF),
                structure=StructureSettings(
                    subset_fonts=True,
                    compress_streams=True,
                    object_streams=True,
                    deduplicate_xobjects=True,
                    strip_piece_info=True,
                    remove_unused_objects=True,
                    linearize=True,
                ),
                cleanup=CleanupSettings(
                    strip_metadata=False,
                    strip_piece_info=True,
                    strip_thumbnails=True,
                ),
            ),
        ),
        Preset(
            id="web",
            name="Web / Screen",
            description="100 DPI images, JPEG quality 65, strips thumbnails & metadata, Fast Web View linearized.",
            builtin=True,
            settings=CompressionSettings(
                engine=EngineKind.AUTO,
                preset_id="web",
                images=ImageSettings(
                    enable_downsample=True,
                    color_dpi=100,
                    color_threshold_dpi=150,
                    gray_dpi=100,
                    gray_threshold_dpi=150,
                    mono_dpi=200,
                    mono_threshold_dpi=300,
                    downsample_filter=DownsampleFilter.BICUBIC,
                    codec=ImageCodec.JPEG,
                    quality=65,
                    color_conversion=ColorConversion.SRGB,
                ),
                mono=MonoBinarizationSettings(mode=MonoConversionMode.OFF),
                structure=StructureSettings(
                    subset_fonts=True,
                    compress_streams=True,
                    object_streams=True,
                    deduplicate_xobjects=True,
                    strip_piece_info=True,
                    remove_unused_objects=True,
                    linearize=True,
                ),
                cleanup=CleanupSettings(
                    strip_metadata=True,
                    strip_piece_info=True,
                    strip_thumbnails=True,
                    strip_output_intents=True,
                ),
            ),
        ),
        Preset(
            id="max-standard",
            name="Maximum Compression (Standard)",
            description="85 DPI images, aggressive JPEG quality (50), strips non-essential metadata and annotations.",
            builtin=True,
            settings=CompressionSettings(
                engine=EngineKind.AUTO,
                preset_id="max-standard",
                images=ImageSettings(
                    enable_downsample=True,
                    color_dpi=85,
                    color_threshold_dpi=110,
                    gray_dpi=85,
                    gray_threshold_dpi=110,
                    mono_dpi=150,
                    mono_threshold_dpi=200,
                    downsample_filter=DownsampleFilter.AVERAGE,
                    codec=ImageCodec.JPEG,
                    quality=50,
                    color_conversion=ColorConversion.SRGB,
                ),
                mono=MonoBinarizationSettings(mode=MonoConversionMode.OFF),
                structure=StructureSettings(
                    subset_fonts=True,
                    optimize_ocr_fonts=False,
                    compress_streams=True,
                    compact_vector_streams=True,
                    object_streams=True,
                    deduplicate_xobjects=True,
                    strip_piece_info=True,
                    remove_unused_objects=True,
                    linearize=False,
                ),
                cleanup=CleanupSettings(
                    strip_metadata=True,
                    strip_piece_info=True,
                    strip_thumbnails=True,
                    strip_annotations=True,
                    strip_struct_tree=True,
                    strip_hidden_layers=True,
                    strip_output_intents=True,
                ),
            ),
        ),
        Preset(
            id="acrobat-max",
            name="Acrobat-Style Maximum Compression",
            description=(
                "Hybrid scan & mixed-document pipeline: keeps vector pages crisp while optimizing embedded "
                "graphics, decomposes mixed text+color pages with Hybrid MRC, converts text scans to 300 DPI "
                "1-bit JBIG2/CCITT, encodes photos as 150 DPI JPEG 2000, and strips bloat."
            ),
            builtin=True,
            settings=CompressionSettings(
                engine=EngineKind.ACROBAT_MAX,
                preset_id="acrobat-max",
                images=ImageSettings(
                    enable_downsample=True,
                    color_dpi=150,
                    color_threshold_dpi=180,
                    gray_dpi=150,
                    gray_threshold_dpi=180,
                    mono_dpi=300,
                    mono_threshold_dpi=350,
                    downsample_filter=DownsampleFilter.BICUBIC,
                    codec=ImageCodec.AUTO,
                    quality=70,
                    color_conversion=ColorConversion.ORIGINAL,
                ),
                mono=MonoBinarizationSettings(
                    mode=MonoConversionMode.AUTO,
                    text_dpi=300,
                    binarize_method=BinarizeMethod.AUTO,
                    fixed_threshold=160,
                    darkness_bias=0.0,
                    background_normalize=True,
                    auto_despeckle=True,
                    clean_margins=True,
                    stroke_smooth=True,
                    auto_deskew=False,
                    direct_1bit_repack=True,
                    halftone_protection=0.55,
                    jbig2_mode=JBIG2Mode.SAFE_SYMBOL,
                    jbig2_threshold=0.92,
                    jbig2_chunk_size=75,
                    mixed_mode=MixedPageMode.AUTO,
                    mrc_bg_dpi=120,
                    mrc_fg_dpi=100,
                    photo_dpi=150,
                    photo_codec=PhotoCodec.JPX,
                    photo_quality=70,
                ),
                structure=StructureSettings(
                    subset_fonts=True,
                    optimize_ocr_fonts=False,
                    compress_streams=True,
                    compact_vector_streams=True,
                    object_streams=True,
                    deduplicate_xobjects=True,
                    strip_piece_info=True,
                    remove_unused_objects=True,
                    linearize=False,
                ),
                cleanup=CleanupSettings(
                    strip_metadata=False,
                    strip_piece_info=True,
                    strip_thumbnails=True,
                    strip_output_intents=True,
                ),
            ),
        ),
    ]


def get_builtin_preset(preset_id: str) -> Preset:
    """Return a fresh copy of a built-in preset by ID."""
    for p in build_builtin_presets():
        if p.id == preset_id:
            return p
    raise KeyError(f"Unknown built-in preset: {preset_id}")


def _is_writable_dir(path: Path) -> bool:
    """Return True if *path* exists (or can be created) and accepts new files."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".pdfcompressor_write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _is_portable_frozen_build(exe_dir: Path, meipass: str | None) -> bool:
    """Detect whether the running frozen executable is a portable (`--onedir`) build.

    In PyInstaller `--onedir` builds, `sys._MEIPASS` points to `exe_dir` (v5) or
    `exe_dir/_internal` (v6+), whereas `--onefile` builds unpack into a temporary
    `_MEI*` directory. A `portable.txt` marker file next to the executable also
    explicitly opts any frozen build into portable storage.
    """
    if (exe_dir / "portable.txt").is_file():
        return True
    if not meipass:
        return False
    try:
        meipass_path = Path(meipass).resolve()
        return meipass_path == exe_dir or (
            meipass_path.parent == exe_dir and not meipass_path.name.startswith("_MEI")
        )
    except OSError:
        return False


def resolve_default_config_dir() -> Path:
    """Resolve the default directory for `preferences.json` and `custom_presets.json`.

    - Portable (`--onedir`) builds (or any frozen build with a `portable.txt` marker)
      store configuration locally alongside `PDFCompressor.exe`, falling back to
      `%APPDATA%\\PDFCompressor` if the executable directory is not writable.
    - Standalone (`--onefile`) executables and Python source runs use
      `%APPDATA%\\PDFCompressor` (or `~\\PDFCompressor` if `APPDATA` is unset).
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        meipass = getattr(sys, "_MEIPASS", None)
        if _is_portable_frozen_build(exe_dir, meipass) and _is_writable_dir(exe_dir):
            return exe_dir
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "PDFCompressor"


DEFAULT_STARTUP_PRESET_ID = "acrobat-max"
CUSTOM_MANUAL_PRESET_ID = "__custom__"


class PresetStore:
    """Persists custom user presets, visibility/order metadata, and application preferences as JSON."""

    def __init__(self, config_dir: Path | None = None) -> None:
        if config_dir is None:
            config_dir = resolve_default_config_dir()
        self.config_dir = config_dir
        self.presets_file = self.config_dir / "custom_presets.json"
        self.prefs_file = self.config_dir / "preferences.json"

    # ------------------------------------------------------------------
    # Preferences Persistence (Non-destructive Merge)
    # ------------------------------------------------------------------

    def load_preferences(self) -> dict[str, Any]:
        if not self.prefs_file.exists():
            return {}
        try:
            data = json.loads(self.prefs_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_preferences(self, prefs: dict[str, Any], *, merge: bool = True) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        payload = self.load_preferences() if merge else {}
        payload.update(prefs)
        self.prefs_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # Preset Visibility (Built-in & Custom) & Unified Preset Ordering
    # ------------------------------------------------------------------

    def hidden_builtin_ids(self) -> set[str]:
        """Return the set of built-in preset IDs currently hidden by the user."""
        valid_builtins = {p.id for p in build_builtin_presets()}
        raw = self.load_preferences().get("hidden_builtin_presets", [])
        if not isinstance(raw, list):
            return set()
        return {str(pid) for pid in raw if str(pid) in valid_builtins}

    def set_hidden_builtin_ids(self, hidden_ids: set[str] | list[str]) -> set[str]:
        valid_builtins = {p.id for p in build_builtin_presets()}
        cleaned = sorted({str(pid) for pid in hidden_ids if str(pid) in valid_builtins})
        self.save_preferences({"hidden_builtin_presets": cleaned})
        return set(cleaned)

    def hidden_custom_ids(self) -> set[str]:
        """Return the set of custom preset IDs currently hidden by the user."""
        valid_customs = {p.id for p in self.load_custom_presets()}
        raw = self.load_preferences().get("hidden_custom_presets", [])
        if not isinstance(raw, list):
            return set()
        return {str(pid) for pid in raw if str(pid) in valid_customs}

    def set_hidden_custom_ids(self, hidden_ids: set[str] | list[str]) -> set[str]:
        valid_customs = {p.id for p in self.load_custom_presets()}
        cleaned = sorted({str(pid) for pid in hidden_ids if str(pid) in valid_customs})
        self.save_preferences({"hidden_custom_presets": cleaned})
        return set(cleaned)

    def hidden_preset_ids(self) -> set[str]:
        """Return the combined set of hidden built-in and hidden custom preset IDs."""
        return self.hidden_builtin_ids() | self.hidden_custom_ids()

    def set_builtin_visible(self, preset_id: str, visible: bool) -> None:
        hidden = self.hidden_builtin_ids()
        if visible:
            hidden.discard(preset_id)
        else:
            hidden.add(preset_id)
        self.set_hidden_builtin_ids(hidden)

    def set_custom_visible(self, preset_id: str, visible: bool) -> None:
        hidden = self.hidden_custom_ids()
        if visible:
            hidden.discard(preset_id)
        else:
            hidden.add(preset_id)
        self.set_hidden_custom_ids(hidden)

    def set_preset_visible(self, preset_id: str, visible: bool) -> None:
        """Show or hide any preset (built-in or custom) by ID."""
        valid_builtins = {p.id for p in build_builtin_presets()}
        if preset_id in valid_builtins:
            self.set_builtin_visible(preset_id, visible)
        else:
            self.set_custom_visible(preset_id, visible)

    def set_all_builtins_hidden(self, hidden: bool) -> None:
        if hidden:
            self.set_hidden_builtin_ids({p.id for p in build_builtin_presets()})
        else:
            self.set_hidden_builtin_ids(set())

    def preset_order(self) -> list[str]:
        raw = self.load_preferences().get("preset_order", [])
        if not isinstance(raw, list):
            return []
        seen: set[str] = set()
        ordered: list[str] = []
        for item in raw:
            pid = str(item)
            if pid and pid not in seen:
                seen.add(pid)
                ordered.append(pid)
        return ordered

    def set_preset_order(self, ordered_ids: list[str]) -> None:
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in ordered_ids:
            pid = str(item)
            if pid and pid not in seen:
                seen.add(pid)
                cleaned.append(pid)
        self.save_preferences({"preset_order": cleaned})

    def reset_order_and_visibility(self) -> None:
        """Restore all hidden built-in and custom presets and reset dropdown order to built-ins followed by custom presets."""
        self.save_preferences(
            {
                "hidden_builtin_presets": [],
                "hidden_custom_presets": [],
                "preset_order": [],
            }
        )

    def list_presets(self, *, include_hidden: bool = False) -> list[Preset]:
        """Return presets in user-configured order, excluding hidden presets unless *include_hidden* is True."""
        all_presets = build_builtin_presets()
        all_presets.extend(self.load_custom_presets())
        by_id = {p.id: p for p in all_presets}

        ordered: list[Preset] = []
        seen: set[str] = set()
        for pid in self.preset_order():
            preset = by_id.get(pid)
            if preset is not None and pid not in seen:
                ordered.append(preset)
                seen.add(pid)
        for preset in all_presets:
            if preset.id not in seen:
                ordered.append(preset)
                seen.add(preset.id)

        if include_hidden:
            return ordered
        hidden = self.hidden_preset_ids()
        return [p for p in ordered if p.id not in hidden]

    def any_builtins_visible(self) -> bool:
        return any(p.builtin for p in self.list_presets(include_hidden=False))

    # ------------------------------------------------------------------
    # Startup Default & Last-Session Settings Persistence
    # ------------------------------------------------------------------

    def startup_preset_id(self) -> str:
        raw = str(self.load_preferences().get("startup_preset_id") or "").strip()
        return raw or DEFAULT_STARTUP_PRESET_ID

    def set_startup_preset_id(self, preset_id: str) -> None:
        self.save_preferences({"startup_preset_id": str(preset_id).strip() or DEFAULT_STARTUP_PRESET_ID})

    def remember_last_settings(self) -> bool:
        return bool(self.load_preferences().get("remember_last_settings", True))

    def set_remember_last_settings(self, enabled: bool) -> None:
        self.save_preferences({"remember_last_settings": bool(enabled)})

    def save_last_session_settings(
        self, settings: CompressionSettings, selected_preset_id: str
    ) -> None:
        snap = settings.clone()
        snap.page_overrides = {}
        self.save_preferences(
            {
                "last_selected_preset_id": str(selected_preset_id or CUSTOM_MANUAL_PRESET_ID),
                "last_global_settings": snap.to_dict(),
            }
        )

    def resolve_launch_state(self) -> tuple[str, CompressionSettings]:
        """Resolve `(selected_preset_id, initial_settings)` on application startup."""
        visible = self.list_presets(include_hidden=False)
        vis_by_id = {p.id: p for p in visible}
        prefs = self.load_preferences()

        if bool(prefs.get("remember_last_settings", True)):
            raw_last = prefs.get("last_global_settings")
            last_pid = str(prefs.get("last_selected_preset_id") or "")
            if isinstance(raw_last, dict) and raw_last:
                restored = CompressionSettings.from_dict(raw_last)
                restored.page_overrides = {}
                if not visible:
                    restored.preset_id = "custom"
                    return CUSTOM_MANUAL_PRESET_ID, restored
                if last_pid in vis_by_id:
                    return last_pid, restored
                if restored.preset_id in vis_by_id:
                    return restored.preset_id, restored
                fallback_id = self._fallback_visible_preset_id(vis_by_id, visible)
                return fallback_id, restored

        if not visible:
            fallback = get_builtin_preset(DEFAULT_STARTUP_PRESET_ID).settings.clone()
            fallback.preset_id = "custom"
            return CUSTOM_MANUAL_PRESET_ID, fallback

        target_id = self._fallback_visible_preset_id(vis_by_id, visible)
        return target_id, vis_by_id[target_id].settings.clone()

    def _fallback_visible_preset_id(
        self, vis_by_id: dict[str, Preset], visible: list[Preset]
    ) -> str:
        startup_id = self.startup_preset_id()
        if startup_id in vis_by_id:
            return startup_id
        if DEFAULT_STARTUP_PRESET_ID in vis_by_id:
            return DEFAULT_STARTUP_PRESET_ID
        return visible[0].id if visible else CUSTOM_MANUAL_PRESET_ID

    # ------------------------------------------------------------------
    # Custom Presets CRUD, Built-in Clone-and-Hide & Pack Import/Export
    # ------------------------------------------------------------------

    def load_custom_presets(self) -> list[Preset]:
        if not self.presets_file.exists():
            return []
        try:
            raw = json.loads(self.presets_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [Preset.from_dict(item, force_custom=True) for item in raw]
        except Exception:
            return []
        return []

    def save_custom_presets(self, custom_presets: list[Preset]) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        payload = [p.to_dict() for p in custom_presets if not p.builtin]
        self.presets_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def upsert_custom_preset(
        self, preset: Preset, *, insert_after_id: str | None = None
    ) -> list[Preset]:
        preset.builtin = False
        preset.settings.preset_id = preset.id
        all_before = [p.id for p in self.list_presets(include_hidden=True)]
        customs = self.load_custom_presets()
        replaced = False
        for idx, existing in enumerate(customs):
            if existing.id == preset.id:
                customs[idx] = preset
                replaced = True
                break
        if not replaced:
            customs.append(preset)
        self.save_custom_presets(customs)

        if not replaced and insert_after_id and insert_after_id in all_before:
            order = list(all_before)
            pos = order.index(insert_after_id) + 1
            order.insert(pos, preset.id)
            self.set_preset_order(order)
        elif not replaced and self.preset_order():
            order = self.preset_order()
            if preset.id not in order:
                order.append(preset.id)
                self.set_preset_order(order)
        return customs

    def customize_builtin_preset(
        self,
        builtin_id: str,
        *,
        settings_override: CompressionSettings | None = None,
        name: str | None = None,
    ) -> Preset:
        """Clone a built-in preset into an editable custom preset in the same slot and hide the original."""
        bp = get_builtin_preset(builtin_id)
        new_id = f"custom-{uuid.uuid4().hex[:8]}"
        cloned_settings = (
            settings_override.clone() if settings_override is not None else bp.settings.clone()
        )
        cloned_settings.preset_id = new_id
        clone = Preset(
            id=new_id,
            name=(name.strip() if name and name.strip() else bp.name),
            description=bp.description,
            builtin=False,
            settings=cloned_settings,
        )
        self.upsert_custom_preset(clone, insert_after_id=builtin_id)
        self.set_builtin_visible(builtin_id, False)
        if self.startup_preset_id() == builtin_id:
            self.set_startup_preset_id(new_id)
        return clone

    def duplicate_preset(
        self,
        preset_id: str,
        *,
        name: str | None = None,
    ) -> Preset:
        """Clone any saved preset (built-in or custom) into a new custom preset directly below it."""
        source = next(
            (p for p in self.list_presets(include_hidden=True) if p.id == preset_id),
            None,
        )
        if source is None:
            raise KeyError(f"Unknown preset id: {preset_id}")
        new_id = f"custom-{uuid.uuid4().hex[:8]}"
        cloned_settings = source.settings.clone()
        cloned_settings.preset_id = new_id
        dup = Preset(
            id=new_id,
            name=(name.strip() if name and name.strip() else f"{source.name} Copy"),
            description=source.description,
            builtin=False,
            settings=cloned_settings,
        )
        self.upsert_custom_preset(dup, insert_after_id=source.id)
        return dup

    def delete_custom_preset(self, preset_id: str) -> list[Preset]:
        customs = [p for p in self.load_custom_presets() if p.id != preset_id]
        self.save_custom_presets(customs)
        order = self.preset_order()
        if preset_id in order:
            self.set_preset_order([pid for pid in order if pid != preset_id])
        raw_hidden_custom = self.load_preferences().get("hidden_custom_presets", [])
        if isinstance(raw_hidden_custom, list) and preset_id in raw_hidden_custom:
            self.set_hidden_custom_ids(
                [str(pid) for pid in raw_hidden_custom if str(pid) != preset_id]
            )
        if self.startup_preset_id() == preset_id:
            self.set_startup_preset_id(DEFAULT_STARTUP_PRESET_ID)
        return customs

    def export_preset(self, preset: Preset, dest: Path) -> None:
        dest.write_text(json.dumps(preset.to_dict(), indent=2), encoding="utf-8")

    def export_preset_pack(self, dest: Path, *, presets: list[Preset] | None = None) -> int:
        """Export custom presets (plus preset order and hidden preset IDs) into a portable JSON pack."""
        custom_list = (
            [p for p in presets if not p.builtin]
            if presets is not None
            else self.load_custom_presets()
        )
        exported_custom_ids = {p.id for p in custom_list}
        payload = {
            "format": "pdf_compressor_preset_pack",
            "version": 1,
            "presets": [p.to_dict() for p in custom_list],
            "preset_order": self.preset_order(),
            "hidden_builtin_presets": sorted(self.hidden_builtin_ids()),
            "hidden_custom_presets": sorted(self.hidden_custom_ids() & exported_custom_ids),
        }
        dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return len(custom_list)

    def import_presets(self, src: Path, *, apply_pack_layout: bool = False) -> list[Preset]:
        """Import either a single preset JSON file, a JSON list of presets, or a preset pack JSON."""
        raw = json.loads(src.read_text(encoding="utf-8"))
        builtin_ids = {p.id for p in build_builtin_presets()}
        items: list[dict[str, Any]] = []
        raw_hidden_custom: list[str] | None = None
        if isinstance(raw, dict) and isinstance(raw.get("presets"), list):
            items = [it for it in raw["presets"] if isinstance(it, dict)]
            if apply_pack_layout:
                if isinstance(raw.get("hidden_builtin_presets"), list):
                    self.set_hidden_builtin_ids(raw["hidden_builtin_presets"])
                if isinstance(raw.get("preset_order"), list):
                    self.set_preset_order([str(x) for x in raw["preset_order"]])
                if isinstance(raw.get("hidden_custom_presets"), list):
                    raw_hidden_custom = [str(x) for x in raw["hidden_custom_presets"]]
        elif isinstance(raw, list):
            items = [it for it in raw if isinstance(it, dict)]
        elif isinstance(raw, dict):
            items = [raw]
        else:
            raise ValueError("Unsupported preset JSON structure.")

        if not items:
            raise ValueError("No presets found in JSON file.")

        imported: list[Preset] = []
        id_remap: dict[str, str] = {}
        for item in items:
            preset = Preset.from_dict(item, force_custom=True)
            orig_id = preset.id
            if preset.id in builtin_ids:
                preset.id = f"custom-{uuid.uuid4().hex[:8]}"
            id_remap[orig_id] = preset.id
            preset.settings.preset_id = preset.id
            self.upsert_custom_preset(preset)
            imported.append(preset)

        if raw_hidden_custom is not None:
            mapped_hidden = [id_remap.get(pid, pid) for pid in raw_hidden_custom]
            self.set_hidden_custom_ids(mapped_hidden)

        return imported

    def import_preset(self, src: Path) -> Preset:
        imported = self.import_presets(src)
        return imported[0]


def format_bytes(num_bytes: int) -> str:
    """Format a byte count cleanly for UI and CLI output."""
    if num_bytes < 0:
        return f"-{format_bytes(-num_bytes)}"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"
