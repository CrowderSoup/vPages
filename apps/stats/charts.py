"""The stats pages' charts as SVG, drawn on the server.

The dashboard's CSP has no 'unsafe-inline' for styles, so nothing here uses a
style attribute: sizes are SVG geometry, and the SVGs stretch to their box
(preserveAspectRatio="none", strokes that don't scale). Labels are HTML
around the SVG. app.js adds the tooltip from the data-days attribute.
"""

from __future__ import annotations

import math
from datetime import date

from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString, mark_safe

W = 1000  # viewBox units; the SVG stretches to its box
H = 200


def nice_top(peak: int) -> int:
    """A round number at or above `peak` for the top of the axis, at least 4."""
    if peak <= 4:
        return 4
    step = 10 ** math.floor(math.log10(peak))
    for mult in (1, 2, 2.5, 4, 5, 6, 8, 10):
        top = int(mult * step)
        if top >= peak and top % 2 == 0:  # so the middle gridline is a whole number
            return top
    return int(10 * step)


def ticks(top: int) -> list[int]:
    """Labels for the top, middle and bottom gridlines."""
    return [top, top // 2, 0]


def spark(days: list[dict]) -> SafeString:
    """A 30-day views line with a soft fill under it."""
    n = len(days)
    peak = max((d["views"] for d in days), default=0) or 1
    pts = [(i * W / max(n - 1, 1), H - 12 - d["views"] / peak * (H - 24)) for i, d in enumerate(days)]
    line = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f} {y:.1f}" for i, (x, y) in enumerate(pts))
    return format_html(
        '<svg class="spark" viewBox="0 0 {} {}" preserveAspectRatio="none" aria-hidden="true">'
        '<path class="area" d="{} L{} {} L0 {} Z"/>'
        '<path class="line" d="{}" vector-effect="non-scaling-stroke"/></svg>',
        W, H, line, W, H, H, line,
    )


def daily_chart(days: list[dict], today: date, label: str) -> SafeString:
    """Bars for views and a line for visits, one slot per day; today faded."""
    n = len(days)
    top = nice_top(max((d["views"] for d in days), default=0))
    slot = W / n
    # Thin gaps for 30 or 90 bars; a week's seven bars stay bars, not blocks.
    gap = max(min(slot * 0.25, 8), slot - 56)
    y = lambda v: H - v / top * H  # noqa: E731

    grid = format_html_join(
        "", '<line x1="0" x2="{}" y1="{}" y2="{}" vector-effect="non-scaling-stroke"/>', ((W, f"{y(t):.1f}", f"{y(t):.1f}") for t in (top, top / 2))
    )
    bars = []
    for i, d in enumerate(days):
        if not d["views"]:
            continue
        height = max(H - y(d["views"]), 1.5)
        cls = "col today" if d["date"] == today else "col"
        bars.append(
            format_html(
                '<rect class="{}" data-i="{}" x="{}" y="{}" width="{}" height="{}"/>',
                cls, i, f"{i * slot + gap / 2:.2f}", f"{H - height:.2f}", f"{slot - gap:.2f}", f"{height:.2f}",
            )
        )
    visits = " ".join(f"{'M' if i == 0 else 'L'}{(i + 0.5) * slot:.1f} {y(d['visits']):.1f}" for i, d in enumerate(days))
    data = ";".join(f"{d['date'].isoformat()},{d['views']},{d['visits']}" for d in days)
    return format_html(
        '<svg class="chart" viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" aria-label="{label}" data-days="{data}" data-today="{today}">'
        '<g class="grid">{grid}<line class="base" x1="0" x2="{w}" y1="{h}" y2="{h}" vector-effect="non-scaling-stroke"/></g>'
        "{bars}"
        '<path class="visits" d="{visits}" vector-effect="non-scaling-stroke"/>'
        "</svg>",
        w=W, h=H, label=label, data=data, today=today.isoformat(), grid=grid, bars=mark_safe("".join(bars)), visits=visits,
    )


def x_labels(days: list[dict], today: date) -> list[str]:
    """Five evenly spaced dates under the chart (seven for a week), the last one "Today"."""
    n = len(days)
    count = n if n <= 7 else 5
    picks = sorted({round(i * (n - 1) / (count - 1)) for i in range(count)})
    out = []
    for i in picks:
        d = days[i]["date"]
        out.append("Today" if d == today else f"{d:%b} {d.day}")
    return out


def share_bar(value: int, peak: int) -> SafeString:
    """A bar behind a ranked row, as wide as this row's share of the top row."""
    pct = 0 if not peak else max(value / peak * 100, 1.5)
    return format_html('<svg class="rank-bar" aria-hidden="true"><rect width="{}%" height="100%" rx="8"/></svg>', f"{pct:.1f}")
