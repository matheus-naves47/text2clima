"""Interface Streamlit do Text2Clima — chat conversacional, gráficos e exportação auditável."""

from __future__ import annotations

import io
from typing import Any

import pandas as pd
import streamlit as st
from sqlalchemy import Engine

from text2clima import __version__
from text2clima.agent import Text2ClimaAgent
from text2clima.catalog import CatalogSnapshot, load_catalog
from text2clima.charts import build_chart
from text2clima.config import (
    DbMode,
    get_agent_limits,
    get_database_config,
    get_gemini_config,
    resolve_db_mode,
)
from text2clima.db import create_db_engine
from text2clima.llm import GeminiClient
from text2clima.resolver import MunicipalityIndex
from text2clima.schemas import AgentResponse, ConversationTurn

EXAMPLE_QUESTIONS: dict[str, list[str]] = {
    "full": [
        "Qual foi a precipitação mensal em Varginha/MG em 2020?",
        (
            "Compare a temperatura máxima média anual de Londrina/PR "
            "entre BR-DWGD e CMIP6 de 2000 a 2014."
        ),
        "Quais foram os 10 municípios de Minas Gerais com maior temperatura máxima média em 2023?",
        "Qual foi a temperatura média no inverno de 2022 em Bonito?",
    ],
    "sample": [
        "Qual foi a precipitação acumulada em Varginha/MG em 1961?",
        "Compare a temperatura máxima média de Londrina/PR em 1961 entre os datasets carregados.",
        "Qual foi a temperatura média em Goiânia/GO em 2024?",
        "Qual foi a chuva em Bonito em 1961?",
    ],
}


@st.cache_resource(show_spinner="Conectando ao PostgreSQL e carregando catálogo...")
def _get_engine(mode: DbMode) -> Engine:
    cfg = get_database_config(mode=mode)
    return create_db_engine(cfg)


@st.cache_resource(show_spinner="Carregando catálogo e índice IBGE...")
def _get_agent_bundle(
    mode: DbMode,
    refresh_nonce: int,
) -> tuple[Text2ClimaAgent, CatalogSnapshot]:
    _ = refresh_nonce
    engine = _get_engine(mode)
    catalog = load_catalog(engine)
    mun_index = MunicipalityIndex.from_engine(engine)
    llm = GeminiClient(get_gemini_config(require_api_key=True))
    agent = Text2ClimaAgent(
        engine=engine,
        llm=llm,
        catalog=catalog,
        municipality_index=mun_index,
        limits=get_agent_limits(),
    )
    return agent, catalog


def _df_to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")


def _df_to_parquet_bytes(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return buf.getvalue()


def _render_assistant_payload(msg: dict[str, Any], msg_idx: int) -> None:
    st.markdown(msg["content"])

    warnings: list[str] = msg.get("warnings") or []
    for warn in warnings:
        st.warning(warn)

    df: pd.DataFrame | None = msg.get("dataframe")
    chart_spec = msg.get("chart_spec")

    if df is not None and not df.empty:
        chart = build_chart(df, chart_spec)
        if chart is not None:
            st.altair_chart(chart, width="stretch")

        st.dataframe(df, width="stretch", hide_index=True)

        col_csv, col_pq, _ = st.columns([1, 1, 3])
        with col_csv:
            st.download_button(
                label="Baixar CSV",
                data=_df_to_csv_bytes(df),
                file_name=f"text2clima_resultado_{msg_idx}.csv",
                mime="text/csv",
                key=f"dl_csv_{msg_idx}",
            )
        with col_pq:
            st.download_button(
                label="Baixar Parquet",
                data=_df_to_parquet_bytes(df),
                file_name=f"text2clima_resultado_{msg_idx}.parquet",
                mime="application/octet-stream",
                key=f"dl_pq_{msg_idx}",
            )

    sql: str | None = msg.get("sql")
    attempts = msg.get("attempts") or []
    if sql or attempts:
        with st.expander("🔍 Auditoria Técnica"):
            meta_cols = st.columns(3)
            meta_cols[0].metric("Linhas", msg.get("row_count", 0))
            meta_cols[1].metric("Tempo total", f"{msg.get('elapsed_ms', 0.0):.0f} ms")
            meta_cols[2].metric("Tentativas SQL", len(attempts) or 1)

            datasets_used = msg.get("datasets_used") or ()
            if datasets_used:
                st.caption(f"**Datasets consultados:** `{', '.join(datasets_used)}`")
            if msg.get("reasoning"):
                st.caption(f"**Raciocínio do plano:** {msg['reasoning']}")
            if sql:
                st.code(sql, language="sql")
            if len(attempts) > 1:
                st.markdown("**Histórico de tentativas (autocorreção):**")
                for att in attempts:
                    status = "OK" if att.error is None else f"Erro: {att.error}"
                    st.caption(f"Tentativa {att.attempt_number}: {status}")


def _build_conversation_turns(messages: list[dict[str, Any]]) -> list[ConversationTurn]:
    turns: list[ConversationTurn] = []
    pending_question: str | None = None
    for msg in messages:
        if msg["role"] == "user":
            pending_question = msg["content"]
        elif msg["role"] == "assistant" and pending_question is not None:
            turns.append(
                ConversationTurn(
                    question=pending_question,
                    answer=msg["content"],
                    sql=msg.get("sql"),
                    datasets_used=tuple(msg.get("datasets_used") or ()),
                    row_count=int(msg.get("row_count", 0)),
                    needs_clarification=bool(msg.get("needs_clarification", False)),
                )
            )
            pending_question = None
    return turns


def _reset_conversation() -> None:
    st.session_state.messages = [
        {
            "role": "assistant",
            "content": (
                "Olá! Pergunte em linguagem natural sobre séries climáticas municipais do Brasil "
                "(**BR-DWGD** observacional e **CMIP6 Historical**). Você também pode comparar "
                "fontes, fazer perguntas de acompanhamento e baixar resultados em CSV ou Parquet."
            ),
        }
    ]


def main() -> None:
    st.set_page_config(
        page_title="Text2Clima — Consultas Climáticas em Linguagem Natural",
        page_icon="🌦️",
        layout="wide",
    )

    if "db_mode" not in st.session_state:
        st.session_state.db_mode = resolve_db_mode()
    if "catalog_nonce" not in st.session_state:
        st.session_state.catalog_nonce = 0
    if "messages" not in st.session_state:
        _reset_conversation()
    if "queued_question" not in st.session_state:
        st.session_state.queued_question = None

    with st.sidebar:
        st.header("🌦️ Text2Clima")
        st.caption(f"v{__version__} • Integrado ao `climate-database-sql`")

        selected_mode: DbMode = st.radio(
            "Base PostgreSQL",
            options=["full", "sample"],
            index=0 if st.session_state.db_mode == "full" else 1,
            format_func=lambda m: (
                "Completa (climate_db)" if m == "full" else "Amostra (climate_db_sample)"
            ),
        )
        if selected_mode != st.session_state.db_mode:
            st.session_state.db_mode = selected_mode
            _reset_conversation()
            st.rerun()

        col_new, col_ref = st.columns(2)
        if col_new.button("Nova conversa", width="stretch"):
            _reset_conversation()
            st.rerun()
        if col_ref.button("Atualizar catálogo", width="stretch"):
            st.session_state.catalog_nonce += 1
            st.rerun()

        st.divider()

    try:
        agent, catalog = _get_agent_bundle(
            st.session_state.db_mode,
            st.session_state.catalog_nonce,
        )
    except Exception as exc:
        st.error(
            f"Não foi possível inicializar o Text2Clima no modo `{st.session_state.db_mode}`: {exc}"
        )
        st.info(
            "Verifique as credenciais PostgreSQL (`POSTGRES_PASSWORD`, `PGDATABASE`) e "
            "`GEMINI_API_KEY` no arquivo `.env` ou execute `text2clima check` no terminal."
        )
        return

    with st.sidebar:
        st.subheader("Catálogo Carregado")
        st.caption(
            f"Banco `{catalog.database_name}` • {catalog.uf_count} UFs • "
            f"{catalog.municipio_count:,} municípios".replace(",", ".")
        )
        for ds in catalog.loaded_datasets:
            vars_str = ", ".join(ds.variables) if ds.variables else "—"
            period = f"{ds.data_inicio} a {ds.data_fim}" if ds.data_inicio and ds.data_fim else "—"
            st.markdown(
                f"**`{ds.codigo}`**  \n"
                f"Período: `{period}`  \n"
                f"Variáveis: `{vars_str}`"
            )

        if catalog.cataloged_only_datasets:
            with st.expander(
                f"Catalogados sob demanda ({len(catalog.cataloged_only_datasets)})"
            ):
                for ds in catalog.cataloged_only_datasets:
                    st.caption(f"• `{ds.codigo}` ({ds.modelo_climatico or ds.nome})")

        st.divider()
        st.subheader("Exemplos rápidos")
        for idx, example in enumerate(EXAMPLE_QUESTIONS[st.session_state.db_mode]):
            if st.button(example, key=f"ex_{idx}", width="stretch"):
                st.session_state.queued_question = example
                st.rerun()

    st.title("🌦️ Text2Clima")
    st.caption(
        "Consultas em linguagem natural com geração auditável de SQL (`SELECT` somente leitura), "
        "visualização interativa e exportação de séries climáticas municipais do Brasil."
    )

    for idx, msg in enumerate(st.session_state.messages):
        with st.chat_message(msg["role"]):
            if msg["role"] == "assistant":
                _render_assistant_payload(msg, idx)
            else:
                st.markdown(msg["content"])

    user_input = st.chat_input(
        "Ex.: Qual foi a precipitação acumulada em Varginha/MG em 2020?"
    )
    question = st.session_state.queued_question or user_input
    st.session_state.queued_question = None

    if question:
        with st.chat_message("user"):
            st.markdown(question)

        history_turns = _build_conversation_turns(st.session_state.messages)
        st.session_state.messages.append({"role": "user", "content": question})

        with st.chat_message("assistant"):
            with st.spinner("Planejando SQL, validando segurança e consultando o PostgreSQL..."):
                try:
                    response: AgentResponse = agent.ask(question, history=history_turns)
                    assistant_msg: dict[str, Any] = {
                        "role": "assistant",
                        "content": response.answer,
                        "sql": response.sql,
                        "dataframe": response.dataframe,
                        "chart_spec": response.chart_spec,
                        "datasets_used": response.datasets_used,
                        "needs_clarification": response.needs_clarification,
                        "reasoning": response.reasoning,
                        "elapsed_ms": response.elapsed_ms,
                        "row_count": response.row_count,
                        "truncated": response.truncated,
                        "attempts": response.attempts,
                        "warnings": response.warnings,
                    }
                    _render_assistant_payload(assistant_msg, len(st.session_state.messages))
                    st.session_state.messages.append(assistant_msg)
                except Exception as exc:
                    st.error(f"Ocorreu um erro inesperado ao processar a consulta: {exc}")


if __name__ == "__main__":
    main()
