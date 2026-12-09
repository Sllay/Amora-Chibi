// Run with playwright-core and a locally installed Chromium:
// AMORA_RPG_TEST_CHROMIUM=/path/to/chromium node tests/test_rpg_table_ui.cjs
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { createServer } = require('node:http');
const { readFile } = require('node:fs/promises');
const { extname, resolve } = require('node:path');
const { chromium } = require('playwright-core');

const root = resolve(__dirname, '../web');
const types = { '.html': 'text/html', '.css': 'text/css', '.mjs': 'text/javascript' };
const prefix = '/v1/operator/rpg-pilot/v1/table';
const sample = 'Mestre: a casa fica perto da floresta e longe do trabalho.';
const credential = 'browser.v3.' + Buffer.from(`operator:${Math.floor(Date.now() / 1000) + 600}:${'a'.repeat(32)}`).toString('base64url') + '.' + 'b'.repeat(64);

const campaigns = new Map();
const requests = [];
const place = name => ({ id: randomUUID(), name });
const server = createServer(async (req, res) => {
  const reply = (status, body) => {
    res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
    res.end(JSON.stringify(body));
  };
  const path = new URL(req.url, 'http://localhost').pathname;
  if (path === '/web/rpg-table') {
    res.writeHead(303, { Location: '/web/rpg-table.html' }).end();
    return;
  }
  if (/^\/web\/[a-z0-9._-]+$/i.test(path)) {
    try {
      const file = await readFile(resolve(root, path.split('/').at(-1)));
      res.writeHead(200, { 'Content-Type': types[extname(path)] || 'text/plain',
        'Content-Security-Policy': "default-src 'self'; script-src 'self'; object-src 'none'; style-src 'self'; connect-src 'self'" });
      res.end(file);
    } catch { res.writeHead(404).end(); }
    return;
  }
  if (!path.startsWith(prefix) || req.headers.authorization !== 'Bearer ' + credential) {
    reply(401, {});
    return;
  }
  let input = '';
  for await (const chunk of req) input += chunk;
  input = input && JSON.parse(input);
  const [, route, id, action, actorId] = path.slice(prefix.length).split('/');
  requests.push([req.method, route, id, action, input]);
  if (route === 'reference') {
    reply(200, { references: [{ text: 'Havia uma biblioteca pública.' }], complete: true });
    return;
  }
  if (route !== 'campaigns') { reply(404, {}); return; }
  if (!id && req.method === 'GET') {
    reply(200, { campaigns: [...campaigns.values()].map(({ id, name }) => ({ id, name })) });
  } else if (!id && req.method === 'POST') {
    const campaign = { id: randomUUID(), name: input.name, characters: [], places: [], links: [], transcript: [] };
    campaigns.set(campaign.id, campaign);
    reply(200, { campaign });
  } else if (campaigns.has(id)) {
    const campaign = campaigns.get(id);
    if (req.method === 'DELETE') { campaigns.delete(id); reply(200, { deleted: true }); return; }
    if (action === 'characters') {
      if (req.method === 'PUT') Object.assign(campaign.characters.find(row => row.id === actorId), input);
      else campaign.characters.push({ id: randomUUID(), ...input, reference: 'Referência pública de teste.' });
    }
    if (action === 'turn') {
      assert.equal(typeof input.remote_processing_allowed, 'boolean');
      if (input.text === sample) {
        campaign.places.push(...['Casa', 'Floresta', 'Trabalho'].map(place));
        const [home, forest, work] = campaign.places;
        campaign.links.push({ source: home.id, target: forest.id, distance: 'near' }, { source: home.id, target: work.id, distance: 'far' });
      }
      if (input.text) campaign.transcript.push({
        id: randomUUID(), speaker_id: input.speaker_id, kind: input.kind, text: input.text, origin: "human",
      });
      const line = campaign.characters.find(row => row.control === 'ai' && row.id !== input.speaker_id);
      if (input.auto && input.remote_processing_allowed && line && !input.text) {
        if (campaign.transcript.some(row => row.text === 'Eu avanço.')) {
          reply(200, { campaign, warnings: ['RPG_ACTOR_INVALID_PERSPECTIVE'],
            actor_errors: [{ speaker_id: line.id, code: 'RPG_ACTOR_INVALID_PERSPECTIVE' }] });
          return;
        }
        assert.equal(input.scene_director, true);
        campaign.transcript.push({ id: randomUUID(), speaker_id: null, kind: 'direction', origin: 'director',
          text: 'A luz de emergência acende na estação.' });
        campaign.transcript.push({ id: randomUUID(), speaker_id: line.id, name: line.name, kind: 'action', text: 'Eu avanço.' });
        const king = campaign.characters.find(row => row.template === 'king' && row.control === 'ai');
        if (king) campaign.transcript.push({
          id: randomUUID(), speaker_id: king.id, name: king.name, kind: 'dialogue', text: 'Eu escuto o barulho da estação.',
        });
      }
      reply(200, { campaign, warnings: [] });
    } else reply(200, { campaign });
  } else reply(404, {});
});

async function run() {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({
      ...(process.env.AMORA_RPG_TEST_CHROMIUM ? { executablePath: process.env.AMORA_RPG_TEST_CHROMIUM } : {}),
      headless: true, args: ['--no-sandbox'],
    });
    const base = `http://127.0.0.1:${server.address().port}`;
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    const errors = [];
    page.on('pageerror', erro => errors.push(erro.message));
    await page.goto(base + '/web/rpg-table');
    await page.getByRole('heading', { name: 'Desbloqueie sua mesa' }).waitFor();
    assert.equal(requests.length, 0);
    await page.evaluate(value => localStorage.setItem('amora.web.operator.v1', value), credential);
    await page.getByRole('button', { name: 'Já desbloqueei' }).click();
    await page.getByLabel('Nome da nova campanha').fill('As luzes da estação');
    await page.getByRole('button', { name: 'Criar campanha' }).click();
    await page.getByRole('heading', { name: 'As luzes da estação' }).waitFor();

    await page.getByText('Adicionar personagem', { exact: true }).click();
    await page.getByLabel('Modelo da ficha').selectOption('amora');
    assert.equal(await page.locator('#character-name').inputValue(), 'Amora');
    await page.getByText('Consultar referências públicas', { exact: true }).click();
    await page.locator('#reference-topic').fill('biblioteca');
    await page.getByRole('button', { name: 'Consultar', exact: true }).click();
    await page.getByText('Havia uma biblioteca pública.', { exact: true }).waitFor();
    assert.equal(await page.locator('#character-history').inputValue(), '');
    await page.getByRole('button', { name: 'Inserir na história' }).click();
    assert.equal(await page.locator('#character-history').inputValue(), 'Havia uma biblioteca pública.');
    await page.getByRole('button', { name: 'Salvar ficha' }).click();
    await page.getByRole('heading', { name: 'Amora', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Editar ficha de Amora' }).click();
    await page.locator('#character-goal').fill('Encontrar a lanterna');
    await page.getByRole('button', { name: 'Salvar alterações' }).click();
    await page.getByText('Ver ficha', { exact: true }).click();
    await page.getByText('Encontrar a lanterna', { exact: true }).waitFor();

    const continued = page.getByRole('button', { name: 'Continuar com o elenco' });
    assert.equal(await continued.isEnabled(), false);
    await page.getByLabel('Escreva seu turno').fill(sample);
    await page.getByRole('button', { name: 'Enviar turno' }).click();
    const master = page.locator('.message.master');
    await master.getByText(sample, { exact: true }).waitFor();
    await master.getByText("Direção manual", { exact: true }).waitFor();
    await page.getByText('Casa · perto · Floresta').waitFor();
    await page.getByText('Casa · longe · Trabalho').waitFor();
    const map = page.getByRole('img', {name: /Mapa ilustrativo/ });
    assert.equal(await map.locator('line').count(), 2);

    const markup = '<img src=x onerror=alert(1)>';
    await page.getByRole('button', {name: 'Falar como Amora'}).click();
    await page.getByLabel('Escreva seu turno').fill(markup);
    await page.getByRole('button', { name: 'Enviar turno' }).click();
    const player = page.locator('.message.actor').getByText(markup, { exact: true });
    await player.waitFor();
    assert.equal(await page.locator('.message.actor img').count(), 0);
    const actorX = (await page.locator('.message.actor').first().boundingBox()).x;
    assert.equal(actorX < (await master.first().boundingBox()).x, true);

    await page.getByText('Adicionar personagem', { exact: true }).click();
    await page.getByLabel('Modelo da ficha').selectOption('king');
    assert.equal(await page.locator('#character-control').inputValue(), 'master');
    await page.getByRole('button', {name: 'Salvar ficha'}).click();
    await page.getByRole('button', {name: 'Editar ficha de King'}).click();
    await page.locator('#character-control').selectOption('ai');
    await page.getByRole('button', {name: 'Salvar alterações'}).click();
    await page.locator('#cast article').filter({has: page.getByRole('heading', {name: 'King', exact: true})})
      .getByText(/Automático/).waitFor();
    await page.getByLabel(/Autorizar o provedor/).check();
    await continued.click();
    await page.getByText('Eu avanço.', { exact: true }).waitFor();
    await page.locator('.message.actor').filter({ hasText: 'King' })
      .getByText('Eu escuto o barulho da estação.', { exact: true }).waitFor();
    await page.locator('.message.master[data-origin=director]')
      .getByText('Narração automática', { exact: true }).waitFor();
    await page.getByRole('button', {name: 'Rodar automático'}).click();
    await page.getByText('Amora: A resposta saiu da perspectiva do personagem e não entrou na crônica.', { exact: true }).waitFor();

    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    const body = await page.evaluate(() => JSON.stringify(localStorage));
    assert.equal(body.includes('biblioteca'), false);
    assert.equal(body.includes('As luzes'), false);
    await page.getByText('Identificadores da mesa', { exact: true }).click();
    await page.getByRole('button', { name: 'Apagar campanha', exact: true }).click();
    assert.equal(campaigns.size, 1);
    await page.getByRole('button', { name: 'Confirmar exclusão' }).click();
    await page.getByText('Nenhuma campanha aqui ainda.', { exact: false }).waitFor();
    assert.equal(campaigns.size, 0);
    assert.deepEqual(errors, []);
    console.log('Chromium: gate, campanha, ficha, referências, edição, chat, mapa, consentimento, erro explícito, celular e exclusão passaram.');
  } finally {
    if (browser) await browser.close();
    server.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
