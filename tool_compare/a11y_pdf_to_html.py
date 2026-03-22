# -*- coding: utf-8 -*-
"""
Write TytoTeller-style accessible HTML (pymupdf4llm + shared shell) under tool_compare/out/.

Run from repository root:
  pip install -r requirements.txt
  python tool_compare/a11y_pdf_to_html.py path/to/file.pdf
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from a11y_html import pdf_to_a11y_html  # noqa: E402

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
OUT.mkdir(parents=True, exist_ok=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="TytoTeller HTML sample → tool_compare/out/")
    ap.add_argument("pdf", type=Path, help="Input PDF")
    args = ap.parse_args()
    pdf = args.pdf.expanduser().resolve()
    if not pdf.is_file():
        print(f"PDF not found: {pdf}", file=sys.stderr)
        raise SystemExit(1)
    target = OUT / "a11y_pymupdf4llm.html"
    pdf_to_a11y_html(pdf, target)
    print(target)


if __name__ == "__main__":
    main()
