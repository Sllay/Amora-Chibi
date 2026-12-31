import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import {
  reconcileBatchCost,
  fictionalBatchReceipts,
} from '../scripts/probes/c5_batch_cost.mjs';

const corpus = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url), 'utf8'));
const ok = () => {
  const { arms, expected_case_ids } = fictionalBatchReceipts(corpus);
  return { arms, expected_case_ids };
};
const base = (input) => input.arms.base.private_receipts;
const candidate = (input) => input.arms.candidate.private_receipts;

test('56 iniciais + reescritas dentro do teto, zero explicito: concilia', () => {
  const r = reconcileBatchCost(ok());
  assert.equal(r.reconciled, true);
  assert.deepEqual(r.reasons, []);
  assert.equal(r.summary.base.initial, 28);
  assert.equal(r.summary.base.rewrites, 0);
  assert.equal(r.summary.candidate.initial, 28);
  assert.equal(r.summary.candidate.rewrites, 2);
  assert.equal(r.summary.total_receipts, 58);
  assert.equal(r.summary.total_cost, 0);
  assert.deepEqual(r.summary.base.missing_cases, []);
  assert.deepEqual(r.summary.candidate.missing_cases, []);
  // Resumo sem request_id, resposta ou chave.
  assert.equal(JSON.stringify(r).includes('req-ficticio'), false);
});

test('sem nenhuma reescrita tambem concilia (56 recibos)', () => {
  const input = ok();
  input.arms.candidate.private_receipts = candidate(input).slice(0, 28);
  const r = reconcileBatchCost(input);
  assert.equal(r.reconciled, true);
  assert.equal(r.summary.total_receipts, 56);
  assert.equal(r.summary.candidate.rewrites, 0);
});

test('faltante em qualquer braco reprova e resume o caso', () => {
  const input = ok();
  const removed = base(input).pop();
  const r = reconcileBatchCost(input);
  assert.equal(r.reconciled, false);
  assert.deepEqual(r.summary.base.missing_cases, [removed.case_id]);
  assert.ok(r.reasons.some((m) => m.includes(removed.case_id)));
  assert.equal(r.summary.total_cost, null);
});

test('custo ausente ou diferente de zero reprova', () => {
  const absent = ok();
  delete candidate(absent)[3].cost_signal;
  const rAbsent = reconcileBatchCost(absent);
  assert.equal(rAbsent.reconciled, false);
  assert.ok(rAbsent.reasons.some((m) => m.includes('custo ausente')));

  const nonzero = ok();
  base(nonzero)[0].cost_signal = '0.01';
  const rNonzero = reconcileBatchCost(nonzero);
  assert.equal(rNonzero.reconciled, false);
  assert.ok(rNonzero.reasons.some((m) => m.includes('diferente de zero')));
});

test('429, modelo fora do fixado e status ausente reprovam', () => {
  const limited = ok();
  candidate(limited)[0].status = 429;
  assert.equal(reconcileBatchCost(limited).reconciled, false);

  const otherModel = ok();
  base(otherModel)[0].model = 'inferway/outro-modelo';
  const rModel = reconcileBatchCost(otherModel);
  assert.equal(rModel.reconciled, false);
  assert.ok(rModel.reasons.some((m) => m.includes('modelo fixado')));

  const noStatus = ok();
  delete base(noStatus)[0].status;
  assert.equal(reconcileBatchCost(noStatus).reconciled, false);
});

test('request_id repetido entre bracos reprova sem ecoar o id', () => {
  const input = ok();
  candidate(input)[0].request_id = base(input)[0].request_id;
  const r = reconcileBatchCost(input);
  assert.equal(r.reconciled, false);
  assert.ok(r.reasons.some((m) => m.includes('request_id repetido')));
  assert.equal(JSON.stringify(r).includes(base(input)[0].request_id), false);
});

test('teto por caso: base sem reescrita, candidata no maximo uma', () => {
  const baseTwice = ok();
  baseTwice.arms.base.private_receipts.push({
    ...base(baseTwice)[0], request_id: 'req-extra-base',
  });
  const rBase = reconcileBatchCost(baseTwice);
  assert.equal(rBase.reconciled, false);
  assert.ok(rBase.reasons.some((m) => m.includes('só 1 inicial')));

  const candidateThrice = ok();
  candidateThrice.arms.candidate.private_receipts.push({
    ...candidate(candidateThrice)[0], request_id: 'req-extra-candidata',
  });
  const rCandidate = reconcileBatchCost(candidateThrice);
  assert.equal(rCandidate.reconciled, false);
  assert.ok(rCandidate.reasons.some((m) => m.includes('máx. 1 inicial + 1 reescrita')));
});

test('caso fora do corpus e campo proibido reprovam', () => {
  const outside = ok();
  base(outside)[0].case_id = 'edge-01';
  const rOutside = reconcileBatchCost(outside);
  assert.equal(rOutside.reconciled, false);
  assert.ok(rOutside.reasons.some((m) => m.includes('fora do corpus')));

  for (const field of ['response', 'api_key', 'arm']) {
    const input = ok();
    candidate(input)[0][field] = 'nao-deveria-estar-aqui';
    const r = reconcileBatchCost(input);
    assert.equal(r.reconciled, false, field);
    assert.equal(JSON.stringify(r).includes('nao-deveria-estar-aqui'), false, field);
  }
});

test('revisao misturada no braco ou igual entre bracos reprova', () => {
  const mixed = ok();
  base(mixed)[1].revision = 'outra-revisao';
  assert.equal(reconcileBatchCost(mixed).reconciled, false);

  const same = ok();
  for (const r of candidate(same)) r.revision = 'ficticia-base';
  const rSame = reconcileBatchCost(same);
  assert.equal(rSame.reconciled, false);
  assert.ok(rSame.reasons.some((m) => m.includes('mesma revisão')));
});

test('smoke ficticio nao fecha custo real', () => {
  const output = spawnSync(
    process.execPath,
    ['scripts/probes/c5_batch_cost.mjs', '--fictional'],
    { encoding: 'utf8' },
  );
  assert.equal(output.status, 1);
  const smoke = JSON.parse(output.stdout);
  assert.equal(smoke.fictional, true);
  assert.equal(smoke.reconciled, false);
  assert.match(smoke.verdict, /não fecha custo real/);
});

test('etapas explícitas: duas iniciais não viram inicial + reescrita', () => {
  const input = ok();
  candidate(input).find((r) => r.attempt === 'rewrite').attempt = 'initial';
  const result = reconcileBatchCost(input);
  assert.equal(result.reconciled, false);
  assert.ok(result.reasons.some((x) => x.includes('mais de uma inicial')));
});

test('reescrita sem inicial e recibo sem revisão não conciliam', () => {
  const input = ok();
  const removed = candidate(input).shift();
  const result = reconcileBatchCost(input);
  assert.equal(result.reconciled, false);
  assert.ok(result.summary.candidate.missing_cases.includes(removed.case_id));
  const noRev = ok();
  delete candidate(noRev)[0].revision;
  assert.equal(reconcileBatchCost(noRev).reconciled, false);
});

test('identidade do conjunto de recibos não depende da ordem, mas muda com outro Request ID', () => {
  const input = ok();
  const original = reconcileBatchCost(input);
  assert.match(original.summary.base.receipt_set_id, /^[a-f0-9]{64}$/);
  assert.equal(JSON.stringify(original).includes(base(input)[0].request_id), false);
  base(input).reverse(); // Há uma única inicial por caso na base.
  assert.equal(reconcileBatchCost(input).summary.base.receipt_set_id, original.summary.base.receipt_set_id);
  base(input)[0].request_id = 'fixture-other-run';
  const altered = reconcileBatchCost(input);
  assert.equal(altered.reconciled, true);
  assert.notEqual(altered.summary.base.receipt_set_id, original.summary.base.receipt_set_id);
  assert.equal(altered.summary.candidate.receipt_set_id, original.summary.candidate.receipt_set_id);
});
