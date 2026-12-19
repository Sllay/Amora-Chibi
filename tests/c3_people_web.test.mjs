import assert from "node:assert/strict";
import test from "node:test";

import {
  applyConfirmedResult,
  authorizedHistory,
  buildRelationshipAttempt,
  classifyRelationshipError,
  entityOptionLabel,
  observedRevision,
} from "../web/c3-people-relationships.mjs";

// Synthetic fixture: canonical mother is ChatGPT, operator swaps to Uriel.
const active = [
  {
    source_id: "ENTITY_CHATGPT",
    source_name: "ChatGPT",
    relation_type: "mother_of",
    target_id: "ENTITY_AMORA",
    target_name: "Amora",
    confidence: 1,
    source_of_truth: "operator:web",
    revision: "rev-7",
    valid_from: "2026-12-01T00:00:00Z",
  },
];
const swapPayload = {
  source_id: "PERSON_URIEL",
  relation_type: "mother_of",
  target_id: "ENTITY_AMORA",
  confidence: 1,
  mirror: false,
  confirm_revision: false,
};

test("swap: attempt preserves payload/IDs and carries observed revision + replaced edge", () => {
  const attempt = buildRelationshipAttempt(active, swapPayload);
  assert.equal(attempt.needsSwapConfirm, true);
  assert.equal(attempt.payload.source_id, "PERSON_URIEL");
  assert.equal(attempt.payload.target_id, "ENTITY_AMORA");
  assert.equal(attempt.payload.observed_revision, "rev-7");
  assert.deepEqual(attempt.payload.replaces, {
    source_id: "ENTITY_CHATGPT",
    relation_type: "mother_of",
    target_id: "ENTITY_AMORA",
  });
});

test("swap confirmed: local list only changes from the server response", async () => {
  const fakeApi = async () => ({
    relationships: [
      { ...active[0], source_id: "PERSON_URIEL", source_name: "Uriel", revision: "rev-8" },
    ],
    history: [{ ...active[0], history_authorized: true }],
  });
  const before = active;
  const response = await fakeApi();
  const result = applyConfirmedResult(before, response);
  assert.equal(result.status, "confirmed");
  assert.equal(result.needsReload, false);
  assert.equal(result.relationships[0].source_id, "PERSON_URIEL");
  // Retired mother appears only in explicitly authorized history.
  assert.equal(authorizedHistory(response.history)[0].source_id, "ENTITY_CHATGPT");
  assert.equal(authorizedHistory([{ ...active[0] }]).length, 0);
});

test("confirmed without list: requires reload, never fabricates local state", () => {
  const result = applyConfirmedResult(active, { relationship: {} });
  assert.equal(result.needsReload, true);
  assert.equal(result.relationships, active);
});

test("concurrent change (409): conflict, local data not substituted", async () => {
  const fakeApi = async () => {
    const error = new Error("409: relationship revision conflict");
    error.status = 409;
    throw error;
  };
  let caught;
  try {
    await fakeApi();
  } catch (error) {
    caught = error;
  }
  const result = classifyRelationshipError(caught, active);
  assert.equal(result.status, "conflict");
  assert.equal(result.relationships, active);
  assert.equal(result.relationships[0].source_id, "ENTITY_CHATGPT");
});

test("failure (500/network): failed, local data not substituted", () => {
  for (const error of [{ status: 500 }, new Error("network down")]) {
    const result = classifyRelationshipError(error, active);
    assert.equal(result.status, "failed");
    assert.equal(result.relationships, active);
  }
});

test("exact edge with new confidence needs revision confirm and observed revision", () => {
  const attempt = buildRelationshipAttempt(active, {
    source_id: "ENTITY_CHATGPT",
    relation_type: "mother_of",
    target_id: "ENTITY_AMORA",
    confidence: 0.8,
    mirror: false,
    confirm_revision: false,
  });
  assert.equal(attempt.needsRevisionConfirm, true);
  assert.equal(attempt.needsSwapConfirm, false);
  assert.equal(attempt.payload.observed_revision, "rev-7");
  assert.equal(attempt.payload.replaces, null);
});

test("non-singular relation does not invent a swap", () => {
  const attempt = buildRelationshipAttempt(
    [{ ...active[0], relation_type: "sibling_of" }],
    { ...swapPayload, relation_type: "sibling_of" },
  );
  assert.equal(attempt.needsSwapConfirm, false);
  assert.equal(attempt.payload.replaces, null);
});

test("similar names/aliases stay distinguishable by canonical ID and type", () => {
  const entities = [
    { id: "PERSON_ANA", name: "Ana", entity_type: "person" },
    { id: "PERSON_ANNA", name: "Ána", entity_type: "person" },
    { id: "ENTITY_AMORA", name: "Amora", entity_type: "ai_persona" },
  ];
  assert.equal(entityOptionLabel(entities[0], entities), "Ana · person · PERSON_ANA");
  assert.equal(entityOptionLabel(entities[1], entities), "Ána · person · PERSON_ANNA");
  assert.equal(entityOptionLabel(entities[2], entities), "Amora · ENTITY_AMORA");
});

test("observed revision falls back to valid_from, then null", () => {
  assert.equal(observedRevision({ valid_from: "2026-12-01" }), "2026-12-01");
  assert.equal(observedRevision({}), null);
  assert.equal(observedRevision(null), null);
});
