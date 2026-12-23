import type { LlmFailure } from '@deepseek-ai/dsh-llm/types'
import type { SessionSeq } from '@deepseek-ai/dsh-session/types'
import type { RetryId } from './brand.ts'

export type { RetryId }

declare module '@deepseek-ai/dsh-session/types' {
  interface SessionEventMap {
    /** Durable, non-surface record of one provider-routed retry scheduled after a failed request attempt. */
    'llm/retry': LlmRetryEventData
    /** Durable transition written after a retry wait succeeds and before the next request attempt starts. */
    'llm/retry-started': LlmRetryStartedEventData
  }
}

/** Durable payload recorded before one provider-routed model-request retry wait. */
export type LlmRetryEventData =
  | {
    retryId: RetryId
    turn: number
    step: number
    provider: string
    mode: 'normal'
    policyKey: string
    retry: number
    maxRetries: number
    delayMs: number
    /** Recovery strategy selected for this failed attempt; absent in legacy records. */
    strategy?: 'backoff' | 'feedback'
    /** Consecutive retries with the same provider-neutral failure signature, including this one. */
    repeat?: number
    /** Durable user-message seq carrying model-visible recovery feedback. */
    feedbackSeq?: SessionSeq
    failure: LlmFailure
  }

  | {
    retryId: RetryId
    turn: number
    step: number
    provider: string
    mode: 'always'
    policyKey: string
    retry: number
    delayMs: number
    /** Recovery strategy selected for this failed attempt; absent in legacy records. */
    strategy?: 'backoff' | 'feedback'
    /** Consecutive retries with the same provider-neutral failure signature, including this one. */
    repeat?: number
    /** Durable user-message seq carrying model-visible recovery feedback. */
    feedbackSeq?: SessionSeq
    failure: LlmFailure
  }

/** Durable transition recorded after one retry delay completes. */
export interface LlmRetryStartedEventData {
  retryId: RetryId
  turn: number
  step: number
  retry: number
}
