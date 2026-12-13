# Amora Cognitive Evolution V2 — diário permanente de RUNs

**Plano:** [PLAN.md](PLAN.md) | **Issue de origem:** [#376](https://github.com/Sllay/Amora-Chibi/issues/376)

Este diário é o handoff operacional entre pessoas, chats e agentes.
Atualizar **no mesmo PR de cada RUN**, incluindo resultados negativos e
correções. Não apagar registros antigos: adendar com data e referência.
Dados privados, tokens, prompts brutos, URLs assinadas e dumps de banco
não são permitidos neste arquivo.

## Estados e critérios de avanço

| Estado | Significado |
|---|---|
| PLANNED | Escopo aceito, sem implementação certificada |
| IN_PROGRESS | Implementação ativa, gate aberto |
| IMPLEMENTED | Código completo revisado, ainda sem toda validação |
| CI_PASS | Testes e contratos relevantes verificados no commit exato |
| LIVE_PENDING | Teste real necessário não realizado |
| LIVE_CERTIFIED | Cenários reais exigidos comprovados no ambiente |
| BLOCKED | Impedimento identificado, evidência e próximo passo registrados |
| COMPLETED | Gate completo da RUN satisfeito, incluindo live quando exigido |
| ROLLED_BACK | Reversão executada, causa e efeitos registrados |

CI_PASS e LIVE_PENDING podem coexistir. Não usar COMPLETED como sinônimo de
"PR criado", "arquivo escrito", "teste mock aprovado" ou "merge".
A RUN 00 é exclusivamente documental: seu gate é persistência e revisão das
instruções, não certificação de código ou ambiente. Cada RUN seguinte tem
gate próprio em PLAN.md. Status de produção deve ser verificado separadamente.

## Quadro de progresso

| RUN | Área | Estado inicial em RUN 00 |
|---|---|---|
| 00 | Preparação e continuidade | Gate documental aprovado; PR #377 (conclusão condicionada ao merge) |
| 01 | Durable Cognitive Runtime | CI_PASS — 9/9 no 6163c34; LIVE_PENDING até bateria final |
| 02 | Intelligent Provider Orchestrator | CI_PASS (10/10, bd0d827); cobertura residual registrada |
| 03 | Adaptive Context & Comprehension Engine | CI_PASS (11/11, 978d9f8); escopo residual registrado |
| 04 | Advanced Multimodal Perception | CI_PASS (11/11, cbe211b); escopo residual registrado |
| 05 | Autonomous Web Intelligence | CI_PASS (11/11, a431fb0); escopo residual registrado |
| 06 | Living Conversation Engine | CI_PASS (11/11, 1638748); escopo residual registrado |
| 07 | Cognitive Integration & Certification | IN_PROGRESS |

## RUN 00 — 2026-11-23 — preparação

**Objetivo:** preservar integralmente as decisões da conversa sobre falhas
de provedor, mensagens extensas, imagem+texto, web e experiência social.
Preparar handoff que não dependa do agente original.

**Evidência de origem:** issue #376; log de 23/11/2026 com stream Numes HTTP 200
cancelado pelo caller em 87 s, Groq 413, fallback sem tempo, e reflexão
independente já concluída. PLAN.md mantém os números e caminhos de código
observados. Não afirmar que esta é a causa de todas as falhas de produção.

**Decisões aceitas:** sete RUNs, um orquestrador cognitivo com módulos
especializados, estado persistente do Core, priorização de resiliência antes
de decomposição, visão/web/diálogo e certificação final. Preservar identidade,
ACIR, memória, voz e permissões; não instalar frameworks inteiros ou Chromium
permanente; manter Northflank e não iniciar outro Discord no Altare.
A fila deve permitir retorno de respostas após falhas recuperáveis, sem
reenviar a mensagem e sem retries ilimitados agressivos.

**Trabalho realizado:** criação do plano e deste diário; ligação às
instruções de agentes e checkpoint do projeto nesta revisão. O plano separa
baseline observado, metas, arquitetura proposta e decisões ainda a fechar.
Não muda schema, código, configuração, deploy, memória real ou secrets.

**Erros/correções:** incidente operacional original documentado no plano;
nenhum hotfix aplicado nesta RUN. Nenhuma certificação runtime alegada.
O problema de instalação no Altare é outro assunto, fora do escopo.

**Validação RUN 00:** conferir leitura dos documentos no GitHub, links relativos,
cobertura I01–I10/RUN 01–07, gates, regras obrigatórias e instruções de continuidade.
Releitura das seis alterações no GitHub e verificação estrutural: PASS para
7 seções RUN, 10 ideias, regras obrigatórias, 16 cenários RUN 01, modelo de
diário e referências cruzadas. [PR #377](https://github.com/Sllay/Amora-Chibi/pull/377),
base de main 41754f8709ec6760bf85c935641d99e4cf205b8f. Nenhum workflow de CI
associado foi retornado na consulta inicial; não declarar CI/runtime PASS.
A conclusão da RUN 00 é efetiva após merge e releitura em main; registrar
SHA final no comentário de #376. O histórico Git prova a persistência.

**Próximo passo:** iniciar RUN 01 com [RUN01_HANDOFF.md](RUN01_HANDOFF.md).
Não declarar nenhuma das sete RUNs pronta antes da implementação e testes.

## RUN 01 — 2026-11-23 — início / subetapas A–B

- Status: IN_PROGRESS; gate aberto. Base documental main 079c42e83760b5e9f15032c7496d5bc19780acda (PR #377); branch feat/cognitive-evolution-run01-durable-runtime; issue #376.
- Inventário: schema.py mantém 18 default e 19 opt-in certificado. migrations_v108.py já contém reflection jobs e generation lease/staging. O lease existente não representa uma fila de respostas. storage_lane.py usa ownership dedicado para SQL remoto. PostgreSQL exige registry de SQL revisado. Worker inbound ainda aguarda receive síncrono.
- Decisão inicial: não modificar schema ativo nem aplicar DDL no Northflank. Começar contrato candidato isolado, testável, que referencia input já persistido e não duplica texto, anexos, tokens ou URLs. Reusar padrões de episode_work/InboundGeneration; integrar ownership/fencing/outbox em etapas seguintes desta mesma RUN, com migration explícita e prova PG.
- Baseline live não medido nesta etapa; confirmar backend efetivo e revisão implantada antes de rollout. Não trocar host nem desativar gateway.
- Gate: aberto; subetapas C–E e integração real pendentes. Nenhuma execução de produção autorizada por este registro.

### RUN 01 — incremento inicial A–B (SQLite candidato)

- Implementação: [ADR e evidências](RUN01_DURABLE_REPLY_ADR.md); DDL em core/amora/storage/reply_job_schema.py e repository em core/amora/messaging/reply_jobs.py. Commits c1fe272, 7b6f3bd, b7928c4, 52bd482 e e4c92c6. Não registrado nas migrations; não ligado ao Core.
- Correções na revisão: FK CASCADE para permitir exclusão autorizada do input; claim impede concorrência dentro da sessão mesmo se job bloqueado antigo voltar à fila. Precisamos provar o fence comum com o outbox antes de ativar.
- Testes adicionados: tests/test_reply_jobs_candidate.py, sete cenários unitários/integração de armazenamento SQLite, relógio simulado, reconciliação, dedupe, lease expirada, duas conexões, retry, invalidação, bloqueio e ACK. Execução CI ainda não comprovada neste registro.
- Pendências desta mesma RUN: SQL PG revisado, prova no lab real, migration/restore/rollback, produtor de entrada com registro original e envelope recuperável, dispatcher/ownership compartilhado, status/outbox, transporte, matriz D01–D16, benchmark e certificação live. Não começar RUN 02. Nenhuma alteração em produção.

### RUN 01 — CI inicial e correção (23/11/2026)

- PR #378, HEAD inicial b310a4a4. Workflows de memória/percepção, modalidade, segurança e containers: PASS. Core tests #45283534381: Python 3.11 com 2.117 passed, 128 skipped e 1 failed; outras versões canceladas pela matriz.
- Falha: test_candidate_dedupes_and_recovers_expired_lease_across_connections, linha 108. As etapas anteriores (dedupe, lease expirada, retomada, fencing, atraso) passaram. A asserção final usava ConversationMessage.text, atributo inexistente.
- Causa confirmada em cognition/models.py: campo de entrada original é raw_text. Commit 05f019e corrige a asserção para comparar raw_text == request.text sem enfraquecer a verificação nem alterar runtime.
- Nova certificação CI necessária; gate RUN 01 aberto. PostgreSQL, integração Core/Discord, migration e live seguem pendentes.

### RUN 01 — incremento PostgreSQL e ownership compartilhado (23/11/2026)

- Baseline de validação do recorte anterior: HEAD 2084e3c, 5/5 workflows PASS,
  matriz Python 3.11–3.14 PASS; 2.118 passed / 128 skipped no 3.11.
  [Core tests 45284563242](https://github.com/Sllay/Amora-Chibi/actions/runs/45284563242).
- Implementação seguinte: SQL fixo SQLite + 14 operações PG revisadas
  (13 operações e lock de claim), DDL PG18 sintético explícito, CI lab
  reaproveitado. Repository único; registry padrão não importa os SQLs
  candidatos. Claims/renovação/release usam a mesma autoridade/token de
  InboundGeneration na transação, preservando prepared em retry.
- Testes: suíte parametrizada com 11 cenários por backend, mais contrato
  de statements. Inclui disputa de jobs de sessões distintas, rejeição de
  metadados, lease preexistente, checkpoint recuperado e stale owner no outbox.
  Novos testes adicionados; não declarar PASS até execução no HEAD atualizado.
- Commits e detalhes em [ADR candidato](RUN01_DURABLE_REPLY_ADR.md).
- Próximos gates: CI real PG18, migration/rollback, produtor e reidratação
  de input autorizado, dispatcher, finalização/reconciliação atômica,
  invalidação e cancelamento concorrentes, ACK do worker, matriz D01–D16
  e live. Nenhum deploy, alteração de schema ativo ou troca de banco.
  RUN 01 permanece IN_PROGRESS.

### RUN 01 — validação do incremento PG18 e ownership (23/11/2026)

- Revisão de código certificada em laboratório: `c65955c4616a16b6c88ba66b1b0bf37d3f786dcc`, PR #378 ainda draft.
- Seis workflows concluídos com sucesso. [Laboratório PG18](https://github.com/Sllay/Amora-Chibi/actions/runs/45288939524): 220 testes aprovados, zero falhas, 3 avisos, 87,19 s. Logs confirmam os 23 casos de test_reply_jobs_candidate.py: 11 SQLite, 11 PostgreSQL 18 e 1 contrato SQL, todos PASS.
- [Core tests](https://github.com/Sllay/Amora-Chibi/actions/runs/45288939669): Python 3.11–3.14 PASS; Python 3.11 com 2.123 aprovados, 139 ignorados, zero falhas, 8 avisos, 144,34 s. Os demais workflows (segurança, containers, memória/percepção e modalidade) PASS.
- Nenhuma falha nova a corrigir; nenhuma alteração de código necessária. Este registro documental não altera a revisão de código validada.
- Evidência limitada à persistência candidata, concorrência, leases e checkpoints em laboratório. Gate geral da RUN 01 continua aberto: migração revisada, reidratação autorizada de input, dispatcher, finalização/invalidação e reconciliação atômicas, ACK Discord, matriz D01–D16 e certificação live. Northflank, Altare e bancos ativos intactos. Próximo passo: integração real com Core, sem ativação prematura.

### RUN 01 — integração candidata Core/Discord (23/11/2026)

- PR #378 permanece draft. A fila foi ligada ao serviço de mensagens via configuração interna explícita e ao ciclo de vida ASGI. Não existe ativação automática, migration de produção ou alteração do registry PG padrão.
- Escopo inicial conservador: texto em DM Discord do proprietário verificado, PERSONAL e consentimento remoto; comandos locais, grupos, web, anexos, visão e expressões recebidas continuam na rota legada. O catálogo de expressões não é persistido no envelope; o caminho candidato produz texto. RUN 04/05/06 devem estender contratos de recuperação multimodal/web/modalidades sem regressões.
- Implementação: durable_reply_runtime.py (admissão, hidratação via audit/input, ACK sem geração, dispatcher, lease renovável, retry_wait, checkpoint e reautorização); messaging/service.py e storage_lane.py (entrada, wake após release, operações no lane existente); cognition/durable_realization.py, service.py e structured_runtime.py (fallback operacional não vira fala; realização estruturada validada antes do commit; self-choice gate original com revalidação); reply_jobs.py e SQLs candidatos (commit único de histórico/segmentos/journal/outbox/audit/ready, dedupe e conflito explícito); messaging/store.py (revalidação do dono e fonte no claim de outbound). Worker existente já recebe ACK sem outbound imediato e faz polling/ACK do outbox; teste real do Gateway ainda não executado.
- CI do recorte inicial `1e65c2a`: [PG18 lab 45303702601](https://github.com/Sllay/Amora-Chibi/actions/runs/45303702601), 226 PASS / 2 FAIL. Os testes integrados de checkpoint, invalidação e autorização passaram em ambos os bancos; as duas falhas ocorreram no teste de retry seguido de nova mensagem: timestamps iguais e UUID aleatório invertiam a ordem, permitindo geração posterior antes da pendente.
- Correção estrutural: `4227504`, `dc364fb`, `93c6fdc`, `d649f07` introduzem sequência de admissão persistente na tabela candidata e usam essa sequência no desempate FIFO. O mesmo teste conserva timestamps iguais. Não declarar correção validada antes de novo CI.
- Revisão posterior também adiciona injeção de falha dentro da transação após gravação de outbound/audit (75a707f), rejeição de histórico/outbox divergente (5e6ce36), journals na transação (7f97bb2), wake depois da liberação da lease (4308b48) e guarda de autorização da realização/self-choice (c2415dd).
- HEAD de código a validar: `c2415dd28166f5a075b1e471e8e8db29a3cf2618`. Suíte candidata: 31 casos previstos (15 por backend + contrato SQL). CI da revisão ainda não confirmado.
- Limites restantes: ordem causal completa na janela de crash de inputs ainda sem job/ACK, contexto de turnos posteriores já observados, recuperação de efeitos/journals/eventos fora da transação (incluindo appraisal/self-choice), autorização/invalidação concorrente no limite do envio físico, encerramento/reinício real do dispatcher, rollback/migration/versionamento e backup/restore do schema candidato. Completar matriz D01–D16 e medição de recursos antes de promover; web e anexos ficam explicitamente fora do piloto textual.
- Próxima ação: verificar CI atualizado, corrigir regressões, fechar os gates de integração e preparar certificação de produção com schema/registry aprovados, backup/restore, rollout/rollback e único Gateway. Não habilitar em produção nem iniciar RUN 02 antes do gate. Northflank, Altare, dados e configuração ativos intactos.

### RUN 01 — validação da integração e preparação de rollback (23/11/2026)

- Revisão de integração 59dcbec aprovada: 8/8 workflows PASS. [PG18 lab](https://github.com/Sllay/Amora-Chibi/actions/runs/45304308552) 228 PASS; os oito casos integrados passaram nos dois bancos, inclusive FIFO após correção. [Core](https://github.com/Sllay/Amora-Chibi/actions/runs/45304308571) 2.127 PASS / 143 skipped em 3.11, matriz 3.11–3.14 PASS.
- Nova implementação: admissão atômica de input + journal + job antes de ACK (3938f88, 8daca9a, f87b84c, a07c54d), mantendo reflexão reconciliável. Teste de rollback no INSERT/ENQUEUE (c0ae12d).
- Migração PG18 aditiva do componente v1, mantendo base v18 e instalação explícita: a15b56, 96cac38. Revisão estrutural fail-closed no startup PG/SQLite (3103b3d, e73797f, 3bb2c96, 54d0d60, 8ea3881). O instalador sintético usa o mesmo contrato de migração. Não aplicada a produção; revisão integral de constraints/privilégios/backup real ainda necessária.
- Modos off/accept/drain com opt-in explícito e registry PG condicionado; status autenticado sem conteúdo de usuário. Commits b6ea2e8, 33d0e05, 1365f77, d638b12, 9f919e4. Drain mantém trabalho aceito e rejeita novo ingresso elegível; exige janela de manutenção, pois o worker não garante reenvio indefinido de ingresso não aceito.
- Novos testes de drain, schema divergente e aprovação (5ce3d26) e backup/restore nativo em SQLite/PG18 com novo Core, ready + pending preservados, ACK e ordem (58c7e72). CI desse novo conjunto ainda não confirmado. Não confundir 8/8 da revisão 59dcbec com validação da nova revisão.
- [Runbook de rollout e rollback](RUN01_ROLLOUT_AND_ROLLBACK.md), commit bb6c575: backup/restore isolado, preflight, drenagem sem apagar fila, gates de produção. Sem mudança de flags, schema ou implantação ativa.
- Gate atual: CI atualizado, revisar efeitos/contexto causal, recuperação do ACK físico desconhecido, concorrência de invalidação/claim, status e recursos; confirmar backend e SHA efetivos de produção, backup/restore privado e autorização canário Northflank. RUN 01 permanece aberta. Não iniciar RUN 02.

### RUN 01 — revisão de integridade do schema (23/11/2026)

- Revisão 36266a3: CI anterior ainda incompleto no momento da revisão; não reutilizar o PASS de 59dcbec como certificação da nova versão.
- Lacuna encontrada: a revisão PG18 aceitava cinco CHECKs mesmo quando uma expressão era substituída por uma versão mais permissiva. Correção 678ec00: comparar as definições canônicas do catálogo, exigir constraints validadas/enforced e conferir a identidade real da tabela referenciada pela FK.
- Regressão 7edeac7: alterar o CHECK da revisão de transporte de >=1 para >=0 sem mudar o número de constraints; a revisão deve rejeitar o schema. Teste no laboratório PG18 ainda pendente, incluindo confirmação da representação canônica real do catálogo.
- Gate: aguardar evidência de PASS do Core e PG18 no HEAD, corrigir eventuais divergências e registrar contagens efetivas; sem merge, deploy, flags ou migração de produção. Os gates de ACK físico, causalidade, invalidação concorrente, recursos e certificação real permanecem abertos.

### RUN 01 — encerramento do gate de desenvolvimento (24/11/2026)

- HEAD 6163c34202eeffcd1a82a768a69e40e02d6bb913: 9/9 workflows PASS; Core 45311388003, PG18 45311388024. Proprietário aprovou avanço com CI verde e bateria profunda/live após RUN 07. A antiga exigência de live individual está supersedida pelo PLAN.md; preservar pendências de causalidade, ACK físico, concorrência, recursos e rollback real para certificação integrada. PR #378 permanece draft, não integrado em main.

### RUN 02 — início (24/11/2026)

- Status IN_PROGRESS. Branch feat/cognitive-evolution-run02-provider-orchestrator, baseada no HEAD aprovado da RUN 01, sem alterar produção.
- Inventário: provider_resilience.py repete transporte dentro do proxy; resilience_runtime.py e provider_circuit.py mantêm cooldown e half-open; structured_runtime.py faz failover e graça Numes de 12s; durable_reply_runtime.py aplica retry fixo e só conhece causas genéricas; context_budget.py já projeta opcionalmente sem reescrever original.
- Decisão: evoluir esses contratos existentes, preservar adapters/rotas e gates de privacidade. Prioridade: autoridade única de retry durável, classificação de HTTP, Retry-After, compactação corretiva, SSE com progresso e limite finito. Quotas reais e integração dos especialistas precisam de revisão; não inventar limites de conta.
- Gate: testes do novo comportamento + CI integral verde; bateria profunda e live só após RUN 07.

### RUN 02 — incremento A: resiliência de diálogo durável (24/11/2026)

- PR #380 cumulativo sobre 6163c34, inicialmente empilhado e retargeted para main exclusivamente para disparar a matriz completa (Core tests filtra a base); manter draft, sem merge/deploy. HEAD de código 66f88c8.
- Proxy não repete transporte quando o dispatcher é dono do turno (6ea065b, f22eebf); reparo estruturado limitado preservado. 413 recebe causa de input, RemoteProtocolError é transitório, Retry-After não finito é recusado. Compatibilidade do código HTTP_401 preservada por teste existente.
- SSE Numes: heartbeat e último progresso separados (28867e6); janela adicional somente com progresso recente, cap provisório de 120s além da tentativa normal, idle 23s e cancel/join; reserve do orçamento de failover preservada (62e0229). A janela externa do dispatcher permite o cap (be8d624), sem mudar rota síncrona. Valores são candidatos a calibrar, não medições live.
- Classificar conjunto de falhas e não apenas a última: 401/403/404 de todas as rotas candidatas -> blocked; 413 irredutível de todas -> context blocked; falhas mistas/transitórias -> retry_wait. Não abrir circuito por 413. Retry-After propagado e persistido com jitter, teto operacional de sete dias; cabeçalho superior bloqueia para revisão (4a29a22, be8d624, 401bb98, 9bd5501). Cooldown de diálogo respeita cabeçalho longo (66f88c8).
- Projeção estrita de correção: pelo menos 20% menor em estimativa, bytes efetivamente menores, original/identidade/plan intactos; Groq Responses não-stream do piloto durável repete uma única vez se reduzível, sem repetir especialista (a87fac7, 53a06c5). Sem alegar que 413 revela limite exato.
- Testes adicionados: classificação, retry único, compactação, Groq mock, SSE progress/heartbeat, 429 e 401 integrados nos dois bancos (1754593, 6dee2fd, b2a5489, ec98e73). Ainda sem PASS do HEAD. Nenhum provider real chamado.
- Pendente dentro da RUN 02: registro completo de capacidades/limites observados, quotas compartilhadas com visão/web/reflexão e seus gates, half-open adquirido no momento da tentativa, métricas de saúde e liveness dos demais adapters, reparo 413 nos outros caminhos compatíveis, testes integrados de failover e CI completo. Não marcar RUN 02 concluída nem iniciar RUN 03 até fechar esse escopo e obter CI verde. Bateria profunda e produção permanecem após RUN 07.

### RUN 02 — incremento B: regressões e coordenação de conta (24/11/2026)

- CI 211b40b: 8/9 PASS; Core Python 3.14 2.138 passed, 151 skipped, 2 failed; demais versões canceladas pela matriz. Workflow 45429536281; PG18 45429536745 PASS. Falhas: novo teste 413 exigia redução sobre envelope já praticamente mínimo; teste do Visual Engine introduzido na base esperava página pública e middleware respondia 401.
- 1a43c04: permite GET/HEAD exclusivamente nos três caminhos HTML estáticos de /visual-engine, sem liberar APIs privadas, métodos de escrita ou worker. fb0b47c: tenta redução preferencial de 20%, ou redução estrita menor quando o contexto causal mínimo impede o alvo; nunca repetir envelope igual. 40e570e e 268a5ff: fixture genuinamente redutível, teste de redução pequena e proteção do literal.
- cc88c0b, d84af27, f65b104: half-open adquirido no despacho real, não na seleção; mantém exclusão durante toda tentativa, libera também em cancelamento. Teste com relógio simulado cobre tentativa superior à lease anterior.
- 6d69b9b, c02bec0, 60b4046, e5239f5, 204e901, 367d101, 835adb4: coordenador de conta por Core, lock FIFO com espera limitada, cooldown de 429 compartilhado por diálogo, reflexão, visão de entrada Groq/NVIDIA e planejador web Groq. Não assume RPM/TPM reais. Alias conhecido compartilha conta; backoff sem acesso remoto; web retorna consulta determinística. Uma operação concorrente por conta é política conservadora inicial, a calibrar. 5d9c985: testes de cooldown cruzado, independência de contas e cancelamento/FIFO.
- 90ef95a: estado expõe tarefas, suporte estruturado, janela de contexto, saída quando conhecida, privacidade, quota e indicadores de ranking sem credenciais.
- Pendente: confirmar CI neste HEAD, corrigir regressões; verificar cobertura dos demais adapters (incluindo visão de expressões, rotas legadas e SSE não Numes), métricas observadas e testes de integração/failover restantes. Nenhuma quota upstream inventada, nenhum deploy ou merge. RUN 02 ainda IN_PROGRESS.

### RUN 02 — incremento C: quota por modelo Groq (24/11/2026)

- CI ef5a9b8: 9/10 workflows PASS, Core Python 3.13 2.143 passed, 151 skipped, 1 failed; outras versões canceladas. Workflow 45489653707. Avatar 401 e compactação 413 anteriores passaram. Regressão: test_gpt_oss_memory_queue_and_qwen_fallback[True], 429 do GPT-OSS bloqueava Qwen indiscriminadamente.
- Referência pública consultada: https://console.groq.com/docs/rate-limits e https://console.groq.com/docs/projects. Groq publica quotas por modelo dentro da organização/projeto. Não assumir valores numéricos da conta real.
- 68b5990: cooldown indexado por família + modelo para Groq com modelo identificado; sem identificação ou provedor de escopo desconhecido continua global. Bloqueio explícito de conta sempre prevalece. Lock FIFO por conta permanece, sem paralelismo novo nem troca de conta.
- 7990922, decca94, 2a896e9, f3d6e63, fd28651, ace1361: propagação do modelo real na reflexão, diálogo, visão e planner web; diagnóstico fixo quota_scope=account preservado quando explicitamente disponível. Não interpretar cabeçalhos/documentos desconhecidos como sinal de escopo global.
- 1d400db: regressões de 429 por modelo, mesma rota compartilhada em diálogo/visão/web, fallback entre modelos distintos, bloqueio global e expiração independente. O teste integrado original GPT-OSS → Qwen permanece inalterado. Aguardar CI do novo HEAD para considerar o gate de desenvolvimento aprovado. Sem deploy ou merge.

### RUN 02 — checkpoint de desenvolvimento e avanço autorizado (24/11/2026)

- bd0d82707655f4b156995b23d3ae59f739b1a0d5: 10/10 workflows PASS; Core 45494076737 aprovado em Python 3.11/3.12/3.13/3.14, PG18 45494076903, Provider certification 45494076778. PR #380 draft e mergeable=false na consulta; nenhum merge ou deploy.
- Proprietário autorizou iniciar RUN 03 após CI verde. Não declarar cobertura integral de adapters: revisão de visão de expressões, rotas legadas, SSE não Numes, recuperação 413 adicional e métricas de saúde continuam como trabalho residual de integração (RUN 04/07 e respectivos módulos). Não confundir com certificação live; corrigir regressões conhecidas que afetem RUN 03 antes do gate.
- Branch seguinte mantém ancestralidade do HEAD validado. Produção intocada.

### RUN 03 — início: Adaptive Context & Comprehension Engine (24/11/2026)

- Branch feat/cognitive-evolution-run03-adaptive-context, base bd0d827. Objetivo: contexto adaptativo, orçamento de envelope por rota, AMD por offsets, mapa de cobertura e consolidação sem alterar texto original; preservação de identidade/ACIR e memória.
- Inventário inicial: context_v1.py compila contexto e capabilities; context_budget.py estima JSON por caracteres/4 e compacta projeções opcionais; prompt_frame.py separa protocolo confiável e fala literal, inclui ACIR no turno e no plano; structured_runtime.py controla failover e realização validada. Revisar context.py, adapters e testes antes da integração.
- Decisão: caminho curto sem chamada adicional; AMD só para entrada que não cabe mesmo após compactação, limite finito de blocos e evidência explícita de cobertura. Não transformar heurísticas em fatos ou persistir resumos como memória. Fase inicial: contratos determinísticos, telemetria numérica e fixtures de negação tardia; integração semântica e gates completos ainda pendentes.
- Gate CI integral após implementação; bateria profunda depois da RUN 07.

### RUN 03 — incremento A/B: AMD, integração do Avatar e compatibilidade (24/11/2026)

- PR #382 draft, base main e cadeia RUN 01/02 preservada. HEAD 4907205 ficou sem CI: main e56453b evoluiu em paralelo com Avatar/Visual Engine; conflito confirmado somente em core/amora/security.py. Merge 99bceef, dois pais e sem force-push, copiou os blobs originais de main (routes, testes, HTML e README) e manteve CSP com hash específico, leitura pública somente dos três caminhos HTML, sem liberar subpaths/API/worker. Nenhuma alteração em main ou produção.
- 99bceef: CI 9/10; Core 45523727451, Python 3.11 2148 passed, 151 skipped, 5 failed (demais cancelados). Quatro falhas em test_phase3_references: protocolo de Mistral exige ACIR inline no DialoguePlan; compactação universal alterou o contrato. Uma em test_security_headers_cors_and_minimal_probes: teste antigo exigia script-src self exato até no HTML que precisa do hash. Correção neste commit: compactação ACIR opt-in apenas na realização Groq, instrução explícita de resolução same_as; representação legada e semântica canônica intactas. Testes de CSP preservam política estrita nos demais caminhos, verificam igualdade do conjunto de hashes de script e bloqueio de subpath.
- e843190, 7d059e4, df542b8, 1029315, 92e7fdd, 90ab1fb, 742bcc6, f5b242d, 4907205: AMD por offsets Unicode e limite UTF-8, reconstrução literal e sinais lexicais; orçamento de envelope por janela conhecida e reserva de saída, limite de bytes se conhecido, sem inventar quota/tokenizer. Primeiros testes passaram salvo incompatibilidades acima. Telemetria existente de payload é por bytes e estimativa, não contagem de tokenizer.
- 99ae585, 859ddcf, 017b828, d5b3004: protótipo integrado ao piloto durável textual: só depois de todas as rotas elegíveis falharem por contexto (sem candidato em cooldown); não há chamada adicional no caminho normal. Máximo de seis blocos de 4096 bytes e overlap de 160 caracteres, análise estruturada Groq com citações exatas ligadas aos offsets, validação de cobertura de marcadores consequenciais, agrupamento global obrigatório de todos os IDs, realização final pelo gate existente. Fonte permanece no Core; projeção efêmera PrivateAttr não serializada nem escrita como memória; interpretações não canônicas. Autorização durável renovada antes de cada chamada, sem preview, mesmo lock de conta e orçamento externo; interrompe se relatório de quota esgotada. Estimativas e política de limites ainda experimentais; resposta pode ser bloqueada se mapa insuficiente, não truncar silenciosamente.
- Testes: corpus sintético A/B com negação tardia e pergunta visual, limites Unicode, rejeição de citação inventada e agrupamento incompleto, mock de todas as etapas, autorização revogada, integração SQLite/PG18 (entrada original e resposta única, AMD só no overflow). CI do HEAD novo ainda não confirmado; nenhum provedor real consultado.
- Pendências de RUN 03: recuperação de overflow anterior à seleção de provider (compiler), decomposição opcional de subtarefas e geração por partes quando necessária; leitura sob demanda adicional de trechos, integração visual real pertence à RUN 04; ampliar corpus, comparação quantitativa de tokens/latência/qualidade (meta 30–50% somente quando houver redundância). A validação de cobertura lexical/quotes não prova compreensão semântica correta. Não marcar RUN 03 concluída; sem certificação live, deploy, merge em main ou monitoramento ChatGPT.

### RUN 03 — incremento C: consultas de memória com tokens extensos (24/11/2026)

- 171c942: CI 10/11 PASS; Core 45524181148 PASS e Pre-deploy security 45524181149 PASS, confirmando correções de compatibilidade ACIR/CSP. PG18 45524181128: 244 passed, 1 skipped, 2 failed, ambos em test_run03_durable_adaptive_only_after_full_context_rejection[pg18], com e sem overflow simulado. O dispatcher registrou BM25LabError antes da realização e conservou o turno em retry_wait.
- Causa localizada: normalized_fts5_terms rejeita termo >128 caracteres; fixture original contém um token contínuo de 4400 caracteres. O limite de busca lexical não deve impedir processamento da mensagem completa. Também há caso sem termos lexicais. Não há evidência de corrupção, indisponibilidade de Aiven real ou falha de schema.
- Correção: projeção lexical compartilhada em MemoryStore (até 16 termos válidos com <=128 caracteres, sem fatiar tokens longos); SQLite e PostgreSQL usam a mesma seleção antes de ranking. Normalização unicode61 mantém contrato estrito do laboratório por padrão, caminho runtime explícito retorna vazio se não houver termo elegível. Preservar fonte, filtros de privacidade, baseline de candidatos e recall exato do proprietário; sem alteração de schema, índice, conteúdo de memória ou permissões. O teste integrado longo permanece intacto; acrescentado teste de limite, acentos, termo opaco, ausência de termos e cap.
- Novo CI necessário; RUN 03 ainda IN_PROGRESS, sem produção e sem monitoramento.

### RUN 03 — checkpoint de avanço autorizado (24/11/2026)

- 978d9f87fd1c63c1c82d5598bc6133edb4fb8fe0: 11/11 workflows PASS; Core 45526184528 Python 3.11–3.14 PASS; PG18 45526184127 PASS. PR #382 mergeable=true, draft, sem deploy. Proprietário autorizou avanço para RUN 04 após consulta.
- CI aprovado não significa escopo completo: overflow no compilador, leitura adicional sob demanda, geração por partes (interface RUN 06), corpus e medições quantitativas permanecem residuais e devem ser fechados antes do gate final. Não ocultar limitações.

### RUN 04 — Advanced Multimodal Perception — início (24/11/2026)

- Base 978d9f8; branch feat/cognitive-evolution-run04-multimodal-perception. Escopo oficial seção 7 do PLAN. Inventário inicial: incoming_vision.py Groq e cascade; nvidia_incoming_vision.py opt-in; visual_context.py schema limitado; messaging/models.py anexo singular e validação CDN; worker, ingress, replay e store a revisar. Falhas atuais: corte [:500] do foco, único anexo, observação sem identificação de origem/versionamento e causa genérica.
- Primeira etapa: foco adaptativo preservando mensagem inteira quando cabe, leitura da cauda e perguntas tardias, perfis de orçamento, códigos de falha e metadados de fonte com compatibilidade; mapear múltiplos anexos sem ampliar autorização nem tamanho total cego. Reusar quota RUN 02, não enviar imagem ao provider textual. Não persistir pixels ou URL assinada. Validar com mocks e CI; live Discord depois da RUN 07. Sem monitoramento.
- Próximas etapas: contratos de múltiplos anexos ponta a ponta, cache/checkpoint vinculado a revisão/consentimento e fonte, retry sem repetição de visão concluída, isolamento, dependências visão/web, corpus e desempenho. Não declarar COMPLETED sem entregar escopo.

### RUN 04 — incremento A: foco visual integral e diagnóstico (24/11/2026)

- PR #384 draft, início f85fa73, baseado no 978d9f8 validado (11/11). Main avançou em paralelo apenas em README/HTML do Avatar no momento da criação; não sobrescrever esses blobs.
- e8a7abe: removido corte [:500] de ambos os adapters de visão. Contrato visual_focus.py recebe legenda literal inteira até o limite existente do InboundMessage (12000 caracteres), rejeita excesso explicitamente; classificador determinístico rápido/direcionado/detalhado controla foco, não permissões ou significado. Nenhuma chamada extra para classificação. Qwen/NVIDIA preservam MIME/bytes, consentimento, fallback opt-in e teto temporal. Diagnósticos fixos diferenciam quota, timeout, recusa, observação inválida, transporte e formato; nunca registram conteúdo ou URL. Realização responde ao texto independente, explicita parte visual indisponível.
- 4f8796b: modo detalhado reserva 2400 tokens de saída em vez de 1400 e admite descrição 1200 caracteres, 16 trechos OCR e 8 incertezas de até 240 caracteres; limites são configuração experimental local, não capacidade certificada do provedor. Modo rápido/direcionado mantém contrato anterior. Observação detalhada v2 inclui provider/model gerados pelo Core. Modelo do sensor continua não canônico; schema legado preservado e validado; nenhuma imagem é encaminhada ao modelo textual. Testes mock de ambos os adapters verificam pergunta tardia, Unicode, OCR ampliado, isolamento, limite de foco e códigos de erro; teste integrado de falha de transporte atualizado para causa específica, sem remover garantia de preservação de legenda.
- Gate pendente: CI do HEAD ainda não certificado, sem chamadas reais. Múltiplas imagens, vínculo estável anexo/revisão, validade, cache/checkpoint persistente e retomada, política de leitura de regiões, dependências visão/web, telemetria quantitativa, cobertura de edição/exclusão e revogação ainda não implementadas. Próxima etapa deve auditar worker.mjs, core-client.mjs, serviço de ingress, storage e limites HTTP antes de ampliar payload. Não declarar conclusão da RUN 04. Sem deploy ou monitoramento.

### RUN 04 — checkpoint de avanço autorizado (24/11/2026)

- cbe211bc207e33845436af6ae41a402c0e563758: 11/11 workflows PASS, Core 45527660870, PG18 45527660874; PR #384 draft, mergeable=true. Proprietário autorizou iniciar RUN 05. Escopo residual de múltiplos anexos, vínculo e validade por revisão, checkpoint de visão e integração visual permanece aberto para integração; CI não equivale a conclusão do escopo.

### RUN 05 — Autonomous Web Intelligence — início (24/11/2026)

- Base cbe211b, branch feat/cognitive-evolution-run05-web-intelligence; seção 8 do PLAN. Inventário: navigator.py, query_planner.py, workspace_store.py, remote_reader.py, browser_client.py, structured_runtime.py e web_delivery. Caminho atual para no primeiro motor relevante, lê duas fontes e só usa fallback remoto se ambas falham. Limites externos podem cancelar sem resultado parcial.
- Primeira etapa: perfil aprofundado explícito separado do rápido, consultas alternativas relevantes, fontes de domínios variados, fallback por página e deadline cooperativo que devolve evidência parcial. Nenhum motor novo ou serviço pago presumido. Preservar autorização owner-DM, SSRF, URLs sensíveis, provenance e separação de evidência/instrução.
- Próximas etapas: checkpoint/replay persistente por turno e sessão, avaliação semântica de evidência e contradições, continuidade de pesquisas e entrega confiável de screenshots, testes de cancelamento/isolamento e medição de custos. Não declarar cobertura total. Sem produção, sem monitoramento.

### RUN 05 — incremento A: pesquisa aprofundada limitada e evidência parcial (24/11/2026)

- PR #385 draft, branch empilhada sobre cbe211b (11/11). Início 3d6bbed. e8abecb e 6240e20 implementam perfil deep explícito (pesquise a fundo, em profundidade, cruzar fontes), intenção contextual de verificação na web, caminho rápido preservado, alternativas determinísticas de consulta sem chamada adicional de modelo, máximo 4 buscas, 10 referências, 5 leituras, 1500 caracteres por fonte no envelope, deadline interno 14s (descoberta até 5,5s), concorrência 2. Limites são locais experimentais, não quotas certificadas. Mantém resultados completos antes de timeout, cancela awaiters, distingue encontrados/lidos, checa relevância contra assunto original e diversifica hostnames (não prova independência).
- Fallback Reader/browser por página no modo aprofundado, sem reencaminhar falha explícita de rede privada/URL inválida ao renderer; URLs compartilhadas passam filtro de parâmetros sensíveis. Transporte existente de DNS/IP pinning e redirects permanece. Correção em _call: mantém slot do thread de HTTP/DNS até saída real, mesmo quando awaiter cancela; não promete interrupção imediata de socket. Core mantém orçamento externo de 16s para deep, sem novo serviço e sem browser permanente.
- Notebook v18 existente registra até cinco fontes abertas no modo deep e provenance disponível, referências ordenadas, sem DDL. Instrução de realização exige distinguir resultados e páginas lidas, comparar evidências, explicitar divergências e incompletude. Nenhuma confirmação automática de fatos/contradições. Testes sintéticos: consulta contextual/rápida, diversidade, fallback 403 por página, isolamento notebook, resultado parcial sob deadline, rede privada negada, slot durante cancelamento. Ainda não há resultado CI do novo HEAD confirmado.
- Pendências: checkpoint por turno recuperável durante execução/restart, continuidade sem repetir consultas e leituras já concluídas, TTL/validade e revogação, avaliação semântica de contradições, pesquisa dinâmica com planejador e evidência visual, tratamento de quotas por motor, auditoria de todos os caminhos de SSRF (inclusive vendor e redirects), revisão da entrega de links/prints além dos limites existentes do Discord, testes de precisão e medidas p50/p95. Nenhum teste real de endpoints externos, deploy, alteração de produção ou monitoramento. RUN05 permanece IN_PROGRESS; bateria final após RUN07.

### RUN 05 — checkpoint de avanço autorizado (24/11/2026)

- a431fb0cde7bab5453cf9ccdf960b7636d78a591: 11/11 workflows PASS, Core 45528543201 e PG18 45528543164 PASS; PR #385 draft, mergeable=true. Proprietário autorizou RUN06. Retomada persistente, screenshots, verificação semântica e demais pendências anteriores continuam abertas para integração.

### RUN 06 — Living Conversation Engine — início (24/11/2026)

- Base a431fb0, branch feat/cognitive-evolution-run06-living-conversation. Seção 9 PLAN. Inventário: durable_reply_runtime.py, reply_jobs.py/SQL e geração já preservam IDs, ordem da fila e ACK; ContextCompiler lê últimas 96 mensagens sem separar mensagens aceitas posteriormente da fala atual; SpeechSegmenter e gate de realização existentes. Não alterar rig/voz ou promover execução parcial não validada.
- Primeiro incremento: delimitar contexto causal do piloto de texto, identificar continuidades e correções de forma conservadora, preservar mensagens independentes e as identidades originais, introduzir janela curta apenas em sinais explícitos de continuação. Testes sintéticos e compatibilidade SQLite/PG. Não suprimir respostas aceitas, nem marcar agrupamento semântico/retomada de segmentos como entregue sem transação e contrato de ACK.
- Próximas etapas: agrupamento transacional/replanejamento antes de commit, supersessão, retomada e ACK de segmentos, barge-in/voz/avatar, métricas de TTFS. Não realizar deploy nem monitoramento.

### RUN 06 — incremento A: snapshot causal e janela curta (24/11/2026)

- PR #386 draft, checkpoint 86c00d5; base validada RUN05 a431fb0 (11/11). 5bf2b5f e 12dd821 implementam separação de entradas posteriores do histórico do turno durável. Reusa leitura session-scoped e exclude_invalidated existente, ancora no registro canônico, apenas owner DM remoto autorizado; ordena por timestamp observado, sem inventar ordem em empate. Se âncora ausente, omite histórico ambíguo. Correção/complemento explícito e lexicalmente relacionado até 8s pode entrar como evidência separada, máximo 3 mensagens e 1800 caracteres integrais, parando em novo assunto/interrupção/ambiguidade; não reescreve texto nem IDs. Classificador é heurístico conservador, não compreensão semântica comprovada.
- Janela experimental de até 650ms apenas para primeira tentativa com sinais de frase incompleta; não atrasar saudação ou pergunta normal. Revalida lease/autorização depois da espera. TurnFrame marca followups como dados não canônicos e realização orienta não contradizer correção explícita; mensagens posteriores preservam jobs independentes. Sem alteração de schema/voz/rig, sem afirmar entrega ou cancelar respostas por heurística.
- Testes unitários de ordem, ambiguidades, privacidade, preservação literal, janela; integração SQLite/PG18 verifica três mensagens aceitas, correção projetada separadamente, novo assunto excluído, primeiro ready e posteriores pending. CI ainda não confirmado.
- Pendências: snapshot acima cobre apenas mensagens já persistidas no momento da compilação, não replaneja geração em andamento; agrupamento e supersessão atômicos com ACK, detectar interrupção sem marcador lexical, empate com ordem real da fila, filtrar memórias posteriores e distinguir histórico de fala entregue, entrega e recuperação por segmento, TTS/barge-in/avatar, TTFS e testes reais. Não declarar RUN06 completa; manter escopo residual para integração antes da certificação. Sem deploy/monitoramento.

### RUN 06 — checkpoint de avanço autorizado (24/11/2026)

- 163874897a2b25b6219f029e2dc47a6856ff714a: 11/11 workflows PASS, Core 45529615301, PG18 45529615405; PR #386 draft mergeable. Proprietário autorizou RUN07. Pendências do snapshot causal, supersessão e ACK de segmentos permanecem abertas.

### RUN 07 — integração e certificação — início (24/11/2026)

- Base 1638748. Primeira etapa: inventário de escopo residual, diagnóstico correlacionado sanitizado e métricas limitadas do dispatcher; preparar matriz de certificação e teste transversal. Não remover caminho legado nem ativar fila, trocar banco/host, ou alterar voz/Avatar sem equivalência.
- Gate final exige fechar pendências de implementação, CI integrado, bateria profunda e certificação Northflank. 11/11 de cada checkpoint não comprova produção. Alvo 512 MB/0,2 vCPU, sem promover automaticamente. Sem monitoramento ChatGPT.

### RUN 07 — incremento A: diagnóstico, métricas e matriz (24/11/2026)

- PR #388 draft; 5e4faed introduz diagnóstico sanitizado do dispatcher, turn_id/job_id iguais ao UUID interno, tentativa, outcome, razão fixa, próximo passo, duração; sem conteúdo ou segredo. Contadores locais limitados por enum e amostra de 256 durações, p50/p95 nearest-rank. Status expõe dados agregados junto às contagens persistentes já existentes; ready != sent. Consulta adicional de estado pós-tentativa, falha de telemetria não muda resultado. Não cobre ainda todos os módulos/provedores ou TTFS/CPU/RAM.
- Corrigido risco de corrida no cancelamento de asyncio.wait_for(lock.acquire()) usando asyncio.timeout no mesmo task; tolera diagnostics=None. Teste de cancelamento e reutilização da quota, sanitização e limite de amostra.
- Adicionado cenário transversal de 12 entradas únicas + redelivery, restart com ready, ordem e ACK sintético, contagem de saída e histórico; SQLite/PG18. Sem alegar teste aprovado antes do CI.
- CERTIFICATION.md registra matriz de contratos residuais por RUN, metodologia de carga/falhas, backup, rollback e critérios live. PROJECT_STATE aponta para candidato. Não mexer em canon de identidade ou voz, schema ativo, Northflank, main ou Avatar. CI pendente, LIVE_PENDING; RUN07 aberta. Próximo trabalho: fechar contratos residuais e executar bateria profunda. Nenhum monitoramento.

### Integração final — incremento B: overflow e retomada web (24/11/2026)

- f244dce: 11/11 PASS, Core 45530646068 (3.11–3.14), PG18 45530646031; proprietário autorizou fechamento das pendências. PR #388 segue candidato.
- 2deeef2: overflow no compilador não encerra mais o snapshot do piloto durável textual autorizado: flag interna não serializada, gate de escopo privado/pessoal/owner/consentimento/turn_id, V1 mantém seus gates, não autoriza envio de envelope integral ou realização local quando excedido. Router procura somente interfaces adaptativas elegíveis e o adapter mantém medição por chamada. Rejeição HTTP400 com categoria explícita context_length_exceeded equivale a 413 no tratamento de tamanho, sem abrir circuito global; 400 genérico/JSON/safety não equivale. Retentativa compactada revalida autorização. Testes integrados mock SQLite/PG18 e classificação. Sem certificação semântica de mapa real.
- 9eed31e: retomada explícita de pesquisa deep concluída parcialmente usa último registro owner-DM com tópico exato, descoberta e trechos válidos por 900s, preserva números e data original, não repete descoberta nem leituras elegíveis. Limite de cinco páginas do pass mantido, 9s para continuação. Trechos cacheados marcados como históricos, não leitura nova. Não reaproveitar tópico truncado; novo pedido/"de novo" segue busca normal. Não cobre crash antes de gravar checkpoint, retry idempotente por turn_id, novos lotes além do conjunto selecionado, revogação/TTL de retenção física, redirects e avaliação semântica.
- Projeção deep reduz trechos de todas as fontes antes de omitir fonte inteira, sinaliza redução/omissões ao modelo e não altera pesquisa canônica. Testes de diversidade, retomada após restart, TTL, tópico e isolamento adicionados.
- Gates: CI do novo HEAD pendente; correções são candidatas, não certificadas. Ainda faltam multi-imagem e checkpoint visual, leitura AMD sob demanda/geração segmentada, quotas/SSRF/prints, replanejamento em voo e entrega por segmento, métricas completas/carga/live. Sem produção ou monitoramento.

### Integração final — correção de contrato de teste (24/11/2026)

- a0d65d7: 10/11 workflows PASS, inclusive PG18 45531616967. Core 45531616760, Python 3.11 job 138928053065: 2183 passed, 156 skipped, 1 failed; 3.12/3.13/3.14 cancelados pelo fail-fast. Falha única: test_run02_groq_413_sends_only_one_smaller_authorized_request. Fixture antiga bindava somente DURABLE_REALIZATION, sem a autorização viva agora obrigatória para retentativa; DeferredRealization correto impediu novo envio.
- Mantida a proteção de runtime. Teste existente expandido em matriz HTTP413/HTTP400 context_length_exceeded x autorização válida/revogada/ausente. Com autorização válida, exige exatamente duas chamadas, envelope menor e original preservado. Com revogação ou ausência, exige apenas a primeira chamada e erro DURABLE_AUTHORIZATION_LOST; não permite segundo envio. Não suprimir testes/skips. CI novo pendente. Sem deploy, sem monitoramento.

### Integração final — incremento C: percepção multimodal ordenada (24/11/2026)

- ab70b1b 11/11 CI PASS, mergeable; Core 45532154361, PG18 45532154276. Proprietário autorizou prosseguir.
- 0391b4c implementa worker Discord → envelope Core → visão → contexto/realização para até três anexos de imagem. Mantém contrato singular, nova lista exclusiva com IDs nativos únicos e ordem verificada, mesmo limite agregado base64 3.733.336 e HTTP 5 MiB, consentimento PERSONAL/DM, validação MIME/CDN existente. Worker sequencial divide orçamento de 2,8 MB entre imagens, usa transcode existente e retry 413 metadata-only preservando legenda/ordem. Core divide 27s entre imagens, revalida identidade antes das próximas, preserva status individual, total de imagens e partial quando alguma falha ou excede limite. Contexto v3 fechado sem IDs nativos/bytes/URL; comparação entre observações, não inspeção conjunta dos pixels. Falhas logadas por categoria fixa.
- Testes de worker, partial/ordem, identidade/privacidade, aggregate cap e ausência de raw no contexto; novo CI precisa incluir Messaging workers. Não há alteração de schema, produção ou monitoramento. Limites de quantidade/tempo e qualidade da redução são experimentais.
- Pendências abertas: cache/checkpoint visual persistente por turno/revisão/attachment/foco com reautorização e TTL, invalidação/consentimento entre chamadas internas da cascata e teste real, análise conjunta de pixels e foco por imagem, suporte a mais de três com orçamento medido. Não declarar percepção completa nem LIVE_CERTIFIED. Outras pendências permanecem na matriz.


### Integração final — sincronização com Visual Engine

- Merge 835d024 incorpora main ac0dedf (3 commits), preservando exatamente os blobs do HTML e README do Visual Engine. Único arquivo compartilhado: tests/test_security_predeploy.py; reunidas as verificações das duas branches. Nenhuma alteração de implementação cognitiva, visual ou política de acesso nesta resolução.
- Comparação pós-merge: main 0 commits à frente do candidato. Novo CI pendente; a consulta ao SHA anterior 6d5d292 não retornou workflows de PR. Produção e main intactas. Nenhum monitoramento.

### Integração final — incremento D: checkpoint visual e autorização viva

- 017799d: 13/13 CI PASS (Messaging workers 45533521646, Avatar 45533521666, Core 45533521593, PG18 45533521769), main ac0dedf incorporada e mergeable=true. Proprietário autorizou continuar.
- cb02b1b: checkpoint por imagem concluída, no v18 events com chave hash length-delimited de sessão/turno/revisão/attachment/MIME/preview/URL/foco integral; consulta por dedupe indexado e duas janelas de 900s. Reaproveita somente observação validada bem-sucedida da mesma entrada, nunca cache de falha. Sem armazenar bytes/CDN/legenda bruta; persistência PERSONAL e não canônica. Registro opcional, falha de leitura/escrita não derruba resposta autorizada; revisão inválida ou impossível de verificar impede novo envio. Storage lane e SQL PG18 revisado, sem DDL. TTL é validade de reutilização, NÃO remoção física de eventos.
- Autorização viva context-local verifica owner/consentimento do envelope/revisão, inclusive antes de chamadas Groq/NVIDIA, retry inline de URL, retry primário e fallback. Revalida antes de projetar observação; invalidation existente bloqueia fonte editada/excluída. Adaptadores diretos de laboratório conservam contrato de teste; serviço instala guarda. Não promete revogar bytes já enviados ou desfazer processamento externo em voo.
- Testes: mesma entrada em conexão reaberta SQLite/PG18, foco diferente, sessão/consentimento/revisão/TTL, partial batch reusa apenas sucesso e repete falha, ausência de mídia crua no evento, revogação antes da retentativa/fallback. CI pendente.
- Limitações: não é memória visual permanente nem reutilização entre mensagens diferentes; requer redelivery com conteúdo correspondente, não recupera anexo ausente, expiração é lógica (política de limpeza física ainda necessária). Proveniência detalhada v2 preservada; quick legacy sem novo identificador de modelo. Não é certificado live. Demais pendências de web, diálogo e recursos continuam abertas. Sem alteração de produção/main ou monitoramento.

### Integração final — regressão de desempenho D1

- 3930ca1: 12/13 workflows PASS, inclusive PG18 45534388738; Core 45534388801 falhou em Python 3.12 (job 138937286126), 2194 passed, 157 skipped, 1 failed. Benchmark C02 detectou 72 consultas SQL contra limite 68; demais versões canceladas pelo fail-fast. A guarda de checkpoint visual consultava identidade e invalidação duas vezes mesmo em turnos textuais sem anexos de imagem.
- Correção: classificação local dos anexos precede qualquer consulta visual e compartilha predicado com caminho singular. Texto, áudio e documentos sem mídia visual não iniciam guarda/checkpoint. Imagens reais, lote e metadados de formato não suportado preservam autorização completa. Teste de regressão proíbe acesso ao guard/armazenamento visual para turnos sem imagem. Benchmark C02 permanece inalterado. Nova validação pendente. Sem deploy ou monitoramento.

### Integração final — incremento E: continuidade visual entre turnos

- dc08bdf: 13/13 CI PASS, Core 45534994275, PG18 45534994327, benchmark preservado. Main avançou somente HTML/README Avatar; mergeable confirmado antes de E.
- 589901f: registro de snapshot por mensagem visual concluída (incluindo indisponibilidade/parcial), sem bytes/URL/legenda bruta, com origem nativa hash/revisão/tempo e escopo PERSONAL do owner. Leitura de até 24 registros por sessão, validade lógica 24h, cutoff temporal estrito, rejeição de ambiguidades e invalidação. Reuso explícito "imagem anterior"/"última foto", reply nativo com palavra visual, comparação entre snapshot histórico e novo anexo, sem nova consulta visual para histórico. Contrato v4 separa current/historical e observed_at; não admite observação recursiva ou vazamento em reflection/autonomia. Última significa última imagem registrada, não garante captura de mensagem anterior ao checkpoint. Não resolve penúltima ou referência arbitrária. Não reanalisa pixels antigos; pedir reenvio se evidência insuficiente.
- Referências ficam no caminho multimodal síncrono existente, excluídas do piloto de fila textual, tal como web/imagem. Não migrar jobs já aceitos durante rollout sem drain. TTL não exclui fisicamente eventos. Não há garantia de revogação de conteúdo depois do envio ao provedor cognitivo; rechecagem de origem anterior antes da projeção. Ainda faltam retenção física, recuperação de anexos ausentes, análise visual conjunta, continuidade de referência implícita e certificação real.
- Testes SQLite/PG18 de conexão reaberta, referência exata vs última, comparação, consentimento, isolamento, expiração e edição/exclusão, validação do envelope histórico. Novo CI pendente. Sem merge na main, sem deploy/monitoramento.

### Integração final — incremento F: replanejamento causal antes da realização

- a20a346 13/13 CI PASS (Core 45535802787, PG18 45535802731), mergeable. Continuidade visual explícita aprovada no CI; proprietário autorizou continuar.
- No piloto textual durável, a realização validada compara a lista de followups causais do snapshot com a mesma partição de entradas persistidas e filtradas (sessão, privacidade, revisão, consentimento, 96 registros). Fence antes de self choices, histórico, segmentos e entrega. Se divergência, descarta a realização não comprometida, recompila uma vez e revalida. Segundo desvio ou orçamento insuficiente retorna ao mecanismo de retry existente, não envia texto obsoleto. Novo cálculo usa orçamento restante, desconta wall time conservadoramente; mensagens independentes não causam replanejamento. Não altera texto original nem cancela o job do complemento.
- Teste concorrente com provider sintético bloqueado por evento, correção ou assunto independente admitido enquanto gera, valida snapshot, ausência de saída antiga e preservação da fila em SQLite e PG18.
- Limites: revisão por leitura antes do commit, NÃO fence transacional de versão da sessão; ainda há janela entre última leitura e stage/finalize. Não cancela tokens em voo, não replaneja uma resposta já enviada ou preparada, não agrupa/desduplica respostas a mensagens distintas, não cobre voz, multimodal ou correções ambíguas. O gate anterior de 8s/3 followups/1800 caracteres permanece. CI e certificação live pendentes. Sem deploy ou monitoramento.

### Integração final — incremento G: recibos de entrega por segmento Discord

- 3a35b66: 13/13 CI PASS (Core 45542734430, PG18 45542734608), mergeable, autorizado continuar.
- 2185b68: protocolo v1 opt-in no claim worker para respostas textuais longas da fila durável Discord; divisão Core em até 2000 unidades UTF-16 sem quebrar scalar Unicode. Prefixo confirmado persistido no metadata do outbox existente, sem nova DDL, texto canônico intacto. Claim por lease e CAS, SQL PG18 revisado, preparação revalida fonte/owner/job, confirmação ordinal exige ID Discord, última confirma pai atomicamente. Workers antigos não recebem checkpoints; ACK legado não marca parcialmente entregue como sent. Reclaim de prefixo confirmado não reenvia partes anteriores.
- Hardening: intenção de envio persistida antes de POST. Se lease expirar com parte preparada sem recibo, não é possível saber se Discord criou a mensagem. Bloqueia reenvio, marca failed DISCORD_SEGMENT_DELIVERY_UNCERTAIN para reconciliação do job; preserva recibos e texto, não inventa sucesso. Nonce não é idempotência permanente. Erro definitivo marca failed preservando prefixo. Sem promessa exactly-once para envio externo desconhecido. Mudança de protocolo apenas em queued, nunca legado já claimed.
- Testes SQLite/PG18 e Node: ordem, ACK antecipado/duplicado, prefixo reaberto, lease antigo, worker legado, confirmação final e resultado ambíguo, parada após ACK falho. CI pendente. Entrega parcial incerta exige recuperação operacional; integração voz/avatar, histórico de fala por ACK e cancelamento transacional completo continuam pendentes. Sem alteração em main ou produção; sem monitoramento.

### Integração final — incremento H: certificação sintética combinada

- Baseline 52e3bef: 13/13 workflows PASS. Core 45545266779: quatro versões Python aprovadas; job 138973251674 (3.12) 2203 passed, 162 skipped. PG18 45545266729/job 138973251113: 264 passed, 1 skipped. Verificados logs explícitos dos testes checkpoint visual, referência entre turnos, replanejamento e segmentos em ambos backends. Nenhuma aprovação live.
- Merge da main ce87a8b somente na branch candidata. Dois blobs HTML/README do Visual Engine preservados exatamente; sem alterações de política ou produção.
- Bateria nova test_run07_combined_failure_recovery_accounting no mesmo fixture SQLite/PG18: 24 entradas únicas e redelivery; 3 cancelamentos por exclusão, 3 falhas temporárias 503, 3 rollbacks após materialização, reinício de dispatcher e retomada após ready; 21 ACKs sintéticos únicos, sem segundo ACK aceito, 0 unsettled, 24 chamadas provedor esperadas, 9 reinícios; verifica texto literal, histórico e contagens. RUN07_COMBINED_JSON registra denominadores e p50/p95 do processamento sintético; relógio simulado não mede espera de retry real. Nenhum teste físico Discord e nenhum resultado ainda para novo SHA.
- Próxima etapa: revisar logs e completar certificação de recursos, web/security e lacunas de causalidade/voz/retention. Não declarar RUN07 finalizada enquanto houver bloqueios da matriz. Sem deploy, merge na main ou monitoramento.

## Modelo obrigatório de registro para cada RUN

Copiar esta estrutura ao iniciar a RUN. Atualizar a tabela de progresso.
Se houver vários PRs, criar entradas datadas no mesmo registro e manter
rastreabilidade de todos os commits, sem apagar a história.

### RUN NN — nome — data
- Status:
- Base de main / schema efetivo / host / flags:
- Issue / branch / PR / commit(s) / CI:
- Objetivo e escopo exato:
- Dependências e critérios de entrada:
- Inventário do código e baseline medido:
- Decisões e ADRs (incluindo alternativas rejeitadas e por quê):
- Contratos/migrations/compatibilidade e segurança:
- Implementação por módulo/arquivo:
- Erros observados e causas confirmadas (separar hipótese):
- Correções realizadas e evidência de resolução:
- Testes executados (comandos, resultados, contagens, links ao CI):
- Testes falhos/não executados e motivo:
- Cenários de integração e falha/restart/dedupe:
- Desempenho antes/depois (p50/p95, tokens, chamadas, CPU/RAM/lag conforme impacto):
- Estado live, revisão realmente implantada, configuração não sensível:
- Rollout/rollback (como retornar sem perda de pendências):
- Riscos residuais, restrições, pendências e responsável:
- Gate: aprovado/reprovado/bloqueado, justificativa e evidência:
- Próxima ação concreta e pré-requisitos:
- Comentário de encerramento na issue/PR:

## Backlog de decisões e mudanças

Novas propostas não substituem o plano silenciosamente. Registrar data,
origem, RUN proprietária, escopo, decisão, motivo, referência e impacto nos
gates. Se não aprovada, manter como proposta; se rejeitada, registrar por quê.
Nenhuma implementação futura deve depender de uma mensagem privada ou de um
arquivo fora do repositório para entender o escopo técnico.

### 2026-12-03 — Correção pontual: escopo de perguntas sobre a Amora

- Base: `227891e`. O caminho local de fatos próprios aceitava substrings
  como “quantos anos”, inclusive em perguntas sobre o interlocutor. Isso
  interrompia o fluxo de diálogo e gerava uma frase fixa sem inferência.
- Restringir o atalho local a uma pergunta direta e completa sobre a Amora.
  Menções, perguntas compostas, primeira pessoa e falas citadas seguem o
  fluxo normal, com texto, permissões e identidade canônica preservados.
  Sem nova chamada de interpretação, ferramenta de memória ou mudança de schema.
- Regressões: perguntas sobre o interlocutor, terceiros, discurso citado
  e mensagens compostas não interceptadas; consultas inequívocas continuam
  locais. 99 testes locais passaram no recorte de diálogo, providers e worker.
  CI integral e validação no Discord pendentes; sem deploy ou flags.
- Triagem separada: a rota gratuita GLM do Numes devolveu HTTP 503
  `provider_unavailable` repetidamente. Não relaxar controles de custo ou
  privacidade para recuperar essa rota; não mudar ordem dos providers aqui.

### 2026-12-03 — Rota GLM e candidato OneAIAPIKey (sem ativação)

- Preflight da conta Numes: catálogo HTTP 200, nenhum GLM gratuito visível e
  endpoints do ID configurado retornaram 404. Não trocar por versão paga
  ou por outra família automaticamente. A antiga evidência 503 era de
  indisponibilidade; a consulta atual demonstra ausência no catálogo da conta.
- Candidato OneAIAPIKey NVIDIA DeepSeek: adaptador textual público, opt-in,
  prazo local finito, modelo fixo e falha fechada em respostas substituídas.
  A ordem pública entre rotas elegíveis é Numes → OneAIAPIKey → Groq.
  Nenhum payload pessoal, histórico ou memória. Sem mudança no modo da fila.
- 90 testes locais passaram no recorte de diálogo e failover. CI, chave e prova sintética com custo
  zero ainda necessários antes de habilitar. Consultar
  [checklist do candidato](../ONEAIAPIKEY_PUBLIC_FALLBACK.md).

### 2026-12-03 — Integração da correção do Core e dos dois DeepSeek

- Numes: DeepSeek gratuito respondeu HTTP 200 em 1,41 s com a configuração
  estrita. A nova instância Northflank confirmou o ID já ativo. Fixado o
  mesmo default no código; não altera privacidade, custo, fila ou memória.
- OneAIAPIKey: chave dedicada configurada pelo operador; modelo NVIDIA
  solicitado confirmado na resposta sintética (HTTP 200, 1,56 s), JSON
  válido, sem troca detectada. O corpo não informou custo. Flag permanece
  desligada e DMs pessoais inelegíveis.
- Integração: 63 testes do recorte local passaram sobre a árvore conjunta.
  Novo teste no Core verifica primeira pessoa e failover público após 503,
  mantendo a pergunta original e sem adivinhar o dado.
- A matriz achou quatro regressões com perguntas diretas entre aspas de
  quem fala com a Amora. Corrigido sem reabrir o atalho a falas de terceiros
  ou a perguntas compostas. 123 testes do recorte atualizado passaram.

### 2026-12-03 — Piloto OneAIAPIKey em DM verificada

Proprietário autorizou testar a rota em DM. O piloto envia apenas o texto
verificado do turno e mascara formatos conhecidos localmente; grupos,
memória, anexos e ferramentas ficam fora. Grant transitório interno,
amarrado ao turno e rechecado antes da chamada. Flag independente e desligada.
Testes cobrem fallback do Numes na entrada Discord, mascaramento, revogação,
reuso de grant e metadados falsos na API. Não altera schema, histórico ou fila.
- Validação local: 194 passaram; 51 casos PostgreSQL/CI não executados nesse ambiente.
- Próxima bateria na entrada real do Discord: inventariar recursos do Core
  presentes/ausentes no worker; provar foto + legenda e figurinha; provar
  pesquisa com fontes, navegação persistente, links e anexos de captura;
  provar áudio recebido e resposta de voz Fish. Calls de grupo vêm depois
  com identidade por falante, sobreposição, consentimento e áudio real.
  Agente auxiliar de tarefas é experimento separado, não requisito do piloto.

### Regressões da bateria física no Discord (03/12)

- Visão: dois anexos em mensagens distintas foram analisados. A descrição da segunda
  chegou à resposta, mas a realização a tratou como revisão da primeira e trocou
  o referente da legenda. O protocolo agora ancora o anexo no turno atual e não
  infere identidade pela semelhança. Sem repassar pixels ao modelo de diálogo.
- Grupo: a entrada real falhou com HTTP 500 / PostgresRuntimeError. Reproduzido no
  PG18 sintético com duas mensagens diretas no mesmo canal: faltavam duas formas
  estáticas do UPDATE que encerra turnos pendentes no registro SQL revisado.
  Adicionadas as formas por falante e por sessão (mudança de foco), conservando
  escopo, exclusão da mensagem atual e estados terminais. Sem migração.
- Web: a busca rápida agora rejeita páginas curtas de redirecionamento sem conteúdo
  e tenta até uma referência alternativa já ranqueada (5 s) se faltarem duas
  fontes distintas, apenas se houver margem no orçamento global. Preserva a
  numeração e não conta páginas não lidas.
  A pesquisa real ainda requer revalidação; não há garantia de uma segunda
  fonte quando a busca só retorna uma.
- Testes locais focados SQLite/PG18: 158 passaram. CI e Discord físico pendentes
  na revisão publicada para validação.

### Figura citada no mesmo canal do Discord (03/12)

- No teste anterior a Amora só recebeu o nome da figurinha. O novo fluxo
  exige citação nativa, menção real e pedido visual explícito pelo dono
  verificado sobre figurinha que ele mesmo enviou no mesmo canal/servidor.
- Novo exame restrito a PNG estático até 320 KiB, atrás de flag em Core e
  worker. Outros formatos exigem percepção verificada já em cache ou
  resposta de indisponibilidade. Não adivinhar expressão pelo nome.
- Apenas o especialista visual primário recebe os bytes temporários e uma
  pergunta fixa. Não enviar histórico, OCR, URL, nome ou bytes ao modelo de
  diálogo; não testar em mídia de terceiros nem alterar escopo de memória.
- Testes sintéticos abrangem fluxo Discord simulando o CDN, SQLite, PG18,
  revogação e eventos de documento alterado/excluído. Discord físico pendente.

### Reteste de grupo e figurinha (03/12)

- Menção nativa respondeu em produção após #409. A interação com figurinha
  seguinte reproduziu outro HTTP 500 em PG18 no caminho antes de enfileirar a
  resposta: faltavam as consultas estáticas do registro da política visual.
- As consultas preservam plataforma/conta/escopo/tipo/id e a autorização
  existente. Teste real em PG18: menção, figurinha sem texto no mesmo canal,
  resposta enfileirada, registro de expressão persistido e processamento
  remoto segue negado quando não concedido. Sem alterações de schema.
- Isso não libera imagem de grupo para provedores nem certifica percepção de
  figurinha citada. A evidência de perícia visual para diálogo permanece
  limitada à DM verificada; metadados não são pixels.

### Transporte de fotos do Discord e motivo da falha (03/12)

- Anexo sem bytes para o Core às 01h34: o worker registrou IMAGE_MIME_MISMATCH,
  antes de qualquer provedor. O original incompatível segue rejeitado. Só uma
  prévia independente do proxy oficial, vinculada ao mesmo anexo/canal e
  validada por assinatura/tamanho, pode ser usada; não é inspeção do original.
- Reproduzido HTTP 422 no endpoint autenticado com prévia WebP válida e
  parâmetros extras no URL opcional de original. O worker agora omite esse
  URL e preserva a prévia. Não há prova de que foi a causa de todos os 422
  reais. A validação do Core e a autorização do usuário não foram relaxadas.
- Retorno explícito de filtragem dos provedores visuais é recusa, não falha
  transitória: não repetir nem enviar a outro provedor. Sem alteração de
  provedor, custos, banco, ou acesso a anexos de terceiros.
- Testes com mídia sintética e simulação controlada, sem usar artes do
  usuário. CI e novo teste no Discord permanecem separados.

### Segundo teste de visão no Discord (03/12)

- Grupo: a pergunta das 02h06 entrou na rota correta de figurinha, respondeu
  sem evidência visual e não registrou análise no provedor. A origem exata
  não é demonstrável com os logs antigos. Agora a entrada distingue citação
  nativa recebida, origem no cache do Gateway, referência ausente/alterada,
  mídia indisponível e resultado do especialista, sem guardar conteúdo.
- A citação permanece restrita à figurinha do próprio dono verificado no
  mesmo canal. APNG e GIF usam no máximo quatro quadros em uma prévia PNG
  de tamanho limitado; a animação original não vai para o modelo. Lottie sem
  evidência verificada em cache continua indisponível, sem deduções pelo nome.
- Na DM, o anexo das 02h09 chegou ao Core; o Groq devolveu schema inválido e
  o fallback também falhou. Não houve recusa explícita registrada. A outra
  foto foi analisada às 02h11. Os provedores agora têm diagnóstico fechado
  por status HTTP ou campo/tipo de erro, nunca imagem, URL ou saída textual.
  A resposta distingue recusa, formato de saída inválido e falha do provedor.
- Nenhuma moderação, autorização, conta ou migração alterada. Validação
  local usa dados sintéticos; validação física da figurinha segue pendente.

### Continuidade e voz da Amora na DM (03/12)

- Auditoria de metadados em produção, somente leitura: três turnos da DM
  continham 10, 18 e 13 entradas recentes, mas representavam apenas 1, 3 e
  3 trocas distintas. Nenhuma entrada pertencia a outro canal, nenhuma
  compilação usou perfil compartilhado ou registrou estouro de envelope.
- A seleção da janela era por linhas. Uma resposta repartida em muitos
  segmentos podia expulsar as trocas anteriores e até o pedido que a
  motivou. Limite novo: abertura e fechamento de cada resposta recente,
  preservando a seleção por assunto e a ordem real, sem editar o histórico.
- Na DM da conta verificada do dono no Discord, o realizador usa o estado
  afetivo e o histórico permitidos para falar como Amora; não substitui
  a reação de personagem por uma resposta genérica de atendimento. Não
  inventa lembranças, emoções biológicas ou vínculo. Grupo inalterado.
- A resposta relatada às 02h44 veio do OneAIAPIKey. Como a autorização
  permite só a frase atual mascarada, sem histórico ou estado afetivo, o
  roteador agora exclui esse fallback de DMs que dependem de lembrança,
  vínculo ou continuidade. Perguntas independentes continuam elegíveis;
  se necessário, a cadeia segue para um provedor que já tem contexto autorizado.
- 72 testes focados passaram; inclui entrada Discord sintética com Numes
  indisponível, pulando OneAI e preservando o contexto para Groq. Sem alterar
  modelo preferido, ampliar compartilhamento ou migrar/apagar dados.
  CI e reteste físico são gates independentes.

### Modo Cena na DM do proprietário — continuidade ficcional V1

- Solicitação: cenas detalhadas em português, com percurso narrado e retomada a partir do ponto já entregue, sem transferir essa extensão para a conversa comum.
- O Core distingue abertura explícita de cena, continuação de uma cena realmente entregue e conversa comum. O início fica restrito a texto na DM Discord verificada e consentida de BK; nenhum novo acesso a grupo, visão, web ou provider.
- A ficha traz a premissa e o trecho final do último envio confirmado naquela DM; não lê rascunho, outra sessão, mensagem invalidada ou resposta de falha. O contexto comum não trata a ficção como fato. O turno não solicita reflexão nem avaliação afetiva; estado canônico, banco e providers não mudam.
- Transporte mantém os parágrafos; o plano autoriza narração e uma resposta curta de indisponibilidade. Testes usam dados fictícios e exercitam o começo/fim na praia, o ACK, retomada, isolamento entre DMs, metadados falsificados e o caminho de geração durável.
- Certificação live: pendente até CI e prova de uso na DM. O conteúdo e a qualidade criativa de uma geração real não são provados por uma resposta simulada.
- Correção de CI no PR #415: o novo ramo de narração respeita os contextos mínimos legados usados pelo validador de recuperação; ausência do campo ficcional não altera o contrato preexistente.

### Confiabilidade Discord (03/12) — RUN 1: falhas de imagem

- Plano em [AMORA_DISCORD_RELIABILITY_2026-12-03.md](../AMORA_DISCORD_RELIABILITY_2026-12-03.md). Evidência histórica de falha de MIME e de saída inválida separadas de moderação explícita; reprodução da hipótese de estrutura espacial inválida com fixtures neutras.
- Correção: preserva descrição geral validada quando só o bloco espacial falha; saída vazia não conta como visão. HTTP sem marcador de moderação não é recusa; a recusa explícita não atravessa fallback. Não inclui imagens privadas, conteúdo de logs ou mudança de autorização.
- Testes locais de imagem/ingress e regressões de sticker incluídos; teste do arquivo original permanece manual. Nada a migrar.

### Confiabilidade Discord (03/12) — RUN 2: contexto, cota e saída

- Groq distingue HTTP 413 e rejeição explícita de contexto, 429/cota e timeout. Resposta 200 incompleta agora é checada antes de interpretar o JSON; repetição de um conteúdo parcial não conta como sucesso. Gemini também identifica MAX_TOKENS/recusa estruturada.
- Mantém o orçamento normal, técnico e Cena. Quando há limite comprovado na saída curta de uma DM verificada, tenta uma vez com o mesmo texto/contexto e teto maior dentro do orçamento, após renovar autorização. Não empilha recuperação de tamanho de entrada com recuperação de saída. Mantém Gemini de reserva para falhas elegíveis; não repassa recusa explícita.
- Gate local: 117 passaram, 51 variantes dependem do lab descartável PostgreSQL do CI. Leituras e sinais técnicos não comprovam qual limite afetou uma interação específica sem horário/ID.

### Confiabilidade Discord (03/12) — RUN 3: figurinha no próprio pedido

- Reprodução local confirmou: o envio nativo entregue como metadados, junto de uma menção ou resposta à Amora, não acionava pixels sem citar a figurinha num segundo turno.
- Atende uma figurinha nativa no pedido explícito, com dono verificado, consentimento e vínculo exato à mensagem/grupo. Preserva a citação já existente, não descreve pelo nome da figurinha, não passa pixels a modelo de diálogo e não encaminha recusa explícita.
- Gate local: 72 testes Python focados e 147 Node do worker. Ativar AMORA_DISCORD_CURRENT_STICKER_VISION nos dois serviços somente após confirmada a versão compatível, mantendo o gate preexistente. Lottie continua sem leitura nova quando não há renderização certificada; somente cache semântico verificado, se houver.

### Confiabilidade Discord (03/12) — RUN 4: resposta de voz sob pedido

- Piloto desligado por padrão; `AMORA_DISCORD_OWNER_VOICE=1` precisa estar ativo no Core e no worker Discord. Só uma DM verificada de BK com processamento remoto permitido e um pedido textual explícito pode selecionar a entrega. “Responde em áudio: conta uma curiosidade curta sobre o mar” gera um único anexo WAV reproduzível; um comando sem assunto pede o assunto por texto. Grupo, conversa comum, call e escuta de áudios não mudam.
- Reusa a referência aprovada da Amora e `s2.1-pro-free` no Core. Limites do piloto: 600 caracteres, 45 segundos e 4 MiB; sem rota paga, sem troca para Gemini TTS e sem novo segredo. Fish só recebe o texto final elegível, não o histórico ou os IDs do Discord. Literais confidenciais configurados não seguem ao Fish. Áudio em memória, sem cache persistente ou URL pública criada pelo app. O envio cria um anexo normal no Discord, não uma bolha de voz nativa.
- Core autoriza a extensão somente com credencial do worker, lease atual, origem na mesma DM e vínculo verificado do dono. O worker checa a revisão antes e depois da síntese; falha de síntese entrega o texto, e envio externo ambíguo não é repetido. O caminho durável de texto permanece ativo para turnos comuns; o pedido explícito de voz usa o caminho síncrono do piloto.
- Validação local por impacto: 79 testes Python e 52 Node passaram; Fish, Discord e entradas foram simulados. CI integral e teste físico na DM ainda pendentes; nenhum deploy, pagamento ou envio real feito por esta RUN. Desligar a flag nos dois serviços é o rollback; nenhum banco ou dado de memória precisa ser alterado.

### Confiabilidade Discord (03/12) — RUN 5: piloto de conexão a call

- Piloto desligado: comando explícito, identidade Discord verificada do proprietário e um canal de voz de staging permitido. O runtime valida o tipo de canal e usa o Gateway já aberto com DAVE compatível com Node 22. O modo padrão entra mudo/ensurdecido e sai no limite, desconexão ou comando.
- A separação de fontes foi validada com falas sintéticas simultâneas ligadas a IDs distintos e invalidação na troca de participantes. O piloto não captura, transcreve, grava ou envia fala de participantes. A etapa com playback e UDP reais continua separada.
- Gate local no Node 22 exato: 154 testes e carregamento DAVE em ambiente de desenvolvimento; na integração 43 Python e 18 Node. O Docker Alpine e uma call autorizada são provas independentes; o serviço não ganhará permissão automática para entrar em produção.
- Smoke Fish do RUN 4 com texto 100% fictício, sem postar no Discord: o endpoint grátis entregou PCM válido de cerca de 2 s, mas os tamanhos RIFF/data de streaming eram placeholders e acionaram a rejeição de duração. Normalização restrita ao cabeçalho observado antes dos limites de duração/frame; WAV comum, bytes, alinhamento e PCM continuam estritos. O mesmo reparo é usado pela amostra opcional de call.

### Confiabilidade Discord (03/12) — follow-up dos testes manuais

- Os prints e a reprodução sintética isolam o erro de despacho: uma resposta nativa à própria figurinha com “Amora, veja essa figurinha” não satisfazia o vocabulário visual, e “Amora mim mande um áudio” não satisfazia a gramática de voz. A resposta de grupo às 12h46 entrou em diálogo normal (Gemini); o erro de diálogo na DM não comprova falha do Fish. Reproduzido com as duas frases antes da alteração, sem reenviar mensagens do usuário a provedores.
- Worker e Core reconhecem o pedido visual direto em português; preservam menção/referência nativa, proprietário, consentimento e vínculo ao sticker exato. Se a mídia não puder ser lida, vale a resposta factual existente, não o improviso da conversa. Comando de voz sem assunto usa uma saudação local em pt-BR, sem ler ou dublar o histórico. A claim guarda as verificações existentes e só admite a saudação exata nos pedidos sem assunto; uma frase com assunto segue o fluxo anterior. Nenhum ajuste de memória, configuração, provider, grupo de voz ou ativação.
- Gates: fixtures Gateway/Worker, Core e HTTP de claim passam pelos caminhos reais com mídia e APIs simuladas. CI antes de promover; o próximo teste manual confirma a renderização da figurinha e o recebimento de um WAV na DM separadamente.

### Confiabilidade Discord (03/12) — vocativo digitado e figurinhas nativas

- Evidência em produção: as duas mensagens autorizadas continham pedido visual com “Amora” digitado, sem menção nativa. Uma era resposta à própria mensagem no mesmo canal com um PNG nativo e a outra continha um PNG nativo no pedido. O classificador anterior devolveu NOT_REQUEST nos dois casos; em diagnóstico sem envio, inserir somente o sinal de menção na cópia em memória vinculou a origem correta e a transferência real na CDN devolveu PNG_READY nos dois casos. Nenhum pixel foi persistido ou enviado ao modelo no diagnóstico.
- Permitir vocativo inicial inequívoco só com solicitação visual e referência nativa exata à própria figurinha, preservando as regras de identidade verificada, consentimento, privacidade, resposta e isolamento. Não buscar histórico por proximidade nem inferir pelo nome da figurinha. Markdown ou texto imitando IDs não adquire autoridade nativa.
- Fixtures sintéticas reproduzem as duas formas reais e os casos negativos. Validar CI antes de promover e separar confirmação de deploy de teste visual real. Sem mudança de memória, provedor, permissões Discord nem superfície de voz.

### Contrato compartilhado de entrada dos modelos (06/12)

- Base: main `fd63ac1`. Os caminhos legados serializavam estado e falas de
  formas diferentes; os caminhos modernos já tinham fronteiras de autoridade,
  mas repetiam a lógica de montagem. `ProviderPrompt` centraliza instruções,
  contexto previamente autorizado pelo Core e diálogo. Mantém os papéis nativos
  e os IDs reais de cada interlocutor, exclui a cópia do turno atual e preserva
  a projeção compacta onde já havia orçamento específico.
- Cobertura: Groq base/V1 e Responses, Gemini V1/produção, Cloudflare,
  OpenRouter, Numes, NVIDIA/Mistral e fallback OneAIAPIKey com entrada reduzida.
  Sem mudança de roteamento, modelo escolhido, permissões ou persistência.
  Tarefas especializadas preservam seus contratos mínimos.
- Evidências locais: 171 testes focados, incluindo requisições interceptadas
  no transporte, 35 contratos Node de mensageria e smoke tests do Core.
  Nenhum prompt real foi enviado a um provedor. O teste GPG do arquivo
  Northflank falha também na base neste ambiente, que não permite criar o
  socket do agente; não foi desabilitado. CI da branch e validação live são
  gates separados, pendentes antes da entrega em produção.

### Perspectiva em falas diretas citadas (06/12)

- Base `72a78c9`. No caso sintético enviado por BK ao Discord, Amora
  acertou a dona da chave e quem declarou a devolução, mas trocou BK
  por Rafa ao interpretar o “você” da fala de Lia. Em reprodução offline,
  o ACIR não resolvia esse “você” e também aplicava o quadro da fala citada
  ao “me” do narrador antes das aspas.
- A anotação separa a oração de relato da fala direta delimitada. Um
  destinatário explícito (“me disse”, “falou pra mim”) vincula a segunda
  pessoa ao narrador, não a uma pessoa apenas mencionada dentro da fala.
  Para nomes que não estão no registry, mantém offsets do sujeito citado,
  não cria IDs. Sem destinatário sustentado, preserva a incerteza.
- Os offsets seguem no contexto de geração; o literal continua só no
  diálogo. Sem mudança de personalidade, autorização de ações, memória
  persistente ou configuração de providers. Testes do Core e do payload
  são offline; repetir o caso no Discord depois de publicar.

### Cota de diálogo e continuidade Discord — incremento inicial

- Produção base `2651cc2`: os dois casos curtos foram entregues pelo
  Gemini. O Groq/Qwen foi selecionado e barrado localmente antes do envio;
  o log anterior não discriminava limite em bytes, em tokens ou ambos.
- Projeção compacta deduplica registros de rota literalmente idênticos,
  sem retirar fala, ordem, papéis ou status distintos. O limite de 40.000
  bytes e os orçamentos não foram ampliados. O journal e o log permitem
  distinguir a estimativa de tokens, a reserva de saída e o corpo medido
  sem registrar o conteúdo. A economia não certifica as duas cenas live.
- Geração longa: rascunho de seção continua privado até a validação
  completa. Espera usa reset válido informado pelo Groq (ou fallback
  conservador), sem prender o worker durante o cooldown. O checkpoint
  inclui entrada, histórico, correções e revisão; para pedido técnico
  sem dependência de horário, não expira só por mudar o relógio atual.
- Entrega: a primeira parte responde ao original; as próximas usam o
  último recibo Discord confirmado no mesmo canal. O Core continua
  registrando ordinais e leases, sem repetir prefixo confirmado. Se a
  mensagem anterior estiver sabidamente deletada, usar a original. Se
  o Discord perdeu a referência sem evento conhecido, permite envio
  sem referência; não tenta um segundo POST não comprovado. Sem ping.
- Limite explícito: recuperar rascunho e recuperar entrega são coisas
  diferentes. Este incremento ainda **não** despacha a seção 1 enquanto
  a seção 2 aguarda cota. A próxima etapa precisa de checkpoint de
  publicação em paralelo ao job de geração, com fence transacional por
  sessão, validação de correção posterior e retomada sem duplicação.
  Nenhuma migration, flag nova ou mudança live nesta etapa.

### Continuação visível em espera de cota — piloto Discord DM

- Base: main `2651cc2` mais incremento #426 (11 checks aprovados).
  Piloto desligado por padrão: `AMORA_DISCORD_EARLY_DETAIL_SECTION=1`,
  apenas fila textual durável e DM verificada/consentida de BK, sem bridge
  de prévia realtime, sem voz, sem nova migration.
- Em espera de cota, o Core pode publicar uma primeira seção validada de
  até 2.000 unidades UTF-16. A fila usa um ID por turno/ordinal e revalida
  lease, origem, revisão, binding e snapshot de sessão antes de preparar
  a saída. A seção inicial não encerra o job pai. Só um ACK válido dá o
  ID Discord para a continuação; uma entrega externa ambígua não é repetida.
- Ao retomar, preserva a seção confirmada, manda só o restante, cita a
  mensagem confirmada e mantém a fonte original para invalidação. A correção
  causal explícita pode chegar durante a espera (janela até 15 min, critérios
  de sessão/autor/origem existentes). Mudança explícita de assunto ou
  interrupção cancela só a continuação; não reescreve o que saiu nem cancela
  o novo pedido. Restam os limites do classificador lexical; entrada
  ambígua não é tratada como correção certa.
- Testes de fila: seção inicial disponível em retry_wait, ACK inválido e
  expirado, sem envio repetido, continuação só após ACK, recriação do
  dispatcher, correção depois da janela curta e assunto novo. Worker
  rejeita recibo que não pertença ao bot e canal esperados.
- Rollout: manter flag desligada até CI, ambiente de teste e autorização
  operacional do host. Desativá-la impede novas seções adiantadas; job
  com recibo confirmado pode terminar sem repetir a primeira. O registro
  de entrega vive no outbox; o histórico canônico completo ainda é
  materializado ao concluir a resposta. Sem teste live Discord/Qwen aqui.

### Inferway como rota primária social configurada — 2026-12-06

- Pedido do operador: Inferway/Qwen → Groq → Gemini, sem amputar contexto
  para caber no Groq. Implementado com a chave do Core, com rollback por
  remoção da chave, sem alterar reflexão, piloto ou schema persistente.
- Shell no Northflank no deploy de base: pedido sintético de 47.918 bytes e
  schema de realização nativo recebeu HTTP 200 do Qwen 3.8 27B Uncensored
  fixado (14.496 tokens de entrada, 91 de saída, finish stop); o modelo
  identificou Joana corretamente. Nenhuma DM ou histórico real no teste.
- Não é certificação do bot em produção. Validar novo SHA em execução e
  conferir o provedor no log de um turno real após CI e deploy.

### Discord Voice: piloto de conversa do dono — 2026-12-06

- Base `80f50b8`; extensão isolada do piloto DAVE anteriormente ensurdecido.
  A chamada permanece desligada sem flag e IDs de staging concordantes.
  O comando explicita Groq; a checagem de roster e canal privado exclui
  terceiros do piloto e cancela a sessão quando o canal deixa de ser exclusivo.
- Não usa mídia assíncrona da DM nem muda a ordem dos providers do Core.
  Turnos de Opus em RAM → Groq Whisper após silêncio → diálogo canônico
  PERSONAL com sessão própria → validação integral → Fish S3 Pro Free
  e PCM incremental → FFmpeg/Opus na call. Sem fallback de voz pago.
  Não é STT duplex; a latência real ainda não foi medida.
- Validação de unidade e contrato: suites direcionadas Python, happy path e
  negações do endpoint, verificação de modelo/voz/formato nas requisições
  Fish, testes do worker e DAVE/FFmpeg/demux reais sem rede de Discord.
  Falta CI no SHA submetido e entrada real num canal de staging com Northflank,
  UDP/DAVE, saída quando outro membro entra, interrupção e tempo até playback.

### Piloto Discord ao vivo — guarda de entrada e reprodução (06/12/2026)

- Incidente no canal privado: três de cinco turnos do recorte já chegavam ao Core
  com agradecimento atribuído à entrada, antes de a Qwen gerar a resposta.
  Áudio bruto não foi retido. Nenhuma mudança no prompt cognitivo nem na voz.
- Antes de acionar STT, o worker exige variação de energia na banda vocal,
  com descarte de sinal fraco ou constante. É uma guarda acústica local,
  não autenticação de voz. No piloto, Groq recebe idioma explícito, sem dica
  textual, e a fala registrada exige evidência de segmento, inclusive em
  cumprimentos curtos. Uma cláusula duvidosa rejeita o turno inteiro.
- Reproduzido outro mecanismo de corte: o player nativo encerra com o limite
  anterior de cinco quadros vazios mesmo se ainda houver PCM a caminho.
  O piloto passa a tolerar até 1,5 s de falta de quadros, sem mudar os
  encerramentos de segurança ou falar por cima do dono.
- Validado localmente com Ogg/Opus sintético, player nativo e respostas STT
  simuladas. Reteste físico pendente: “oi” claro, ventilador, microfone aberto e
  reprodução até o fim. Fala clara de outra pessoa captada pelo mesmo microfone
  ainda não é distinguível como identidade. Notas de voz e DMs não mudam.

### Confiabilidade Discord (07/12) — descrição visual de figurinhas

- Fixtures para PNG atual e citado reproduziram a instrução genérica de OCR
  no sensor e a recusa agregada `DESCRIPTION_BLOCKED`. Os sinais operacionais
  recebidos não estão correlacionados por turno e a causa exata segue aberta.
- O pedido interno de figurinha pede uma frase de até 650 caracteres e
  `visible_text` vazio. Figurinha e visão padrão compartilham o teto existente
  de 650. Controles, links/menções e as duas políticas de divulgação continuam
  validados. Respostas rejeitadas mantêm o fallback, sem truncamento ou nova
  chamada.
- O campo sanitizado `detail` discrimina a primeira regra que bloqueou a
  descrição. O motivo agregado e a resposta ao usuário seguem compatíveis.

### Confiabilidade Discord (06/12) — figurinha nativa na DM

- A admissão visual de fotos na DM não identificava assets `sticker_items`, e
  a ingestão de figurinhas atuais/citadas exigia um grupo. Assim uma figurinha
  inédita enviada diretamente na DM chegava sem pixels.
- A DM principal e consentida do proprietário verificado pode receber uma
  figurinha nativa sozinha, com pergunta visual ou citada em resposta nativa
  à sua própria mensagem intacta. O worker confirma o vínculo do dono antes
  de baixar. O Core confirma autorização, vínculo e validade da fonte antes
  e depois do sensor visual. Grupo continua com os mesmos opt-ins e regras.
- PNG diretamente; APNG/GIF usam a grade temporal já validada. Lottie continua
  sem interpretação nova de pixels; não fingir que o nome constitui evidência.
  Reusa a configuração visual existente; sem provedor, credencial ou serviço
  novo. `AMORA_DISCORD_DM_STICKER_VISION=0` desativa apenas este caminho.
- Fixtures verificam a DM sem texto, pergunta natural em resposta, fonte de
  terceiro ou outra sala, flag, consentimento, imagem indisponível e escopo.
  Regressões de grupo e de animação foram rodadas; validação Discord ao vivo
  segue distinta do CI.

### Confiabilidade Discord (07/12) — limite de palavra em pedido visual

- Na base `50b783fdac68a6d82dc1812d979605338f82ed40`, a fixture de servidor
  reproduziu um pedido dirigido à Amora que o Core interpretava, mas o worker
  descartava antes do download. O limite de palavra JavaScript não reconhecia
  o `ê` final de “o que tu vê”.
- O worker agora reconhece a fronteira Unicode nesse vocabulário. Flags,
  consentimento, identidade, vínculo nativo e checagens do Core seguem iguais.
- A regressão falhou antes do ajuste. Depois, passaram 37 testes Node e 93
  Python, com Gateway, CDN e provedor simulados e FFmpeg local. Revisão em
  rascunho. A causa do incidente no Discord depende de evidência operacional.

- Complemento no PR #450: o formato coloquial com infinitivo após o vocativo
  também falhava no worker e no Core, tanto para figurinha atual quanto
  citada. Os dois reconhecedores agora incluem esse verbo no padrão direto.
  As fixtures cobrem texto sem vocativo, flag desligada, ausência de
  consentimento e outro autor. Após o ajuste, passaram 39 testes Node e 103
  Python com dados sintéticos.

## 2026-12-13 — preparação local PG somente para recibos /delete

Checkout separado da base 77816771; referência 4ce4e916 usada sem mesclar o lab.
Schema próprio, gates/TLS do Core preservados, migração fora do startup, endpoint
restrito e transferência somente de recibos. Defaults OFF. 51 testes Python e 53
Node verdes, sem skips, PG18.7/TLS sintético em namespace sem rede externa.
Não há aceite real Aiven/Discord nem alteração do volume/job de recuperação.
Detalhes, erros do ensaio, limites e roteiro em ../DELETE_RECEIPTS_POSTGRES_PREPARATION.md.

## 2026-12-13 — lookup de recibos em lote, correção sobre 11f6e89c

Repro 20 consultas para 20 mensagens. Corrigido para getMany parametrizado nos
adaptadores Core/SQLite; partes sequenciais, validação integral antes de qualquer
invalidação e fail-closed em erro. Nenhuma mudança do backend Python de runtime.
59 testes Node e 52 Python verdes, sem skips, incluindo Core/PG18/TLS sintético.
Detalhes em ../DELETE_RECEIPTS_POSTGRES_PREPARATION.md. Somente commit local.

## 2026-12-13 — invalidações /delete em lote sobre 83d831e7

Endpoint messaging autenticado, limitado a 100 itens/revisões individuais, usando
as fences e operações canônicas; worker envia somente ausências confirmadas e
propaga erros. Reentrega reconsulta recibos e converge inclusive após sete itens
persistidos e resposta 500. Um evento de 100 IDs passa com um POST: 97 comuns
invalidados, três protegidos intactos. Core/PG18.7/TLS descartáveis, SystemClock,
sem avanço por request; controle 429/Retry-After confirmado em 3,703 s reais.
154 Python e 71 Node verdes, zero falhas/skips; quatro avisos existentes, diff
--check verde. Sem serviços reais/push/deploy; somente commit/patch privado.
Evidência, comandos, falha inicial da asserção SQL e limites em
../DELETE_RECEIPTS_POSTGRES_PREPARATION.md. Não é certificação live ou CI integral.
