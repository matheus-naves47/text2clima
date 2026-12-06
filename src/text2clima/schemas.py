"""Contratos Pydantic (Structured Outputs do Gemini) e estruturas de resposta do agente."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field


class ChartSpec(BaseModel):
    """Especificação declarativa de gráfico sugerida pelo agente para os dados retornados."""

    chart_type: Literal["none", "line", "bar", "grouped_bar", "scatter"] = Field(
        default="none",
        description="Tipo de gráfico recomendado para o resultado da consulta.",
    )
    x: str | None = Field(default=None, description="Nome exato da coluna para o eixo X.")
    y: str | None = Field(default=None, description="Nome exato da coluna numérica para o eixo Y.")
    color: str | None = Field(
        default=None,
        description=(
            "Nome exato de uma coluna categórica opcional para série/cor "
            "(ex.: dataset_codigo ou uf_sigla)."
        ),
    )
    title: str | None = Field(default=None, description="Título curto e descritivo do gráfico.")
    x_label: str | None = Field(default=None, description="Rótulo do eixo X.")
    y_label: str | None = Field(default=None, description="Rótulo do eixo Y com unidade física.")


class SQLPlan(BaseModel):
    """Saída estruturada do Gemini na etapa de planejamento e geração de SQL."""

    needs_clarification: bool = Field(
        default=False,
        description=(
            "True quando a pergunta for ambígua (ex.: município homônimo sem UF), "
            "pedir variável/dataset indisponível ou não puder ser respondida com o schema."
        ),
    )
    clarification_question: str | None = Field(
        default=None,
        description=(
            "Pergunta objetiva em português para esclarecer a dúvida ou explicar a limitação."
        ),
    )
    sql: str | None = Field(
        default=None,
        description="Query PostgreSQL somente leitura (SELECT/WITH) pronta para execução.",
    )
    datasets_used: list[str] = Field(
        default_factory=list,
        description="Códigos dos datasets consultados (ex.: ['br-dwgd']).",
    )
    reasoning: str = Field(
        default="",
        description="Resumo breve (1-2 frases) das decisões de filtro, agregação e dataset.",
    )
    chart_spec: ChartSpec | None = Field(
        default=None,
        description="Especificação de visualização recomendada quando houver múltiplos pontos.",
    )


@dataclass(frozen=True)
class ConversationTurn:
    question: str
    answer: str
    sql: str | None = None
    datasets_used: tuple[str, ...] = ()
    row_count: int = 0
    needs_clarification: bool = False


@dataclass(frozen=True)
class QueryAttempt:
    attempt_number: int
    sql: str
    error: str | None = None
    elapsed_ms: float = 0.0


@dataclass
class AgentResponse:
    answer: str
    sql: str | None = None
    dataframe: pd.DataFrame | None = None
    chart_spec: ChartSpec | None = None
    datasets_used: tuple[str, ...] = ()
    needs_clarification: bool = False
    reasoning: str = ""
    elapsed_ms: float = 0.0
    row_count: int = 0
    truncated: bool = False
    attempts: list[QueryAttempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
