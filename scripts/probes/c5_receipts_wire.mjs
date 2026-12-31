import { createHash } from 'node:crypto';

// Check the original JSON cost token before Number rounding can hide a charge.
const DECIMAL_ZERO = /^0(?:\.0+)?$/u;

class DuplicateReceiptField extends Error {}

function rejectDuplicateFields(raw) {
  // The built-in parser has already validated the grammar. Read only
  // strings and structural characters; the string before ':' is a key.
  const stack = [];
  let previousString;
  for (const [token] of raw.matchAll(/"(?:[^"\\]|\\[\s\S])*"|[{}\[\]:]/gu)) {
    if (token === '{') stack.push(new Set());
    else if (token === '[') stack.push(null);
    else if (token === '}' || token === ']') stack.pop();
    else if (token === ':') {
      const key = JSON.parse(previousString);
      const fields = stack.at(-1);
      if (fields.has(key)) throw new DuplicateReceiptField();
      fields.add(key);
    } else previousString = token;
  }
}

export function receiptInputFailure(error, subject = 'recibos') {
  return error instanceof DuplicateReceiptField
    ? `JSON de ${subject} com campos duplicados; não conciliar`
    : `arquivo JSON de ${subject} inválido ou indisponível; não conciliar`;
}

export function parseReceiptInput(raw, zeroProofFields = ['cost_signal']) {
  const exactZero = new Set(zeroProofFields);
  const data = JSON.parse(raw, (key, value, context) => {
    if (!exactZero.has(key) || value !== 0) return value;
    // JSON.parse may round e.g. 1e-400 to 0. Runtimes without source access
    // cannot verify a numeric zero from a file; leave that signal unknown.
    const token = context?.source;
    return typeof token === 'string' && DECIMAL_ZERO.test(token) ? 0 : token ?? null;
  });
  rejectDuplicateFields(raw);
  return data;
}

export function isExplicitZero(value) {
  return Object.is(value, 0) || value === 'zero'
    || (typeof value === 'string' && DECIMAL_ZERO.test(value));
}


// Internal correlation only: the digest is not a proof of zero cost.
// Include arm and attempt so a later run with the same revisions cannot
// reuse an earlier reconciliation.
export function batchReceiptSetId(arm, receipts) {
  const hash = createHash('sha256').update('amora-c5-batch-receipts-v1\0');
  const add = (text) => {
    if (typeof text !== 'string' || !text.isWellFormed()) throw new Error('metadado de recibo inválido');
    const bytes = Buffer.from(text, 'utf8');
    hash.update(`${bytes.length}:`).update(bytes);
  };
  add(arm);
  const ordered = [...receipts].sort((a, b) => Buffer.compare(Buffer.from(a.request_id), Buffer.from(b.request_id)));
  for (const receipt of ordered) {
    for (const text of [receipt.request_id, receipt.case_id ?? receipt.id, receipt.attempt,
      receipt.revision, receipt.model, String(receipt.status)]) add(text);
  }
  return hash.digest('hex');
}
