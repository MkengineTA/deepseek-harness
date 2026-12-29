import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { resolve } from 'node:path'

const BASELINE_PATH = fileURLToPath(new URL('./upstream-baseline.json', import.meta.url))
const GITHUB_RELEASES = 'https://api.github.com/repos/deepseek-ai/deepseek-harness/releases?per_page=100'
const NPM_METADATA = 'https://registry.npmjs.org/@deepseek-ai%2Fdsh'

/**
 * Compare supported DSH release versions, including prerelease identifiers.
 * @param {string} left - first semantic version.
 * @param {string} right - second semantic version.
 * @returns {number} a negative number, zero, or a positive number.
 */
export function compareVersions(left, right) {
  const a = parseVersion(left)
  const b = parseVersion(right)
  for (const index of [0, 1, 2]) {
    if (a.core[index] !== b.core[index]) return a.core[index] - b.core[index]
  }
  if (a.prerelease.length === 0 || b.prerelease.length === 0) {
    if (a.prerelease.length === b.prerelease.length) return 0
    return a.prerelease.length === 0 ? 1 : -1
  }
  const length = Math.max(a.prerelease.length, b.prerelease.length)
  for (let index = 0; index < length; index += 1) {
    const aPart = a.prerelease[index]
    const bPart = b.prerelease[index]
    if (aPart === undefined || bPart === undefined) return aPart === undefined ? -1 : 1
    if (aPart === bPart) continue
    const aNumber = /^\d+$/.test(aPart)
    const bNumber = /^\d+$/.test(bPart)
    if (aNumber && bNumber) return Number(aPart) - Number(bPart)
    if (aNumber !== bNumber) return aNumber ? -1 : 1
    return aPart < bPart ? -1 : 1
  }
  return 0
}

/**
 * Select the newest stable or release-candidate tag from official releases.
 * @param {unknown} releases - GitHub releases response.
 * @returns {{ tag: string, version: string, publishedAt: string | null }} newest eligible release.
 */
export function selectLatestSuitableRelease(releases) {
  if (!Array.isArray(releases)) throw new Error('GitHub releases response must be an array')
  const candidates = releases.flatMap((release) => {
    if (!isRecord(release) || release.draft === true || typeof release.tag_name !== 'string') return []
    const match = /^dsh-v(.+)$/.exec(release.tag_name)
    if (match === null || !isSuitableVersion(match[1])) return []
    return [{
      tag: release.tag_name,
      version: match[1],
      publishedAt: typeof release.published_at === 'string' ? release.published_at : null,
    }]
  })
  candidates.sort((a, b) => compareVersions(b.version, a.version)
    || String(b.publishedAt ?? '').localeCompare(String(a.publishedAt ?? '')))
  if (candidates.length === 0) throw new Error('No stable or release-candidate DSH releases were found')
  return candidates[0]
}

/**
 * Group changed paths by the subsystem review areas used for upstream updates.
 * @param {readonly string[]} paths - repository-relative paths.
 * @returns {Record<string, number>} non-empty category counts sorted by category name.
 */
export function classifyUpstreamPaths(paths) {
  const counts = new Map()
  for (const path of paths) {
    const category = classifyPath(path)
    counts.set(category, (counts.get(category) ?? 0) + 1)
  }
  return Object.fromEntries([...counts.entries()].sort(([a], [b]) => a.localeCompare(b)))
}

/**
 * Compare the tracked baseline with official release and npm metadata.
 * @param {(input: string, init?: RequestInit) => Promise<Response>} fetchImpl - HTTP fetch implementation.
 * @param {{ releaseTag: string, version: string }} baseline - checked-in source pin.
 * @returns {Promise<object>} release status without package contents or credentials.
 */
export async function inspectUpstream(fetchImpl, baseline = readBaseline()) {
  validateBaseline(baseline)
  const headers = { accept: 'application/vnd.github+json', 'user-agent': 'dsh-upstream-release-watch' }
  const responses = await Promise.all([
    fetchImpl(GITHUB_RELEASES, { headers }),
    fetchImpl(NPM_METADATA, { headers: { 'user-agent': 'dsh-upstream-release-watch' } }),
  ])
  if (responses.some(response => !response.ok)) throw new Error('Official release metadata request failed')
  const [github, npm] = await Promise.all(responses.map(response => response.json()))
  const latest = selectLatestSuitableRelease(github)
  if (!isRecord(npm) || !isRecord(npm['dist-tags'])) throw new Error('npm metadata has no dist-tags object')
  const npmLatest = npm['dist-tags']['latest']
  const npmNext = npm['dist-tags']['next']
  if (typeof npmLatest !== 'string') throw new Error('npm metadata has no latest dist-tag')
  return {
    baseline,
    latest,
    npm: { latest: npmLatest, ...(typeof npmNext === 'string' ? { next: npmNext } : {}) },
    updateAvailable: compareVersions(latest.version, baseline.version) > 0,
    npmAligned: npmLatest === latest.version || npmNext === latest.version,
  }
}

function parseVersion(version) {
  const match = /^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/.exec(version)
  if (match === null) throw new Error(`Unsupported DSH release version: ${version}`)
  return {
    core: [Number(match[1]), Number(match[2]), Number(match[3])],
    prerelease: match[4] === undefined ? [] : match[4].split('.'),
  }
}

function isSuitableVersion(version) {
  try {
    const parsed = parseVersion(version)
    return parsed.prerelease.length === 0 || parsed.prerelease[0] === 'rc'
  } catch {
    return false
  }
}

function classifyPath(path) {
  if (/^packages\/llm\//.test(path)) return 'LLM adapters and retry'
  if (/^packages\/(agent|tool|tools|subagent|agent-team|ptc-runtime)\//.test(path)
    || /^packages\/core\/(agent-loop|agent|tools)\//.test(path)
    || /^apps\/cli\/src\/.*(?:agent|tool)/.test(path)) return 'Agent loop and tools'
  if (/^(packages\/core\/session|packages\/session|snapshots\/session)\//.test(path)) return 'Session and persistence'
  if (/^packages\/compaction\//.test(path)) return 'Context compaction'
  if (/^packages\/(sandbox|security|credentials|network|http|account)\//.test(path)
    || /^packages\/util\/http-proxy\//.test(path)
    || /^packages\/host\/authentication-/.test(path)) return 'Sandbox, authorization, credentials, and network'
  if (/telemetry/i.test(path)) return 'Product telemetry'
  if (/^vendor\/cordis\//.test(path) || /^packages\/(extensions\/cordis|plugin|plugins|boot|bundle)\//.test(path)) return 'Cordis and plugin interfaces'
  if (/^(apps\/|packages\/(client|host|desktop|ui)\/)/.test(path)) return 'Host, UI, and desktop'
  if (/^(vendor\/|native\/|python\/)/.test(path)) return 'Vendor, native, and Python runtime'
  if (/^(docs\/|\.agents\/notes\/|README\.md$|AGENTS\.md$|CONTRIBUTING\.md$)/.test(path)) return 'Documentation and engineering records'
  if (/^(scripts\/|benchmarks\/|\.github\/)/.test(path)) return 'Build, release, and test tooling'
  if (/^packages\//.test(path)) return 'Other product packages'
  return 'Repository configuration and examples'
}

function readBaseline() {
  return JSON.parse(readFileSync(BASELINE_PATH, 'utf8'))
}

function validateBaseline(baseline) {
  if (!isRecord(baseline)
    || typeof baseline.releaseTag !== 'string'
    || typeof baseline.version !== 'string'
    || baseline.releaseTag !== `dsh-v${baseline.version}`) throw new Error('Checked-in upstream baseline is invalid')
  parseVersion(baseline.version)
}

function isRecord(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function compareReport(base, head) {
  const paths = execFileSync('git', ['diff', '--name-only', `${base}..${head}`], { encoding: 'utf8' })
    .split('\n')
    .filter(Boolean)
  const categories = classifyUpstreamPaths(paths)
  const rows = Object.entries(categories).map(([category, count]) => `| ${category} | ${count} |`)
  return [
    `Changed paths: ${paths.length}`,
    '',
    '| Review area | Paths |',
    '| --- | ---: |',
    ...rows,
    '',
  ].join('\n')
}

async function main(args) {
  if (args[0] === '--compare' && args.length === 3) {
    process.stdout.write(compareReport(args[1], args[2]))
    return
  }
  const json = args.includes('--json')
  const failIfUpdate = args.includes('--fail-if-update')
  if (args.some(arg => arg !== '--json' && arg !== '--fail-if-update')) {
    throw new Error('Usage: upstream:status [--json] [--fail-if-update] | upstream:status --compare <base> <head>')
  }
  const status = await inspectUpstream(fetch, readBaseline())
  if (json) process.stdout.write(`${JSON.stringify(status, null, 2)}\n`)
  else {
    process.stdout.write('Tracked upstream: ' + status.baseline.releaseTag + '\n')
    process.stdout.write(`Latest eligible GitHub release: ${status.latest.tag}\n`)
    process.stdout.write(`npm latest: ${status.npm.latest}${status.npm.next === undefined ? '' : `; next: ${status.npm.next}`}\n`)
    process.stdout.write(status.updateAvailable ? 'Upstream update available; manual staging review required.\n' : 'Tracked upstream is current.\n')
    if (!status.npmAligned) process.stdout.write('npm and GitHub release versions are not aligned yet.\n')
  }
  if (failIfUpdate && (status.updateAvailable || !status.npmAligned)) process.exitCode = 1
}

if (process.argv[1] !== undefined && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main(process.argv.slice(2)).catch((error) => {
    process.stderr.write(`upstream:status: ${error instanceof Error ? error.message : 'release check failed'}\n`)
    process.exitCode = 1
  })
}
