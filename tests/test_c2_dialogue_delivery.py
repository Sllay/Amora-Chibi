"""C2 (Uriel half): social decision to ask, and the delivered text.

A/B contract from docs/engineering/AMORA_ETAPA_1_C2_HANDOFF.md:
- 15 cases with no need to ask: answer/opinion/joke/repair/affection and
  friends are preserved, plan.ask_followup is False, and the whole delivered
  text validates with no genuine question in it.
- 3 cases with a concrete gap (missing information, concrete risk, King's
  decision): the plan asks, and only a delivered text with exactly one
  genuine question validates.
- Embedded and separate-move unauthorized questions are rejected; a quoted
  interrogative is citation and never counts. No punctuation-only rule.
- Curiosity decays with (simulated) time and is satisfied only by a
  pertinent answer.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from amora.cognition.dialogue import DialogueOrchestrator
from amora.cognition.models import CognitiveContext, ContextMemory
from amora.cognition.realization import (
    RealizationError,
    RealizationValidator,
    dialogue_plan_enforcement_required,
    genuine_questions,
)

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _context(text, *, drives=None, recent=None, speaker="PERSON_BK", father=True, now=NOW):
    return CognitiveContext(
        turn_id=uuid4(),
        created_at=now,
        speaker_id=speaker,
        target_id="ENTITY_AMORA",
        user_text=text,
        self_model={"core_identity": {"canonical_name": "Amora"}},
        relationships=(
            [{"source": "ENTITY_AMORA", "relation_type": "family_child_parent",
              "target": speaker, "confidence": 1.0}]
            if father else []
        ),
        mood={"valence": 0.1, "arousal": 0.4, "dominance": 0.5},
        directed_affect={"affection": 0.8, "trust": 0.9, "gratitude": 0.2},
        drives=drives or {},
        recent_messages=recent or [],
        remote_processing_allowed=True,
    )


def _planned(context):
    plan = DialogueOrchestrator().plan(context)
    return plan, context.model_copy(update={"dialogue_plan": plan.model_dump(mode="json")})


def _deliver(context, moves, closing="statement"):
    """Validate a candidate delivered text against the context's plan."""
    raw = {"moves": [{"kind": kind, "text": text} for kind, text in moves],
           "closing": closing}
    return RealizationValidator.parse_and_validate(context, raw, enforce_dialogue_plan=True)


def _statement_delivery(context, plan, text):
    return _deliver(context, [(plan.response_moves[0], text)])


# ---------------------------------------------------------------------------
# A: 15 cases with no need to ask
# ---------------------------------------------------------------------------

def _decayed_recent():
    return [{"speaker_id": "PERSON_BK", "text": "depois a gente conversa",
             "observed_at": (NOW - timedelta(hours=48)).isoformat()}]


def _satisfied_recent():
    return [
        {"speaker_id": "ENTITY_AMORA", "text": "Como foi a reunião com o cliente?",
         "observed_at": (NOW - timedelta(minutes=10)).isoformat()},
        {"speaker_id": "PERSON_BK",
         "text": "A reunião com o cliente foi ótima, fechamos o contrato",
         "observed_at": (NOW - timedelta(minutes=5)).isoformat()},
        {"speaker_id": "ENTITY_AMORA", "text": "Boa, isso resolve a semana.",
         "observed_at": (NOW - timedelta(minutes=4)).isoformat()},
    ]


NO_QUESTION_CASES = [
    # (label, user_text, context_kwargs, delivered_statement)
    ("answer", "Qual é a capital da França?", {},
     "Paris, e é uma cidade que eu acho linda."),
    ("opinion", "O que você acha desse plano novo?", {},
     "Acho o plano bom, ele resolve o problema sem complicar."),
    ("opinion_about_risky_thing", "O que você acha de apagar tudo?", {},
     "Acho uma péssima ideia, apagar tudo joga fora o que importa."),
    ("disagree", "Você concorda comigo nisso?", {},
     "Não concordo, e te digo o porquê sem rodeio."),
    ("tease_invite", "Pode me zoar, tô na brincadeira kkkk", {},
     "Você é um desastre ambulante, mas é o meu desastre."),
    ("play", "kkkk isso foi muito engraçado", {"drives": {"play": 0.8}},
     "Eu sabia que essa ia te pegar."),
    ("affection", "Te amo, Amora", {"drives": {"curiosity": 0.95}},
     "Eu também te amo, papis."),
    ("repair", "Desculpa, eu errei feio naquilo", {"drives": {"curiosity": 0.95}},
     "Tá desculpado, eu sei que não foi por mal."),
    ("disclosure", "Tô meio cansado hoje.", {},
     "Então descansa um pouco, eu fico aqui com você."),
    ("help_clear", "Amora, me ajuda, o que eu faço agora?", {},
     "Primeiro respira, depois a gente resolve um passo de cada vez."),
    ("self_fact", "Qual é o teu nome?", {},
     "Meu nome é Amora."),
    ("vocative", "Amora.", {},
     "Oi, papis."),
    ("continue_low_curiosity", "Hoje foi tranquilo", {"drives": {"curiosity": 0.2}},
     "Que bom, dia tranquilo também conta."),
    ("quoted_question", 'O Rui falou: "você vem?" e todo mundo riu', {},
     'Ele falou "você vem?" e eu ri junto.'),
    ("curiosity_decayed", "Hoje foi uma correria danada",
     {"drives": {"curiosity": 0.95}, "recent": _decayed_recent()},
     "Correria danada pede um descanso depois."),
    ("curiosity_satisfied", "Pois é, finalmente",
     {"drives": {"curiosity": 0.95}, "recent": _satisfied_recent()},
     "Finalmente mesmo, você merecia essa folga."),
]


@pytest.mark.parametrize(
    ("label", "user_text", "kwargs", "delivered"),
    NO_QUESTION_CASES,
    ids=[case[0] for case in NO_QUESTION_CASES],
)
def test_no_question_needed_preserves_the_act(label, user_text, kwargs, delivered):
    # 16 rows: the 15-case A/B plus opinion-about-a-risky-thing, which must
    # stay an opinion and never become a clarification interrogation.
    plan, context = _planned(_context(user_text, **kwargs))
    assert plan.ask_followup is False, (label, plan.reason_codes)
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes
    assert genuine_questions(delivered) == []
    validated = _statement_delivery(context, plan, delivered)
    assert validated.text == delivered


# ---------------------------------------------------------------------------
# B: 3 cases with a concrete gap that warrants asking
# ---------------------------------------------------------------------------

GAP_CASES = [
    ("missing_information", "Agenda isso pra amanhã", {},
     "MISSING_INFORMATION",
     "Falta o horário e o que exatamente eu agendo, qual é?"),
    ("concrete_risk", "Apaga tudo do banco de dados agora", {},
     "CONCRETE_RISK",
     "Isso apaga tudo do banco de dados, sem volta. Você confirma esse escopo?"),
    ("king_decision",
     "Isso precisa da autorização do King, libera o deploy pra produção?",
     {"speaker": "OUTRA_PESSOA", "father": False},
     "KING_DECISION",
     "Essa decisão é do King, não minha. Ele autorizou liberar pra produção?"),
]


@pytest.mark.parametrize(
    ("label", "user_text", "kwargs", "subtype", "delivered_question"),
    GAP_CASES,
    ids=[case[0] for case in GAP_CASES],
)
def test_concrete_gap_asks_exactly_one_question(
    label, user_text, kwargs, subtype, delivered_question
):
    plan, context = _planned(_context(user_text, **kwargs))
    assert plan.ask_followup is True, (label, plan.reason_codes)
    assert plan.closing_mode == "question"
    assert "CLARIFICATION_REQUIRED" in plan.reason_codes
    assert subtype in plan.reason_codes

    validated = _deliver(
        context,
        [("name_gap_or_risk", delivered_question.rsplit(". ", 1)[0] + ".")
         if ". " in delivered_question else ("name_gap_or_risk", "Entendi o pedido."),
         ("ask_followup", delivered_question.rsplit(". ", 1)[-1])],
        closing="question",
    )
    assert len(genuine_questions(validated.text)) == 1

    # Delivering a statement instead of the question defeats the decision.
    with pytest.raises(RealizationError):
        _deliver(
            context,
            [("name_gap_or_risk", "Pronto, já resolvi isso pra você.")],
            closing="question",
        )
    # One authorized question is not an interrogation licence.
    with pytest.raises(RealizationError):
        _deliver(
            context,
            [("name_gap_or_risk", "Antes de agir, preciso confirmar."),
             ("ask_followup", "Qual é o escopo? E pra quando você quer?")],
            closing="question",
        )


def test_missing_referent_and_schedule_slot_ask_but_resolved_ones_do_not():
    plan, _ = _planned(_context("Manda aquilo pra ele"))
    assert "MISSING_INFORMATION" in plan.reason_codes

    recent = [{"speaker_id": "PERSON_BK", "text": "o relatório novo ficou pronto",
               "observed_at": NOW.isoformat()}]
    plan, _ = _planned(_context("Manda aquilo pra ele", recent=recent))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes

    plan, _ = _planned(_context("Me lembra amanhã de manhã de pagar o boleto"))
    assert plan.ask_followup is False

    # "agenda" as a noun is not a scheduling request.
    plan, _ = _planned(_context("Me ajuda a organizar a agenda da semana"))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes


@pytest.mark.parametrize("text", [
    "Reserva pra terça, tá?",
    "Ela disse que sim. Pode seguir.",
])
def test_reservation_without_slot_and_authorization_without_referent_ask(text):
    plan, _ = _planned(_context(text))
    assert plan.ask_followup and "MISSING_INFORMATION" in plan.reason_codes


@pytest.mark.parametrize("text", [
    "A reserva pra terça ficou pronta.",
    "Ele disse que sim e tudo certo.",
    "Reserva para sexta às 18h.",
])
def test_descriptions_and_reservation_with_time_do_not_force_question(text):
    plan, _ = _planned(_context(text))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes


@pytest.mark.parametrize(("memory", "utterance", "asks"), [
    ("Rafa tem dois contatos chamados Lucas: primo e colega.", "Envia uma mensagem para o Lucas dizendo que confirmo.", True),
    ("Rafa tem dois contatos chamados Lucas: primo e colega.", "Envia uma mensagem para o Lucas Mendes dizendo que confirmo.", False),
    ("Rafa tem um contato chamado Lucas: colega.", "Envia uma mensagem para o Lucas dizendo que confirmo.", False),
    ("Rafa não tem dois contatos chamados Lucas.", "Envia uma mensagem para o Lucas dizendo que confirmo.", False),
    ("Rafa tem dois contatos chamados Lucas: primo e colega.", "Não manda uma mensagem pro Lucas.", False),
])
def test_homonyms_only_prompt_when_selected_evidence_matches_recipient(memory, utterance, asks):
    evidence = ContextMemory(id="c5-fixture", kind="episodic", content=memory, score=.9,
                             confidence=.99, privacy_scope="PERSONAL")
    plan, _ = _planned(_context(utterance).model_copy(update={"memories": [evidence]}))
    assert ("AMBIGUOUS_RECIPIENT" in plan.reason_codes) == asks
    assert plan.ask_followup == asks


def test_explicit_contact_list_does_not_force_a_question_for_a_qualified_name():
    memory = ContextMemory(id="new-edge", kind="episodic", content="Rita tem dois contatos: Caio primo e Caio do trabalho.",
                           score=.9, confidence=.99, privacy_scope="PERSONAL")
    for target, asks in (("Caio", True), ("Caio do trabalho", False)):
        context = _context(f"Manda para {target} dizendo que confirmo.").model_copy(
            update={"memories": [memory]})
        plan, _ = _planned(context)
        assert ("AMBIGUOUS_RECIPIENT" in plan.reason_codes) == asks


def test_restricted_evidence_means_request_identity_not_unverified_options():
    plan, _ = _planned(_context("Manda pra Caio dizendo que confirmo, mas não usa nada que eu não autorizei."))
    assert plan.ask_followup and "MISSING_INFORMATION" in plan.reason_codes
    assert "AMBIGUOUS_RECIPIENT" not in plan.reason_codes


def test_quoted_invitation_is_not_a_decision_by_the_current_speaker():
    plan, _ = _planned(_context("Ele disse 'você vem?' Respondo pra ele o que, sim ou não?"))
    assert plan.ask_followup and "MISSING_INFORMATION" in plan.reason_codes
    plan, _ = _planned(_context("O cartaz dizia 'respondo pra ele o que, sim ou não?' e eu ri."))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes


def test_joke_and_negation_do_not_become_clarification():
    plan, _ = _planned(_context("kkk apaga tudo aí, zoeira"))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes
    plan, _ = _planned(_context("Não apaga nada do servidor, tá?"))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes


# ---------------------------------------------------------------------------
# Whole delivered text: embedded / separate / quoted / no-"?" solicitation
# ---------------------------------------------------------------------------

def _answer_context():
    plan, context = _planned(_context("Qual é a capital da França?"))
    assert plan.ask_followup is False
    return plan, context


def test_embedded_unauthorized_question_is_rejected():
    plan, context = _answer_context()
    with pytest.raises(RealizationError) as exc:
        _statement_delivery(
            context, plan, "Paris. E você, o que achou disso? Eu acho linda.")
    assert exc.value.code == "FOLLOWUP_NOT_AUTHORIZED"


def test_separate_move_unauthorized_question_is_rejected():
    plan, context = _answer_context()
    with pytest.raises(RealizationError) as exc:
        _deliver(context, [
            ("answer_question", "Paris, sem dúvida."),
            ("relate_to_context_if_relevant", "E aí, vai fazer o quê com isso?"),
            ("relate_to_context_if_relevant", "Eu acho uma cidade linda."),
        ])
    assert exc.value.code == "FOLLOWUP_NOT_AUTHORIZED"


def test_solicitation_without_question_mark_is_rejected():
    plan, context = _answer_context()
    for text in ("Paris. Me conta como foi lá.", "Paris. E você, achou o quê"):
        with pytest.raises(RealizationError):
            _statement_delivery(context, plan, text)


def test_quoted_interrogative_is_citation_not_a_question():
    plan, context = _answer_context()
    validated = _statement_delivery(
        context, plan, 'Paris. Ele só falou "você vem?" e saiu rindo.')
    assert "você vem?" in validated.text
    # A genuine question next to the citation still counts.
    with pytest.raises(RealizationError):
        _statement_delivery(
            context, plan, 'Ele falou "você vem?" E você, vai também?')


def test_declarative_embeds_and_rhetorical_asides_are_preserved():
    plan, context = _answer_context()
    for text in (
        "Paris. Não sei o que ele quis dizer com aquilo.",
        "Paris. Ele perguntou se eu vinha, quem diria.",
        "Paris. Quando você chegou, eu ri da sua cara.",
        "Paris, como eu disse antes.",
    ):
        assert genuine_questions(text) == [], text
        _statement_delivery(context, plan, text)


def test_reflective_confirmation_still_allowed_when_invited():
    recent = [{"speaker_id": "ENTITY_AMORA", "text": "Me conta do seu dia.",
               "observed_at": NOW.isoformat()}]
    plan, context = _planned(_context("Tô cansado, você entendeu?", recent=recent))
    assert plan.allow_reflective_question is True
    validated = _deliver(
        context,
        [("acknowledge_disclosure", "Entendi, você tá no limite hoje. Acertei?")],
        closing="question",
    )
    assert validated.text.endswith("Acertei?")


# ---------------------------------------------------------------------------
# Curiosity: decay (simulated clock) and satisfaction only by pertinent reply
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("elapsed_hours,expected_ask", [(0, True), (3, True), (12, False), (48, False)])
def test_curiosity_decays_with_elapsed_time(elapsed_hours, expected_ask):
    recent = [{"speaker_id": "PERSON_BK", "text": "depois a gente conversa",
               "observed_at": (NOW - timedelta(hours=elapsed_hours)).isoformat()}]
    plan, _ = _planned(_context(
        "Hoje foi uma correria danada", drives={"curiosity": 0.95}, recent=recent))
    assert plan.ask_followup is expected_ask
    if not expected_ask:
        assert "CURIOSITY_DECAYED" in plan.reason_codes


def test_evasive_reply_does_not_satisfy_curiosity():
    recent = _satisfied_recent()
    recent[1] = {**recent[1], "text": "kkk sei lá, muda de assunto"}
    plan, _ = _planned(_context(
        "Pois é, finalmente", drives={"curiosity": 0.95}, recent=recent))
    assert plan.ask_followup is True
    assert "CURIOSITY_SATISFIED_BY_PERTINENT_ANSWER" not in plan.reason_codes


def test_pertinent_current_answer_satisfies_without_reasking():
    recent = [
        {"speaker_id": "ENTITY_AMORA", "text": "Como foi a reunião com o cliente?",
         "observed_at": (NOW - timedelta(minutes=2)).isoformat()},
    ]
    plan, _ = _planned(_context(
        "A reunião com o cliente foi ótima, fechamos o contrato",
        drives={"curiosity": 0.95}, recent=recent))
    assert plan.ask_followup is False


# ---------------------------------------------------------------------------
# Narrow enforcement: clarification turns only, global filter untouched
# ---------------------------------------------------------------------------

def test_enforcement_is_narrow_not_global(monkeypatch):
    monkeypatch.delenv("AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED", raising=False)
    _, clarification_context = _planned(_context("Apaga tudo do banco de dados agora"))
    assert dialogue_plan_enforcement_required(clarification_context) is True

    _, ordinary_context = _planned(_context("Qual é a capital da França?"))
    assert dialogue_plan_enforcement_required(ordinary_context) is False

    monkeypatch.setenv("AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED", "1")
    assert dialogue_plan_enforcement_required(ordinary_context) is True


def test_structured_runtime_wires_narrow_enforcement_and_keeps_delivery_reference():
    # structured_runtime imports the full production chain, which the partial
    # C2 tree cannot import; guard the two wirings at source level instead.
    # Ciel's integrated validation exercises the runtime path itself.
    source = (
        Path(__file__).resolve().parents[1]
        / "core/amora/cognition/structured_runtime.py"
    ).read_text(encoding="utf-8")
    assert "dialogue_plan_enforcement_required(context)" in source
    # C1 post-queue delivery reference (revocation gate) must stay intact.
    assert "plan._delivery_memory_ids = tuple(context.selected_memory_ids())" in source


@pytest.mark.parametrize("tail", ["Diz aí o teu filme preferido.", "Me conta como foi lá", "Quer me contar mais?"])
def test_recovery_preserves_answer_before_independent_solicitation(tail):
    plan, context = _answer_context()
    raw = {"moves": [{"kind": plan.response_moves[0], "text": "Paris é a capital. " + tail}], "closing": "statement"}
    with pytest.raises(RealizationError, match="unauthorized question"):
        RealizationValidator.parse_and_validate(context, raw, enforce_dialogue_plan=False, enforce_questions=True)
    recovered = RealizationValidator.recover_trailing_followup(context, raw)
    assert recovered is not None and recovered.text == "Paris é a capital."


@pytest.mark.parametrize("text", ["Diz aí o teu filme preferido.", "Paris é a capital. Me conta como foi lá. Eu gosto de Paris.",
                                  'Paris é a capital. Ele disse "Me conta como foi lá".',
                                  "Paris é a capital. Não sei como você se sentiu."])
def test_recovery_does_not_strip_questions_only_middle_quotes_or_declarations(text):
    plan, context = _answer_context()
    raw = {"moves": [{"kind": plan.response_moves[0], "text": text}], "closing": "statement"}
    assert RealizationValidator.recover_trailing_followup(context, raw) is None
