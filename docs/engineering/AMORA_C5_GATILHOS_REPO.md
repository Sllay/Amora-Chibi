# Amora C5 — Gatilhos de publicação/deploy no repositório

Auditoria em leitura dos 43 workflows versionados em `.github/workflows/`
(sem alterar workflow, sem abrir painel, sem merge). Separa o que um merge
na `main` dispararia pelo GitHub do que só pode ser confirmado no host.
Serve de mapa do que verificar antes de qualquer integração futura
autorizada; não autoriza integração, merge ou deploy.

## O que um merge na `main` dispara pelo GitHub

CI de teste/contrato, builds de verificação e artefatos do próprio CI. Os workflows com `push` em `main` (vários com
filtro de paths) são de verificação: `core-tests`, `security-predeploy`,
`cloud-contracts`, contratos de capability/cognição/resposta, certificação
de provider, testes de avatar/web/messaging, build Android (paths
`android/**`) e labs Aiven por path. Nenhum deles publica imagem nem faz
deploy: `packages: write` e `push: true` de imagem só aparecem nos
workflows manuais de empacotamento abaixo. Um artefato de CI não é
um push de imagem no GHCR.

## Publicação/deploy: só manual (`workflow_dispatch`)

| Workflow | Gatilho | Efeito |
|---|---|---|
| `altare-combined-image.yml` | PR (só check) + manual com inputs | publica imagem combinada no GHCR só no disparo manual condicionado |
| `altare-package-images.yml` | manual com inputs | build+push GHCR `amora-chibi-*:${sha}` (e browser opcional) |
| `altare-package-sealed-images.yml` | manual com inputs | build+push GHCR `sealed-${sha}` |
| `altare-core-staging-deploy.yml` | manual com inputs | atualiza staging com uma imagem já publicada; não publica a imagem |
| `altare-bulk-env-import.yml` | manual | importa bundle de env em app parado |
| `northflank-encrypted-archive.yml` e diagnóstico | agendamento do arquivo, despacho manual, comentário autorizado; diagnóstico também é chamado pelo arquivo | podem escrever na branch isolada de arquivo; não modificam a main nem promovem imagem |

Ou seja: pelo que está versionado, **merge na `main` não publica imagem,
não atualiza app e não faz deploy** em Altare nem Northflank. Publicar é
sempre um disparo manual com inputs, e as tags são por SHA
(`:${github.sha}` / `sealed-${sha}`), sem tag móvel tipo `latest` nos
workflows de pacote. Tag por SHA não substitui digest: um tag pode ser
republicado, por isso o vínculo ativo de produção precisa ser verificado
separadamente. A conclusão é sobre esta árvore local, não sobre regras
ativas no GitHub nem sobre os painéis dos hosts.

## O que precisa de confirmação no GitHub ou no host

Nada disto está no repositório e precisa de conferência nos painéis antes
de qualquer integração futura autorizada:

- **Webhooks/integrações GitHub → Altare/Northflank** configurados fora do
  repo (push na `main` ou nova imagem no GHCR disparando algo no host).
- **Auto-deploy/auto-update do app** apontando para tag móvel ou para
  "última imagem": a orientação versionada
  (`deploy/altare/combined/README.md`) é usar o digest imutável reportado e
  deixar atualizações automáticas de imagem desligadas durante o teste —
  mas se estão desligadas de fato, só o painel confirma.
- **Digest efetivamente fixado** em cada app (produção Northflank, teste
  Altare) e se algum app segue tag em vez de digest.
- **Branch protection / required checks** da `main` e quem pode disparar
  `workflow_dispatch` (permissões do GitHub, fora dos YAMLs).
- **Segredos e environments** usados pelos workflows manuais (existência e
  escopo; valores nunca entram nesta auditoria).

## Checklist antes de uma integração futura autorizada

1. Confirmar nos painéis: sem webhook de deploy ativo, auto-update de
   imagem desligado, apps fixados por digest.
2. Confirmar que nenhum workflow novo entrou com `push` publicando imagem
   (repetir esta leitura: `packages: write`/`push: true` só em manual).
3. Merge só com ordem do King; publicação de imagem e deploy continuam
   disparos manuais separados, nunca consequência automática do merge.
