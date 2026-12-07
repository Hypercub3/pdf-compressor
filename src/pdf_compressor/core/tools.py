"""External CLI tool discovery, atomic file utilities, and subprocess cancellation."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from pdf_compressor.core.models import CollisionPolicy, OutputMode, OutputSettings, ToolPaths


class CancelledError(Exception):
    """Raised when a compression operation is cancelled by the user."""


@dataclass
class ToolInfo:
    """Discovery metadata for an external CLI tool."""

    name: str
    path: str | None
    version: str = ""
    available: bool = False
    supports_refinement: bool = False


class CancellationToken:
    """Thread-safe cancellation flag that cleanly terminates registered subprocesses and cleans temp paths."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._processes: set[subprocess.Popen[bytes] | subprocess.Popen[str]] = set()
        self._temp_paths: set[Path] = set()

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()

    def check(self) -> None:
        """Raise CancelledError if cancellation was requested."""
        if self._cancelled.is_set():
            raise CancelledError("Operation cancelled by user.")

    def register_process(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._processes.add(proc)
            if self._cancelled.is_set():
                self._terminate_process(proc)

    def unregister_process(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._processes.discard(proc)

    def register_temp(self, path: Path) -> None:
        with self._lock:
            self._temp_paths.add(path)

    def unregister_temp(self, path: Path) -> None:
        with self._lock:
            self._temp_paths.discard(path)

    def cancel(self) -> None:
        """Signal cancellation and terminate all active subprocesses."""
        self._cancelled.set()
        with self._lock:
            procs = list(self._processes)
        for proc in procs:
            self._terminate_process(proc)

    def cleanup_temps(self) -> None:
        """Best-effort removal of any registered temporary files or directories."""
        with self._lock:
            paths = list(self._temp_paths)
            self._temp_paths.clear()
        for p in paths:
            safe_remove_path(p)

    @staticmethod
    def _terminate_process(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        except OSError:
            pass


def safe_remove_path(path: Path) -> None:
    """Remove a file or directory tree without raising if already gone."""
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink(missing_ok=True)
    except OSError:
        pass


def subprocess_creation_flags() -> int:
    """Prevent flashing console windows on Windows when invoking CLI helpers."""
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def find_ghostscript(configured_path: str = "") -> ToolInfo:
    """Locate Ghostscript binary (`gswin64c`, `gswin32c`, or `gs`)."""
    candidates: list[str] = []
    if configured_path and Path(configured_path).is_file():
        candidates.append(configured_path)

    for exe in ("gswin64c", "gswin32c", "gs"):
        found = shutil.which(exe)
        if found:
            candidates.append(found)

    # Standard Windows Program Files locations (sorted newest version first)
    if os.name == "nt":
        for root_env in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(root_env)
            if not base:
                continue
            gs_root = Path(base) / "gs"
            if gs_root.is_dir():
                versions = sorted(gs_root.iterdir(), key=lambda p: p.name, reverse=True)
                for ver_dir in versions:
                    for exe_name in ("gswin64c.exe", "gswin32c.exe"):
                        cand = ver_dir / "bin" / exe_name
                        if cand.is_file():
                            candidates.append(str(cand))

    for cand in candidates:
        version = _probe_version([cand, "--version"])
        if version is not None:
            return ToolInfo(name="Ghostscript", path=cand, version=version, available=True)

    return ToolInfo(name="Ghostscript", path=None, version="", available=False)


def find_jbig2enc(configured_path: str = "") -> ToolInfo:
    """Locate `jbig2enc` (`jbig2` / `jbig2.exe`)."""
    candidates: list[str] = []
    if configured_path and Path(configured_path).is_file():
        candidates.append(configured_path)

    for exe in ("jbig2", "jbig2.exe", "jbig2enc", "jbig2enc.exe"):
        found = shutil.which(exe)
        if found:
            candidates.append(found)

    if os.name == "nt":
        extra_dirs = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "jbig2enc",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "jbig2",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "jbig2enc",
            Path.home() / "scoop" / "shims",
            Path(r"C:\ProgramData\chocolatey\bin"),
        ]
        for d in extra_dirs:
            for exe_name in ("jbig2.exe", "jbig2enc.exe"):
                cand = d / exe_name
                if cand.is_file():
                    candidates.append(str(cand))

    seen: set[str] = set()
    for cand in candidates:
        norm = os.path.normcase(os.path.abspath(cand))
        if norm in seen:
            continue
        seen.add(norm)
        if Path(cand).is_file():
            ver = _probe_version([cand, "--version"], allow_nonzero=True) or "detected"
            help_txt = _probe_help_text([cand, "--help"])
            has_refine = ("-r" in help_txt) and ("refine" in help_txt.lower())
            return ToolInfo(
                name="jbig2enc",
                path=cand,
                version=ver,
                available=True,
                supports_refinement=has_refine,
            )

    return ToolInfo(name="jbig2enc", path=None, version="", available=False)


def detect_all_tools(tool_paths: ToolPaths | None = None) -> dict[str, ToolInfo]:
    """Return discovery info for Ghostscript and jbig2enc."""
    tp = tool_paths or ToolPaths()
    return {
        "ghostscript": find_ghostscript(tp.ghostscript_path),
        "jbig2enc": find_jbig2enc(tp.jbig2enc_path),
    }


def _probe_help_text(cmd: list[str]) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=3.0,
            creationflags=subprocess_creation_flags(),
        )
        return (proc.stdout or "") + "\n" + (proc.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


def _probe_version(cmd: list[str], *, allow_nonzero: bool = False) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5.0,
            creationflags=subprocess_creation_flags(),
        )
        if proc.returncode == 0 or allow_nonzero:
            out = (proc.stdout or proc.stderr or "").strip().splitlines()
            return out[0].strip()[:80] if out else "available"
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def make_temp_pdf_path(near: Path | None = None, prefix: str = "pdfcomp_") -> Path:
    """Create a unique temporary `.pdf` file path (creating parent dir if needed)."""
    directory: str | None = None
    if near is not None:
        parent = near.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            if os.access(parent, os.W_OK):
                directory = str(parent)
        except OSError:
            directory = None
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=".pdf", dir=directory)
    os.close(fd)
    return Path(name)


def atomic_replace(src_temp: Path, dest: Path) -> None:
    """Atomically move `src_temp` to `dest`, retrying briefly on transient Windows file locks."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    last_err: OSError | None = None
    for attempt in range(6):
        try:
            os.replace(str(src_temp), str(dest))
            return
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.05 * (attempt + 1))
        except OSError:
            # Cross-device move: copy into destination directory temp file, then os.replace
            staged = make_temp_pdf_path(near=dest, prefix=".stage_")
            try:
                shutil.copy2(str(src_temp), str(staged))
                for retry in range(6):
                    try:
                        os.replace(str(staged), str(dest))
                        return
                    except PermissionError as exc:
                        last_err = exc
                        time.sleep(0.05 * (retry + 1))
                if last_err:
                    raise last_err
            finally:
                safe_remove_path(staged)
                safe_remove_path(src_temp)
    if last_err:
        raise last_err


def resolve_output_path(
    input_path: Path,
    output_settings: OutputSettings,
    relative_root: Path | None = None,
) -> tuple[Path, bool]:
    """Compute destination output path and whether the job should be skipped due to collision.

    Returns:
        (resolved_output_path, should_skip)
    """
    stem = input_path.stem
    suffix = output_settings.suffix or ""
    filename = f"{stem}{suffix}.pdf"

    if output_settings.mode == OutputMode.CUSTOM_DIR and output_settings.output_dir:
        out_base = Path(output_settings.output_dir)
        if output_settings.mirror_subfolders and relative_root is not None:
            try:
                rel_parent = input_path.parent.relative_to(relative_root)
                target_dir = out_base / rel_parent
            except ValueError:
                target_dir = out_base
        else:
            target_dir = out_base
        candidate = target_dir / filename
    else:
        candidate = input_path.parent / filename

    # Prevent accidental overwrite of input when suffix is empty and policy is not OVERWRITE
    same_as_input = os.path.normcase(os.path.abspath(str(candidate))) == os.path.normcase(
        os.path.abspath(str(input_path))
    )
    if same_as_input and output_settings.collision_policy != CollisionPolicy.OVERWRITE:
        candidate = candidate.with_name(f"{stem}_compressed.pdf")

    if candidate.exists():
        if output_settings.collision_policy == CollisionPolicy.SKIP:
            return candidate, True
        if output_settings.collision_policy == CollisionPolicy.AUTO_RENAME:
            idx = 1
            base_stem = candidate.stem
            while True:
                alt = candidate.with_name(f"{base_stem} ({idx}).pdf")
                if not alt.exists():
                    return alt, False
                idx += 1

    return candidate, False


def discover_pdf_files(paths: Iterable[str | Path], recursive: bool = True) -> list[tuple[Path, Path | None]]:
    """Expand mixed files and directories into `(pdf_path, root_dir_or_none)` tuples."""
    results: list[tuple[Path, Path | None]] = []
    seen: set[str] = set()

    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix.lower() == ".pdf":
            key = os.path.normcase(os.path.abspath(str(p)))
            if key not in seen:
                seen.add(key)
                results.append((p, None))
        elif p.is_dir():
            iterator = p.rglob("*.pdf") if recursive else p.glob("*.pdf")
            for f in sorted(iterator):
                if f.is_file():
                    key = os.path.normcase(os.path.abspath(str(f)))
                    if key not in seen:
                        seen.add(key)
                        results.append((f, p))

    return results
