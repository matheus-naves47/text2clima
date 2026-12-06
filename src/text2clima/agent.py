"""Orquestrador Text-to-SQL white-box com memória conversacional, guardrails e autocorreção."""

from __future__ import annotations

import time
from collections.abc import Sequence

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from text2clima.catalog import CatalogSnapshot, load_catalog
from text2clima.config import AgentLimits
from text2clima.db import QueryExecution, execute_readonly_query
from text2clima.llm import LLMClient
from text2clima.prompts import (
    build_repair_prompt,
    build_sql_system_prompt,
    build_sql_user_prompt,
    build_synthesis_prompt,
)
from text2clima.resolver import MunicipalityIndex, _detect_ufs, normalize_name
from text2clima.schemas import AgentResponse, ConversationTurn, QueryAttempt, SQLPlan
from text2clima.sql_guard import SQLGuardError, validate_and_prepare_sql


class Text2ClimaAgent:
    """Agente conversacional auditável para consulta de séries climáticas municipais."""

    def __init__(
        self,
        *,
        engine: Engine,
        llm: LLMClient,
        catalog: CatalogSnapshot | None = None,
        municipality_index: MunicipalityIndex | None = None,
        limits: AgentLimits | None = None,
    ) -> None:
        self._engine = engine
        self._llm = llm
        self._limits = limits or AgentLimits()
        self._catalog = catalog or load_catalog(engine)
        self._municipality_index = municipality_index or MunicipalityIndex.from_engine(engine)
        self._system_prompt = build_sql_system_prompt(self._catalog)

    @property
    def catalog(self) -> CatalogSnapshot:
        return self._catalog

    @property
    def municipality_index(self) -> MunicipalityIndex:
        return self._municipality_index

    @property
    def limits(self) -> AgentLimits:
        return self._limits

    def refresh_catalog(self) -> CatalogSnapshot:
        self._catalog = load_catalog(self._engine)
        self._system_prompt = build_sql_system_prompt(self._catalog)
        return self._catalog

    def _infer_recent_ufs(self, history: Sequence[ConversationTurn]) -> list[str]:
        """Recupera UFs mencionadas no turno imediatamente anterior para ajudar follow-ups."""
        if not history:
            return []
        last = history[-1]
        if last.needs_clarification:
            return []
        return _detect_ufs(last.question, normalize_name(last.question))

    def ask(
        self,
        question: str,
        *,
        history: Sequence[ConversationTurn] = (),
    ) -> AgentResponse:
        started_total = time.perf_counter()
        cleaned_question = question.strip()
        if not cleaned_question:
            return AgentResponse(
                answer="Por favor, digite uma pergunta sobre os dados climáticos.",
                needs_clarification=True,
            )

        fallback_ufs = self._infer_recent_ufs(history)
        resolution = self._municipality_index.resolve_question(
            cleaned_question,
            fallback_ufs=fallback_ufs,
        )

        base_user_prompt = build_sql_user_prompt(
            cleaned_question,
            resolution=resolution,
            history=history,
            max_history_turns=self._limits.max_history_turns,
        )

        attempts: list[QueryAttempt] = []
        warnings: list[str] = []
        max_attempts = 1 + self._limits.max_sql_retries
        current_prompt = base_user_prompt
        plan: SQLPlan | None = None
        execution: QueryExecution | None = None

        for attempt_idx in range(1, max_attempts + 1):
            plan = self._llm.generate_sql_plan(
                system_prompt=self._system_prompt,
                user_prompt=current_prompt,
            )

            if plan.needs_clarification or not (plan.sql and plan.sql.strip()):
                clarification = (
                    plan.clarification_question
                    or "Preciso de mais detalhes para montar a consulta climática. "
                    "Poderia especificar o município (com UF), o período ou o dataset desejado?"
                )
                return AgentResponse(
                    answer=clarification,
                    needs_clarification=True,
                    datasets_used=tuple(plan.datasets_used),
                    reasoning=plan.reasoning,
                    elapsed_ms=round((time.perf_counter() - started_total) * 1000.0, 2),
                    attempts=attempts,
                    warnings=warnings,
                )

            raw_sql = plan.sql.strip()
            try:
                guarded = validate_and_prepare_sql(
                    raw_sql,
                    max_rows=self._limits.max_rows,
                )
            except SQLGuardError as exc:
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_idx,
                        sql=raw_sql,
                        error=f"SQLGuardError: {exc}",
                    )
                )
                if attempt_idx < max_attempts:
                    current_prompt = build_repair_prompt(
                        base_user_prompt,
                        failed_sql=raw_sql,
                        error_message=str(exc),
                        attempt_number=attempt_idx,
                    )
                    continue
                return AgentResponse(
                    answer=(
                        "Não foi possível gerar uma consulta SQL segura após "
                        f"{attempt_idx} tentativa(s). Motivo: {exc}"
                    ),
                    sql=raw_sql,
                    datasets_used=tuple(plan.datasets_used),
                    reasoning=plan.reasoning,
                    elapsed_ms=round((time.perf_counter() - started_total) * 1000.0, 2),
                    attempts=attempts,
                    warnings=warnings,
                )

            if guarded.warnings:
                warnings.extend(guarded.warnings)

            try:
                execution = execute_readonly_query(
                    self._engine,
                    guarded.sql,
                    timeout_ms=self._limits.statement_timeout_ms,
                    max_rows=self._limits.max_rows,
                )
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_idx,
                        sql=guarded.sql,
                        error=None,
                        elapsed_ms=execution.elapsed_ms,
                    )
                )
                break
            except SQLAlchemyError as exc:
                err_msg = str(getattr(exc, "orig", exc)).strip()
                attempts.append(
                    QueryAttempt(
                        attempt_number=attempt_idx,
                        sql=guarded.sql,
                        error=f"PostgreSQL: {err_msg}",
                    )
                )
                if attempt_idx < max_attempts:
                    current_prompt = build_repair_prompt(
                        base_user_prompt,
                        failed_sql=guarded.sql,
                        error_message=err_msg,
                        attempt_number=attempt_idx,
                    )
                    continue
                return AgentResponse(
                    answer=(
                        "Ocorreu um erro ao executar a consulta no PostgreSQL após "
                        f"{attempt_idx} tentativa(s). Abra a auditoria técnica para conferir o SQL "
                        "e tente reformular a pergunta."
                    ),
                    sql=guarded.sql,
                    datasets_used=tuple(plan.datasets_used),
                    reasoning=plan.reasoning,
                    elapsed_ms=round((time.perf_counter() - started_total) * 1000.0, 2),
                    attempts=attempts,
                    warnings=warnings,
                )

        assert plan is not None and execution is not None

        if execution.truncated:
            warnings.append(
                f"Resultado truncado no limite operacional de {self._limits.max_rows} linhas."
            )

        synthesis_prompt = build_synthesis_prompt(
            cleaned_question,
            sql=execution.sql,
            dataframe=execution.dataframe,
            datasets_used=plan.datasets_used,
            truncated=execution.truncated,
            warnings=warnings,
            sample_rows=self._limits.synthesis_sample_rows,
        )
        answer = self._llm.synthesize_answer(prompt=synthesis_prompt)

        return AgentResponse(
            answer=answer,
            sql=execution.sql,
            dataframe=execution.dataframe,
            chart_spec=plan.chart_spec,
            datasets_used=tuple(plan.datasets_used),
            needs_clarification=False,
            reasoning=plan.reasoning,
            elapsed_ms=round((time.perf_counter() - started_total) * 1000.0, 2),
            row_count=execution.row_count,
            truncated=execution.truncated,
            attempts=attempts,
            warnings=warnings,
        )
