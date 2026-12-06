# ADR-0041 — Inferway como rota social primária configurada

**Status:** ACCEPTED · **Data:** 2026-12-06

A rota Groq recusou um pedido sintético de ~31,9 KB com HTTP 413 antes de
gerar resposta. Remover instruções de expressão ou contexto causal arrisca
consistência e não é condição para avaliar outro transporte. Um pedido
sintético de 47.918 bytes, usando o schema de realização, recebeu HTTP 200
de `inferway/qwen3.8-27b-uncensored` pelo shell do Core no Northflank.

Com `AMORA_SECRET_INFERWAY_API_KEY` presente no Core, a realização social
ordenada é Inferway → Groq → Gemini. Capacidade, consentimento, privacidade,
backoff, envelope e validação local continuam valendo; a autoridade permanece
no Core (ADR-0026). Inferway recebe apenas escopos PUBLIC/PERSONAL elegíveis,
não participa de reflexão e não persiste estado do Core. O adapter usa as três
partes da projeção existente e confirma o modelo declarado; não troca o
checkpoint, permissões, identidade ou a voz dos demais adapters.

Use conta exclusivamente gratuita, sem adicionar saldo: segundo a
[documentação do Inferway](https://inferway.ai/docs), contas com fundos podem
pagar por uso. O operador pode reverter removendo a chave somente deste Core
e reiniciando a implantação. Sem a chave, seleção e overrides legados
permanecem, inclusive ADR-0036. Se houver cobrança, nova retenção de dados,
regressão de persona ou pressão de quota, desative e reavalie antes de voltar.
