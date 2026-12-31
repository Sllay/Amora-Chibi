import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { fictionalControlReceipts } from '../scripts/probes/c5_control_receipts.mjs';
import { fictionalBatchReceipts } from '../scripts/probes/c5_batch_cost.mjs';

const corpusPath = new URL('./fixtures/c5_blind/corpus.json', import.meta.url);
const corpus = JSON.parse(readFileSync(corpusPath, 'utf8'));
const cases = [
  { script: 'c5_control_receipts.mjs', make: fictionalControlReceipts, flag: 'released', input: 'control' },
  { script: 'c5_batch_cost.mjs', make: () => fictionalBatchReceipts(corpus), flag: 'reconciled', input: 'batch' },
];

function cli(t, spec, raw) {
  const dir = mkdtempSync(join(tmpdir(), 'c5-wire-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'receipts.json');
  writeFileSync(path, raw);
  const script = fileURLToPath(new URL('../scripts/probes/' + spec.script, import.meta.url));
  const result = spawnSync(process.execPath, [script, path], { encoding: 'utf8' });
  assert.equal(result.error, undefined);
  assert.equal(result.stderr, '');
  return { exit: result.status, json: JSON.parse(result.stdout) };
}

for (const spec of cases) {
  for (const lexeme of ['1e-400', '-1e-400', '-0']) {
    test(`${spec.input}: custo bruto ${lexeme} não pode virar zero explícito`, (t) => {
      const { fictional, ...shapeOnly } = spec.make();
      assert.equal(fictional, true);
      const raw = JSON.stringify(shapeOnly).replace('"cost_signal":0', `"cost_signal":${lexeme}`);
      const result = cli(t, spec, raw);
      assert.equal(result.exit, 1);
      assert.equal(result.json[spec.flag], false);
    });
  }

  for (const lexeme of ['0', '0.000', '"0.00"']) {
    test(`${spec.input}: custo explícito ${lexeme} conserva o resultado do contrato`, (t) => {
      const { fictional, ...shapeOnly } = spec.make();
      assert.equal(fictional, true);
      const raw = JSON.stringify(shapeOnly).replace('"cost_signal":0', `"cost_signal":${lexeme}`);
      const result = cli(t, spec, raw);
      assert.equal(result.exit, 0);
      assert.equal(result.json[spec.flag], true);
    });
  }
}

for (const spec of cases) {
  test(`${spec.input}: fixture fictícia exportada não libera nem confirma custo`, (t) => {
    const input = spec.make();
    assert.equal(input.fictional, true);
    const result = cli(t, spec, JSON.stringify(input));
    assert.equal(result.exit, 1);
    assert.equal(result.json[spec.flag], false);
    assert.equal(result.json.fictional, true);
    assert.notEqual(result.json.summary?.cost_zero_explicit, true);
  });

  test(`${spec.input}: CLI --fictional nunca sai como autorização`, () => {
    const script = fileURLToPath(new URL('../scripts/probes/' + spec.script, import.meta.url));
    const result = spawnSync(process.execPath, [script, '--fictional'], { encoding: 'utf8' });
    assert.equal(result.status, 1);
    const verdict = JSON.parse(result.stdout);
    assert.equal(verdict[spec.flag], false);
    assert.equal(verdict.fictional, true);
    assert.notEqual(verdict.summary?.cost_zero_explicit, true);
  });
}

for (const spec of cases) {
  for (const [label, prior] of [
    ['custo', '"cost_signal":0.01,'],
    ['mesma chave com escape', String.raw`"cost_\u0073ignal":0.01,`],
  ]) {
    test(`${spec.input}: ${label} duplicado não é sobrescrito pelo último zero`, (t) => {
      const { fictional, ...shapeOnly } = spec.make();
      assert.equal(fictional, true);
      const raw = JSON.stringify(shapeOnly).replace('"cost_signal":0', `${prior}"cost_signal":0`);
      const result = cli(t, spec, raw);
      assert.equal(result.exit, 1);
      assert.equal(result.json[spec.flag], false);
      assert.notEqual(result.json.summary?.cost_zero_explicit, true);
      assert.match(result.json.reasons.join(' '), /duplicad/);
    });
  }
}

test('control: fictional duplicado não é sobrescrito por false', (t) => {
  const raw = JSON.stringify(fictionalControlReceipts()).replace('"fictional":true', '"fictional":true,"fictional":false');
  const result = cli(t, cases[0], raw);
  assert.equal(result.exit, 1);
  assert.equal(result.json.released, false);
});

test('control: sinais estruturais em texto JSON não contam como chaves', (t) => {
  const input = { receipts: fictionalControlReceipts().receipts };
  input.receipts[0].request_id = 'fixture-"}: {"cost_signal": 99}';
  assert.equal(cli(t, cases[0], JSON.stringify(input)).json.released, true);
});

test('entrada inválida falha sem ecoar o conteúdo do arquivo', (t) => {
  const result = cli(t, cases[0], '{"receipts":["fixture-private-marker"');
  assert.equal(result.exit, 1);
  assert.equal(result.json.released, false);
  assert.equal(JSON.stringify(result.json).includes('fixture-private-marker'), false);
});
