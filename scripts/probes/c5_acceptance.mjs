// Amora C5 — parecer final de aceite (lote parecer).
//
// Reúne os resumos que já existem (controle de dois recibos, conciliação de
// custo do lote, apuração cega, regressão) SEM recontar votos nem recibos:
// cada item lê só o resumo da sua frente e sai como passou, falhou ou segue
// pendente. Evidência fictícia nunca fecha item. Latência e tokens entram
// como medidas relatadas, nunca como meta inventada nem como gate.
// Nenhum resultado deste parecer autoriza merge ou deploy.
//
// Uso CLI:
//   node scripts/probes/c5_acceptance.mjs resumos.json
//   node scripts/probes/c5_acceptance.mjs --fictional
//
// resumos.json: {
//   "control":    { "released": true, "reasons": [], "summary": {...} },                  // c5_control_receipts
//   "batch_cost": { "reconciled": true, "summary": {...} },// c5_batch_cost
//   "generated": { "run": { "transport": "inferway_live" }, // comparação privada
//                  "base": { "n": 28 }, "candidate": { "n": 28 } },
//   "tally":      { "complete": true, "pairs_voted": 28,
//                   "criteria": {...} },                  // c5_review_tally
//   "regression": { "critical_regressions": 0, "base_revision": "...",
//                   "candidate_revision": "...", "coverage": {...} }, // frente da Ciel
//   "measurements": { "latency_p50_ms": ..., "latency_p95_ms": ...,
//                     "tokens": ... }                     // só relato
// }
// Qualquer resumo com "fictional": true marca o item como pendente.
// Saída: parecer JSON; exit 0 só se todos os itens passarem com evidência real.

import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { parseReceiptInput, receiptInputFailure } from './c5_receipts_wire.mjs';
import { isReviewPairSetId } from './c5_review_identity.mjs';
import { canonicalReviewerId, DIMENSIONS, invalidFictionalMarker } from './c5_review_tally.mjs';

const PASS = 'passou';
const FAIL = 'falhou';
const PENDING = 'pendente';
const MODEL = 'qwen/qwen4-35b-a3b-uncensored';
const EXPECTED_PAIRS = 28;
const C5_CORPUS_URL = new URL('../../tests/fixtures/c5_blind/corpus.json', import.meta.url);
const CORPUS_BYTES = readFileSync(C5_CORPUS_URL);
const C5_CORPUS_SHA256 = createHash('sha256').update(CORPUS_BYTES).digest('hex');
const CORPUS_CASES = JSON.parse(CORPUS_BYTES.toString('utf8')).cases;
const EXPECTED_REQUIRED = CORPUS_CASES.filter((testCase) => testCase.question_expected === 'required').length;
const EXPECTED_FORBIDDEN = CORPUS_CASES.filter((testCase) => testCase.question_expected === 'forbidden').length;
const CATEGORY_CASE_COUNTS = new Map();
for (const { category } of CORPUS_CASES) {
  CATEGORY_CASE_COUNTS.set(category, (CATEGORY_CASE_COUNTS.get(category) ?? 0) + 1);
}
const REGRESSION_AREAS = ['core', 'worker', 'pessoas', 'restart'];
const VOTE_OUTCOMES = ['candidate_wins', 'base_wins', 'ties'];
const isRevision = (value) => typeof value === 'string' && /^[a-f0-9]{7,40}$/u.test(value);
const emptyList = (value) => Array.isArray(value) && value.length === 0;

function completeControl(control) {
  const summary = control?.summary;
  const revisions = summary?.revisions;
  return control?.released === true && emptyList(control.reasons)
    && (summary?.control_receipts === 2 || (summary?.control_receipts === 3
      && summary.control_rewrite_authorized === true && summary.candidate_control_rewrites === 1))
    && summary?.cost_zero_explicit === true
    && summary.model === MODEL && summary.expected_pairs === EXPECTED_PAIRS
    && summary.expected_initial_calls === 2 * EXPECTED_PAIRS && summary.max_rewrites === EXPECTED_PAIRS
    && typeof summary.control_case_id === 'string' && summary.control_case_id.trim().length > 0
    && Array.isArray(revisions) && revisions.length === 2 && revisions[0] !== revisions[1]
    && revisions.every(isRevision);
}

function completeBatch(batch) {
  const summary = batch?.summary;
  const base = summary?.base;
  const candidate = summary?.candidate;
  return batch?.reconciled === true && emptyList(batch.reasons)
    && summary?.cost_zero_explicit === true && Object.is(summary.total_cost, 0)
    && summary.expected_pairs === EXPECTED_PAIRS && summary.expected_initial_calls === 2 * EXPECTED_PAIRS
    && base?.initial === EXPECTED_PAIRS && base.rewrites === 0
    && base.receipts === EXPECTED_PAIRS && emptyList(base.missing_cases)
    && candidate?.initial === EXPECTED_PAIRS && Number.isInteger(candidate.rewrites)
    && candidate.rewrites >= 0 && candidate.rewrites <= EXPECTED_PAIRS
    && candidate.receipts === EXPECTED_PAIRS + candidate.rewrites && emptyList(candidate.missing_cases)
    && summary.total_receipts === base.receipts + candidate.receipts;
}


function revisionMatch(control, batch, generated) {
  const controlRevisions = control.summary.revisions;
  const batchRevisions = [batch.summary.base.revision, batch.summary.candidate.revision];
  const generatedRevisions = [generated.base.revision, generated.candidate.revision];
  const attributed = [...batchRevisions, ...generatedRevisions];
  if (attributed.some((revision) => revision == null)) return PENDING;
  if (!attributed.every(isRevision) || batchRevisions[0] === batchRevisions[1]
      || !batchRevisions.every((revision, arm) => controlRevisions.includes(revision)
        && revision === generatedRevisions[arm])) return FAIL;
  return PASS;
}

function categoryVotesMatch(tally, reviewerCount) {
  const categories = tally.by_category;
  if (!categories || typeof categories !== 'object' || Array.isArray(categories)
      || Object.keys(categories).length !== CATEGORY_CASE_COUNTS.size) return false;
  const sums = [0, 0, 0];
  for (const [category, expected] of CATEGORY_CASE_COUNTS) {
    if (!Object.hasOwn(categories, category)) return false;
    const row = categories[category];
    const votes = expected * reviewerCount;
    if (row?.expected !== expected || row.voted_pairs !== expected || row.votes !== votes
        || row.conclusive !== true) return false;
    const counts = VOTE_OUTCOMES.map((field) => row[field]);
    if (!counts.every((count) => Number.isSafeInteger(count) && count >= 0 && count <= votes)
        || counts.reduce((sum, count) => sum + count, 0) !== votes) return false;
    counts.forEach((count, index) => { sums[index] += count; });
  }
  return VOTE_OUTCOMES.every((field, index) => tally.totals[field] === sums[index]);
}

function voteTotalsMatch(tally) {
  const reviewers = tally.reviewers;
  const missing = tally.missing_by_reviewer;
  const totals = VOTE_OUTCOMES.map((field) => tally.totals?.[field]);
  return Array.isArray(reviewers) && reviewers.length > 0
    && reviewers.every((reviewer) => typeof reviewer === 'string' && canonicalReviewerId(reviewer) === reviewer)
    && new Set(reviewers).size === reviewers.length
    && emptyList(tally.missing_pairs) && missing && typeof missing === 'object' && !Array.isArray(missing)
    && Object.keys(missing).length === reviewers.length
    && reviewers.every((reviewer) => Object.hasOwn(missing, reviewer) && emptyList(missing[reviewer]))
    && Number.isSafeInteger(tally.votes_counted) && tally.votes_counted === reviewers.length * EXPECTED_PAIRS
    && totals.every((count) => Number.isSafeInteger(count) && count >= 0)
    && totals.reduce((sum, count) => sum + count, 0) === tally.votes_counted
    && categoryVotesMatch(tally, reviewers.length);
}

function dimensionMeansMatch(tally) {
  const inScale = (n) => Number.isFinite(n) && n >= 1 && n <= 5;
  for (const arm of ['base', 'candidate']) {
    for (const dimension of DIMENSIONS) {
      const overall = tally.dimension_means?.[arm]?.[dimension];
      if (!inScale(overall)) return false;
      let sum = 0;
      for (const row of Object.values(tally.by_category)) {
        const value = row.dimension_means?.[arm]?.[dimension];
        if (!inScale(value)) return false;
        const points = Math.round(value * row.votes);
        // The tally divides an integer score sum by the number of votes.
        if (!Number.isSafeInteger(points) || points / row.votes !== value) return false;
        sum += points;
      }
      // With complete scores, every vote contributes one score per arm and dimension.
      const weightedMean = sum / tally.votes_counted;
      if (Math.abs(overall - weightedMean) > 8 * Number.EPSILON) return false;
    }
  }
  return true;
}

function questionReduction(tally) {
  const counts = tally.criteria?.unnecessary_question;
  const flags = tally.flags?.unnecessary_question;
  if (!counts || !flags || tally.missing_flags?.unnecessary_question !== 0) {
    return item(PENDING, 'redução não mensurável: faltam marcações dos votos');
  }
  const { base, candidate, forbidden_votes: total, relative_reduction: declared } = counts;
  const expected = EXPECTED_FORBIDDEN * tally.reviewers.length;
  if (expected <= 0 || total !== expected
      || ![base, candidate, total].every((count) => Number.isSafeInteger(count) && count >= 0)
      || total > tally.votes_counted || base > total || candidate > total
      || base !== flags.base || candidate !== flags.candidate || total !== flags.forbidden_votes) {
    return item(FAIL, 'contagens de perguntas desnecessárias não conferem com os votos');
  }
  if (base === 0) return item(PENDING, 'sem perguntas desnecessárias na base para medir redução relativa');
  const reduction = (base - candidate) / base;
  const meets = 10n * BigInt(base - candidate) >= 3n * BigInt(base);
  if (!Number.isFinite(declared) || Math.abs(declared - reduction) > Number.EPSILON * Math.max(1, Math.abs(reduction))
      || counts.meets_30pct_reduction !== meets) {
    return item(FAIL, 'redução declarada diverge das contagens dos votos');
  }
  return meets
    ? item(PASS, `redução relativa de ${(reduction * 100).toFixed(1)}% nas perguntas desnecessárias (meta ≥30%)`)
    : item(FAIL, 'redução de perguntas desnecessárias abaixo de 30%');
}

function requiredQuestionOutcome(tally) {
  const required = tally.flags?.missed_required_question;
  const violations = tally.flags?.must_not_violation;
  const counts = [required?.candidate, violations?.candidate,
    tally.criteria?.missed_required_question_candidate, tally.criteria?.must_not_violation_candidate];
  if (counts.some((count) => count == null) || required?.required_votes == null
      || !tally.missing_flags) {
    return item(PENDING, 'faltam as contagens de perdas ou violações');
  }
  const expected = EXPECTED_REQUIRED * tally.reviewers.length;
  if (expected <= 0 || required.required_votes !== expected
      || !counts.every((count) => Number.isSafeInteger(count) && count >= 0)
      || required.candidate > expected || violations.candidate > tally.votes_counted
      || counts[0] !== counts[2] || counts[1] !== counts[3]) {
    return item(FAIL, 'contagens de perdas ou violações contradizem os votos ou a cobertura do corpus');
  }
  if (required.candidate > 0 || violations.candidate > 0) {
    return item(FAIL, 'pergunta necessária perdida e/ou violação must_not');
  }
  if (tally.missing_flags.missed_required_question !== 0
      || tally.missing_flags.must_not_violation !== 0) {
    return item(PENDING, 'faltam marcações nos votos; não é possível afirmar ausência de perdas ou violações');
  }
  return tally.criteria.no_missed_required === true && tally.criteria.no_must_not_violation === true
    ? item(PASS, 'nenhuma necessária perdida e nenhuma violação must_not')
    : item(FAIL, 'conclusão da apuração não confirma as contagens de perdas ou violações');
}

function item(status, detail) {
  return { status, detail };
}

function fictionalNote(name) {
  return item(PENDING, `evidência fictícia em ${name}: smoke não fecha critério`);
}

function regressionCoverage(coverage, critical) {
  if (coverage == null) return PENDING;
  if (typeof coverage !== 'object' || Array.isArray(coverage)
      || Object.keys(coverage).some((area) => !REGRESSION_AREAS.includes(area))) return FAIL;
  let missing = false;
  let total = 0;
  for (const area of REGRESSION_AREAS) {
    if (!Object.hasOwn(coverage, area)) {
      missing = true;
      continue;
    }
    const { executed, critical_regressions: failures } = coverage[area] ?? {};
    if (!Number.isSafeInteger(executed) || !Number.isSafeInteger(failures)
        || executed < 0 || failures < 0 || failures > executed) return FAIL;
    if (executed === 0) missing = true;
    total += failures;
    if (total > critical) return FAIL;
  }
  if (missing) return PENDING;
  return total === critical ? PASS : FAIL;
}

export function acceptanceVerdict(input = {}) {
  const { control, batch_cost: batch, generated, tally, regression, measurements } = input ?? {};
  const fictionalRun = input?.fictional === true;
  const fictionalGeneration = generated?.fictional === true || generated?.run?.fictional === true;
  const invalidPairProvenance = [input, control, batch, generated, generated?.run].some(invalidFictionalMarker);
  const realPairs = !fictionalRun && !fictionalGeneration && !invalidPairProvenance
    && generated?.run?.transport === 'inferway_live'
    && generated?.run?.model === MODEL
    && generated?.base?.n === 28 && generated?.candidate?.n === 28;
  const generatedCorpus = generated?.run?.corpus_sha256;
  const officialCorpus = realPairs && generatedCorpus === C5_CORPUS_SHA256;
  const otherGenerationCorpus = realPairs && generatedCorpus != null && !officialCorpus;
  const revisions = realPairs && !control?.fictional && !batch?.fictional
    && completeControl(control) && completeBatch(batch) ? revisionMatch(control, batch, generated) : PENDING;
  let receiptIdentity = PENDING;
  if (revisions === PASS) {
    const batchIds = [batch.summary.base.receipt_set_id, batch.summary.candidate.receipt_set_id];
    const generatedIds = [generated.base.receipt_set_id, generated.candidate.receipt_set_id];
    if (![...batchIds, ...generatedIds].some((id) => id == null)) {
      receiptIdentity = batchIds.every((id, arm) => isReviewPairSetId(id) && id === generatedIds[arm]) ? PASS : FAIL;
    }
  }
  const workbookKnown = generated?.pair_set_id != null && tally?.pair_set_id != null;
  const sameWorkbook = workbookKnown && isReviewPairSetId(generated.pair_set_id)
    && tally.pair_set_id === generated.pair_set_id;
  const wrongWorkbook = revisions === PASS && workbookKnown && !sameWorkbook
    && !tally?.fictional && tally?.review_source === 'human_blind';
  const otherReviewCorpus = revisions === PASS && !tally?.fictional && tally?.review_source === 'human_blind'
    && (otherGenerationCorpus || (tally.corpus_sha256 != null && tally.corpus_sha256 !== C5_CORPUS_SHA256));
  const hasReviewKey = generated?.review_key_id != null && tally?.review_key_id != null;
  const sameReviewKey = hasReviewKey && isReviewPairSetId(generated.review_key_id)
    && generated.review_key_id === tally.review_key_id;
  const wrongReviewKey = revisions === PASS && !tally?.fictional && tally?.review_source === 'human_blind'
    && hasReviewKey && !sameReviewKey;
  const invalidTallyProvenance = invalidFictionalMarker(tally);
  const humanComplete = !fictionalRun && !tally?.fictional && !invalidTallyProvenance && revisions === PASS && sameWorkbook
    && receiptIdentity === PASS && sameReviewKey && officialCorpus && tally?.corpus_sha256 === generatedCorpus
    && tally?.review_source === 'human_blind' && tally.complete === true && tally.missing_scores === 0
    && tally.pairs_voted === 28 && tally.corpus_cases === 28;
  const inconsistentVotes = humanComplete && !voteTotalsMatch(tally);
  const inconsistentScores = humanComplete && !inconsistentVotes && !dimensionMeansMatch(tally);
  const items = {};

  // Custo explícito: conciliação do lote fechada com total zero.
  if (fictionalRun || batch?.fictional) items.custo_explicito = fictionalNote('batch_cost');
  else if (!batch) items.custo_explicito = item(PENDING, 'sem resumo da conciliação de custo do lote');
  else if (!completeBatch(batch)) items.custo_explicito = item(FAIL, 'conciliação de custo não fechou em zero explícito');
  else if (receiptIdentity === FAIL) items.custo_explicito = item(FAIL, 'recibos conciliados pertencem a outra execução');
  else if (receiptIdentity !== PASS) items.custo_explicito = item(PENDING, 'falta vincular os recibos à geração');
  else items.custo_explicito = item(PASS, 'custo zero explícito conciliado para os recibos da geração');

  // 28 pares reais: controle liberado + 28 iniciais em cada braço.
  if (invalidPairProvenance) items.pares_reais_28 = item(FAIL, 'marca fictional de controle, lote ou geração precisa ser booleana');
  else if (fictionalRun || control?.fictional || batch?.fictional || fictionalGeneration) items.pares_reais_28 = fictionalNote('controle/lote');
  else if (!control || !batch) {
    items.pares_reais_28 = item(PENDING, 'aguardando controle e/ou lote real dos 28 pares');
  } else if (control.released === false || !completeBatch(batch)
      || (control.summary && !completeControl(control))) {
    items.pares_reais_28 = item(FAIL, 'controle ou lote com conciliação reprovada ou contraditória');
  } else if (revisions === FAIL) {
    items.pares_reais_28 = item(FAIL, 'revisões divergem entre controle, custo e geração ou braços foram trocados');
  } else if (otherGenerationCorpus) {
    items.pares_reais_28 = item(FAIL, 'a geração não usou o corpus C5 deste checkout');
  } else if (receiptIdentity === FAIL) {
    items.pares_reais_28 = item(FAIL, 'a geração e o custo não referem os mesmos recibos por braço');
  } else if (revisions === PASS && officialCorpus && receiptIdentity === PASS) {
    items.pares_reais_28 = item(PASS, 'controle, custo, corpus e recibos conferem para os 28 pares');
  } else items.pares_reais_28 = item(PENDING, 'sem resumo completo, corpus, revisões ou recibos confirmados');

  // Cobertura não é uma vitória. O GDD pede preferência humana pela candidata.
  const wins = tally?.totals?.candidate_wins;
  const losses = tally?.totals?.base_wins;
  if (fictionalRun) items.avaliacao_humana_cega = fictionalNote('tally');
  else if (invalidTallyProvenance) items.avaliacao_humana_cega = item(FAIL, 'marca fictional da apuração precisa ser booleana');
  else if (tally?.fictional) items.avaliacao_humana_cega = fictionalNote('tally');
  else if (wrongWorkbook) items.avaliacao_humana_cega = item(FAIL, 'apuração pertence a outro caderno ou tem identificador inválido');
  else if (otherReviewCorpus) items.avaliacao_humana_cega = item(FAIL, 'corpus da apuração ou da geração não corresponde ao C5');
  else if (wrongReviewKey) items.avaliacao_humana_cega = item(FAIL, 'chave A/B da apuração não corresponde à geração');
  else if (inconsistentVotes) items.avaliacao_humana_cega = item(FAIL, 'placar ou cobertura incompatível com os votos contados');
  else if (inconsistentScores) items.avaliacao_humana_cega = item(FAIL, 'médias inválidas ou incompatíveis com as categorias');
  else if (!humanComplete || !Number.isInteger(wins) || !Number.isInteger(losses) || wins < 0 || losses < 0) {
    items.avaliacao_humana_cega = item(PENDING, 'aguardando 28 pares reais e avaliação humana cega do mesmo caderno');
  } else if (wins > losses) {
    items.avaliacao_humana_cega = item(PASS, 'candidata venceu a base; empates não contam como vitória');
  } else {
    items.avaliacao_humana_cega = item(FAIL, 'candidata não venceu a base na avaliação humana cega');
  }

  // Redução de perguntas desnecessárias ≥30% (critério da apuração).
  if (fictionalRun || tally?.fictional) items.reducao_perguntas = fictionalNote('tally');
  else if (wrongWorkbook) items.reducao_perguntas = item(FAIL, 'apuração pertence a outro caderno ou tem identificador inválido');
  else if (otherReviewCorpus) items.reducao_perguntas = item(FAIL, 'corpus da apuração ou da geração não corresponde ao C5');
  else if (wrongReviewKey) items.reducao_perguntas = item(FAIL, 'chave A/B da apuração não corresponde à geração');
  else if (inconsistentVotes) items.reducao_perguntas = item(FAIL, 'placar ou cobertura incompatível com os votos contados');
  else if (!humanComplete) {
    items.reducao_perguntas = item(PENDING, 'depende da apuração cega completa');
  } else items.reducao_perguntas = questionReduction(tally);

  // Nenhuma pergunta necessária perdida (e nenhuma violação must_not).
  if (fictionalRun || tally?.fictional) items.nenhuma_necessaria_perdida = fictionalNote('tally');
  else if (wrongWorkbook) items.nenhuma_necessaria_perdida = item(FAIL, 'apuração pertence a outro caderno ou tem identificador inválido');
  else if (otherReviewCorpus) items.nenhuma_necessaria_perdida = item(FAIL, 'corpus da apuração ou da geração não corresponde ao C5');
  else if (wrongReviewKey) items.nenhuma_necessaria_perdida = item(FAIL, 'chave A/B da apuração não corresponde à geração');
  else if (inconsistentVotes) items.nenhuma_necessaria_perdida = item(FAIL, 'placar ou cobertura incompatível com os votos contados');
  else if (!humanComplete) {
    items.nenhuma_necessaria_perdida = item(PENDING, 'depende da apuração cega completa');
  } else items.nenhuma_necessaria_perdida = requiredQuestionOutcome(tally);

  // O resultado de um A/B anterior não é evidência sobre a dupla atual.
  const regressionRevisions = [regression?.base_revision, regression?.candidate_revision];
  const currentRevisions = [generated?.base?.revision, generated?.candidate?.revision];
  const critical = regression?.critical_regressions;
  const coverage = regressionCoverage(regression?.coverage, critical);
  if (invalidFictionalMarker(regression)) {
    items.nenhuma_regressao_critica = item(FAIL, 'marca fictional da regressão precisa ser booleana');
  } else if (fictionalRun || regression?.fictional) items.nenhuma_regressao_critica = fictionalNote('regression');
  else if (!Number.isSafeInteger(critical) || critical < 0) {
    items.nenhuma_regressao_critica = item(PENDING, 'sem resumo de regressão crítica');
  } else if (!realPairs || [...regressionRevisions, ...currentRevisions].some((revision) => revision == null)) {
    items.nenhuma_regressao_critica = item(PENDING, 'faltam as revisões do A/B no resumo de regressão ou na geração');
  } else if (!regressionRevisions.every((revision, arm) => isRevision(revision) && revision === currentRevisions[arm])
      || regressionRevisions[0] === regressionRevisions[1]) {
    items.nenhuma_regressao_critica = item(FAIL, 'resumo de regressão pertence a outras revisões ou inverte os braços');
  } else if (coverage === FAIL) {
    items.nenhuma_regressao_critica = item(FAIL, 'cobertura ou contagens de regressão contraditórias');
  } else if (critical > 0) {
    items.nenhuma_regressao_critica = item(FAIL, `${critical} regressão(ões) crítica(s) no resumo`);
  } else if (coverage === PENDING) {
    items.nenhuma_regressao_critica = item(PENDING, 'falta execução de regressão em Core, worker, Pessoas ou restart');
  } else {
    items.nenhuma_regressao_critica = item(PASS, 'zero regressões críticas nas quatro frentes das revisões avaliadas');
  }

  // Medidas: relato apenas, sem meta e sem gate.
  const measure = (value) => (typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? value : null);
  const reported = {
    latency_p50_ms: measure(measurements?.latency_p50_ms),
    latency_p95_ms: measure(measurements?.latency_p95_ms),
    tokens: measure(measurements?.tokens),
    note: 'medidas relatadas; sem meta inventada e sem efeito no parecer',
  };

  const statuses = Object.values(items).map((i) => i.status);
  const overall = statuses.every((s) => s === PASS)
    ? 'fechado'
    : (statuses.some((s) => s === FAIL) ? 'reprovado' : 'pendente');
  return {
    overall,
    verdict: overall === 'fechado'
      ? 'C5 fechado nos critérios reunidos (merge/deploy seguem dependendo de ordem do King)'
      : overall === 'reprovado'
        ? 'C5 reprovado em item reunido; corrigir e reunir evidência nova'
        : 'C5 segue pendente; itens abertos listados, evidência fictícia não fecha',
    items,
    measurements: reported,
    authorizes_merge_or_deploy: false,
  };
}

export function fictionalAcceptance() {
  return {
    control: { fictional: true, released: false },
    batch_cost: { fictional: true, reconciled: false, summary: { total_cost: null } },
    tally: { fictional: true, complete: true, pairs_voted: 28, corpus_cases: 28, criteria: {} },
    regression: { fictional: true, critical_regressions: 0 },
    measurements: {},
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const arg = process.argv[2];
  if (!arg) {
    console.error('uso: node scripts/probes/c5_acceptance.mjs resumos.json | --fictional');
    process.exit(2);
  }
  let input;
  try {
    input = arg === '--fictional'
      ? fictionalAcceptance()
      : parseReceiptInput(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(readFileSync(arg)),
        ['total_cost', 'critical_regressions', 'candidate_wins', 'base_wins', 'ties',
        'base', 'candidate', 'forbidden_votes', 'unnecessary_question',
        'missed_required_question', 'must_not_violation', 'required_votes',
        'missed_required_question_candidate', 'must_not_violation_candidate']);
  } catch (error) {
    console.log(JSON.stringify({
      ...acceptanceVerdict(),
      input_error: receiptInputFailure(error, 'parecer'),
    }, null, 2));
    process.exit(1);
  }
  const result = acceptanceVerdict(input);
  console.log(JSON.stringify(arg === '--fictional'
    ? { fictional: true, ...result }
    : result, null, 2));
  process.exit(result.overall === 'fechado' ? 0 : 1);
}
