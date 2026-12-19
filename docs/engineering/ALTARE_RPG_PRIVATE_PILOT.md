# Piloto privado de RPG no app combinado do Altare

O padrão fica desligado. A imagem tem um terceiro processo opcional e
independente do Core principal e do Discord. O piloto escuta apenas em
loopback na porta 18765. Não expor essa porta, nem configurar um proxy
genérico para as rotas administrativas do laboratório.

- Runtime: `AMORA_RPG_PILOT_ENABLED=1`, a chave Inferway existente no Core
  (`AMORA_SECRET_INFERWAY_API_KEY`) e o desbloqueio Dev do dono
  (`AMORA_DEV_MASTER_KEY`). Não crie uma chave Inferway nova.
  Nunca copie segredos para issues, URLs ou logs.
- Opcional: configure `BK_PASSCODE` apenas no Core. São ao menos 6 dígitos
  ASCII (zeros à esquerda contam). Não use um código conhecido ou reutilizado.
  Na Web, cadastre seu navegador marcando a caixa ao entrar com a Master Dev.
  Depois, **Entrar com BK Passcode** em Dev concede a mesma sessão Operator
  que abre o RPG. O cadastro expira em 30 dias; trocar a Master Dev ou o PIN
  revoga cadastros e sessões emitidas pelo PIN. Em um aparelho emprestado,
  não cadastre o navegador. O PIN nunca é aceito sozinho como Bearer, no
  pareamento temporário nem no login Basic do PRISM; quando habilitado, o
  preview recebe uma sessão curta pelo botão Web apropriado.
  A tentativa sem dispositivo não entra na cota; 5 erros com dispositivo
  cadastrado bloqueiam essa via por 15 minutos, preservando a Master Dev.
- Entrada: `/web/rpg-pilot` na origem HTTPS existente. O HTML só contém a
  interface. As operações privadas exigem uma credencial Operator assinada
  pela chave Dev do proprietário. Sessões Web comuns, pareamento Operator
  padrão e tokens de serviço/admin não habilitam esse acesso.
- O gateway só aceita as rotas e métodos do painel. Não encaminha cookies,
  headers, credenciais do usuário, parâmetros de URL, memória legado ou
  ações comuns do Core. A fala obriga o modo exclusivo de continuidade.
- O processo tem SQLite próprio em `/data/amora-rpg-pilot-v1` e recebe só
  a chave Inferway existente. O piloto e o Core compartilham a cota do
  provedor, mas não compartilham memória. Não herda DSN, sessão Web, credenciais do
  Discord nem segredos da API de produção. O UID/contêiner não é uma
  fronteira de sandbox; a separação é de dados e de configuração.
- O painel guarda no navegador apenas identificadores opacos das campanhas
  do piloto (até 30), não seus textos ou chaves. Recarregue e use “Continua.”
  na campanha selecionada; “Nova campanha” abre outro histórico sem alterar
  os anteriores. Limpar dados do navegador apaga os atalhos, não o diário.
- Deixe o consentimento remoto desmarcado quando estiver só verificando
  recordação local. Use apenas cenas fictícias. A duração do turno e a
  concorrência são limitadas.
- Se o processo do piloto falhar, o Core e o Discord continuam. Não
  confunda o /ready do Core principal com a disponibilidade do piloto.
  Antes de compartilhar a URL, teste que o acesso sem credencial falha e
  que a autenticação Dev abre o painel e executa um turno sintético. Confira
  também /ready, o log do Discord e que apenas um Gateway está conectado.
- Para desligar, tire a flag e reinicie. Preserve a pasta do piloto para
  retomar mais tarde; descarte-a somente ao encerrar o ensaio e somente
  após conferir o caminho. Não altere o banco principal.
