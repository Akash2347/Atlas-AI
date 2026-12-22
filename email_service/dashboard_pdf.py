"""Professional vector PDF generator for Atlas dashboards.

Pure-Python PDF 1.4 builder with FlateDecode streams, multi-page pagination,
navy-and-cream executive styling, KPI summary cards, vector charts (bar, line,
donut/breakdown), and formatted data tables. Respects active display currency
and applied filters without requiring external binary dependencies.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Any
import zlib


# Page geometry (A4 Portrait in PDF points: 595.28 x 841.89)
_PAGE_W = 595.28
_PAGE_H = 841.89
_MARGIN_X = 36.0
_MARGIN_TOP = 36.0
_MARGIN_BOTTOM = 42.0
_CONTENT_W = _PAGE_W - 2 * _MARGIN_X

# Navy-and-cream Atlas design palette (RGB 0..1)
_NAVY = (20 / 255, 33 / 255, 61 / 255)          # #14213D
_NAVY_MUTED = (62 / 255, 74 / 255, 99 / 255)    # #3E4A63
_CREAM = (252 / 255, 249 / 255, 244 / 255)      # #FCF9F4
_CREAM_ALT = (246 / 255, 242 / 255, 234 / 255)  # #F6F2EA
_WHITE = (1.0, 1.0, 1.0)
_GOLD = (123 / 255, 89 / 255, 2 / 255)          # #7B5902
_GOLD_LIGHT = (247 / 255, 230 / 255, 196 / 255) # #F7E6C4
_BORDER = (212 / 255, 204 / 255, 188 / 255)     # #D4CCBC
_TEXT_MUTED = (104 / 255, 114 / 255, 134 / 255) # #687286
_GRID = (232 / 255, 227 / 255, 217 / 255)

_CHART_PALETTE = [
    (20 / 255, 33 / 255, 61 / 255),    # Navy
    (123 / 255, 89 / 255, 2 / 255),    # Gold
    (66 / 255, 191 / 255, 163 / 255),  # Teal
    (84 / 255, 142 / 255, 216 / 255),  # Blue
    (184 / 255, 121 / 255, 75 / 255),  # Bronze
    (120 / 255, 135 / 255, 154 / 255), # Slate
]

_CURRENCY_PREFIX = {
    "INR": "INR ",
    "USD": "$",
    "EUR": "EUR ",
    "GBP": "GBP ",
    "JPY": "JPY ",
    "AED": "AED ",
    "CAD": "CAD ",
    "AUD": "AUD ",
}


def _pdf_safe_text(value: Any) -> str:
    """Sanitize text for PDF Type1 WinAnsi encoding (no garbled glyphs)."""
    text = str("" if value is None else value)
    replacements = {
        "\u20b9": "INR ",
        "\u20ac": "EUR ",
        "\u00a3": "GBP ",
        "\u00a5": "JPY ",
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u00b7": " | ",
        "\u2022": "-",
        "\u2192": "->",
        "\u00a0": " ",
    }
    for src, dst in replacements.items():
        text = text.replace(src, dst)
    text = re.sub(r"[\r\n\t]+", " ", text)
    # Encode strictly to latin-1 / WinAnsi printable subset
    cleaned = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in text)
    return re.sub(r"\s+", " ", cleaned).strip()


def _escape_pdf_str(text: str) -> str:
    safe = _pdf_safe_text(text)
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _approx_width(text: str, font_size: float, bold: bool = False) -> float:
    factor = 0.56 if bold else 0.52
    return len(_pdf_safe_text(text)) * font_size * factor


def _truncate_text(text: str, max_w: float, font_size: float, bold: bool = False) -> str:
    safe = _pdf_safe_text(text)
    if _approx_width(safe, font_size, bold) <= max_w:
        return safe
    max_chars = max(3, int(max_w / (font_size * (0.56 if bold else 0.52))) - 2)
    return safe[:max_chars].rstrip() + ".."


def _wrap_text(text: str, max_w: float, font_size: float, bold: bool = False, max_lines: int = 4) -> list[str]:
    words = _pdf_safe_text(text).split(" ")
    if not words:
        return []
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip() if current else word
        if _approx_width(candidate, font_size, bold) <= max_w or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) >= max_lines - 1:
                break
    if current and len(lines) < max_lines:
        remaining_idx = sum(len(ln.split(" ")) for ln in lines)
        tail = " ".join(words[remaining_idx:]) if remaining_idx < len(words) else current
        lines.append(_truncate_text(tail, max_w, font_size, bold))
    return lines


def _human_label(name: str) -> str:
    cleaned = re.sub(r"[_\-]+", " ", str(name or "")).strip()
    return cleaned.title() if cleaned.islower() else cleaned


def _to_number(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return None if (math.isnan(val) or math.isinf(val)) else float(val)
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        if not s:
            return None
        try:
            num = float(s)
            return None if (math.isnan(num) or math.isinf(num)) else num
        except ValueError:
            return None
    return None


def _format_metric(val: Any, *, semantic_type: str | None = None, currency: str | None = None) -> str:
    num = _to_number(val)
    if num is None:
        return "-" if val is None or val == "" else _pdf_safe_text(val)
    st = (semantic_type or "").lower()
    if st == "percentage":
        return f"{num:,.2f}%"
    if st == "identifier":
        return str(int(num)) if num.is_integer() else f"{num:g}"
    prefix = ""
    if st == "currency" or currency:
        code = (currency or "INR").upper()
        prefix = _CURRENCY_PREFIX.get(code, f"{code} ")
        abs_n = abs(num)
        sign = "-" if num < 0 else ""
        if code == "INR":
            if abs_n >= 1e7:
                return f"{sign}{prefix}{abs_n / 1e7:,.2f} Cr"
            if abs_n >= 1e5:
                return f"{sign}{prefix}{abs_n / 1e5:,.2f} L"
            return f"{sign}{prefix}{abs_n:,.2f}"
        if abs_n >= 1e9:
            return f"{sign}{prefix}{abs_n / 1e9:,.2f}B"
        if abs_n >= 1e6:
            return f"{sign}{prefix}{abs_n / 1e6:,.2f}M"
        if abs_n >= 1e3:
            return f"{sign}{prefix}{abs_n / 1e3:,.2f}K"
        return f"{sign}{prefix}{abs_n:,.2f}"
    if abs(num) >= 1e9:
        return f"{num / 1e9:,.2f}B"
    if abs(num) >= 1e6:
        return f"{num / 1e6:,.2f}M"
    if num.is_integer():
        return f"{int(num):,}"
    return f"{num:,.2f}"


def _widget_rows(widget: dict) -> list[dict]:
    rows = widget.get("display_rows")
    if isinstance(rows, list) and rows:
        return rows
    raw = widget.get("rows")
    return raw if isinstance(raw, list) else []


def _widget_columns(widget: dict, rows: list[dict]) -> list[str]:
    cols = widget.get("columns")
    if isinstance(cols, list) and cols:
        return [str(c) for c in cols]
    if rows and isinstance(rows[0], dict):
        return [str(k) for k in rows[0].keys()]
    return []


def _column_semantic(widget: dict, col: str, display_currency: str | None) -> tuple[str | None, str | None]:
    sem_map = widget.get("column_semantics") or {}
    sem = sem_map.get(col) if isinstance(sem_map, dict) else None
    if isinstance(sem, dict):
        st = sem.get("type")
        curr = sem.get("currency") or (display_currency if st == "currency" else None)
        return (str(st) if st else None, str(curr) if curr else None)
    low = col.lower()
    if any(tok in low for tok in ("pct", "percent", "rate", "ratio", "margin", "share")):
        return ("percentage", None)
    if any(tok in low for tok in ("amount", "value", "revenue", "sales", "price", "cost", "profit", "collection", "receipt", "payment", "budget")):
        return ("currency", display_currency or "INR")
    return (None, None)


class _PDFCanvas:
    """Minimal multi-page vector PDF 1.4 canvas with top-down Y coordinates."""

    def __init__(self) -> None:
        self.pages: list[list[str]] = []
        self.y: float = _MARGIN_TOP
        self._new_page()

    def _new_page(self) -> None:
        self.pages.append([])
        self.y = _MARGIN_TOP

    @property
    def ops(self) -> list[str]:
        return self.pages[-1]

    @staticmethod
    def _py(y_top: float) -> float:
        return _PAGE_H - y_top

    def ensure_space(self, needed_h: float) -> None:
        if self.y + needed_h > _PAGE_H - _MARGIN_BOTTOM:
            self._new_page()

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        fill: tuple[float, float, float] | None = None,
        stroke: tuple[float, float, float] | None = None,
        line_width: float = 0.6,
    ) -> None:
        py = self._py(y + h)
        cmds = ["q"]
        if fill is not None:
            cmds.append(f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg")
        if stroke is not None:
            cmds.append(f"{stroke[0]:.3f} {stroke[1]:.3f} {stroke[2]:.3f} RG {line_width:.2f} w")
        cmds.append(f"{x:.2f} {py:.2f} {w:.2f} {h:.2f} re")
        if fill is not None and stroke is not None:
            cmds.append("B")
        elif fill is not None:
            cmds.append("f")
        elif stroke is not None:
            cmds.append("S")
        cmds.append("Q")
        self.ops.append(" ".join(cmds))

    def line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        color: tuple[float, float, float] = _BORDER,
        line_width: float = 0.6,
    ) -> None:
        self.ops.append(
            f"q {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG {line_width:.2f} w "
            f"{x1:.2f} {self._py(y1):.2f} m {x2:.2f} {self._py(y2):.2f} l S Q"
        )

    def polyline(
        self,
        points: list[tuple[float, float]],
        *,
        color: tuple[float, float, float] = _NAVY,
        line_width: float = 1.6,
    ) -> None:
        if len(points) < 2:
            return
        parts = [
            f"q {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG {line_width:.2f} w",
            f"{points[0][0]:.2f} {self._py(points[0][1]):.2f} m",
        ]
        for px, py in points[1:]:
            parts.append(f"{px:.2f} {self._py(py):.2f} l")
        parts.append("S Q")
        self.ops.append(" ".join(parts))

    def dot(self, cx: float, cy: float, r: float, color: tuple[float, float, float]) -> None:
        self.rect(cx - r, cy - r, r * 2, r * 2, fill=color)

    def text(
        self,
        x: float,
        y: float,
        value: str,
        *,
        size: float = 9.0,
        bold: bool = False,
        color: tuple[float, float, float] = _NAVY,
        align: str = "left",
        max_w: float | None = None,
    ) -> None:
        rendered = _truncate_text(value, max_w, size, bold) if max_w is not None else _pdf_safe_text(value)
        if not rendered:
            return
        draw_x = x
        if align == "right":
            draw_x = x - _approx_width(rendered, size, bold)
        elif align == "center":
            draw_x = x - _approx_width(rendered, size, bold) / 2.0
        font_ref = "/F2" if bold else "/F1"
        self.ops.append(
            f"q {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg BT {font_ref} {size:.2f} Tf "
            f"1 0 0 1 {draw_x:.2f} {self._py(y):.2f} Tm ({_escape_pdf_str(rendered)}) Tj ET Q"
        )

    def finalize_bytes(self, title: str) -> bytes:
        total_pages = len(self.pages)
        # Add consistent footer on every page
        for idx, page_ops in enumerate(self.pages, start=1):
            fy = _PAGE_H - 22.0
            page_ops.append(
                f"q {_BORDER[0]:.3f} {_BORDER[1]:.3f} {_BORDER[2]:.3f} RG 0.5 w "
                f"{_MARGIN_X:.2f} {_PAGE_H - (fy - 10):.2f} m {_PAGE_W - _MARGIN_X:.2f} {_PAGE_H - (fy - 10):.2f} l S Q"
            )
            left_txt = _escape_pdf_str(f"Atlas Executive Dashboard Report - {title[:60]}")
            right_txt = _escape_pdf_str(f"Page {idx} of {total_pages}")
            page_ops.append(
                f"q {_TEXT_MUTED[0]:.3f} {_TEXT_MUTED[1]:.3f} {_TEXT_MUTED[2]:.3f} rg BT /F1 7.5 Tf "
                f"1 0 0 1 {_MARGIN_X:.2f} {_PAGE_H - fy:.2f} Tm ({left_txt}) Tj ET Q"
            )
            rx = _PAGE_W - _MARGIN_X - _approx_width(f"Page {idx} of {total_pages}", 7.5, False)
            page_ops.append(
                f"q {_TEXT_MUTED[0]:.3f} {_TEXT_MUTED[1]:.3f} {_TEXT_MUTED[2]:.3f} rg BT /F1 7.5 Tf "
                f"1 0 0 1 {rx:.2f} {_PAGE_H - fy:.2f} Tm ({right_txt}) Tj ET Q"
            )

        # Build PDF object graph:
        # 1: Catalog, 2: Pages, 3: Helvetica (/F1), 4: Helvetica-Bold (/F2),
        # 5+: alternating Page and Content Stream objects
        objects: list[bytes] = []

        def add_obj(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")  # 1
        add_obj(b"")  # 2 placeholder for Pages
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")  # 3
        add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")  # 4

        page_ids: list[int] = []
        for page_ops in self.pages:
            stream_raw = "\n".join(page_ops).encode("latin-1", errors="replace")
            compressed = zlib.compress(stream_raw, level=6)
            content_id = add_obj(
                f"<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
                + compressed
                + b"\nendstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_W:.2f} {_PAGE_H:.2f}] "
                    f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
            page_ids.append(page_id)

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for idx, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out.extend(f"{idx} 0 obj\n".encode("ascii"))
            out.extend(body)
            out.extend(b"\nendobj\n")

        xref_pos = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        out.extend(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return bytes(out)


def _format_active_filters(filters: list[dict] | None) -> list[str]:
    parts: list[str] = []
    for f in (filters or []):
        if not isinstance(f, dict):
            continue
        val = f.get("value")
        if val in (None, "", []):
            continue
        label = str(f.get("label") or f.get("column") or "Filter")
        if isinstance(val, dict):
            lo, hi = val.get("from"), val.get("to")
            if lo or hi:
                parts.append(f"{label}: {lo or '...'} to {hi or '...'}")
        elif isinstance(val, list):
            clean = [str(v) for v in val if v not in (None, "")]
            if clean:
                parts.append(f"{label}: {', '.join(clean[:4])}{'...' if len(clean) > 4 else ''}")
        else:
            parts.append(f"{label}: {val}")
    return parts


def _resolve_widget_category(widget: dict) -> str:
    wtype = str(widget.get("widget_type") or "table").lower()
    rows = _widget_rows(widget)
    cols = _widget_columns(widget, rows)
    if wtype == "kpi":
        return "kpi"
    if wtype == "chart":
        if len(rows) == 1 and len(cols) <= 2 and any(_to_number(rows[0].get(c)) is not None for c in cols):
            return "kpi"
        return "chart"
    return "table"


def _draw_kpi_section(pdf: _PDFCanvas, kpis: list[dict], display_currency: str | None) -> None:
    if not kpis:
        return
    pdf.ensure_space(88.0)
    pdf.text(_MARGIN_X, pdf.y + 10, "KEY PERFORMANCE INDICATORS", size=8.5, bold=True, color=_GOLD)
    pdf.y += 18.0

    cols_per_row = min(3, max(1, len(kpis)))
    gap = 10.0
    card_w = (_CONTENT_W - gap * (cols_per_row - 1)) / cols_per_row
    card_h = 62.0

    for row_start in range(0, len(kpis), cols_per_row):
        batch = kpis[row_start : row_start + cols_per_row]
        pdf.ensure_space(card_h + 10.0)
        for idx, widget in enumerate(batch):
            x = _MARGIN_X + idx * (card_w + gap)
            y = pdf.y
            pdf.rect(x, y, card_w, card_h, fill=_CREAM, stroke=_BORDER, line_width=0.7)
            pdf.rect(x, y, 3.5, card_h, fill=_NAVY if idx == 0 else _GOLD)

            title = _human_label(str(widget.get("title") or "KPI"))
            pdf.text(x + 10, y + 16, title, size=8.0, bold=True, color=_NAVY_MUTED, max_w=card_w - 18)

            rows = _widget_rows(widget)
            cols = _widget_columns(widget, rows)
            value_str = "No data"
            sub_str = ""
            if widget.get("status") == "error":
                value_str = "Unavailable"
            elif rows and cols:
                row0 = rows[0] if isinstance(rows[0], dict) else {}
                num_col = next((c for c in cols if _to_number(row0.get(c)) is not None), cols[0])
                st, curr = _column_semantic(widget, num_col, display_currency)
                value_str = _format_metric(row0.get(num_col), semantic_type=st, currency=curr)
                # Include compact comparison/context if a second column exists
                if len(cols) > 1:
                    other = next((c for c in cols if c != num_col), None)
                    if other and row0.get(other) is not None:
                        ost, ocurr = _column_semantic(widget, other, display_currency)
                        sub_str = f"{_human_label(other)}: {_format_metric(row0.get(other), semantic_type=ost, currency=ocurr)}"

            pdf.text(x + 10, y + 38, value_str, size=14.5, bold=True, color=_NAVY, max_w=card_w - 18)
            if sub_str:
                pdf.text(x + 10, y + 53, sub_str, size=7.2, color=_TEXT_MUTED, max_w=card_w - 18)

        pdf.y += card_h + 10.0
    pdf.y += 4.0


def _draw_chart_widget(pdf: _PDFCanvas, widget: dict, display_currency: str | None) -> None:
    rows = _widget_rows(widget)
    cols = _widget_columns(widget, rows)
    viz = widget.get("visualization") if isinstance(widget.get("visualization"), dict) else {}
    chart_type = str(viz.get("chart_type") or "bar").lower()

    # Determine category & value fields
    cat_col = viz.get("x_axis") or viz.get("category_field")
    val_col = viz.get("y_axis") or viz.get("value_field")
    if (not val_col or val_col not in cols) and rows:
        val_col = next((c for c in cols if _to_number(rows[0].get(c)) is not None), cols[-1] if cols else None)
    if (not cat_col or cat_col not in cols) and cols:
        cat_col = next((c for c in cols if c != val_col), cols[0])

    sample = rows[:10]
    card_h = 185.0 if sample else 70.0
    pdf.ensure_space(card_h + 12.0)

    x0 = _MARGIN_X
    y0 = pdf.y
    pdf.rect(x0, y0, _CONTENT_W, card_h, fill=_WHITE, stroke=_BORDER, line_width=0.7)
    pdf.rect(x0, y0, _CONTENT_W, 24.0, fill=_CREAM)
    pdf.line(x0, y0 + 24.0, x0 + _CONTENT_W, y0 + 24.0, color=_BORDER, line_width=0.5)

    title = str(widget.get("title") or "Chart")
    pdf.text(x0 + 10, y0 + 15.5, title, size=9.5, bold=True, color=_NAVY, max_w=_CONTENT_W - 90)
    badge = chart_type.replace("_", " ").upper()
    pdf.text(x0 + _CONTENT_W - 10, y0 + 15.5, badge, size=7.2, bold=True, color=_GOLD, align="right")

    if widget.get("status") == "error" or not sample or not val_col:
        msg = "Chart data unavailable for this widget." if widget.get("status") == "error" else "No data points returned for active filters."
        pdf.text(x0 + 12, y0 + 48, msg, size=8.5, color=_TEXT_MUTED)
        pdf.y += card_h + 10.0
        return

    st, curr = _column_semantic(widget, str(val_col), display_currency)
    points: list[tuple[str, float]] = []
    for r in sample:
        if not isinstance(r, dict):
            continue
        lbl = _pdf_safe_text(r.get(cat_col) if cat_col else "") or "Unknown"
        num = _to_number(r.get(val_col))
        points.append((lbl, num if num is not None else 0.0))

    max_val = max((abs(v) for _, v in points), default=1.0) or 1.0

    if chart_type in {"line", "area"} and len(points) >= 2:
        # Vector Line Chart
        plot_x = x0 + 62.0
        plot_y = y0 + 36.0
        plot_w = _CONTENT_W - 82.0
        plot_h = card_h - 68.0
        for step in range(4):
            gy = plot_y + plot_h * (step / 3.0)
            pdf.line(plot_x, gy, plot_x + plot_w, gy, color=_GRID, line_width=0.5)
            tick_v = max_val * (1.0 - step / 3.0)
            pdf.text(plot_x - 6, gy + 3, _format_metric(tick_v, semantic_type=st, currency=curr), size=6.8, color=_TEXT_MUTED, align="right")
        coords: list[tuple[float, float]] = []
        n = len(points)
        for i, (lbl, val) in enumerate(points):
            px = plot_x + (plot_w * i / max(1, n - 1))
            py = plot_y + plot_h - (max(0.0, val) / max_val) * plot_h
            coords.append((px, py))
            if i == 0 or i == n - 1 or i % max(1, n // 5) == 0:
                pdf.text(px, plot_y + plot_h + 13, _truncate_text(lbl, 64, 6.8), size=6.8, color=_NAVY_MUTED, align="center")
        pdf.polyline(coords, color=_NAVY, line_width=1.8)
        for px, py in coords:
            pdf.dot(px, py, 2.2, _GOLD)
    elif chart_type in {"pie", "donut"}:
        # Stacked proportion bar + ranked color-coded legend breakdown
        total = sum(max(0.0, v) for _, v in points) or 1.0
        bar_x = x0 + 14.0
        bar_y = y0 + 38.0
        bar_w = _CONTENT_W - 28.0
        bar_h = 22.0
        cursor_x = bar_x
        for idx, (_, val) in enumerate(points):
            seg_w = (max(0.0, val) / total) * bar_w
            if seg_w > 0.5:
                pdf.rect(cursor_x, bar_y, seg_w, bar_h, fill=_CHART_PALETTE[idx % len(_CHART_PALETTE)])
                cursor_x += seg_w
        pdf.rect(bar_x, bar_y, bar_w, bar_h, stroke=_BORDER, line_width=0.5)
        # Two-column legend breakdown
        leg_y = bar_y + 38.0
        col_w = (_CONTENT_W - 36.0) / 2.0
        for idx, (lbl, val) in enumerate(points[:8]):
            col_idx = idx % 2
            row_idx = idx // 2
            lx = x0 + 14.0 + col_idx * (col_w + 8.0)
            ly = leg_y + row_idx * 18.0
            pct = (max(0.0, val) / total) * 100.0
            pdf.rect(lx, ly - 6.5, 7.0, 7.0, fill=_CHART_PALETTE[idx % len(_CHART_PALETTE)])
            pdf.text(lx + 11, ly, _truncate_text(lbl, col_w - 95, 7.8), size=7.8, color=_NAVY)
            val_txt = f"{_format_metric(val, semantic_type=st, currency=curr)} ({pct:.1f}%)"
            pdf.text(lx + col_w, ly, val_txt, size=7.5, bold=True, color=_NAVY_MUTED, align="right")
    else:
        # Clean horizontal bar chart (super readable for business categories)
        shown = points[:8]
        label_w = 135.0
        val_w = 82.0
        bar_x = x0 + 12.0 + label_w
        bar_max_w = _CONTENT_W - label_w - val_w - 28.0
        start_y = y0 + 36.0
        row_step = min(17.5, (card_h - 46.0) / max(1, len(shown)))
        bar_h = max(8.0, row_step - 5.5)
        for idx, (lbl, val) in enumerate(shown):
            ry = start_y + idx * row_step
            pdf.text(x0 + 12.0, ry + bar_h - 1.5, _truncate_text(lbl, label_w - 8, 7.8), size=7.8, color=_NAVY)
            pdf.rect(bar_x, ry, bar_max_w, bar_h, fill=_CREAM_ALT)
            fill_w = max(2.0, (max(0.0, val) / max_val) * bar_max_w) if val > 0 else 0.0
            if fill_w > 0:
                pdf.rect(bar_x, ry, fill_w, bar_h, fill=_CHART_PALETTE[0 if idx == 0 else (1 if idx == 1 else 2)])
            pdf.text(
                x0 + _CONTENT_W - 12.0,
                ry + bar_h - 1.5,
                _format_metric(val, semantic_type=st, currency=curr),
                size=7.6,
                bold=(idx == 0),
                color=_NAVY,
                align="right",
            )

    if len(rows) > len(sample):
        pdf.text(
            x0 + _CONTENT_W - 10,
            y0 + card_h - 7,
            f"Showing top {len(sample)} of {len(rows)} categories",
            size=6.8,
            color=_TEXT_MUTED,
            align="right",
        )
    pdf.y += card_h + 10.0


def _draw_table_widget(pdf: _PDFCanvas, widget: dict, display_currency: str | None) -> None:
    rows = _widget_rows(widget)
    cols = _widget_columns(widget, rows)[:7]  # Keep columns crisp & readable on portrait A4
    max_rows = 25
    shown_rows = rows[:max_rows]

    pdf.ensure_space(76.0)
    x0 = _MARGIN_X
    # Section card header
    pdf.rect(x0, pdf.y, _CONTENT_W, 22.0, fill=_NAVY)
    pdf.text(x0 + 10, pdf.y + 14.5, str(widget.get("title") or "Table"), size=9.2, bold=True, color=_WHITE, max_w=_CONTENT_W - 90)
    count_label = f"{len(shown_rows)} of {len(rows)} rows" if len(rows) > len(shown_rows) else f"{len(rows)} rows"
    pdf.text(x0 + _CONTENT_W - 10, pdf.y + 14.5, count_label, size=7.4, color=_GOLD_LIGHT, align="right")
    pdf.y += 22.0

    if not cols or not shown_rows:
        pdf.rect(x0, pdf.y, _CONTENT_W, 28.0, fill=_WHITE, stroke=_BORDER)
        pdf.text(x0 + 10, pdf.y + 17, "No rows available for active filters.", size=8.0, color=_TEXT_MUTED)
        pdf.y += 38.0
        return

    col_w = _CONTENT_W / len(cols)
    col_sems = [_column_semantic(widget, c, display_currency) for c in cols]
    numeric_flags = [
        any(_to_number(r.get(c)) is not None for r in shown_rows[:5] if isinstance(r, dict))
        for c in cols
    ]

    def draw_header_row() -> None:
        pdf.rect(x0, pdf.y, _CONTENT_W, 20.0, fill=_CREAM_ALT, stroke=_BORDER, line_width=0.5)
        for ci, c in enumerate(cols):
            cx = x0 + ci * col_w
            align = "right" if numeric_flags[ci] else "left"
            tx = (cx + col_w - 6) if align == "right" else (cx + 6)
            pdf.text(tx, pdf.y + 13.5, _human_label(c), size=7.6, bold=True, color=_NAVY, align=align, max_w=col_w - 12)
        pdf.y += 20.0

    draw_header_row()
    row_h = 17.5
    for ri, row in enumerate(shown_rows):
        if pdf.y + row_h > _PAGE_H - _MARGIN_BOTTOM:
            pdf._new_page()
            draw_header_row()
        bg = _WHITE if ri % 2 == 0 else _CREAM
        pdf.rect(x0, pdf.y, _CONTENT_W, row_h, fill=bg, stroke=_GRID, line_width=0.4)
        for ci, c in enumerate(cols):
            cx = x0 + ci * col_w
            raw_v = row.get(c) if isinstance(row, dict) else None
            st, curr = col_sems[ci]
            txt = _format_metric(raw_v, semantic_type=st, currency=curr) if numeric_flags[ci] else _pdf_safe_text(raw_v if raw_v is not None else "-")
            align = "right" if numeric_flags[ci] else "left"
            tx = (cx + col_w - 6) if align == "right" else (cx + 6)
            pdf.text(tx, pdf.y + 12.0, txt, size=7.5, color=_NAVY, align=align, max_w=col_w - 12)
        pdf.y += row_h
    pdf.y += 12.0


def build_dashboard_pdf(
    dashboard: dict[str, Any],
    *,
    display_currency: str | None = None,
    active_filters: list[dict[str, Any]] | None = None,
    generated_at: str | None = None,
) -> bytes:
    """Render a complete Atlas dashboard (KPIs, vector charts, tables, filters, currency) to PDF bytes."""
    title = str(dashboard.get("title") or "Atlas Dashboard")
    description = str(dashboard.get("description") or "").strip()
    version = dashboard.get("version") or 1
    currency = (display_currency or dashboard.get("display_currency") or "INR").upper()
    ts_str = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    widgets = [w for w in (dashboard.get("widgets") or []) if isinstance(w, dict)]
    filter_list = active_filters if active_filters is not None else (dashboard.get("filters") or [])
    filter_summary = _format_active_filters(filter_list)

    pdf = _PDFCanvas()

    # Executive Navy Header Banner
    header_h = 74.0 if description else 58.0
    pdf.rect(_MARGIN_X, pdf.y, _CONTENT_W, header_h, fill=_NAVY)
    pdf.rect(_MARGIN_X, pdf.y + header_h - 3.0, _CONTENT_W, 3.0, fill=_GOLD)
    pdf.text(_MARGIN_X + 14, pdf.y + 18, "ATLAS  |  EXECUTIVE DASHBOARD REPORT", size=7.5, bold=True, color=_GOLD_LIGHT)
    pdf.text(_MARGIN_X + 14, pdf.y + 38, title, size=15.5, bold=True, color=_WHITE, max_w=_CONTENT_W - 28)
    if description:
        pdf.text(_MARGIN_X + 14, pdf.y + 56, description, size=8.5, color=_CREAM_ALT, max_w=_CONTENT_W - 28)
    pdf.y += header_h + 8.0

    # Metadata + Active Filters strip
    meta_text = f"Version v{version}  |  Currency: {currency}  |  Widgets: {len(widgets)}  |  Generated: {ts_str}"
    filter_line = (
        "Active Filters: " + " ; ".join(filter_summary)
        if filter_summary
        else "Active Filters: None (full dataset)"
    )
    wrapped_filters = _wrap_text(filter_line, _CONTENT_W - 20, 7.8, max_lines=2)
    strip_h = 22.0 + len(wrapped_filters) * 12.0
    pdf.rect(_MARGIN_X, pdf.y, _CONTENT_W, strip_h, fill=_CREAM, stroke=_BORDER, line_width=0.6)
    pdf.text(_MARGIN_X + 10, pdf.y + 13.5, meta_text, size=7.8, bold=True, color=_NAVY_MUTED, max_w=_CONTENT_W - 20)
    for fi, fline in enumerate(wrapped_filters):
        pdf.text(_MARGIN_X + 10, pdf.y + 26.5 + fi * 11.5, fline, size=7.6, color=_GOLD if filter_summary else _TEXT_MUTED, max_w=_CONTENT_W - 20)
    pdf.y += strip_h + 14.0

    # Organize widgets cleanly into KPIs -> Charts -> Tables
    kpis = [w for w in widgets if _resolve_widget_category(w) == "kpi"]
    charts = [w for w in widgets if _resolve_widget_category(w) == "chart"]
    tables = [w for w in widgets if _resolve_widget_category(w) == "table"]

    _draw_kpi_section(pdf, kpis, currency)

    if charts:
        pdf.ensure_space(40.0)
        pdf.text(_MARGIN_X, pdf.y + 10, "VISUAL ANALYSIS & CHARTS", size=8.5, bold=True, color=_GOLD)
        pdf.y += 18.0
        for chart_w in charts:
            _draw_chart_widget(pdf, chart_w, currency)

    if tables:
        pdf.ensure_space(40.0)
        pdf.text(_MARGIN_X, pdf.y + 10, "DETAILED DATA TABLES", size=8.5, bold=True, color=_GOLD)
        pdf.y += 18.0
        for table_w in tables:
            _draw_table_widget(pdf, table_w, currency)

    if not widgets:
        pdf.rect(_MARGIN_X, pdf.y, _CONTENT_W, 44.0, fill=_CREAM, stroke=_BORDER)
        pdf.text(_MARGIN_X + 12, pdf.y + 26, "This dashboard currently contains no widgets.", size=9.0, color=_TEXT_MUTED)

    return pdf.finalize_bytes(title)
