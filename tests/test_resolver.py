"""Testes unitários de normalização IBGE e resolução de municípios/homônimos."""

from __future__ import annotations

import pytest

from text2clima.resolver import MunicipalityIndex, MunicipalityRecord, normalize_name


def _sample_index() -> MunicipalityIndex:
    records = [
        MunicipalityRecord(3170701, "Varginha", "varginha", "MG", "Minas Gerais", "Sudeste"),
        MunicipalityRecord(4113700, "Londrina", "londrina", "PR", "Paraná", "Sul"),
        MunicipalityRecord(5208707, "Goiânia", "goiania", "GO", "Goiás", "Centro-Oeste"),
        MunicipalityRecord(2300200, "Acaraú", "acarau", "CE", "Ceará", "Nordeste"),
        MunicipalityRecord(2904050, "Bonito", "bonito", "BA", "Bahia", "Nordeste"),
        MunicipalityRecord(5002209, "Bonito", "bonito", "MS", "Mato Grosso do Sul", "Centro-Oeste"),
        MunicipalityRecord(1501600, "Bonito", "bonito", "PA", "Pará", "Norte"),
        MunicipalityRecord(2602308, "Bonito", "bonito", "PE", "Pernambuco", "Nordeste"),
        MunicipalityRecord(3121001, "Datas", "datas", "MG", "Minas Gerais", "Sudeste"),
        MunicipalityRecord(3550308, "São Paulo", "sao paulo", "SP", "São Paulo", "Sudeste"),
        MunicipalityRecord(
            2605459,
            "Fernando de Noronha",
            "fernando de noronha",
            "PE",
            "Pernambuco",
            "Nordeste",
        ),
    ]
    return MunicipalityIndex(records)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Goiânia", "goiania"),
        ("São José dos Campos", "sao jose dos campos"),
        ("Olho d'Água do Casado", "olho d agua do casado"),
        ("Xique-Xique", "xique xique"),
        ("  Acaraú / CE ", "acarau ce"),
    ],
)
def test_normalize_name_matches_climate_db_convention(raw: str, expected: str) -> None:
    assert normalize_name(raw) == expected


def test_resolves_unambiguous_municipality_with_and_without_accents() -> None:
    idx = _sample_index()
    res = idx.resolve_question("Qual foi a chuva em Goiania em 2020?")
    assert len(res.resolved) == 1
    assert res.resolved[0].codigo_ibge == 5208707
    assert res.ambiguous == ()


def test_detects_homonym_without_uf() -> None:
    idx = _sample_index()
    res = idx.resolve_question("Qual foi a temperatura máxima em Bonito em 2020?")
    assert res.resolved == ()
    assert len(res.ambiguous) == 1
    assert res.ambiguous[0].query_term == "Bonito"
    assert {c.uf_sigla for c in res.ambiguous[0].candidates} == {"BA", "MS", "PA", "PE"}


def test_disambiguates_homonym_when_uf_sigla_or_name_present() -> None:
    idx = _sample_index()

    res_sigla = idx.resolve_question("Qual foi a chuva em Bonito/MS em 2020?")
    assert len(res_sigla.resolved) == 1
    assert res_sigla.resolved[0].codigo_ibge == 5002209
    assert res_sigla.ambiguous == ()

    res_nome = idx.resolve_question("Qual foi a chuva em Bonito no Mato Grosso do Sul em 2020?")
    assert len(res_nome.resolved) == 1
    assert res_nome.resolved[0].codigo_ibge == 5002209
    assert "MS" in res_nome.ufs
    assert "MT" not in res_nome.ufs


def test_avoids_common_word_and_preposition_false_positives() -> None:
    idx = _sample_index()
    res = idx.resolve_question(
        "Quais datas têm maior pr_mm para o município de Varginha em 2020?"
    )
    assert [m.codigo_ibge for m in res.resolved] == [3170701]
    assert "PA" not in res.ufs
    assert "PR" not in res.ufs
    assert res.ambiguous == ()


def test_handles_state_vs_municipality_overlap_for_sao_paulo() -> None:
    idx = _sample_index()

    res_state = idx.resolve_question("Qual foi a média de chuva no estado de São Paulo em 2020?")
    assert "SP" in res_state.ufs
    assert res_state.resolved == ()

    res_ambig_role = idx.resolve_question("Qual foi a temperatura em São Paulo em 2020?")
    assert "SP" in res_ambig_role.ufs
    assert len(res_ambig_role.uf_municipality_notes) == 1


def test_multi_word_municipality_match() -> None:
    idx = _sample_index()
    res = idx.resolve_question("Há medições em Fernando de Noronha em 1961?")
    assert [m.codigo_ibge for m in res.resolved] == [2605459]
