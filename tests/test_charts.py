"""Testes unitários do construtor de gráficos Altair (charts.py)."""

from __future__ import annotations

import datetime as dt

import pandas as pd

from text2clima.charts import build_chart
from text2clima.schemas import ChartSpec


def test_build_line_chart_with_dates_and_color_series() -> None:
    df = pd.DataFrame(
        {
            "data_ref": [
                dt.date(2020, 1, 1),
                dt.date(2020, 1, 2),
                dt.date(2020, 1, 1),
                dt.date(2020, 1, 2),
            ],
            "dataset_codigo": [
                "br-dwgd",
                "br-dwgd",
                "cmip6-historical-mm-ensemble",
                "cmip6-historical-mm-ensemble",
            ],
            "tmax_c": [29.5, 31.0, 28.4, 29.1],
        }
    )
    spec = ChartSpec(
        chart_type="line",
        x="data_ref",
        y="tmax_c",
        color="dataset_codigo",
        title="Comparação diária",
    )
    chart = build_chart(df, spec)
    assert chart is not None
    spec_dict = chart.to_dict()
    assert spec_dict["mark"]["type"] == "line"
    assert spec_dict["encoding"]["x"]["type"] == "temporal"
    assert spec_dict["encoding"]["color"]["field"] == "dataset_codigo"


def test_build_grouped_bar_and_scatter() -> None:
    df_bar = pd.DataFrame(
        {
            "ano": [2010, 2010, 2011, 2011],
            "dataset_codigo": ["br-dwgd", "cmip6", "br-dwgd", "cmip6"],
            "pr_mm": [1400.0, 1310.0, 1520.0, 1450.0],
        }
    )
    bar = build_chart(
        df_bar,
        ChartSpec(chart_type="grouped_bar", x="ano", y="pr_mm", color="dataset_codigo"),
    )
    assert bar is not None
    assert bar.to_dict()["mark"]["type"] == "bar"

    df_scatter = pd.DataFrame({"tmin_c": [12.0, 15.0, 18.0], "tmax_c": [25.0, 28.5, 33.0]})
    scatter = build_chart(
        df_scatter,
        ChartSpec(chart_type="scatter", x="tmin_c", y="tmax_c"),
    )
    assert scatter is not None
    assert scatter.to_dict()["mark"]["type"] == "circle"


def test_build_chart_returns_none_for_invalid_or_scalar_inputs() -> None:
    df_one = pd.DataFrame({"pr_mm": [1200.0]})
    assert build_chart(df_one, ChartSpec(chart_type="bar", x="pr_mm", y="pr_mm")) is None

    df_two = pd.DataFrame({"mes": [1, 2], "pr_mm": [100.0, 150.0]})
    assert build_chart(df_two, ChartSpec(chart_type="none", x="mes", y="pr_mm")) is None
    assert build_chart(df_two, ChartSpec(chart_type="bar", x="inexistente", y="pr_mm")) is None

    df_non_num = pd.DataFrame({"a": ["x", "y"], "b": ["foo", "bar"]})
    assert build_chart(df_non_num, ChartSpec(chart_type="bar", x="a", y="b")) is None
