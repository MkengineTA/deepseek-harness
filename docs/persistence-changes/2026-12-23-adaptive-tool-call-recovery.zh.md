---
description: "记录持久化类型更改及其兼容性确认。"
kind: persistence-change
---

# 2026-12-23-adaptive-tool-call-recovery

[English](2026-12-23-adaptive-tool-call-recovery.md) | 中文

## 概述

为 LLM 失败增加可选的结构化工具调用参数事实与提供方终态原因，为 llm/retry 增加可选恢复策略字段，并增加仅作归因的 llm-recovery 用户消息来源 kind。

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
## 兼容性

已有记录仍然有效：所有新增失败与重试字段都是可选的，不认识它们的读取器会保留失败与重试链而不解释这些字段。旧读取器会把缺少 strategy 或 repeat 的重试事件视为普通重试，把 llm-recovery 消息视为普通不透明用户上下文；该来源 kind 不携带权限、校验或回放要求，因此回放与继续逻辑仍把原始人类输入视为已接纳工作。新读取器只在字段存在时解释这些可选事实；缺失表示旧式退避恢复且没有结构化工具调用分类。

<a id="verification"></a>
## 验证

pnpm exec vitest run packages/llm/llm/tests packages/llm/llm-retry/tests packages/llm/llm-pi-ai/tests packages/llm/llm-deepseek/tests packages/core/agent-loop/tests：2333 个测试通过。pnpm run build:native-system：构建 linux-x64 system.node。

<a id="dev-note"></a>
## 开发备注

无。
