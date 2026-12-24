import { isKeylessAnthropic } from './key-endpoint'
import type { ModelEndpoint, ModelProvider } from './types'

/**
 * Providers whose API key MOSAIC sends them only when an administrator chooses **Check key**, by
 * the company that answers. A provider joins by being added here and to `PROVIDER_KEY_CHECKS` in
 * the API.
 */
const COMPANIES: Partial<Record<ModelProvider, string>> = {
  anthropic: 'Anthropic',
  openAi: 'OpenAI',
}

/** The company **Check key** asks about this provider's key, or null where there's no such check. */
export function keyCheckCompany(provider: ModelProvider): string | null {
  return COMPANIES[provider] ?? null
}

/**
 * The company **Check key** asks about this endpoint, or null when MOSAIC has no key to send it:
 * the gateway signs in without one, or the key is in Azure Government, where MOSAIC never reads it.
 */
export function endpointKeyCompany(endpoint: ModelEndpoint): string | null {
  return isKeylessAnthropic(endpoint) || endpoint.azureCloud === 'government'
    ? null
    : keyCheckCompany(endpoint.provider)
}

/** Whether the key was stored and read, and nobody has asked the provider about it yet. */
export function keyIsUnchecked(endpoint: ModelEndpoint): boolean {
  return endpoint.status === 'pending' && endpoint.access.evaluation === 'notEvaluated'
}

/** How an endpoint's page presents the last check. The API's message says the rest. */
export function keyCheckResult(
  endpoint: ModelEndpoint,
  company: string,
): { intent: 'success' | 'info' | 'warning' | 'error'; title: string } {
  const { access, status } = endpoint
  if (access.canRead) return { intent: 'success', title: `${company} accepts the key` }
  if (keyIsUnchecked(endpoint)) return { intent: 'info', title: 'Key not checked yet' }
  // A check that couldn't finish is not a denial, so it isn't shown as one.
  if (access.evaluation === 'notEvaluated') {
    return { intent: 'warning', title: "MOSAIC couldn't check the key" }
  }
  if (access.missingActions?.length) return { intent: 'error', title: "MOSAIC can't read the key" }
  return status === 'unauthorized'
    ? { intent: 'error', title: `${company} refused the key` }
    : { intent: 'error', title: "MOSAIC can't use the key" }
}

/** Where the key is kept and who sends it, in a sentence or two. */
export function keyHandling(endpoint: ModelEndpoint, company: string): string {
  const kept = endpoint.keyStoredByMosaic
    ? "MOSAIC keeps this endpoint's API key in its own Key Vault, and nobody can read it back."
    : "This endpoint's API key stays in your Key Vault, and MOSAIC never keeps a copy."
  return endpoint.modelList?.enabled
    ? `${kept} MOSAIC sends it to ${company} only when you choose Check key or, in Model discovery, ` +
        'Discover changes. Neither runs a model.'
    : `${kept} MOSAIC sends it to ${company} only when you choose Check key, in one request that ` +
        'runs no model.'
}

/** What to say once a new key is stored, which is before anyone has checked it. */
export function keyReplacedMessage(endpoint: ModelEndpoint, company: string): string {
  return keyIsUnchecked(endpoint)
    ? `Stored the new key for ${endpoint.name}. Choose Check key to see whether ${company} ` +
        'accepts it. API Management picks it up within four hours.'
    : `Stored the new key for ${endpoint.name}, but MOSAIC found a problem with it. Its Access ` +
        'section says what.'
}
