# C5 — folha de conciliação e roteiro de retomada

**Estado:** primeira tentativa da base inconclusiva; candidata e lote não
rodaram. App de teste parado, comando original restaurado. Nenhum novo login,
upload, chamada ou publicação autorizado por este roteiro.

## 1. Folha para Requests (somente leitura, depois de autorizado)

| Evento do Altare | BRT em 19/12/2026 | UTC |
|---|---|---|
| Start | 17:01:00.159 | 20:01:00.159Z |
| Stop | 17:01:23.106 | 20:01:23.106Z |
| Restauração do comando | 17:01:37.951 | 20:01:37.951Z |

A primeira passagem usou `amora-c1-test`, base `540c8b8`, caso
`casual-01`, uma inicial no máximo e nenhuma reescrita. Modelo esperado:
`inferway/qwen3.8-27b-uncensored`. São horários do host, não da API.
Não há request ID local. Pesquisar horário de **criação/início** do pedido
nessa janela, anotando fuso e resolução; verificar pequena margem para
arredondamento e eventual finalização posterior separadamente. Uma linha fora
da janela não serve só por ter o mesmo modelo.

Preencher privadamente a partir de **Requests** na sessão autorizada:

| Rótulo/ID não secreto da chave de teste | Modelo exibido | Request ID | Início UTC | Fim UTC (se exibido) | HTTP/estado final | Custo explícito por requisição + unidade | Evidência de vínculo (origem/horário) |
|---|---|---|---|---|---|---|---|
| pendente | pendente | pendente | pendente | pendente | pendente | pendente | pendente |

Registrar também: filtro/fuso usado, hora da consulta, linhas vistas,
quantas são inequivocamente da tentativa, e **total de custos dessas linhas**
na mesma unidade, sem arredondar antes de somar. Não copiar segredo, payload,
resposta, outras requisições, saldo da conta ou identificadores pro chat.

- **Zero confirmado:** correspondência inequívoca da chave de teste, modelo,
  horário e identidade da requisição, com custo final explicitamente zero
  por chamada e total zero, sem lançamento pendente. Registre separadamente
  se a chamada falhou: custo zero não comprova resposta útil nem aprova o par.
- **Cobrança:** qualquer custo final positivo atribuível. Pare; registre a
  unidade e o valor observado. Não compense cobrança com crédito, estorno ou
  total arredondado para zero. Não refaça o teste nem mexa no plano.
- **Inconclusivo:** sem sessão, sem linha, falta de confirmação de chave ou
  custo, lançamento pendente, ambiguidade entre linhas, status/custo
  conflitantes ou valor cuja precisão não permite decidir. Não interprete
  ausência como zero e não use saldo agregado como prova. A tentativa foi
  só da base: uma linha reconciliada nunca substitui os dois recibos do
  par de controle.

## 2. Retomada do C5, só após conciliação e liberação explícita

1. Confirmar a sessão já autorizada da conta correta no app isolado, a
   continuidade do vínculo atestado pelos metadados e a imagem instalada.
   Sem ler valores, renomear ou remover variáveis; sem Discord, Northflank,
   outro provedor, fallback pago, cartão ou upgrade.
2. Usar o pacote v2 preparado localmente: Core base `540c8b8`, candidata
   `313ea9d`, probes atualizados e corpus de 28. Conferir `revisions.txt`;
   usar o venv da imagem, UID 10001 e saída nova. Preservar a execução antiga,
   o comando original e o mecanismo de partida única. Nada a enviar até a
   liberação. Ao terminar ou falhar, verificar parada e restauração.
3. Rodar só o mesmo caso `casual-01` por braço (uma chamada inicial no máximo
   por braço, ACK local). Parar em erro, 429, troca de modelo ou sinal de
   cobrança; não repetir em loop. Conferir respostas úteis e dois recibos
   distintos, mesmo caso/modelo, HTTP válido e zero explícito em ambos.
   `.failed.json` e variações com sufixo são evidência, não parecer de liberação.
4. Conciliar o par fora do app com `c5_control_receipts.mjs`; apenas o parecer
   real liberado volta ao executor para a etapa de corpus. Obter os 28 pares
   comparáveis no mesmo modelo e conciliar o custo de cada chamada em
   `c5_batch_cost.mjs`. Registrar uso e latência à parte, sem confundir
   simulado com real. Não divulgar resposta privada, recibos ou chave A/B.
5. Gerar o caderno com `c5_blind_report.py` e `c5_review_packet.mjs`.
   Entregar à Uriel só caderno e formulário; chave A/B e métricas ficam
   separadas até os votos humanos serem fechados. Depois apurar com
   `c5_review_tally.mjs` e verificar o aceite com `c5_acceptance.mjs`.
   Nenhum desses pareceres autoriza merge ou deploy.

## Ensaio offline e reprodução do pacote

Dez fichas sintéticas exercitadas com valores decimais exatos: zero
explícito e inequívoco → zero; positivo abaixo da precisão de exibição →
cobrança; sem linha, sem custo, pendente, duas linhas candidatas, chave
errada, modelo errado, horário fora da janela e request ID ausente →
inconclusivo. São exemplos do procedimento manual, não resultados de
Requests nem um novo gate automático.

O gerador local `scripts/probes/c5_pack_runtime.sh b5940d6 <novo-arquivo.tar.gz>`
usa apenas objetos Git, GNU tar e gzip. Duas reconstituições em diretórios
limpos foram idênticas byte a byte (SHA-256
`f1d33ef3f714a3daf3efcd8083e21cf23cf423c35ef2d8b5aafbdd4e748ce0ab`).
Os 838 arquivos regulares reconstituídos coincidem com o conteúdo da v2
anterior; não há links, caminhos externos, caches Python ou arquivo
`.env` de runtime. O gerador rejeita sobrescrita. Separado do bootstrap
local v2: depois da liberação, usar o nome de arquivo de entrada esperado
por ele, sem sobrescrever o pacote de uma tentativa anterior. Nada foi
enviado ao Altare. Isso não verifica runtime remoto, rede, custo ou aceite.

Rechecagem offline posterior: 24 testes Python e 41 Node passaram.

### Entrada local sanitizada (não é um formato oficial da Inferway)

Copie `tests/fixtures/c5_blind/historical_evidence_template.json` para
uma área privada. Transcreva só os metadados necessários da tabela manual.
Atribua o mesmo pseudônimo `REQ-1`, `REQ-2`, etc. ao mesmo request ID;
use `KEY-1`, etc. para o rótulo/ID da chave. Guarde o cruzamento com os
IDs de origem separado e privado. Exemplo de uma linha fictícia:

```json
{"request_ref":"REQ-1","binding_ref":"KEY-1","model":"inferway/qwen3.8-27b-uncensored","started_at":"19/12/2026 17:01:13,012 BRT","final":true,"cost":"0,00","unit":"USD"}
```

No bloco `capture`, só declare `source: "requests_manual"` depois de ler
Requests; anote `captured_at` com fuso, os limites fixos `window_start` e
`window_stop` e a `cost_unit` exibida na fonte. O template deixa origem,
hora e unidade nulas. Unidade ausente ou divergente da linha impede
conciliação. O bloco é uma transcrição, não autenticação do provedor.
O campo `attributed_request_ref` fica nulo até atribuição humana independente;
uma única linha na janela não basta. `cost` e `unit` ausentes na origem ficam
nulos. Honre a precisão e o fuso da fonte. O leitor aceita ISO com offset ou Z
e DD/MM/AAAA HH:MM:SS com BRT/UTC explícito; horários ambíguos não são inferidos.
Detecta cópias equivalentes independentemente da ordem, mas não as
usa para conciliar: cópia ou conflito torna a captura inconclusiva.
Qualquer linha fora da janela, de outra chave ou de outro modelo
também invalida a captura desta tentativa. O leitor não descarta dados
de um recorte misturado para atribuir um zero à linha restante. A saída contém só decisão histórica, contagens e custo agregado
quando conclusivo, sem aliases ou dados de origem.

```text
python scripts/probes/c5_historical_evidence.py evidencia-local.json
```

A entrada inicial retorna inconclusivo. Mesmo uma conclusão de zero retorna
`released: false`; não é o parecer do par de controle e não libera o lote.

#### Correspondência entre a folha e o leitor

- Rótulo/ID não secreto da chave → `test_binding_ref` e `binding_ref`,
  pseudonimizados pelo mesmo mapa privado; ID da requisição → `request_ref`.
  `attributed_request_ref` só é preenchido após a atribuição manual.
- Modelo exibido → `model`; início → `started_at`; fim, HTTP e fonte de
  atribuição ficam na folha privada. `final` só indica que o custo é final
  no histórico, não que o HTTP ou a resposta passaram no controle.
- Custo individual → `cost`, como texto decimal não negativo; moeda/unidade
  de três letras maiúsculas → `unit`; total é calculado na saída, nunca
  informado como se fosse uma linha. Ausência de valor/unidade é `null`.
- Janela canônica fixa: 20:01:00.159–20:01:23.106 UTC. O leitor não aceita
  ampliar a janela pela entrada; intervalo fixo invertido ou vazio é
  inválido. Margem, arredondamento e fim tardio são checagens manuais, não
  formas de preencher um horário inexistente.

Rechecagem offline: 13 fixtures adicionais cobrem JSON inválido, campos
duplicados, custo inválido, duplicata conflitante, timestamp sem fuso,
janela invertida/vazia e correspondência do template e exemplo com o
código. Todos os casos de erro retornam inconclusivo e não liberam o lote.

Para a consulta autorizada, use o [roteiro de captura em uma página](AMORA_C5_CAPTURA_REQUESTS.md).

### Custo por chamada na execução futura

O par de controle pode devolver um identificador sem sinal de custo,
para conciliação individual em leitura. Isso não libera o lote. Já no
lote, depois dos dois controles válidos, a primeira resposta sem custo
explícito interrompe novas chamadas. O executor preserva os recibos parciais
em arquivo privado com `released: false`; não produz relatório normal.
O bloqueio não presume cobrança nem permite tentar outra rota.

### Completude e total da captura

`complete` só é verdadeiro após cobrir todas as páginas do recorte, e
`expected_rows` é a contagem observada na origem, antes da transcrição.
Se não for possível confirmar a cobertura ou se a contagem não bater,
o leitor retorna inconclusivo. Captura completa de zero linhas continua
sem evidência da chamada. `reported_total` é opcional: só copie o total
explícito do mesmo recorte e na mesma unidade, se existir; nunca saldo
ou total da conta. Se informado e divergente do custo individual da
única linha atribuída, bloqueia a conciliação. Zero continua exigindo
custo individual explícito; o agregado não substitui esse campo.
