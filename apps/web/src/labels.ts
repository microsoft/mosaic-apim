import type {
  AiBackendKind,
  CapacityType,
  EntitlementSubjectKind,
  FreshnessStatus,
  GrantOverlapKind,
  ManagementMode,
  ModelProvider,
  PrincipalKind,
  EnvironmentAssignment,
  RollupStatus,
  TelemetryCheck,
  ProcessingScope,
} from './types'

/** A count with its noun, so a single resource reads "1 gateway" rather than "1 gateways". */
export function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`
}

/** Names for a gateway's management mode, shared by the gateway header and its mode control. */
export const MANAGEMENT_MODE_LABELS: Record<ManagementMode, string> = {
  observe: 'Observe',
  manage: 'Manage',
}

/** Providers a model pool can use whose requests leave Azure, by the name a member's badge shows. */
const OUTSIDE_AZURE_LABELS: Partial<Record<ModelProvider, string>> = {
  awsBedrock: 'AWS Bedrock',
  anthropic: 'Anthropic API',
}

export function outsideAzureLabel(provider?: ModelProvider | null): string | null {
  return (provider && OUTSIDE_AZURE_LABELS[provider]) || null
}

/** Display names for model providers, shared by every surface that shows a detection result. */
export const AI_KIND_LABELS: Record<AiBackendKind, string> = {
  azureOpenAi: 'Azure OpenAI',
  azureAiFoundry: 'Azure AI Foundry',
  azureAiInference: 'Azure AI inference',
  openAi: 'OpenAI',
  anthropic: 'Anthropic',
  googleVertex: 'Google Vertex AI',
  awsBedrock: 'AWS Bedrock',
  otherLlm: 'Model endpoint',
  none: '',
}

export const providerLabels: Record<ModelProvider, string> = {
  azureOpenAi: 'Azure OpenAI',
  azureAiFoundry: 'Azure AI Foundry',
  openAiCompatible: 'OpenAI compatible',
  awsBedrock: 'AWS Bedrock',
  googleVertex: 'Google Vertex AI',
  anthropic: 'Anthropic API',
  openAi: 'OpenAI API',
}

export function providerLabel(provider: string): string {
  return Object.hasOwn(providerLabels, provider) ? providerLabels[provider as ModelProvider] : provider
}

export const PRINCIPAL_KIND_LABELS: Record<PrincipalKind, string> = {
  user: 'Person',
  agentIdentity: 'Agent',
  agentUser: 'Agent user',
  securityGroup: 'Security group',
  servicePrincipal: 'Application',
  managedIdentity: 'Managed identity',
}

export const ENTITLEMENT_SUBJECT_KIND_LABELS: Record<EntitlementSubjectKind, string> = {
  user: 'Person',
  application: 'Application',
  securityGroup: 'Security group',
  group: 'MOSAIC group',
}

export const GRANT_OVERLAP_KIND_LABELS: Record<GrantOverlapKind, string> = {
  groups: 'Security groups overlap',
  directAndGroup: 'Direct grant overrides group grant',
  multipleGroups: 'Multiple security groups apply',
}

/** How current a gateway's rolled-up usage is. A gateway with no governed APIs has none to roll up. */
export const FRESHNESS_STATUS_LABELS: Record<FreshnessStatus, string> = {
  current: 'Current',
  delayed: 'Delayed',
  failing: 'Failing',
  pending: 'Waiting for data',
  notLinked: 'No governed APIs',
}

export const TELEMETRY_CHECK_STATUS_LABELS: Record<TelemetryCheck['status'], string> = {
  ok: 'OK',
  warning: 'Warning',
  error: 'Error',
  unknown: 'Unknown',
}

export const BACKFILL_STATUS_LABELS: Record<RollupStatus['backfillStatus'], string> = {
  idle: 'Not requested',
  running: 'Running',
  done: 'Done',
  failed: 'Failed',
}

/** How a model deployment's capacity is bought. The API reads it from the deployment's SKU. */
export const CAPACITY_TYPE_LABELS: Record<CapacityType, string> = {
  provisioned: 'Provisioned',
  payAsYouGo: 'Pay-as-you-go',
  batch: 'Batch',
  unknown: 'Unknown',
}

/** Where Azure may process a model deployment's requests. */
export const PROCESSING_SCOPE_LABELS: Record<ProcessingScope, string> = {
  global: 'Global',
  dataZone: 'Data zone',
  regional: 'Regional',
  unknown: 'Unknown',
}

/** An Identity page tab that lists principals. The dashboard counts principals by the same tabs. */
export type PrincipalTab = 'users' | 'agents' | 'workloads'

export function principalTabForKind(kind: PrincipalKind): PrincipalTab {
  if (kind === 'user') {
    return 'users'
  }
  if (kind === 'agentIdentity' || kind === 'agentUser') {
    return 'agents'
  }
  return 'workloads'
}

export function subjectKindForPrincipal(kind: PrincipalKind): Exclude<EntitlementSubjectKind, 'group'> {
  if (kind === 'user' || kind === 'agentUser') {
    return 'user'
  }
  if (kind === 'securityGroup') {
    return 'securityGroup'
  }
  return 'application'
}

export function environmentAssignmentResourceNoun(assignments: EnvironmentAssignment[]): string {
  const kinds = new Set(assignments.map((assignment) => assignment.resourceKind))
  const count = assignments.length
  if (kinds.size !== 1) return count === 1 ? 'resource' : 'resources'
  const [kind] = kinds
  if (kind === 'mcpEndpoint') return count === 1 ? 'MCP server' : 'MCP servers'
  if (kind === 'modelEndpoint') return count === 1 ? 'endpoint' : 'endpoints'
  return count === 1 ? 'resource' : 'resources'
}
