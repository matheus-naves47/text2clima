"""Testes unitários do orquestrador Text2ClimaAgent com FakeLLMClient (100% offline)."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from text2clima.agent import Text2ClimaAgent
from text2clima.catalog import CatalogSnapshot, DatasetSummary
from text2clima.config import AgentLimits
from text2clima.db import QueryExecution
from text2clima.resolver import MunicipalityIndex, MunicipalityRecord
from text2clima.schemas import ChartSpec, ConversationTurn, SQLPlan


class FakeLLMClient:
    def __init__(self, plans: list[SQLPlan], synthesis: str = "Resposta sintetizada.") -> None:
        self._plans = list(plans)
        self._synthesis = synthesis
        self.plan_prompts: list[str] = []
        self.synthesis_prompts: list[str] = []

    @property
    def model_name(self) -> str:
        return "fake-gemini"

    def generate_sql_plan(self, *, system_prompt: str, user_prompt: str) -> SQLPlan:
        self.plan_prompts.append(user_prompt)
        return self._plans.pop(0)

    def synthesize_answer(self, *, prompt: str) -> str:
        self.synthesis_prompts.append(prompt)
        return self._synthesis


def _fake_catalog() -> CatalogSnapshot:
    return CatalogSnapshot(
        database_name="climate_db_test",
        uf_count=27,
        municipio_count=5571,
        datasets=(
            DatasetSummary(
                id_dataset=1,
                codigo="br-dwgd",
                nome="BR-DWGD",
                tipo_fonte="observacional",
                modelo_climatico="BR-DWGD",
                cenario="historico",
                resolucao_espacial="0.1 deg",
                resolucao_temporal="diaria",
                instituicao_origem="UFES",
                data_inicio=dt.date(1961, 1, 1),
                data_fim=dt.date(2024, 3, 20),
                variables=("pr_mm", "tmax_c", "tmin_c", "eto_mm", "rh_pct", "rs_mj_m2", "u2_m_s"),
                is_loaded=True,
                loaded_files=64,
                loaded_rows_logged=128_588_210,
            ),
        ),
    )


def _fake_mun_index() -> MunicipalityIndex:
    return MunicipalityIndex(
        [
            MunicipalityRecord(3170701, "Varginha", "varginha", "MG", "Minas Gerais", "Sudeste"),
            MunicipalityRecord(2904050, "Bonito", "bonito", "BA", "Bahia", "Nordeste"),
            MunicipalityRecord(
                5002209, "Bonito", "bonito", "MS", "Mato Grosso do Sul", "Centro-Oeste"
            ),
        ]
    )


def test_agent_happy_path_and_history_context(monkeypatch: pytest.MonkeyPatch) -> None:
    df_result = pd.DataFrame({"mes": [1, 2], "pr_total_mm": [210.5, 180.2]})
    fake_exec = QueryExecution(
        sql="SELECT mes, pr_total_mm ...",
        dataframe=df_result,
        row_count=2,
        truncated=False,
        elapsed_ms=4.2,
        columns=("mes", "pr_total_mm"),
    )
    monkeypatch.setattr("text2clima.agent.execute_readonly_query", lambda *a, **kw: fake_exec)

    plan = SQLPlan(
        needs_clarification=False,
        sql=(
            "SELECT EXTRACT(MONTH FROM data_ref)::int AS mes, ROUND(SUM(pr_mm), 2) AS pr_total_mm "
            "FROM vw_clima_municipal "
            "WHERE dataset_codigo = 'br-dwgd' AND codigo_ibge = 3170701 "
            "  AND data_ref >= '2020-01-01' AND data_ref < '2021-01-01' "
            "GROUP BY 1 ORDER BY 1"
        ),
        datasets_used=["br-dwgd"],
        reasoning="Agregação mensal de chuva para Varginha/MG no BR-DWGD.",
        chart_spec=ChartSpec(chart_type="bar", x="mes", y="pr_total_mm", title="Chuva mensal"),
    )
    llm = FakeLLMClient([plan], synthesis="Em Varginha/MG (BR-DWGD), janeiro teve 210,5 mm.")
    engine = create_engine("sqlite:///:memory:")
    agent = Text2ClimaAgent(
        engine=engine,
        llm=llm,
        catalog=_fake_catalog(),
        municipality_index=_fake_mun_index(),
    )

    history = [
        ConversationTurn(
            question="Qual foi a chuva em Varginha/MG em 2019?",
            answer="Total de 1450 mm.",
            sql="SELECT ...",
            datasets_used=("br-dwgd",),
            row_count=1,
        )
    ]
    resp = agent.ask("E em 2020 por mês?", history=history)

    assert resp.needs_clarification is False
    assert resp.row_count == 2
    assert resp.datasets_used == ("br-dwgd",)
    assert len(resp.attempts) == 1
    assert resp.attempts[0].error is None
    assert "2019" in llm.plan_prompts[0]
    assert "Varginha/MG" in llm.plan_prompts[0]


def test_agent_clarification_skips_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def _must_not_run(*args, **kwargs):
        raise AssertionError("O banco não deve ser consultado quando needs_clarification=True")

    monkeypatch.setattr("text2clima.agent.execute_readonly_query", _must_not_run)

    plan = SQLPlan(
        needs_clarification=True,
        clarification_question="Você se refere a Bonito/BA ou Bonito/MS?",
    )
    llm = FakeLLMClient([plan])
    agent = Text2ClimaAgent(
        engine=create_engine("sqlite:///:memory:"),
        llm=llm,
        catalog=_fake_catalog(),
        municipality_index=_fake_mun_index(),
    )
    resp = agent.ask("Qual foi a temperatura em Bonito em 2020?")

    assert resp.needs_clarification is True
    assert "Bonito/BA" in resp.answer
    assert resp.sql is None
    assert resp.dataframe is None


def test_agent_auto_repairs_sql_guard_violation(monkeypatch: pytest.MonkeyPatch) -> None:
    df_result = pd.DataFrame({"pr_total_mm": [1320.0]})
    fake_exec = QueryExecution(
        sql="SELECT SUM(pr_mm) ...",
        dataframe=df_result,
        row_count=1,
        truncated=False,
        elapsed_ms=3.5,
        columns=("pr_total_mm",),
    )
    monkeypatch.setattr("text2clima.agent.execute_readonly_query", lambda *a, **kw: fake_exec)

    # Tentativa 1 esquece dataset_codigo (bloqueada pelo SQLGuard); Tentativa 2 corrige
    bad_plan = SQLPlan(
        sql="SELECT SUM(pr_mm) AS pr_total_mm FROM vw_clima_municipal WHERE codigo_ibge = 3170701",
        datasets_used=["br-dwgd"],
    )
    fixed_plan = SQLPlan(
        sql=(
            "SELECT SUM(pr_mm) AS pr_total_mm FROM vw_clima_municipal "
            "WHERE dataset_codigo = 'br-dwgd' AND codigo_ibge = 3170701"
        ),
        datasets_used=["br-dwgd"],
    )
    llm = FakeLLMClient([bad_plan, fixed_plan], synthesis="Precipitação total: 1320 mm.")
    agent = Text2ClimaAgent(
        engine=create_engine("sqlite:///:memory:"),
        llm=llm,
        catalog=_fake_catalog(),
        municipality_index=_fake_mun_index(),
        limits=AgentLimits(max_sql_retries=2),
    )

    resp = agent.ask("Chuva total em Varginha/MG")
    assert resp.needs_clarification is False
    assert len(resp.attempts) == 2
    assert resp.attempts[0].error is not None
    assert "SQLGuardError" in resp.attempts[0].error
    assert resp.attempts[1].error is None
    assert "Tentativa anterior (#1) falhou" in llm.plan_prompts[1]


def test_agent_auto_repairs_postgres_error_and_stops_at_max_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _always_fail(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("column foo does not exist"))

    monkeypatch.setattr("text2clima.agent.execute_readonly_query", _always_fail)

    plan = SQLPlan(
        sql="SELECT foo FROM vw_clima_municipal WHERE dataset_codigo = 'br-dwgd'",
        datasets_used=["br-dwgd"],
    )
    llm = FakeLLMClient([plan, plan])
    agent = Text2ClimaAgent(
        engine=create_engine("sqlite:///:memory:"),
        llm=llm,
        catalog=_fake_catalog(),
        municipality_index=_fake_mun_index(),
        limits=AgentLimits(max_sql_retries=1),
    )

    resp = agent.ask("Teste de erro PostgreSQL")
    assert len(resp.attempts) == 2
    assert resp.dataframe is None
    assert "erro ao executar" in resp.answer.lower()
