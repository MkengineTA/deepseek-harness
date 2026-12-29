# DSH local advisors

English | [中文](README.zh.md)

Provider Advisor and Efficiency Auditor turn existing DSH metadata into repeatable local reports. They do not call a model, edit a profile, change routing, or write to the session store.

## Inputs and outputs

The analyzers share one aggregate schema and read the DSH session store, Phase 1 `telemetry.jsonl`, an optional local generation export or Phase 2 cost-observer log, optional coarse quality counts, and public provider snapshots. They never upload session metadata or generation IDs.

Session files are read with `zstd -dc` or as plain JSONL. The analyzer keeps tool arguments and tool-result text in memory only long enough to count exact duplicate signatures, result length, and matched tool duration. It does not emit argument hashes, session IDs, generation IDs, prompts, reasoning text, titles, result text, or file paths.

Report and notification state are written under a user-owned directory with mode `0700`; files use mode `0600`. The default output is `~/.local/state/dsh-local-advisors`, which is separate from DSH runtime and Session storage. A run refuses a session root, session file, output directory, telemetry file, quality file, generation export, or cost-observer log that is not private and user-owned.

## Provider Advisor

Refresh public provider metadata for one explicitly supplied public model ID. The request sends only that public model ID to OpenRouter’s public endpoint catalog; it sends no API key or DSH usage data.

```sh
python3 research/dsh-local-advisors/dsh_advisors.py fetch-market \
  --model synthetic/public-model \
  --out ~/.local/state/dsh-local-advisors/market.json
```

The Advisor applies the measured token mix for the exact model to current per-endpoint prices only when input, output, cache-read, and cache-write usage are reported for every call. In DSH usage, `inputTokens` is uncached input; cache-read and cache-write tokens are added as separate priced components. Empirical provider ranks require actual bills joined to Session response IDs from an already-local `generations.jsonl` export or Phase 2 cost-observer log; cost is ranked per billed call so call volume alone cannot move a provider up or down. It does not fetch generation IDs or infer billed cost from a local tariff.

Endpoints appear in the empirical ranking only when the exact provider/model has at least 30 observed calls, at least 30 coarse quality outcomes with 95% acceptance observed within 28 days, 90% actual-cost coverage, observed latency, a known rate limit, current availability, fp8-or-better quantization, tool support, a recorded public policy that disables both provider and OpenRouter training and prompt retention, and verified ZDR. The public policy record is provider metadata, not a contractual guarantee.

Public uptime, latency, and throughput fields are included when OpenRouter exposes them. The observed latency p95 uses a deterministic sample capped at 512 durations per provider/model.

Endpoints that pass the privacy and capability checks but lack workload qualification appear separately as counterfactual cost candidates. Their modeled cost does not establish quality, actual cache behavior, rate limits, or live performance. Unknown fields remain unknown; they do not pass an empirical qualification check. When a previous snapshot is supplied, reports detect qualified-rank changes, material price changes, and new security-eligible endpoints. A local billing difference of at least five percent creates a deduplicated alert when both billed and estimated cost are available for the same telemetry calls.

For compatibility with the Provider Economics work, `--market` also accepts its local `data/sources` directory when it contains `or_endpoints.json` and `all_providers.json`. No report or source dataset from that research is copied into this repository.

## Efficiency Auditor

The Auditor reads durable Session events and existing local telemetry. It reports cache-read and reasoning tokens with reported and missing counts, actual billing when locally available, local tariff deviations when both values exist on the same telemetry row, bounded retry activity, tool-result sizes, matched tool wall time, repeated identical tool-call signatures, compaction summaries, repeated subagent modes, and helper-model costs grouped by subagent or auxiliary purpose when actual billing is present. Reasoning-effort labels are reduced to a fixed set before reporting. Per-session duplicate-signature and pending tool-timing maps cap at 10,000 entries; the report marks incomplete counts when either cap is reached.

It compares the latest seven complete UTC days with the prior seven days and includes a trailing 28-day window. A cache warning requires at least 100 calls in each seven-day window and a five percentage-point decline. Its dollar estimate uses current public endpoint prices and is labeled counterfactual. Retry and tool recommendations report measured tokens or wall time where the Session log contains them; they leave cost unknown when actual billed cost cannot be matched.

Repeated tool-call signatures and repeated subagent modes are review signals. They do not prove waste. The report ranks recommendations by evidence and likely economic impact and lists quality risk and implementation effort. It never applies a recommendation.

## Combined analysis

```sh
python3 research/dsh-local-advisors/dsh_advisors.py analyze \
  --market ~/.local/state/dsh-local-advisors/market.json \
  --previous-market ~/.local/state/dsh-local-advisors/market-previous.json \
  --generations ~/.local/state/dsh-provider-economics/generations.jsonl \
  --quality ~/.local/state/dsh-local-advisors/quality.jsonl \
  --output-dir ~/.local/state/dsh-local-advisors
```

The combined command runs both modules by default. Pass `--module provider-advisor` or `--module efficiency-auditor` to write only one module’s report section; both reuse the same local Session and telemetry aggregates.

Pass `--cost-observer PATH` to read an existing private Phase 2 observer file or its private log directory. The analyzer consumes only completed response cost, provider, model, and generation ID fields; it ignores request hashes and does not start the observer.

The quality file contains only one aggregate row per model/provider with `samples`, `accepted`, and an ISO `observedAt` date; it must not contain task text or session identifiers. Omit it until a local, documented quality-labeling process exists. Generation exports and Phase 2 observer logs are optional read-only inputs; this command does not run `fetch_generations.py` or enable the observer.

The CLI prints a local summary and returns exit code `3` for a new market or billing alert. The default quiet period suppresses an identical alert for seven days. A local scheduler can use that exit code for a desktop notification, but this repository does not install a timer or notification service.

## Limits

The Phase 1 telemetry plugin does not itself record actual provider bills. Same-row telemetry billing can support the Auditor’s tariff comparison, but it does not qualify a provider rank without an exact Session response-ID join. Without an existing generation export or Phase 2 observer log, the Advisor reports empirical billed cost as missing. It never calls OpenRouter’s generation-details endpoint to recover historical costs.

Session data, generation IDs, and local reports stay in the local analysis process and private state directory. Public market refreshes read only public endpoint and provider-policy metadata and perform no inference.

Run the deterministic synthetic tests with:

```sh
cd research/dsh-local-advisors
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_dsh_advisors.py
```
