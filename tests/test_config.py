"""Testes unitários de configuração (.env, modos sample/full e limites)."""

from __future__ import annotations

import pytest

from text2clima.config import (
    get_agent_limits,
    get_database_config,
    get_gemini_config,
    resolve_db_mode,
)


def test_get_database_config_sample_and_full(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "segredo")
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", "5433")
    monkeypatch.setenv("PGUSER", "tester")
    monkeypatch.setenv("PGDATABASE", "climate_db")
    monkeypatch.setenv("PGDATABASE_SAMPLE", "climate_db_sample")

    cfg_sample = get_database_config(mode="sample")
    assert cfg_sample.database == "climate_db_sample"
    assert cfg_sample.host == "127.0.0.1"
    assert cfg_sample.port == 5433
    assert cfg_sample.user == "tester"
    assert cfg_sample.mode == "sample"

    cfg_full = get_database_config(mode="full")
    assert cfg_full.database == "climate_db"
    assert cfg_full.mode == "full"


def test_database_url_override_only_when_mode_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg2://u:p@dbhost:5432/custom_db")
    monkeypatch.setenv("POSTGRES_PASSWORD", "segredo")

    cfg_default = get_database_config()
    assert cfg_default.to_sqlalchemy_url() == "postgresql+psycopg2://u:p@dbhost:5432/custom_db"

    cfg_sample = get_database_config(mode="sample")
    assert cfg_sample.url_override is None
    assert cfg_sample.database == "climate_db_sample"


def test_missing_postgres_password_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD"):
        get_database_config(mode="sample")


def test_gemini_config_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("TEXT2CLIMA_MAX_ROWS", "2500")
    monkeypatch.setenv("TEXT2CLIMA_STATEMENT_TIMEOUT_MS", "9000")
    monkeypatch.setenv("TEXT2CLIMA_MAX_SQL_RETRIES", "3")

    gem = get_gemini_config()
    assert gem.api_key == "fake-key"
    assert gem.model == "gemini-2.5-flash"

    limits = get_agent_limits()
    assert limits.max_rows == 2500
    assert limits.statement_timeout_ms == 9000
    assert limits.max_sql_retries == 3


def test_invalid_db_mode_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEXT2CLIMA_DB_MODE", "invalido")
    with pytest.raises(ValueError, match="Modo de banco inválido"):
        resolve_db_mode()
