"""Synthetic continuity regressions for actor, transfer and causal context."""
import pytest

from amora.continuity.causality import assess


def event(id_, text, *, kind="observation", effect="none", happened_at=None):
    return {
        "id": str(id_), "kind": kind, "effect": effect, "subject": "npc",
        "text": text, "scene": f"scene-{id_}", "happened_at": happened_at,
        "learned_at": f"2026-12-0{id_}",
    }


@pytest.mark.parametrize("act,expected", [
    ("Nara escondeu o broche para proteger a dona.", "insufficient"),
    ("Nara restituiu o broche só depois de ser apanhada.", "insufficient"),
    ("Nara entregou o broche à dona.", "supported"),
    ("Nara entregou o broche ao aprendiz.", "insufficient"),
    ("Nara devolveu o broche à dona, porque foi obrigada.", "insufficient"),
    ("Nara reteve o broche a fim de proteger a dona.", "insufficient"),
    ("Nara entregou o broche para a proprietária.", "supported"),
    ("Nara escondeu o broche por medo de retaliação.", "insufficient"),
])
def test_qualified_action_does_not_prove_motive(act, expected):
    first = event(1, "No jardim, Nara encontrou o broche sob o vidro.")
    result = assess([first, event(2, act)], {"npc": "Nara"})
    assert result.state == expected
    if result.proof:
        assert result.proof["kind"] == "inference"
        assert result.proof["sources"] == ["1", "2"]
        assert result.proof["relationship"] == "confiança"


@pytest.mark.parametrize("text", [
    "Nara restituiu a pulseira somente após ser confrontada.",
    "Nara não devolveu a pulseira à dona.",
])
def test_qualified_action_cannot_preserve_preexisting_trust_or_fall_back_to_typed_effect(text):
    found = event(1, "Nara encontrou a pulseira.")
    returned = event(2, "Nara devolveu a pulseira à dona.")
    assert assess([found, returned], {"npc": "Nara"}).state == "supported"
    qualification = event(3, text, effect="supports_trust")
    assert assess([found, returned, qualification], {"npc": "Nara"}).proof is None
    assert assess([found, qualification], {"npc": "Nara"}).proof is None


def test_report_and_inverted_event_dates_are_not_direct_ordered_proof():
    first = event(1, "Nara encontrou a pulseira.", happened_at="2026-12-05")
    indirect = event(2, "Nara devolveu a pulseira à dona.", kind="report")
    inverted = event(2, "Nara devolveu a pulseira à dona.", happened_at="2026-12-04")
    for second in (indirect, inverted):
        assert assess([first, second], {"npc": "Nara"}).proof is None


def test_known_event_order_does_not_depend_on_the_order_the_character_learned_it():
    found = event(2, "Nara encontrou a pulseira.", happened_at="2026-12-04")
    returned = event(1, "Nara devolveu a pulseira à dona.", happened_at="2026-12-05")
    result = assess([returned, found], {"npc": "Nara"})
    assert result.proof["sources"] == ["2", "1"]
