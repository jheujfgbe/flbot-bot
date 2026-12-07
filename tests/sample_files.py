"""Маленькие настоящие файлы для тестов: PDF, Word, Excel, PowerPoint, архив — собраны вручную."""

from __future__ import annotations

import io
import zipfile

_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def zipped(parts: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def tiny_pdf(text: str) -> bytes:
    """PDF из одной страницы с одной строкой латиницей."""
    content = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def tiny_docx(*paragraphs: str) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in paragraphs)
    return zipped(
        {
            "[Content_Types].xml": (
                f"{_XML}<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"/>"
            ),
            "word/document.xml": (
                f"{_XML}<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\">"
                f"<w:body>{body}</w:body></w:document>"
            ),
        }
    )


def tiny_xlsx(rows: list[list[str]], sheet: str = "Данные") -> bytes:
    lines = []
    for number, row in enumerate(rows, start=1):
        cells = "".join(
            f'<c r="{chr(ord("A") + column)}{number}" t="inlineStr"><is><t>{value}</t></is></c>'
            for column, value in enumerate(row)
        )
        lines.append(f'<row r="{number}">{cells}</row>')
    return zipped(
        {
            "xl/workbook.xml": (
                f"{_XML}<workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" "
                "xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\">"
                f"<sheets><sheet name=\"{sheet}\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>"
            ),
            "xl/worksheets/sheet1.xml": (
                f"{_XML}<worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">"
                f"<sheetData>{''.join(lines)}</sheetData></worksheet>"
            ),
        }
    )


def tiny_pptx(*slides: list[str]) -> bytes:
    sheets = []
    for number, lines in enumerate(slides, start=1):
        shapes = "".join(
            f'<p:sp><p:txBody><a:p><a:r><a:t>{line}</a:t></a:r></a:p></p:txBody></p:sp>'
            for line in lines
        )
        sheets.append(
            (
                f"ppt/slides/slide{number}.xml",
                f"{_XML}<p:sld {ns}>{shapes}</p:sld>",
            )
        )
    return zipped(dict(sheets))


ns = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
)
