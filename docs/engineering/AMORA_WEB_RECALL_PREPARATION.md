# Preparação de recall e intenção de cena na Web

O chat Web comum usa um bloco curto `web_turn_preparation` no system do
adaptador. O literal atual continua no último user. Pedidos reconhecidos de
recall não enviam o histórico bruto ou a âncora ao modelo. Os outros turnos
continuam com o histórico e os papéis existentes. O realizador recebe uma
tarefa delimitada e escolhe suas palavras no frame normal.

| Pedido | Preparação do Core |
| --- | --- |
| Decisão vaga | Sem vínculo único, pedir assunto ou data. Uma declaração anterior de decisão, segura e no mesmo escopo, pode apontar para a chave canônica da decisão vigente. O histórico datado continua no fluxo próprio. |
| Nome ambíguo | Se os candidatos reconhecidos estiverem autorizados, enviar tipos como distinguidores. Para dados locais ou ausentes, usar a mesma intenção neutra, sem texto, tipos, quantidade, datas ou IDs. |
| Nome qualificado | Exigir nome e tipo explícitos no relato do proprietário antes da projeção. Um relato autorizado e único vai no system como dado atribuído. |
| Pessoa vaga | Exigir vínculo explícito de pessoa. Tipos desconhecidos, ausência de vínculo e mais de um vínculo pedem pista mínima. |
| Cena com laboratório indisponível | Indicar que a superfície atual é chat comum e que não há cena ativa. Um pedido genérico de continuar segue no chat. A rota exclusiva continua indisponível com flags desligadas. O laboratório existente usa seu contrato narrativo próprio. |

O vínculo de sessão usa somente entradas anteriores da mesma sessão e do
mesmo autor/destinatário. Para essa vinculação, o servidor marca as entradas
Web de administrador em loopback. Uma sessão fornecida pelo cliente sem esse
escopo não autoriza remontar o referente. O Core descarta marcas de âncora
enviadas pelo cliente. A busca pelo nome usa o ranking canônico em modo de
leitura, com correspondência de termos e filtro de consentimento remoto.
Esta preparação limita o resultado a oito candidatos e a um relato direto,
vigente, do proprietário, sem ascendência derivada e sujeito aos controles
de divulgação. A gramática cobre declarações diretas reconhecíveis de
parentesco/contato, jogo, cachorro e decisão versionada. Ela pode pedir
esclarecimento em formulações diferentes ou com evidência incompleta.

O caminho local existente continua consultando as fontes permitidas. Nenhuma
flag mudou de valor inicial. Não há chamada extra de interpretação ou
tentativa de usar provedor de texto para completar memória somente local.

## Ensaios

`tests/test_web_recall_preparation.py` usa ASGI, armazenamento real
descartável e o adaptador Inferway com `MockTransport`. A suíte verifica
consentimento na gravação, tipo, sessão, autoria, versões, ausência de
conteúdo privado no wire e saídas distintas fornecidas pela fixture.
`tests/test_continuity_web_advanced.py` e `tests/eval_continuity_browser.py`
exercitam o contrato narrativo do laboratório com frame válido.

`tests/eval_memory_scenes.py` continua sendo a série histórica. Rodar sem
flags mantém 15/20. As quatro checagens que esperam a projeção remota de
fontes locais e a checagem de RP especializado com flags desligadas seguem
registradas individualmente. O replay compacto estrito mede seu contrato
separado. Nenhum dos ensaios avalia qualidade de prosa de um modelo real.
