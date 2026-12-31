# Etapa 1 / C4 — Mesma Amora na Web e na DM

Base: C3 aceito localmente. Uma persona, uma decisão do Core. Não migrar grupo, RPG ou call, nem mudar modelo/voz. Infra e Northflank intocadas; nada de custos, push, merge ou deploy.

## Ciel — Core e paridade do Discord
- Exclusivos: `core/`, `workers/discord/` apenas se necessário e testes Python novos `tests/test_c4_surface_parity.py`.
- Testar Web autenticada e DM verificada com o mesmo Perfil/Pessoas, intenção e perspectiva equivalentes. Usar o mesmo plano/pistas de expressão, preservando atenção e consentimento. A autorização da DM privada não se transfere para grupo ou sessão Web sem vínculo.
- Fixar a projeção que divergir sem segundo planejador. Aceite: uma resposta por entrada, sem caminho legado em paralelo; reiniciar/reverter o caminho de resposta sem perder edição confirmada no C3.
- Publicar para a UI somente versão efetiva, estado e pistas já autorizadas; validar integração no fim.

## Uriel — experiência Web e regressão de apresentação
- Exclusivos: `web/`, testes novos `tests/c4_web_surface.test.mjs` e fixture própria sob `tests/fixtures/c4_web/` se necessária. Sem editar Core ou workers.
- Usar estado/versão/pistas do Core, sem recriar persona no cliente; reaproveitar token/vínculo existente e não presumir acesso. Se TTS falhar, preserve texto útil e uma única apresentação, sem reemitir a resposta ao reconectar. Mostre versão efetiva/estado quando disponíveis, sem segredos e sem inventar a versão. Teste renderização, perda de áudio, reconexão e conta sem vínculo.
- Reaproveitar o contrato real do turno Web; se um campo ainda não existir, simule sem marcar pronto e combine a interface em vez de introduzir novos campos à revelia. Devolver patch Git só da metade Web com resultados.

Aceite conjunto: mesmo perfil e intenção pelas duas superfícies privadas; sem DM/rede/provedor reais dentro desta rodada. Não iniciar C5 até aceitar e registrar C4.

## Checkpoint Core • 19/12/2026
`GET /v1/web/state` confirma `experience.core_version`, `experience.expression_profile` e `experience.people_catalog_revision` (revisão do catálogo-base, não a revisão ativa de um vínculo individual). O turno já entrega `reply_queued.id`, `display_text`, `metadata.cognitive_turn_id` e `metadata.cues`; não há persona nova no cliente. Em conta Web pareada, a rota atribui a autoridade no servidor e não aceita outro `speaker_id` no corpo. A mesma projeção privada de relação e o mesmo contrato de pergunta valem para a Web do dono e a DM; grupo e chamadas não foram migrados.

A fixture C4 com vínculo Uriel após reinício produziu o mesmo perfil, perspectiva, plano e texto nas duas entradas reais do Core, com provedor/ACK falsos. Uma falha de voz manteve o texto e não ofereceu outro item da mesma entrega. Repetir o evento Discord não colocou outra DM na fila. Checkout anterior C3 reabriu o banco descartável após escrita no C4 e preservou o vínculo ativo sem ressuscitar o antigo. 116 regressões focadas passaram. Sem prova de áudio físico, provedor ou Discord real. Aceite C4 só após receber e integrar a metade Web.

## Checkpoint integrado • 19/12/2026

A integração mantém o script Web real como dono do pareamento e da fila:
`GET /v1/web/state` autenticado alimenta o diagnóstico, sem outra chamada
anônima. A apresentação e as pistas vêm do item reivindicado em
`GET /v1/conversation/next` (não do frame SSE antes da reivindicação).
O texto canônico permanece se TTS falhar; reconexão não repete a apresentação
do mesmo turno. Cues confirmadas são expostas ao consumidor Web pelo evento
`amora:expression-cues`, sem nova síntese ou mudança de voz.
A revisão exposta é do catálogo, não substitui a revisão do vínculo canônico:
a aba Pessoas continua lendo o operador autenticado quando aberta.

### Manifesto mínimo de release (candidata local, não publicada)
- Web: `GET /v1/web/state`, `POST /v1/web/utterance[/stream]`, claim em
  `GET /v1/conversation/next` e ACK/cancelamento existentes. Discord: DM do
  dono pelo pipeline de messaging existente, sem segunda resposta paralela.
- Paridade privada para Web pareada e DM verificada. Perfil observado via
  `experience.expression_profile`; padrão `core-v1` na ausência de override.
  Filtro semântico global segue desligado por padrão; validação estreita de
  esclarecimento continua ativa nas superfícies privadas. Sem migração de
  grupo, RPG ou call e sem alteração de voz.
- Rollback: retomar o código C3 sem reverter o banco. Ensaio sintético preservou
  Uriel como vínculo ativo e ChatGPT como aposentado. Não executar em produção
  por este checkpoint.

Aceite local: 140 Python + 85 Node (Web/C3/C4) + 38 Node (worker Discord).
Com transporte falso, caminho autorizado preservou texto único após falha de
áudio/reconexão e não apresentou texto SSE sem claim. A paridade de plano,
perfil, perspectiva e Pessoas usou o Core real em SQLite descartável e
Discord/Inferway simulados. Não é certificação de navegador físico, áudio
real ou produção. Sem push, merge ou deploy.
