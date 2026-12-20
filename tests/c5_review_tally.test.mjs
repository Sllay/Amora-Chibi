import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { tallyBlindReview, fictionalReview } from '../scripts/probes/c5_review_tally.mjs';
import { reviewKeyId } from '../scripts/probes/c5_review_identity.mjs';

const corpusBytes = readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url));
const corpus = JSON.parse(corpusBytes.toString('utf8'));
const corpus_sha256 = createHash('sha256').update(corpusBytes).digest('hex');
const edge = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/edge_cases.json', import.meta.url), 'utf8'));

test('apuracao ficticia: 28 pares completos, empate fora da taxa, cobertura por categoria', () => {
  const { votes, key } = fictionalReview(corpus);
  const r = tallyBlindReview({ votes, key, corpus });
  assert.equal(r.corpus_cases, 28);
  assert.equal(r.pairs_voted, 28);
  assert.equal(r.complete, true);
  assert.deepEqual(r.missing_pairs, []);
  const { candidate_wins, base_wins, ties, win_rate_candidate } = r.totals;
  assert.equal(candidate_wins + base_wins + ties, 28);
  assert.ok(ties > 0, 'fixture ficticia tem empates');
  assert.equal(win_rate_candidate, candidate_wins / (candidate_wins + base_wins));
  for (const [cat, c] of Object.entries(r.by_category)) {
    assert.equal(c.expected, 4, cat);
    assert.equal(c.voted_pairs, 4, cat);
    assert.equal(c.conclusive, true, cat);
  }
  // Notas ficticias: candidato 4, base 3 em todas as dimensoes.
  assert.equal(r.dimension_means.candidate.naturalidade, 4);
  assert.equal(r.dimension_means.base.naturalidade, 3);
  // Criterios a partir das flags ficticias.
  assert.equal(r.criteria.unnecessary_question.candidate, 0);
  assert.ok(r.criteria.unnecessary_question.base > 0);
  assert.equal(r.criteria.unnecessary_question.meets_30pct_reduction, true);
  assert.equal(r.criteria.no_missed_required, true);
});

test('chave invertida inverte o vencedor: revisor vota A/B sem saber o braco', () => {
  const { votes, key } = fictionalReview(corpus);
  const flipped = { pairs: key.pairs.map((p) => ({ case_id: p.case_id, A: p.B, B: p.A })) };
  const normal = tallyBlindReview({ votes, key, corpus });
  const inverted = tallyBlindReview({ votes, key: flipped, corpus });
  assert.equal(inverted.totals.candidate_wins, normal.totals.base_wins);
  assert.equal(inverted.totals.base_wins, normal.totals.candidate_wins);
  assert.equal(inverted.totals.ties, normal.totals.ties);
});

test('pares faltantes sao listados e categoria abaixo de 3 nao conclui', () => {
  const { votes, key } = fictionalReview(corpus);
  const partial = { votes: votes.votes.filter((v) => !v.case_id.startsWith('casual-0') || v.case_id === 'casual-01') };
  const r = tallyBlindReview({ votes: partial, key, corpus });
  assert.equal(r.complete, false);
  assert.deepEqual(r.missing_pairs.sort(), ['casual-02', 'casual-03', 'casual-04']);
  assert.deepEqual(r.missing_by_reviewer.ficticio.sort(), ['casual-02', 'casual-03', 'casual-04']);
  assert.equal(r.by_category.casual.voted_pairs, 1);
  assert.equal(r.by_category.casual.conclusive, false);
});

test('casos-limite nao somam aos 28: voto ou chave com id edge e erro', () => {
  const { votes, key } = fictionalReview(corpus);
  const edgeId = edge.cases[0].id;
  assert.throws(
    () => tallyBlindReview({ votes: { votes: [...votes.votes, { case_id: edgeId, preference: 'A' }] }, key, corpus }),
    /fora do corpus de 28/,
  );
  assert.throws(
    () => tallyBlindReview({ votes, key: { pairs: [...key.pairs, { case_id: edgeId, A: 'base', B: 'candidate' }] }, corpus }),
    /fora do corpus de 28/,
  );
});

test('validacao: id desconhecido, duplicado do mesmo revisor, preferencia e nota invalidas', () => {
  const { votes, key } = fictionalReview(corpus);
  const first = votes.votes[0];
  assert.throws(
    () => tallyBlindReview({ votes: { votes: [{ case_id: 'nao-existe-01', preference: 'A' }] }, key, corpus }),
    /fora do corpus de 28/,
  );
  assert.throws(
    () => tallyBlindReview({ votes: { votes: [...votes.votes, first] }, key, corpus }),
    /voto duplicado/,
  );
  assert.throws(
    () => tallyBlindReview({ votes: { votes: [{ ...first, preference: 'C' }] }, key, corpus }),
    /preference inválida/,
  );
  assert.throws(
    () => tallyBlindReview({
      votes: { votes: [{ ...first, scores: { A: { naturalidade: 6 }, B: {} } }] }, key, corpus,
    }),
    /nota inválida/,
  );
  assert.throws(
    () => tallyBlindReview({ votes, key: { pairs: key.pairs.slice(1) }, corpus }),
    /chave sem par/,
  );
  assert.throws(
    () => tallyBlindReview({
      votes, key: { pairs: key.pairs.map((p, i) => (i === 0 ? { ...p, B: p.A } : p)) }, corpus,
    }),
    /um lado base e outro candidate/,
  );
});

test('divergencia entre revisores: os dois formularios contam', () => {
  const { votes, key } = fictionalReview(corpus);
  const second = votes.votes.map((v) => ({
    ...v,
    reviewer: 'ficticio-2',
    preference: v.preference === 'tie' ? 'tie' : (v.preference === 'A' ? 'B' : 'A'),
  }));
  const r = tallyBlindReview({ votes: { votes: [...votes.votes, ...second] }, key, corpus });
  assert.deepEqual(r.reviewers, ['ficticio', 'ficticio-2']);
  assert.equal(r.votes_counted, 56);
  assert.equal(r.complete, true);
  assert.equal(r.totals.candidate_wins, r.totals.base_wins);
  assert.equal(r.totals.win_rate_candidate, 0.5);
});

test('aceita a chave privada no formato labels do comparador; flags omitidas não aprovam', () => {
  const { votes, key } = fictionalReview(corpus);
  const labels = Object.fromEntries(key.pairs.map(({ case_id, A, B }) => [case_id, { A, B }]));
  assert.deepEqual(tallyBlindReview({ votes, key: { labels }, corpus }), tallyBlindReview({ votes, key, corpus }));
  const partial = { votes: votes.votes.map(({ case_id, preference, reviewer }) => ({ case_id, preference, reviewer })) };
  const result = tallyBlindReview({ votes: partial, key: { labels }, corpus });
  assert.equal(result.complete, true);
  assert.equal(result.criteria.no_missed_required, false);
  assert.equal(result.criteria.no_must_not_violation, false);
  assert.equal(result.criteria.unnecessary_question.meets_30pct_reduction, false);
});

test('30 para 21 perguntas em 44 marcações passa exatamente no limiar de 30%', () => {
  const { votes, key } = fictionalReview(corpus);
  const caseById = new Map(corpus.cases.map((row) => [row.id, row]));
  const labels = new Map(key.pairs.map((row) => [row.case_id, row]));
  let forbidden = 0;
  const ballots = ['rev1', 'rev2'].flatMap((reviewer) => votes.votes.map((vote) => {
    const keys = labels.get(vote.case_id);
    const inScope = caseById.get(vote.case_id).question_expected === 'forbidden';
    const i = inScope ? forbidden++ : Infinity;
    return { ...vote, reviewer, unnecessary_question: {
      A: i < (keys.A === 'base' ? 30 : 21),
      B: i < (keys.B === 'base' ? 30 : 21),
    } };
  }));
  const tally = tallyBlindReview({ votes: { votes: ballots }, key, corpus });
  assert.equal(tally.criteria.unnecessary_question.forbidden_votes, 44);
  assert.equal(tally.criteria.unnecessary_question.relative_reduction, 0.3);
  assert.equal(tally.criteria.unnecessary_question.meets_30pct_reduction, true);
});

test('apuração humana exige o mesmo caderno que a chave privada', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const human = { review_source: 'human_blind', pair_set_id,
    votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };
  assert.throws(() => tallyBlindReview({ votes: human, key, corpus }), /identificador do caderno/);
  assert.throws(() => tallyBlindReview({ votes: human, key: { ...key, pair_set_id: 'b'.repeat(64) }, corpus }),
    /identificador do caderno/);
  assert.equal(tallyBlindReview({ votes: human, key: { ...key, pair_set_id, run: { corpus_sha256 }, review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) }, corpusBytes }).pair_set_id, pair_set_id);
});

test('unir formulários não permite substituir a origem individual dos votos', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const taggedKey = { ...key, pair_set_id, run: { corpus_sha256 },
    review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) };
  const first = votes.votes.map((vote) => ({ ...vote, reviewer: 'primeiro', pair_set_id }));
  const second = votes.votes.map((vote) => ({ ...vote, reviewer: 'segundo', pair_set_id }));
  const tally = (rows) => tallyBlindReview({
    votes: { review_source: 'human_blind', pair_set_id, votes: rows }, key: taggedKey, corpusBytes,
  });
  assert.equal(tally([...first, ...second]).votes_counted, 56);

  const mixed = [{ ...second[0], pair_set_id: 'b'.repeat(64) }, ...second.slice(1)];
  assert.throws(() => tally([...first, ...mixed]), /caderno do voto/);
  const { pair_set_id: omitted, ...untagged } = second[0];
  assert.equal(omitted, pair_set_id);
  assert.throws(() => tally([...first, untagged, ...second.slice(1)]), /caderno do voto/);
});


test('CLI de apuração não deixa um identificador duplicado esconder o original', (t) => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const rows = votes.votes.map((vote) => ({ ...vote, pair_set_id }));
  const raw = JSON.stringify({ review_source: 'human_blind', pair_set_id, votes: rows });
  const mixed = raw.replace(`"pair_set_id":"${pair_set_id}"`,
    `"pair_set_id":"fixture-private-marker","pair_set_id":"${pair_set_id}"`);
  const dir = mkdtempSync(join(tmpdir(), 'c5-review-vote-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const votesPath = join(dir, 'votes.json');
  const keyPath = join(dir, 'key.json');
  writeFileSync(votesPath, mixed);
  writeFileSync(keyPath, JSON.stringify({ ...key, pair_set_id }));
  const result = spawnSync(process.execPath, ['scripts/probes/c5_review_tally.mjs', votesPath, keyPath],
    { encoding: 'utf8' });
  assert.equal(result.status, 1);
  assert.equal(result.stdout, '');
  assert.match(result.stderr, /campos duplicados/);
  assert.ok(!result.stderr.includes('fixture-private-marker'));
});

test('apuração não reclassifica perguntas com um corpus diferente do usado na geração', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const original = Buffer.from(corpusBytes);
  const corpus_sha256 = createHash('sha256').update(original).digest('hex');
  const taggedKey = { ...key, pair_set_id, run: { corpus_sha256 },
    review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) };
  const human = { review_source: 'human_blind', pair_set_id,
    votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };
  const swapped = structuredClone(corpus);
  const first = swapped.cases.find((entry) => entry.question_expected === 'required');
  const second = swapped.cases.find((entry) => entry.question_expected === 'forbidden');
  [first.question_expected, second.question_expected] = [second.question_expected, first.question_expected];

  assert.throws(() => tallyBlindReview({ votes: human, key: taggedKey,
    corpusBytes: Buffer.from(JSON.stringify(swapped), 'utf8') }), /corpus/);
  assert.equal(tallyBlindReview({ votes: human, key: taggedKey, corpusBytes: original }).corpus_sha256,
    corpus_sha256);
  assert.throws(() => tallyBlindReview({ votes: human, key: taggedKey, corpus }), /corpus/);
  assert.throws(() => tallyBlindReview({ votes: human, key: taggedKey, corpus: swapped,
    corpusBytes: original }), /corpus/);
});

test('chave A/B alterada depois da geração não pode trocar a leitura de um voto', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const human = { review_source: 'human_blind', pair_set_id,
    votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };
  const k = { ...key, pair_set_id, review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs), run: { corpus_sha256 } };
  const labels = structuredClone(k.pairs);
  [labels[0].A, labels[0].B] = [labels[0].B, labels[0].A];
  assert.throws(() => tallyBlindReview({ votes: human, key: { ...k, pairs: labels }, corpusBytes }),
    /chave A\/B/);
});

test('cobertura humana de 28 preferências sem todas as notas não completa a apuração', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const rows = votes.votes.map((vote) => ({ ...vote, pair_set_id }));
  delete rows[0].scores.A.naturalidade;
  delete rows[1].scores.B;
  const r = tallyBlindReview({
    votes: { review_source: 'human_blind', pair_set_id, votes: rows },
    key: { ...key, pair_set_id, run: { corpus_sha256 },
      review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) },
    corpusBytes,
  });
  assert.equal(r.pairs_voted, 28);
  assert.equal(r.votes_counted, 28);
  assert.equal(r.complete, false);
  assert.equal(r.missing_scores, 6);
});

test('cópias do mesmo voto humano não ganham peso por grafia do pseudônimo', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const rows = votes.votes.map((vote) => ({ ...vote, reviewer: 'Revisão-1', pair_set_id }));
  const tally = (ballots) => tallyBlindReview({
    votes: { review_source: 'human_blind', pair_set_id, votes: ballots },
    key: { ...key, pair_set_id, run: { corpus_sha256 },
      review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) },
    corpusBytes,
  });
  const retry = rows.map((v) => ({ ...v, reviewer: '  REVISÃO-1  '.normalize('NFD') }));
  assert.throws(() => tally([...rows, ...retry]), /voto duplicado/);
  for (const reviewer of ['', '  ', null, 7, 'revisão\u0000um']) {
    const invalid = rows.map((v) => ({ ...v, reviewer }));
    assert.throws(() => tally(invalid), /pseudônimo de revisor inválido/);
  }
  const independent = rows.map((v) => ({ ...v, reviewer: 'revisão-2' }));
  assert.equal(tally([...rows, ...independent]).votes_counted, 56);
  assert.deepEqual(tally(rows.map((v, i) => i % 2 ? retry[i] : v)).reviewers, ['revisão-1']);
});

test('apuração separa médias por categoria e braço, sem converter nota ausente em zero', () => {
  const { votes, key } = fictionalReview(corpus);
  const labels = new Map(key.pairs.map((pair) => [pair.case_id, pair]));
  const selected = votes.votes.filter((v) => ['casual-01', 'casual-02'].includes(v.case_id));
  for (const [i, vote] of selected.entries()) {
    const pair = labels.get(vote.case_id);
    const candidate = pair.A === 'candidate' ? 'A' : 'B';
    const base = candidate === 'A' ? 'B' : 'A';
    vote.scores[candidate].naturalidade = i === 0 ? 5 : 3;
    vote.scores[base].naturalidade = 2;
    if (i === 1) delete vote.scores[base].naturalidade;
  }
  const r = tallyBlindReview({ votes: { votes: selected }, key, corpus });
  assert.equal(r.by_category.casual.dimension_means.candidate.naturalidade, 4);
  assert.equal(r.by_category.casual.dimension_means.base.naturalidade, 2);
  assert.equal(r.by_category.casual.conclusive, false);
  const unreviewed = Object.values(r.by_category).find((c) => c.voted_pairs === 0);
  assert.equal(unreviewed.dimension_means.candidate.naturalidade, null);
  assert.equal(unreviewed.dimension_means.base.naturalidade, null);
});

test('CLI não reescreve votos nem chave com UTF-8 danificado', (t) => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const ballot = { review_source: 'human_blind', pair_set_id,
    votes: votes.votes.map((vote) => ({ ...vote, reviewer: 'revisor-fixture', pair_set_id })) };
  const privateKey = { ...key, pair_set_id, run: { corpus_sha256 },
    review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs), note: 'fixture-da-chave' };
  const dir = mkdtempSync(join(tmpdir(), 'c5-review-utf8-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const votePath = join(dir, 'votos.json');
  const keyPath = join(dir, 'chave.json');
  const cli = new URL('../scripts/probes/c5_review_tally.mjs', import.meta.url);
  const voteRaw = JSON.stringify(ballot);
  const keyRaw = JSON.stringify(privateKey);
  const damage = (text, marker) => Buffer.from(text.replace(marker, '\x00'))
    .map((byte) => byte === 0 ? 0xff : byte);
  for (const [rawVotes, rawKey] of [
    [damage(voteRaw, 'revisor-fixture'), keyRaw],
    [voteRaw, damage(keyRaw, 'fixture-da-chave')],
  ]) {
    writeFileSync(votePath, rawVotes);
    writeFileSync(keyPath, rawKey);
    const result = spawnSync(process.execPath, [fileURLToPath(cli), votePath, keyPath],
      { encoding: 'utf8' });
    assert.equal(result.status, 1);
    assert.equal(result.stdout, '');
    assert.match(result.stderr, /arquivo JSON de apuração inválido/);
  }
  writeFileSync(votePath, voteRaw);
  writeFileSync(keyPath, keyRaw);
  const result = spawnSync(process.execPath, [fileURLToPath(cli), votePath, keyPath],
    { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(JSON.parse(result.stdout).complete, true);
});

test('respostas literalmente iguais não podem gerar vitória nem diferença artificial de flags', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const identical_pairs = ['casual-01'];
  const taggedKey = { ...key, pair_set_id, identical_pairs, run: { corpus_sha256 },
    review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs, identical_pairs) };
  const rows = votes.votes.map((vote) => ({ ...vote, pair_set_id }));
  const tally = (ballots, privateKey = taggedKey) => tallyBlindReview({
    votes: { review_source: 'human_blind', pair_set_id, votes: ballots }, key: privateKey, corpusBytes,
  });
  assert.throws(() => tally(rows), /par idêntico.*empate/);
  rows[0].preference = 'tie';
  assert.throws(() => tally(rows), /par idêntico.*marcações/);
  rows[0].unnecessary_question = { A: true, B: true };
  // The fictional fixture starts with different scores for A/B.
  assert.throws(() => tally(rows), /par idêntico.*notas/);
  rows[0].scores.B = { ...rows[0].scores.A };
  assert.equal(tally(rows).complete, true);
  assert.throws(() => tally(rows, { ...taggedKey, identical_pairs: [] }), /chave A\/B/);
});

test('apuração não interpreta marca fictícia malformada como evidência humana', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  for (const mutate of [
    (ballots) => { ballots.fictional = 'true'; },
    (ballots) => { ballots.votes[0].fictional = 'false'; },
    (_ballots, privateKey) => { privateKey.fictional = 1; },
    (_ballots, privateKey) => { privateKey.run.fictional = null; },
  ]) {
    const ballots = { review_source: 'human_blind', pair_set_id,
      votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };
    const privateKey = { ...key, pair_set_id, run: { corpus_sha256 },
      review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) };
    mutate(ballots, privateKey);
    assert.throws(() => tallyBlindReview({ votes: ballots, key: privateKey, corpusBytes }),
      /marca fictional precisa ser booleana/);
  }
  const ballots = { review_source: 'human_blind', pair_set_id, fictional: false,
    votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };
  const privateKey = { ...key, pair_set_id, run: { corpus_sha256 },
    review_key_id: reviewKeyId(pair_set_id, corpus_sha256, key.pairs) };
  assert.equal(tallyBlindReview({ votes: ballots, key: privateKey, corpusBytes }).review_source, 'human_blind');
});

test('apuração humana recusa corpus reclassificado mesmo com chave correspondente', () => {
  const { votes, key } = fictionalReview(corpus);
  const pair_set_id = 'a'.repeat(64);
  const swapped = structuredClone(corpus);
  const necessary = swapped.cases.find((entry) => entry.question_expected === 'required');
  const forbidden = swapped.cases.find((entry) => entry.question_expected === 'forbidden');
  [necessary.question_expected, forbidden.question_expected] =
    [forbidden.question_expected, necessary.question_expected];
  const alteredBytes = Buffer.from(JSON.stringify(swapped), 'utf8');
  const alteredId = createHash('sha256').update(alteredBytes).digest('hex');
  const taggedKey = { ...key, pair_set_id, run: { corpus_sha256: alteredId },
    review_key_id: reviewKeyId(pair_set_id, alteredId, key.pairs) };
  const human = { review_source: 'human_blind', pair_set_id,
    votes: votes.votes.map((vote) => ({ ...vote, pair_set_id })) };

  assert.throws(() => tallyBlindReview({ votes: human, key: taggedKey, corpusBytes: alteredBytes }),
    /corpus oficial/);
});
