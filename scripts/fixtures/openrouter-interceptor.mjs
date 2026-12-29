const hasRequest = input => typeof Request !== 'undefined' && input instanceof Request

function urlOf(input) {
  try {
    if (input instanceof URL) return input
    return new URL(typeof input === 'string' ? input : input.url)
  } catch {
    return undefined
  }
}

async function bodyTextOf(input, init) {
  const body = init?.body
  if (typeof body === 'string') return body
  if (body === undefined && hasRequest(input)) return input.body === null ? undefined : await input.clone().text()
  return undefined
}

export async function invokePrepared(prepared) {
    const { entry, secrets = [] } = prepared
    return { entry, secrets }
}
