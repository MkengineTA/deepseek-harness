# Data artifacts

All files here are aggregate or public provider data. No raw session logs, prompts, titles, tool arguments, session ids, project paths or generation ids are stored.

## Public provider snapshot

- `sources/or_endpoints.json`: OpenRouter `/api/v1/models/deepseek/deepseek-v4.1-flash-1214/endpoints` response, retrieved 2026-12-28.
- `sources/or_providers.json`: OpenRouter `/api/v1/providers` response.
- `sources/all_providers.json`: OpenRouter public frontend provider catalog with data-policy flags.
- `sources/model_page_rows.json`: parsed provider table from the public model page (latency, throughput, uptime, privacy tags).
- `sources/or_model.json`: model-level catalog entry (the model-level price is the cheapest endpoint, not the Cloudflare price).
- `sources/preset_deepseek-1214-cloudflare.json`: read-only snapshot of the production preset routing configuration.
- `sources/sources.json`: URLs, retrieval time and notes.

## Provider matrix

`provider-matrix.csv` has one row per endpoint (70 rows). Important columns:

| Column | Meaning |
|---|---|
| `provider_name`, `tag`, `quantization` | Exact endpoint identity and quantization |
| `prompt_usd_per_m`, `cache_read_usd_per_m`, `completion_usd_per_m` | Current effective OpenRouter prices in USD per million tokens |
| `original_*`, `discount_fraction` | Pre-discount prices and discount fraction |
| `context_length`, `max_completion_tokens` | Capacity limits |
| `latency_s`, `throughput_tok_s`, `uptime_pct` | Point-in-time public model-page metrics |
| `training`, `retains_prompts`, `safety_retention`, `verified_zdr`, `zdr_tag` | Data-policy flags |
| `is_provisional`, `is_byok_only`, `is_abortable`, `moderation_required` | Operational flags |
| `supports_tools`, `supports_tool_choice`, `supports_parallel_tool_calls`, `supports_reasoning`, `supports_reasoning_effort`, `supports_max_tokens` | Functional compatibility |
| `supports_implicit_caching`, `cache_supported`, `cache_discount` | Caching support |
| `core_qualified`, `operational_qualified` | Qualification gates |
| `exclusion_reasons` | Semicolon-separated reasons for exclusion |
| `pricing_overrides` | Published time-of-day pricing windows, where present |

## Cost and ranking artifacts

- `cost-scenarios.csv`: one row per endpoint with baseline, no-cache, cache-factor, TTL, cache-write, discount-expiry and time-of-day costs, plus required cache hit rate, cache tolerance, break-evens, ranks and composite scores.
- `sensitivity.csv`: long-format cost scenarios (`scenario`, `provider_name`, `tag`, `cost_usd`).
- `ranking-sensitivity.csv`: top-10 operational alternatives under four weight sets.
- `provider-ranking.csv`: cost-effective operational alternatives ranked by the composite score.
- `provider-ranking-all.csv`: all operational-qualified alternatives, including discount-dependent and more expensive options.

## Workload artifacts

- `workload-summary.json`: aggregate counts, token totals, cache metrics, cost validation, performance quantiles, concurrency, cost concentration, rate-limit totals and price history.
- `price-history.csv`: observed Cloudflare price periods from OpenRouter generation metadata.
- `rate-limit-episodes.csv`: rate-limit retry events, unique steps, sessions, delays and stalls by date/hour (Europe/Berlin).
- `error-taxonomy.csv`: failure codes, HTTP status and limit source across attempts, retries and turn endings.
- `cache-gap-bins.csv`: token-weighted cache hit rate by inter-request gap (successful messages only).
- `performance-by-hour.csv`: median/p90 TTFT and generation time by hour.
- `cost-concentration.csv`: share of current-price cost in the most expensive sessions.
- `role-metrics.csv`, `class-metrics.csv`: role and heuristic workload-class aggregates.

## Routing artifacts

- `routing-strategies.csv`: cloudflare-only, per-request fallback, session-persistent failover, all-sessions provider, automatic allowlist bounds, concurrency spillover and time-window spillover.
- `routing-sensitivity.csv`: cache-factor and fallback-success-probability sensitivity for session-persistent failover.

## Figures

`figures/` contains dependency-free SVG charts: rate limits by hour, cache hit by gap, performance by hour, cost concentration, provider costs with and without cache loss, and required cache hit rate by provider.

## Important interpretation notes

- All alternative-provider costs are counterfactual and hold the historical token volumes fixed.
- Cache hit rates, quality, availability and latency of alternative providers are not observed for this workload.
- Performance and uptime values are point-in-time snapshots, not historical guarantees.
- The current Cloudflare price is not the historical average price; see `price-history.csv`.
- The model-level OpenRouter price is the cheapest endpoint, not the Cloudflare price.
