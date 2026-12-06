"""Construção segura de gráficos interativos Altair a partir de ChartSpec e DataFrame."""

from __future__ import annotations

import datetime as dt

import altair as alt
import pandas as pd

from text2clima.schemas import ChartSpec


def _is_date_series(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True
    non_null = series.dropna()
    if non_null.empty:
        return False
    return all(isinstance(v, (dt.date, dt.datetime, pd.Timestamp)) for v in non_null)


def _infer_x_type(series: pd.Series, col_name: str, chart_type: str) -> str:
    if _is_date_series(series):
        return "T"
    lower_name = col_name.lower()
    if chart_type in ("bar", "grouped_bar"):
        return "O"
    if lower_name in ("ano", "year", "mes", "month", "trimestre", "estacao", "decada"):
        return "O"
    if pd.api.types.is_numeric_dtype(series):
        return "Q"
    return "O"


def build_chart(df: pd.DataFrame | None, spec: ChartSpec | None) -> alt.Chart | None:
    """Constrói um gráfico Altair validado ou retorna None se não aplicável."""
    if df is None or df.empty or len(df) < 2:
        return None
    if spec is None or spec.chart_type == "none":
        return None
    if not spec.x or not spec.y:
        return None
    if spec.x not in df.columns or spec.y not in df.columns:
        return None

    plot_df = df.copy()
    plot_df[spec.y] = pd.to_numeric(plot_df[spec.y], errors="coerce")
    plot_df = plot_df.dropna(subset=[spec.x, spec.y])
    if len(plot_df) < 2:
        return None

    if _is_date_series(plot_df[spec.x]):
        plot_df[spec.x] = pd.to_datetime(plot_df[spec.x])

    x_type = _infer_x_type(plot_df[spec.x], spec.x, spec.chart_type)
    color_col = spec.color if (spec.color and spec.color in plot_df.columns) else None

    x_title = spec.x_label or spec.x
    y_title = spec.y_label or spec.y
    chart_title = spec.title or f"{y_title} por {x_title}"

    tooltip_fields = [
        alt.Tooltip(f"{spec.x}:{x_type}", title=x_title),
        alt.Tooltip(f"{spec.y}:Q", title=y_title, format=",.2f"),
    ]
    if color_col:
        tooltip_fields.append(alt.Tooltip(f"{color_col}:N", title=color_col))

    base = alt.Chart(plot_df)

    if spec.chart_type == "line":
        enc_kwargs: dict[str, object] = {
            "x": alt.X(f"{spec.x}:{x_type}", title=x_title),
            "y": alt.Y(f"{spec.y}:Q", title=y_title),
            "tooltip": tooltip_fields,
        }
        if color_col:
            enc_kwargs["color"] = alt.Color(f"{color_col}:N", title=color_col)
        chart = base.mark_line(point=len(plot_df) <= 120).encode(**enc_kwargs)

    elif spec.chart_type == "grouped_bar" and color_col:
        chart = base.mark_bar().encode(
            x=alt.X(f"{spec.x}:{x_type}", title=x_title),
            xOffset=alt.XOffset(f"{color_col}:N"),
            y=alt.Y(f"{spec.y}:Q", title=y_title),
            color=alt.Color(f"{color_col}:N", title=color_col),
            tooltip=tooltip_fields,
        )

    elif spec.chart_type in ("bar", "grouped_bar"):
        enc_kwargs = {
            "x": alt.X(f"{spec.x}:{x_type}", title=x_title, sort=None),
            "y": alt.Y(f"{spec.y}:Q", title=y_title),
            "tooltip": tooltip_fields,
        }
        if color_col:
            enc_kwargs["color"] = alt.Color(f"{color_col}:N", title=color_col)
        chart = base.mark_bar().encode(**enc_kwargs)

    elif spec.chart_type == "scatter":
        enc_kwargs = {
            "x": alt.X(f"{spec.x}:{x_type}", title=x_title),
            "y": alt.Y(f"{spec.y}:Q", title=y_title),
            "tooltip": tooltip_fields,
        }
        if color_col:
            enc_kwargs["color"] = alt.Color(f"{color_col}:N", title=color_col)
        chart = base.mark_circle(size=70).encode(**enc_kwargs)

    else:
        return None

    return chart.properties(title=chart_title, height=360).interactive()
