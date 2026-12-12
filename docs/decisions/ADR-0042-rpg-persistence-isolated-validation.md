# ADR-0042 — Persistência isolada de RPG e recibos

Status: PROPOSED, experimento solicitado por BK, sem autorização de produção.
Data: 2026-12-12. Base: 77816771fbc41312135ca70c2e3dbe0f3983f098.

A mesa do piloto é RAM; o diário e os recibos são SQLite separados. O JSON público
é uma crônica, não o estado privado necessário à retomada. Publicar uma imagem ou
reconstruir a mesa por texto não prova uma migração fiel.

Validar separadamente: diário pelas migrations existentes, mesa com snapshot
privado versionado e CAS, recibos opacos com reserva transacional pelo Core. Não
relaxar o adaptador PostgreSQL de laboratório. Não dar DSN ao worker. Geração não
segura transação; pedidos ambíguos exigem revisão explícita antes de outro turno.
Importação readonly de snapshots, importação atômica/idempotente e exportação
privada completa permitem ensaiar ida/retorno sem tocar memória pessoal.

Alternativas rejeitadas neste ensaio: usar export público como backup completo;
SQLite silencioso ao falhar PostgreSQL; transação aberta durante modelo/Discord;
reenvio automático de deletes com resultado incerto; inferir a mesa viva de dados
incompletos. O fallback legado continua default quando nenhuma flag é selecionada.

Consequências: limite de snapshot de 16 MiB e revisão global da mesa serializam
conflitos conservadoramente. Escala e operação multi-réplica não são certificadas.
Recibos de turno guardam resultado operacional, não uma cópia de cada estado antigo.
A ausência de captura fiel da RAM antiga é bloqueio explícito de cutover real.

Revisitar após validar preservação da mesa viva, privilégios/backup/plano efetivos,
TLS/DSN do serviço futuro e autorização de implantação. Evidências e instruções:
`docs/engineering/AMORA_PG_PERSISTENCE_VALIDATION.md`.
