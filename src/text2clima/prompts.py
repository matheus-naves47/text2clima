"""Prompts curados (white-box) alinhados ao schema do climate-database-sql."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from text2clima.catalog import CatalogSnapshot
from text2clima.resolver import EntityResolution
from text2clima.schemas import ConversationTurn

SCHEMA_REFERENCE = """
## Esquema PostgreSQL (climate-database-sql)

### Views Analíticas (PREFERENCIAIS para consultas climáticas e geográficas)
1. `vw_clima_municipal`:
   - `dataset_codigo` (VARCHAR): código do dataset ('br-dwgd', 'cmip6-historical-mm-ensemble')
   - `modelo_climatico` (VARCHAR): nome do modelo/fonte (ex.: 'BR-DWGD', 'MM-ENSEMBLE')
   - `cenario` (VARCHAR): cenário climático (ex.: 'historico')
   - `codigo_ibge` (INTEGER): código IBGE oficial de 7 dígitos do município
   - `nome_municipio` (VARCHAR): nome oficial com acentuação (ex.: 'Varginha', 'São Paulo')
   - `municipio_normalizado` (VARCHAR): nome sem acentos e em minúsculas (ex.: 'varginha')
   - `uf_sigla` (CHAR(2)): sigla da UF em maiúsculas (ex.: 'MG', 'SP', 'RS')
   - `regiao_ibge` (VARCHAR): 'Norte', 'Nordeste', 'Centro-Oeste', 'Sudeste', 'Sul'
   - `data_ref` (DATE): data da medição diária
   - `pr_mm` (NUMERIC): precipitação média diária no município (mm/dia)
   - `tmax_c` (NUMERIC): temperatura máxima diária (°C)
   - `tmin_c` (NUMERIC): temperatura mínima diária (°C)
   - `tmed_c` (NUMERIC): temperatura média diária derivada ((tmax_c + tmin_c)/2) (°C)
   - `eto_mm` (NUMERIC): evapotranspiração de referência diária (mm/dia)
   - `rh_pct` (NUMERIC): umidade relativa média diária (%)
   - `rs_mj_m2` (NUMERIC): radiação solar global diária incidente (MJ/m²/dia)
   - `u2_m_s` (NUMERIC): velocidade média diária do vento a 2m (m/s)

2. `vw_municipio_detalhado`:
   - `codigo_ibge`, `nome_municipio`, `municipio_normalizado`, `codigo_uf`, `uf_sigla`,
     `uf_nome`, `regiao_ibge`

### Tabelas Base (metadados, auditoria ou joins diretos por PK)
- `uf (codigo_uf, sigla, nome, regiao_ibge)`
- `municipio (codigo_ibge, nome, nome_normalizado, codigo_uf)`
- `dataset_climatico (id_dataset, codigo, nome, tipo_fonte, modelo_climatico, cenario,
  resolucao_espacial, resolucao_temporal, versao, instituicao_origem, data_inicio,
  data_fim, metadados)`
- `clima_diario_municipal (id_dataset, codigo_ibge, data_ref, pr_mm, tmax_c, tmin_c,
  eto_mm, rh_pct, rs_mj_m2, u2_m_s)` — particionada por década em `data_ref`,
  PK `(id_dataset, codigo_ibge, data_ref)`.
- `log_ingestao (id_execucao, dataset_codigo, modo, arquivo_origem, linhas_lidas,
  linhas_descartadas_nulas, linhas_carregadas, alertas_validacao, status, detalhes,
  duracao_segundos, executado_em)`
""".strip()

DOMAIN_RULES = """
## Regras Obrigatórias de Domínio Climático e Performance PostgreSQL

1. **Isolamento de Datasets (CRÍTICO):**
   - NUNCA agregue linhas de `vw_clima_municipal` ou `clima_diario_municipal` sem filtrar ou
     agrupar por `dataset_codigo` (ou `id_dataset`).
   - Se o usuário NÃO mencionar fonte ou modelo específico, filtre obrigatoriamente pelo dataset
     padrão do catálogo (normalmente `dataset_codigo = 'br-dwgd'`).
   - Em comparações entre fontes/modelos (ex.: BR-DWGD vs. CMIP6), filtre os datasets carregados
     (`dataset_codigo IN ('br-dwgd', 'cmip6-historical-mm-ensemble')`) e inclua `dataset_codigo`
     (ou `modelo_climatico`) no `SELECT` e no `GROUP BY`.
   - Se o usuário pedir dataset apenas catalogado (não carregado) ou variável indisponível no
     dataset solicitado (ex.: `eto_mm`, `rh_pct`, `rs_mj_m2` ou `u2_m_s` no CMIP6), defina
     `needs_clarification = true` e explique a limitação em `clarification_question`.

2. **Partition Pruning e Uso de Índices:**
   - A tabela fato tem centenas de milhões de linhas particionadas por década em `data_ref`.
   - Sempre filtre datas por intervalo (`data_ref >= '2020-01-01' AND data_ref < '2021-01-01'`),
     evitando `EXTRACT(YEAR FROM data_ref) = 2020` no `WHERE`.
   - Quando o contexto geográfico fornecer `codigo_ibge`, filtre por `codigo_ibge` em vez de
     `LIKE` no nome. Caso contrário, use `municipio_normalizado = '...'` com `uf_sigla`.

3. **Estatística Climática Correta:**
   - **Precipitação acumulada:** use `SUM(pr_mm)` para um único período. Para **média
     climatológica de acumulado anual/mensal em vários anos** (ex.: 1991–2020), some `pr_mm`
     por `(codigo_ibge, ano)` em uma CTE e depois faça `AVG(pr_anual)` — nunca confunda média
     diária (mm/dia) com acumulado anual (mm/ano).
   - **Temperaturas, umidade, radiação, vento:** use `AVG`, `MAX`, `MIN` conforme a pergunta.
   - **Estações do ano no Brasil (Hemisfério Sul):**
     - Verão: dez, jan, fev (DJF — informe no `reasoning` a convenção usada).
     - Outono: mar, abr, mai (`EXTRACT(MONTH FROM data_ref) IN (3, 4, 5)`).
     - Inverno: jun, jul, ago (`EXTRACT(MONTH FROM data_ref) IN (6, 7, 8)`).
     - Primavera: set, out, nov (`EXTRACT(MONTH FROM data_ref) IN (9, 10, 11)`).
   - Arredonde métricas contínuas com `ROUND(..., 2)` e use aliases claros sem espaços
     (ex.: `pr_total_mm`, `tmax_media_c`, `ano`).

4. **Desambiguação Geográfica:**
   - Se o bloco de entidades apontar um município homônimo sem UF especificada (e o histórico não
     esclareceu a UF nem o usuário pediu "todos"), defina `needs_clarification = true`,
     `sql = null`, e pergunte qual UF o usuário deseja listando as opções.

5. **Visualização (`chart_spec`):**
   - Sugira `"line"` para séries temporais, `"bar"` para rankings ou climatologias por categoria,
     `"grouped_bar"` ou `"line"` com `color = "dataset_codigo"` para comparações BR-DWGD vs.
     CMIP6, e `"none"` para resultados escalares de 1 linha.
   - `chart_spec.x`, `y` e `color` devem bater **exatamente** com os aliases do `SELECT`.
""".strip()

FEW_SHOT_EXAMPLES = """
## Exemplos de Referência

### Exemplo 1 — Acumulado mensal de chuva em um município (padrão BR-DWGD)
Pergunta: "Qual foi a chuva mensal em Varginha/MG em 2020?"
SQL:
```sql
SELECT
    EXTRACT(MONTH FROM data_ref)::int AS mes,
    ROUND(SUM(pr_mm), 2) AS pr_total_mm
FROM vw_clima_municipal
WHERE dataset_codigo = 'br-dwgd'
  AND codigo_ibge = 3170701
  AND data_ref >= '2020-01-01'
  AND data_ref < '2021-01-01'
GROUP BY 1
ORDER BY 1
```
chart_spec: `chart_type="bar"`, `x="mes"`, `y="pr_total_mm"`,
`title="Precipitação mensal em Varginha/MG (2020 — BR-DWGD)"`,
`x_label="Mês"`, `y_label="Precipitação acumulada (mm)"`

### Exemplo 2 — Média climatológica de acumulado anual (vários anos)
Pergunta: "Qual a média anual de precipitação em Campinas/SP entre 1991 e 2020?"
SQL:
```sql
WITH anual AS (
    SELECT
        EXTRACT(YEAR FROM data_ref)::int AS ano,
        SUM(pr_mm) AS pr_anual_mm
    FROM vw_clima_municipal
    WHERE dataset_codigo = 'br-dwgd'
      AND codigo_ibge = 3509502
      AND data_ref >= '1991-01-01'
      AND data_ref < '2021-01-01'
    GROUP BY 1
)
SELECT
    ROUND(AVG(pr_anual_mm), 2) AS pr_media_anual_mm,
    COUNT(*) AS anos_considerados
FROM anual
```
chart_spec: `chart_type="none"`

### Exemplo 3 — Comparação BR-DWGD vs. CMIP6 MM-ENSEMBLE
Pergunta: "Compare a Tmax média anual de Londrina/PR entre BR-DWGD e CMIP6 de 2000 a 2014."
SQL:
```sql
SELECT
    EXTRACT(YEAR FROM data_ref)::int AS ano,
    dataset_codigo,
    ROUND(AVG(tmax_c), 2) AS tmax_media_c
FROM vw_clima_municipal
WHERE dataset_codigo IN ('br-dwgd', 'cmip6-historical-mm-ensemble')
  AND codigo_ibge = 4113700
  AND data_ref >= '2000-01-01'
  AND data_ref < '2015-01-01'
GROUP BY 1, 2
ORDER BY 1, 2
```
chart_spec: `chart_type="line"`, `x="ano"`, `y="tmax_media_c"`, `color="dataset_codigo"`,
`title="Tmax média anual em Londrina/PR (2000–2014): BR-DWGD vs. CMIP6"`,
`x_label="Ano"`, `y_label="Temperatura máxima média (°C)"`

### Exemplo 4 — Top 10 municípios mais quentes de uma UF
Pergunta: "Quais foram os 10 municípios de Minas Gerais com maior Tmax média em 2023?"
SQL:
```sql
SELECT
    nome_municipio,
    uf_sigla,
    ROUND(AVG(tmax_c), 2) AS tmax_media_c
FROM vw_clima_municipal
WHERE dataset_codigo = 'br-dwgd'
  AND uf_sigla = 'MG'
  AND data_ref >= '2023-01-01'
  AND data_ref < '2024-01-01'
GROUP BY nome_municipio, uf_sigla
ORDER BY tmax_media_c DESC
LIMIT 10
```
chart_spec: `chart_type="bar"`, `x="nome_municipio"`, `y="tmax_media_c"`,
`title="Top 10 municípios de MG por Tmax média (2023 — BR-DWGD)"`,
`x_label="Município"`, `y_label="Tmax média (°C)"`
""".strip()


def build_sql_system_prompt(catalog: CatalogSnapshot) -> str:
    return (
        "Você é o especialista em dados climáticos e PostgreSQL do sistema Text2Clima.\n"
        "Transforme perguntas em linguagem natural (português) em um plano estruturado "
        "(SQLPlan) contendo uma consulta PostgreSQL somente leitura precisa, eficiente e "
        "cientificamente correta.\n\n"
        f"{SCHEMA_REFERENCE}\n\n"
        "## Catálogo Atual do Banco Conectado\n"
        f"{catalog.format_for_prompt()}\n\n"
        f"{DOMAIN_RULES}\n\n"
        f"{FEW_SHOT_EXAMPLES}"
    )


def format_history(history: Sequence[ConversationTurn], *, max_turns: int = 5) -> str:
    if not history or max_turns <= 0:
        return "Sem histórico anterior."
    recent = history[-max_turns:]
    blocks: list[str] = []
    for idx, turn in enumerate(recent, start=1):
        sql_part = f"\n  SQL: {turn.sql}" if turn.sql else ""
        ds_part = f" | Datasets: {', '.join(turn.datasets_used)}" if turn.datasets_used else ""
        blocks.append(
            f"Turno {idx}:\n"
            f"  Usuário: {turn.question}\n"
            f"  Assistente: {turn.answer[:400]}{ds_part}{sql_part}"
        )
    return "\n".join(blocks)


def build_sql_user_prompt(
    question: str,
    *,
    resolution: EntityResolution,
    history: Sequence[ConversationTurn] = (),
    max_history_turns: int = 5,
) -> str:
    geo_context = (
        resolution.format_for_prompt() or "Nenhuma entidade geográfica específica pré-resolvida."
    )
    history_text = format_history(history, max_turns=max_history_turns)
    return (
        f"### Histórico recente da conversa\n{history_text}\n\n"
        f"### Entidades geográficas detectadas na pergunta\n{geo_context}\n\n"
        f"### Pergunta atual do usuário\n{question}\n\n"
        "Gere o objeto SQLPlan correspondente. Se a pergunta for um acompanhamento do histórico "
        "(ex.: 'E em 2021?', 'Agora compare com o CMIP6', ou a resposta a um pedido de UF), "
        "reaproveite o contexto geográfico/temático do turno anterior."
    )


def build_repair_prompt(
    original_user_prompt: str,
    *,
    failed_sql: str,
    error_message: str,
    attempt_number: int,
) -> str:
    return (
        f"{original_user_prompt}\n\n"
        f"### Tentativa anterior (#{attempt_number}) falhou\n"
        f"SQL gerado anteriormente:\n```sql\n{failed_sql}\n```\n"
        f"Erro retornado:\n{error_message}\n\n"
        "Corrija o SQL mantendo rigorosamente as regras de segurança, allowlist, isolamento de "
        "dataset e schema do banco. Se não for possível responder com os dados disponíveis, "
        "defina needs_clarification=true e explique o motivo."
    )


def build_synthesis_prompt(
    question: str,
    *,
    sql: str,
    dataframe: pd.DataFrame,
    datasets_used: Sequence[str],
    truncated: bool,
    warnings: Sequence[str] = (),
    sample_rows: int = 50,
) -> str:
    total_rows = len(dataframe)
    if total_rows == 0:
        data_preview = "(0 linhas retornadas pelo PostgreSQL)"
    else:
        shown = dataframe.head(sample_rows)
        data_preview = shown.to_csv(index=False)
        if total_rows > sample_rows:
            omitted = total_rows - sample_rows
            data_preview += f"\n... ({omitted} linhas adicionais omitidas do resumo)"

    trunc_note = (
        f"ATENÇÃO: O resultado foi truncado no limite operacional de {total_rows} linhas."
        if truncated
        else ""
    )
    warn_note = f"Avisos técnicos: {'; '.join(warnings)}" if warnings else ""

    return (
        "Você é o assistente científico do Text2Clima. Redija uma resposta clara, objetiva e em "
        "português brasileiro com base EXCLUSIVA nos dados retornados pelo banco.\n\n"
        "Regras de redação:\n"
        "- Informe explicitamente o(s) dataset(s) utilizado(s), o recorte geográfico e o período.\n"
        "- Preserve unidades físicas corretas (mm, °C, %, MJ/m²/dia, m/s) e nunca invente dados.\n"
        "- Se retornou 0 linhas, explique causas prováveis (período fora da janela do dataset, "
        "município fora da máscara da grade como Fernando de Noronha/PE ou Bombinhas/SC, ou "
        "banco em modo amostra).\n"
        "- Se houver muitas linhas (série temporal ou ranking), sintetize os principais destaques "
        "(mínimo, máximo, tendência ou top itens) sem listar dezenas de linhas manualmente, pois "
        "a tabela e o gráfico já serão exibidos ao usuário.\n\n"
        f"Pergunta do usuário: {question}\n"
        f"Datasets consultados: {', '.join(datasets_used) if datasets_used else 'verificar SQL'}\n"
        f"SQL executado:\n```sql\n{sql}\n```\n"
        f"Total de linhas retornadas: {total_rows}\n"
        f"{trunc_note}\n"
        f"{warn_note}\n"
        f"Dados retornados (CSV):\n{data_preview}"
    )
