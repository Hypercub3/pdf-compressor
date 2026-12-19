"""Centralized rich-text hover tooltips and widget tooltip helpers for PDF Compressor."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QFormLayout, QLayout, QWidget

from pdf_compressor.core.models import (
    BinarizeMethod,
    CollisionPolicy,
    ColorConversion,
    DownsampleFilter,
    EngineKind,
    FormHandling,
    ImageCodec,
    JBIG2Mode,
    JobItem,
    JobStatus,
    MixedPageMode,
    MonoCodec,
    MonoConversionMode,
    OutputMode,
    PageClassification,
    PageKind,
    PageOverride,
    PhotoCodec,
    Preset,
    SizeBreakdown,
    SizeEstimate,
    format_bytes,
)


# Effectively persistent while hovered (24h in ms; safe 32-bit int for Qt timers).
# Qt still dismisses immediately when the cursor moves away, clicks, or a key is pressed.
TOOLTIP_PERSIST_MS: int = 86_400_000


# ----------------------------------------------------------------------
# Rich-Text Tooltip Formatting & Qt Attachment Helpers
# ----------------------------------------------------------------------


def format_tooltip(
    title: str,
    summary: str,
    *,
    bullets: Sequence[tuple[str, str] | str] | None = None,
    tip: str | None = None,
    caution: str | None = None,
) -> str:
    """Format a structured, theme-agnostic rich-text HTML tooltip for Qt widgets.

    Avoids hardcoded foreground colors so the tooltip automatically adapts to both
    Dark Theme and Light Theme QToolTip stylesheets.
    """
    parts: list[str] = [f"<qt><b>{html.escape(title)}</b>"]
    if summary:
        parts.append(f'<p style="margin-top:4px; margin-bottom:0px;">{html.escape(summary)}</p>')
    if bullets:
        lines: list[str] = []
        for item in bullets:
            if isinstance(item, tuple):
                label, desc = item
                lines.append(f"&bull;&nbsp;<b>{html.escape(label)}:</b> {html.escape(desc)}")
            else:
                lines.append(f"&bull;&nbsp;{html.escape(item)}")
        parts.append(f'<p style="margin-top:5px; margin-bottom:0px;">{"<br/>".join(lines)}</p>')
    if tip:
        parts.append(
            f'<p style="margin-top:5px; margin-bottom:0px;"><i><b>Tip:</b> {html.escape(tip)}</i></p>'
        )
    if caution:
        parts.append(
            f'<p style="margin-top:5px; margin-bottom:0px;"><i><b>Note:</b> {html.escape(caution)}</i></p>'
        )
    parts.append("</qt>")
    return "".join(parts)


def append_tooltip_note(base_html: str, label: str, message: str) -> str:
    """Append an italicized note paragraph before `</qt>` in an existing rich-text tooltip."""
    note_html = (
        f'<p style="margin-top:5px; margin-bottom:0px;">'
        f"<i><b>{html.escape(label)}:</b> {html.escape(message)}</i></p>"
    )
    if base_html.endswith("</qt>"):
        return f"{base_html[:-5]}{note_html}</qt>"
    return f"<qt>{base_html}{note_html}</qt>"


def set_tooltip(widget: QWidget, text: str, *, always_show: bool = True) -> None:
    """Attach a tooltip to `widget`, keep it visible until leave/key, and allow hover when disabled."""
    widget.setToolTip(text)
    widget.setToolTipDuration(TOOLTIP_PERSIST_MS)
    if always_show:
        widget.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips, True)


def set_layout_tooltips(layout: QLayout, text: str, *, always_show: bool = True) -> None:
    """Recursively attach a tooltip to every widget inside `layout`."""
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item is None:
            continue
        w = item.widget()
        if w is not None:
            set_tooltip(w, text, always_show=always_show)
            continue
        sub = item.layout()
        if sub is not None:
            set_layout_tooltips(sub, text, always_show=always_show)


def set_row_tooltip(
    form: QFormLayout,
    field: QWidget | QLayout,
    text: str,
    *,
    apply_to_field: bool = True,
    always_show: bool = True,
) -> None:
    """Attach a tooltip to a QFormLayout row's label and optionally its field widget(s)."""
    label = form.labelForField(field)
    if label is not None:
        set_tooltip(label, text, always_show=always_show)
    if not apply_to_field:
        return
    if isinstance(field, QLayout):
        set_layout_tooltips(field, text, always_show=always_show)
    else:
        set_tooltip(field, text, always_show=always_show)


def set_combo_item_tooltips(combo: QComboBox, item_tooltips: Mapping[Any, str]) -> None:
    """Attach per-item hover tooltips to every matching dropdown entry of a QComboBox."""
    view = combo.view()
    if view is not None:
        view.setToolTipDuration(TOOLTIP_PERSIST_MS)
        if view.viewport() is not None:
            view.viewport().setToolTipDuration(TOOLTIP_PERSIST_MS)
    for idx in range(combo.count()):
        data = combo.itemData(idx)
        tip = item_tooltips.get(data)
        if tip:
            combo.setItemData(idx, tip, Qt.ItemDataRole.ToolTipRole)


# ----------------------------------------------------------------------
# Static Tooltip Dictionaries — Main Window
# ----------------------------------------------------------------------

MAIN_TOOLTIPS: dict[str, str] = {
    "add_files": format_tooltip(
        "Add PDF Files",
        "Open a file picker to add one or more PDF files to the compression queue.",
        bullets=[
            ("Duplicate protection", "Files already present in the queue are automatically skipped."),
            ("Encrypted PDFs", "Password-protected PDFs can be queued now; you will be prompted for the password if needed."),
        ],
        tip="You can also drag and drop PDF files directly onto the queue table.",
    ),
    "add_folder": format_tooltip(
        "Add Folder of PDFs",
        "Scan a folder for PDF files and enqueue all discovered documents.",
        bullets=[
            ("Subfolders", "Recursion follows 'Scan dropped/added folders recursively' in the Output & Tools tab."),
            ("Hierarchy mirroring", "When using a custom output directory, the source subfolder structure can be mirrored automatically."),
        ],
    ),
    "start_batch": format_tooltip(
        "Compress Queue",
        "Start compressing all Queued and Cancelled files in the queue using the active settings on the right.",
        bullets=[
            ("Safe writes", "Output is written to a temporary staging file first and moved atomically so originals are never corrupted."),
            ("Anti-inflation", "With 'Keep original if larger' enabled, files that cannot shrink further keep their original bytes."),
        ],
        tip="To re-compress a finished or errored file with new settings, click its Retry button first.",
    ),
    "pause_batch": format_tooltip(
        "Pause Batch",
        "Pause launching new queued jobs without interrupting files currently being compressed.",
        caution="Active worker threads finish their in-progress file cleanly before pausing.",
    ),
    "resume_batch": format_tooltip(
        "Resume Batch",
        "Resume dispatching remaining queued files to the worker pool.",
    ),
    "cancel_batch": format_tooltip(
        "Cancel Running Batch",
        "Immediately stop the active batch and cleanly terminate running Ghostscript and jbig2enc subprocesses.",
        bullets=[
            ("Cleanup", "Any partial temporary staging files are automatically deleted."),
            ("Recovery", "Cancelled rows remain in the queue and can be re-run when you click Compress Queue again."),
        ],
    ),
    "inspect_selected": format_tooltip(
        "Inspect & Compare Selected PDF",
        "Open the interactive Inspector dialog for the selected queue item.",
        bullets=[
            ("Visual Compare", "Inspect Before vs. After pages with a draggable Split Curtain or synchronized Side-by-Side zoom up to 400%."),
            ("Quick Preview & Estimator", "Preview a single page in ~1-2s or project total compressed output size before running the batch."),
            ("Per-Page Overrides", "Override automatic page routing (e.g., force 1-Bit CCITT, Hybrid MRC, Grayscale, or Color) on specific pages."),
            ("Size Breakdown", "See exactly which PDF object categories consume bytes (Images, Fonts, /PieceInfo, Metadata, etc.)."),
        ],
        tip="Double-click any row in the queue table to open the Inspector directly.",
    ),
    "clear_selected": format_tooltip(
        "Clear Selected Files (Delete)",
        "Remove the currently selected file(s) from the queue table (also triggered by pressing Delete in the queue or via right-click).",
        caution="Only removes rows from the queue list — no PDF files on disk are deleted. Actively compressing or analyzing files are skipped.",
    ),
    "clear_done": format_tooltip(
        "Clear Completed Rows",
        "Remove all Done and Skipped rows from the queue list while leaving Queued, Active, Error, and Cancelled items intact.",
        caution="Only clears the queue list — no PDF files on disk are deleted.",
    ),
    "clear_all": format_tooltip(
        "Clear Entire Queue",
        "Remove every file from the queue table and reset overall batch progress.",
        caution="Disabled while a batch is actively running. Does not delete any files on disk.",
    ),
    "workers": format_tooltip(
        "Parallel Compression Workers",
        "Number of PDF files processed simultaneously across background worker threads.",
        bullets=[
            ("Default", "Half of your system's logical CPU cores for responsive multitasking."),
            ("Higher values", "Faster throughput on batches of many medium-sized PDFs, at higher CPU and RAM usage."),
            ("Lower values (1-2)", "Recommended when compressing very large high-DPI scanned books or on low-memory systems."),
        ],
    ),
    "theme_to_light": format_tooltip(
        "Switch to Light Theme",
        "Change the application interface to the high-contrast Light Theme. Your theme choice is saved automatically.",
    ),
    "theme_to_dark": format_tooltip(
        "Switch to Dark Theme",
        "Change the application interface to the low-glare Dark Theme. Your theme choice is saved automatically.",
    ),
    "notice_banner": format_tooltip(
        "Optional External CLI Tools Notice",
        "Indicates optional external executables that unlock extra compression pipelines when installed.",
        bullets=[
            ("jbig2enc", "Enables JBIG2 symbol dictionaries & multi-page JBIG2Globals for 1-bit text scans (falls back to lossless CCITT Group 4 when absent)."),
            ("Ghostscript", "Enables the Ghostscript pdfwrite engine and distiller font subsetting (falls back to pure-Python pikepdf/Pillow when absent)."),
        ],
    ),
    "configure_tools": format_tooltip(
        "Configure External Tools",
        "Jump directly to the Output & Tools tab to browse for Ghostscript or jbig2enc executables and re-run detection.",
    ),
    "dismiss_notice": format_tooltip(
        "Dismiss Notice",
        "Hide this banner for the current session. External tools can still be configured anytime in Output & Tools.",
    ),
    "overall_progress": format_tooltip(
        "Overall Batch Progress",
        "Weighted completion percentage across all files currently in the queue, combining finished files and live per-page progress of active jobs.",
    ),
    "log_box": format_tooltip(
        "Live Activity & Telemetry Log",
        "Displays real-time compression events, Target File-Size search pass telemetry (DPI, quality, resulting MB), per-file byte savings, timing, and warnings.",
    ),
    "lbl_selected_override": format_tooltip(
        "Selected File Override Status",
        "Shows whether the selected queue file(s) use Global Defaults, a per-file Preset Override, or Custom Override settings, along with any per-page overrides.",
    ),
    "btn_edit_override": format_tooltip(
        "Edit Selected File Override in Settings Panel",
        "Switches the right-hand Settings Panel into File Override scope so you can inspect or edit every setting for the selected file(s) without modifying your Global Defaults.",
        tip="Switch back to 'Global Defaults' at the top of the Settings Panel anytime — your global settings remain completely untouched.",
    ),
    "btn_reset_override": format_tooltip(
        "Reset File Override to Global",
        "Clears the per-file settings override on the selected file(s) so they inherit Global Defaults again.",
    ),
    "btn_clear_page_ov": format_tooltip(
        "Clear Per-Page Overrides",
        "Removes all manual per-page classification overrides on the selected file(s) without opening the Inspector.",
    ),
}


# ----------------------------------------------------------------------
# Static Tooltip Dictionaries — Queue Table
# ----------------------------------------------------------------------

QUEUE_HEADER_TOOLTIPS: dict[int, str] = {
    0: format_tooltip(
        "Filename",
        "Input PDF filename. Hover over any cell for the full file path, output path, and override summary.",
        tip="Double-click any row to open the PDF Inspector, or right-click for per-file override actions.",
    ),
    1: format_tooltip(
        "Page Count",
        "Total pages detected when the PDF was added (shows '—' if encrypted prior to password entry). Hover finished rows for the page classification breakdown.",
    ),
    2: format_tooltip(
        "Per-File Profile / Override",
        "Choose 'Global (Default)' to follow Global Defaults, or assign a dedicated built-in/custom preset (or Custom Override) to this specific PDF.",
        tip="Select a file and switch the Settings Panel to 'Selected File' (or click Edit Override) to customize any setting for that file without changing Global Defaults.",
    ),
    3: format_tooltip(
        "Original File Size",
        "Size of the input PDF on disk before compression. Hover any cell to see the exact byte count.",
    ),
    4: format_tooltip(
        "Compressed File Size",
        "Size of the resulting compressed PDF after completion. Hover for exact bytes, engine used, and compression duration.",
    ),
    5: format_tooltip(
        "Size Savings",
        "Net byte reduction and percentage saved compared to the original file (highlighted green when smaller). Hover for exact ratio and details.",
    ),
    6: format_tooltip(
        "Job Status",
        "Current state of the file (Queued, Analyzing, Compressing, Done, Done (Kept Orig), Skipped, Error, or Cancelled). Hover for full status message, Target-Size pass history, and warnings.",
    ),
    7: format_tooltip(
        "Row Actions",
        "Quick actions for this PDF: Inspect/Compare, Open output PDF, Reveal in Windows Explorer, Retry compression, or Remove from queue.",
    ),
}

QUEUE_TOOLTIPS: dict[str, str] = {
    "drop_hint": format_tooltip(
        "Drag & Drop Area",
        "Drop one or more PDF files or folders directly from Windows Explorer to queue them immediately.",
        tip="Subfolder scanning is controlled by 'Scan dropped/added folders recursively' in the Output & Tools tab.",
    ),
    "summary_label": format_tooltip(
        "Queue Summary",
        "Aggregate totals across all queued files and total bytes saved across completed jobs in the current session.",
    ),
    "row_override_combo": format_tooltip(
        "Per-File Settings Override",
        "Select 'Global (Default)' to inherit Global Defaults, or choose any preset to override settings for this PDF only.",
        tip="Use the 'Selected File' scope toggle at the top of the Settings Panel (or right-click the row) to customize individual settings for this file without altering Global Defaults.",
    ),
    "row_inspect": format_tooltip(
        "Inspect & Compare PDF",
        "Open the Inspector dialog to view the byte-size breakdown, estimate compressed output size, visually compare Before/After pages, and set per-page overrides.",
    ),
    "row_open": format_tooltip(
        "Open Compressed PDF",
        "Launch the compressed output PDF in your default Windows PDF viewer.",
        caution="Enabled once compression finishes and produces an output file on disk.",
    ),
    "row_reveal": format_tooltip(
        "Reveal in Windows Explorer",
        "Open Windows Explorer with the compressed PDF highlighted (or the original input PDF if not yet compressed).",
    ),
    "row_retry": format_tooltip(
        "Retry Job",
        "Reset this row back to Queued so it will be re-compressed with your current settings the next time you click Compress Queue.",
    ),
    "row_remove": format_tooltip(
        "Remove from Queue",
        "Remove this file from the queue table without deleting anything on disk.",
        caution="Disabled while the file is actively being analyzed or compressed.",
    ),
}


# ----------------------------------------------------------------------
# Static Tooltip Dictionaries — Settings Panel
# ----------------------------------------------------------------------

SETTINGS_TAB_TOOLTIPS: dict[int, str] = {
    0: format_tooltip(
        "Images Tab",
        "Configure standard and born-digital raster image downsampling, codec, quality, perceptual SSIM floor, color conversion, image optimizations, and Acrobat-Max scanned photo & Hybrid MRC page routing.",
    ),
    1: format_tooltip(
        "1-Bit & JBIG2 Tab",
        "Configure Acrobat-Max scanned-page 1-bit routing, binarization (Sauvola/Otsu/Fixed), scan cleanup (de-yellowing, despeckle, margin/punch-hole removal, stroke smoothing, deskew), and JBIG2 vs. CCITT Group 4 encoding.",
    ),
    2: format_tooltip(
        "Structure Tab",
        "Configure target PDF version, font subsetting, invisible OCR font zeroing, Flate/Zopfli stream recompression, vector coordinate compaction, resource pruning, deduplication, object streams, and Fast Web View linearization.",
    ),
    3: format_tooltip(
        "Cleanup Tab",
        "Strip non-essential bloat and private data: metadata/XMP, /PieceInfo, thumbnails, annotations, bookmarks, hyperlinks, JavaScript, embedded attachments, accessibility structure tags, hidden OCG layers, CMYK output intents, and AcroForm fields.",
    ),
    4: format_tooltip(
        "Output & Tools Tab",
        "Set output destination folder, filename suffix, subfolder mirroring, collision handling, anti-inflation safety, recursive folder scanning, and custom Ghostscript / jbig2enc executable paths.",
    ),
}

SETTINGS_TOOLTIPS: dict[str, str] = {
    # Scope Bar & Override Banner
    "btn_scope_global": format_tooltip(
        "Global Defaults Scope",
        "View and edit the Global Defaults that apply to all queue files set to 'Global (Default)'.",
        tip="Switching back to Global Defaults never deletes any per-file overrides you created.",
    ),
    "btn_scope_file": format_tooltip(
        "Selected File Override Scope",
        "View and edit every compression setting for the selected file(s) without overwriting your Global Defaults.",
        tip="All tabs (Images, 1-Bit & JBIG2, Structure, Cleanup) and Target File Size are available per file.",
    ),
    "btn_scope_reset": format_tooltip(
        "Reset Override to Global Defaults",
        "Remove the per-file custom override so this file inherits Global Defaults again.",
    ),
    "btn_scope_copy_global": format_tooltip(
        "Copy File Settings to Global Defaults",
        "Promote the currently displayed file override settings to become your new Global Defaults.",
    ),
    # Preset & Mode Card
    "combo_preset": format_tooltip(
        "Compression Preset",
        "Select a built-in profile or a saved custom preset to populate all compression tabs in one click.",
        bullets=[
            ("Lossless Optimize", "Zero visual loss — structural optimization, Flate/Zopfli, EXIF stripping, deduplication."),
            ("Print / Prepress", "300 DPI, JPEG Q90, preserves original colorspaces and metadata."),
            ("Ebook / Balanced", "150 DPI, JPEG Q75, sRGB, font subsetting, Fast Web View."),
            ("Web / Screen", "100 DPI, JPEG Q65, strips metadata/thumbnails/CMYK intents."),
            ("Maximum Compression (Standard)", "85 DPI, JPEG Q50, aggressive cleanup for general PDFs."),
            ("Acrobat-Style Maximum", "Smart hybrid pipeline: 1-bit JBIG2/CCITT text scans + Hybrid MRC + JPX photos + crisp vector pages."),
        ],
        tip="Hover over individual items inside the dropdown to see each preset's exact details.",
    ),
    "btn_save_preset": format_tooltip(
        "Save as New Preset",
        "Save all current settings across every tab as a new reusable custom preset stored in custom_presets.json (alongside PDFCompressor.exe in the portable build, or in %APPDATA%\\PDFCompressor\\ otherwise).",
        tip="Use 'Update' when modifying an existing custom preset in place.",
    ),
    "btn_update_preset": format_tooltip(
        "Update Active Custom Preset",
        "Save your modified tab settings directly into the currently selected custom preset.",
        tip="Choose 'Save as New Preset…' instead if you want to keep the original unchanged.",
    ),
    "btn_preset_menu": format_tooltip(
        "Preset Actions & Manage Presets (⋯)",
        "Open the preset menu to update, save as new, revert, rename/edit description, duplicate, customize built-in presets, hide or delete presets, pin a startup default (★), import/export JSON presets, or open Manage Compression Presets.",
    ),
    "btn_revert_preset": format_tooltip(
        "Revert Unsaved Preset Changes",
        "Reset all compression tabs back to the saved values of the currently selected preset.",
    ),
    "btn_dup_preset": format_tooltip(
        "Duplicate Preset",
        "Clone the selected preset's saved settings (built-in or custom) into a new editable custom preset.",
        tip="Any unsaved tab edits stay intact as modified (•) on the active preset so you can immediately Update or Revert them.",
    ),
    "btn_del_preset": format_tooltip(
        "Delete Custom Preset",
        "Permanently remove the currently selected custom preset.",
        caution="Built-in presets cannot be deleted, only hidden.",
    ),
    "btn_hide_preset": format_tooltip(
        "Hide Built-in Preset",
        "Hide this built-in preset from the Settings Panel and Queue Override dropdowns. Hidden built-ins can be restored anytime in Manage Compression Presets and remain usable via CLI --preset.",
    ),
    "btn_hide_custom_preset": format_tooltip(
        "Hide Custom Preset",
        "Hide this custom preset from the Settings Panel and Queue Override dropdowns without deleting it. Hidden presets can be restored anytime in Manage Compression Presets.",
    ),
    "btn_imp_preset": format_tooltip(
        "Import Preset or Pack JSON",
        "Load a single .json preset file or a multi-preset pack .json bundle from disk into your custom presets list.",
    ),
    "btn_exp_preset": format_tooltip(
        "Export Preset JSON",
        "Save the active preset (or current manual settings) with the current tab values to a portable .json file for backup or sharing.",
    ),
    "menu_rename_preset": format_tooltip(
        "Rename / Edit Description",
        "Edit the display name and description notes of the active custom preset without altering its saved compression settings.",
    ),
    "menu_manage_presets": format_tooltip(
        "Manage Compression Presets",
        "Open the Preset Manager dialog to reorder presets, hide or restore built-in and custom presets, edit names & descriptions, configure launch behavior, and export preset packs.",
    ),
    "mgr_list": format_tooltip(
        "Ordered Presets List",
        "Drag rows (or use ↑ Up / ↓ Down) to rearrange presets across every dropdown, including placing custom presets above built-ins. Uncheck any preset to hide it.",
    ),
    "mgr_move_up": format_tooltip(
        "Move Preset Up",
        "Move the selected preset one slot higher in the Settings Panel and Queue Override dropdowns.",
    ),
    "mgr_move_down": format_tooltip(
        "Move Preset Down",
        "Move the selected preset one slot lower in the Settings Panel and Queue Override dropdowns.",
    ),
    "mgr_toggle_builtins": format_tooltip(
        "Hide or Show All Built-in Presets",
        "Hide all six built-in presets in one click for a 100% custom workflow, or restore all built-in presets.",
        tip="When all built-in presets are hidden and no custom presets exist, the app runs cleanly in manual 'Custom Settings' mode.",
    ),
    "mgr_reset_order": format_tooltip(
        "Reset Order & Visibility",
        "Restore all hidden built-in and custom presets and reset the dropdown order back to built-ins followed by custom presets.",
    ),
    "mgr_import": format_tooltip(
        "Import Preset or Pack JSON",
        "Import a single preset .json file or a multi-preset pack .json bundle.",
    ),
    "mgr_export": format_tooltip(
        "Export Selected Preset JSON",
        "Export only the currently selected preset in the list to a standalone .json file for backup, sharing, or CLI --preset use.",
    ),
    "mgr_export_pack": format_tooltip(
        "Export Custom Preset Pack",
        "Export all custom presets (along with your current sort order and hidden preset visibility) into a single portable .json pack.",
    ),
    "mgr_set_startup": format_tooltip(
        "Set as Startup Default (★)",
        "Pin the selected preset as your fallback Startup Default when 'Remember last active settings on launch' is turned off (or on a fresh session).",
    ),
    "mgr_customize_builtin": format_tooltip(
        "Customize Built-in (Clone & Hide)",
        "Clone this built-in preset's default settings into an editable custom preset in the exact same position and automatically hide the original built-in.",
        tip="Any unsaved tab edits on the active preset stay intact as modified (•) on the new custom preset so you can immediately Update or Revert them.",
    ),
    "mgr_toggle_single_vis": format_tooltip(
        "Toggle Built-in Visibility",
        "Show or hide the selected built-in preset in the Settings Panel and Queue Override dropdowns.",
    ),
    "mgr_toggle_custom_vis": format_tooltip(
        "Toggle Custom Preset Visibility",
        "Show or hide the selected custom preset in the Settings Panel and Queue Override dropdowns without deleting it.",
    ),
    "mgr_edit_name": format_tooltip(
        "Custom Preset Name",
        "Display name shown in the Settings Panel and Queue Override dropdowns.",
    ),
    "mgr_edit_desc": format_tooltip(
        "Custom Preset Description",
        "Summary shown below the preset selector and inside hover tooltips.",
    ),
    "mgr_apply_meta": format_tooltip(
        "Apply Name & Notes",
        "Save the edited name and description to this custom preset.",
    ),
    "mgr_remember_last": format_tooltip(
        "Remember Last Active Settings on Launch",
        "Automatically save your active preset and any unsaved manual tweaks across all compression tabs when closing the app or starting a batch, and restore them on next launch.",
        tip="Uncheck to always boot cleanly into your pinned Startup Default (★) preset on launch.",
    ),
    "mgr_done": format_tooltip(
        "Close Preset Manager",
        "Close Manage Compression Presets and return to the workspace.",
    ),
    "rb_preset_mode": format_tooltip(
        "Preset / Custom Settings Mode",
        "Run a single deterministic compression pass using the exact DPI, quality, codec, structure, and cleanup settings configured in the tabs below.",
    ),
    "rb_target_mode": format_tooltip(
        "Target File Size Mode",
        "Automatically compress each PDF to fit under a specific megabyte budget (ideal for email limits and upload portals).",
        bullets=[
            ("Pass 1 (Lossless)", "Tries lossless structural optimization first — stops immediately if already under target."),
            ("Binary Search", "Steps monotonically along a DPI & quality ladder down to your minimum floors to maximize visual fidelity under the budget."),
        ],
        tip="Watch the live activity log at the bottom-left to see each search pass's DPI, quality, and resulting MB.",
    ),
    "target_mb": format_tooltip(
        "Target Maximum File Size (MB)",
        "Upper file-size ceiling in megabytes that each compressed PDF should stay at or below.",
        tip="Pass 1 always tries lossless compression first; lossy downsampling only runs if the lossless output still exceeds this limit.",
    ),
    "min_dpi": format_tooltip(
        "Minimum Quality Floor (DPI)",
        "Lowest image resolution allowed during Target File-Size binary search (36–300 DPI).",
        bullets=[
            ("Safety net", "Prevents text and charts from becoming illegible on very tight size targets."),
            ("If unreachable", "If the target MB cannot be reached above this floor, the smallest output at the floor is saved with a warning."),
        ],
    ),
    "min_quality": format_tooltip(
        "Minimum JPEG / JP2 Quality Floor",
        "Lowest lossy image quality (10–95) permitted during Target File-Size binary search.",
        tip="Keep at 35–50 to avoid severe compression blocks; lower to 20–30 only for strict upload caps.",
    ),
    "max_passes": format_tooltip(
        "Maximum Search Passes",
        "Maximum number of compression attempts per file (2–12, including the Pass 1 lossless check).",
        bullets=[
            ("More passes (6–8)", "Allows binary search to converge closer to the target MB with higher final image quality."),
            ("Fewer passes (3–4)", "Finishes faster on large batches, with slightly coarser quality steps."),
        ],
    ),
    # Images Tab
    "g_img_std": format_tooltip(
        "Standard & Born-Digital Images",
        "Controls raster image downsampling, codec, quality, and color space conversion for Ghostscript/Python pipelines and for embedded images on born-digital pages in Acrobat-Max mode.",
    ),
    "g_img_opt": format_tooltip(
        "Image Optimizations",
        "Targeted lossless and safe raster cleanup passes applied to embedded PDF image streams.",
    ),
    "chk_downsample": format_tooltip(
        "Enable Image Downsampling",
        "Allow raster images whose effective resolution exceeds their Threshold DPI to be resized down to their Target DPI.",
        tip="Uncheck to preserve original pixel dimensions (required for lossless or resolution-sensitive archival workflows).",
    ),
    "color_dpi_row": format_tooltip(
        "Color Image Target / Threshold DPI",
        "Controls downsampling of RGB and CMYK color images: only images exceeding the Threshold DPI (right) are resized down to the Target DPI (left).",
        tip="Setting Threshold ~1.2×–1.5× above Target avoids softening images that are already close to the target resolution.",
    ),
    "color_dpi": format_tooltip(
        "Color Target DPI",
        "Destination resolution (36–1200 DPI) when downsampling color images.",
        bullets=[
            ("300 DPI", "Print & prepress quality."),
            ("150 DPI", "Balanced ebook & desktop reading (recommended)."),
            ("72–100 DPI", "Compact web viewing & email attachments."),
        ],
    ),
    "color_thresh": format_tooltip(
        "Color Downsample Threshold DPI",
        "Minimum effective rendered DPI above which a color image triggers downsampling.",
        tip="Example: Target 150 / Threshold 225 leaves 180–200 DPI images untouched while shrinking 300–600 DPI photos to 150 DPI.",
    ),
    "gray_dpi_row": format_tooltip(
        "Grayscale Image Target / Threshold DPI",
        "Controls downsampling of 8-bit grayscale images: only images exceeding the Threshold DPI (right) are resized down to the Target DPI (left).",
    ),
    "gray_dpi": format_tooltip(
        "Grayscale Target DPI",
        "Destination resolution (36–1200 DPI) when downsampling 8-bit grayscale images.",
        tip="150 DPI is crisp for screen reading; use 200–300 DPI for finely shaded diagrams or print.",
    ),
    "gray_thresh": format_tooltip(
        "Grayscale Downsample Threshold DPI",
        "Minimum effective rendered DPI above which a grayscale image triggers downsampling.",
    ),
    "mono_dpi_row": format_tooltip(
        "Monochrome (1-Bit) Target / Threshold DPI",
        "Controls downsampling of existing 1-bit black-and-white images: only images exceeding the Threshold DPI (right) are resized down to the Target DPI (left).",
        tip="1-bit images compress extremely tightly, so keeping 300–600 DPI preserves crisp small text at very little size cost.",
    ),
    "mono_dpi": format_tooltip(
        "Monochrome Target DPI",
        "Destination resolution (36–1200 DPI) when downsampling 1-bit monochrome images.",
        tip="300 DPI is ideal for scanned text; 600 DPI is best for fine engineering schematics or small print.",
    ),
    "mono_thresh": format_tooltip(
        "Monochrome Downsample Threshold DPI",
        "Minimum effective rendered DPI above which a 1-bit monochrome image triggers downsampling.",
    ),
    "downsample_filter": format_tooltip(
        "Image Downsample Filter",
        "Resampling kernel used when resizing raster images to a lower DPI.",
        bullets=[
            ("Bicubic", "Sharp, smooth cubic interpolation — best all-around choice for photos and text."),
            ("Average", "Box-area pixel averaging — smooths scanner grain/moiré and compresses slightly smaller."),
            ("Subsample", "Nearest-neighbor pixel dropping — fastest, preserves hard edges on barcodes/pixel art, but aliases photos."),
        ],
    ),
    "img_codec": format_tooltip(
        "Image Compression Codec",
        "Encoding format applied to embedded raster images in Standard/Python pipelines and on Born-Digital vector pages inside Acrobat-Max.",
        bullets=[
            ("Auto (Shootout)", "Analyzes each image — uses progressive JPEG for photos and tests Indexed/Predicted Flate for UI screenshots and diagrams, keeping the smallest clean result."),
            ("JPEG", "Progressive Huffman-optimized JPEG (with MozJPEG if available). Best for photos with universal compatibility."),
            ("JPEG 2000", "Wavelet compression (/JPXDecode, PDF 1.5+). Usually 20–40% smaller than JPEG without 8×8 block artifacts."),
            ("Indexed Flate", "Palette-indexed / PNG Predictor 15 lossless Flate. Razor-sharp and tiny on charts, slides, and screenshots."),
            ("Flate / Lossless", "100% lossless /FlateDecode with PNG Predictor 15 & Zopfli. Zero artifacts, larger on photos."),
            ("JBIG2", "1-bit black-and-white scan compression (falls back to lossless CCITT Group 4 if jbig2enc is absent)."),
        ],
    ),
    "quality": format_tooltip(
        "JPEG / JPEG 2000 Quality",
        "Lossy compression fidelity (1–100) for standard image recompression.",
        bullets=[
            ("85–95", "Near-transparent quality for print and archival photography."),
            ("70–80", "Sweet spot for ebooks, reports, and everyday reading."),
            ("50–65", "Strong compression for web distribution and small email files."),
            ("99–100", "Triggers lossless wavelet encoding when using JPEG 2000."),
        ],
    ),
    "ssim_floor": format_tooltip(
        "Perceptual SSIM Quality Guardrail",
        "Minimum luminance Structural Similarity (SSIM, 0.00 = Off) enforced per lossy-encoded image.",
        bullets=[
            ("How it works", "After encoding each image, fast SSIM is measured against the original; if it drops below this floor, quality automatically steps up (+8 per step, up to Q95)."),
            ("Recommended range", "0.95–0.97 protects detailed charts, diagrams, and text-heavy screenshots without bloating easy photos."),
        ],
        tip="Set to 0.00 (Off) for fixed quality and fastest throughput.",
    ),
    "color_conv": format_tooltip(
        "Color Space Conversion",
        "Controls whether embedded image color spaces are preserved or converted.",
        bullets=[
            ("Original", "Keeps CMYK, RGB, ICC profiles, and Grayscale untouched (best for print/prepress)."),
            ("Convert to sRGB", "Converts 4-channel CMYK (respecting embedded ICC profiles) to 3-channel sRGB (~25% less raw data and consistent screen colors)."),
            ("Convert to Grayscale", "Converts all color images to 1-channel 8-bit grayscale for substantial size savings."),
            ("Convert to Monochrome B&W", "Binarizes images to 1-bit black-and-white via the Python engine — extreme savings for line art, destroys shading/photos."),
        ],
    ),
    "chk_auto_gray": format_tooltip(
        "Auto-Demote Neutral RGB to Grayscale",
        "Detects 3-channel RGB images whose pixels carry virtually no color (99th-percentile chroma < 6) and safely converts them to 1-channel /DeviceGray.",
        tip="Saves 30–60% on black-and-white scans or grayscale figures accidentally saved as RGB, with zero visible change.",
    ),
    "chk_opt_smask": format_tooltip(
        "Optimize /SMask Alpha Channels",
        "Inspects soft transparency masks (/SMask) attached to PDF images and eliminates wasted alpha bytes.",
        bullets=[
            ("All-opaque masks", "Drops completely solid (100% opaque) redundant /SMask streams entirely."),
            ("Hard-edge masks", "Compresses purely binary transparency masks as 1-bit CCITT Group 4."),
            ("Soft alpha masks", "Recompresses smooth gradient masks using PNG Predictor 15 Flate/Zopfli."),
        ],
    ),
    "chk_crop_clipped": format_tooltip(
        "Trim Hidden Off-Page Image Pixels",
        "Physically crops away unseen pixels on exclusive (non-shared) axis-aligned images when more than 30% of the image lies outside the page's visible MediaBox/CropBox.",
        bullets=[
            ("Zero visual shift", "Recomputes the exact PDF placement matrix from integer pixel edges and retains a 2% safety bleed."),
            ("Safe guards", "Automatically skips shared images, rotated/skewed matrices, and masked images."),
        ],
    ),
    "chk_lossless_jpeg": format_tooltip(
        "Losslessly Strip JPEG Metadata Bloat",
        "Removes non-rendering EXIF, XMP, Photoshop IRB, comments, and embedded camera thumbnails from JPEG streams in Lossless mode without re-encoding pixels.",
        bullets=[
            ("Bit-exact pixels", "Preserves JFIF (APP0), ICC color profiles (APP2), Adobe CMYK transforms (APP14), and scan data verbatim."),
            ("MozJPEG pass", "When installed, also applies lossless Huffman/progressive optimization on standard RGB/Gray JPEGs."),
        ],
    ),
    # 1-Bit & JBIG2 Tab
    "acrobat_engine_hint": format_tooltip(
        "Acrobat-Style Maximum Hybrid Only",
        "1-bit scan binarization, scan preprocessing, JBIG2/CCITT routing, and Hybrid MRC / scanned photo settings only run when Compression Engine is set to 'Acrobat-Style Maximum Hybrid'.",
        tip="Select 'Acrobat-Style Maximum Hybrid' in Preset & Compression Mode above to enable these controls.",
    ),
    "g_bin": format_tooltip(
        "1-Bit Routing & Binarization",
        "Controls how scanned pages in Acrobat-Max mode are routed to 1-bit monochrome and thresholded into crisp black-and-white text scans.",
    ),
    "g_scan_clean": format_tooltip(
        "Scan Cleanup & Preprocessing",
        "Pre-binarization and morphological cleanup filters applied to scanned text pages in Acrobat-Max mode to improve legibility and JBIG2/CCITT compression.",
    ),
    "mono_mode": format_tooltip(
        "1-Bit Monochrome Routing Mode",
        "Decides which scanned pages are converted to ultra-compact 1-bit black-and-white in Acrobat-Max mode.",
        bullets=[
            ("Auto (Intelligent)", "Classifies each page automatically: converts text scans to 1-bit, preserves born-digital vectors, splits mixed pages via MRC, and keeps photos continuous-tone."),
            ("Force All Scans", "Converts every scanned page (including tinted/photo pages) to 1-bit monochrome for maximum reduction."),
            ("Off (Keep Color/Gray)", "Disables automatic 1-bit conversion; scans stay continuous-tone JPX/JPEG unless overridden per-page in the Inspector."),
        ],
    ),
    "mono_codec": format_tooltip(
        "1-Bit Monochrome Codec",
        "Compression encoder used for 1-bit scanned text pages and 1-bit Hybrid MRC text masks.",
        bullets=[
            ("Auto (Smart 1-Bit)", "Uses JBIG2 on multi-page text scans for shared-symbol savings; automatically chooses lossless CCITT Group 4 for single-page scans, sparse line art/schematics, PDF < 1.4, when CCITT is smaller, or when jbig2enc is not installed."),
            ("JBIG2", "Forces jbig2enc (/JBIG2Decode, PDF 1.4+) for smallest scanned books (falls back to CCITT Group 4 if jbig2enc is unavailable)."),
            ("CCITT Group 4 Only", "Forces 100% lossless fax-style /CCITTFaxDecode (Group 4) everywhere — zero symbol-substitution risk and universal PDF 1.2+ compatibility."),
        ],
    ),
    "text_dpi": format_tooltip(
        "Text Scan & MRC Mask DPI",
        "Target resolution (150–600 DPI) for 1-bit binarized text scans and Hybrid MRC text masks (never upscales above the source scan's native resolution).",
        bullets=[
            ("300 DPI", "Recommended default — sharp typography and crisp footnotes at tiny file sizes."),
            ("200–250 DPI", "Extra byte savings for clean, large-print office documents."),
            ("400–600 DPI", "Best for tiny fonts, dense math equations, or detailed technical drawings."),
        ],
    ),
    "bin_method": format_tooltip(
        "Binarization Thresholding Method",
        "Algorithm that separates dark ink from paper background when creating a 1-bit image.",
        bullets=[
            ("Auto (Sauvola / Otsu)", "Measures page illumination unevenness — picks fast global Otsu on clean flatbed scans and adaptive Sauvola on shadowed or aged pages."),
            ("Sauvola (Local Adaptive)", "Adapts the threshold locally around each pixel — excels on uneven lighting, phone photos, book spine shadows, and stains."),
            ("Otsu (Global)", "Computes a single page-wide threshold from luminance histogram — cleanest on evenly lit flatbed scans."),
            ("Fixed Threshold", "Uses the exact manual grayscale cutoff chosen on the Fixed Threshold slider below."),
        ],
    ),
    "fixed_thresh": format_tooltip(
        "Fixed Binarization Threshold",
        "Manual grayscale cutoff (20–240) active only when Binarization is set to 'Fixed Threshold'.",
        bullets=[
            ("Lower values (80–130)", "Only dark strokes become black — lighter output, suppresses gray background noise."),
            ("Higher values (170–220)", "Lighter grays become black — darker, bolder ink for faded originals."),
        ],
        caution="Disabled unless Binarization is set to Fixed Threshold.",
    ),
    "darkness_bias": format_tooltip(
        "Darkness / Bleed-Through Bias",
        "Fine-tunes thresholding sensitivity from -100% to +100% across Auto, Sauvola, and Otsu binarization.",
        bullets=[
            ("Negative (-10% to -50%)", "Suppresses faint show-through from reverse pages, paper texture, and scanner haze."),
            ("Zero (0%)", "Neutral balanced threshold."),
            ("Positive (+10% to +50%)", "Darkens faint pencil marks, light copier toner, and thin hairline fonts."),
        ],
    ),
    "chk_bg_norm": format_tooltip(
        "Background Normalization / De-Yellowing",
        "Estimates the smooth local paper background across the page and divides out uneven illumination, aged paper yellowing, and book-gutter shadows before binarization.",
        tip="Keep enabled for scanned books, newspapers, and smartphone scans; prevents large dark shadow blobs in 1-bit output.",
    ),
    "chk_despeckle": format_tooltip(
        "Auto-Despeckle (1–3 px Dust Removal)",
        "Removes isolated 1–3 pixel black scanner dust specks that are detached from real letter strokes.",
        tip="Improves visual cleanliness and boosts JBIG2 / CCITT compression without erasing punctuation periods or dots near text.",
    ),
    "chk_clean_margins": format_tooltip(
        "Clean Scanner Border Bars & Punch Holes",
        "Erases solid black scanner-lid bars along the outer 2.2% edges and binder punch holes inside the outer 4.5% left/right margin strips (only when separated from text by a clean white gutter).",
        tip="Eliminates dark photocopier borders and saves wasted border bytes while protecting flush-to-edge text.",
    ),
    "chk_stroke_smooth": format_tooltip(
        "Smooth 1-px Stroke Notches (kFill)",
        "Topology-preserving kFill morphological filter that trims 1-pixel staircase spurs along straight edges and fills isolated 1-pixel white pinholes inside black stems.",
        bullets=[
            ("Better compression", "Makes glyph shapes more uniform so JBIG2 symbol matching and CCITT run-lengths shrink further."),
            ("Safe topology", "Never thins 1-px lines, breaks stroke connectivity, or deletes punctuation dots."),
        ],
    ),
    "chk_auto_deskew": format_tooltip(
        "Auto-Deskew Tilted Scans",
        "Measures text-line tilt (0.35°–5.0°) via projection variance and rotates crooked scans upright before binarization.",
        bullets=[
            ("OCR-safe", "Automatically skips pages that already contain a hidden OCR text layer so selectable text positions never drift out of alignment."),
            ("Benefit", "Straighter lines improve readability and boost JBIG2/CCITT compression."),
        ],
    ),
    "halftone_protect": format_tooltip(
        "Halftone & Photo Protection",
        "Sensitivity (0%–100%) that prevents grayscale photographs, halftone prints, engravings, and shaded charts from being aggressively binarized to 1-bit.",
        bullets=[
            ("Higher (70–100%)", "Strictly protects shaded images and engravings as continuous-tone JPX/JPEG."),
            ("Default (55%)", "Balanced separation between text scans and grayscale photographs."),
            ("Lower (0–35%)", "More aggressively routes noisy/textured pages into 1-bit monochrome."),
        ],
    ),
    "group_jbig2": format_tooltip(
        "JBIG2 Symbol Encoding Options",
        "Configures how jbig2enc compresses 1-bit pages when 1-Bit Codec is Auto or JBIG2.",
        caution="Disabled when 'CCITT Group 4 Only' is selected above.",
    ),
    "jbig2_mode": format_tooltip(
        "JBIG2 Encoding Mode",
        "Controls the trade-off between bit-exact glyph fidelity and maximum multi-page symbol compression.",
        bullets=[
            ("Lossless (Exact)", "Generic JBIG2 with zero symbol substitution — 100% pixel-exact and usually 20–40% smaller than CCITT G4."),
            ("Safe High-Threshold Symbol", "Matches near-identical glyphs using a strict similarity threshold (0.90–0.98) to guard against digit/letter swaps (recommended default)."),
            ("Lossy Symbol + JBIG2Globals", "Shares one dictionary aggressively across page chunks for the smallest possible books."),
        ],
        caution="For legal, medical, financial, or engineering scans where exact digits are critical, choose Lossless or CCITT Group 4 Only.",
    ),
    "jbig2_thresh": format_tooltip(
        "Safe Symbol Similarity Threshold",
        "Minimum pixel similarity (0.90–0.98) required before Safe High-Threshold Symbol mode reuses a glyph template.",
        bullets=[
            ("0.95–0.98", "Very strict — near-zero character substitution risk, slightly larger file."),
            ("0.90–0.92", "Stronger multi-page dictionary savings while remaining significantly safer than default lossy JBIG2."),
        ],
        caution="Only active when JBIG2 Mode is set to Safe High-Threshold Symbol.",
    ),
    "jbig2_chunk": format_tooltip(
        "JBIG2Globals Page Chunk Size",
        "Number of 1-bit pages (10–300) grouped into each shared /JBIG2Globals symbol dictionary.",
        bullets=[
            ("Larger chunks (75–150)", "More pages share the same font glyph dictionary, yielding smaller files on long books."),
            ("Smaller chunks (10–50)", "Lower encoding RAM usage and faster random-access page loading in PDF viewers."),
        ],
        caution="Disabled when JBIG2 Mode is Lossless or CCITT Group 4 Only is active.",
    ),
    "g_photo": format_tooltip(
        "Scanned Photo & Mixed MRC Pages (Acrobat-Max)",
        "Controls how the Acrobat-Style Maximum Hybrid engine compresses compound scanned pages (text mixed with photos/color highlights) and full-page continuous-tone scanned photographs.",
    ),
    "mixed_mode": format_tooltip(
        "Mixed Text + Color Page Strategy",
        "How Acrobat-Max compresses scanned pages containing both crisp text and continuous-tone photos, colored boxes, or stamps.",
        bullets=[
            ("Auto (Hybrid MRC / ROI)", "Automatically chooses the smaller, cleaner option per page between Hybrid MRC and Photo ROI Cutouts."),
            ("Hybrid 2/3-Layer MRC", "Separates razor-sharp 300 DPI 1-bit text (/ImageMask) over a text-inpainted low-DPI background (plus an optional colored-ink foreground layer)."),
            ("1-Bit Base + Photo ROI Cutouts", "Keeps a full-page 300 DPI 1-bit text base and places tightly cropped continuous-tone photo patches only over image regions."),
            ("Off (Whole-Page Photo)", "Compresses the entire mixed page as a single continuous-tone image at Photo Target DPI (simplest structure, larger file, softer text)."),
        ],
    ),
    "mrc_bg_dpi": format_tooltip(
        "MRC Background Layer DPI",
        "Resolution (72–250 DPI) for the text-inpainted background layer in Hybrid MRC pages.",
        tip="Because all crisp text strokes live in the separate 300 DPI 1-bit mask layer, 100–130 DPI background keeps photos smooth while slashing file size.",
        caution="Disabled when Mixed Text+Color Pages is set to Off.",
    ),
    "photo_dpi": format_tooltip(
        "Photo Page & ROI Cutout DPI",
        "Target resolution (72–300 DPI) for full-page continuous-tone photo scans and ROI photo cutouts in Acrobat-Max mode.",
        tip="150 DPI is ideal for screen reading; raise to 200–300 DPI for detailed photography or high-res reprints.",
    ),
    "photo_codec": format_tooltip(
        "Photo / MRC Layer Codec",
        "Continuous-tone encoder used for photo pages, ROI cutouts, and MRC background/foreground layers in Acrobat-Max mode.",
        bullets=[
            ("JPEG 2000 (/JPXDecode)", "Wavelet compression (OpenJPEG JP2) — typically 25–40% smaller than JPEG at matching visual quality with no 8×8 blocking (PDF 1.5+)."),
            ("JPEG (/DCTDecode)", "Progressive Huffman-optimized JPEG — fastest decoding and universal compatibility with older PDF viewers and printers."),
        ],
    ),
    "photo_quality": format_tooltip(
        "Photo / MRC Quality",
        "Visual quality (1–100) for Acrobat-Max photo pages, ROI cutouts, and MRC background/foreground layers.",
        tip="Mapped to OpenJPEG PSNR dB (25–49 dB, lossless at 99–100) for JPEG 2000, or standard encoder quality for JPEG.",
    ),
    # Structure Tab
    "g_struct_fmt": format_tooltip(
        "PDF Format & Fonts",
        "Controls output PDF version compatibility and font-program size reduction.",
    ),
    "g_struct_opt": format_tooltip(
        "Streams & Object Optimization",
        "Structural PDF optimizations that shrink content streams, deduplicate shared resources, pack cross-reference tables, and optimize web streaming.",
    ),
    "engine": format_tooltip(
        "Compression Engine",
        "Core processing pipeline used to optimize and rebuild each PDF.",
        bullets=[
            ("Auto (Ghostscript / Python)", "Uses Ghostscript pdfwrite when installed for deep font subsetting and rewrite; falls back cleanly to Python when Ghostscript is missing or when JPX / Indexed Flate / Monochrome is requested."),
            ("Acrobat-Style Maximum Hybrid", "Page-by-page intelligent pipeline: preserves crisp vector pages while optimizing embedded graphics, splits mixed scans via MRC, binarizes text scans to JBIG2/CCITT, and encodes photos as JPX/JPEG."),
            ("Ghostscript (pdfwrite)", "Forces Ghostscript distiller rewrite plus pikepdf post-cleanup (falls back to Python if Ghostscript is not installed)."),
            ("Python (pikepdf + Pillow)", "Pure-Python structural and in-place XObject optimizer — preserves original document tree, supports Lossless mode, JPX, Indexed Flate, and SSIM guardrails without external CLI tools."),
        ],
    ),
    "pdf_ver": format_tooltip(
        "Target PDF Version",
        "Compatibility level written to the output PDF header, which also gates structural features.",
        bullets=[
            ("PDF 1.5 (Recommended)", "Enables compressed object streams (/ObjStm), JBIG2, and JPEG 2000 for maximum compression."),
            ("PDF 1.7", "ISO 32000-1 modern standard with full support for object streams, JBIG2, and JPEG 2000."),
            ("PDF 1.4", "Supports transparency and JBIG2, but disables PDF 1.5 compressed object streams."),
            ("PDF 1.3 / 1.2", "Legacy compatibility — disables object streams and forces 1-bit scans to lossless CCITT Group 4."),
        ],
    ),
    "chk_subset_fonts": format_tooltip(
        "Subset Embedded Fonts",
        "Removes unused glyph definitions from embedded TrueType, OpenType, and CFF fonts via PyMuPDF (and Ghostscript) so only characters actually used in the PDF are stored.",
        tip="Can reclaim several megabytes on PDFs embedding full Unicode or CJK font families, with zero visual change.",
    ),
    "chk_opt_ocr_fonts": format_tooltip(
        "Zero-Byte Invisible OCR Fonts (3 Tr)",
        "Finds embedded font programs that are used exclusively for invisible OCR text layers (rendering mode '3 Tr') and strips their unused glyph outlines while keeping text search, selection, and copy-paste 100% functional.",
        tip="Often saves 200 KB – 5 MB on OCR'd scanned books from Acrobat, ABBYY, or Tesseract.",
    ),
    "chk_compress_streams": format_tooltip(
        "Compress & Recompress Flate Streams",
        "Compresses uncompressed content streams and re-packs existing /FlateDecode streams at maximum Deflate level 9 (or Zopfli when installed), while preserving PNG Predictor /DecodeParms.",
        tip="100% lossless — recommended for every profile.",
    ),
    "chk_compact_vectors": format_tooltip(
        "Compact Vector Path Precision (0.01 pt)",
        "Rounds overly verbose floating-point coordinates (>2 decimal places) on vector path operators (m, l, c, v, y, re) in sizable content streams (>4 KB) to 0.01 pt (~0.0035 mm).",
        tip="Dramatically shrinks bloated CAD exports, GIS maps, Illustrator graphics, and matplotlib plots with imperceptible sub-pixel accuracy.",
    ),
    "chk_prune_res": format_tooltip(
        "Prune Unused Per-Page Resources",
        "Removes orphaned /Font and /XObject entries listed in exclusive per-page /Resources dictionaries that are never invoked by the page's drawing stream.",
        caution="Automatically skips shared resource dictionaries and pages with annotations or inheriting Form XObjects to guarantee safety.",
    ),
    "chk_obj_streams": format_tooltip(
        "PDF 1.5+ Compressed Object Streams",
        "Packs PDF dictionaries, arrays, and cross-reference tables into Flate-compressed /ObjStm containers.",
        tip="100% lossless structural savings, especially effective on long multi-page documents. Requires Target PDF Version 1.5 or higher.",
    ),
    "chk_dedup_xobj": format_tooltip(
        "Deduplicate Identical Images, Fonts & ICC Profiles",
        "Hashes embedded image XObjects, font files, and /ICCBased color profiles with SHA-256 so repeated copies across pages share a single indirect PDF object.",
        tip="100% lossless — huge savings on slide decks, letterheads, watermarks, and merged reports.",
    ),
    "chk_struct_piece": format_tooltip(
        "Strip /PieceInfo Private Application Data",
        "Recursively deletes hidden /PieceInfo editor round-trip data embedded by Adobe Illustrator, Photoshop, InDesign, or Acrobat.",
        bullets=[
            ("Huge savings", "Frequently accounts for 30–90% of bloated design-tool PDFs."),
            ("Visual fidelity", "Zero impact on viewing or printing in any PDF reader."),
        ],
        caution="Strips native editable source layers if you later reopen the PDF inside Illustrator or Photoshop.",
    ),
    "chk_remove_unused": format_tooltip(
        "Remove Unreferenced / Orphaned Objects",
        "Purges unreachable PDF objects left behind by incremental saves, deleted pages, or stripped resources.",
        tip="100% lossless garbage collection.",
    ),
    "chk_linearize": format_tooltip(
        "Linearize for Fast Web View",
        "Reorders PDF objects and adds page hint tables so web browsers can display Page 1 immediately while streaming the rest of a large PDF over HTTP.",
        caution="Adds roughly 1–3% structural overhead; uncheck when optimizing for the absolute smallest local file size.",
    ),
    "chk_force_raster": format_tooltip(
        "Force Rasterize Born-Digital Vector Pages",
        "Routes even clean born-digital vector and native-text pages through the scan rasterization pipeline in Acrobat-Max mode.",
        caution="Not recommended — rasterizing destroys crisp scalable vector text, searchable/selectable text layers, and vector sharpness. Only use on pathological vector CAD/GIS PDFs with millions of tiny overlapping paths.",
    ),
    # Cleanup Tab
    "g_clean_meta": format_tooltip(
        "Metadata & Private Data",
        "Strips non-rendering document metadata, editor round-trip blobs (/PieceInfo), pre-rendered thumbnails, and CMYK output-intent ICC profiles.",
    ),
    "g_clean_elem": format_tooltip(
        "Interactive & Document Elements",
        "Strips or flattens annotations, bookmarks, hyperlinks, scripts, embedded attachments, accessibility tags, hidden layers, and interactive AcroForm fields.",
    ),
    "chk_strip_meta": format_tooltip(
        "Strip Document Info & XMP Metadata",
        "Deletes the PDF /Info dictionary (Author, Title, Subject, Creator, Producer, timestamps) and XML /Metadata (XMP) packets from the catalog and every page.",
        tip="Useful for privacy redaction and removing bulky XML edit histories.",
    ),
    "chk_strip_piece": format_tooltip(
        "Strip /PieceInfo Private App Data",
        "Removes hidden proprietary editor data (/PieceInfo) saved by Illustrator, Photoshop, InDesign, or Acrobat.",
        caution="Safe for all PDF viewers and printers, but removes native application round-trip editability.",
    ),
    "chk_strip_thumbs": format_tooltip(
        "Strip Embedded Page Thumbnails",
        "Removes pre-rendered /Thumb preview bitmaps stored on individual pages.",
        tip="Completely safe — every modern PDF viewer generates page thumbnails dynamically on demand.",
    ),
    "chk_strip_annots": format_tooltip(
        "Strip Annotations & Comments",
        "Permanently removes markup annotations such as sticky notes, highlights, text callouts, stamps, and ink drawings.",
        caution="Preserves hyperlinks and form widgets unless those are also separately stripped.",
    ),
    "chk_strip_bookmarks": format_tooltip(
        "Strip Bookmarks / Outlines",
        "Deletes the document's navigable Table of Contents outline tree (/Outlines).",
        caution="Leave unchecked for books, manuals, and long reference PDFs to preserve sidebar navigation.",
    ),
    "chk_strip_links": format_tooltip(
        "Strip Hyperlinks",
        "Removes clickable /Link annotations (both internal cross-references and external URLs). Visible text remains unchanged, but links will no longer be clickable.",
    ),
    "chk_strip_js": format_tooltip(
        "Strip JavaScript & Document Actions",
        "Removes embedded /JavaScript scripts, automatic /OpenAction triggers, and page/annotation /AA additional actions.",
        tip="Recommended when sanitizing untrusted PDFs for security.",
    ),
    "chk_strip_attach": format_tooltip(
        "Strip Embedded File Attachments",
        "Deletes files attached inside the PDF (/EmbeddedFiles and /AF associated files).",
        caution="Can reclaim substantial space if source spreadsheets, ZIPs, or documents were bundled inside the PDF, but those embedded files will be permanently removed.",
    ),
    "chk_strip_struct_tree": format_tooltip(
        "Strip Accessibility Structure Tags (/StructTreeRoot)",
        "Removes the semantic tag tree (/StructTreeRoot, /MarkInfo, /StructParents) used by screen readers and mobile text reflow.",
        bullets=[
            ("Size impact", "Often cuts 5–30% on heavily tagged exports from Microsoft Word, InDesign, or LaTeX."),
            ("Trade-off", "Breaks PDF/UA accessibility tagging and screen-reader structural navigation."),
        ],
    ),
    "chk_strip_hidden_layers": format_tooltip(
        "Strip Hidden Optional Content Layers (OFF OCGs)",
        "Permanently prunes Optional Content Groups (/OCProperties) whose default visibility is OFF, along with their hidden drawing blocks in page streams.",
        tip="Great for CAD blueprints and layered exports containing unused hidden draft layers; pruned layers can no longer be toggled on.",
    ),
    "chk_strip_output_intents": format_tooltip(
        "Strip /OutputIntents CMYK ICC Profiles",
        "Deletes document-level /OutputIntents (often 500 KB – 2 MB CMYK prepress ICC profiles embedded for PDF/X printing).",
        caution="Safe for screen and office viewing; keep unchecked when preparing files for commercial CMYK press workflows.",
    ),
    "combo_forms": format_tooltip(
        "AcroForm Interactive Field Handling",
        "Determines what happens to interactive PDF form fields (text boxes, checkboxes, dropdowns, signature widgets).",
        bullets=[
            ("Keep Form Fields", "Preserves all interactive fields so the form remains fillable."),
            ("Flatten Form Fields", "Bakes entered field values permanently into static page graphics via PyMuPDF and removes interactive widgets."),
            ("Remove Form Fields", "Deletes /AcroForm and all /Widget annotations completely (including entered field values)."),
        ],
    ),
    # Output & Tools Tab
    "g_out": format_tooltip(
        "Output Rules & Safety",
        "Controls where compressed PDFs are saved, how output filenames are built, how filename collisions are handled, and anti-inflation protection.",
    ),
    "out_mode": format_tooltip(
        "Output Destination Mode",
        "Choose whether compressed PDFs are saved beside each source file or collected into a single custom directory.",
    ),
    "suffix": format_tooltip(
        "Output Filename Suffix",
        "Text inserted before '.pdf' on each output filename (for example, '_compressed' turns 'report.pdf' into 'report_compressed.pdf').",
        tip="Leave blank when writing to a separate custom output folder if you want to keep the exact original filenames.",
    ),
    "out_dir": format_tooltip(
        "Custom Output Directory",
        "Destination folder used when Destination is set to 'Custom output directory'. Missing directories are created automatically.",
    ),
    "btn_browse_out": format_tooltip(
        "Browse Output Folder",
        "Select a target folder where all compressed PDFs will be saved.",
    ),
    "chk_mirror_dirs": format_tooltip(
        "Mirror Subfolder Hierarchy",
        "When compressing a folder into a custom output directory, recreates the original nested subfolder layout inside the destination instead of saving everything flat.",
        caution="Only applies when Destination is set to Custom output directory.",
    ),
    "collision": format_tooltip(
        "Existing Output File Policy",
        "Controls what happens if the computed output filename already exists on disk.",
        bullets=[
            ("Auto-rename", "Appends _1, _2, ... so existing files are never overwritten (safest default)."),
            ("Skip existing", "Leaves existing output untouched and marks the job Skipped (handy for resuming large batches)."),
            ("Overwrite", "Atomically replaces the existing file once compression succeeds."),
        ],
    ),
    "chk_keep_orig": format_tooltip(
        "Anti-Inflation Protection (Keep Original If Larger)",
        "Compares the finished output against the input file size — if compression yields an equal or larger file, discards the bloated output and copies the original file cleanly instead.",
        tip="Keep enabled so already-optimized PDFs never grow larger.",
    ),
    "chk_recursive": format_tooltip(
        "Recursive Folder Scanning",
        "When adding or dragging a folder into the queue, automatically searches all nested subdirectories for .pdf files.",
        tip="Uncheck to only enqueue PDFs directly inside the selected top-level folder.",
    ),
    "g_tools": format_tooltip(
        "External CLI Tools (Auto-Detected)",
        "Optional external executables automatically discovered on your system PATH and standard install folders, or overridden manually below.",
    ),
    "gs_path": format_tooltip(
        "Ghostscript Executable Path",
        "Optional manual override pointing to gswin64c.exe (or gs). Leave blank to auto-detect on PATH and standard Program Files\\gs folders.",
        tip="Ghostscript powers the pdfwrite engine and distiller font subsetting; without it, standard presets fall back cleanly to Python.",
    ),
    "btn_gs_browse": format_tooltip(
        "Browse for Ghostscript",
        "Locate gswin64c.exe (Windows 64-bit console Ghostscript) on disk.",
    ),
    "jbig2_path": format_tooltip(
        "jbig2enc Executable Path",
        "Optional manual override pointing to jbig2.exe (jbig2enc). Leave blank to auto-detect automatically.",
        tip="jbig2enc unlocks JBIG2 symbol dictionaries & multi-page JBIG2Globals for 1-bit scans; without it, 1-bit scans automatically use lossless CCITT Group 4.",
    ),
    "btn_jbig2_browse": format_tooltip(
        "Browse for jbig2enc",
        "Locate the jbig2.exe binary on disk.",
    ),
    "btn_redetect": format_tooltip(
        "Re-Detect External Tools",
        "Re-check custom paths, system PATH, and common Windows installation folders for Ghostscript and jbig2enc, refreshing status labels and the main window notice banner.",
    ),
}


# ----------------------------------------------------------------------
# ComboBox Per-Item Hover Tooltips
# ----------------------------------------------------------------------

DOWNSAMPLE_FILTER_ITEM_TOOLTIPS: dict[DownsampleFilter, str] = {
    DownsampleFilter.BICUBIC: format_tooltip(
        "Bicubic Resampling",
        "Smooth cubic interpolation — delivers crisp, natural-looking downsampled photos, gradients, and graphics.",
        tip="Best default choice for nearly all documents.",
    ),
    DownsampleFilter.AVERAGE: format_tooltip(
        "Average (Box) Resampling",
        "Averages pixel blocks evenly — reduces halftone moiré and scanner grain and can compress marginally smaller than Bicubic.",
    ),
    DownsampleFilter.SUBSAMPLE: format_tooltip(
        "Subsample (Nearest-Neighbor)",
        "Drops intermediate pixels without blending — fastest and keeps crisp hard edges on pixel art or barcodes, but introduces jagged aliasing on photos and text.",
    ),
}

IMAGE_CODEC_ITEM_TOOLTIPS: dict[ImageCodec, str] = {
    ImageCodec.AUTO: format_tooltip(
        "Auto (Photo JPEG / UI Indexed Shootout)",
        "Inspects each image's color count and edge sharpness — encodes photos with progressive JPEG (4:4:4 chroma for sharp colored graphics) and competes palette-indexed/PNG-predicted Flate on screenshots, slides, and diagrams, keeping the smallest clean winner.",
    ),
    ImageCodec.JPEG: format_tooltip(
        "JPEG (/DCTDecode Progressive)",
        "Progressive Huffman-optimized JPEG (with MozJPEG lossless optimization when installed). Small files and universal compatibility; best for continuous-tone photographs.",
    ),
    ImageCodec.JPX: format_tooltip(
        "JPEG 2000 (/JPXDecode)",
        "Wavelet-based OpenJPEG JP2 compression — typically 20–40% smaller than JPEG at equivalent quality without 8×8 block ringing. Supports lossless mode at Q99–100 (requires PDF 1.5+, handled by Python/Acrobat-Max).",
    ),
    ImageCodec.INDEXED_FLATE: format_tooltip(
        "Indexed Flate (UI / Diagrams)",
        "Palette-indexed (up to 256 colors) or PNG Predictor 15 /FlateDecode with Zopfli. Keeps UI screenshots, charts, slides, and line diagrams completely free of JPEG artifacts while staying very compact.",
    ),
    ImageCodec.FLATE: format_tooltip(
        "Flate / Lossless (PNG Predictor 15)",
        "100% lossless /FlateDecode using PNG adaptive row filtering (Predictor 15) and max Deflate/Zopfli. Zero quality loss, but much larger on photographs.",
    ),
    ImageCodec.JBIG2: format_tooltip(
        "JBIG2 (1-Bit Monochrome)",
        "1-bit black-and-white compression ideal for scanned text and line art (uses jbig2enc when installed, falling back to lossless CCITT Group 4).",
    ),
}

COLOR_CONV_ITEM_TOOLTIPS: dict[ColorConversion, str] = {
    ColorConversion.ORIGINAL: format_tooltip(
        "Original (Unchanged)",
        "Preserves every image's existing color space (CMYK, RGB, ICC profiles, Grayscale). Recommended for color-critical printing.",
    ),
    ColorConversion.SRGB: format_tooltip(
        "Convert to sRGB",
        "Converts 4-channel CMYK (using embedded ICC profiles for accurate tone mapping) and wide-gamut images to 3-channel sRGB, cutting raw image data ~25% and normalizing screen appearance.",
    ),
    ColorConversion.GRAYSCALE: format_tooltip(
        "Convert to Grayscale",
        "Converts all color images to 1-channel 8-bit grayscale — strong size reduction when color isn't needed.",
    ),
    ColorConversion.MONOCHROME: format_tooltip(
        "Convert to Monochrome B&W",
        "Binarizes images to pure 1-bit black-and-white via Python engine — extreme size reduction for pure text/drawings, but removes all shading and photographic gradients.",
    ),
}

MONO_MODE_ITEM_TOOLTIPS: dict[MonoConversionMode, str] = {
    MonoConversionMode.AUTO: format_tooltip(
        "Auto (Intelligent Classification)",
        "Analyzes every page: routes scanned text pages to crisp 1-bit, keeps born-digital vectors crisp, decomposes mixed text+color pages via MRC/ROI, and keeps full-page photos continuous-tone.",
    ),
    MonoConversionMode.FORCE_ALL_SCANS: format_tooltip(
        "Force All Scans to 1-Bit",
        "Binarizes every non-vector scanned page to 1-bit monochrome regardless of color or shading. Maximum compression for text-only bundles.",
    ),
    MonoConversionMode.OFF: format_tooltip(
        "Off (Keep Color / Grayscale)",
        "Disables automatic 1-bit binarization — scanned pages remain continuous-tone JPX or JPEG unless forced per-page in the Inspector.",
    ),
}

MONO_CODEC_ITEM_TOOLTIPS: dict[MonoCodec, str] = {
    MonoCodec.AUTO: format_tooltip(
        "Auto (Smart 1-Bit Selection)",
        "Uses JBIG2 on multi-page text scans for shared glyph-dictionary savings, and automatically switches to lossless CCITT Group 4 on single-page scans, sparse line art/schematics, PDF < 1.4, when CCITT is smaller, or when jbig2enc is absent.",
    ),
    MonoCodec.JBIG2: format_tooltip(
        "JBIG2 (/JBIG2Decode)",
        "Encodes 1-bit pages with jbig2enc (PDF 1.4+) using the JBIG2 Mode configured below. Falls back gracefully to CCITT Group 4 if jbig2enc is not installed.",
    ),
    MonoCodec.CCITT: format_tooltip(
        "CCITT Group 4 Only (/CCITTFaxDecode)",
        "Forces 100% lossless CCITT Group 4 (K=-1) on every 1-bit page — guaranteed zero character-substitution risk and universal compatibility down to PDF 1.2.",
    ),
}

BINARIZE_METHOD_ITEM_TOOLTIPS: dict[BinarizeMethod, str] = {
    BinarizeMethod.AUTO: format_tooltip(
        "Auto (Sauvola / Otsu)",
        "Measures background illumination uniformity per page — uses fast global Otsu on clean flatbed scans and local adaptive Sauvola on shadowed, yellowed, or camera scans.",
    ),
    BinarizeMethod.SAUVOLA: format_tooltip(
        "Sauvola (Local Adaptive)",
        "Computes a local sliding-window threshold using neighborhood mean and standard deviation. Best for uneven lighting, spine shadows, stains, and phone scans.",
    ),
    BinarizeMethod.OTSU: format_tooltip(
        "Otsu (Global Histogram)",
        "Computes one optimal page-wide luminance cutoff from the grayscale histogram. Fastest and cleanest on uniform flatbed scans.",
    ),
    BinarizeMethod.FIXED: format_tooltip(
        "Fixed Manual Threshold",
        "Applies the exact numeric threshold set by the Fixed Threshold slider below (pixels darker than the threshold become black ink).",
    ),
}

JBIG2_MODE_ITEM_TOOLTIPS: dict[JBIG2Mode, str] = {
    JBIG2Mode.LOSSLESS: format_tooltip(
        "Lossless (Exact, No Substitution)",
        "Bit-exact generic JBIG2 encoding with zero symbol matching — impossible to swap characters or digits, yet typically 20–40% smaller than CCITT Group 4.",
    ),
    JBIG2Mode.SAFE_SYMBOL: format_tooltip(
        "Safe High-Threshold Symbol",
        "Symbol-dictionary JBIG2 using your strict Safe Symbol Threshold (0.90–0.98) to prevent character/digit substitutions while still shrinking multi-page text scans dramatically.",
    ),
    JBIG2Mode.LOSSY_GLOBALS: format_tooltip(
        "Lossy Symbol + Multi-Page JBIG2Globals",
        "Aggressive cross-page symbol sharing via shared /JBIG2Globals dictionaries for maximum scanned-book compression.",
        caution="Avoid for financial, legal, or numeric tables where aggressive glyph matching could risk digit substitutions.",
    ),
}

MIXED_MODE_ITEM_TOOLTIPS: dict[MixedPageMode, str] = {
    MixedPageMode.AUTO: format_tooltip(
        "Auto (Hybrid MRC / ROI Cutout)",
        "Automatically tests and picks the best decomposition per mixed page — layered MRC for tinted/complex backgrounds, or tight Photo ROI cutouts over a 1-bit base for clean white paper.",
    ),
    MixedPageMode.MRC: format_tooltip(
        "Hybrid 2/3-Layer MRC",
        "Splits compound pages into a 300 DPI 1-bit /ImageMask text layer over an inpainted low-DPI photo/color background (plus an optional colored-ink foreground layer when ink isn't black).",
    ),
    MixedPageMode.ROI_CUTOUT: format_tooltip(
        "1-Bit Base + Photo ROI Cutouts",
        "Encodes the full page as crisp 300 DPI 1-bit text and pastes cropped 150 DPI continuous-tone photo rectangles only where figures/photos appear.",
    ),
    MixedPageMode.OFF: format_tooltip(
        "Off (Whole-Page Photo)",
        "Disables MRC/ROI splitting — mixed pages are compressed as one single continuous-tone JPX/JPEG image at Photo Target DPI.",
    ),
}

PHOTO_CODEC_ITEM_TOOLTIPS: dict[PhotoCodec, str] = {
    PhotoCodec.JPX: format_tooltip(
        "JPEG 2000 (/JPXDecode)",
        "Wavelet-based OpenJPEG JP2 compression — smoother gradients, zero 8×8 JPEG block artifacts, and 25–40% smaller files at matching visual quality (PDF 1.5+).",
    ),
    PhotoCodec.JPEG: format_tooltip(
        "JPEG (/DCTDecode)",
        "Progressive Huffman-optimized JPEG — fastest rendering and broadest support across legacy PDF viewers and office printers.",
    ),
}

ENGINE_ITEM_TOOLTIPS: dict[EngineKind, str] = {
    EngineKind.AUTO: format_tooltip(
        "Auto (Ghostscript / Python)",
        "Uses Ghostscript pdfwrite when installed, automatically falling back to pure-Python pikepdf/Pillow if Ghostscript is missing or when JPX / Indexed Flate / Monochrome is selected.",
    ),
    EngineKind.ACROBAT_MAX: format_tooltip(
        "Acrobat-Style Maximum Hybrid",
        "Intelligent per-page classifier & hybrid pipeline: preserves vector pages (while optimizing their embedded images), applies Hybrid MRC to mixed pages, 1-bit JBIG2/CCITT to text scans, and JPX/JPEG to photo pages.",
    ),
    EngineKind.GHOSTSCRIPT: format_tooltip(
        "Ghostscript (pdfwrite)",
        "Distills the PDF through Ghostscript's pdfwrite device plus pikepdf structural cleanup. Strong font subsetting and PostScript/PDF normalization (falls back to Python if unavailable).",
    ),
    EngineKind.PYTHON: format_tooltip(
        "Python (pikepdf + Pillow)",
        "Pure-Python structural and XObject optimizer — works everywhere with zero external dependencies, preserves PDF structure cleanly, and supports Lossless, JPX, Indexed Flate, and SSIM guardrails.",
    ),
}

PDF_VERSION_ITEM_TOOLTIPS: dict[str, str] = {
    "1.5": format_tooltip(
        "PDF 1.5 (Recommended)",
        "Enables compressed object streams (/ObjStm), cross-reference streams, JBIG2, and JPEG 2000 for optimal file size with broad modern viewer support.",
    ),
    "1.4": format_tooltip(
        "PDF 1.4",
        "Supports transparency and JBIG2, but disables PDF 1.5 compressed object streams (slightly larger structure overhead).",
    ),
    "1.3": format_tooltip(
        "PDF 1.3 (Legacy)",
        "Disables compressed object streams and forces 1-bit pages to lossless CCITT Group 4 instead of JBIG2.",
    ),
    "1.2": format_tooltip(
        "PDF 1.2 (Maximum Legacy)",
        "Broadest legacy compatibility (Acrobat 3+) — disables object streams and restricts 1-bit images to CCITT Group 4.",
    ),
    "1.7": format_tooltip(
        "PDF 1.7 (ISO 32000-1)",
        "Modern ISO standard supporting compressed object streams, JBIG2, JPEG 2000, and all advanced PDF features.",
    ),
}

FORM_HANDLING_ITEM_TOOLTIPS: dict[FormHandling, str] = {
    FormHandling.KEEP: format_tooltip(
        "Keep Form Fields",
        "Retains all interactive AcroForm fields intact so recipients can continue filling or editing them.",
    ),
    FormHandling.FLATTEN: format_tooltip(
        "Flatten Form Fields",
        "Permanently draws current field values into static page graphics via PyMuPDF and removes interactive widgets — ideal for finalizing completed forms.",
    ),
    FormHandling.REMOVE: format_tooltip(
        "Remove Form Fields",
        "Strips /AcroForm and all /Widget annotations entirely (including any entered field data).",
    ),
}

OUTPUT_MODE_ITEM_TOOLTIPS: dict[OutputMode, str] = {
    OutputMode.SAME_FOLDER: format_tooltip(
        "Same Folder as Input",
        "Saves each compressed PDF in the same directory as its source file using the configured filename suffix.",
    ),
    OutputMode.CUSTOM_DIR: format_tooltip(
        "Custom Output Directory",
        "Writes all compressed PDFs into the custom destination folder configured below (optionally mirroring source subfolders).",
    ),
}

COLLISION_ITEM_TOOLTIPS: dict[CollisionPolicy, str] = {
    CollisionPolicy.AUTO_RENAME: format_tooltip(
        "Auto-Rename (Add Numbering)",
        "Appends _1, _2, etc. when the target filename already exists so previous outputs are never lost.",
    ),
    CollisionPolicy.SKIP: format_tooltip(
        "Skip Existing Output",
        "Skips compressing any file whose target output already exists on disk (marks the row as Skipped).",
    ),
    CollisionPolicy.OVERWRITE: format_tooltip(
        "Overwrite Existing File",
        "Atomically replaces an existing output file once the new compressed version finishes cleanly.",
    ),
}


# ----------------------------------------------------------------------
# Static Tooltip Dictionaries — Inspector Dialog
# ----------------------------------------------------------------------

INSPECTOR_TAB_TOOLTIPS: dict[int, str] = {
    0: format_tooltip(
        "Visual Compare & Per-Page Overrides",
        "Inspect individual pages before and after compression using a draggable Split Curtain or Side-by-Side zoom, check automatic page classification, assign per-page overrides, and run fast single-page previews.",
    ),
    1: format_tooltip(
        "Size Breakdown Tab",
        "Analyze how bytes are distributed across PDF object categories (Images, Fonts, Content Streams, Metadata, /PieceInfo, Attachments, Annotations/Forms, Structure) comparing Before vs. After or Estimated output.",
    ),
}

INSPECTOR_TOOLTIPS: dict[str, str] = {
    "btn_estimate": format_tooltip(
        "Estimate Compressed Output Size",
        "Projects the full compressed file size and category breakdown before running the batch.",
        bullets=[
            ("Small PDFs", "Runs an exact dry-run compression of the whole document."),
            ("Larger PDFs", "Compresses a stratified representative sample of pages using your current settings and per-page overrides, reporting a projected size and confidence range."),
        ],
        tip="Results automatically populate the Size Breakdown tab with projected Before vs. Est. After bars.",
    ),
    "btn_estimate_cancel": format_tooltip(
        "Cancel Size Estimate",
        "Stop the running size estimation task immediately.",
    ),
    "estimate_summary": format_tooltip(
        "Projected Output Summary",
        "Shows original size, estimated output size (with low–high range for sampled estimates), projected percentage saved, and sampling coverage.",
    ),
    "btn_prev": format_tooltip(
        "Previous Page",
        "Navigate to the previous page in the PDF.",
    ),
    "spin_page": format_tooltip(
        "Page Selector",
        "Type or step to any page number to inspect its classification, override, and Before/After visual rendering.",
    ),
    "btn_next": format_tooltip(
        "Next Page",
        "Navigate to the next page in the PDF.",
    ),
    "zoom_fit": format_tooltip(
        "Zoom to Fit",
        "Scale the page cleanly to fit inside the viewport and reset the pan offset.",
    ),
    "zoom_100": format_tooltip(
        "Zoom 100%",
        "Display the 150 DPI rendered preview at 1:1 native pixel scale.",
    ),
    "zoom_200": format_tooltip(
        "Zoom 200%",
        "Magnify 2× to inspect text clarity, JPEG ringing, and binarization edges. Drag the image to pan.",
    ),
    "zoom_400": format_tooltip(
        "Zoom 400%",
        "Magnify 4× for pixel-level inspection of 1-bit strokes, JBIG2 glyph shapes, and Hybrid MRC mask boundaries.",
    ),
    "view_split": format_tooltip(
        "View Mode: Split Curtain",
        "Overlays Original (left) and Compressed (right) with a draggable blue divider handle. Click to switch to Side-by-Side mode.",
    ),
    "view_side_by_side": format_tooltip(
        "View Mode: Side-by-Side",
        "Shows Original on the left and Compressed on the right with synchronized panning and zooming. Click to switch back to Split Curtain mode.",
    ),
    "combo_override": format_tooltip(
        "Per-Page Compression Override",
        "Manually override the automatic page classifier for the currently displayed page only.",
        bullets=[
            ("Immediate save", "Overrides save automatically onto this queue job and take effect in Quick Preview, Size Estimation, and full Compression."),
            ("Hover options", "Open the dropdown and hover any option to see when to use it."),
        ],
    ),
    "btn_quick_preview": format_tooltip(
        "Quick Single-Page Preview",
        "Compresses only the currently viewed page (typically in <1–2 seconds) using your current Settings Panel configuration and this page's override, immediately loading the Before/After comparison and exact byte savings.",
    ),
    "hint_banner": format_tooltip(
        "Automated Optimization Hint",
        "Diagnostic recommendation generated by inspecting this PDF's object graph, dominant byte categories, /PieceInfo presence, and sampled page classifications.",
    ),
    "btn_close": format_tooltip(
        "Close Inspector",
        "Close this window and return to the main window. Any per-page overrides and settings changes remain saved.",
    ),
    "combo_file": format_tooltip(
        "Active PDF File",
        "Switch between any PDF currently in the queue without closing the Inspector.",
        tip="You can also click any file in the main window's queue to switch immediately.",
    ),
    "btn_prev_file": format_tooltip(
        "Previous Queued PDF",
        "Switch the Inspector to the previous PDF in the queue.",
    ),
    "btn_next_file": format_tooltip(
        "Next Queued PDF",
        "Switch the Inspector to the next PDF in the queue.",
    ),
    "btn_open_pdf": format_tooltip(
        "Open Another PDF",
        "Browse for a PDF file, add it to the queue, and immediately load it into the Inspector.",
    ),
    "btn_live_settings": format_tooltip(
        "Toggle Live Settings Drawer",
        "Show or hide the collapsible compression-tuning sidebar inside the Inspector.",
        tip="Changes sync two-way with the main window's Settings Panel and can automatically refresh the preview.",
    ),
    "combo_estimate_mode": format_tooltip(
        "Estimate Accuracy Mode",
        "Choose how many pages 'Estimate Output Size' samples when projecting compressed size.",
        bullets=[
            ("Fast (5p)", "Quickest projection — ideal while rapidly iterating on settings."),
            ("Balanced (12p)", "Samples more pages across strata for tighter confidence bounds."),
            ("Exact (All)", "Runs a full temporary dry-run compression of every page for an exact byte count."),
        ],
    ),
    "combo_view_mode": format_tooltip(
        "Visual Comparison Mode",
        "Switch how Before (or Pinned Baseline A) and After are displayed on the canvas.",
        bullets=[
            ("Split Curtain", "Draggable blue divider overlaying Before (left) and After (right)."),
            ("Side-by-Side", "Synchronized two-pane comparison with linked zoom and pan."),
            ("Diff Heatmap", "Color-coded pixel difference map highlighting JPEG/JP2 ringing, color shift, or stroke changes."),
        ],
    ),
    "combo_diff_gain": format_tooltip(
        "Diff Heatmap Amplification",
        "Multiplies pixel differences in Diff Heatmap mode so subtle compression artifacts become clearly visible.",
    ),
    "combo_render_dpi": format_tooltip(
        "Preview Render DPI",
        "Controls the resolution used when rasterizing PDF pages onto the comparison canvas.",
        tip="'Auto with Zoom' renders fast at 150 DPI for whole-page views and automatically sharpens to 225–300 DPI when zoomed in.",
    ),
    "btn_ocr_overlay": format_tooltip(
        "Toggle OCR / Selectable Text Overlay",
        "Draws translucent boxes over all selectable and invisible (3 Tr) text words on both Before and After pages so you can verify OCR text survived and stayed aligned.",
    ),
    "btn_pin_baseline": format_tooltip(
        "Pin Current Preview as Baseline A",
        "Locks the current compressed preview as the left-hand 'Baseline A' reference so you can change settings or presets and directly compare Compressed A vs. Compressed B.",
        tip="Click again to unpin and return to comparing Original vs. Compressed.",
    ),
    "btn_hold_orig": format_tooltip(
        "Hold to Peek Original (Space)",
        "Press and hold this button (or hold the Spacebar) to temporarily flash the untouched original page without moving the curtain.",
    ),
    "combo_page_filter": format_tooltip(
        "Filter Pages by Classification / Override",
        "Filter Prev/Next navigation to step only through pages of a specific detected type (e.g., Mixed MRC, Photo, 1-Bit Text, Vector, or Overridden pages).",
    ),
    "btn_bulk_override": format_tooltip(
        "Apply Override to Page Range or Matching Pages",
        "Apply the currently selected Per-Page Override to a custom page range (e.g., '1, 4-12, 84') or to every page sharing this page's automatic classification.",
    ),
    "btn_clear_overrides": format_tooltip(
        "Clear All Per-Page Overrides",
        "Reset every page in this PDF back to Automatic classification.",
    ),
    "chk_auto_preview": format_tooltip(
        "Auto-Update Preview",
        "Automatically re-compresses and refreshes the single-page preview (~400 ms after your last tweak) whenever you change settings, switch presets, change page overrides, or turn pages.",
        tip="Uncheck on very heavy pages if you prefer triggering previews manually with the Preview button or 'R'.",
    ),
    "btn_compress_now": format_tooltip(
        "Compress This PDF Now",
        "Compresses the currently inspected PDF using your live settings and per-page overrides, updates the queue row, and reloads the real compressed output right here.",
    ),
    "lbl_page_metrics": format_tooltip(
        "Detected Page Metrics",
        "Live diagnostic measurements for this page: effective raster DPI, color pixel share, halftone texture score, embedded image count, and OCR text status.",
    ),
    "combo_edit_scope": format_tooltip(
        "Settings Edit Scope",
        "Controls whether adjustments made in this Live Settings drawer update Global Settings for the whole queue or save as a Per-File Override for only the currently inspected PDF.",
    ),
}

EDIT_SCOPE_ITEM_TOOLTIPS: dict[str, str] = {
    "global": format_tooltip(
        "Global Settings (Whole Queue)",
        "Changes sync two-way with the main window's Settings Panel and apply to all queued files using Global settings.",
    ),
    "file": format_tooltip(
        "This File Only (Per-File Override)",
        "Changes save exclusively onto this PDF's per-file override without modifying your global Settings Panel or other queued files.",
    ),
}

ESTIMATE_MODE_ITEM_TOOLTIPS: dict[str, str] = {
    "fast": format_tooltip(
        "Fast (5 Pages)",
        "Samples up to 5 representative pages (or runs exact dry-run on <= 5-page PDFs) for quick feedback.",
    ),
    "balanced": format_tooltip(
        "Balanced (12 Pages)",
        "Samples up to 12 stratified pages for a tighter confidence range on large books and magazines.",
    ),
    "exact": format_tooltip(
        "Exact (All Pages)",
        "Compresses every page into a temporary dry-run PDF to report the exact final byte size.",
    ),
}

VIEW_MODE_ITEM_TOOLTIPS: dict[str, str] = {
    "split": format_tooltip(
        "Split Curtain",
        "Overlays Before (left) and After (right) with a draggable blue divider handle.",
    ),
    "side_by_side": format_tooltip(
        "Side-by-Side",
        "Displays Before and After side by side with synchronized zoom and pan.",
    ),
    "diff": format_tooltip(
        "Diff Heatmap",
        "Highlights per-pixel differences between Before and After using a blue-to-yellow-to-red intensity heatmap.",
    ),
}

DIFF_GAIN_ITEM_TOOLTIPS: dict[int, str] = {
    1: format_tooltip("1× Gain (Exact)", "Shows raw unamplified pixel differences."),
    4: format_tooltip("4× Gain (Balanced)", "Amplifies subtle JPEG/JP2 artifacts 4× for clear inspection."),
    10: format_tooltip("10× Gain (Micro-Diff)", "Amplifies tiny sub-visual color or compression differences 10×."),
}

RENDER_DPI_ITEM_TOOLTIPS: dict[int, str] = {
    0: format_tooltip(
        "Auto DPI (Zoom-Aware)",
        "Renders at 150 DPI for whole-page views and automatically upgrades to 225–300 DPI when zoomed in to 200%–400%.",
    ),
    150: format_tooltip("150 DPI (Fast)", "Fastest page rendering for quick browsing."),
    225: format_tooltip("225 DPI (Sharp)", "Sharper text and halftone rendering at medium zoom."),
    300: format_tooltip("300 DPI (Crisp)", "Print-resolution preview for inspecting 1-bit strokes and fine typography."),
}

PAGE_FILTER_ITEM_TOOLTIPS: dict[str, str] = {
    "all": format_tooltip("All Pages", "Step through every page in the document."),
    "mixed_scan": format_tooltip("Mixed MRC Pages", "Step only through compound text + color/photo pages."),
    "color_photo": format_tooltip("Color Photo Pages", "Step only through full-bleed color photo pages."),
    "grayscale_photo": format_tooltip("Grayscale Photo Pages", "Step only through continuous-tone grayscale photo/halftone pages."),
    "scanned_text": format_tooltip("1-Bit Text Scan Pages", "Step only through pages classified as monochrome text/line-art scans."),
    "born_digital": format_tooltip("Vector Pages", "Step only through born-digital vector/text pages."),
    "overridden": format_tooltip("Overridden Pages", "Jump exclusively between pages that have a manual Per-Page Override assigned."),
}

OVERRIDE_ITEM_TOOLTIPS: dict[PageOverride, str] = {
    PageOverride.AUTO: format_tooltip(
        "Auto (Automatic Classification)",
        "Let the page classifier automatically choose the optimal route (Vector, 1-Bit Text, Hybrid MRC, Grayscale Photo, or Color Photo).",
    ),
    PageOverride.FORCE_1BIT: format_tooltip(
        "Force 1-Bit JBIG2",
        "Force this page to 300 DPI 1-bit monochrome using JBIG2 (or CCITT Group 4 if CCITT Only is set or jbig2enc is absent). Ideal when a clean text scan was misclassified as a photo.",
    ),
    PageOverride.FORCE_1BIT_CCITT: format_tooltip(
        "Force 1-Bit CCITT Group 4",
        "Force this page to 100% lossless 1-bit CCITT Group 4 — zero symbol-substitution risk. Ideal for pages containing critical financial numbers, serial codes, or fine schematics.",
    ),
    PageOverride.FORCE_MRC: format_tooltip(
        "Force Hybrid MRC",
        "Force multi-layer Mixed Raster Content decomposition (sharp 300 DPI 1-bit text mask over a low-DPI inpainted color background) on a page with both text and photos or highlights.",
    ),
    PageOverride.FORCE_GRAYSCALE: format_tooltip(
        "Force Grayscale Photo",
        "Force continuous-tone grayscale encoding (JPX/JPEG) — rescues shaded pencil drawings, engravings, or black-and-white photographs that lose detail in 1-bit.",
    ),
    PageOverride.FORCE_COLOR: format_tooltip(
        "Force Color Photo",
        "Force full continuous-tone color encoding (JPX/JPEG) — preserves subtle colored figures, stamps, or illustrations that Auto might convert to grayscale or 1-bit.",
    ),
}

BREAKDOWN_HEADER_TOOLTIPS: dict[int, str] = {
    0: format_tooltip(
        "PDF Object Category",
        "Logical group of indirect PDF objects (every object is counted once without double-counting shared references). Hover any category row to see what it contains and which settings shrink it.",
    ),
    1: format_tooltip(
        "Before Size",
        "Estimated byte contribution of this category in the original input PDF.",
    ),
    2: format_tooltip(
        "Before Share (%)",
        "Percentage of the original PDF's total file size occupied by this category.",
    ),
    3: format_tooltip(
        "After / Estimated Size",
        "Byte contribution after compression (or projected size after running 'Estimate Output Size').",
    ),
    4: format_tooltip(
        "Byte Delta",
        "Net byte change (After minus Before). Negative green values indicate bytes saved.",
    ),
}

CATEGORY_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "Images": (
        "Embedded raster photographs, scanned page bitmaps, transparency /SMask streams, and page thumbnails.",
        "Adjust Images tab DPI/codec/quality, enable 1-Bit JBIG2/CCITT or Hybrid MRC in Acrobat-Max, or strip thumbnails.",
    ),
    "Fonts": (
        "Embedded TrueType, OpenType, Type1, and CID font programs stored inside the PDF.",
        "Enable 'Subset embedded fonts' and 'Zero-byte invisible OCR fonts (3 Tr)' in the Structure tab.",
    ),
    "Page Content Streams": (
        "Vector drawing paths, text placement operators, and reusable Form XObject content streams.",
        "Enable 'Compress & recompress Flate streams', 'Compact vector path precision (0.01 pt)', and 'Strip hidden Optional Content layers'.",
    ),
    "Metadata/XMP": (
        "Document Info dictionary (/Info: author, title, dates) and XML XMP metadata packets on the catalog and pages.",
        "Enable 'Strip Document Info & XMP metadata' in the Cleanup tab.",
    ),
    "Private App Data (/PieceInfo)": (
        "Hidden editor round-trip data saved by Adobe Illustrator, Photoshop, InDesign, or Acrobat (not used for PDF viewing).",
        "Enable 'Strip /PieceInfo private app data' in the Structure or Cleanup tab.",
    ),
    "Embedded Files": (
        "Arbitrary files attached inside the PDF (/EmbeddedFiles and /AF associated files, e.g., source spreadsheets or ZIPs).",
        "Enable 'Strip embedded file attachments' in the Cleanup tab.",
    ),
    "Annotations/Forms": (
        "Review comments, highlights, sticky notes, clickable hyperlinks, and interactive AcroForm fields/widgets.",
        "Adjust 'Strip annotations', 'Strip hyperlinks', and 'AcroForm Fields' (Flatten/Remove) in the Cleanup tab.",
    ),
    "Structure/Other": (
        "PDF cross-reference tables, object dictionaries, bookmarks, accessibility tag trees (/StructTreeRoot), /OutputIntents ICC profiles, and container overhead.",
        "Enable 'PDF 1.5+ compressed object streams', 'Remove unreferenced objects', 'Strip accessibility structure tags', or 'Strip /OutputIntents'.",
    ),
}


# ----------------------------------------------------------------------
# Dynamic Tooltip Builders
# ----------------------------------------------------------------------


def build_preset_tooltip(preset: Preset) -> str:
    """Build a detailed hover summary for a built-in or custom preset dropdown item."""
    s = preset.settings
    engine_names = {
        EngineKind.AUTO: "Auto (Ghostscript / Python)",
        EngineKind.ACROBAT_MAX: "Acrobat-Style Maximum Hybrid",
        EngineKind.GHOSTSCRIPT: "Ghostscript (pdfwrite)",
        EngineKind.PYTHON: "Python (pikepdf + Pillow)",
    }
    bullets: list[tuple[str, str]] = [
        ("Engine", engine_names.get(s.engine, s.engine.value)),
    ]
    if s.target_size.enabled:
        bullets.append(
            (
                "Target Size",
                f"<= {s.target_size.target_mb:.2f} MB (floor {s.target_size.min_dpi} DPI / Q{s.target_size.min_quality})",
            )
        )
    elif s.images.enable_downsample:
        bullets.append(
            (
                "Images",
                f"Color/Gray {s.images.color_dpi} DPI, Mono {s.images.mono_dpi} DPI, "
                f"{s.images.codec.value.upper()} Q{s.images.quality}",
            )
        )
    else:
        bullets.append(("Images", f"No downsampling ({s.images.codec.value.upper()}, lossless-safe)"))

    if s.engine == EngineKind.ACROBAT_MAX:
        bullets.append(
            (
                "Scans & MRC",
                f"Text {s.mono.text_dpi} DPI ({s.mono.mono_codec.value.upper()} / {s.mono.jbig2_mode.value}), "
                f"Mixed {s.mono.mixed_mode.value}, Photo {s.mono.photo_dpi} DPI {s.mono.photo_codec.value.upper()} Q{s.mono.photo_quality}",
            )
        )

    clean_flags: list[str] = []
    if s.cleanup.strip_metadata:
        clean_flags.append("Metadata")
    if s.cleanup.strip_piece_info or s.structure.strip_piece_info:
        clean_flags.append("/PieceInfo")
    if s.cleanup.strip_thumbnails:
        clean_flags.append("Thumbnails")
    if s.cleanup.strip_annotations:
        clean_flags.append("Annotations")
    if s.cleanup.strip_struct_tree:
        clean_flags.append("StructTree")
    if s.cleanup.strip_output_intents:
        clean_flags.append("OutputIntents")
    if clean_flags:
        bullets.append(("Strips", ", ".join(clean_flags)))

    tag = "Built-in Preset" if preset.builtin else "Custom Preset"
    return format_tooltip(
        f"{preset.name} ({tag})",
        preset.description or "Custom compression settings profile.",
        bullets=bullets,
    )


def build_manual_custom_settings_tooltip() -> str:
    """Build a detailed hover tooltip for the synthetic 'Custom Settings' dropdown entry when all presets are hidden."""
    return format_tooltip(
        "Custom Settings (Manual Mode)",
        "All built-in presets are currently hidden and no custom presets are active. Configure any compression setting across the tabs below freely.",
        tip="Click Save… to store your settings as a custom preset, or open ⋯ -> Manage Compression Presets… to restore built-in presets.",
    )


def build_job_name_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's Filename cell."""
    p = Path(job.input_path)
    bullets: list[tuple[str, str]] = [
        ("Input path", job.input_path),
    ]
    if job.output_path:
        bullets.append(("Output path", job.output_path))
    if job.relative_root:
        bullets.append(("Source folder root", job.relative_root))
    if job.page_count > 0:
        bullets.append(("Pages", str(job.page_count)))
    if job.settings_override is not None:
        lbl = job.override_label or "Custom"
        eng = getattr(job.settings_override.engine, "value", str(job.settings_override.engine))
        bullets.append(
            (
                "File override",
                f"{lbl} (engine={eng}, Q={job.settings_override.images.quality})",
            )
        )
    if job.page_overrides:
        bullets.append(("Per-page overrides", f"{len(job.page_overrides)} page(s) customized"))
    if job.password:
        bullets.append(("Encryption", "Password provided for this job"))
    return format_tooltip(
        p.name,
        f"Status: {job.status.value}",
        bullets=bullets,
        tip="Double-click to open PDF Inspector, or right-click to manage per-file overrides.",
    )


def build_job_override_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's per-file Override selector."""
    if job.settings_override is None:
        bullets: list[tuple[str, str]] = [("Profile", "Global (inherits right-hand Settings Panel)")]
        if job.page_overrides:
            bullets.append(("Per-page overrides", f"{len(job.page_overrides)} page(s) customized"))
        return format_tooltip(
            "Per-File Override: Global (Default)",
            "This file will use whatever settings are active in the right-hand Settings Panel when you click Compress Queue.",
            bullets=bullets,
            tip="Select a preset here or click 'Pin Current Settings' below the queue to override this PDF independently.",
        )

    s = job.settings_override
    lbl = job.override_label or "Custom"
    eng = getattr(s.engine, "value", str(s.engine))
    codec = getattr(s.images.codec, "value", str(s.images.codec))
    bullets = [
        ("Engine", eng),
        ("Images", f"{s.images.color_dpi} DPI @ Q{s.images.quality} ({codec})" if s.images.enable_downsample else f"No downsample ({codec})"),
        ("Target size", f"<= {s.target_size.target_mb:.2f} MB" if s.target_size.enabled else "Off"),
    ]
    if job.page_overrides:
        bullets.append(("Per-page overrides", f"{len(job.page_overrides)} page(s) customized"))
    return format_tooltip(
        f"Per-File Override: {lbl}",
        "This PDF has its own pinned settings override and will ignore global Settings Panel changes.",
        bullets=bullets,
        tip="Select 'Global (Default)' or click 'Reset to Global' to remove this file override.",
    )


def build_job_pages_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's Pages cell."""
    if job.page_count <= 0:
        return format_tooltip(
            "Page Count Unavailable",
            "Page count could not be read when added (the PDF may be password-protected or malformed).",
        )
    bullets: list[tuple[str, str]] = [("Total pages", f"{job.page_count:,}")]
    if job.result and job.result.page_classifications:
        counts: dict[PageKind, int] = {}
        for c in job.result.page_classifications:
            counts[c.kind] = counts.get(c.kind, 0) + 1
        kind_labels = {
            PageKind.BORN_DIGITAL: "Born-Digital Vector",
            PageKind.SCANNED_TEXT: "Scanned Text (1-Bit)",
            PageKind.MIXED_SCAN: "Mixed Text + Color",
            PageKind.GRAYSCALE_PHOTO: "Grayscale Photo",
            PageKind.COLOR_PHOTO: "Color Photo",
        }
        summary = ", ".join(f"{cnt} {kind_labels.get(k, k.value)}" for k, cnt in counts.items())
        bullets.append(("Detected page mix", summary))
    if job.page_overrides:
        pages_str = ", ".join(str(idx + 1) for idx in sorted(job.page_overrides)[:12])
        if len(job.page_overrides) > 12:
            pages_str += ", ..."
        bullets.append(("Manual overrides", f"{len(job.page_overrides)} page(s): {pages_str}"))
    return format_tooltip("Document Pages", "Page inventory and detected content breakdown.", bullets=bullets)


def build_job_orig_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's Original Size cell."""
    if job.original_size <= 0:
        return format_tooltip("Original Size", "File size unavailable.")
    return format_tooltip(
        "Original PDF Size",
        f"{format_bytes(job.original_size)} ({job.original_size:,} bytes)",
        bullets=[("Source file", job.input_path)],
    )


def build_job_comp_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's Compressed Size cell."""
    if job.compressed_size <= 0 or job.status not in (JobStatus.DONE, JobStatus.SKIPPED):
        return format_tooltip(
            "Compressed Size Pending",
            "This file has not finished compressing yet.",
            tip="Use Inspect -> Estimate Output Size to project the compressed size beforehand.",
        )
    bullets: list[tuple[str, str]] = [
        ("Compressed size", f"{format_bytes(job.compressed_size)} ({job.compressed_size:,} bytes)"),
    ]
    if job.result:
        if job.result.engine_used:
            bullets.append(("Engine used", job.result.engine_used))
        if job.result.duration_sec > 0:
            bullets.append(("Elapsed time", f"{job.result.duration_sec:.2f} s"))
        if job.result.kept_original:
            bullets.append(("Anti-inflation", "Compressed candidate was larger; original file was preserved."))
    if job.output_path:
        bullets.append(("Output file", job.output_path))
    return format_tooltip("Compressed Output Size", "Completed output details.", bullets=bullets)


def build_job_savings_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's Savings cell."""
    if job.compressed_size <= 0 or job.original_size <= 0 or job.status not in (JobStatus.DONE, JobStatus.SKIPPED):
        return format_tooltip(
            "Size Savings Pending",
            "Compression savings will appear here once processing completes.",
        )
    saved = job.original_size - job.compressed_size
    pct = (saved / job.original_size) * 100.0
    ratio = job.original_size / max(1, job.compressed_size)
    bullets: list[tuple[str, str]] = [
        ("Before -> After", f"{format_bytes(job.original_size)} -> {format_bytes(job.compressed_size)}"),
        ("Exact delta", f"{'-' if saved >= 0 else '+'}{abs(saved):,} bytes ({pct:+.1f}% saved)"),
    ]
    if saved > 0:
        bullets.append(("Compression ratio", f"{ratio:.2f}x smaller"))
    if job.result and job.result.kept_original:
        bullets.append(("Anti-inflation active", "Original bytes kept because re-encoding did not shrink this PDF."))
    return format_tooltip("Compression Savings", "Size comparison against the original input file.", bullets=bullets)


def build_job_status_tooltip(job: JobItem) -> str:
    """Build a detailed hover tooltip for a queue row's Status cell or inline progress bar."""
    status_title = f"Status: {job.status.value}"
    if job.result and job.result.kept_original:
        status_title = "Status: Done (Kept Original)"

    summary = job.result.message if (job.result and job.result.message) else (job.status_detail or job.status.value)
    bullets: list[tuple[str, str] | str] = []
    if job.status in (JobStatus.COMPRESSING, JobStatus.ANALYZING):
        bullets.append(("Progress", f"{int(round(job.progress * 100))}%"))
    if job.result:
        if job.result.engine_used:
            bullets.append(("Engine", job.result.engine_used))
        if job.result.duration_sec > 0:
            bullets.append(("Duration", f"{job.result.duration_sec:.2f} s"))
        if job.result.pass_history:
            for tel in job.result.pass_history[:8]:
                bullets.append(("Target pass", tel.format_line()))
        for warn in job.result.warnings:
            bullets.append(("Warning", warn))

    return format_tooltip(status_title, summary, bullets=bullets or None)


def build_page_classification_tooltip(cls: PageClassification) -> str:
    """Build a diagnostic hover tooltip for the Inspector page classification badge."""
    kind_names = {
        PageKind.BORN_DIGITAL: "Born-Digital Vector Page",
        PageKind.SCANNED_TEXT: "Scanned Text / Line-Art Page",
        PageKind.MIXED_SCAN: "Compound Mixed Page (Text + Color/Photo)",
        PageKind.GRAYSCALE_PHOTO: "Grayscale Photo / Halftone Page",
        PageKind.COLOR_PHOTO: "Color Photo Page",
    }
    bullets: list[tuple[str, str]] = [
        ("Detected class", kind_names.get(cls.kind, cls.kind.value)),
        ("Confidence", f"{cls.confidence * 100:.0f}%"),
    ]
    if cls.effective_dpi > 0:
        bullets.append(("Effective raster DPI", f"{cls.effective_dpi:.0f} DPI"))
    bullets.append(("Color coverage", f"{cls.color_ratio * 100:.1f}%"))
    bullets.append(("Halftone / shading score", f"{cls.halftone_score * 100:.0f}%"))
    if cls.background_variance > 0:
        bullets.append(("Background unevenness", f"{cls.background_variance:.1f}"))
    bullets.append(("OCR text layer", "Present (preserved)" if cls.has_ocr_text else "None detected"))
    if cls.applied_override != PageOverride.AUTO:
        bullets.append(("Active override", cls.applied_override.value))
    return format_tooltip(
        f"Page {cls.page_index + 1} Classification Details",
        cls.reason or "Automatically analyzed page content profile.",
        bullets=bullets,
        tip="Change 'Per-Page Override' on the right if you want to route this page differently.",
    )


def build_breakdown_category_tooltip(
    category: str,
    before_bytes: int,
    total_before: int,
    *,
    after_bytes: int | None = None,
    total_after: int | None = None,
    is_estimated: bool = False,
    is_exact_estimate: bool = False,
    struct_tree_bytes: int = 0,
    bar_label: str | None = None,
) -> str:
    """Build a detailed hover tooltip for a Size Breakdown category row or stacked chart segment."""
    desc, reduce_tip = CATEGORY_DESCRIPTIONS.get(
        category,
        ("PDF objects attributed to this structural category.", "Use compression presets and cleanup options to optimize."),
    )
    pct_before = (before_bytes / max(1, total_before)) * 100.0
    bullets: list[tuple[str, str]] = [
        ("Before", f"{format_bytes(before_bytes)} ({before_bytes:,} B — {pct_before:.1f}% of original)"),
    ]
    if after_bytes is not None:
        prefix = "~" if (is_estimated and not is_exact_estimate) else ""
        after_lbl = "Est. After" if is_estimated else "After"
        pct_after_str = ""
        if total_after and total_after > 0:
            pct_after_str = f" — {(after_bytes / total_after) * 100.0:.1f}% of output"
        bullets.append((after_lbl, f"{prefix}{format_bytes(after_bytes)} ({after_bytes:,} B{pct_after_str})"))
        diff = after_bytes - before_bytes
        sign = "+" if diff > 0 else ""
        pct_change = (diff / max(1, before_bytes)) * 100.0 if before_bytes > 0 else 0.0
        bullets.append(("Change", f"{prefix}{sign}{format_bytes(diff)} ({pct_change:+.1f}%)"))
    if category == "Structure/Other" and struct_tree_bytes > 0:
        bullets.append(
            (
                "Accessibility tags (/StructTreeRoot)",
                f"{format_bytes(struct_tree_bytes)} included in Structure/Other",
            )
        )

    title = f"{category} ({bar_label})" if bar_label else category
    return format_tooltip(title, desc, bullets=bullets, tip=reduce_tip)


def build_breakdown_total_tooltip(
    before: SizeBreakdown,
    after: SizeBreakdown | None = None,
    estimate: SizeEstimate | None = None,
) -> str:
    """Build a detailed hover tooltip for the Size Breakdown Total row."""
    bullets: list[tuple[str, str]] = [
        ("Original size", f"{format_bytes(before.file_size)} ({before.file_size:,} bytes)"),
        ("Pages / Objects", f"{before.page_count:,} page(s), {before.object_count:,} PDF indirect object(s)"),
    ]
    if after is not None:
        diff = after.file_size - before.file_size
        pct = (diff / max(1, before.file_size)) * 100.0
        if estimate is not None and not estimate.exact:
            bullets.append(
                (
                    "Estimated output",
                    f"~{format_bytes(estimate.estimated_bytes)} "
                    f"(range {format_bytes(estimate.low_bytes)} – {format_bytes(estimate.high_bytes)})",
                )
            )
            bullets.append(("Projected change", f"~{format_bytes(diff)} ({pct:+.1f}%)"))
        else:
            bullets.append(("Output size", f"{format_bytes(after.file_size)} ({after.file_size:,} bytes)"))
            bullets.append(("Net change", f"{format_bytes(diff)} ({pct:+.1f}%)"))
    return format_tooltip("Total PDF File Size", "Overall document size before and after optimization.", bullets=bullets)
