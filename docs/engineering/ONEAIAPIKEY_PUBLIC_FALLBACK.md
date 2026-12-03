# OneAIAPIKey: candidato de fallback textual público

## Estado e ordem

Candidato opt-in, sem ativação automática. Só entra no router do Core se
`AMORA_SOCIAL_PRIMARY=numes`, `AMORA_ONEAIAPIKEY_PUBLIC_DIALOGUE=1` e o segredo
`AMORA_SECRET_ONEAIAPIKEY_API_KEY` estiver configurado. Na classe de diálogo público,
a ordem entre rotas elegíveis é Numes → OneAIAPIKey → Groq. O caminho de DM pessoal,
reflexão, memória, voz, visão e ferramentas permanece inalterado.

O modelo é fixo: `nvidia-deepseek-v4-1-flash:free`. Sem substituição configurável,
sem rota paga, sem retries no Core para este adaptador. O gateway pode gastar
parte da janela com retries internos. O Core rejeita troca detectável por
`X-Fallback-From` ou ID diferente na resposta e segue para outra rota elegível.

## Dados e portas operacionais

A requisição contém só o texto público atual e instruções estáticas com os nomes
dos atos permitidos. Rejeita PERSONAL/AUTH/SECRET, ausência de autorização
remota, decisões de identidade, lembretes, reflexão e iniciativa. Não envia
memória, histórico, perfis, anexos, IDs ou fatos canônicos.
`X-No-Log: true` protege o registro de prompts do gateway, não a retenção
do servidor que roda o modelo. Por isso nenhuma configuração desta entrega
desbloqueia DMs pessoais por si só. A validação do Core não registra o texto bruto.

Antes de habilitar:

1. Usar uma chave dedicada ou restrita a este ID, sem créditos pagos expostos.
   Confirmar preço zero no catálogo e saldo/custo no painel do serviço.
2. Com a flag ainda desligada, rodar `OneAIAPIKeyCognitiveProvider.probe()`
   com a chave, uma vez, de forma isolada. Verificar JSON, campo `model` exato,
   resposta esperada, status, tempo e custo zero. A função não lê o banco.
3. Testar ordem, cota/429, fallback inesperado e timeout com fixtures, e depois
   testar texto público de forma controlada. Manter desligado caso o gateway
   não permita confirmar o modelo servido, custo e política de dados.
4. Para rollback, remover/desligar apenas a flag. Sem migração ou escrita
   de configuração no banco, nenhum dado precisa ser restaurado.

Referências: [modelo NVIDIA](https://oneaiapikey.com/models/nvidia-deepseek-v4-1-flash),
[headers](https://oneaiapikey.com/docs/headers), [saída estruturada](https://oneaiapikey.com/docs/structured-output),
[retenção](https://oneaiapikey.com/docs/routing-privacy).

## Numes, preflight 2026-12-03

A chave efetiva listou o catálogo (HTTP 200), sem nenhum GLM `:free`.
O ID GLM configurado não aparece, e o seu catálogo específico de endpoints
respondeu 404. `deepseek/deepseek-v4.1-flash:free` apareceu no catálogo.
O proprietário autorizou a troca. Teste sintético com o Core em Northflank,
mesmas restrições de preço, retenção e JSON: HTTP 200 em 1,41 s. O ID
foi confirmado na nova instância do Core e passa a ser o padrão do código.
O OneAIAPIKey respondeu ao teste sintético com modelo exato, sem troca
detectada e JSON válido (HTTP 200, 1,56 s); o custo não veio no corpo.

## Piloto de DM do proprietário

Expansão opt-in independente: `AMORA_ONEAIAPIKEY_OWNER_DM=1`. Antes de qualquer
envio, o Core exige DM Discord textual, consentimento para processamento remoto,
conta do proprietário verificada e vínculo ao turno original. O grant fica só
na execução em curso, não no payload ou numa flag enviada por quem chama a API.
O direito e a lease são conferidos novamente imediatamente antes da chamada.
A fila durável não precisa ser ligada para o piloto e preserva suas próprias
verificações quando usada.

Somente o texto do turno atual é enviado, com mascaramento local de formatos
conhecidos (e-mail, telefone formatado, CPF/CNPJ formatado, URL e menção Discord).
Credenciais detectadas e confidencialidade configurada bloqueiam o envio, em
vez de tentarem adivinhar a parte sensível. Não envia histórico, anexos,
fatos canônicos, memória ou dados de ferramentas. Esses filtros não garantem
anonimato; o texto residual é visível na cadeia do provedor. Sem mascaramento
remoto e sem reidratação de placeholders na resposta.

Flag desligada por padrão. Antes de habilitar: verificar custo zero no
registro de uso, decisão do operador e uma prova controlada no Discord. Se a
rota não responder no prazo ou substituir o modelo, seguir ao próximo provedor.
O piloto não inclui grupos, voz, captura web ou mídia.
