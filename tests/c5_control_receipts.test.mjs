import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  reconcileControlReceipts,
  fictionalControlReceipts,
} from '../scripts/probes/c5_control_receipts.mjs';

const ok = () => ({ receipts: fictionalControlReceipts().receipts });

test('dois recibos distintos, mesmo caso/modelo, zero explicito: libera', () => {
  const r = reconcileControlReceipts(ok());
  assert.equal(r.released, true);
  assert.deepEqual(r.reasons, []);
  assert.equal(r.summary.control_receipts, 2);
  assert.equal(r.summary.control_case_id, 'casual-01');
  assert.equal(r.summary.expected_pairs, 28);
  assert.equal(r.summary.expected_initial_calls, 56);
  assert.equal(r.summary.max_rewrites, 28);
  assert.equal(r.summary.cost_zero_explicit, true);
  // Parecer nao carrega resposta, chave A/B nem credencial.
  assert.equal(JSON.stringify(r).includes('req-ficticio'), false);
});

test('custo ausente reprova: nao inferir zero de campo que nao apareceu', () => {
  const input = ok();
  delete input.receipts[1].cost_signal;
  const r = reconcileControlReceipts(input);
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('custo ausente')));
  assert.equal(r.summary, null);
});

test('custo diferente de zero reprova', () => {
  const input = ok();
  input.receipts[0].cost_signal = 0.01;
  const r = reconcileControlReceipts(input);
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('diferente de zero')));
});

test('429 reprova mesmo com custo zero', () => {
  const input = ok();
  input.receipts[1].status = 429;
  const r = reconcileControlReceipts(input);
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('429')));
});

test('request_id repetido nao prova duas chamadas', () => {
  const input = ok();
  input.receipts[1].request_id = input.receipts[0].request_id;
  const r = reconcileControlReceipts(input);
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('request_id repetido')));
});

test('mesma revisao, caso divergente e modelo divergente reprovam', () => {
  const sameRevision = ok();
  sameRevision.receipts[1].revision = sameRevision.receipts[0].revision;
  assert.equal(reconcileControlReceipts(sameRevision).released, false);

  const otherCase = ok();
  otherCase.receipts[1].case_id = 'casual-02';
  const rCase = reconcileControlReceipts(otherCase);
  assert.equal(rCase.released, false);
  assert.ok(rCase.reasons.some((m) => m.includes('casos divergentes')));

  const otherModel = ok();
  otherModel.receipts[1].model = 'outro/modelo';
  const rModel = reconcileControlReceipts(otherModel);
  assert.equal(rModel.released, false);
  assert.ok(rModel.reasons.some((m) => m.includes('modelos divergentes')));
});

test('quantidade diferente de dois recibos reprova', () => {
  assert.equal(reconcileControlReceipts({ receipts: [] }).released, false);
  const one = ok();
  one.receipts.pop();
  assert.equal(reconcileControlReceipts(one).released, false);
  const three = ok();
  three.receipts.push({ ...three.receipts[0], revision: 'terceira', request_id: 'req-3' });
  assert.equal(reconcileControlReceipts(three).released, false);
  assert.equal(reconcileControlReceipts({}).released, false);
  assert.equal(reconcileControlReceipts().released, false);
});

test('campo fora da allowlist reprova: resposta/chave nao entram', () => {
  for (const field of ['response', 'text', 'api_key', 'key', 'arm']) {
    const input = ok();
    input.receipts[0][field] = 'nao-deveria-estar-aqui';
    const r = reconcileControlReceipts(input);
    assert.equal(r.released, false, field);
    assert.ok(r.reasons.some((m) => m.includes(field)), field);
    assert.equal(JSON.stringify(r).includes('nao-deveria-estar-aqui'), false, field);
  }
});

test('expected_case_ids: controle precisa estar nos 28 do corpus', () => {
  const ids = ['casual-01', ...Array.from({ length: 27 }, (_, i) => `caso-${i + 2}`)];
  assert.equal(reconcileControlReceipts({ ...ok(), expected_case_ids: ids }).released, true);

  const fora = ids.map((id) => (id === 'casual-01' ? 'outro-01' : id));
  const r = reconcileControlReceipts({ ...ok(), expected_case_ids: fora });
  assert.equal(r.released, false);
  assert.ok(r.reasons.some((m) => m.includes('fora do corpus')));

  const curta = reconcileControlReceipts({ ...ok(), expected_case_ids: ids.slice(0, 27) });
  assert.equal(curta.released, false);
});

test('status ausente ou mesmo modelo fora da rota fixada não libera', () => {
  const missing = ok();
  delete missing.receipts[1].status;
  assert.equal(reconcileControlReceipts(missing).released, false);
  const wrong = ok();
  for (const receipt of wrong.receipts) receipt.model = 'outro/modelo';
  assert.equal(reconcileControlReceipts(wrong).released, false);
});

test('controle com reescrita exige opt-in, candidata, ordem, três IDs e custo explícito', () => {
  const input = ok();
  input.receipts = input.receipts.map(r => ({...r, attempt: 'initial'}));
  input.base_revision = input.receipts[0].revision;
  input.candidate_revision = input.receipts[1].revision;
  input.receipts.push({...input.receipts[1], attempt: 'rewrite', request_id: 'req-rewrite'});
  assert.equal(reconcileControlReceipts(input).released, false);
  input.control_rewrite_authorized = true;
  const valid = reconcileControlReceipts(input);
  assert.equal(valid.released, true);
  assert.equal(valid.summary.control_receipts, 3);
  assert.equal(valid.summary.candidate_control_rewrites, 1);
  for (const patch of [{cost_signal: null}, {cost_signal: 0.01}, {status: 402}, {attempt: 'initial'},
                       {revision: input.base_revision}, {request_id: input.receipts[0].request_id}, {case_id: 'casual-02'}]) {
    assert.equal(reconcileControlReceipts({...input, receipts: [...input.receipts.slice(0,2), {...input.receipts[2], ...patch}]}).released, false);
  }
  assert.equal(reconcileControlReceipts({...input, receipts: [...input.receipts, {...input.receipts[2], request_id: 'req-4'}]}).released, false);
});
