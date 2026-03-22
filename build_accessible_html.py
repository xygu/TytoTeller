"""
TytoTeller — PDF → accessible HTML via pymupdf4llm (force_text=False) and the shared a11y shell.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import webbrowser
from pathlib import Path

import _tytoteller_import_hook as _tt_ih

_tt_ih.install()

from a11y_html import pdf_to_a11y_html


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _win_message_box(text: str, *, title: str = "TytoTeller", icon: int = 0x10) -> None:
    """icon: 0x10=error, 0x40=info (Windows only)."""
    import ctypes

    ctypes.windll.user32.MessageBoxW(0, text[:2048], title, icon)


def _positional_pdf_if_valid(raw: Path | None) -> Path | None:
    """Only treat argv[1] as input when it is an existing PDF file.

    PyInstaller / shortcuts / misconfigured launchers sometimes pass a non-PDF
    first argument; in that case we must not skip the file picker (Windows).
    """
    if raw is None:
        return None
    try:
        p = raw.expanduser()
    except OSError:
        return None
    if not str(p).lower().endswith(".pdf"):
        return None
    if not p.is_file():
        return None
    return p.resolve()


def _pick_pdf_via_dialog() -> Path | None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askopenfilename(
        title="选择要转换的 PDF",
        filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")],
    )
    root.destroy()
    return Path(path) if path else None


def _fail(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr, flush=True)
    if _is_frozen() and sys.platform == "win32":
        _win_message_box(msg)
    raise SystemExit(code)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

    ap = argparse.ArgumentParser(
        description="TytoTeller — PDF → accessible HTML (pymupdf4llm + a11y shell).",
    )
    ap.add_argument(
        "pdf_openwith",
        nargs="?",
        type=Path,
        default=None,
        help="PDF path (e.g. Windows “Open with” / double-click on TytoTeller.exe)",
    )
    ap.add_argument(
        "--pdf",
        type=Path,
        default=None,
        help="Input PDF when not using the positional path",
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory (writes index.html). Default: ./out_html, or a temp folder for Open-with mode",
    )
    ap.add_argument(
        "--open-browser",
        action="store_true",
        help="After build, open index.html (for --pdf / CLI use)",
    )
    ap.add_argument(
        "--no-browser",
        action="store_true",
        help="With positional PDF (Open-with style), do not open the browser",
    )
    args = ap.parse_args()

    pdf_from_pos = _positional_pdf_if_valid(args.pdf_openwith)
    launched_by_association = pdf_from_pos is not None
    if launched_by_association:
        pdf_path = pdf_from_pos
    elif args.pdf is not None:
        pdf_path = args.pdf.expanduser().resolve()
    elif _is_frozen() and sys.platform == "win32":
        picked = _pick_pdf_via_dialog()
        if picked is None:
            raise SystemExit(0)
        pdf_path = picked.resolve()
        launched_by_association = True
    else:
        ap.print_help()
        print(
            "\nError: provide a PDF as the first argument or use --pdf.",
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(2)

    if not pdf_path.is_file():
        _fail(f"找不到 PDF 文件：\n{pdf_path}", code=1)

    if launched_by_association:
        if args.out is None:
            out_dir = Path(tempfile.mkdtemp(prefix="tytoteller_"))
        else:
            out_dir = args.out.expanduser().resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
        open_browser = not args.no_browser
    else:
        out_dir = args.out if args.out is not None else Path("out_html")
        if not out_dir.is_absolute():
            out_dir = (Path.cwd() / out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        open_browser = args.open_browser

    try:
        out_file = pdf_to_a11y_html(pdf_path, out_dir / "index.html")
    except Exception as e:
        msg = str(e) or type(e).__name__
        _fail(f"转换失败：\n{msg}", code=1)

    print(out_file, flush=True)
    if open_browser:
        webbrowser.open(out_file.resolve().as_uri())


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        msg = str(e) or type(e).__name__
        print(msg, file=sys.stderr, flush=True)
        if _is_frozen() and sys.platform == "win32":
            _win_message_box(msg)
        raise SystemExit(1)
