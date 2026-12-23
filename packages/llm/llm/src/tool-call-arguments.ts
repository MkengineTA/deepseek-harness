/**
 * Classification and safe diagnostic formatting for completed tool-call arguments.
 * @module @deepseek-ai/dsh-llm/tool-call-arguments
 */

import { assertNever } from '@deepseek-ai/dsh-util-values'
import type { ToolCallArgumentFailure, ToolCallArgumentProblem } from './types.ts'

const MAX_DETAIL_CHARS = 200

/** Result of inspecting one completed tool call's raw argument text. */
export type ToolCallArgumentInspection =
  | { readonly ok: true }
  | {
    readonly ok: false
    readonly failure: ToolCallArgumentFailure
    readonly message: string
  }

/**
 * Bound and escape a parser detail for durable and model-visible diagnostics.
 * @param value - raw parser or provider detail.
 * @returns control-character-escaped text of at most 200 characters.
 */
export function boundToolCallArgumentDetail(value: string): string {
  const escaped = value.replace(
    /[\u0000-\u001f\u007f]/g,
    char => `\\u${char.charCodeAt(0).toString(16).padStart(4, '0')}`,
  )
  return escaped.length <= MAX_DETAIL_CHARS ? escaped : `${escaped.slice(0, MAX_DETAIL_CHARS - 1)}…`
}

function isIncompleteJson(raw: string, detail: string): boolean {
  if (/unterminated|unexpected end|end of (?:json )?input/i.test(detail)) return true
  const position = /at position (\d+)/i.exec(detail)
  return position !== null && Number(position[1]) >= raw.length
}

/**
 * Format the provider-neutral diagnostic for rejected completed tool arguments.
 * The returned text contains the parser detail and received length, never the
 * received argument text.
 * @param failure - validated tool-call argument facts.
 * @returns one human-readable diagnostic safe for session logs and user-facing errors.
 */
export function formatToolCallArgumentFailure(failure: ToolCallArgumentFailure): string {
  let description: string
  switch (failure.problem) {
    case 'not-object':
      description = 'tool arguments must be a JSON object'
      break
    case 'incomplete-json':
      description = 'incomplete JSON arguments'
      break
    case 'invalid-json':
      description = 'invalid JSON arguments'
      break
    default:
      description = assertNever(failure.problem, 'tool-call argument problem')
  }
  const detail = failure.detail === undefined || failure.detail === description
    ? ''
    : `; ${boundToolCallArgumentDetail(failure.detail)}`
  const unit = failure.receivedLength === 1 ? 'character' : 'characters'
  return `Tool call "${failure.toolName}": ${description} (received ${failure.receivedLength} ${unit}${detail}). No tool was executed.`
}

/**
 * Inspect one completed tool call's raw JSON text.
 * @param toolName - tool name from the completed call.
 * @param raw - exact argument text received from the model.
 * @returns `ok` for one JSON object, otherwise classified failure facts and a safe diagnostic.
 */
export function inspectToolCallArguments(toolName: string, raw: string): ToolCallArgumentInspection {
  let problem: ToolCallArgumentProblem
  let detail: string | undefined
  try {
    const parsed: unknown = JSON.parse(raw)
    if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) return { ok: true }
    problem = 'not-object'
  } catch (error: unknown) {
    detail = boundToolCallArgumentDetail(error instanceof Error ? error.message : 'Invalid JSON')
    problem = isIncompleteJson(raw, detail) ? 'incomplete-json' : 'invalid-json'
  }
  const failure: ToolCallArgumentFailure = Object.freeze({
    toolName,
    problem,
    receivedLength: raw.length,
    ...detail === undefined ? {} : { detail },
  })
  return { ok: false, failure, message: formatToolCallArgumentFailure(failure) }
}
