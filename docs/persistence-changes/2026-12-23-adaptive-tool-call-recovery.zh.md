---
description: "记录持久化类型更改及其兼容性确认。"
kind: persistence-change
---

# 2026-12-23-adaptive-tool-call-recovery

[English](2026-12-23-adaptive-tool-call-recovery.md) | 中文

## 概述

为 LLM 失败增加可选的结构化工具调用事实和提供方停止原因，为重试增加可选恢复字段，并增加仅用于归属的恢复来源类型。

## 目录

- [声明](#declaration)
- [兼容性](#compatibility)
- [验证](#verification)
- [开发备注](#dev-note)

<a id="declaration"></a>
## 声明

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
## 兼容性

先前接受的记录保持不变。dsh-v0.3.0-rc.4 的 Session seed validator 接受了带有未知非空来源类型的合成 user/message 记录，以及带有可选恢复字段的现有 llm/retry 记录。新读取器在这些字段缺失时保留先前的重试行为。恢复来源不增加授权、来源专属验证或重放状态，因此旧读取器仍将其保留为普通用户上下文。Session 格式版本保持不变。

<a id="verification"></a>
## 验证

dsh-v0.3.0-rc.4 的 Session seed validator 接受了合成未知来源记录和扩展重试记录。适配后的 RC1 定向套件运行 35 个文件：1,384 项通过，2 项跳过。

<a id="dev-note"></a>
## 开发备注

无。
