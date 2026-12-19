# HTTP 413 entre worker Discord e Core

A Ciel relatou seis ocorrências de `CORE_HTTP_413` no console do worker de
visão em `amora-slot-preflight`, entre 08:32:29 e 08:32:30 BRT no horário
exibido. São dados sanitizados do relato. O horário de origem, o SHA em
execução, o número de mensagens distintas, o emissor HTTP e o teto efetivo
ficaram sem confirmação.

## Caminho e diagnóstico

- O `MessagingCoreClient` transforma qualquer status HTTP 413 devolvido por
  seu destino em `CORE_HTTP_413`. É o único local que constrói esse código.
  Ele serve a mais de uma operação. Na entrega visual, o worker chama
  `POST /v1/messaging/worker/inbound` com bearer de serviço, serializa em
  JSON UTF-8 com Base64 e desabilita redirecionamentos. O fallback anterior
  também repetia a etiqueta em mensagens de recuperação e falha. Uma
  entrega pode produzir várias linhas e mais de uma tentativa. Seis linhas
  sem correlação não permitem contar seis uploads ou seis respostas HTTP.
- No Core, o middleware verifica enquadramento, `Content-Length` e bytes
  acumulados antes de chegar à rota. A exceção de 5 MiB exige o método,
  caminho e papel de serviço de mensageria exatos no processo Core. O
  padrão de outras rotas JSON é 256 KiB e o modo worker do middleware tem
  teto de 16 KiB. Esses valores pertencem ao código versionado. O Core
  também valida mídia, escopo e permissão após o ingresso.
- Um 413 do provedor de visão vira observação indisponível `too_large`.
  O teste da rota autenticada confirmou HTTP 200 para o worker nesse caso
  e deduplicação do reenvio. O commit `0ac5df70` mantém a defesa separada
  no envio Core → provedor.
- O exemplo separado do Altare aponta `AMORA_CORE_URL` para uma origem
  HTTPS. O supervisor combinado injeta o endereço de loopback do Core.
  O exemplo Northflank usa a origem HTTPS pública. Não há um teto de proxy
  explícito nesses exemplos que possa ser atribuído ao incidente. A
  classificação, isoladamente, indica o status no transporte do cliente
  Core. Pode ser necessário distinguir o middleware do Core de um
  intermediário que respondeu antes dele.

## Mudança

O worker mede o JSON inteiro em bytes UTF-8, usando o mesmo serializador
que envia o corpo. O teto inicial para mensagens visuais é 4 MiB. Se
houver um teto menor confirmado no ambiente de teste, o operador pode
informar `AMORA_DISCORD_CORE_VISUAL_BODY_BYTES` entre 16 KiB e 5 MiB.
Nenhuma configuração remota foi alterada.

Se o peer ainda devolver 413, o worker tenta no máximo uma recuperação com
pixels. O alvo conservador é de até 256 KiB de corpo e é reduzido ainda
mais se o corpo rejeitado já era menor. O worker desconta metadados,
instruções e a expansão do Base64 antes de pedir a conversão. O libvips
continua sendo o conversor de produção do worker, com WebP e limites
de duração e tamanho. A preparação compacta tenta dimensões menores
somente quando necessário. A miniatura já adequada passa como estava.

Figurinha atual ou citada, incluindo storyboard, passa integralmente com
a atestação se couber. Se ultrapassar o teto, o worker preserva a
referência e omite juntos o PNG e os campos de atestação dependentes.
Fotos APNG e WebP animado não passam pelo conversor estático de recuperação.
O lote preserva ordem, metadados e os itens que couberem. Se a redução
com pixels for inviável ou também receber 413, o worker pode entregar só
os metadados em um corpo estritamente menor. Se esse corpo já tiver sido
rejeitado, encerra a recuperação. Texto, IDs, revisão e chaves de dedupe
permanecem na mesma entrega e a revisão da fonte é revalidada após reduzir.

## Reprodução

Servidor HTTP estrito em loopback com teto de 262.144 bytes. O worker e o
cliente HTTP são reais. O CDN simulado fornece PNG sintético. O teste de
regressão principal injeta um conversor que ocupa o orçamento recebido.
O ensaio adicional reencoda e decodifica WebP com ImageMagick na interface
local do conversor, porque `vipsthumbnail` não estava instalado.

| Ensaio | Corpos recebidos, em bytes / status |
| --- | --- |
| Base `0ac5df70`, teto remoto simulado desconhecido pelo worker | 3.148.760 / 413 → 667.625 / 413 → 905 / 200 sem pixels |
| Candidato, mesmo cenário | 3.148.760 / 413 → 262.141 / 200 com pixels |
| Candidato, teto de teste já informado ao worker | 262.143 / 200 com pixels na primeira tentativa |
| Candidato, PNG com alfa, conversão real por ImageMagick | 2.783.684 / 413 → 170.573 / 200 com WebP e alfa |

O servidor conferiu a contagem real e o `Content-Length`. O candidato
passou 77 testes Node e 225 Python. O Core autenticado foi exercitado
separadamente do servidor HTTP estrito. O binário libvips da imagem de
deploy, o peer e os provedores remotos, e o Discord real ficaram fora do
ensaio.

```bash
node --test tests/discord_core_image_body.test.mjs tests/discord_incoming_image.test.mjs tests/discord_large_image_recovery.test.mjs tests/discord_quoted_sticker.test.mjs tests/discord_sticker_media.test.mjs tests/discord_temporal_sticker_storyboard.test.mjs tests/discord_owner_voice.test.mjs tests/discord_worker_runtime.test.mjs tests/messaging_privacy_scope_contract.test.mjs
PYTHONPATH=core python -m pytest -o addopts= -q tests/test_security_visual_inbound_cap.py tests/test_incoming_vision_http_body.py tests/test_discord_incoming_vision_ch2.py tests/test_incoming_vision_fallback_ch2.py tests/test_vision_mixed_reliability.py tests/test_run02_visual_pixels.py tests/test_run04_visual_perception.py tests/test_sticker_visual_description.py tests/test_quoted_group_sticker_vision.py tests/test_temporal_sticker_source_binding.py tests/test_discord_owner_voice.py
```

## Aceite futuro sanitizado

Depois de uma instalação autorizada em ambiente de teste, confirmar com
o operador se o worker usa loopback ou uma origem HTTPS e registrar o SHA
e o fuso horário. Usar a DM de teste autorizada do titular, primeiro com
um PNG sintético pequeno e depois com um PNG grande com regiões de alto
contraste e transparência. Conferir a observação, repetir por referência
autorizada e verificar o storyboard de referência dentro do orçamento.

Em caso de falha, registrar o tamanho e o status por etapa a partir de
`VISUAL_BODY_PREPARED`, `VISUAL_CORE_INBOUND_413` e `CORE_INBOUND_OK`.
Para a saída do adaptador, procurar separadamente
`incoming_visual_inline_resized` e `incoming_visual_provider_http`.
Limitar a evidência ao horário, rota sem parâmetros, status, número da
tentativa e bytes. Não exportar URLs, headers, textos, IDs nativos, pixels
ou respostas brutas. Um resultado positivo em laboratório não estabelece
o teto de ingressão da instância relatada.
