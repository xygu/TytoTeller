"""
对同一 PDF 依次试用三种现成工具，检查「图内标签串」是否仍出现在抽取的正文流里。

用法（Git Bash，与 pdfreader venv）:
  source pdfreader/Scripts/activate
  pip install -r tool_compare/requirements-three-tools.txt
  python tool_compare/run_three_tools.py [PDF路径]
  python tool_compare/run_three_tools.py --only pymupdf4llm [PDF路径]

环境变量:
  PDF_TEST   默认测试用 PDF（未传参时使用）

输出:
  tool_compare/out/*.md / *.json 以及控制台摘要。

面向读屏的无障碍 HTML（去图内标签串、目录与「返回目录」）见同目录 a11y_pdf_to_html.py。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

# 判定「图 1 面板那一行」泄漏：四个词组须紧密相连（中间只有空白），与正文/图注里
# “wave modelling at 0.25°, hurricane tracking …” 这种插入语区分开。
# 正文中单独出现 “wave modelling” 不算泄漏。
_FIGURE_TRIPLE_RE = re.compile(
    r"wave\s+modelling\s+hurricane\s+tracking\s+weather\s+forecasting(?:\s+[\d.]+\s*°?)?",
    re.IGNORECASE,
)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
OUT.mkdir(parents=True, exist_ok=True)


def _default_pdf() -> Path:
    env = os.environ.get("PDF_TEST", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return Path(r"C:\aliezaliez\工作\aurora-foundation.pdf").expanduser().resolve()


def _parse_args() -> tuple[Path, frozenset[str]]:
    ap = argparse.ArgumentParser(description="对比 PDF 抽取工具是否漏出图内标签行")
    ap.add_argument(
        "pdf",
        nargs="?",
        type=Path,
        default=None,
        help="输入 PDF（默认同环境变量 PDF_TEST 或内置默认路径）",
    )
    ap.add_argument(
        "--only",
        nargs="+",
        metavar="TOOL",
        help="只运行指定工具: pymupdf4llm unstructured docling",
    )
    args = ap.parse_args()
    pdf = (args.pdf or _default_pdf()).expanduser().resolve()
    only = frozenset(x.strip().lower() for x in (args.only or []))
    return pdf, only


def figure_label_line_leaked(text: str) -> bool:
    return bool(_FIGURE_TRIPLE_RE.search(text or ""))


def wave_modelling_mentions(text: str) -> int:
    return len(re.findall(r"wave\s+modelling", text or "", flags=re.IGNORECASE))


def _leak_report(text: str) -> dict:
    t = text or ""
    return {
        "figure_label_line_leak": figure_label_line_leaked(t),
        "wave_modelling_count": wave_modelling_mentions(t),
    }


def _ascii_work_copy(pdf: Path) -> tuple[Path, Path | None]:
    """
    unstructured / docling 在 Windows 上对含中文等非 ASCII 的路径易失败（pdfminer 打开失败
    或 docling_parse 资源路径错乱）。复制到 %TEMP% 下仅 ASCII 的文件名再解析。
    返回 (用于解析的路径, 临时文件路径或 None)。
    """
    p = pdf.resolve()
    if str(p).isascii():
        return p, None
    dst = Path(tempfile.gettempdir()) / "_pdfreader_three_tools_input.pdf"
    shutil.copy2(p, dst)
    return dst, dst


def run_pymupdf4llm(pdf: Path) -> dict:
    name = "pymupdf4llm"
    try:
        import pymupdf4llm  # type: ignore
    except ImportError as e:
        return {"tool": name, "ran": False, "error": f"import: {e}"}
    try:
        md = pymupdf4llm.to_markdown(str(pdf))
    except Exception as e:
        return {"tool": name, "ran": False, "error": f"to_markdown: {e}"}
    (OUT / f"{name}.md").write_text(md, encoding="utf-8")
    rep = _leak_report(md)
    return {
        "tool": name,
        "ran": True,
        "markdown_chars": len(md),
        **rep,
    }


def run_unstructured(pdf: Path) -> dict:
    name = "unstructured"
    try:
        from unstructured.partition.pdf import partition_pdf  # type: ignore
    except ImportError as e:
        return {"tool": name, "ran": False, "error": f"import: {e}"}
    try:
        elements = partition_pdf(
            filename=str(pdf),
            strategy="fast",
            infer_table_structure=False,
            languages=["eng"],
        )
    except Exception as e:
        return {"tool": name, "ran": False, "error": f"partition_pdf: {e}"}

    def cat(el) -> str:
        c = getattr(el, "category", None)
        if c is None:
            return "unknown"
        return str(c)

    all_text = "\n\n".join((getattr(el, "text", None) or "") for el in elements)
    narrative_cats = frozenset(
        {
            "NarrativeText",
            "Title",
            "Header",
            "ListItem",
            "UncategorizedText",
        }
    )
    body_like = "\n\n".join(
        (el.text or "")
        for el in elements
        if cat(el) in narrative_cats and (el.text or "").strip()
    )
    meta = [
        {"category": cat(el), "preview": (el.text or "")[:160].replace("\n", " ")}
        for el in elements
        if figure_label_line_leaked(el.text or "")
    ]
    (OUT / f"{name}_all.txt").write_text(all_text, encoding="utf-8")
    (OUT / f"{name}_bodylike.txt").write_text(body_like, encoding="utf-8")
    leak_all = _leak_report(all_text)
    leak_body = _leak_report(body_like)
    return {
        "tool": name,
        "ran": True,
        "element_count": len(elements),
        "leak_in_all_text": leak_all,
        "leak_in_bodylike": leak_body,
        "elements_with_triple_phrase": meta,
    }


def run_docling(pdf: Path) -> dict:
    name = "docling"
    try:
        from docling.document_converter import DocumentConverter  # type: ignore
    except ImportError as e:
        return {"tool": name, "ran": False, "error": f"import: {e}"}
    try:
        conv = DocumentConverter()
        result = conv.convert(str(pdf))
        md = result.document.export_to_markdown()
    except Exception as e:
        return {"tool": name, "ran": False, "error": f"convert: {e}"}
    (OUT / f"{name}.md").write_text(md, encoding="utf-8")
    rep = _leak_report(md)
    return {
        "tool": name,
        "ran": True,
        "markdown_chars": len(md),
        **rep,
    }


def main() -> None:
    pdf, only = _parse_args()
    if not pdf.is_file():
        print(f"PDF not found: {pdf}", file=sys.stderr)
        raise SystemExit(1)

    print(f"PDF: {pdf}")
    pdf_work, temp_copy = _ascii_work_copy(pdf)
    if temp_copy is not None:
        print(f"(unstructured/docling 使用临时副本: {pdf_work})")

    results: list[dict] = []
    try:
        runners = [
            ("pymupdf4llm", lambda: run_pymupdf4llm(pdf)),
            ("unstructured", lambda: run_unstructured(pdf_work)),
            ("docling", lambda: run_docling(pdf_work)),
        ]
        for key, fn in runners:
            if only and key not in only:
                results.append({"tool": key, "ran": False, "skipped": "not selected (--only)"})
                continue
            results.append(fn())
    finally:
        if temp_copy is not None and temp_copy.is_file():
            try:
                temp_copy.unlink()
            except OSError:
                pass

    summary = {"pdf": str(pdf), "results": results}
    (OUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== 摘要 ===")
    print(
        "泄漏标准: 四个词组紧密相连: "
        "\"wave modelling hurricane tracking weather forecasting\"（中间无 at 0.25° 等插入语；不区分大小写；"
        "末尾可有 0.1° 等）。"
        "\n单独出现 wave modelling、或图注里带 at …° 的列举，不算泄漏。"
    )
    for r in results:
        t = r.get("tool", "?")
        if r.get("skipped"):
            print(f"[{t}] 跳过: {r.get('skipped')}")
            continue
        if not r.get("ran"):
            print(f"[{t}] 未运行: {r.get('error', '')}")
            continue
        if t == "unstructured":
            la = r.get("leak_in_all_text", {})
            lb = r.get("leak_in_bodylike", {})
            print(
                f"[{t}] elements={r.get('element_count')} "
                f"triple_leak_all={la.get('figure_label_line_leak')} "
                f"triple_leak_bodylike={lb.get('figure_label_line_leak')} "
                f"wave_modelling_mentions={la.get('wave_modelling_count')}"
            )
            hits = r.get("elements_with_triple_phrase") or []
            if hits:
                print(f"    含三连词的元素: {json.dumps(hits, ensure_ascii=False)[:500]}")
        else:
            print(
                f"[{t}] chars={r.get('markdown_chars')} "
                f"triple_leak={r.get('figure_label_line_leak')} "
                f"wave_modelling_mentions={r.get('wave_modelling_count')}"
            )
    print(f"\n详细输出目录: {OUT}")


if __name__ == "__main__":
    main()
