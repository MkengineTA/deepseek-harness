/**
 * Provider-routed model-request retry policy on the agent loop's request
 * recovery extension point. Each scheduled retry is durable before its cancellable wait.
 *
 * @module @deepseek-ai/dsh-llm-retry
 */

import { randomUUID } from 'node:crypto'
import type { Context } from '@deepseek-ai/cordis'
import z from '@deepseek-ai/schemastery'
import { z as zod } from 'zod'
import type { Agent, RequestFinishAction, RequestFinishPayload } from '@deepseek-ai/dsh-agent'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import type {
  ContextFormed,
  LlmFailure,
  ResolvedRetryPolicy,
  ToolCallArgumentProblem,
  UserMessage,
} from '@deepseek-ai/dsh-llm'
import type { SessionSeq } from '@deepseek-ai/dsh-session/types'
import type {} from '@deepseek-ai/dsh-session-projection'
import { brandString } from '@deepseek-ai/dsh-brand'
import type { RetryId } from './brand.ts'
import type { LlmRetryEventData } from './types.ts'

declare module '@deepseek-ai/dsh-llm' {
  interface MessageSourceMap {
    /**
     * Model-visible notice that a failed request is retried with corrective feedback.
     * The source carries the recovery class, attempt number, and presentation
     * summary; the message text is the exact feedback delivered to the model.
     * @persistenceAttribution
     */
    'llm-recovery': {
      readonly kind: 'llm-recovery'
      readonly recovery: 'tool-arguments'
      readonly attempt: number
    } & ContextFormed
  }
}

export type { LlmRetryEventData, LlmRetryStartedEventData } from './types.ts'
export { RetryId } from './brand.ts'

export const name = 'llm-retry'
export const inject = ['agents', 'sessionProjections']

/** This policy executor has no config; providers own `retryPolicy`. */
export type Config = Readonly<Record<string, never>>

/** Runtime schema for {@link Config}. */
export const Config = z.object({}) as unknown as z<Config>

function validateConfig(config: Config): void {
  const [key] = Object.keys(config)
  if (key === undefined) return
  if (key === 'retryPolicy') {
    throw new Error('llm-retry: retryPolicy belongs under each provider configuration')
  }
  throw new Error(`llm-retry: unknown key "${key}"`)
}

/** Non-serializable hooks used to make timing policy deterministic in tests. */
export interface RetryInternals {
  /** Random sample in the inclusive zero-to-one range used for jitter. */
  random?: () => number
}

type DownstreamOutcome =
  | { readonly type: 'decision'; readonly decision: RequestFinishAction }
  | { readonly type: 'error'; readonly error: unknown }

async function settleDownstream(
  next: () => Promise<RequestFinishAction>,
): Promise<DownstreamOutcome> {
  try {
    return { type: 'decision', decision: await next() }
  } catch (error: unknown) {
    return { type: 'error', error }
  }
}

function localDelay(config: ResolvedRetryPolicy, retry: number, random: () => number): number {
  const exponent = Math.min(retry - 1, 1024)
  const exponential = Math.min(config.initialDelayMs * 2 ** exponent, config.maxDelayMs)
  const jitter = 1 - config.jitterRatio + 2 * config.jitterRatio * random()
  return Math.min(exponential * jitter, config.maxDelayMs)
}

function retryPolicyKey(policy: ResolvedRetryPolicy): string {
  return policy.mode === 'always'
    ? JSON.stringify([policy.mode, policy.initialDelayMs, policy.maxDelayMs, policy.jitterRatio])
    : JSON.stringify([
      policy.mode,
      policy.maxRetries,
      [...policy.retryableCodes].sort(),
      policy.initialDelayMs,
      policy.maxDelayMs,
      policy.jitterRatio,
    ])
}

function retryStateKey(provider: string, policyKey: string): string {
  return JSON.stringify([provider, policyKey])
}

type RecoveryStrategy = 'backoff' | 'feedback'

/**
 * Safety bound for corrective feedback when the provider policy has no finite
 * retry limit. Normal mode remains bounded by its configured `maxRetries`.
 */
const MAX_ALWAYS_CORRECTIVE_RETRIES = 3

/** Stable, content-free key for comparing consecutive failures in one retry chain. */
function failureSignature(failure: LlmFailure): string {
  return JSON.stringify([
    failure.code,
    failure.status ?? null,
    failure.toolCall?.toolName ?? null,
    failure.toolCall?.problem ?? null,
  ])
}

/** Rejected completed tool arguments are model-correctable; all other failures are transient. */
function recoveryStrategy(failure: LlmFailure): RecoveryStrategy {
  return failure.code === 'INVALID_TOOL_ARGUMENTS' ? 'feedback' : 'backoff'
}

const TOOL_ARGUMENT_PROBLEM_LABELS: Readonly<Record<ToolCallArgumentProblem, string>> = {
  'incomplete-json': 'incomplete JSON arguments',
  'not-object': 'tool arguments that are not one JSON object',
  'invalid-json': 'invalid JSON arguments',
}

function toolArgumentProblemLabel(problem: ToolCallArgumentProblem | undefined): string {
  return problem === undefined ? 'invalid arguments' : TOOL_ARGUMENT_PROBLEM_LABELS[problem]
}

/**
 * Build the model-visible recovery notice for a rejected completed tool call.
 * It names the tool, failure class, and received length without repeating the
 * received arguments or parser text.
 */
function recoveryMessage(
  failure: LlmFailure,
  retry: number,
  repeat: number,
  policy: ResolvedRetryPolicy,
): UserMessage {
  const tool = failure.toolCall
  const subject = tool === undefined ? 'a tool call' : `tool call "${tool.toolName}"`
  const problem = toolArgumentProblemLabel(tool?.problem)
  let facts = problem
  if (tool !== undefined) {
    facts = `${problem}; received ${tool.receivedLength} characters`
  }
  const guidance = repeat > 1
    ? `The same failure has occurred ${repeat} times in a row. Change the approach: use smaller tool calls, split the operation, or choose another tool.`
    : 'Continue the task from the current session history. If the call is large, split it into smaller tool calls or choose another tool.'
  const budget = policy.mode === 'normal' ? ` (${retry}/${policy.maxRetries})` : ''
  return createUserMessage({
    content: [{
      type: 'text',
      text: `Harness recovery notice: the previous response was rejected before any tool ran: ${subject} had ${facts}. No tool was executed. ${guidance}`,
    }],
    source: {
      kind: 'llm-recovery',
      recovery: 'tool-arguments',
      attempt: retry,
      form: 'notice',
      summary: `Tool arguments rejected; retrying${budget}`,
    },
  })
}

function cancellableDelay(delayMs: number, signal: AbortSignal): Promise<boolean> {
  if (signal.aborted) return Promise.resolve(false)
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve(true)
    }, delayMs)
    function onAbort(): void {
      clearTimeout(timer)
      resolve(false)
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

interface RetryStateEntry {
  retry: number
  retryId: RetryId
  failureKey?: string
  repeat?: number
  corrective?: number
}

type LlmRetryState = Record<string, RetryStateEntry>

// The cast bridges the branded retry id, which Zod cannot express directly.
const llmRetryStateSchema: zod.ZodType<LlmRetryState> = zod.record(zod.string(), zod.object({
  retry: zod.number().int().nonnegative(),
  retryId: zod.string(),
  failureKey: zod.string().optional(),
  repeat: zod.number().int().positive().optional(),
  corrective: zod.number().int().nonnegative().optional(),
})) as unknown as zod.ZodType<LlmRetryState>

/**
 * Install provider-routed normal or unbounded request recovery.
 * Recovery admitted during activation awaits projection registration. A
 * registration failure propagates; cancellation or disposal suppresses retries.
 * @param ctx - plugin context that owns the listener and active waits.
 * @param config - empty executor config; provider registrations own policy.
 * @param internals - non-serializable deterministic hooks for tests.
 * @returns when recovery listeners and their projection are ready.
 */
export async function apply(ctx: Context, config: Config = {}, internals: RetryInternals = {}): Promise<void> {
  validateConfig(config)
  const projectionReady = ctx.sessionProjections.register({
    key: 'llmRetry',
    stateVersion: 3,
    stateSchema: llmRetryStateSchema,
    init: () => ({}),
    apply: (state, event) => {
      if (event.type === 'step/start' || event.type === 'turn/end') return {}
      if (event.type !== 'llm/retry') return state
      const key = retryStateKey(event.data.provider, event.data.policyKey)
      const entry = state[key]
      if (entry?.retry === event.data.retry && entry.retryId === event.data.retryId) return state
      const failureKey = failureSignature(event.data.failure)
      const repeat = event.data.repeat
        ?? (entry?.failureKey === failureKey ? (entry.repeat ?? 1) + 1 : 1)
      const corrective = (entry?.corrective ?? 0)
        + (event.data.strategy === 'feedback' ? 1 : 0)
      return {
        ...state,
        [key]: { retry: event.data.retry, retryId: event.data.retryId, failureKey, repeat, corrective },
      }
    },
  })
  const random = internals.random ?? Math.random
  const lifetime = new AbortController()
  const active = new Set<Promise<RequestFinishAction>>()

  function track(operation: Promise<RequestFinishAction>): Promise<RequestFinishAction> {
    const tracked = operation.finally(() => active.delete(tracked))
    active.add(tracked)
    return tracked
  }

  async function backoff(
    agent: Agent,
    turn: number,
    step: number,
    failure: LlmFailure,
    provider: string,
    policy: ResolvedRetryPolicy,
    policyKey: string,
    retry: number,
    retryId: RetryId,
    delayMs: number,
    strategy: RecoveryStrategy,
    repeat: number,
    feedbackSeq: SessionSeq | undefined,
    signal: AbortSignal,
  ): Promise<RequestFinishAction> {
    const fusedSignal = AbortSignal.any([signal, lifetime.signal])
    const recoveryFields = {
      strategy,
      repeat,
      ...feedbackSeq === undefined ? {} : { feedbackSeq },
    }
    const eventData: LlmRetryEventData = policy.mode === 'normal'
      ? {
        retryId,
        turn,
        step,
        provider,
        mode: policy.mode,
        policyKey,
        retry,
        maxRetries: policy.maxRetries,
        delayMs,
        ...recoveryFields,
        failure,
      }
      : {
        retryId,
        turn,
        step,
        provider,
        mode: policy.mode,
        policyKey,
        retry,
        delayMs,
        ...recoveryFields,
        failure,
      }
    agent.session.append('llm/retry', eventData)
    if (delayMs > 0) {
      if (!await cancellableDelay(delayMs, fusedSignal)) return
    } else if (fusedSignal.aborted) {
      return
    }
    agent.session.append('llm/retry-started', { retryId, turn, step, retry })
    return { kind: 'retry' }
  }

  async function recover(
    { agent, turn, step, config: { provider }, reason, retryPolicy: policy, signal }: RequestFinishPayload,
    next: () => Promise<RequestFinishAction>,
  ): Promise<RequestFinishAction> {
    if (reason.kind !== 'error' && reason.kind !== 'aborted') return next()
    const { failure } = reason
    if (policy === undefined) return next()
    const llmRetryProjectionHandle = await projectionReady
    if (signal.aborted || ctx.fiber.uid === null || lifetime.signal.aborted) return
    let downstreamDecision: RequestFinishAction
    if (policy.mode === 'always') {
      const fusedSignal = AbortSignal.any([signal, lifetime.signal])
      // The loop and plugin lifetime stay open until delegated recovery settles.
      // An abort then wins before the decision or fallback can mutate later state.
      const downstream = await settleDownstream(next)
      if (fusedSignal.aborted) return
      if (downstream.type === 'error') {
        ctx.logger.warn(
          `llm-retry: provider "${provider}" always policy ignored a downstream recovery failure: %o`,
          downstream.error,
        )
      }
      if (downstream.type === 'decision' && downstream.decision?.kind === 'retry') {
        return downstream.decision
      }
      downstreamDecision = downstream.type === 'decision' ? downstream.decision : undefined
    } else if (!policy.retryableCodes.includes(failure.code)) {
      return next()
    }

    const policyKey = retryPolicyKey(policy)
    const retryState = llmRetryProjectionHandle.stateOf(agent.session)
    const previous = retryState[retryStateKey(provider, policyKey)]
    const previousRetry = previous?.retry ?? 0
    if (policy.mode === 'normal' && previousRetry >= policy.maxRetries) return next()
    const retry = previousRetry + 1
    const retryId = previous?.retryId ?? brandString<RetryId>(randomUUID())
    const strategy = recoveryStrategy(failure)
    const failureKey = failureSignature(failure)
    const repeat = previous?.failureKey === failureKey ? (previous.repeat ?? 1) + 1 : 1
    if (policy.mode === 'always'
      && strategy === 'feedback'
      && (previous?.corrective ?? 0) >= MAX_ALWAYS_CORRECTIVE_RETRIES) {
      ctx.logger.warn(
        `llm-retry: provider "${provider}" exhausted ${MAX_ALWAYS_CORRECTIVE_RETRIES} corrective retries for INVALID_TOOL_ARGUMENTS; failing the turn`,
      )
      return downstreamDecision
    }
    const feedbackSeq = strategy === 'feedback'
      ? agent.session.append(
        'user/message',
        recoveryMessage(failure, retry, repeat, policy),
        { surfaceOp: 'append' },
      ).seq
      : undefined
    let delayMs: number
    if (strategy === 'feedback') {
      delayMs = 0
    } else if (failure.providerRetryAfterMs !== undefined
      && Number.isFinite(failure.providerRetryAfterMs)
      && failure.providerRetryAfterMs > 0) {
      if (failure.providerRetryAfterMs > policy.maxDelayMs) {
        if (policy.mode === 'normal') return next()
        delayMs = localDelay(policy, retry, random)
      } else {
        delayMs = failure.providerRetryAfterMs
      }
    } else {
      delayMs = localDelay(policy, retry, random)
    }

    return backoff(
      agent, turn, step, failure, provider, policy, policyKey,
      retry, retryId, delayMs, strategy, repeat, feedbackSeq, signal,
    )
  }

  const disposeListener = ctx.on('agent/request-finish', (
    payload,
    next: () => Promise<RequestFinishAction>,
  ) => {
    return track(recover(payload, next))
  })

  ctx.effect(() => async () => {
    disposeListener()
    lifetime.abort(new Error('llm-retry plugin disposed'))
    await Promise.allSettled([...active])
  }, 'llm-retry: abort and drain active recovery')
  await projectionReady
}
