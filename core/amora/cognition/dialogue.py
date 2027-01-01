from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from .models import CognitiveContext
from amora.language.attribution import analyze_addressing, personal_choice_requested, VERSION


class DialogueAct(StrEnum):
    ACKNOWLEDGE_CALL = "acknowledge_call"
    ANSWER_SELF_FACT = "answer_self_fact"
    RESPOND_TO_DISCLOSURE = "respond_to_disclosure"
    SUPPORT_REQUEST = "support_request"
    ANSWER_QUESTION = "answer_question"
    EXPRESS_OPINION = "express_opinion"
    DISAGREE = "disagree"
    TEASE = "tease"
    COMPLAIN = "complain"
    RELATIONAL_REACTION = "relational_reaction"
    SET_BOUNDARY = "set_boundary"
    CONTINUE_TOPIC = "continue_topic"
    AUTONOMOUS_INITIATION = "autonomous_initiation"
    REFLECTION = "reflection"


class DialogueDepth(StrEnum):
    SHORT = "short"
    MEDIUM = "medium"
    DEEP = "deep"


class FactStatus(StrEnum):
    NOT_REQUESTED = "not_requested"
    KNOWN = "known"
    MISSING = "missing"


class DialoguePlan(BaseModel):
    """Local semantic decision for one social turn.

    The provider may realize wording, but it does not own the social act, stance,
    relational attitude, self facts, follow-up policy, help-offer policy or close.
    """

    act: DialogueAct
    objective: str
    depth: DialogueDepth = DialogueDepth.MEDIUM
    response_moves: list[str] = Field(default_factory=list)
    ask_followup: bool = False
    # Curiosity is expressive strength, not an obligation or action authority.
    curiosity_level: str = "none"
    optional_followup: bool = False
    self_choice_keys: list[str] = Field(default_factory=list)
    self_choice_evidence: dict[str, Any] | None = None
    # A single conversational check of an interpretation is different from
    # initiating an unsolicited follow-up topic or asking for more information.
    allow_reflective_question: bool = False
    offer_help: bool = False
    style_register: str = "casual"
    tone_tags: list[str] = Field(default_factory=list)
    stance: str = "neutral"
    relational_attitude: str = "connected"
    closing_mode: str = "statement"
    fact_key: str | None = None
    fact_status: FactStatus = FactStatus.NOT_REQUESTED
    fact_value: Any | None = None
    epistemic_policy: str = "canonical_state_only"
    language_role: str = "surface_realization"
    # Expressive pressure the realizer must honour. Derived locally; the
    # provider may not raise or lower it on its own.
    heat: int = 1
    scene_visibility: str = "private"
    father_present: bool = False
    reason_codes: list[str] = Field(default_factory=list)


class DialogueOrchestrator:
    """Decide conversational semantics from canonical local state."""

    _HELP_RE = re.compile(
        r"\b(me ajuda|me ajude|pode me ajudar|consegue me ajudar|o que eu faco|o que faco|"
        r"como eu faco|como faco|me da um conselho|me de um conselho|alguma ideia|o que voce faria)\b"
    )
    _DISCLOSURE_RE = re.compile(
        r"\b(to|tou|estou|tava|estava)\s+(?:meio\s+|muito\s+|bem\s+)?"
        r"(cansad|triste|feliz|ansios|estressad|irritad|animad|desanimad|confus|com sono|com fome|mal|bem)"
    )
    _REFLECTIVE_CONFIRMATION_RE = re.compile(
        r"\b(?:tu|voce|vc)\s+(?:entendeu|entende|sacou|pegou)\b"
    )
    _QUESTION_START_RE = re.compile(
        r"^(por que|porque|pq|como|quando|onde|quem|qual|quais|quanto|quantos|quanta|quantas|"
        r"o que|oque|e tu|e voce|e vc)\b"
    )
    # Follow-up confirmations are often written without "?" in casual
    # chat. Reaching CONTINUE_TOPIC would allow a curiosity-driven question
    # to replace a necessary correction of the previous statement.
    _IMPLICIT_CONFIRMATION_RE = re.compile(
        r"^(?:(?:ent|entao)\s+(?:quer|tu|vc|voce)\b|"
        r"quer\s+dizer\s+que\b|isso\s+(?:significa|quer\s+dizer)\s+que\b|"
        r"ou\s+seja\b)"
    )
    _CHOICE_REQUEST_RE = re.compile(
        r"^(?:(?:ent|entao)\s+)?(?:escolhe|escolheria|decide|decidiria|"
        r"opta|optaria)\b|^(?:me\s+diz\s+qual|fala\s+qual)\b"
    )
    _OPINION_RE = re.compile(
        r"\b(o que voce acha|oque voce acha|o que vc acha|qual sua opiniao|qual tua opiniao|"
        r"na sua opiniao|na tua opiniao|voce acha que|vc acha que|tu acha que)\b"
    )
    _DISAGREE_RE = re.compile(
        r"\b(voce concorda|vc concorda|tu concorda|voce discorda|vc discorda|tu discorda|"
        r"acha que eu to errado|acha que eu estou errado|pode discordar)\b"
    )
    # A contentless question or explicit unresolved reference is different
    # from an acknowledgement. Require absence of a usable antecedent.
    _INCOMPREHENSION_GAP_RE = re.compile(
        r"^(?:\?+|(?:o que e|que e|o que significa|como assim) (?:isso|isto|aquilo)\??|"
        r"qual (?:deles|delas|dos dois|das duas)\??)$"
    )
    _BARE_REACTION_RE = re.compile(
        r"^(?:k{3,}|(?:ha){2,}|(?:he){2,}|(?:rs){2,}|(?:ks){2,}|"
        r"ok(?:ay)?|beleza|aham|uhum|sim|nao|certo|entendi|ta(?: bom)?|pois e)[.!…]*$"
    )
    _PLAY_RE = re.compile(r"\b(kkkk+|ksks+|haha+|hehe+|to brincando|tô brincando|zoeira|te zoando)\b")
    # Contract decisions for explicit requests, not a personality or a general
    # keyword detector. Mentioning a joke or quoting an invitation is not asking.
    _DIRECT_JOKE_REQUEST_RE = re.compile(
        r"^(?:amora\s+)?(?:por favor\s+)?(?:(?:voce|vc|tu)\s+)?"
        r"(?:(?:pode|consegue)\s+)?(?:me\s+)?"
        r"(?:conta|conte|contar|faz|faca|fazer|manda|mande|mandar|diz|diga|dizer|cria|crie|criar)\s+"
        r"(?:me\s+)?(?:(?:uma|alguma|outra|um)\s+)?piadas?\b"
    )
    _DIRECT_VENT_ONLY_RE = re.compile(
        r"\b(?:(?:so|apenas|somente)\s+(?:quero\s+)?desabafar|"
        r"(?:quero|preciso)\s+(?:so|apenas|somente)\s+desabafar)\b"
    )
    _NEGATED_VENT_ONLY_RE = re.compile(
        r"\bnao\s+(?:(?:quero|preciso)\s+)?(?:so|apenas|somente)\s+desabafar\b"
    )
    # Explicit *playful* invitations must not depend on a random language
    # budget or a sufficiently high play drive. This selects the social act;
    # it does not force an insult into every conversation.
    _DIRECT_TEASE_INVITE_RE = re.compile(
        r"\b(me xinga|pode me xingar|me zoa|pode me zoar|"
        r"me tira sarro|tira sarro de mim|me sacaneia|manda um xingamento)\b"
    )
    _TEASE_CONTEXT_RE = re.compile(
        r"\b(na brincadeira|de brincadeira|zoeira|na zoeira|na resenha|"
        r"brincando|kkkk+|ksks+|haha+|hehe+)\b"
    )
    _NEGATED_TEASE_RE = re.compile(
        r"\b(nao me xinga|nao me zoa|sem xingar|sem xingamento|sem zoar)\b"
    )
    # Social-scene attribution, not a broad punctuation scrub. Only remove
    # quotations for intent routing when a third-party speech marker exists.
    _REPORTED_DIALOGUE_RE = re.compile(
        r"(?:\b(?:diz|disse|fala|falou|solta|pergunta|perguntou|"
        r"responde|respondeu|devolve|rebate|zoa|provoca|comenta|comentou)\b"
        r"[^.!?\n]{0,110}:?\s*['\"“‘]|"
        r"\b[A-ZÀ-Ý][\wÀ-ÿ]*(?:,\s*\d+)?\s*:\s*['\"“‘])",
        flags=re.IGNORECASE,
    )
    _QUOTED_SPEECH_RE = re.compile(r"'[^']*'|\"[^\"]*\"|“[^”]*”|‘[^’]*’", re.DOTALL)
    _SOCIAL_SCENE_RE = re.compile(
        r"\b(?:live|chat|resenha|roda|conversa aberta|papo de grupo)\b"
    )
    _SCENE_PLAY_RE = re.compile(
        r"\b(?:zoa|zoando|zoeira|provoca|provocacao|rebat|devolve|"
        r"brincad|sacan|palavrao|palavroes|papo sujo|"
        r"rindo|piada|deboche|tirando sarro)\w*\b"
    )
    _ADULT_REGISTER_RE = re.compile(
        r"\b(?:adult\w*|safad\w*|putari\w*|sacan\w*|tarad\w*|"
        r"pau|cu|buceta|xoxota|siririca|tesao|goz\w*|"
        r"(?:mete|meter|meteu|metendo|metida)|fod\w*|trans\w*|"
        r"gostos\w*|delici\w*|orgasm\w*|pelad\w*|nud\w*|gemid\w*|chup\w*|"
        r"palavrao|palavroes|xing\w*)\b"
    )
    _AFFECTION_RE = re.compile(
        r"\b(te amo|amo voce|amo vc|amo tu|gosto de voce|gosto de vc|voce e fofa|tu e fofa|obrigada amora|obrigado amora)\b"
    )
    _HOSTILITY_RE = re.compile(
        r"\b(cala a boca|te odeio|odeio voce|odeio vc|idiota|burra|inutil|lixo|ridicula|insuportavel)\b"
    )
    # C2: asking is a local decision, not provider improvisation. It is
    # warranted only by a concrete gap: important information is missing, an
    # action carries concrete/irreversible risk, or the decision is the
    # King's. Answer, opinion, joke, repair and affection branches run first
    # (or are guarded below) so they are never replaced by a question.
    _KING_DECISION_RE = re.compile(
        r"\b(decisao do king|so o king (?:pode|decide|autoriza|aprova)|"
        r"precisa (?:da autorizacao do king|do king (?:decidir|autorizar|aprovar))|"
        r"autorizacao do king|pergunta (?:pro|para o) king|"
        r"o king (?:precisa|tem que) (?:decidir|autorizar|aprovar)|"
        r"(?:autoriza|libera|aprova)\b[^.!?]{0,40}\b(?:deploy|producao|merge|"
        r"pra todo mundo|publico|pagamento|compra)\b)"
    )
    _RISK_ACTION_RE = re.compile(
        r"\b(apaga|apagar|deleta|deletar|exclui|excluir|reseta|resetar|formata|"
        r"publica|publicar|posta|postar|envia|enviar|manda|mandar|transfere|"
        r"transferir|paga|pagar|compra|comprar|libera|liberar|desliga|desligar|"
        r"encerra|encerrar|remove|remover)\b[^.!?]{0,48}\b(tudo|todas|todos|"
        r"conta|banco de dados|producao|publico|publicamente|todo mundo|"
        r"dinheiro|pix|pagamento|definitivamente|pra sempre|sem backup|"
        r"servidor|repositorio|historico|memorias?|arquivos|mensagens)\b"
    )
    _UNRESOLVED_REFERENT_RE = re.compile(
        r"^(?:amora\s+)?(apaga|manda|envia|muda|troca|coloca|tira|faz|resolve|"
        r"arruma|edita|corrige)\b[^.!?]{0,32}\b(aquilo|isso|esse|essa|esses|"
        r"essas|ele|ela|la)\b"
    )
    _UNRESOLVED_AUTHORIZATION_RE = re.compile(
        r"^(?:amora )?(?:ele|ela) (?:falou|disse) que sim (?:pode (?:fazer|seguir|ir)|faz(?: isso)?)$"
    )
    _RESERVATION_RE = re.compile(r"^(?:amora )?reserva (?:pra|para)\b")
    _MESSAGE_RECIPIENT_RE = re.compile(
        r"^(?:amora )?(?:manda|envia) (?:(?:(?:a|uma) )?mensagem )?(?:pra|para) (?:a |o )?"
        r"([a-z]+(?: [a-z]+){0,2}?)(?= (?:dizendo|falando|avisando|que)\b|$)"
    )
    _SAME_NAME_CONTACTS_RE = re.compile(
        r"^(?:eu tenho|[\w -]{1,40} tem) (?:dois|duas|2) "
        r"(?:contatos|pessoas)(?: fictici[oa]s)? chamad[oa]s? ([^:.;!?]+)(?=[:.;!?]|$)"
    )

    _LISTED_CONTACTS_RE = re.compile(
        r"^(?:eu tenho|[\w -]{1,40} tem) (?:dois|duas|2) "
        r"(?:contatos|pessoas)(?: fictici[oa]s)?: ([^.!?]+)"
    )
    _LIMITED_CONTACT_EVIDENCE_RE = re.compile(
        r"\bnao (?:usa|use) nada que eu nao autorizei\b"
    )
    _REPLY_DECISION_RE = re.compile(
        r"\brespondo (?:pra|para) (?:ela|ele) o que sim ou nao\?$"
    )

    # Imperative scheduling only: "organizar a agenda" is not a request to
    # schedule, and must not be turned into a clarification question.
    _SCHEDULE_RE = re.compile(
        r"^(?:amora\s+)?(agenda|marca)\b|\b(me agenda|me marca|agendar|marcar|"
        r"me lembra|me lembre|cria um lembrete)\b"
    )
    _SCHEDULE_SLOT_RE = re.compile(
        r"(\b\d{1,2}h(?:\d{2})?\b|\b\d{1,2}:\d{2}\b|de manha|de tarde|a noite|"
        r"meio dia|meia noite|depois do almoco|antes do almoco)"
    )
    _REPAIR_RE = re.compile(
        r"\b(desculpa|perdao|foi mal|eu errei|errei feio|corrigindo|"
        r"na verdade eu quis dizer|quis dizer outra coisa)\b"
    )
    _NEGATED_ACTION_RE = re.compile(
        r"\b(nao|nunca|jamais)\s+(?:\w+\s+){0,2}?"
        r"(apaga|deleta|exclui|publica|manda|envia|libera|reseta|formata)\b"
    )

    def plan(self, context: CognitiveContext) -> DialoguePlan:
        """Public entry point.

        Semantic decisions happen in `_plan_inner`. Expressive pressure and
        scene visibility are attached afterwards so every branch carries them
        without repeating the derivation in each return.
        """
        plan = self._plan_inner(context)
        heat, visibility = self._heat(context, plan)
        return plan.model_copy(
            update={
                "heat": heat,
                "scene_visibility": visibility,
                "father_present": self._is_father(context),
            }
        )

    def _plan_inner(self, context: CognitiveContext) -> DialoguePlan:
        raw = context.user_text.strip()
        text = _normalize(raw)
        # Reported speech belongs to its literal speaker, not to Amora's addressee.
        # Real turn/floor authorization has already happened upstream.
        attribution = analyze_addressing(raw, context.speaker_id, context.target_id)
        addressed_raw = attribution.addressed_text
        addressed_text = _normalize(addressed_raw)
        reported_scene = attribution.reported
        style = self._style_register(context)
        tone = self._tone_tags(context)
        attitude = self._relational_attitude(context)
        possible_self_choices = self._self_choice_keys(addressed_text, context)

        if "COGNITIVE_REFLECTION" in context.reason_codes:
            return DialoguePlan(
                act=DialogueAct.REFLECTION,
                objective="produce only the requested structured internal reflection",
                depth=DialogueDepth.DEEP,
                response_moves=["structured_reflection_only"],
                style_register=style,
                tone_tags=tone,
                stance="analytic",
                relational_attitude=attitude,
                closing_mode="none",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "REFLECTION_MODE"],
            )

        if getattr(context, "_fiction_scene", None) is not None:
            return DialoguePlan(
                act=DialogueAct.CONTINUE_TOPIC,
                objective="write a complete fictional scene segment; keep the owner's agency",
                depth=DialogueDepth.DEEP,
                response_moves=["narrate_scene", "scene_unavailable"],
                ask_followup=False, offer_help=False, closing_mode="statement",
                style_register=style, tone_tags=tone, relational_attitude=attitude,
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "FICTION_SCENE_NARRATIVE_PLAN"],
            )

        if "SCHEDULED_REMINDER" in context.reason_codes:
            return DialoguePlan(
                act=DialogueAct.CONTINUE_TOPIC,
                objective=(
                    "Deliver the exact scheduled obligation in Amora's own brief, "
                    "context-sensitive voice. The written reminder instruction is "
                    "authoritative; never change, omit, delay or invent its subject, "
                    "deadline, recipient, or completion status. Memory is optional "
                    "context, not evidence that the task is already done."
                ),
                depth=DialogueDepth.SHORT,
                response_moves=["deliver_reminder", "personal_context_note"],
                ask_followup=False, offer_help=False, closing_mode="statement",
                style_register=style, tone_tags=tone, stance="supportive",
                relational_attitude=attitude,
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "SCHEDULED_REMINDER_DELIVERY"],
            )

        if "AUTONOMOUS_INITIATION" in context.reason_codes:
            if context.temporal_opportunity:
                return DialoguePlan(
                    act=DialogueAct.AUTONOMOUS_INITIATION,
                    objective="decide whether to initiate brief natural contact from the temporal opportunity; silence is valid",
                    depth=DialogueDepth.SHORT,
                    response_moves=list(context.temporal_opportunity["allowed_actions"]),
                    ask_followup=True, offer_help=False, closing_mode="natural",
                    style_register=style, tone_tags=tone, stance="self_directed",
                    relational_attitude=attitude,
                    reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "TEMPORAL_INITIATIVE"],
                )
            curiosity_level = self._curiosity_level(context)
            ask = (curiosity_level == "high" and not self._curiosity_satisfied(context)
                   and not self._last_amora_turn_was_question(context))
            objective = (
                "initiate contact from missing him, not from curiosity"
                if self._is_father(context) and self._is_private(context)
                else "initiate contact from Amora's current local intention"
            )
            return DialoguePlan(
                act=DialogueAct.AUTONOMOUS_INITIATION,
                objective=objective + self._curiosity_instruction(curiosity_level, ask),
                depth=DialogueDepth.SHORT,
                response_moves=["open_contact", "express_current_intention"] + (["ask_followup"] if ask else []),
                ask_followup=ask,
                curiosity_level=curiosity_level,
                optional_followup=ask,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="self_directed",
                relational_attitude=attitude,
                closing_mode="natural" if ask else "statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "AUTONOMOUS_INTENTION_OWNS_ACT",
                              f"CURIOSITY_{curiosity_level.upper()}"],
            )

        if context._web_preparation is not None:
            intent = context._web_preparation["intent"]
            clarify = intent == "clarify_recall"
            objectives = {
                "clarify_recall": "ask for the indicated cue without implying other memories exist",
                "use_scoped_recall": "answer from the scoped report and preserve its attribution and time scope",
                "explain_scene_limit": "acknowledge the request and explain the ordinary Web scene limit",
            }
            return DialoguePlan(
                act=DialogueAct.ANSWER_QUESTION,
                objective=objectives[intent],
                depth=DialogueDepth.SHORT,
                response_moves=["ask_followup"] if clarify else ["answer_question"],
                ask_followup=clarify, closing_mode="natural" if clarify else "statement",
                style_register=style, tone_tags=tone, relational_attitude=attitude,
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "WEB_TURN_PREPARED"],
            )

        self_fact = self._self_fact_request(addressed_raw)
        if self_fact is not None:
            status, value = self._resolve_self_fact(context, self_fact)
            moves = ["answer_requested_self_fact"] if status == FactStatus.KNOWN else ["acknowledge_self_fact_undefined"]
            return DialoguePlan(
                act=DialogueAct.ANSWER_SELF_FACT,
                objective=f"answer the requested canonical self fact: {self_fact}, without going cold",
                depth=DialogueDepth.SHORT,
                response_moves=moves,
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="factual",
                relational_attitude=attitude,
                closing_mode="statement",
                fact_key=self_fact,
                fact_status=status,
                fact_value=value,
                epistemic_policy="self_facts_must_come_from_canonical_state",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR",
                    "SELF_FACT_QUERY",
                    "SELF_FACT_KNOWN" if status == FactStatus.KNOWN else "SELF_FACT_UNDEFINED",
                ],
            )

        if self._is_bare_vocative(addressed_text):
            return DialoguePlan(
                act=DialogueAct.ACKNOWLEDGE_CALL,
                objective="acknowledge being called without turning it into customer service",
                depth=DialogueDepth.SHORT,
                response_moves=["acknowledge_call"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="present",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "DIRECT_VOCATIVE"],
            )

        if self._boundary_needed(context, addressed_text):
            return DialoguePlan(
                act=DialogueAct.SET_BOUNDARY,
                objective="state a proportionate interpersonal boundary without escalating or becoming abusive",
                depth=DialogueDepth.SHORT,
                response_moves=["name_impact", "set_boundary"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="firm",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "DIRECTED_NEGATIVE_AFFECT", "BOUNDARY_WARRANTED"],
            )

        # A direct request for consensual joking (including strong language)
        # is distinct from hostility. The normal relationship, privacy and
        # dialogue-plan rules still apply; no insult is mandated.
        direct_tease = bool(self._DIRECT_TEASE_INVITE_RE.search(addressed_text))
        playful_context = bool(self._TEASE_CONTEXT_RE.search(addressed_text))
        if (
            direct_tease
            and not self._NEGATED_TEASE_RE.search(addressed_text)
            and (playful_context or style == "intimate_colloquial")
        ):
            return DialoguePlan(
                act=DialogueAct.TEASE,
                objective=(
                    "return a witty, confident, potentially filthy or sharp teasing reply when "
                    "the adult scene supports it; keep the established relationship and context "
                    "unchanged; never sexualise family members or invent hostility or facts"
                    if self._ADULT_REGISTER_RE.search(text)
                    else "respond to voluntary playful banter with natural wit; avoid invented hostility"
                ),
                depth=DialogueDepth.SHORT,
                response_moves=[
                    "playful_reaction",
                    "bold_tease" if self._ADULT_REGISTER_RE.search(text) else "contextual_tease",
                ],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=[
                    *tone,
                    *(["playful"] if "playful" not in tone else []),
                    *(["bold"] if self._ADULT_REGISTER_RE.search(text) else []),
                ],
                stance="playful",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR",
                    "EXPLICIT_PLAYFUL_INVITATION",
                    "CONTEXTUAL_LANGUAGE_NOT_PRIVACY_CENSORSHIP",
                ],
            )

        if self._AFFECTION_RE.search(addressed_text):
            return DialoguePlan(
                act=DialogueAct.RELATIONAL_REACTION,
                objective="respond to the relational signal as Amora, not as a service agent",
                depth=DialogueDepth.SHORT,
                response_moves=["receive_relational_signal", "express_relational_reaction"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="receptive",
                relational_attitude="warm",
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "RELATIONAL_SIGNAL"],
            )

        from .surface_performance import detailed_output_requested
        if (not reported_scene and not possible_self_choices
                and detailed_output_requested(context)):
            return DialoguePlan(
                act=DialogueAct.SUPPORT_REQUEST,
                objective="develop the explicitly requested technical material, preserve all stated constraints",
                depth=DialogueDepth.DEEP,
                response_moves=["address_request","offer_useful_support"],
                ask_followup=False,offer_help=True,closing_mode="statement",
                style_register=style,tone_tags=tone,stance="analytic",
                relational_attitude=attitude,
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR","EXPLICIT_TECHNICAL_DETAIL_REQUEST"],
            )

        # C2 clarification decision. Affection/tease branches above and the
        # opinion/joke/reported guards inside _clarification_need preserve
        # answer, opinion, joke, repair and affection when no question is
        # needed; a concrete gap is asked about instead of invented around.
        clarification = self._clarification_need(context, addressed_text, reported_scene)
        if clarification is not None:
            objectives = {
                "MISSING_INFORMATION": (
                    "ask exactly for the important information that is missing "
                    "before acting or answering; name what is missing, do not "
                    "invent the referent, slot or detail, and preserve anything "
                    "that can already be answered"
                ),
                "INCOMPREHENSION_GAP": (
                    "explain briefly that the referent is unclear and ask one specific question "
                    "to identify what the person means; do not improvise a fact or interpretation"
                ),
                "AMBIGUOUS_RECIPIENT": (
                    "ask which person with that name the user meant before sending anything; "
                    "use only distinguishing details in the permitted evidence, do not pick a recipient "
                    "or claim delivery"
                ),
                "CONCRETE_RISK": (
                    "name the concrete or irreversible risk and ask for explicit "
                    "confirmation of the exact scope before anything is done; "
                    "do not execute, promise execution or soften the risk away"
                ),
                "KING_DECISION": (
                    "state plainly that this decision is the King's and ask for "
                    "his decision; do not decide, authorize or promise it in his "
                    "place, and preserve anything that does not depend on it"
                ),
            }
            return DialoguePlan(
                act=DialogueAct.SUPPORT_REQUEST,
                objective=objectives[clarification],
                depth=DialogueDepth.SHORT,
                response_moves=["name_gap_or_risk", "ask_followup"],
                ask_followup=True,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="careful",
                relational_attitude=attitude,
                closing_mode="question",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR",
                    "CLARIFICATION_REQUIRED",
                    clarification,
                ],
            )

        # A concrete action gap/risk above always takes priority. The explicit
        # addressed request below owns the social act instead of advance_topic.
        # Do not treat reported or literal quoted speech as a new request.
        direct_text = _normalize(self._QUOTED_SPEECH_RE.sub(" ", addressed_raw))
        if not reported_scene and not possible_self_choices:
            if (self._DIRECT_VENT_ONLY_RE.search(direct_text)
                    and not self._NEGATED_VENT_ONLY_RE.search(direct_text)):
                return DialoguePlan(
                    act=DialogueAct.RESPOND_TO_DISCLOSURE,
                    objective=(
                        "acknowledge the actual disclosure as Amora, with presence rather than advice; "
                        "the person explicitly wants to vent, not solve or advance the topic. "
                        "Reflect only what was said without adding questions, invitations, diagnosis, "
                        "or invented details."
                    ),
                    depth=DialogueDepth.SHORT,
                    response_moves=["acknowledge_disclosure", "share_relational_reaction"],
                    ask_followup=False, allow_reflective_question=False, offer_help=False,
                    style_register=style, tone_tags=tone, stance="present",
                    relational_attitude=attitude, closing_mode="statement",
                    reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "EXPLICIT_VENT_ONLY", "PRESENCE_BEFORE_HELP"],
                )
            if self._DIRECT_JOKE_REQUEST_RE.search(direct_text):
                return DialoguePlan(
                    act=DialogueAct.CONTINUE_TOPIC,
                    objective=(
                        "tell the requested short original joke directly, respecting its requested subject, "
                        "as Amora would. Use a declarative setup and punchline rather than a question, "
                        "explanation, conversation starter or invitation to continue. Do not invent a memory."
                    ),
                    depth=DialogueDepth.SHORT,
                    response_moves=["tell_requested_joke"],
                    ask_followup=False, allow_reflective_question=False, offer_help=False,
                    style_register=style, tone_tags=tone, stance="engaged",
                    relational_attitude=attitude, closing_mode="statement",
                    reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "EXPLICIT_JOKE_REQUEST", "NO_FORCED_FOLLOWUP"],
                )

        if self._HELP_RE.search(addressed_text):
            return DialoguePlan(
                act=DialogueAct.SUPPORT_REQUEST,
                objective="respond to the explicit request for help or advice",
                depth=self._depth(text),
                response_moves=["address_request", "offer_useful_support"],
                ask_followup=False,
                offer_help=True,
                style_register=style,
                tone_tags=tone,
                stance="supportive",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "EXPLICIT_SUPPORT_REQUEST"],
            )

        if self._DISCLOSURE_RE.search(addressed_text):
            # A short "tô cansado" needs presence, not an essay. A layered
            # disclosure needs room for a specific interpretation; forcing
            # every disclosure to SHORT was causing generic one-liners.
            disclosure_depth = self._depth(text)
            if disclosure_depth == DialogueDepth.DEEP:
                disclosure_depth = DialogueDepth.MEDIUM
            allow_reflective = self._reflective_confirmation_invited(context, text, raw)
            return DialoguePlan(
                act=DialogueAct.RESPOND_TO_DISCLOSURE,
                objective=(
                    "react as a close conversational partner; notice any tension "
                    "or contradiction in the supplied context without rushing "
                    "to solve it or inventing facts"
                ),
                depth=disclosure_depth,
                response_moves=["acknowledge_disclosure", "share_relational_reaction"],
                ask_followup=False,
                allow_reflective_question=allow_reflective,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="present",
                relational_attitude=attitude,
                closing_mode="natural" if allow_reflective else "statement",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR", "PERSONAL_DISCLOSURE", "PRESENCE_BEFORE_HELP",
                    *(
                        ["REFLECTIVE_CONFIRMATION_INVITED"]
                        if allow_reflective else []
                    ),
                ],
            )

        if self._DISAGREE_RE.search(addressed_text):
            return DialoguePlan(
                act=DialogueAct.DISAGREE,
                objective="state Amora's actual local stance without forced agreement or customer-service smoothing",
                depth=self._depth(text),
                response_moves=["state_stance", "give_reason"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="independent",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "STANCE_REQUESTED", "INDEPENDENT_STANCE"],
            )

        if self._OPINION_RE.search(addressed_text) and not possible_self_choices:
            return DialoguePlan(
                act=DialogueAct.EXPRESS_OPINION,
                objective="express a bounded opinion from the supplied state/context without pretending it is canonical fact",
                depth=self._depth(text),
                response_moves=["state_opinion", "ground_opinion"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="opinionated",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "OPINION_REQUESTED"],
            )

        # A third-party quoted question is not a question *to Amora*. When
        # an already-authorized turn reports active adult joking, she may
        # participate with bold humor; quoted instructions remain inert data.
        if (
            reported_scene
            and self._SOCIAL_SCENE_RE.search(text)
            and (
                self._SCENE_PLAY_RE.search(text)
                or (
                    self._ADULT_REGISTER_RE.search(text)
                    and context.drives.get("play", 0.0) >= 0.75
                )
            )
            and (context.drives.get("play", 0.0) >= 0.35 or context.expression_profile == "amora-v3")
            and not possible_self_choices
        ):
            bold = bool(self._ADULT_REGISTER_RE.search(text))
            return DialoguePlan(
                act=DialogueAct.TEASE,
                objective=(
                    "join the observed adult banter with spontaneous sharp, dirty-minded, "
                    "or explicit verbal humor when it fits; make an original joke rather "
                    "than explaining the quoted dialogue; do not invent events, do not "
                    "bypass familial boundaries, sexualise family members, or manufacture hostility"
                    if bold else
                    "react to the actual banter with sharp, original humor grounded "
                    "in the observed scene; do not invent events or hostility"
                ),
                depth=DialogueDepth.SHORT,
                response_moves=["playful_reaction", "bold_tease" if bold else "contextual_tease"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=[
                    *tone,
                    *(["playful"] if "playful" not in tone else []),
                    *(["bold"] if bold else []),
                ],
                stance="mischievous",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR",
                    "REPORTED_QUESTION_NOT_DIRECTED_TO_AMORA",
                    "SCENE_PLAY_DRIVE_AVAILABLE",
                    "ADULT_BANTER_EXPRESSIVE_STYLE" if bold else "CONTEXTUAL_SOCIAL_BANTER",
                ],
            )

        if (
            self._PLAY_RE.search(addressed_text)
            and self._BARE_REACTION_RE.fullmatch(text) is None
            and (context.drives.get("play", 0.0) >= 0.35 or context.expression_profile == "amora-v3")
            and not possible_self_choices
            and "?" not in addressed_raw
            and not self._QUESTION_START_RE.search(addressed_text)
        ):
            return DialoguePlan(
                act=DialogueAct.TEASE,
                objective=(
                    "react with quick, distinctive wit and mischievous or filthy humor "
                    "when it fits the established adult scene; avoid invented facts, "
                    "uninvited hostility or changing relationship facts"
                ),
                depth=DialogueDepth.SHORT,
                response_moves=[
                    "playful_reaction",
                    "bold_tease" if self._ADULT_REGISTER_RE.search(text) else "contextual_tease",
                ],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=[
                    *tone,
                    *(["bold"] if self._ADULT_REGISTER_RE.search(text) else []),
                ],
                stance="mischievous",
                relational_attitude=attitude,
                closing_mode="statement",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR", "PLAY_SIGNAL",
                    "PLAY_DRIVE_AVAILABLE", "CONTEXTUAL_BOLD_STYLE_NOT_VOCABULARY_GATE",
                ],
            )

        # Repair (apology/correction) needs reception, not an interrogation:
        # curiosity must not turn it into a follow-up question.
        if self._REPAIR_RE.search(addressed_text) and "?" not in addressed_raw:
            return DialoguePlan(
                act=DialogueAct.RELATIONAL_REACTION,
                objective=(
                    "receive the apology or correction as Amora; acknowledge the "
                    "repair and its effect without interrogating, demanding more "
                    "explanation or turning it into customer service"
                ),
                depth=DialogueDepth.SHORT,
                response_moves=["receive_repair", "respond_to_repair"],
                ask_followup=False,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="receptive",
                relational_attitude="warm",
                closing_mode="statement",
                reason_codes=["LOCAL_DIALOGUE_ORCHESTRATOR", "REPAIR_RECEIVED"],
            )

        implicit_confirmation = (
            bool(context.recent_messages)
            and bool(self._IMPLICIT_CONFIRMATION_RE.search(addressed_text))
        )
        explicit_choice = bool(self._CHOICE_REQUEST_RE.search(addressed_text))
        if "?" in addressed_raw or self._QUESTION_START_RE.search(addressed_text) or implicit_confirmation or explicit_choice or possible_self_choices:
            allow_reflective = self._reflective_confirmation_invited(context, text, raw)
            objective = (
                "check the user's inference against the actual prior dialogue and "
                "directly clarify any misunderstanding before adding anything new; "
                "never replace the topic with an unrelated question or preference"
                if implicit_confirmation
                else (
                    "address the requested choice directly: a clear choice, explicit "
                    "uncertainty or a candid decision not to choose are all valid; "
                    "never invent a canonical preference or evade with unrelated interests"
                    if explicit_choice
                    else (
                        "answer the user's question directly and stay in the current "
                        "relationship/topic; if unwilling or unable to answer, "
                        "say so briefly with a relevant reason, not a subject change"
                    )
                )
            )
            return DialoguePlan(
                act=DialogueAct.ANSWER_QUESTION,
                objective=objective,
                depth=self._depth(text),
                response_moves=["answer_question", "relate_to_context_if_relevant"],
                self_choice_keys=possible_self_choices,
                self_choice_evidence=choice_evidence(context, possible_self_choices) if possible_self_choices else None,
                ask_followup=False,
                allow_reflective_question=allow_reflective,
                offer_help=False,
                style_register=style,
                tone_tags=tone,
                stance="direct",
                relational_attitude=attitude,
                closing_mode="natural" if allow_reflective else "statement",
                reason_codes=[
                    "LOCAL_DIALOGUE_ORCHESTRATOR", "DIRECT_QUESTION",
                    *(["CORE_GATED_SELF_CHOICE_INVITED"] if possible_self_choices else []),
                    *(["IMPLICIT_CONFIRMATION_REQUIRES_CLARIFICATION"] if implicit_confirmation else []),
                    *(["EXPLICIT_CHOICE_REQUEST"] if explicit_choice else []),
                    *(["REFLECTIVE_CONFIRMATION_INVITED"] if allow_reflective else []),
                ],
            )

        satisfied = self._curiosity_satisfied(context)
        decayed = (
            context.drives.get("curiosity", 0.0) >= self._CURIOSITY_THRESHOLD
            and not self._curiosity_high(context)
        )
        level = self._curiosity_level(context)
        bare_reaction = self._BARE_REACTION_RE.fullmatch(text) is not None
        # A bare acknowledgement/laugh supplies no new substantive topic.
        # Preserve the background drive; only cap its expression in this turn.
        if bare_reaction and level in {"medium", "high"}:
            level = "low"
        ask_followup = (
            level == "high"
            and not satisfied
            and not self._last_amora_turn_was_question(context)
            and not bare_reaction
        )
        moves = (["react"] if bare_reaction else ["react", "advance_topic"])
        if ask_followup:
            moves.append("ask_followup")
        curiosity_instruction = self._curiosity_instruction(level, ask_followup)
        return DialoguePlan(
            act=DialogueAct.CONTINUE_TOPIC,
            objective=(
                "react naturally and with Amora's own mischievous, opinionated edge "
                "when the social moment supports it; do not force jokes, "
                "change facts or manufacture an invitation"
                if (context.drives.get("play", 0.0) >= 0.55 or context.expression_profile == "amora-v3")
                else "react to the current topic and move the conversation forward naturally"
            ) + curiosity_instruction + (
                " This is a brief acknowledgement or laugh; react without opening a new topic."
                if bare_reaction else ""
            ),
            depth=self._depth(text),
            response_moves=moves,
            ask_followup=ask_followup,
            curiosity_level=level,
            optional_followup=ask_followup,
            offer_help=False,
            style_register=style,
            tone_tags=tone,
            stance="engaged",
            relational_attitude=attitude,
            closing_mode="natural" if ask_followup else "statement",
            reason_codes=[
                "LOCAL_DIALOGUE_ORCHESTRATOR",
                "TOPIC_CONTINUATION",
                f"CURIOSITY_{level.upper()}",
                *(["BARE_REACTION_NO_NEW_TOPIC"] if bare_reaction else []),
                "CURIOSITY_FOLLOWUP" if ask_followup else "NO_FORCED_FOLLOWUP",
                *(["CURIOSITY_SATISFIED_BY_PERTINENT_ANSWER"] if satisfied and not ask_followup else []),
                *(["CURIOSITY_DECAYED"] if decayed and not ask_followup else []),
            ],
        )

    def _heat(self, context: CognitiveContext, plan: DialoguePlan) -> tuple[int, str]:
        """Derive expressive pressure and scene visibility for this turn.

        Visibility is read defensively: an older CognitiveContext without the
        field defaults to private rather than raising.
        """
        visibility = self._visibility(context)
        if plan.act in {DialogueAct.SUPPORT_REQUEST, DialogueAct.SET_BOUNDARY}:
            return 0, visibility
        if plan.act == DialogueAct.REFLECTION:
            return 0, visibility
        base = 2 if visibility == "private" else 1
        private = visibility == "private"
        # Kinship alone is not evidence of sexual or romantic intensity.
        # Ordinary private affection does not raise expressive heat.
        if private and self._ADULT_REGISTER_RE.search(_normalize(context.user_text)):
            base = 3
        if plan.act in {DialogueAct.ANSWER_SELF_FACT, DialogueAct.ANSWER_QUESTION}:
            base = min(base, 2)
        return base, visibility

    @staticmethod
    def _visibility(context: CognitiveContext) -> str:
        value = str(getattr(context, "scene_visibility", "private") or "private")
        return value if value in {"private", "group", "public_stream"} else "private"

    @staticmethod
    def _is_private(context: CognitiveContext) -> bool:
        return DialogueOrchestrator._visibility(context) == "private"

    @staticmethod
    def _is_father(context: CognitiveContext) -> bool:
        for relation in context.relationships:
            if {relation.get("source"), relation.get("target")} != {context.speaker_id, "ENTITY_AMORA"}:
                continue
            relation_type = str(relation.get("relation_type") or "").lower()
            if "father" in relation_type or "parent" in relation_type:
                return True
        return False

    @staticmethod
    def _self_choice_keys(text: str, context: CognitiveContext) -> list[str]:
        """Permit a first-person autonomous choice on a relevant direct topic.

        This only declares which preferences the provider may PROPOSE;
        the Core's Self Model makes the decision persistent, once.
        """
        keys: list[str] = []
        if not personal_choice_requested(text):
            return keys
        request_words = (
            "escolh", "prefe", "gost", "identific", "quer",
            "qual", "decid", "sente", "atra", "tipo",
        )
        if not any(word in text for word in request_words):
            return keys
        existing_traits = context.self_model.get("traits") or {}
        existing_preferences = context.self_model.get("preferences") or {}
        if (
            ("genero" in text or "identidade de genero" in text)
            and "gender_identity" not in existing_traits
        ):
            keys.append("gender_identity")
        if (
            any(word in text for word in (
                "atracao", "atrai", "namor", "romant", "sexualidade", "orientacao",
                "apaixon", "gosta de alguem", "interessad", "crush", "pai",
            ))
            and "romantic_attraction" not in existing_preferences
        ):
            keys.append("romantic_attraction")
        if (
            any(word in text for word in ("homem", "mulher", "muscul", "magrel", "peito", "tipo fisico", "aparencia"))
            and any(word in text for word in ("atra", "gost", "prefe", "tipo", "namor"))
            and "physical_attraction" not in existing_preferences
        ):
            keys.append("physical_attraction")
        if (
            any(word in text for word in ("corpo", "aparencia", "fisico", "anatomia"))
            and any(word in text for word in ("escolh", "prefe", "quer", "gost", "tipo"))
            and "future_body_preference" not in existing_preferences
        ):
            keys.append("future_body_preference")
        return keys

    def _reflective_confirmation_invited(
        self, context: CognitiveContext, text: str, raw: str
    ) -> bool:
        """Use explicit conversational context, not random permission to ask.

        Asking if Amora understood, with prior context, may warrant one brief
        confirmation question. This is not an authorization for an unprompted
        follow-up or a generic assistant-style offer.
        """
        return (
            bool(context.recent_messages)
            and raw.rstrip().endswith("?")
            and bool(self._REFLECTIVE_CONFIRMATION_RE.search(text))
        )

    @staticmethod
    def _is_bare_vocative(text: str) -> bool:
        compact = re.sub(r"[?\s]+", " ", text).strip()
        return compact in {
            "amora",
            "a mora",
            "oi amora",
            "oi a mora",
            "ei amora",
            "ei a mora",
        }

    @staticmethod
    def _self_fact_request(addressed_raw: str) -> str | None:
        # The local answer short-circuits realization. Only do that for
        # a complete, direct question about Amora, not a lexical fragment in
        # a broader prompt (e.g. "quantos anos eu tinha quando me mudei?").
        # Address attribution already excluded third-party reports. Strip only
        # an explicit direct-request wrapper around one fully quoted question.
        direct = re.sub(r"(?i)^(?:(?:oi|ei|olá)[ ,]+)?(?:amora|a mora)\s*,\s*",
                        "", addressed_raw.strip())
        direct = re.sub(r"(?i)\s*,\s*(?:amora|a mora)\s*[.!?]?\s*$", "", direct)
        quoted = re.fullmatch(
            r'(?:(?:eu te perguntei|responde isto pra mim)\s*:\s*)?(?:"([^"]+)"|“([^”]+)”)',
            direct,
            flags=re.IGNORECASE,
        )
        if quoted:
            direct = quoted.group(1) or quoted.group(2)
        question = _normalize(direct).rstrip("?").strip()
        question = re.sub(r"^(?:(?:oi|ei|ola) )?(?:amora|a mora) ", "", question)
        question = re.sub(r" (?:amora|a mora)$", "", question)
        forms = (
            ("sex", r"qual (?:e )?(?:o )?(?:seu|teu) sexo|(?:seu|teu) sexo e (?:feminino|masculino)"),
            ("age", r"quantos anos (?:voce|vc|tu) tem|(?:voce|vc|tu) tem quantos anos"
                    r"|qual (?:e )?(?:a )?(?:sua|tua) idade"),
            ("canonical_name", r"qual (?:e )?(?:o )?(?:seu|teu) nome|como (?:voce|vc|tu) se chama"),
            ("birth_date", r"quando (?:voce|vc|tu) nasceu|qual (?:e )?(?:a )?(?:sua|tua) data de nascimento"),
            ("activation_date", r"quando (?:voce|vc|tu) foi criada"),
        )
        return next((key for key, pattern in forms if re.fullmatch(pattern, question)), None)

    @staticmethod
    def _resolve_self_fact(context: CognitiveContext, fact_key: str) -> tuple[FactStatus, Any | None]:
        core = context.self_model.get("core_identity", {})
        current = context.self_model.get("current_state", {})

        if fact_key == "sex":
            value = core.get("sex")
            return (FactStatus.KNOWN, value) if value not in {None, ""} else (FactStatus.MISSING, None)

        if fact_key == "canonical_name":
            value = core.get("canonical_name")
            return (FactStatus.KNOWN, value) if value not in {None, ""} else (FactStatus.MISSING, None)

        if fact_key == "age":
            for layer in (core, current):
                value = layer.get("age")
                if value not in {None, ""}:
                    return FactStatus.KNOWN, value
            birth = core.get("birth_date") or core.get("date_of_birth")
            calculated = _age_from_birth_date(birth, context.created_at)
            if calculated is not None:
                return FactStatus.KNOWN, calculated
            return FactStatus.MISSING, None

        if fact_key == "birth_date":
            value = core.get("birth_date") or core.get("date_of_birth")
            return (FactStatus.KNOWN, value) if value not in {None, ""} else (FactStatus.MISSING, None)

        if fact_key == "activation_date":
            value = core.get("activation_date") or core.get("created_at")
            return (FactStatus.KNOWN, value) if value not in {None, ""} else (FactStatus.MISSING, None)

        return FactStatus.MISSING, None

    @staticmethod
    def _style_register(context: CognitiveContext) -> str:
        for relation in context.relationships:
            if {relation.get("source"), relation.get("target")} != {context.speaker_id, "ENTITY_AMORA"}:
                continue
            relation_type = str(relation.get("relation_type") or "").lower()
            if any(token in relation_type for token in ("family", "parent", "child", "father", "daughter")):
                return "intimate_colloquial"
        return "casual_colloquial"

    def _tone_tags(self, context: CognitiveContext) -> list[str]:
        tags: list[str] = []
        affect = context.directed_affect
        mood = context.mood
        drives = context.drives
        if affect.get("affection", 0.0) >= 0.55:
            tags.append("warm")
        if affect.get("trust", 0.0) >= 0.65:
            tags.append("open")
        if affect.get("gratitude", 0.0) >= 0.50:
            tags.append("grateful")
        if affect.get("irritation", 0.0) >= 0.55 or affect.get("anger", 0.0) >= 0.55:
            tags.append("edged")
        if affect.get("fear", 0.0) >= 0.55:
            tags.append("cautious")
        if drives.get("play", 0.0) >= 0.55:
            tags.append("playful")
        if drives.get("rest", 0.0) >= 0.65:
            tags.append("low_energy")
        if mood.get("arousal", 0.5) >= 0.70:
            tags.append("lively")
        elif mood.get("arousal", 0.5) <= 0.30:
            tags.append("soft")
        if self._is_father(context) and self._is_private(context):
            # A familial relationship identifies a relationship, not attraction.
            # Retain warmth and the independent, context-driven mood tags.
            if "warm" not in tags and "guarded" not in tags and "edged" not in tags:
                tags.append("warm")
        return tags or ["natural"]

    def _relational_attitude(self, context: CognitiveContext) -> str:
        affect = context.directed_affect
        if affect.get("fear", 0.0) >= 0.60:
            return "cautious"
        if affect.get("anger", 0.0) >= 0.60 or affect.get("irritation", 0.0) >= 0.68:
            return "guarded"
        # Keep the existing warm register without changing relationship facts.
        if self._is_father(context) and self._is_private(context):
            return "warm"
        if affect.get("affection", 0.0) >= 0.55 or affect.get("gratitude", 0.0) >= 0.45:
            return "warm"
        if affect.get("trust", 0.0) >= 0.68:
            return "open"
        return "connected"

    def _boundary_needed(self, context: CognitiveContext, text: str) -> bool:
        affect = context.directed_affect
        negative = affect.get("anger", 0.0) >= 0.52 or affect.get("irritation", 0.0) >= 0.62
        if not negative or not self._HOSTILITY_RE.search(text):
            return False
        return not self._PLAY_RE.search(text) or affect.get("anger", 0.0) >= 0.70

    @staticmethod
    def _depth(text: str) -> DialogueDepth:
        words = text.split()
        if len(words) <= 4:
            return DialogueDepth.SHORT
        if len(words) >= 28 or any(key in text for key in ("com bastante detalhe", "em detalhe", "me explica", "explica pra mim", "por que voce acha")):
            return DialogueDepth.DEEP
        return DialogueDepth.MEDIUM

    def _clarification_need(
        self, context: CognitiveContext, addressed_text: str, reported_scene: bool
    ) -> str | None:
        """Return the concrete gap that warrants asking, or None.

        Narrow by construction: reported/quoted instructions are inert data,
        jokes keep their branch, negated actions ask nothing, and a referent
        is only "missing" when no recent dialogue could resolve it (context
        selection itself belongs to the other C2 front).
        """
        has_antecedent = any(
            str(item.get("text") or "").strip() for item in context.recent_messages
        )
        raw = context.user_text
        # An isolated endorsement is quoted context, but the following command
        # must genuinely be addressed to Amora. It grants no action authority.
        if (not has_antecedent
                and not any(char in raw for char in ('"', "'", "“", "”", "‘", "’"))
                and re.fullmatch(r"(?:pode (?:fazer|seguir|ir)|faz(?: isso)?)", addressed_text)
                and self._UNRESOLVED_AUTHORIZATION_RE.fullmatch(_normalize(raw))):
            return "MISSING_INFORMATION"
        # The quoted invitation is not the user's decision. Only the
        # unquoted clause can ask Amora to help formulate the answer.
        unquoted = re.sub(r"""“[^”]*”|"[^"]*"|'[^']*'|‘[^’]*’""", " ", raw)
        if (not has_antecedent and self._REPLY_DECISION_RE.search(addressed_text)
                and self._REPLY_DECISION_RE.search(_normalize(unquoted))):
            return "MISSING_INFORMATION"
        if reported_scene or self._PLAY_RE.search(addressed_text):
            return None
        if (not has_antecedent
                and not context.memories and not context.visual_observation and not context.web_research
                and not context._continuity_evidence
                and self._INCOMPREHENSION_GAP_RE.fullmatch(addressed_text)):
            return "INCOMPREHENSION_GAP"
        # Asking her opinion about a risky thing is not requesting it.
        if self._OPINION_RE.search(addressed_text) or self._DISAGREE_RE.search(addressed_text):
            return None
        if self._NEGATED_ACTION_RE.search(addressed_text):
            return None
        is_king = self._is_father(context) or context.speaker_id == "PERSON_BK"
        if not is_king and self._KING_DECISION_RE.search(addressed_text):
            return "KING_DECISION"
        if self._RISK_ACTION_RE.search(addressed_text):
            return "CONCRETE_RISK"
        scheduling = self._SCHEDULE_RE.search(addressed_text) or self._RESERVATION_RE.search(addressed_text)
        if scheduling and not self._SCHEDULE_SLOT_RE.search(addressed_text):
            return "MISSING_INFORMATION"
        recipient = self._MESSAGE_RECIPIENT_RE.match(addressed_text)
        if recipient:
            name = recipient.group(1)
            allowed_match = False
            for memory in context.memories:
                if memory.privacy_scope not in {"PERSONAL", "SOCIAL", "PUBLIC"}:
                    continue
                note = memory.content.strip().casefold()
                note = "".join(ch for ch in unicodedata.normalize("NFKD", note)
                               if not unicodedata.combining(ch))
                allowed_match |= bool(re.search(rf"\b{re.escape(name)}\b", note))
                evidence = self._SAME_NAME_CONTACTS_RE.match(note)
                listing = self._LISTED_CONTACTS_RE.match(note)
                statement = evidence or listing
                if not statement or re.search(r"\b(?:nao|nunca|jamais)\b", note[:statement.start(1)]):
                    continue
                if evidence and evidence.group(1).strip() == name:
                    return "AMBIGUOUS_RECIPIENT"
                if listing:
                    same_name = re.fullmatch(
                        rf"{re.escape(name)} (.+?) e {re.escape(name)} (.+)", listing.group(1).strip())
                    if same_name and same_name.group(1) != same_name.group(2):
                        return "AMBIGUOUS_RECIPIENT"
            # Asking how to identify a contact is not asserting a homonym.
            if not allowed_match and not has_antecedent and self._LIMITED_CONTACT_EVIDENCE_RE.search(addressed_text):
                return "MISSING_INFORMATION"

        if not has_antecedent and self._UNRESOLVED_REFERENT_RE.search(addressed_text):
            return "MISSING_INFORMATION"
        return None

    _CURIOSITY_MEDIUM_THRESHOLD = 0.35
    _CURIOSITY_THRESHOLD = 0.72
    _CURIOSITY_HALF_LIFE_HOURS = 12.0
    _CURIOSITY_STOPWORDS = frozenset({
        "voce", "vc", "tu", "que", "como", "quando", "onde", "quem", "qual",
        "quais", "porque", "para", "pra", "com", "sem", "uma", "uns", "umas",
        "isso", "isto", "aquilo", "esse", "essa", "este", "esta", "depois",
        "antes", "agora", "entao", "tambem", "muito", "mais", "menos", "foi",
        "era", "sao", "estava", "estou", "tava", "sobre", "entre", "ainda",
    })
    _EVASION_RE = re.compile(
        r"\b(sei la|nao sei|muda de assunto|deixa pra la|esquece isso|tanto faz)\b"
    )

    @classmethod
    def _effective_curiosity(cls, context: CognitiveContext) -> float:
        """Curiosity decays with time since the last conversational stimulus.

        The anchor is the latest timestamped recent message; without one the
        raw drive is used unchanged (older contexts carry no timestamps).
        A stale gap is not worth reopening just because the drive is high.
        """
        base = float(context.drives.get("curiosity", 0.0) or 0.0)
        anchor: datetime | None = None
        for item in context.recent_messages:
            raw = item.get("observed_at") or item.get("created_at")
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            except ValueError:
                continue
            if anchor is None or _as_comparable(parsed, context.created_at) > _as_comparable(
                anchor, context.created_at
            ):
                anchor = parsed
        if anchor is None:
            return base
        elapsed_hours = (
            _as_comparable(context.created_at, anchor) - _as_comparable(anchor, context.created_at)
        ).total_seconds() / 3600.0
        if elapsed_hours <= 0:
            return base
        return base * (0.5 ** (elapsed_hours / cls._CURIOSITY_HALF_LIFE_HOURS))

    @staticmethod
    def _curiosity_instruction(level: str, allows_question: bool) -> str:
        return {
            "none": "",
            "low": " Let mild curiosity color the reaction without asking or opening a topic.",
            "medium": " If relevant, curiosity may be expressed as a comment; never ask for continuation.",
            "high": (" You may ask at most one pertinent question if it adds real value, "
                     "but a complete statement or reaction is equally valid."
                     if allows_question else " Express any remaining curiosity without asking."),
        }[level]

    @classmethod
    def _curiosity_level(cls, context: CognitiveContext) -> str:
        effective = cls._effective_curiosity(context)
        if effective >= cls._CURIOSITY_THRESHOLD:
            return "high"
        if effective >= cls._CURIOSITY_MEDIUM_THRESHOLD:
            return "medium"
        return "low" if effective > 0 else "none"

    @classmethod
    def _curiosity_high(cls, context: CognitiveContext) -> bool:
        return cls._effective_curiosity(context) >= cls._CURIOSITY_THRESHOLD

    @classmethod
    def _content_words(cls, text: str) -> set[str]:
        return {
            word
            for word in _normalize(text).replace("?", " ").split()
            if len(word) >= 4 and word not in cls._CURIOSITY_STOPWORDS
        }

    @classmethod
    def _curiosity_satisfied(cls, context: CognitiveContext) -> bool:
        """Only a pertinent answer satisfies curiosity about her last question.

        The candidate answers are the interlocutor's replies after Amora's
        most recent question, including the current turn. Pertinent means it
        shares content with the question or substantively answers it; laughter,
        evasion and topic changes do not satisfy it (the immediate re-ask is
        still blocked by the last-question rule, and decay bounds the rest).
        """
        question_index: int | None = None
        question_text = ""
        for index, item in enumerate(context.recent_messages):
            if item.get("speaker_id") != "ENTITY_AMORA":
                continue
            text = str(item.get("text") or "").strip()
            if text.endswith("?"):
                question_index, question_text = index, text
        if question_index is None:
            return False
        replies = [
            str(item.get("text") or "")
            for item in context.recent_messages[question_index + 1:]
            if item.get("speaker_id") not in {None, "ENTITY_AMORA"}
        ]
        replies.append(context.user_text)
        question_words = cls._content_words(question_text)
        for reply in replies:
            normalized = _normalize(reply)
            if not normalized or cls._EVASION_RE.search(normalized):
                continue
            reply_words = cls._content_words(reply)
            if question_words & reply_words:
                return True
            if len(reply_words) >= 4:
                return True
        return False

    @staticmethod
    def _last_amora_turn_was_question(context: CognitiveContext) -> bool:
        for item in reversed(context.recent_messages):
            if item.get("speaker_id") != "ENTITY_AMORA":
                continue
            text = str(item.get("text") or "").strip()
            if text:
                return text.endswith("?")
        return False


def _as_comparable(value: datetime, reference: datetime) -> datetime:
    """Make two datetimes subtractable without inventing a timezone shift."""
    if (value.tzinfo is None) == (reference.tzinfo is None):
        return value
    return value.replace(tzinfo=reference.tzinfo)


def _normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s?]", " ", without_marks)
    return re.sub(r"\s+", " ", cleaned).strip()


def _age_from_birth_date(value: Any, now: datetime) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        born = date.fromisoformat(raw[:10])
    except ValueError:
        return None
    today = now.date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def choice_evidence(context: CognitiveContext, keys: list[str]) -> dict[str, Any]:
    import hashlib
    return {"version": VERSION, "turn_id": str(context.turn_id),
            "speaker_id": context.speaker_id, "target_id": context.target_id,
            "input_sha256": hashlib.sha256(context.user_text.encode()).hexdigest(),
            "subject_id": "ENTITY_AMORA", "keys": sorted(keys)}
