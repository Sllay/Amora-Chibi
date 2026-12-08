"""Synthetic continuity regressions for actor, transfer and causal context."""
import pytest

from amora.continuity.causality import assess


def event(id_, text, *, kind="observation", effect="none", happened_at=None, **fields):
    return {
        "id": str(id_), "kind": kind, "effect": effect, "subject": "npc",
        "text": text, "scene": f"scene-{id_}", "happened_at": happened_at,
        "learned_at": f"2026-12-0{id_}",
        **fields,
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


@pytest.mark.parametrize("threat_changes,linked", [
    ({}, True),
    ({"happened_at": "2026-12-01"}, True),
    ({"happened_at": "2026-12-03"}, False),
    ({"scene": "outro salão"}, False),
    ({"campaign_id": "outra campanha"}, False),
    ({"kind": "report"}, False),
    ({"text": "Nara recebeu uma ameaça de perder o posto caso não restituísse o broche."}, True),
    ({"text": "Nara foi ameaçada de perder o posto caso não entregasse a pulseira."}, False),
    ({"text": "Nara leu o regulamento de exclusão caso não devolvesse o broche."}, False),
    ({"text": "Nara foi avisada de que a porta fecharia caso não devolvesse o broche."}, False),
    ({"text": "Nara recebeu uma ameaça: se não restituísse o broche, seria expulsa."}, True),
    ({"text": "Nara foi ameaçada: se não devolvesse a pulseira, seria expulsa."}, False),
    ({"text": "Iara foi ameaçada: se não devolvesse o broche, seria expulsa.", "subject": "other"}, False),
])
def test_separate_threat_requires_same_actor_object_campaign_scene_and_compatible_time(threat_changes, linked):
    found = event(1, "Nara encontrou o broche.", campaign_id="estação", happened_at="2026-12-01")
    returned = event(2, "Nara devolveu o broche.", campaign_id="estação", happened_at="2026-12-02")
    threat = event(3, "Nara foi ameaçada: se não devolvesse o broche, seria expulsa.",
                   scene=returned["scene"], campaign_id="estação") | threat_changes
    records = [found, returned, threat]
    roster = {"npc": "Nara", "other": "Iara"}

    result = assess(records, roster)
    revalidated = assess(records, roster, target="npc", allowed_sources={"1", "2"})
    if linked:
        assert result.qualified_sources == ("1", "2", "3")
        assert result.proof is None and revalidated.proof is None
    else:
        assert result.qualified_sources == ()
        assert result.proof["sources"] == revalidated.proof["sources"] == ["1", "2"]
    assert assess(records[:2], roster).proof["sources"] == ["1", "2"]


def test_a_threat_is_not_a_return_even_if_it_has_a_typed_effect():
    found = event(1, "Nara encontrou o broche.")
    threat = event(2, "Nara foi ameaçada: se não devolvesse o broche, seria expulsa.",
                   effect="supports_trust")
    result = assess([found, threat], {"npc": "Nara"})
    assert result.proof is None and result.qualified_sources == ()
