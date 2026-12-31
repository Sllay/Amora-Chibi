// Amora C5 — conciliação offline dos recibos do par de controle
// (lote c5/uriel-recibos).
//
// Antes de liberar os 28 pares reais, o operador confere em leitura os DOIS
// recibos do caso de controle (um por revisão, mesmo caso, mesmo modelo).
// Este módulo só recebe metadados e devolve um parecer de liberação: não
// chama provedor, não lê credencial, não vê resposta nem chave A/B.
//
// Regras (docs/engineering/AMORA_ETAPA_1_C5_STATUS.md, "Admissão da rodada
// real" / "Retomada 19/12"):
// - padrão: exatamente dois recibos distintos, um de cada revisão, mesmo caso;
// - modo explicitamente autorizado: os dois iniciais e, se necessária,
//   uma única reescrita candidata (terceiro recibo, mesma revisão/caso);
// - mesmo modelo nos dois (troca de modelo reprova);
// - request_id presente e distinto (repetido reprova: não prova duas
//   chamadas);
// - custo zero EXPLÍCITO nos dois: campo de custo ausente reprova (não
//   inferir custo zero porque o campo não apareceu), custo diferente de
//   zero reprova;
// - status de erro reprova (401/402/403/429 e qualquer outro não-2xx);
// - recibo com campo fora da allowlist reprova (resposta, texto, chave ou
//   credencial nunca entram nesta conciliação).
//
// Uso CLI:
//   node scripts/probes/c5_control_receipts.mjs recibos.json
//   node scripts/probes/c5_control_receipts.mjs --fictional
//
// recibos.json: { "receipts": [ { "case_id": "casual-01",
//   "revision": "540c8b8", "model": "qwen/qwen4-35b-a3b-uncensored",
//   "request_id": "...", "cost_signal": 0, "status": 200 }, { ... } ],
//   "expected_case_ids": ["casual-01", ...] }   // opcional: os 28 do corpus
// Saída: parecer JSON; exit 0 só se liberar o lote, 1 se reprovar.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { isExplicitZero, parseReceiptInput, receiptInputFailure } from './c5_receipts_wire.mjs';

const ALLOWED_FIELDS = new Set([
  'case_id', 'id', 'revision', 'model', 'request_id', 'cost_signal', 'status', 'attempt',
]);
const EXPECTED_MODEL = 'qwen/qwen4-35b-a3b-uncensored';
const EXPECTED_PAIRS = 28;
const EXPECTED_INITIAL_CALLS = 56; // 28 pares x 2 revisões
const MAX_REWRITES = 28;

export function reconcileControlReceipts(input = {}) {
  if (input?.fictional === true) {
    return { ...verdict(false, ['evidência fictícia não libera o controle'], null), fictional: true };
  }
  const reasons = [];
  const receipts = Array.isArray(input)
    ? input
    : (input && Array.isArray(input.receipts) ? input.receipts : null);
  const expected = input?.expectedCaseIds
    ?? (input && Array.isArray(input.expected_case_ids) ? input.expected_case_ids : null);

  if (!receipts) {
    return verdict(false, ['entrada sem lista de recibos (receipts)'], null);
  }
  const rewriteAuthorized = input?.control_rewrite_authorized === true;
  if (receipts.length !== 2 && !(rewriteAuthorized && receipts.length === 3)) {
    reasons.push(`esperados exatamente 2 recibos de controle (3 só com reescrita candidata autorizada), vieram ${receipts.length}`);
  }
  if (input?.control_rewrite_authorized !== undefined && typeof input.control_rewrite_authorized !== 'boolean') {
    reasons.push('autorização explícita de reescrita do controle deve ser booleana');
  }

  const normalized = receipts.map((r, i) => {
    const label = `recibo ${i + 1}`;
    if (!r || typeof r !== 'object' || Array.isArray(r)) {
      reasons.push(`${label}: não é um objeto de metadados`);
      return null;
    }
    for (const field of Object.keys(r)) {
      if (!ALLOWED_FIELDS.has(field)) {
        reasons.push(`${label}: campo fora da allowlist de metadados: ${field} (resposta/chave/credencial não entram)`);
      }
    }
    const caseId = r.case_id ?? r.id;
    if (!caseId || typeof caseId !== 'string') reasons.push(`${label}: sem case_id`);
    if (!r.revision || typeof r.revision !== 'string') reasons.push(`${label}: sem revision`);
    if (!r.model || typeof r.model !== 'string') reasons.push(`${label}: sem model`);
    if (!r.request_id || typeof r.request_id !== 'string') reasons.push(`${label}: sem request_id`);
    if (!('cost_signal' in r) || r.cost_signal === null || r.cost_signal === undefined) {
      reasons.push(`${label}: custo ausente reprova (não inferir zero de campo que não apareceu)`);
    } else if (!isExplicitZero(r.cost_signal)) {
      reasons.push(`${label}: cost_signal diferente de zero`);
    }
    if (!Number.isInteger(r.status)) {
      reasons.push(`${label}: status HTTP explícito ausente ou inválido`);
    } else if (r.status < 200 || r.status >= 300) {
      reasons.push(`${label}: status ${r.status} reprova (401/402/403/429 ou outro não-2xx para o lote)`);
    }
    const allowedAttempt = rewriteAuthorized && receipts.length === 3 ? (i === 2 ? 'rewrite' : 'initial') : 'initial';
    if ((rewriteAuthorized && receipts.length === 3 && r.attempt !== allowedAttempt) ||
        (r.attempt !== undefined && r.attempt !== allowedAttempt)) reasons.push(`${label}: sequência de inicial/reescrita do controle inválida`);
    if (r.model !== EXPECTED_MODEL) reasons.push(`${label}: rota/modelo fixado não confere`);
    return { caseId, revision: r.revision, model: r.model, requestId: r.request_id };
  });

  const [a, b] = normalized;
  if (a && b) {
    if (a.caseId && b.caseId && a.caseId !== b.caseId) {
      reasons.push(`casos divergentes no controle: ${a.caseId} x ${b.caseId} (mesmo caso nas duas revisões)`);
    }
    if (a.revision && b.revision && a.revision === b.revision) {
      reasons.push(`mesma revisão nos dois recibos: ${a.revision} (um recibo de cada revisão)`);
    }
    if (a.model && b.model && a.model !== b.model) {
      reasons.push(`modelos divergentes: ${a.model} x ${b.model} (troca de modelo reprova)`);
    }
    if (a.requestId && b.requestId && a.requestId === b.requestId) {
      reasons.push(`request_id repetido (não prova duas chamadas distintas)`);
    }
  }

  if (rewriteAuthorized && receipts.length === 3) {
    const third = normalized[2];
    if (!a || !b || !third || a.caseId !== 'casual-01' || b.caseId !== a.caseId || third.caseId !== a.caseId
      || a.revision !== input.base_revision || b.revision !== input.candidate_revision || third.revision !== b.revision
      || new Set([a.requestId, b.requestId, third.requestId]).size !== 3) {
      reasons.push('reescrita de controle precisa ser da candidata, no mesmo caso, com recibo próprio e revisões ordenadas');
    }
  }

  if (expected !== null) {
    if (!Array.isArray(expected) || expected.length !== EXPECTED_PAIRS
        || new Set(expected).size !== EXPECTED_PAIRS
        || expected.some((id) => typeof id !== 'string' || !id)) {
      reasons.push(`expected_case_ids deve listar os ${EXPECTED_PAIRS} ids distintos do corpus`);
    } else if (a?.caseId && !expected.includes(a.caseId)) {
      reasons.push(`caso de controle fora do corpus de ${EXPECTED_PAIRS}: ${a.caseId}`);
    }
  }

  const summary = a && b && reasons.length === 0 ? {
    control_case_id: a.caseId,
    revisions: [a.revision, b.revision],
    model: a.model,
    control_receipts: receipts.length,
    ...(receipts.length === 3 ? { control_rewrite_authorized: true, candidate_control_rewrites: 1 } : {}),
    expected_pairs: EXPECTED_PAIRS,
    expected_initial_calls: EXPECTED_INITIAL_CALLS,
    max_rewrites: MAX_REWRITES,
    cost_zero_explicit: true,
  } : null;
  return verdict(reasons.length === 0, reasons, summary);
}

function verdict(released, reasons, summary) {
  return {
    released,
    verdict: released
      ? 'liberado: par de controle conciliado, pode rodar os 28 pares na mesma rota/modelo/carga'
      : 'reprovado: não liberar o lote; parar e conciliar recibo e atestado antes de qualquer chamada nova',
    reasons,
    summary,
  };
}

export function fictionalControlReceipts() {
  return {
    fictional: true,
    receipts: [
      {
        case_id: 'casual-01', revision: 'ficticia-base',
        model: 'qwen/qwen4-35b-a3b-uncensored',
        request_id: 'req-ficticio-1', cost_signal: 0, status: 200,
      },
      {
        case_id: 'casual-01', revision: 'ficticia-candidata',
        model: 'qwen/qwen4-35b-a3b-uncensored',
        request_id: 'req-ficticio-2', cost_signal: 0, status: 200,
      },
    ],
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const arg = process.argv[2];
  if (!arg) {
    console.error('uso: node scripts/probes/c5_control_receipts.mjs recibos.json | --fictional');
    process.exit(2);
  }
  let input;
  try {
    input = arg === '--fictional'
      ? fictionalControlReceipts()
      : parseReceiptInput(readFileSync(arg === '-' ? 0 : arg, 'utf8'));
  } catch (error) {
    console.log(JSON.stringify(verdict(false, [receiptInputFailure(error)], null), null, 2));
    process.exit(1);
  }
  const result = reconcileControlReceipts(input);
  console.log(JSON.stringify(arg === '--fictional'
    ? { ...result, verdict: 'smoke fictício: não libera chamadas' }
    : result, null, 2));
  process.exit(result.released ? 0 : 1);
}
