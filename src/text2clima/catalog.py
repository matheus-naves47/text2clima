"""Introspecção leve e cacheável do catálogo de datasets climáticos no PostgreSQL."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, text

from text2clima.config import DEFAULT_BR_DWGD_VARIABLES


@dataclass(frozen=True)
class DatasetSummary:
    id_dataset: int
    codigo: str
    nome: str
    tipo_fonte: str
    modelo_climatico: str | None
    cenario: str
    resolucao_espacial: str | None
    resolucao_temporal: str
    instituicao_origem: str | None
    data_inicio: dt.date | None
    data_fim: dt.date | None
    variables: tuple[str, ...]
    is_loaded: bool
    loaded_files: int = 0
    loaded_rows_logged: int = 0
    calendar_note: str | None = None


@dataclass(frozen=True)
class CatalogSnapshot:
    database_name: str
    uf_count: int
    municipio_count: int
    datasets: tuple[DatasetSummary, ...]

    @property
    def loaded_datasets(self) -> tuple[DatasetSummary, ...]:
        return tuple(d for d in self.datasets if d.is_loaded)

    @property
    def cataloged_only_datasets(self) -> tuple[DatasetSummary, ...]:
        return tuple(d for d in self.datasets if not d.is_loaded)

    @property
    def default_dataset_code(self) -> str:
        for d in self.loaded_datasets:
            if d.codigo == "br-dwgd":
                return d.codigo
        if self.loaded_datasets:
            return self.loaded_datasets[0].codigo
        return "br-dwgd"

    def get_dataset(self, codigo: str) -> DatasetSummary | None:
        for d in self.datasets:
            if d.codigo == codigo:
                return d
        return None

    def format_for_prompt(self) -> str:
        """Formata um resumo conciso do catálogo atual para o prompt do LLM."""
        lines = [
            f"Banco conectado: {self.database_name} "
            f"({self.uf_count} UFs, {self.municipio_count} municípios oficiais do IBGE).",
            f"Dataset padrão quando o usuário não especificar fonte/modelo: "
            f"'{self.default_dataset_code}'.",
            "",
            "Datasets CARREGADOS e disponíveis para consulta:",
        ]

        if not self.loaded_datasets:
            lines.append("- Nenhum dataset com medições carregadas no momento.")
        else:
            for d in self.loaded_datasets:
                period = (
                    f"{d.data_inicio} a {d.data_fim}"
                    if d.data_inicio and d.data_fim
                    else "período não informado"
                )
                vars_str = ", ".join(d.variables) if d.variables else "não especificadas"
                extra = f" | Nota calendário: {d.calendar_note}" if d.calendar_note else ""
                lines.append(
                    f"- codigo='{d.codigo}' | nome='{d.nome}' | tipo='{d.tipo_fonte}' "
                    f"| modelo='{d.modelo_climatico or ''}' | cenario='{d.cenario}' "
                    f"| periodo={period} | variaveis=[{vars_str}]{extra}"
                )

        if self.cataloged_only_datasets:
            not_loaded = ", ".join(d.codigo for d in self.cataloged_only_datasets)
            lines.append("")
            lines.append(
                "Datasets apenas CATALOGADOS (SEM medições carregadas neste banco — "
                f"NÃO consultar dados deles; informar que não estão carregados): {not_loaded}."
            )

        return "\n".join(lines)


def _extract_variables(codigo: str, tipo_fonte: str, metadados: dict[str, Any]) -> tuple[str, ...]:
    raw_vars = metadados.get("variaveis")
    if isinstance(raw_vars, list) and raw_vars:
        return tuple(str(v) for v in raw_vars)
    if codigo == "br-dwgd" or tipo_fonte == "observacional":
        return DEFAULT_BR_DWGD_VARIABLES
    return ()


def load_catalog(engine: Engine) -> CatalogSnapshot:
    """Lê o catálogo de datasets com sondas O(1) em clima_diario_municipal."""
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            db_name = str(conn.execute(text("SELECT current_database()")).scalar_one())
            uf_count = int(conn.execute(text("SELECT COUNT(*) FROM uf")).scalar_one())
            mun_count = int(conn.execute(text("SELECT COUNT(*) FROM municipio")).scalar_one())

            ds_rows = conn.execute(
                text(
                    """
                    SELECT
                        id_dataset,
                        codigo,
                        nome,
                        tipo_fonte,
                        modelo_climatico,
                        cenario,
                        resolucao_espacial,
                        resolucao_temporal,
                        instituicao_origem,
                        data_inicio,
                        data_fim,
                        metadados
                    FROM dataset_climatico
                    ORDER BY id_dataset
                    """
                )
            ).fetchall()

            # Última ingestão bem-sucedida por (dataset, arquivo) evita contagem duplicada
            log_rows = conn.execute(
                text(
                    """
                    WITH latest_files AS (
                        SELECT DISTINCT ON (dataset_codigo, arquivo_origem)
                            dataset_codigo,
                            arquivo_origem,
                            linhas_carregadas
                        FROM log_ingestao
                        WHERE status IN ('sucesso', 'sucesso_com_alertas')
                        ORDER BY dataset_codigo, arquivo_origem, id_execucao DESC
                    )
                    SELECT
                        dataset_codigo,
                        COUNT(*) AS arquivos,
                        COALESCE(SUM(linhas_carregadas), 0) AS linhas
                    FROM latest_files
                    GROUP BY dataset_codigo
                    """
                )
            ).fetchall()
            log_by_code = {
                str(r[0]): (int(r[1]), int(r[2]))
                for r in log_rows
            }

            datasets: list[DatasetSummary] = []
            for row in ds_rows:
                id_dataset = int(row[0])
                codigo = str(row[1])
                tipo_fonte = str(row[3])
                metadados = row[11] if isinstance(row[11], dict) else {}

                # Sonda O(1) usando o prefixo id_dataset da PK (id_dataset, codigo_ibge, data_ref)
                is_loaded = bool(
                    conn.execute(
                        text(
                            "SELECT EXISTS ("
                            "  SELECT 1 FROM clima_diario_municipal WHERE id_dataset = :id"
                            ")"
                        ),
                        {"id": id_dataset},
                    ).scalar_one()
                )

                loaded_files, loaded_rows = log_by_code.get(codigo, (0, 0))
                variables = _extract_variables(codigo, tipo_fonte, metadados)
                calendar_note = metadados.get("calendario_origem")
                if calendar_note and metadados.get("regra_calendario"):
                    calendar_note = f"{calendar_note} ({metadados['regra_calendario']})"

                datasets.append(
                    DatasetSummary(
                        id_dataset=id_dataset,
                        codigo=codigo,
                        nome=str(row[2]),
                        tipo_fonte=tipo_fonte,
                        modelo_climatico=str(row[4]) if row[4] is not None else None,
                        cenario=str(row[5]),
                        resolucao_espacial=str(row[6]) if row[6] is not None else None,
                        resolucao_temporal=str(row[7]),
                        instituicao_origem=str(row[8]) if row[8] is not None else None,
                        data_inicio=row[9],
                        data_fim=row[10],
                        variables=variables,
                        is_loaded=is_loaded,
                        loaded_files=loaded_files,
                        loaded_rows_logged=loaded_rows,
                        calendar_note=str(calendar_note) if calendar_note else None,
                    )
                )

    return CatalogSnapshot(
        database_name=db_name,
        uf_count=uf_count,
        municipio_count=mun_count,
        datasets=tuple(datasets),
    )
