# ADR-0043 — Recibos /delete no PostgreSQL protegido do Core

Status: PROPOSED para ativação; preparação isolada autorizada pelo proprietário.
Data: 2026-12-13. Base: 77816771fbc41312135ca70c2e3dbe0f3983f098.

Recibos não são memória cognitiva. O experimento 4ce4e916 demonstrou reserva e
liquidação, mas seu store dependia do laboratório de continuidade. Não se deve
levar esse laboratório ao caminho de produção ou dar DSN ao Discord.

Separar schema versionado e Core-only. Reutilizar integralmente TLS verify-full,
CA montada, pin e gates já existentes do Core. Migração/importação são operações
separadas e explícitas; normal startup não cria schema. Flag default-off,
credencial e namespace exclusivos e falha fechada, sem SQLite oculto.

Reservar todo lote antes da primeira chamada destrutiva. Estado armado ou incerto
não expira nem autoriza repetição automática. Preservar os controles de Retry-After
e a separação entre cleanup e invalidação de memória. Snapshot aceita só recibos;
retorno usa arquivo novo e todos os estados recentes, sem sobrescrever conflitos.

Alternativas recusadas: mesclar laboratório/RPG, migrar no startup, dar DB ao worker,
reativar snapshot antigo, usar DELETE real para diagnosticar ambiguidade e presumir
plano gratuito ou privilégios reais. O protótipo não é autorização de cutover.

Consequências: até quatro conexões adicionais transitórias, a conferir no plano;
janela real de freeze/drain e smoke não destrutivo com memória continuam gates.
Não há alteração de regras de memória, pessoas, provider, voz, roadmap ou banco
canônico. Evidência e roteiro: ../engineering/DELETE_RECEIPTS_POSTGRES_PREPARATION.md.
