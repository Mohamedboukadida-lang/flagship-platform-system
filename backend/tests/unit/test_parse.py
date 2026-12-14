from io import BytesIO

import pytest
from pypdf import PdfReader, PdfWriter

from lotse.modules.ingestion.parse import (
    MARKDOWN,
    MAX_PDF_PAGES,
    PDF,
    TEXT,
    Section,
    UnsupportedFile,
    parse,
)


def make_pdf(pages: list[list[str]]) -> bytes:
    """A minimal valid PDF: one Helvetica text line per string, one page per list."""
    count = len(pages)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids ["
        + b" ".join(f"{4 + 2 * i} 0 R".encode() for i in range(count))
        + f"] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, lines in enumerate(pages):
        stream = (
            b"BT /F1 12 Tf 14 TL 72 720 Td "
            + b" ".join(b"(" + line.encode("latin-1") + b") Tj T*" for line in lines)
            + b" ET"
        )
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> " + f"/Contents {5 + 2 * i} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def with_outline(pdf: bytes, entries: list[tuple[str, int, int | None]]) -> bytes:
    """Add bookmarks: (title, page, index of the parent entry or None)."""
    writer = PdfWriter(clone_from=PdfReader(BytesIO(pdf)))
    added = []
    for title, page, parent in entries:
        added.append(
            writer.add_outline_item(
                title=title,
                page_number=page,
                parent=None if parent is None else added[parent],
            )
        )
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_markdown_headings_form_paths_and_blank_lines_split_paragraphs() -> None:
    text = (
        "Intro line.\n\n"
        "# Handbook\n"
        "Welcome.\n\n"
        "## Time off\n"
        "Staff accrue leave.\n"
        "It is paid.\n\n\n"
        "### Accrual ###\n"
        "Two days a month.\n"
        "## Expenses\n"
        "Keep receipts.\n"
    )
    assert parse(text.encode(), MARKDOWN) == [
        Section("", ("Intro line.",)),
        Section("Handbook", ("Welcome.",)),
        Section("Handbook > Time off", ("Staff accrue leave.\nIt is paid.",)),
        Section("Handbook > Time off > Accrual", ("Two days a month.",)),
        Section("Handbook > Expenses", ("Keep receipts.",)),
    ]


def test_a_markdown_heading_without_text_is_kept_as_an_empty_section() -> None:
    sections = parse(b"# Policies\n## Leave\n\nText.\n", MARKDOWN)
    assert sections == [
        Section("Policies", ()),
        Section("Policies > Leave", ("Text.",)),
    ]


def test_a_hash_inside_a_code_fence_is_not_a_heading_and_the_fence_stays_whole() -> None:
    text = "# Setup\n```bash\n# install\n\nmake setup\n```\nDone.\n"
    assert parse(text.encode(), MARKDOWN) == [
        Section("Setup", ("```bash\n# install\n\nmake setup\n```\nDone.",)),
    ]


def test_hashtags_and_crlf_line_ends_are_handled() -> None:
    text = b"#hashtag is text\r\n\r\n# Title\r\nBody\r\n"
    assert parse(text, MARKDOWN) == [
        Section("", ("#hashtag is text",)),
        Section("Title", ("Body",)),
    ]


def test_plain_text_is_one_section_of_paragraphs() -> None:
    data = "﻿First para\nstill first.\n \nSecond — ünïcode.\n\n".encode()
    assert parse(data, TEXT) == [
        Section("", ("First para\nstill first.", "Second — ünïcode.")),
    ]


@pytest.mark.parametrize(
    ("data", "mime"),
    [
        (make_pdf([["Hello"]]), TEXT),
        (make_pdf([["Hello"]]), MARKDOWN),
        (b"PK\x03\x04 a docx renamed to .md", MARKDOWN),
        (b"MZ\x90\x00 an executable", TEXT),
        (b"\x89PNG\r\n\x1a\n", TEXT),
        (b"text with a \x00 byte", TEXT),
        ("café".encode("latin-1"), TEXT),
        (b"", TEXT),
        (b"# Notes\nplain text, not a PDF", PDF),
        (b"Hello", "text/html"),
    ],
    ids=[
        "pdf-as-text",
        "pdf-as-markdown",
        "zip-as-markdown",
        "exe-as-text",
        "png-as-text",
        "nul-byte",
        "not-utf8",
        "empty",
        "text-as-pdf",
        "unsupported-type",
    ],
)
def test_content_that_does_not_match_the_declared_type_is_rejected(data: bytes, mime: str) -> None:
    with pytest.raises(UnsupportedFile):
        parse(data, mime)


def test_a_pdf_without_bookmarks_is_one_section_with_pages_in_order() -> None:
    pdf = make_pdf([["Page one says hello."], ["Page two says goodbye."]])
    assert parse(pdf, PDF) == [
        Section("", ("Page one says hello.", "Page two says goodbye.")),
    ]


def test_pdf_bookmarks_give_each_page_its_heading_path() -> None:
    pdf = with_outline(
        make_pdf([["Cover"], ["Leave rules"], ["More leave"], ["Pay rules"]]),
        [("Handbook", 1, None), ("Leave", 1, 0), ("Pay", 3, 0)],
    )
    assert parse(pdf, PDF) == [
        Section("", ("Cover",)),
        Section("Handbook > Leave", ("Leave rules", "More leave")),
        Section("Handbook > Pay", ("Pay rules",)),
    ]


def test_words_hyphenated_across_pdf_lines_are_joined() -> None:
    pdf = make_pdf([["Employees accrue pro-", "rata leave every month."]])
    assert parse(pdf, PDF) == [Section("", ("Employees accrue prorata leave every month.",))]


def test_a_broken_pdf_is_rejected() -> None:
    with pytest.raises(UnsupportedFile, match="could not be read"):
        parse(b"%PDF-1.4\nthis is not a pdf body", PDF)


def test_an_encrypted_pdf_is_rejected() -> None:
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf([["Secret"]]))))
    writer.encrypt(user_password="", owner_password="owner")
    out = BytesIO()
    writer.write(out)
    with pytest.raises(UnsupportedFile, match="encrypted"):
        parse(out.getvalue(), PDF)


def test_a_pdf_over_the_page_limit_is_rejected() -> None:
    pdf = make_pdf([[]] * (MAX_PDF_PAGES + 1))
    with pytest.raises(UnsupportedFile, match="pages"):
        parse(pdf, PDF)
