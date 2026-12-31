# Etapa 1 C1 em validação local

Base: `77816771fbc41312135ca70c2e3dbe0f3983f098`.

A DM de texto que já usa o executor Cognition executa o recall inteiro
nesse executor de uma thread. A chamada de recall, a seleção e as
transações do store são as mesmas. Caminhos sem esse executor usam a
compilação síncrona existente. O pool do Inferway pertence ao ciclo de vida
da API e à configuração em vigor no startup. Uma configuração diferente
ou uso fora da API usa cliente temporário com os mesmos parâmetros.

## Comparação sintética

`tests/test_performance_benchmark_c02.py` usa o Core e a fixture
`c02-offline-model`. O Hrana usa transporte simulado. Seis amostras por
backend, após aquecimento, com o mesmo corpus e os mesmos dados nas duas
revisões. Foram iguais os IDs selecionados por turno, a contagem de
chamadas, os tokens simulados e o uso de fallback. Cada amostra fez uma
chamada com 12 tokens de entrada e 4 de saída, sem fallback.

| Tempo total do turno no Core | Base p50/p95 em ms | Candidato p50/p95 em ms |
| --- | --- | --- |
| SQLite | 11,93 / 19,97 | 11,43 / 18,02 |
| Hrana simulado, 0 ms | 153,89 / 161,30 | 154,17 / 159,75 |
| Hrana simulado, 5 ms | 489,16 / 491,94 | 504,67 / 508,00 |

No cenário de 5 ms, o p95 subiu. O ensaio dedicado com recall pausado
confirma responsividade durante a operação. O teste de exclusão durante
realização, após o recall, verifica cancelamento da entrada da DM e
ausência de entrega em SQLite e PostgreSQL descartável. A revogação de
uma memória independente já projetada exige verificação separada.
A métrica é tempo até a resposta do Core. Latência de primeiro texto
visível no Discord e latência de Inferway real exigem validação autorizada.

## Comandos e rollback

- `pytest tests/test_performance_benchmark_c02.py` com a mesma suíte e
  `PYTHONPATH` apontando primeiro para o Core de cada revisão.
- `pytest tests/test_inferway_dialogue.py tests/test_c09_cognitive_storage_lane.py tests/test_c10_messaging_storage_lane.py tests/test_messaging_lifecycle_stability.py`
- Em PostgreSQL 18 descartável de loopback, `AMORA_PG_SYNTHETIC_LAB=1 pytest tests/test_reply_jobs_candidate.py -k 'dm_deleted_after_recall or invalidation_before_generation_and_before_delivery or revoked_job_cannot_be_resumed or integrated_durable_ingress_retry'`.

Para rollback, reverta o commit em validação. A alteração de código não
introduz migração, configuração persistente ou mudança no formato das fontes.

## Revogação de memória selecionada na DM durável

Sobre `cb0c73d7`, o teste com provedor sintético pausado após o recall
reproduziu o vazamento. Arquivar a memória independente durante a pausa
ainda entregava seu identificador e texto derivado. O controle sem
revogação já passava. A validação causal do turno agora relê o estado
canônico das memórias selecionadas antes da entrega preparada, inclusive
orientações comportamentais. Se uma fonte perdeu validade ou autorização,
o caminho existente de replanejamento descarta o plano e recompila o
turno. O teste confere o item que o worker poderia reivindicar na fila.
O ensaio cobre revogação durante geração, antes da entrega preparada.
Ainda falta certificar a janela após enfileiramento e interfaces
experimentais de publicação antecipada.

`pytest tests/test_reply_jobs_candidate.py -k 'selected_memory_revocation or dm_deleted_after_recall or invalidation_before_generation_and_before_delivery or integrated_durable_ingress_retry or inflight_correction'`

## Repetição alternada de Hrana com atraso de 5 ms

Mesmo corpus, um aquecimento e seis amostras por braço, com execução
sequencial base → candidato → candidato → base. Base `77816771` e Core
com o C1 mais a revalidação acima. O benchmark de resposta imediata
mede recall e entrega no Core. A fila durável foi exercitada separadamente.

| Rodada | p50/p95 total base → candidato (ms) | p95 do atraso do loop base → candidato (ms) |
| --- | --- | --- |
| 1 | 493,130/504,074 → 493,881/548,525 | 88,116 → 75,707 |
| 2 | 481,275/496,955 → 485,854/497,108 | 79,453 → 76,871 |

As fontes selecionadas coincidiram nos quatro braços. O p95 total subiu
44,451 ms na primeira rodada e 0,153 ms na segunda. A regressão de
magnitude semelhante não se repetiu. O p95 do atraso do loop caiu nas
duas rodadas. O teste com recall pausado também confirma que o loop
continua atendendo eventos nesse intervalo. Seis amostras por braço
permitem um diagnóstico local, com p95 igual ao maior valor observado.

### Revogação após enfileirar

O teste exercita arquivamento da memória antes de reivindicar o item e
após a reivindicação, antes da autorização de envio. O Core vincula os IDs
selecionados ao item durável e à seção antecipada, verifica a memória no
claim e cancela itens com evidência revogada. A seção antecipada usa o
mesmo claim. O worker faz nova consulta antes de enviar itens já
reivindicados, inclusive antes de cada trecho segmentado. O final do
transporte realtime revalida no Core. Os controles mantêm texto e
referência quando a memória continua autorizada.

Os testes cobrem itens novos com metadados de fonte. Itens legados não
possuem referências que permitam reconstruir essa dependência. A última
checagem e o POST ao Discord são operações distintas. Uma revogação
posterior à última checagem não pode cancelar atomicamente um POST em
trânsito. O ensaio usa transporte sintético.

- `pytest tests/test_reply_jobs_candidate.py -k 'selected_memory_revocation or detail_section_can_be_sent or dm_deleted_after_recall or invalidation_before_generation_and_before_delivery'` com SQLite e PostgreSQL descartável.
- `node --test tests/discord_worker_runtime.test.mjs tests/discord_realtime_delivery.test.mjs`
