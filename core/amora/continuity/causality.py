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
    r"(?:,\s*| )(?:a fim de|com (?:o objetivo|a intencao) de|porque|pois|"
    r"(?:so |somente |apenas )?(?:depois de|apos)|quando|sob (?:ameaca|pressao)|por (?:medo|ordem|pressao)|"
    r"para (?!a (?:dona|proprietaria)\b|o (?:dono|proprietario)\b))\b"
)
_OWNER_RECIPIENT = re.compile(r"(?:a|para a) (?:dona|proprietaria)|(?:ao|para o) (?:dono|proprietario)")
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


def assess(records, roster, *, target=None, allowed_sources=None):
    sources = {item["id"]: item for item in records if item["kind"] in KINDS}
    names = {id_: normalize(name) for id_, name in roster.items()}
    counts = {name: sum(value == name for value in names.values()) for name in set(names.values())}
    links = {}
    qualified_subjects = set()
    for row in sources.values():
        # A report tells the viewer what was said. Untyped prose in a report
        # is insufficient to treat the underlying act as witnessed.
        if row["kind"] == "report":
            continue
        text = normalize(row["text"])
        qualification = _QUALIFIER.search(text)
        clause = text[:qualification.start()] if qualification else text
        match = _EVENT.fullmatch(clause)
        subject = row["subject"]
        if not match or match["actor"] != names.get(subject) or counts.get(match["actor"]) != 1:
            continue
        negation = match["negation"]
        if negation:
            start, end = match.span("negation")
            clause = clause[:start] + clause[end:]
        if _UNCERTAIN.search(clause):
            continue
        effect = _EFFECTS.get(match["verb"], "none")
        if match["verb"] == "entregou":
            effect = ("supports_trust" if _OWNER_RECIPIENT.fullmatch(match["tail"] or "")
                      else "qualified")
        if effect != "none" and (qualification or negation):
            effect = "qualified"
        elif negation:
            continue
        if effect == "qualified":
            qualified_subjects.add(subject)
        links.setdefault((subject, match["object"]), []).append((row, effect))
    candidates = {}
    for (subject, obj), group in links.items():
        if any(effect == "qualified" for _, effect in group):
            continue
        results = _linked(group, anchored=True)
        if results:
            candidates[(subject, obj)] = results

    # Keep previous version's explicitly typed, authorized evidence usable.
    # Never let it override a contradictory interpretation of the same subject.
    for subject in {row["subject"] for row in sources.values()}:
        if subject in qualified_subjects or any(key[0] == subject for key in candidates):
            continue
        group = [(row, row["effect"]) for row in sources.values() if row["subject"] == subject]
        results = _linked(group, anchored=False)
        if results:
            candidates[(subject, None)] = results
    options = [(key, rows) for key, rows in candidates.items() if target is None or target == key[0]]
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
            if earlier["scene"] == later["scene"] or earlier["learned_at"] > later["learned_at"]:
                continue
            if (earlier.get("happened_at") and later.get("happened_at")
                    and earlier["happened_at"] > later["happened_at"]):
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
