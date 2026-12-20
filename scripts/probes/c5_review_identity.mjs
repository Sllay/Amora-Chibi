import { createHash } from 'node:crypto';

const FIELDS = ['id', 'input', 'A', 'B'];

function framedHash(domain) {
  const hash = createHash('sha256').update(domain);
  return {
    add(value) {
      if (typeof value !== 'string' || !value.isWellFormed()) throw new Error('texto inválido na revisão C5');
      const bytes = Buffer.from(value, 'utf8');
      hash.update(`${bytes.length}:`).update(bytes);
    },
    finish: () => hash.digest('hex'),
  };
}

export function isReviewPairSetId(value) {
  return typeof value === 'string' && /^[a-f0-9]{64}$/u.test(value);
}

// Frame the exact UTF-8 text that is evaluated, including context and rules.
// The private A/B labels, withheld memories and answer hints are not input.
export function reviewPairSetId(pairs, cases) {
  const { add, finish } = framedHash('amora-c5-review-workbook-v2\0');
  const byId = new Map(cases.map((c) => [c.id, c]));
  const ordered = [...pairs].sort((a, b) => Buffer.compare(Buffer.from(a.id), Buffer.from(b.id)));
  for (const pair of ordered) {
    const c = byId.get(pair.id);
    if (!c || c.user_message !== pair.input) throw new Error('contexto do corpus não corresponde ao par');
    for (const field of FIELDS) add(pair[field]);
    add(c.category);
    const history = c.setup?.history ?? [];
    add(String(history.length));
    for (const entry of history) {
      add(entry.role);
      add(entry.text);
    }
    for (const list of [c.setup?.memories ?? [], c.must_not ?? []]) {
      add(String(list.length));
      for (const text of list) add(text);
    }
  }
  return finish();
}


// Private: never include this value in the blind workbook or vote form.
export function reviewKeyId(pairSetId, corpusSha256, labels, identicalPairs = []) {
  const { add, finish } = framedHash('amora-c5-review-key-v1\0');
  add(pairSetId);
  add(corpusSha256);
  for (const row of [...labels].sort((a, b) => Buffer.compare(Buffer.from(a.case_id), Buffer.from(b.case_id)))) {
    add(row.case_id);
    add(row.A);
    add(row.B);
  }
  if (identicalPairs.length) {
    add('identical-pairs');
    add(String(identicalPairs.length));
    for (const id of [...identicalPairs].sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)))) add(id);
  }
  return finish();
}
