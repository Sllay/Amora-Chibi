// Served by eval_continuity_browser.py against the real loopback Core.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const [origin, token, phase] = process.argv.slice(2);
const id = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0');
const campaign = id(41);
const actor = id(42);
const prefix = `${origin}/v1/continuity/campaigns`;
const auth = { Authorization: `Bearer ${token}` };
const story = id(71);
const amora = id(72);
const messenger = id(73);
const returned = id(75);
const storyRoot = `${prefix}/${story}`;
const storyEvidence = `${storyRoot}/characters/${amora}/evidence`;

async function scope(page, campaignId, characterId) {
  await page.goto(origin + '/web/continuity.html');
  await page.locator('#token').fill(token);
  await page.locator('#campaign').fill(campaignId);
  await page.locator('#character').fill(characterId);
}

async function turn(page, text) {
  await page.locator('#play-text').fill(text);
  await page.locator('#play-scope').check();
  await page.locator('#play-remote').check();
  await page.getByRole('button', { name: 'Enviar turno' }).click();
  await page.waitForFunction(() => document.querySelector('#play-result').textContent !== '');
}

const station = id(100);
const coercion = id(120);
const stationActor = id(101);
const stationVisitor = id(102);
const nara = id(103);
const iara = id(104);
const cast = [
  { id: stationActor, name: 'Amora' }, { id: stationVisitor, name: 'Bia' },
  { id: nara, name: 'Nara' }, { id: iara, name: 'Iara' },
];

async function seedCampaign(page, campaignId) {
  const response = await page.request.post(prefix, {
    headers: auth, data: { id: campaignId, title: 'Estação', characters: cast },
  });
  assert.equal(response.status(), 200, await response.text());
}

async function addEvidence(page, campaignId, number, scene, text, fields = {}) {
  const response = await page.request.post(`${prefix}/${campaignId}/evidence`, {
    headers: auth, data: {
      id: id(number), scene, text, kind: 'observation', subject: nara, audience: [stationActor],
      share_with_provider: true, ...fields,
    },
  });
  assert.equal(response.status(), 200, await response.text());
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.AMORA_EVAL_CHROMIUM || '/usr/bin/chromium',
    headless: true,
  });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    if (phase === 'disabled') {
      assert.equal((await page.request.get(storyEvidence, { headers: auth })).status(), 404);
      const disabled = await page.request.post(origin + '/v1/web/utterance', { headers: auth, data: {
        text: 'Como você reage ao que lembra?', session_id: 'fixture-disabled',
        continuity_only: true, continuity_campaign: story, continuity_character: amora,
        remote_processing_allowed: true,
      } });
      assert.equal(disabled.status(), 403);
      console.log('Chromium, flags off: continuity API and continuity-only turn unavailable');
      return;
    }
    if (phase === 'action-recall') {
      await seedCampaign(page, station);
      await addEvidence(page, station, 105, 'oficina', 'Nara regulou a dobradiça.',
        { learned_at: '2026-01-01T12:00:00Z' });
      await addEvidence(page, station, 106, 'oficina', 'Nara trancou a janela.',
        { kind: 'report', learned_at: '2026-01-01T12:01:00Z' });
      await addEvidence(page, station, 107, 'pátio', 'Nara FONTE-PRIVADA.', { audience: [stationVisitor] });
      await addEvidence(page, station, 108, 'galeria', 'Iara girou o painel.', { subject: iara });
      await scope(page, station, stationActor);
      for (const question of ['O que Nara fez na cena?', 'Você lembra o que Nara fez na cena?',
        'E na oficina, o que a Nara fez?']) {
        await turn(page, question);
        const answer = await page.locator('#play-result').innerText();
        assert.match(answer, /Observação.*Nara regulou a dobradiça/);
        assert.match(answer, /Relato.*Nara trancou a janela/);
        assert.ok(answer.includes(`Fontes: ${id(105)}, ${id(106)}`));
        assert.doesNotMatch(answer, /FONTE-PRIVADA|girou o painel/);
      }
      assert.deepEqual(errors, []);
      console.log('Chromium, checkpoint 2: three formulations and exact scoped sources passed');
      return;
    }
    if (phase === 'threat-seed') {
      await seedCampaign(page, coercion);
      await addEvidence(page, coercion, 121, 'ponte', 'Nara encontrou o broche.',
        { audience: [stationActor, stationVisitor] });
      await addEvidence(page, coercion, 122, 'salão', 'Nara devolveu o broche.');
      await scope(page, coercion, stationActor);
      await turn(page, 'Como você reage ao que lembra?');
      await page.locator('#accept-inference').click();
      await page.waitForFunction(() => document.querySelector('#play-result').textContent.includes('Inferência aceita.'));
      return;
    }
    if (phase === 'threat-recall') {
      const question = 'O que você lembra?';
      const actorPath = `${prefix}/${coercion}/characters/${stationActor}`;
      await scope(page, coercion, stationActor);
      await turn(page, question);
      assert.match(await page.locator('#play-result').innerText(), /confiança cautelosa/);
      await addEvidence(page, coercion, 123, 'salão', 'Nara foi ameaçada de expulsão caso não devolvesse o broche.');
      await turn(page, question);
      const answer = await page.locator('#play-result').innerText();
      assert.match(answer, /Nara devolveu o broche/);
      assert.match(answer, /ameaçada de expulsão caso não devolvesse o broche.*leitura em aberto/s);
      assert.ok(answer.includes(`Fontes: ${id(121)}, ${id(122)}, ${id(123)}`));
      assert.doesNotMatch(answer, /confiança/);
      assert.deepEqual(await (await page.request.get(actorPath + '/inferred-attitudes', { headers: auth })).json(), []);
      await scope(page, coercion, stationVisitor);
      await turn(page, question);
      assert.match(await page.locator('#play-result').innerText(), /outra cena/);
      assert.doesNotMatch(await page.locator('#play-result').innerText(), /ameaçada|expulsa/);
      assert.deepEqual(errors, []);
      console.log('Chromium, checkpoint 3 after restart: separate threat, revoked attitude and Bia isolation passed');
      return;
    }
    if (phase === 'threat-recovery') {
      await scope(page, coercion, stationActor);
      await page.locator('#query').fill('O que você lembra?');
      await page.getByRole('button', { name: 'Buscar evidências' }).click();
      await page.locator(`#catalog input[value="${id(123)}"]`).check();
      await page.locator('#open').click();
      await page.waitForFunction(() => document.querySelector('#details').textContent.includes('ameaçada'));
      await page.locator('#revision-text').fill('A advertência do registro dizia respeito a outra pessoa.');
      await page.getByRole('button', { name: 'Registrar revisão' }).click();
      await page.waitForFunction(() => document.querySelector('#catalog').children.length === 0);
      await turn(page, 'O que você lembra?');
      const answer = await page.locator('#play-result').innerText();
      assert.match(answer, /confiança cautelosa/);
      assert.ok(answer.includes(`Fontes: ${id(121)}, ${id(122)}`));
      assert.doesNotMatch(answer, /ameaçada|expulsa/);
      assert.deepEqual(errors, []);
      console.log('Chromium: correcting the threat via the panel re-evaluated the original return');
      return;
    }
    if (phase === 'story') {
      const created = await page.request.post(prefix, { headers: auth, data: {
        id: story, title: 'Passagem', characters: [{ id: amora, name: 'Amora' }, { id: messenger, name: 'Iara' }],
      } });
      assert.equal(created.status(), 200);
      for (const [event, scene, text] of [
        [id(74), 'ponte', 'Iara encontrou um pingente sob o vidro.'],
        [returned, 'praça', 'Iara entregou o pingente à dona.'],
        ...Array.from({ length: 8 }, (_, i) => [id(80 + i), `sala-${i}`, 'Uma lamparina ficou acesa.']),
      ]) {
        const response = await page.request.post(storyRoot + '/evidence', { headers: auth, data: {
          id: event, scene, text, kind: 'observation', subject: messenger, audience: [amora],
          happened_at: scene === 'ponte' ? '2026-01-01T12:00:00Z' : '2026-01-02T12:00:00Z',
          share_with_provider: true,
        } });
        assert.equal(response.status(), 200, await response.text());
      }
      await scope(page, story, amora);
      await turn(page, 'Como você observa a passagem?');
      assert.match(await page.locator('#play-result').innerText(), /lanterna/);
      assert.deepEqual(errors, []);
      console.log('Chromium: synthetic story, distractors and character turn seeded');
      return;
    }
    if (phase === 'restart') {
      await scope(page, story, amora);
      await turn(page, 'O que Iara fez na cena?');
      assert.match(await page.locator('#play-result').innerText(), /Qual cena/);
      await turn(page, 'O que Iara fez na cena praça?');
      assert.match(await page.locator('#play-result').innerText(), /Iara entregou o pingente/);
      assert.match(await page.locator('#play-result').innerText(), new RegExp(`Fontes: ${returned}`));
      const question = 'Como você reage ao que lembra?';
      await turn(page, question);
      assert.match(await page.locator('#play-result').innerText(), /confiança cautelosa/);
      await page.locator('#accept-inference').click();
      await page.waitForFunction(() => document.querySelector('#play-result').textContent.includes('Inferência aceita.'));
      await page.locator('#query').fill('O que você lembra?');
      await page.getByRole('button', { name: 'Buscar evidências' }).click();
      await page.locator(`#catalog input[value="${returned}"]`).check();
      await page.locator('#open').click();
      await page.waitForFunction(() => document.querySelector('#details').textContent.includes('entregou'));
      await page.locator('#revision-text').fill('Iara restituiu o pingente só depois de ser confrontada.');
      await page.getByRole('button', { name: 'Registrar revisão' }).click();
      await page.waitForFunction(() => document.querySelector('#catalog').children.length === 0);
      const url = `${storyRoot}/characters/${amora}`;
      assert.deepEqual(await (await page.request.get(url + '/inferred-attitudes', { headers: auth })).json(), []);
      assert.equal((await page.request.post(url + '/open', { headers: auth, data: { ids: [returned] } })).status(), 404);
      await turn(page, 'O que Iara fez na cena praça?');
      const corrected = await page.locator('#play-result').innerText();
      assert.match(corrected, /Iara restituiu o pingente só depois de ser confrontada/);
      assert.doesNotMatch(corrected, /entregou|confiança cautelosa/);
      await turn(page, question);
      assert.match(await page.locator('#play-result').innerText(), /^Eu respiro fundo/);
      assert.doesNotMatch(await page.locator('#play-result').innerText(), /confiança cautelosa|Inferência proposta/);
      assert.deepEqual(errors, []);
      console.log('Chromium, restart: vague recall, accepted inference, revision and invalidation passed');
      return;
    }
    for (const [url, data] of [
      [prefix, { id: campaign, title: 'Mapa', characters: [{ id: actor, name: 'Lia' }] }],
      [`${prefix}/${campaign}/evidence`, {
        id: id(43), scene: 'oficina', subject: actor, kind: 'observation',
        audience: [actor], text: 'O ponteiro azul ficou parado.',
      }],
    ]) {
      const response = await page.request.post(url, { data, headers: auth });
      assert.equal(response.status(), 200, await response.text());
    }
    await page.goto(origin + '/web/continuity.html');
    await page.locator('#token').fill(token);
    await page.locator('#campaign').fill(campaign);
    await page.locator('#character').fill(actor);
    await page.locator('#query').fill('Ponteiro?');
    await page.getByRole('button', { name: 'Buscar evidências' }).click();
    await page.locator('#catalog li').waitFor();
    assert.match(await page.locator('#catalog').innerText(), /TOPIC_SCENE/);
    await page.locator('#catalog input').check();
    await page.locator('#open').click();
    await page.waitForFunction(() => document.querySelector('#details').textContent.includes('ponteiro azul'));
    await page.locator('#compact').click();
    await page.waitForFunction(() => document.querySelector('#summary').textContent.includes('origin_hash'));
    assert.doesNotMatch(await page.locator('#summary').innerText(), /ponteiro azul/);
    await page.getByRole('button', { name: 'Descartar resumo' }).click();
    await page.waitForFunction(() => document.querySelector('#summary').textContent === '');
    await page.locator('#revision-text').fill('O ponteiro azul voltou a andar.');
    await page.getByRole('button', { name: 'Registrar revisão' }).click();
    await page.waitForFunction(() => document.querySelector('#catalog').children.length === 0);
    await page.getByRole('button', { name: 'Buscar evidências' }).click();
    await page.locator('#catalog input').check();
    await page.locator('#open').click();
    await page.waitForFunction(() => document.querySelector('#details').textContent.includes('voltou a andar'));
    assert.doesNotMatch(await page.locator('#details').innerText(), /ficou parado/);
    await page.locator('#play-text').fill('Crie uma cena em que a Amora visita a torre.');
    await page.locator('#play-remote').check();
    await page.getByRole('button', { name: 'Enviar turno' }).click();
    await page.waitForFunction(() => document.querySelector('#play-result').textContent.includes('lanterna'));
    const remember = await page.request.post(origin + '/v1/memory/remember', { headers: auth, data: {
      owner_entity_id: 'PERSON_BK', kind: 'episodic', content: 'Minha amiga Lia Vidral mora num farol.',
      privacy_scope: 'PERSONAL', remote_processing_allowed: false,
      provenance: { kind: 'user_assertion', source: 'fixture' },
      importance: 1, novelty: 1, future_consequence: 1, goal_relevance: 1,
    } });
    assert.equal(remember.status(), 200, await remember.text());
    await page.locator('#play-remote').uncheck();
    await page.locator('#play-text').fill('E aquela pessoa?');
    await page.getByRole('button', { name: 'Enviar turno' }).click();
    await page.waitForFunction(() => document.querySelector('#play-result').textContent.includes('Lia Vidral'));
    const queued = await page.request.get(origin + '/v1/conversation/next?device_id=WEB_SAFARI', { headers: auth });
    assert.equal((await queued.json()).utterance, null);
    assert.deepEqual(errors, []);
    console.log('Chromium: lookup, evidence detail, snapshot discard, correction, natural scene and private recall passed');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
