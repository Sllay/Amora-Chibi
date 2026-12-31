# C1: referência de memória no fluxo padrão da DM

**19/12/2026 • correção: `6e4caec` sobre `d850f7b8` • aceite C1 concluído no ambiente de teste.**

A resposta estruturada mantém os IDs de memória selecionados como dado interno do Core, e a fila padrão da DM Discord grava esses IDs para a revalidação nativa. A fila durável segue inalterada.

- **Local:** fonte ativa: 1 envio simulado confirmado. Fonte arquivada após persistir e reservar a saída: 0 envios; após reabrir o SQLite: `cancelled / SELECTED_MEMORY_REVOKED`.
- **Altare descartável às 08h49 BRT:** fonte selecionada e referência gravada; arquivo pós-fila; guardião recusou; zero POST, texto ou referência entregues; cancelamento confirmado após reabrir. Recibo: `c1-default-memory-receipt-v1.json`.
- **Controle positivo real, 19/12 às 04:56:44.110 BRT:** no Altare descartável, o Core selecionou e persistiu a referência da fonte sintética ativa no fluxo padrão. O guardião permitiu a entrega: 1 POST real no bot de teste, ACK Discord `a4ea6ca211a1`, e estado `sent` após reabrir o banco. Recibo: `c1-default-memory-positive-receipt-v2.json`, com `real_posts=1`; realização sintética, zero chamadas a provedor. A trava de execução única preservou o recibo e bloqueou reenvio no reinício do host.
- **Encerramento:** app de teste parado e comando original vazio restaurado. O 429 de 18/12 ficou no histórico, sem repetição do smoke base → candidata.

O A/B local e o smoke anterior ficam registrados como evidências separadas. Sem push, merge, deploy, custo, alteração de variáveis ou produção Northflank. Próximo checkpoint do GDD após fechar o C1: Etapa 1/C2, “Um caminho de preparação, expressão e pergunta”. Não iniciar sem ordem.
