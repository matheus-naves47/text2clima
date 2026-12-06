"""CLI oficial `text2clima`: verificação, catálogo, consulta, UI e avaliação de benchmark."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from text2clima import __version__
from text2clima.agent import Text2ClimaAgent
from text2clima.catalog import load_catalog
from text2clima.config import (
    EVAL_DIR,
    DbMode,
    get_agent_limits,
    get_database_config,
    get_gemini_config,
)
from text2clima.db import check_connection, create_db_engine
from text2clima.llm import GeminiClient
from text2clima.schemas import ConversationTurn


def _cmd_check(args: argparse.Namespace) -> int:
    db_cfg = get_database_config(mode=args.mode)
    engine = create_db_engine(db_cfg)
    try:
        info = check_connection(engine)
        catalog = load_catalog(engine)
    finally:
        engine.dispose()

    print(f"Text2Clima v{__version__}")
    print(f"[OK] PostgreSQL conectado: database={info['database']} | user={info['user']}")
    print(
        f"[OK] Dimensões IBGE: {catalog.uf_count} UFs, {catalog.municipio_count} municípios"
    )
    print(
        f"[OK] Datasets carregados: {len(catalog.loaded_datasets)} / {len(catalog.datasets)} "
        f"(padrão: {catalog.default_dataset_code})"
    )
    for ds in catalog.loaded_datasets:
        print(
            f"     - {ds.codigo}: {ds.data_inicio} a {ds.data_fim} "
            f"| vars={list(ds.variables)} | arquivos_log={ds.loaded_files}"
        )

    if not args.skip_gemini:
        gem_cfg = get_gemini_config(require_api_key=True)
        client = GeminiClient(gem_cfg)
        models = client.list_available_models()
        target_present = any(
            m == gem_cfg.model or m.endswith(f"/{gem_cfg.model}") for m in models
        )
        status = "encontrado" if target_present else "não listado exatamente (verifique nome)"
        print(
            f"[OK] Gemini API acessível ({len(models)} modelos listados) | "
            f"GEMINI_MODEL='{gem_cfg.model}' ({status})"
        )
    return 0


def _cmd_catalog(args: argparse.Namespace) -> int:
    db_cfg = get_database_config(mode=args.mode)
    engine = create_db_engine(db_cfg)
    try:
        catalog = load_catalog(engine)
    finally:
        engine.dispose()

    print(
        f"Banco: {catalog.database_name} "
        f"({catalog.uf_count} UFs, {catalog.municipio_count} municípios)"
    )
    print("-" * 92)
    print(f"{'DATASET':<34} {'STATUS':<12} {'PERIODO':<23} {'VARIAVEIS'}")
    print("-" * 92)
    for ds in catalog.datasets:
        status = "CARREGADO" if ds.is_loaded else "CATALOGADO"
        period = f"{ds.data_inicio}..{ds.data_fim}" if ds.data_inicio and ds.data_fim else "-"
        vars_str = ", ".join(ds.variables) if ds.variables else "-"
        print(f"{ds.codigo:<34} {status:<12} {period:<23} {vars_str}")
    return 0


def _cmd_ask(args: argparse.Namespace) -> int:
    db_cfg = get_database_config(mode=args.mode)
    gem_cfg = get_gemini_config(require_api_key=True)
    limits = get_agent_limits()

    engine = create_db_engine(db_cfg)
    try:
        agent = Text2ClimaAgent(
            engine=engine,
            llm=GeminiClient(gem_cfg),
            limits=limits,
        )
        response = agent.ask(args.question)
    finally:
        engine.dispose()

    print(response.answer)
    if args.show_sql and response.sql:
        print("\n--- SQL Executado ---")
        print(response.sql)
    if response.dataframe is not None and not response.dataframe.empty:
        print(f"\n--- Tabela ({response.row_count} linhas | {response.elapsed_ms:.1f} ms) ---")
        print(response.dataframe.head(args.max_preview).to_string(index=False))
    if response.warnings:
        print("\nAvisos:", "; ".join(response.warnings))
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    app_path = Path(__file__).resolve().parent / "ui" / "app.py"
    env = os.environ.copy()
    if args.mode:
        env["TEXT2CLIMA_DB_MODE"] = args.mode
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app_path),
        "--server.port",
        str(args.port),
    ]
    return subprocess.call(cmd, env=env)


def _evaluate_case(
    agent: Text2ClimaAgent,
    case: dict[str, Any],
) -> tuple[bool, str, float]:
    history: list[ConversationTurn] = []
    questions: list[str] = (
        list(case["turns"]) if "turns" in case else [str(case["question"])]
    )

    last_resp = None
    total_ms = 0.0
    for q in questions:
        last_resp = agent.ask(q, history=history)
        total_ms += last_resp.elapsed_ms
        history.append(
            ConversationTurn(
                question=q,
                answer=last_resp.answer,
                sql=last_resp.sql,
                datasets_used=last_resp.datasets_used,
                row_count=last_resp.row_count,
                needs_clarification=last_resp.needs_clarification,
            )
        )

    assert last_resp is not None
    expect_clarification = bool(case.get("expect_clarification", False))
    if expect_clarification:
        ok = last_resp.needs_clarification
        detail = (
            "clarificação solicitada"
            if ok
            else f"esperava clarificação, executou SQL: {last_resp.sql}"
        )
        return ok, detail, total_ms

    if last_resp.needs_clarification:
        return False, f"pediu clarificação inesperada: {last_resp.answer[:120]}", total_ms
    if not last_resp.sql or last_resp.dataframe is None:
        err = last_resp.attempts[-1].error if last_resp.attempts else "sem SQL"
        return False, f"falha na execução SQL: {err}", total_ms

    expected_datasets = set(case.get("expected_datasets", []))
    if expected_datasets:
        sql_lower = last_resp.sql.lower()
        found = set(last_resp.datasets_used) | {
            ds for ds in expected_datasets if ds.lower() in sql_lower
        }
        missing = expected_datasets - found
        if missing:
            return False, f"datasets esperados ausentes: {sorted(missing)}", total_ms

    min_rows = case.get("min_rows")
    if min_rows is not None and last_resp.row_count < int(min_rows):
        return False, f"esperava >= {min_rows} linhas, retornou {last_resp.row_count}", total_ms

    max_rows_expected = case.get("max_rows_expected")
    if max_rows_expected is not None and last_resp.row_count > int(max_rows_expected):
        return (
            False,
            f"esperava <= {max_rows_expected} linhas, retornou {last_resp.row_count}",
            total_ms,
        )

    return True, f"OK ({last_resp.row_count} linhas, {len(last_resp.attempts)} tent.)", total_ms


def _cmd_eval(args: argparse.Namespace) -> int:
    eval_path = Path(args.file)
    data = yaml.safe_load(eval_path.read_text(encoding="utf-8"))
    all_cases: list[dict[str, Any]] = data.get("cases", [])

    db_cfg = get_database_config(mode=args.mode)
    mode: DbMode = db_cfg.mode
    cases = [c for c in all_cases if mode in c.get("modes", ["full"])]
    if args.limit is not None:
        cases = cases[: args.limit]

    if not cases:
        print(f"Nenhum caso aplicável ao modo '{mode}' em {eval_path}.")
        return 1

    gem_cfg = get_gemini_config(require_api_key=True)
    limits = get_agent_limits()

    engine = create_db_engine(db_cfg)
    passed = 0
    total_ms = 0.0
    try:
        agent = Text2ClimaAgent(engine=engine, llm=GeminiClient(gem_cfg), limits=limits)
        print(
            f"Executando {len(cases)} casos de avaliação "
            f"(modo={mode}, modelo={gem_cfg.model})...\n"
        )
        for idx, case in enumerate(cases, start=1):
            cid = case.get("id", f"case_{idx}")
            ok, detail, elapsed = _evaluate_case(agent, case)
            total_ms += elapsed
            if ok:
                passed += 1
            tag = "PASS" if ok else "FAIL"
            print(f"[{tag}] {cid:<28} | {elapsed:7.1f} ms | {detail}")
    finally:
        engine.dispose()

    rate = (passed / len(cases)) * 100.0
    avg_ms = total_ms / len(cases)
    print("-" * 80)
    print(f"Resultado: {passed}/{len(cases)} ({rate:.1f}%) | Tempo médio: {avg_ms:.1f} ms")
    return 0 if passed == len(cases) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="text2clima",
        description="CLI do Text2Clima — agente Text-to-SQL para dados climáticos municipais.",
    )
    parser.add_argument("--version", action="version", version=f"text2clima {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Verifica PostgreSQL, catálogo e API Gemini.")
    p_check.add_argument("--mode", choices=["sample", "full"], default=None)
    p_check.add_argument("--skip-gemini", action="store_true", help="Valida apenas o PostgreSQL.")
    p_check.set_defaults(func=_cmd_check)

    p_cat = sub.add_parser("catalog", help="Lista datasets carregados e catalogados no banco.")
    p_cat.add_argument("--mode", choices=["sample", "full"], default=None)
    p_cat.set_defaults(func=_cmd_catalog)

    p_ask = sub.add_parser("ask", help="Executa uma pergunta em linguagem natural.")
    p_ask.add_argument("question", help="Pergunta em português sobre dados climáticos.")
    p_ask.add_argument("--mode", choices=["sample", "full"], default=None)
    p_ask.add_argument("--show-sql", action="store_true", help="Exibe a consulta SQL gerada.")
    p_ask.add_argument("--max-preview", type=int, default=20, help="Linhas exibidas da tabela.")
    p_ask.set_defaults(func=_cmd_ask)

    p_ui = sub.add_parser("ui", help="Inicia a interface web Streamlit.")
    p_ui.add_argument("--mode", choices=["sample", "full"], default=None)
    p_ui.add_argument("--port", type=int, default=8501)
    p_ui.set_defaults(func=_cmd_ui)

    p_eval = sub.add_parser("eval", help="Executa benchmark de perguntas Text-to-SQL.")
    p_eval.add_argument("--mode", choices=["sample", "full"], default=None)
    p_eval.add_argument("--file", default=str(EVAL_DIR / "benchmark_questions.yaml"))
    p_eval.add_argument("--limit", type=int, default=None)
    p_eval.set_defaults(func=_cmd_eval)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
