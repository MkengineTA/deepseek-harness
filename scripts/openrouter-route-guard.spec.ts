import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { afterEach, describe, expect, it } from 'vitest'
import {
  assertAuthorizedOpenRouterRequest,
  inspectTransportGuard,
  parseRouteGuardPolicy,
  patchTransportGuard,
  requestParameterRules,
  renderTransportGuard,
  runRouteGuardCommand,
} from './openrouter-route-guard.ts'
import type { RouteGuardPolicy } from './openrouter-route-guard.ts'

const source = readFileSync(new URL('./fixtures/openrouter-interceptor.mjs', import.meta.url), 'utf8')
const sourceSha256 = createHash('sha256').update(source).digest('hex')
const policy: RouteGuardPolicy = Object.freeze({
  sourceSha256,
  routes: Object.freeze([
    Object.freeze({ model: 'fixture-model-a', provider: 'provider-a' }),
    Object.freeze({ model: 'fixture-model-b', provider: 'provider-b' }),
  ]),
})
const routes = new Map(policy.routes.map(route => [route.model, route.provider]))
const roots: string[] = []

afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { force: true, recursive: true })
})

describe('OpenRouter route guard policy', () => {
  it('creates exact provider-only rules from the route allowlist', () => {
    expect(requestParameterRules(policy.routes)).toEqual([
      {
        id: 'provider-a-only-fixture-model-a',
        name: 'OpenRouter provider-a only for fixture-model-a',
        enabled: true,
        match: { hosts: ['openrouter.ai'], paths: [], models: ['fixture-model-a'] },
        body: { merge: { provider: { only: ['provider-a'], allow_fallbacks: false } }, defaults: {}, remove: [] },
        headers: { set: {}, remove: [] },
        allowProtected: false,
      },
      {
        id: 'provider-b-only-fixture-model-b',
        name: 'OpenRouter provider-b only for fixture-model-b',
        enabled: true,
        match: { hosts: ['openrouter.ai'], paths: [], models: ['fixture-model-b'] },
        body: { merge: { provider: { only: ['provider-b'], allow_fallbacks: false } }, defaults: {}, remove: [] },
        headers: { set: {}, remove: [] },
        allowProtected: false,
      },
    ])
  })

  it('accepts each exact route and prevents redirects', async () => {
    for (const route of policy.routes) {
      const prepared = preparedRequest(route.model, {
        only: [route.provider],
        allow_fallbacks: false,
      })
      await assertAuthorizedOpenRouterRequest(prepared, routes, helpers)
      expect(prepared.init?.redirect).toBe('error')
    }
  })

  it.each([
    ['unknown model', 'unknown-model', { only: ['provider-a'], allow_fallbacks: false }, {}],
    ['wrong provider', 'fixture-model-a', { only: ['provider-b'], allow_fallbacks: false }, {}],
    ['enabled fallback', 'fixture-model-a', { only: ['provider-a'], allow_fallbacks: true }, {}],
    ['extra provider option', 'fixture-model-a', { only: ['provider-a'], allow_fallbacks: false, order: ['provider-a'] }, {}],
    ['model fallback', 'fixture-model-a', { only: ['provider-a'], allow_fallbacks: false }, { models: ['fixture-model-b'] }],
    ['route override', 'fixture-model-a', { only: ['provider-a'], allow_fallbacks: false }, { route: 'fallback' }],
  ])('rejects %s before the fetch continues', async (_label, model, provider, extra) => {
    const prepared = preparedRequest(model, provider, extra)
    await expect(assertAuthorizedOpenRouterRequest(prepared, routes, helpers)).rejects.toThrow('OpenRouter route rejected')
  })

  it.each([
    'http://openrouter.ai/api/v1/chat/completions',
    'https://openrouter.ai:8443/api/v1/chat/completions',
    'https://user:pass@openrouter.ai/api/v1/chat/completions',
  ])('rejects an unsafe destination %s', async (url) => {
    const prepared = preparedRequest('fixture-model-a', { only: ['provider-a'], allow_fallbacks: false }, {}, url)
    await expect(assertAuthorizedOpenRouterRequest(prepared, routes, helpers)).rejects.toThrow('OpenRouter route rejected')
  })

  it('applies the route allowlist to the DNS-equivalent trailing-dot hostname', async () => {
    const allowed = preparedRequest('fixture-model-a', { only: ['provider-a'], allow_fallbacks: false }, {}, 'https://openrouter.ai./api/v1/chat/completions')
    await assertAuthorizedOpenRouterRequest(allowed, routes, helpers)
    expect(allowed.init?.redirect).toBe('error')

    const unauthorized = preparedRequest('fixture-model-a', { only: ['provider-b'], allow_fallbacks: false }, {}, 'https://openrouter.ai./api/v1/chat/completions')
    await expect(assertAuthorizedOpenRouterRequest(unauthorized, routes, helpers)).rejects.toThrow('OpenRouter route rejected')
  })

  it('leaves non-OpenRouter requests unchanged', async () => {
    const prepared = preparedRequest('fixture-model-a', { only: ['provider-a'], allow_fallbacks: false }, {}, 'https://gateway.test/v1/chat/completions')
    await assertAuthorizedOpenRouterRequest(prepared, routes, helpers)
    expect(prepared.init?.redirect).toBeUndefined()
  })

  it('patches only the fingerprinted interceptor and is idempotent', () => {
    const patched = patchTransportGuard(source, policy)
    expect(inspectTransportGuard(source, policy)).toBe('pristine')
    expect(inspectTransportGuard(patched, policy)).toBe('patched')
    expect(patchTransportGuard(patched, policy)).toBe(patched)
    expect(renderTransportGuard(policy.routes)).toContain('allow_fallbacks')
    expect(() => patchTransportGuard(`${source}\n// unknown change\n`, policy)).toThrow('Unrecognized request interceptor')
  })

  it('executes the generated interceptor guard for an allowed and rejected route', async () => {
    const encoded = Buffer.from(patchTransportGuard(source, policy)).toString('base64')
    const loaded: unknown = await import('data:text/javascript;base64,' + encoded)
    if (!isGeneratedInterceptorModule(loaded)) throw new Error('Generated interceptor module has no invokePrepared export')
    const generated = loaded

    await expect(generated.invokePrepared(preparedRequest('fixture-model-a', {
      only: ['provider-a'],
      allow_fallbacks: false,
    }))).resolves.toMatchObject({ secrets: [] })
    await expect(generated.invokePrepared(preparedRequest('fixture-model-a', {
      only: ['provider-b'],
      allow_fallbacks: false,
    }))).rejects.toThrow('OpenRouter route rejected')
  })

  it('runs a staging-only patch, check, and exact rollback', () => {
    const root = mkdtempSync(join(tmpdir(), 'dsh-route-guard-'))
    roots.push(root)
    const target = join(root, 'interceptor.js')
    const policyFile = join(root, 'policy.json')
    const backup = join(root, 'interceptor.backup')
    writeFileSync(target, source)
    writeFileSync(policyFile, JSON.stringify(policy))

    expect(runRouteGuardCommand(['patch', root, target, policyFile, backup], root)).toBe('patched with staging backup\n')
    expect(runRouteGuardCommand(['check', root, target, policyFile], root)).toBe('patched\n')
    expect(runRouteGuardCommand(['rollback', root, target, policyFile, backup], root)).toBe('restored from staging backup\n')
    expect(readFileSync(target, 'utf8')).toBe(source)
  })

  it('rejects targets outside staging and symbolic links', () => {
    const root = mkdtempSync(join(tmpdir(), 'dsh-route-guard-root-'))
    const outside = mkdtempSync(join(tmpdir(), 'dsh-route-guard-outside-'))
    roots.push(root, outside)
    const target = join(root, 'interceptor.js')
    const outsideTarget = join(outside, 'interceptor.js')
    const policyFile = join(root, 'policy.json')
    writeFileSync(target, source)
    writeFileSync(outsideTarget, source)
    writeFileSync(policyFile, JSON.stringify(policy))
    expect(() => runRouteGuardCommand(['check', root, outsideTarget, policyFile], root)).toThrow('inside the staging root')

    const link = join(root, 'linked.js')
    symlinkSync(outsideTarget, link)
    expect(() => runRouteGuardCommand(['check', root, link, policyFile], root)).toThrow('symbolic links')
  })

  it('rejects malformed or duplicate route policy entries', () => {
    expect(() => parseRouteGuardPolicy({ sourceSha256, routes: [{ model: 'same', provider: 'a' }, { model: 'same', provider: 'b' }] })).toThrow('repeats model')
    expect(() => parseRouteGuardPolicy({ sourceSha256: 'not-a-digest', routes: policy.routes })).toThrow('SHA-256')
  })
})

function preparedRequest(
  model: string,
  provider: Record<string, unknown>,
  extra: Record<string, unknown> = {},
  url = 'https://openrouter.ai/api/v1/chat/completions',
): { input: URL; init: RequestInit } {
  return {
    input: new URL(url),
    init: { method: 'POST', body: JSON.stringify({ model, provider, messages: [], ...extra }) },
  }
}

const helpers = {
  urlOf: (input: RequestInfo | URL) => input instanceof URL ? input : new URL(typeof input === 'string' ? input : input.url),
  hasRequest: (input: RequestInfo | URL): input is Request => input instanceof Request,
  bodyTextOf: async (_input: RequestInfo | URL, init: RequestInit | undefined) => typeof init?.body === 'string' ? init.body : undefined,
}

interface GeneratedInterceptorModule {
  invokePrepared(prepared: { input: URL; init: RequestInit }): Promise<unknown>
}

function isGeneratedInterceptorModule(value: unknown): value is GeneratedInterceptorModule {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    && 'invokePrepared' in value && typeof value['invokePrepared'] === 'function'
}
