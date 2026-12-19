const byId = id => document.getElementById(id);
const status = byId('status');
const catalog = byId('catalog');
const details = byId('details');
const summary = byId('summary');
let snapshot;
let openSources = [];
let generation = 0;
const altarePilot = new URLSearchParams(location.search).get('pilot') === '1';
let pilotOperator;
if (altarePilot) {
  const { OperatorState } = await import('./operator-state.mjs');
  pilotOperator = new OperatorState(globalThis.localStorage);
  const description = document.querySelector('header p');
  const unlock = document.createElement('a');
  unlock.href = '/web/';
  unlock.textContent = 'Abra a Web da Amora e desbloqueie o modo Dev.';
  description.replaceChildren('Piloto privado. A campanha não usa a memória do Discord. ', unlock);
  byId('token').required = false;
  byId('token').parentElement.hidden = true;
}

const uuid = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i;

function scope() {
  const campaign = byId('campaign').value.trim();
  const character = byId('character').value.trim();
  if (!uuid.test(campaign) || !uuid.test(character)) throw new Error('Informe UUIDs válidos.');
  return `/v1/continuity/campaigns/${campaign}/characters/${character}`;
}

async function request(path, method = 'GET', body) {
  const current = generation;
  const token = altarePilot ? pilotOperator.get() : byId('token').value;
  if (!token) throw new Error(altarePilot ? 'Desbloqueie o modo Dev e volte a esta página.' : 'Informe o token admin local.');
  const res = await fetch(altarePilot ? '/v1/operator/rpg-pilot' + path : path, {
    method,
    redirect: 'error',
    cache: 'no-store',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`A operação falhou (HTTP ${res.status}).`);
  const data = await res.json();
  if (current !== generation) throw new Error('O escopo da consulta mudou.');
  return data;
}

function operation(fn) {
  return async event => {
    event.preventDefault();
    status.textContent = 'Consultando…';
    try {
      await fn();
      status.textContent = 'Concluído.';
    } catch (error) {
      status.textContent = error.message;
    }
  };
}

byId('recall').addEventListener('submit', operation(async () => {
  catalog.replaceChildren();
  openSources = [];
  byId('source').replaceChildren();
  details.textContent = '';
  byId('open').disabled = true;
  const result = await request(`${scope()}/recall`, 'POST', { query: byId('query').value });
  if (!result.catalog.length) {
    const row = document.createElement('li');
    row.textContent = result.state === 'ambiguous_subject' ? 'Nome ambíguo.' : 'Sem evidência suficiente.';
    catalog.append(row);
  }
  for (const entry of result.catalog) {
    const row = document.createElement('li');
    const label = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.value = entry.id;
    label.append(box, `${entry.scene} · ${entry.kind} · ${entry.selection_reason} · ${entry.id}`);
    row.append(label);
    catalog.append(row);
  }
  byId('open').disabled = !result.catalog.length;
}));

byId('open').addEventListener('click', operation(async () => {
  const ids = [...catalog.querySelectorAll('input:checked')].map(input => input.value);
  if (!ids.length) throw new Error('Selecione pelo menos uma evidência.');
  const sources = await request(`${scope()}/open`, 'POST', { ids });
  openSources = sources;
  byId('source').replaceChildren(...sources.map(source => {
    const option = document.createElement('option');
    option.value = source.id;
    option.textContent = `${source.scene} · ${source.id}`;
    return option;
  }));
  details.textContent = JSON.stringify(sources, null, 2);
}));

byId('revision').addEventListener('submit', operation(async () => {
  const source = openSources.find(item => item.id === byId('source').value);
  if (!source) throw new Error('Abra e selecione uma evidência.');
  const campaign = scope().split('/characters/')[0];
  await request(`${campaign}/evidence`, 'POST', {
    id: crypto.randomUUID(), scene: source.scene, subject: source.subject,
    kind: byId('kind').value, audience: source.audience, parents: [source.id],
    text: byId('revision-text').value,
  });
  openSources = [];
  byId('source').replaceChildren();
  byId('revision-text').value = '';
  details.textContent = '';
  summary.textContent = '';
  catalog.replaceChildren();
  byId('open').disabled = true;
}));

byId('decisions').addEventListener('click', operation(async () => {
  details.textContent = JSON.stringify(await request(`${scope()}/decisions`), null, 2);
}));

byId('compact').addEventListener('click', operation(async () => {
  const path = `${scope()}/compact/${crypto.randomUUID()}`;
  const item = await request(path, 'PUT', { query: byId('query').value });
  snapshot = path;
  summary.textContent = JSON.stringify(item, null, 2);
  byId('discard').disabled = false;
}));

byId('discard').addEventListener('click', operation(async () => {
  if (!snapshot) return;
  await request(snapshot, 'DELETE');
  snapshot = undefined;
  summary.textContent = '';
  byId('discard').disabled = true;
}));

const playResult = byId('play-result');
const accept = byId('accept-inference');
let webSession = crypto.randomUUID();
let draft;

if (altarePilot) {
  const storageKey = 'amora.rpg.pilot.campaigns.v1';
  const selector = byId('pilot-campaign');
  const next = byId('pilot-new-campaign');
  let ids = [webSession];

  function loadPointers() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || 'null');
      if (saved && Array.isArray(saved.ids) && saved.ids.length &&
          saved.ids.length <= 30 && saved.ids.every(id => typeof id === 'string' && uuid.test(id)) &&
          new Set(saved.ids).size === saved.ids.length && saved.ids.includes(saved.active)) {
        ids = saved.ids;
        webSession = saved.active;
      }
    } catch (_) {} // Private browsing or an unavailable store still allows a temporary session.
  }
  function renderPointers() {
    selector.replaceChildren(...ids.map((id, index) => {
      const option = document.createElement('option');
      option.value = id;
      option.textContent = `Campanha ${index + 1}`;
      return option;
    }));
    selector.value = webSession;
    next.disabled = ids.length >= 30;
  }
  function savePointers() {
    try {
      localStorage.setItem(storageKey, JSON.stringify({ ids, active: webSession }));
      return true;
    } catch (_) {
      return false;
    }
  }
  function choose(id) {
    webSession = id;
    for (const field of ['campaign', 'character', 'play-text']) byId(field).value = '';
    for (const field of ['play-scope', 'play-remote']) byId(field).checked = false;
    byId('campaign').dispatchEvent(new Event('input'));
    renderPointers();
    status.textContent = savePointers()
      ? 'Campanha selecionada.'
      : 'Campanha temporária neste navegador: o ponteiro não pôde ser salvo.';
  }
  loadPointers();
  renderPointers();
  if (!savePointers()) status.textContent = 'Não foi possível salvar a campanha neste navegador.';
  byId('pilot-campaigns').hidden = false;
  selector.addEventListener('change', () => {
    if (ids.includes(selector.value)) choose(selector.value);
  });
  next.addEventListener('click', () => {
    if (ids.length >= 30) return;
    const id = crypto.randomUUID();
    ids.push(id);
    choose(id);
  });
}

byId('play').addEventListener('submit', operation(async () => {
  draft = undefined;
  accept.disabled = true;
  playResult.textContent = '';
  const body = {
    text: byId('play-text').value,
    continuity_only: true,
    session_id: webSession,
    remote_processing_allowed: byId('play-remote').checked,
  };
  if (byId('play-scope').checked) {
    scope();
    body.continuity_campaign = byId('campaign').value.trim();
    body.continuity_character = byId('character').value.trim();
  }
  const data = await request('/v1/web/utterance', 'POST', body);
  const reply = data.continuity_reply;
  if (!reply) throw new Error('O Core não retornou uma cena ou lembrança local.');
  playResult.textContent = reply.text;
  if (reply.state === 'fiction_local_recall' && reply.sources.length) {
    playResult.textContent += `\n\nFontes: ${reply.sources.join(", ")}`;
  }
  if (reply.inference) {
    draft = reply;
    const inference = reply.inference;
    playResult.textContent += `\n\nInferência proposta: ${inference.interpretation}\nFontes: ${inference.sources.join(", ")}`;
    accept.disabled = false;
  }
}));

accept.addEventListener('click', operation(async () => {
  if (!draft) return;
  const { campaign, character, id } = draft;
  await request(`/v1/continuity/campaigns/${campaign}/characters/${character}/drafts/${id}/accept`, 'POST');
  draft = undefined;
  accept.disabled = true;
  playResult.textContent += '\n\nInferência aceita.';
}));

for (const field of ['campaign', 'character', 'token']) {
  byId(field).addEventListener('input', () => {
    generation += 1;
    draft = undefined;
    accept.disabled = true;
    playResult.textContent = '';
    catalog.replaceChildren();
    openSources = [];
    byId('source').replaceChildren();
    details.textContent = '';
    summary.textContent = '';
    byId('open').disabled = true;
    byId('discard').disabled = true;
    snapshot = undefined;
  });
}
