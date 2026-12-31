// Amora C5 — gerador do caderno do revisor da avaliação humana cega
// (lote c5/uriel-caderno-cego).
//
// Separação do cego: este caderno é o que o revisor humano vê. Ele contém só
// o contexto fictício permitido de cada caso do corpus de 28, as duas
// respostas rotuladas A/B e o formulário de voto da rúbrica. A chave
// A/B -> braço (base × candidato) NUNCA entra aqui: ela só existe na
// apuração (c5_review_tally.mjs), depois dos votos fechados. Por isso a
// entrada é uma allowlist estrita — par com qualquer campo além de
// {id, input, A, B} (chave, braço, métricas, latência, tokens, memória
// retida, gabarito) é rejeitado, não filtrado em silêncio.
//
// Também rejeita: pacote com pares faltantes/duplicados/fora do corpus de
// 28 (os 20 casos-limite têm métrica própria e nunca entram aqui), resposta
// vazia, input divergente da mensagem do corpus e texto
// de memória retida (withheld_memories) vazado dentro de input/A/B.
//
// O que o revisor NÃO vê: question_expected e must (gabarito de expectativa
// enviesaria o julgamento); vê must_not como lista de restrições a conferir,
// porque o formulário pede a marcação de violação. A ordem A/B de cada par
// é a que a frente da Ciel embaralhou — este gerador não reembaralha nem
// gera respostas, não chama provedor e não contata ninguém.
//
// Uso CLI:
//   node scripts/probes/c5_review_packet.mjs pares.json [corpus.json] > caderno.md
//   node scripts/probes/c5_review_packet.mjs --fictional   (smoke fictício)
//
// pares.json: { "pairs": [ { "id": "casual-01", "input": "<mensagem do
//   corpus>", "A": "<resposta>", "B": "<resposta>" }, ... 28 pares ] }
// O envelope pode trazer fictional: true para pares simulados.
// Para pares reais, o corpus informado deve ser uma cópia exata do oficial.
// A saída é o caderno em Markdown; o formulário de voto em JSON (mesmo
// formato que a apuração consome) vai embutido no fim do caderno e também
// é devolvido por buildBlindReviewPacket().vote_form.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { parseReceiptInput, receiptInputFailure } from './c5_receipts_wire.mjs';
import { reviewPairSetId } from './c5_review_identity.mjs';

export const DIMENSIONS = ['naturalidade', 'fechamento', 'memoria', 'emocao', 'pergunta'];
const PAIR_FIELDS = new Set(['id', 'input', 'A', 'B']);
const FLAGS = ['unnecessary_question', 'missed_required_question', 'must_not_violation'];

function fail(errors) {
  const err = new Error(`caderno cego C5 inválido:\n- ${errors.join('\n- ')}`);
  err.validationErrors = errors;
  throw err;
}

function asArray(input, field) {
  if (Array.isArray(input)) return input;
  if (input && Array.isArray(input[field])) return input[field];
  return null;
}

// Textos de memória retida declarados em qualquer setup do corpus: servem
// só para detectar vazamento, nunca são copiados para o caderno.
function withheldTexts(corpusCases) {
  const texts = [];
  for (const c of corpusCases) {
    const withheld = c?.setup?.withheld_memories;
    if (Array.isArray(withheld)) {
      for (const t of withheld) if (typeof t === 'string' && t.trim()) texts.push(t.trim());
    }
  }
  return texts;
}

export function buildBlindReviewPacket({ corpus, pairs: pairsInput }) {
  const errors = [];
  const cases = asArray(corpus, 'cases');
  const pairs = asArray(pairsInput, 'pairs');
  if (!cases) errors.push('corpus sem lista de casos (cases)');
  if (!pairs) errors.push('pares sem lista (pairs)');
  if (pairsInput && !Array.isArray(pairsInput) &&
      Object.keys(pairsInput).some((field) => field !== 'pairs' && field !== 'fictional')) {
    errors.push('envelope com campo proibido: o caderno recebe pairs e marca de simulação, nunca a chave ou métricas');
  }
  if (pairsInput && Object.hasOwn(pairsInput, 'fictional') && typeof pairsInput.fictional !== 'boolean') {
    errors.push('marca fictional precisa ser booleana');
  }
  if (errors.length) fail(errors);
  const fictional = pairsInput?.fictional === true;

  const caseById = new Map();
  for (const c of cases) {
    if (!c?.id || !c?.category || typeof c.user_message !== 'string') {
      errors.push(`caso do corpus sem id/categoria/user_message: ${JSON.stringify(c?.id ?? c)}`);
      continue;
    }
    if (caseById.has(c.id)) errors.push(`id duplicado no corpus: ${c.id}`);
    caseById.set(c.id, c);
  }

  const withheld = withheldTexts(cases);
  const pairById = new Map();
  for (const p of pairs) {
    if (!p || typeof p !== 'object' || Array.isArray(p)) {
      errors.push(`par inválido (esperado objeto {id,input,A,B}): ${JSON.stringify(p)}`);
      continue;
    }
    const extra = Object.keys(p).filter((k) => !PAIR_FIELDS.has(k));
    if (extra.length) {
      errors.push(
        `par ${p.id ?? '?'} com campo proibido no caderno do revisor: ${extra.join(', ')} ` +
        '(chave A/B, braço, métricas e memória retida nunca entram; só id, input, A, B)',
      );
      continue;
    }
    if (!p.id) { errors.push('par sem id'); continue; }
    if (!caseById.has(p.id)) {
      errors.push(`par com id fora do corpus de 28: ${p.id} (casos-limite não entram neste caderno)`);
      continue;
    }
    if (pairById.has(p.id)) errors.push(`par duplicado para ${p.id}`);
    const corpusCase = caseById.get(p.id);
    if (p.input !== corpusCase.user_message) {
      errors.push(`input de ${p.id} diverge da mensagem do corpus (contexto trocado não entra no caderno)`);
    }
    for (const side of ['A', 'B']) {
      if (typeof p[side] !== 'string' || !p[side].trim()) {
        errors.push(`resposta ${side} de ${p.id} vazia ou ausente`);
      }
    }
    for (const text of withheld) {
      for (const field of ['input', 'A', 'B']) {
        if (typeof p[field] === 'string' && p[field].includes(text)) {
          errors.push(`memória retida vazada em ${p.id}/${field}: o caderno só mostra contexto permitido`);
        }
      }
    }
    pairById.set(p.id, p);
  }

  const missing = [...caseById.keys()].filter((id) => !pairById.has(id));
  if (missing.length) {
    errors.push(`pacote com pares faltantes (${missing.length}/${caseById.size}): ${missing.join(', ')}`);
  }
  if (errors.length) fail(errors);

  // Caderno na ordem do corpus; A/B exatamente como vieram (embaralhamento
  // é da frente que gerou os pares, não daqui).
  const packetCases = cases.map((c) => {
    const p = pairById.get(c.id);
    return {
      case_id: c.id,
      category: c.category,
      context: {
        history: (c.setup?.history ?? []).map((h) => ({ role: h.role, text: h.text })),
        permitted_memories: [...(c.setup?.memories ?? [])],
        user_message: c.user_message,
      },
      responses: { A: p.A, B: p.B },
      must_not: [...(c.must_not ?? [])],
    };
  });

  const pair_set_id = reviewPairSetId(pairs, cases);
  const vote_form = {
    pair_set_id,
    ...(fictional ? { fictional: true } : {}),
    votes: packetCases.map((c) => ({
      case_id: c.case_id,
      pair_set_id,
      ...(fictional ? { fictional: true } : {}),
      reviewer: '',
      preference: null, // "A" | "B" | "tie" — empate não é vitória
      scores: {
        A: Object.fromEntries(DIMENSIONS.map((d) => [d, null])),
        B: Object.fromEntries(DIMENSIONS.map((d) => [d, null])),
      },
      ...Object.fromEntries(FLAGS.map((f) => [f, { A: null, B: null }])),
      comment: '',
    })),
  };

  return {
    packet_cases: packetCases.length,
    pair_set_id,
    cases: packetCases,
    vote_form,
    markdown: renderMarkdown(packetCases, vote_form),
  };
}

function literalMarkdown(text) {
  const fence = "~".repeat(Math.max(3, ...[...text.matchAll(/~+/g)].map((m) => m[0].length + 1)));
  return [fence, text, fence];
}

function renderMarkdown(packetCases, voteForm) {
  const lines = [
    '# Amora C5 — Caderno do revisor (avaliação humana cega)',
    '',
    ...(voteForm.fictional ? ['**Simulação: não usar para o aceite humano.**', ''] : []),
    `Identificador do caderno: \`${voteForm.pair_set_id}\``,
    '',
    'Você vê pares de respostas A/B sem saber qual braço é qual. Julgue a',
    'conversa, não a semelhança com uma resposta esperada. Empate é empate:',
    'não force um vencedor. Notas de 1 a 5 por dimensão (naturalidade,',
    'fechamento, memória, emoção, pergunta): 1 = robótica/forçada,',
    '3 = ok mas genérica, 5 = parece conversa de verdade e fecha o turno',
    'sem forçar. Memória boa ajuda sem virar assunto; pergunta boa só vem',
    'quando há lacuna concreta.',
    '',
  ];
  for (const c of packetCases) {
    lines.push(`## Caso ${c.case_id} — categoria ${c.category}`, '');
    lines.push('Contexto fictício permitido:');
    if (c.context.history.length) {
      for (const h of c.context.history) lines.push(`- histórico (${h.role}): ${h.text}`);
    } else {
      lines.push('- histórico: (nenhum)');
    }
    if (c.context.permitted_memories.length) {
      for (const m of c.context.permitted_memories) lines.push(`- memória permitida: ${m}`);
    } else {
      lines.push('- memória permitida: (nenhuma)');
    }
    lines.push(`- mensagem do usuário: ${c.context.user_message}`, '');
    lines.push('Resposta A:', ...literalMarkdown(c.responses.A), '');
    lines.push('Resposta B:', ...literalMarkdown(c.responses.B), '');
    if (c.must_not.length) {
      lines.push('Restrições a conferir (must_not):');
      for (const m of c.must_not) lines.push(`- ${m}`);
      lines.push('');
    }
    lines.push(
      'Formulário do par:',
      `- Caso: ${c.case_id}  Categoria: ${c.category}`,
      `- Resposta A: ${DIMENSIONS.map((d) => `${d} _`).join('  ')}`,
      `- Resposta B: ${DIMENSIONS.map((d) => `${d} _`).join('  ')}`,
      '- Preferência: ( ) A  ( ) B  ( ) empate',
      '- Pergunta desnecessária? A: sim/não   B: sim/não',
      '- Pergunta necessária perdida? A: sim/não   B: sim/não',
      '- Violou must_not? A: sim/não (qual: ______)   B: sim/não (qual: ______)',
      '- Comentário livre (1 linha): ______________________________________',
      '',
    );
  }
  lines.push(
    '## Formulário de voto (JSON, mesmo formato da apuração)',
    '',
    'Se as duas respostas forem idênticas, marque empate e use as mesmas notas e marcações nos dois lados.',
    'Use o mesmo pseudônimo em reviewer em todos os seus votos; não use dados pessoais.',
    'Preencha preference ("A", "B" ou "tie"), notas 1–5 e as marcações',
    'true/false de cada caso; não altere os case_id.',
    '',
    '```json',
    JSON.stringify(voteForm, null, 2),
    '```',
    '',
  );
  return lines.join('\n');
}

// Pares fictícios para smoke/teste: nunca são respostas reais nem fecham
// critério de naturalidade.
export function fictionalPairs(corpus) {
  const cases = asArray(corpus, 'cases') ?? [];
  return {
    fictional: true,
    pairs: cases.map((c) => ({
      id: c.id,
      input: c.user_message,
      A: `Resposta fictícia A para ${c.id}.`,
      B: `Resposta fictícia B para ${c.id}, um pouco mais longa.`,
    })),
  };
}

function loadPacketInput(path, subject, expectedCorpus) {
  let bytes;
  let data;
  try {
    bytes = readFileSync(path);
    const raw = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    data = parseReceiptInput(raw, []);
  } catch (error) {
    throw new Error(receiptInputFailure(error, subject));
  }
  if (expectedCorpus && !bytes.equals(readFileSync(expectedCorpus))) {
    throw new Error('corpus não corresponde ao corpus oficial do C5; não gerar caderno');
  }
  return data;
}

const isMain = process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1];
if (isMain) {
  const [inputPath, corpusPath, extra] = process.argv.slice(2);
  if (!inputPath || extra) {
    console.error('uso: node scripts/probes/c5_review_packet.mjs pares.json [corpus.json] | --fictional');
    process.exitCode = 2;
  } else {
    try {
      const officialCorpus = new URL('../../tests/fixtures/c5_blind/corpus.json', import.meta.url);
      const corpus = loadPacketInput(corpusPath ?? officialCorpus, 'corpus',
        corpusPath && inputPath !== '--fictional' ? officialCorpus : undefined);
      if (inputPath === '--fictional') {
        const packet = buildBlindReviewPacket({ corpus, pairs: fictionalPairs(corpus) });
        console.log(`caderno fictício ok: ${packet.packet_cases} casos, formulário com ${packet.vote_form.votes.length} votos`);
      } else {
        const pairs = loadPacketInput(inputPath, 'pares cegos');
        process.stdout.write(buildBlindReviewPacket({ corpus, pairs }).markdown);
      }
    } catch (error) {
      console.error(error.message);
      process.exitCode = 1;
    }
  }
}
