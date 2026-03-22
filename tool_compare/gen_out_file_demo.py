"""One-off demo: out_file/_sample.pdf, layout_dump.html, tytoteller.html."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from a11y_html import pdf_to_a11y_html  # noqa: E402


def main() -> None:
    out = _ROOT / "out_file"
    out.mkdir(parents=True, exist_ok=True)
    pdf = out / "_sample.pdf"

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 120), "Sample report", fontsize=20)
    page.insert_text((72, 170), "Introduction", fontsize=14)
    page.insert_text((72, 210), "This paragraph explains the purpose of the document.", fontsize=11)
    page.insert_text((72, 260), "Section two", fontsize=14)
    page.insert_text((72, 300), "More body text with a second block.", fontsize=11)
    doc.save(pdf)
    doc.close()

    doc = fitz.open(pdf)
    parts = [doc.load_page(i).get_text("html") for i in range(len(doc))]
    doc.close()

    naive = out / "layout_dump.html"
    head = """<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>layout dump</title></head><body>
"""
    naive.write_text(head + "\n".join(parts) + "\n</body></html>", encoding="utf-8")

    pdf_to_a11y_html(pdf, out / "tytoteller.html")
    print(naive)
    print(out / "tytoteller.html")


if __name__ == "__main__":
    main()
