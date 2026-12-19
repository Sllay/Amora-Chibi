# Amora C5 — Checks esperados para este diff

Mapa em leitura, sem disparar CI e sem abrir PR. Cruza os 73 arquivos anteriores a este mapa (74 com ele) no
diff C5 acumulado sobre `77816771fbc41312135ca70c2e3dbe0f3983f098`
(23 `core/`, 25 `tests/`, 11 `docs/` (com este mapa), 8 `scripts/probes/`, 5 `web/`,
2 `workers/`) com os filtros `pull_request` dos 43 workflows em
`.github/workflows/`. Serve para, quando houver autorização, não
confundir check ausente com check verde. Não autoriza PR, merge ou deploy.

Lembrete de processo (ver `AMORA_C5_REGRAS_MAIN.md`): o ruleset
`AmoraRules` exige PR, mas **nenhum check e nenhuma aprovação regular**.
Ou seja, nem check ausente nem check vermelho bloqueiam o merge pela
plataforma; quem bloqueia é o combinado do projeto (CI verde, aceite do
C5 e ordem do King). Este mapa é a lista do que conferir manualmente.

## Rodariam num PR para a `main`

| Workflow | Por que dispara neste diff | Equivalente local já existente |
|---|---|---|
| `core-tests.yml` (Core tests) | Sem filtro de paths; PR para `main` (ou `feat/aiven-**`) sempre roda. Outras bases só rodam se casarem com `feat/aiven-**` | `pytest` (suíte Python inteira, após `pip install -e '.[dev]'`) |
| `security-predeploy.yml` (Pre-deploy security) | `pull_request` sem filtro de paths nem de branch | `docker build -t amora-core:security .` + `pip-audit` sobre `deploy/python.lock` e `deploy/voice-worker.lock` (comandos no próprio workflow) |
| `cloud-contracts.yml` | `core/**` e `web/**` alterados | Build da imagem de validação + `python -m pytest -p no:cacheprovider` dirigido, dentro do container (comandos no workflow) |
| `avatar-tests.yml` | `web/**`, `tests/*.test.mjs` e `tests/helpers/**` alterados | `node --test tests/*.test.mjs` (cobre os testes Node novos de C3/C4/C5) e `npm --prefix avatar test` |
| `messaging-workers.yml` | `workers/common/**`, `workers/discord/**` e `tests/discord_worker_runtime.test.mjs` alterados | `node --test` da lista do workflow (inclui `tests/discord_worker_runtime.test.mjs`) e `node --check workers/discord/worker.mjs` |
| `capability-grounded-intent.yml` | `core/amora/cognition/**` alterado | `python -m pytest -q` dirigido do workflow |
| `cognitive-capability-projection.yml` | `core/amora/cognition/models.py` alterado | `python -m pytest -q` dirigido do workflow |
| `cpgi-certification.yml` | `core/amora/cognition/**`, `core/amora/messaging/**` e `tests/test_reply_jobs_candidate.py` alterados | `python -m pytest -q tests/test_cpgi_run01.py tests/test_cpgi_run02.py tests/test_cpgi_run03.py tests/test_cpgi_run04.py tests/test_realtime_run01_candidates.py tests/test_realtime_run01_delivery.py tests/test_run06_causal_conversation.py` + recorte `-k` de `tests/test_reply_jobs_candidate.py` do workflow |
| `impact-shadow.yml` | `core/amora/cognition/**` e `core/amora/messaging/**` alterados | `python -m pytest -q tests/test_ci_impact_shadow.py` |
| `perceptual-expression-memory.yml` | `core/amora/messaging/**` e `core/amora/storage/**` alterados | `python -m pytest -q` dirigido do workflow |
| `provider-certification.yml` | `core/amora/cognition/**` alterado (inclui `providers_inferway.py`) | `python -m pytest -q` dirigido do workflow |
| `response-modality-competition.yml` | `core/amora/messaging/**` e `core/amora/cognition/**` alterados | `python -m pytest -q` dirigido do workflow |
| `aiven-postgres-lab.yml` | `postgres_runtime_identity.py`, `postgres_runtime_world.py`, `core/amora/messaging/store.py` e `tests/test_reply_jobs_candidate.py` casam com os paths | Suíte dirigida do workflow; sem Aiven real, tratar como contrato local, não como prova de banco |

## Relevantes que NÃO rodariam por filtro

| Workflow | Por que não dispara | Risco de leitura errada | Equivalente local já existente |
|---|---|---|---|
| `altare-combined-image.yml` (check de PR) | Paths são `deploy/altare/combined/**`, `tests/test_altare_combined.py`, `Dockerfile` e `workers/discord/Dockerfile`; o diff muda `workers/discord/worker.mjs` e o Core, mas nenhum desses paths | A imagem combinada Core+Discord **não** é construída/checada no PR, apesar de o código que ela empacota ter mudado; ausência aqui não é verde de empacotamento | `python3 -m unittest discover -s tests -p test_altare_combined.py` e `bash deploy/altare/combined/build-smoke.sh <sha-local>` |
| `action-capability-contracts.yml` | Paths são `core/amora/actions/**` e quatro testes de actions; o diff muda cognição/diálogo, não `actions/` | Contrato de actions não é exercitado por este PR; só a suíte inteira do `core-tests` cobre esses testes | `python -m pytest -q` dirigido do workflow (os quatro testes de capability/actions dele) |
| `web-browser-worker.yml` | Paths são `workers/browser/**` e `core/amora/web_tools/**`; o diff muda `web/` e `core/amora/web/routes.py`, que não casam | Mudança de superfície Web não dispara o check do worker de navegador; quem cobre é `avatar-tests` (Node) + `core-tests` (Python) | `python -m pytest tests/test_web_browser_run2.py tests/test_web_remote_reader_low_memory.py tests/test_web_tools_run1.py tests/test_web_search_relevance.py tests/test_web_groq_query_planner.py tests/test_web_discord_link_delivery.py -q` |
| `altare-migration-contracts.yml` | Paths são `tools/ops/altare_*.py`, `deploy/altare/**`, workflows `altare-*.yml`, `host_preflight.py` e `pcs4_dev.py`; nenhum alterado | Contrato de migração Altare não roda; não inferir nada sobre migração a partir deste PR | `python -m pytest -q` dirigido do workflow |
| `visual-engine-v5-run01..04.yml` | Só `push` em branches `feat/visual-engine-v5-*` (sem `pull_request`), embora run03/run04 incluam `core/amora/**` e `web/**` | Nunca aparecem como check de PR; ausência é esperada, não falha nem verde | Sem equivalente de PR; só disparo manual/branch própria |
| `android-build.yml`, `voice-kitchen.yml`, `voice-emotion-kitchen.yml`, labs Aiven de preflight/bridge/staging, contratos Northflank | Nenhum path alterado casa (`android/**`, `tools/voice_kitchen/**`, arquivos Aiven/Northflank específicos) | Não são relevantes para este diff; ausência não pede ação | — |

## Arquivos do diff que, sozinhos, não disparam quase nada

- `scripts/probes/c5_*` (8 arquivos): nenhum workflow tem
  `scripts/probes/**` nos paths. Neste diff eles só são exercitados
  indiretamente, pelos testes que os importam (`core-tests` no Python,
  `avatar-tests` no Node). Um PR futuro só de probes rodaria apenas
  `core-tests` + `security-predeploy` (sem filtro) — e o `pytest` inteiro
  continuaria sendo a rede de segurança do lado Python, mas nenhum check
  Node rodaria para um probe `.mjs` isolado.
- `docs/**` (11 arquivos, incluindo este): nenhum workflow de teste tem
  `docs/engineering/AMORA_C5*` nos paths. Doc sozinha não gera check de
  conteúdo; só os dois workflows sem filtro rodariam.
- `tests/fixtures/c5_blind/*.json`: nenhum workflow lista
  `tests/fixtures/**`; quem valida o corpus é o teste que o lê
  (`tests/c5_blind_corpus.test.mjs`, via `avatar-tests`, e os testes
  Python do C5, via `core-tests`).

## Leitura final para a autorização futura

1. Esperar, no mínimo, os 13 workflows da primeira tabela verdes num PR
   para a `main`; qualquer um ausente pede conferir a base, os filtros e se o
   GitHub aceitou e iniciou o workflow; ausência não é verde.
2. Rodar localmente o equivalente do `altare-combined-image` antes de
   qualquer empacotamento, porque o PR não o exercita.
3. Não tratar a ausência dos demais workflows listados como aprovação:
   eles simplesmente não foram disparados por filtro.
4. Mesmo com tudo verde, merge continua exigindo aceite do C5 e ordem do
   King; publicação de imagem e deploy seguem manuais e separados (ver
   `AMORA_C5_GATILHOS_REPO.md`).

## Verificação local

- Cruzamento repetido com os gatilhos versionados: mesmos 13 workflows esperados, nenhum executado na CI.
- Contrato local da imagem combinada: 7 testes passaram. O build não foi
  executado (Docker indisponível nesta cópia); contrato não substitui imagem.
- Separado do C5: o YAML de `altare-package-sealed-images.yml`, manual,
  falha no parser local na linha 37 (dois-pontos seguidos de espaço no
  escalar de `run`). A mesma linha já existia em `7781677`. A falha local
  não comprova o estado do workflow no GitHub; verificar antes de usar
  essa publicação manual. O workflow não foi alterado nem disparado.

### Contratos offline conferidos por Uriel em 19/12/2026

Base `77816771` + patch de revisão: árvore `44fa73d52eb0eda8196ad0772042db658d3984b8` (74 arquivos no diff à época).

- **Web Browser Worker:** `compileall` em `workers/browser` e `core/amora/web_tools` passou; 180 testes Python do recorte acima passaram. Sem build da imagem nem smoke no Chromium.
- **Visual V5 run03:** 6 testes Python de `test_visual_stream_v5.py` e `test_avatar_v09.py`, 1 teste Node de `body-controller.test.mjs` e 15 de `web_turn_voice.test.mjs` passaram. Na primeira execução Python, 3 falharam no parse de proxy pelo httpx; a reexecução passou sem as variáveis de proxy no processo. Para o body-controller, o Node 24 local recusou `--experimental-default-type=module`; o teste passou sem essa flag, enquanto o workflow usa Node 22. Cubism e MOC3 real não foram validados.

Resultados locais relatados pela Uriel; não equivalem a CI executada nem ao aceite do C5.
