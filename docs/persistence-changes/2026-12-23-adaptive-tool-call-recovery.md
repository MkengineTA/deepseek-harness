---
description: "Records a persistence type transition and its compatibility acknowledgement."
kind: persistence-change
---

# 2026-12-23-adaptive-tool-call-recovery

English | [中文](2026-12-23-adaptive-tool-call-recovery.zh.md)

## Summary

Adds optional structured tool-call argument facts and provider terminal reason to LLM failures, optional recovery strategy fields to llm/retry, and the attribution-only llm-recovery user-message source kind.

## Table of Contents

- [Declaration](#declaration)
- [Compatibility](#compatibility)
- [Verification](#verification)
- [Dev Note](#dev-note)

<a id="declaration"></a>
## Declaration

```yaml persistence-change
schemaVersion: 1
id: 2026-12-23-adaptive-tool-call-recovery
baseline: false
changes:
  - root: "event:agent/inbox/spliced"
    previous: "2026-11-25-latest-reminder-source"
    after: "24caa02ab16f2135ddef6ad0474944b491ccd938df83e14cf5d9690f2f71b34b"
    decision: same-version
  - root: "event:assistant/attempt"
    previous: "2026-12-23-max-tokens-lowered-cap"
    after: "a28f85f9f06fdf21f839fab276ab2d516eb0436e1ea24b084bb1c3406fe6b874"
    decision: same-version
  - root: "event:assistant/message"
    previous: "2026-12-23-max-tokens-lowered-cap"
    after: "8a813fce42b9ad9cb1d1a518afb3b4470eb2bc12495da9dbce3c33bd0d2853d8"
    decision: same-version
  - root: "event:developer/message"
    previous: "2026-11-25-latest-reminder-source"
    after: "6af378940a9ac364024a956853773511d34d34f7d7325d732a152ed02ff950c7"
    decision: same-version
  - root: "event:llm/retry"
    previous: "2026-12-21-response-identifiers"
    after: "4c2ff2ade0f2ad965206315f4afebfa6a126da39f57bb7bb8757a480f1f71753"
    decision: same-version
  - root: "event:session/title-llm-request"
    previous: "2026-11-25-latest-reminder-source"
    after: "966d34804de93d17ac18b00a57aa24fd09dd7e2aa6251003c5a431fce66b5286"
    decision: same-version
  - root: "event:turn/end"
    previous: "2026-12-21-response-identifiers"
    after: "636ac747685003fad7d7633da91be05fc0834a64ef11d1d82f5ea55554b590ec"
    decision: same-version
  - root: "event:user/message"
    previous: "2026-11-25-latest-reminder-source"
    after: "e10024d715d29d0c92882cde02e12502c585b69e5c3237fea73e50f3eb09298f"
    decision: same-version
```

<a id="compatibility"></a>
## Compatibility

Existing records remain valid: every added failure and retry field is optional, and readers that do not know them preserve the failure and retry chain without interpreting them. Older readers see a retry event without strategy or repeat as a normal retry, and an llm-recovery message as ordinary opaque user context; the source kind carries no authority, validation, or replay requirement, so replay and continuation logic continue to treat the original human input as the admitted work. New readers interpret the optional facts only when present; absence means legacy backoff recovery and no structured tool-call classification.

<a id="verification"></a>
## Verification

pnpm exec vitest run packages/llm/llm/tests packages/llm/llm-retry/tests packages/llm/llm-pi-ai/tests packages/llm/llm-deepseek/tests packages/core/agent-loop/tests: 2333 tests passed. pnpm run build:native-system: built linux-x64 system.node.

<a id="dev-note"></a>
## Dev Note

None.
