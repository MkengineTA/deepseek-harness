---
description: "Records a persistence type transition and its compatibility acknowledgement."
kind: persistence-change
---

# 2026-12-23-adaptive-tool-call-recovery

English | [中文](2026-12-23-adaptive-tool-call-recovery.zh.md)

## Summary

Adds optional structured tool-call failure facts, provider stop reason, retry recovery fields, and an attribution-only recovery source kind.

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
    previous: "2026-12-16-browser-screenshot-css-viewport"
    after: "431ea3295e585ee6b77adffe1e473052a4ca0359998de2d0a871c5c7b522024a"
    decision: same-version
  - root: "event:assistant/attempt"
    previous: "2026-12-16-browser-screenshot-css-viewport"
    after: "2085c63fb3d0494ca1876f19fb03512462da61fd45095d5a8f7267962120ff4f"
    decision: same-version
  - root: "event:assistant/message"
    previous: "2026-12-16-browser-screenshot-css-viewport"
    after: "4794bb2361e1258aa2f206593306bac205566a20697794795daabcedbdadd044"
    decision: same-version
  - root: "event:developer/message"
    previous: "2026-12-16-browser-screenshot-css-viewport"
    after: "ffcebc99341c7fbab6902e292a976f1095860506bd67b15cde04cb473fb4986a"
    decision: same-version
  - root: "event:llm/retry"
    previous: "2026-12-21-response-identifiers"
    after: "6d409b424e50b20cd368c514815d82ea653195cc172571605d6732636399a010"
    decision: same-version
  - root: "event:session/title-llm-request"
    previous: "2026-12-16-browser-screenshot-css-viewport"
    after: "eb23d0dd5c64d5a7c722482ae9e7b62337d7b6711073c08e3369484e6292cb45"
    decision: same-version
  - root: "event:turn/end"
    previous: "2026-12-21-response-identifiers"
    after: "a4265a1a76b43a8c3f8074531201e1ff35845260d1ea008965c828faf0692795"
    decision: same-version
  - root: "event:user/message"
    previous: "2026-12-16-browser-screenshot-css-viewport"
    after: "1fd90815295089d2d427ce6ea51ae1341598cfcd7ed1dc5d74fa435df7b8df05"
    decision: same-version
```

<a id="compatibility"></a>
## Compatibility

Previously accepted records remain unchanged. The dsh-v0.3.0-rc.4 Session seed validator accepted synthetic user/message records with an unknown non-empty source kind and existing llm/retry records with the optional recovery fields. New readers preserve the previous retry behavior when those fields are absent. The recovery source adds no authority, source-specific validation, or replay state, so older readers retain it as ordinary user context. The Session format version remains unchanged.

<a id="verification"></a>
## Verification

The dsh-v0.3.0-rc.4 Session seed validator accepted synthetic unknown-source and retry-extension records. The adapted RC1 focused suite ran 35 files: 1,384 passed and 2 skipped.

<a id="dev-note"></a>
## Dev Note

None.
