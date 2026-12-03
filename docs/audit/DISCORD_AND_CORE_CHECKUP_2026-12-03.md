# Check-up da Amora — 03/12/2026

**Escopo:** trilha integrada das RUNs 1–5 (Core, workers Discord e voz, Web/Safari, Android, dados, CI e empacotamento). Inventário de 1.252 arquivos versionados no ponto de auditoria `ca5949b`; a amostra opcional de voz em call veio depois em `e7187e8`. Não foram lidos mídia privada, segredos ou dados de produção nesta auditoria, nem excluídos arquivos. Teste estático não comprova uso em produção.

## Problemas reproduzidos

| Prioridade | Problema | Evidência e próximo passo |
| --- | --- | --- |
| P1 | **Print do navegador não chega pela versão real do Discord worker.** | `workers/discord/entrypoint.mjs` inicia `DiscordExpressionWorker`. O override `sendOutbound` de `workers/discord/expression-worker.mjs` não alcança a captura e o tratamento de entrega incerta na classe base `workers/discord/worker.mjs`. Em fixture autorizada sem rede, saía texto, nenhuma chamada de captura e nenhum multipart. Testar a subclasse efetiva e encaminhar itens de captura/reclamação à implementação base, sem misturar com figurinhas. |
| P1 | **Rotas administrativas não completam algumas mutações no PostgreSQL.** | `core/amora/identity/admin_routes.py`: checagem de revisão de catálogo no import de Pessoas (original: 388–393), substituição de bindings (504–505) e remoção da projeção familiar (210–213). A revisão SQL real rejeitou as consultas com `PG_RUNTIME_SQL_NOT_REVIEWED` numa prova isolada. A remoção familiar pode expirar parte do estado antes de falhar. Priorizar transações atômicas e teste PG18 de escrita/reinício para esses verbos, sem rodar import real. |
| P1 | **Resposta malformada de STT pode virar fala fictícia ou erro 500.** | Em `core/amora/audio/stt.py`, fixtures HTTP 200 com `text:null` viraram texto literal `None`; `segments:null` e resposta JSON em lista escaparam como erros de tipo. A rota `/v1/audio/transcribe` captura apenas `SttError`. Validar o envelope antes de criar uma fala e separar explicitamente consentimento de STT do consentimento posterior de cognição. Não reutilizar a rota atual para escuta de call sem contrato próprio. |
| P2, fora da produção atual | **Workflow manual Altare inválido em YAML.** | `.github/workflows/altare-package-sealed-images.yml:37` e segundo `run:` equivalente colocam `--only-binary=:all:` num escalar sem aspas. O parser reproduz a falha de mapeamento; GitHub já registrava falha do arquivo antes destas runs. Trocar os dois comandos por bloco YAML quando retomar Altare. Não acionar Altare nem mexer em suas credenciais. |

## Fora do fluxo ativo, de propósito

- **Call:** entrada/saída estão ligadas a um piloto desligado e a uma única sala de teste permitida. A amostra fixa opcional do Fish não abre escuta. O isolamento dos pacotes por ID de falante em `voice-segments.mjs` é uma base com testes sintéticos; ainda não alimenta STT, memória nem resposta ao vivo.
- **Web/Safari:** `index.html` carrega `app-v2.js`; `app.js` é legado, não confirmado como seguro para apagar. A navegação do bot na DM autorizada e a interface Web são fluxos distintos.
- **Android:** cliente e ponte são voltados ao Termux local. O switch de cognição após STT não transforma a transcrição em offline. Não foi executado Android físico/Gradle nesta máquina.
- **Provedores e banco:** OneAI/Numes, Altare, caminhos SQLite do lab e certas alternativas estão desativados por configuração ou preservados para testes/rotação. Não são evidência de código morto. Não apagar com base em buscas estáticas.

## Evidência de cobertura

- Inventário: 383 arquivos no Core, 366 em testes, 231 em docs, 64 ferramentas, 55 Android, 40 workflows, 35 workers, 23 Web, demais arquivos de avatar, build e configuração.
- Sintaxe: 757 fontes Python, 92 JS e 20 JSON/manifests passaram; 39 dos 40 YAML passaram, com o Altare como exceção confirmada.
- Gate de superfícies: 204 testes Python e 91 Node passaram; smoke opcional de DAVE foi pulado nessa bateria, mas passou em prova separada com Node 22.23.4. As baterias sobrepõem casos e não devem ser somadas como cobertura única. A amostra de call em separado teve 164 Node e 9 Python com transporte/provedor simulados, incluindo conversão WAV → Opus real em máquina local.
- Provas manuais pendentes: áudio Fish na DM em produção, conteúdo da imagem original, figurinha nativa no Discord real, resposta longa sob a cota da conta, handshake DAVE/UDP e reprodução STT-free em staging. Nem análise estática nem mocks substituem essas provas.
