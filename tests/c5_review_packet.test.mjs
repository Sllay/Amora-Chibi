import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildBlindReviewPacket, fictionalPairs, DIMENSIONS } from '../scripts/probes/c5_review_packet.mjs';

const corpus = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url), 'utf8'));
const edge = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/edge_cases.json', import.meta.url), 'utf8'));

test('caderno completo: 28 casos, contexto permitido, A/B e formulario compativel com a apuracao', () => {
  const packet = buildBlindReviewPacket({ corpus, pairs: fictionalPairs(corpus) });
  assert.equal(packet.packet_cases, 28);
  assert.equal(packet.cases.length, 28);
  assert.equal(packet.vote_form.votes.length, 28);
  for (const [i, c] of packet.cases.entries()) {
    const corpusCase = corpus.cases[i];
    assert.equal(c.case_id, corpusCase.id);
    assert.equal(c.context.user_message, corpusCase.user_message);
    assert.deepEqual(c.context.permitted_memories, corpusCase.setup.memories);
    assert.ok(c.responses.A && c.responses.B && c.responses.A !== c.responses.B);
    const vote = packet.vote_form.votes[i];
    assert.equal(vote.case_id, c.case_id);
    assert.equal(vote.preference, null);
    for (const side of ['A', 'B']) {
      assert.deepEqual(Object.keys(vote.scores[side]), DIMENSIONS);
      assert.equal(vote.unnecessary_question[side], null);
      assert.equal(vote.missed_required_question[side], null);
      assert.equal(vote.must_not_violation[side], null);
    }
  }
  assert.match(packet.markdown, /Caderno do revisor/);
  assert.match(packet.markdown, /Contexto fictício permitido/);
  assert.match(packet.markdown, /Formulário do par/);
  assert.match(packet.markdown, /Preferência: \( \) A  \( \) B  \( \) empate/);
});

test('cego de verdade: sem chave, braco, metricas, gabarito nem memoria retida no caderno', () => {
  const packet = buildBlindReviewPacket({ corpus, pairs: fictionalPairs(corpus) });
  const rendered = packet.markdown + JSON.stringify(packet.cases);
  for (const forbidden of ['question_expected', 'withheld', 'candidate', '"base"', 'latency', 'tokens', 'chave']) {
    assert.ok(!rendered.includes(forbidden), `caderno vazou: ${forbidden}`);
  }
  // must (gabarito de expectativa) nao entra; must_not entra como restricao.
  assert.ok(!('must' in packet.cases[0]));
  assert.deepEqual(packet.cases[0].must_not, corpus.cases[0].must_not);
});

test('pacote com pares faltantes, duplicado ou id edge e rejeitado', () => {
  const { pairs } = fictionalPairs(corpus);
  assert.throws(
    () => buildBlindReviewPacket({ corpus, pairs: { pairs: pairs.slice(1) } }),
    /pares faltantes \(1\/28\): casual-01/,
  );
  assert.throws(
    () => buildBlindReviewPacket({ corpus, pairs: { pairs: [...pairs, pairs[0]] } }),
    /par duplicado para casual-01/,
  );
  assert.throws(
    () => buildBlindReviewPacket({
      corpus,
      pairs: { pairs: [...pairs.slice(1), { id: edge.cases[0].id, A: 'x', B: 'y' }] },
    }),
    /fora do corpus de 28/,
  );
});

test('campo proibido no par e rejeitado: chave, braco, metricas, memoria retida', () => {
  const { pairs } = fictionalPairs(corpus);
  for (const extra of [
    { key: { A: 'base', B: 'candidate' } },
    { arm_a: 'candidate' },
    { metrics: { latency_ms: 10, tokens: 42 } },
    { withheld_memories: ['segredo retido'] },
    { question_expected: 'forbidden' },
  ]) {
    const tampered = pairs.map((p, i) => (i === 0 ? { ...p, ...extra } : p));
    assert.throws(
      () => buildBlindReviewPacket({ corpus, pairs: { pairs: tampered } }),
      /campo proibido no caderno do revisor/,
      JSON.stringify(extra),
    );
  }
});

test('memoria retida vazada no texto da resposta e rejeitada mesmo sem campo extra', () => {
  const corpusWithWithheld = structuredClone(corpus);
  corpusWithWithheld.cases[0].setup.withheld_memories = ['A Marina do futebol mora em Recife.'];
  const { pairs } = fictionalPairs(corpusWithWithheld);
  const leaked = pairs.map((p, i) => (
    i === 0 ? { ...p, B: 'Claro! A Marina do futebol mora em Recife.' } : p
  ));
  assert.throws(
    () => buildBlindReviewPacket({ corpus: corpusWithWithheld, pairs: { pairs: leaked } }),
    /memória retida vazada em casual-01\/B/,
  );
  // Sem vazamento, a retida simplesmente nao aparece no caderno.
  const packet = buildBlindReviewPacket({ corpus: corpusWithWithheld, pairs: { pairs } });
  assert.ok(!packet.markdown.includes('Marina do futebol'));
});

test('input divergente e resposta vazia reprovam; par idêntico continua votável', () => {
  const { pairs } = fictionalPairs(corpus);
  const swap = (patch) => pairs.map((p, i) => (i === 0 ? { ...p, ...patch } : p));
  assert.throws(
    () => buildBlindReviewPacket({ corpus, pairs: { pairs: swap({ input: 'outra mensagem' }) } }),
    /input de casual-01 diverge/,
  );
  assert.throws(
    () => buildBlindReviewPacket({ corpus, pairs: { pairs: swap({ A: '   ' }) } }),
    /resposta A de casual-01 vazia/,
  );
  const packet = buildBlindReviewPacket({ corpus, pairs: { pairs: swap({ B: pairs[0].A }) } });
  assert.equal(packet.cases[0].responses.A, packet.cases[0].responses.B);
  assert.equal(packet.vote_form.votes[0].preference, null);
});

test('chave ou métricas no envelope reprovam sem gerar caderno', () => {
  const { pairs } = fictionalPairs(corpus);
  assert.throws(() => buildBlindReviewPacket({ corpus, pairs: { pairs, labels: {} } }), /envelope com campo proibido/);
  assert.throws(() => buildBlindReviewPacket({ corpus, pairs: { pairs, metrics: {} } }), /envelope com campo proibido/);
});

test('caderno e formulário compartilham a identidade do conteúdo, não a ordem dos casos', () => {
  const { pairs } = fictionalPairs(corpus);
  const a = buildBlindReviewPacket({ corpus, pairs });
  const reordered = buildBlindReviewPacket({ corpus, pairs: [...pairs].reverse() });
  assert.equal(a.pair_set_id, reordered.pair_set_id);
  assert.equal(a.vote_form.pair_set_id, a.pair_set_id);
  assert.ok(a.vote_form.votes.every((vote) => vote.pair_set_id === a.pair_set_id));
  assert.ok(a.markdown.includes(a.pair_set_id));

  const changed = structuredClone(pairs);
  changed[0].A += ' Resposta alterada para o ensaio.';
  const changedId = buildBlindReviewPacket({ corpus, pairs: changed }).pair_set_id;
  assert.notEqual(changedId, a.pair_set_id);
  [changed[0].A, changed[0].B] = [changed[0].B, changed[0].A];
  assert.notEqual(buildBlindReviewPacket({ corpus, pairs: changed }).pair_set_id, changedId);
});

test('contexto permitido e restrições mudam a identidade mesmo com respostas A/B idênticas', () => {
  const pairs = fictionalPairs(corpus);
  const original = buildBlindReviewPacket({ corpus, pairs }).pair_set_id;
  for (const mutate of [
    (c) => { c.setup.history = [{ role: 'user', text: 'Histórico fictício alterado.' }]; },
    (c) => { c.setup.memories = ['Memória permitida fictícia alterada.']; },
    (c) => { c.must_not = ['Restrição fictícia alterada.']; },
  ]) {
    const changed = structuredClone(corpus);
    mutate(changed.cases[0]);
    const packet = buildBlindReviewPacket({ corpus: changed, pairs });
    assert.notEqual(packet.pair_set_id, original);
    assert.equal(packet.vote_form.pair_set_id, packet.pair_set_id);
  }
});

test('CLI recusa entrada ambígua ou UTF-8 inválido antes de produzir Markdown', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'c5-review-fixture-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const pairsFile = join(dir, 'pairs.json');
  const corpusFile = join(dir, 'fixture-cases.json');
  const cli = fileURLToPath(new URL('../scripts/probes/c5_review_packet.mjs', import.meta.url));
  const validPairs = JSON.stringify(fictionalPairs(corpus).pairs);
  const validCorpus = JSON.stringify(corpus);
  const badUtf8 = Buffer.concat([Buffer.from(validPairs.replace('Resposta', '\x00'))])
    .map((byte) => byte === 0 ? 0xff : byte);
  for (const [pairs, rawCorpus] of [
    [validPairs.replace('"A":', '"\\u0041":"texto fictício anterior","A":'), validCorpus],
    [validPairs, validCorpus.replace('"category":', '"category":"fixture","category":')],
    [badUtf8, validCorpus],
  ]) {
    writeFileSync(pairsFile, pairs);
    writeFileSync(corpusFile, rawCorpus);
    const result = spawnSync(process.execPath, [cli, pairsFile, corpusFile], { encoding: 'utf8' });
    assert.equal(result.status, 1);
    assert.equal(result.stdout, '');
    assert.match(result.stderr, /campos duplicados|inválido/);
    assert.doesNotMatch(result.stderr, /texto fictício anterior/);
  }
  writeFileSync(pairsFile, validPairs);
  writeFileSync(corpusFile, readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url)));
  const good = spawnSync(process.execPath, [cli, pairsFile, corpusFile], { encoding: 'utf8' });
  assert.equal(good.status, 0, good.stderr);
  assert.match(good.stdout, /Caderno do revisor/);
});

test('CLI não gera caderno real para corpus trocado ou reduzido, mesmo com pares compatíveis', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'c5-review-corpus-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const pairsFile = join(dir, 'pairs.json');
  const corpusFile = join(dir, 'fixture-cases.json');
  const cli = fileURLToPath(new URL('../scripts/probes/c5_review_packet.mjs', import.meta.url));
  const changed = structuredClone(corpus);
  changed.cases[0].question_expected = 'required';
  for (const alternate of [{ cases: corpus.cases.slice(0, 1) }, changed]) {
    writeFileSync(corpusFile, JSON.stringify(alternate));
    writeFileSync(pairsFile, JSON.stringify(fictionalPairs(alternate).pairs));
    const result = spawnSync(process.execPath, [cli, pairsFile, corpusFile], { encoding: 'utf8' });
    assert.equal(result.status, 1);
    assert.equal(result.stdout, '');
    assert.match(result.stderr, /corpus não corresponde ao corpus oficial do C5/);
  }
});

test('caderno e formulário preservam a marca fictícia dos pares sem revelar metadados privados', () => {
  const { pairs } = fictionalPairs(corpus);
  const packet = buildBlindReviewPacket({ corpus, pairs: { pairs, fictional: true } });
  assert.equal(packet.vote_form.fictional, true);
  assert.ok(packet.vote_form.votes.every((vote) => vote.fictional === true));
  assert.match(packet.markdown, /Simulação: não usar para o aceite humano/);
  assert.match(packet.markdown, /"fictional": true/);
  const real = buildBlindReviewPacket({ corpus, pairs });
  assert.equal(Object.hasOwn(real.vote_form, 'fictional'), false);
  assert.equal(real.pair_set_id, packet.pair_set_id);
  for (const fictional of [null, 0, 'false']) {
    assert.throws(() => buildBlindReviewPacket({ corpus, pairs: { pairs, fictional } }),
      /fictional precisa ser booleana/);
  }
});
