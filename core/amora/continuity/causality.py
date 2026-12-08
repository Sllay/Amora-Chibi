"""Conservative source-grounded inference over asserted Portuguese events."""
from dataclasses import dataclass
import re
import unicodedata

KINDS = {"observation", "report", "correction"}
# These clauses describe an observed act. Quotes, speculation, attribution to
# somebody else, conditional reports and negation have no automatic effect.
_UNCERTAIN = re.compile(
    r'["“”«»;?]|\b(?:nao|nunca|talvez|poderia|teria|supostamente|se|parece|achou|disse|contou|alegou)\b'
)
_EVENT = re.compile(
    r"^(?:n[ao] [a-z ]{2,40}, )?(?P<actor>[a-z][a-z ]{1,46}?) (?P<negation>(?:nao|nunca) )?"
    r"(?P<verb>encontrou|recebeu|carregava|levava|devolveu|restituiu|entregou|escondeu|reteve|rasgou|destruiu) "
    r"(?:um |uma |o |a )(?P<object>[a-z ]{2,60}?)"
    r"(?: (?P<tail>(?:sob|embaixo|atras|perto|diante|junto|no|na|ao|a|para|depois|durante|sem) "
    r"[a-z ]{2,55}))?[.!]?$"
)
_QUALIFIER = re.compile(
    r"(?:,\s*| )(?:a fim de|porque|pois|"
    r"(?:so |somente |apenas )?(?:depois de|apos)|quando|sob|por|em|com|mediante|contra|a mando|a pedido|"
    r"para (?!a (?:dona|proprietaria)\b|o (?:dono|proprietario)\b))\b"
)
_FRONT_CONTEXT = re.compile(r"^(?:sob|por|em|com|mediante|contra|apos|quando|para|a mando|a pedido) [^,]+, +")
_INLINE_CONTEXT = re.compile(r"^(?P<actor>[a-z][a-z ]{1,46}?), [^,]+, +(?P<action>.+)$")
_OWNER_RECIPIENT = re.compile(r"(?:a|para a) (?:dona|proprietaria)|(?:ao|para o) (?:dono|proprietario)")
_SPATIAL_TAIL = re.compile(r"^(?:embaixo|atras|perto|diante|junto) ")
# Parse the threat as a separate assertion, not as a second act or a
# standalone proof of anybody's intent.
_THREAT_ASSERTION = r"(?P<actor>[a-z][a-z ]{1,46}?) (?:foi ameacad[ao]|recebeu uma ameaca)"
_NEGATED_RETURN = r"nao (?:devolvesse|restituisse|entregasse) (?:um |uma |o |a )(?P<object>[a-z ]{2,60}?)"
_RETURN_THREAT = re.compile(
    _THREAT_ASSERTION + r"[:,] +se " + _NEGATED_RETURN + r", +[a-z][a-z ]{2,120}[.!]?"
)
_RETURN_THREAT_WITH_CONSEQUENCE_FIRST = re.compile(
    _THREAT_ASSERTION + r" de [a-z][a-z ]{2,120}? caso " + _NEGATED_RETURN + r"[.!]?"
)
_EFFECTS = {
    "devolveu": "supports_trust", "restituiu": "supports_trust",
    "escondeu": "undermines_trust", "reteve": "undermines_trust",
    "rasgou": "undermines_trust", "destruiu": "undermines_trust",
}


def normalize(text):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                            if not unicodedata.combining(c)).split())


@dataclass(frozen=True)
class Assessment:
    state: str
    proof: dict | None = None
    qualified_sources: tuple[str, ...] = ()


def _event_clause(text):
    # A contextual adjunct can qualify the act before, within or after the
    # action clause. Only the act is parsed; the original remains the source
    # for the context. We do not classify its motive from the adjunct.
    front = _FRONT_CONTEXT.match(text)
    if front:
        text = text[front.end():]
    inline = _INLINE_CONTEXT.fullmatch(text)
    if inline:
        text = inline["actor"] + " " + inline["action"]
    tail = _QUALIFIER.search(text)
    return (text[:tail.start()] if tail else text), bool(front or inline or tail)


def _proof(target, sources, effect):
    if effect == "supports_trust":
        relationship, emotion = "confiança", "alívio"
        interpretation, action = "As duas cenas sustentam confiança cautelosa.", "Considerar cooperar."
    else:
        relationship, emotion = "dúvida", "cautela"
        interpretation, action = "As duas cenas sustentam dúvida.", "Adiar a cooperação por agora."
    return {"kind": "inference", "target": target, "sources": sources,
            "interpretation": interpretation, "next_action": action,
            "relationship": relationship, "emotion": emotion}


def _linked_threats(group, threats):
    contextual = {}
    for act, effect in group:
        if effect != "supports_trust":
            continue
        eligible = [
            threat for threat in threats
            if threat["scene"] == act["scene"]
            and threat.get("campaign_id") == act.get("campaign_id")
            # Acquisition time cannot establish when the threat occurred.
            and not (threat.get("happened_at") and act.get("happened_at")
                     and threat["happened_at"] > act["happened_at"])
        ]
        if eligible:
            latest = max(eligible, key=lambda row: (row["learned_at"], row["id"]))
            contextual[act["id"]] = latest["id"]
    return contextual


def assess(records, roster, *, target=None, allowed_sources=None):
    sources = {item["id"]: item for item in records if item["kind"] in KINDS}
    names = {id_: normalize(name) for id_, name in roster.items()}
    counts = {name: sum(value == name for value in names.values()) for name in set(names.values())}
    links = {}
    threats = {}
    threat_ids = set()
    qualified_subjects = set()
    for row in sources.values():
        # A report tells the viewer what was said. Untyped prose in a report
        # is insufficient to treat the underlying act as witnessed.
        if row["kind"] == "report":
            continue
        subject = row["subject"]
        text = normalize(row["text"])
        threat = (_RETURN_THREAT.fullmatch(text)
                  or _RETURN_THREAT_WITH_CONSEQUENCE_FIRST.fullmatch(text))
        if threat and threat["actor"] == names.get(subject) and counts.get(threat["actor"]) == 1:
            threats.setdefault((subject, threat["object"]), []).append(row)
            threat_ids.add(row["id"])
            continue
        clause, qualification = _event_clause(text)
        match = _EVENT.fullmatch(clause)
        if not match or match["actor"] != names.get(subject) or counts.get(match["actor"]) != 1:
            continue
        negation = match["negation"]
        if negation:
            start, end = match.span("negation")
            clause = clause[:start] + clause[end:]
        if _UNCERTAIN.search(clause):
            continue
        effect = _EFFECTS.get(match["verb"], "none")
        tail = match["tail"] or ""
        to_owner = bool(_OWNER_RECIPIENT.fullmatch(tail))
        if match["verb"] == "entregou":
            effect = "supports_trust" if to_owner else "qualified"
        if effect == "supports_trust" and tail and not to_owner:
            effect = "qualified"
        if effect == "undermines_trust" and tail and not _SPATIAL_TAIL.match(tail):
            effect = "qualified"
        if effect != "none" and (qualification or negation):
            effect = "qualified"
        elif negation:
            continue
        if effect == "qualified":
            qualified_subjects.add(subject)
        links.setdefault((subject, match["object"]), []).append((row, effect))
    candidates = {}
    context_pairs = {}
    for (subject, obj), group in links.items():
        contextual = _linked_threats(group, threats.get((subject, obj), ()))
        if contextual:
            qualified_subjects.add(subject)
            group = [(row, "qualified" if row["id"] in contextual else effect) for row, effect in group]
        if any(effect == "qualified" for _, effect in group):
            pairs = [
                (*pair, contextual[pair[-1]]) if pair[-1] in contextual else pair
                for pair, effect in _linked(group, anchored=True) if effect == "qualified"
            ]
            if pairs:
                context_pairs[(subject, obj)] = pairs
            continue
        results = _linked(group, anchored=True)
        if results:
            candidates[(subject, obj)] = results

    # Keep previous version's explicitly typed, authorized evidence usable.
    # Never let it override a contradictory interpretation of the same subject.
    for subject in {row["subject"] for row in sources.values()}:
        if subject in qualified_subjects or any(key[0] == subject for key in candidates):
            continue
        group = [(row, row["effect"]) for row in sources.values()
                 if row["subject"] == subject and row["id"] not in threat_ids]
        results = _linked(group, anchored=False)
        if results:
            candidates[(subject, None)] = results
    options = [(key, rows) for key, rows in candidates.items() if target is None or target == key[0]]
    qualified = [pairs for key, pairs in context_pairs.items() if target is None or target == key[0]]
    if len(options) + len(qualified) > 1 and qualified:
        return Assessment("ambiguous")
    if qualified:
        pairs = [pair for pair in qualified[0] if allowed_sources is None or set(pair) <= allowed_sources]
        if pairs:
            pair = max(pairs, key=lambda ids: tuple(sources[id_]["learned_at"] for id_ in reversed(ids)))
            return Assessment("insufficient", qualified_sources=pair)
    if not options:
        return Assessment("insufficient")
    if any(len({effect for _, effect in results}) > 1 for _, results in options):
        return Assessment("contradictory")
    if len(options) != 1:
        return Assessment("ambiguous")
    (subject, _), results = options[0]
    matching = [(pair, effect) for pair, effect in results
                if allowed_sources is None or set(pair) <= allowed_sources]
    if not matching:
        return Assessment("insufficient")
    pair, effect = max(matching, key=lambda result: tuple(sources[id_]["learned_at"] for id_ in result[0]))
    return Assessment("supported", _proof(subject, list(pair), effect))


def _linked(group, *, anchored):
    results = []
    for later, effect in group:
        if effect == "none":
            continue
        for earlier, previous in group:
            if earlier["scene"] == later["scene"]:
                continue
            # Prefer the order of the acts when both dates were supplied.
            # With unknown event dates, preserve the order of acquisition.
            if earlier.get("happened_at") and later.get("happened_at"):
                ordered = earlier["happened_at"] < later["happened_at"]
            else:
                ordered = earlier["learned_at"] <= later["learned_at"]
            if not ordered:
                continue
            if previous == "none" or (not anchored and previous == effect):
                results.append(((earlier["id"], later["id"]), effect))
    return results


def natural_answer(assessment):
    if assessment.state == "supported":
        return assessment.proof["interpretation"]
    if assessment.state == "contradictory":
        return "As pistas se contradizem. Qual versão devo considerar, ou há uma terceira fonte?"
    if assessment.state == "ambiguous":
        return "Há mais de uma pessoa ou situação possível. Qual delas você quer retomar?"
    return "Ainda não tenho evidência suficiente. Em qual outra cena devo procurar?"
