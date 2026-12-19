# Amora Discord Worker

Worker isolado que traduz Discord Gateway/REST para o contrato comum `PlatformMessagingContract` do Core.

## Estado

`TEXT SOCIAL RUNTIME IMPLEMENTED / REAL BOT STAGING PENDING`.

O runtime textual, contratos e testes automatizados estão implementados. **Ainda não alegamos conectividade real** até criar uma Discord Application/Bot, instalar em uma guild de teste, fornecer token real e executar a matriz física abaixo.

Discord Voice/Call é outro subsistema e não pertence a este worker textual.

## Arquitetura

```text
Discord Gateway / REST
        │
        ▼
DiscordWorker
├── Gateway session + heartbeat + Resume
├── bounded ChannelSession cache
├── MESSAGE_CREATE/UPDATE/DELETE/BULK_DELETE
├── reaction transport evidence
├── guild /amora staging fallback
├── DiscordRestClient / rate-limit controller
└── stale-reply validation
        │
        ▼
Messaging worker credential
        │
        ▼
Amora Core
├── PlatformIdentityBinding
├── SocialAttentionRouter
├── ConversationFloor
├── platform presence authority
├── Cognitive Core (quando necessário)
└── outbound queue
```

O worker é olhos/boca/transporte. Ele **não** decide pessoa canônica, memória, emoção, parentesco, autoridade nem se Amora deve tomar o turno.

## Variáveis

```text
AMORA_CORE_URL=https://core.example
AMORA_MESSAGING_SERVICE_TOKEN=<secret distinto do admin/operator>
AMORA_PLATFORM_ACCOUNT_SCOPE=primary
DISCORD_BOT_TOKEN=<bot token privado>
DISCORD_APPLICATION_ID=<application id; recomendado no staging>
DISCORD_TEST_GUILD_ID=<guild id para registrar /amora; staging somente>
AMORA_PLATFORM_REMOTE_PROCESSING=false
```

Nunca colocar `DISCORD_BOT_TOKEN` no Git, log, screenshot público ou arquivo versionado. Interaction tokens também são tratados como secretos transitórios e nunca entram em logs normais.

## Criar o bot de staging

1. No Discord Developer Portal, criar uma **Application** dedicada à Amora.
2. Criar/habilitar o **Bot User** dessa Application.
3. Na página Bot, habilitar **Message Content Intent** para o teste textual.
4. Não habilitar Guild Members ou Presence apenas por conveniência; o runtime textual atual não precisa deles.
5. Gerar o install/invite da Application para uma guild de teste.
6. Conceder somente permissões necessárias nos canais usados; evitar `Administrator`.
7. Guardar o bot token como secret `DISCORD_BOT_TOKEN` no ambiente do worker.
8. Informar `DISCORD_APPLICATION_ID` e `DISCORD_TEST_GUILD_ID` para o worker registrar o comando guild `/amora` de staging.
9. Cadastrar o Discord user ID de BK/Lucas/etc. em `PlatformIdentityBinding` pela Web Pessoas/operador.
10. Para uma pessoa poder ordenar connect/disconnect/check/status, o profile precisa de `can_control_platform_presence=true`.
11. Solicitar `desired_connected=true` pela Web/operator para a primeira conexão física.

Em 2026 o Discord classifica Message Content como privileged intent. Apps acessíveis a menos de 10.000 usuários podem habilitá-lo no Developer Portal sem processo de revisão; acima do limiar vigente, o Discord exige revisão/renovação conforme a política atual. Revalidar a documentação antes de qualquer expansão pública.

Guild application commands são usados só no staging porque aparecem imediatamente na guild de teste. O worker registra/atualiza `/amora` uma vez por processo após `READY`; comando global fica para eventual uso público posterior.

## Gateway intents usados

O worker solicita apenas:

- `GUILDS`;
- `GUILD_MESSAGES`;
- `GUILD_MESSAGE_REACTIONS`;
- `DIRECT_MESSAGES`;
- `DIRECT_MESSAGE_REACTIONS`;
- `MESSAGE_CONTENT`.

Ele não solicita Guild Members nem Guild Presences.

## Permissões de canal

Para o primeiro staging, conceder somente o que a guild/canal exigir para:

- visualizar o canal;
- ler histórico quando necessário para resolver reply references;
- enviar mensagens;
- responder em threads/canais onde o teste ocorrer;
- ler/adicionar reações apenas se a matriz de reação for testada.

`Administrator` não é requisito e não deve ser usado como atalho de staging.

## Identidade

```text
Discord user ID
→ PlatformIdentityBinding
→ PERSON_*
```

Nickname, username e global display name são apenas apresentação/alias contextual. Nunca substituem o stable user ID como identidade forte.

Mensagens de bot/self não viram fala humana e não entram na cognição normal.

## Sessão social textual

O worker mantém cache bounded por canal para conhecer a revisão nativa de mensagens recentes. Isso não é Memory da Amora.

### Create

```text
MESSAGE_CREATE
→ record revision 1
→ normalize
→ Core social gate/cognition
→ outbound vinculado ao native message id
```

### Edit

```text
MESSAGE_UPDATE
→ merge do payload parcial com cache
→ Core invalida floor/outbound da versão antiga
→ se content mudou:
   synthetic delivery id = <native>#edit:<revision>
   native_message_id permanece o mesmo
   nova revisão pode ser processada
```

Assim uma edição não é deduplicada como se fosse a mesma entrega, mas replies continuam apontando para o objeto Discord correto.

### Delete

```text
MESSAGE_DELETE / MESSAGE_DELETE_BULK
→ marcar source como deleted
→ invalidar ConversationFloor
→ cancelar outbound queued/claimed ligado à source
→ worker faz uma segunda validação antes do send
```

Uma resposta pronta para uma mensagem apagada/revisada não deve sair só porque o provider terminou depois.

### Reactions

Reaction add/remove fica como evidência de transporte na sessão bounded. O worker **não fabrica** `"fulano reagiu com ❤️"` como se fosse utterance humana e não alimenta o provider artificialmente.

## Native replies e mentions

- reply/message reference nativo é preservado;
- outbound usa `allowed_mentions.parse=[]` e `replied_user=false`;
- texto gerado não pode pingar `@everyone`, roles ou usuários por acidente;
- futura mention explícita deve ser uma decisão estruturada do Core, não texto cru do provider.

## Controle de presença em linguagem natural

O parser de controle vive no Core, não no worker.

Exemplos explícitos reconhecidos:

```text
Amora, conecta no Discord
Amora, desconecta do Discord
Amora, checa o Discord
status do Discord
```

Fluxo:

```text
stable Discord actor id
→ PlatformIdentityBinding
→ canonical PERSON
→ can_control_platform_presence?
   ├─ sim → PlatformPresenceController
   └─ não → nenhuma mutação
```

Palavras de voice/call (`call`, `chamada`, `voz`, `voice`, `canal de voz`) são excluídas desse parser para não confundir transporte textual com a futura presença de voz.

O controle determinístico não passa pelo provider e não vira Memory automaticamente.

### Limite físico de connect vindo do próprio Discord

Se o Gateway Discord estiver **realmente desconectado**, nenhuma mensagem ou slash command enviado dentro do Discord chega ao worker. Portanto:

```text
worker Discord já conectado
→ mensagem natural ou /amora pode status/check/disconnect/connect-idempotente

worker Discord totalmente offline
→ wake/connect deve vir de Web/operator ou outra superfície ainda conectada
```

O sistema não finge conhecer comandos recebidos enquanto o transporte estava offline.

## `/amora` — fallback determinístico de staging

Com `DISCORD_APPLICATION_ID` + `DISCORD_TEST_GUILD_ID`, o worker registra um guild command:

```text
/amora acao: Status
/amora acao: Conectar
/amora acao: Desconectar
/amora acao: Checar
```

Esse comando **não** concede autoridade por role Discord. Fluxo:

```text
INTERACTION_CREATE
→ worker ACK/defer efêmero imediatamente
→ Discord user ID do invocador
→ POST /v1/messaging/worker/presence-control
→ PlatformIdentityBinding
→ PERSON_*
→ can_control_platform_presence?
→ resultado local
→ editar resposta efêmera
```

O defer inicial existe porque Gateway interactions precisam de resposta HTTP inicial dentro do deadline do Discord. O callback inicial usa uma única tentativa curta; a decisão de autorização não depende do Discord.

### Instalação existente

O catálogo de pessoas é bootstrap-only. Portanto um banco já existente não recebe capability nova silenciosamente só porque o seed mudou.

O operador pode conceder/revogar explicitamente:

```http
PUT /v1/operator/messaging/presence-authority/PERSON_BK
{
  "enabled": true,
  "confirm": true
}
```

Em instalação nova, o seed inicial concede essa capability a `PERSON_BK` e não a Lucas/Nicolas.

## Presence de transporte

O worker não decide ficar online sozinho. Ele lê o estado desejado do `PlatformPresenceController` no Core e reporta estado físico.

```text
DISCONNECTED
→ CONNECTING
→ CONNECTED
→ CHECKING
→ DISCONNECTING
```

`desired_connected=false + check_requested=true` permite check bounded.

Core restart nunca presume que o socket antigo sobreviveu.

## Gateway recovery

- heartbeat e heartbeat ACK são acompanhados;
- ACK perdido força reconnect;
- Session ID + sequence são preservados para Resume quando permitido;
- close `4007`/`4009` limpa estado de Resume;
- close terminal de configuração/autorização (`4004`, `4010`, `4011`, `4013`, `4014`) entra em estado de erro e **não** cria reconnect storm;
- reconnect não inventa mensagens que o worker não recebeu.

## REST / rate limit

`DiscordRestClient` possui retry bounded:

- `429`: respeita `retry_after` / headers de rate limit;
- `5xx`: backoff exponencial bounded;
- timeout/network: retry bounded;
- `401/403/404`: terminal, sem hot loop;
- callback inicial de interaction pode reduzir `maxAttempts` por deadline.

O código nunca tenta contornar rate limits do Discord.

## Matriz física mínima antes de chamar ONLINE

### Conexão

- [ ] Application/Bot real criado;
- [ ] Message Content habilitado;
- [ ] bot instalado sem Administrator;
- [ ] `DISCORD_APPLICATION_ID` e `DISCORD_TEST_GUILD_ID` configurados;
- [ ] `/amora` aparece na guild de staging;
- [ ] worker READY;
- [ ] presence do Core chega a CONNECTED;
- [ ] restart do worker faz Resume ou nova sessão válida;
- [ ] token inválido/intent inválido degrada sem loop infinito.

### Texto social

- [ ] `@Amora oi` responde;
- [ ] reply nativo a uma mensagem da Amora responde sem nova mention;
- [ ] conversa ambiente sem chamar Amora não força resposta;
- [ ] outro speaker toma o floor e resposta velha é suprimida;
- [ ] mensagem editada durante geração cancela a revisão antiga;
- [ ] mensagem apagada durante geração cancela outbound;
- [ ] self/bot echo não cria loop;
- [ ] mensagem longa é dividida <= 2000 chars;
- [ ] `@everyone` produzido em texto não gera ping real;
- [ ] falta de permissão 403 degrada sem retry storm;
- [ ] 429 é respeitado.

### Identidade/privacidade

- [ ] BK resolve por Discord user ID;
- [ ] Lucas/Nicolas resolvem por seus próprios IDs quando cadastrados;
- [ ] unknown DM é barrada antes da cognição;
- [ ] unknown em grupo não vira familiar automaticamente;
- [ ] logs não exibem conteúdo, bot token, interaction token ou user IDs crus.

### Controle

- [ ] BK autorizado: `conecta no Discord` altera desired presence enquanto o worker está acessível;
- [ ] `/amora status` resolve BK pela binding e retorna resposta efêmera;
- [ ] `/amora desconectar` funciona e o worker encerra transporte depois da resposta;
- [ ] pessoa conhecida sem capability não altera;
- [ ] desconhecido não altera;
- [ ] worker credential não consegue conceder capability;
- [ ] `entra na call do Discord` **não** é confundido com connect textual.

Somente depois desta matriz passar com rede real o status muda de `STAGING PENDING` para `LIVE CERTIFIED`.

## Discord Voice: subsistema e piloto de staging

O adaptador de call mantém Voice Gateway, DAVE, Opus e estado de sessão separados do processamento de mensagens.

### Piloto de chamada (Run 5, desativado)

O comando existente `/amora` só oferece **Piloto de chamada: entrar/sair**
quando as quatro variáveis abaixo são válidas. O piloto permite estabelecer
uma conexão em um único canal de voz de staging, sem falar nem receber áudio
no modo padrão.
Não altera o fluxo textual nem o TTS para mensagens.

| Variável | Requisito |
| --- | --- |
| `AMORA_DISCORD_VOICE_PILOT_ENABLED` | `1` explicitamente; ausência mantém desligado |
| `AMORA_DISCORD_VOICE_PILOT_GUILD_ID` | Snowflake do servidor, igual a `DISCORD_TEST_GUILD_ID` |
| `AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID` | Snowflake do único canal de voz de staging |
| `AMORA_DISCORD_VOICE_PILOT_OWNER_ID` | Snowflake do dono, associado ao perfil proprietário e confirmado no Core |

Os IDs devem ser reais; não inclua exemplos numéricos nem use a produção como
staging. O canal não é selecionado a partir de texto ou de um argumento do
comando. O Discord deve conceder ao bot `View Channel` e `Connect` somente
no canal de teste desejado. O Worker entra com microfone e escuta desligados
e encerra a sessão em até cinco minutos. Uma perda de conexão não inicia
outra sessão automaticamente. As respostas do comando são efêmeras.

Validação sem Discord:

```sh
npm ci --prefix workers/discord --omit=dev --ignore-scripts
AMORA_DAVE_NATIVE_SMOKE=1 node --test tests/discord_voice_pilot.test.mjs
pytest tests/test_platform_presence_control_worker.py
```

Em staging, uma sessão controlada precisa confirmar DAVE, acesso ao gateway
de voz e tráfego UDP; nenhum teste local certifica a rede do host.
O envio de áudio Fish no chat é independente.
`voice-segments.mjs` só é exercitado com pacotes sintéticos e não é chamado
no Worker: para habilitar escuta seria necessário conceder e verificar
consentimento individual, informado e limitado à chamada e ao provedor STT,
com cancelamento em mudanças de participantes, revogação ou perda de
conexão. Não há gravação, persistência ou envio para STT.

#### Amostra de voz separada (também desativada)

Somente em staging controlado, após avisar quem estiver no canal, defina
`AMORA_DISCORD_VOICE_PILOT_PLAYBACK_ENABLED=1` no Worker **e** no Core. O Core
também precisa das mesmas quatro configurações do piloto e do mesmo
`DISCORD_TEST_GUILD_ID`. O bot precisa da permissão Discord `Speak`.
O dono escolhe explicitamente **entrar para teste de voz** e, depois,
**tocar amostra fixa**. Entrar normalmente não pode ser convertido em modo
de fala; saia primeiro. O bot permanece ensurdecido nos dois modos. Apenas
um texto fixo e neutro vai para o Fish, nunca mensagens, histórico ou voz
de participantes. Não há reprodução automática, upload de áudio para
Discord, gravação ou armazenamento; só reprodução efêmera por conexão
de voz. Uma tentativa por sessão; o Core também limita a uma por minuto.
O teste real de ouvir a amostra requer validação separada no Discord.

#### Conversa ao vivo do dono (staging, desativada)

Use um canal **privado de voz** no servidor de staging. O bot não liga por DM
nem participa de chamadas de grupo. Configure os quatro vínculos da tabela
acima no Core e Worker, `DISCORD_TEST_GUILD_ID` e
`AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED=1` em ambos. No Worker, o
processamento remoto já deve estar autorizado e o escopo deve ser `primary`.
A configuração de voz V2 do Core é reutilizada; não há modelo Fish pago nem
troca silenciosa para outra voz.

Negue `View Channel` e `Connect` ao papel `@everyone`. Conceda acesso
diretamente só ao dono e ao bot; também vale o cargo gerenciado pelo
Discord para esse bot específico. O bot precisa de `Speak`. Entre sozinho
nesse canal e, no chat dele, rode **/amora → Call ao vivo (envia sua voz à
Groq)**. A autorização é o comando explícito por sessão, após checar o dono
e a lista completa de ocupantes. A Amora encerra ao detectar entrada de
outro participante, ao perder a conexão, ao sair o dono, ao comando de
saída ou após cinco minutos. Não há reentrada automática.

A fala do dono é delimitada por silêncio e enviada à Groq por turno (não
é STT contínuo). Use frases de até cinco segundos durante o piloto;
falas mais longas são descartadas inteiras em vez de transcrever um corte.
O texto entra no histórico privado normal do Core; não consultamos/gravamos
áudio bruto. A Fish recebe apenas a resposta final validada do Core e devolve
PCM aos poucos, no S3 Pro Free. Não esperamos um WAV pronto. Cada chamada
tem um identificador próprio no histórico privado; não é DM nem contexto de grupo. O Discord toca em Opus na mesma call;
o bot só reabre a escuta depois de terminar de falar. Isso evita que o eco
do seu microfone corte a resposta; sair da call e mandar o comando de saída
continuam interrompendo na hora. Não é garantia de latência:
meça primeiro áudio e valide DAVE/UDP, turnos e saída em staging antes
de habilitar para qualquer uso regular. Não habilite o piloto com terceiros.

#### Entrar na call em que o dono está (desativado por padrão)

No Worker, `AMORA_DISCORD_VOICE_PILOT_FOLLOW_OWNER=1` permite comandos
de texto do dono verificado na DM ou no servidor de staging, como
`Amora entra na call em que eu tô` e `Amora sai da call`. Só mensagens
novas são comandos; não são instruções vindas do modelo, citação ou edição.
A Amora usa a presença de voz do Discord para escolher o canal atual do
dono, nunca um nome ou ID fornecido no texto. Quando o dono muda de
canal ou sai, ela desconecta; não segue ninguém automaticamente.

Essa entrada é muda e ensurdecida, mesmo em canal aberto ou com outras
pessoas. Não envia voz, áudio, histórico ou transcrição para nenhum
provedor. A conversa com voz e Groq continua como opt-in separado, no
canal privado, sem terceiros.

## Geração de imagem com Pollinations (MVP desativado)

`/imagem prompt:...` funciona somente na DM direta do bot instalada via
servidor e só aceita o ID pessoal do proprietário verificado no Discord.
O argumento deve ser uma descrição fictícia. O worker apresenta
um aviso efêmero de privacidade e possível cobrança antes de qualquer
envio ao Pollinations. A confirmação vale 60 segundos e está vinculada ao
solicitante, DM e mensagem efêmera. O anexo é entregue pela própria
interação, sem passar pelo Core, conversa, visão de entrada ou memória.

A configuração fica vazia por padrão. Manter desativado até revisão de
privacidade, custo e permissões da chave. Só para uma instalação futura
autorizada:

| Variável do worker | Valor |
| --- | --- |
| `AMORA_DISCORD_POLLINATIONS_ENABLED` | `1` após as revisões. |
| `AMORA_DISCORD_POLLINATIONS_OWNER_ID` | Snowflake pessoal verificado do proprietário. Sem ele o comando não é registrado. |
| `AMORA_DISCORD_POLLINATIONS_KEY` | Segredo `sk_` com permissão de modelo e orçamento definido no provedor. |
| `AMORA_DISCORD_POLLINATIONS_MODEL` | Padrão `black-forest-labs/flux.1-schnell`. Alternativa explícita `black-forest-labs/flux.2-klein-4b`. |
| `AMORA_DISCORD_POLLINATIONS_REFERENCES` | Piloto desativado por padrão. Use `1` só com chave do provedor marcada **Quest balance only**, autorizada para Schnell e Klein. |

O worker exige a chave mesmo quando a flag está ativa e nunca envia a chave
por URL. Sem anexos, usa o destino fixo
`POST https://gen.pollinations.ai/v1/images/generations`, com Bearer,
JSON, sem redirects, uma saída `b64_json` e verificações de entrada
`privacy,secrets,sexual,violence,shield`. Não usa o endpoint GET de
geração, outros modelos em fallback, URLs de referência, catálogo de
galeria, tags ou uploads do provedor. O schema é publicado pela própria
interface de documentação em [OpenAPI](https://gen.pollinations.ai/docs/open-api/generate-schema).
A [receita oficial](https://github.com/pollinations/pollinations/blob/main/gen.pollinations.ai/src/docs/apidocs-recipes.md)
documenta o uso de Bearer secreto. A rota `/docs?format=json` ofereceu
HTML neste ensaio, por isso o contrato foi lido do schema referenciado nela.

**Privacidade e custo.** O provedor pode armazenar a mídia e manter um
link público por posse, inclusive com resposta Base64 e sem galeria. O
worker ignora esse link. O Pollinations documenta expiração em 30 dias
com possível renovação por leitura e informa que retirar uma geração do
acervo não revoga seu link. A entrega efêmera no Discord não altera o
armazenamento do provedor. Os filtros do Pollinations examinam a entrada
e não certificam a segurança visual da saída. A barreira local rejeita
links e padrões óbvios de dados pessoais ou credenciais. Ela não consegue
certificar que texto livre ou os pixels de uma imagem estão livres de dados
sensíveis. Nenhum histórico, nome de arquivo ou ID de usuário é acrescentado
ao pedido.
Não há garantia de gratuidade nem de cancelamento da geração/cobrança
remota depois do envio. [Documentação de armazenamento e segurança](https://gen.pollinations.ai/docs/llm.txt).

### Piloto de referências (somente créditos Quest)

Em DM, `/imagem prompt:... referencia:<anexo> referencia2:<anexo opcional>`.
Só baixa os anexos escolhidos após a confirmação; nunca manda URL assinada,
nome nem metadados. Aceita até dois PNG/JPEG/WebP de 2,5 MB cada, valida
a decodificação e reexporta cada referência como JPEG sem metadados,
até 1024 px por lado. Imagem inválida, cancelamento ou erro no CDN
não dispara geração alternativa. Use arte fictícia sem dados privados.
O envio é JSON com referências inline à rota fixa `/v1/images/edits`,
modelo Klein 4B. Texto sem anexos continua no modelo configurado.

Com a flag do piloto ligada, o worker consulta `GET /account/key` após
consentimento e exige confirmação do provedor de que a chave em uso só
gasta créditos Quest (`questPollenOnly: true`) e permite o modelo
selecionado. Isso vale inclusive sem anexos nesse modo. Sem confirmação,
permissão ou saldo suficiente, para. O worker nunca compra créditos,
recarrega nem muda para modelo pago. A opção Quest-only não é uma cota
gratuita ilimitada; desative também recarga automática na conta do provedor.
O teste real é em DM com arte fictícia e confirmação manual. Confira o
[contrato do provedor](https://gen.pollinations.ai/openapi.json).

O limite local é de 400 unidades UTF-16 e 1.200 bytes UTF-8 de descrição,
uma imagem solicitada em 1024 × 1024, até 2.500.000 bytes decodificados e
25 s de espera pela geração. Uma verificação local que já começou pode
levar até 7 s adicionais antes de encerrar. O adaptador confere tipo MIME,
Base64, assinatura e decodificação real de PNG, JPEG ou WebP, com dimensão final
de até 1024 px por lado, usando o verificador raster local do worker.
Há até 16 confirmações pendentes, uma geração ativa por worker, no
máximo três pedidos por minuto por worker e um por minuto por
solicitante. Esses controles locais reiniciam com o processo. O
orçamento da chave do provedor é a proteção entre instâncias ou
reinícios. Uma falha do provedor ou recusa não provoca nova tentativa.
Os logs registram apenas códigos fixos.

Validação local sem chamadas ao Discord ou ao provedor de geração:

```bash
node --test tests/discord_image_generation.test.mjs
node --test tests/discord_*.test.mjs tests/messaging_workers.test.mjs tests/messaging_privacy_scope_contract.test.mjs
```

A próxima verificação depois da revisão de privacidade/custo é um aceite
autorizado numa aplicação de teste, com prompt sintético, chave de
orçamento restrito e sem dados pessoais. Confirmar a DM efêmera e o
anexo no Discord, a entrada de segurança no provedor e a cobrança
observada. O ensaio simulado não confirma esses comportamentos remotos.
## Limpeza de mensagens pelo proprietário

Configure `AMORA_DISCORD_CLEANUP_OWNER_ID` com o snowflake pessoal verificado
do proprietário. Essa configuração é independente das identidades usadas
por voz, pelo Core e por outras integrações. Configure também
`AMORA_DISCORD_CLEANUP_RECEIPTS_PATH` no worker com um caminho absoluto
num volume privado e persistente já montado pelo operador. O diretório
pai precisa existir e ser gravável pelo worker. Sem dono válido ou sem
caminho, o worker recusa comandos e botões; sem gravação confirmada, não
envia o pedido de exclusão. O ID não aparece nos logs.

Antes de ativar a limpeza **pela primeira vez**, inicialize o arquivo
explicitamente a partir da raiz do projeto, com o Node e o usuário do
worker, no volume privado que será mantido entre implantações:

```sh
node --input-type=module -e 'import {initializeCleanupReceipts} from "./workers/discord/cleanup-receipts.mjs"; initializeCleanupReceipts(process.env.AMORA_DISCORD_CLEANUP_RECEIPTS_PATH)'
```

Não coloque esse comando no startup, no deploy nem no fallback automático.
A inicialização recusa sobrescrever arquivos existentes. Se um arquivo já
usado desaparecer, estiver vazio ou ficar ilegível, o worker alerta com
`CLEANUP_RECEIPT_STARTUP_FAILED`, recusa novas limpezas e suspende a
invalidação de memória por exclusões recebidas enquanto o registro não
puder ser lido. O Discord continua conectado. Recupere o mesmo registro
no volume original ou restaure uma cópia consistente antes de prosseguir;
um banco vazio não recupera os recibos perdidos.


O worker registra os comandos globalmente na aplicação Discord em
`READY`, por upsert individual, com instalação de servidor. A DM de bot
e o servidor têm contextos separados. Não há toggle para os comandos.

| Comando | Escopo |
| --- | --- |
| `/delete-voce` | Somente mensagens históricas escritas pelo próprio bot nesta DM direta. |
| `/delete usuario:@pessoa` / `/delete all:true` | Somente o canal ou tópico de onde veio a interação. |
| `/wipe usuario:@pessoa` / `/wipe all:true` | Canais com histórico e tópicos elegíveis apenas no servidor da interação. |

A prévia efêmera mostra contagem e escopo. Os botões expiram em 60 segundos
e só funcionam na mesma prévia, conta, aplicação, canal e servidor. Uma
confirmação sela a seleção já exibida. Para autorizar exclusões no servidor,
o worker confere acesso ao histórico do proprietário, permissões efetivas
do bot e, quando aplicável, acesso a tópico privado. A permissão do
proprietário jamais autoriza outra conta. Itens inacessíveis ou sem
enumeração confiável aparecem como cobertura parcial.

A operação tem limites de 96 canais/tópicos, 500 mensagens selecionadas,
oito páginas de histórico por canal e quatro páginas por listagem de
tópicos arquivados. A leitura da prévia tem 320 requisições e 35 s; a
execução confirmada tem 2.000 requisições e 12 minutos para ainda poder
entregar o resultado pela interação do Discord. Mensagens protegidas,
iniciais de tópicos e tipos desconhecidos ficam fora. O worker usa DELETE
individual para mensagens antigas e da DM e lotes de 2–100 quando a
antiguidade permite. Lotes aceitos não confirmam remoção individual.

Durante a execução, um 429 pausa o lote pelo tempo indicado pelo Discord.
Ao retomar, o worker confere o acesso de novo e recalcula a idade para
não aplicar bulk-delete a mensagens antigas. Só repete envios rejeitados
explicitamente por 429. Respostas ambíguas ficam como incertas e não são
reenviadas. Se o tempo indicado não couber no prazo, se a conexão cair
ou se as permissões mudarem, a execução informa a cobertura parcial e
não pesquisa novos IDs nem continua após reinício. A prévia mantém o
limite de espera de 8 s e não inicia nenhuma exclusão.

O endpoint de histórico do Discord retorna objetos completos. O worker
seleciona apenas pelos metadados de autoria, tipo, vínculo e snowflake.
Retém a lista de IDs só em memória, e as confirmações pendentes se perdem
num reinício. A auditoria do worker contém apenas códigos e contagens.

### Registro persistente e limites do piloto

A limpeza não chama o Core nem a IA. Antes de pedir a exclusão ao Discord,
o worker grava em SQLite, com transação síncrona, um registro para cada
mensagem selecionada. O escopo combina aplicação, conta, canal e mensagem.
O banco guarda apenas o hash dessa combinação e o estado do pedido. Não
guarda texto, nome, token, nem IDs em claro. A prévia e seus botões continuam
efêmeros: reiniciar não autoriza executar uma prévia antiga.

Um worker iniciado de novo **com o mesmo arquivo no mesmo volume**
reconhece eventos individuais e em lote, mesmo depois dos 15 minutos
antigos. Ele ainda marca a mensagem como removida no runtime de transporte
para não responder a ela, mas não encaminha aquela exclusão ao Core.
Com o journal disponível, exclusões sem registro continuam pelo fluxo
normal de invalidação, inclusive em um lote misto. Uma rejeição definitiva
da API libera o registro; um timeout, 5xx ou parada abrupta deixa a
atribuição incerta e não gera outro pedido destrutivo automaticamente.

O Gateway não identifica quem apagou uma mensagem. Um pedido ambíguo já
autorizado protege somente os IDs registrados, mesmo que não seja possível
distinguir uma exclusão concorrente por outra pessoa. O worker sinaliza a
ambiguidade sem imprimir identificadores. Se o journal configurado ficar
ilegível, o worker cancela novas limpezas e não envia invalidações de
exclusão sem poder verificar a origem; os códigos
`CLEANUP_RECEIPT_*_FAILED` pedem intervenção operacional. Não há replay
automático nem recuperação retroativa de exclusões antigas.

Não troque o caminho, apague o banco ou use diretório efêmero. Há um teto
de 100 mil comprovantes por arquivo; ao atingir o teto, novas limpezas
param em vez de descartar comprovantes antigos. Uma réplica em outro host
com disco independente não compartilha esses registros. O procedimento
de migração/fallback precisa preservar o arquivo antes de ativar a limpeza
lá. O piloto deve usar aplicação Discord separada e mensagens sintéticas;
não execute o teste em conversas ou memórias reais.

Para testar localmente com Discord simulado:

```bash
node --test tests/discord_cleanup.test.mjs tests/discord_cleanup_receipts.test.mjs
node --test tests/discord_*.test.mjs tests/messaging_workers.test.mjs tests/messaging_privacy_scope_contract.test.mjs
```

O primeiro aceite em Discord exige autorização separada para instalar a
revisão e registrar comandos num ambiente de teste. Usar mensagens
descartáveis e contagens conhecidas em uma DM direta e em um servidor
sintético. Conferir recusa de outra conta mesmo com administração, o
efeito de um overwrite que bloqueie o bot e a cobertura dos tópicos.
Começar pela prévia e pelo cancelamento. Após confirmação autorizada,
comparar os IDs sintéticos previstos com o estado final de cada canal.
