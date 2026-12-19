import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { tallyBlindReview, fictionalReview } from '../scripts/probes/c5_review_tally.mjs';

const corpus = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url), 'utf8'));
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
