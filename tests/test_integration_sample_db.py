"""Testes de integração contra o banco PostgreSQL de amostra (climate_db_sample)."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from text2clima.catalog import load_catalog
from text2clima.config import get_database_config
from text2clima.db import check_connection, create_db_engine, execute_readonly_query
from text2clima.resolver import MunicipalityIndex
from text2clima.sql_guard import validate_and_prepare_sql


def _sample_engine():
    if not os.getenv("POSTGRES_PASSWORD"):
        pytest.skip("POSTGRES_PASSWORD não configurada.")
    cfg = get_database_config(mode="sample", allow_database_url=False)
    engine = create_db_engine(cfg)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        engine.dispose()
        pytest.skip(f"Banco '{cfg.database}' indisponível: {exc}")
    return engine


@pytest.mark.integration
def test_catalog_and_ibge_index_against_sample_db() -> None:
    engine = _sample_engine()
    try:
        info = check_connection(engine)
        assert info["database"] == "climate_db_sample"

        catalog = load_catalog(engine)
        assert catalog.uf_count == 27
        assert catalog.municipio_count == 5571
        loaded_codes = {d.codigo for d in catalog.loaded_datasets}
        assert "br-dwgd" in loaded_codes
        assert "cmip6-historical-mm-ensemble" in loaded_codes
        assert catalog.default_dataset_code == "br-dwgd"

        mun_idx = MunicipalityIndex.from_engine(engine)
        res_varginha = mun_idx.resolve_question("Qual foi a chuva em Varginha em 1961?")
        assert [m.codigo_ibge for m in res_varginha.resolved] == [3170701]

        res_bonito = mun_idx.resolve_question("Temperatura em Bonito em 1961")
        assert len(res_bonito.ambiguous) == 1
        assert len(res_bonito.ambiguous[0].candidates) == 4
    finally:
        engine.dispose()


@pytest.mark.integration
def test_readonly_execution_and_multi_dataset_query() -> None:
    engine = _sample_engine()
    try:
        sql = """
        SELECT
            dataset_codigo,
            COUNT(*) AS dias,
            ROUND(AVG(tmax_c), 2) AS tmax_media_c
        FROM vw_clima_municipal
        WHERE dataset_codigo IN ('br-dwgd', 'cmip6-historical-mm-ensemble')
          AND codigo_ibge = 3170701
          AND data_ref >= '1961-01-01'
          AND data_ref < '1962-01-01'
        GROUP BY dataset_codigo
        ORDER BY dataset_codigo
        """
        guarded = validate_and_prepare_sql(sql)
        exec_res = execute_readonly_query(engine, guarded.sql, timeout_ms=10_000, max_rows=100)

        assert exec_res.row_count == 2
        assert exec_res.truncated is False
        assert list(exec_res.dataframe["dataset_codigo"]) == [
            "br-dwgd",
            "cmip6-historical-mm-ensemble",
        ]
        # Garante que Decimal foi convertido para float compatível com gráficos/Parquet
        assert exec_res.dataframe["tmax_media_c"].dtype.kind == "f"

        # Garante que a transação READ ONLY bloqueia escrita mesmo sem o SQLGuard
        with pytest.raises(SQLAlchemyError):
            execute_readonly_query(
                engine,
                "DELETE FROM uf WHERE codigo_uf = -1",
                timeout_ms=5_000,
                max_rows=10,
            )
    finally:
        engine.dispose()
