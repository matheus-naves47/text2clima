"""Resolução de municípios IBGE, UFs, grandes regiões e detecção de homônimos."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import Engine, text


@dataclass(frozen=True)
class MunicipalityRecord:
    codigo_ibge: int
    nome_municipio: str
    municipio_normalizado: str
    uf_sigla: str
    uf_nome: str
    regiao_ibge: str


@dataclass(frozen=True)
class AmbiguousMunicipality:
    query_term: str
    candidates: tuple[MunicipalityRecord, ...]


@dataclass(frozen=True)
class EntityResolution:
    resolved: tuple[MunicipalityRecord, ...] = ()
    ambiguous: tuple[AmbiguousMunicipality, ...] = ()
    ufs: tuple[str, ...] = ()
    regioes_ibge: tuple[str, ...] = ()
    uf_municipality_notes: tuple[str, ...] = ()

    def format_for_prompt(self) -> str:
        """Formata dicas geográficas resolvidas para guiar o gerador de SQL."""
        lines: list[str] = []
        if self.resolved:
            lines.append(
                "Municípios identificados sem ambiguidade (prefira filtrar por codigo_ibge):"
            )
            for m in self.resolved:
                lines.append(
                    f"- {m.nome_municipio}/{m.uf_sigla} -> codigo_ibge={m.codigo_ibge}, "
                    f"municipio_normalizado='{m.municipio_normalizado}', uf_sigla='{m.uf_sigla}'"
                )
        if self.ambiguous:
            lines.append(
                "ATENÇÃO — Municípios homônimos detectados SEM UF especificada "
                "(se o usuário não pediu todos nem a UF já foi esclarecida no histórico, "
                "defina needs_clarification=true e liste as opções de UF):"
            )
            for amb in self.ambiguous:
                opts = ", ".join(
                    f"{c.nome_municipio}/{c.uf_sigla} (codigo_ibge={c.codigo_ibge})"
                    for c in amb.candidates
                )
                lines.append(f"- '{amb.query_term}': {opts}")
        if self.ufs:
            lines.append(f"UFs mencionadas: {', '.join(self.ufs)}")
        if self.regioes_ibge:
            lines.append(f"Grandes Regiões IBGE mencionadas: {', '.join(self.regioes_ibge)}")
        if self.uf_municipality_notes:
            for note in self.uf_municipality_notes:
                lines.append(f"Nota geográfica: {note}")
        return "\n".join(lines)


# Palavras comuns em português que coincidem com nomes de municípios de 1 palavra.
# Só são tratadas como município se capitalizadas ou ligadas a UF/preposição geográfica.
_COMMON_WORD_MUNICIPALITIES: frozenset[str] = frozenset(
    {
        "agua",
        "alto",
        "areia",
        "aurora",
        "barra",
        "belo",
        "bonito",
        "brejo",
        "cabo",
        "campo",
        "central",
        "conquista",
        "costa",
        "cruz",
        "datas",
        "esperanca",
        "estrela",
        "feliz",
        "forte",
        "goias",
        "horizonte",
        "lagoa",
        "leste",
        "luz",
        "mata",
        "modelo",
        "monte",
        "norte",
        "oeste",
        "ouro",
        "palma",
        "parana",
        "passos",
        "pedra",
        "picos",
        "poco",
        "porto",
        "prata",
        "progresso",
        "rio",
        "salto",
        "serra",
        "sul",
        "tocantins",
        "uniao",
        "vargem",
        "vera",
        "vitoria",
    }
)

_REGIOES_IBGE_MAP: dict[str, str] = {
    "norte": "Norte",
    "nordeste": "Nordeste",
    "centro oeste": "Centro-Oeste",
    "sudeste": "Sudeste",
    "sul": "Sul",
}

_UF_SIGLAS: frozenset[str] = frozenset(
    {
        "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO",
        "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR",
        "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
    }
)

_UF_NAME_TO_SIGLA: dict[str, str] = {
    "acre": "AC",
    "alagoas": "AL",
    "amapa": "AP",
    "amazonas": "AM",
    "bahia": "BA",
    "ceara": "CE",
    "distrito federal": "DF",
    "espirito santo": "ES",
    "goias": "GO",
    "maranhao": "MA",
    "mato grosso": "MT",
    "mato grosso do sul": "MS",
    "minas gerais": "MG",
    "para": "PA",
    "paraiba": "PB",
    "parana": "PR",
    "pernambuco": "PE",
    "piaui": "PI",
    "rio de janeiro": "RJ",
    "rio grande do norte": "RN",
    "rio grande do sul": "RS",
    "rondonia": "RO",
    "roraima": "RR",
    "santa catarina": "SC",
    "sao paulo": "SP",
    "sergipe": "SE",
    "tocantins": "TO",
}

# UFs cujo nome coincide exatamente com o nome de um município (capital ou cidade)
_UF_MUNICIPALITY_OVERLAPS: frozenset[str] = frozenset(
    {"sao paulo", "rio de janeiro", "goias", "parana", "tocantins"}
)

_UF_CONTEXT_RE = re.compile(
    r"(?:[/,\-\(\s]|\bem\s+|\bde\s+|\bno\s+|\bna\s+|\bdo\s+|\bda\s+)"
    r"(AC|AL|AM|AP|BA|CE|DF|ES|GO|MA|MG|MS|MT|PA|PB|PE|PI|PR|RJ|RN|RO|RR|RS|SC|SE|SP|TO)"
    r"(?=$|[\s\?\.,!\)\/;:])"
)

_STATE_PREFIX_RE = re.compile(
    r"\b(?:estado|uf)\s+(?:de|do|da)\s+",
    re.IGNORECASE,
)

_CITY_PREFIX_RE = re.compile(
    r"\b(?:municipio|município|cidade|capital)\s+(?:de|do|da)?\s*$",
    re.IGNORECASE,
)


def normalize_name(name: str) -> str:
    """Normalização idêntica à tabela `municipio.nome_normalizado` do climate-database-sql."""
    nfkd = unicodedata.normalize("NFKD", str(name).strip())
    ascii_only = "".join(c for c in nfkd if not unicodedata.combining(c)).lower()
    ascii_only = re.sub(r"[-'’`´/]+", " ", ascii_only)
    ascii_only = re.sub(r"[^a-z0-9 ]+", " ", ascii_only)
    return re.sub(r"\s+", " ", ascii_only).strip()


def _detect_ufs(question: str, normalized_question: str) -> list[str]:
    found: list[str] = []

    # 1. Siglas explícitas em caixa alta (evita falsos positivos como 'pr', 'rs', 'se', 'pa')
    for match in _UF_CONTEXT_RE.finditer(question):
        sigla = match.group(1)
        if sigla in _UF_SIGLAS and sigla not in found:
            found.append(sigla)

    # 2. Nomes completos de UF (mais longos primeiro para Mato Grosso do Sul antes de Mato Grosso)
    lower_orig = question.lower()
    padded_norm = f" {normalized_question} "
    for uf_norm in sorted(_UF_NAME_TO_SIGLA, key=len, reverse=True):
        sigla = _UF_NAME_TO_SIGLA[uf_norm]
        if sigla in found:
            continue
        if uf_norm == "para":
            # Evita confundir a preposição "para" com o estado do Pará
            if "pará" in lower_orig or re.search(
                r"\b(?:estado do|no|do)\s+para\b", normalized_question
            ):
                found.append("PA")
            continue
        if f" {uf_norm} " in padded_norm:
            # Evita marcar "mato grosso" se apenas "mato grosso do sul" estava presente
            if uf_norm == "mato grosso" and "mato grosso do sul" in normalized_question:
                stripped = normalized_question.replace("mato grosso do sul", "")
                if " mato grosso " not in f" {stripped} ":
                    continue
            found.append(sigla)

    return found


def _detect_regioes(normalized_question: str) -> list[str]:
    found: list[str] = []
    padded = f" {normalized_question} "
    # Evita marcar 'sul' quando faz parte de 'mato grosso do sul' ou 'rio grande do sul'
    cleaned = padded.replace(" mato grosso do sul ", " ").replace(" rio grande do sul ", " ")
    cleaned = cleaned.replace(" rio grande do norte ", " ")
    for norm_reg, label in _REGIOES_IBGE_MAP.items():
        if f" {norm_reg} " in cleaned:
            # Para 'norte' e 'sul', exige contexto regional para evitar falsos positivos
            if norm_reg in ("norte", "sul"):
                if re.search(rf"\b(?:regiao|regi[aã]o|no|do)\s+{norm_reg}\b", cleaned):
                    found.append(label)
            else:
                found.append(label)
    return found


class MunicipalityIndex:
    """Índice em memória dos municípios IBGE para resolução rápida e detecção de homônimos."""

    def __init__(self, records: Iterable[MunicipalityRecord]) -> None:
        self._by_norm: dict[str, list[MunicipalityRecord]] = defaultdict(list)
        self._by_norm_uf: dict[tuple[str, str], MunicipalityRecord] = {}
        self._max_tokens = 1

        for rec in records:
            self._by_norm[rec.municipio_normalizado].append(rec)
            self._by_norm_uf[(rec.municipio_normalizado, rec.uf_sigla.upper())] = rec
            tok_len = len(rec.municipio_normalizado.split())
            if tok_len > self._max_tokens:
                self._max_tokens = tok_len

        for recs in self._by_norm.values():
            recs.sort(key=lambda r: r.uf_sigla)

    @classmethod
    def from_engine(cls, engine: Engine) -> MunicipalityIndex:
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                rows = conn.execute(
                    text(
                        """
                        SELECT
                            codigo_ibge,
                            nome_municipio,
                            municipio_normalizado,
                            uf_sigla,
                            uf_nome,
                            regiao_ibge
                        FROM vw_municipio_detalhado
                        ORDER BY codigo_ibge
                        """
                    )
                ).fetchall()
        records = [
            MunicipalityRecord(
                codigo_ibge=int(r[0]),
                nome_municipio=str(r[1]),
                municipio_normalizado=str(r[2]),
                uf_sigla=str(r[3]).strip().upper(),
                uf_nome=str(r[4]),
                regiao_ibge=str(r[5]),
            )
            for r in rows
        ]
        return cls(records)

    def lookup(self, name: str, uf_sigla: str | None = None) -> list[MunicipalityRecord]:
        norm = normalize_name(name)
        if uf_sigla:
            rec = self._by_norm_uf.get((norm, uf_sigla.strip().upper()))
            return [rec] if rec else []
        return list(self._by_norm.get(norm, []))

    def _is_valid_common_word_match(
        self,
        term: str,
        raw_tokens: list[str],
        start_idx: int,
        detected_ufs: list[str],
    ) -> bool:
        if term not in _COMMON_WORD_MUNICIPALITIES:
            return True
        raw_tok = raw_tokens[start_idx]
        # Aceita se começa com maiúscula fora do início da frase
        if start_idx > 0 and raw_tok[:1].isupper():
            return True
        # Aceita se precedido por "município de" / "cidade de"
        prefix = " ".join(raw_tokens[max(0, start_idx - 2) : start_idx])
        if _CITY_PREFIX_RE.search(prefix):
            return True
        # Aceita se houver UF explícita imediatamente após (ex.: "bonito/ms" ou "bonito ms")
        if start_idx + 1 < len(raw_tokens):
            next_tok = raw_tokens[start_idx + 1].upper()
            if next_tok in _UF_SIGLAS and next_tok in detected_ufs:
                return True
        return False

    def resolve_question(
        self,
        question: str,
        *,
        fallback_ufs: Iterable[str] = (),
    ) -> EntityResolution:
        normalized_q = normalize_name(question)
        if not normalized_q:
            return EntityResolution()

        ufs = _detect_ufs(question, normalized_q)
        regioes = _detect_regioes(normalized_q)
        effective_ufs = list(ufs)
        for u in fallback_ufs:
            if u not in effective_ufs:
                effective_ufs.append(u)

        # Tokens preservando caixa original (usados para filtrar palavras comuns)
        raw_tokens = [tok for tok in re.split(r"[^0-9A-Za-zÀ-ÖØ-öø-ÿ]+", question) if tok]
        norm_tokens = [normalize_name(tok) for tok in raw_tokens]
        # Remove eventuais tokens que normalizaram para vazio
        paired = [(r, n) for r, n in zip(raw_tokens, norm_tokens, strict=True) if n]
        raw_tokens = [p[0] for p in paired]
        norm_tokens = [p[1] for p in paired]

        n_tokens = len(norm_tokens)
        used = [False] * n_tokens

        resolved: list[MunicipalityRecord] = []
        resolved_codes: set[int] = set()
        ambiguous: list[AmbiguousMunicipality] = []
        ambiguous_terms: set[str] = set()
        notes: list[str] = []

        max_n = min(self._max_tokens, n_tokens)
        for length in range(max_n, 0, -1):
            for start in range(0, n_tokens - length + 1):
                if any(used[start : start + length]):
                    continue
                candidate_term = " ".join(norm_tokens[start : start + length])
                matches = self._by_norm.get(candidate_term)
                if not matches:
                    continue

                # Ignora palavras comuns de 1 token sem contexto geográfico
                if length == 1 and not self._is_valid_common_word_match(
                    candidate_term, raw_tokens, start, ufs
                ):
                    continue

                # Trata sobreposição UF vs. Município (ex.: "estado de São Paulo" vs "São Paulo")
                if candidate_term in _UF_MUNICIPALITY_OVERLAPS:
                    prefix_text = " ".join(raw_tokens[max(0, start - 3) : start])
                    if _STATE_PREFIX_RE.search(prefix_text):
                        continue
                    if not _CITY_PREFIX_RE.search(prefix_text):
                        cap = matches[0]
                        notes.append(
                            f"'{cap.nome_municipio}' pode se referir ao estado "
                            f"(uf_sigla='{cap.uf_sigla}') ou ao município "
                            f"(codigo_ibge={cap.codigo_ibge}). Considere o contexto da pergunta "
                            "(ex.: 'no estado de...' vs 'na cidade de...')."
                        )
                        for idx in range(start, start + length):
                            used[idx] = True
                        continue

                # Tenta desambiguar usando UF imediatamente adjacente ou UFs detectadas na pergunta
                adjacent_uf: str | None = None
                if start + length < n_tokens:
                    nxt = raw_tokens[start + length].upper()
                    if nxt in _UF_SIGLAS and nxt in ufs:
                        adjacent_uf = nxt

                filtered = matches
                if adjacent_uf:
                    adj_matches = [m for m in matches if m.uf_sigla == adjacent_uf]
                    if adj_matches:
                        filtered = adj_matches
                elif effective_ufs:
                    uf_matches = [m for m in matches if m.uf_sigla in effective_ufs]
                    if uf_matches:
                        filtered = uf_matches

                for idx in range(start, start + length):
                    used[idx] = True

                if len(filtered) == 1:
                    rec = filtered[0]
                    if rec.codigo_ibge not in resolved_codes:
                        resolved.append(rec)
                        resolved_codes.add(rec.codigo_ibge)
                else:
                    if candidate_term not in ambiguous_terms:
                        ambiguous.append(
                            AmbiguousMunicipality(
                                query_term=filtered[0].nome_municipio,
                                candidates=tuple(filtered),
                            )
                        )
                        ambiguous_terms.add(candidate_term)

        return EntityResolution(
            resolved=tuple(resolved),
            ambiguous=tuple(ambiguous),
            ufs=tuple(ufs),
            regioes_ibge=tuple(regioes),
            uf_municipality_notes=tuple(notes),
        )
