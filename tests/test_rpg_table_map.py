from __future__ import annotations

import pytest

from amora.continuity.table_map import extract_relations, normalize_name


def test_master_locations_from_badkings_examples():
    assert extract_relations("A casa fica um pouco longe do trabalho.") == [
        ("Casa", "Trabalho", "far"),
    ]
    assert extract_relations("tem uma floresta perto de casa") == [
        ("Floresta", "Casa", "near"),
    ]


def test_utterance_retains_order_and_existing_display_names():
    assert extract_relations(
        "Mestre: a casa fica longe do trabalho e há uma floresta perto de CASA; "
        "O trabalho fica próximo da estação do Sol!",
        known_places=("Casa", "Trabalho", "Estação do Sol"),
    ) == [
        ("Casa", "Trabalho", "far"),
        ("Floresta", "Casa", "near"),
        ("Trabalho", "Estação do Sol", "near"),
    ]
    assert extract_relations(
        "Arandir está longe de Olméria. A praça fica perto de arandir.",
        known_places=("Arandir", "Olméria"),
    ) == [
        ("Arandir", "Olméria", "far"),
        ("Praça", "Arandir", "near"),
    ]
    assert normalize_name("  A ESTAÇÃO   do SOL  ") == normalize_name("Estação do Sol")


def test_avoids_duplicate_edges_without_discarding_a_later_revision():
    assert extract_relations(
        "Casa perto do trabalho. O trabalho fica perto da casa. Casa longe do trabalho."
    ) == [
        ("Casa", "Trabalho", "near"),
        ("Casa", "Trabalho", "far"),
    ]
    assert extract_relations("A casa fica perto da Casa.") == []


@pytest.mark.parametrize("text", [
    "Não tem uma floresta perto de casa.",
    "Talvez tem uma floresta perto de casa.",
    "Caso a floresta esteja perto de casa, a estação fica longe do trabalho.",
    "A floresta fica perto de casa!?",
    "Bia falou que a casa fica longe do trabalho.",
    "‘A casa fica longe do trabalho.’",
    "“Não sabe. A casa fica longe do trabalho.”",
    "(Um comentário. A casa fica longe do trabalho.)",
    "'Notas velhas. A casa fica longe do trabalho.",
    "A casa fica mais perto da estação do que do trabalho.",
    "A floresta fica perto de casa ou do castelo.",
    "A casa fica a cinco minutos do trabalho.",
    "A casa fica a 2 km do trabalho.",
    "João ficou perto de Ana.",
    "José está perto da casa.",
    "O tesouro está perto da casa.",
    "A casa está perto de escola da história mas pode ser imaginação.",
    "Tem uma floresta perto de casa enquanto andamos.",
    "A casa fica perto do trabalho de manhã quando o ônibus sai.",
    "Não há bosque perto da praça, mas a estação fica perto do trabalho.",
])
def test_only_explicit_current_attributed_places_are_mapped(text):
    assert extract_relations(text) == []


def test_limits_input_places_and_output():
    assert extract_relations(" " * 2401 + "casa perto do trabalho") == []
    assert extract_relations(f"casa perto da rua {'a' * 81}") == []
    result = extract_relations("; ".join(f"Casa perto da Rua {i}" for i in range(50)))
    assert len(result) == 8
    assert result[-1] == ("Casa", "Rua 7", "near")


def test_keeps_positive_sentence_outside_a_quote_and_apostrophes_inside_names():
    assert extract_relations(
        "O bilhete diz “A casa fica longe do trabalho.”; a Torre d’Água fica perto da praça.",
    ) == [("Torre d’Água", "Praça", "near")]
