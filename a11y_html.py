"""
TytoTeller: pymupdf4llm (force_text=False) → Markdown → HTML with the shared a11y shell
(skip link, sticky “back to TOC”, heading-based TOC, markdown tables).
"""

from __future__ import annotations

import html as html_module
import re
import shutil
import tempfile
from pathlib import Path

_FIGURE_TRIPLE_RE = re.compile(
    r"wave\s+modelling\s+hurricane\s+tracking\s+weather\s+forecasting(?:\s+[\d.]+\s*°?)?",
    re.IGNORECASE,
)
_DOC_TITLE_RE = re.compile(r"^#+\s+(.+)$", re.MULTILINE)
_PAGE_END_RE = re.compile(r"\r?\n--- end of page=(\d+) ---\r?\n")
# Journal layout noise promoted to “headings” by font-size heuristics
_NOISE_HEADING_TITLE_RE = re.compile(
    r"^(?i)article$|^\(\s*\)$|^\(\s*\d+\s*\)$",
)


def figure_label_line_leaked(text: str) -> bool:
    return bool(_FIGURE_TRIPLE_RE.search(text or ""))


def _ascii_work_copy(pdf: Path) -> tuple[Path, Path | None]:
    """Copy to a pure-ASCII temp path when needed (Windows + non-ASCII paths)."""
    p = pdf.resolve()
    if str(p).isascii():
        return p, None
    dst = Path(tempfile.gettempdir()) / "_tytoteller_a11y_input.pdf"
    shutil.copy2(p, dst)
    return dst, dst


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


def _is_noise_heading_title(title: str) -> bool:
    t = _strip_heading_markdown((title or "").strip())
    if not t:
        return True
    return bool(_NOISE_HEADING_TITLE_RE.match(t))


def _filter_md_toc_headings(headings: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return [(lvl, t) for lvl, t in headings if not _is_noise_heading_title(t)]


def _inject_page_anchors(md: str) -> str:
    """Insert targets for PDF outline links (pairs with page_separators in to_markdown)."""
    md = md.lstrip("\ufeff")
    if "--- end of page=" not in md:
        return md

    def repl(m: re.Match[str]) -> str:
        k = int(m.group(1))
        return f'\n<a id="tyto-p-{k + 2}"></a>\n'

    out = "<a id=\"tyto-p-1\"></a>\n" + _PAGE_END_RE.sub(repl, md)
    return out


def _outline_toc_for_pdf(pdf: Path) -> tuple[list[tuple[int, str]], list[str]] | None:
    """Use embedded PDF outline (bookmarks) when present — real chapter titles."""
    try:
        import fitz  # PyMuPDF
    except Exception:
        return None
    doc = None
    raw: list | None = None
    try:
        doc = fitz.open(str(pdf))
        raw = doc.get_toc(simple=True)
    except Exception:
        return None
    finally:
        if doc is not None:
            try:
                doc.close()
            except OSError:
                pass

    if not raw:
        return None
    headings: list[tuple[int, str]] = []
    ids: list[str] = []
    for lvl, title, page in raw:
        t = (title or "").replace("\r", " ").strip()
        if not t:
            continue
        try:
            lv = int(lvl)
        except (TypeError, ValueError):
            continue
        try:
            pg = int(page)
        except (TypeError, ValueError):
            continue
        headings.append((lv, t))
        ids.append(f"tyto-p-{pg}")
    return (headings, ids) if headings else None


def _inject_heading_ids(html_fragment: str, headings: list[tuple[int, str]]) -> str:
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


_CAPTION_HINT = re.compile(
    r"(Fig\.|Figure|Extended Data Fig\.|Supplementary Fig\.|Table\s*\d)",
    re.I,
)


def _find_enclosing_p_span(html: str, needle: str, start: int = 0) -> tuple[int, int] | None:
    pos = html.find(needle, start)
    if pos < 0:
        return None
    p0 = html.rfind("<p", 0, pos)
    if p0 < 0:
        return None
    pgt = html.find(">", p0)
    if pgt < 0 or pgt > pos:
        return None
    pend = html.find("</p>", pos)
    if pend < 0:
        return None
    return (p0, pend + 4)


def _find_mailto_p_span(html: str) -> tuple[int, int] | None:
    sp = _find_enclosing_p_span(html, "mailto:")
    if sp:
        return sp
    return _find_enclosing_p_span(html, "e-mail:")


def _p_plain_text(block: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", block)).strip()


def _p_starts_like_numbered_affiliation(block: str) -> bool:
    plain = _p_plain_text(block)
    return bool(re.match(r"^\d+\s*[A-Za-z]", plain))


def _find_author_names_p_before(html: str, before_i: int) -> tuple[int, int] | None:
    """Last <p> before before_i with many author <strong> lines (not numbered affiliations)."""
    last: tuple[int, int] | None = None
    for m in re.finditer(r"<p[^>]*>[\s\S]*?</p>", html):
        if m.start() >= before_i:
            break
        block = m.group(0)
        if block.count("<strong>") < 4:
            continue
        plain = _p_plain_text(block)
        if re.match(r"^\d", plain) and re.search(
            r"University|Institute|contributed equally|Research,|Corporation",
            block,
            re.I,
        ):
            continue
        last = (m.start(), m.end())
    return last


def _find_fallback_author_p_span(html: str) -> tuple[int, int] | None:
    for needle in ("\u2709", "&#9993;", "&#x2709;"):
        sp = _find_enclosing_p_span(html, needle)
        if sp and _p_plain_text(html[sp[0] : sp[1]]).count(" ") > 8:
            return sp
    return None


def _strip_leading_article_h4(html: str) -> str:
    return re.sub(
        r"<h4[^>]*>\s*Article\s*</h4>\s*(?=<h1)",
        "",
        html,
        count=1,
        flags=re.I,
    )


def _move_author_block_after_h1(html: str) -> str:
    mailto_sp = _find_mailto_p_span(html)
    chunks: list[str] = []
    to_remove: list[tuple[int, int]] = []

    if mailto_sp:
        mail_block = html[mailto_sp[0] : mailto_sp[1]]
        if _p_starts_like_numbered_affiliation(mail_block):
            auth_sp = _find_author_names_p_before(html, mailto_sp[0])
            if auth_sp and auth_sp != mailto_sp:
                chunks = [html[auth_sp[0] : auth_sp[1]], mail_block]
                to_remove = [auth_sp, mailto_sp]
            else:
                chunks = [mail_block]
                to_remove = [mailto_sp]
        else:
            chunks = [mail_block]
            to_remove = [mailto_sp]
    else:
        fb = _find_fallback_author_p_span(html)
        if not fb:
            return html
        chunks = [html[fb[0] : fb[1]]]
        to_remove = [fb]

    for s, e in sorted(to_remove, key=lambda t: t[0], reverse=True):
        html = html[:s] + html[e:]

    m = re.search(r"</h1>", html, flags=re.I)
    if not m:
        return html
    labeled = _label_byline_chunks(chunks)
    block = (
        '<div class="doc-byline" role="group" aria-label="Authors">'
        + labeled
        + "</div>"
    )
    return html[: m.end()] + block + html[m.end() :]


def _label_byline_chunks(chunks: list[str]) -> str:
    """Screen-reader English cues: authors: before name list, affiliations: before institutions."""
    if not chunks:
        return ""
    if len(chunks) == 1:
        b = chunks[0]
        if _p_starts_like_numbered_affiliation(b):
            return '<span class="sr-only">affiliations: </span>' + b
        return '<span class="sr-only">authors: </span>' + b
    return (
        '<span class="sr-only">authors: </span>'
        + chunks[0]
        + '<span class="sr-only">affiliations: </span>'
        + chunks[1]
    )


def _merge_image_captions_into_alt(html: str) -> str:
    """Put figure/table caption text in img alt; drop separate caption paragraph."""
    no_cap = "This is an image."
    p_img = re.compile(r"<p[^>]*>\s*<img\s+([^>]+)>\s*</p>", re.I)
    parts: list[str] = []
    i = 0
    while True:
        m = p_img.search(html, i)
        if not m:
            parts.append(html[i:])
            break
        parts.append(html[i : m.start()])
        attrs = m.group(1)
        tail = html[m.end() :]
        pm = re.match(r"\s*(<p[^>]*>[\s\S]*?</p>)", tail)
        caption_plain: str | None = None
        consume_upto = m.end()
        if pm:
            pblock = pm.group(1)
            inner = re.sub(r"<[^>]+>", " ", pblock)
            inner = re.sub(r"\s+", " ", inner).strip()
            if _CAPTION_HINT.search(inner[:160]):
                caption_plain = inner
                consume_upto = m.end() + pm.end()

        alt_text = caption_plain if caption_plain else no_cap
        alt_esc = html_module.escape(alt_text).replace('"', "&quot;")
        attrs2 = re.sub(r"\balt\s*=\s*\"[^\"]*\"", "", attrs, flags=re.I)
        attrs2 = re.sub(r"\balt\s*=\s*'[^']*'", "", attrs2, flags=re.I)
        attrs2 = re.sub(r"\balt\s*=\s*[^\s>]+", "", attrs2, flags=re.I)
        attrs2 = re.sub(r"\s+", " ", attrs2).strip()
        img_open = f"<img {attrs2} alt=\"{alt_esc}\">" if attrs2 else f"<img alt=\"{alt_esc}\">"
        parts.append(f"<p>{img_open}</p>")
        i = consume_upto
    return "".join(parts)


def _add_heading_screen_reader_prefixes(html: str) -> str:
    first_h1 = True

    def open_repl(m: re.Match[str]) -> str:
        nonlocal first_h1
        tag = m.group(1).lower()
        open_tag = m.group(0)
        lvl = int(tag[1])
        if lvl == 1 and first_h1:
            first_h1 = False
            label = "title: "
        elif lvl == 2:
            label = "section title: "
        else:
            label = "subsection title: "
        esc = html_module.escape(label)
        return f'{open_tag}<span class="sr-only">{esc}</span>'

    return re.sub(r"<(h[1-6])([^>]*)>", open_repl, html, flags=re.I)


def _inject_abstract_screen_reader_label(html: str) -> str:
    return re.sub(
        r'(<p[^>]*>\s*)<strong>\s*Abstract\s*</strong>',
        r'\1<span class="sr-only">abstract: </span><strong>Abstract</strong>',
        html,
        count=1,
        flags=re.I,
    )


def _inject_abstract_fallback_after_front_matter(html: str) -> str:
    """If there is no explicit Abstract heading, mark the first long body paragraph."""
    if re.search(r'<span class="sr-only">abstract:\s*</span>', html, flags=re.I):
        return html
    dm = re.search(r'<div class="doc-byline"[^>]*>[\s\S]*?</div>', html, flags=re.I)
    pos = dm.end() if dm else 0
    pat = re.compile(r"<p([^>]*)>([\s\S]*?)</p>", re.I)
    meta_re = re.compile(
        r"(?i)^(https?://|doi\.org|received:|accepted:|published|open access|check for updates)",
    )
    for pm in pat.finditer(html, pos):
        body = pm.group(2)
        if re.match(r'\s*<span class="sr-only">abstract:', body, flags=re.I):
            return html
        plain = _p_plain_text(pm.group(0))
        if len(plain) < 80:
            continue
        if meta_re.match(plain.strip()):
            continue
        ins = pm.start(2)
        return html[:ins] + '<span class="sr-only">abstract: </span>' + html[ins:]
    return html


def _inject_abstract_labels(html: str) -> str:
    h = _inject_abstract_screen_reader_label(html)
    return _inject_abstract_fallback_after_front_matter(h)


def _page_title_from_h1(html: str, fallback: str) -> str:
    m = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", html, flags=re.I)
    if not m:
        return fallback
    frag = re.sub(r'<span class="sr-only">[\s\S]*?</span>', "", m.group(1), flags=re.I)
    t = re.sub(r"<[^>]+>", " ", frag)
    t = re.sub(r"\s+", " ", t).strip()[:120]
    if not t or t.lower() == "article":
        return fallback
    return t


def _a11y_document_postprocess(html_fragment: str) -> str:
    """Journal-style a11y: byline order, image alts, English SR cues for headings/abstract."""
    h = _strip_leading_article_h4(html_fragment)
    h = _move_author_block_after_h1(h)
    h = _merge_image_captions_into_alt(h)
    h = _add_heading_screen_reader_prefixes(h)
    h = _inject_abstract_labels(h)
    return h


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
.sr-only {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
}
.doc-byline { margin: 0.75rem 0 1.25rem; }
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


def pdf_to_a11y_html(pdf: Path, output_html: Path) -> Path:
    import pymupdf4llm  # type: ignore

    print("TytoTeller: 正在读取并转换 PDF（大文件可能需等待数十秒）…", flush=True)
    pdf_work, temp = _ascii_work_copy(pdf)
    outline_toc = _outline_toc_for_pdf(pdf_work)
    md_kw: dict = {
        "force_text": False,
        "embed_images": True,
        "header": False,
        "footer": False,
    }
    if outline_toc is not None:
        md_kw["page_separators"] = True
    try:
        try:
            md = pymupdf4llm.to_markdown(str(pdf_work), **md_kw)
        except TypeError:
            md = pymupdf4llm.to_markdown(
                str(pdf_work),
                force_text=False,
                embed_images=True,
            )
            outline_toc = None
    finally:
        if temp is not None and temp.is_file():
            try:
                temp.unlink()
            except OSError:
                pass

    print("TytoTeller: 正在生成 HTML…", flush=True)
    if outline_toc is not None and "--- end of page=" in md:
        md = _inject_page_anchors(md)
        toc_headings, toc_anchor_ids = outline_toc
    else:
        outline_toc = None

    m = _DOC_TITLE_RE.search(md)
    title = (m.group(1).strip() if m else pdf.stem)[:120]
    hlines = _md_heading_lines(md)
    inner = _md_to_html_fragment(md)
    inner = _inject_heading_ids(inner, hlines)
    inner = _a11y_document_postprocess(inner)
    title = _page_title_from_h1(inner, title)
    doc_title = title if title.lower().startswith("title:") else f"title: {title}"
    if outline_toc is not None:
        toc = _toc_html_from_headings(toc_headings, toc_anchor_ids)
    else:
        toc_h = _filter_md_toc_headings(hlines)
        toc = _toc_html_from_headings(toc_h, _heading_anchor_ids(toc_h))
    full = _wrap_a11y_shell(title=doc_title, body_inner_html=inner, toc_html=toc)
    output_html.parent.mkdir(parents=True, exist_ok=True)
    output_html.write_text(full, encoding="utf-8")
    return output_html
