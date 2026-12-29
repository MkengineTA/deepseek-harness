import { describe, expect, it } from 'vitest'
import { classifyUpstreamPaths, compareVersions, inspectUpstream, selectLatestSuitableRelease } from './upstream-release-status.mjs'

function urlText(input: string | URL | Request): string {
  if (typeof input === 'string') return input
  return input instanceof URL ? input.href : input.url
}

describe('upstream release status', () => {
  it('orders stable, release-candidate, and numeric prerelease versions', () => {
    expect(compareVersions('0.4.0-rc.2', '0.4.0-rc.1')).toBeGreaterThan(0)
    expect(compareVersions('0.4.0', '0.4.0-rc.1')).toBeGreaterThan(0)
    expect(compareVersions('0.5.0-rc.1', '0.4.9')).toBeGreaterThan(0)
  })

  it('chooses the newest stable or release candidate and ignores alpha, drafts, and other repositories', () => {
    expect(selectLatestSuitableRelease([
      { tag_name: 'dsh-v0.5.0-alpha.1', draft: false },
      { tag_name: 'dsh-v0.5.0-rc.1', draft: true },
      { tag_name: 'dsh-v0.4.0-rc.1', draft: false, published_at: '2026-12-26T15:14:00Z' },
      { tag_name: 'dsh-v0.3.0-rc.5', draft: false },
      { tag_name: 'vendor-v99.0.0', draft: false },
    ])).toEqual({ tag: 'dsh-v0.4.0-rc.1', version: '0.4.0-rc.1', publishedAt: '2026-12-26T15:14:00Z' })
  })

  it('classifies subsystem paths without uploading file contents', () => {
    expect(classifyUpstreamPaths([
      'packages/llm/llm-pi-ai/src/stream.ts',
      'packages/session/session-persistence-jsonl/src/index.ts',
      'packages/sandbox/sandbox-policy/src/index.ts',
      'packages/host/product-telemetry-otel/src/index.ts',
      'packages/core/agent-loop/src/index.ts',
      'packages/boot/app-boot/src/index.ts',
      'packages/util/http-proxy/src/index.ts',
      'scripts/build.ts',
      'README.md',
    ])).toEqual({
      'Build, release, and test tooling': 1,
      'Agent loop and tools': 1,
      'Documentation and engineering records': 1,
      'LLM adapters and retry': 1,
      'Product telemetry': 1,
      'Sandbox, authorization, credentials, and network': 2,
      'Session and persistence': 1,
      'Cordis and plugin interfaces': 1,
    })
  })

  it('compares GitHub release and npm metadata through injectable fetch', async () => {
    const fetchImpl = async (input: string | URL | Request) => {
      const url = urlText(input)
      const body = url.includes('/releases?')
        ? [{ tag_name: 'dsh-v0.4.0-rc.1', draft: false, published_at: '2026-12-26T15:14:00Z' }]
        : { 'dist-tags': { latest: '0.4.0-rc.1', next: '0.4.0-rc.1' } }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
    }
    const status = await inspectUpstream(fetchImpl, {
      releaseTag: 'dsh-v0.4.0-rc.1', version: '0.4.0-rc.1',
    })
    expect(status).toMatchObject({ updateAvailable: false, npmAligned: true, latest: { version: '0.4.0-rc.1' } })
  })

  it('recognizes a release candidate published to npm next while latest remains stable', async () => {
    const fetchImpl = async (input: string | URL | Request) => {
      const url = urlText(input)
      const body = url.includes('/releases?')
        ? [{ tag_name: 'dsh-v0.5.0-rc.1', draft: false, published_at: '2026-12-29T08:00:00Z' }]
        : { 'dist-tags': { latest: '0.4.0', next: '0.5.0-rc.1' } }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
    }
    const status = await inspectUpstream(fetchImpl, {
      releaseTag: 'dsh-v0.4.0-rc.1', version: '0.4.0-rc.1',
    })
    expect(status).toMatchObject({ updateAvailable: true, npmAligned: true })
  })
})
