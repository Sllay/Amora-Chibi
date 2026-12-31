// C4 — mesma Amora na Web e na DM (metade Uriel, só web/).
// Contrato do Core (metade da Ciel, commit 68ffe8c):
//   GET /v1/web/state -> experience.{core_version, expression_profile,
//                        people_catalog_revision}
//   resposta do turno -> reply_queued.id, display_text,
//                        metadata.{cognitive_turn_id, cues}
// A UI não inventa identidade/plano: exibe o que o Core declara, deduplica
// entregas repetidas pelo id enfileirado/turno cognitivo e preserva o texto
// se o áudio falhar.

const clean = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

export function parseWebState(payload) {
  const exp = payload?.experience ?? {};
  return {
    coreVersion: clean(exp.core_version),
    expressionProfile: clean(exp.expression_profile),
    peopleCatalogRevision:
      exp.people_catalog_revision == null ? null : String(exp.people_catalog_revision),
    // Campos ausentes = contrato incompleto, nunca preencher com chute.
    complete: Boolean(clean(exp.core_version) && clean(exp.expression_profile)
      && exp.people_catalog_revision != null),
  };
}

export function normalizeCues(cues) {
  if (!Array.isArray(cues)) return [];
  const seen = new Set();
  const out = [];
  for (const cue of cues) {
    const item = typeof cue === "string" ? { kind: clean(cue) } : cue;
    const kind = clean(item?.kind ?? item?.type ?? item?.name);
    if (!kind || seen.has(kind)) continue;
    seen.add(kind);
    out.push({ kind, value: item?.value ?? item?.intensity ?? null });
  }
  return out;
}

export function parseTurnResponse(payload) {
  const replyId = clean(payload?.reply_queued?.id) ?? clean(payload?.reply_queued_id) ?? clean(payload?.id);
  const turnId = clean(payload?.metadata?.cognitive_turn_id);
  return {
    replyId,
    cognitiveTurnId: turnId,
    displayText: typeof payload?.display_text === "string" ? payload.display_text : "",
    cues: normalizeCues(payload?.metadata?.cues),
    // Sem id nenhum não há como deduplicar: marca pra UI não tratar como
    // entrega confirmada repetível.
    deduplicable: Boolean(replyId || turnId),
  };
}

export class TurnDeduper {
  constructor(limit = 200) { this.seen = new Set(); this.limit = limit; }
  // true = primeira vez (mostrar); false = repetição (ignorar).
  accept(turn) {
    const keys = [turn.replyId && `r:${turn.replyId}`,
      turn.cognitiveTurnId && `t:${turn.cognitiveTurnId}`].filter(Boolean);
    if (!keys.length) return true;
    const duplicate = keys.some((k) => this.seen.has(k));
    keys.forEach((k) => this.seen.add(k));
    while (this.seen.size > this.limit) this.seen.delete(this.seen.values().next().value);
    return !duplicate;
  }
}

// Revisão do catálogo de pessoas mudou => recarregar Pessoas; igual/ausente
// => não mexer nos dados locais (conflito/falha nunca substitui, regra C3).
export function peopleRevisionAction(previous, next) {
  if (next == null) return "keep";
  if (previous == null) return "load";
  return String(previous) === String(next) ? "keep" : "reload";
}

export function createWebSurface({ onPeopleRevision } = {}) {
  const deduper = new TurnDeduper(1024);
  let state = null;
  function acceptState(payload) {
    const next = parseWebState(payload);
    const action = peopleRevisionAction(state?.peopleCatalogRevision, next.peopleCatalogRevision);
    // An incomplete response is reported as such, but must not erase the last known revision.
    if (next.peopleCatalogRevision !== null) state = next;
    if (action !== "keep") onPeopleRevision?.(action, next);
    return { state: next, peopleAction: action };
  }
  function acceptTurn(payload) {
    const turn = parseTurnResponse(payload);
    return { turn, show: deduper.accept(turn) };
  }
  return { acceptState, acceptTurn };
}
