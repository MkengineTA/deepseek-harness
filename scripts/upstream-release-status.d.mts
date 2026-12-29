/** Release tag and version pinned by this staging branch. */
export interface UpstreamBaseline {
  /** Official DSH release tag. */
  releaseTag: string
  /** Semantic version corresponding to the tag. */
  version: string
}

/** Selected official release and npm metadata. */
export interface UpstreamStatus {
  /** Tracked source baseline. */
  baseline: UpstreamBaseline
  /** Newest eligible GitHub release. */
  latest: { tag: string; version: string; publishedAt: string | null }
  /** npm dist tags. */
  npm: { latest: string; next?: string }
  /** Whether GitHub has a newer eligible release. */
  updateAvailable: boolean
  /** Whether npm has published the newest eligible release. */
  npmAligned: boolean
}

/** Compare supported DSH release versions, including prerelease identifiers. */
export function compareVersions(left: string, right: string): number
/** Select the newest stable or release-candidate tag from official releases. */
export function selectLatestSuitableRelease(releases: unknown): UpstreamStatus['latest']
/** Group changed paths by the subsystem review areas used for upstream updates. */
export function classifyUpstreamPaths(paths: readonly string[]): Record<string, number>
/** Compare the tracked baseline with official release and npm metadata. */
export function inspectUpstream(
  fetchImpl: (input: string | URL | Request, init?: RequestInit) => Promise<Response>,
  baseline?: UpstreamBaseline,
): Promise<UpstreamStatus>
