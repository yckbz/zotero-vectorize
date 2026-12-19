"""PDF page text with PyMuPDF, shaped like the plugin's ``extractPdfPages`` result (``src/zotero/extractor.ts``).

The plugin gets page text from Zotero's PDF worker (pdf.js). PyMuPDF reads the same pages; the two extractors
can differ in spacing and reading order, but every page keeps its real index, which is what page citations need.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .chunker import PdfPage, pages_from_texts
from .jsutil import utf16_len

# Below this many characters of text the PDF counts as having none (a scan without OCR, for example).
MIN_TEXT_LENGTH = 20


@dataclass
class PdfText:
    status: str  # indexed, no_text, missing or error
    pages: list[PdfPage] = field(default_factory=list)
    total_pages: int | None = None
    error: str | None = None


class MissingDependency(RuntimeError):
    """A package the skill needs is not installed."""


def _pymupdf():
    try:
        import pymupdf
    except ModuleNotFoundError:
        try:
            import fitz as pymupdf  # PyMuPDF before 1.24
        except ModuleNotFoundError as error:
            raise MissingDependency("PyMuPDF is missing: python -m pip install -r requirements.txt") from error
    # Problems in damaged PDFs come back as exceptions or empty text; MuPDF's own console output is noise.
    tools = getattr(pymupdf, "TOOLS", None)
    if tools is not None:
        try:
            tools.mupdf_display_errors(False)
            tools.mupdf_display_warnings(False)
        except AttributeError:
            pass
    return pymupdf


def require_pymupdf() -> None:
    """Fail before any work starts when PyMuPDF is not installed."""
    _pymupdf()


def without_path(message: str, path: Path) -> str:
    """The message with the file's location replaced by its name. Errors are stored in the index, which must not
    reveal where the library lives on this computer."""
    spellings = {str(path), path.as_posix()}
    try:
        resolved = path.resolve()
        spellings |= {str(resolved), resolved.as_posix()}
    except OSError:
        pass
    for spelling in sorted(spellings, key=len, reverse=True):
        message = message.replace(spelling, path.name)
    return message


def extract_pdf_pages(path: Path | None, max_pages: int, min_text_length: int = MIN_TEXT_LENGTH) -> PdfText:
    """Text of the first ``max_pages`` pages (all pages when ``max_pages`` is 0 or less).

    With less than ``min_text_length`` characters of text in those pages the status is ``no_text``.
    """
    if path is None or not path.is_file():
        return PdfText("missing")
    pymupdf = _pymupdf()
    try:
        with pymupdf.open(str(path)) as document:
            if document.needs_pass and not document.authenticate(""):
                return PdfText("error", total_pages=document.page_count, error="The PDF is password-protected")
            total = document.page_count
            count = min(total, max_pages) if max_pages > 0 else total
            raw_pages = [document.load_page(index).get_text("text") for index in range(count)]
    except Exception as error:  # noqa: BLE001 - PyMuPDF raises various types for damaged files
        return PdfText("error", error=without_path(f"{type(error).__name__}: {error}", path))
    pages = pages_from_texts(raw_pages)
    if max_pages > 0:
        pages = [page for page in pages if page.page_index < max_pages]
    if not pages or sum(utf16_len(page.text) for page in pages) < min_text_length:
        return PdfText("no_text", total_pages=total)
    return PdfText("indexed", pages=pages, total_pages=total)
