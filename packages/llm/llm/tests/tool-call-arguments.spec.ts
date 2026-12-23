import { describe, expect, it } from 'vitest'
import { formatToolCallArgumentFailure, inspectToolCallArguments } from '../src/tool-call-arguments.ts'

describe('tool-call argument inspection', () => {
  it('classifies truncated JSON without echoing the received arguments', () => {
    const raw = '{"command":"cat > /tmp/private'
    const inspection = inspectToolCallArguments('bash', raw)
    expect(inspection).toMatchObject({
      ok: false,
      failure: { toolName: 'bash', problem: 'incomplete-json', receivedLength: raw.length },
    })
    expect(inspection).toHaveProperty('message', expect.stringContaining('No tool was executed.'))
    expect(JSON.stringify(inspection)).not.toContain('/tmp/private')
  })

  it('classifies malformed and non-object JSON', () => {
    expect(inspectToolCallArguments('read', '{"a": 1,')).toMatchObject({
      ok: false,
      failure: { problem: 'incomplete-json' },
    })
    expect(inspectToolCallArguments('read', '{"a": }')).toMatchObject({
      ok: false,
      failure: { problem: 'invalid-json' },
    })
    expect(inspectToolCallArguments('read', '[]')).toMatchObject({
      ok: false,
      failure: { problem: 'not-object' },
    })
    expect(inspectToolCallArguments('read', '{}')).toEqual({ ok: true })
  })

  it('never retains parser text that can quote received argument secrets', () => {
    const secret = 'sk-secret-token-123'
    for (const raw of [`{"token": ${secret}}`, `{"token":"${secret}`]) {
      const inspection = inspectToolCallArguments('bash', raw)
      expect(inspection).toMatchObject({
        ok: false,
        failure: { toolName: 'bash', receivedLength: raw.length },
      })
      expect(JSON.stringify(inspection)).not.toContain(secret)
      expect(JSON.stringify(inspection)).not.toContain('Unexpected token')
    }
    const message = formatToolCallArgumentFailure({
      toolName: 'bash',
      problem: 'invalid-json',
      receivedLength: 4,
    })
    expect(message).not.toContain('Unexpected token')
    expect(message).not.toContain('\n')
    expect(message).toContain('No tool was executed.')
  })
})
