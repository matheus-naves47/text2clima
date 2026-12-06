"""Configurações da aplicação, banco de dados PostgreSQL, Gemini e metadados canônicos."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from sqlalchemy import URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = PROJECT_ROOT / "eval"

# Carrega .env sem sobrescrever variáveis já exportadas no ambiente
load_dotenv(PROJECT_ROOT / ".env", override=False)

DbMode = Literal["sample", "full"]

CLIMATE_VARIABLES: dict[str, tuple[str, str]] = {
    "pr_mm": ("Precipitação diária", "mm/dia"),
    "tmax_c": ("Temperatura máxima diária", "°C"),
    "tmin_c": ("Temperatura mínima diária", "°C"),
    "tmed_c": ("Temperatura média diária (derivada na view)", "°C"),
    "eto_mm": ("Evapotranspiração de referência (ETo)", "mm/dia"),
    "rh_pct": ("Umidade relativa do ar", "%"),
    "rs_mj_m2": ("Radiação solar global incidente", "MJ/m²/dia"),
    "u2_m_s": ("Velocidade média do vento a 2 m", "m/s"),
}

DEFAULT_BR_DWGD_VARIABLES: tuple[str, ...] = (
    "pr_mm",
    "tmax_c",
    "tmin_c",
    "eto_mm",
    "rh_pct",
    "rs_mj_m2",
    "u2_m_s",
)

ALLOWED_RELATIONS: frozenset[str] = frozenset(
    {
        "uf",
        "municipio",
        "dataset_climatico",
        "clima_diario_municipal",
        "vw_municipio_detalhado",
        "vw_clima_municipal",
        "log_ingestao",
    }
)

CLIMATE_FACT_RELATIONS: frozenset[str] = frozenset(
    {
        "clima_diario_municipal",
        "vw_clima_municipal",
    }
)


@dataclass(frozen=True)
class DatabaseConfig:
    host: str
    port: int
    user: str
    password: str
    database: str
    mode: DbMode = "full"
    url_override: str | None = None

    def to_sqlalchemy_url(self) -> URL | str:
        if self.url_override:
            return self.url_override
        return URL.create(
            drivername="postgresql+psycopg2",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.database,
        )


@dataclass(frozen=True)
class GeminiConfig:
    api_key: str
    model: str = "gemini-2.5-flash"


@dataclass(frozen=True)
class AgentLimits:
    statement_timeout_ms: int = 15_000
    max_rows: int = 5_000
    max_sql_retries: int = 2
    max_history_turns: int = 5
    synthesis_sample_rows: int = 50


@dataclass(frozen=True)
class AppConfig:
    db: DatabaseConfig
    gemini: GeminiConfig
    limits: AgentLimits


def _parse_int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Variável {name} deve ser um inteiro válido, recebido: {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"Variável {name} deve ser >= {minimum}, recebido: {value}")
    return value


def resolve_db_mode(mode: DbMode | None = None) -> DbMode:
    resolved = (mode or os.getenv("TEXT2CLIMA_DB_MODE", "full")).strip().lower()
    if resolved not in ("sample", "full"):
        raise ValueError(
            f"Modo de banco inválido: {resolved!r}. Utilize 'sample' ou 'full'."
        )
    return resolved  # type: ignore[return-value]


def get_database_config(
    mode: DbMode | None = None,
    *,
    database_override: str | None = None,
    allow_database_url: bool = True,
) -> DatabaseConfig:
    resolved_mode = resolve_db_mode(mode)
    url_override = os.getenv("DATABASE_URL") if allow_database_url and mode is None else None
    if url_override and not database_override:
        return DatabaseConfig(
            host=os.getenv("PGHOST", "localhost"),
            port=_parse_int_env("PGPORT", 5432, minimum=1),
            user=os.getenv("PGUSER", "naves"),
            password="",
            database=os.getenv("PGDATABASE", "climate_db"),
            mode=resolved_mode,
            url_override=url_override.strip(),
        )

    password = os.getenv("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError(
            "Defina POSTGRES_PASSWORD (ou DATABASE_URL) no terminal ou no arquivo .env."
        )

    default_db = (
        os.getenv("PGDATABASE_SAMPLE", "climate_db_sample")
        if resolved_mode == "sample"
        else os.getenv("PGDATABASE", "climate_db")
    )
    return DatabaseConfig(
        host=os.getenv("PGHOST", "localhost"),
        port=_parse_int_env("PGPORT", 5432, minimum=1),
        user=os.getenv("PGUSER", "naves"),
        password=password,
        database=database_override or default_db,
        mode=resolved_mode,
    )


def get_gemini_config(*, require_api_key: bool = True) -> GeminiConfig:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if require_api_key and not api_key:
        raise RuntimeError("Defina GEMINI_API_KEY no terminal ou no arquivo .env.")
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    return GeminiConfig(api_key=api_key, model=model)


def get_agent_limits() -> AgentLimits:
    return AgentLimits(
        statement_timeout_ms=_parse_int_env("TEXT2CLIMA_STATEMENT_TIMEOUT_MS", 15_000, minimum=500),
        max_rows=_parse_int_env("TEXT2CLIMA_MAX_ROWS", 5_000, minimum=10),
        max_sql_retries=_parse_int_env("TEXT2CLIMA_MAX_SQL_RETRIES", 2, minimum=0),
        max_history_turns=_parse_int_env("TEXT2CLIMA_MAX_HISTORY_TURNS", 5, minimum=0),
        synthesis_sample_rows=_parse_int_env("TEXT2CLIMA_SYNTHESIS_SAMPLE_ROWS", 50, minimum=5),
    )


def get_app_config(
    mode: DbMode | None = None,
    *,
    require_api_key: bool = True,
) -> AppConfig:
    return AppConfig(
        db=get_database_config(mode=mode),
        gemini=get_gemini_config(require_api_key=require_api_key),
        limits=get_agent_limits(),
    )
