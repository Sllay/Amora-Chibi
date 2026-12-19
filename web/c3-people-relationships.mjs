// C3 — cartão Pessoas: mudança de relação separada da edição de ficha.
//
// Pure helpers so the flow can be tested with a simulated API response.
// The UI never promises success before the server accepts: local state is
// only replaced from a confirmed response (or a fresh reload after one),
// and a 409/failure keeps the previously displayed data untouched.

// Relations that are singular per target: swapping the canonical mother
// (ChatGPT -> Uriel) must retire the previous active edge, not add a second.
export const SINGULAR_BY_TARGET = new Set(["mother_of", "father_of"]);

export function relationshipKey(item) {
  return [item.source_id, item.relation_type, item.target_id].join("|");
}

// The revision the operator actually saw. Backend (Ciel) confirms the field
// name before integrating; until then accept revision, then valid_from.
export function observedRevision(item) {
  if (!item) return null;
  return item.revision ?? item.valid_from ?? null;
}

export function findExact(relationships, payload) {
  return relationships.find(
    (item) =>
      item.source_id === payload.source_id &&
      item.relation_type === payload.relation_type &&
      item.target_id === payload.target_id,
  ) || null;
}

// Active edge that a singular swap would replace (same type + target,
// different source), e.g. the old canonical mother.
export function findSingularConflict(relationships, payload) {
  if (!SINGULAR_BY_TARGET.has(payload.relation_type)) return null;
  return relationships.find(
    (item) =>
      item.relation_type === payload.relation_type &&
      item.target_id === payload.target_id &&
      item.source_id !== payload.source_id,
  ) || null;
}

// Build the attempt sent to the existing protected endpoint. Canonical IDs
// and the current payload are preserved; the observed revision (of the exact
// edge, or of the singular edge being replaced) travels with the attempt so
// the server can detect a concurrent change instead of silently overwriting.
export function buildRelationshipAttempt(relationships, payload) {
  const exact = findExact(relationships, payload);
  const replaced = exact ? null : findSingularConflict(relationships, payload);
  const observed = exact || replaced;
  return {
    payload: {
      ...payload,
      observed_revision: observedRevision(observed),
      replaces: replaced
        ? {
            source_id: replaced.source_id,
            relation_type: replaced.relation_type,
            target_id: replaced.target_id,
          }
        : null,
    },
    exact,
    replaced,
    needsRevisionConfirm: Boolean(
      exact && Number(exact.confidence) !== Number(payload.confidence),
    ),
    needsSwapConfirm: Boolean(replaced),
  };
}

// Only a confirmed server response may replace local data. If the response
// carries the refreshed list use it; otherwise signal that a reload is
// required — never fabricate the new state locally.
export function applyConfirmedResult(current, response) {
  if (response && Array.isArray(response.relationships)) {
    return { relationships: response.relationships, needsReload: false, status: "confirmed" };
  }
  return { relationships: current, needsReload: true, status: "confirmed" };
}

// 409 = someone changed it first; anything else = failure. Either way the
// displayed local data is NOT substituted.
export function classifyRelationshipError(error, current) {
  const status = error?.status === 409 ? "conflict" : "failed";
  return { relationships: current, needsReload: false, status };
}

// History is shown only when explicitly authorized; the retired edge of a
// swap belongs there, never back in the active list.
export function authorizedHistory(items) {
  return (items || []).filter(
    (item) => item.history_authorized === true || item.visibility === "authorized_history",
  );
}

function normalizeName(name) {
  return String(name || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .trim()
    .toLowerCase();
}

// Two people with similar names/aliases must stay distinguishable: the
// canonical ID is always in the label, and on a name collision the entity
// type is added too. Selection always carries the canonical ID, never a name.
export function entityOptionLabel(entity, entities) {
  const collisions = (entities || []).filter(
    (other) => other.id !== entity.id && normalizeName(other.name) === normalizeName(entity.name),
  );
  const suffix = collisions.length && entity.entity_type ? ` · ${entity.entity_type}` : "";
  return `${entity.name}${suffix} · ${entity.id}`;
}
