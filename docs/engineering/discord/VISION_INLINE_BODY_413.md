# Orçamento HTTP para imagens do Discord

O worker vincula a mídia ao anexo e limita a prévia binária a 2.800.000 bytes.
Quando autorizado, o Core pode usar a URL original do CDN verificado. O
ingresso privado worker → Core tem seu próprio teto de 5 MiB de JSON e sua
própria recuperação de 413. A main já contém o transporte por URL com prévia
inline (merge `3ce88a9`) e a conversão do worker para WebP via libvips
(merge `f0d3b7b`).

Os adaptadores de visão medem o JSON UTF-8 completo na requisição HTTPX que
será enviada, incluindo Base64, instruções e schema quando houver. O teto
local de 3.500.000 bytes reserva margem em relação ao envelope inline
histórico de aproximadamente 4 MB. A política e o teto efetivo da
infraestrutura remota permanecem desconhecidos. O evento das 08h33 carece de
evidência que identifique a camada que retornou 413. A conclusão
`length` de uma geração e o código de figurinha `DESCRIPTION_BLOCKED`
pertencem a etapas diferentes da leitura.

Uma imagem que cabe segue byte a byte. Somente uma prévia inline acima do
teto é reencodada em memória, com o mesmo MIME, orientação aplicada e até
três tentativas locais. Imagens com mais de 4.194.304 pixels, dimensão acima
de 8.192 ou múltiplos quadros ficam fora dessa transformação. O Core retorna
`too_large` se não conseguir preparar a prévia e revalida a autorização
após o processamento local. A telemetria de redução contém apenas contagens
de bytes. O fallback de URL existente continua sendo uma única tentativa
inline. O limite de figurinha de 1 MiB fica abaixo desse orçamento.

## Evidência local

Servidor HTTP sintético em loopback, com teto de 3.500.000 bytes. As
contagens abaixo são do corpo JSON recebido e coincidem com o
`Content-Length`. Base `35d7266de9470fa1b08616142f7f464f1f8c08c6`.

| Caminho | Entrada binária | Antes | Depois |
| --- | ---: | --- | --- |
| Groq inline PNG | 2.735.245 | 3.648.863 / 413 | 3.224.875 / 200 |
| Groq inline JPEG | 2.754.159 | 3.674.080 / 413 | 3.411.260 / 200 |
| Groq inline WebP | 2.725.356 | 3.635.676 / 413 | 2.871.748 / 200 |
| Groq CDN → PNG inline | 2.735.245 | 1.882 / 413 → 3.648.863 / 413 | 1.882 / 413 → 3.224.875 / 200 |
| NVIDIA inline JPEG | 2.754.159 | 3.673.319 / 413 | 3.410.499 / 200 |

Na linha CDN, o primeiro 413 foi programado para exercitar o fallback. O
servidor não buscou uma URL externa. Os cinco casos falharam na base e
passaram no candidato. O conjunto direcionado teve 224 testes Python e
57 testes Node aprovados. A matriz inclui autorização revogada, observação
ou indisponibilidade pelo Core, MIME, orientação, marcas de alto contraste,
alfa, identidade/voz, fotos e figurinhas. O Node executou FFmpeg de verdade
para APNG/GIF. A instalação e a execução do libvips do worker ficaram fora
deste ensaio.

Com dependências de desenvolvimento instaladas, o ensaio de transporte é
reproduzível a partir da raiz:

```bash
PYTHONPATH=core python -m pytest -o addopts= -q -s tests/test_incoming_vision_http_body.py
```

## Aceite futuro pela Ciel

1. Após instalar a revisão num ambiente de teste, usar o canal já
   autorizado para foto, atualmente a DM de teste do titular. Começar com
   uma imagem sintética pequena como controle, como um fundo azul com um
   quadrado branco e um círculo laranja.
2. Enviar como anexo o PNG sintético produzido por `noisy_photo("PNG")`
   em `tests/test_incoming_vision_http_body.py`, conservando o arquivo.
   Perguntar “O que aparece nos cantos esquerdo superior e inferior?”.
   Esperar que a Amora descreva uma área branca em cima e uma preta em
   baixo, sobre fundo colorido, com incerteza quando pertinente. Depois,
   citar a própria imagem e pedir a mesma leitura para exercitar a referência
   autorizada. Se o transporte já tiver reduzido a imagem, registrar essa
   condição e repetir com a mesma fixture em laboratório para provar o
   caminho de redução.
3. Conferir apenas sinais sanitizados. Quando houver redução inline,
   `incoming_visual_inline_resized` deve registrar o tamanho de origem e
   o tamanho enviado, de até 3.500.000 bytes. Diante de um novo erro, registrar
   a etapa e o status disponível e distinguir o 413 worker → Core de
   `incoming_visual_provider_http` no Core. Para uma entrada indisponível,
   esperar que a Amora informe que não conseguiu analisar a imagem, sem
   alegar detalhes visuais. Não coletar pixels, captions, URLs ou saídas
   brutas como evidência.
