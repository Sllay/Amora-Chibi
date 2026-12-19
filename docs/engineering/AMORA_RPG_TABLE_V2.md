# Mesa privada do RPG da Amora

A mesa nova usa **/web/rpg-table**, no mesmo piloto privado do Altare.
O fluxo anterior **/web/rpg-pilot** continua disponível e não migra
campanhas automaticamente. A mesa exige sessão assinada pela Master Dev ou
uma sessão emitida pelo BK Passcode de um navegador cadastrado. Pareamento
comum e tokens administrativos externos não abrem o gateway do piloto.

## Jogar

1. Criar a mesa pelo card. O Core gera os IDs; não há UUID para digitar.
2. Adicionar as fichas de Amora, King ou um personagem novo. Ficha é edição
   explícita do dono (nome, história, objetivo, controle, localização). Os
   modelos da Amora e do King podem mostrar um resumo do perfil em leitura.
   Esse resumo não entra no prompt automaticamente.
3. Escrever como **Mestre** para orientar o mundo; escolher um personagem
   para escrever por ele. As falas do mestre ficam à direita e as dos
   personagens à esquerda, mesmo quando o dono digitou por um personagem.
4. Exemplo de direção: “A casa fica um pouco longe do trabalho. Tem uma
   floresta perto de casa.” A mesa registra duas relações, sem inventar
   uma distância numérica. Depois, consulte/edite locais e ligações nos
   cards. Negação/hipótese não cria mapa. Uma relação textual em conflito
   não substitui silenciosamente a existente.
5. Ligar **Autorização remota** para os atores de IA. O mestre guia a
   cena, o Core cuida da ordem, e cada chamada recebe a perspectiva de um
   único personagem. Não sintetiza ações do mestre ou de personagens
   humanos. Quando a direção vem de uma personagem localizada, a rodada
   só chama atores da mesma localização. O mapa compartilhado é passado
   ao ator de forma estruturada e limitado ao entorno quando há local.
   Se a resposta não passar na validação de formato ou perspectiva, o
   mesmo provedor pode refazer a saída uma vez, no mesmo prazo. A saída
   rejeitada não é reaproveitada nem gravada. Se falhar de novo, a mesa
   identifica o personagem e separa o aviso dos registros que foram salvos,
   incluindo a direção do mestre e as falas válidas dos demais atores.
   **Continuar com o elenco** pede um movimento novo sem inventar uma fala
   do mestre: o narrador primeiro cria um desenvolvimento externo coerente
   com a premissa e as últimas jogadas, depois o elenco responde. Ele não
   controla personagens e não altera fichas, locais ou ligações do mapa.
   **Rodar automático** faz o mesmo em rodadas limitadas. O cartão de King
   começa em controle humano; o dono pode salvar como automático. Fichas
   sem local compartilham o palco, não enxergam falas de outros locais
   definidos. A mesa filtra repetições do próprio personagem. Se só houver repetição, tenta gerar uma
   continuação uma vez; se ainda repetir, avisa sem duplicar a crônica.
6. A consulta de referências pré-visualiza apenas memórias públicas
   elegíveis do dono, de forma somente leitura. Nada vai ao provedor
   automaticamente; o dono escolhe se transforma uma referência em
   material fictício da campanha. Não há busca de DMs privadas.

## Limites e segurança

- O Core de produção encaminha apenas rotas autorizadas. O processo filho
  isolado usa o mesmo Inferway que o piloto e não recebe tokens Dev,
  credenciais do Discord, DSN de produção nem os arquivos pessoais.
- A mesa tem memória **temporária** em RAM no filho: dura até 8h sem uso,
  exclusão ou reinício, o que ocorrer primeiro. Não grava cenas no banco
  principal nem na memória do Discord. O piloto legado continua com seu
  diário separado. Não há promessa de restauro após redeploy para a mesa.
- Até dois atores por rodada no servidor; o automático no navegador para
  ao pausar, trocar de mesa, encontrar um erro ou atingir seu limite. Não
  roda indefinidamente em segundo plano nem sem consentimento.
- Escopo por ator: direção do mestre, turnos dele mesmo e dos personagens
  no mesmo local. Citações e controles de outros personagens não viram
  instruções executáveis. Mapa e ficha são validados independentemente.
- Primeiro valide com provedor simulado; depois compare só com um teste
  de cena fictícia do dono. Não interprete um HTTP 200 sem fala como
  sucesso do provedor.


## Diagnóstico de rodadas incompletas

- **Direção manual** veio da entrada do mestre. **Narração automática** veio
  do narrador e não pode atribuir ações a quem joga.
- Em rodada automática com progresso parcial, a crônica guarda só os turnos
  válidos. O aviso identifica quem não jogou, e a mesa não dispara novas
  rodadas automaticamente após falha. Se houver dois atores, a ordem alterna.
- O provedor tem até 7,5 s para o mestre e 8,5 s por ator (incluindo eventual
  correção do ator). O gateway da rota de turno usa 29 s; outras rotas mantêm
  o prazo anterior. Logs indicam etapa, resultado, tentativas e tempo, sem
  enviar ao log conteúdo da campanha, nomes ou credenciais.
