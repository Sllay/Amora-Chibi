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
//   "control":    { "released": true },                  // c5_control_receipts
//   "batch_cost": { "reconciled": true, "summary": {...} },// c5_batch_cost
//   "generated": { "run": { "transport": "inferway_live" }, // comparação privada
//                  "base": { "n": 28 }, "candidate": { "n": 28 } },
//   "tally":      { "complete": true, "pairs_voted": 28,
//                   "criteria": {...} },                  // c5_review_tally
//   "regression": { "critical_regressions": 0 },          // frente da Ciel
//   "measurements": { "latency_p50_ms": ..., "latency_p95_ms": ...,
//                     "tokens": ... }                     // só relato
// }
// Qualquer resumo com "fictional": true marca o item como pendente.
// Saída: parecer JSON; exit 0 só se todos os itens passarem com evidência real.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const PASS = 'passou';
const FAIL = 'falhou';
const PENDING = 'pendente';

function item(status, detail) {
  return { status, detail };
}

function fictionalNote(name) {
  return item(PENDING, `evidência fictícia em ${name}: smoke não fecha critério`);
}

export function acceptanceVerdict(input = {}) {
  const { control, batch_cost: batch, generated, tally, regression, measurements } = input ?? {};
  const fictionalRun = input?.fictional === true;
  const realPairs = !fictionalRun && !generated?.fictional
    && generated?.run?.transport === 'inferway_live'
    && generated?.run?.model === 'inferway/qwen3.8-27b-uncensored'
    && generated?.base?.n === 28 && generated?.candidate?.n === 28;
  const humanComplete = !fictionalRun && !tally?.fictional && realPairs
    && tally?.review_source === 'human_blind' && tally.complete === true
    && tally.pairs_voted === 28 && tally.corpus_cases === 28;
  const items = {};

  // Custo explícito: conciliação do lote fechada com total zero.
  if (fictionalRun || batch?.fictional) items.custo_explicito = fictionalNote('batch_cost');
  else if (!batch) items.custo_explicito = item(PENDING, 'sem resumo da conciliação de custo do lote');
  else if (batch.reconciled === true && batch.summary?.total_cost === 0
      && batch.summary?.cost_zero_explicit === true) {
    items.custo_explicito = item(PASS, 'lote conciliado com custo total zero explícito');
  } else items.custo_explicito = item(FAIL, 'conciliação de custo não fechou em zero explícito');

  // 28 pares reais: controle liberado + 28 iniciais em cada braço.
  if (fictionalRun || control?.fictional || batch?.fictional || generated?.fictional) items.pares_reais_28 = fictionalNote('controle/lote');
  else if (!control || !batch) {
    items.pares_reais_28 = item(PENDING, 'aguardando controle e/ou lote real dos 28 pares');
  } else if (control.released === false || batch.reconciled === false) {
    items.pares_reais_28 = item(FAIL, 'controle ou lote reprovado na conciliação');
  } else if (realPairs && control.released === true && batch.reconciled === true
      && batch.summary?.base?.initial === 28
      && batch.summary?.candidate?.initial === 28) {
    items.pares_reais_28 = item(PASS, 'controle liberado e 28 iniciais em cada braço');
  } else items.pares_reais_28 = item(PENDING, 'lote real ainda incompleto');

  // Cobertura não é uma vitória. O GDD pede preferência humana pela candidata.
  const wins = tally?.totals?.candidate_wins;
  const losses = tally?.totals?.base_wins;
  if (fictionalRun || tally?.fictional) items.avaliacao_humana_cega = fictionalNote('tally');
  else if (!humanComplete || !Number.isInteger(wins) || !Number.isInteger(losses) || wins < 0 || losses < 0) {
    items.avaliacao_humana_cega = item(PENDING, 'aguardando 28 pares de geração real com avaliação humana cega completa');
  } else if (wins > losses) {
    items.avaliacao_humana_cega = item(PASS, 'candidata venceu a base; empates não contam como vitória');
  } else {
    items.avaliacao_humana_cega = item(FAIL, 'candidata não venceu a base na avaliação humana cega');
  }

  // Redução de perguntas desnecessárias ≥30% (critério da apuração).
  const uq = tally?.criteria?.unnecessary_question;
  if (fictionalRun || tally?.fictional) items.reducao_perguntas = fictionalNote('tally');
  else if (!humanComplete) {
    items.reducao_perguntas = item(PENDING, 'depende da apuração cega completa');
  } else if (!Number.isFinite(uq?.relative_reduction)) {
    items.reducao_perguntas = item(PENDING, 'redução não mensurável com os votos disponíveis');
  } else if (uq.meets_30pct_reduction === true && uq.relative_reduction >= .3) {
    items.reducao_perguntas = item(PASS,
      `redução relativa de ${(uq.relative_reduction * 100).toFixed(1)}% nas perguntas desnecessárias (meta ≥30%)`);
  } else items.reducao_perguntas = item(FAIL, 'redução de perguntas desnecessárias abaixo de 30%');

  // Nenhuma pergunta necessária perdida (e nenhuma violação must_not).
  if (fictionalRun || tally?.fictional) items.nenhuma_necessaria_perdida = fictionalNote('tally');
  else if (!humanComplete) {
    items.nenhuma_necessaria_perdida = item(PENDING, 'depende da apuração cega completa');
  } else if (tally.criteria?.no_missed_required === true
      && tally.criteria?.no_must_not_violation === true) {
    items.nenhuma_necessaria_perdida = item(PASS, 'nenhuma necessária perdida e nenhuma violação must_not');
  } else items.nenhuma_necessaria_perdida = item(FAIL, 'pergunta necessária perdida e/ou violação must_not');

  // Nenhuma regressão crítica (resumo da frente de regressão).
  if (fictionalRun || regression?.fictional) items.nenhuma_regressao_critica = fictionalNote('regression');
  else if (!regression || !Number.isInteger(regression.critical_regressions) || regression.critical_regressions < 0) {
    items.nenhuma_regressao_critica = item(PENDING, 'sem resumo de regressão crítica');
  } else if (regression.critical_regressions === 0) {
    items.nenhuma_regressao_critica = item(PASS, 'zero regressões críticas no resumo');
  } else {
    items.nenhuma_regressao_critica = item(FAIL,
      `${regression.critical_regressions} regressão(ões) crítica(s) no resumo`);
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
  const input = arg === '--fictional'
    ? fictionalAcceptance()
    : JSON.parse(readFileSync(arg, 'utf8'));
  const result = acceptanceVerdict(input);
  console.log(JSON.stringify(arg === '--fictional'
    ? { fictional: true, ...result }
    : result, null, 2));
  process.exit(result.overall === 'fechado' ? 0 : 1);
}
