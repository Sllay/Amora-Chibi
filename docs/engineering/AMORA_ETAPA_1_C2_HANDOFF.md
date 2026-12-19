# Amora • Etapa 1 / C2 • contexto sob demanda

Base funcional: C1 local `540c8b8`. As duas frentes usam o contrato existente entre contexto, plano e realização; não criam pipeline paralelo, não alteram schemas nem introduzem dependência externa.

## Ciel: preparação e seleção de contexto
- Código reservado: `core/amora/cognition/context.py`, `core/amora/memory/context_selection.py`; testes novos `tests/test_c2_context_on_demand.py`.
- DM casual/independente: histórico curto, sem memória temática arbitrária. Continuação com referência: recuperar o mínimo útil; memória explícita, ações e voz mantêm as rotas próprias.
- A/B de evidências e tamanho; preserve autoria, perspectiva, consentimento, ordem das evidências elegíveis e referências internas usadas no gate pós-fila. Nada de ligar a fila de recall por padrão.
- Ciel também mantém este handoff e faz a validação integrada quando receber a outra branch.

## Uriel: decisão social e realização entregue
- Código reservado: `core/amora/cognition/dialogue.py`, `realization.py`, `structured_runtime.py` (mesmo diretório); testes novos `tests/test_c2_dialogue_delivery.py`. Não editar arquivos da Ciel; se precisar de contrato novo, mandar a necessidade antes de editar.
- Perguntar quando falta informação importante, há risco concreto ou decisão do King. Preservar resposta/opinião, piada, reparo e afeto quando não precisam de pergunta. Curiosidade decai; só é satisfeita por resposta pertinente (relógio simulado).
- A/B com os 15 casos sem necessidade e 3 com lacuna; avaliar o texto inteiro, inclusive pergunta embutida/separada e citação com interrogação. Não ligar o validador global às cegas nem usar regra de pontuação. Preservar o mecanismo de referência pós-fila em `structured_runtime.py`.
- Devolver branch de revisão ou patch Git com SHA-base, resultado, testes e limites; sem merge/deploy.

## Fechamento
Ciel integra primeiro em branch de trabalho e confere as duas frentes no percurso padrão da DM, com transporte falso; paridade da persona, contexto e referências preservadas, rotas especializadas intactas. Os testes locais não certificam qualidade com provedor real. Northflank intocada, custo zero. Não iniciar C3 antes do checkpoint C2 estar registrado.

## Checkpoint de preparação • 19/12/2026
No fluxo ordinário da DM Discord, uma fonte temática alheia deixou de viajar como complemento. Contexto social avulso leva no máximo quatro registros recentes; demais turnos preservam a janela causal e podem recuperar histórico correspondente. A seleção continua depois dos gates existentes. Fora da DM ordinária e no recall explícito, o comportamento anterior não mudou.

A base falhava em dois dos cinco casos novos (complemento alheio e saudação endereçada sem janela curta). Com o ajuste, os cinco passaram. Regressão focada: 110 passaram, 67 cenários parametrizados foram pulados na configuração local. Controle separado pela API padrão com transporte falso: fonte ativa produziu um envio simulado e reabriu como enviado; revogação pós-fila bloqueou o envio e reabriu cancelada. Nada medido em Discord, provedor ou produção nesta etapa. C2 segue aberto até a frente da Uriel e a integração.

## Aceite integrado • 19/12/2026
Integração na árvore completa, transporte e provedor sintéticos. Antes da fiação final (b775d2d), perguntas não autorizadas em meio à frase ou em move próprio chegavam à fila padrão (2/2). Depois, ambas foram rejeitadas antes da fila, preservando o fallback local; citação interrogativa e resposta sem pergunta passaram intactas. Uma pergunta necessária válida chegou à fila com ACK simulado; o texto que omitia a pergunta foi rejeitado. Seis cenários integrados, 214 testes focados passaram, 67 pulados na configuração local. Agenda explícita segue pela rota local especializada, não pelo provedor. Não certifica linguagem arbitrária ou provedor real.

A validação da pergunta agora roda no caminho estruturado da DM Discord ordinária mesmo quando o filtro semântico global está desligado; não foi ligado o filtro global. Os limites de recuperação do C1 permanecem: fonte ativa produziu 1 POST falso e reabriu enviada; revogação após enfileirar bloqueou o POST e reabriu cancelada. C2 fechado em branch de trabalho, sem publicar, sem tocar Northflank.
