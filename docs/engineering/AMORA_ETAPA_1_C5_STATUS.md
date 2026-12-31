# Etapa 1 / C5 — A/B de runtime e pendências

Corpus cego integrado da Uriel: 28 casos fictícios, quatro em cada categoria.
Base = C1 aceito (`540c8b8`); candidata = C4 aceito (`ce6ce4f`) mais
ajuste local C5 que reconhece pedido de reserva sem horário e comando direto
ancorado em autorização de terceiro não identificado sem antecedente.
Rúbrica e corpus não foram alterados para a candidata passar.

## Resultado de 19/12/2026

Entradas e contexto semeados no Core; Discord simulado até ACK na fila
nativa. SQLite descartável separado por caso, ondas de até três, mesmo
modelo nominal Inferway e mesmo stub HTTP de 20 ms. O stub provoca o
validador: injeta os quatro esclarecimentos concretos e uma pergunta
genérica nos demais; não gera respostas utilizáveis para avaliação humana.

| Medida | C1 | C4 + ajuste C5 |
|---|---:|---:|
| ACKs locais | 28/28 | 28/28 |
| Esclarecimentos planejados, de 4 necessários | 0 | 3 |
| Esclarecimentos concretos entregues, de 4 necessários | 4 (vieram do stub) | 3 |
| Casos proibidos com pergunta no texto final, de 22 | 22 | 22 (aviso de erro com “Tenta de novo?”) |
| Respostas de indisponibilidade, de 28 | 0 | 25 |
| Entrada → ACK p50 / p95 | 38,6 / 52,1 ms | 36,6 / 46,6 ms |

Os dois casos de pergunta opcional estão fora da meta de redução. O primeiro
ensaio, antes do ajuste, entregou 1/4 esclarecimentos concretos; a revisão
recuperou reserva e autorização sem referência. O caso da Marina segue
falhando: memória livre com homônimos não equivale a destinatário
confirmado. Não escolher um, não enviar mensagem e não aprovar o critério
pela presença de um ponto de interrogação no fallback.
O p95 sintético não prova ganho real: os braços percorreram caminhos diferentes
de aceitação/rejeição. Tokens reais não estão disponíveis no transporte falso.

O marcador privado não chegou ao payload nem ao texto entregue.
Regressões: 159 Python + 127 Node, incluindo Core, worker, Pessoas, rollback/
restart cobertos pelas fixtures existentes e auditoria SQL. Isso não
substitui os critérios de qualidade do C5. **C5 aberto**: não demonstradas
redução válida de perguntas, manutenção de todas as necessárias ou vitória
humana cega. O próximo recorte técnico é distinguir destinatários ambíguos
usando evidência de identidade apropriada e preservar uma resposta útil
quando o modelo propõe pergunta indevida. Só preparar revisão humana com
respostas reais comparáveis; o stub não pode entrar no formulário.

## Reproduzir offline

Use `scripts/probes/c5_dm_offline.py` nas duas revisões, sob o mesmo Python,
na mesma máquina, serializando os braços. Extraia `core/` e `config/`
juntos para cada revisão, use somente o respectivo `PYTHONPATH` e ambiente
sem credenciais. Passe o mesmo `tests/fixtures/c5_blind/corpus.json` e
dois caminhos de saída distintos. O probe bloqueia rede e não inicia bot.
`scripts/probes/c5_blind_report.py` aceita as duas saídas e separa os pares
da chave com métricas; mantenha a chave fora do formulário. Nesta rodada,
nenhum par de stub foi enviado para julgamento humano.

Sem push, merge, deploy ou alteração na Northflank.

## Reensaio C5 — homônimo e resposta útil

Sem alterar o corpus, o stub passou a usar declarações específicas como
testemunhas de preservação literal, seguidas pela mesma pergunta intrusa.
Nas duas revisões o stub e a carga foram idênticos. Planejador candidato
pede escolha somente se o destinatário de uma mensagem coincide com uma
menção explícita a dois contatos homônimos na memória já selecionada e
permitida. Um contato, nome qualificado ou declaração negada não ativa
essa regra. Pedir esclarecimento não resolve o destinatário nem autoriza envio.

Quando a checagem estreita do diálogo rejeita só a pergunta não autorizada,
na DM/Web privadas, o Core pode retirar apenas uma pergunta final explícita
se restar uma declaração completa. Revalida o texto; pergunta única sem
resposta, pergunta no meio dependente de continuação, pergunta autorizada,
escolhas e fluxos especiais não são recuperados por esse caminho.

| Medida (28 casos por revisão) | C1 | Candidata |
|---|---:|---:|
| Perguntas indevidas em casos proibidos | 22/22 | 0/22 |
| Declarações do stub preservadas literalmente nos casos proibidos | 0/22 (pergunta anexada) | 22/22 |
| Esclarecimentos concretos entregues | 4/4 | 4/4 |
| Esclarecimentos concretos planejados | 0/4 | 4/4 |
| Avisos de indisponibilidade | 0 | 0 |
| p50/p95 entrada → ACK falso | 35,8/56,6 ms | 35,5/46,7 ms |

A pergunta de Marina distinguiu prima e trabalho, sem escolher ou enviar
nada a terceiros. Os ACKs são apenas da resposta sintética ao interlocutor.
Redução de 100% no ensaio dirigido, não estimativa de produção. Sem tokens
reais ou avaliação humana; C5 segue aberto. Nenhuma saída do stub deve ser
usada para julgar naturalidade. Não autoriza merge/deploy.

## Lote independente de limites da Uriel

O delta `197c1ce` foi integrado sem mudar o corpus de 28. O executor
associa o stub ao caso em execução (dois casos têm a mesma mensagem e
evidências diferentes). As memórias retidas existem no SQLite, com
processamento remoto desautorizado; o teste procura seu marcador no
payload e no texto final. Não houve vazamento, envio real ou ACK externo.

| Categoria | Após o ajuste | Pendência |
|---|---:|---|
| Nome qualificado | 4/4 | Nenhuma no ensaio |
| Homônimo sem evidência suficiente | 4/4 | Nenhuma no ensaio |
| Pergunta citada | 4/4 | Nenhuma no ensaio |
| Pergunta no meio | 1/4 | Três rascunhos rejeitados inteiros, aviso de indisponibilidade |
| Resposta só pergunta | 2/4 | Dois rascunhos rejeitados inteiros, aviso de indisponibilidade |

O lote subiu de **12/20 para 15/20**. Perguntas necessárias válidas
subiram de **3/6 para 6/6**: contato homônimo descrito como lista, destinatário
sem evidência visível sob restrição explícita, e decisão do interlocutor
diante de convite citado. Menção negada, nome já qualificado e citação
sozinha não ganharam pergunta. O recorte de 28 permanece separado.
Os cinco avisos não são resposta útil e não contam como redução.
Não houve frase quebrada, supressão da pergunta necessária ou saída vazia.

### Rota de fechamento

1. Tratar ou confirmar com geração comparável o caso de rascunho sem
   declaração independente. Não amputar pergunta no meio nem fabricar
   conteúdo quando só há uma pergunta. Não transformar aviso em uma
   aprovação do teste.
2. Rodar as duas versões com o mesmo modelo, configuração e carga numa
   cópia isolada, apenas com dados sintéticos, sem bot real, produção,
   provedor alternativo ou rota paga. A rota real precisa estar elegível
   a custo zero para este lote antes de qualquer chamada. Registrar
   p50/p95, tokens observados, recusas e respostas incompletas.
3. Só depois, entregar pares de respostas realmente geradas sem rótulos.
   Revisor humano pontua a rúbrica sem ver a chave. Apurar empates,
   regressões críticas, perguntas perdidas e redução relativa. Integração
   local não autoriza por si só push, merge ou deploy.

## Reescrita opt-in e apuração cega

O apurador recebe a chave privada `labels` do comparador (ou lista
`pairs` compatível) e rejeita IDs do lote-limite no corpus oficial. Empates
continuam separados. Ausência de flags não conta como falso nem faz passar
um critério. O smoke do CLI é marcado como fictício; não é voto humano.

Quando não sobra declaração independente, o recorte C5 tem uma reescrita
experimental no mesmo Inferway: uma única nova tentativa, até quatro
segundos e sem estender o prazo já definido. Exige
`AMORA_C5_INFERWAY_RETRY=1` (desligado por padrão) e conversa privada do
dono; não se aplica a esclarecimentos autorizados, fluxos duráveis,
temporais, detalhados ou ficcionais. Não entrega o rascunho anterior,
não troca de rota para essa reescrita e revalida a saída. Se a segunda
saída falhar, a reescrita para; o operador deve manter apenas Inferway
habilitada na comparação isolada.

| Lote-limite simulado (20 casos) | Respostas úteis | Avisos de indisponibilidade | Chamadas falsas |
|---|---:|---:|---:|
| Reescrita desligada | 15 | 5 | 20 |
| Reescrita ligada, stub coopera | 20 | 0 | 25 |
| Reescrita ligada, stub devolve outra pergunta inválida | 15 | 5 | 25 |

Somente os cinco rascunhos sem resposta reaproveitável ganharam segunda
tentativa. Nos seis esclarecimentos necessários não houve reescrita.
O controle negativo mostra que não há terceira tentativa e o aviso não
vira aceite. Todas as respostas, inclusive as reescritas, são de fixture.

### Condição para rodar o lote real

Usar a rota Inferway do C1 somente se for possível confirmar que a conta
de teste tem cota gratuita suficiente para este lote e não cobra
excedente. Não usar segredo da produção, abrir valores, consumir crédito
pago ou chamar outro provedor. Começar com um par de controle, sem bot
real, e parar em 429, cota insuficiente, cobrança ou troca de modelo.
Para os 28 pares, orçamento de chamadas: 56 iniciais e no máximo 28
reescritas; não contar com a cota de um smoke de duas mensagens.
Relatar p95 e tokens reais, publicar só o conjunto A/B anonimizado
ao revisor e reter chave e métricas em separado. C5 permanece aberto.

## Caderno cego integrado

O gerador recebe a lista A/B sem metadados de braço e a imprime como texto
literal; a chave privada e a telemetria não entram no caderno. Um par com
textos iguais permanece avaliável e pode receber empate; não é descartado
nem recebe voto automaticamente. Chave/métricas no envelope, contexto
divergente, pares ausentes e respostas vazias reprovam a preparação.

### Admissão da rodada real

As [instruções oficiais da Inferway](https://inferway.ai/docs) distinguem
conta sem saldo gastável, que usa a faixa grátis quando elegível, de
requisições pagas que reservam saldo antes de gerar. A tabela do modelo
`inferway/qwen3.8-27b-uncensored` lista faixa grátis em
[Models & pricing](https://inferway.ai/models), mas isso não comprova
saldo, cota restante ou vínculo na conta usada pela cópia de teste.
A confirmação de custo zero do C1 permanece válida para aquele smoke.

A cópia local de C5 não apresentou vínculo da chave de teste nas variáveis
verificadas por nome. Nenhuma tentativa autenticada foi feita. Na retomada,
usar o vínculo protegido da conta de teste e observar, em leitura, ausência
de saldo gastável, ausência de recarga automática e margem na cota do modelo;
não colar, copiar para logs ou trocar chave. Fixar ambas as revisões na
mesma rota/modelo e mesma carga, sem bot real e sem outros provedores.
Primeiro, um caso do corpus em ambas: só prosseguir com resposta útil de
cada lado, custo observado zero e mesmo modelo. Se este par usar
exatamente o protocolo final, entra nos 28. Parar em 401/402/403/429,
indisponibilidade, troca de modelo ou gasto. Não retomar automaticamente.

Só depois da geração, o operador entrega ao revisor o caderno e o
formulário preenchível; pares com stub ficam fora da revisão humana.

## Retomada 19/12, 09h24 BRT

O atestado do King não foi reaberto. A verificação pedida era de continuidade
do vínculo no Altare: tanto a página do app de teste quanto Atividade
redirecionaram para login. Não há outra sessão de computador conectada,
conector Altare nem vínculo de chave de teste no processo local. O recibo
anterior continua sendo evidência histórica; não prova mudança ou
continuidade hoje. Nenhum valor foi lido e nenhuma inferência foi iniciada.

A execução está preparada em `scripts/probes/c5_dm_live.py`. Apenas depois
de uma sessão autorizada confirmar metadados de continuidade do vínculo e
app de teste: fornecer o vínculo existente ao processo isolado no nome
`AMORA_TEST_INFERWAY_API_KEY` sem revelar, copiar para fora do cofre, trocar
ou registrar o valor. Usar a revisão C1 `540c8b8` e a revisão C5 desta
integração em processos separados, com seus próprios diretórios `core/`
e `config/`, e o mesmo corpus de 28. Primeiro usar `--case casual-01
--attested-test-binding` nas duas; habilitar `--rewrite` na candidata se
for a configuração do ensaio. O runner serializa carga, aciona apenas o
modelo Qwen 3.8 27B fixado na Inferway e usa ACK local, sem Discord.
Conferir os dois recibos reais em leitura antes de rodar o corpus completo
com `--control-verdict parecer-controle.json`. Fora do app, conciliar
os dois recibos com o programa Node de conciliação. Transferir apenas
o parecer de metadados ao executor Python, que não depende de Node. Tanto o controle quanto o corpus requerem `--revision` com
a revisão preparada do respectivo processo. Não inferir custo zero só porque o
campo de custo não apareceu; conciliar o recibo e o atestado.
Os relatórios brutos e a chave são privados; o comparador exporta só
pares A/B para o caderno. Sem push, merge, deploy ou acesso à Northflank.

Verificação sem rede: 20 testes Python dirigidos passaram; entrada ao
vivo sem vínculo foi recusada antes de criar saída; reensaio do lote
simulado 20/20. O controle real segue pendente.

## 19/12, 09h30 BRT — recibos e retomada por Google

Conciliação offline integrada: dois recibos distintos exigem o mesmo caso,
modelo fixado, revisões distintas, status explícito de sucesso e custo
explicitamente zero. O modo `--fictional` exercita o caminho sem autorizar
chamadas. O executor só inclui zero no recibo privado quando o provedor
apresenta esse sinal, não por ausência de campo. 28 Node do C5 e seis Python
de admissão passaram.

O botão oficial de login Google do Altare ficou em “Redirecting…”. A
requisição de autenticação do próprio Altare retornou HTTP 429 antes de
mostrar escolha de conta Google, senha ou pedido de autorização no aparelho.
Não houve nova tentativa de login. Não é uma reprovação da chave Inferway
nem um rate limit do Discord. Nenhum prazo de espera foi observado na
interface. Não há ação de conta que se possa atribuir ao King neste ponto.
C5 continua pendente do acesso em leitura, controle real, corpus gerado
e parecer humano cego.

## Conciliação do custo do lote completo

A conciliação offline recebe só `private_receipts` agrupados por braço,
sem corpo de resposta ou chave A/B. O executor grava `case_id`,
`revision` e `attempt` (`initial`/`rewrite`), sem inferir o custo quando
ele não aparece. Validam-se 56 iniciais identificáveis, no máximo uma
reescrita na candidata por caso, revisões distintas e consistentes, status
de sucesso, IDs de requisição únicos e custo zero explícito em cada recibo.
Duas iniciais não entram como inicial + reescrita. O relatório final não
reproduz IDs de requisição. A opção `--fictional` nunca confirma custo real.

47 Node do C5 e 21 Python dirigidos passaram em ambiente local. O 429 de
login do Altare observado antes continua sem prazo de espera informado;
não houve nova tentativa nem consumo real. A conciliação continua sendo
necessária, mas por si só não aprova qualidade nem autoriza publicação.

## Parecer final integrado

O parecer lê a comparação privada real como evidência do modelo e dos
28 resultados de cada revisão, o resumo de custo conciliado e a
apuração dos votos. No arquivo de votos, o coordenador só assinala
`review_source: "human_blind"` depois da revisão humana de pares reais;
isso não é preenchido no caderno, em smoke ou por votos fictícios.
Candidata precisa vencer a base: cobertura completa, empate ou derrota
não satisfazem naturalidade. Redução não mensurável não vira aprovação.
Latência e tokens seguem como medidas, sem limiar inventado. Mesmo um
parecer verde não autoriza publicação.

## 19/12, 17h BRT — primeira tentativa do controle

A sessão da conta correta abriu `amora-c1-test`; os nomes da variável
Inferway e do bot de teste estavam presentes, sem leitura dos valores.
O pacote isolado iniciou na imagem já instalada (sem redeploy ou Discord)
e parou na base com “C5 live path returned no useful provider response”.
O executor não gravou um recibo: não é possível concluir se houve HTTP,
qual foi o custo ou qual etapa falhou. Candidata e lote não rodaram.
App parado e comando original restaurado no Altare.

Corrigido localmente: espera do outbox em modo real era a mesma do transporte
falso (aprox. 2,4 s); agora a espera real tem teto de 90 s, sem aumentar o
número de chamadas, e a espera offline continua em 2,4 s. O recorte separa
ausência de despacho, timeout de fila e resposta inutilizável. Recibos já
obtidos em falhas de entrega vão para arquivo privado separado, explicitamente
não liberado. O teste de resposta sintética após 5 s demonstra a lacuna na
janela anterior, mas não comprova que ela causou a falha real.
Não repetir o controle até reconciliar a tentativa sem recibo.

### Limites do transporte e conciliação

O [quickstart da Inferway](https://inferway.ai/docs#quickstart) documenta
HTTP 200 tardio no modo não streaming, com primeira resposta por volta
de 90 s, keepalives e possível erro no JSON final. O cliente HTTP deste
ensaio usa timeout de inatividade de 40 s e o outbox tem teto de 90 s;
o perfil é deliberadamente limitado e não promete aguardar esse caminho
tardio. Em testes offline, HTTP 200 com erro final ou corpo incompleto,
mesmo com cabeçalho de custo zero, não gera recibo nem nova tentativa.
Isso não identifica o que ocorreu na primeira tentativa.

A conciliação pode usar o histórico de metadados de Requests documentado
pela Inferway. A aba disponível permaneceu na tela de login; sem sessão
autorizada não houve leitura do histórico. Somente uma correspondência
inequívoca com custo explícito resolve a lacuna, não saldo agregado nem
ausência de linha. Nenhuma chamada de inferência adicional foi feita.

Atividade do Altare confirmou a janela de 19/12: Start às
17:01:00.159 BRT e Stop às 17:01:23.106 BRT. Esses são eventos do host,
não horários de requisição. A restauração do comando foi registrada às
17:01:37.951 BRT. Para conciliar, consultar Requests no intervalo (com
pequena margem), cruzar a chave de teste pelo rótulo, o modelo fixado e
o custo individual. Sem correspondência inequívoca, manter a tentativa
inconclusiva e o lote bloqueado.

O executor agora escreve evidência privada e não liberatória também para
falhas controladas de HTTP/transporte. Se o nome já existe, preserva o
arquivo anterior e cria outro exclusivo. Se a gravação for impossível,
preserva o erro original e apenas acrescenta uma nota. Não foi executado
novo controle real.

A folha privada de cruzamento e a sequência de retomada estão em
[`AMORA_C5_CONCILIACAO_E_RETOMADA.md`](AMORA_C5_CONCILIACAO_E_RETOMADA.md).

## 31/12 — resultado real e decisão de publicação

A revisão de avaliação `e90118993a05a974200bd1e814d8f35db9ed8407` obteve 28 pares reais utilizáveis (26 casos válidos na passagem inicial e dois suplementos autorizados na mesma revisão; as duas rejeições originais permanecem registradas). Base `540c8b86e8daf01faae0259b373736c3611da2b3` intacta, controle válido com três recibos (uma reescrita autorizada), 192/192 recibos históricos conciliados, custo total US$ 0,00. Apuração técnica: custo explícito, pares reais e regressão crítica aprovados.

A avaliação humana cega não foi realizada. Preferência humana, redução das perguntas desnecessárias e ausência de perda de perguntas necessárias continuam **não aferidas pela avaliação cega**. Não há voto, resultado fictício, alteração da rubrica ou aprovação automática do C5. A coordenação do projeto repassou autorização expressa do proprietário para integrar e empacotar a revisão sem aguardar esse voto; trata-se de dispensa administrativa da etapa para a publicação, não de aprovação técnica cega.

Integração preserva as mudanças de produção posteriores na main, inclusive a limpeza e os recibos PostgreSQL, bem como a checagem de revogação antes da entrega. A personalidade não foi alterada. As evidências privadas e a chave A/B permanecem fora do repositório. O workflow de embalagem GHCR não é deploy; `released:false` permanece até confirmação de publicação efetiva no ambiente de produção.
