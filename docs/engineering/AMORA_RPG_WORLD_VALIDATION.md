# Mesa do RPG: aceite do mundo e da continuação

**Base:** PR #460 (`c78c418f842b53a8c24055a1d4ec537c11c92052`).
**Destino:** branch de validação. Não fazer merge, publicar imagem no Altare,
reiniciar a mesa de produção nem alterar flags, segredos ou memória real.

## O que testar na mesa

1. **Criar a campanha e orientar a cena.** Escolher a cidade predefinida ou
   começar do zero. Escrever uma situação cotidiana, sem terror: King
   chega para jantar e Amora prepara a mesa. Avançar bastante no manual e
   mudar a ação (eles passam a preparar um piquenique). Usar **Continuar
   com o elenco** e então **Rodar automático**. O primeiro desenvolvimento
   parte do piquenique, não da chegada antiga. Rodadas seguintes mudam algo
   da situação sem só trocar as palavras. Nenhuma toma a decisão do King
   enquanto ele estiver em controle manual.
2. **Alterar o elenco e o lugar.** Adicionar um personagem local e levar
   Lucas para outra cena. O elenco local não tem turno nem recebe lembranças
   que não presenciou. Lucas leva a própria história e pode conversar
   com Júlia, Amora e Lucia. Alterar para uma cena na floresta e verificar
   se os cards/fundo mudam com a seleção. Voltar à casa e conferir que a
   crônica segue ordenada e separada por cena sem perder o registro anterior.
3. **Verificar ritmo e controles.** Abrir em tela pequena, observar a
   sequência de destaque de fala/ação/narração em novos balões. Trocar de cena
   ou pausar durante a sequência. Com a preferência de movimento reduzido do
   sistema ligada, a mensagem completa deve aparecer sem animação obrigatória.
4. **Baixar o histórico (JSON).** Baixar na campanha selecionada e conferir
   seu identificador e a ordem das falas. O arquivo contém a crônica de toda
   essa campanha, não só a cauda de 180 turnos da tela. Não é um backup da
   memória canônica, não contém fichas privadas, referências importadas
   automaticamente, chaves, consentimentos, prompts ou outras campanhas.
   Se uma fala da própria crônica contém informação pessoal digitada
   intencionalmente, ela faz parte do arquivo: revise o JSON antes de enviar.

A mesa segue em RAM: exclusão, expiração (8 h sem uso) ou reinício tornam a
campanha inacessível. O JSON é uma cópia para leitura/diagnóstico, não um
importador. O histórico tem limite de **2.000 registros ou 512 KiB de texto**;
na capacidade, a mesa pede que você baixe o arquivo e inicie outra campanha
em vez de remover o começo em silêncio. O limite pondera o máximo de uma
rodada automática antes de chamar o modelo.

## Gate

Validar no gateway dono-only e no navegador com uma campanha fictícia.
Separar evidência do software (modelo simulado) de preferência/consistência
do modelo real (um teste prolongado em ambiente isolado). Retomar o teste ao
vivo com o King só depois de ele revisar a branch e autorizar a promoção.

## Evidência local desta rodada

- Origem da volta à abertura: a mesa enviava a primeira premissa como
  âncora mesmo depois de nova direção manual. Agora o Core usa a última
  direção humana da cena ativa, o trecho cronológico atual e memórias
  separadas, limitadas ao que cada ator presenciou. A janela de exibição
  também é por cena ativa; os registros antigos não somem ao visitar
  uma cena que teve menos turnos.
- O prompt do narrador sugeria sinais, ruídos e mudanças de luz. A nova
  instrução pede consequência observável, de acordo com o gênero escolhido
  e sem controlar o elenco. A validação local rejeita eco detectável e
  sobrenatural sem base, tenta uma alternativa dentro do prazo da rodada
  e não grava a resposta inválida. Não é uma promessa de detectar todo
  tipo de paráfrase ou garantir a qualidade criativa do provedor.
- 214 testes de RPG/continuidade passaram, dez cenários opcionais ficaram
  fora (serviços de laboratório não habilitados). Chromium simulou a fila
  visual, o movimento reduzido, a troca de cena e o download. O ensaio com
  gateway e dois Cores locais verificou isolamento, mapa, perspectiva,
  narrador e exportação; o transporte do modelo foi simulado. Não houve
  chamada externa, teste em iPhone físico nem execução em produção.
- Avatares fictícios e 21 fundos SVG locais. O mapa e as fichas são da
  campanha e os deslocamentos são explícitos pela mesa, não ações de
  personagens forçadas pelo narrador. Sem simulação de cenas fora de foco.
- O arquivo da crônica contém todos os turnos aceitos enquanto a campanha
  estiver viva, e não contém o recorte do prompt ou dados privados da ficha.
