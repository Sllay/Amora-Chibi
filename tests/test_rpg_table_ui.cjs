// Run with playwright-core and a locally installed Chromium:
// AMORA_RPG_TEST_CHROMIUM=/path/to/chromium node tests/test_rpg_table_ui.cjs
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');
const { createServer } = require('node:http');
const { readFile } = require('node:fs/promises');
const { extname, resolve } = require('node:path');
const { chromium } = require('playwright-core');

const root = resolve(__dirname, '../web');
const types = { '.html': 'text/html', '.css': 'text/css', '.mjs': 'text/javascript', '.svg': 'image/svg+xml' };
const prefix = '/v1/operator/rpg-pilot/v1/table';
const sample = 'Mestre: a casa fica perto da floresta e longe do trabalho.';
const credential = 'browser.v3.' + Buffer.from(`operator:${Math.floor(Date.now() / 1000) + 600}:${'a'.repeat(32)}`).toString('base64url') + '.' + 'b'.repeat(64);

const campaigns = new Map();
const requests = [];
const archives = new Map();
let wrongExport = false;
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
  if (/^\/web\/(?:rpg-media\/)?[a-z0-9._-]+$/i.test(path)) {
    try {
      const file = await readFile(resolve(root, path.slice('/web/'.length)));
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
    const world = { preset: input.world_preset ?? null, tone: '', history: '', rules: [], scenes: [], active_scene_id: null };
    const campaign = { id: randomUUID(), name: input.name, characters: [], places: [], links: [], transcript: [], world };
    if (input.world_preset === 'cidade') {
      const home = { ...place('Casa de teste'), kind: 'house', asset_key: 'house-01' };
      const forest = { ...place('Floresta de teste'), kind: 'forest', asset_key: 'forest-02' };
      const scene = { id: randomUUID(), name: 'Em casa', location_id: home.id };
      campaign.places.push(home, forest);
      world.scenes.push(scene);
      world.active_scene_id = scene.id;
      campaign.characters.push({ id: randomUUID(), name: 'Lucas', control: 'ai', scope: 'global',
        template: 'lucas', location_id: home.id, reference: 'PRIVATE_FIXTURE_REFERENCE' });
    }
    campaigns.set(campaign.id, campaign);
    reply(200, { campaign });
  } else if (campaigns.has(id)) {
    const campaign = campaigns.get(id);
    if (req.method === 'DELETE') { campaigns.delete(id); reply(200, { deleted: true }); return; }
    if (action === 'export') {
      reply(200, { schema_version: 1, campaign: { id: wrongExport ? randomUUID() : id, name: campaign.name },
        characters: campaign.characters.map(({ id, name }) => ({ id, name })),
        places: campaign.places.map(({ id, name }) => ({ id, name })), scenes: campaign.world.scenes,
        transcript: [...(archives.get(id) ?? []), ...campaign.transcript] });
      return;
    }
    if (action === 'world') Object.assign(campaign.world, input);
    if (action === 'scenes') {
      const scene = { id: randomUUID(), name: input.name, location_id: input.location_id };
      campaign.world.scenes.push(scene);
      if (input.activate) campaign.world.active_scene_id = scene.id;
    }
    if (action === 'active-scene') campaign.world.active_scene_id = input.scene_id;
    if (action === 'characters') {
      const pinned = campaign.world.scenes.find(item => item.id === input.scene_id);
      const data = pinned ? { ...input, location_id: pinned.location_id } : input;
      if (req.method === 'PUT') Object.assign(campaign.characters.find(row => row.id === actorId), data);
      else campaign.characters.push({ id: randomUUID(), ...data, reference: 'Referência pública de teste.' });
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
        ...(campaign.world.active_scene_id ? { scene_id: campaign.world.active_scene_id } : {}),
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
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 }, reducedMotion: 'reduce', acceptDownloads: true });
    const errors = [];
    page.on('pageerror', erro => errors.push(erro.message));
    await page.goto(base + '/web/rpg-table');
    await page.getByRole('heading', { name: 'Desbloqueie sua mesa' }).waitFor();
    assert.equal(requests.length, 0);
    await page.evaluate(value => localStorage.setItem('amora.web.operator.v1', value), credential);
    await page.getByRole('button', { name: 'Já desbloqueei' }).click();
    await page.getByLabel('Nome da nova campanha').fill('As luzes da estação');
    await page.getByLabel(/Começar com a cidade/).uncheck();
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
    assert.equal(await page.locator('.message.actor img[src=x]').count(), 0);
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
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.evaluate(() => {
      window.rollOrder = [];
      new MutationObserver(group => {
        for (const mutation of group) {
          if (mutation.target.dataset.reveal === 'current') {
            const name = mutation.target.querySelector('strong').textContent;
            if (window.rollOrder.at(-1) !== name) window.rollOrder.push(name);
            if (document.querySelectorAll('[data-reveal=current]').length !== 1) throw Error('More than one focused balloon');
          }
        }
      }).observe(document.getElementById('transcript'), { subtree: true, attributes: true, attributeFilter: ['data-reveal'] });
    });
    await continued.click();
    await page.waitForFunction(() => {
      const row = document.querySelector('.message[data-reveal=current]');
      const typed = row?.querySelector('.typing-text').textContent.length;
      const full = row?.querySelector('.typing-full').textContent.length;
      return typed > 0 && typed < full;
    });
    await page.getByLabel('Escreva seu turno').focus();
    await page.locator('.message[data-reveal]').last().waitFor({ state: 'detached' });
    assert.equal(await page.getByLabel('Escreva seu turno').evaluate(node => node === document.activeElement), true);
    assert.deepEqual(await page.evaluate(() => window.rollOrder), ['Mestre', 'Amora', 'King']);
    assert.equal(await page.getByRole('button', { name: 'Mostrar todas as falas agora' }).isVisible(), false);
    await page.locator('.message.actor').filter({ hasText: 'King' })
      .getByText('Eu escuto o barulho da estação.', { exact: true }).waitFor();
    await page.locator('.message.master[data-origin=director]')
      .getByText('Narração automática', { exact: true }).waitFor();
    await page.getByRole('button', {name: 'Rodar automático'}).click();
    await page.getByText('Amora: A resposta saiu da perspectiva do personagem e não entrou na crônica.', { exact: true }).waitFor();
    await page.emulateMedia({ reducedMotion: 'reduce' });
    assert.equal(await page.locator('[data-reveal]').count(), 0);

    const first = [...campaigns.values()][0];
    archives.set(first.id, Array.from({ length: 190 }, (_, i) => ({ id: randomUUID(), kind: 'dialogue', text: `Registro arquivado ${i}` })));
    await page.getByLabel('Nome da nova campanha').fill('Cidade & teste');
    await page.getByRole('button', { name: 'Criar campanha' }).click();
    await page.getByRole('heading', { name: 'Cidade & teste' }).waitFor();
    const city = [...campaigns.values()][1];
    assert.equal(city.world.preset, 'cidade');
    const [home, forest] = city.places;
    const houseScene = city.world.active_scene_id;
    await page.locator('#scene-backdrop[src="/web/rpg-media/house-01.svg"]:not([hidden])').waitFor();
    const portrait = page.locator('#cast img[src="/web/rpg-media/avatar-lucas.svg"]');
    await portrait.waitFor();
    assert.equal(await portrait.evaluate(node => node.complete && node.naturalWidth > 0), true);
    await page.getByText('História e regras do mundo', { exact: true }).click();
    await page.getByLabel('Tom da história').fill('Cotidiano e humor');
    await page.getByLabel('História do mundo').fill('O povoado cresceu ao redor de uma feira.');
    await page.getByLabel('Regras do mundo').fill('Sem magia por padrão.\nO mestre não escolhe ações dos personagens.');
    await page.getByRole('button', { name: 'Salvar mundo' }).click();
    await page.getByText('História, regras e tom do mundo atualizados.').waitFor();
    assert.equal(city.world.tone, 'Cotidiano e humor');
    assert.equal(city.world.rules.length, 2);
    await page.getByLabel('Escreva seu turno').fill('A loja da esquina abre cedo.');
    await page.getByRole('button', { name: 'Enviar turno' }).click();
    await page.locator('.message-content').getByText('A loja da esquina abre cedo.').waitFor();
    await page.getByLabel(/Autorizar o provedor/).check();
    await page.getByText('Nova cena', { exact: true }).click();
    await page.getByLabel('Nome da cena').fill('Trilha da feira');
    await page.getByLabel('Onde acontece?').selectOption(forest.id);
    await page.getByRole('button', { name: 'Abrir nova cena' }).click();
    await page.getByRole('heading', { name: 'Crônica · Trilha da feira' }).waitFor();
    assert.equal(await page.getByLabel(/Autorizar o provedor/).isChecked(), false);
    await page.locator('#scene-backdrop[src="/web/rpg-media/forest-02.svg"]:not([hidden])').waitFor();
    await page.getByRole('button', { name: 'Trazer Lucas para a cena atual' }).click();
    await page.getByText('Lucas está nesta cena.').waitFor();
    assert.equal(city.characters[0].location_id, forest.id);
    await page.getByText('Adicionar personagem', { exact: true }).click();
    await page.getByLabel('Nome', { exact: true }).fill('Guia da trilha');
    await page.getByLabel('Onde participa?').selectOption('scene');
    await page.getByRole('button', { name: 'Salvar ficha' }).click();
    await page.getByRole('heading', { name: 'Guia da trilha' }).waitFor();
    assert.equal(city.characters[1].scene_id, city.world.active_scene_id);
    await page.getByLabel('Cena atual').selectOption(houseScene);
    await page.getByRole('heading', { name: 'Crônica · Em casa' }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Falar como Guia da trilha' }).isDisabled(), true);

    const exportButton = page.getByRole('button', { name: 'Baixar histórico (JSON)' });
    const [cityDownload] = await Promise.all([page.waitForEvent('download'), exportButton.click()]);
    const cityFile = JSON.parse(await readFile(await cityDownload.path(), 'utf8'));
    assert.equal(cityDownload.suggestedFilename(), 'amora-cidade-teste.json');
    assert.equal(cityFile.campaign.id, city.id);
    assert.equal(cityFile.scenes.length, 2);
    assert.equal(cityFile.transcript[0].text, 'A loja da esquina abre cedo.');
    assert.equal(JSON.stringify(cityFile).includes('PRIVATE_FIXTURE_REFERENCE'), false);
    await page.getByRole('button', { name: /As luzes da estação/ }).click();
    await page.getByRole('heading', { name: 'As luzes da estação' }).waitFor();
    const [download] = await Promise.all([page.waitForEvent('download'), exportButton.click()]);
    const history = JSON.parse(await readFile(await download.path(), 'utf8'));
    assert.equal(history.campaign.id, first.id);
    assert.equal(history.transcript.length, 195);
    assert.equal(history.transcript[0].text, 'Registro arquivado 0');
    assert.equal(history.transcript.at(-1).text, 'Eu escuto o barulho da estação.');
    assert.doesNotMatch(JSON.stringify(history), /PRIVATE_FIXTURE_REFERENCE|A loja da esquina|browser[.]v3[.]/);
    wrongExport = true;
    await exportButton.click();
    await page.getByText(/O histórico retornado não corresponde/).waitFor();
    wrongExport = false;
    assert.deepEqual(requests.filter(row => row[3] === 'export').map(row => [row[0], row[2]]),
      [['GET', city.id], ['GET', first.id], ['GET', first.id]]);

    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    const body = await page.evaluate(() => JSON.stringify(localStorage));
    assert.equal(body.includes('biblioteca'), false);
    assert.equal(body.includes('As luzes'), false);
    await page.getByText('Identificadores da mesa', { exact: true }).click();
    await page.getByRole('button', { name: 'Apagar campanha', exact: true }).click();
    assert.equal(campaigns.size, 2);
    await page.getByRole('button', { name: 'Confirmar exclusão' }).click();
    await page.getByRole('heading', { name: 'Dê vida à sua campanha' }).waitFor();
    assert.equal(campaigns.size, 1);
    assert.ok(campaigns.has(city.id));
    assert.deepEqual(errors, []);
    console.log('Chromium: gate, crônica, consentimento por cena, elenco local e global, mundo, efeitos em fila, mídia, exportação completa e isolada, celular e exclusão passaram.');
  } finally {
    if (browser) await browser.close();
    server.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
