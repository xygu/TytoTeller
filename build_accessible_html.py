"""
Lightweight PDF → accessible HTML for screen readers.

- Uses PyMuPDF only (free). Optional local Ollama vision (free, user-run) for figure text.
- Emits semantic headings from PDF outline (bookmarks) when present.
- CPU heuristics: merge hyphenated lines, drop raster-overlay text, and (by default)
  quarantine vector text in each figure’s vertical band (caption anchor + image bbox)
  into a collapsible <details> under the matching <figure>, so axis labels do not
  pollute the article body.
- Screen-reader oriented: drops journal running heads/footers (e.g. Nature | Vol …),
  strips text inside detected table regions (keeps standalone “Table N …” captions),
  hides page-number labels and figure-axis <details> from accessibility APIs, and
  uses figcaption + aria-labelledby so images are not double-read.
- Paragraphs follow PDF text-block boundaries; only light merges fix hyphenation and
  obvious mid-sentence line breaks (no English “topic word” splitting).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import html
import json
import re
import sys
import tempfile
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import fitz


def _clean_title(title: str) -> str:
    return title.replace("\r", " ").replace("\n", " ").strip()


def _is_figure_toc_title(title: str) -> bool:
    t = title.strip()
    return bool(
        re.match(r"^(Fig\.|Figure\s|Extended Data Fig\.|Table\s)", t, re.I)
    )


def _page_image_mask_rects(page: fitz.Page) -> list[fitz.Rect]:
    """Raster placements; used to drop text drawn on top of photos/plots."""
    page_area = page.rect.width * page.rect.height
    if page_area <= 0:
        return []
    out: list[fitz.Rect] = []
    for item in page.get_images(full=True):
        xref = item[0]
        try:
            for r in page.get_image_rects(xref):
                ra = r.width * r.height
                if ra / page_area > 0.92:
                    continue
                out.append(r)
        except (RuntimeError, ValueError):
            continue
    return out


def _point_in_rect(pt: tuple[float, float], rect: fitz.Rect, pad: float = 1.0) -> bool:
    x, y = pt
    return (
        rect.x0 - pad <= x <= rect.x1 + pad
        and rect.y0 - pad <= y <= rect.y1 + pad
    )


def _rect_area(r: fitz.Rect) -> float:
    if getattr(r, "is_empty", False):
        return 0.0
    return float(abs(r))


def _rect_intersection_area(a: fitz.Rect, b: fitz.Rect) -> float:
    inter = a & b
    ar = _rect_area(inter)
    return ar if ar > 0 else 0.0


def _raster_cluster_union(page: fitz.Page) -> fitz.Rect | None:
    """
    Union of on-page image placements (excluding near-full-page backgrounds).
    Multi-panel Nature figures often use several small rasters plus vector art;
    the largest single xref bbox can miss most figure ink, so clustering fixes
    horizontal scope for overlap tests.
    """
    page_area = max(page.rect.width * page.rect.height, 1.0)
    rects: list[fitz.Rect] = []
    for item in page.get_images(full=True):
        xref = item[0]
        try:
            for r in page.get_image_rects(xref):
                ra = _rect_area(r)
                if ra / page_area > 0.92 or ra < 90.0:
                    continue
                rects.append(r)
        except (RuntimeError, ValueError):
            continue
    if not rects:
        return None
    u = rects[0]
    for r in rects[1:]:
        u |= r
    return u


def _figure_overlay_envelope(
    raster_cluster: fitz.Rect | None,
    caption_rect: fitz.Rect | None,
    page_w: float,
    page_h: float,
) -> fitz.Rect | None:
    """
    PDF-space hull for overlap tests. Prefer the **raster cluster** only (do not
    union the caption): figure captions are often full-width paragraphs and would
    stretch x0–x1 across both columns, falsely flagging left-column section titles.
    If there is no raster, fall back to a caption-anchored vertical band (vector-only).
    """
    base: fitz.Rect | None = None
    if raster_cluster is not None and _rect_area(raster_cluster) > 0:
        base = fitz.Rect(raster_cluster)
    elif caption_rect is not None and _rect_area(caption_rect) > 0:
        base = fitz.Rect(caption_rect)
    if base is None:
        return None
    dx = min(24.0, page_w * 0.028)
    if raster_cluster is not None and _rect_area(raster_cluster) > 0:
        dy_up = min(95.0, page_h * 0.15)
        dy_dn = min(32.0, page_h * 0.045)
    else:
        dy_up = min(320.0, page_h * 0.42)
        dy_dn = 14.0
    return fitz.Rect(
        base.x0 - dx,
        base.y0 - dy_up,
        base.x1 + dx,
        base.y1 + dy_dn,
    )


def _figure_vector_text_score(
    b: TextBlock,
    layout: FigureLayout,
    page_w: float,
    page_h: float,
    body_font: float,
) -> float:
    """
    Likelihood-style score (weighted linear model on normalized features) that a
    block is part of the figure drawing rather than main text. No phrase blocklists.
    """
    br = b.bbox
    ba = max(_rect_area(br), 1e-6)
    ov = layout.overlay_rect
    img = layout.img_rect
    frac_ov = 0.0
    if ov is not None and _rect_area(ov) > 0:
        frac_ov = _rect_intersection_area(br, ov) / ba
    frac_img = 0.0
    if img is not None and _rect_area(img) > 0:
        frac_img = _rect_intersection_area(br, img) / ba
    cx = (br.x0 + br.x1) / 2.0
    cy = (br.y0 + br.y1) / 2.0
    center_on_raster = bool(
        img is not None
        and _rect_area(img) > 0
        and _point_in_rect((cx, cy), img, pad=2.5)
    )
    f_overlap = min(1.0, 2.25 * max(frac_ov, frac_img * 1.12))
    f_center = 1.0 if center_on_raster else 0.0
    rel_w = br.width / max(page_w, 1.0)
    f_compact = max(0.0, 1.0 - min(1.0, rel_w / 0.92))
    rel_font = b.max_size / max(body_font, 1e-6)
    f_small = max(0.0, min(1.0, (1.06 - rel_font) * 3.0)) if rel_font < 1.06 else 0.0
    f_large = max(0.0, min(1.0, (rel_font - 1.11) * 3.0)) if rel_font > 1.11 else 0.0
    # Left-column section labels sit on the same scan-line as wide figure annotations.
    narrow_left = b.bbox.x1 < page_w * 0.38 and b.bbox.width < page_w * 0.24
    f_left_heading = 1.0 if narrow_left else 0.0
    raw = (
        2.4 * f_overlap
        + 1.5 * f_center
        + 0.5 * f_compact
        + 0.42 * (f_small + 0.55 * f_large)
        - 2.85 * f_left_heading
    )
    return raw


def _is_probably_figure_vector_text(
    b: TextBlock,
    layout: FigureLayout,
    page_w: float,
    page_h: float,
    body_font: float,
    *,
    threshold: float = 1.12,
) -> bool:
    if layout.overlay_rect is None or _rect_area(layout.overlay_rect) <= 0:
        return False
    return (
        _figure_vector_text_score(b, layout, page_w, page_h, body_font) >= threshold
    )


def _paragraphs_from_page(
    page: fitz.Page,
    *,
    mask_image_text: bool = True,
    table_rects: list[fitz.Rect] | None = None,
) -> list[str]:
    """Reading-order text blocks as plain paragraphs."""
    mask_rects = _page_image_mask_rects(page) if mask_image_text else []
    trects = table_rects or []
    blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
    text_blocks: list[tuple[float, float, str]] = []
    for b in blocks:
        if b.get("type") != 0:
            continue
        bbox = b.get("bbox")
        lines: list[str] = []
        for line in b.get("lines", []):
            parts = []
            for span in line.get("spans", []):
                t = span.get("text") or ""
                if t:
                    parts.append(t)
            if parts:
                lines.append("".join(parts))
        text = " ".join(lines).strip()
        if not text:
            continue
        if bbox and trects:
            br = fitz.Rect(bbox)
            tcx = (br.x0 + br.x1) / 2.0
            tcy = (br.y0 + br.y1) / 2.0
            if _center_inside_any_rect(tcx, tcy, trects) and not (
                _is_standalone_table_caption_text(text)
            ):
                continue
        if bbox and mask_rects:
            br = fitz.Rect(bbox)
            cx = (br.x0 + br.x1) / 2.0
            cy = (br.y0 + br.y1) / 2.0
            if any(_point_in_rect((cx, cy), ir) for ir in mask_rects):
                continue
        x0, y0, _, _ = b["bbox"]
        text_blocks.append((y0, x0, text))
    text_blocks.sort(key=lambda x: (x[0], x[1]))
    return [t for _, _, t in text_blocks]


_NOISE_EXACT = frozenset(
    {
        "a",
        "b",
        "c",
        "d",
        "+",
        "±",
        "≈",
        "Article",
        "LoRA",
    }
)


def _is_noise_paragraph(s: str) -> bool:
    t = s.strip()
    if not t:
        return True
    if t in _NOISE_EXACT:
        return True
    if re.fullmatch(r"[a-d]", t, flags=re.I):
        return True
    if len(t) <= 24 and re.fullmatch(r"[\d\s,–\-+%≈°.]+", t):
        return True
    if re.fullmatch(r"(\d+\s+){4,}\d+", t):
        return True
    return False


_CAPTION_START = re.compile(
    r"^(Fig\.|Figure\s|Extended Data Fig\.|Table\s)", re.I
)

_TABLE_CAPTION_START = re.compile(
    r"^(Table\s+\d+|Extended Data Table\s+\d+)", re.I
)


def _is_standalone_table_caption_text(s: str) -> bool:
    t = (s or "").strip()
    if len(t) > 500:
        return False
    return bool(_TABLE_CAPTION_START.match(t))

_HANGING_TAIL = re.compile(
    r"\b(and|or|the|a|an|of|for|in|on|with|to|from|as|at|by|is|are|was|were|that|which|we|our|its|their|this|these|those|both|either|neither|not|no|nor|if|when|where|while|because|although|though|unless|until|since|so|such)\s*$",
    re.I,
)

# Journal running heads / footers (decorative for screen-reader users).
_JOURNAL_PIPE_LINE = re.compile(
    r"\bNature\b.*(\||｜)|(\||｜).*\bNature\b",
    re.I | re.DOTALL,
)


def _is_journal_running_line(s: str) -> bool:
    t = " ".join((s or "").split())
    if len(t) > 180:
        return False
    if not re.search(r"\bNature\b", t, re.I):
        return False
    if _JOURNAL_PIPE_LINE.search(t):
        return True
    if re.search(r"\bVol\b\s*\d+", t, re.I) and "|" in t:
        return True
    if re.match(r"^\d{3,4}\s*(\||｜)\s*Nature\b", t, re.I):
        return True
    if re.search(r"\bNature\b", t, re.I) and re.search(
        r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", t, re.I
    ) and "|" in t and len(t) < 140:
        return True
    return False


def _table_bboxes(page: fitz.Page) -> list[fitz.Rect]:
    """Regions detected as tables: drop inner text from the reading stream (caption usually sits above)."""
    out: list[fitz.Rect] = []
    try:
        finder = page.find_tables()
    except Exception:
        return out
    for tb in getattr(finder, "tables", None) or []:
        try:
            bb = tb.bbox
            r = fitz.Rect(bb)
            pad = 2.0
            out.append(
                fitz.Rect(r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad)
            )
        except Exception:
            continue
    return out


def _center_inside_any_rect(cx: float, cy: float, rects: list[fitz.Rect]) -> bool:
    p = fitz.Point(cx, cy)
    for r in rects:
        try:
            if r.contains(p):
                return True
        except Exception:
            if r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1:
                return True
    return False


def _starts_numbered_reference_line(s: str) -> bool:
    """Avoid gluing numbered bibliography / methods lines to body text."""
    return bool(re.match(r"^\d{1,3}\.\s+[A-Z\u00C0-\u024F]", s))


def _normalize_pdf_whitespace(s: str) -> str:
    s = re.sub(r"(\w)- (\w)", r"\1\2", s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r" *\n *", " ", s)
    return s.strip()


def _dehyphenate_merge(left: str, right: str) -> str:
    a = left.rstrip()
    b = right.lstrip()
    if a.endswith("-") and b and b[0].isalpha():
        return a[:-1].rstrip() + b
    return a + " " + b


def _should_merge_paragraphs(prev: str, nxt: str) -> bool:
    if not prev or not nxt:
        return False
    p = prev.rstrip()
    n = nxt.lstrip()
    if _CAPTION_START.match(n):
        return False
    if n.startswith(("•", "·", "\u2022")):
        return False
    if _starts_numbered_reference_line(n):
        return False
    if re.search(r"[.?!]\s*$", p):
        return False
    if _HANGING_TAIL.search(p):
        return True
    if n and n[0].islower():
        return True
    if p.endswith("-"):
        return True
    return False


def _merge_paragraph_fragments(lines: list[str]) -> list[str]:
    if not lines:
        return []
    out: list[str] = [lines[0]]
    for nxt in lines[1:]:
        prev = out[-1]
        if _should_merge_paragraphs(prev, nxt):
            if prev.rstrip().endswith("-"):
                out[-1] = _dehyphenate_merge(prev, nxt)
            else:
                out[-1] = _normalize_pdf_whitespace(prev + " " + nxt)
        else:
            out.append(nxt)
    return [_normalize_pdf_whitespace(p) for p in out]


def _reflow_page_text(
    raw: list[str],
    *,
    drop_noise: bool = True,
    merge_fragments: bool = True,
) -> list[str]:
    lines = [x for x in raw if not (drop_noise and _is_noise_paragraph(x))]
    if merge_fragments:
        lines = _merge_paragraph_fragments(lines)
    lines = [x for x in lines if not _is_journal_running_line(x)]
    return lines


@dataclass
class TextBlock:
    bbox: fitz.Rect
    text: str
    avg_size: float
    max_size: float


@dataclass
class FigureLayout:
    """One bookmarked figure on a page, paired with an exported raster (if any)."""

    toc_entry: dict
    img_rect: fitz.Rect | None
    img_path: Path | None
    caption_text: str
    caption_rect: fitz.Rect | None
    band_top: float
    band_bottom: float
    # Union of caption + on-page image placement, inflated — for overlap-based
    # detection of vector text drawn as part of the figure (not just raster mask).
    overlay_rect: fitz.Rect | None


def _iter_text_blocks(page: fitz.Page) -> list[TextBlock]:
    blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]
    out: list[TextBlock] = []
    for b in blocks:
        if b.get("type") != 0:
            continue
        lines_txt: list[str] = []
        sizes: list[float] = []
        for line in b.get("lines", []):
            parts: list[str] = []
            for span in line.get("spans", []):
                t = span.get("text") or ""
                if t:
                    parts.append(t)
                sz = float(span.get("size") or 0)
                if sz > 0:
                    sizes.append(sz)
            if parts:
                lines_txt.append("".join(parts))
        text = " ".join(lines_txt).strip()
        if not text:
            continue
        max_sz = max(sizes) if sizes else 8.0
        avg_sz = sum(sizes) / len(sizes) if sizes else max_sz
        out.append(TextBlock(fitz.Rect(b["bbox"]), text, avg_sz, max_sz))
    out.sort(key=lambda t: (t.bbox.y0, t.bbox.x0))
    return out


def _fig_label_from_toc_title(title: str) -> str | None:
    t = title.strip()
    m = re.match(r"^(Extended Data Fig\.\s*\d+)", t, re.I)
    if m:
        return re.sub(r"\s+", " ", m.group(1))
    m = re.match(r"^(Fig\.\s*\d+[a-z]?)", t, re.I)
    if m:
        return re.sub(r"\s+", " ", m.group(1))
    return None


def _block_starts_with_fig_label(text: str, label: str) -> bool:
    if not label:
        return False
    s = text.strip()
    if s.startswith(label):
        return True
    if s.startswith(label + " |"):
        return True
    if s.startswith(label + "|"):
        return True
    compact = re.sub(r"\s+", "", s[: len(label) + 5])
    lab_c = re.sub(r"\s+", "", label)
    return compact.startswith(lab_c)


def _find_caption_run(
    blocks: list[TextBlock], fig_label: str
) -> tuple[str, fitz.Rect | None, set[int]] | None:
    start = None
    for i, b in enumerate(blocks):
        if _block_starts_with_fig_label(b.text, fig_label):
            start = i
            break
    if start is None:
        return None
    parts = [blocks[start].text]
    indices = {start}
    j = start
    merged = blocks[start].text.strip()
    while j + 1 < len(blocks) and not merged.endswith("."):
        nxt = blocks[j + 1].text.strip()
        if _CAPTION_START.match(nxt) and not _block_starts_with_fig_label(blocks[j + 1].text, fig_label):
            break
        j += 1
        parts.append(blocks[j].text)
        indices.add(j)
        merged = _normalize_pdf_whitespace(" ".join(parts))
    caption_text = _normalize_pdf_whitespace(" ".join(parts))
    r0 = blocks[start].bbox
    for k in range(start + 1, j + 1):
        r0 |= blocks[k].bbox
    return caption_text, r0, indices


def _estimate_body_font_size(blocks: list[TextBlock], page_width: float) -> float:
    sizes: list[float] = []
    for b in blocks:
        w = b.bbox.width
        if w > page_width * 0.46:
            continue
        if len(b.text.strip()) < 90:
            continue
        if _CAPTION_START.match(b.text.strip()):
            continue
        sizes.append(b.max_size)
    if not sizes:
        sizes = [b.max_size for b in blocks if len(b.text.strip()) > 40]
    if not sizes:
        return 10.0
    sizes.sort()
    return sizes[len(sizes) // 2]


def _looks_like_column_body(b: TextBlock, page_w: float, body_font: float) -> bool:
    if b.bbox.width > page_w * 0.44:
        return False
    if len(b.text.strip()) < 48:
        return False
    if b.max_size < body_font * 0.82:
        return False
    cx = (b.bbox.x0 + b.bbox.x1) / 2
    mid = page_w / 2
    if cx < mid:
        return b.bbox.x1 < page_w * 0.49
    return b.bbox.x0 > page_w * 0.51


def _sort_figure_entries_by_caption_y(
    page: fitz.Page, figure_entries: list[dict]
) -> list[dict]:
    blocks = _iter_text_blocks(page)
    scored: list[tuple[float, dict]] = []
    for fe in figure_entries:
        lab = _fig_label_from_toc_title(fe["title"])
        run = _find_caption_run(blocks, lab) if lab else None
        yk = run[1].y0 if run and run[1] is not None else 1e9
        scored.append((yk, fe))
    scored.sort(key=lambda x: x[0])
    return [fe for _, fe in scored]


def _build_figure_layouts(
    page: fitz.Page,
    sorted_figure_entries: list[dict],
    img_exports: list[tuple[Path, fitz.Rect]],
) -> list[FigureLayout]:
    pw = page.rect.width
    ph = page.rect.height
    raster_cluster = _raster_cluster_union(page)
    blocks = _iter_text_blocks(page)
    layouts: list[FigureLayout] = []
    for idx, (path, irect) in enumerate(img_exports):
        fe = sorted_figure_entries[idx] if idx < len(sorted_figure_entries) else None
        cap_text = fe["title"] if fe else ""
        cap_rect: fitz.Rect | None = None
        lab = _fig_label_from_toc_title(fe["title"]) if fe else None
        if lab:
            run = _find_caption_run(blocks, lab)
            if run:
                cap_text, cap_rect, _ = run
        if fe is None:
            top = irect.y0 - 12
            bot = irect.y1 + 220
            toc_e: dict = {
                "i": -(idx + 1),
                "title": "",
                "level": 1,
                "page": 0,
                "is_figure": True,
            }
        elif irect is not None and cap_rect is not None:
            top = min(irect.y0, cap_rect.y0) - 12
            bot = max(irect.y1, cap_rect.y1) + 12
            toc_e = fe
        elif irect is not None:
            top = irect.y0 - 12
            bot = irect.y1 + 220
            toc_e = fe
        elif cap_rect is not None:
            top = cap_rect.y0 - 280
            bot = cap_rect.y1 + 12
            toc_e = fe
        else:
            continue
        cluster_for_overlay = (
            raster_cluster
            if raster_cluster is not None and _rect_area(raster_cluster) > 0
            else None
        )
        overlay = _figure_overlay_envelope(cluster_for_overlay, cap_rect, pw, ph)
        if overlay is not None and _rect_area(overlay) > 0:
            top = min(top, overlay.y0 - 4.0)
            bot = max(bot, overlay.y1 + 4.0)
        layouts.append(
            FigureLayout(
                toc_entry=toc_e,
                img_rect=irect,
                img_path=path,
                caption_text=cap_text,
                caption_rect=cap_rect,
                band_top=top,
                band_bottom=bot,
                overlay_rect=overlay,
            )
        )
    return layouts


def _pick_figure_for_point(
    cy: float, layouts: list[FigureLayout]
) -> int | None:
    hits = [
        i
        for i, L in enumerate(layouts)
        if L.band_top <= cy <= L.band_bottom
    ]
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    best = hits[0]
    best_d = 1e9
    for i in hits:
        L = layouts[i]
        if L.img_rect is not None:
            mid = (L.img_rect.y0 + L.img_rect.y1) / 2
        elif L.caption_rect is not None:
            mid = (L.caption_rect.y0 + L.caption_rect.y1) / 2
        else:
            mid = (L.band_top + L.band_bottom) / 2
        d = abs(cy - mid)
        if d < best_d:
            best_d = d
            best = i
    return best


def _split_page_blocks_for_figures(
    page: fitz.Page,
    layouts: list[FigureLayout],
    figure_entries: list[dict],
    *,
    mask_image_text: bool,
    table_rects: list[fitz.Rect] | None = None,
) -> tuple[list[str], dict[int, list[str]]]:
    """
    Returns (body paragraph texts, exported_image_index -> debris lines).
    """
    blocks = _iter_text_blocks(page)
    if not layouts:
        paras = [b.text for b in blocks]
        if mask_image_text:
            mask_rects = _page_image_mask_rects(page)
            paras = _filter_blocks_by_image_mask_text_only(blocks, mask_rects)
        return paras, {}

    pw = page.rect.width
    ph = page.rect.height
    body_font = _estimate_body_font_size(blocks, pw)
    mask_rects = _page_image_mask_rects(page) if mask_image_text else []
    caption_block_ids: set[int] = set()
    for fe in figure_entries:
        lab = _fig_label_from_toc_title(fe["title"])
        if not lab:
            continue
        run = _find_caption_run(blocks, lab)
        if run:
            caption_block_ids |= run[2]

    debris_by_fig: dict[int, list[str]] = {}
    body_chunks: list[str] = []
    trects = table_rects or []

    for i, b in enumerate(blocks):
        tcx = (b.bbox.x0 + b.bbox.x1) / 2
        tcy = (b.bbox.y0 + b.bbox.y1) / 2
        if trects and _center_inside_any_rect(tcx, tcy, trects):
            if _is_standalone_table_caption_text(b.text):
                body_chunks.append(b.text)
            continue
        cy = (b.bbox.y0 + b.bbox.y1) / 2
        if i in caption_block_ids:
            continue
        fi = _pick_figure_for_point(cy, layouts)
        if fi is not None and layouts[fi].band_top <= cy <= layouts[fi].band_bottom:
            L = layouts[fi]
            if _is_probably_figure_vector_text(b, L, pw, ph, body_font):
                debris_by_fig.setdefault(fi, []).append(b.text)
                continue
            if _looks_like_column_body(b, pw, body_font):
                body_chunks.append(b.text)
                continue
            debris_by_fig.setdefault(fi, []).append(b.text)
            continue
        if mask_rects:
            cx = (b.bbox.x0 + b.bbox.x1) / 2
            if any(_point_in_rect((cx, cy), ir) for ir in mask_rects):
                continue
        body_chunks.append(b.text)

    return body_chunks, debris_by_fig


def _filter_blocks_by_image_mask_text_only(
    blocks: list[TextBlock], mask_rects: list[fitz.Rect]
) -> list[str]:
    out: list[str] = []
    for b in blocks:
        cx = (b.bbox.x0 + b.bbox.x1) / 2
        cy = (b.bbox.y0 + b.bbox.y1) / 2
        if mask_rects and any(_point_in_rect((cx, cy), ir) for ir in mask_rects):
            continue
        out.append(b.text)
    return out


def _extract_page_images(
    doc: fitz.Document,
    page: fitz.Page,
    page_index: int,
    out_dir: Path,
    *,
    min_area: int,
    max_count: int,
    figure_count: int = 0,
    min_page_fraction: float = 0.0,
) -> list[tuple[Path, fitz.Rect]]:
    """
    Save embedded raster images.
    When figure_count > 0 (bookmarked figures on this page), keep only that many
    images, chosen by largest on-page placement area — drops tiny figure icons.
    Otherwise keep up to max_count in reading order (largest tie-breaker).
    """
    seen_xref: set[int] = set()
    candidates: list[tuple[int, int, bytes, str, fitz.Rect]] = []
    page_area = max(page.rect.width * page.rect.height, 1.0)
    for info in page.get_images(full=True):
        xref = info[0]
        if xref in seen_xref:
            continue
        seen_xref.add(xref)
        try:
            data = doc.extract_image(xref)
        except Exception:
            continue
        img_bytes = data.get("image")
        if not img_bytes:
            continue
        w = int(data.get("width") or 0)
        h = int(data.get("height") or 0)
        area = w * h
        if area < min_area:
            continue
        ext = (data.get("ext") or "png").lower()
        if ext not in ("png", "jpg", "jpeg", "webp"):
            ext = "png"
        try:
            rects = page.get_image_rects(xref)
            pos = max(rects, key=lambda rr: rr.width * rr.height) if rects else fitz.Rect(0, 0, 0, 0)
        except (RuntimeError, ValueError):
            pos = fitz.Rect(0, 0, 0, 0)
        candidates.append((area, xref, img_bytes, ext, pos))

    if not candidates:
        return []

    def _display_area(c: tuple[int, int, bytes, str, fitz.Rect]) -> float:
        r = c[4]
        return max(0.0, r.width * r.height)

    filtered = list(candidates)
    if min_page_fraction > 0:
        tmp = [
            c
            for c in candidates
            if _display_area(c) / page_area >= min_page_fraction
        ]
        if tmp:
            filtered = tmp

    if figure_count > 0:
        ranked = sorted(filtered, key=lambda c: -_display_area(c))
        limit = min(figure_count, len(ranked))
        chosen = ranked[:limit]
        chosen.sort(key=lambda c: (c[4].y0, c[4].x0))
    else:
        ranked = sorted(filtered, key=lambda c: (c[4].y0, c[4].x0, -c[0]))
        limit = min(max_count, len(ranked))
        chosen = ranked[:limit]

    saved: list[tuple[Path, fitz.Rect]] = []
    for rank, (_a, _xref, img_bytes, ext, pos) in enumerate(chosen):
        name = f"p{page_index + 1}-img{rank + 1}.{ext}"
        path = out_dir / name
        path.write_bytes(img_bytes)
        saved.append((path, pos))
    return saved


def _ollama_describe(
    image_path: Path,
    *,
    base_url: str,
    model: str,
    timeout: int,
    extra_text_context: str = "",
) -> str | None:
    import base64

    b64 = base64.standard_b64encode(image_path.read_bytes()).decode("ascii")
    url = base_url.rstrip("/") + "/api/chat"
    base_prompt = (
        "这是学术论文 PDF 中的一张图或表截图。"
        "请用中文简要说明它展示的内容与目的（2到5句）。"
        "若无法辨认请直说。"
    )
    if extra_text_context.strip():
        base_prompt += (
            "\n\n下列文字是从该图附近 PDF 文本层解析出的碎片（可能含坐标轴、图例、化学式缩写等），"
            "仅供辅助理解，请综合图片与这些碎片作答，不要逐条照念：\n"
            + extra_text_context.strip()[:4000]
        )
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": base_prompt,
                "images": [b64],
            }
        ],
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        msg = body.get("message") or {}
        text = (msg.get("content") or "").strip()
        return text or None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, KeyError):
        return None


def build_html(
    pdf_path: Path,
    out_dir: Path,
    *,
    ollama_url: str | None,
    ollama_model: str | None,
    ollama_timeout: int,
    min_image_area: int,
    max_images_per_page: int,
    min_page_image_fraction: float = 0.008,
    mask_image_text: bool = True,
    reflow_text: bool = True,
    figure_quarantine: bool = True,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    img_dir = out_dir / "images"
    img_dir.mkdir(exist_ok=True)

    doc = fitz.open(pdf_path)
    try:
        raw_toc = doc.get_toc(simple=False) or []
        toc_entries: list[dict] = []
        for i, row in enumerate(raw_toc):
            level, title, page = row[0], row[1], row[2]
            toc_entries.append(
                {
                    "i": i,
                    "level": int(level),
                    "title": _clean_title(title),
                    "page": int(page),
                    "is_figure": _is_figure_toc_title(_clean_title(title)),
                }
            )

        nav_items: list[str] = []
        for e in toc_entries:
            eid = f"toc-{e['i']}"
            label = html.escape(e["title"])
            nav_items.append(f'<li><a href="#{eid}">{label}</a></li>')

        body_parts: list[str] = []
        body_parts.append('<a class="skip" href="#main">跳到正文</a>')
        body_parts.append(
            '<nav class="toc" aria-label="文档大纲（来自 PDF 书签）">'
            f"<h2 class=\"toc-title\">目录</h2><ol>{''.join(nav_items)}</ol></nav>"
        )
        body_parts.append('<main id="main">')

        for pno in range(len(doc)):
            page = doc[pno]
            page_num = pno + 1
            table_rects = _table_bboxes(page)
            sid = f"page-{page_num}"
            body_parts.append(f'<section id="{sid}" aria-label="第 {page_num} 页" class="page">')
            body_parts.append(
                f'<h2 class="page-label" aria-hidden="true">第 {page_num} 页</h2>'
            )

            on_page = [e for e in toc_entries if e["page"] == page_num]
            section_entries = [e for e in on_page if not e["is_figure"]]
            figure_entries = [e for e in on_page if e["is_figure"]]

            for e in section_entries:
                tag = "h2" if e["level"] <= 2 else "h3"
                eid = f"toc-{e['i']}"
                title_esc = html.escape(e["title"])
                body_parts.append(f'<{tag} id="{eid}">{title_esc}</{tag}>')

            img_exports = _extract_page_images(
                doc,
                page,
                pno,
                img_dir,
                min_area=min_image_area,
                max_count=max_images_per_page,
                figure_count=len(figure_entries),
                min_page_fraction=min_page_image_fraction,
            )
            sorted_figs = _sort_figure_entries_by_caption_y(page, figure_entries)
            layouts = _build_figure_layouts(page, sorted_figs, img_exports)
            use_quarantine = (
                figure_quarantine and bool(figure_entries) and bool(layouts)
            )
            if use_quarantine:
                raw_body, debris_by_fig = _split_page_blocks_for_figures(
                    page,
                    layouts,
                    figure_entries,
                    mask_image_text=mask_image_text,
                    table_rects=table_rects,
                )
                paras = (
                    _reflow_page_text(raw_body, drop_noise=True, merge_fragments=True)
                    if reflow_text
                    else raw_body
                )
            else:
                raw_paras = _paragraphs_from_page(
                    page,
                    mask_image_text=mask_image_text,
                    table_rects=table_rects,
                )
                paras = (
                    _reflow_page_text(raw_paras, drop_noise=True, merge_fragments=True)
                    if reflow_text
                    else raw_paras
                )
                debris_by_fig = {}

            for para in paras:
                body_parts.append(f"<p>{html.escape(para)}</p>")

            for idx, (ipath, _irect) in enumerate(img_exports):
                L = layouts[idx] if idx < len(layouts) else None
                cap = None
                if L is not None:
                    cap = L.caption_text.strip() or None
                if cap is None and idx < len(sorted_figs):
                    cap = sorted_figs[idx]["title"]
                fig_id = (
                    f"toc-{sorted_figs[idx]['i']}"
                    if idx < len(sorted_figs)
                    else None
                )
                no_cap_alt = (
                    f"第 {page_num} 页插图 {idx + 1}（暂无书签说明，可启用本地 Ollama 生成描述）"
                )
                rel = html.escape(ipath.name, quote=True)
                scraped_lines = debris_by_fig.get(idx, []) if use_quarantine else []
                scraped_html = ""
                if scraped_lines:
                    chunks = [
                        f"<p>{html.escape(_normalize_pdf_whitespace(s))}</p>"
                        for s in scraped_lines
                        if s.strip()
                    ]
                    scraped_html = (
                        '<details class="figure-scraped" aria-hidden="true">'
                        '<summary>图中解析出的文字（轴标签、图例等，已从正文流中移出）</summary>'
                        f"{''.join(chunks)}"
                        "</details>"
                    )
                desc_html = ""
                if ollama_model and ollama_url:
                    ollama_ctx = ""
                    if scraped_lines:
                        ollama_ctx = "\n".join(
                            _normalize_pdf_whitespace(s) for s in scraped_lines[:80]
                        )
                    gen = _ollama_describe(
                        ipath,
                        base_url=ollama_url,
                        model=ollama_model,
                        timeout=ollama_timeout,
                        extra_text_context=ollama_ctx,
                    )
                    if gen:
                        desc_html = f'<p class="figure-ai">{html.escape(gen)}</p>'
                cap_id = f"fcap-{fig_id}" if fig_id else f"fcap-p{page_num}-i{idx}"
                cap_id_esc = html.escape(cap_id, quote=True)
                if cap:
                    cap_html = (
                        f'<figcaption id="{cap_id_esc}">{html.escape(cap)}</figcaption>'
                    )
                    img_a11y = (
                        f'<img src="images/{rel}" alt="" '
                        f'aria-labelledby="{cap_id_esc}" loading="lazy" />'
                    )
                else:
                    cap_html = ""
                    img_a11y = (
                        f'<img src="images/{rel}" alt="{html.escape(no_cap_alt)}" '
                        'loading="lazy" />'
                    )
                open_tag = f'<figure id="{fig_id}">' if fig_id else "<figure>"
                body_parts.append(
                    f"{open_tag}{img_a11y}{cap_html}{scraped_html}{desc_html}</figure>"
                )

            for e in sorted_figs[len(img_exports) :]:
                eid = f"toc-{e['i']}"
                title_esc = html.escape(e["title"])
                body_parts.append(
                    f'<p class="orphan-caption" id="{eid}"><strong>图表书签：</strong>{title_esc}'
                    "（本页未检测到可导出的嵌入图，可能为矢量图或版式图。）</p>"
                )

            body_parts.append("</section>")

        body_parts.append("</main>")
        title = Path(pdf_path).stem
        doc_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)}</title>
  <style>
    :root {{ font-family: system-ui, Segoe UI, sans-serif; line-height: 1.5; }}
    body {{ margin: 0 auto; max-width: 48rem; padding: 1rem 1.25rem 3rem; }}
    .skip {{
      position: absolute; left: -9999px;
    }}
    .skip:focus {{
      left: 1rem; top: 1rem; z-index: 10;
      padding: 0.5rem 0.75rem; background: #111; color: #fff; text-decoration: none;
    }}
    nav.toc {{ border: 1px solid #ccc; padding: 0.75rem 1rem; margin-bottom: 1.5rem; border-radius: 6px; }}
    nav.toc ol {{ margin: 0.25rem 0 0; padding-left: 1.25rem; }}
    .toc-title {{ margin: 0; font-size: 1.1rem; }}
    .page {{ margin-top: 2rem; padding-top: 1rem; border-top: 1px solid #ddd; }}
    .page-label {{ font-size: 0.95rem; color: #555; }}
    figure {{ margin: 1rem 0; }}
    img {{ max-width: 100%; height: auto; }}
    .figure-ai {{ font-size: 0.95rem; color: #222; }}
    .orphan-caption {{ font-size: 0.95rem; color: #444; }}
    details.figure-scraped {{ margin-top: 0.5rem; font-size: 0.88rem; color: #333; }}
    details.figure-scraped summary {{ cursor: pointer; color: #555; }}
  </style>
</head>
<body>
{"".join(body_parts)}
</body>
</html>
"""
    finally:
        doc.close()

    out_file = out_dir / "index.html"
    out_file.write_text(doc_html, encoding="utf-8")
    return out_file


def main() -> None:
    ap = argparse.ArgumentParser(description="PDF → accessible HTML (bookmarks + images).")
    ap.add_argument(
        "pdf_openwith",
        nargs="?",
        type=Path,
        default=None,
        help="PDF path when launched via Windows Open with / file association (optional)",
    )
    ap.add_argument(
        "--pdf",
        type=Path,
        default=Path(r"C:\aliezaliez\工作\aurora-foundation.pdf"),
        help="Input PDF path (used when no positional pdf_openwith)",
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory (creates index.html and images/). Default: out_html, or a temp folder when opened via positional path",
    )
    ap.add_argument(
        "--ollama-url",
        default="",
        help="If set with --ollama-model, call local Ollama (e.g. http://127.0.0.1:11434)",
    )
    ap.add_argument(
        "--ollama-model",
        default="",
        help="Vision model name in Ollama (e.g. llava, moondream, qwen2-vl)",
    )
    ap.add_argument("--ollama-timeout", type=int, default=120)
    ap.add_argument(
        "--min-image-area",
        type=int,
        default=72_000,
        help="Skip embedded images smaller than width*height (filters icons/decoration)",
    )
    ap.add_argument(
        "--max-images-per-page",
        type=int,
        default=4,
        help="Max raster images per page when there are no bookmarked figures",
    )
    ap.add_argument(
        "--min-page-image-fraction",
        type=float,
        default=0.008,
        help="Min (on-page image bbox area / page area); filters tiny figure icons (0=off)",
    )
    ap.add_argument(
        "--raw-text",
        action="store_true",
        help="Disable CPU text cleanup: no image-bbox masking, noise drop, or paragraph merge",
    )
    ap.add_argument(
        "--no-figure-quarantine",
        action="store_true",
        help="Keep figure-axis/legend text in main body (still use PDF captions in figcaption when found)",
    )
    ap.add_argument(
        "--open-browser",
        action="store_true",
        help="After build, open index.html in the default browser",
    )
    ap.add_argument(
        "--no-browser",
        action="store_true",
        help="When using positional pdf_openwith, do not open the browser",
    )
    args = ap.parse_args()

    launched_by_association = args.pdf_openwith is not None
    if launched_by_association:
        pdf_path = args.pdf_openwith.expanduser().resolve()
        if args.out is None:
            out_dir = Path(tempfile.mkdtemp(prefix="pdf_a11y_"))
        else:
            out_dir = args.out.expanduser().resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
        open_browser = not args.no_browser
    else:
        pdf_path = args.pdf.expanduser().resolve()
        out_dir = args.out if args.out is not None else Path("out_html")
        if not out_dir.is_absolute():
            out_dir = (Path.cwd() / out_dir).resolve()
        open_browser = args.open_browser

    if not pdf_path.is_file():
        print(f"PDF not found: {pdf_path}", file=sys.stderr)
        raise SystemExit(1)

    ollama_url = args.ollama_url.strip() or None
    ollama_model = args.ollama_model.strip() or None
    if ollama_model and not ollama_url:
        ollama_url = "http://127.0.0.1:11434"

    out_file = build_html(
        pdf_path,
        out_dir,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        ollama_timeout=args.ollama_timeout,
        min_image_area=args.min_image_area,
        max_images_per_page=args.max_images_per_page,
        min_page_image_fraction=0.0 if args.raw_text else args.min_page_image_fraction,
        mask_image_text=not args.raw_text,
        reflow_text=not args.raw_text,
        figure_quarantine=not args.raw_text and not args.no_figure_quarantine,
    )
    print(out_file)
    if open_browser:
        webbrowser.open(out_file.resolve().as_uri())


if __name__ == "__main__":
    main()
