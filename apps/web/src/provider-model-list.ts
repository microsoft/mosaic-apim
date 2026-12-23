import type { FactState } from './components/DiscoveryFact'
import type { ModelEndpoint, ModelProposalSummary, ModelProvider } from './types'

export const LISTED_IS_NOT_PROOF = "A listed model isn't proof that this key can call it."

/** Everything MOSAIC keeps from a provider's list. The API keeps exactly these. */
export function whatIsKept(provider: ModelProvider): string {
  return provider === 'openAi'
    ? "MOSAIC keeps each model's ID and its release and shutdown dates, and nothing else from the " +
        "answer. A fine-tuned model's ID can include your organization's name."
    : "MOSAIC keeps each model's ID, name and status, and its release, deprecation and retirement " +
        'dates. It keeps nothing else from the answer.'
}

export function listedDay(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, { dateStyle: 'medium', timeZone: 'UTC' })
}

/** What changed about a model since the first read of the list. */
export function listChange(item: ModelProposalSummary): string {
  if (item.change === 'changed') return item.retirementAdded ? 'Retirement date added' : 'Details changed'
  return {
    baseline: 'First read', new: 'New on the list', unchanged: 'Unchanged',
    unlisted: 'No longer listed', deploymentOnly: 'Declared only',
  }[item.change]
}

const statuses: Record<string, string> = { active: 'Active', deprecated: 'Deprecated', retired: 'Retired' }

export function listedStatus(item: ModelProposalSummary): { state: FactState; label: string; detail?: string } {
  if (!item.listed) {
    return item.change === 'unlisted'
      ? { state: 'gone', label: 'No longer listed' }
      : { state: 'unknown', label: 'Not on the list as written', detail: 'It may be an alias, or mistyped' }
  }
  if (item.retiresOn) return { state: 'unknown', label: 'Listed', detail: `Retires ${listedDay(item.retiresOn)}` }
  const status = item.lifecycleStatus ? statuses[item.lifecycleStatus] ?? item.lifecycleStatus : undefined
  return { state: !status || status === 'Active' ? 'yes' : 'unknown', label: 'Listed', detail: status }
}

const DECLARED_SINCE = 'declared:'

/** Models declared since the last read, which has no record of them. They have no draft to open. */
export function declaredSince(endpoint: ModelEndpoint, items: ModelProposalSummary[]): ModelProposalSummary[] {
  const known = new Set(items.map(item => item.model.modelName))
  return (endpoint.declaredDeployments ?? []).filter(item => !known.has(item.deploymentName)).map(item => ({
    id: DECLARED_SINCE + item.deploymentName,
    model: { modelFormat: '', modelName: item.deploymentName, modelVersion: item.deploymentName },
    listed: false, change: 'deploymentOnly', lifecycleStatus: null, deploymentStatus: 'observed',
    deployments: [{ name: item.deploymentName, provisioningState: null }],
    publications: [], pools: [], contextRevision: 0, contextStatus: 'notSaved',
  }))
}

export function hasRecord(item: ModelProposalSummary): boolean {
  return !item.id.startsWith(DECLARED_SINCE)
}
