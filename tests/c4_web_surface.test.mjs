import assert from "node:assert/strict";
import test from "node:test";
import { createWebSurface, normalizeCues, parseTurnResponse,
  parseWebState, peopleRevisionAction, TurnDeduper } from "../web/c4-web-surface.mjs";

import { BrowserState } from "../web/browser-state.mjs";
import { app, storage, token } from "./helpers/web-app.mjs";

const statePayload = { experience: { core_version: "core-1", expression_profile: "amora-v3", people_catalog_revision: 8 } };
const turnPayload = { reply_queued: { id: "q1" }, display_text: "Minha mãe é a Uriel.",
  metadata: { cognitive_turn_id: "t1", cues: [{ kind: "warm" }, "warm", { type: "smile", intensity: 0.5 }, null, {}] } };

test("state: contract fields parsed, revision stringified", () => {
  assert.deepEqual(parseWebState(statePayload),
    { coreVersion: "core-1", expressionProfile: "amora-v3", peopleCatalogRevision: "8", complete: true });
});
test("state: missing fields are incomplete, never invented", () => {
  const s = parseWebState({ experience: { core_version: "core-1" } });
  assert.equal(s.complete, false); assert.equal(s.expressionProfile, null);
  assert.equal(parseWebState(null).complete, false);
});
test("turn: ids, text and deduped cues", () => {
  const t = parseTurnResponse(turnPayload);
  assert.equal(t.replyId, "q1"); assert.equal(t.cognitiveTurnId, "t1");
  assert.equal(t.displayText, "Minha mãe é a Uriel."); assert.equal(t.deduplicable, true);
  assert.deepEqual(t.cues, [{ kind: "warm", value: null }, { kind: "smile", value: 0.5 }]);
});
test("cues: non-array -> empty", () => assert.deepEqual(normalizeCues("x"), []));
test("dedupe: same reply or same cognitive turn shown once", () => {
  const d = new TurnDeduper();
  assert.equal(d.accept(parseTurnResponse(turnPayload)), true);
  assert.equal(d.accept(parseTurnResponse(turnPayload)), false);
  assert.equal(d.accept(parseTurnResponse({ ...turnPayload, reply_queued: { id: "q2" } })), false);
  assert.equal(d.accept(parseTurnResponse({ display_text: "oi" })), true);
});
test("people revision: load/reload/keep", () => {
  assert.equal(peopleRevisionAction(null, "8"), "load");
  assert.equal(peopleRevisionAction("8", "9"), "reload");
  assert.equal(peopleRevisionAction("8", 8), "keep");
  assert.equal(peopleRevisionAction("8", null), "keep");
});
test("state updates signal changed catalog revision without treating missing data as a new revision", () => {
  const actions = [];
  const surface = createWebSurface({ onPeopleRevision: (action) => actions.push(action) });
  assert.equal(surface.acceptState(statePayload).peopleAction, "load");
  assert.equal(surface.acceptState(null).peopleAction, "keep");
  assert.equal(surface.acceptState(statePayload).peopleAction, "keep");
  assert.equal(surface.acceptState({ experience: { ...statePayload.experience, people_catalog_revision: 9 } }).peopleAction, "reload");
  assert.deepEqual(actions, ["load", "reload"]);
});

test("shipped chat: authenticates state, renders claimed turn once through audio failure and reconnect", async () => {
  const local = storage();
  new BrowserState(local).savePairing(token);
  const claim = { id: "q1", text: "Fala para voz.", display_text: turnPayload.display_text,
    privacy_scope: "PERSONAL", metadata: turnPayload.metadata };
  let pending = [claim];
  const fetch = (path) => {
    if (path === "/v1/web/state") return Response.json(statePayload);
    if (path.startsWith("/v1/conversation/next")) return Response.json({ utterance: pending.shift() ?? null });
  };
  const view = await app(local, { fetch });
  assert.equal(view.nodes.get("diagExperience").textContent, "core-1 · amora-v3 · catálogo rev 8");
  assert.equal(view.calls.find(call => call.path === "/v1/web/state").request.headers.get("Authorization"), `Bearer ${token}`);
  assert.deepEqual(view.messages().filter(msg => msg.role === "amora"), [{ role: "amora", text: turnPayload.display_text }]);
  assert.match(view.nodes.get("diagVoice").textContent, /texto preservado/);
  assert.equal(view.nodes.get("messages").events.length, 1);
  assert.equal(view.nodes.get("messages").events[0].type, "amora:expression-cues");
  assert.deepEqual(view.nodes.get("messages").events[0].detail, normalizeCues(turnPayload.metadata.cues));
  assert.equal(view.calls.filter(call => call.path.endsWith("/audio")).length, 1);
  pending = [{ ...claim, id: "q2" }];
  await view.context.fillSpeechQueue();
  assert.equal(view.messages().filter(msg => msg.role === "amora").length, 1);
  assert.equal(view.nodes.get("messages").events.length, 1);
  assert.equal(view.calls.filter(call => call.path.endsWith("/audio")).length, 1);
  const reopened = await app(local, { fetch });
  assert.equal(reopened.messages().filter(msg => msg.role === "amora").length, 1);
  assert.equal(reopened.nodes.get("messages").events.length, 0);
});

test("SSE completion without authorized claim does not present a response", async () => {
  const local = storage();
  new BrowserState(local).savePairing(token);
  const view = await app(local, { fetch: path => path !== "/v1/web/utterance/stream" ? undefined
    : new Response(`event: completed\ndata: ${JSON.stringify({ reply_queued: { ...turnPayload.reply_queued,
      display_text: turnPayload.display_text, metadata: turnPayload.metadata } })}\n\n`,
      { headers: { "content-type": "text/event-stream" } }),
  });
  await view.context.submitText("teste local");
  assert.equal(view.messages().filter(msg => msg.role === "amora").length, 0);
  assert.equal(view.calls.filter(call => call.path === "/v1/web/utterance/stream").length, 1);
});

test("unpaired browser never requests or presents private experience data", async () => {
  const view = await app(storage());
  assert.equal(view.calls.some(call => call.path === "/v1/web/state"), false);
  assert.equal(view.calls.some(call => call.path.startsWith("/v1/conversation/next")), false);
});
