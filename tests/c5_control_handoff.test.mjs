import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { reconcileControlReceipts } from '../scripts/probes/c5_control_receipts.mjs';
import { buildBlindReviewPacket, fictionalPairs } from '../scripts/probes/c5_review_packet.mjs';
import { tallyBlindReview, fictionalReview } from '../scripts/probes/c5_review_tally.mjs';

// Handoff do controle C5 (lote c5/uriel-controle-e2e): recibos fictícios no
// formato que sai do executor (scripts/probes/c5_dm_live.py: request_id,
// model, status e cost_signal só quando o custo veio confirmado), com o
// operador acrescentando case_id/revision por processo. Sem rede, sem
// resposta e sem chave: só metadados decidem se os 28 pares liberam.

const corpus = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url), 'utf8'));
const MODEL = 'inferway/qwen3.8-27b-uncensored';

function executorReceipt(revision, requestId, extra = {}) {
  return {
    case_id: 'casual-01',
    revision,
    request_id: requestId,
    model: MODEL,
    status: 200,
    ...extra,
  };
}

const pair = (extraA = {}, extraB = {}) => ({
  receipts: [
    executorReceipt('540c8b8', 'req-executor-1', extraA),
    executorReceipt('c5-candidata', 'req-executor-2', extraB),
  ],
  expected_case_ids: corpus.cases.map((c) => c.id),
});

test('custo apurado depois no painel: ausente reprova, zero explicito libera', () => {
  // Executor nao viu custo na resposta: recibo sai sem cost_signal.
  const semCusto = reconcileControlReceipts(pair());
  assert.equal(semCusto.released, false);
  assert.ok(semCusto.reasons.some((m) => m.includes('custo ausente')));

  // Operador confere no painel e anexa o zero explicito dos dois lados.
  const apurado = reconcileControlReceipts(pair(
    { cost_signal: '0.00' },
    { cost_signal: 0 },
  ));
  assert.equal(apurado.released, true);
  assert.deepEqual(apurado.reasons, []);
  assert.equal(apurado.summary.expected_initial_calls, 56);
});

test('custo ainda ausente de um lado so nao libera', () => {
  const r = reconcileControlReceipts(pair({ cost_signal: 0 }));
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('recibo 2') && m.includes('custo ausente')));
  assert.equal(r.summary, null);
});

test('429 do executor nao libera os 28', () => {
  const r = reconcileControlReceipts(pair(
    { cost_signal: 0 },
    { cost_signal: 0, status: 429 },
  ));
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('429')));
});

test('recibo duplicado nao prova duas chamadas', () => {
  const duplicado = pair({ cost_signal: 0 }, { cost_signal: 0 });
  duplicado.receipts[1] = { ...duplicado.receipts[0], revision: 'c5-candidata' };
  const r = reconcileControlReceipts(duplicado);
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('request_id repetido')));
});

test('dois modelos iguais mas fora do modelo fixado nao liberam', () => {
  const fora = pair({ cost_signal: 0 }, { cost_signal: 0 });
  fora.receipts = fora.receipts.map((r) => ({ ...r, model: 'inferway/outro-modelo' }));
  const r = reconcileControlReceipts(fora);
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('modelo fixado')));
  // Nao e divergencia entre eles: e a rota fixada que nao confere.
  assert.equal(r.reasons.some((m) => m.includes('modelos divergentes')), false);
});

test('smoke ficticio nao libera o lote real', () => {
  const output = spawnSync(
    process.execPath,
    ['scripts/probes/c5_control_receipts.mjs', '--fictional'],
    { encoding: 'utf8' },
  );
  assert.equal(output.status, 1);
  const smoke = JSON.parse(output.stdout);
  assert.equal(smoke.fictional, true);
  assert.equal(smoke.released, false);
  assert.match(smoke.verdict, /não libera/);
});

test('liberado o controle, caderno e apuracao saem sem chave nem resposta do recibo', () => {
  const controle = reconcileControlReceipts(pair({ cost_signal: 0 }, { cost_signal: 0 }));
  assert.equal(controle.released, true);
  // Parecer nao carrega request_id nem qualquer resposta.
  assert.equal(JSON.stringify(controle).includes('req-executor'), false);

  const packet = buildBlindReviewPacket({ corpus, pairs: fictionalPairs(corpus) });
  assert.equal(packet.packet_cases, 28);
  assert.equal(packet.vote_form.votes.length, 28);
  for (const forbidden of ['candidate', 'req-executor', 'cost_signal']) {
    assert.equal(packet.markdown.includes(forbidden), false, forbidden);
  }

  const { votes, key } = fictionalReview(corpus);
  const tally = tallyBlindReview({ votes, key, corpus });
  assert.equal(tally.complete, true);
  assert.equal(tally.pairs_voted, 28);
});
