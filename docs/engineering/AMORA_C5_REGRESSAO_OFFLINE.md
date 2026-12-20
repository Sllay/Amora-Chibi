# C5 — evidência de regressão offline nas revisões do A/B

Em 20/12/2026, os mesmos testes rodaram nas duas revisões fixadas para o
C5, em worktrees separados, com ambiente sem credenciais herdadas e área
temporária por braço. Nenhuma falha, teste pulado ou erro de coleta na
rodada válida:

| Frente | Evidência executada | Base | Candidata |
|---|---|---:|---:|
| Core | `tests/test_memory_access_atomic_c03.py` (acesso atômico e persistência: SQLite e transporte remoto simulado) | 2/2 | 2/2 |
| Worker | `tests/discord_realtime_delivery.test.mjs` (entrega e recibos incertos, revogação e não duplicação; REST simulado) | 10/10 | 10/10 |
| Pessoas | `tests/test_people_profiles.py` (vínculo privado, catálogo público e reabertura) | 2/2 | 2/2 |
| Restart | `tests/test_pcs4_restart.py` (restauração, reabertura e subprocesso local) | 5/5 | 5/5 |

Para repetir, confira `git rev-parse HEAD` em cada worktree. Na raiz de cada
um, com Python 3.12 do ambiente virtual de testes já instalado (não resolva
o symlink do executável), execute:

```sh
PYTHONPATH=core python -m pytest -o addopts='' -q tests/test_memory_access_atomic_c03.py
PYTHONPATH=core python -m pytest -o addopts='' -q tests/test_people_profiles.py
PYTHONPATH=core python -m pytest -o addopts='' -q tests/test_pcs4_restart.py
node --test tests/discord_realtime_delivery.test.mjs
```

O bloco abaixo é o valor de `regression` para o parecer. `executed` conta
testes comparáveis por frente, não a soma duplicada dos dois braços. Só
reaproveite o bloco se a geração usar as mesmas revisões, na mesma ordem.

```json
{
  "base_revision": "540c8b86e8daf01faae0259b373736c3611da2b3",
  "candidate_revision": "313ea9d1b9e0f58685a0037190285f4dd18752d6",
  "critical_regressions": 0,
  "coverage": {
    "core": { "executed": 2, "critical_regressions": 0 },
    "worker": { "executed": 10, "critical_regressions": 0 },
    "pessoas": { "executed": 2, "critical_regressions": 0 },
    "restart": { "executed": 5, "critical_regressions": 0 }
  }
}
```

O zero refere-se apenas às falhas críticas neste recorte exercitado, não a
todo o sistema. O recorte não usa Discord real, Inferway ou produção. Não
comprova custo da tentativa histórica, naturalidade humana ou geração de
pares. C5 segue aberto com `released:false` e 28 pares bloqueados.
