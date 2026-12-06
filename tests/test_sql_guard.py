"""Testes unitários dos guardrails AST de SQL (sql_guard.py)."""

from __future__ import annotations

import pytest

from text2clima.sql_guard import SQLGuardError, validate_and_prepare_sql


def test_valid_climate_query_with_dataset_filter_injects_limit() -> None:
    sql = """
    SELECT EXTRACT(MONTH FROM data_ref)::int AS mes, ROUND(SUM(pr_mm), 2) AS pr_total_mm
    FROM vw_clima_municipal
    WHERE dataset_codigo = 'br-dwgd'
      AND codigo_ibge = 3170701
      AND data_ref >= '2020-01-01'
      AND data_ref < '2021-01-01'
    GROUP BY 1
    ORDER BY 1
    """
    guarded = validate_and_prepare_sql(sql, max_rows=1000)
    assert guarded.referenced_tables == ("vw_clima_municipal",)
    assert guarded.limit_injected is True
    assert "LIMIT 1000" in guarded.sql


def test_pure_ungrouped_aggregate_does_not_inject_limit() -> None:
    sql = """
    SELECT ROUND(AVG(tmax_c), 2) AS tmax_media_c
    FROM vw_clima_municipal
    WHERE dataset_codigo = 'br-dwgd'
      AND codigo_ibge = 3170701
      AND data_ref >= '2020-01-01'
      AND data_ref < '2021-01-01'
    """
    guarded = validate_and_prepare_sql(sql, max_rows=1000)
    assert guarded.limit_injected is False
    assert "LIMIT" not in guarded.sql.upper()


def test_excessive_limit_is_clamped_with_warning() -> None:
    sql = "SELECT codigo_ibge, nome_municipio FROM vw_municipio_detalhado LIMIT 99999"
    guarded = validate_and_prepare_sql(sql, max_rows=500)
    assert "LIMIT 500" in guarded.sql
    assert len(guarded.warnings) == 1


def test_cte_comparison_between_datasets_is_allowed() -> None:
    sql = """
    WITH anual AS (
        SELECT
            EXTRACT(YEAR FROM data_ref)::int AS ano,
            dataset_codigo,
            AVG(tmax_c) AS tmax_media
        FROM vw_clima_municipal
        WHERE dataset_codigo IN ('br-dwgd', 'cmip6-historical-mm-ensemble')
          AND codigo_ibge = 4113700
          AND data_ref >= '2000-01-01'
          AND data_ref < '2015-01-01'
        GROUP BY 1, 2
    )
    SELECT ano, dataset_codigo, ROUND(tmax_media, 2) AS tmax_media_c
    FROM anual
    ORDER BY ano, dataset_codigo
    """
    guarded = validate_and_prepare_sql(sql, max_rows=2000)
    assert guarded.referenced_tables == ("vw_clima_municipal",)


def test_blocks_climate_query_without_dataset_filter_or_group() -> None:
    sql = """
    SELECT AVG(pr_mm) AS chuva_media
    FROM vw_clima_municipal
    WHERE codigo_ibge = 3170701
      AND data_ref >= '2010-01-01'
      AND data_ref < '2011-01-01'
    """
    with pytest.raises(SQLGuardError, match="sem filtrar nem agrupar por dataset"):
        validate_and_prepare_sql(sql)


def test_allows_dimension_query_without_dataset_filter() -> None:
    sql = "SELECT uf_sigla, COUNT(*) AS total FROM vw_municipio_detalhado GROUP BY uf_sigla"
    guarded = validate_and_prepare_sql(sql)
    assert guarded.referenced_tables == ("vw_municipio_detalhado",)


@pytest.mark.parametrize(
    "bad_sql",
    [
        "DELETE FROM municipio WHERE codigo_ibge = 3170701",
        "UPDATE uf SET nome = 'X' WHERE sigla = 'MG'",
        "INSERT INTO uf VALUES (99, 'XX', 'Fake', 'Sul')",
        "DROP TABLE clima_diario_municipal",
        "TRUNCATE TABLE log_ingestao",
        "CREATE TABLE hack (id int)",
        "SELECT * INTO temp_copy FROM uf",
        "SELECT COUNT(*) FROM uf; DROP TABLE uf;",
        "SELECT pg_sleep(10)",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM tabela_inexistente",
    ],
)
def test_blocks_dangerous_or_disallowed_sql(bad_sql: str) -> None:
    with pytest.raises(SQLGuardError):
        validate_and_prepare_sql(bad_sql)


def test_strips_markdown_sql_fences() -> None:
    raw = "```sql\nSELECT COUNT(*) AS n FROM uf;\n```"
    guarded = validate_and_prepare_sql(raw)
    assert "SELECT COUNT(*)" in guarded.sql
