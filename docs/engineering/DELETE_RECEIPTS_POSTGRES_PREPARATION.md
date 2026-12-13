# Recibos /delete — preparação PostgreSQL de produção, somente local

Base exata: `77816771fbc41312135ca70c2e3dbe0f3983f098`.
Referência: `4ce4e91653d471c67cb18e9b5a670037098baa49`, só protocolo do cliente e
cenários de recibos. Checkout novo: `/workspace/amora-delete-pg-production`.
Não se mesclou a branch de laboratório, nem seus stores, migrations ou flags.
Não há alteração de RPG, diário, Pessoas, banco canônico, modelo, voz, C1/C2,
pyproject ou lockfiles. Nenhum volume/job de recuperação foi lido ou modificado.

## Contrato implementado

`storage/cleanup_receipts.py` guarda só namespace, scope_hash, state e fingerprints
de importação no schema próprio `amora_cleanup_receipts`, versão 1. Não contém
texto, IDs Discord brutos, mensagens ou referências de memória. Estados mantidos:
armed/accepted/uncertain. Hash SHA-256 de JSON `[application,account,channel,id]`
continua exatamente o algoritmo do SQLite legado.

A fábrica de conexão e as verificações existentes foram extraídas, sem remover
nenhum gate, de `aiven_staging_core_backend.py` e
`aiven_production_core_backend.py`. O Core e os recibos compartilham a validação de
CA em arquivo montado, DSN Aiven, endpoint fixado (host/porta/database), PG18,
`sslmode=verify-full`, verificação da conexão efetiva e erros sem credenciais.
Nenhum fallback ou descoberta de destino foi acrescentado. O nome histórico do
schema do Core continua o mesmo que a base usa em produção; o schema dos recibos
é novo e separado. O componente não depende de PostgresJournal/PersistenceLab.

A ativação exige TODOS os gates existentes do Core de produção, inclusive
`AMORA_STORAGE_BACKEND=postgres`, aprovação independente do Core, modo cloud,
durabilidade de assets e ausência da aprovação conflitante de staging. Acrescenta:

| Variável | Contrato |
|---|---|
| `AMORA_CLEANUP_RECEIPTS_BACKEND` | unset/`off` por padrão; somente `postgres` ativa |
| `AMORA_CLEANUP_PG_APPROVAL` | `AUTHORIZE_VERIFIED_DELETE_RECEIPTS_PG18` após gate humano |
| `AMORA_CLEANUP_NAMESPACE` | hash 64 hex, binding explícito do ledger, nunca inferido |
| `AMORA_CLEANUP_INTERNAL_TOKEN` | credencial exclusiva, >=40 caracteres, não igual a admin/messaging/voice/master |

A rota só registra se o backend ativo do Core corresponde ao target fixado.
Discord não recebe DSN, CA ou senha PG. Worker usa, explicitamente:
`AMORA_DISCORD_CLEANUP_CORE_V1=1`, `AMORA_DISCORD_CLEANUP_CORE_URL`,
`AMORA_DISCORD_CLEANUP_CORE_TOKEN`, `AMORA_DISCORD_CLEANUP_NAMESPACE`.
O token deve corresponder ao serviço e o namespace ao ledger. Configurar cliente
Core e caminho SQLite ao mesmo tempo é erro, nunca fallback. URL fora de loopback
exige HTTPS. Essas variáveis não estão habilitadas por padrão.

O único endpoint novo é POST
`/v1/internal/cleanup/<namespace>/{reserve|settle|lookup}`. Token e namespace são
verificados independentemente. O papel cleanup não tem memória, estado geral,
rotas worker, operador ou outras superfícies. Admin/messaging/Web não substituem
a credencial desse endpoint. Corpo <=8192 bytes, lote <=100 hashes distintos.
Não há endpoint HTTP de migração, exportação ou enumeração de todo o ledger.

A reserva inteira é persistida numa transação ANTES da chamada destrutiva.
Lotes sobrepostos são recusados sem reserva parcial. Capacidade de 100.000 por
namespace. Estados existentes, inclusive armed, impedem reenviar o mesmo delete.
Somente armed pode ser liquidado; null só libera após rejeição definitiva.
COMMIT/response ambíguos não têm retry transparente. Falha de reserva impede a
chamada Discord; falha de settlement conserva armed/uncertain e encerra o lote.
Lookup indisponível suspende invalidação indevida de memória como no contrato
anterior. Retry-After do Discord não mudou; o cliente de recibos preserva a string
recebida e não cria loop. API indisponível responde 503, Retry-After 1.

Há no máximo quatro conexões transitórias de recibos por instância de store,
statement timeout 5s, lock timeout 4s e serialização transacional de escritores.
Esse orçamento é ADICIONAL ao pool do Core: capacidade/headroom reais são gate,
não se presume que uma conta Free aceite essa concorrência ou tenha custo zero.
Nenhum recurso externo foi criado ou aumentado.

## Schema e permissões mínimas

Startup não conecta/migra os recibos. Cada operação confere schema/versionamento,
colunas, nulabilidade, PK/CHECKs e marker; schema ausente, desconhecido ou alterado
falha fechado. Migração é operação Core-only separada, com confirmação literal
`AUTHORIZE_CLEANUP_RECEIPTS_SCHEMA_V1`. Ela cria somente o schema/tabelas desse
componente numa transação; recusa adoção de objetos desconhecidos. Sem downgrade,
TRUNCATE, remoção de schema ou migration automática no processo normal.

Privilégios propostos, sujeitos à revisão do administrador da instância real:

- Runtime Core: CONNECT no banco; USAGE em amora_cleanup_receipts; SELECT em
  schema_version/imports; SELECT/INSERT/UPDATE/DELETE somente em receipts.
- Importador Core-only: os anteriores e INSERT em imports. Não precisa de leitura
  de tabelas de memória, mesa ou diário para transferir recibos.
- Migrador separado: CREATE SCHEMA no banco e criação dos três objetos/constraints;
  deve ser dono desses objetos ou receber direitos DDL temporários aprovados.
- Discord: nenhum privilégio PG; somente a credencial do endpoint restrito.

O ensaio usou um papel runtime sintético com esses grants e comprovou reserva e
settlement, com DDL e leitura de outro schema negados. Não concedeu privilégios
em conta real. Não há criação automática de roles pelo produto.

## Snapshot, importação e retorno

`cleanup_receipt_transfer.py` e `tools/ops/delete_receipts_pg.py` não são importador
canônico de memória. Aceitam snapshot regular readonly com a tabela original
cleanup_receipt_v1, duas colunas TEXT scope_hash/state e nenhum outro objeto de
usuário. Primeiro recusam outro domínio por metadados; só então fazem integrity
check completo. Há limite de tamanho/instruções e <=100.000 entradas válidas.
Não normalizam, adivinham, reclassificam ou reconstroem IDs/estados.

O namespace do operador deve coincidir com o binding configurado no store ANTES
de ler a fonte. O SQLite antigo não registra namespace legível: identificar qual
ledger/conta ele representa exige evidência externa do operador, não é algo que
se possa deduzir dos hashes. Se essa evidência faltar, parar.

Dry-run é transação PG readonly, sem DDL, inserts ou marker. Importação é uma
transação de dados+fingerprint, sem sobrescrever conflitos de hash+estado.
Reimportar a mesma fonte não reverte lifecycle posterior. O relatório diferencia
counts da fonte/target, `parity` (igualdade EXATA dos pares), `source_rows_match`
e número de linhas novas. `already_applied` não significa paridade atual se
recebimentos novos/settlements mudaram o destino: isso é declarado no relatório.

Exportação é snapshot consistente de TODOS os recibos atuais do namespace,
inclusive novos. Arquivo privado 0600, versão e checksum SHA-256, sem rows no log.
Rollback verifica checksum, namespace, contagens e pares antes de criar um SQLite
NOVO exclusivo, no formato que o worker legado lê. Nunca substitui a fonte nem
reativa uma cópia antiga. accepted/uncertain/armed continuam impedindo reenvio.
A volta posterior a PG pode encontrar conflitos legítimos com estado antigo;
parar para reconciliação aprovada, não sobrescrever nem repetir delete.

Comandos preparados abaixo são para FUTURA operação autorizada, não executados
contra produção neste checkpoint. O ambiente deve já ter os gates aprovados e as
credenciais montadas por seu mecanismo existente; não passar segredo na linha.

```sh
python tools/ops/delete_receipts_pg.py migrate --confirmation AUTHORIZE_CLEANUP_RECEIPTS_SCHEMA_V1
python tools/ops/delete_receipts_pg.py check --namespace <binding-aprovado> --file <snapshot-final-privado.sqlite>
python tools/ops/delete_receipts_pg.py import --namespace <binding-aprovado> --file <snapshot-final-privado.sqlite> --confirmation IMPORT_FINAL_FROZEN_DELETE_RECEIPTS_SNAPSHOT
python tools/ops/delete_receipts_pg.py export --namespace <binding-aprovado> --file <novo-export-privado.json>
python tools/ops/delete_receipts_pg.py rollback-sqlite --namespace <binding-aprovado> --file <export-mais-recente.json> --output <novo-ledger-privado.sqlite>
```

## Roteiro de virada e critérios de parada — NÃO executado

1. Revisar plano/uso/cobrança reais, espaço, privilégios, connection limit/headroom,
   backup e janela autorizada. Não presumir custo pela existência de cota gratuita.
2. Só após autorização, executar o preflight Aiven existente em leitura
   (`python -m amora.storage.aiven_preflight`), CA montada e endpoint fixado.
   Conferir PG18/TLS/identidade efetiva, collation do Core, grants e schema próprio.
   Não mudar as variáveis/pins do Core já protegido para fazer o preflight passar.
3. Congelar novas intenções/confirmações /delete pelo dono único e drenar o lote
   existente. Conferir conclusão de busy/inflight e do último pedido/settlement
   através de operação autorizada do processo único. A base NÃO tem API remota de
   freeze/drain: SIGTERM sozinho, tempo transcorrido ou silêncio de log não provam
   drenagem. Se não houver maneira aprovada de comprovar a janela sem novos pedidos,
   PARAR. Não fazer attach, kill forçado ou inventar um controle já instalado.
4. Com o escritor SQLite quiescente, capturar uma cópia consistente pela API de
   backup SQLite, não copiar só o arquivo .db enquanto WAL/escritores estiverem
   ativos. Preservar o original, binding e checksum privados. Usar diretório novo
   de operação, sem alterar volume/job de recuperação existente.
5. Com DDL aprovado, migrar só o schema próprio. Fazer dry-run, importar o snapshot
   final e exigir contagens e pares hash+estado iguais no namespace certo.
   Erro ou resposta ambígua: consultar em leitura antes de decidir; não repetir
   import/reserva automaticamente e nunca reexecutar exclusões para testar.
6. Configurar o endpoint/token/namespace exclusivos no Core e worker, sem DSN no
   worker. Um bot/processo por vez: não iniciar novo worker antes de encerrar o
   anterior e comprovar que não restou escritor SQLite. Não apagar ledger antigo.
7. Antes de QUALQUER exclusão, checar identidade do bot e escopo autorizado e obter
   uma resposta REAL usando memória sintética na conversa de teste aprovada.
   Mesmo provedor/modelo/configuração já autorizados, sem custo novo/fallback pago.
   Este checkpoint não fez essa geração nem essa chamada Discord.
8. Só com esse gate e autorização destrutiva específica, testar um lote sintético
   mínimo, observar confirmação/lista, conferir recibos e evento de exclusão.
   Não simular sucesso real nem tratar apenas HTTP 200 como prova do efeito Discord.
9. Retorno: congelar/drenar novamente, exportar os recibos MAIS RECENTES e criar
   novo SQLite; provar paridade antes de selecionar o retorno explicitamente.
   Não voltar ao snapshot de antes da virada. Nunca ativar dois bots/writers.

## Evidência isolada

PostgreSQL 18.7 real, descartável, network=none, nenhum port publicado. Hostname
fictício pg-synthetic.aivencloud.com mapeado ao loopback no container; certificados
TLS autocriados, CA montada readonly. A fábrica protegida real fez verify-full;
CA errada e pin errado foram rejeitados. Isto NÃO certifica a CA/conta Aiven real.
Os testes não leram credenciais ou recibos reais. Sem dependências instaladas,
pull de imagem ou nova infraestrutura: postgres:18, Python, Node, OpenSSL e venv
já disponíveis. Alterações de owner/mode limitaram-se às chaves TLS sintéticas
criadas para o container, nunca a mounts/credenciais de produção.

O fluxo integrado usa Node real, cliente real, HTTP, Core completo com seu
middleware e seletor de produção, e PG por TLS. Discord é callback simulado e o
worker NÃO abre gateway. Foram semeadas memórias sintéticas derivadas pelo Core:
recibo de cleanup e indisponibilidade preservaram as memórias; exclusão comum
arquivou só a derivada correspondente. Fences e memórias foram conferidas depois
de fechar/reabrir o Core. Geração real de modelo não foi usada.

```sh
docker exec -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/workspace/amora-delete-pg-production/core -e AMORA_DELETE_PG_SYNTHETIC=1 -e AMORA_PG_SYNTHETIC_LAB=1 -w /workspace/amora-delete-pg-production amora-delete-pg-synthetic /tmp/amora-pgv-venv/bin/python -m pytest tests/test_delete_receipts_pg.py tests/test_aiven_production_core_selector.py tests/test_aiven_staging_core_selector.py tests/test_postgres_runtime_connection.py tests/test_postgres_runtime_domain_contract.py tests/test_postgres_run2_core_bootstrap.py tests/test_postgres_run2_discord_core.py tests/test_postgres_domain_parity.py tests/test_postgres_privacy_parity.py -p no:cacheprovider -ra
docker exec -w /workspace/amora-delete-pg-production amora-delete-pg-synthetic /bin/bash -c 'umask 022; /opt/codex/runtimes/codex-primary-runtime/dependencies/node/bin/node --test tests/discord_cleanup.test.mjs tests/discord_cleanup_receipts.test.mjs tests/discord_cleanup_core_receipts.test.mjs tests/messaging_workers.test.mjs tests/messaging_privacy_scope_contract.test.mjs'
git diff --check
```

Resultados: **51 Python aprovados**, incluindo **12 casos novos**, quatro avisos
existentes, zero skips (16,66 s); **53 Node aprovados**, zero falhas/skips (3,76 s).
Rechecagem final dos 12 casos próprios: 12 passed, quatro avisos, zero skips.
Compilação Python em memória e diff --check passaram. A suíte cobre migração
explícita/rollback DDL, startup sem DDL, importação repetida/conflitante/rollback,
fonte errada/corrompida, retorno com recibos novos, namespace, credenciais, grants,
capacidade, concorrência, indisponibilidade, COMMIT/response ambíguos, memória,
reinício e Retry-After. Não há reivindicação de integração Discord real.

Correções do ensaio: permissões dos certificados sintéticos impediram o primeiro
start; a cópia interna no container foi preparada para o usuário postgres. A revisão
de schema passou a distinguir NOT NULL do catálogo PG18, mantendo sua conferência
por is_nullable. Uma fixture de CA inválida excedia o limite do loader; foi trocada
por CA sintética válida mas não confiável para provar rejeição TLS real. Houve uma
invocação de edição com sintaxe inválida, sem alteração aplicada, depois corrigida.
As primeiras asserções de teardown usavam BootstrapBackend sem desembrulhar seu
delegate; foram corrigidas. Uma sequência longa bateu no rate limit existente:
o ensaio usa SimulatedClock para janelas de 61s, sem desabilitar os gates nem
reescrever Retry-After.

A primeira regressão de paridade do Core falhou por collation en_US.utf8 do banco
sintético (ordem de aliases diferente de SQLite). Só o banco DESCARTÁVEL foi
recriado com collation/ctype C; a matriz inteira foi refeita e passou. Nenhuma
mudança de Pessoas/ordenação foi feita. Não se sabe a collation real do Aiven;
continua sendo evidência de preflight requerida, não uma propriedade certificada.

## Limites e próximo gate

Preparação local validada; produção NÃO ativada nem certificada. Faltam configuração
real de privilégios/CA/pins/conta/capacidade, backup/restore, prova de quiescência e
binding do ledger, paridade do snapshot real e smoke real não destrutivo com memória.
Todos exigem autorização operacional posterior. Sem push, merge, deploy, acesso
Aiven/Discord real, alteração de apps, secrets ou volume/job de recuperação.

## 2026-12-13 — correção local do lookup de MESSAGE_DELETE_BULK

Pai: 11f6e89c6e15a7c3c4980646a1a415ad69d4cda8. Escopo somente do evento em lote;
sem alteração de schema, API Python de runtime, flags, auth, migração ou produção.

Repro vermelho: os dois testes com 20 IDs observaram **20 lookups, em vez de 1**
(exit 1, duas falhas). O caminho anterior consultava o recibo dentro de Promise.all
para cada mensagem, pressionando o pool limitado a quatro conexões.

Agora `cleanupDeletes` aguarda os resultados já em trânsito e chama `getMany` uma
vez por lote de até 100 IDs. Core continua recebendo apenas hashes e usando seu
`ANY(%s)` parametrizado existente. SQLite usa um SELECT IN com placeholders.
Lotes maiores são processados em partes sequenciais, concorrência de lookup = 1.
Nenhuma invalidação começa antes de todos os resultados terem sido validados.
Resposta incompleta, estado inválido ou erro de qualquer parte bloqueiam o evento
inteiro, inclusive IDs que pareciam ausentes em partes anteriores. Não há retry.
Recibos armed/accepted/uncertain continuam protegidos; só ausência confirmada ou
rejeição definitiva já confirmada da chamada em trânsito permite a invalidação.
As invalidações permitidas também são enviadas em sequência, sem uma segunda
rajada de chamadas ao Core. Sem mudança de autorização ou semântica dos recibos.

Verificações adicionais: 20 mensagens/mistura dos quatro estados, outage sem
retry, resposta parcial, evento de 220 mensagens com erro tardio e concorrência
máxima 1, pending em trânsito, duplicata Gateway e um SELECT SQLite para 20 IDs.
O teste integrado Node → HTTP → Core completo → PG18/TLS comprova uma chamada
lookup, uma conexão de recibos e um SELECT de dados parametrizado para 20 IDs,
17 fontes comuns invalidadas e três recibos protegidos. Falha real injetada na
consulta do store produz 503 e zero novas fontes invalidadas num segundo evento
de 20 IDs. As verificações preexistentes de metadados do schema continuam; não
se afirma que toda a transação tenha somente um statement SQL.

Comandos: mesmos conjuntos Node/Python acima, no container descartável
`amora-delete-bulk-synthetic`, network none, banco locale C, TLS sintético e
checkouts readonly. Node também foi executado localmente com `umask 022`:

```sh
node --test tests/discord_cleanup.test.mjs tests/discord_cleanup_receipts.test.mjs tests/discord_cleanup_core_receipts.test.mjs tests/messaging_workers.test.mjs tests/messaging_privacy_scope_contract.test.mjs
```

Resultado: **59 Node aprovados**, zero falhas/skips; **52 Python aprovados**,
quatro avisos existentes, zero skips; diff --check verde. Limites globais do Core
não foram removidos: o harness usa o relógio sintético existente para separar
janelas de requisições. Isso não é certificação de throughput de uma rajada real
nem alteração da política de Retry-After. Nenhum Discord/Aiven real foi acessado.
Commit separado, somente local; patch de entrega corresponde ao format-patch desse
commit, sem ZIP, push ou deploy.

## 2026-12-13 — invalidação em lote na mesma janela HTTP (sobre 83d831e7)

Pai: `83d831e75bec6cfccb241f1983e16a67b156ff20`; mesma branch local
`handoff/amora-delete-receipts-pg-local`. O checkpoint anterior resolveu o lookup,
mas ainda enviava uma invalidação HTTP por mensagem: a sequência excedia o limite
20/60s e descartava 429. A evidência anterior com relógio avançado não cobria essa
rajada. Esta seção acrescenta o teste dessa lacuna, preservando o registro anterior.

Novo POST `/v1/messaging/worker/invalidate-batch`, com a autenticação de messaging
já existente, mesmo escopo externo de plataforma/conta/conversa e 1..100 itens
únicos. Cada item conserva ID nativo e revisão; escopo por item, campos extras,
revisão inválida, lote vazio, repetido ou maior que 100 são rejeitados. O endpoint
reutiliza a invalidação canônica: fences persistidos, reflexão, memória derivada,
outbound, floor, geração e previews. Não há schema, autorização, limite HTTP,
credencial, dependência ou gate de persistência novo/relaxado.

O worker primeiro confirma todos os recibos pelo lookup existente, retira bots e
recibos protegidos e envia partes sequenciais de até 100 itens comuns. Não captura
silenciosamente erro HTTP, não faz retry automático e não avança após falha. A
camada Gateway existente registra o erro sanitizado. Reentrega refaz a conferência
de recibos e reaplica as operações idempotentes do Core; dedupe transitório do
Gateway não substitui ACK. Não se promete que Discord sempre reentregue eventos:
recuperação automática durável de um evento perdido continua fora deste patch.

### Ensaio integrado e contrato

`test_gateway_bulk_100_one_real_rate_window_and_idempotent_memory_invalidation`:
Node/worker real → HTTP loopback → API/Core completos → PostgreSQL **18.7** com
TLS verify-full e pin sintéticos. Container `amora-delete-batch-synthetic`,
`--network none`, sem porta publicada, hostname fictício resolvido em loopback,
checkouts/dependências readonly, locale C e bancos descartáveis. Discord e as
entradas cognitivas são sintéticos; não há gateway, LLM remoto, Aiven ou produção.

- Um evento com 100 IDs: **um lookup/SELECT de recibos parametrizado e um POST de
  invalidação**, 97 fences/memórias comuns invalidados/arquivados e três protegidos
  (armed/accepted/uncertain) sem fence nem arquivamento.
- Reentrega por outro worker: datas de arquivamento de todos os 100 permanecem
  idênticas. Os estados dos recibos também permanecem iguais.
- Consulta PG com falha injetada: 503, zero POST de invalidação e zero novo fence;
  erro não vira ausência de recibo.
- Segundo evento sintético de 100 IDs: falha HTTP 500 injetada depois de sete
  operações já persistidas; reentrega pelo mesmo worker converge para 97/97,
  conserva datas das sete primeiras e preserva as três memórias protegidas.
- Auth errada e credencial exclusiva de recibos não autorizam o endpoint. Teste
  separado também rejeita browser/web, campos de escopo por item e lote >100.
- O relógio é **SystemClock**, sem avanço por request. Evento, reentrega, outage,
  falha parcial/reentrega e controle de saturação terminaram em **3,703 s reais**
  no ensaio focado. Controle recebeu **429, Retry-After: 60**, provando que o
  limitador continua ativo na mesma janela. Não é latência Discord nem benchmark
  de produção. Testes históricos que avançam relógio continuam identificados como
  tais; não são usados como prova desta janela.
- Contrato SQLite também cobre revisões distintas, isolamento de conta/conversa,
  exclusão final, repetição sem novos cancelamentos e perda de ACK após operação.
- Node cobre 429 propagado sem retry oculto, reentrega e eventos >100 em partes
  sequenciais [100,100,20], além dos controles de consulta parcial/indisponível.

### Comandos e resultados

No container descartável já preparado com as dependências existentes, sem rede:

```sh
docker exec -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/workspace/amora-delete-pg-production/core -e AMORA_DELETE_PG_SYNTHETIC=1 -w /workspace/amora-delete-pg-production amora-delete-batch-synthetic /tmp/amora-pgv-venv/bin/python -m pytest tests/test_messaging_batch_invalidation.py tests/test_delete_receipts_pg.py -p no:cacheprovider -s -x
```

**21 passaram**, quatro avisos existentes, zero falhas/skips, 17,82 s. O 500
injetado é esperado e conferido pelo teste. Na montagem inicial do teste, uma
consulta ad hoc de `archived_at` foi recusada com `PG_RUNTIME_SQL_NOT_REVIEWED`;
a asserção passou a usar `core.memory.get`, sem alterar a allowlist ou o produto.

Regressão por impacto (recibos/cleanup, auth, memória derivada, geração/floor,
filas/reflexão, adaptadores PG/SQLite e TLS):

```sh
docker exec -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/workspace/amora-delete-pg-production/core -e AMORA_DELETE_PG_SYNTHETIC=1 -e AMORA_PG_SYNTHETIC_LAB=1 -w /workspace/amora-delete-pg-production amora-delete-batch-synthetic /tmp/amora-pgv-venv/bin/python -m pytest tests/test_delete_receipts_pg.py tests/test_messaging_batch_invalidation.py tests/test_aiven_production_core_selector.py tests/test_aiven_staging_core_selector.py tests/test_postgres_runtime_connection.py tests/test_postgres_runtime_domain_contract.py tests/test_postgres_run2_core_bootstrap.py tests/test_postgres_run2_discord_core.py tests/test_postgres_domain_parity.py tests/test_postgres_privacy_parity.py tests/test_postgres_run2_messaging_queue.py tests/test_postgres_run2_reflection_queue.py tests/test_messaging_direct_reply_lease.py tests/test_messaging_shared_conversation_floor_step3.py tests/test_memory_reflection_queue.py tests/test_security_predeploy.py tests/test_platform_messaging_step2.py tests/test_platform_messaging_remote.py tests/test_messaging_cognition_budget.py -p no:cacheprovider -ra
umask 022
node --test tests/discord_cleanup.test.mjs tests/discord_cleanup_receipts.test.mjs tests/discord_cleanup_core_receipts.test.mjs tests/messaging_workers.test.mjs tests/messaging_privacy_scope_contract.test.mjs tests/discord_realtime_delivery.test.mjs
git diff --check
```

**154 Python passaram** em 36,73 s (quatro avisos existentes); **71 Node passaram**
em 3,56 s. Zero falhas, zero skips, todos os comandos com saída 0; diff limpo.
Não é CI integral nem certificação Aiven/Discord. Voz, RPG, providers e deploy não
foram alterados; a seleção inclui os consumidores compartilhados de messaging.
Defaults de PG/recibos continuam OFF. Rollback do patch: reverter somente o commit
filho desta seção, com Core e worker compatíveis; nenhum schema/dado exige retorno.
Não há push, merge, deploy, serviços reais, dados reais ou custo novo. O patch
privado é `git format-patch -1` do commit local, sem ZIP.
