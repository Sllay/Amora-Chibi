# Northflank staging — Discord worker

O Discord worker roda como serviço separado do Amora Core.

## Build

Crie um novo serviço no mesmo projeto Northflank, usando o mesmo repositório/branch e Dockerfile customizado:

```text
workers/discord/Dockerfile
```

O worker não precisa expor porta pública. Ele abre conexão de saída com o Discord Gateway/REST e conversa com o Core via HTTPS.

## Runtime variables

Configure estas variáveis no serviço Discord:

```env
AMORA_CORE_URL=https://<url-publica-do-core>
AMORA_MESSAGING_SERVICE_TOKEN=
AMORA_PLATFORM_ACCOUNT_SCOPE=primary
AMORA_PLATFORM_REMOTE_PROCESSING=false
DISCORD_APPLICATION_ID=
DISCORD_TEST_GUILD_ID=
DISCORD_BOT_TOKEN=
```

`DISCORD_BOT_TOKEN` é segredo do Discord e nunca deve entrar no Git/logs.

`AMORA_MESSAGING_SERVICE_TOKEN` é um segredo interno compartilhado entre Core e workers. O mesmo valor deve existir no serviço Core e no serviço Discord; em cloud precisa ter pelo menos 32 bytes e deve ser diferente do admin token e do voice service token.

`DISCORD_APPLICATION_ID` e `DISCORD_TEST_GUILD_ID` não são tokens de autenticação. Ainda assim, mantenha configuração específica do deploy no Northflank em vez de codificá-la no runtime.

A Discord Application Public Key não é usada por este worker porque Application Commands são recebidos pelo Gateway (`INTERACTION_CREATE`) e respondidos pelos endpoints de interação do Discord. O permission integer usado no invite também não é variável de runtime.

## Primeiro boot

1. Faça deploy do Core com `AMORA_MESSAGING_SERVICE_TOKEN` configurado.
2. Faça deploy do serviço Discord com o mesmo `AMORA_MESSAGING_SERVICE_TOKEN` e as variáveis Discord.
3. No Core/operator solicite `desired_connected=true` para Discord.
4. Confirme nos logs do worker eventos seguros `START`, `READY` e, quando `DISCORD_TEST_GUILD_ID` estiver configurado, `STAGING_COMMAND_READY`.
5. Confirme no Discord que o bot fica online e execute a matriz física de staging em `workers/discord/README.md` / issue de certificação.

Nunca copie tokens reais para issues, PRs, arquivos `.env` versionados ou mensagens de chat.

## Temporização do inbound Discord (hotfix síncrono)

O fluxo de mensagens remotas usa, nesta revisão, uma escada de deadlines:

| Fase | Prazo máximo |
|---|---:|
| Tentativa de provider (NVIDIA/Groq) | 75s |
| Total de tentativas de providers | 90s |
| Cognição Discord no Core | 105s |
| Discord Worker → Core (HTTP inbound) | 120s |
| HTTP middleware do Core para `POST /v1/messaging/worker/inbound` | 130s |

Web/Safari e demais rotas mantêm seus prazos anteriores. O timeout interno do
NVIDIA para **inatividade significativa** no SSE permanece 55s e não é o
limite total de geração; se o modelo ficar silencioso por mais de 55s,
pode falhar mesmo com 75s disponíveis para a tentativa.

**Verificação externa obrigatória:** conferir o timeout do ingress/proxy do
Northflank para o endpoint `POST /v1/messaging/worker/inbound` e configurá-lo
para **pelo menos 135s**, se o domínio/roteamento permitir. Um proxy que encerra
em menos de 120s continuará interrompendo requests, independentemente dos
limites do código. Validar empiricamente a duração com um turno sintético lento
e a entrega no Discord real antes de considerar o incidente resolvido.

Isto é compatibilidade **síncrona temporária**, não uma inbox durável. A geração
continua dentro do request HTTP; a perda do processo, conexões interrompidas e
corridas entre réplicas não estão resolvidas. A evolução correta é aceitar
rapidamente o inbound e processar o turno por worker durável, com lease e
idempotência verificados. Evitar retries ilimitados no Discord.

### Piloto de mensagens de voz em DM (não é call)

Desligado por padrão. O caminho piloto é apenas para **mensagem de voz nativa**
em DM individual do proprietário com vínculo Discord verificado no Core.
Não aceita anexos de áudio genéricos, áudio encaminhado/citado, servidor ou call.

- No Core: `AMORA_DISCORD_DM_AUDIO=1`, com as credenciais Groq STT e
  a voz Fish já configuradas. No worker: `AMORA_DISCORD_DM_AUDIO=1`,
  `AMORA_DISCORD_DM_AUDIO_OWNER_ID` com o ID Discord do proprietário e
  `AMORA_PLATFORM_REMOTE_PROCESSING=1`. Não alterar flags da call.
- O áudio até 60 s / 1 MiB é baixado apenas do CDN Discord, mantido em
  memória e transcrito em português pelo Groq Whisper. A transcrição entra no
  histórico de diálogo, não abre comandos privilegiados nem é enfileirada para
  consolidação de memória. Mantém o roteamento de diálogo já configurado e usa
  a Fish apenas para sintetizar o texto final. Se não houver transcrição
  segura, a Amora pede reenvio em texto. Se a síntese não funcionar, ou a
  resposta inteira ultrapassar o teto do renderizador de voz, a Amora entrega
  o texto completo, não um áudio cortado. Não envie fallback depois de um
  upload de resultado incerto.
- Antes de habilitar, confirmar processamento remoto do áudio pelo Groq na DM
  de teste e implantar o mesmo commit no Core e no worker. Teste com uma nota
  sintética seguida imediatamente por texto, conferindo o áudio na resposta
  à nota original, a ordem e o recibo. Conteúdo de áudio, transcrição e URL
  assinada não devem aparecer em logs. Para recuar, desative
  `AMORA_DISCORD_DM_AUDIO` nos dois serviços.

**Resposta em áudio por texto:** na DM verificada e com o piloto de áudio
ativo, termine uma mensagem de texto com `[*audio*]`, por exemplo: `Me conta
uma curiosidade sobre o mar? [*audio*]`. O sufixo controla só a entrega da
resposta e não é enviado ao modelo. O comando respeita a mesma fila das notas.

**Comparação S3 Free (opcional):** no Core, `AMORA_DISCORD_DM_FISH_S3_PILOT=1`
usa `s3-pro-free` nas respostas às notas nativas e ao sufixo `[*audio*]` da
DM verificada. Mantém a referência de voz existente. Web, comandos antigos
de amostra e sondas de call mantêm o modelo anterior. Uma falha do S3 não
aciona nenhum modelo pago; o worker mantém o fallback em texto. Remover a
flag e reiniciar o Core restaura o modelo anterior.
