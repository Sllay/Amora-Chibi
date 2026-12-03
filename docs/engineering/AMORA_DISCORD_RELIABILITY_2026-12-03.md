# Amora Discord — imagem, limites, figurinhas

Base: `e7223cf`. Autorização: diagnosticar, corrigir, validar e publicar em sequência; sem apagar dados, mudar memória ou ampliar autorização de mídia. CI verde não prova fidelidade visual ao vivo.

| Run | Diagnóstico e limite do escopo | Gate |
| --- | --- | --- |
| 1 — Imagem | Distinguir erro de transporte/assinatura, tamanho/formato, recusa explícita, contrato de saída e falha do provedor. Evidência anterior: MIME mismatch no worker; outro anexo chegou ao Core e obteve `INCOMING_VISION_SCHEMA_INVALID` seguido de falha do alternativo. Isso não confirma recusa. | Foto e arte neutras sintéticas; erro de leitura sem fingir que viu; recusa tipada não repassada para outro provedor; nenhum pixel, texto privado ou credencial nos logs. |
| 2 — Limites | Distinguir 413/limite de contexto, 429/cota, resposta 200 interrompida pelo limite de geração e timeout. A rota vigente é Groq com Gemini de reserva; preservar orçamento normal, detalhado e modo Cena. | Carga sintética longa, resultado completo e cada tipo de falha simulada; não exigir reenvio em caso recuperável e não cortar qualidade por padrão. |
| 3 — Figurinha | Separar chegada de metadados, recuperação dos pixels e interpretação. A rota atual só abre pixels de citação nativa elegível e não vê uma figurinha nova anexada ao pedido no mesmo evento. | Prova sintética da chegada, leitura da figurinha nativa e negações de escopo; preservação de PNG/APNG/GIF e abstinência para formato incompatível. |
