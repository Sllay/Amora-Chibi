// Amora C5 — conciliação offline do custo dos 28 pares (lote custo-lote).
//
// Depois da rodada real, o operador concilia os private_receipts dos dois
// braços (executor scripts/probes/c5_dm_live.py: request_id, model, status,
// case_id, revision e cost_signal só quando o custo veio confirmado).
// Este módulo só recebe metadados: não chama provedor, não lê credencial,
// não vê resposta nem chave A/B, e o resumo sai só com contagens, faltantes
// por caso e custo total — nunca request_id.
//
// Regras (docs/engineering/AMORA_ETAPA_1_C5_STATUS.md):
// - corpus de 28 casos: uma chamada inicial por caso em cada braço
//   (56 iniciais), até uma reescrita por caso só na candidata (máx. 28);
// - base com 2 recibos do mesmo caso, ou candidata com 3, reprova;
// - modelo fixado, status 2xx explícito e custo zero EXPLÍCITO em cada
//   chamada (ausente reprova: não inferir zero de campo que não apareceu);
// - request_id presente e único no lote inteiro (repetido reprova);
// - caso fora do corpus, revisão misturada dentro do braço ou igual entre
//   braços, e campo fora da allowlist (resposta/credencial) reprovam.
//
// Uso CLI:
//   node scripts/probes/c5_batch_cost.mjs lote.json [corpus.json]
//   node scripts/probes/c5_batch_cost.mjs --fictional
//
// lote.json: { "arms": { "base": { "private_receipts": [ ... ] },
//                        "candidate": { "private_receipts": [ ... ] } } }
// Saída: parecer JSON; exit 0 só se o lote conciliar completo e custo zero.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { batchReceiptSetId, isExplicitZero, parseReceiptInput, receiptInputFailure } from './c5_receipts_wire.mjs';

const ALLOWED_FIELDS = new Set([
  'case_id', 'id', 'revision', 'model', 'request_id', 'cost_signal', 'status', 'attempt',
]);
const EXPECTED_MODEL = 'inferway/qwen3.8-27b-uncensored';
const EXPECTED_PAIRS = 28;

function armReceipts(arm) {
  if (Array.isArray(arm)) return arm;
  if (arm && Array.isArray(arm.private_receipts)) return arm.private_receipts;
  if (arm && Array.isArray(arm.receipts)) return arm.receipts;
  return null;
}

export function reconcileBatchCost(input = {}) {
  const reasons = [];
  const fictional = input?.fictional === true;
  if (fictional) reasons.push('evidência fictícia não concilia o custo real');
  const expected = input?.expectedCaseIds ?? input?.expected_case_ids
    ?? (Array.isArray(input?.corpus?.cases) ? input.corpus.cases.map((c) => c?.id) : null);
  const armsInput = input?.arms ?? {
    base: input?.base_receipts ?? input?.base,
    candidate: input?.candidate_receipts ?? input?.candidate,
  };

  if (!Array.isArray(expected) || expected.length !== EXPECTED_PAIRS
      || new Set(expected).size !== EXPECTED_PAIRS
      || expected.some((id) => typeof id !== 'string' || !id)) {
    reasons.push(`expected_case_ids deve listar os ${EXPECTED_PAIRS} ids distintos do corpus`);
  }
  const expectedSet = new Set(Array.isArray(expected) ? expected : []);

  const seenRequestIds = new Set();
  const summary = {};
  const revisions = {};

  for (const armName of ['base', 'candidate']) {
    const receipts = armReceipts(armsInput?.[armName]);
    const maxPerCase = armName === 'candidate' ? 2 : 1;
    const byCase = new Map();
    let rewrites = 0;
    let initialCount = 0;
    if (!receipts) {
      reasons.push(`braço ${armName} sem private_receipts`);
      summary[armName] = { receipts: 0, initial: 0, rewrites: 0, missing_cases: [...expectedSet] };
      continue;
    }
    receipts.forEach((r, i) => {
      const label = `${armName} recibo ${i + 1}`;
      if (!r || typeof r !== 'object' || Array.isArray(r)) {
        reasons.push(`${label}: não é um objeto de metadados`);
        return;
      }
      for (const field of Object.keys(r)) {
        if (!ALLOWED_FIELDS.has(field)) {
          reasons.push(`${label}: campo fora da allowlist de metadados: ${field} (resposta/credencial não entram)`);
        }
      }
      const caseId = r.case_id ?? r.id;
      if (!caseId || typeof caseId !== 'string') {
        reasons.push(`${label}: sem case_id`);
      } else if (!expectedSet.has(caseId)) {
        reasons.push(`${label}: caso fora do corpus de ${EXPECTED_PAIRS}: ${caseId}`);
      } else {
        const attempts = byCase.get(caseId) ?? [];
        if (r.attempt === 'rewrite' && !attempts.includes('initial')) {
          reasons.push(`${label}: reescrita sem inicial anterior`);
        }
        attempts.push(r.attempt);
        byCase.set(caseId, attempts);
      }
      if (!['initial', 'rewrite'].includes(r.attempt)) {
        reasons.push(`${label}: attempt explícito (initial/rewrite) ausente ou inválido`);
      }
      if (r.attempt === 'rewrite' && armName === 'base') {
        reasons.push(`${label}: reescrita só existe na candidata`);
      }
      if (typeof r.request_id !== 'string' || !r.request_id.trim() || !r.request_id.isWellFormed()) {
        reasons.push(`${label}: sem request_id`);
      } else if (seenRequestIds.has(r.request_id)) {
        reasons.push(`${label}: request_id repetido no lote (não prova chamadas distintas)`);
      } else {
        seenRequestIds.add(r.request_id);
      }
      if (r.model !== EXPECTED_MODEL) reasons.push(`${label}: rota/modelo fixado não confere`);
      if (!Number.isInteger(r.status)) {
        reasons.push(`${label}: status HTTP explícito ausente ou inválido`);
      } else if (r.status < 200 || r.status >= 300) {
        reasons.push(`${label}: status ${r.status} reprova (401/402/403/429 ou outro não-2xx)`);
      }
      if (!('cost_signal' in r) || r.cost_signal === null || r.cost_signal === undefined) {
        reasons.push(`${label}: custo ausente reprova (não inferir zero de campo que não apareceu)`);
      } else if (!isExplicitZero(r.cost_signal)) {
        reasons.push(`${label}: cost_signal diferente de zero`);
      }
      if (typeof r.revision !== 'string' || !r.revision.trim() || !r.revision.isWellFormed()) {
        reasons.push(`${label}: revision ausente ou inválida`);
      } else if (revisions[armName] && revisions[armName] !== r.revision) {
        reasons.push(`${label}: revisão misturada dentro do braço ${armName}`);
      } else {
        revisions[armName] = r.revision;
      }
    });

    const missing = [...expectedSet].filter((id) => !byCase.get(id)?.includes('initial'));
    for (const [caseId, attempts] of byCase) {
      const count = attempts.length;
      const initials = attempts.filter((a) => a === 'initial').length;
      if (initials === 1) initialCount += 1;
      if (initials > 1) reasons.push(`${armName} ${caseId}: mais de uma inicial`);
      if (count > maxPerCase) {
        reasons.push(armName === 'candidate'
          ? `candidate ${caseId}: ${count} recibos (máx. 1 inicial + 1 reescrita)`
          : `base ${caseId}: ${count} recibos (só 1 inicial, sem reescrita)`);
      }
      if (armName === 'candidate') rewrites += attempts.filter((a) => a === 'rewrite').length;
    }
    if (missing.length) {
      reasons.push(`${armName}: faltam chamadas iniciais de ${missing.length} caso(s): ${missing.join(', ')}`);
    }
    summary[armName] = {
      revision: revisions[armName] ?? null,
      receipts: receipts.length,
      initial: initialCount,
      rewrites,
      missing_cases: missing,
    };
  }

  if (revisions.base && revisions.candidate && revisions.base === revisions.candidate) {
    reasons.push('mesma revisão nos dois braços (base e candidata são revisões distintas)');
  }

  const complete = reasons.length === 0;
  if (complete) {
    for (const arm of ['base', 'candidate']) {
      summary[arm].receipt_set_id = batchReceiptSetId(arm, armReceipts(armsInput[arm]));
    }
  }
  return {
    ...(fictional ? { fictional: true } : {}),
    reconciled: complete,
    verdict: complete
      ? 'lote conciliado: 56 iniciais completas, reescritas dentro do teto, custo total zero explícito'
      : 'lote não conciliado: não fechar custo nem liberar parecer sem resolver as razões',
    reasons,
    summary: {
      ...summary,
      expected_pairs: EXPECTED_PAIRS,
      expected_initial_calls: EXPECTED_PAIRS * 2,
      total_receipts: (summary.base?.receipts ?? 0) + (summary.candidate?.receipts ?? 0),
      total_cost: complete ? 0 : null,
      cost_zero_explicit: complete,
    },
  };
}

export function fictionalBatchReceipts(corpus) {
  const cases = Array.isArray(corpus?.cases) ? corpus.cases : [];
  const receipt = (arm, c, n) => ({
    case_id: c.id,
    revision: arm === 'base' ? 'ficticia-base' : 'ficticia-candidata',
    request_id: `req-ficticio-${arm}-${n}`,
    model: EXPECTED_MODEL,
    status: 200,
    cost_signal: 0,
    attempt: 'initial',
  });
  return {
    fictional: true,
    arms: {
      base: { private_receipts: cases.map((c, i) => receipt('base', c, i + 1)) },
      candidate: {
        private_receipts: [
          ...cases.map((c, i) => receipt('candidate', c, i + 1)),
          // Duas reescritas fictícias, dentro do teto de uma por caso.
          ...cases.slice(0, 2).map((c, i) => ({
            ...receipt('candidate', c, 100 + i), attempt: 'rewrite',
          })),
        ],
      },
    },
    expected_case_ids: cases.map((c) => c.id),
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [arg, corpusArg] = process.argv.slice(2);
  if (!arg) {
    console.error('uso: node scripts/probes/c5_batch_cost.mjs lote.json [corpus.json] | --fictional');
    process.exit(2);
  }
  const corpus = JSON.parse(readFileSync(
    corpusArg ?? new URL('../../tests/fixtures/c5_blind/corpus.json', import.meta.url),
    'utf8',
  ));
  let input;
  try {
    input = arg === '--fictional'
      ? fictionalBatchReceipts(corpus)
      : { ...parseReceiptInput(readFileSync(arg, 'utf8')), expected_case_ids: corpus.cases.map((c) => c.id) };
  } catch (error) {
    console.log(JSON.stringify({
      reconciled: false,
      verdict: 'lote não conciliado',
      reasons: [receiptInputFailure(error)],
      summary: null,
    }, null, 2));
    process.exit(1);
  }
  const result = reconcileBatchCost(input);
  console.log(JSON.stringify(arg === '--fictional'
    ? { ...result, verdict: 'smoke fictício: não fecha custo real' }
    : result, null, 2));
  process.exit(result.reconciled ? 0 : 1);
}
