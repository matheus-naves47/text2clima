"""Conexão SQLAlchemy e execução estritamente READ ONLY no PostgreSQL."""

from __future__ import annotations

import decimal
import time
from dataclasses import dataclass
from typing import Any

import pandas as pd
from sqlalchemy import Engine, create_engine, text

from text2clima.config import DatabaseConfig


@dataclass(frozen=True)
class QueryExecution:
    sql: str
    dataframe: pd.DataFrame
    row_count: int
    truncated: bool
    elapsed_ms: float
    columns: tuple[str, ...]


def create_db_engine(cfg: DatabaseConfig) -> Engine:
    """Cria uma Engine SQLAlchemy reutilizável com verificação de pool."""
    return create_engine(
        cfg.to_sqlalchemy_url(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )


def _normalize_dataframe_types(df: pd.DataFrame) -> pd.DataFrame:
    """Converte Decimal para float para compatibilidade com Altair, Parquet e Streamlit."""
    if df.empty:
        return df
    out = df.copy()
    for col in out.columns:
        series = out[col]
        if series.dtype == "object":
            non_null = series.dropna()
            if not non_null.empty and all(isinstance(v, decimal.Decimal) for v in non_null):
                out[col] = series.map(lambda v: float(v) if v is not None else None)
    return out


def check_connection(engine: Engine) -> dict[str, Any]:
    """Verifica conectividade básica e retorna metadados do servidor PostgreSQL."""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT current_database(), current_user, version()")
        ).fetchone()
    assert row is not None
    return {
        "database": str(row[0]),
        "user": str(row[1]),
        "version": str(row[2]),
    }


def execute_readonly_query(
    engine: Engine,
    sql: str,
    *,
    timeout_ms: int = 15_000,
    max_rows: int = 5_000,
) -> QueryExecution:
    """Executa uma query SQL dentro de transação READ ONLY com statement_timeout."""
    started = time.perf_counter()
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(
                text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(int(timeout_ms))},
            )
            result = conn.execute(text(sql))
            columns = tuple(str(c) for c in result.keys())
            raw_rows = result.fetchmany(max_rows + 1)

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    truncated = len(raw_rows) > max_rows
    rows = raw_rows[:max_rows]

    df = pd.DataFrame([tuple(r) for r in rows], columns=list(columns))
    df = _normalize_dataframe_types(df)

    return QueryExecution(
        sql=sql,
        dataframe=df,
        row_count=len(df),
        truncated=truncated,
        elapsed_ms=elapsed_ms,
        columns=columns,
    )
