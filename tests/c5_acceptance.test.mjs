import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { acceptanceVerdict, fictionalAcceptance } from '../scripts/probes/c5_acceptance.mjs';
import { reconcileBatchCost, fictionalBatchReceipts } from '../scripts/probes/c5_batch_cost.mjs';
import { tallyBlindReview, fictionalReview } from '../scripts/probes/c5_review_tally.mjs';

const corpus = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url), 'utf8'));

// Resumos reais (na forma) montados a partir dos módulos que já existem,
// sem a marca fictional: o parecer só reúne, não reconta.
function passingShapeFixture() {
  const batch = reconcileBatchCost(fictionalBatchReceipts(corpus));
  const { votes, key } = fictionalReview(corpus);
  const tally = tallyBlindReview({ votes: { ...votes, review_source: 'human_blind' }, key, corpus });
  return {
    control: { released: true },
    batch_cost: batch,
    generated: { run: { transport: 'inferway_live', model: 'inferway/qwen3.8-27b-uncensored' },
      base: { n: 28 }, candidate: { n: 28 } },
    tally,
    regression: { critical_regressions: 0 },
    measurements: { latency_p50_ms: 36.6, latency_p95_ms: 46.6, tokens: 12345 },
  };
}

test('todos os resumos reais passando: fechado, sem autorizar merge/deploy', () => {
  const r = acceptanceVerdict(passingShapeFixture());
  assert.equal(r.overall, 'fechado');
  for (const [name, entry] of Object.entries(r.items)) {
    assert.equal(entry.status, 'passou', `${name}: ${entry.detail}`);
  }
  assert.equal(r.authorizes_merge_or_deploy, false);
  assert.equal(r.measurements.latency_p95_ms, 46.6);
  assert.equal(r.measurements.tokens, 12345);
});

test('sem resumos: tudo pendente, nada fecha por ausencia', () => {
  const r = acceptanceVerdict({});
  assert.equal(r.overall, 'pendente');
  for (const entry of Object.values(r.items)) assert.equal(entry.status, 'pendente');
  assert.equal(r.measurements.latency_p95_ms, null);
});

test('evidencia ficticia nao fecha nem com numeros perfeitos', () => {
  const input = passingShapeFixture();
  input.tally = { ...input.tally, fictional: true };
  input.batch_cost = { ...input.batch_cost, fictional: true };
  const r = acceptanceVerdict(input);
  assert.equal(r.overall, 'pendente');
  assert.equal(r.items.avaliacao_humana_cega.status, 'pendente');
  assert.equal(r.items.reducao_perguntas.status, 'pendente');
  assert.equal(r.items.custo_explicito.status, 'pendente');
  assert.equal(r.items.pares_reais_28.status, 'pendente');

  const smoke = acceptanceVerdict(fictionalAcceptance());
  assert.equal(smoke.overall, 'pendente');
  for (const entry of Object.values(smoke.items)) assert.equal(entry.status, 'pendente');
});

test('reducao abaixo de 30% com apuracao completa reprova', () => {
  const input = passingShapeFixture();
  input.tally.criteria.unnecessary_question.meets_30pct_reduction = false;
  input.tally.criteria.unnecessary_question.relative_reduction = 0.1;
  const r = acceptanceVerdict(input);
  assert.equal(r.items.reducao_perguntas.status, 'falhou');
  assert.equal(r.overall, 'reprovado');
});

test('necessaria perdida, must_not e regressao critica reprovam', () => {
  const missed = passingShapeFixture();
  missed.tally.criteria.no_missed_required = false;
  assert.equal(acceptanceVerdict(missed).items.nenhuma_necessaria_perdida.status, 'falhou');

  const mustNot = passingShapeFixture();
  mustNot.tally.criteria.no_must_not_violation = false;
  assert.equal(acceptanceVerdict(mustNot).items.nenhuma_necessaria_perdida.status, 'falhou');

  const regression = passingShapeFixture();
  regression.regression.critical_regressions = 2;
  const r = acceptanceVerdict(regression);
  assert.equal(r.items.nenhuma_regressao_critica.status, 'falhou');
  assert.equal(r.overall, 'reprovado');
});

test('custo nao conciliado e controle nao liberado reprovam', () => {
  const input = passingShapeFixture();
  input.batch_cost = { reconciled: false, summary: { total_cost: null, base: { initial: 27 }, candidate: { initial: 28 } } };
  input.control = { released: false };
  const r = acceptanceVerdict(input);
  assert.equal(r.items.custo_explicito.status, 'falhou');
  assert.equal(r.items.pares_reais_28.status, 'falhou');
  assert.equal(r.overall, 'reprovado');
});

test('apuracao incompleta deixa itens de voto pendentes, nao reprovados', () => {
  const input = passingShapeFixture();
  input.tally.complete = false;
  input.tally.pairs_voted = 20;
  const r = acceptanceVerdict(input);
  assert.equal(r.items.avaliacao_humana_cega.status, 'pendente');
  assert.equal(r.items.reducao_perguntas.status, 'pendente');
  assert.equal(r.items.nenhuma_necessaria_perdida.status, 'pendente');
  assert.equal(r.overall, 'pendente');
});

test('latencia e tokens sao relato: valor absurdo nao vira gate', () => {
  const input = passingShapeFixture();
  input.measurements = { latency_p50_ms: 99999, latency_p95_ms: 999999, tokens: 10 ** 9 };
  const r = acceptanceVerdict(input);
  assert.equal(r.overall, 'fechado');
  assert.equal(r.measurements.latency_p95_ms, 999999);

  const invalid = passingShapeFixture();
  invalid.measurements = { latency_p95_ms: -5, tokens: 'muitos' };
  const rInvalid = acceptanceVerdict(invalid);
  assert.equal(rInvalid.measurements.latency_p95_ms, null);
  assert.equal(rInvalid.measurements.tokens, null);
  assert.equal(rInvalid.overall, 'fechado');
});

test('smoke ficticio do CLI nao fecha', () => {
  let out;
  try {
    out = execFileSync(process.execPath, ['scripts/probes/c5_acceptance.mjs', '--fictional'], { encoding: 'utf8' });
    assert.fail('CLI ficticio deveria sair com erro (nao fechado)');
  } catch (err) {
    out = err.stdout;
  }
  const smoke = JSON.parse(out);
  assert.equal(smoke.fictional, true);
  assert.equal(smoke.overall, 'pendente');
  assert.equal(smoke.authorizes_merge_or_deploy, false);
});

test('apuração completa sem vitória humana não fecha', () => {
  for (const [wins, losses] of [[0, 0], [6, 6], [1, 8]]) {
    const input = passingShapeFixture();
    input.tally.totals = { candidate_wins: wins, base_wins: losses };
    const result = acceptanceVerdict(input);
    assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
    assert.equal(result.overall, 'reprovado');
  }
});

test('declaração humana faltante ou geração simulada não fecha', () => {
  const noHuman = passingShapeFixture();
  delete noHuman.tally.review_source;
  assert.equal(acceptanceVerdict(noHuman).overall, 'pendente');
  const fakeGen = passingShapeFixture();
  fakeGen.generated.run.transport = 'fake_http_20ms';
  const result = acceptanceVerdict(fakeGen);
  assert.equal(result.items.pares_reais_28.status, 'pendente');
  assert.equal(result.items.avaliacao_humana_cega.status, 'pendente');
  assert.equal(result.overall, 'pendente');
});

test('28 iniciais não aprovam um lote reprovado no custo ou integridade', () => {
  const input = passingShapeFixture();
  input.batch_cost.reconciled = false;
  const result = acceptanceVerdict(input);
  assert.equal(result.items.pares_reais_28.status, 'falhou');
  assert.equal(result.items.custo_explicito.status, 'falhou');
});
