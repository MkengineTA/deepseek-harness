# DSH upstream update process

English | [中文](upstream-update-process.zh.md)

This reference describes how maintainers detect official DSH releases, review a pinned candidate, integrate deployment extensions, and preserve a safe rollback path. It keeps release selection, compatibility evidence, deployment secrets, and activation approval in separate places.

## Contents

- [Release detection](#release-detection)
- [Staging review](#staging-review)
- [Local adaptations](#local-adaptations)
- [Continuous local analysis](#continuous-local-analysis)
- [Validation and privacy](#validation-and-privacy)
- [Activation and rollback](#activation-and-rollback)
- [Further exploration](#further-exploration)

<a id="release-detection"></a>

## Release detection

[scripts/upstream-baseline.json](../scripts/upstream-baseline.json) pins the official release tag and semantic version. The staging pull request records the full checkout commit. [scripts/upstream-release-status.mjs](../scripts/upstream-release-status.mjs) reads official GitHub release metadata and npm dist-tags, selects the newest stable release or release candidate, and reports whether the pinned baseline is behind or neither npm latest nor next contains the selected version.

Run node scripts/upstream-release-status.mjs for a current status check. Run node scripts/upstream-release-status.mjs --compare <base> <head> to count changed repository paths by review area without sending repository contents to the release service.

The [daily release workflow](../.github/workflows/upstream-release-watch.yml) performs the metadata check with read-only repository permission. A newer release makes the workflow fail visibly; the workflow does not change the baseline, create a branch, open a pull request, install a release, or approve activation.

<a id="staging-review"></a>

## Staging review

Create a dedicated worktree from the exact official tag and record its full commit in the pull request. Compare the current production baseline with the candidate, then review the path report and release notes across adapters, tool parsing and retry, telemetry, compaction, agent lifecycle, sessions, plugin APIs, sandboxing, authorization, credentials, networking, desktop, native code, Python, and build tooling.

Update public APIs and every in-repository consumer together. Re-run persistence catalog generation after Session event changes. Review generated schemas, bilingual documentation, and released-reader behavior instead of resolving generation conflicts by retaining old output.

Keep the candidate reproducible from the official tag and committed patches. Pin dependency changes in the lockfile, state every external private input as an explicit staging prerequisite, and record focused checks against both unmodified upstream and the candidate.

<a id="local-adaptations"></a>

## Local adaptations

Prefer documented configuration and plugin interfaces for deployment routing, passive cache observation, and telemetry choices. Keep deployment route identities and credentials outside this repository; examples and tests use synthetic route identifiers.

Use the route allowlist in [scripts/openrouter-route-guard.ts](../scripts/openrouter-route-guard.ts) to generate provider request rules and a transport guard from the same model/provider pairs. The guard checks the requested model, provider, destination, fallback settings, and redirect policy. Its write commands require a staging root, an exact source fingerprint, a recognized insertion point, and a rollback copy.

Keep provider usage mapping in the LLM adapter that owns the upstream response. Keep invalid tool-argument recovery in the retry capability and persist model-visible recovery feedback before a retry. Change the agent loop only when the documented retry and plugin interfaces cannot provide the required behavior.

For each retained adaptation, name its owning package or deployment overlay, exact upstream compatibility check, failure behavior, and removal condition in the pull request. Do not copy an old patch forward when a current upstream implementation already supplies the behavior; compare its tested behavior and edge cases first.

<a id="continuous-local-analysis"></a>

## Continuous local analysis

[Provider Advisor and Efficiency Auditor](../research/dsh-local-advisors/README.md) use one local aggregate pipeline for provider economics and agent efficiency. The Advisor refreshes public OpenRouter endpoint metadata only for explicitly supplied public model IDs. Empirical ranks require actual bills joined to Session response IDs from an already-local generation export or Phase 2 observer log and compare cost per billed call; unobserved endpoint costs remain counterfactual. Reports compare qualified ranks and market prices with a prior snapshot, identify new security-eligible endpoints, and alert on material billing differences when actual and local estimates are present on the same telemetry row.

The Auditor reads private Session events and available local telemetry without persisting raw prompts, reasoning text, tool arguments, session IDs, or generation IDs. It keeps missing token values separate from reported zero values, compares adjacent seven-day windows, and includes a trailing 28-day window. It reports retries, oversized tool results, duplicate-call signals, compaction, reasoning effort, subagent use, and measured helper-model bills when available.

Reports and alert state stay in a private local directory. Identical alerts have a seven-day quiet period, and exit status `3` marks a new alert for an optional host notification. Local scheduling and desktop notifications remain host configuration; the analysis never changes routing, models, profiles, or active sessions.

<a id="maintenance-priorities"></a>

## Maintenance priorities

Review report findings in this order:

1. Reconcile actual provider bills with local tariff estimates and qualify per-call provider ranks only when bills join exactly to Session response IDs and aggregate quality and security evidence meet the Advisor's documented thresholds.
2. Keep reasoning, cache, and cost usage complete, preserve missing-versus-zero semantics, and validate bounded invalid-tool recovery with Session replay.
3. Check Cloudflare and Morph routes, transport guards, existing engineering plugins, and sandbox and network controls against each suitable upstream candidate in isolated runtime and Session stores.
4. Consider further efficiency changes only when local reports quantify avoidable tokens, actual billed cost, or measured wall time and show the quality risk of the proposed change.

<a id="validation-and-privacy"></a>

## Validation and privacy

Run the same focused suites against the unmodified upstream candidate and the adapted candidate. Cover adapter mapping, malformed tool arguments, retries and recovery, reasoning and cost usage, context compaction, session persistence and replay, plugin configuration, sandbox and network policy, credential handling, and telemetry redaction and opt-out.

Use keyless recorded-session replay and synthetic network fixtures for repeatable checks. Run any real provider smoke only when separately authorized and configured; do not make a paid benchmark a migration requirement.

Check that telemetry opt-out prevents uploads and that session bodies, prompts, tool arguments, and credentials do not enter telemetry, test output, generated artifacts, or pull-request content. Keep private route identifiers, local paths, private manifests, and production session data out of public commits.

Build the candidate from a clean worktree, install it into an isolated staging home, and exercise existing profiles and plugins there. Compare configuration dumps, session replay, security behavior, and focused test results with the unmodified upstream candidate.

<a id="activation-and-rollback"></a>

## Activation and rollback

An upstream release watch never activates a candidate. A human review approves a specific commit only after the staging report names passing checks, known gaps, rollback inputs, and the previous production version.

Before activation, verify that the previous binary can read every Session event written by the candidate, including recovery events. If it cannot, keep the old and new session stores separate or block rollback across the first incompatible write; do not point an older reader at a newer store.

Keep the previous package artifact and profile configuration available for restoration. Roll back by restoring those exact versions and the matching session store, then run a read-only profile and persistence check before resuming work. Never roll back by deleting or rewriting historical Session generations.

<a id="further-exploration"></a>

## Further exploration

- [Testing policy](testing.md) describes the repository's focused, snapshot, and real-provider test tiers.
- [Session format status](session-format-status.md) defines released-reader and migration obligations.
- [Vendor synchronization](../vendor/README.md) defines how pinned Cordis sources are updated.

## Dev Note

None.
