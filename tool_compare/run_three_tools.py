"""
Extract Markdown with pymupdf4llm (force_text=False) and write tool_compare/out/*.md + summary.json.

Run from repository root:
  pip install -r requirements.txt
  python tool_compare/run_three_tools.py path/to/file.pdf
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from a11y_html import _ascii_work_copy, figure_label_line_leaked  # noqa: E402

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
OUT.mkdir(parents=True, exist_ok=True)


def wave_modelling_mentions(text: str) -> int:
    return len(re.findall(r"wave\s+modelling", text or "", flags=re.IGNORECASE))


def run_pymupdf4llm(pdf: Path) -> dict:
    name = "pymupdf4llm"
    try:
        import pymupdf4llm  # type: ignore
    except ImportError as e:
        return {"tool": name, "ran": False, "error": f"import: {e}"}
    pdf_work, temp = _ascii_work_copy(pdf)
    try:
        md = pymupdf4llm.to_markdown(str(pdf_work), force_text=False)
    except Exception as e:
        return {"tool": name, "ran": False, "error": f"to_markdown: {e}"}
    finally:
        if temp is not None and temp.is_file():
            try:
                temp.unlink()
            except OSError:
                pass
    (OUT / f"{name}.md").write_text(md, encoding="utf-8")
    return {
        "tool": name,
        "ran": True,
        "markdown_chars": len(md),
        "figure_label_line_leak": figure_label_line_leaked(md),
        "wave_modelling_count": wave_modelling_mentions(md),
        "picture_markers": md.count("End of picture text"),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="pymupdf4llm extract → tool_compare/out/")
    ap.add_argument("pdf", type=Path, help="Input PDF")
    args = ap.parse_args()
    pdf = args.pdf.expanduser().resolve()
    if not pdf.is_file():
        print(f"PDF not found: {pdf}", file=sys.stderr)
        raise SystemExit(1)

    print(f"PDF: {pdf}")
    r = run_pymupdf4llm(pdf)
    summary = {"pdf": str(pdf), "results": [r]}
    (OUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if not r.get("ran"):
        print(f"[pymupdf4llm] failed: {r.get('error', '')}", file=sys.stderr)
        raise SystemExit(1)
    print(
        f"[pymupdf4llm] chars={r.get('markdown_chars')} "
        f"triple_leak={r.get('figure_label_line_leak')} "
        f"wave_modelling_mentions={r.get('wave_modelling_count')} "
        f"picture_markers={r.get('picture_markers')}"
    )
    print(f"Output: {OUT}")


if __name__ == "__main__":
    main()
