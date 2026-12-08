"""File-type checks and text extraction for uploaded documents (PDF, DOCX, TXT, MD).

Uploaded files are untrusted: types are verified by content, not by extension, and parser
failures become a DocumentParseError with a message that is safe to show the admin.
"""

import codecs
import re
import zipfile
from pathlib import Path

import docx
import structlog
from docx.table import Table
from pypdf import PdfReader
from pypdf.errors import DependencyError, PdfReadError

log = structlog.get_logger(__name__)

ALLOWED_EXTENSIONS = frozenset({"pdf", "docx", "txt", "md"})
_SNIFF_BYTES = 8192
_PDF_HEADER_WINDOW = 1024  # the PDF spec allows junk before %PDF- within the first 1 KB
_DOCX_MAIN_PART = "word/document.xml"
# Zip-bomb guard: a docx inflating past this is refused before python-docx opens it.
_MAX_DOCX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_WHITESPACE = re.compile(r"[ \t ]+")
_EXCESS_NEWLINES = re.compile(r"\n{3,}")


class FileTypeError(Exception):
    """The file's content doesn't match its extension or isn't a supported type."""


class DocumentParseError(Exception):
    """The file is the right type but its text can't be extracted. Message is user-facing."""


def check_file_type(path: Path, ext: str) -> None:
    """Raise FileTypeError unless the file's bytes really are the type its extension claims."""
    with path.open("rb") as handle:
        head = handle.read(_SNIFF_BYTES)

    if ext == "pdf":
        if b"%PDF-" not in head[:_PDF_HEADER_WINDOW]:
            raise FileTypeError("File has a .pdf extension but is not a PDF.")
    elif ext == "docx":
        _check_docx(path)
    elif ext in ("txt", "md"):
        if b"\x00" in head and not head.startswith(_UTF16_BOMS):
            raise FileTypeError(f"File has a .{ext} extension but contains binary data.")
    else:
        raise FileTypeError(f"Unsupported file type '.{ext}'.")


def _check_docx(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise FileTypeError("File has a .docx extension but is not a Word document.") from exc
    if _DOCX_MAIN_PART not in {info.filename for info in infos}:
        raise FileTypeError("File has a .docx extension but is not a Word document.")
    if sum(info.file_size for info in infos) > _MAX_DOCX_UNCOMPRESSED_BYTES:
        raise FileTypeError("Word document expands to an unreasonable size; refusing to open it.")


def extract_text(path: Path, ext: str) -> str:
    """Plain text of the document with normalised whitespace ('' if it has no text)."""
    if ext == "pdf":
        raw = _pdf_text(path)
    elif ext == "docx":
        raw = _docx_text(path)
    elif ext in ("txt", "md"):
        raw = _decode(path.read_bytes())
    else:
        raise DocumentParseError(f"Unsupported file type '.{ext}'.")
    return normalize_whitespace(raw)


def normalize_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_CHARS.sub("", text)
    lines = (_INLINE_WHITESPACE.sub(" ", line).strip() for line in text.split("\n"))
    return _EXCESS_NEWLINES.sub("\n\n", "\n".join(lines)).strip()


def _decode(raw: bytes) -> str:
    if raw.startswith(_UTF16_BOMS):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Legacy Windows text files; 'replace' so a stray byte never fails the whole document.
        return raw.decode("cp1252", errors="replace")


def _pdf_text(path: Path) -> str:
    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentParseError("PDF is password-protected. Upload an unlocked copy.")
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except DocumentParseError:
        raise
    except DependencyError as exc:
        raise DocumentParseError("PDF uses encryption this server can't open.") from exc
    except PdfReadError as exc:
        raise DocumentParseError("PDF is damaged or unreadable.") from exc
    except Exception as exc:
        # pypdf raises assorted exception types on malformed input; none may escape as a 500.
        log.exception("parser.pdf_failed")
        raise DocumentParseError("PDF could not be read.") from exc


def _docx_text(path: Path) -> str:
    try:
        document = docx.Document(str(path))
        blocks: list[str] = []
        # iter_inner_content keeps paragraphs and tables in reading order.
        for block in document.iter_inner_content():
            if isinstance(block, Table):
                blocks.extend(_table_rows(block))
            else:
                blocks.append(block.text)
        return "\n\n".join(blocks)
    except Exception as exc:
        log.exception("parser.docx_failed")
        raise DocumentParseError("Word document could not be read.") from exc


def _table_rows(table: Table) -> list[str]:
    rows = []
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            # Merged cells are repeated once per grid column; keep one copy.
            if not cells or cells[-1] != cell.text:
                cells.append(cell.text)
        rows.append(" | ".join(cells))
    return rows
