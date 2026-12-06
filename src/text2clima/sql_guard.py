"""Validação estrita de SQL (AST sqlglot) para consultas read-only e seguras."""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from text2clima.config import ALLOWED_RELATIONS, CLIMATE_FACT_RELATIONS


class SQLGuardError(ValueError):
    """Erro levantado quando o SQL gerado viola regras de segurança ou domínio."""


@dataclass(frozen=True)
class GuardedSQL:
    sql: str
    referenced_tables: tuple[str, ...]
    limit_injected: bool
    warnings: tuple[str, ...] = ()


_FORBIDDEN_NODE_NAMES: tuple[str, ...] = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "Command",
    "Copy",
    "Grant",
    "Revoke",
    "Lock",
    "Merge",
    "Set",
    "Pragma",
    "Transaction",
    "Commit",
    "Rollback",
    "Use",
    "TruncateTable",
    "Into",
)

_FORBIDDEN_NODE_TYPES: tuple[type[exp.Expression], ...] = tuple(
    node_cls
    for name in _FORBIDDEN_NODE_NAMES
    if (node_cls := getattr(exp, name, None)) is not None
)

_FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_sleep",
        "pg_write_file",
        "lo_import",
        "lo_export",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "set_config",
    }
)

_DATASET_COLUMN_NAMES: frozenset[str] = frozenset(
    {
        "dataset_codigo",
        "id_dataset",
        "modelo_climatico",
    }
)

_FENCE_RE = re.compile(r"^```(?:sql)?\s*|\s*```$", re.IGNORECASE)


def clean_sql_text(raw_sql: str) -> str:
    """Remove cercas Markdown e espaços excedentes."""
    cleaned = _FENCE_RE.sub("", raw_sql.strip()).strip()
    return cleaned.rstrip(";").strip()


def _is_pure_ungrouped_aggregate(query: exp.Query) -> bool:
    """Identifica agregações escalares sem GROUP BY (ex.: SELECT AVG(pr_mm) FROM ...)."""
    if not isinstance(query, exp.Select):
        return False
    if query.args.get("group") is not None:
        return False
    if not query.expressions:
        return False
    has_agg = any(
        isinstance(node, exp.AggFunc)
        for expr in query.expressions
        for node in expr.walk()
    )
    if not has_agg:
        return False
    # Garante que nenhuma expressão projetada seleciona colunas fora de agregação
    for expr in query.expressions:
        if isinstance(expr, exp.Star):
            return False
    return True


def _has_dataset_scoping(root: exp.Expression, referenced_tables: set[str]) -> bool:
    """Verifica se a consulta filtra ou agrupa por dataset ao acessar fatos climáticos."""
    dataset_cols = set(_DATASET_COLUMN_NAMES)
    if "dataset_climatico" in referenced_tables:
        dataset_cols.add("codigo")

    # 1. Filtro em WHERE / HAVING / JOIN ON ou agrupamento em GROUP BY
    scoping_clauses = (exp.Where, exp.Group, exp.Having, exp.Join)
    for clause_type in scoping_clauses:
        for clause in root.find_all(clause_type):
            for col in clause.find_all(exp.Column):
                if col.name.lower() in dataset_cols:
                    return True

    # 2. Projeção DISTINCT sobre colunas de dataset (ex.: SELECT DISTINCT dataset_codigo ...)
    for sel in root.find_all(exp.Select):
        if sel.args.get("distinct") is not None:
            for col in sel.expressions:
                if any(
                    c.name.lower() in dataset_cols
                    for c in col.find_all(exp.Column)
                ):
                    return True

    return False


def validate_and_prepare_sql(
    raw_sql: str,
    *,
    max_rows: int = 5_000,
    allowed_relations: frozenset[str] = ALLOWED_RELATIONS,
    require_dataset_filter: bool = True,
) -> GuardedSQL:
    """Valida segurança, allowlist, isolamento de datasets e limite de linhas."""
    cleaned = clean_sql_text(raw_sql)
    if not cleaned:
        raise SQLGuardError("A consulta SQL está vazia.")

    try:
        parsed = sqlglot.parse(cleaned, read="postgres")
    except ParseError as exc:
        raise SQLGuardError(f"Erro de sintaxe SQL ao analisar a consulta: {exc}") from exc

    statements = [stmt for stmt in parsed if stmt is not None]
    if len(statements) != 1:
        raise SQLGuardError(
            "Apenas uma única consulta SQL por vez é permitida (múltiplos statements bloqueados)."
        )

    stmt = statements[0]
    if not isinstance(stmt, exp.Query):
        raise SQLGuardError(
            f"Apenas consultas SELECT/WITH somente leitura são permitidas (recebido: {stmt.key})."
        )

    if isinstance(stmt, exp.Select) and stmt.args.get("into") is not None:
        raise SQLGuardError("Cláusula SELECT INTO não é permitida em modo somente leitura.")

    # Verificação de nós e funções proibidas em toda a árvore AST
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_NODE_TYPES):
            raise SQLGuardError(
                f"Operação SQL não permitida em modo somente leitura: {node.key.upper()}."
            )
        if isinstance(node, exp.Anonymous):
            fn_name = node.name.lower()
            if fn_name in _FORBIDDEN_FUNCTIONS or fn_name.startswith("pg_"):
                raise SQLGuardError(f"Função administrativa/perigosa bloqueada: {fn_name}.")
        elif isinstance(node, exp.Func):
            fn_name = node.sql_name().lower()
            if fn_name in _FORBIDDEN_FUNCTIONS:
                raise SQLGuardError(f"Função administrativa/perigosa bloqueada: {fn_name}.")

    # Coleta nomes de CTEs para não confundi-los com tabelas físicas
    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE) if cte.alias_or_name}

    referenced: list[str] = []
    seen_tables: set[str] = set()
    for tbl in stmt.find_all(exp.Table):
        schema_name = (tbl.db or "").lower()
        table_name = (tbl.name or "").lower()
        if not table_name:
            continue
        if schema_name and schema_name != "public":
            raise SQLGuardError(
                f"Acesso ao schema '{schema_name}' não é permitido. Utilize apenas o schema public."
            )
        if table_name in cte_names:
            continue
        if table_name not in allowed_relations:
            allowed_str = ", ".join(sorted(allowed_relations))
            raise SQLGuardError(
                f"Tabela ou view '{table_name}' não permitida. Relações autorizadas: {allowed_str}."
            )
        if table_name not in seen_tables:
            seen_tables.add(table_name)
            referenced.append(table_name)

    # Impede mistura inadvertida de observacional (BR-DWGD) com modelos CMIP6
    if require_dataset_filter and (seen_tables & CLIMATE_FACT_RELATIONS):
        if not _has_dataset_scoping(stmt, seen_tables):
            raise SQLGuardError(
                "A consulta acessa dados climáticos sem filtrar nem agrupar por dataset "
                "(dataset_codigo / id_dataset / modelo_climatico). "
                "Filtre explicitamente (ex.: dataset_codigo = 'br-dwgd') ou agrupe por "
                "dataset_codigo para evitar misturar BR-DWGD com simulações CMIP6."
            )

    warnings: list[str] = []
    limit_injected = False
    limit_node = stmt.args.get("limit")

    if limit_node is not None:
        limit_expr = limit_node.expression
        if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
            requested_limit = int(limit_expr.this)
            if requested_limit > max_rows:
                stmt.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
                warnings.append(
                    f"LIMIT reduzido automaticamente de {requested_limit} para {max_rows} linhas."
                )
    elif not _is_pure_ungrouped_aggregate(stmt):
        stmt = stmt.limit(max_rows)
        limit_injected = True

    rendered_sql = stmt.sql(dialect="postgres")
    return GuardedSQL(
        sql=rendered_sql,
        referenced_tables=tuple(referenced),
        limit_injected=limit_injected,
        warnings=tuple(warnings),
    )
