# Amora C5 — Regras efetivas da `main` (Sllay/Amora-Chibi)

Conferência somente leitura em **2026-12-19, 10:09–10:10 BRT**, pela sessão
GitHub já existente. Nenhuma configuração foi alterada, nenhum workflow foi
disparado e nenhum painel de host foi aberto.

Fontes lidas:

- `https://github.com/Sllay/Amora-Chibi/settings/branches` — nenhuma regra
  clássica de proteção de branch listada (só o aviso recomendando rulesets).
- `https://github.com/Sllay/Amora-Chibi/settings/rules` — 1 ruleset:
  **AmoraRules**, enforcement **Active**, alvo em 1 branch.
- `https://github.com/Sllay/Amora-Chibi/settings/rules/24838022` — detalhe:
  Target branches = Include: `main`.

## Confirmação complementar

A leitura da [API do ruleset 24838022](https://api.github.com/repos/Sllay/Amora-Chibi/rulesets/24838022)
confirma regra ativa, alvo `~DEFAULT_BRANCH` (a
[API do repositório](https://api.github.com/repos/Sllay/Amora-Chibi)
confirma `main`), Pull Request, zero aprovações regulares, bloqueio de
deleção/force push, ausência de regra de checks neste ruleset e bypass
vazio. O detalhe também retorna
`require_extra_approval_for_unattributed_changes: true`: zero aprovações
regulares não exclui essa condição específica.
A leitura da proteção clássica via conector recebeu HTTP 403; a ausência
de regra clássica foi observada na interface autorizada descrita acima,
não inferida desse 403.

## Regras efetivas para a `main`

| Regra | Valor lido |
|---|---|
| PR obrigatório antes de merge | **sim** |
| Aprovações regulares exigidas | **0**; há condição específica para alterações sem atribuição |
| Checks/status exigidos | **nenhum** ("Require status checks to pass" desmarcado) |
| Branch atualizada exigida | não verificada isoladamente (subopção não exibida; regra pai desmarcada) |
| Conversa resolvida antes do merge | não |
| Commits assinados | não |
| Histórico linear | não |
| Force push bloqueado | **sim** |
| Deleção da branch bloqueada | **sim** |
| Bypass | lista **vazia** — nenhum ator/papel isento listado, nenhum admin na lista |

Detalhes do mesmo ruleset: dismiss stale approvals, review de Code Owners,
aprovação do push mais recente e review de times específicos desmarcados;
Copilot code review automático marcado (a página observa que só é
solicitado com aprovações exigidas > 0 — aqui é 0); métodos de merge
permitidos: Merge, Squash e Rebase. Desmarcados também: restrict
creations/updates, deployments, code scanning, code quality e code
coverage.

## Não verificado

- Regras de nível de organização/conta além do ruleset do repositório
  (não exibidas nas páginas lidas).
- "Require branches to be up to date" isoladamente (ver tabela).

## Leitura para o C5

A `main` exige PR e bloqueia force push/deleção, mas **não exige aprovações
regulares nem checks** nesse ruleset: em geral, ele não impede
um merge sem review ou CI verde. Isso não muda o combinado do projeto — merge/deploy só
com ordem do King e publicação só por disparo manual (ver
`AMORA_C5_GATILHOS_REPO.md`) —, mas significa que a proteção é de processo,
não da plataforma. Este registro não autoriza merge nem deploy.
