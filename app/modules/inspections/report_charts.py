"""PNG charts for the inspection PDF.

These match the analysis screen: a Plotly-style 3-D temperature surface
(RdBu, reversed, with a colour bar), a percent histogram, and the ideal
versus current lifespan lines. Matplotlib draws them because the PDF
cannot embed the live Plotly view.
"""

from __future__ import annotations

import io
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d import Axes3D  # noqa: F401


def render_panel_charts(panel: dict) -> list[tuple[str, bytes]]:
    """Return (caption, png) for every chart this panel actually has."""
    charts: list[tuple[str, bytes]] = []
    surface = _surface_png(panel.get("thermal_surface"))
    if surface:
        charts.append(("3-D Temperature Plot", surface))
    histogram = _histogram_png(panel.get("histogram"))
    if histogram:
        charts.append(("Temperature Distribution", histogram))
    lifespan = _lifespan_png(panel.get("lifespan_chart"))
    if lifespan:
        charts.append(("Ideal v/s Current Lifespan", lifespan))
    return charts


def _png(figure) -> bytes:
    buf = io.BytesIO()
    figure.savefig(buf, format="png", dpi=140, bbox_inches="tight", facecolor="white")
    plt.close(figure)
    return buf.getvalue()


def _as_float_grid(grid: list) -> np.ndarray | None:
    rows = [row for row in grid if isinstance(row, list) and row]
    if not rows:
        return None
    width = max(len(row) for row in rows)
    values = np.full((len(rows), width), np.nan, dtype=float)
    for row_index, row in enumerate(rows):
        for col_index, cell in enumerate(row):
            if isinstance(cell, (int, float)) and not isinstance(cell, bool):
                values[row_index, col_index] = float(cell)
    if not np.isfinite(values).any():
        return None
    return values


def _axis(raw: Any, count: int) -> np.ndarray:
    if isinstance(raw, list) and len(raw) == count:
        try:
            return np.asarray(raw, dtype=float)
        except (TypeError, ValueError):
            pass
    return np.linspace(0, count, count)


def _surface_png(surface: Any) -> bytes | None:
    if not isinstance(surface, dict) or not isinstance(surface.get("z"), list):
        return None
    grid = _as_float_grid(surface["z"])
    if grid is None:
        return None
    # A full-resolution mesh makes the PDF surface as continuous as the analysis view.
    if max(grid.shape) > 80:
        row_step = max(1, grid.shape[0] // 80)
        col_step = max(1, grid.shape[1] // 80)
        grid = grid[::row_step, ::col_step]
    rows, cols = grid.shape
    x_axis = _axis(surface.get("x"), cols)
    y_axis = _axis(surface.get("y"), rows)
    x_mesh, y_mesh = np.meshgrid(x_axis, y_axis)

    figure = plt.figure(figsize=(8.2, 5.6))
    axis = figure.add_subplot(111, projection="3d")
    plot = axis.plot_surface(
        x_mesh,
        y_mesh,
        grid,
        cmap="RdBu_r",
        linewidth=0,
        antialiased=True,
        rstride=1,
        cstride=1,
    )
    figure.colorbar(plot, ax=axis, shrink=0.62, pad=0.08, label="°C")
    axis.set_title("3-D Temperature Plot", fontsize=13, pad=8)
    axis.set_zlabel("°C", fontsize=9)
    axis.set_xlabel("")
    axis.set_ylabel("")
    axis.tick_params(axis="x", labelbottom=False)
    axis.tick_params(axis="y", labelleft=False)
    axis.view_init(elev=28, azim=-60)
    axis.grid(True, alpha=0.25)
    figure.tight_layout()
    return _png(figure)


def _samples(histogram: Any) -> np.ndarray | None:
    if not isinstance(histogram, dict):
        return None
    raw = histogram.get("values")
    if isinstance(raw, list):
        values = [
            float(value)
            for value in raw
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        if len(values) >= 2:
            return np.asarray(values, dtype=float)
    x_values = histogram.get("x")
    y_values = histogram.get("y")
    if isinstance(x_values, list) and isinstance(y_values, list):
        expanded: list[float] = []
        for x_value, y_value in zip(x_values, y_values):
            if isinstance(x_value, (int, float)) and isinstance(y_value, (int, float)):
                expanded.extend([float(x_value)] * max(1, int(round(float(y_value)))))
        if len(expanded) >= 2:
            return np.asarray(expanded, dtype=float)
    return None


def _histogram_png(histogram: Any) -> bytes | None:
    samples = _samples(histogram)
    if samples is None:
        return None
    figure, axis = plt.subplots(figsize=(8.2, 3.8))
    weights = np.full(samples.shape, 100.0 / samples.size)
    axis.hist(
        samples,
        bins=50,
        weights=weights,
        color="#3b82f6",
        alpha=0.85,
        edgecolor="none",
    )
    axis.set_title("Temperature Distribution", fontsize=13)
    axis.set_xlabel("Temperature", fontsize=11)
    axis.set_ylabel("Percentage of Counts", fontsize=11)
    axis.grid(axis="y", alpha=0.25)
    figure.tight_layout()
    return _png(figure)


def _points(line: Any) -> list[tuple[float, float]]:
    if not isinstance(line, list):
        return []
    points: list[tuple[float, float]] = []
    for item in line:
        if not isinstance(item, dict):
            continue
        x_value, y_value = item.get("x"), item.get("y")
        if isinstance(x_value, (int, float)) and isinstance(y_value, (int, float)):
            points.append((float(x_value), float(y_value)))
    return points


def _lifespan_png(chart: Any) -> bytes | None:
    if not isinstance(chart, dict):
        return None
    ideal = _points(chart.get("ideal_line"))
    current = _points(chart.get("current_line"))
    if len(ideal) < 2 or len(current) < 2:
        return None
    design_life = float(chart.get("design_life") or 25)
    predicted = float(chart.get("predicted_lifespan") or current[-1][0])
    age = chart.get("v_line")
    if not isinstance(age, (int, float)):
        age = chart.get("panel_age")
    manufacturer = chart.get("manufacturer_efficiency")
    end_of_life = chart.get("ideal_eol_efficiency")
    if not isinstance(manufacturer, (int, float)):
        manufacturer = ideal[0][1]
    if not isinstance(end_of_life, (int, float)):
        end_of_life = ideal[-1][1]

    figure, axis = plt.subplots(figsize=(8.2, 4.2))
    axis.plot(
        [point[0] for point in ideal],
        [point[1] for point in ideal],
        color="green",
        linewidth=1.5,
        label="Ideal Case",
    )
    axis.plot(
        [point[0] for point in current],
        [point[1] for point in current],
        color="red",
        linewidth=2,
        label="Current Case",
    )
    axis.hlines(float(manufacturer), 0, design_life, colors="gray", linestyles="dashed", linewidth=1)
    axis.hlines(float(end_of_life), 0, design_life, colors="gray", linestyles="dashed", linewidth=1)
    if isinstance(age, (int, float)) and float(age) > 0:
        axis.axvline(float(age), color="gray", linestyle="dashed", linewidth=1)
    for note in chart.get("annotations") or []:
        if not isinstance(note, dict):
            continue
        x_value, y_value, text = note.get("x"), note.get("y"), note.get("text")
        if isinstance(x_value, (int, float)) and isinstance(y_value, (int, float)) and text:
            axis.annotate(
                str(text),
                (float(x_value), float(y_value)),
                textcoords="offset points",
                xytext=(0, 10),
                fontsize=8,
                color="#64748b",
                arrowprops={"arrowstyle": "-", "color": "#94a3b8"},
            )
    axis.set_title("Ideal v/s Current Lifespan", fontsize=13)
    axis.set_xlabel("Lifespan (Year)", fontsize=11)
    axis.set_ylabel("Efficiency (%)", fontsize=11)
    axis.set_xlim(0, max(design_life, predicted) + 1)
    axis.legend(loc="upper right", framealpha=0.7)
    axis.grid(alpha=0.2)
    figure.tight_layout()
    return _png(figure)


def render_joint_charts(finding: dict) -> list[tuple[str, bytes]]:
    """Return (caption, png) for a cable joint's 3-D surface and histogram."""
    visual = finding.get("visualization") or {}
    charts: list[tuple[str, bytes]] = []
    surface = _surface_png({"z": visual.get("surface")}) if visual.get("surface") else None
    if surface:
        charts.append(("3-D Temperature Plot", surface))
    histogram = _edge_histogram_png(visual.get("histogram"))
    if histogram:
        charts.append(("Temperature Distribution", histogram))
    return charts


def _edge_histogram_png(histogram: Any) -> bytes | None:
    """Percent histogram from the joint's pre-binned edges and counts."""
    if not isinstance(histogram, dict):
        return None
    edges, counts = histogram.get("edges"), histogram.get("counts")
    if not isinstance(edges, list) or not isinstance(counts, list) or len(edges) != len(counts) + 1:
        return None
    total = sum(counts)
    if total <= 0:
        return None
    widths = [right - left for left, right in zip(edges[:-1], edges[1:])]
    figure, axis = plt.subplots(figsize=(8.2, 3.8))
    axis.bar(
        edges[:-1],
        [count * 100.0 / total for count in counts],
        width=widths,
        align="edge",
        color="#3b82f6",
        alpha=0.85,
        edgecolor="none",
    )
    axis.set_title("Temperature Distribution", fontsize=13)
    axis.set_xlabel("Temperature (°C)", fontsize=11)
    axis.set_ylabel("Percentage of Counts", fontsize=11)
    axis.grid(axis="y", alpha=0.25)
    figure.tight_layout()
    return _png(figure)


def render_temperature_profile_png(profile: list[float]) -> bytes | None:
    """Line chart of the joint thermal profile (temperature along the scan line)."""
    if len(profile) < 2:
        return None
    figure, axis = plt.subplots(figsize=(8.2, 3.2))
    axis.plot(range(len(profile)), profile, color="#ef4444", linewidth=1.5)
    axis.set_title("Thermal Profile", fontsize=13)
    axis.set_xlabel("Position along scan line", fontsize=11)
    axis.set_ylabel("Temperature (°C)", fontsize=11)
    axis.grid(alpha=0.25)
    figure.tight_layout()
    return _png(figure)
