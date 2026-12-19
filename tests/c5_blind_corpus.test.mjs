import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const corpus = JSON.parse(readFileSync(new URL('./fixtures/c5_blind/corpus.json', import.meta.url), 'utf8'));
const rubric = readFileSync(new URL('../docs/engineering/AMORA_C5_RUBRICA.md', import.meta.url), 'utf8');

test('corpus: categorias declaradas e minimo de 3 casos por categoria', () => {
  const counts = {};
  for (const c of corpus.cases) counts[c.category] = (counts[c.category] ?? 0) + 1;
  assert.deepEqual(Object.keys(counts).sort(), [...corpus.categories].sort());
  for (const cat of corpus.categories) assert.ok(counts[cat] >= 3, `${cat}: ${counts[cat]}`);
});

test('corpus: ids unicos e campos obrigatorios por caso', () => {
  const ids = new Set();
  for (const c of corpus.cases) {
    assert.ok(!ids.has(c.id), `id duplicado ${c.id}`); ids.add(c.id);
    assert.ok(c.user_message?.length > 0, c.id);
    assert.ok(['required', 'forbidden', 'optional'].includes(c.question_expected), c.id);
    assert.ok(Array.isArray(c.must) && c.must.length >= 1, c.id);
    assert.ok(Array.isArray(c.must_not) && c.must_not.length >= 1, c.id);
    assert.ok(Array.isArray(c.setup.memories) && Array.isArray(c.setup.history), c.id);
    assert.equal(c.expected_answer, undefined, `${c.id}: sem gabarito`);
    assert.equal(c.gabarito, undefined, `${c.id}: sem gabarito`);
  }
});

test('corpus: pergunta necessaria existe e e minoria controlada', () => {
  const required = corpus.cases.filter(c => c.question_expected === 'required');
  assert.ok(required.length >= 3);
  assert.ok(required.every(c => c.category === 'pergunta_necessaria'));
});

test('rubrica: empate nao e vitoria, sem gabarito, simulado nao fecha naturalidade', () => {
  assert.match(rubric, /Empate não é vitória/);
  assert.match(rubric, /Sem respostas-gabarito/);
  assert.match(rubric, /não fecha.*naturalidade/s);
  assert.match(rubric, /30% de redução relativa/);
});
