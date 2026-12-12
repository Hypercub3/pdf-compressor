# AGENTS.md — Repository Maintenance & `sync` Workflow

This file defines repository guardrails and the **`sync`** command workflow for **PDF Compressor**.

---

## Quick Toggle Settings

<!-- Change ONLY the single values below. -->
```yaml
PORTABLE_ZIP_LOCAL_CONFIG: exclude
PORTABLE_ZIP_CONFIG_SOURCE: dist
```

- **`PORTABLE_ZIP_LOCAL_CONFIG`** (`exclude` | `include`, default `exclude`):
  - **`exclude`**: Do **not** include `preferences.json` or `custom_presets.json` in `PDFCompressor-vX.Y.Z-win64-portable.zip`.
  - **`include`**: Copy `preferences.json` and `custom_presets.json` (whichever exist) from the folder resolved by **`PORTABLE_ZIP_CONFIG_SOURCE`** into the portable ZIP's `PDFCompressor/` folder, **stripping machine-specific tool paths** (`"ghostscript_path": ""` and `"jbig2enc_path": ""`) in the zipped copy of `preferences.json` while keeping `custom_presets.json`, all other preference keys, and the original source files untouched.
- **`PORTABLE_ZIP_CONFIG_SOURCE`** *(used only when `PORTABLE_ZIP_LOCAL_CONFIG: include`)*:
  - Accepts either a **shorthand keyword** from the table below **or any direct path** (repo-relative, absolute, or using Windows environment variables such as `%APPDATA%`).
  - **Shorthand keywords** *(optional — delete or edit any entry freely, or put a direct path in `PORTABLE_ZIP_CONFIG_SOURCE` above)*:
    - `dist` → `dist\PDFCompressor` *(default)*
    - `appdata` → `%APPDATA%\PDFCompressor`
    - `custom` → `custom stuff`
  - **Safety check**: If `PORTABLE_ZIP_LOCAL_CONFIG` is `include` and the resolved source directory does not exist (or contains neither `preferences.json` nor `custom_presets.json`), stop and alert the user instead of silently shipping a ZIP without config files.
- Regardless of these toggles, **never commit** `preferences.json` or `custom_presets.json` to Git.

---

## The `sync` Command

When the user says **`sync`** (or `sync vX.Y.Z` / `sync --replace`), run the full end-to-end maintenance checklist below so source, tests, documentation, local distributions, local releases, Git, and GitHub Releases stay completely in sync.

### Invocation Variants

- **`sync`**: Standard sync using the change-classification and auto-bump rules below.
- **`sync vX.Y.Z`** *(e.g. `sync v1.2.0`)*: Use the explicitly specified version instead of auto-bumping the patch version.
- **`sync --replace`**: Explicitly authorizes replacing release assets/notes on an already-published GitHub Release for the current version. **Never** overwrite assets on an already-published GitHub Release unless `--replace` is explicitly requested.

---

### Step 1 — Inspect & Classify Changes

1. Run `git status`, `git diff`, and `git log <latest_tag>..HEAD` to inspect all uncommitted and unreleased changes.
2. Classify changes since the latest published tag:
   - **Release-triggering changes**: Any modifications under `src/`, `build_exe.py`, `requirements.txt`, or dependency/packaging fields in `pyproject.toml`.
   - **Non-release changes**: Modifications confined to `docs/`, `README.md`, `AGENTS.md`, `.gitignore`, or `tests/` only.
3. Determine version action:
   - **Release-triggering changes**:
     - Use the explicit version if provided (`sync vX.Y.Z`); otherwise **auto-bump the patch version** (e.g. `v1.1.3` → `v1.1.4`) without pausing to ask.
     - Update `__version__` in `src/pdf_compressor/__init__.py` and `version` in `pyproject.toml`.
   - **Non-release changes** *(and no explicit version or `--replace`)*:
     - Do **not** bump the version and **skip** rebuilding `dist/` and `releases/` binaries.

---

### Step 2 — Pre-Release Test Gate (Blocking)

1. Run the full automated test suite from the repo root:
   ```powershell
   python -m pytest -v
   ```
2. **Hard stop**: If any test fails, abort `sync` immediately and report the failures before building, committing, tagging, or releasing.
3. Ensure no temporary test files under `.pytest_tmp/` are staged or tracked in Git.

---

### Step 3 — Documentation Audit & Update

Compare all changes since the latest tag against the documentation and update every affected file so docs accurately match the code and defaults:

- `README.md` — current version string, key feature bullets, latest release notes link (`releases/vX.Y.Z/RELEASE_NOTES.md`).
- `docs/README.md` — current version string and doc index summaries.
- `docs/user-guide.md` — GUI controls, preset manager/bar, batch queue & right-click context menu, per-file overrides, Settings tabs & defaults, Inspector features.
- `docs/compression-pipeline.md` — built-in presets comparison table, default option states, engine/codec/cleanup pipeline details.
- `docs/cli-reference.md` — CLI subcommands, flags, defaults, and JSON schema.
- `docs/architecture.md` — module tree, component responsibilities, persistence keys (`preferences.json` / `custom_presets.json`).
- `docs/installation.md` — Python/optional accelerator requirements and portable/AppData config behavior.
- `docs/development.md` — test suite summary, `build_exe.py` behavior, and release packaging version examples.
- `docs/pdf-compression-guide.md` — update if recommended defaults or codec/preset guidance changed.

---

### Step 4 — Build `dist/` & Package `releases/vX.Y.Z/` *(Release-Triggering or `--replace` Only)*

Skip this step entirely for non-release (docs/tests-only) syncs.

1. **Leave root `PDF Compressor.exe` untouched** — do not overwrite, move, or delete it.
2. Build both Windows distributions:
   ```powershell
   python build_exe.py
   python build_exe.py --onefile
   ```
   Confirm `dist\PDFCompressor\PDFCompressor.exe` (onedir) and `dist\PDFCompressor.exe` (onefile) both built cleanly with timestamps newer than the latest `src/` change.
3. Package `releases/vX.Y.Z/`:
   - Copy `dist\PDFCompressor.exe` → `releases/vX.Y.Z/PDFCompressor-vX.Y.Z-win64.exe`.
   - Build `releases/vX.Y.Z/PDFCompressor-vX.Y.Z-win64-portable.zip` containing the `PDFCompressor/` directory from `dist\PDFCompressor\` plus `README.md` at the archive root (or inside `PDFCompressor/`, matching prior releases):
     - Apply the **`PORTABLE_ZIP_LOCAL_CONFIG`** and **`PORTABLE_ZIP_CONFIG_SOURCE`** settings at the top of this file:
       - If `exclude`: omit `preferences.json` and `custom_presets.json` from the ZIP.
       - If `include`: resolve `PORTABLE_ZIP_CONFIG_SOURCE` (expanding any shorthand keyword or Windows environment variable), verify the folder exists and contains at least one of `preferences.json` / `custom_presets.json`, and copy them into the ZIP's `PDFCompressor/` folder—rewriting only the zipped copy of `preferences.json` so `"ghostscript_path": ""` and `"jbig2enc_path": ""` (keeping `custom_presets.json`, all other preference keys, and the original source files intact).
   - Generate `releases/vX.Y.Z/SHA256SUMS.txt` using SHA-256 (`lowercase_hex  filename`) for both `PDFCompressor-vX.Y.Z-win64-portable.zip` and `PDFCompressor-vX.Y.Z-win64.exe`.
   - Create/update `releases/vX.Y.Z/RELEASE_NOTES.md` with:
     - Download table with exact file sizes in MB.
     - Categorized "What's Changed" summary covering all commits since `vPREV`.
     - Full Changelog link (`https://github.com/Hypercub3/pdf-compressor/compare/vPREV...vX.Y.Z`).
     - Verification commands and exact SHA-256 hashes matching `SHA256SUMS.txt`.

---

### Step 5 — Git Hygiene, Commit & Push

1. **Repository Hygiene Guard**:
   - Confirm `.gitignore` continues to exclude `.pytest_tmp/`, `.pytest_cache/`, `build/`, `dist/`, `releases/`, `custom stuff/`, `*.spec`, and local runtime config files.
   - Verify `git ls-files .pytest_tmp` is empty and no build outputs, release archives, `custom stuff/` files, or personal JSON configs are staged.
2. Stage intended source, test, and documentation changes and commit to `master` with a clear commit message summarizing the changes (and version bump if applicable).
3. Push `master` to `origin`. If Dropbox causes a transient local `refs/remotes/origin/master` update warning after a successful remote push, run `git fetch origin` to resync the tracking ref.

---

### Step 6 — Tag & Publish GitHub Release

1. Verify GitHub CLI authentication (`gh auth status`).
2. **If release-triggering sync (new version `vX.Y.Z`)**:
   - Create and push the annotated tag:
     ```powershell
     git tag -a vX.Y.Z -m "PDF Compressor vX.Y.Z"
     git push origin vX.Y.Z
     ```
   - Publish the new GitHub Release as Latest:
     ```powershell
     gh release create vX.Y.Z `
       "releases/vX.Y.Z/PDFCompressor-vX.Y.Z-win64-portable.zip" `
       "releases/vX.Y.Z/PDFCompressor-vX.Y.Z-win64.exe" `
       "releases/vX.Y.Z/SHA256SUMS.txt" `
       --title "PDF Compressor vX.Y.Z" `
       --notes-file "releases/vX.Y.Z/RELEASE_NOTES.md" `
       --latest
     ```
   - Verify via `gh release view vX.Y.Z --json assets` that all 3 assets are `uploaded` with matching SHA-256 digests.
3. **If `sync --replace` was explicitly requested**:
   - Upload with `--clobber` (`gh release upload <tag> ... --clobber`) and update release notes (`gh release edit <tag> --notes-file ...`), then verify asset digests.
4. **If non-release sync (docs/tests only)**:
   - Do **not** create a new tag or touch binary release assets.
   - If `releases/<latest_tag>/RELEASE_NOTES.md` was updated with relevant clarifications, sync only the release body text via `gh release edit <latest_tag> --notes-file "releases/<latest_tag>/RELEASE_NOTES.md"`.

---

### Step 7 — Post-Sync Verification Summary

Always conclude `sync` with a concise verification summary containing:

| Check | Reported Details |
|---|---|
| **Tests** | `pytest` pass / skip counts |
| **Git** | Target version, commit SHA, branch sync status, and tag (if created) |
| **Docs** | Files updated (or confirmed current) |
| **Dist & Local Release** | Built/skipped status, `PORTABLE_ZIP_LOCAL_CONFIG` mode (`exclude`/`include`) and resolved `PORTABLE_ZIP_CONFIG_SOURCE` (when `include`), artifact sizes, and SHA-256 checksums |
| **GitHub Release** | Release URL, Latest tag, and verified asset upload status (or notes-only / unchanged) |
