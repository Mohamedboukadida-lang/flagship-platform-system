"""Turn an uploaded file into sections of paragraphs (spec section 8, steps 4 and 5).

Pure functions over bytes: no network, no database. The worker runs them on a downloaded
file. A file that is not what its registration says, is encrypted, broken or too large
raises UnsupportedFile, which ends the job as `failed`: retrying cannot help.

- Markdown: ATX headings (`#` to `######`) form the heading path; fenced code stays whole.
- Plain text: one section; paragraphs are separated by blank lines.
- PDF: bookmarks (the outline) give each page its heading path. A PDF without bookmarks is
  one section. Words hyphenated across a line break are joined again.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from pypdf import PdfReader

from lotse.core.jobs import NonRetryable

MAX_PDF_PAGES = 500  # spec section 8: bounded job duration
PATH_SEPARATOR = " > "

PDF = "application/pdf"
MARKDOWN = "text/markdown"
TEXT = "text/plain"

# Leading bytes of formats that must never pass as text, even when renamed.
_BINARY_MAGIC = (
    b"%PDF-",
    b"PK\x03\x04",  # zip, docx, xlsx
    b"MZ",  # Windows executables
    b"\x7fELF",
    b"\x89PNG",
    b"GIF8",
    b"\xff\xd8\xff",  # JPEG
    b"\xd0\xcf\x11\xe0",  # legacy Office
)
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ \t]{0,3}(```|~~~)")
_BLANK_LINES = re.compile(r"\n[ \t]*\n")
_HYPHEN_BREAK = re.compile(r"(\w)-\n(?=[a-zäöüß])")
_SPACES = re.compile(r"\s+")


class UnsupportedFile(NonRetryable):
    """The file cannot be ingested. The message is safe to show to the uploader."""


@dataclass(frozen=True, slots=True)
class Section:
    heading_path: str  # "Handbook > Time off > Accrual"; empty before the first heading
    paragraphs: tuple[str, ...]


def parse(data: bytes, mime: str) -> list[Section]:
    """Sections in document order. Sections without paragraphs are kept (a heading with no
    text); the chunker skips them."""
    if mime == PDF:
        _require_pdf(data)
        return _parse_pdf(data)
    text = _require_text(data)
    if mime == MARKDOWN:
        return _parse_markdown(text)
    if mime == TEXT:
        return [Section("", _paragraphs(text))]
    raise UnsupportedFile(f"files of type {mime} are not supported")


def _require_pdf(data: bytes) -> None:
    if not data.startswith(b"%PDF-"):
        raise UnsupportedFile("the file is not a PDF")


def _require_text(data: bytes) -> str:
    if not data:
        raise UnsupportedFile("the file is empty")
    if data.startswith(_BINARY_MAGIC) or b"\x00" in data:
        raise UnsupportedFile("the file is not text")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnsupportedFile("the file is not UTF-8 text") from exc


def _paragraphs(text: str) -> tuple[str, ...]:
    blocks = (block.strip() for block in _BLANK_LINES.split(text.replace("\r\n", "\n")))
    return tuple(block for block in blocks if block)


def _parse_markdown(text: str) -> list[Section]:
    sections: list[Section] = []
    path: list[tuple[int, str]] = []  # (level, title) of the open headings
    paragraphs: list[str] = []
    lines: list[str] = []
    in_fence = False

    def end_paragraph() -> None:
        block = "\n".join(lines).strip()
        if block:
            paragraphs.append(block)
        lines.clear()

    def end_section() -> None:
        end_paragraph()
        heading = PATH_SEPARATOR.join(title for _, title in path)
        if paragraphs or heading:
            sections.append(Section(heading, tuple(paragraphs)))
        paragraphs.clear()

    for line in text.replace("\r\n", "\n").split("\n"):
        if _FENCE.match(line):
            in_fence = not in_fence
            lines.append(line)
            continue
        heading = None if in_fence else _HEADING.match(line)
        if heading:
            end_section()
            level = len(heading.group(1))
            path[:] = [(lvl, title) for lvl, title in path if lvl < level]
            path.append((level, heading.group(2) or "Untitled"))
        elif not in_fence and not line.strip():
            end_paragraph()
        else:
            lines.append(line)
    end_section()
    return sections


def _parse_pdf(data: bytes) -> list[Section]:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise UnsupportedFile("the PDF is encrypted")
        page_count = len(reader.pages)
        if page_count > MAX_PDF_PAGES:
            raise UnsupportedFile(f"the PDF has more than {MAX_PDF_PAGES} pages")
        headings = _page_headings(reader, page_count)
        texts = [page.extract_text() or "" for page in reader.pages]
    except UnsupportedFile:
        raise
    except Exception as exc:
        # Parsing is deterministic: whatever a malformed file raises, it raises every time.
        raise UnsupportedFile("the PDF could not be read") from exc

    sections: list[Section] = []
    for heading, text in zip(headings, texts, strict=True):
        paragraphs = _pdf_paragraphs(text)
        if sections and sections[-1].heading_path == heading:
            sections[-1] = Section(heading, sections[-1].paragraphs + paragraphs)
        else:
            sections.append(Section(heading, paragraphs))
    return sections


def _pdf_paragraphs(text: str) -> tuple[str, ...]:
    text = _HYPHEN_BREAK.sub(r"\1", text.replace("\x00", ""))
    return tuple(_SPACES.sub(" ", block).strip() for block in _paragraphs(text))


def _page_headings(reader: PdfReader, page_count: int) -> list[str]:
    """The heading path in force on each page: the last bookmark that starts on or before it."""
    starts = sorted(_outline(reader, reader.outline, ()), key=lambda entry: entry[0])
    headings, current, index = [], "", 0
    for page in range(page_count):
        while index < len(starts) and starts[index][0] <= page:
            current = PATH_SEPARATOR.join(starts[index][1])
            index += 1
        headings.append(current)
    return headings


def _outline(
    reader: PdfReader, items: list[Any], parents: tuple[str, ...]
) -> Iterator[tuple[int, tuple[str, ...]]]:
    """(page, path) for every bookmark. In pypdf's outline, a list after an item holds its
    children."""
    path = parents
    for item in items:
        if isinstance(item, list):
            yield from _outline(reader, item, path)
            continue
        path = (*parents, str(item.title).strip() or "Untitled")
        page = reader.get_destination_page_number(item)
        if page is not None and page >= 0:
            yield page, path
