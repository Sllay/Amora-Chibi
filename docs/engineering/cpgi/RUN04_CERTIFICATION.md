# CPGI RUN04 — Certification evidence
Status: offline regression PASS on candidate 6f34ef1f6231724301d14af40d710d935e449092; performance and live gate OPEN. Do not promote automatically.

## Verified evidence
PR #401, candidate 6f34ef1: seven workflows success. Core matrix 3.11/3.12/3.13/3.14 all success, run 46356373805. Python 3.12 job 141641303461: 2347 passed, 182 skipped, 8 warnings in 114.11s. Container run 46356373738 passed after rerun of failed job only; original failure was Alpine repository TLS, no source changes or security bypass. Remaining workflow IDs: 46356373759, 46356373754, 46356373798, 46356373801, 46356373764.

Existing C02 offline benchmark in job 141641303461, six measured turns/backend, synthetic provider and storage transport:
| Backend | Turn p50 ms | Turn p95 ms | Loop-lag p95 ms | SQL calls p95 |
|---|---:|---:|---:|---:|
| SQLite | 10.576 | 13.579 | 0 | 0 |
| Hrana mock 0ms | 85.373 | 87.611 | 0 | 68 |
| Hrana mock 5ms | 440.429 | 442.851 | 269.465 | 68 |

Existing C07 concurrent synthetic workload: two DM turns 689.787 / 694.456 ms, max loop lag 457.766 / 324.982 ms, 63 remote SQL calls each; both passed functional assertions with reflection concurrent. These are mock LibSQL tests, not Aiven PG18, not provider latency and not production-equivalent. The loop-lag target <100 ms is NOT met on this simulated synchronous-storage path. No causal assertion about production 5.201s stalls can be made from this alone. No comparable main benchmark run surfaced for base 7e5c0a39a43557d69f93387c1a4c699d80c4ec05.

## Next certification measurements
1. Offline A/B: same synthetic input, same candidate runtime, compare redundant baseline rendering with fast path; report operation counts and observed CPU/wall time, do not gate on noisy microseconds. This isolates only envelope fitting, not end-to-end gains.
2. Matched live A/B: same model ID, workload, provider policy, output limit, privacy and effort, fresh/reused transport accounted separately, interleaved baseline/candidate samples. Start with existing benchmark_numes.py --live --samples 3 on an approved environment with existing credentials; it is a transport probe, not full Core proof. No secrets in repository/logs. Capture direct transport, adapter, compiled context and full Core separately; record input tokens/bytes, first reasoning/content, complete/final delivery, retries, schema outcomes, CPU/RAM, lag, provider error counts. Report p50/p95 with sample count; 3 samples are exploratory, not stable p95. Use authorized synthetic data only.
3. PostgreSQL 18 staging: verify schema/rollback and isolated test account; no production memory writes. Measure compilation, SQL lane wait, reflection concurrency, CPU quota and lag under matching 0.2 vCPU / 512 MiB if confirmed as deployment allocation. Compare before/after. Do not attribute all lag to provider or DB without evidence.
4. Discord: validate durable queue, receipt schema, lease/causal guards and flags before controlled activation; do not enable in production from CI. Use separate staging and current verified rollback procedure. Test long response, continuation, unrelated turn, recall, provider rejection, cancelled generation and final receipt. Confirm no duplicate canonical response, no stale preview or lost turns.
5. Review: zero avoidable 413 and same-payload regeneration in tested scope, preserve identity/memory/tools, aim for simple turns 5–15s subject to upstream and p95 loop lag <100 ms. Document failures and unsupported evidence. Regress full combined candidate before main promotion, including any independently merged work.

Access limitation: GitHub connector can read CI results but has not established authenticated Numes/Northflank/Aiven staging access or a controlled live Discord test. No provider calls, deployment changes, schema changes or production activation performed for this certification. Gate stays open; do not claim actual latency improvement or exact historical GLM rejection cause.

## RUN04 focused certification — candidate 30d4c18
All eight workflows successful on 30d4c18d560c3cfafa82b803f02f93c51ac792f8. Focused workflow 46564212149, job 142358968618: PostgreSQL 18.7 disposable service; three pytest commands exited successfully (CPGI/realtime/causal contracts, selected durable queue and receipt contracts, PG Discord pipeline). No external Discord, provider or production DB access. A/B medians, 12 samples per arm/provider, equal payload for every pair:
| Provider | baseline wall ms | candidate wall ms | baseline CPU ms | candidate CPU ms |
|---|---:|---:|---:|---:|
| Numes | 0.823911 | 0.348159 | 0.824233 | 0.348365 |
| Groq | 0.810776 | 0.340634 | 0.811366 | 0.340962 |
| Gemini | 0.806074 | 0.334333 | 0.806554 | 0.334534 |
Each pair: 2 -> 1 renders, 3 -> 1 envelope measurements. About 58% savings in this local function only, sub-millisecond absolute gain in this runner; not a 58% end-to-end improvement. Offline functional/PG18 gate PASS. Live latency, physical Discord and production flag/schema audit OPEN. Do not claim event-loop target met or promote solely on this checkpoint.
