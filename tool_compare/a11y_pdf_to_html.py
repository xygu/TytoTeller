# -*- coding: utf-8 -*-
"""
将 PDF 转为面向屏幕朗读器的 HTML（三种工具路径 + 统一外壳）。

设计要点（视障友好）：
- 去掉图内 OCR/面板标签串（如 “Wave modelling … Hurricane tracking …”），避免插入正文朗读顺序。
- Docling HTML 中 <details><summary>Meta</summary> 在读屏下行为因浏览器/读屏组合而异，直接剥离最稳妥。
- 顶部目录 landmark + 正文内 sticky「返回目录」+ 首条跳过链接，便于随时回到主目录。

用法（在 pdfreader venv 中）:
  pip install -r tool_compare/requirements-three-tools.txt
  pip install markdown
  python tool_compare/a11y_pdf_to_html.py [PDF路径]
  python tool_compare/a11y_pdf_to_html.py --only pymupdf4llm [PDF]

环境变量 PDF_TEST：未传参时的默认 PDF（与 run_three_tools 一致）。
"""

from __future__ import annotations

import argparse
import html as html_module
import re
import shutil
import sys
import tempfile
from pathlib import Path

# 与 run_three_tools 一致的「图内标签行」检测（紧密相连的四段）
_FIGURE_TRIPLE_RE = re.compile(
    r"wave\s+modelling\s+hurricane\s+tracking\s+weather\s+forecasting(?:\s+[\d.]+\s*°?)?",
    re.IGNORECASE,
)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
OUT.mkdir(parents=True, exist_ok=True)

_DOC_TITLE_RE = re.compile(r"^#+\s+(.+)$", re.MULTILINE)

# Docling 将图片元数据包在 Meta 折叠里
_DOCLING_META_DETAILS_RE = re.compile(
    r"<details>\s*<summary>\s*Meta\s*</summary>.*?</details>",
    re.IGNORECASE | re.DOTALL,
)
_BODY_INNER_RE = re.compile(r"<body[^>]*>(.*)</body>", re.IGNORECASE | re.DOTALL)


def _default_pdf() -> Path:
    import os

    env = os.environ.get("PDF_TEST", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return Path(r"C:\aliezaliez\工作\aurora-foundation.pdf").expanduser().resolve()


def _ascii_work_copy(pdf: Path) -> tuple[Path, Path | None]:
    p = pdf.resolve()
    if str(p).isascii():
        return p, None
    dst = Path(tempfile.gettempdir()) / "_pdfreader_a11y_input.pdf"
    shutil.copy2(p, dst)
    return dst, dst


def figure_label_line_leaked(text: str) -> bool:
    return bool(_FIGURE_TRIPLE_RE.search(text or ""))


def _extract_body_inner(full_html: str) -> str:
    m = _BODY_INNER_RE.search(full_html or "")
    if m:
        return m.group(1).strip()
    return (full_html or "").strip()


def filter_unstructured_figure_spam(elements: list) -> list:
    """
    unstructured 的 fast 策略常把图面板文字标成 Title/Header。
    从单字母面板标记 Header（a/b/c）起，跳过直到真正的图说明 NarrativeText（Fig. / Figure）。
    """
    out: list = []
    i, n = 0, len(elements)
    while i < n:
        el = elements[i]
        cat = getattr(el, "category", None)
        t = (getattr(el, "text", None) or "").strip()
        if cat == "Header" and len(t) == 1 and t.isalpha():
            j = i + 1
            found = False
            while j < n:
                e2 = elements[j]
                if getattr(e2, "category", None) == "NarrativeText":
                    t2 = (getattr(e2, "text", None) or "").strip()
                    if t2.startswith("Fig.") or t2.startswith("Figure "):
                        found = True
                        break
                j += 1
            if found:
                i = j
                continue
        out.append(el)
        i += 1
    return out


def _slug_fragment(title: str, idx: int) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", (title or "").strip())
    s = re.sub(r"-+", "-", s).strip("-").lower()[:40]
    return s or f"h-{idx}"


def _strip_heading_markdown(title: str) -> str:
    s = title.strip()
    if s.startswith("**") and s.endswith("**") and s.count("**") == 2:
        return s[2:-2].strip()
    return s


def _md_heading_lines(md: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for line in md.splitlines():
        m = re.match(r"^(#{1,6})\s+(.+)$", line)
        if m:
            out.append((len(m.group(1)), _strip_heading_markdown(m.group(2))))
    return out


def _inject_heading_ids(html_fragment: str, headings: list[tuple[int, str]]) -> str:
    """按出现顺序为 h1–h6 注入与目录一致的 id。"""
    if not headings:
        return html_fragment
    counts: dict[str, int] = {}
    ids: list[str] = []
    for i, (_lvl, title) in enumerate(headings):
        base = _slug_fragment(title, i)
        n = counts.get(base, 0)
        counts[base] = n + 1
        frag = base if n == 0 else f"{base}-{n}"
        ids.append(f"heading-{frag}")

    seq = iter(ids)

    def repl(m: re.Match[str]) -> str:
        tag = m.group(1).lower()
        rest = m.group(2) or ""
        if 'id="' in rest:
            return m.group(0)
        try:
            hid = next(seq)
        except StopIteration:
            return m.group(0)
        return f"<{tag}{rest} id=\"{hid}\">"

    return re.sub(r"<(h[1-6])([^>]*)>", repl, html_fragment, flags=re.IGNORECASE)


def _toc_html_from_headings(headings: list[tuple[int, str]], ids: list[str]) -> str:
    if not headings:
        return ""
    lis = []
    for i, (lvl, title) in enumerate(headings):
        if i >= len(ids):
            break
        esc = html_module.escape(title)
        lis.append(
            f'  <li><a href="#{ids[i]}">{esc}</a> <span class="toc-lvl">(H{lvl})</span></li>'
        )
    return (
        '<nav id="document-toc" aria-label="文档目录" class="doc-toc">\n'
        '  <h2 class="toc-heading">文档目录</h2>\n'
        "  <ol>\n" + "\n".join(lis) + "\n  </ol>\n</nav>\n"
    )


def _heading_anchor_ids(headings: list[tuple[int, str]]) -> list[str]:
    counts: dict[str, int] = {}
    out: list[str] = []
    for i, (_lvl, title) in enumerate(headings):
        base = _slug_fragment(title, i)
        n = counts.get(base, 0)
        counts[base] = n + 1
        frag = base if n == 0 else f"{base}-{n}"
        out.append(f"heading-{frag}")
    return out


def _wrap_a11y_shell(
    *,
    title: str,
    body_inner_html: str,
    toc_html: str,
    lang: str = "zh-CN",
) -> str:
    skip = "跳到主目录"
    back = "返回文档目录"
    css = """
:root { --sticky-bg: #f4f4f4; --link: #0b57d0; --focus: #0066cc; }
html { scroll-padding-top: 3rem; }
body { font-family: system-ui, "Segoe UI", sans-serif; line-height: 1.55; max-width: 48rem; margin: 0 auto; padding: 0 1rem 4rem; }
.skip-link {
  position: absolute; left: -9999px; top: auto; width: 1px; height: 1px; overflow: hidden;
}
.skip-link:focus {
  position: fixed; left: 1rem; top: 1rem; z-index: 1000; width: auto; height: auto;
  padding: 0.75rem 1rem; background: #fff; border: 2px solid var(--focus);
  clip: auto; overflow: visible;
}
.toc-return {
  position: sticky; top: 0; z-index: 50; margin: 0 -1rem; padding: 0.5rem 1rem;
  background: var(--sticky-bg); border-bottom: 1px solid #ccc;
}
.toc-return a { color: var(--link); font-weight: 600; }
.doc-toc { margin: 1.25rem 0 2rem; padding: 1rem; border: 1px solid #ddd; border-radius: 6px; }
.toc-heading { font-size: 1.1rem; margin: 0 0 0.5rem; }
.doc-toc ol { margin: 0; padding-left: 1.25rem; }
.toc-lvl { color: #666; font-size: 0.85em; }
main { margin-top: 1rem; }
main img { max-width: 100%; height: auto; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0; }
th, td { border: 1px solid #ccc; padding: 0.35rem 0.5rem; }
"""
    return f"""<!DOCTYPE html>
<html lang="{html_module.escape(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_module.escape(title)}</title>
<style>{css}</style>
</head>
<body>
<a href="#document-toc" class="skip-link">{html_module.escape(skip)}</a>
<div class="toc-return" role="navigation" aria-label="快捷导航">
  <a href="#document-toc">{html_module.escape(back)}</a>
</div>
{toc_html}
<main id="document-main" role="main">
{body_inner_html}
</main>
<div class="toc-return" role="navigation" aria-label="页尾导航">
  <a href="#document-toc">{html_module.escape(back)}</a>
</div>
</body>
</html>
"""


def _md_to_html_fragment(md: str) -> str:
    import markdown

    return markdown.markdown(
        md,
        extensions=["tables", "fenced_code", "nl2br"],
        output_format="html5",
    )


def run_pymupdf4llm_html(pdf: Path) -> dict:
    name = "pymupdf4llm"
    try:
        import pymupdf4llm  # type: ignore
    except ImportError as e:
        return {"tool": name, "ok": False, "error": str(e)}
    md = pymupdf4llm.to_markdown(str(pdf), force_text=False)
    leak = figure_label_line_leaked(md)
    m = _DOC_TITLE_RE.search(md)
    title = (m.group(1).strip() if m else pdf.stem)[:120]
    hlines = _md_heading_lines(md)
    anchor_ids = _heading_anchor_ids(hlines)
    inner = _md_to_html_fragment(md)
    inner = _inject_heading_ids(inner, hlines)
    toc = _toc_html_from_headings(hlines, anchor_ids)
    full = _wrap_a11y_shell(title=title, body_inner_html=inner, toc_html=toc)
    path = OUT / f"a11y_{name}.html"
    path.write_text(full, encoding="utf-8")
    return {
        "tool": name,
        "ok": True,
        "html": str(path),
        "figure_triple_in_source_md": leak,
        "picture_markers": md.count("End of picture text"),
    }


def _render_unstructured_html(elements: list) -> str:
    parts: list[str] = []
    list_buf: list[str] = []

    def flush_list() -> None:
        nonlocal list_buf
        if not list_buf:
            return
        parts.append("<ul>\n" + "\n".join(list_buf) + "\n</ul>")
        list_buf = []

    for el in elements:
        cat = getattr(el, "category", None)
        raw = (getattr(el, "text", None) or "").strip()
        if not raw:
            continue
        text = html_module.escape(raw.replace("\n", " "))
        if cat == "ListItem":
            list_buf.append(f"  <li>{text}</li>")
            continue
        flush_list()
        if cat == "Title":
            parts.append(f"<h2>{text}</h2>")
        elif cat == "Header":
            parts.append(f"<h3>{text}</h3>")
        elif cat in ("NarrativeText", "UncategorizedText", "Footer"):
            parts.append(f"<p>{text}</p>")
        else:
            parts.append(f"<p>{text}</p>")
    flush_list()
    return "\n".join(parts)


def run_unstructured_html(pdf: Path) -> dict:
    name = "unstructured"
    try:
        from unstructured.partition.pdf import partition_pdf  # type: ignore
    except ImportError as e:
        return {"tool": name, "ok": False, "error": str(e)}
    elements = partition_pdf(
        filename=str(pdf),
        strategy="fast",
        infer_table_structure=False,
        languages=["eng"],
    )
    filtered = filter_unstructured_figure_spam(elements)
    narrative_cats = frozenset(
        {"NarrativeText", "Title", "Header", "ListItem", "UncategorizedText", "Footer"}
    )
    body_text = "\n\n".join(
        (getattr(el, "text", None) or "")
        for el in filtered
        if getattr(el, "category", None) in narrative_cats and (getattr(el, "text", None) or "").strip()
    )
    leak = figure_label_line_leaked(body_text)
    inner = _render_unstructured_html(
        [el for el in filtered if getattr(el, "category", None) in narrative_cats]
    )
    title = pdf.stem
    toc = (
        '<nav id="document-toc" aria-label="文档目录" class="doc-toc">\n'
        '  <h2 class="toc-heading">文档目录</h2>\n'
        "  <p>本页由 unstructured 导出；未从标题自动生成锚点目录，请使用标题导航或全文浏览。</p>\n"
        '  <p><a href="#document-main">跳到正文开头</a></p>\n'
        "</nav>\n"
    )
    full = _wrap_a11y_shell(title=title, body_inner_html=inner, toc_html=toc)
    path = OUT / f"a11y_{name}.html"
    path.write_text(full, encoding="utf-8")
    return {"tool": name, "ok": True, "html": str(path), "figure_triple_in_body": leak}


def run_docling_html(pdf: Path) -> dict:
    name = "docling"
    try:
        from docling.document_converter import DocumentConverter  # type: ignore
    except ImportError as e:
        return {"tool": name, "ok": False, "error": str(e)}
    try:
        conv = DocumentConverter()
        result = conv.convert(str(pdf))
        doc = result.document
        raw_html = doc.export_to_html(
            enable_chart_tables=False,
            include_annotations=False,
        )
    except Exception as e:
        return {"tool": name, "ok": False, "error": str(e)}
    cleaned = _DOCLING_META_DETAILS_RE.sub("", raw_html)
    while _DOCLING_META_DETAILS_RE.search(cleaned):
        cleaned = _DOCLING_META_DETAILS_RE.sub("", cleaned)
    leak_before = figure_label_line_leaked(raw_html)
    leak_after = figure_label_line_leaked(cleaned)
    title = pdf.stem
    body_only = _extract_body_inner(cleaned)
    toc = (
        '<nav id="document-toc" aria-label="文档目录" class="doc-toc">\n'
        '  <h2 class="toc-heading">文档目录</h2>\n'
        "  <p>Docling HTML 未自动提取标题目录；使用读屏的标题导航（H1–H6）或全文浏览。</p>\n"
        '  <p><a href="#document-main">跳到正文开头</a></p>\n'
        "</nav>\n"
    )
    inner = f'<div class="docling-root">\n{body_only}\n</div>'
    full = _wrap_a11y_shell(title=title, body_inner_html=inner, toc_html=toc)
    path = OUT / f"a11y_{name}.html"
    path.write_text(full, encoding="utf-8")
    return {
        "tool": name,
        "ok": True,
        "html": str(path),
        "figure_triple_in_raw_html": leak_before,
        "figure_triple_after_strip_meta_details": leak_after,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="无障碍 PDF→HTML（三工具）")
    ap.add_argument("pdf", nargs="?", type=Path, default=None)
    ap.add_argument(
        "--only",
        nargs="+",
        metavar="TOOL",
        help="只运行: pymupdf4llm unstructured docling",
    )
    args = ap.parse_args()
    pdf = (args.pdf or _default_pdf()).expanduser().resolve()
    only = frozenset(x.strip().lower() for x in (args.only or []))

    if not pdf.is_file():
        print(f"PDF not found: {pdf}", file=sys.stderr)
        raise SystemExit(1)

    pdf_work, temp = _ascii_work_copy(pdf)
    print(f"PDF: {pdf}")
    if temp:
        print(f"(unstructured/docling 使用临时副本: {pdf_work})")

    runners = [
        ("pymupdf4llm", lambda: run_pymupdf4llm_html(pdf)),
        ("unstructured", lambda: run_unstructured_html(pdf_work)),
        ("docling", lambda: run_docling_html(pdf_work)),
    ]

    print("\n=== 测试结果（源文本/HTML 是否仍含紧密四段图标签串）===")
    try:
        for key, fn in runners:
            if only and key not in only:
                print(f"[{key}] 跳过 (--only)")
                continue
            r = fn()
            if not r.get("ok"):
                print(f"[{key}] 失败: {r.get('error', '')}")
                continue
            print(f"[{key}] HTML: {r.get('html')}")
            for k, v in r.items():
                if k in ("tool", "ok", "html"):
                    continue
                print(f"    {k}: {v}")
    finally:
        if temp is not None and temp.is_file():
            try:
                temp.unlink()
            except OSError:
                pass

    print(
        "\n读屏说明: 原生 <details> 折叠块在不同浏览器与 NVDA/JAWS/VoiceOver 下是否进入浏览顺序并不一致；"
        "Docling 的 Meta 折叠已后处理删除。若需验证，请在目标环境下用连续朗读走一遍。"
    )


if __name__ == "__main__":
    main()
