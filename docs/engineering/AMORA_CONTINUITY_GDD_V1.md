# Continuidade da Amora · GDD e plano de validação v1

Base de comparação `8252259f5267e81b572a56fa8dd72118ed62c6d8`. A identidade, as políticas de audiência e o histórico pessoal permanecem sob autoridade do Core. Cada checkpoint tem seu próprio gate.

## Experiência

O mundo conserva o que aconteceu. A personagem só pode reagir ao que soube, com autoria e cadeia de acesso verificáveis. Amora pode narrar, participar ou observar. King pode dirigir a cena ou assumir e soltar uma personagem sem que o sistema decida ações dela enquanto estiver sob controle humano. O avanço automático é solicitado, limitado, pausável e retomável. Emoção momentânea pode motivar uma reação. Uma atitude, promessa, consequência ou vínculo durável depende de eventos atribuíveis que podem ser corrigidos.

A prova principal usa duas pistas antigas sobre pessoas específicas. Depois de uma transição e reinício, a personagem autorizada precisa encontrar ambas, declarar a conclusão como inferência, tomar uma decisão e revisar a decisão quando a prova mudar. Quem recebeu só uma pista não pode fazer a mesma afirmação. O narrador e outros mundos têm escopos separados; ficção não alimenta memória pessoal. Nomes iguais nunca são chave de identidade.

As marcas do [VOD](https://www.youtube.com/watch?v=IkCGT3JybVo) são referências de experiência fornecidas no briefing. A cena da filha envolve instrução prévia e a linhagem não demonstra duas recuperações independentes. A implementação interna do VOD não foi verificada. Do [AIRI v0.16.0](https://github.com/moeru-ai/airi/releases/tag/v0.16.0), usar catálogo curto e abertura em lote por ID como ideias de interação. A [store](https://github.com/moeru-ai/airi/blob/v0.16.0/packages/stage-ui/src/stores/memory.ts) e as [tools](https://github.com/moeru-ai/airi/blob/v0.16.0/packages/stage-ui/src/tools/memory.ts) servem para comparação de fronteiras. Amora controla seleção, autorização, compactação e validade. Temporalidade e proveniência inspiradas pelo problema tratado por Graphiti não requerem importar a dependência.

## Gates

1. Ingestão local com IDs estáveis, três datas distintas, proveniência explícita, correções versionadas, perguntas fora da base factual e escopo de campanha. Backfill não copia conteúdo pessoal, pode ser retomado e consulta o original mesmo quando o índice falta. Sem fonte, mantenha o caminho legado e o atributo desconhecido.
2. Seleção limitada por personagem e momento, com IDs do Core, expansão autorizada de pais e contexto curto. No wire, system contém regras e evidências rotuladas, a mensagem atual contém apenas a fala do turno e o histórico mantém os papéis. Compare adaptadores, registre orçamento, avalie ambiguidade e nunca execute ferramenta em loop.
3. Campanha e elenco retomáveis com ações aceitas apenas pelo Core, conhecimento privado por personagem e consequências versionadas. Valide controle humano, limites de passo e a prova causal de duas pistas.
4. Inspeção autenticada por campanha/personagem, correção com invalidação, snapshots descartáveis referenciando originais e entrega com matriz de regressão. A comparação em sombra transmite apenas métricas autorizadas.

## Checkpoint 1 · superfície local

`AMORA_CONTINUITY_LOCAL_V1=1` habilita o journal com armazenamento SQLite e modo local. As rotas `/v1/continuity` exigem credencial admin e acesso loopback. O journal fica no diretório de dados da instância. Ele grava comandos explícitos do operador. Dúvidas e hipóteses têm categoria própria, e efeitos derivados de hipótese não se tornam fatos por classificação implícita. Sem fonte histórica, `happened_at` é nulo. `learned_at` é a data de aquisição declarada ou, para uma revelação feita pelo comando atual, a hora do Core. `stored_at` vem do relógio do Core. Cada campanha e personagem usa UUID. Uma revisão tem origem e não pode ampliar a audiência. O índice legado guarda só o identificador canônico e um checksum. O histórico e suas permissões continuam nas tabelas legadas. A flag desligada preserva dados e desregistra a superfície de experimento.

PostgreSQL e promoção ficam fora do gate SQLite. Controle de NPCs, chamada ao provedor e compactação não são efeitos dessas rotas de ingestão.

## Checkpoint 2 · recall e transporte

Use `POST /v1/continuity/campaigns/{campanha}/characters/{personagem}/recall` com `query` em linguagem natural. O catálogo local retorna IDs, cena, datas e fontes. Use `/open` na mesma perspectiva para abrir até oito IDs de uma vez. Um ID ausente, corrigido ou sem autorização recusa o lote. Dois personagens homônimos exigem desambiguação explícita. A seleção corta em 256 eventos recentes, oito resultados e 3.600 caracteres brutos de evidência, prioriza cenas distintas e expande até dois saltos de pais autorizados. Esses limites são do primeiro recorte SQLite e são auditáveis.

Opcionalmente, em laboratório, `AMORA_CONTINUITY_PROVIDER_V1=1`, `allow_processing=true` e `provider` explícito habilitam uma única realização com até 12 segundos. O evento e todos os seus pais precisam estar autorizados para aquele personagem e para processamento. Sem evidência ou com ambiguidade o Core retorna estado e não chama provedor. O system carrega a evidência rotulada, separado da fala nova. A resposta precisa usar referências permitidas, passa pelas regras de divulgação e é descartada se a seleção mudar durante a geração. Nenhuma saída do provedor é gravada como ação ou memória.

O caminho legado de memória pessoal e os transportes restritos permanecem separados. Neste recorte, a seleção v2 consulta o journal de ficção. Ela não promove notas pessoais locais ao prompt e não implementa recall natural unificado para todos os modos Web. Os testes usam adapters reais e HTTP simulado. O estimador conta aproximadamente um token a cada quatro caracteres de JSON; a porta informa a estimativa, e os adapters continuam aplicando seus próprios limites.

## Checkpoint 3 · direção e consequências

A superfície autenticada de campanha disponibiliza `/state`, `/control`, `/act`, `/world`, `/rules` e `/advance`. O operador usa a revisão corrente de `/state` para mudar cena, papel e controle. O avanço nasce pausado; `paused=false` permite um pedido explícito de até três decisões. A revisão impede que uma chamada atrasada atravesse pausa/mudança de cena. O UUID de um passo torna o retry idempotente. Uma personagem sob controle humano ou com `human_only=true` nunca recebe decisão automática. `/world` requer papel narrador; recall continua na perspectiva de uma única personagem.

As regras são configuradas pelo diretor com pelo menos duas pistas e um alvo. A decisão procura cenas distintas entre as evidências autorizadas daquela personagem e persiste o resultado como inferência com IDs. Emoção da reação e vínculo durável são campos diferentes. A leitura atual de vínculo revalida as fontes e mantém a última decisão válida para aquele par enquanto as provas sustentam o resultado. O cancelamento por retcon não reescreve decisões anteriores. O próximo passo pode produzir outra atitude com as novas fontes. Não há agendamento, modelo obrigatório ou loop autônomo.

O ensaio ASGI usa duas campanhas, homônimos, cenas em momentos distintos, pausa, retomada, ação humana, pergunta sem repetir a pista, reinício do Core e correção. É um RPG dirigido por regras declaradas e ações aceitas. Não é ainda uma simulação aberta que extrai objetivos e causalidade gerais de narração do modelo.

## Checkpoint 4 · operação do laboratório

Abra `/web/continuity.html` no mesmo endereço loopback do Core, habilitado com `AMORA_CONTINUITY_LOCAL_V1=1` e SQLite. Informe o token admin local, IDs de campanha/personagem e a pergunta. O token permanece no formulário em memória. O catálogo mostra o motivo de seleção; abra os itens em lote, consulte decisões vigentes ou registre correção/retirada sobre uma origem aberta. O painel usa o mesmo contrato autenticado do replay. Não aparece no fluxo Web normal.

`PUT /v1/continuity/campaigns/{campanha}/characters/{personagem}/compact/{id}` materializa um resumo estrutural versionado a partir da consulta. Ele contém contagem, cenas e referências verificáveis, sem texto bruto nem chamada a modelo. O original precisa continuar autorizado e coincidir com o checksum em cada leitura. Uma revisão pode tornar o resumo indisponível. Descartar a compactação ou desligar a flag preserva originais, IDs e relações. A comparação em laboratório publica somente contagens, durações e medidas de contexto quando o dado não é sintético.

Para ativar, use apenas uma instância loopback de laboratório e copie os bancos de origem e journal enquanto o processo estiver parado ou com o mecanismo de backup SQLite. Preserve ambos para reabertura fiel. Para desativar, ajuste `AMORA_CONTINUITY_PROVIDER_V1=0` e `AMORA_CONTINUITY_LOCAL_V1=0` e reinicie. As rotas de continuidade desaparecem. As tabelas canônicas e o journal permanecem disponíveis para a versão compatível. Não aponte a flag para Postgres/libSQL ou para uma base real nessa fase.

### Reproduzir

Da raiz do checkout, com dependências Python de desenvolvimento e Node/FFmpeg instalados:

```sh
PYTHONPATH=core:. python -m pytest tests/test_continuity_local.py tests/test_provider_prompt_contract.py
PYTHONPATH=core python tests/eval_memory_scenes.py --report /tmp/amora-baseline.json
PYTHONPATH=core python tests/eval_memory_scenes.py --model-pair --strict --report /tmp/amora-pair.json
PYTHONPATH=core python tests/eval_continuity_browser.py
AMORA_DAVE_NATIVE_SMOKE=1 node --test tests/discord_voice_pilot.test.mjs tests/discord_quoted_sticker.test.mjs tests/discord_temporal_sticker_storyboard.test.mjs tests/discord_sticker_media.test.mjs
```

Execute os replays em ambiente limpo. O ensaio Chromium usa Playwright instalado e Chromium em `/usr/bin/chromium` ou em `AMORA_EVAL_CHROMIUM`. A linha de base conta falhas comportamentais sem convertê-las em falha de execução, salvo com `--strict`. A chave de avaliação do par fica separada em `scoring_key`; o avaliador deve receber somente os dois arrays `messages` antes de registrar suas notas. O modelo local de Ciel, quando disponível, pode avaliar qualidade do texto fora deste Core. Essa avaliação não representa o provedor de produção.

## Revisão dos mesmos quatro checkpoints

### 1. Projeção e compatibilidade

A revisão do journal migra a versão 4 para a 5 e reproduz a audiência legada no índice por personagem. Os eventos preservam IDs e datas desconhecidas. Um registro antigo que não optou por divulgação ao mundo continua privado no seu escopo. A janela de busca consulta até 512 eventos da própria audiência, separa uma reserva histórica e aceita uma data de corte. A janela não é busca ilimitada do acervo. Outras personagens não consomem o orçamento de consulta do POV atual.

A porta local continua restrita a SQLite. Os testes existentes de memória, paridade de domínio e privacidade também rodaram numa instância PostgreSQL 18.7 descartável em loopback. Com a collation padrão `en_US.utf8`, a ordenação de aliases diferiu do SQLite em um teste. O mesmo recorte passou com `--locale=C --encoding=UTF8`. Isso confirma a paridade testada das tabelas existentes. O journal de continuidade ainda não usa PostgreSQL.

### 2. Recall local e realização curta

Com `AMORA_CONTINUITY_LOCAL_V1=1` e `AMORA_CONTINUITY_WEB_V1=1`, o admin em loopback pode pedir uma lembrança pessoal nas rotas Web síncrona e SSE. A busca passa pela memória e pelo histórico canônicos do proprietário. Escopo, validade, esquecimento e ancestrais são checados. Um nome que corresponde a mais de uma entrada pede desambiguação. Uma solicitação vaga com uma candidata segura pode responder com ela. As lembranças retornam apenas no corpo da requisição autenticada, sem provedor, fila compartilhada do Safari ou memória nova.

O recall remoto de campanha ainda exige escolha explícita de provedor, permissão por turno e consentimento de cada fonte. Ele usa um prompt compacto e só aceita, do modelo, um array de IDs dentro do catálogo. Prosa inventada ou IDs não autorizados resultam em abstenção. O Core renderiza os trechos e calcula a conclusão a partir de fontes atuais do mesmo alvo, em cenas distintas e com efeitos compatíveis. Uma pista ou efeitos conflitantes não sustentam conclusão.

### 3. Narração e consequência causal

No laboratório Web, `Crie uma cena…` inicia uma campanha por sessão e `Continua.` só prossegue se houver rascunho válido naquela perspectiva. Também é possível escolher campanha e personagem antes de uma fala livre. A narração usa um único provedor configurado em `AMORA_CONTINUITY_WEB_PROVIDER` e precisa de `AMORA_CONTINUITY_PROVIDER_V1=1` e consentimento naquele turno. O papel ativo e a audiência vêm do Core. O narrador recebe apenas os registros explicitamente visíveis ao mundo. O observador de um personagem humano não fala nem decide em nome dele.

O modelo devolve rascunhos de narração e pode sugerir IDs como base de uma inferência. Rascunhos usam envelopes de POV, controles de forma e regras de divulgação. O Core calcula a atitude e a decisão proposta a partir de evidências tipadas; o modelo não pode fabricar ação, editar a audiência ou gravar uma consequência. O operador pode aceitar o efeito com uma ação explícita. A atitude aceita entra no contexto posterior da personagem enquanto as fontes sustentarem a decisão. Uma correção invalida tanto o efeito quanto os rascunhos que dependem da prova antiga. A narração livre ainda não tem verificação semântica geral de autoria, POV ou veracidade frase por frase e permanece ficção identificada. O ensaio causal usa efeitos declarados em evidências, sem cadastrar regra fixa de diretor.

### 4. Operação e rollback

No painel `/web/continuity.html`, use **Cena ou lembrança** com o token admin local no formulário. A opção de campanha fixa a perspectiva. O campo de consentimento só autoriza o turno presente. O painel usa a rota Web real e pede modo exclusivamente de continuidade, sem fallback para conversa comum. Inspeção, abertura e compactação respeitam a perspectiva e revalidam divulgação após revogação. Um alias confidencial configurado depois da criação fica indisponível nas próximas leituras.

Para desativar, desligue `AMORA_CONTINUITY_WEB_V1`, `AMORA_CONTINUITY_PROVIDER_V1` e `AMORA_CONTINUITY_LOCAL_V1`, reinicie e preserve os dois arquivos SQLite. A revisão não altera flags de voz ou Discord.

### Validação desta revisão

```sh
PYTHONPATH=core:. python -m pytest tests/test_continuity_web_advanced.py tests/test_continuity_local.py tests/test_provider_prompt_contract.py
PYTHONPATH=core python tests/eval_memory_scenes.py --model-pair --strict --report /tmp/amora-compact-pair.json
PYTHONPATH=core python tests/eval_continuity_browser.py
AMORA_DAVE_NATIVE_SMOKE=1 node --test tests/discord_voice_pilot.test.mjs tests/discord_quoted_sticker.test.mjs tests/discord_temporal_sticker_storyboard.test.mjs tests/discord_sticker_media.test.mjs tests/web_turn_voice.test.mjs
AMORA_PG_SYNTHETIC_LAB=1 PYTHONPATH=core:. python -m pytest tests/test_postgres_memory_lab_integration.py tests/test_postgres_privacy_parity.py tests/test_postgres_domain_parity.py
```

O comando PostgreSQL pressupõe a convenção sintética local do repositório. Não use um DSN existente ou um servidor remoto. Para preparar o lab, o container PostgreSQL 18 recebeu banco `amora_pg_synthetic`, usuário `amora_ci`, senha sintética de teste e publicação somente em `127.0.0.1:5432`, além de `POSTGRES_INITDB_ARGS='--locale=C --encoding=UTF8'`.

A avaliação independente no pacote anterior com Qwen2.5-0.5B local e JSON genérico trouxe dois closings inválidos. A amostra de duas pistas inventou uma caixa de segurança. O replay desta revisão mede os payloads menores e prova no Core que um campo factual inventado é descartado. A qualidade da nova geração no Qwen é uma avaliação separada e não foi inferida dos mocks.

## Validação incremental do journal e da narração

### 1. Journal PostgreSQL no laboratório

O journal pode ser habilitado em PostgreSQL 18 com `AMORA_CONTINUITY_JOURNAL_POSTGRES_LAB=1` além de `AMORA_CONTINUITY_LOCAL_V1=1`. A URL exige o literal `postgresql://127.0.0.1:<porta>/amora_pg_synthetic`, o banco marcado com `amora.continuity_lab='journal-v1'` e o usuário sintético do laboratório. Nenhuma credencial ou DSN canônica é reaproveitada. O Core legado do ensaio continua SQLite. As duas flags ficam desligadas por padrão e o modo cloud continua recusado.

A versão 6 explicita a referência de supersessão e a ordem das decisões. PostgreSQL usa transações de leitura com snapshot e uma trava transacional exclusiva para migrações e gravações do journal. Não há trava durante geração. Os scripts fresh e upgrade têm a mesma fonte das migrações do backend e verificam identidade, marcador e versão de partida.

### 2. Seletor opcional

O catálogo e o conjunto autorizado permanecem no Core. O seletor pode devolver IDs, mas não decide quais fatos existiram nem pode escolher só um lado de uma contradição. Se o seletor falhar, uma conclusão inequívoca ainda pode ser apresentada pelo Core. Onde a prova é insuficiente ou ambígua, o texto pede mais contexto. IDs, texto bruto das linhas e o erro do provedor ficam fora da prosa da resposta.

### 3. Causalidade da prosa e atribuição

A prova de laboratório usa duas frases novas em português brasileiro. A personagem primeiro encontra um objeto e depois o restitui. A extração conservadora reconhece o sujeito conhecido e o mesmo objeto em duas cenas, leva em conta a ordem conhecida e distingue restituição de retenção ou destruição. O modelo da fixture escreve só a reação. O Core infere e o operador aceita antes de persistir a atitude. Uma pista, um relato indireto e uma afirmação contraditória não bastam. Uma revisão ou informação incompatível suspende a atitude e exige nova avaliação.

O rascunho livre separa ambientação e reação própria de fatos armazenados. A validação recusa fala atribuída a outra pessoa, conhecimento onisciente, localização material fora do canal de evidência e reaproveitamento de abertura antiga. Ela aceita prosa nova em primeira pessoa ou ambientação não agencial em terceira pessoa. O novo gate é intencionalmente conservador e limitado a construções em pt-BR; fora delas, abstém. Ele não certifica semântica arbitrária nem promove o rascunho ao histórico factual.

### 4. Operação e replay

```sh
PYTHONPATH=core python tests/eval_continuity_sql.py --out /tmp/postgres-fresh.sql
PYTHONPATH=core python tests/eval_continuity_sql.py --from-version 4 --out /tmp/postgres-v4.sql
PYTHONPATH=core python tests/eval_continuity_sql.py --from-version 5 --out /tmp/postgres-v5.sql
AMORA_CONTINUITY_PG_TEST_ENDPOINT=postgresql://127.0.0.1:<porta>/amora_pg_synthetic PYTHONPATH=core:. python -m pytest tests/test_continuity_postgres_lab.py
PYTHONPATH=core python tests/eval_memory_scenes.py --model-pair --strict --report /tmp/amora-native-model-pair.json
```

Para desmontar a instância de ensaio, remova somente o contêiner e o volume descartáveis daquele banco. Para desligar a integração, desligue a flag de journal PostgreSQL e a flag local. Preserve o journal anterior e os dados canônicos.

## Continuação do laboratório

1. Com as mesmas flags, um Core PostgreSQL injetado pode abrir o journal somente
   no mesmo alvo sintético em loopback. A porta do journal ainda verifica a
   versão, a conta sintética e o marcador. O backfill busca IDs no armazenamento
   canônico, conserva escopos e mantém datas ausentes como desconhecidas.
2. O Core resolve prova suficiente, contradição ou ambiguidade antes de chamar
   o seletor remoto. A exportação de um segundo payload para avaliação de
   modelo é um ensaio separado. O limite de catálogo e o envelope de evidência
   continuam valendo.
3. Em pergunta vaga, a seleção reserva o par causal autorizado antes dos
   distratores recentes. O Core distingue a entrega à proprietária da entrega
   inespecífica e suspende a inferência quando o contexto introduz um motivo ou
   condição relevante. Relato não tipado entra como relato, sem virar ato visto.
   A leitura por personagem e a revalidação no aceite continuam obrigatórias.
   A análise de prosa cobre construções delimitadas em pt-BR. Casos sem prova
   suficiente permanecem abertos.
4. O replay do painel usa a mesma base SQLite sintética antes e depois de
   reiniciar o Core. Abre as fontes, aceita uma inferência, revisa a evidência
   pelo painel e verifica a invalidação. A fase final repete a consulta com as
   flags desligadas. A realização narrativa usa HTTP simulado.

## Correções do aceite sobre o repasse

- **Histórico e escopo.** A consulta de ação usa o mesmo filtro de personagem,
  campanha, data de corte, audiência, divulgação e vigência do catálogo. O
  ciclo de RPG pela API Web também roda com Core e journal PostgreSQL no
  mesmo ensaio descartável.
- **Seleção e contexto.** A consulta de ação por pessoa e cena cita a evidência
  direta mais forte e a mais recente quando há um único escopo plausível.
  Observação, correção e relato mantêm seus rótulos. Se houver duas pessoas ou
  cenas plausíveis, o Core pede apenas o dado que desambigua. O seletor remoto
  não é chamado pela rota de recall, pois seus IDs não contribuíam para a
  resposta. A exportação comparativa continua disponível no ensaio offline.
- **RPG e causalidade.** O classificador separa o ato dos adjuntos no início,
  no meio e no fim da frase. Cita o contexto declarado na fonte sem converter
  ordem, coação, proteção ou condição em atitude. A entrega livre à proprietária
  pode sustentar confiança cautelosa. Quando ambas as datas são conhecidas,
  a ordem das cenas se baseia na ocorrência. Caso contrário, vale a aquisição.
  A análise segue limitada às construções reconhecidas em português.
- **Inspeção e aceite.** Após reinício, o painel consulta a cena com fontes,
  pede esclarecimento quando a cena é ambígua e lê a correção vigente. O
  recall factual não gera rascunho nem altera o histórico. As flags continuam
  desligadas por padrão.

## Segunda rodada do aceite

Base local `3b2c139e8271a20f705dd2980ad9b0295a6b6ad5`, árvore
`b1ce647888dd5ac69ad467caa9c6484ee34516d1`. Os quatro checkpoints continuam
separados e o aceite independente permanece pendente.

1. **Histórico e escopo.** O seletor recebe apenas registros vigentes da
   campanha e do ponto de vista autorizado. Core e journal permaneceram no
   mesmo PostgreSQL 18.7 sintético durante os ensaios nativos. A autorização
   para processamento remoto continua distinta da leitura local.
2. **Seleção e contexto.** A pergunta de ação direta, a introdução “você
   lembra” e a cena antecipada reusam a seleção factual no Core e na Web.
   As três formas testadas devolvem a observação e o relato com os mesmos IDs.
   Homônimos e cenas plausíveis pedem esclarecimento específico. Uma cena
   inacessível recebe a mesma resposta de ausência no Core e na Web.
   Essas perguntas não chegam ao adapter. Narração e seu envelope de sistema,
   fala atual e histórico continuam separados.
3. **RPG e causalidade.** Uma ameaça condicional explícita em outro registro
   suspende a inferência quando personagem, objeto, campanha e cena coincidem.
   O Core cita a ação e a ameaça como observações distintas e deixa a leitura
   em aberto. Uma data conhecida posterior à ação exclui a ligação. Quando
   uma data falta, a aquisição posterior não basta para excluir a ligação e
   a ordem fica indeterminada. O Core revalida propostas e atitudes mesmo se
   os IDs da conclusão anterior continuam vigentes. Retirar ou corrigir a
   ameaça permite avaliar novamente as fontes restantes.
4. **Inspeção e reversão.** O navegador local inspecionou a inferência,
   reiniciou o Core e verificou a suspensão da atitude sem apagar a ação.
   O ciclo anterior de compactação, correção e desativação continua coberto.

A interpretação está limitada às formas de pergunta e de ameaça explícita
implementadas. Os testes não demonstram compreensão geral de paráfrases, ligação
causal irrestrita, qualidade de um modelo real ou comportamento em produção.
Gateway e provedores reais não participam. A narração usa HTTP simulado.

### Reproduzir a rodada local

Use Python 3.12 com dependências de desenvolvimento, `psycopg[binary]`,
Uvicorn, Node, Playwright e Chromium. Execute em um shell de laboratório sem
configuração de produção. Substitua os caminhos de Playwright/Chromium conforme
a máquina. O usuário e a senha abaixo são exclusivos do banco descartável.

```sh
docker run --rm -d --name amora-rpg-aceite2-pg \
  -e POSTGRES_DB=amora_pg_synthetic -e POSTGRES_USER=amora_ci \
  -e POSTGRES_PASSWORD=synthetic_only -e 'POSTGRES_INITDB_ARGS=--locale=C --encoding=UTF8' \
  -p 127.0.0.1:55439:5432 postgres:18
docker exec amora-rpg-aceite2-pg pg_isready -h 127.0.0.1 -U amora_ci -d amora_pg_synthetic
docker exec amora-rpg-aceite2-pg psql -U amora_ci -d amora_pg_synthetic -v ON_ERROR_STOP=1 \
  -c "ALTER DATABASE amora_pg_synthetic SET amora.continuity_lab = 'journal-v1'"

PYTHONPATH=core:. python -m pytest -p no:cacheprovider -o addopts= \
  -o asyncio_default_fixture_loop_scope=function -s -m continuity_acceptance \
  tests/test_continuity_acceptance.py

AMORA_CONTINUITY_PG_TEST_ENDPOINT=postgresql://127.0.0.1:55439/amora_pg_synthetic \
  PYTHONPATH=core:. python -m pytest -p no:cacheprovider -o addopts= \
  -o asyncio_default_fixture_loop_scope=function \
  tests/test_continuity_causal_qualification.py tests/test_continuity_web_advanced.py \
  tests/test_continuity_local.py tests/test_provider_prompt_contract.py \
  tests/test_continuity_postgres_lab.py tests/test_memory_v2_timeline_run1.py \
  tests/test_memory_v2_source_linked_run2.py tests/test_explicit_owner_memory.py \
  tests/test_persistent_owner_recall.py tests/test_owner_memory_disclosure.py \
  tests/test_continuity_acceptance.py

NODE_PATH=/caminho/para/node_modules AMORA_EVAL_CHROMIUM=/usr/bin/chromium \
  PYTHONPATH=core:. python tests/eval_continuity_browser.py
PYTHONPATH=core:. python tests/eval_memory_scenes.py --report /tmp/aceite2-legado.json
PYTHONPATH=core:. python tests/eval_memory_scenes.py --model-pair --strict \
  --report /tmp/aceite2-compacto.json
docker stop amora-rpg-aceite2-pg
```

Para repetir o vermelho no commit-base, mantenha os testes novos no checkout
do candidato e use o Core de outro checkout limpo em `3b2c139e`. As duas
variantes de frase e as duas parametrizações da ameaça falham no repasse desta
rodada. A frase direta já passa.

```sh
git worktree add --detach /tmp/amora-aceite2-base 3b2c139e8271a20f705dd2980ad9b0295a6b6ad5
PYTHONPATH=/tmp/amora-aceite2-base/core:. python -m pytest -p no:cacheprovider -o addopts= \
  -o asyncio_default_fixture_loop_scope=function -s -m continuity_acceptance \
  -k 'paraphrases_recall or later_learned_threat' tests/test_continuity_acceptance.py
```
