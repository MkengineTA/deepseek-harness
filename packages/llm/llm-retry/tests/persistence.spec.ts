import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import { Context } from '@deepseek-ai/cordis'
import { type SessionEvent, type SessionId } from '@deepseek-ai/dsh-session'
import SessionStore from '@deepseek-ai/dsh-session-store'
import * as JsonlSessionPersistence from '@deepseek-ai/dsh-session-persistence-jsonl'
import { brandString } from '@deepseek-ai/dsh-brand'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import type { RetryId } from '@deepseek-ai/dsh-llm-retry/types'
import { createLiveSession, MemorySessionDataService, mountAgentLoopTestDependencies } from '@deepseek-ai/dsh-agent-loop-testkit'
import * as Retry from '../src/index.ts'

const dirs: string[] = []

afterEach(async () => {
  for (const dir of dirs.splice(0)) await rm(dir, { recursive: true, force: true })
})

async function backend(): Promise<Context> {
  const ctx = new Context()
  await ctx.plugin(SessionStore)
  await ctx.plugin(MemorySessionDataService)
  const root = await mkdtemp(join(tmpdir(), 'dsh-llm-retry-jsonl-'))
  dirs.push(root)
  await ctx.plugin(JsonlSessionPersistence, { root })
  return ctx
}

describe('JSONL retry-event persistence', () => {
  it('round-trips the event losslessly without adding a model message', async () => {
    const ctx = await backend()
    try {
      const session = await createLiveSession(ctx, { id: brandString<SessionId>('retry-jsonl') })
      const handle = await ctx.sessionPersistence.create(session.header)
      session.append('turn/start', { turn: 1 })
      session.append('step/start', { turn: 1, step: 1 })
      session.append('request/header', {
        header: { config: { provider: 'mock', model: 'mock' } },
        reason: 'initial',
      })
      const event = session.append('llm/retry', {
        retryId: brandString<RetryId>('retry-jsonl-chain'),
        turn: 1,
        step: 1,
        provider: 'mock',
        mode: 'always',
        policyKey: '["always",500,10000,0.1]',
        retry: 1,
        delayMs: 750,
        failure: { message: 'provider busy', code: 'RATE_LIMIT', status: 429 },
      })
      session.append('step/end', { turn: 1, step: 1 })
      session.append('turn/end', { turn: 1, reason: { kind: 'error', error: { message: 'provider busy', code: 'RATE_LIMIT', status: 429 },
      },
      })

      expect(session.deriveMessages()).toEqual([])
      await ctx.sessions.flush(session)
      await handle.close()
      const reader = await ctx.sessionPersistence.open(session.id, 'read')
      try {
        const loaded = await reader.read()
        expect(loaded.events.find(item => item.type === 'llm/retry')).toEqual(event)
      } finally {
        await reader.close()
      }
    } finally {
      await ctx.fiber.dispose()
    }
  })

  it('replays an open corrective retry after restart and rebuilds the corrective count', async () => {
    const ctx = await backend()
    try {
      const session = await createLiveSession(ctx, { id: brandString<SessionId>('recovery-restart-source') })
      const handle = await ctx.sessionPersistence.create(session.header)
      session.append('turn/start', { turn: 1 })
      session.append('step/start', { turn: 1, step: 1 })
      session.append('request/header', {
        header: { config: { provider: 'mock', model: 'mock' } },
        reason: 'initial',
      })
      const recovery = session.append('user/message', createUserMessage({
        content: [{ type: 'text', text: 'Harness recovery notice: the previous response was rejected.' }],
        source: {
          kind: 'llm-recovery',
          recovery: 'tool-arguments',
          attempt: 1,
          form: 'notice',
          summary: 'Tool arguments rejected; retrying (1/2)',
        },
      }), { surfaceOp: 'append' })
      const retry = session.append('llm/retry', {
        retryId: brandString<RetryId>('retry-restart'),
        turn: 1,
        step: 1,
        provider: 'mock',
        mode: 'normal',
        policyKey: '["normal",2,["INVALID_TOOL_ARGUMENTS"],500,10000,0]',
        retry: 1,
        maxRetries: 2,
        delayMs: 0,
        strategy: 'feedback',
        repeat: 1,
        feedbackSeq: recovery.seq,
        failure: {
          message: 'Tool call "write": tool arguments must be a JSON object (received 2 characters). No tool was executed.',
          code: 'INVALID_TOOL_ARGUMENTS',
          toolCall: { toolName: 'write', problem: 'not-object', receivedLength: 2 },
          providerStopReason: 'tool-use',
        },
      })

      await ctx.sessions.flush(session)
      await handle.close()
      const reader = await ctx.sessionPersistence.open(session.id, 'read')
      const loaded = await reader.read()
      await reader.close()
      expect(loaded.events.find(event => event.type === 'llm/retry')).toEqual(retry)
      expect(loaded.events.find(event => event.type === 'user/message')).toMatchObject({
        data: { source: { kind: 'llm-recovery' } },
      })

      const replayCtx = new Context()
      try {
        await mountAgentLoopTestDependencies(replayCtx)
        type Definition = {
          key: string
          apply(state: Record<string, unknown>, event: SessionEvent): Record<string, unknown>
        }
        const definitions: Definition[] = []
        const register = replayCtx.sessionProjections.register.bind(replayCtx.sessionProjections)
        replayCtx.sessionProjections.register = (spec: Definition) => {
          definitions.push(spec)
          return register(spec as never)
        }
        await replayCtx.plugin(Retry)
        const definition = definitions.find(spec => spec.key === 'llmRetry')
        if (definition === undefined) throw new Error('llmRetry projection was not registered')
        const state = loaded.events.reduce<Record<string, unknown>>(
          (current, event) => definition.apply(current, event),
          {},
        )
        expect(Object.values(state)[0]).toMatchObject({ corrective: 1, repeat: 1 })
        const replay = await createLiveSession(replayCtx, {
          id: brandString<SessionId>('recovery-restart-replay'),
          seed: loaded.events,
        })
        expect(replay.deriveMessages().some(message =>
          message.role === 'user' && message.source.kind === 'llm-recovery')).toBe(true)
      } finally {
        await replayCtx.fiber.dispose()
      }
    } finally {
      await ctx.fiber.dispose()
    }
  })
})
