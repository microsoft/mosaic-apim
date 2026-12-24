import type { FactState } from './components/DiscoveryFact'
import { keyCheckCompany } from './provider-key-check'
import type { ModelEndpoint, ModelProposalSummary, ModelProvider } from './types'

/** Whose model list MOSAIC can read for this provider, or null where it reads an account or nothing. */
export function listCompany(provider: ModelProvider): string | null {
  return provider === 'awsBedrock' ? 'AWS' : keyCheckCompany(provider)
}

/** How many gateways serve the model from this endpoint, through its own publications or a pool. */
export function gatewaysServing(item: ModelProposalSummary): number {
  return new Set([
    ...item.publications.filter(publication => publication.appliedApiRecorded),
    ...item.pools.filter(pool => pool.servesModel),
  ].map(({ gatewayId }) => gatewayId)).size
}

export function notProof(provider: ModelProvider): string {
  return `A listed model isn't proof that this ${provider === 'awsBedrock' ? 'account' : 'key'} can call it.`
}

/** What the AWS role needs for reading the list. The API writes the same into the role's policy. */
export const AWS_LIST_POLICY = JSON.stringify({
  Effect: 'Allow',
  Action: ['bedrock:ListFoundationModels', 'bedrock:ListInferenceProfiles'],
  Resource: '*',
}, null, 2)

/** Everything MOSAIC keeps from a provider's list. The API keeps exactly these. */
export function whatIsKept(provider: ModelProvider): string {
  if (provider === 'awsBedrock') {
    return "MOSAIC keeps each model's ID, name and status, the day it stops working, and the IDs of the " +
      'inference profiles that route to it. It keeps nothing else from the answer.'
  }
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
export function listChange(item: ModelProposalSummary, provider: ModelProvider): string {
  if (item.change === 'changed') {
    return !item.retirementAdded ? 'Details changed' : provider === 'awsBedrock' ? 'End date added' : 'Retirement date added'
  }
  return {
    baseline: 'First read', new: 'New on the list', unchanged: 'Unchanged',
    unlisted: 'No longer listed', deploymentOnly: 'Declared only',
  }[item.change]
}

const statuses: Record<string, string> = {
  active: 'Active', deprecated: 'Deprecated', retired: 'Retired', legacy: 'Legacy',
}

export function listedStatus(
  item: ModelProposalSummary, provider: ModelProvider,
): { state: FactState; label: string; detail?: string } {
  if (!item.listed) {
    return item.change === 'unlisted'
      ? { state: 'gone', label: 'No longer listed' }
      : { state: 'unknown', label: 'Not on the list as written', detail: 'It may be an alias, or mistyped' }
  }
  const status = item.lifecycleStatus ? statuses[item.lifecycleStatus.toLowerCase()] ?? item.lifecycleStatus : undefined
  if (provider === 'awsBedrock') {
    return {
      state: item.retiresOn || (status && status !== 'Active') ? 'unknown' : 'yes',
      label: status ?? 'Listed',
      detail: item.retiresOn ? `Stops working ${listedDay(item.retiresOn)}` : undefined,
    }
  }
  if (item.retiresOn) return { state: 'unknown', label: 'Listed', detail: `Retires ${listedDay(item.retiresOn)}` }
  return { state: !status || status === 'Active' ? 'yes' : 'unknown', label: 'Listed', detail: status }
}

const DECLARED_SINCE = 'declared:'

/** Models declared since the last read, which has no record of them. They have no draft to open. */
export function declaredSince(endpoint: ModelEndpoint, items: ModelProposalSummary[]): ModelProposalSummary[] {
  const known = new Set(items.flatMap(item => [item.model.modelName, ...(item.profiles ?? [])]))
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
