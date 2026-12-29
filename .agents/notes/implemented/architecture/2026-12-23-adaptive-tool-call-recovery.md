# Agent Note: Adaptive tool-call recovery

Status: implemented

English | [中文](2026-12-23-adaptive-tool-call-recovery.zh.md)

## Problem

A completed provider response can carry a tool call whose argument text is not one JSON object. The adapter rejects the attempt before any tool runs, but the failed attempt is not model-visible. The retry executor treated `INVALID_TOOL_ARGUMENTS` like a transient provider failure: it re-sent the same request with backoff, the model repeated the same kind of call, and the finite budget ended the turn. The user had to continue manually, and every attempt spent another provider request. The failure also duplicated the received argument text into retry and turn diagnostics, while the provider's terminal reason could be replaced by the adapter's argument error.

## Decision

**Keep request recovery in `dsh-llm-retry`, but select the strategy from the failure class.**

- `INVALID_TOOL_ARGUMENTS` is model-correctable. The executor appends one durable `user/message` with source kind `llm-recovery` before retrying. The notice names the tool, argument problem, and received length, states that no tool was executed, and never repeats the received arguments or parser text. A repeated provider-neutral failure signature escalates the notice.
- The source kind is not `user`. Core Chat, session-title generation, the continuation projection, and the local `dsh-context` plugin classify the message as harness-injected context rather than human input, and its text begins with `Harness recovery notice:` so the model can make the same distinction. It grants no authority and is not a system or developer instruction.
- Corrective recovery uses zero delay and the existing `maxRetries` budget. It adds no configuration and no second retry mechanism. Transient codes keep their existing provider-routed backoff, `Retry-After` handling, and unchanged-request behavior.
- The notice is logged and therefore model-visible on the retried request. Already-recorded tool results remain in surface history, and the failed attempt's stream stays in `assistant/attempt` outside model history. No assistant tool call or tool result is fabricated.
- `LlmFailure` carries optional `toolCall` facts and the provider's terminal reason. The pi-ai and DeepSeek adapters classify rejected completed arguments and produce a safe message without echoing the argument text. A provider terminal failure such as `length`, `error`, `aborted`, `pending`, or `deferred` stays authoritative instead of becoming `INVALID_TOOL_ARGUMENTS`.
- `llm/retry` records the selected `strategy`, consecutive `repeat` count, and the durable `feedbackSeq` when a notice was written. The existing session telemetry and retry projection consume these fields without a parallel observability channel.

## Alternatives considered

**Keep blind retries and raise the budget.** The request and history are unchanged, so a model that produced truncated arguments is asked to do the same thing again. Raising the budget spends more requests without giving the model a reason to change its approach.

**Repair or complete the received JSON automatically.** The safety rules forbid executing incomplete or syntactically invalid arguments and forbid heuristic completion. Repair would also hide the fact that the provider response was incomplete and could turn a malformed call into a different operation.

**Add a separate recovery plugin.** The retry executor already owns the durable retry chain, provider policy, backoff, cancellation, and budget. A second listener would need to coordinate waterfall order and duplicate budget accounting, and providers could observe two different retry owners.

**Add provider- or model-specific prompt instructions.** A blanket instruction would affect the normal path, couple the harness to one provider's failure behavior, and still not supply the concrete diagnostic the model needs after a rejected call. The targeted notice is emitted only when a completed call is rejected.

**Stop retrying `INVALID_TOOL_ARGUMENTS` entirely.** This avoids the wasted requests but gives up recoverable cases where the model can split a large call or choose another tool after feedback. The finite normal budget keeps the recovery bounded.

## Consequences

Corrective recovery adds one small user message per failed attempt, at the end of the request. The prefix before the failed attempt is unchanged, so provider cache reuse remains available. The model can see why the call was rejected and can change its tool choice or decomposition; the retry still occurs in the same open turn with all earlier tool results intact.

The normal retry budget now bounds both transient and corrective recovery. Always mode remains an explicit unbounded provider policy for transient failures; model-correctable feedback is capped at three corrective retries so repeated invalid arguments cannot grow context or cost without limit. Raw argument text remains in the durable `assistant/attempt` stream for replay and diagnosis, but failure messages, retry events, and recovery notices carry only structured facts and the received length; parser text is never persisted or exposed.

Compaction treats the notice as ordinary surface context and may summarize it; the source kind remains durable in the session log. Replay and restart preserve the source kind and the optional retry fields, and the retry projection rebuilds its corrective count from the durable events.

Schema-invalid arguments are still handled by the tool pipeline as model-visible `tool/result` errors; they do not become request retries. Protocol failures other than rejected completed tool arguments keep their existing transient treatment.

## Testing

Deterministic mock-provider tests cover feedback-sensitive recovery, repeated-failure escalation and exhaustion, transient retries without a recovery notice, preserved tool results and no duplicate execution, schema-invalid tool results, provider-failure preservation, and safe structured failure normalization. The existing LLM, retry, adapter, and agent-loop suites pass with these additions.
