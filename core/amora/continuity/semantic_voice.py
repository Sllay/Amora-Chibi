"""Conservative separation of scene voice from claims about stored facts."""
from difflib import SequenceMatcher
import re

from .causality import normalize

_SPLIT = re.compile(r"(?<=[.!?])\s+")
_QUOTE = re.compile(r'["“”«»‘’:\[\]]')
_REPORTED = re.compile(
    r"\b(?:disse|diz|dizer|falou|fala|falar|contou|conta|contar|admitiu|admitir|confessou|confessar|"
    r"lembro|relembro|recordo|sabia|sabe|sabemos|secretamente|na verdade|de fato|"
    r"roubou|rouba|roubar|matou|mata|matar|escondeu|esconde|esconder|guardou|guarda|guardar|"
    r"aconteceu|acontecera|foi|era|estava|havia|pertence|pertencem|descobri|descobriu|"
    r"pai biologico|mae biologica|filh[ao] secret[ao]|na cabeca|por dentro)\b"
)
_SELF = re.compile(
    r"^eu (?:me )?(?:observo|recuo|avanco|paro|fico|considero|escuto|ouco|"
    r"seguro|espero|respiro|hesito|presto|percebo|sinto|levo|viro|olho|ergo|baixo|caminho|"
    r"titubeio|dou|assinto|prefiro|tento|fecho|abro|mantenho|apoio|toco|"
    r"permaneco|sorrio|inclino|franzo|arrepio|aproximo|afasto)\b"
)
_AMBIENT = re.compile(
    r"^(?:a|o|as|os|um|uma) "
    r"(?:luz|silencio|som|eco|vento|ar|brisa|chuva|sombra|porta|janela|vidro|cortina|poeira|assoalho) "
    r"(?:[a-z]+ ){0,4}"
    r"(?:parece|parecem|trepida|tremula|range|ressoa|balanca|"
    r"oscila|pesa|cintila|vacila|diminui|atravessa|vibra)\b"
)
_SUBORDINATE = re.compile(r"\bque\b")
_MATERIAL_LOCATION = re.compile(
    r"\b(?:chave|senha|joia|caderneta|broche|arma|mapa|carta|tesouro|dinheiro)\b"
    r"[^.!?]{0,35}\b(?:no|na|dentro|embaixo|sob|atras|em)\b"
)
_META = re.compile(r"\b(?:infer[eê]ncia|fato comprovado|fonte autorizada|refer[eê]ncia)\b")


def _words(text):
    return re.findall(r"[a-z0-9]+", normalize(text))


def _repeats(line, old_lines):
    words = _words(line)
    if not words:
        return True
    for old in old_lines:
        previous = _words(old)
        if not previous:
            continue
        if words == previous:
            return True
        if (len(words) >= 6 and len(previous) >= 6
                and (words[:6] == previous[:6]
                     or SequenceMatcher(a=words, b=previous, autojunk=False).ratio() >= .86)):
            return True
    return False


def validate_voice(text, *, voice, cast, old_lines):
    """Admit new self-reaction/atmosphere. Stored claims travel on a Core channel."""
    aliases = set(map(normalize, cast))
    sources = [sentence for line in old_lines for sentence in _SPLIT.split(line)]
    sentences = _SPLIT.split(text.strip())
    if len(sentences) > 6:
        raise ValueError("FICTION_VOICE_BUDGET")
    for sentence in sentences:
        value = normalize(sentence)
        if (_QUOTE.search(sentence) or _REPORTED.search(value) or _META.search(value)
                or _MATERIAL_LOCATION.search(value)
                or any(re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", value)
                       for alias in aliases if alias)
                or _repeats(sentence, sources)):
            raise ValueError("FICTION_CLAIM_OR_ATTRIBUTION")
        if voice == "participant":
            value = value.replace("o que testemunhei", "o ocorrido")
            if not _SELF.match(value) or _SUBORDINATE.search(value):
                raise ValueError("FICTION_PARTICIPANT_VOICE")
        elif not _AMBIENT.match(value) or _SUBORDINATE.search(value):
            raise ValueError("FICTION_NARRATOR_SCOPE")
