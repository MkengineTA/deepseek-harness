---
description: "Records a persistence type transition and its compatibility acknowledgement."
kind: persistence-change
---

# 2026-12-23-adaptive-tool-call-recovery

English | [中文](2026-12-23-adaptive-tool-call-recovery.zh.md)

## Summary

Adds optional structured tool-call argument facts (tool name, fixed problem class, received length) and provider terminal reason to LLM failures, optional recovery strategy fields to llm/retry, and the attribution-only llm-recovery user-message source kind.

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
    after: "4bab0fbef3178969faf83f8c6d8213245cb59ac3c84ce4c6393260e335db613b"
    decision: same-version
  - root: "event:assistant/message"
    previous: "2026-12-23-max-tokens-lowered-cap"
    after: "113d08c907acdbfa442a575b7d6a011271050b22aa4962fb170db7537d6b5f6f"
    decision: same-version
  - root: "event:developer/message"
    previous: "2026-11-25-latest-reminder-source"
    after: "6af378940a9ac364024a956853773511d34d34f7d7325d732a152ed02ff950c7"
    decision: same-version
  - root: "event:llm/retry"
    previous: "2026-12-21-response-identifiers"
    after: "6d409b424e50b20cd368c514815d82ea653195cc172571605d6732636399a010"
    decision: same-version
  - root: "event:session/title-llm-request"
    previous: "2026-11-25-latest-reminder-source"
    after: "966d34804de93d17ac18b00a57aa24fd09dd7e2aa6251003c5a431fce66b5286"
    decision: same-version
  - root: "event:turn/end"
    previous: "2026-12-21-response-identifiers"
    after: "a4265a1a76b43a8c3f8074531201e1ff35845260d1ea008965c828faf0692795"
    decision: same-version
  - root: "event:user/message"
    previous: "2026-11-25-latest-reminder-source"
    after: "e10024d715d29d0c92882cde02e12502c585b69e5c3237fea73e50f3eb09298f"
    decision: same-version
```

<a id="compatibility"></a>
## Compatibility

Existing records remain valid: every added failure and retry field is optional, and readers that do not know them preserve the failure and retry chain without interpreting them. Older readers see a retry event without strategy or repeat as a normal retry, and an llm-recovery message as ordinary opaque user context; the source kind carries no authority, validation, or replay requirement, so replay and continuation logic continue to treat the original human input as the admitted work. The structured tool-call facts contain only a tool name, a fixed problem class, and the received length; they never contain raw arguments or parser text. This record describes the net change from the accepted baseline; an intermediate detail field from an earlier unmerged revision is not part of the transition.

<a id="verification"></a>
## Verification

pnpm exec vitest run packages/llm/llm/tests packages/llm/llm-retry/tests packages/llm/llm-pi-ai/tests/completed-tool-arguments.spec.ts packages/llm/llm-pi-ai/tests/convert.spec.ts packages/llm/llm-deepseek/tests/stream.spec.ts: 567 tests passed. Full relevant suite, typecheck, lint, build and snapshot results are recorded in the pull request.

<a id="dev-note"></a>
## Dev Note

None.
