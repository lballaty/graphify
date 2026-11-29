# file discovery, type classification, and corpus health checks
from __future__ import annotations
import codecs
import fnmatch
import json
import os
import re
from collections.abc import Callable
from enum import Enum
from pathlib import Path

from graphify.workload_limits import (
    WorkloadBudget,
    WorkloadLimitExceeded,
    WorkloadProcessingError,
    WorkloadLimits,
    atomic_write_text,
    check_file_bytes,
    check_limit,
    load_workload_limits,
    office_uncompressed_bytes,
    validate_image,
)


class FileType(str, Enum):
    CODE = "code"
    DOCUMENT = "document"
    PAPER = "paper"
    IMAGE = "image"
    VIDEO = "video"


_MANIFEST_PATH = "graphify-out/manifest.json"

CODE_EXTENSIONS = {'.py', '.ts', '.js', '.jsx', '.tsx', '.go', '.rs', '.java', '.cpp', '.cc', '.cxx', '.c', '.h', '.hpp', '.rb', '.swift', '.kt', '.kts', '.cs', '.scala', '.php', '.lua', '.toc', '.zig', '.ps1', '.ex', '.exs', '.m', '.mm', '.jl'}
DOC_EXTENSIONS = {'.md', '.mdx', '.txt', '.rst'}
PAPER_EXTENSIONS = {'.pdf'}
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg'}
OFFICE_EXTENSIONS = {'.docx', '.xlsx'}
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v', '.mp3', '.wav', '.m4a', '.ogg'}

CORPUS_WARN_THRESHOLD = 50_000    # words - below this, warn "you may not need a graph"
CORPUS_UPPER_THRESHOLD = 500_000  # words - above this, warn about token cost
FILE_COUNT_UPPER = 200             # files - above this, warn about token cost

# Files that may contain secrets - skip silently
_SENSITIVE_PATTERNS = [
    re.compile(r'(^|[\\/])\.(env|envrc)(\.|$)', re.IGNORECASE),
    re.compile(r'\.(pem|key|p12|pfx|cert|crt|der|p8)$', re.IGNORECASE),
    re.compile(r'(credential|secret|passwd|password|token|private_key)', re.IGNORECASE),
    re.compile(r'(id_rsa|id_dsa|id_ecdsa|id_ed25519)(\.pub)?$'),
    re.compile(r'(\.netrc|\.pgpass|\.htpasswd)$', re.IGNORECASE),
    re.compile(r'(aws_credentials|gcloud_credentials|service.account)', re.IGNORECASE),
]

# Signals that a .md/.txt file is actually a converted academic paper
_PAPER_SIGNALS = [
    re.compile(r'\barxiv\b', re.IGNORECASE),
    re.compile(r'\bdoi\s*:', re.IGNORECASE),
    re.compile(r'\babstract\b', re.IGNORECASE),
    re.compile(r'\bproceedings\b', re.IGNORECASE),
    re.compile(r'\bjournal\b', re.IGNORECASE),
    re.compile(r'\bpreprint\b', re.IGNORECASE),
    re.compile(r'\\cite\{'),          # LaTeX citation
    re.compile(r'\[\d+\]'),           # Numbered citation [1], [23] (inline)
    re.compile(r'\[\n\d+\n\]'),       # Numbered citation spread across lines (markdown conversion)
    re.compile(r'eq\.\s*\d+|equation\s+\d+', re.IGNORECASE),
    re.compile(r'\d{4}\.\d{4,5}'),   # arXiv ID like 1706.03762
    re.compile(r'\bwe propose\b', re.IGNORECASE),   # common academic phrasing
    re.compile(r'\bliterature\b', re.IGNORECASE),   # "from the literature"
]
_PAPER_SIGNAL_THRESHOLD = 3  # need at least this many signals to call it a paper


def _is_sensitive(path: Path) -> bool:
    """Return True if this file likely contains secrets and should be skipped."""
    name = path.name
    full = str(path)
    return any(p.search(name) or p.search(full) for p in _SENSITIVE_PATTERNS)


def _looks_like_paper(path: Path) -> bool:
    """Heuristic: does this text file read like an academic paper?"""
    try:
        # Only scan first 3000 chars for speed
        with path.open("rb") as source:
            text = source.read(3000).decode(errors="ignore")
        hits = sum(1 for pattern in _PAPER_SIGNALS if pattern.search(text))
        return hits >= _PAPER_SIGNAL_THRESHOLD
    except Exception:
        return False


_ASSET_DIR_MARKERS = {".imageset", ".xcassets", ".appiconset", ".colorset", ".launchimage"}


def classify_file(path: Path) -> FileType | None:
    ext = path.suffix.lower()
    if ext in CODE_EXTENSIONS:
        return FileType.CODE
    if ext in PAPER_EXTENSIONS:
        # PDFs inside Xcode asset catalogs are vector icons, not papers
        if any(part.endswith(tuple(_ASSET_DIR_MARKERS)) for part in path.parts):
            return None
        return FileType.PAPER
    if ext in IMAGE_EXTENSIONS:
        return FileType.IMAGE
    if ext in DOC_EXTENSIONS:
        # Check if it's a converted paper
        if _looks_like_paper(path):
            return FileType.PAPER
        return FileType.DOCUMENT
    if ext in OFFICE_EXTENSIONS:
        return FileType.DOCUMENT
    if ext in VIDEO_EXTENSIONS:
        return FileType.VIDEO
    return None


def extract_pdf_text(
    path: Path,
    *,
    limits: WorkloadLimits | None = None,
    budget: WorkloadBudget | None = None,
) -> str:
    """Extract plain text from a PDF file using pypdf."""
    limits = limits or load_workload_limits()
    budget = budget or WorkloadBudget(path, limits)
    try:
        check_file_bytes(path, limits, budget)
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        budget.check_time("opening PDF")
        page_count = len(reader.pages)
        check_limit(path, page_count, limits.max_pdf_pages, "GRAPHIFY_MAX_PDF_PAGES", "pages")
        pages = []
        working_bytes = 0
        for page in reader.pages:
            budget.check_time("before extracting a PDF page")
            text = page.extract_text()
            if text:
                if pages:
                    working_bytes += 1
                working_bytes += len(text.encode("utf-8"))
                budget.check_working_bytes(working_bytes, "extracted PDF text")
                pages.append(text)
            budget.check_time("after extracting a PDF page")
        return "\n".join(pages)
    except WorkloadLimitExceeded:
        raise
    except ImportError:
        return ""
    except Exception as exc:
        raise WorkloadProcessingError(
            f"{path}: PDF text extraction failed ({type(exc).__name__}: {exc}); "
            "the input was skipped before agent handoff."
        ) from exc


def _append_office_line(
    path: Path,
    lines: list[str],
    line: str,
    *,
    char_count: int,
    byte_count: int,
    char_limit: int,
    char_setting: str,
    expanded_bytes: int,
    budget: WorkloadBudget,
) -> tuple[int, int]:
    separator = 1 if lines else 0
    new_chars = char_count + len(line) + separator
    check_limit(path, new_chars, char_limit, char_setting, "rendered characters")
    new_bytes = byte_count + len(line.encode("utf-8")) + separator
    budget.check_working_bytes(expanded_bytes + new_bytes, "Office expansion and rendered output")
    budget.check_time("rendering Office text")
    lines.append(line)
    return new_chars, new_bytes


def docx_to_markdown(
    path: Path,
    *,
    limits: WorkloadLimits | None = None,
    budget: WorkloadBudget | None = None,
) -> str:
    """Convert a .docx file to markdown text using python-docx."""
    limits = limits or load_workload_limits()
    budget = budget or WorkloadBudget(path, limits)
    try:
        check_file_bytes(path, limits, budget)
        expanded_bytes = office_uncompressed_bytes(
            path,
            limits.max_docx_uncompressed_bytes,
            "GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES",
            budget,
        )
        from docx import Document
        doc = Document(str(path))
        budget.check_time("opening DOCX")
        lines = []
        char_count = 0
        byte_count = 0

        def append(line: str) -> None:
            nonlocal char_count, byte_count
            char_count, byte_count = _append_office_line(
                path,
                lines,
                line,
                char_count=char_count,
                byte_count=byte_count,
                char_limit=limits.max_docx_chars,
                char_setting="GRAPHIFY_MAX_DOCX_CHARS",
                expanded_bytes=expanded_bytes,
                budget=budget,
            )

        for para in doc.paragraphs:
            budget.check_time("before reading a DOCX paragraph")
            style = para.style.name if para.style else ""
            text = para.text.strip()
            if not text:
                append("")
                continue
            if style.startswith("Heading 1"):
                append(f"# {text}")
            elif style.startswith("Heading 2"):
                append(f"## {text}")
            elif style.startswith("Heading 3"):
                append(f"### {text}")
            elif style.startswith("List"):
                append(f"- {text}")
            else:
                append(text)
        # Tables
        for table in doc.tables:
            for row_index, row in enumerate(table.rows):
                budget.check_time("before reading a DOCX table row")
                cells = [cell.text.strip() for cell in row.cells]
                if row_index == 0:
                    append("| " + " | ".join(cells) + " |")
                    append("| " + " | ".join("---" for _ in cells) + " |")
                else:
                    append("| " + " | ".join(cells) + " |")
        return "\n".join(lines)
    except WorkloadLimitExceeded:
        raise
    except ImportError:
        return ""
    except Exception:
        return ""


def xlsx_to_markdown(
    path: Path,
    *,
    limits: WorkloadLimits | None = None,
    budget: WorkloadBudget | None = None,
) -> str:
    """Convert an .xlsx file to markdown text using openpyxl."""
    limits = limits or load_workload_limits()
    budget = budget or WorkloadBudget(path, limits)
    wb = None
    try:
        check_file_bytes(path, limits, budget)
        expanded_bytes = office_uncompressed_bytes(
            path,
            limits.max_xlsx_uncompressed_bytes,
            "GRAPHIFY_MAX_OFFICE_UNCOMPRESSED_BYTES",
            budget,
        )
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        budget.check_time("opening XLSX")
        check_limit(path, len(wb.sheetnames), limits.max_xlsx_sheets, "GRAPHIFY_MAX_XLSX_SHEETS", "worksheets")
        sections = []
        row_count = 0
        cell_count = 0
        char_count = 0
        byte_count = 0

        def append(line: str) -> None:
            nonlocal char_count, byte_count
            char_count, byte_count = _append_office_line(
                path,
                sections,
                line,
                char_count=char_count,
                byte_count=byte_count,
                char_limit=limits.max_xlsx_chars,
                char_setting="GRAPHIFY_MAX_XLSX_CHARS",
                expanded_bytes=expanded_bytes,
                budget=budget,
            )

        for sheet_name in wb.sheetnames:
            budget.check_time("before reading an XLSX worksheet")
            ws = wb[sheet_name]
            rows = []
            for row in ws.iter_rows(values_only=True):
                budget.check_time("before reading an XLSX row")
                row_count += 1
                cell_count += len(row)
                check_limit(path, row_count, limits.max_xlsx_rows, "GRAPHIFY_MAX_XLSX_ROWS", "rows")
                check_limit(path, cell_count, limits.max_xlsx_cells, "GRAPHIFY_MAX_XLSX_CELLS", "cells")
                # Skip entirely empty rows
                if all(cell is None for cell in row):
                    continue
                rows.append([str(cell) if cell is not None else "" for cell in row])
            if not rows:
                continue
            append(f"## Sheet: {sheet_name}")
            if len(rows) >= 1:
                header = "| " + " | ".join(rows[0]) + " |"
                sep = "| " + " | ".join("---" for _ in rows[0]) + " |"
                append(header)
                append(sep)
                for row in rows[1:]:
                    append("| " + " | ".join(row) + " |")
        budget.check_time("after reading XLSX worksheets")
        return "\n".join(sections)
    except WorkloadLimitExceeded:
        raise
    except ImportError:
        return ""
    except Exception:
        return ""
    finally:
        if wb is not None:
            wb.close()


def convert_office_file(
    path: Path,
    out_dir: Path,
    *,
    limits: WorkloadLimits | None = None,
    budget: WorkloadBudget | None = None,
    validate_text: Callable[[str], None] | None = None,
) -> Path | None:
    """Convert a .docx or .xlsx to a markdown sidecar in out_dir.

    Returns the path of the converted .md file, or None if conversion failed
    or the required library is not installed.
    """
    limits = limits or load_workload_limits()
    budget = budget or WorkloadBudget(path, limits)
    ext = path.suffix.lower()
    try:
        if ext == ".docx":
            text = docx_to_markdown(path, limits=limits, budget=budget)
        elif ext == ".xlsx":
            text = xlsx_to_markdown(path, limits=limits, budget=budget)
        else:
            return None

        if not text.strip():
            return None

        # Immutable content-addressed names keep a previous complete sidecar intact
        # while a changed Office source is being prepared or retried.
        import hashlib
        content = f"<!-- converted from {path.name} -->\n\n{text}"
        encoded_size = len(content.encode("utf-8"))
        source_hash = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:8]
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
        out_path = out_dir / f"{path.stem}_{source_hash}_{content_hash}.md"
        budget.check_working_bytes(encoded_size, "Office sidecar output")
        if validate_text is not None:
            validate_text(content)
        budget.check_time("before Office sidecar publication")
        atomic_write_text(out_path, content, budget)
        return out_path
    except WorkloadLimitExceeded:
        raise


def publish_office_sidecars(detection: dict) -> dict[str, str]:
    """Publish staged, immutable Office sidecars and return staged→published paths."""
    import os
    import tempfile

    mapping: dict[str, str] = {}
    for item in detection.get("office_sidecars", []):
        staged = Path(item["staged_path"])
        published = Path(item["published_path"])
        if not staged.is_file():
            raise ValueError(f"Staged Office sidecar is missing: {staged}")
        published.parent.mkdir(parents=True, exist_ok=True)
        content = staged.read_bytes()
        if published.exists():
            if published.read_bytes() != content:
                raise ValueError(f"Content-addressed Office sidecar collision: {published}")
        else:
            fd, temp_name = tempfile.mkstemp(prefix=f".{published.name}.", dir=published.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                if published.exists():
                    if published.read_bytes() != content:
                        raise ValueError(f"Content-addressed Office sidecar collision: {published}")
                else:
                    os.replace(temp_name, published)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
        mapping[str(staged)] = str(published)
    return mapping


def count_words(
    path: Path,
    *,
    limits: WorkloadLimits | None = None,
    budget: WorkloadBudget | None = None,
) -> int:
    limits = limits or load_workload_limits()
    budget = budget or WorkloadBudget(path, limits)
    try:
        check_file_bytes(path, limits, budget)
        ext = path.suffix.lower()
        if ext == ".pdf":
            return len(extract_pdf_text(path, limits=limits, budget=budget).split())
        if ext == ".docx":
            return len(docx_to_markdown(path, limits=limits, budget=budget).split())
        if ext == ".xlsx":
            return len(xlsx_to_markdown(path, limits=limits, budget=budget).split())
        decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
        words = 0
        previous_ended_word = False
        chunk_size = min(64 * 1024, max(1, limits.max_working_bytes // 32))
        with path.open("rb") as source:
            while True:
                raw = source.read(chunk_size)
                eof = not raw
                text = decoder.decode(raw, final=eof)
                if text:
                    estimate = len(text) * 4
                    budget.check_working_bytes(estimate, "streamed text word counting")
                    chunk_words = sum(1 for _ in re.finditer(r"\S+", text))
                    words += chunk_words
                    if previous_ended_word and chunk_words and not text[0].isspace():
                        words -= 1
                    previous_ended_word = not text[-1].isspace()
                budget.check_time("counting words")
                if eof:
                    return words
    except WorkloadLimitExceeded:
        raise
    except WorkloadProcessingError:
        raise
    except Exception:
        return 0


# Directory names to always skip - venvs, caches, build artifacts, deps
_SKIP_DIRS = {
    "venv", ".venv", "env", ".env",
    "node_modules", "__pycache__", ".git",
    "dist", "build", "target", "out",
    "site-packages", "lib64",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".eggs", "*.egg-info",
}

def _is_noise_dir(part: str) -> bool:
    """Return True if this directory name looks like a venv, cache, or dep dir."""
    if part in _SKIP_DIRS:
        return True
    # Catch *_venv, *_repo/site-packages patterns
    if part.endswith("_venv") or part.endswith("_env"):
        return True
    if part.endswith(".egg-info"):
        return True
    return False


def _load_graphifyignore(root: Path) -> list[str]:
    """Read .graphifyignore from root **and ancestor directories**, returning patterns.

    Walks upward from *root* towards the filesystem root, collecting patterns
    from every ``.graphifyignore`` encountered (like ``.gitignore`` discovery).
    The search stops at the filesystem root or at a ``.git`` directory boundary
    so it doesn't leak outside the repository.

    Lines starting with # are comments. Blank lines are ignored.
    Patterns follow gitignore semantics: glob matched against the path
    relative to root. A leading slash anchors to root. A trailing slash
    matches directories only (we match both dir and file for simplicity).
    """
    patterns: list[str] = []
    current = root.resolve()
    while True:
        ignore_file = current / ".graphifyignore"
        if ignore_file.exists():
            for line in ignore_file.read_text(errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    patterns.append(line)
        # Stop climbing once we've processed the git repo root
        if (current / ".git").exists():
            break
        parent = current.parent
        if parent == current:
            break  # filesystem root
        current = parent
    return patterns


def _is_ignored(path: Path, root: Path, patterns: list[str]) -> bool:
    """Return True if path matches any ignore-style pattern."""
    if not patterns:
        return False
    try:
        rel = str(path.relative_to(root))
    except ValueError:
        return False
    rel = rel.replace(os.sep, "/")
    parts = rel.split("/")
    for pattern in patterns:
        # Normalize: strip leading/trailing slashes for matching purposes
        p = pattern.strip("/")
        if not p:
            continue
        # Match against full relative path
        if fnmatch.fnmatch(rel, p):
            return True
        # Match against filename alone
        if fnmatch.fnmatch(path.name, p):
            return True
        # Match against any path segment or prefix
        # e.g. "vendor" or "vendor/" should match "vendor/lib.py"
        for i, part in enumerate(parts):
            if fnmatch.fnmatch(part, p):
                return True
            if fnmatch.fnmatch("/".join(parts[:i + 1]), p):
                return True
    return False


def _matches_patterns(path: Path, root: Path, patterns: list[str]) -> bool:
    """Return True if path matches any profile/include/exclude style pattern."""
    return _is_ignored(path, root, patterns)


def collect_code_files(
    root: Path,
    *,
    follow_symlinks: bool = False,
    include_patterns: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
) -> list[Path]:
    """Collect code files while honoring the same ignore rules as detect()."""
    if root.is_file():
        if classify_file(root) != FileType.CODE:
            return []
        if exclude_patterns and _matches_patterns(root, root.parent, exclude_patterns):
            return []
        if include_patterns and not _matches_patterns(root, root.parent, include_patterns):
            return []
        return [root]

    ignore_patterns = _load_graphifyignore(root)
    include_patterns = include_patterns or []
    exclude_patterns = exclude_patterns or []
    results: list[Path] = []

    for dirpath, dirnames, filenames in os.walk(root, followlinks=follow_symlinks):
        if follow_symlinks and os.path.islink(dirpath):
            real = os.path.realpath(dirpath)
            parent_real = os.path.realpath(os.path.dirname(dirpath))
            if parent_real == real or parent_real.startswith(real + os.sep):
                dirnames.clear()
                continue

        dp = Path(dirpath)
        # Keep code-only rebuilds aligned with detect(): same hidden/noise/ignore policy.
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".")
            and not _is_noise_dir(d)
            and not _is_ignored(dp / d, root, ignore_patterns)
            and not _matches_patterns(dp / d, root, exclude_patterns)
        ]

        for fname in filenames:
            path = dp / fname
            if fname.startswith("."):
                continue
            if classify_file(path) != FileType.CODE:
                continue
            if _is_ignored(path, root, ignore_patterns):
                continue
            if exclude_patterns and _matches_patterns(path, root, exclude_patterns):
                continue
            if include_patterns and not _matches_patterns(path, root, include_patterns):
                continue
            results.append(path)

    return sorted(results)


def detect(
    root: Path,
    *,
    follow_symlinks: bool = False,
    _workload_skips_out: list[dict[str, str]] | None = None,
    stage_office_sidecars: bool = False,
) -> dict:
    # Parse every setting before walking or opening a candidate input. An invalid
    # override is a run configuration error, never a per-file skip.
    limits = load_workload_limits()
    files: dict[FileType, list[str]] = {
        FileType.CODE: [],
        FileType.DOCUMENT: [],
        FileType.PAPER: [],
        FileType.IMAGE: [],
        FileType.VIDEO: [],
    }
    total_words = 0

    skipped_sensitive: list[str] = []
    workload_warnings: list[str] = []
    office_sidecars: list[dict[str, str]] = []

    def record_workload_skip(path: Path, message: object) -> None:
        rendered = str(message)
        workload_warnings.append(rendered)
        if _workload_skips_out is not None:
            _workload_skips_out.append({"path": str(path), "message": rendered})

    ignore_patterns = _load_graphifyignore(root)

    # Always include graphify-out/memory/ - query results filed back into the graph
    memory_dir = root / "graphify-out" / "memory"
    scan_paths = [root]
    if memory_dir.exists():
        scan_paths.append(memory_dir)

    seen: set[Path] = set()
    all_files: list[Path] = []

    for scan_root in scan_paths:
        in_memory_tree = memory_dir.exists() and str(scan_root).startswith(str(memory_dir))
        for dirpath, dirnames, filenames in os.walk(scan_root, followlinks=follow_symlinks):
            dp = Path(dirpath)
            if follow_symlinks and os.path.islink(dirpath):
                real = os.path.realpath(dirpath)
                parent_real = os.path.realpath(os.path.dirname(dirpath))
                if parent_real == real or parent_real.startswith(real + os.sep):
                    dirnames.clear()
                    continue
            if not in_memory_tree:
                # Prune noise dirs in-place so os.walk never descends into them
                dirnames[:] = [
                    d for d in dirnames
                    if not d.startswith(".")
                    and not _is_noise_dir(d)
                    and not _is_ignored(dp / d, root, ignore_patterns)
                ]
            for fname in filenames:
                p = dp / fname
                if p not in seen:
                    seen.add(p)
                    all_files.append(p)

    converted_dir = root / "graphify-out" / "converted"
    sidecar_stage_dir = root / "graphify-out" / ".graphify-state" / "converted-staging"
    office_output_dir = sidecar_stage_dir if stage_office_sidecars else converted_dir
    ignored_converted_dirs = (converted_dir, sidecar_stage_dir)

    for p in all_files:
        # For memory dir files, skip hidden/noise filtering
        in_memory = memory_dir.exists() and str(p).startswith(str(memory_dir))
        if not in_memory:
            # Hidden files are already excluded via dir pruning above,
            # but catch hidden files at the root level
            if p.name.startswith("."):
                continue
            # Skip files inside our own converted/ dir (avoid re-processing sidecars)
            if any(str(p).startswith(str(path)) for path in ignored_converted_dirs):
                continue
        if _is_ignored(p, root, ignore_patterns):
            continue
        if _is_sensitive(p):
            skipped_sensitive.append(str(p))
            continue
        # Avoid the markdown paper heuristic reading any bytes before the input
        # byte ceiling has been checked.
        if p.suffix.lower() not in (
            CODE_EXTENSIONS | DOC_EXTENSIONS | PAPER_EXTENSIONS | IMAGE_EXTENSIONS
            | OFFICE_EXTENSIONS | VIDEO_EXTENSIONS
        ):
            continue
        budget = WorkloadBudget(p, limits)
        try:
            check_file_bytes(p, limits, budget)
        except WorkloadLimitExceeded as exc:
            record_workload_skip(p, exc)
            continue

        ftype = classify_file(p)
        if ftype:
            try:
                if p.suffix.lower() in OFFICE_EXTENSIONS:
                    # Office files become agent-readable markdown sidecars, but
                    # neither the source nor sidecar is published to detection
                    # until conversion and the bounded word count both succeed.
                    accepted_words: list[int] = []

                    def validate_sidecar(content: str) -> None:
                        budget.check_working_bytes(
                            len(content.encode("utf-8")), "Office output word count"
                        )
                        budget.check_time("counting Office output words")
                        accepted_words.append(sum(1 for _ in re.finditer(r"\S+", content)))

                    md_path = convert_office_file(
                        p, office_output_dir, limits=limits, budget=budget,
                        validate_text=validate_sidecar,
                    )
                    if md_path is None:
                        record_workload_skip(
                            p,
                            f"{p}: Office conversion was unavailable or produced no text; "
                            "install graphifyy[office] or repair the input.",
                        )
                        continue
                    words = accepted_words[0]
                    files[ftype].append(str(md_path))
                    if stage_office_sidecars:
                        office_sidecars.append({
                            "staged_path": str(md_path),
                            "published_path": str(converted_dir / md_path.name),
                            "source_path": str(p),
                        })
                    total_words += words
                    continue

                if ftype == FileType.IMAGE:
                    # Images are handed to semantic agents/providers later.
                    # Reject unknown or oversized headers before that handoff.
                    validate_image(p, limits, budget)

                if ftype == FileType.VIDEO:
                    from graphify.transcribe import _probe_media_duration
                    _probe_media_duration(p, budget, limits)

                words = 0
                if ftype != FileType.VIDEO:
                    words = count_words(p, limits=limits, budget=budget)
                files[ftype].append(str(p))
                total_words += words
            except (WorkloadLimitExceeded, WorkloadProcessingError) as exc:
                # Rejected inputs never enter the returned files/cache/provider
                # set, and each failure is surfaced exactly once in warning.
                record_workload_skip(p, exc)

    total_files = sum(len(v) for v in files.values())
    needs_graph = total_words >= CORPUS_WARN_THRESHOLD

    # Determine warning - lower bound, upper bound, or sensitive files skipped
    warning: str | None = None
    if not needs_graph:
        warning = (
            f"Corpus is ~{total_words:,} words - fits in a single context window. "
            f"You may not need a graph."
        )
    elif total_words >= CORPUS_UPPER_THRESHOLD or total_files >= FILE_COUNT_UPPER:
        warning = (
            f"Large corpus: {total_files} files · ~{total_words:,} words. "
            f"Semantic extraction will be expensive (many Claude tokens). "
            f"Consider running on a subfolder, or use --no-semantic to run AST-only."
        )
    if workload_warnings:
        summary = "\n".join(f"Workload skip: {message}" for message in workload_warnings)
        warning = f"{warning}\n{summary}" if warning else summary

    return {
        "files": {k.value: v for k, v in files.items()},
        "total_files": total_files,
        "total_words": total_words,
        "needs_graph": needs_graph,
        "warning": warning,
        "skipped_sensitive": skipped_sensitive,
        "office_sidecars": office_sidecars,
        "graphifyignore_patterns": len(ignore_patterns),
    }


def load_manifest(manifest_path: str = _MANIFEST_PATH) -> dict[str, float]:
    """Load the file modification time manifest from a previous run."""
    try:
        return json.loads(Path(manifest_path).read_text())
    except Exception:
        return {}


def save_manifest(files: dict[str, list[str]], manifest_path: str = _MANIFEST_PATH) -> None:
    """Save current file mtimes so the next --update run can diff against them."""
    manifest: dict[str, float] = {}
    for file_list in files.values():
        for f in file_list:
            try:
                manifest[f] = Path(f).stat().st_mtime
            except OSError:
                pass  # file deleted between detect() and manifest write - skip it
    Path(manifest_path).parent.mkdir(parents=True, exist_ok=True)
    Path(manifest_path).write_text(json.dumps(manifest, indent=2))


def detect_incremental(root: Path, manifest_path: str = _MANIFEST_PATH) -> dict:
    """Like detect(), but returns only new or modified files since the last run.

    Compares current file mtimes against the stored manifest.
    Use for --update mode: re-extract only what changed, merge into existing graph.
    """
    full = detect(root)
    manifest = load_manifest(manifest_path)

    if not manifest:
        # No previous run - treat everything as new
        full["incremental"] = True
        full["new_files"] = full["files"]
        full["unchanged_files"] = {k: [] for k in full["files"]}
        full["new_total"] = full["total_files"]
        return full

    new_files: dict[str, list[str]] = {k: [] for k in full["files"]}
    unchanged_files: dict[str, list[str]] = {k: [] for k in full["files"]}

    for ftype, file_list in full["files"].items():
        for f in file_list:
            stored_mtime = manifest.get(f)
            try:
                current_mtime = Path(f).stat().st_mtime
            except Exception:
                current_mtime = 0
            if stored_mtime is None or current_mtime > stored_mtime:
                new_files[ftype].append(f)
            else:
                unchanged_files[ftype].append(f)

    # Files in manifest that no longer exist - their cached nodes are now ghost nodes
    current_files = {f for flist in full["files"].values() for f in flist}
    deleted_files = [f for f in manifest if f not in current_files]

    new_total = sum(len(v) for v in new_files.values())
    full["incremental"] = True
    full["new_files"] = new_files
    full["unchanged_files"] = unchanged_files
    full["new_total"] = new_total
    full["deleted_files"] = deleted_files
    return full
