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

### Do lote conciliado ao parecer

Na raiz do checkout, depois de conciliar os recibos do lote, use os dois
relatórios dessa mesma geração. Separe os arquivos destinados ao revisor dos
privados e escolha nomes novos para a tentativa:

```sh
python scripts/probes/c5_blind_report.py base.json candidata.json pares.json privado.json
node scripts/probes/c5_review_packet.mjs pares.json > caderno.md
```

Envie só `caderno.md` e seu formulário. O revisor preenche o formulário
sem chave nem métricas. Ao reunir os votos humanos reais em `votos.json`,
registre `review_source: "human_blind"` no envelope; preserve
`pair_set_id` no envelope e em cada linha, e qualquer marca de
simulação. Não marque um ensaio como revisão humana.

```sh
node scripts/probes/c5_review_tally.mjs votos.json privado.json > apuracao.json
node scripts/probes/c5_acceptance.mjs resumos.json > parecer.json
```

Em `resumos.json`, reúna os objetos `control` (conciliação dos dois
recibos), `batch_cost` (conciliação do lote), `generated` (de
`privado.json`), `tally` (de `apuracao.json`) e `regression` (da
[rodada offline nas mesmas revisões](AMORA_C5_REGRESSAO_OFFLINE.md)).
`measurements` é opcional. Preserve o arquivo privado fora do caderno.
Código de saída 1 do parecer não autoriza novo disparo: consulte o JSON
para distinguir pendência de reprovação.

**Ensaio integral offline, 20/12/2026.** No Core base `540c8b8` e
candidato `313ea9d`, os 28 casos por braço chegaram ao ACK local com
transporte falso (56/56). O comparador gerou 28 pares; o caderno e o
formulário conservaram a marca de simulação. A apuração consumiu 28 votos
de ensaio, todos empatados, com o mesmo ID do caderno e sem classificá-los
como revisão humana. Os CLIs de recibos fictícios devolveram
`released:false` e `reconciled:false`. Reunidos os resumos, o parecer
devolveu `pendente` e não autorizou merge/deploy. Foi um teste dos
arquivos e comandos, não da qualidade das respostas, da cobrança
histórica ou do serviço real.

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

### Pacote de retomada conferido offline

O arquivo local anterior trazia `probe=b5940d6` e não incluía a parada
do lote na primeira resposta sem custo explícito. O pacote atualizado
foi gerado a partir de `814e3289f6ef1568f92a4ad4801417db15a0ccad`, com os
mesmos Core `540c8b8` e `313ea9d`, em uma pasta nova, sem trocar o
pacote anterior. SHA-256:
`ccfcbe38972eda2c37b624958e061620cf09331a1f41cea0c4c0d2639839bb78`.
Os dois probes e o corpus no arquivo são idênticos aos objetos Git
da revisão indicada no manifesto.

Com o pacote extraído, dois testes de transporte falso passaram por
revisão: controle sem custo conserva o recibo sem afirmar zero; lote
interrompe na primeira falta de custo, não faz uma terceira chamada e
guarda apenas a evidência parcial com `released: false`. O manifesto e
esses testes não substituem a conciliação de Requests.

No lançador v2, o teste de pasta preexistente rodou duas vezes com a
raiz redirecionada a uma pasta temporária e a espera substituída por
um comando inerte. As duas execuções retornaram
`C5_CONTROL_ALREADY_STARTED`, sem alcançar a checagem de usuário,
extrair o pacote ou mudar o recibo fictício anterior. O teste não
validou partida nova, o runtime remoto nem egress. Nada enviado ao Altare.

O lançador local versionado `scripts/probes/c5_control_bootstrap.sh`
mantém a barreira da pasta já utilizada. Antes de executar Python ou
extrair o pacote, confere as três revisões em `revisions.txt` e o
SHA-256 do arquivo completo. Revisão diferente → `PACKAGE_REVISION_MISMATCH`;
manifesto legível e correto, mas arquivo incompleto ou alterado →
`PACKAGE_DIGEST_MISMATCH`; arquivo ou manifesto ilegível → `PACKAGE_UNREADABLE`.
O pacote local fixado passou a verificação com interpretador inerte, que
encerrou o ensaio na checagem de dependências, antes de rodar o executor.

O lançador só imprime `C5_CONTROL_DONE` depois de reunir e gravar os
recibos dos dois braços. Saída ausente, inválida ou inútil, recibos em
quantidade errada ou destino ocupado causam `C5_CONTROL_RECEIPTS_FAILED`.
O erro detalhado fica em arquivo privado e os resultados por braço são
preservados. Cada braço deve trazer exatamente uma resposta e um
recibo, ambos em objetos JSON dentro das respectivas listas. A checagem
é obrigatória mesmo com `PYTHONOPTIMIZE=1` ou `2`. A escrita é feita
em arquivo temporário privado na mesma pasta, sincronizado antes de
criar o nome final sem sobrescrita. Falhas de escrita ou sincronização
não deixam um recibo parcial no nome final; se o sistema de arquivos
não aceitar a criação por vínculo físico, a coleta falha sem tentar um
método que possa sobrescrever. O suporte do volume remoto não foi testado.
`DONE` é conclusão técnica do lançador, não aceite de custo
nem liberação dos 28 pares; custo ausente segue sem virar zero.
No resumo do lançador, `explicit_zero` só conta o inteiro JSON `0`,
formato emitido pelo executor. Se `cost_signal` vier preenchido em
qualquer outro formato, o lançador falha sem gravar o arquivo combinado;
por exemplo, um número minúsculo em notação científica não pode virar
zero por arredondamento. Campo ausente não é erro de formato: o recibo
segue sem o campo e seu custo fica pendente. Chaves JSON duplicadas no
resultado de um braço também bloqueiam a coleta: o último campo não
pode esconder um custo ou um identificador conflitante.

Os CLIs Node que conciliam custo verificam o token numérico original do
JSON antes de aceitar zero. Assim `1e-400` não vira zero por arredondamento
do JavaScript. Use um Node que exponha `context.source` no reviver
(`Node 24` verificado offline); sem essa informação, zero numérico lido
de arquivo não é aceito como prova. Campos repetidos no arquivo bruto também
invalidam a conciliação, mesmo que a chave venha com escape JSON
equivalente. Um segundo custo zero ou `fictional: false` não pode
sobrescrever o primeiro campo.

Fixtures exportadas de controle e lote preservam `fictional: true`. A
conciliação mantém a marca, não declara custo zero e devolve
`released: false` ou `reconciled: false`, conforme o caso. Os dois CLIs
de recibos retornam código 1 quando a entrada é fictícia, inclusive com
`--fictional`: código 0 continua significando passar pela conciliação;
não é autorização operacional isolada.

O parecer final exige os resumos completos, não apenas
`released: true` ou `reconciled: true`. Confere a prova explícita dos
dois recibos de controle, a ausência de razões de reprovação e, no lote,
a consistência dos totais e das 28 iniciais por braço, sem casos
faltantes nem reescritas indevidas. A apuração humana também precisa ser coerente:
28 votos por revisor completo, nenhum caso faltante e vitórias, derrotas
e empates somando os votos efetivamente contados. A meta de 30% para perguntas
desnecessárias é conferida nas contagens de base e candidata, sem
arredondar na fronteira. Se não houve pergunta desnecessária na base,
a redução relativa não é mensurável e o critério fica pendente. Para
afirmar que nenhuma pergunta necessária foi perdida nem houve violação
`must_not`, os indicadores precisam concordar com as contagens e com
a cobertura dos casos necessários no corpus. Marcações em falta ficam
pendentes; não contam como zero. O CLI do parecer também rejeita chaves
duplicadas no arquivo bruto e não aceita que um número seja arredondado
para zero em custo total ou contagem de regressões críticas.

Os 28 pares só fecham se controle, recibos do lote e comparação da
geração apontarem para a mesma dupla de revisões. A comparação privada
guarda a revisão por braço; o caderno cego continua sem esses rótulos.
Revisão ausente deixa a evidência pendente. Revisão divergente ou braços
trocados reprovam mesmo com 28 amostras e contagens de custo coerentes.
O custo também tem de ser da mesma execução, não só das mesmas
revisões: geração e conciliação comparam `receipt_set_id` de cada braço,
calculado sobre os identificadores de requisição, caso, tentativa,
revisão, modelo e status. O valor fica nos resumos privados, sem
expor os IDs brutos. O vínculo não substitui a prova de zero explícito.

Além das revisões, a apuração humana tem de pertencer ao mesmo caderno.
O comparador calcula `pair_set_id` em UTF-8, em ordem de ID: além de
`id`, `input`, `A` e `B`, vincula categoria, histórico permitido,
memórias permitidas e restrições `must_not` mostradas ao revisor.
A chave privada, memória retida e gabarito não entram no identificador.
O resumo privado conserva o valor; o caderno recalcula e carrega no
formulário. O comparador usa o corpus C5 padrão ou `--corpus` explícito.
O executor registra `corpus_sha256` dos bytes efetivamente lidos em
cada braço. Em relatórios reais, ambos os registros têm de corresponder
ao arquivo exato usado na comparação. Falta ou divergência na impressão
do corpus impede gerar o caderno, mesmo com mensagens e revisões iguais.
O executor também fixa o SHA-256 do corpus oficial antes de iniciar
controle ou lote. Ter a marca `c5_blind` e os mesmos 28 IDs não basta:
uma mensagem, contexto ou outro byte diferente é recusado antes de
qualquer chamada. Alteração autorizada do corpus exige atualizar o
valor fixado e conferir o pacote correspondente.
O pacote local atualizado fixa o probe `10cc9f149d6c0a7a064a67ab5be2576962b1cfdb`
e o SHA-256 `4dd57aabf2c0db1af1bb7fa3664643f354d403723129e38e9fe9488d619bb21b`.
O manifesto e os bytes foram conferidos com interpretador inerte; o
pacote anterior foi preservado, sem upload ou execução remota.
Na apuração humana, o mesmo SHA-256 do corpus completo precisa constar
na chave privada e bater com os bytes do arquivo efetivamente lido
pelo apurador. Isso inclui critérios que não aparecem no caderno,
como a classificação de perguntas necessárias/proibidas. Um objeto
avulso, sem os bytes que lhe deram origem, não comprova a classificação.
O parecer final, por sua vez, confere que a geração e o resumo de
apuração apontam para o SHA-256 do corpus C5 deste checkout. Resumo
sem essa prova não fecha; prova de outro corpus reprova, mesmo com
o mesmo identificador visível do caderno.

Para essa alteração de runtime, o pacote local anterior foi preservado.
O lançador atualizado fixa os probes de `aaec148b10fbb82cecb365090704ac6bff0d2f5e`
e o SHA-256 `b54b6986d3dc33f931b36084acc7e5dd96b2d2a464d2d7d9eb10b12554cb422a`.
A conferência passou até a checagem de dependências com interpretador
inerte; não houve chamada ou upload.

O executor confere o custo no JSON original da resposta HTTP, sem
converter ponto flutuante para zero e sem aceitar chaves duplicadas.
O substituto local do pacote preservou os arquivos anteriores e fixa
`335bc58ce1ce59dc78b20ab2617f35c740d04ef9`, SHA-256 `261fa374e8dc406ac6e6d8c4920f2bd04bb38eacda74e57562d178637590be53`;
o lançador passou até a checagem inerte de dependências, sem chamar o
serviço e sem publicar o pacote. Preserve
o campo ao devolver os votos. A apuração e o parecer não aceitam
identificadores divergentes. O identificador não revela a chave A/B
e não é, por si só, prova de avaliação humana.
Ao juntar formulários de revisores, conserve `pair_set_id` no envelope
e em cada voto; não copie o identificador de cima para votos avulsos.
A apuração rejeita a mistura de cadernos, votos sem identificação e
campos duplicados nos JSONs de votos ou da chave.
O resumo privado também vincula a chave A/B a esse caderno e ao corpus,
por meio de `review_key_id`. Antes de interpretar votos, a apuração
recalcula o identificador sobre os rótulos, caso por caso. Trocar lados,
mesmo com caderno e corpus intactos, invalida a chave. Esse identificador
da chave não vai para o caderno nem para o formulário.
O parecer também exige que o identificador recalculado pela apuração
seja o mesmo da geração. Isso impede aceitar uma apuração com chave
recomposta e outro identificador privado para o mesmo caderno.
Falta de identificador deixa a avaliação pendente.

O executor rejeita um parecer que tenha chaves duplicadas, razões de
reprovação ou marca fictícia inválida, mesmo se houver `released: true`
e zero explícito no resumo. O executor só aceita o par de revisões
aprovado no pacote: `540c8b8` e `313ea9d`. Um parecer com outro commit
ou duas grafias do mesmo commit não admite lote. Abreviações inequívocas
deste par são registradas como SHA completo.

O pacote atual fixa os probes de `661f2feeb5138167dcc8266780e3e1fe206d2bb2`,
SHA-256 `24ed5ddd163438fcd67aa06f8b75adb6aaa785ae43cc59d1177cfa37ea6c6b29`.
A conferência parou no interpretador inerte, sem iniciar o executor ou
enviar nada ao app. Pacotes locais anteriores foram preservados.

### Entrada local sanitizada (não é um formato oficial da Inferway)

Copie `tests/fixtures/c5_blind/historical_evidence_template.json` para
uma área privada. Transcreva só os metadados necessários da tabela manual.
Atribua o mesmo pseudônimo `REQ-1`, `REQ-2`, etc. ao mesmo request ID;
use `KEY-1`, etc. para o rótulo/ID da chave. Guarde o cruzamento com os
IDs de origem separado e privado. Exemplo de uma linha fictícia:

```json
{"request_ref":"REQ-1","binding_ref":"KEY-1","model":"inferway/qwen3.8-27b-uncensored","started_at":"19/12/2026 17:01:13,012 BRT","final":true,"cost_exact":true,"cost":"0.00","unit":"USD"}
```

No bloco `capture`, só declare `source: "requests_manual"` depois de ler
Requests; anote `captured_at` com fuso, os limites fixos `window_start` e
`window_stop` e a `cost_unit` exibida na fonte. O template deixa origem,
hora e unidade nulas. Unidade ausente ou divergente da linha impede
conciliação. O bloco é uma transcrição, não autenticação do provedor.
O campo `cost_exact` é obrigatório em cada linha: `true` só se a fonte
confirmar o valor individual exato, `false` para exibição arredondada e
`null` quando desconhecido. Total agregado, mesmo idêntico, não comprova
a precisão do custo individual.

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
No lote, o primeiro Request ID ausente, inválido ou repetido no mesmo
braço também interrompe chamadas, mesmo com zero explícito. Os recibos
parciais ficam só na evidência privada de falha, sem relatório normal.
O controle individual continua permitindo que um recibo incompleto
seja investigado, mas ele não libera o lote.
A opção `--rewrite` só é aceita no lote admitido da candidata. Controle
individual de qualquer braço e lote da base recusam a opção antes de
criar o cliente HTTP.
Além do teto global, o transporte só envia a chamada inicial por
caso selecionado e no máximo uma reescrita posterior na candidata
admitida. Um caso estranho, inicial duplicada, fase fora da ordem ou
terceira chamada para o mesmo caso para antes do HTTP, mesmo com
otimizações do Python e saldo no teto global. Só tentativas que chegaram
ao transporte e seus recibos parciais ficam no arquivo de falha.
O ensaio também bloqueia o marcador e o texto fictício de memória
retida antes do provedor e antes do ACK local, inclusive com
`PYTHONOPTIMIZE=1`. O ACK precisa ser executado de fato e deixar o
item como enviado; as verificações e a chamada não dependem de
`assert`. Isso valida o ensaio isolado, não uma entrega real.

Pacote local atualizado para os probes de `11ca39eba6b046727bad9dd2a47faec3746989bf`,
SHA-256 `fc54c86c650330323919488e86cb586cadc20ba830179887c99f4ddfdcb678cf`. O manifesto e o
arquivo foram conferidos com executor inerte; a versão anterior foi
preservada, sem upload ou mudança no host.

### Completude e total da captura

Declare `capture.decimal_separator` (`"."` ou `","`) só após confirmar
a convenção dos valores na fonte. Aplique a mesma convenção a todos os
custos e ao total, sem separador de milhar, símbolo ou expoente. Se a
notação original for ambígua, deixe o campo nulo: o leitor não adivinha.

`complete` só é verdadeiro após cobrir todas as páginas do recorte, e
`expected_rows` é a contagem observada na origem, antes da transcrição.
Se não for possível confirmar a cobertura ou se a contagem não bater,
o leitor retorna inconclusivo. Captura completa de zero linhas continua
sem evidência da chamada. `reported_total` é opcional: só copie o total
explícito do mesmo recorte e na mesma unidade, se existir; nunca saldo
ou total da conta. Se informado e divergente do custo individual da
única linha atribuída, bloqueia a conciliação. Zero continua exigindo
custo individual explícito; o agregado não substitui esse campo.

### Retomada autorizada em 31/12/2026: modelo gratuito vigente

O controle das 00:32:51 BRT recebeu HTTP 402 na base após corrigir a
propagação do escopo de rede para a thread de DNS. A Inferway retirou a
cota diária gratuita do Qwen3.8 27B em 22/12 (changelog oficial:
https://inferway.ai/changelog). King autorizou substituir o modelo do
ensaio por `qwen/qwen4-35b-a3b-uncensored` em ambos os braços, mantendo
as revisões, o corpus, a carga e a política de custo explícito. A troca
é isolada no probe, não altera as revisões originais nem a produção.
Histórico de 19/12 permanece atribuído ao modelo antigo; recibos anteriores
não liberam o lote novo. Qualquer falta de cota, custo, modelo divergente
ou erro interrompe a execução sem nova tentativa automática.

Atualização de 31/12: o controle técnico Qwen4 entregou respostas úteis nos
dois braços. O proprietário autorizou a execução com chave free-only e a
conciliação conjunta posterior, sem criar custo individual ausente. O lote
base concluiu 28/28; a candidata interrompeu a sexta tentativa, com cinco
recibos HTTP 200 e `unusable_outbox_reply`. Sem 28 pares úteis, o C5 continua
aberto. A sexta tentativa não teve recibo; sua causa histórica não foi
comprovada. O teste do Core reproduziu o cancelamento de uma reescrita em
4 s com transporte fictício cujo retorno demorava 4,1 s. A correção mantém
uma reescrita, dentro do mesmo orçamento de tentativa, limitada a 20 s, e
registra cancelamento e casos úteis já confirmados em evidência privada de
falha. A base anterior deve ser preservada; uma retomada precisa registrar
a revisão corrigida, sem reaproveitar recibos da candidata como prova de
respostas que não foram preservadas. O aceite continua pendente de
conciliação real e avaliação humana cega; sem merge ou deploy.

Reteste real da candidata corrigida em 31/12, 02:44–02:45 BRT: controle
útil; lote interrompido em `opiniao-01` após quatro casos casuais úteis.
Sete recibos HTTP 200 com conteúdo JSON em papel assistant e finish stop,
incluindo a primeira resposta e a reescrita do caso que falhou. O log
registra `FOLLOWUP_NOT_AUTHORIZED`, confirmado antes do erro de entrega
`unusable_outbox_reply`. Não é ausência de HTTP nem novo diagnóstico de
timeout. O texto cru rejeitado não foi gravado; não presumir sua forma.
O app de ensaio foi parado e o comando original restaurado; a base 28/28
continua preservada.

Regressão local da rota real do Core/DM com transporte fictício: uma
primeira resposta só em pergunta força uma reescrita, e a segunda recebe
uma opinião íntegra com pergunta independente no final. Antes, o Core
rejeitava o turno todo; após reaplicar a recuperação de cauda já existente
à segunda resposta, conserva literalmente a opinião e não despacha uma
terceira chamada. Reescrita só em pergunta ou com uma pergunta no meio
continua rejeitada, sem ACK. O prompt da reescrita explicita o fechamento
statement e a proibição de movimentos de pergunta. Evidência de falha
registra caso, quantidade de chamadas, presença do outbox e código limitado
do Core; não guarda conteúdo de rascunho rejeitado. 125 testes locais de
privacidade/entrega do C5, admissão live e contrato C2 passaram, sem rede.
Essa regressão demonstra um defeito possível na classe observada, não
reconstitui o texto real nem garante que uma rodada nova passe. C5 aberto,
sem aceite de custo individual, avaliação humana ou autorização de release.

Reteste real 03:05 BRT, revisão `a19a8c9`: o controle da candidata em
`casual-01` recebeu um HTTP 200 (JSON, assistant, stop), porém a saída foi
rejeitada com `FOLLOWUP_NOT_AUTHORIZED`. Nenhum lote da candidata foi
iniciado nesta rodada. O controle tem uma só tentativa e não habilita a
reescrita; preserva-se esse limite e a base já concluída. A falha mostra a
mesma classe, não a redação exata; app parado, comando original restaurado.

Duas divergências adicionais reproduzidas localmente: (1) o validador
detectava convites explícitos sem pontuação de pergunta, como "Diz aí o teu
filme preferido.", mas a recuperação de cauda só reconhecia final `?`;
agora usa a mesma detecção, conservadoramente apenas solicitações explícitas
independentes no final, mantendo a afirmação original. Citação, declaração,
pergunta no meio ou sem resposta íntegra continuam sem remoção. (2) O schema
JSON de Inferway oferecia `closing=question` mesmo quando `ask_followup=false`
e não havia reflexão permitida em diálogo privado de BK; a projeção não
oferece mais esse fechamento nesse caso. As permissões de reflexão, pergunta
necessária e cenas/turnos especiais permanecem. O probe guarda somente
metadados de forma (fechamento, contagem de perguntas e de moves, presença
no último move), sem copiar o texto rejeitado. 151 testes Python focados
passaram; nada prova que a resposta real anterior tinha essa forma. Não
alterar o limite do controle ou considerar a falha como liberação do lote.
