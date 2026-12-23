---
description: "记录持久化类型更改及其兼容性确认。"
kind: persistence-change
---

# 2026-12-23-adaptive-tool-call-recovery

[English](2026-12-23-adaptive-tool-call-recovery.md) | 中文

## 概述

为 LLM 失败增加可选的结构化工具调用参数事实（工具名、固定问题类别、接收长度）与提供方终态原因，为 llm/retry 增加可选恢复策略字段，并增加仅作归因的 llm-recovery 用户消息来源 kind。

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
## 兼容性

已有记录仍然有效：所有新增失败与重试字段都是可选的，不认识它们的读取器会保留失败与重试链而不解释这些字段。旧读取器会把缺少 strategy 或 repeat 的重试事件视为普通重试，把 llm-recovery 消息视为普通不透明用户上下文；该来源 kind 不携带权限、校验或回放要求，因此回放与继续逻辑仍把原始人类输入视为已接纳工作。结构化工具调用事实只包含工具名、固定问题类别与接收长度，绝不包含原始参数或解析器文本。本记录描述相对于已接受基线的净变更；较早未合并修订中的中间 detail 字段不属于本次迁移。

<a id="verification"></a>
## 验证

pnpm exec vitest run packages/llm/llm/tests packages/llm/llm-retry/tests packages/llm/llm-pi-ai/tests/completed-tool-arguments.spec.ts packages/llm/llm-pi-ai/tests/convert.spec.ts packages/llm/llm-deepseek/tests/stream.spec.ts：567 个测试通过。完整相关测试套件、类型检查、lint、构建与快照结果记录在 pull request 中。

<a id="dev-note"></a>
## 开发备注

无。
