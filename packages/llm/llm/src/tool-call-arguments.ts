/**
 * Classification and safe diagnostic formatting for completed tool-call arguments.
 * @module @deepseek-ai/dsh-llm/tool-call-arguments
 */

import { assertNever } from '@deepseek-ai/dsh-util-values'
import type { ToolCallArgumentFailure, ToolCallArgumentProblem } from './types.ts'

/** Result of inspecting one completed tool call's raw argument text. */
export type ToolCallArgumentInspection =
  | { readonly ok: true }
  | {
    readonly ok: false
    readonly failure: ToolCallArgumentFailure
    readonly message: string
  }

function isIncompleteJson(raw: string, parserMessage: string): boolean {
  if (/unterminated|unexpected end|end of (?:json )?input/i.test(parserMessage)) return true
  const position = /at position (\d+)/i.exec(parserMessage)
  return position !== null && Number(position[1]) >= raw.length
}

/**
 * Format the provider-neutral diagnostic for rejected completed tool arguments.
 * The returned text contains only the fixed failure class and received length;
 * parser text and received argument text are never included.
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
  const unit = failure.receivedLength === 1 ? 'character' : 'characters'
  return `Tool call "${failure.toolName}": ${description} (received ${failure.receivedLength} ${unit}). No tool was executed.`
}

/**
 * Inspect one completed tool call's raw JSON text.
 * @param toolName - tool name from the completed call.
 * @param raw - exact argument text received from the model.
 * @returns `ok` for one JSON object, otherwise classified failure facts and a safe diagnostic.
 */
export function inspectToolCallArguments(toolName: string, raw: string): ToolCallArgumentInspection {
  let problem: ToolCallArgumentProblem
  try {
    const parsed: unknown = JSON.parse(raw)
    if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) return { ok: true }
    problem = 'not-object'
  } catch (error: unknown) {
    // The parser message may quote the input. Use it only for this transient
    // classification and never retain, persist, or expose it.
    const parserMessage = error instanceof Error ? error.message : ''
    problem = isIncompleteJson(raw, parserMessage) ? 'incomplete-json' : 'invalid-json'
  }
  const failure: ToolCallArgumentFailure = Object.freeze({
    toolName,
    problem,
    receivedLength: raw.length,
  })
  return { ok: false, failure, message: formatToolCallArgumentFailure(failure) }
}
