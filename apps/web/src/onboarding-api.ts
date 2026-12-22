import type { WeeklyTimeWindow } from './admin-types'
import type { DeploymentModelRef, DeploymentQuota, ModelDeploymentCreate, ModelProvider, QuotaPeriod } from './types'

export type CatalogEventKind = 'newModel' | 'newVersion' | 'newDeploymentType'
export interface CatalogEvent {
  id: string; kind: CatalogEventKind; endpointId: string; endpointName: string; provider: ModelProvider
  location: string | null; model: DeploymentModelRef; lifecycleStatus: string | null
  capabilities: string[]; skuNames: string[]; isDefaultVersion: boolean; addedSkuName: string | null
  runId: string; detectedAt: string; detectedBy: 'schedule' | 'administrator'; acknowledgedAt: string | null
}
export interface PublicationChoice {
  gatewayId: string; tokensPerMinute: number | null; tokenQuota: number | null; tokenQuotaPeriod: QuotaPeriod | null
  keysEnabled: boolean; entraEnabled: boolean
}
export interface OnboardingPolicyInput {
  name: string; description: string | null; enabled: boolean; mode: 'stageForApproval' | 'autoApply'
  match: {
    events: CatalogEventKind[]; providers: ModelProvider[]; publishers: string[]; namePatterns: string[]
    capabilities: string[]; regions: string[]; includePreview: boolean
  }
  endpointIds: string[]
  deployment: {
    skuPreference: string[]
    capacity: { strategy: 'maxAvailable' | 'fixed'; fixed: number | null; ceiling: number | null }
    nameTemplate: string
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable' | 'OnceCurrentVersionExpired' | 'NoAutoUpgrade'
  }
  exposure: { kind: 'none' | 'publication' | 'pool'; publication: PublicationChoice | null; pool: { poolId: string } | null }
  guardrails: {
    productionOptIn: boolean; schedule: { timeZone: string; windows: WeeklyTimeWindow[] } | null
    minimumAgeHours: number; maxAutomaticDeployments: number
    maxInputPrice: number | null; maxOutputPrice: number | null; maxMonthlyCost: number | null
  }
}
export interface OnboardingPolicy extends OnboardingPolicyInput { id: string; revision: number; createdAt: string; updatedAt: string }
export interface OnboardingStatus {
  settings: { revision: number; watchEnabled: boolean; watchIntervalHours: number; automationEnabled: boolean }
  supportedEndpoints: number; lastCheckedAt: string | null; failedEndpoints: string[]
  automaticPolicies: number; automationBlockedReason: string | null
}
export interface OnboardingSettingsUpdate { expectedRevision: number; watchEnabled: boolean; watchIntervalHours: number; automationEnabled: boolean }
export interface PlanCheck { code: string; result: 'pass' | 'review' | 'block'; message: string }
export interface OnboardingPlan {
  id: string; policyId: string; policyRevision: number; policy: OnboardingPolicyInput
  status: Exclude<EventOutcome, 'reported' | 'acknowledged'>; reason: string | null; notBefore: string | null
  resolution: {
    resolvedAt: string; digest: string; endpointName: string; location: string | null
    environment: string | null; environmentName: string | null; production: boolean | null
    configuration: ModelDeploymentCreate | null; quota: DeploymentQuota | null
    price: { inputPerMillion: number | null; outputPerMillion: number | null; monthlyCost: number | null; source: string | null; reason: string | null }
    exposure: {
      kind: 'none' | 'publication' | 'pool'; publication: PublicationChoice | null
      gatewayId: string | null; gatewayName: string | null; poolId: string | null; poolName: string | null
      poolModelName: string | null; joinsExistingModel: boolean
    }
    existingDeployments: string[]; checks: PlanCheck[]
  }
  steps: { kind: 'deploy' | 'publish' | 'joinPool'; status: 'pending' | 'running' | 'succeeded' | 'failed' | 'needsAttention'; message: string | null; runId: string | null }[]
  automatic: boolean; decidedBy: string | null; completedAt: string | null; revision: number
  history: { at: string; actor: string; action: string; note: string | null }[]
}
export type EventOutcome = 'reported' | 'acknowledged' | 'staged' | 'waiting' | 'applying' | 'applied' | 'failed' | 'needsAttention' | 'dismissed' | 'superseded'
export interface CatalogEventView { event: CatalogEvent; outcome: EventOutcome; plan: OnboardingPlan | null }
export interface PolicyPreviewItem {
  eventId: string; model: DeploymentModelRef; endpointName: string
  outcome: 'wouldDeploy' | 'wouldWait' | 'wouldPrepare' | 'blocked' | 'notCovered'; reasons: string[]
}
export interface PolicyPreview { items: PolicyPreviewItem[]; truncated: boolean }
export interface OnboardingChoices {
  endpoints: { id: string; name: string; provider: ModelProvider; location: string | null; environment: string | null; production: boolean | null; managed: boolean }[]
  publishers: string[]; capabilities: string[]; skuNames: string[]
}
export interface ModelSummaryView {
  available: boolean; unavailableReason: string | null; outOfDate: boolean
  advisory: { advisorName: string | null; generatedAt: string; output: { summary: string; points: { explanation: string }[]; missingInformation: string[] } } | null
}

type Request = <R>(path: string, options?: { method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'; body?: unknown }) => Promise<R>
export function onboardingApi(request: Request) {
  const path = (value: string) => `/api/v1/model-onboarding${value}`
  const id = encodeURIComponent
  const plan = (eventId: string, action: string, body?: unknown) =>
    request<CatalogEventView>(path(`/events/${id(eventId)}/plan/${action}`), { method: 'POST', body })
  return {
    getOnboardingStatus: () => request<OnboardingStatus>(path('/status')),
    saveOnboardingSettings: (body: OnboardingSettingsUpdate) => request<OnboardingStatus>(path('/settings'), { method: 'PUT', body }),
    getOnboardingChoices: () => request<OnboardingChoices>(path('/choices')),
    listOnboardingPolicies: () => request<OnboardingPolicy[]>(path('/policies')),
    saveOnboardingPolicy: (policyId: string | null, body: OnboardingPolicyInput & { expectedRevision?: number; enableConfirmed: boolean }) =>
      request<OnboardingPolicy>(path(`/policies${policyId ? `/${id(policyId)}` : ''}`), { method: policyId ? 'PUT' : 'POST', body }),
    deleteOnboardingPolicy: (policyId: string, expectedRevision: number) =>
      request<void>(path(`/policies/${id(policyId)}?expected_revision=${expectedRevision}`), { method: 'DELETE' }),
    // The saved policy's ID makes its earlier automatic deployments count against its limit.
    previewOnboardingPolicy: (body: OnboardingPolicyInput & { policyId?: string }) => request<PolicyPreview>(path('/policies/preview'), { method: 'POST', body }),
    listCatalogEvents: () => request<CatalogEventView[]>(path('/events')),
    acknowledgeCatalogEvent: (eventId: string) => request<CatalogEventView>(path(`/events/${id(eventId)}/acknowledge`), { method: 'POST' }),
    approveOnboardingPlan: (eventId: string, expectedDigest: string) => plan(eventId, 'approve', { expectedDigest }),
    dismissOnboardingPlan: (eventId: string) => plan(eventId, 'dismiss'),
    refreshOnboardingPlan: (eventId: string) => plan(eventId, 'refresh'),
    continueOnboardingPlan: (eventId: string) => plan(eventId, 'continue'),
    getModelSummary: (eventId: string) => request<ModelSummaryView>(path(`/events/${id(eventId)}/summary`)),
    writeModelSummary: (eventId: string) => request<ModelSummaryView>(path(`/events/${id(eventId)}/summary`), { method: 'POST' }),
  }
}
export type OnboardingApi = ReturnType<typeof onboardingApi>
