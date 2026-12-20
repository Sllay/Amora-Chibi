# C5 — captura de Requests em uma página

**Pré-condição:** sessão já autorizada e liberação para leitura. Não iniciar
login, não chamar inferência, não acessar Keys/Billing nem abrir valores.
O único alvo é a tentativa da base de 19/12/2026. Esta sequência não afirma
quais filtros a interface oferece: use os disponíveis e aplique os restantes
por leitura local, na mesma ordem.

1. **Data e fuso.** Abra Requests. Confirme o fuso exibido e filtre a data
   **19/12/2026**. Use o horário de **início/criação** de cada pedido.
2. **Janela.** Filtre **17:01:00–17:01:23 BRT** (20:01:00–20:01:23 UTC).
   Limites do host: 17:01:00.159 a 17:01:23.106 BRT. Se a tela só mostra
   minuto ou segundo, amplie apenas a visualização para inspecionar candidatos;
   sem precisão suficiente nas bordas, não atribua (por exemplo, 17:01:23
   sem frações não prova que a requisição começou até 17:01:23.106). Não use o horário de fim
   para encaixar uma linha.
3. **Chave, modelo e ID, nessa ordem.** Cruze o rótulo/ID não secreto da
   chave de teste atestada e depois `inferway/qwen3.8-27b-uncensored`.
   Inspecione Request ID e possíveis duplicatas só depois. Não selecione
   pelo custo. A base fazia no máximo uma inicial, sem reescrita, e não
   deixou Request ID local. Uma única linha parecida ainda não prova autoria.
4. **Transcrição sanitizada.** Na folha privada, anote início/fuso, estado
   final, custo individual com precisão e unidade da fonte, e evidência
   de atribuição. Marque `cost_exact: true` só se a fonte confirmar o valor
   exato daquela requisição. Use `false` se a exibição for arredondada e
   `null` se não der para confirmar; um `0,00` apenas visual não prova zero.
   Declare `capture.decimal_separator` como `"."` ou `","` só depois de
   confirmar a convenção na fonte. Transcreva custo e total em uma única
   convenção, sem agrupamento de milhares: por exemplo, `1234,56`, não
   `1.234,56`. Se não der para distinguir milhar de decimal, deixe a
   convenção nula e não atribua custo. Preencha a origem e os horários no bloco `capture`,
   sem anexar o export bruto. O leitor aceita apenas JSON UTF-8 de até 64 KiB;
   entrada ilegível ou acima desse limite fica inconclusiva. Não trunque a
   folha para caber. Percorra todas as páginas do recorte; só marque
   `complete: true` sem lacuna, e declare `expected_rows` contado na fonte,
   antes de transcrever. Sem uma contagem confiável, deixe nulo. Pseudonimize a chave como `KEY-1` e o ID como `REQ-1`;
   use o mesmo pseudônimo na mesma entidade. Não grave token, nome, e-mail,
   IDs brutos, saldo, payload, resposta nem captura de tela sem mascarar.
   Só preencha `attributed_request_ref` depois de atribuição inequívoca.

**Decisão.** Uma chamada atribuída, custo final explícito em zero →
concilie **só o custo histórico**. Custo positivo inequívoco →
registre valor/unidade e **pare**; não arredonde para zero. Sem linha,
custo ausente/pendente, atribuição incerta, janela/chave/modelo divergente ou
duplicata (mesmo idêntica após normalização) → **inconclusivo**.
Volte à origem para confirmar a linha única; não descarte cópias só
para fazer a captura passar. IDs brutos e o cruzamento ficam fora do chat
e do arquivo sanitizado. Nenhuma decisão destas libera os 28 pares.
Depois da conciliação, qualquer novo controle ainda exige liberação.

**Teste local da folha.** A cópia vazia do template dá inconclusivo. O
exemplo abaixo é fictício e tem atribuição apenas para exercitar o leitor:

```json
{"capture":{"source":"requests_manual","captured_at":"19/12/2026 20:02:00 UTC","window_start":"2026-12-19T20:01:00.159Z","window_stop":"2026-12-19T20:01:23.106Z","cost_unit":"USD","decimal_separator":",","complete":true,"expected_rows":1,"reported_total":"0,0000"},"test_binding_ref":"KEY-1","attributed_request_ref":"REQ-1","rows":[{"request_ref":"REQ-1","binding_ref":"KEY-1","model":"inferway/qwen3.8-27b-uncensored","started_at":"19/12/2026 17:01:12,500 BRT","final":true,"cost_exact":true,"cost":"0,0000","unit":"USD"}]}
```

Os dois retornam `released: false`. Veja
[`AMORA_C5_CONCILIACAO_E_RETOMADA.md`](AMORA_C5_CONCILIACAO_E_RETOMADA.md)
para o template e o comando Python.
