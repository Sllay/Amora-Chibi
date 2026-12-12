# Validação isolada de persistência RPG e recibos

Base exata: `77816771fbc41312135ca70c2e3dbe0f3983f098`.
Este checkpoint não é C2, não migra uma instância e não habilita produção.
Checkout independente: `/workspace/amora-pg-validation`. O C1 foi preservado.

## Fronteiras e contratos

- `continuity/routes.py` mantém o gate local/loopback/admin existente. O gateway
  `pilot_gateway.py` mantém credencial de dono, corpo limitado e allowlist exata.
  Só acrescenta a operação explícita e delimitada de revisão de turno interrompido.
- O diário usa as migrations reais 1–6 de `continuity/postgres.py`; esse adaptador
  não foi relaxado. Endpoint literal de loopback, PostgreSQL major 18, usuário,
  banco e marcador sintéticos continuam obrigatórios. Nenhum DSN externo é aceito.
- `amora_continuity` guarda o diário; `amora_rpg_table_v1` guarda o estado privado
  da mesa, revisão e fingerprints de importação; `amora_cleanup_v1` guarda apenas
  namespace, hash de escopo e estado. Cada domínio novo tem tabela de versão.
  Não se lê nem se migra nenhuma tabela de memória pessoal.
- O Core é o escritor dos três domínios PostgreSQL. Discord recebe uma credencial
  de serviço distinta e limitada a `/v1/internal/cleanup/<namespace>/reserve`,
  `settle` e `lookup`. Credenciais de admin, messaging, Web e operador não se
  substituem à credencial dos recibos. O papel cleanup não ganha memória, mesa,
  piloto, endpoints worker ou estado geral. Só hashes são enviados no corpo.
- Os hashes mantêm exatamente SHA-256 de JSON `[application,account,channel,id]`.
  Um namespace explícito vincula o arquivo antigo ao serviço autorizado; não se
  tenta deduzir conta/canal a partir dos hashes. Exportação privada conserva esse
  namespace e restore em namespace diferente é rejeitado.
- Uma reserva grava TODO o lote antes da primeira solicitação destrutiva. Lotes
  sobrepostos, duplicados, acima de 100 e capacidade acima de 100.000 não passam.
  Os estados `armed`, `accepted`, `uncertain` não são rearmados por retry.
  Liberação só ocorre em `armed` após rejeição definitiva. Perda de resposta de
  reserva não é repetida automaticamente. Indisponibilidade não permite novos
  deletes e lookup indisponível continua suspendendo invalidação de memória.
  Retry-After da API é exposto, não dispara loop. A lista confirmada e o controle
  de Retry-After do Discord continuam no fluxo cleanup existente, coberto em Node.

## Mesa durável e concorrência

Todas as flags novas estão desligadas por padrão. A mesa antiga em RAM permanece
quando nenhuma flag é escolhida. A opção PostgreSQL falha fechada, sem SQLite
silencioso. `AMORA_RPG_TABLE_SQLITE_RETURN_V1` é uma escolha explícita de retorno,
mutuamente exclusiva, que exige arquivo regular privado previamente restaurado.

Campanha, elenco completo (inclusive referência privada), mundo, cenas, testemunhas,
mapa, cursor, crônica, cache recente e recibos de turno são serializados pelo Core.
O JSON público de `table_export.py` é **crônica**, não backup/restauração completa.
Ele continua omitindo referência privada, conhecimento interno e recibos.

O estado privado usa revisão CAS e limite de 16 MiB. Campanhas duráveis não são
apagadas pelo TTL em RAM. Operações carregam a revisão corrente. Um turno exige
UUID de requisição, gerado também pela Web. Validação de entrada precede a reserva.
O pedido fica pending durável antes da geração; cada entrada aceita da crônica
é checkpointada. Nenhuma transação fica aberta durante geração do modelo. Outro
Core não inicia segundo turno da campanha pending; alteração concorrente do mundo
faz a geração antiga falhar por revisão antes de entregar sua saída.

Replay devolve os mesmos efeitos/IDs e resultado operacional com a visão atual da
campanha; não reapresenta uma fotografia antiga como estado vigente. Não armazena
uma cópia inteira da campanha por recibo de turno. Após queda ambígua, o Core não
repete geração. O dono pode consultar o que ficou salvo e chamar explicitamente
`POST /v1/table/campaigns/<campanha>/turns/<request_id>/abandon` através do gateway
owner-only. Isso marca a revisão humana do pedido interrompido, sem apagar registros
aceitos nem executar o modelo. Só depois outro request ID pode avançar.

## Transferência e retorno em laboratório

Sempre congelar os escritores e copiar os dois SQLite sintéticos antes de importar.
As leituras readonly de cada arquivo não provam um instante global consistente entre
arquivos que continuam recebendo escritas. Nunca apontar estes comandos para dados
reais. Arquivos originais não são modificados. A versão aceita de entrada é 6;
formatos anteriores precisam ser migrados numa cópia descartável pelas migrations
existentes antes da conferência, não pelo importador readonly.

Exemplo com nomes e endpoint exclusivamente sintéticos:

```sh
python tools/ops/amora_rpg_persistence_lab.py initialize --endpoint postgresql://127.0.0.1:55446/amora_pg_synthetic --namespace <hash-sintetico>
python tools/ops/amora_rpg_persistence_lab.py check --endpoint postgresql://127.0.0.1:55446/amora_pg_synthetic --namespace <hash-sintetico> --journal <copia-diario.sqlite> --receipts <copia-recibos.sqlite>
python tools/ops/amora_rpg_persistence_lab.py import --endpoint postgresql://127.0.0.1:55446/amora_pg_synthetic --namespace <hash-sintetico> --journal <copia-diario.sqlite> --receipts <copia-recibos.sqlite>
# Repetir import é idempotente e não sobrescreve escritas posteriores.
python tools/ops/amora_rpg_persistence_lab.py export --endpoint postgresql://127.0.0.1:55446/amora_pg_synthetic --namespace <hash-sintetico> --file <estado-privado-novo.json>
python tools/ops/amora_rpg_persistence_lab.py restore-check --endpoint postgresql://127.0.0.1:55446/amora_pg_synthetic --namespace <hash-sintetico> --file <estado-privado.json>
python tools/ops/amora_rpg_persistence_lab.py restore --endpoint postgresql://127.0.0.1:55446/amora_pg_synthetic --namespace <hash-sintetico> --file <estado-privado.json>
python tools/ops/amora_rpg_persistence_lab.py return-sqlite --namespace <hash-sintetico> --file <estado-privado.json> --journal <novo-diario.sqlite> --receipts <novos-recibos.sqlite> --table <nova-mesa.sqlite>
```

`check` não migra nem escreve no destino. Importação e restore PostgreSQL são uma
transação abrangendo os domínios. Divergência de colunas, estado, ACL ou conflito
não substitui dados. Retorno SQLite exige arquivos novos, exclusivos, modo 0600;
publicar só o código, jamais esses arquivos. O rollback de configuração não deve
reativar um banco antigo: congelar, exportar o estado mais recente e restaurar em
novos arquivos. Configurar explicitamente o retorno da mesa e os dois caminhos
SQLite originais do diário e dos recibos. Recibos accepted/uncertain/armed devem
ser preservados mesmo se o processo já não lembrar a confirmação no Discord.

## Evidência reproduzível

PostgreSQL real: 18.7 (Debian 18.7-1.pgdg13+5), imagem local `postgres:18`, banco
`amora_pg_synthetic`, usuário/senha sintéticos, marcador `journal-v1`. Container
`amora-pg-validation-synthetic`: loopback 55446, CPU 1, RAM 384 MiB, armazenamento
tmpfs 256 MiB. Nenhuma imagem foi baixada/publicada por este checkpoint.
Dependências normais do repo foram instaladas somente no venv descartável
`/tmp/amora-pgv-venv`. Não houve uso de Aiven, Discord ou provider real.

```sh
AMORA_CONTINUITY_PG_TEST_ENDPOINT=postgresql://127.0.0.1:55446/amora_pg_synthetic /tmp/amora-pgv-venv/bin/python -m pytest tests/test_continuity*.py tests/test_rpg*.py tests/test_security_predeploy.py -ra
umask 022
node --test tests/discord_cleanup.test.mjs tests/discord_cleanup_receipts.test.mjs tests/discord_cleanup_core_receipts.test.mjs tests/messaging_workers.test.mjs tests/messaging_privacy_scope_contract.test.mjs
PYTHONPATH=core AMORA_RPG_TEST_CHROMIUM=/usr/bin/chromium AMORA_RPG_TEST_PG_ENDPOINT=postgresql://127.0.0.1:55446/amora_pg_synthetic /tmp/amora-pgv-venv/bin/python tests/eval_rpg_browser_gateway.py
git diff --check
```

A suíte nova inclui Node real → HTTP local → FastAPI → PostgreSQL; só a chamada
destrutiva Discord é callback simulado. Inclui erro antes do pedido, timeout do
pedido, perda antes e depois do commit de confirmação e disputa de lote. O ensaio
da mesa inicia, encerra e reinicia um processo de serviço independente, sem
supervisor Altare, com allowlist explícita de ambiente e sem credenciais herdadas.
O provider dos testes de narrativa é simulado; nenhuma qualidade de modelo real
é alegada. O teste de Core completo verifica o papel cleanup e proíbe acesso aos
outros domínios. Os testes nativos existentes exercitam também Core PostgreSQL +
diário PostgreSQL, upgrades 4/5→6, rollback, Web, retcon e flags OFF.

Resultados finais, crescimento e decisão de publicação estão no fechamento abaixo.
Erros de preparação preservados: uma primeira invocação nomeou um arquivo de teste
inexistente (`tests/test_operator_auth.py`, exit 4), corrigida sem pular cobertura.
O primeiro Node herdou umask 077 e a fixture que exige arquivo público ficou modo
0600; o teste de arquivo inseguro falhou. Reexecutado com umask 022, sem mudar o
produto nem o teste, passou. Não se tratou a falha inicial como aceite.

## Gates que este laboratório não fecha

1. Não há prova de captura fiel das sessões antigas do piloto que só existem na
   RAM do processo já em execução. A crônica pública não contém fichas, testemunhas,
   cursor nem pendências. Sem um procedimento autorizado de captura completa e
   conferência dessa mesa viva, a virada deve parar. Não ler produção para preencher
   esse buraco e não reconstruir fichas/inferências por adivinhação.
2. Não certifica DSN externo, TLS, privilégios, espaço/plano/uso Aiven, backup ou
   restore da instância real. O adaptador permanece restrito ao laboratório.
3. Não certifica um serviço hospedado Northflank. Prova o caminho de processos
   Core/gateway independentes e persistência local real, sem supervisor Altare.
4. Cutover real exige parar aceitação de turnos/deletes, drenar/registrar in-flight,
   capturar ambos SQLite e mesa viva consistentemente, conferir paridade, manter
   um único escritor e um único bot e só então trocar rotas. Incerteza em recibo
   nunca autoriza reenviar delete. Retorno inclui as escritas novas, não banco velho.
5. Evidência anterior de painéis dizia Altare em digest fixo e Northflank main com
   CI/CD desligados e sem previews. Não houve conferência atual das integrações
   externas para esta branch. Workflows locais não provam ausência de novos
   gatilhos externos. Sem essa confirmação, não fazer push para descobrir.

## Fechamento local

- Matriz Python: **298 passed, 4 warnings, 0 skipped**, exit 0 (51,19 s).
  Inclui **18 casos novos** de persistência/transferência/recibos. As quatro classes
  de aviso são de dependências e campos `register` existentes; há também aviso
  inicial de configuração de loop do pytest-asyncio. Nenhum skip virou verde.
- Node: **53 passed, 0 failed, 0 skipped**, exit 0. Desses, cinco casos novos do
  adaptador de recibos Core. O percurso Node→HTTP→Core→PG é adicional na matriz Python.
- Chromium com diário/mesa PostgreSQL e dois processos Core reais: exit 0,
  `RPG_BROWSER_GATEWAY_OK`; campanha, elenco, duas cenas, crônica cronológica,
  asset local e viewport móvel. Provedor simulado. Não é Discord ou host real.
- Compilação Python em memória e `git diff --check`: exit 0.
- Crescimento medido (não extrapolar como previsão de produção): mesa após primeiro
  turno 81.920 bytes de relação, após 21 turnos 458.752 bytes; payload privado final
  25.879 bytes. Antes de remover cópias da visão inteira em recibos, o mesmo ensaio
  ocupava 2.179.072 bytes e payload 197.336. PostgreSQL inclui versões mortas/TOAST e
  índices nesses números; não se mediu regime estável após vacuum.
- Recibos: 1.000 linhas, relação passou de 16.384 para 393.216 bytes. Capacidade de
  100.000 foi exercitada; reserva adicional foi rejeitada sem gravação parcial.
- 43 cabeçalhos de eventos de workflows foram revistos localmente. Push desta
  branch pode acionar CI de workers/avatar; workflows de publicação/deploy Altare
  exigem despacho manual e main, que não foram acionados. A leitura YAML integral
  encontrou sintaxe de shell ambígua num workflow preexistente; a conferência dos
  43 blocos de eventos foi feita separadamente, sem editar esse workflow.
- **Sem push:** não se comprovou nesta rodada a configuração vigente de gatilhos
  externos para `handoff/amora-pg-persistence-validation`. A evidência antiga de
  outra branch não foi promovida a conferência atual do painel. Falta confirmar
  filtros branch/PR/wildcard e previews nas integrações Altare/Northflank antes de
  publicar. Nenhuma chamada aos painéis, nenhum deploy, imagem, PR ou merge.

Comando usado para o banco descartável (a imagem já existia localmente):

```sh
docker run -d --name amora-pg-validation-synthetic --pull=never --memory=384m --cpus=1 --pids-limit=128 --tmpfs /var/lib/postgresql:rw,size=256m -p 127.0.0.1:55446:5432 -e POSTGRES_USER=amora_ci -e POSTGRES_PASSWORD=synthetic_only -e POSTGRES_DB=amora_pg_synthetic postgres:18 -c amora.continuity_lab=journal-v1
```

Após qualquer mudança final, executar os testes do componente afetado novamente.
O commit local reúne código, suites e este roteiro, sem bancos, dumps ou logs.
