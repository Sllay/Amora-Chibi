"""Conservative Portuguese location relations for the RPG table.

Master directions are input data, not code or model instructions. The matcher
accepts explicit qualitative assertions; missing details stay unknown. This
module neither places coordinates nor calls a provider.
"""
from __future__ import annotations

import re
import unicodedata


_MAX_TEXT = 2400
_MAX_KNOWN = 64
_MAX_FACTS = 8
_MAX_NAME = 80
_ARTICLE = re.compile(r"^(?:as?|os?|umas?|uns?)\s+", re.IGNORECASE)
_LEADING_POSSESSIVE = re.compile(
    r"^(?:meus?|minhas?|teus?|tuas?|seus?|suas?|nossos?|nossas?)\s+"
)
_PLACE_PREFIXES = frozenset(
    """
    abrigo acampamento academia açougue aeroporto agência aldeia alojamento
    almoxarifado anfiteatro apartamento arco arena armazém ateliê avenida
    bairro balneário banco bar barraca base biblioteca beco bosque bunker
    cabana cais calçada caminho campo campus capela casa casarão cassino castelo
    catedral caverna centro chácara cidade cinema cidadela clínica colégio
    conjunto convento coreto corredor cozinha creche delegacia depósito
    distrito doca dormitório edifício encosta entrada escola escritório
    esplanada esquina estábulo estádio estação estrada estúdio fábrica
    faculdade farol farmácia fazenda feira ferrovia floresta fortaleza forte
    garagem gruta hangar hospital hotel igreja ilha jardim lago lagoa lanchonete
    lar litoral loja lotação mansão mar marcenaria mata mercado metrô mina
    mirante monastério monte montanha moradia morro mosteiro museu muralha
    nascente oásis observatório oficina orla padaria palácio pântano
    parque passagem passeio pátio pensão pinhal piscina planalto ponte portão
    porto posto praça praia prédio prefeitura prisão quartel quarto
    quiosque quintal reserva residência restaurante riacho rio rodovia
    rodoviária rota rua ruína salão santuário sede selva shopping sítio
    supermercado taberna taverna teatro templo terminal terraço torre trabalho
    trilha túnel universidade usina vale varanda viela vila vilarejo
    """.split()
)
_KINDS = frozenset(
    "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))
    for value in _PLACE_PREFIXES
)
_WORD = r"[^\W\d_]+(?:[’'\-][^\W\d_]+)*"
_NAME = re.compile(rf"{_WORD}(?:\s+(?:{_WORD}|\d{{1,4}})){{0,7}}", re.UNICODE)
_RISKY = re.compile(
    r"\b(?:nao|nunca|jamais|nem|nenhum|nenhuma|ningu[eé]m|sem|nao existe|"
    r"se|caso|talvez|possivelmente|provavelmente|aparentemente|supostamente|"
    r"pode|podem|podia|poderia|poderiam|devia|deveria|parece|parecem|"
    r"seria|seriam|ficaria|ficariam|ficasse|houvesse|haveria|estaria|estariam|"
    r"acho|achava|acredito|imagino|imagine|suponho|sonhei|diz|disse|dizia|"
    r"fala|falou|conta|contou|pergunta|perguntou|pensa|pensou|no sonho|como se|em vez de|"
    r"do que|ou)\b"
)
_CLAUSE_WORD = re.compile(
    r"\b(?:fica|ficam|est[aã]o?|era|foram|depois|enquanto|entao|ainda|"
    r"chega|chegar|chegou|corre|andou|andando|vamos|vimos|fomos|tem|"
    r"existe|perto|longe|proxim[oa]s?|quando|e)\b"
)
_RELATION = re.compile(
    r"^(?:(?:tem|h[áa]|existe|existem)\s+)?"
    r"(?P<source>.+?)\s*"
    r"(?:\s+(?:fica|ficam|est[áa]|est[ãa]o|[ée]|s[ãa]o))?"
    r"\s+(?:(?:um\s+pouco|muito|bem|bastante)\s+)?"
    r"(?P<distance>perto|longe|pr[óo]xim[oa]s?)\s+"
    r"(?:de|das?|dos?)\s+(?P<target>.+)$",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"[^.!?;\r\n]+[.!?;]*")
_NEXT_CLAUSE = re.compile(
    r",\s*(?:e\s+)?|\s+e\s+(?=(?:tem|h[áa]|existe|existem)\b|"
    r"(?:as?|os?|umas?|uns?)\s+[^,]{1,64}?\s+"
    r"(?:fica|ficam|est[áa]|est[ãa]o|é|s[ãa]o)\s)",
    re.IGNORECASE,
)
_DIALOGUE_DASH = re.compile(r"(?:^|\s)[–—]")
_DELIMITERS = {'"': '"', "'": "'", "“": "”", "„": "“", "«": "»", "‘": "’", "[": "]", "(": ")"}
_MASTER_PREFIX = re.compile(r"^mestre\s*:\s*", re.IGNORECASE)


def _fold(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(ch)
    )


def _clean_name(value: str) -> str:
    return _ARTICLE.sub("", " ".join(unicodedata.normalize("NFC", value).split()))


def normalize_name(value: str) -> str:
    """A stable equality key, not a display name or an ID."""
    return _fold(_clean_name(value))


def _protected_spans(value: str) -> list[tuple[int, int]]:
    """Keep a multi-sentence quote/aside scoped even at internal punctuation."""
    stack: list[tuple[int, str]] = []
    spans: list[tuple[int, int]] = []
    for index, char in enumerate(value):
        if (
            char in {"'", "’"} and index > 0 and index + 1 < len(value)
            and value[index - 1].isalpha() and value[index + 1].isalpha()
        ):
            continue  # The apostrophe in a place name is not a quote mark.
        if stack and char == stack[-1][1]:
            start, _ = stack.pop()
            if not stack:
                spans.append((start, index + 1))
        elif char in _DELIMITERS:
            stack.append((index, _DELIMITERS[char]))
    if stack:
        spans.append((stack[0][0], len(value)))
    return spans


def _place(raw: str, aliases: dict[str, str]) -> str | None:
    value = _clean_name(raw)
    if not value or len(value) > _MAX_NAME or not _NAME.fullmatch(value):
        return None
    key = normalize_name(value)
    if key in aliases:
        return aliases[key]
    if _CLAUSE_WORD.search(key):
        return None
    first = _LEADING_POSSESSIVE.sub("", key).split(" ", 1)[0]
    if first not in _KINDS:
        return None
    return value[0].upper() + value[1:]


def extract_relations(
    text: str, *, known_places: tuple[str, ...] = (),
) -> list[tuple[str, str, str]]:
    """Return bounded (place, place, near/far) facts in declaration order.

    Unrecognized names can be registered explicitly via a map card. Without
    such a name, a noun such as “casa” or “Floresta do Norte” must anchor each
    end: “João ficou perto de Ana” is movement, not cartography. Quotes,
    questions, hypotheses and negated sentences are left for the master.
    """
    if not isinstance(text, str) or not text or len(text) > _MAX_TEXT:
        return []
    aliases: dict[str, str] = {}
    for label in known_places[:_MAX_KNOWN]:
        if isinstance(label, str) and 0 < len(label) <= _MAX_NAME:
            key = normalize_name(label)
            if key:
                aliases.setdefault(key, label.strip())
    facts: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    normalized = unicodedata.normalize("NFC", text)
    protected = _protected_spans(normalized)
    for part in _SENTENCE.finditer(normalized):
        sentence = part[0].strip()
        if (
            "?" in sentence or _DIALOGUE_DASH.search(sentence) or _RISKY.search(_fold(sentence))
            or any(start < part.end() and end > part.start() for start, end in protected)
        ):
            continue
        sentence = _MASTER_PREFIX.sub("", sentence.rstrip(".!;").strip())
        for clause in _NEXT_CLAUSE.split(sentence):
            relation = _RELATION.fullmatch(clause.strip())
            if relation is None:
                continue
            source = _place(relation["source"], aliases)
            target = _place(relation["target"], aliases)
            if not source or not target:
                continue
            a, b = sorted((normalize_name(source), normalize_name(target)))
            kind = "far" if relation["distance"].casefold() == "longe" else "near"
            if a == b or (a, b, kind) in seen:
                continue
            seen.add((a, b, kind))
            facts.append((source, target, kind))
            if len(facts) >= _MAX_FACTS:
                return facts
    return facts
