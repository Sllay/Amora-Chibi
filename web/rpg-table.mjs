import { OperatorState } from './operator-state.mjs';

const PREFIX = '/v1/operator/rpg-pilot/v1/table';
const API = PREFIX + '/campaigns';
const AUTO_ROUNDS = 3;
const AUTO_INTERVAL_MS = 2300;
const SVG = 'http://www.w3.org/2000/svg';
const LABELS = { near: 'perto', far: 'longe', unknown: 'distância não informada' };
const KIND = { dialogue: 'Fala', action: 'Ação', direction: 'Direção de cena' };
const CONTROL = { master: 'Controle humano', ai: 'Automático' };
const TEMPLATES = { amora: 'Amora', king: 'King', lucas: 'Lucas', julia: 'Júlia', lucia: 'Lucia' };
const BACKDROP_KEYS = new Set([
  'house-interior', 'bedroom-interior', 'living-room', 'forest-region', 'town', 'street',
  ...Array.from({ length: 5 }, (_, i) => ['house', 'bedroom', 'forest'].map(group => `${group}-0${i + 1}`)).flat(),
]);
const MEDIA_ROOT = '/web/rpg-media/';
const backdropFilename = key => BACKDROP_KEYS.has(key) ? MEDIA_ROOT + key + '.svg' : '';
const activeSceneOf = campaign => array(campaign?.world?.scenes).find(row => row.id === campaign?.world?.active_scene_id);
const needsMotion = () => !document.hidden && !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const FEEDBACK_CODES = {
  RPG_PILOT_BUSY: 'Outra cena está em andamento. Espere a resposta antes de tentar de novo.',
  RPG_PILOT_OFFLINE: 'A mesa está temporariamente indisponível.',
  RPG_TABLE_CAMPAIGN_NOT_FOUND: 'Essa mesa expirou ou foi apagada. Volte à lista de campanhas.',
  RPG_TABLE_CAMPAIGN_LIMIT: 'A mesa atingiu o limite de campanhas temporárias.',
  RPG_TABLE_CHARACTER_LIMIT: 'A campanha atingiu o limite de personagens.',
  RPG_TABLE_CHARACTER_NAME_REQUIRED: 'Informe o nome do personagem.',
  RPG_TABLE_CHARACTER_NOT_FOUND: 'Esse personagem não está nesta campanha.',
  RPG_TABLE_INVALID_REFERENCE: 'Use um assunto curto, sem dados privados, para consultar referências.',
  RPG_TABLE_REFERENCE_UNAVAILABLE: 'A consulta de referências públicas não está disponível.',
  RPG_TABLE_PLACE_NOT_FOUND: 'Um dos locais não está no mapa desta campanha.',
  RPG_TABLE_SAME_PLACE: 'Escolha dois lugares diferentes.',
  RPG_TABLE_TEMPLATE_EXISTS: 'Já existe uma ficha deste modelo na campanha. Você pode editar a que está no elenco.',
  RPG_TABLE_PRIVATE_DATA_DENIED: 'O trecho parece conter dados privados. Remova esses dados antes de usar na mesa.',
  RPG_TABLE_USE_CHARACTER_ACTION_OR_DIALOGUE: 'Para falar como um personagem, escolha Diálogo ou Ação.',
  RPG_TABLE_TURN_TEXT_REQUIRED: 'Escreva a fala, ação ou direção do mestre.',
  RPG_TABLE_GUIDE_FIRST: 'O mestre precisa orientar a cena antes da primeira rodada automática.',
  RPG_TABLE_MAP_CONFLICT: 'Uma relação entrou em conflito com o mapa. Mantive a versão atual; você pode corrigi-la em Editar Mapa.',
  RPG_TABLE_MAP_LIMIT: 'O mapa atingiu o limite de locais ou relações.',
  RPG_TABLE_NO_AI_ACTOR: 'Nenhum personagem automático está disponível nesta parte da cena.',
  RPG_TABLE_REMOTE_CONSENT_REQUIRED: 'Autorize o provedor para o elenco responder.',
  RPG_ACTOR_INPUT_DENIED: 'Uma ficha ou turno não pôde ser utilizado com o provedor.',
  RPG_ACTOR_INVALID_OUTPUT: 'A resposta não pôde ser registrada.',
  RPG_ACTOR_REPEATED: 'Repetiu o turno anterior e não avançou. A repetição não entrou na crônica.',
  RPG_ACTOR_INVALID_FORMAT: 'A resposta veio num formato inválido e não entrou na crônica.',
  RPG_ACTOR_INVALID_PERSPECTIVE: 'A resposta saiu da perspectiva do personagem e não entrou na crônica.',
  RPG_DIRECTOR_NEEDS_PREMISE: 'Escreva a primeira direção do mestre antes de avançar a cena.',
  RPG_DIRECTOR_INPUT_DENIED: 'A direção inicial ou o contexto não pôde ser usado pelo mestre automático.',
  RPG_DIRECTOR_INVALID_OUTPUT: 'O mestre automático não gerou uma narração válida. A cena ficou como estava.',
  RPG_DIRECTOR_REPEATED: 'O mestre automático repetiu um acontecimento. A rodada parou sem duplicar a crônica.',
  RPG_DIRECTOR_TONE_MISMATCH: 'O mestre fugiu do tom estabelecido. A narração não entrou na crônica.',
  RPG_TABLE_ACTOR_OUT_OF_SCENE: 'Esse personagem não está na cena atual.',
  RPG_TABLE_SCENE_REQUIRED: 'Abra uma cena antes de adicionar um personagem dedicado.',
  RPG_DIRECTOR_TIMEOUT: 'O mestre automático demorou demais. A rodada parou sem mexer na cena.',
  RPG_DIRECTOR_UNAVAILABLE: 'O provedor do mestre automático está indisponível.',
  RPG_ACTOR_TIMEOUT: 'Não concluiu o turno no prazo.',
  RPG_ACTOR_UPSTREAM_TIMEOUT: 'O provedor não respondeu a tempo para este personagem.',
  RPG_TABLE_HISTORY_FULL: 'Esta campanha atingiu o limite de registros. Baixe o histórico (JSON) antes de abrir outra campanha.',
  RPG_TABLE_SCENE_NOT_FOUND: 'Essa cena não está na campanha. Selecione uma cena válida.',
  RPG_TABLE_SCENE_LIMIT: 'Esta campanha atingiu o limite de cenas.',
  RPG_TABLE_SCENE_LOCATION_MISMATCH: 'O personagem é desta cena e seu local precisa corresponder à cena.',
  RPG_TABLE_GATEWAY_TIMEOUT: 'A conexão com a mesa expirou. Atualize a crônica antes de repetir o turno.',
  RPG_ACTOR_UNAVAILABLE: 'O provedor de um personagem está indisponível.',

};
const $ = id => document.getElementById(id);
const safe = value => typeof value === 'string' ? value : '';
const array = value => Array.isArray(value) ? value : [];
const text = (id, value) => { $(id).textContent = value; };
const formVal = (form, name) => safe(new FormData(form).get(name)).trim();

export function speakerSide(speakerId) {
  return typeof speakerId === 'string' && speakerId ? 'actor' : 'master';
}

export function actorInitials(name) {
  return safe(name).trim().split(/\s+/).filter(Boolean).slice(0, 2)
    .map(word => Array.from(word)[0]).join('').toLocaleUpperCase('pt-BR') || '✦';
}

function tone(id) {
  return [...safe(id)].reduce((n, c) => n + c.codePointAt(0), 0) % 6;
}

export function mapLayout(places, links) {
  const width = 360;
  const count = places.length;
  const height = Math.max(140, Math.min(480, 118 + 25 * count));
  const points = new Map(places.map((place, index) => {
    const theta = 2 * Math.PI * index / count - Math.PI / 2;
    return [place.id, {
      x: width / 2 + (count > 1 ? 110 * Math.cos(theta) : 0),
      y: height / 2 + (count > 1 ? (height / 2 - 37) * Math.sin(theta) : 0),
    }];
  }));
  for (let step = 0; step < 32; step++) {
    const forces = new Map([...points].map(([id, p]) => [id, {
      x: (width / 2 - p.x) * .006, y: (height / 2 - p.y) * .006,
    }]));
    for (let i = 0; i < places.length; i++) {
      for (let j = i + 1; j < places.length; j++) {
        const a = places[i].id, b = places[j].id;
        const p = points.get(a), q = points.get(b);
        const dx = q.x - p.x || .001, dy = q.y - p.y;
        const dist = Math.max(.01, Math.hypot(dx, dy));
        if (dist < 64) {
          const push = (64 - dist) * .065;
          forces.get(a).x -= push * dx / dist;
          forces.get(a).y -= push * dy / dist;
          forces.get(b).x += push * dx / dist;
          forces.get(b).y += push * dy / dist;
        }
      }
    }
    for (const link of links) {
      const p = points.get(link.source), q = points.get(link.target);
      if (!p || !q || link.source === link.target) continue;
      const dx = q.x - p.x || .001, dy = q.y - p.y;
      const dist = Math.max(.01, Math.hypot(dx, dy));
      const desired = link.distance === 'near' ? 67 : link.distance === 'far' ? 197 : 115;
      const pull = Math.max(-12, Math.min(12, (dist - desired) * .085));
      forces.get(link.source).x += pull * dx / dist;
      forces.get(link.source).y += pull * dy / dist;
      forces.get(link.target).x -= pull * dx / dist;
      forces.get(link.target).y -= pull * dy / dist;
    }
    for (const [id, p] of points) {
      const f = forces.get(id);
      p.x = Math.max(48, Math.min(width - 48, p.x + f.x));
      p.y = Math.max(22, Math.min(height - 29, p.y + f.y));
    }
  }
  return { width, height, points };
}

function dom(tag, content, cls) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (cls) node.className = cls;
  return node;
}

function svg(tag, attrs, content) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, val] of Object.entries(attrs)) node.setAttribute(name, val);
  if (content !== undefined) node.textContent = content;
  return node;
}

function command(label, fn, cls) {
  const node = dom('button', label, cls);
  node.type = 'button';
  node.addEventListener('click', fn);
  return node;
}

function message(id, value = '', feedbackTone = 'warn') {
  const node = $(id);
  node.textContent = value;
  node.hidden = !value;
  node.dataset.tone = feedbackTone;
}

function options(node, entries, first) {
  const active = node.value;
  // Ler somente o value de entradas já presentes; textos de campanha nunca viram HTML.
  const rows = entries.map(({ value, name }) => new Option(name, value));
  if (first) rows.unshift(new Option(first, ''));
  node.replaceChildren(...rows);
  if (rows.some(option => option.value === active)) node.value = active;
}

function emptyCopy(container, content) {
  container.replaceChildren(dom('p', content, 'blurb'));
}

function avatar(name, id, master = false, character = null) {
  const node = dom('span', master ? '✦' : actorInitials(name), 'avatar');
  node.dataset.tone = tone(id);
  node.setAttribute('aria-hidden', 'true');
  if (!master) {
    const requested = safe(character?.asset_key);
    const key = Object.hasOwn(TEMPLATES, requested) ? requested
      : Object.hasOwn(TEMPLATES, character?.template) ? character.template : '';
    if (key) {
      const img = dom('img');
      img.alt = '';
      img.decoding = 'async';
      img.addEventListener('error', () => img.remove(), { once: true });
      img.src = MEDIA_ROOT + 'avatar-' + key + '.svg';
      node.append(img);
    }
  }
  return node;
}

export function backdropFor(place) {
  if (!place) return '';
  const key = safe(place.asset_key);
  if (BACKDROP_KEYS.has(key)) return backdropFilename(key);
  const group = Object.hasOwn({ house: 1, room: 1, forest: 1, city: 1, street: 1 }, key) ? key : place.kind;
  const variant = 1 + [...safe(place.name)].reduce((n, c) => (n * 31 + c.codePointAt(0)) % 5, 0);
  if (group === 'house') return backdropFilename(`house-0${variant}`);
  if (group === 'room') return backdropFilename(`bedroom-0${variant}`);
  if (group === 'forest') return backdropFilename(`forest-0${variant}`);
  if (group === 'city') return backdropFilename('town');
  if (group === 'street') return backdropFilename('street');
  return '';
}

function renderBackdrop(place) {
  const node = $('scene-backdrop');
  const src = backdropFor(place);
  if (src === node.dataset.src) return;
  node.dataset.src = src;
  node.hidden = true;
  if (src) node.src = src;
  else node.removeAttribute('src');
}

export function chronicleFilename(name) {
  const slug = safe(name).normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64).replace(/-+$/g, '');
  return `amora-${slug || 'cronica'}.json`;
}

function downloadChronicle(file) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(file, null, 2) + '\n'], { type: 'application/json' }));
  try {
    const anchor = dom('a');
    anchor.href = url;
    anchor.download = chronicleFilename(file.campaign.name);
    anchor.hidden = true;
    document.body.append(anchor);
    try { anchor.click(); }
    finally { anchor.remove(); }
  } finally {
    // Keep the Blob alive after the click: on mobile download navigation can be asynchronous.
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
  }
}

function uuidRow(id, what) {
  const row = dom('div', undefined, 'id-row');
  row.append(dom('code', id));
  if (navigator.clipboard?.writeText) {
    row.append(command('Copiar ID', async () => {
      try {
        await navigator.clipboard.writeText(id);
        message('feedback', `ID de ${what} copiado.`, 'ok');
      } catch {
        message('feedback', 'Não consegui usar a área de transferência. Você pode selecionar e copiar o ID.', 'error');
      }
    }));
  }
  return row;
}

function renderMap(places, links) {
  const node = $('map');
  const listing = $('map-list');
  const shown = places.slice(0, 32);
  const existing = new Map(places.map(place => [place.id, place.name]));
  if (!shown.length) {
    node.replaceChildren(dom('p', 'O mapa aparece quando a cena mencionar lugares ou você adicionar um local.'));
    listing.replaceChildren();
    return;
  }
  const { width, height, points } = mapLayout(shown, links);
  const figure = svg('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'Mapa ilustrativo de locais. Relações disponíveis na lista abaixo.' });
  const accessible = links.filter(link => existing.has(link.source) && existing.has(link.target));
  for (const link of accessible) {
    const p = points.get(link.source), q = points.get(link.target);
    if (p && q) figure.append(svg('line', { x1: p.x, x2: q.x, y1: p.y, y2: q.y, 'data-distance': link.distance }));
  }
  for (const place of shown) {
    const p = points.get(place.id);
    const name = safe(place.name);
    const title = svg('title', {}, name);
    figure.append(svg('circle', { cx: p.x, cy: p.y, r: 6 }), svg('text', { x: p.x, y: p.y + 18 }, name.length > 16 ? `${name.slice(0, 15)}…` : name));
    figure.lastChild.append(title);
  }
  node.replaceChildren(figure);
  const connected = new Set(accessible.flatMap(link => [link.source, link.target]));
  const relation = accessible.map(link => dom('li', `${existing.get(link.source)} · ${LABELS[link.distance] ?? 'distância não informada'} · ${existing.get(link.target)}`));
  for (const place of places.filter(place => !connected.has(place.id))) {
    relation.push(dom('li', `${place.name} · sem ligação registrada`));
  }
  listing.replaceChildren(...relation);
}

function createPlayback(log) {
  const pending = [];
  let active = null;
  let frame = 0;

  function finishItem(item) {
    item.body.textContent = item.value;
    delete item.row.dataset.reveal;
  }

  function flush() {
    const following = log.scrollHeight - log.scrollTop - log.clientHeight < 90;
    window.cancelAnimationFrame(frame);
    frame = 0;
    if (active) finishItem(active);
    active = null;
    for (const item of pending.splice(0)) finishItem(item);
    if (following) log.scrollTop = log.scrollHeight;
    $('show-all-lines').hidden = true;
  }

  function next() {
    if (active || !pending.length) return;
    if (!needsMotion()) return flush();
    const item = pending.shift();
    active = item;
    $('show-all-lines').hidden = false;
    const nearEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 90;
    item.row.dataset.reveal = 'current';
    const announcer = $('roll-announcement');
    announcer.textContent = `${item.name}: ${item.value}`;
    const typed = dom('span', '', 'typing-text');
    const full = dom('span', item.value, 'typing-full');
    typed.setAttribute('aria-hidden', 'true');
    full.setAttribute('aria-hidden', 'true');
    const sr = dom('span', item.value, 'screen-reader');
    item.body.replaceChildren(full, typed, sr);
    const segments = typeof Intl.Segmenter === 'function' ?
      Array.from(new Intl.Segmenter('pt-BR', { granularity: 'grapheme' }).segment(item.value), x => x.segment) :
      Array.from(item.value);
    const duration = Math.min(pending.length >= 4 ? 530 : 840, Math.max(230, segments.length * 12));
    let started = null;
    let previous = -1;
    if (nearEnd) log.scrollTop = log.scrollHeight;
    function draw(now) {
      if (active !== item) return;
      if (!needsMotion()) return flush();
      started ??= now;
      const elapsed = now - started;
      const count = Math.min(segments.length, Math.floor((elapsed / duration) * segments.length) + 1);
      if (count !== previous) typed.textContent = segments.slice(0, count).join('');
      previous = count;
      if (elapsed < duration + 110) {
        frame = window.requestAnimationFrame(draw);
      } else {
        finishItem(item);
        active = null;
        if (pending.length) next();
        else $('show-all-lines').hidden = true;
      }
    }
    frame = window.requestAnimationFrame(draw);
  }

  return {
    flush,
    add(items) {
      if (!needsMotion()) {
        flush();
        if (items.length) {
          $('roll-announcement').textContent = items.map(item => `${item.name}: ${item.value}`).join(' ');
        }
        return;
      }
      for (const item of items) {
        item.row.dataset.reveal = 'pending';
        pending.push(item);
      }
      next();
    },
  };
}

function renderTranscript(items, actors, forceScroll, playback) {
  const log = $('transcript');
  const track = new Map(actors.map(character => [character.id, character]));
  const valid = items.filter(item => typeof item.text === 'string' && item.text.trim());
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 90;
  const existing = Array.from(log.children);
  const existingIds = new Set(existing.map(node => node.dataset.entry).filter(Boolean));
  const appendOnly = !forceScroll && existing.length <= valid.length
    && existing.every((node, i) => node.dataset.entry && node.dataset.entry === valid[i].id);
  if (!appendOnly) playback.flush();
  if (!valid.length) {
    log.replaceChildren(dom('li', 'Esta cena ainda não começou. Como mestre, descreva o que está acontecendo.', 'empty'));
    return;
  }
  const make = item => {
    const side = speakerSide(item.speaker_id);
    const character = track.get(item.speaker_id);
    const name = side === 'master' ? 'Mestre' : (safe(item.name) || character?.name || 'Personagem');
    const li = dom('li', undefined, `message ${side}`);
    li.dataset.origin = item.origin === 'director' ? 'director' : '';
    li.dataset.kind = Object.hasOwn(KIND, item.kind) ? item.kind : 'dialogue';
    li.dataset.entry = safe(item.id);
    const body = dom('div', undefined, 'message-body');
    const heading = dom('p', undefined, 'message-heading');
    heading.append(dom('strong', name), dom('small',
      li.dataset.origin === 'director' ? 'Narração automática' :
        side === 'master' && item.origin === 'human' ? 'Direção manual' : KIND[li.dataset.kind]));
    const content = dom('p', item.text, 'message-content');
    body.append(heading, content);
    li.append(avatar(name, item.speaker_id, side === 'master', character), body);
    return { row: li, body: content, value: item.text, name, id: item.id };
  };
  const built = (appendOnly ? valid.slice(existing.length) : valid).map(make);
  if (appendOnly) log.append(...built.map(item => item.row));
  else log.replaceChildren(...built.map(item => item.row));
  if (!forceScroll) playback.add(built.filter(item => !existingIds.has(item.id)));
  // While the queue is active, advance only to each revealed balloon and never move focus.
  if (atEnd || forceScroll) log.scrollTop = log.scrollHeight;
}

function init() {
  let storage;
  try { storage = window.localStorage; } catch { /* blocked storage keeps the table locked */ }
  const operator = new OperatorState(storage);
  let campaigns = [];
  let active = null;
  let busy = false;
  let locked = true;
  let auto = 0;
  let timer = 0;
  let editing = null;
  let lastWorldValues = '';
  const playback = createPlayback($('transcript'));
  const motionPreference = window.matchMedia('(prefers-reduced-motion: reduce)');
  motionPreference.addEventListener?.('change', event => { if (event.matches) playback.flush(); });
  $('show-all-lines').addEventListener('click', () => {
    playback.flush();
    $('transcript').focus({ preventScroll: true });
  });
  $('transcript').tabIndex = 0;
  const backdrop = $('scene-backdrop');
  backdrop.addEventListener('load', () => { if (backdrop.dataset.src) backdrop.hidden = false; });
  backdrop.addEventListener('error', () => { backdrop.hidden = true; });

  const flight = new Set();
  const actors = () => array(active?.characters);
  const places = () => array(active?.places);
  const eligible = character => {
    const current = activeSceneOf(active);
    if (!current) return true;
    if (character.scene_id || character.scope === 'scene') return character.scene_id === current.id;
    return character.location_id === current.location_id;
  };
  const aiCount = () => actors().filter(character => character.control === 'ai' && eligible(character)).length;
  const canAuto = () => !!active && !locked && $('remote').checked && aiCount() > 0;

  function lock(reason = '') {
    stopAuto();
    locked = true;
    playback.flush();
    text('roll-announcement', '');
    renderBackdrop(null);
    lastWorldValues = '';
    active = null;
    campaigns = [];
    for (const id of ['turn-form', 'campaign-form', 'character-form', 'place-form', 'link-form', 'scene-form', 'world-form']) $(id).reset();
    for (const id of ['campaigns', 'cast', 'transcript', 'map', 'map-list', 'campaign-id', 'reference-results']) $(id).replaceChildren();
    for (const id of ['speaker', 'character-location', 'character-scene', 'active-scene', 'scene-place', 'source-place', 'target-place']) options($(id), [], '');
    message('scene-status');
    $('studio').hidden = true;
    $('gate').hidden = false;
    text('campaign-title', 'Dê vida à sua campanha');
    if (reason) message('feedback', reason, 'error');
  }

  async function request(path = '', method = 'GET', data) {
    const token = operator.get();
    if (!token) {
      lock('O modo Dev precisa ser desbloqueado antes de jogar.');
      throw new Error('Modo Dev bloqueado.');
    }
    const controller = new AbortController();
    flight.add(controller);
    const timeout = window.setTimeout(() => controller.abort(), 42000);
    try {
      const url = path === '@reference' ? PREFIX + '/reference' : API + path;
      const response = await fetch(url, {
        method, signal: controller.signal, redirect: 'error', cache: 'no-store', credentials: 'same-origin',
        headers: {
          Authorization: `Bearer ${token}`,
          ...(data === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        body: data === undefined ? undefined : JSON.stringify(data),
      });
      if (response.status === 401 || response.status === 403) {
        lock('Desbloqueie o modo Dev com sua chave pessoal ou BK Passcode e volte à mesa.');
        throw new Error('Modo Dev bloqueado.');
      }
      const body = await response.json().catch(() => undefined);
      if (!response.ok) {
        const reason = safe(body?.detail);
        const msg = (Object.hasOwn(FEEDBACK_CODES, reason) ? FEEDBACK_CODES[reason] : null) || (response.status === 429 ? FEEDBACK_CODES.RPG_PILOT_BUSY
          : response.status === 404 ? 'A mesa não está disponível neste endereço ou a campanha expirou.'
          : `A operação falhou (HTTP ${response.status}).`);
        throw new Error(msg);
      }
      if (!body && response.status !== 204) throw new Error('A mesa retornou uma resposta incompleta.');
      return body;
    } catch (error) {
      if (controller.signal.aborted) throw new Error('A mesa demorou a responder. Confira o histórico antes de repetir.');
      if (error instanceof TypeError) throw new Error('Não consegui acessar a mesa. Confira a conexão e tente de novo.');
      throw error;
    } finally {
      clearTimeout(timeout);
      flight.delete(controller);
    }
  }

  const activePath = () => `/${encodeURIComponent(active.id)}`;

  function stopAuto(note) {
    auto = 0;
    clearTimeout(timer);
    setControlState();
    if (note) message('scene-status', note);
  }

  function setControlState() {
    $('send-turn').disabled = busy || !active;
    $('export-chronicle').disabled = busy || !active || locked || auto > 0;
    $('active-scene').disabled = busy || !array(active?.world?.scenes).length;
    $('continue-turn').disabled = busy || !canAuto() || auto > 0;
    $('auto-play').disabled = busy || !canAuto() || auto > 0;
    $('auto-pause').disabled = auto <= 0;
    $('auto-state').dataset.running = String(auto > 0);
    text('auto-state', auto > 0 ? `Automático · até ${auto} rodada(s)` : 'Automático pausado');
  }

  async function operation(job, area = 'feedback') {
    if (busy) return;
    busy = true;
    setControlState();
    message(area);
    try {
      return await job();
    } catch (error) {
      stopAuto();
      message(locked ? 'feedback' : area, error.message, 'error');
      return null;
    } finally {
      busy = false;
      setControlState();
    }
  }

  function resetCharacterEditor() {
    editing = null;
    $('character-form').reset();
    $('reference-results').replaceChildren();
    text('reference-status', '');
    $('reference-panel').open = false;
    $('character-template').disabled = false;
    updateCharacterScope();
    $('cancel-character-edit').hidden = true;
    $('cast-editor').querySelector('summary').textContent = 'Adicionar personagem';
    text('save-character', 'Salvar ficha');
  }

  function editCharacter(character) {
    if (busy) return;
    resetCharacterEditor();
    editing = character.id;
    $('character-template').value = safe(character.template);
    $('character-template').disabled = true;
    $('character-name').value = safe(character.name);
    $('character-history').value = safe(character.history);
    $('character-goal').value = safe(character.goal);
    $('character-control').value = character.control === 'master' ? 'master' : 'ai';
    $('character-scope').value = character.scope === 'scene' ? 'scene' : 'global';
    $('character-scene').value = safe(character.scene_id);
    $('character-location').value = safe(character.location_id);
    updateCharacterScope();
    $('cancel-character-edit').hidden = false;
    $('cast-editor').querySelector('summary').textContent = 'Editar personagem';
    text('save-character', 'Salvar alterações');
    $('cast-editor').open = true;
    $('character-name').focus();
  }

  function renderCampaigns() {
    const area = $('campaigns');
    if (!campaigns.length) {
      emptyCopy(area, 'Nenhuma campanha aqui ainda. Crie uma embaixo para começar.');
      return;
    }
    area.replaceChildren(...campaigns.map(campaign => {
      const card = command(campaign.name, () => select(campaign.id), 'campaign-card');
      card.setAttribute('aria-pressed', String(active?.id === campaign.id));
      const arrow = dom('span', '→', 'arrow');
      arrow.setAttribute('aria-hidden', 'true');
      card.append(arrow);
      return card;
    }));
  }

  function updateCharacterScope() {
    const local = $('character-scope').value === 'scene';
    $('character-scene-row').hidden = !local;
    $('character-scene').required = local;
    $('character-location').disabled = local;
    if (local && !$('character-scene').value) $('character-scene').value = safe(active?.world?.active_scene_id);
  }

  function characterBody(character, overrides = {}) {
    return {
      name: character.name, history: safe(character.history), goal: safe(character.goal),
      control: character.control === 'master' ? 'master' : 'ai',
      scope: character.scope === 'scene' ? 'scene' : 'global',
      scene_id: character.scene_id ?? null, location_id: character.location_id ?? null,
      ...overrides,
    };
  }

  function renderCast(cast, locationList) {
    const area = $('cast');
    const open = new Set(Array.from(area.querySelectorAll('details[open]')).map(item => item.dataset.character));
    const loc = new Map(locationList.map(place => [place.id, place.name]));
    if (!cast.length) emptyCopy(area, 'Ainda não há personagens. Crie uma ficha ou comece com Amora e King.');
    else area.replaceChildren(...cast.map(character => {
      const card = dom('article', undefined, 'card');
      const head = dom('div', undefined, 'card-head');
      const info = dom('div');
      const inScene = eligible(character);
      const scope = character.scope === 'scene' ? 'De cena' : 'Global';
      info.append(dom('h3', character.name), dom('p', `${CONTROL[character.control] ?? 'Controle humano'} · ${scope} · ${loc.get(character.location_id) ?? 'Sem local'}${!inScene ? ' · Fora desta cena' : ''}`, 'blurb'));
      head.append(avatar(character.name, character.id, false, character), info);
      const actions = dom('div', undefined, 'row');
      const speak = command('Falar como', () => {
        $('speaker').value = character.id;
        $('turn-kind').value = 'dialogue';
        $('turn-text').focus();
      });
      speak.setAttribute('aria-label', `Falar como ${character.name}`);
      speak.disabled = !inScene;
      const edit = command('Editar', () => editCharacter(character));
      edit.setAttribute('aria-label', `Editar ficha de ${character.name}`);
      actions.append(speak, edit);
      const current = activeSceneOf(active);
      if (current && !inScene && character.scope !== 'scene') {
        const move = command('Trazer para cá', () => operation(async () => {
          const latest = activeSceneOf(active);
          if (latest?.id !== current.id) return;
          const body = characterBody(character, { scene_id: null, location_id: latest.location_id });
          renderCampaign((await request(`${activePath()}/characters/${encodeURIComponent(character.id)}`, 'PUT', body)).campaign);
          message('scene-status', `${character.name} está nesta cena.`, 'ok');
        }, 'scene-status'));
        move.setAttribute('aria-label', `Trazer ${character.name} para a cena atual`);
        actions.append(move);
      }
      const sheet = dom('details');
      sheet.dataset.character = character.id;
      sheet.open = open.has(character.id);
      const description = dom('dl');
      for (const [label, value] of [['História', character.history], ['Objetivo', character.goal]]) {
        description.append(dom('dt', label), dom('dd', safe(value) || 'Ainda não definido.'));
      }
      if (safe(character.reference).trim()) {
        description.append(dom('dt', 'Resumo de referência da ficha'), dom('dd', character.reference));
      }
      sheet.append(dom('summary', 'Ver ficha'), description, uuidRow(character.id, character.name));
      card.append(head, actions, sheet);
      return card;
    }));
  }

  function renderCampaign(campaign) {
    if (!campaign || typeof campaign.id !== 'string') throw new Error('A mesa não retornou uma campanha válida.');
    const switching = active?.id !== campaign.id;
    const nextScene = activeSceneOf(campaign);
    const changingScene = activeSceneOf(active)?.id !== nextScene?.id;
    if (switching || changingScene) {
      stopAuto();
      playback.flush();
      text('roll-announcement', '');
      resetCharacterEditor();
      $('remote').checked = false;
      $('speaker').value = '';
      $('turn-kind').value = 'direction';
      $('turn-text').value = '';
      $('scene-editor').open = false;
      message('scene-status');
    }
    active = campaign;
    if (!campaigns.some(item => item.id === active.id)) campaigns.push({ id: active.id, name: active.name });
    for (const id of ['scene', 'world', 'cast-panel']) $(id).hidden = false;
    text('campaign-title', active.name);
    text('scene-title', nextScene ? `Crônica · ${nextScene.name}` : 'Crônica');
    renderCampaigns();
    const cast = actors(), locationList = places();
    const scenes = array(active.world?.scenes).map(row => ({ value: row.id, name: row.name }));
    const loc = locationList.map(p => ({ value: p.id, name: p.name }));
    $('scene-switcher').hidden = !active.world;
    $('world-lore').hidden = !active.world;
    if (switching) $('world-lore').open = false;
    options($('active-scene'), scenes, scenes.length ? null : 'Crônica sem cena nomeada');
    $('active-scene').value = nextScene?.id ?? '';
    options($('scene-place'), loc, 'Selecione o local');
    $('scene-form').querySelector('button').disabled = !loc.length;
    options($('character-scene'), scenes, 'Cena atual');
    const localOption = $('character-scope').querySelector('option[value=scene]');
    localOption.disabled = !scenes.length;
    if (!scenes.length) $('character-scope').value = 'global';
    updateCharacterScope();
    const snapshot = JSON.stringify([active.world?.tone, active.world?.history, active.world?.rules]);
    if (switching || snapshot !== lastWorldValues) {
      $('world-tone').value = safe(active.world?.tone);
      $('world-history').value = safe(active.world?.history);
      $('world-rules').value = array(active.world?.rules).map(safe).join('\n');
      lastWorldValues = snapshot;
    }
    renderCast(cast, locationList);
    options($('speaker'), cast.filter(eligible).map(c => ({ value: c.id, name: c.name })), 'Mestre');
    options($('character-location'), loc, 'Local indefinido');
    options($('source-place'), loc, 'Selecione a origem');
    options($('target-place'), loc, 'Selecione o destino');
    $('save-link').disabled = loc.length < 2;
    renderMap(locationList, array(active.links));
    renderBackdrop(locationList.find(p => p.id === nextScene?.location_id));
    const entries = array(active.transcript);
    const visible = nextScene ? entries.filter(item => item.scene_id === nextScene.id) : entries;
    renderTranscript(visible, cast, switching || changingScene, playback);
    $('campaign-id').replaceChildren(uuidRow(active.id, 'campanha'));
    $('delete-confirm').hidden = true;
    setControlState();
  }

  function select(id) {
    if (active?.id === id || busy) return;
    stopAuto();
    return operation(async () => renderCampaign((await request(`/${encodeURIComponent(id)}`)).campaign));
  }

  async function connect() {
    if (!operator.get()) return lock();
    return operation(async () => {
      const result = await request();
      campaigns = array(result.campaigns);
      locked = false;
      $('gate').hidden = true;
      $('studio').hidden = false;
      renderCampaigns();
      if (campaigns.length) {
        const last = campaigns.at(-1);
        renderCampaign((await request(`/${encodeURIComponent(last.id)}`)).campaign);
      }
    });
  }

  function bindForm(id, fn, area) {
    $(id).addEventListener('submit', event => {
      event.preventDefault();
      operation(() => fn(event.currentTarget), area);
    });
  }

  bindForm('campaign-form', async form => {
    const name = formVal(form, 'name');
    if (!name) throw new Error('Dê um nome à campanha.');
    const preset = formVal(form, 'world_preset');
    renderCampaign((await request('', 'POST', { name, ...(preset ? { world_preset: preset } : {}) })).campaign);
    form.reset();
    message('feedback', 'Campanha criada. Você já pode montar o elenco ou guiar a primeira cena.', 'ok');
  });

  $('character-template').addEventListener('change', () => {
    const template = $('character-template').value;
    const input = $('character-name');
    if (Object.hasOwn(TEMPLATES, template) && ['', ...Object.values(TEMPLATES)].includes(input.value.trim())) {
      input.value = TEMPLATES[template];
    }
    if (template) $('character-control').value = template === 'king' ? 'master' : 'ai';
  });

  $('find-references').addEventListener('click', () => operation(async () => {
    const topic = $('reference-topic').value.trim();
    const results = $('reference-results');
    results.replaceChildren();
    if (topic.length < 3) {
      text('reference-status', 'Escreva pelo menos três caracteres.');
      return;
    }
    text('reference-status', 'Consultando referências públicas…');
    try {
      const result = await request('@reference', 'POST', { topic });
      const refs = array(result?.references).map(row => safe(row.text)).filter(x => x.trim()).slice(0, 8);
      text('reference-status', refs.length ? (result.complete ? 'Escolha um trecho, se fizer sentido para a ficha.' : 'Busca parcial. Confira os trechos encontrados.')
        : (result.complete ? 'Nenhuma referência pública encontrada.' : 'Não consegui completar a busca por referências.'));
      for (const snippet of refs) {
        const li = dom('li');
        li.append(dom('p', snippet), command('Inserir na história', () => {
          const history = $('character-history');
          const value = [history.value.trimEnd(), snippet].filter(Boolean).join('\n\n');
          if (value.length > history.maxLength) {
            text('reference-status', 'O trecho não cabe na ficha. Encurte a história antes de inserir.');
            return;
          }
          history.value = value;
          history.focus();
          text('reference-status', 'Trecho inserido no rascunho. Salve a ficha quando estiver pronta.');
        }));
        results.append(li);
      }
    } catch (error) {
      text('reference-status', error.message);
    }
  }));

  $('cancel-character-edit').addEventListener('click', resetCharacterEditor);
  $('character-scope').addEventListener('change', updateCharacterScope);
  bindForm('character-form', async form => {
    const name = formVal(form, 'name');
    const template = formVal(form, 'template');
    const location_id = formVal(form, 'location_id');
    if (!name) throw new Error('Escolha o nome do personagem.');
    const scope = formVal(form, 'scope');
    const body = { name, history: formVal(form, 'history'), goal: formVal(form, 'goal'), control: formVal(form, 'control'), scope };
    if (scope === 'scene') {
      body.scene_id = formVal(form, 'scene_id') || active.world?.active_scene_id || null;
      if (!body.scene_id) throw new Error('Abra uma cena antes de adicionar um personagem dedicado.');
    } else if (location_id || editing) {
      body.location_id = location_id || null;
      body.scene_id = null;
    } else if (activeSceneOf(active) && !template) {
      body.location_id = activeSceneOf(active).location_id;
    }
    if (template && !editing) body.template = template;
    const path = `${activePath()}/characters${editing ? `/${encodeURIComponent(editing)}` : ''}`;
    renderCampaign((await request(path, editing ? 'PUT' : 'POST', body)).campaign);
    resetCharacterEditor();
    $('cast-editor').open = false;
    message('feedback', 'Ficha salva na campanha.', 'ok');
  });

  bindForm('place-form', async form => {
    const name = formVal(form, 'name');
    if (!name) throw new Error('Informe o nome do local.');
    renderCampaign((await request(`${activePath()}/places`, 'POST', { name, kind: formVal(form, 'kind') || 'other' })).campaign);
    form.reset();
    message('feedback', 'Local no mapa.', 'ok');
  });

  bindForm('link-form', async form => {
    const source = formVal(form, 'source'), target = formVal(form, 'target');
    if (!source || !target || source === target) throw new Error('Escolha dois locais diferentes.');
    renderCampaign((await request(`${activePath()}/links`, 'POST', { source, target, distance: formVal(form, 'distance') })).campaign);
    message('feedback', 'Relação do mapa atualizada.', 'ok');
  });

  $('active-scene').addEventListener('change', () => operation(async () => {
    const id = $('active-scene').value;
    const original = safe(active.world?.active_scene_id);
    $('active-scene').value = original;
    if (!id || id === original) return;
    stopAuto();
    renderCampaign((await request(`${activePath()}/active-scene`, 'PUT', { scene_id: id })).campaign);
    message('scene-status', 'Cena aberta. Autorize o provedor novamente se quiser jogar no automático.', 'ok');
  }, 'scene-status'));

  bindForm('scene-form', async form => {
    const name = formVal(form, 'name'), location_id = formVal(form, 'location_id');
    if (!name || !location_id) throw new Error('Escolha um nome e um local para a cena.');
    stopAuto();
    renderCampaign((await request(`${activePath()}/scenes`, 'POST', { name, location_id, activate: true })).campaign);
    form.reset();
    $('scene-editor').open = false;
    message('scene-status', 'Nova cena aberta. Dê a direção inicial como mestre.', 'ok');
  }, 'scene-status');

  bindForm('world-form', async form => {
    const rules = formVal(form, 'rules').split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    if (rules.length > 8) throw new Error('Escreva até 8 regras do mundo, uma por linha.');
    const body = { rules, history: formVal(form, 'history'), tone: formVal(form, 'tone') };
    renderCampaign((await request(`${activePath()}/world`, 'PUT', body)).campaign);
    message('feedback', 'História, regras e tom do mundo atualizados.', 'ok');
  });

  $('export-chronicle').addEventListener('click', () => operation(async () => {
    if (!active || locked) return;
    const id = active.id;
    const snapshot = await request(`${activePath()}/export`);
    if (locked || active?.id !== id || snapshot?.schema_version !== 1 || snapshot.campaign?.id !== id || !Array.isArray(snapshot.transcript)) {
      throw new Error('O histórico retornado não corresponde à sua campanha. Tente novamente.');
    }
    downloadChronicle(snapshot);
    message('scene-status', 'Histórico completo desta campanha preparado para download.', 'ok');
  }, 'scene-status'));

  $('speaker').addEventListener('change', () => {
    $('turn-kind').value = $('speaker').value ? 'dialogue' : 'direction';
  });

  async function runTurn(form) {
    const before = new Set(array(active.transcript).map(line => line.id));
    const content = form ? formVal(form, 'text') : '';
    if (form && !content) throw new Error('Escreva a fala, ação ou direção do mestre.');
    message('scene-status', form ? 'Registrando seu turno…' : 'O mestre e o elenco estão preparando o próximo trecho…');
    const remote = $('remote').checked;
    const result = await request(`${activePath()}/turn`, 'POST', {
      request_id: crypto.randomUUID(),
      text: content, speaker_id: form ? formVal(form, 'speaker_id') || null : null,
      kind: form ? formVal(form, 'kind') : 'direction',
      remote_processing_allowed: remote, auto: !form || (remote && aiCount() > 0),
      scene_director: !form,
    });
    renderCampaign(result.campaign);
    if (form && formVal(form, 'text') === content) $('turn-text').value = '';
    const lines = array(active.transcript).filter(line => !before.has(line.id) && safe(line.text).trim());
    const explain = code => Object.hasOwn(FEEDBACK_CODES, code) ? FEEDBACK_CODES[code] : 'Uma etapa da rodada não foi concluída.';
    const failedActors = new Set();
    const handled = new Set();
    const actors = new Map(array(active.characters).map(actor => [actor.id, actor.name]));
    const warnings = [];
    const castStatus = { human: 'controle humano', played_by_owner: 'já jogou pelo dono',
      queued: 'aguarda a próxima rodada', out_of_scene: 'fora da cena atual' };
    const skipped = array(result.round_cast).slice(0, 32)
      .filter(item => actors.has(item?.speaker_id) && Object.hasOwn(castStatus, item.status))
      .map(item => `${actors.get(item.speaker_id)}: ${castStatus[item.status]}`);
    for (const item of array(result.actor_errors).slice(0, 2)) {
      const name = actors.get(item?.speaker_id);
      if (!name || typeof item.code !== 'string' || failedActors.has(item.speaker_id)) continue;
      failedActors.add(item.speaker_id);
      handled.add(item.code);
      warnings.push(`${name}: ${explain(item.code)}`);
    }
    for (const code of new Set(array(result.warnings).slice(0, 6))) {
      if (typeof code === 'string' && code.trim() && !handled.has(code)) warnings.push(explain(code));
    }
    if (warnings.length) {
      const saved = lines.length === 1 ? '1 registro novo na crônica. ' :
        lines.length ? `${lines.length} registros novos na crônica. ` : '';
      message('scene-status', saved + warnings.join(' ') +
        (skipped.length ? ` ${skipped.join('; ')}.` : ''));
    }
    else if (!lines.length) message('scene-status', 'O turno não trouxe fala ou ação nova. Confira a cena antes de repetir.');
    else if (!remote) message('scene-status', 'Turno registrado. O elenco automático está desligado sem consentimento.', 'ok');
    else {
      const saved = lines.length === 1 ? '1 registro novo na crônica.' : `${lines.length} registros novos na crônica.`;
      message('scene-status', saved + (skipped.length ? ` ${skipped.join('; ')}.` : ''), 'ok');
    }
    return { lines, warnings };
  }

  bindForm('turn-form', async form => {
    stopAuto();
    return runTurn(form);
  }, 'scene-status');

  $('continue-turn').addEventListener('click', () => {
    if (canAuto()) operation(() => runTurn(null), 'scene-status');
  });

  async function autoStep() {
    if (!auto || !canAuto() || busy) {
      stopAuto();
      return;
    }
    const result = await operation(() => runTurn(null), 'scene-status');
    if (!auto || !result || !result.lines.length || result.warnings.length || !canAuto()) {
      stopAuto();
      return;
    }
    if (--auto > 0) timer = window.setTimeout(autoStep, AUTO_INTERVAL_MS);
    else stopAuto('Rodadas automáticas concluídas. O mestre pode guiar a próxima parte.');
    setControlState();
  }

  $('auto-play').addEventListener('click', () => {
    if (!canAuto() || busy || auto) return;
    auto = AUTO_ROUNDS;
    setControlState();
    autoStep();
  });
  $('auto-pause').addEventListener('click', () => stopAuto('Automático pausado. Um turno já solicitado ainda pode chegar.'));
  $('remote').addEventListener('change', () => {
    if (!$('remote').checked) stopAuto();
    setControlState();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      playback.flush();
      if (auto) stopAuto('Automático pausado ao sair da aba.');
    }
  });
  window.addEventListener('pagehide', () => {
    stopAuto();
    playback.flush();
    for (const call of flight) call.abort();
  });

  $('delete-campaign').addEventListener('click', () => { $('delete-confirm').hidden = false; });
  $('delete-cancel').addEventListener('click', () => { $('delete-confirm').hidden = true; });
  $('delete-confirm-button').addEventListener('click', () => operation(async () => {
    const id = active.id;
    stopAuto();
    await request(activePath(), 'DELETE');
    playback.flush();
    text('roll-announcement', '');
    renderBackdrop(null);
    active = null;
    for (const panel of ['scene', 'world', 'cast-panel']) $(panel).hidden = true;
    for (const node of ['cast', 'transcript', 'map', 'map-list', 'campaign-id']) $(node).replaceChildren();
    campaigns = campaigns.filter(c => c.id !== id);
    text('campaign-title', 'Dê vida à sua campanha');
    renderCampaigns();
    message('feedback', 'Campanha temporária apagada. A memória real da Amora não mudou.', 'ok');
  }));

  $('reconnect').addEventListener('click', connect);
  window.addEventListener('pageshow', event => {
    if (event.persisted && !operator.get()) lock();
  });
  connect();
}

if (typeof document !== 'undefined') init();
