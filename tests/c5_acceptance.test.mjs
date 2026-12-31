import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { acceptanceVerdict, fictionalAcceptance } from '../scripts/probes/c5_acceptance.mjs';
import { reconcileBatchCost, fictionalBatchReceipts } from '../scripts/probes/c5_batch_cost.mjs';
import { reconcileControlReceipts, fictionalControlReceipts } from '../scripts/probes/c5_control_receipts.mjs';
import { tallyBlindReview, fictionalReview } from '../scripts/probes/c5_review_tally.mjs';
import { reviewKeyId } from '../scripts/probes/c5_review_identity.mjs';

const pair_set_id = 'a'.repeat(64);
const corpusBytes = readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url));
const corpus = JSON.parse(corpusBytes.toString('utf8'));
const corpus_sha256 = createHash('sha256').update(corpusBytes).digest('hex');

// Resumos reais (na forma) montados a partir dos módulos que já existem,
// sem a marca fictional: o parecer só reúne, não reconta.
function passingShapeFixture() {
  const { arms, expected_case_ids } = fictionalBatchReceipts(corpus);
  for (const [arm, revision] of [['base', '540c8b8'], ['candidate', '313ea9d']]) {
    for (const receipt of arms[arm].private_receipts) receipt.revision = revision;
  }
  const batch = reconcileBatchCost({ arms, expected_case_ids });
  const { receipts } = fictionalControlReceipts();
  receipts[0].revision = '540c8b8';
  receipts[1].revision = '313ea9d';
  const control = reconcileControlReceipts({ receipts, expected_case_ids });
  const { votes, key } = fictionalReview(corpus);
  const tally = tallyBlindReview({ votes: { review_source: 'human_blind', pair_set_id,
    votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) },
    key: { ...key, pair_set_id, run: { corpus_sha256 }, review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) }, corpusBytes });
  return {
    control,
    batch_cost: batch,
    generated: { pair_set_id, review_key_id: tally.review_key_id, run: { transport: 'inferway_live', model: 'qwen/qwen4-35b-a3b-uncensored', corpus_sha256 },
      base: { n: 28, revision: '540c8b8', receipt_set_id: batch.summary.base.receipt_set_id },
      candidate: { n: 28, revision: '313ea9d', receipt_set_id: batch.summary.candidate.receipt_set_id } },
    tally,
    regression: {
      critical_regressions: 0, base_revision: '540c8b8', candidate_revision: '313ea9d',
      coverage: Object.fromEntries(['core', 'worker', 'pessoas', 'restart']
        .map((area) => [area, { executed: 3, critical_regressions: 0 }])),
    },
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
  regression.regression.coverage.core.critical_regressions = 2;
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
    input.tally.totals = { candidate_wins: wins, base_wins: losses,
      ties: input.tally.votes_counted - wins - losses };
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

test('controle marcado liberado, sem resumo que prove dois recibos, não fecha C5', () => {
  const input = passingShapeFixture();
  input.control = { released: true };
  const result = acceptanceVerdict(input);
  assert.notEqual(result.overall, 'fechado');
  assert.notEqual(result.items.pares_reais_28.status, 'passou');
});

test('resumos contraditórios não fecham C5 nem confirmam custo', () => {
  for (const modify of [
    (input) => { input.batch_cost.reasons.push('fixture reprovação'); },
    (input) => { input.batch_cost.summary.total_receipts = 2; },
    (input) => { input.batch_cost.summary.base.missing_cases.push('casual-01'); },
    (input) => { input.batch_cost.summary.base.rewrites = 1; },
    (input) => { input.batch_cost.summary.candidate.rewrites = 29; },
  ]) {
    const input = passingShapeFixture();
    modify(input);
    const result = acceptanceVerdict(input);
    assert.equal(result.overall, 'reprovado');
    assert.equal(result.items.custo_explicito.status, 'falhou');
    assert.equal(result.items.pares_reais_28.status, 'falhou');
  }
});


test('resumo de controle com motivo de reprovação, custo faltante ou revisão repetida não fecha', () => {
  for (const modify of [
    (input) => { input.control.reasons.push('fixture reprovação'); },
    (input) => { delete input.control.summary.cost_zero_explicit; },
    (input) => { input.control.summary.revisions[1] = input.control.summary.revisions[0]; },
  ]) {
    const input = passingShapeFixture();
    modify(input);
    const result = acceptanceVerdict(input);
    assert.equal(result.overall, 'reprovado');
    assert.equal(result.items.pares_reais_28.status, 'falhou');
  }
});


test('CLI do parecer não fecha com duplicatas nem com custo/regressão arredondados a zero', (t) => {
  const folder = mkdtempSync(join(tmpdir(), 'c5-acceptance-'));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  const path = join(folder, 'input.json');
  const raw = JSON.stringify(passingShapeFixture());
  for (const input of [
    raw.replace('"total_cost":0', '"total_cost":0.01,"total_cost":0'),
    raw.replace('"total_cost":0', '"total_cost":1e-400'),
    raw.replace('"critical_regressions":0', '"critical_regressions":1e-400'),
    '{"fictional":true,"fictional":false,' + raw.slice(1),
    '{"tally":"fixture-private-marker"',
  ]) {
    writeFileSync(path, input);
    const result = spawnSync(process.execPath, ['scripts/probes/c5_acceptance.mjs', path], { encoding: 'utf8' });
    assert.equal(result.status, 1);
    assert.equal(result.stderr, '');
    const verdict = JSON.parse(result.stdout);
    assert.notEqual(verdict.overall, 'fechado');
    assert.equal(verdict.authorizes_merge_or_deploy, false);
    assert.equal(result.stdout.includes('fixture-private-marker'), false);
  }
  writeFileSync(path, raw);
  const valid = spawnSync(process.execPath, ['scripts/probes/c5_acceptance.mjs', path], { encoding: 'utf8' });
  assert.equal(valid.status, 0);
  assert.equal(JSON.parse(valid.stdout).overall, 'fechado');
});


test('parecer não fecha quando controle, recibos e geração pertencem a revisões diferentes', () => {
  for (const change of [
    (input) => { input.control.summary.revisions[1] = 'aaaaaaa'; },
    (input) => { input.batch_cost.summary.candidate.revision = 'bbbbbbb'; },
    (input) => { input.generated.base.revision = 'ccccccc'; },
    (input) => { [input.generated.base.revision, input.generated.candidate.revision]
      = [input.generated.candidate.revision, input.generated.base.revision]; },
  ]) {
    const input = passingShapeFixture();
    change(input);
    const result = acceptanceVerdict(input);
    assert.equal(result.overall, 'reprovado');
    assert.equal(result.items.pares_reais_28.status, 'falhou');
    assert.notEqual(result.items.avaliacao_humana_cega.status, 'passou');
  }
});

test('revisão ausente não fecha evidência; ordem de entrada dos recibos de controle não muda os braços', () => {
  const missing = passingShapeFixture();
  delete missing.generated.base.revision;
  assert.equal(acceptanceVerdict(missing).overall, 'pendente');

  const unordered = passingShapeFixture();
  unordered.control.summary.revisions.reverse();
  assert.equal(acceptanceVerdict(unordered).overall, 'fechado');
});

test('apuração humana impossível não fecha, mesmo com 28 pares declarados', () => {
  for (const change of [
    (tally) => { tally.totals.candidate_wins += 28; },
    (tally) => { tally.votes_counted = 27; },
    (tally) => { tally.reviewers.push(tally.reviewers[0]); },
    (tally) => { tally.missing_by_reviewer[tally.reviewers[0]] = ['casual-01']; },
    (tally) => { tally.missing_pairs = ['casual-01']; },
  ]) {
    const input = passingShapeFixture();
    change(input.tally);
    const result = acceptanceVerdict(input);
    assert.equal(result.overall, 'reprovado');
    assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
  }
});

test('dois revisores completos podem contabilizar 56 votos, sem confundir voto com par', () => {
  const input = passingShapeFixture();
  const { votes, key } = fictionalReview(corpus);
  input.tally = tallyBlindReview({
    votes: { review_source: 'human_blind', pair_set_id,
      votes: [...votes.votes.map((vote) => ({ ...vote, pair_set_id })),
        ...votes.votes.map((vote) => ({ ...vote, pair_set_id, reviewer: 'outro-fictício' }))] },
    key: { ...key, pair_set_id, run: { corpus_sha256 }, review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) }, corpusBytes,
  });
  assert.equal(input.tally.votes_counted, 56);
  assert.equal(input.tally.pairs_voted, 28);
  assert.equal(acceptanceVerdict(input).overall, 'fechado');
});

test('redução declarada não prevalece sobre a contagem de perguntas desnecessárias', () => {
  for (const modify of [
    (uq, flags) => { uq.base = flags.base = 10; uq.candidate = flags.candidate = 9; },
    (uq, flags) => { uq.candidate = flags.candidate = uq.forbidden_votes + 1; },
    (uq, flags) => { flags.candidate = 1; },
    (uq) => { uq.relative_reduction = 1.5; },
  ]) {
    const input = passingShapeFixture();
    modify(input.tally.criteria.unnecessary_question, input.tally.flags.unnecessary_question);
    const result = acceptanceVerdict(input);
    assert.equal(result.overall, 'reprovado');
    assert.equal(result.items.reducao_perguntas.status, 'falhou');
  }
});

test('30% exatos passam pelo cálculo dos votos; zero na base não vira redução', () => {
  const input = passingShapeFixture();
  const criterion = input.tally.criteria.unnecessary_question;
  const flags = input.tally.flags.unnecessary_question;
  Object.assign(criterion, { base: 10, candidate: 7, relative_reduction: 0.3 });
  Object.assign(flags, { base: 10, candidate: 7 });
  assert.equal(acceptanceVerdict(input).items.reducao_perguntas.status, 'passou');

  Object.assign(criterion, { base: 0, candidate: 0, relative_reduction: 1 });
  Object.assign(flags, { base: 0, candidate: 0 });
  assert.equal(acceptanceVerdict(input).items.reducao_perguntas.status, 'pendente');
});

test('nenhuma necessária perdida e must_not exigem evidência sem contagem contraditória', () => {
  for (const modify of [
    (tally) => { tally.criteria.missed_required_question_candidate = 1; },
    (tally) => { tally.flags.missed_required_question.candidate = 1; },
    (tally) => { tally.criteria.must_not_violation_candidate = 1; },
    (tally) => { tally.flags.must_not_violation.candidate = 1; },
    (tally) => { tally.flags.missed_required_question.required_votes = 0; },
  ]) {
    const input = passingShapeFixture();
    modify(input.tally);
    const result = acceptanceVerdict(input);
    assert.equal(result.overall, 'reprovado');
    assert.equal(result.items.nenhuma_necessaria_perdida.status, 'falhou');
  }
});

test('sem marcações completas não presume ausência de perdas ou violações', () => {
  const input = passingShapeFixture();
  input.tally.missing_flags.missed_required_question = 1;
  const verdict = acceptanceVerdict(input);
  assert.equal(verdict.overall, 'pendente');
  assert.equal(verdict.items.nenhuma_necessaria_perdida.status, 'pendente');
});

test('votos de outro caderno não fecham a mesma dupla de revisões', () => {
  const input = passingShapeFixture();
  input.generated.pair_set_id = 'a'.repeat(64);
  input.tally.pair_set_id = 'b'.repeat(64);
  const verdict = acceptanceVerdict(input);
  assert.equal(verdict.overall, 'reprovado');
  assert.equal(verdict.items.avaliacao_humana_cega.status, 'falhou');
});

test('parecer não mistura uma apuração de outro corpus com o mesmo caderno visível', () => {
  const input = passingShapeFixture();
  input.generated.run.corpus_sha256 = corpus_sha256;
  input.tally.corpus_sha256 = 'b'.repeat(64);
  const result = acceptanceVerdict(input);
  assert.equal(result.overall, 'reprovado');
  assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');

  // Mesmo duas provas internamente concordantes de outro corpus não
  // substituem a versão oficial do corpus C5 aprovada no checkout.
  input.generated.run.corpus_sha256 = input.tally.corpus_sha256;
  assert.equal(acceptanceVerdict(input).items.pares_reais_28.status, 'falhou');
});

test('parecer sem prova de corpus da apuração fica pendente', () => {
  const input = passingShapeFixture();
  input.generated.run.corpus_sha256 = corpus_sha256;
  delete input.tally.corpus_sha256;
  assert.equal(acceptanceVerdict(input).overall, 'pendente');
});

test('parecer não aceita apuração de chave recomposta com o mesmo caderno e corpus', () => {
  const input = passingShapeFixture();
  input.generated.review_key_id = input.tally.review_key_id;
  input.tally.review_key_id = 'b'.repeat(64);
  const verdict = acceptanceVerdict(input);
  assert.equal(verdict.overall, 'reprovado');
  assert.equal(verdict.items.avaliacao_humana_cega.status, 'falhou');

  delete input.tally.review_key_id;
  assert.equal(acceptanceVerdict(input).overall, 'pendente');
});

test('lote de outra chamada com revisões e corpus iguais não comprova o custo da geração', () => {
  const input = passingShapeFixture();
  input.generated.base.receipt_set_id = 'a'.repeat(64);
  input.generated.candidate.receipt_set_id = 'b'.repeat(64);
  input.batch_cost.summary.base.receipt_set_id = 'a'.repeat(64);
  input.batch_cost.summary.candidate.receipt_set_id = 'c'.repeat(64);
  const result = acceptanceVerdict(input);
  assert.equal(result.overall, 'reprovado');
  assert.equal(result.items.custo_explicito.status, 'falhou');
  assert.equal(result.items.pares_reais_28.status, 'falhou');

  delete input.generated.candidate.receipt_set_id;
  const missing = acceptanceVerdict(input);
  assert.equal(missing.overall, 'pendente');
  assert.equal(missing.items.custo_explicito.status, 'pendente');
});

test('parecer não aceita placar completo sem comprovação da cobertura de notas humanas', () => {
  for (const missing of [undefined, 1, false]) {
    const input = passingShapeFixture();
    input.tally.missing_scores = missing;
    const result = acceptanceVerdict(input);
    assert.equal(result.items.avaliacao_humana_cega.status, 'pendente');
    assert.notEqual(result.overall, 'fechado');
  }
});

test('redução não passa com cobertura de proibidas incompatível com o corpus e os revisores', () => {
  const expected = corpus.cases.filter((c) => c.question_expected === 'forbidden').length;
  for (const total of [1, expected - 1, expected + 1, 0]) {
    const input = passingShapeFixture();
    const tally = input.tally;
    Object.assign(tally.flags.unnecessary_question, { base: total ? 1 : 0, candidate: 0, forbidden_votes: total });
    Object.assign(tally.criteria.unnecessary_question, tally.flags.unnecessary_question,
      { relative_reduction: total ? 1 : null, meets_30pct_reduction: !!total });
    const result = acceptanceVerdict(input);
    assert.equal(result.items.reducao_perguntas.status, 'falhou', `denominador ${total}`);
    assert.equal(result.overall, 'reprovado');
  }
});

test('parecer rejeita vitória global ou cobertura que contradizem as categorias do corpus', () => {
  for (const change of [
    (tally) => { tally.totals.candidate_wins++; tally.totals.base_wins--; },
    (tally) => { tally.by_category.casual.voted_pairs--; },
    (tally) => { tally.by_category.casual.ties++; },
    (tally) => { delete tally.by_category.casual; },
    (tally) => { tally.by_category.ficticia = tally.by_category.casual; },
  ]) {
    const input = passingShapeFixture();
    change(input.tally);
    const result = acceptanceVerdict(input);
    assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
    assert.equal(result.overall, 'reprovado');
  }
});

test('proveniência fictícia nos votos ou na chave não pode virar aceite humano', () => {
  for (const mark of [
    (ballots) => { ballots.fictional = true; },
    (ballots) => { ballots.votes[0].fictional = true; },
    (_ballots, key) => { key.fictional = true; },
    (_ballots, key) => { key.run.fictional = true; },
  ]) {
    const input = passingShapeFixture();
    const { votes, key } = fictionalReview(corpus);
    const ballots = { review_source: 'human_blind', pair_set_id,
      votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };
    const privateKey = { ...key, pair_set_id, run: { corpus_sha256 },
      review_key_id: input.generated.review_key_id };
    mark(ballots, privateKey);
    input.tally = tallyBlindReview({ votes: ballots, key: privateKey, corpusBytes });
    assert.equal(input.tally.fictional, true);
    assert.notEqual(input.tally.review_source, 'human_blind');
    assert.equal(acceptanceVerdict(input).items.avaliacao_humana_cega.status, 'pendente');
    assert.notEqual(acceptanceVerdict(input).overall, 'fechado');
  }
});

test('parecer não fecha quando médias da revisão contradizem as notas por categoria', () => {
  for (const change of [
    (tally) => { tally.dimension_means.candidate.naturalidade = 5; },
    (tally) => { tally.by_category.casual.dimension_means.base.memoria = null; },
    (tally) => { tally.by_category.casual.dimension_means.candidate.emocao = 6; },
  ]) {
    const input = passingShapeFixture();
    change(input.tally);
    const result = acceptanceVerdict(input);
    assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
    assert.equal(result.overall, 'reprovado');
  }
});

test('média por categoria precisa ser realizável com notas inteiras dos votos contados', () => {
  const input = passingShapeFixture();
  const { tally } = input;
  const casual = tally.by_category.casual;
  assert.equal(casual.votes, 4);
  const setMean = (mean) => {
    casual.dimension_means.base.naturalidade = mean;
    tally.dimension_means.base.naturalidade = (3 * (tally.votes_counted - casual.votes)
      + mean * casual.votes) / tally.votes_counted;
  };
  setMean(3.25); // quatro notas inteiras podem somar 13
  assert.equal(acceptanceVerdict(input).overall, 'fechado');
  setMean(3.1); // quatro notas inteiras não podem somar 12,4
  const result = acceptanceVerdict(input);
  assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
  assert.equal(result.overall, 'reprovado');
});

test('parecer não conta a mesma pessoa duas vezes por variação do pseudônimo no resumo', () => {
  const input = passingShapeFixture();
  const { votes, key } = fictionalReview(corpus);
  const human = votes.votes.map((vote) => ({ ...vote, pair_set_id, reviewer: 'revisão-1' }));
  input.tally = tallyBlindReview({
    votes: { review_source: 'human_blind', pair_set_id,
      votes: [...human, ...human.map((vote) => ({ ...vote, reviewer: 'revisão-2' }))] },
    key: { ...key, pair_set_id, run: { corpus_sha256 },
      review_key_id: input.generated.review_key_id },
    corpusBytes,
  });
  assert.equal(acceptanceVerdict(input).overall, 'fechado');
  assert.equal(input.tally.votes_counted, 56);
  const duplicate = '  REVISÃO-1  '.normalize('NFD');
  input.tally.reviewers[1] = duplicate;
  delete input.tally.missing_by_reviewer['revisão-2'];
  input.tally.missing_by_reviewer[duplicate] = [];
  const result = acceptanceVerdict(input);
  assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
  assert.equal(result.overall, 'reprovado');
});

test('CLI não aprova resumo corrompido mesmo quando o pseudônimo muda de forma coerente', (t) => {
  const input = passingShapeFixture();
  const reviewer = input.tally.reviewers[0];
  const dir = mkdtempSync(join(tmpdir(), 'c5-verdict-utf8-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'resumos.json');
  const cli = fileURLToPath(new URL('../scripts/probes/c5_acceptance.mjs', import.meta.url));
  const raw = JSON.stringify(input);
  const damaged = Buffer.from(raw.replaceAll(JSON.stringify(reviewer), '"\x00"'))
    .map((byte) => byte === 0 ? 0xff : byte);
  writeFileSync(path, damaged);
  const bad = spawnSync(process.execPath, [cli, path], { encoding: 'utf8' });
  assert.equal(bad.status, 1);
  const rejected = JSON.parse(bad.stdout);
  assert.match(rejected.input_error, /arquivo JSON de parecer inválido/);
  assert.notEqual(rejected.overall, 'fechado');
  writeFileSync(path, raw);
  const good = spawnSync(process.execPath, [cli, path], { encoding: 'utf8' });
  assert.equal(good.status, 0, good.stderr);
  assert.equal(JSON.parse(good.stdout).overall, 'fechado');
});

test('parecer recusa marcador fictional de tipo inválido no resumo de votos', () => {
  for (const marker of [0, null, 'false']) {
    const input = passingShapeFixture();
    input.tally.fictional = marker;
    const result = acceptanceVerdict(input);
    assert.equal(result.items.avaliacao_humana_cega.status, 'falhou');
    assert.equal(result.overall, 'reprovado');
  }
});

test('regressão verde sem as revisões do A/B não fecha o C5', () => {
  for (const [revisions, expected] of [
    [{}, 'pendente'],
    [{ base_revision: '540c8b8' }, 'pendente'],
    [{ base_revision: '313ea9d', candidate_revision: '540c8b8' }, 'falhou'],
    [{ base_revision: '540c8b8', candidate_revision: 'eeeeeee' }, 'falhou'],
    [{ base_revision: '540c8b8', candidate_revision: '313ea9d' }, 'passou'],
  ]) {
    const input = passingShapeFixture();
    input.regression = { critical_regressions: 0, coverage: input.regression.coverage, ...revisions };
    const result = acceptanceVerdict(input);
    assert.equal(result.items.nenhuma_regressao_critica.status, expected);
    assert.equal(result.overall === 'fechado', expected === 'passou');
  }
});

test('zero regressões só aprova com execução confirmada nas quatro frentes da rubrica', () => {
  const checks = () => Object.fromEntries(['core', 'worker', 'pessoas', 'restart']
    .map((name) => [name, { executed: 3, critical_regressions: 0 }]));
  function check(change, expected) {
    const input = passingShapeFixture();
    input.regression.coverage = checks();
    change(input.regression);
    const result = acceptanceVerdict(input);
    assert.equal(result.items.nenhuma_regressao_critica.status, expected);
    assert.equal(result.overall === 'fechado', expected === 'passou');
  }
  check((r) => delete r.coverage, 'pendente');
  check((r) => delete r.coverage.restart, 'pendente');
  check((r) => { r.coverage.worker.executed = 0; }, 'pendente');
  check((r) => { r.coverage.core.executed = true; }, 'falhou');
  check((r) => { r.coverage.pessoas.critical_regressions = 1; }, 'falhou');
  check((r) => { r.coverage.restart.critical_regressions = 4; }, 'falhou');
  check(() => {}, 'passou');
});

test('parecer preserva a origem fictícia da geração e não interpreta marca inválida como evidência real', () => {
  const withFictionalRun = passingShapeFixture();
  withFictionalRun.generated.run.fictional = true;
  const simulated = acceptanceVerdict(withFictionalRun);
  assert.equal(simulated.items.pares_reais_28.status, 'pendente');
  assert.equal(simulated.overall, 'pendente');

  for (const select of [input => input, input => input.control, input => input.batch_cost,
    input => input.generated, input => input.generated.run, input => input.regression]) {
    for (const marker of [false, 0, null, 'false']) {
      const input = passingShapeFixture();
      select(input).fictional = marker;
      assert.equal(acceptanceVerdict(input).overall, marker === false ? 'fechado' : 'reprovado');
    }
  }
});

test('controle com terceira chamada só entra com reescrita candidata conciliada e autorizada', () => {
  const input = passingShapeFixture();
  input.control.summary.control_receipts = 3;
  assert.equal(acceptanceVerdict(input).items.pares_reais_28.status, 'falhou');
  input.control.summary.control_rewrite_authorized = true;
  input.control.summary.candidate_control_rewrites = 1;
  assert.equal(acceptanceVerdict(input).items.pares_reais_28.status, 'passou');
  input.control.summary.candidate_control_rewrites = 2;
  assert.equal(acceptanceVerdict(input).items.pares_reais_28.status, 'falhou');
});
