# Temporary bypass — conversational response semantic filter

**Status:** disabled by default in production until the output gate can be corrected.

## Operation

- `AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED=0` or unset (default): accept schema-valid, non-empty provider `RealizationFrame` speech even if its move kinds, questions, help offers, closing mode or DialoguePlan depth do not match the Core's conversational plan.
- `AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED=1` (also true/yes/on): restore the original strict conversational validation.
- The switch is read at runtime for production responses and at provider-wrapper registration for repair behavior; **restart the service after changing it** to keep both aligned.
- The unchanged strict `RealizationValidator.validate(...)` API and explicit experiment/certification calls still enforce the original contract.

## Scope / non-goals

- Keep provider-generated *words* in `display_text`. No keyword censorship, regex content trimming, semantic rewrite, forced replacement or fallback just because the answer includes an unplanned question/offer/length.
- JSON/schema validation, basic non-empty text, and provider transport failures are still enforced. Malformed provider output can still be rejected.
- Unauthorized or duplicate `self_choices` are ignored **without rejecting the spoken reply**. Authorized self-choices continue through `commit_self_choices` and its canonical authority checks.
- Privacy scopes, authentication, memory access, relationship/identity authority, tool/action execution permissions and external provider policies are **not** bypassed.
- `SpeechNormalizer` still makes voice-specific presentation changes (e.g., stage cues, emoji, markdown), while preserving the original display text. `SpeechSegmenter` still divides speech into TTS-sized segments. Neither is a content policy filter; both need separate fidelity investigations if speech still sounds fragmented.
- This bypass makes no claim that a hosted LLM will produce answers without its own provider-level refusals.

## Validation

Run:

```bash
pytest -q tests/test_temporary_response_filter_bypass.py tests/test_v10_dialogue_emotion_integration.py tests/test_phase2_v3_staging.py tests/test_ch3_provider_resilience.py
```

Compare the exact provider `moves[].text` with `display_text` and the concatenated speech segments (allowing only documented TTS presentation normalization). Verify the switch can be restored before any rollout.

## Validação pontual no replay legado

A rodada sobre `f862db62` corrige dois defeitos de saída com a configuração
padrão. A flag do filtro amplo continua desligada. O replay histórico
`tests/eval_memory_scenes.py` mantém as mesmas fixtures e as mesmas 20
checagens. Ele usa o adaptador Inferway com `MockTransport`. Mede o contrato
do Core e do adaptador. As falas vêm da fixture.

- **Ficção legada.** O validador rejeita Amora como sujeito explícito em
  uma fronteira reconhecida de oração narrativa. Foram testadas conjugação
  mista e narração gramatical em terceira pessoa. Primeira pessoa implícita
  e explícita, ações de NPCs e discurso delimitado continuam disponíveis.
  O teste exercita abertura, continuação, ACK, reenvio e isolamento da
  ficção. A regra lexical cobre as construções testadas. Pronomes sem nome,
  inversão do sujeito e prosa com discurso indireto livre requerem outros
  ensaios de atribuição.
- **Web comum.** Depois de validar o frame, o Core compara a resposta
  inteira com a fala atual por NFC, caixa, espaços e pontuação terminal.
  O limiar é de cinco palavras e 24 caracteres. Trechos citados em uma
  resposta maior e pedidos reconhecidos de repetir, traduzir, narrar ou
  operar sobre memória seguem o fluxo existente. Um eco confirmado produz
  uma abstenção local antes de colocar texto ou áudio na fila. Os testes SSE
  e síncrono registram uma única chamada simulada em cada caso.

O replay histórico partiu de 13/20. As duas checagens de saída elevam o resultado a 15/20 depois
da correção. As cinco checagens restantes precisam de trilhas próprias:

| Checagem histórica | Contrato e próxima trilha |
| --- | --- |
| `vague_unassisted_recall_has_evidence` | Com memórias somente locais, o ensaio Web de laboratório encontra múltiplas candidatas e pede distinção. Validar escolha local e atribuição em uma bateria separada. |
| `ambiguous_name_exposes_both_candidates` | Homônimos sem consentimento remoto pedem distinção localmente. Testar permissão e ambiguidade em eixos separados, com dados sintéticos. |
| `qualified_candidate_reaches_wire` | O laboratório seleciona a cachorra localmente. Avaliar divulgação somente com consentimento sintético explícito no momento da gravação. |
| `vague_person_retrieval_unassisted` | O laboratório recupera Lia localmente quando há uma única candidata. O controle remoto sintético ainda pode selecionar os dois Auroras fora de contexto. Investigar seleção e autorização em outra rodada. |
| `web_specialized_rp` | Com flags desligadas, a Web usa chat comum. No laboratório o wire usa `narrate_scene` e a fixture histórica oferece um movimento incompatível. O Chromium usa um frame válido. Manter o ensaio de ativação separado do legado. |

Os controles de memória e ativação acima vêm do aceite independente sobre
a base. Esta correção preserva esse escopo. Num teste de realização, o Core
delimita quem fala, destinatário, cena, perspectiva, fatos autorizados e
formato. A fala atual continua como mensagem do usuário.
