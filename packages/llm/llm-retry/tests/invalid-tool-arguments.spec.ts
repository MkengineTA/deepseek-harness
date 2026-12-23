/** Invalid completed tool arguments from the DeepSeek Messages adapter are retried under the default retry codes. */
import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, expect, it, vi } from 'vitest'
import { Context } from '@deepseek-ai/cordis'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import AgentLoop from '@deepseek-ai/dsh-agent-loop'
import { createTestAgent, mountAgentLoopTestDependencies } from '@deepseek-ai/dsh-agent-loop-testkit'
import * as LlmDeepSeek from '@deepseek-ai/dsh-llm-deepseek-api-key'
import DeepSeekAuth from '@deepseek-ai/dsh-deepseek-auth'
import type { SessionEvent, SessionId } from '@deepseek-ai/dsh-session'
import { defineContentToolFixture } from '@deepseek-ai/dsh-tool-testkit'
import { brandString } from '@deepseek-ai/dsh-brand'
import * as Retry from '../src/index.ts'

const cleanups: (() => Promise<void>)[] = []
afterEach(async () => {
  const results = await Promise.allSettled(cleanups.splice(0).map(cleanup => cleanup()))
  vi.unstubAllEnvs()
  const failure = results.find(result => result.status === 'rejected')
  if (failure?.status === 'rejected') throw failure.reason
})

const start = { type: 'message_start', message: { id: 'msg', model: 'deepseek-v4-flash', usage: { input_tokens: 3, output_tokens: 0 } } }
const stop = (reason: string) => [
  { type: 'message_delta', delta: { stop_reason: reason }, usage: { output_tokens: 2 } },
  { type: 'message_stop' },
]
const toolUse = (partialJson: string) => [start,
  { type: 'content_block_start', index: 0, content_block: { type: 'tool_use', id: 'call_count', name: 'count', input: {} } },
  { type: 'content_block_delta', index: 0, delta: { type: 'input_json_delta', partial_json: partialJson } },
  { type: 'content_block_stop', index: 0 },
  ...stop('tool_use')]
const text = (value: string) => [start,
  { type: 'content_block_start', index: 0, content_block: { type: 'text', text: '' } },
  { type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: value } },
  { type: 'content_block_stop', index: 0 },
  ...stop('end_turn')]

/** Serve one scripted Messages SSE response per request, in order. */
async function messagesServer(responses: object[][]): Promise<{ url: string; requests: unknown[] }> {
  const requests: unknown[] = []
  const server = createServer((request, response) => {
    const chunks: Buffer[] = []
    request.on('data', (chunk: Buffer) => { chunks.push(chunk) })
    request.on('end', () => {
      requests.push(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      const events = responses[requests.length - 1] ?? text('unexpected extra request')
      response.writeHead(200, { 'content-type': 'text/event-stream' })
      response.end(events.map(event => `event: ${(event as { type: string }).type}\ndata: ${JSON.stringify(event)}\n\n`).join(''))
    })
  })
  await new Promise<void>((resolve) => { server.listen(0, '127.0.0.1', resolve) })
  cleanups.push(() => new Promise((resolve) => { server.close(() => { resolve() }) }))
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, requests }
}

/** Serve malformed arguments until the request carries the model-visible recovery feedback. */
async function feedbackAwareMessagesServer(
  invalid: object[],
  valid: object[],
  feedbackMarker: string,
): Promise<{ url: string; requests: unknown[] }> {
  const requests: unknown[] = []
  const server = createServer((request, response) => {
    const chunks: Buffer[] = []
    request.on('data', (chunk: Buffer) => { chunks.push(chunk) })
    request.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8')) as unknown
      requests.push(body)
      const events = JSON.stringify(body).includes(feedbackMarker) ? valid : invalid
      response.writeHead(200, { 'content-type': 'text/event-stream' })
      response.end(events.map(event => `event: ${(event as { type: string }).type}\ndata: ${JSON.stringify(event)}\n\n`).join(''))
    })
  })
  await new Promise<void>((resolve) => { server.listen(0, '127.0.0.1', resolve) })
  cleanups.push(() => new Promise((resolve) => { server.close(() => { resolve() }) }))
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, requests }
}

it('retries invalid DeepSeek tool arguments under the default retry codes and completes the turn', async () => {
  const server = await messagesServer([toolUse('{"tasks": [{"id": "probe"'), toolUse('{}'), text('counted once')])
  vi.stubEnv('DEEPSEEK_API_KEY', 'mock-key')
  const ctx = new Context()
  cleanups.push(() => ctx.fiber.dispose())
  await mountAgentLoopTestDependencies(ctx)
  await ctx.plugin(DeepSeekAuth)
  await ctx.plugin(LlmDeepSeek, {
    baseURL: server.url,
    retryPolicy: { mode: 'normal', backoff: { initialDelayMs: 1, maxDelayMs: 1, jitterRatio: 0 } },
  })
  await ctx.plugin(Retry)
  await ctx.plugin(AgentLoop, {})
  let executions = 0
  ctx.effect(() => ctx.tools.register(defineContentToolFixture({
    name: 'count', description: 'Count executions', parameters: {},
    async execute() { executions++; return [{ type: 'text', text: 'counted' }] },
  })))
  const agent = await createTestAgent(ctx, brandString<SessionId>('invalid-tool-arguments'), { provider: 'deepseek-official', model: 'deepseek-flash' })
  agent.followup(createUserMessage({ source: { kind: 'user' }, content: [{ type: 'text', text: 'count once' }] }))
  await agent.whenIdle()

  const events = agent.session.snapshotEvents()
  expect(server.requests).toHaveLength(3)
  expect(executions).toBe(1)
  const failures = events.filter(event => event.type === 'llm/retry').map(event => event.data.failure)
  expect(failures.map(failure => failure.code)).toEqual(['INVALID_TOOL_ARGUMENTS'])
  expect(failures[0]?.message).toMatch(
    /^Tool call "count": incomplete JSON arguments \(received 25 characters\)\. No tool was executed\.$/s,
  )
  expect(failures[0]?.toolCall).toMatchObject({
    toolName: 'count',
    problem: 'incomplete-json',
    receivedLength: 25,
  })
  expect(events.filter(event => event.type === 'tool/result')).toHaveLength(1)
  expect(events.find(event => event.type === 'turn/end')).toMatchObject({ data: { reason: { kind: 'completed' } } })
})

it('recovers invalid tool arguments with model-visible feedback instead of an unchanged retry', async () => {
  const feedbackMarker = 'previous response was rejected before any tool ran'
  const server = await feedbackAwareMessagesServer(
    toolUse('{"tasks": [{"id": "probe"'),
    text('counted once'),
    feedbackMarker,
  )
  vi.stubEnv('DEEPSEEK_API_KEY', 'mock-key')
  const ctx = new Context()
  cleanups.push(() => ctx.fiber.dispose())
  await mountAgentLoopTestDependencies(ctx)
  await ctx.plugin(DeepSeekAuth)
  await ctx.plugin(LlmDeepSeek, {
    baseURL: server.url,
    retryPolicy: { mode: 'normal', maxRetries: 2, backoff: { initialDelayMs: 1, maxDelayMs: 1, jitterRatio: 0 } },
  })
  await ctx.plugin(Retry)
  await ctx.plugin(AgentLoop, {})
  let executions = 0
  ctx.effect(() => ctx.tools.register(defineContentToolFixture({
    name: 'count', description: 'Count executions', parameters: {},
    async execute() { executions++; return [{ type: 'text', text: 'counted' }] },
  })))
  const agent = await ctx.agentLoop.create(brandString<SessionId>('invalid-tool-feedback'), { provider: 'deepseek-official', model: 'deepseek-flash' })
  agent.followup(createUserMessage({ source: { kind: 'user' }, content: [{ type: 'text', text: 'count once' }] }))
  await agent.whenIdle()

  const events = agent.session.snapshotEvents()
  expect(server.requests).toHaveLength(2)
  expect(executions).toBe(0)
  const feedback = events.filter((event): event is SessionEvent<'user/message'> =>
    event.type === 'user/message' && event.data.source.kind !== 'user')
  expect(feedback).toHaveLength(1)
  expect(feedback[0]!.data.source.kind).toBe('llm-recovery')
  expect(feedback[0]!.data.content).toHaveLength(1)
  expect(feedback[0]!.data.content[0]).toHaveProperty('text', expect.stringContaining(feedbackMarker))
  expect(feedback[0]!.data.content[0]).toHaveProperty('text', expect.stringContaining('Harness recovery notice:'))
  const retries = events.filter(event => event.type === 'llm/retry')
  expect(retries).toHaveLength(1)
  expect(retries[0]!.data).toMatchObject({ strategy: 'feedback', delayMs: 0 })
  expect(events.find(event => event.type === 'turn/end')).toMatchObject({ data: { reason: { kind: 'completed' } } })
})
