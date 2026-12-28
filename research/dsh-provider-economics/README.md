# DSH Provider Economics Research

A reproducible, privacy-preserving analysis of historical DSH telemetry for the exact OpenRouter model `deepseek/deepseek-v4.1-flash-1214`, the current Cloudflare routing, and alternative providers.

**Data snapshot:** 2026-12-28 17:43 UTC (18:43 CET) · **DSH data:** 63 sessions, 14,771 successful calls (14,769 with OpenRouter generation metadata), 486 failed attempts, 59 compactions, 10 days · **No production changes.**

## What is here

| Path | Purpose |
|---|---|
| [REPORT.de.md](REPORT.de.md) | Full German research report: data inventory, workload profile, provider market, counterfactual cost model, routing simulation, ranking, telemetry gaps, methodology and limitations |
| [MANAGEMENT-SUMMARY.de.md](MANAGEMENT-SUMMARY.de.md) | Compact German management summary with the Top-5 ranking and routing recommendation |
| [TELEMETRY-GAPS.md](TELEMETRY-GAPS.md) | Prioritized telemetry gaps and concrete recommendations |
| [QUALIFICATION-PLAN.md](QUALIFICATION-PLAN.md) | Minimal validation plan for the best fallback providers using existing production sessions |
| [data/provider-matrix.csv](data/provider-matrix.csv) | 70 OpenRouter endpoints with current prices, quantization, limits, parameters, performance, privacy flags and exclusion reasons |
| [data/cost-scenarios.csv](data/cost-scenarios.csv) | Counterfactual costs, cache tolerance, break-evens and ranking scores |
| [data/routing-strategies.csv](data/routing-strategies.csv) | Historical failover and routing simulation |
| [data/workload-summary.json](data/workload-summary.json) | Aggregate workload, cache, cost, performance and rate-limit metrics |
| [data/sources](data/sources) | Public OpenRouter API snapshots and source metadata |
| [scripts](scripts) | Dependency-free Python 3 analysis pipeline |
| [tests](tests) | Unit tests for the cost formulas and break-even calculations |

## Key findings

- The observed 98–99 % cache hit rate is real but not uniform: 97.79 % token-weighted across all billed calls, 98.19 % across successful calls, 98.52 % for requests less than 60 s apart. It drops after 30–60 min of inactivity, consistent with OpenRouter's 60-minute sticky-session window.
- The evening rate limits are **not a fixed 18:00 pattern**. The 18:00 hour had zero rate-limit events. The clusters are at 23:00, 17:00, 15:00 and 20:00 CET; the 28 Dec 17:04–17:22 CET incident is the recent “near 18:00” event. All 337 429 attempts identify Cloudflare and `upstream_provider_shared_pool`, not an account or OpenRouter limit.
- The local cost-meter is not the actual bill. It reports 16.87 USD with a stale custom price; the actual historical bill was 18.08 USD, and the current Cloudflare price would make the same history cost 50.73 USD. The price changed four times during the ten days.
- DSH under-reports reasoning tokens by about 60 %: 3.53 M locally versus 8.65 M for successful calls from OpenRouter (60.9 % of output tokens). This does not change total cost (reasoning is a subset of output tokens) but changes the workload profile and any provider comparison with separate reasoning billing.
- Under current prices, several fp8 providers are cheaper than Cloudflare: Pareto Inference (19.13 USD), Morph (24.48 USD), Doubleword (25.69 USD), Parasail (26.13 USD, discount-dependent) and Krea (27.59 USD) versus Cloudflare (50.73 USD). The advantage is fragile: a 10 % relative cache loss erases it for Morph/Pareto.
- The right failover strategy is **session-persistent**, not per-request. Per-request fallback costs 3.29 USD more (Morph) and creates 360 provider switches; session-persistent failover saves 12.87 USD (Morph) or 15.10 USD (Pareto) with 19 switches and the same avoided stall time.
- Recommendation: keep Cloudflare primary for now, prepare a new allowlist preset with Cloudflare + Morph + Pareto Inference + DeepInfra, and validate it on a small canary of ordinary sessions. Use `data_collection: "deny"`, `zdr: true`, `quantizations: ["fp8"]` and `require_parameters: true`. Do **not** set `provider.order` if sticky routing is desired.

## Privacy

No raw session data is committed. The versioned artifacts contain only aggregate metrics and public provider data. The scripts read local session logs read-only and write metadata-only JSONL to a user-specified directory; the generated files still contain private metadata (timestamps, anonymized session labels, generation ids if requested) and must not be committed.

The generation metadata lookup is read-only and never sends prompt or completion content. API keys are read at runtime from `OPENROUTER_API_KEY` or the local DSH credential store and are never printed or written. The repository contains no credentials, prompts, titles, tool arguments, project paths or session ids.

## Reproduce

Requirements: Python 3.11+ with the standard library. `zstd` is required to read `session.v4.jsonl.zstd`. Optional: `PyYAML` for the credentials fallback (the script also has a flat-file fallback).

```sh
# 1. Extract metadata-only session telemetry from the local DSH home (keep private)
python3 scripts/extract_sessions.py --out /tmp/dsh-telemetry --include-generation-ids

# 2. Fetch read-only OpenRouter generation metadata (keep private)
python3 scripts/fetch_generations.py \
  --calls /tmp/dsh-telemetry/calls.jsonl \
  --out /tmp/dsh-telemetry/generations.jsonl

# 3. Rebuild the public provider matrix from the committed snapshot
python3 scripts/build_provider_matrix.py --sources data/sources --out data/provider-matrix.csv

# 4. Rebuild the aggregate workload profile
python3 scripts/analyze_workload.py \
  --data-dir /tmp/dsh-telemetry \
  --generations /tmp/dsh-telemetry/generations.jsonl \
  --provider-matrix data/provider-matrix.csv \
  --out data

# 5. Rebuild the counterfactual cost model and ranking
python3 scripts/cost_model.py \
  --provider-matrix data/provider-matrix.csv \
  --workload data/workload-summary.json \
  --data-dir /tmp/dsh-telemetry \
  --out data

# 6. Rebuild the routing simulation
python3 scripts/simulate_routing.py \
  --data-dir /tmp/dsh-telemetry \
  --provider-matrix data/provider-matrix.csv \
  --out data/routing-strategies.csv
```

Refresh the public provider snapshot from the network with `--fetch` on `build_provider_matrix.py`. The default uses the committed snapshot and is deterministic.

Run the unit tests with:

```sh
python3 -m unittest discover -s tests -v
```

## Third-party note

Provider names and rankings are not an endorsement, guarantee, partnership or certification. They follow the documented qualification rule, the public OpenRouter data at the snapshot date and the historical token volumes. Prices, availability and quality can change. The providers are third parties; no relationship with them is implied.

## Scope and caveats

The dataset is one user's DSH usage over ten days, all routed to Cloudflare. Alternative provider costs, cache hit rates, quality and availability are counterfactual or point-in-time, not observed for this workload. The report separates observed costs, counterfactual costs with fixed historical tokens, modelled cache scenarios and unvalidated provider properties. No paid inference experiments were run. No merge or production activation is included.
