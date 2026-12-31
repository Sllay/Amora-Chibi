// Amora C5 — apuração dos votos da avaliação humana cega (lote c5/uriel-apuracao).
//
// Separação do cego: o revisor preenche votos só com A/B (nunca vê qual braço
// é base × candidato). A chave A/B -> braço só entra AQUI, na apuração, depois
// dos votos fechados. Este módulo não gera respostas, não chama provedor e
// não julga naturalidade: só valida e soma o que o revisor humano votou.
//
// Corpus: só os 28 casos de tests/fixtures/c5_blind/corpus.json. Os 20
// casos-limite (edge_cases.json) têm métrica própria e NUNCA entram nestes
// denominadores — voto com id fora do corpus de 28 é erro, não soma.
//
// Regras da rúbrica (docs/engineering/AMORA_C5_RUBRICA.md):
// - empate não é vitória: fora do numerador e do denominador da taxa;
// - categoria com menos de 3 pares avaliados não entra na conclusão;
// - divergência entre revisores: os dois formulários contam, nada é descartado
//   (duplicado só é o mesmo revisor votando duas vezes no mesmo caso).
//
// Uso CLI:
//   node scripts/probes/c5_review_tally.mjs votos.json chave.json [corpus.json]
//   node scripts/probes/c5_review_tally.mjs --fictional   (smoke com votos fictícios)
//
// votos.json: { "votes": [ { "case_id": "casual-01", "reviewer": "rev1",
//   "preference": "A" | "B" | "tie",
//   "scores": { "A": {"naturalidade":1..5,"fechamento":..,"memoria":..,
//                     "emocao":..,"pergunta":..}, "B": {...} },        // opcional
//   "unnecessary_question":     { "A": true/false, "B": true/false },  // opcional
//   "missed_required_question": { "A": true/false, "B": true/false },  // opcional
//   "must_not_violation":       { "A": true/false, "B": true/false } } ] }
// chave.json: { "pairs": [ { "case_id": "casual-01",
//                            "A": "base"|"candidate", "B": "candidate"|"base" } ] }

import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { isReviewPairSetId, reviewKeyId } from './c5_review_identity.mjs';
import { parseReceiptInput, receiptInputFailure } from './c5_receipts_wire.mjs';

export const DIMENSIONS = ['naturalidade', 'fechamento', 'memoria', 'emocao', 'pergunta'];
const ARMS = ['base', 'candidate'];
const MIN_PAIRS_PER_CATEGORY = 3;

function fail(errors) {
  const err = new Error(`apuração C5 inválida:\n- ${errors.join('\n- ')}`);
  err.validationErrors = errors;
  throw err;
}

function asArray(input, field) {
  if (Array.isArray(input)) return input;
  if (input && Array.isArray(input[field])) return input[field];
  return null;
}

export function canonicalReviewerId(value) {
  if (typeof value !== 'string' || !value.isWellFormed() || /[\p{Cc}\p{Cf}]/u.test(value)) return null;
  return value.trim().toLowerCase().normalize('NFC') || null;
}

function reviewerId(value, human) {
  return human ? canonicalReviewerId(value) : value ?? 'anonimo';
}

function scoreSummary() {
  const cells = Object.fromEntries(ARMS.map((arm) =>
    [arm, Object.fromEntries(DIMENSIONS.map((dim) => [dim, { sum: 0, count: 0 }]))]));
  return {
    add(arm, dim, score) {
      cells[arm][dim].sum += score;
      cells[arm][dim].count += 1;
    },
    means() {
      return Object.fromEntries(ARMS.map((arm) =>
        [arm, Object.fromEntries(DIMENSIONS.map((dim) => {
          const { sum, count } = cells[arm][dim];
          return [dim, count ? sum / count : null];
        }))]));
    },
  };
}

export function invalidFictionalMarker(input) {
  return input != null && Object.hasOwn(input, 'fictional') && typeof input.fictional !== 'boolean';
}

export function tallyBlindReview({ votes: votesInput, key: keyInput, corpus, corpusBytes }) {
  const errors = [];
  const human = votesInput?.review_source === 'human_blind';
  let source = corpus;
  let corpusId = null;
  if (corpusBytes !== undefined) {
    if (corpus !== undefined || !Buffer.isBuffer(corpusBytes)) {
      fail(['forneça somente os bytes originais do corpus, sem objeto alternativo']);
    }
    try {
      source = parseReceiptInput(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(corpusBytes), []);
      corpusId = createHash('sha256').update(corpusBytes).digest('hex');
    } catch (err) {
      fail([receiptInputFailure(err, 'corpus')]);
    }
  }
  if (human && (corpusId === null || keyInput?.run?.corpus_sha256 !== corpusId)) {
    errors.push('corpus da apuração não é o arquivo verificado na geração');
  } else if (human && !corpusBytes.equals(readCorpusBytes())) {
    errors.push('apuração humana exige o corpus oficial do C5');
  }
  const cases = asArray(source, 'cases');
  const votes = asArray(votesInput, 'votes');
  // A declared mock stays mock even when a file also claims human review.
  const provenance = [votesInput, keyInput, keyInput?.run, ...(votes ?? [])];
  if (provenance.some(invalidFictionalMarker)) fail(['marca fictional precisa ser booleana']);
  const fictional = provenance.some((entry) => entry?.fictional === true);
  const labels = keyInput?.labels;
  const pairs = asArray(keyInput, 'pairs') ?? (
    labels && typeof labels === 'object' && !Array.isArray(labels)
      ? Object.entries(labels).map(([case_id, p]) => ({ case_id, A: p?.A, B: p?.B }))
      : null
  );
  if (!cases) errors.push('corpus sem lista de casos (cases)');
  if (!votes) errors.push('votos sem lista (votes)');
  if (!pairs) errors.push('chave sem lista de pares (pairs)');
  const reviewId = votesInput?.pair_set_id ?? null;
  const keyId = keyInput?.pair_set_id ?? null;
  if (human || reviewId !== null || keyId !== null) {
    if (!isReviewPairSetId(reviewId) || reviewId !== keyId) {
      errors.push('identificador do caderno ausente, inválido ou diferente da chave privada');
    }
  }
  if (errors.length) fail(errors);

  const caseById = new Map();
  for (const c of cases) {
    if (!c?.id || !c?.category) { errors.push(`caso do corpus sem id/categoria: ${JSON.stringify(c)}`); continue; }
    if (caseById.has(c.id)) errors.push(`id duplicado no corpus: ${c.id}`);
    caseById.set(c.id, c);
  }

  // Chave: um par por caso do corpus de 28, braços distintos base/candidate.
  const keyById = new Map();
  for (const p of pairs) {
    if (!p?.case_id) { errors.push('par da chave sem case_id'); continue; }
    if (!caseById.has(p.case_id)) {
      errors.push(`chave com id fora do corpus de 28: ${p.case_id} (casos-limite não entram nesta apuração)`);
      continue;
    }
    if (keyById.has(p.case_id)) errors.push(`chave duplicada para ${p.case_id}`);
    if (!ARMS.includes(p.A) || !ARMS.includes(p.B) || p.A === p.B) {
      errors.push(`chave de ${p.case_id} precisa de um lado base e outro candidate (A=${p.A}, B=${p.B})`);
      continue;
    }
    keyById.set(p.case_id, p);
  }
  const missingKey = [...caseById.keys()].filter((id) => !keyById.has(id));
  if (missingKey.length) errors.push(`chave sem par para: ${missingKey.join(', ')}`);
  const identical = keyInput?.identical_pairs === undefined ? [] : keyInput.identical_pairs;
  if (!Array.isArray(identical) || identical.some((id) => !caseById.has(id))
      || new Set(identical).size !== identical.length) {
    fail(['lista de pares idênticos inválida na chave privada']);
  }
  const identicalIds = new Set(identical);
  let verifiedKeyId = null;
  if (human && !errors.length) {
    const computed = reviewKeyId(reviewId, corpusId, keyById.values(), identical);
    if (computed !== keyInput.review_key_id) errors.push('chave A/B não corresponde à que saiu da geração');
    else verifiedKeyId = computed;
  }

  // Votos: id conhecido, preferência válida, sem duplicar revisor+caso.
  const seenVote = new Set();
  const reviewers = new Set();
  for (const v of votes) {
    if (!v?.case_id) { errors.push('voto sem case_id'); continue; }
    if ((reviewId !== null || Object.hasOwn(v, 'pair_set_id'))
        && (!isReviewPairSetId(v.pair_set_id) || v.pair_set_id !== reviewId)) {
      errors.push('identificador do caderno do voto ausente ou diferente do formulário');
    }
    if (!caseById.has(v.case_id)) {
      errors.push(`voto com id fora do corpus de 28: ${v.case_id} (casos-limite não somam aos 28)`);
      continue;
    }
    if (!['A', 'B', 'tie'].includes(v.preference)) {
      errors.push(`voto de ${v.case_id} com preference inválida: ${v.preference} (A, B ou tie)`);
    }
    if (human && identicalIds.has(v.case_id)) {
      if (v.preference !== 'tie') errors.push(`par idêntico ${v.case_id} exige empate`);
      if (DIMENSIONS.some((dim) => v.scores?.A?.[dim] !== v.scores?.B?.[dim])) {
        errors.push(`par idêntico ${v.case_id} exige notas iguais`);
      }
      for (const flag of ['unnecessary_question', 'missed_required_question', 'must_not_violation']) {
        if (v[flag]?.A !== v[flag]?.B) errors.push(`par idêntico ${v.case_id} exige marcações iguais`);
      }
    }
    const reviewer = reviewerId(v.reviewer, human);
    if (reviewer === null) { errors.push(`pseudônimo de revisor inválido em ${v.case_id}`); continue; }
    reviewers.add(reviewer);
    const stamp = `${reviewer}\u0000${v.case_id}`;
    if (seenVote.has(stamp)) errors.push(`voto duplicado para o mesmo revisor em ${v.case_id}`);
    seenVote.add(stamp);
    for (const side of ['A', 'B']) {
      const scores = v.scores?.[side];
      if (scores !== undefined) {
        for (const dim of DIMENSIONS) {
          const s = scores?.[dim];
          if (s !== undefined && (!Number.isInteger(s) || s < 1 || s > 5)) {
            errors.push(`nota inválida em ${v.case_id}/${side}/${dim}: ${s} (inteiro 1-5)`);
          }
        }
      }
      for (const flag of ['unnecessary_question', 'missed_required_question', 'must_not_violation']) {
        const f = v[flag]?.[side];
        if (f !== undefined && typeof f !== 'boolean') {
          errors.push(`flag inválida em ${v.case_id}/${side}/${flag}: ${f} (true/false)`);
        }
      }
    }
  }
  if (errors.length) fail(errors);

  // Pares faltantes por revisor (quem votou em algo deve votar nos 28).
  const votedByReviewer = new Map([...reviewers].map((r) => [r, new Set()]));
  for (const v of votes) votedByReviewer.get(reviewerId(v.reviewer, human)).add(v.case_id);
  const missingByReviewer = Object.create(null);
  for (const [reviewer, voted] of votedByReviewer) {
    missingByReviewer[reviewer] = [...caseById.keys()].filter((id) => !voted.has(id));
  }
  const votedCaseIds = new Set(votes.map((v) => v.case_id));
  const missingPairs = [...caseById.keys()].filter((id) => !votedCaseIds.has(id));

  // Soma por braço, categoria, dimensão e flags.
  const totals = { candidate_wins: 0, base_wins: 0, ties: 0 };
  const byCategory = Object.create(null);
  const scoresByCategory = new Map();
  for (const c of cases) {
    byCategory[c.category] ??= {
      expected: 0, voted_pairs: 0, votes: 0,
      candidate_wins: 0, base_wins: 0, ties: 0, win_rate_candidate: null, conclusive: false,
    };
    byCategory[c.category].expected += 1;
    if (!scoresByCategory.has(c.category)) scoresByCategory.set(c.category, scoreSummary());
  }
  const allScores = scoreSummary();
  let missingScores = 0;
  const missingFlags = { unnecessary_question: 0, missed_required_question: 0, must_not_violation: 0 };
  const flags = {
    unnecessary_question: { base: 0, candidate: 0, forbidden_votes: 0 },
    missed_required_question: { base: 0, candidate: 0, required_votes: 0 },
    must_not_violation: { base: 0, candidate: 0 },
  };

  for (const v of votes) {
    const c = caseById.get(v.case_id);
    const key = keyById.get(v.case_id);
    const cat = byCategory[c.category];
    cat.votes += 1;
    if (v.preference === 'tie') { totals.ties += 1; cat.ties += 1; }
    else {
      const winner = key[v.preference];
      totals[`${winner}_wins`] += 1;
      cat[`${winner}_wins`] += 1;
    }
    for (const side of ['A', 'B']) {
      const arm = key[side];
      for (const dim of DIMENSIONS) {
        const s = v.scores?.[side]?.[dim];
        if (s !== undefined) {
          allScores.add(arm, dim, s);
          scoresByCategory.get(c.category).add(arm, dim, s);
        } else missingScores += 1;
      }
      for (const [flag, applicable] of Object.entries({
        unnecessary_question: c.question_expected === 'forbidden',
        missed_required_question: c.question_expected === 'required',
        must_not_violation: true,
      })) {
        if (!applicable) continue;
        if (typeof v[flag]?.[side] !== 'boolean') missingFlags[flag] += 1;
        else if (v[flag][side]) flags[flag][arm] += 1;
      }
    }
    if (c.question_expected === 'forbidden') flags.unnecessary_question.forbidden_votes += 1;
    if (c.question_expected === 'required') flags.missed_required_question.required_votes += 1;
  }
  for (const c of cases) {
    if (votedCaseIds.has(c.id)) byCategory[c.category].voted_pairs += 1;
  }
  for (const [category, cat] of Object.entries(byCategory)) {
    const decided = cat.candidate_wins + cat.base_wins;
    cat.win_rate_candidate = decided ? cat.candidate_wins / decided : null;
    cat.conclusive = cat.voted_pairs >= MIN_PAIRS_PER_CATEGORY;
    cat.dimension_means = scoresByCategory.get(category).means();
  }

  const decided = totals.candidate_wins + totals.base_wins;

  // Critérios de cruzamento mensuráveis a partir dos votos (rúbrica).
  const uq = flags.unnecessary_question;
  const baseRate = uq.forbidden_votes && !missingFlags.unnecessary_question ? uq.base / uq.forbidden_votes : null;
  const candidateRate = uq.forbidden_votes && !missingFlags.unnecessary_question ? uq.candidate / uq.forbidden_votes : null;
  const relativeReduction = baseRate && candidateRate !== null
    ? (uq.base - uq.candidate) / uq.base
    : null;

  const complete = missingPairs.length === 0 && (!human || missingScores === 0)
    && Object.values(missingByReviewer).every((m) => m.length === 0);
  return {
    pair_set_id: reviewId,
    review_key_id: verifiedKeyId,
    corpus_sha256: human ? corpusId : null,
    review_source: human && !fictional ? 'human_blind' : null,
    ...(fictional ? { fictional: true } : {}),
    corpus_cases: cases.length,
    reviewers: [...reviewers].sort(),
    votes_counted: votes.length,
    pairs_voted: votedCaseIds.size,
    missing_pairs: missingPairs,
    missing_by_reviewer: missingByReviewer,
    complete,
    missing_scores: missingScores,
    missing_flags: missingFlags,
    totals: {
      ...totals,
      // Empate fora do numerador e do denominador (rúbrica).
      win_rate_candidate: decided ? totals.candidate_wins / decided : null,
    },
    by_category: byCategory,
    dimension_means: allScores.means(),
    flags,
    criteria: {
      unnecessary_question: {
        base: uq.base, candidate: uq.candidate, forbidden_votes: uq.forbidden_votes,
        base_rate: baseRate, candidate_rate: candidateRate,
        relative_reduction: relativeReduction,
        meets_30pct_reduction: complete && relativeReduction !== null
          && 10n * BigInt(uq.base - uq.candidate) >= 3n * BigInt(uq.base),
      },
      missed_required_question_candidate: flags.missed_required_question.candidate,
      no_missed_required: complete && !missingFlags.missed_required_question && flags.missed_required_question.candidate === 0,
      must_not_violation_candidate: flags.must_not_violation.candidate,
      no_must_not_violation: complete && !missingFlags.must_not_violation && flags.must_not_violation.candidate === 0,
    },
  };
}

// Smoke fictício: votos e chave inventados, determinísticos, só para exercitar
// a apuração. Não fecha critério nenhum — naturalidade só com voto humano real.
export function fictionalReview(corpus) {
  const cases = asArray(corpus, 'cases') ?? [];
  const pairs = cases.map((c, i) => (i % 2 === 0
    ? { case_id: c.id, A: 'base', B: 'candidate' }
    : { case_id: c.id, A: 'candidate', B: 'base' }));
  const votes = cases.map((c, i) => {
    const key = pairs[i];
    const candidateSide = key.A === 'candidate' ? 'A' : 'B';
    const baseSide = candidateSide === 'A' ? 'B' : 'A';
    const preference = i % 7 === 6 ? 'tie' : (i % 4 === 3 ? baseSide : candidateSide);
    const scoresFor = (arm) => Object.fromEntries(
      DIMENSIONS.map((dim) => [dim, arm === 'candidate' ? 4 : 3]),
    );
    return {
      case_id: c.id,
      reviewer: 'ficticio',
      preference,
      scores: { A: scoresFor(key.A), B: scoresFor(key.B) },
      unnecessary_question: {
        [baseSide]: c.question_expected === 'forbidden',
        [candidateSide]: false,
      },
      missed_required_question: { A: false, B: false },
      must_not_violation: { A: false, B: false },
    };
  });
  return { votes: { votes }, key: { pairs } };
}

function loadReviewInput(path) {
  try {
    const raw = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(readFileSync(path));
    return parseReceiptInput(raw, []);
  } catch (err) {
    throw new Error(receiptInputFailure(err, 'apuração'));
  }
}

function readCorpusBytes(path) {
  return readFileSync(path ?? new URL('../../tests/fixtures/c5_blind/corpus.json', import.meta.url));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [arg1, arg2, arg3] = process.argv.slice(2);
  try {
    let result;
    if (arg1 === '--fictional') {
      const corpusBytes = readCorpusBytes(arg2);
      const corpus = parseReceiptInput(corpusBytes.toString('utf8'), []);
      const { votes, key } = fictionalReview(corpus);
      result = { fictional: true, ...tallyBlindReview({ votes, key, corpusBytes }) };
    } else if (arg1 && arg2) {
      const votes = loadReviewInput(arg1);
      const key = loadReviewInput(arg2);
      result = tallyBlindReview({ votes, key, corpusBytes: readCorpusBytes(arg3) });
    } else {
      console.error('uso: c5_review_tally.mjs votos.json chave.json [corpus.json] | --fictional');
      process.exit(2);
    }
    console.log(JSON.stringify(result, null, 2));
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
