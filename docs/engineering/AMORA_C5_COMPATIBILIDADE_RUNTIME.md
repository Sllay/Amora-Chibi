# Amora C5 — Compatibilidade de runtime com a imagem do C1

Conferência offline (sem build, sem login, sem chamada) da receita da imagem
(`Dockerfile` na raiz + `deploy/python.lock`) contra o que o pacote C5 usa
(`scripts/probes/c5_dm_live.py`, `c5_dm_offline.py` e os módulos `.mjs` de
conciliação/apuração). Separa o que a receita confirma do que só dá para
conferir dentro do app de teste.

## Confirmado pela receita da imagem

| Necessidade do pacote C5 | Receita | Veredito |
|---|---|---|
| Python ≥3.11 (`pyproject.toml`) | base pinada `python:3.12.15-alpine3.24` (digest fixo), runtime e builder na mesma base | confirmado |
| `httpx` (executor Inferway) | `deploy/python.lock`: `httpx==0.28.1` (+ `httpcore`, `h11`, `anyio`, `certifi`, `idna`), instalado no venv `/opt/venv` com `--only-binary` e constraint do lock | confirmado |
| Core `amora.*` importado pelo offline | wheel do projeto construído de `core/` e instalado no venv; deps do lock: `pydantic==2.14.0b2`, `fastapi==0.161.1`, `uvicorn==0.54.0`, `wsproto==1.3.2`, `pillow==13.0.0` | confirmado |
| SQLite (estado sintético descartável) | stdlib do Python + `sqlite-libs` do Alpine atualizado no runtime | confirmado |
| TLS/certificados para `api.inferway.ai` | `certifi` no lock + `ca-certificates` da base Alpine | confirmado pela receita |
| Usuário não-root e escrita temporária | runtime `USER 10001:10001`, `AMORA_HOME=/var/lib/amora` com dono 10001; executor usa `tempfile` | confirmado pela receita |
| `psycopg[binary]`/`cryptography` | instalados à parte no venv (3.3.9 / 50.0.2); o C5 não precisa deles | presente, sem uso no C5 |

## Não confirmado / ausente na receita

- **Node não entra no runtime.** `nodejs`/`npm` só são instalados no estágio
  builder e apenas com `AMORA_VISUAL_V5_BUILD=1`; nada de Node é copiado para
  o estágio runtime. O executor C5 chama `node` por subprocesso para a
  conciliação dos recibos de controle (`require_control_receipts` →
  `c5_control_receipts.mjs`), e os demais módulos do C5
  (`c5_batch_cost.mjs`, `c5_review_packet.mjs`, `c5_review_tally.mjs`,
  `c5_acceptance.mjs`) também são Node. **Na imagem como está, essa chamada
  falha por binário ausente** — não é questão de versão.
- **`scripts/probes/` e `tests/fixtures/` não são copiados para a imagem.**
  O runtime recebe venv, `web/`, `avatar/`, configs e entrypoints; o pacote
  C5 precisa levar os próprios arquivos (probes + corpus) ou eles não
  existem dentro do app.
- **Revisões do C5 ≠ revisão da imagem.** A imagem carrega o Core da revisão
  em que foi construída; base (540c8b8) e candidata do C5 rodam dos
  diretórios `core/`/`config/` do pacote isolado, não do venv da imagem —
  o venv só fornece interpretador e dependências. Misturar os dois invalida
  a comparação.
- **pip removido do runtime** (`python -m pip uninstall -y pip`): não dá
  para instalar nada dentro do app em execução; o que faltar tem de vir no
  pacote ou numa imagem nova.

## Só dá para conferir no app

- Se o app de teste atual roda exatamente esta receita/digest (a receita
  confirma o que uma imagem construída dela contém, não o que está
  instalado no Altare hoje).
- Variáveis/vínculo presentes por nome no app (metadados), sem abrir valores.
- Egress real para `api.inferway.ai` a partir do app e comportamento do
  guard de rede do executor nesse ambiente.
- Espaço/permite escrita do diretório temporário e do arquivo de saída
  privado como UID 10001 no volume do app.
- Arquitetura do host (a receita é multi-arch pela base Alpine; wheels
  `--only-binary` do lock precisam existir para a arch do app — o smoke do
  C1 já rodou nessa imagem, mas o pacote C5 ainda não).

## Conclusão offline

Python e dependências do executor estão cobertos pela imagem do C1. Os dois
bloqueios de receita são **Node ausente no runtime** e **arquivos do pacote
fora da imagem**. Caminhos possíveis (decisão da frente do pacote, sem build
nesta conferência): levar um binário Node junto do pacote isolado, rodar as
conciliações `.mjs` fora do app (só metadados, como já é o desenho), ou
gerar imagem nova com Node — esta última mexe na receita e pede ordem
explícita. Nada aqui autoriza build, login, chamada, merge ou deploy.

## Decisão de integração

O Node permanece fora do app. O executor Python faz o controle e gera
os recibos privados. O operador concilia os dois controles com o Node na
máquina de trabalho e transfere somente o parecer de metadados ao app
com a opção --control-verdict. O Python recusa parecer fictício, sem
liberação, sem custo zero explícito, com modelo incorreto, revisão não
vinculada ou caso fora do corpus. Nenhuma instalação ou imagem nova.

A conciliação do lote, o caderno, a apuração e o parecer final também
ficam fora do app. O pacote leva os dois diretórios de código/configuração,
os executores Python e o corpus; o venv existente fornece dependências.
O digest, o vínculo, a escrita e o egress do app ainda não foram atestados
nesta rodada. Nenhum pacote foi enviado ao Altare.
