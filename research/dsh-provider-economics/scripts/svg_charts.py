"""Tiny dependency-free SVG chart helpers for the aggregate research figures."""
from __future__ import annotations

from html import escape


def _fmt(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def bar_chart(
    labels: list[str],
    values: list[float],
    *,
    title: str,
    ylabel: str,
    path: str,
    width: int = 820,
    height: int = 360,
    color: str = "#2563eb",
    highlight: set[int] | None = None,
    value_format: str = ".2f",
) -> None:
    """Write a simple vertical bar chart as SVG."""
    highlight = highlight or set()
    left, right, top, bottom = 70, 20, 50, 70
    plot_w = width - left - right
    plot_h = height - top - bottom
    maximum = max(values) if values and max(values) > 0 else 1.0
    step = plot_w / max(1, len(values))
    bar_w = max(4.0, step * 0.62)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{width/2}" y="26" text-anchor="middle" font-family="sans-serif" font-size="16" fill="#111827">{escape(title)}</text>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+plot_h}" stroke="#9ca3af"/>',
        f'<line x1="{left}" y1="{top+plot_h}" x2="{left+plot_w}" y2="{top+plot_h}" stroke="#9ca3af"/>',
        f'<text x="18" y="{top+plot_h/2}" transform="rotate(-90 18 {top+plot_h/2})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#374151">{escape(ylabel)}</text>',
    ]
    for tick in range(5):
        y = top + plot_h - plot_h * tick / 4
        value = maximum * tick / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#6b7280">{_fmt(value)}</text>')
    for index, (label, value) in enumerate(zip(labels, values)):
        x = left + index * step + (step - bar_w) / 2
        bar_h = plot_h * (value / maximum) if maximum else 0
        y = top + plot_h - bar_h
        fill = "#dc2626" if index in highlight else color
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" fill="{fill}"/>')
        parts.append(f'<text x="{x+bar_w/2:.1f}" y="{top+plot_h+16}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#374151">{escape(label)}</text>')
        if value:
            parts.append(f'<text x="{x+bar_w/2:.1f}" y="{y-4:.1f}" text-anchor="middle" font-family="sans-serif" font-size="9" fill="#111827">{format(value, value_format)}</text>')
    parts.append("</svg>")
    with open(path, "w") as handle:
        handle.write("\n".join(parts))


def line_chart(
    labels: list[str],
    series: dict[str, list[float]],
    *,
    title: str,
    ylabel: str,
    path: str,
    width: int = 820,
    height: int = 360,
    colors: list[str] | None = None,
) -> None:
    """Write a simple multi-series line chart as SVG."""
    colors = colors or ["#2563eb", "#dc2626", "#059669", "#7c3aed"]
    left, right, top, bottom = 70, 20, 50, 70
    plot_w = width - left - right
    plot_h = height - top - bottom
    all_values = [value for values in series.values() for value in values]
    maximum = max(all_values) if all_values and max(all_values) > 0 else 1.0
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{width/2}" y="26" text-anchor="middle" font-family="sans-serif" font-size="16" fill="#111827">{escape(title)}</text>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+plot_h}" stroke="#9ca3af"/>',
        f'<line x1="{left}" y1="{top+plot_h}" x2="{left+plot_w}" y2="{top+plot_h}" stroke="#9ca3af"/>',
        f'<text x="18" y="{top+plot_h/2}" transform="rotate(-90 18 {top+plot_h/2})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#374151">{escape(ylabel)}</text>',
    ]
    for tick in range(5):
        y = top + plot_h - plot_h * tick / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#6b7280">{_fmt(maximum*tick/4)}</text>')
    count = max(1, len(labels))
    for series_index, (name, values) in enumerate(series.items()):
        color = colors[series_index % len(colors)]
        points = []
        for index, value in enumerate(values):
            x = left + (plot_w * index / max(1, count - 1)) if count > 1 else left + plot_w / 2
            y = top + plot_h - plot_h * (value / maximum) if maximum else top + plot_h
            points.append(f"{x:.1f},{y:.1f}")
        parts.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="2"/>')
        legend_x = left + series_index * 150
        parts.append(f'<line x1="{legend_x}" y1="{height-20}" x2="{legend_x+24}" y2="{height-20}" stroke="{color}" stroke-width="2"/>')
        parts.append(f'<text x="{legend_x+30}" y="{height-16}" font-family="sans-serif" font-size="11" fill="#374151">{escape(name)}</text>')
    for index, label in enumerate(labels):
        if len(labels) <= 12 or index % max(1, len(labels) // 12) == 0:
            x = left + (plot_w * index / max(1, count - 1)) if count > 1 else left + plot_w / 2
            parts.append(f'<text x="{x:.1f}" y="{top+plot_h+16}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#374151">{escape(label)}</text>')
    parts.append("</svg>")
    with open(path, "w") as handle:
        handle.write("\n".join(parts))


def grouped_bar_chart(
    labels: list[str],
    series: dict[str, list[float]],
    *,
    title: str,
    ylabel: str,
    path: str,
    width: int = 960,
    height: int = 400,
    colors: list[str] | None = None,
) -> None:
    """Write a grouped vertical bar chart as SVG."""
    colors = colors or ["#2563eb", "#dc2626", "#059669"]
    left, right, top, bottom = 70, 20, 50, 80
    plot_w = width - left - right
    plot_h = height - top - bottom
    maximum = max((value for values in series.values() for value in values), default=1.0) or 1.0
    groups = max(1, len(labels))
    group_w = plot_w / groups
    bar_w = group_w / (len(series) + 1)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{width/2}" y="26" text-anchor="middle" font-family="sans-serif" font-size="16" fill="#111827">{escape(title)}</text>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+plot_h}" stroke="#9ca3af"/>',
        f'<line x1="{left}" y1="{top+plot_h}" x2="{left+plot_w}" y2="{top+plot_h}" stroke="#9ca3af"/>',
        f'<text x="18" y="{top+plot_h/2}" transform="rotate(-90 18 {top+plot_h/2})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#374151">{escape(ylabel)}</text>',
    ]
    for tick in range(5):
        y = top + plot_h - plot_h * tick / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#6b7280">{_fmt(maximum*tick/4)}</text>')
    for group_index, label in enumerate(labels):
        group_x = left + group_index * group_w
        for series_index, (name, values) in enumerate(series.items()):
            value = values[group_index] if group_index < len(values) else 0
            x = group_x + (series_index + 0.5) * bar_w
            bar_h = plot_h * (value / maximum)
            y = top + plot_h - bar_h
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w*0.9:.1f}" height="{bar_h:.1f}" fill="{colors[series_index % len(colors)]}"/>')
        parts.append(f'<text x="{group_x+group_w/2:.1f}" y="{top+plot_h+16}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#374151">{escape(label)}</text>')
    for series_index, name in enumerate(series):
        legend_x = left + series_index * 180
        parts.append(f'<rect x="{legend_x}" y="{height-30}" width="12" height="12" fill="{colors[series_index % len(colors)]}"/>')
        parts.append(f'<text x="{legend_x+18}" y="{height-20}" font-family="sans-serif" font-size="11" fill="#374151">{escape(name)}</text>')
    parts.append("</svg>")
    with open(path, "w") as handle:
        handle.write("\n".join(parts))
