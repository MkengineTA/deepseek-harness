/** Versioned, staging-only OpenRouter route rules and transport guard patching. */

import { createHash, randomUUID } from 'node:crypto'
import { closeSync, existsSync, fsyncSync, lstatSync, openSync, readFileSync, realpathSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { basename, dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

/** One model id and the only provider allowed to receive it. */
export interface AuthorizedRoute {
  readonly model: string
  readonly provider: string
}

/** Exact source fingerprint and route pairs accepted by the staging patch. */
export interface RouteGuardPolicy {
  readonly sourceSha256: string
  readonly routes: readonly AuthorizedRoute[]
}

interface PreparedFetch {
  readonly input: RequestInfo | URL
  init?: RequestInit
}

interface RequestHelpers {
  readonly urlOf: (input: RequestInfo | URL) => URL | undefined
  readonly hasRequest: (input: RequestInfo | URL) => input is Request
  readonly bodyTextOf: (input: RequestInfo | URL, init: RequestInit | undefined) => Promise<string | undefined>
}

const ANCHOR = '    const { entry, secrets = [] } = prepared\n'
const MARKER = '    // dsh upstream authorized-route transport guard v1\n'

/**
 * Parse the JSON policy at a file or process boundary.
 * @param value - parsed JSON value.
 * @returns a detached policy with unique model ids.
 */
export function parseRouteGuardPolicy(value: unknown): RouteGuardPolicy {
  if (!isRecord(value)) throw new Error('Route policy must be a JSON object')
  const sourceSha256 = value['sourceSha256']
  const routesValue = value['routes']
  if (typeof sourceSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sourceSha256)) {
    throw new Error('Route policy sourceSha256 must be a lowercase SHA-256 digest')
  }
  if (!Array.isArray(routesValue) || routesValue.length === 0) throw new Error('Route policy routes must be a non-empty array')
  const seen = new Set<string>()
  const routes = routesValue.map((route, index) => {
    if (!isRecord(route)) throw new Error(`Route policy entry ${index} must be an object`)
    const model = route['model']
    const provider = route['provider']
    if (!isRouteName(model) || !isRouteName(provider)) throw new Error(`Route policy entry ${index} needs non-empty model and provider ids`)
    if (seen.has(model)) throw new Error(`Route policy repeats model ${model}`)
    seen.add(model)
    return Object.freeze({ model, provider })
  })
  return Object.freeze({ sourceSha256, routes: Object.freeze(routes) })
}

/**
 * Build request-parameter rules from the same route list used by the guard.
 * @param routes - exact model/provider pairs.
 * @returns rules that require one provider and disable fallback.
 */
export function requestParameterRules(routes: readonly AuthorizedRoute[]): readonly Record<string, unknown>[] {
  validateRoutes(routes)
  return routes.map(({ model, provider }) => ({
    id: `${provider}-only-${model}`,
    name: `OpenRouter ${provider} only for ${model}`,
    enabled: true,
    match: { hosts: ['openrouter.ai'], paths: [], models: [model] },
    body: {
      merge: { provider: { only: [provider], allow_fallbacks: false } },
      defaults: {},
      remove: [],
    },
    headers: { set: {}, remove: [] },
    allowProtected: false,
  }))
}

/**
 * Check one prepared fetch call and require the exact provider route.
 * @param prepared - arguments prepared by the request-parameter interceptor.
 * @param authorizedRoutes - exact model/provider allowlist.
 * @param helpers - fetch helpers already defined by the interceptor.
 * @returns after validation; sets redirect to error on an authorized OpenRouter POST.
 */
export async function assertAuthorizedOpenRouterRequest(
  prepared: PreparedFetch,
  authorizedRoutes: ReadonlyMap<string, string>,
  helpers: RequestHelpers,
): Promise<void> {
  const isJsonObject = (value: unknown): value is Record<string, unknown> =>
    typeof value === 'object' && value !== null && !Array.isArray(value)
  const request = prepared.input
  const url = helpers.urlOf(request)
  const method = (prepared.init?.method ?? (helpers.hasRequest(request) ? request.method : 'GET')).toUpperCase()
  if (url?.hostname.replace(/\.$/, '') !== 'openrouter.ai' || method !== 'POST') return
  if (url.protocol !== 'https:' || url.port !== '' || url.username !== '' || url.password !== '') {
    throw new Error('OpenRouter route rejected')
  }

  const text = await helpers.bodyTextOf(request, prepared.init)
  if (text === undefined) throw new Error('OpenRouter route rejected')
  let body: unknown
  try {
    body = JSON.parse(text)
  } catch {
    throw new Error('OpenRouter route rejected')
  }
  if (!isJsonObject(body)) throw new Error('OpenRouter route rejected')

  const model = body['model']
  const expectedProvider = typeof model === 'string' ? authorizedRoutes.get(model) : undefined
  const provider = body['provider']
  if (expectedProvider === undefined || Object.hasOwn(body, 'models') || Object.hasOwn(body, 'route')) {
    throw new Error('OpenRouter route rejected')
  }
  if (!isJsonObject(provider)) throw new Error('OpenRouter route rejected')
  if (Object.keys(provider).sort().join(',') !== 'allow_fallbacks,only'
    || provider['allow_fallbacks'] !== false
    || !Array.isArray(provider['only'])
    || provider['only'].length !== 1
    || provider['only'][0] !== expectedProvider) throw new Error('OpenRouter route rejected')

  prepared.init = { ...prepared.init, redirect: 'error' }
}

/**
 * Return the exact guard block to insert before the interceptor's prepared-request destructure.
 * @param routes - exact model/provider pairs.
 * @returns JavaScript source shared with the tested validator.
 */
export function renderTransportGuard(routes: readonly AuthorizedRoute[]): string {
  validateRoutes(routes)
  const entries = JSON.stringify(routes.map(({ model, provider }) => [model, provider]))
  const validator = assertAuthorizedOpenRouterRequest.toString()
  return [
    MARKER.trimEnd(),
    `    const authorizedRoutes = new Map(${entries})`,
    `    const assertAuthorizedOpenRouterRequest = ${validator}`,
    '    await assertAuthorizedOpenRouterRequest(prepared, authorizedRoutes, { urlOf, hasRequest, bodyTextOf })',
    '',
  ].join('\n')
}

/**
 * Identify an exact pristine or patched interceptor and reject all other bytes.
 * @param source - interceptor source text.
 * @param policy - expected source digest and routes.
 * @returns the recognized state.
 */
export function inspectTransportGuard(source: string, policy: RouteGuardPolicy): 'pristine' | 'patched' {
  validatePolicy(policy)
  if (sha256(source) === policy.sourceSha256) return 'pristine'
  const block = renderTransportGuard(policy.routes)
  if (source.split(block).length === 2 && sha256(source.replace(block, '')) === policy.sourceSha256) return 'patched'
  throw new Error('Unrecognized request interceptor; refusing to replace it')
}

/**
 * Add the guard to the exact source version in the policy.
 * @param source - interceptor source text.
 * @param policy - expected source digest and routes.
 * @returns the exact source with the guard inserted once.
 */
export function patchTransportGuard(source: string, policy: RouteGuardPolicy): string {
  const state = inspectTransportGuard(source, policy)
  if (state === 'patched') return source
  if (source.split(ANCHOR).length !== 2) throw new Error('Request interceptor anchor is missing or duplicated')
  return source.replace(ANCHOR, `${renderTransportGuard(policy.routes)}${ANCHOR}`)
}

/**
 * Run the staging-only patch, check, rules, or rollback command.
 * @param args - command-line tokens.
 * @param cwd - working directory for relative paths.
 * @returns one content-free status line, except `rules`, which emits the generated routing rules.
 */
export function runRouteGuardCommand(args: readonly string[], cwd = process.cwd()): string {
  const [command, ...values] = args
  if (command === 'rules' && values.length === 1) {
    const policy = readPolicy(resolve(cwd, requiredArgument(values[0])))
    return `${JSON.stringify(requestParameterRules(policy.routes), null, 2)}\n`
  }
  if ((command !== 'check' && command !== 'patch' && command !== 'rollback')
    || (command === 'patch' || command === 'rollback' ? values.length !== 4 : values.length !== 3)) {
    throw new Error('Usage: rules <policy.json> | check <staging-root> <interceptor.js> <policy.json> | patch|rollback <staging-root> <interceptor.js> <policy.json> <backup>')
  }

  const root = resolve(cwd, requiredArgument(values[0]))
  const target = containedRegularFile(root, resolve(cwd, requiredArgument(values[1])))
  const policy = readPolicy(resolve(cwd, requiredArgument(values[2])))
  const source = readFileSync(target, 'utf8')
  const state = inspectTransportGuard(source, policy)
  if (command === 'check') return `${state}\n`

  const backup = containedPath(root, resolve(cwd, requiredArgument(values[3])))
  if (command === 'patch') {
    if (state === 'patched') return 'already patched\n'
    if (existsSync(backup)) throw new Error('Backup path already exists')
    writeFileSync(backup, source, { flag: 'wx', mode: 0o600 })
    writeAtomic(target, patchTransportGuard(source, policy), lstatSync(target).mode & 0o777)
    return 'patched with staging backup\n'
  }

  const original = readFileSync(backup, 'utf8')
  if (sha256(original) !== policy.sourceSha256 || patchTransportGuard(original, policy) !== source) {
    throw new Error('Backup or patched target does not match the route policy')
  }
  writeAtomic(target, original, lstatSync(target).mode & 0o777)
  return 'restored from staging backup\n'
}

function requiredArgument(value: string | undefined): string {
  if (value === undefined) throw new Error('Route guard command argument is missing')
  return value
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isRouteName(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.trim() === value && !/\s/.test(value)
}

function validateRoutes(routes: readonly AuthorizedRoute[]): void {
  if (routes.length === 0) throw new Error('At least one authorized route is required')
  const models = new Set<string>()
  for (const route of routes) {
    if (!isRouteName(route.model) || !isRouteName(route.provider)) throw new Error('Route ids must be non-empty and contain no whitespace')
    if (models.has(route.model)) throw new Error(`Duplicate model id: ${route.model}`)
    models.add(route.model)
  }
}

function validatePolicy(policy: RouteGuardPolicy): void {
  if (!/^[0-9a-f]{64}$/.test(policy.sourceSha256)) throw new Error('Invalid source SHA-256 digest')
  validateRoutes(policy.routes)
}

function sha256(source: string): string {
  return createHash('sha256').update(source).digest('hex')
}

function readPolicy(path: string): RouteGuardPolicy {
  const value: unknown = JSON.parse(readFileSync(path, 'utf8'))
  return parseRouteGuardPolicy(value)
}

function containedPath(rootPath: string, candidate: string): string {
  const root = realpathSync(rootPath)
  const parent = realpathSync(dirname(candidate))
  const parentRelative = relative(root, parent)
  if (parentRelative === '..' || parentRelative.startsWith(`..${process.platform === 'win32' ? '\\' : '/'}`) || isAbsolute(parentRelative)) {
    throw new Error('Target path must stay inside the staging root')
  }
  if (existsSync(candidate) && lstatSync(candidate).isSymbolicLink()) throw new Error('Staging paths must not be symbolic links')
  return candidate
}

function containedRegularFile(rootPath: string, candidate: string): string {
  const target = containedPath(rootPath, candidate)
  const stat = lstatSync(target)
  if (!stat.isFile() || stat.isSymbolicLink()) throw new Error('Interceptor target must be a regular staging file')
  return target
}

function writeAtomic(path: string, data: string, mode: number): void {
  const temporary = join(dirname(path), `.${basename(path)}.${randomUUID()}.tmp`)
  const fd = openSync(temporary, 'wx', mode)
  try {
    writeFileSync(fd, data)
    fsyncSync(fd)
  } finally {
    closeSync(fd)
  }
  try {
    renameSync(temporary, path)
  } finally {
    if (existsSync(temporary)) unlinkSync(temporary)
  }
}

function main(): void {
  try {
    process.stdout.write(runRouteGuardCommand(process.argv.slice(2)))
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Route guard command failed'
    process.stderr.write(`openrouter-route-guard: ${message}\n`)
    process.exitCode = 1
  }
}

if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) main()
