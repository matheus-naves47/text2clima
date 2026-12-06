# Text2Clima (`text2clima`)

Agente conversacional **Text-to-SQL auditável (*white-box*)**, CLI e interface **Streamlit** para consultas em linguagem natural sobre séries climáticas diárias municipais do Brasil armazenadas em PostgreSQL.

Este repositório compõe a **camada de consumo conversacional** de um ecossistema de três projetos integrados:

1. [`climate-gridded-pipelines`](https://github.com/matheus-naves47/climate-gridded-pipelines) — extração espacial em grade (**NetCDF → Apache Parquet**) em R + Python com schema canônico `snake_case`.
2. [`climate-database-sql`](https://github.com/matheus-naves47/climate-database-sql) — banco analítico em **PostgreSQL** particionado por década com 27 UFs, **5.571 municípios oficiais do IBGE** e séries multi-dataset (**BR-DWGD 1961–2024** e **CMIP6 Historical `MM-ENSEMBLE` 1961–2014**, além de 10 GCMs catalogados sob demanda).
3. **`text2clima`** *(este repositório)* — tradutor de perguntas em português para SQL somente leitura validado por AST, síntese científica, gráficos interativos e exportação em CSV/Parquet.

> O protótipo inicial (focado no banco simplificado de regiões de cafés especiais) está preservado na tag Git [`v0.1-prototype`](../../tree/v0.1-prototype).

---

## Arquitetura

```mermaid
flowchart LR
    UI["Streamlit UI / CLI<br/>text2clima"] --> AG["Text2ClimaAgent<br/>Memória + Autocorreção"]
    AG --> RES["MunicipalityIndex<br/>5.571 municípios IBGE<br/>+ detecção de homônimos"]
    AG --> CAT["CatalogService<br/>Sondas O(1) de datasets<br/>carregados vs. catalogados"]
    AG --> GEM["Google Gemini<br/>google-genai + Pydantic<br/>Structured Outputs"]
    GEM --> GUARD["SQLGuard (sqlglot)<br/>SELECT/WITH + allowlist<br/>+ isolamento de datasets"]
    GUARD --> DB["PostgreSQL READ ONLY<br/>vw_clima_municipal<br/>statement_timeout + max_rows"]
    DB --> CH["Gráficos Altair<br/>+ Tabela + CSV/Parquet<br/>+ Auditoria SQL"]
    CH --> UI
```

### Principais Características

- **Arquitetura *White-Box* e Multi-Dataset Segura:**
  - Introspecção leve e cacheada (`catalog.py`) via sondas `EXISTS` O(1) sobre a chave primária `(id_dataset, codigo_ibge, data_ref)` + `log_ingestao`, identificando automaticamente quais datasets estão carregados, suas janelas temporais e variáveis disponíveis — sem rodar `COUNT(*)` sobre centenas de milhões de linhas.
  - **Isolamento obrigatório de datasets:** o `SQLGuard` impede consultas climáticas que misturem observacional (`br-dwgd`) com projeções (`cmip6-historical-*`). Quando a fonte não é informada, `br-dwgd` é usado como padrão e citado explicitamente na resposta.
  - **Otimizado para *partition pruning*:** prompts orientam filtros de data por intervalo (`data_ref >= ... AND data_ref < ...`) e uso direto de `codigo_ibge`.
- **Segurança em Profundidade (Read-Only):**
  - Validação determinística da AST via `sqlglot` (`SELECT`/`WITH` apenas, bloqueio de DML/DDL, múltiplos statements, funções administrativas `pg_*`/`dblink`, *allowlist* estrita de tabelas/views e limite automático de linhas).
  - Execução no PostgreSQL dentro de transação explícita `SET TRANSACTION READ ONLY` com `statement_timeout` configurável.
- **Inteligência Geográfica e Conversacional:**
  - Normalização de nomes idêntica à tabela `municipio.nome_normalizado` do `climate-database-sql`.
  - Detecção automática de **municípios homônimos** entre UFs (ex.: *Bonito* em BA/MS/PA/PE), solicitando desambiguação antes de consultar o banco.
  - Memória conversacional para perguntas de acompanhamento (*"E em 2021?"*, *"Agora compare com o CMIP6"*).
  - Autocorreção controlada de SQL (até `TEXT2CLIMA_MAX_SQL_RETRIES` tentativas) em caso de erro de validação ou do PostgreSQL.
- **Experiência Completa para Pesquisa (UI + CLI + Eval):**
  - Interface Streamlit com alternância entre `climate_db` (`full`) e `climate_db_sample` (`sample`), catálogo lateral ao vivo, gráficos interativos **Altair**, tabelas, download em **CSV / Parquet** e painel de **Auditoria Técnica**.
  - CLI `text2clima` com verificação de ambiente (`check`), inspeção de catálogo (`catalog`), consulta rápida (`ask`), abertura da interface (`ui`) e avaliação automatizada sobre o *eval set* (`eval`).

---

## Estrutura do Repositório

```text
text2clima/
├── pyproject.toml                  # Empacotamento PEP 621, ruff, pytest e CLI text2clima
├── .env.example                    # Variáveis PostgreSQL (compatível com climate-database-sql) e Gemini
├── eval/
│   └── benchmark_questions.yaml    # Conjunto de avaliação Text-to-SQL (modos sample e full)
├── src/text2clima/
│   ├── config.py                   # Configurações (.env), modos sample/full e constantes canônicas
│   ├── sql_guard.py                # Validação AST (sqlglot): read-only, allowlist e isolamento de datasets
│   ├── db.py                       # Engine SQLAlchemy, transação READ ONLY e statement_timeout
│   ├── catalog.py                  # Introspecção O(1) de dataset_climatico e log_ingestao
│   ├── resolver.py                 # Normalização IBGE e resolução de municípios/homônimos
│   ├── schemas.py                  # Contratos Pydantic (SQLPlan, ChartSpec, AgentResponse)
│   ├── prompts.py                  # Schema curado, regras climáticas e exemplos few-shot
│   ├── llm.py                      # Cliente google-genai com Structured Outputs nativos
│   ├── agent.py                    # Orquestrador: memória, guardrails, autocorreção e síntese
│   ├── charts.py                   # Construtor seguro de gráficos interativos Altair
│   ├── cli.py                      # CLI `text2clima` (check, catalog, ask, ui, eval)
│   └── ui/
│       └── app.py                  # Interface Streamlit completa
└── tests/
    ├── test_config.py
    ├── test_sql_guard.py
    ├── test_resolver.py
    ├── test_agent_unit.py
    ├── test_charts.py
    └── test_integration_sample_db.py
```

---

## Instalação e Configuração

### Pré-requisitos
- **Python >= 3.11**
- Banco PostgreSQL populado pelo [`climate-database-sql`](https://github.com/matheus-naves47/climate-database-sql) (`climate_db_sample` para testes ou `climate_db` completo)
- Chave de API do Google Gemini (`GEMINI_API_KEY`)

### Setup do ambiente

```bash
git clone https://github.com/matheus-naves47/text2clima.git
cd text2clima

python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Edite .env com POSTGRES_PASSWORD, GEMINI_API_KEY e GEMINI_MODEL
```

---

## Guia de Uso (`text2clima`)

### 1. Verificar conexões e catálogo
```bash
# Validar PostgreSQL + catálogo + Gemini API
text2clima check --mode sample
text2clima check --mode full

# Listar datasets carregados vs. catalogados
text2clima catalog --mode full
```

### 2. Abrir a interface web (Streamlit)
```bash
text2clima ui --mode full
# ou sobre a base de amostra:
text2clima ui --mode sample
```

### 3. Consultas rápidas pelo terminal
```bash
text2clima ask "Qual foi a precipitação mensal em Varginha/MG em 2020?" --mode full --show-sql
text2clima ask "Compare a Tmax média anual de Londrina/PR entre BR-DWGD e CMIP6 de 2000 a 2014." --mode full --show-sql
```

### 4. Executar benchmark de avaliação (*eval set*)
```bash
text2clima eval --mode sample
text2clima eval --mode full
```

---

## Testes e Qualidade de Código

```bash
# Linter (mesmas regras dos repositórios irmãos)
ruff check src tests

# Testes unitários (100% offline, sem banco nem API key)
pytest -v -m "not integration"

# Testes de integração contra climate_db_sample (PostgreSQL local)
pytest -v -m integration
```
