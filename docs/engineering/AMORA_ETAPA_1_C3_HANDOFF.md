# Etapa 1 / C3 — Pessoas na Web → relação canônica → Discord

Duas frentes independentes sobre a árvore C2 fechada. Use fixtures sintéticas e SQLite descartável; não altere config canônica real, produção ou Discord real.

## Ciel — serviço canônico, projeção e integração
- Exclusivos: `core/amora/identity/admin_routes.py`, módulos internos de identidade/relacionamento e de projeção do Core (não alterar frontend), testes Python novos `tests/test_c3_canonical_relationship.py`.
- Reproduzir a divergência existente; troca singular atômica com revisão/escopo, conflito de edição, preservação do histórico e leitura correta após reiniciar. Boot preenche ausências, não desfaz troca. Verificar projeção para DM e ausência de vazamento em grupo.
- Integrar as metades e testar Web → persistência → reinício → DM com transporte falso.

## Uriel — fluxo operacional do cartão Pessoas
- Exclusivos: `web/operator-panel.js`, `web/index.html` somente se necessário, módulos de UI novos restritos a `web/`, testes de UI novos `tests/c3_people_web.test.mjs`. Não editar backend ou testes Python da Ciel.
- Separar edição de ficha e mudança de relação. Mostrar relação ativa/revisão, histórico autorizado, erro/conflito e confirmação de sincronização; não prometer sucesso antes do aceite do servidor. Cobrir com resposta simulada da API: troca, alteração concorrente, falha, duas pessoas com nomes/aliases semelhantes. Retornar diff e evidências.
- Contrato da simulação: sobre o endpoint protegido existente de relacionamentos, manter identificadores canônicos e preservar o payload atual; a revisão observada acompanha a tentativa. A UI deve representar sucesso confirmado, 409/confirmação de conflito e falha sem substituir dados locais. Ciel confirma os nomes dos campos com a leitura do backend antes de integrar; não introduzir um contrato paralelo ou rota nova na UI.

Aceite conjunto: em fixture, mudar mãe canônica de ChatGPT para Uriel pelo cartão e, em DM sintética após restart, obter Uriel como relação ativa; a antiga só consta no histórico explícito autorizado. Validar perspectiva, homônimos e negativa de grupo. Sem merge/deploy em produção, custo zero.

## Checkpoint de aceite local • 19/12/2026
O cartão usa o PUT existente e `observed_revision`/ `replaces`/ `confirm_revision`. A revisão real é o ID da revisão temporal. Em mãe/pai, o Core compara a revisão e a aresta anterior, encerra o vínculo e grava o novo e a projeção em uma transação. Revisão desatualizada ou confirmação ausente retorna 409. Falha injetada na inclusão nova manteve a anterior ativa e não criou histórico. A opção “Ver histórico autorizado” faz GET explícito no endpoint protegido; o GET normal não traz histórico e uma sessão Web comum recebe 403 na consulta protegida. Em DM privada do dono, entram vínculo ativo e nome canônico; no grupo não entra a nova relação privada.

Fixture: payload do cartão ChatGPT → Uriel; após reiniciar, resposta simulada completa “Minha mãe é a Uriel.” com ACK falso e sem ChatGPT no grafo projetado. 79 testes Python focados + 14 Node passaram; mais 8 testes do contrato SQL PostgreSQL, sem banco PostgreSQL real. Sem navegador físico, provedor, Discord real ou produção. O merge/deploy não faz parte do aceite. Próximo: C4 em duas frentes.
