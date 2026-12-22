import type { CatalogEvent, CatalogEventView, OnboardingChoices, OnboardingPlan, OnboardingPolicy, OnboardingPolicyInput, OnboardingStatus } from '../onboarding-api'

const time = '2026-12-22T11:00:00Z'
export const catalogEvent: CatalogEvent = {
  id: 'event_1', kind: 'newVersion', endpointId: 'endpoint_1', endpointName: 'Fictional OpenAI', provider: 'azureOpenAi', location: 'eastus2',
  model: { modelFormat: 'OpenAI', modelName: 'gpt-4.1', modelVersion: '2025-04-14' }, lifecycleStatus: 'GenerallyAvailable',
  capabilities: ['chatCompletion'], skuNames: ['GlobalStandard'], isDefaultVersion: true, addedSkuName: null,
  runId: 'discoveryrun_1', detectedAt: time, detectedBy: 'schedule', acknowledgedAt: null,
}
export const policyInput: OnboardingPolicyInput = {
  name: 'GPT-4 family', description: null, enabled: true, mode: 'stageForApproval',
  match: { events: ['newModel', 'newVersion'], providers: [], publishers: ['OpenAI'], namePatterns: ['gpt-4*'], capabilities: [], regions: [], includePreview: false },
  endpointIds: ['endpoint_1'],
  deployment: { skuPreference: ['GlobalStandard'], capacity: { strategy: 'maxAvailable', fixed: null, ceiling: 150 }, nameTemplate: '{model}-{version}', versionUpgradeOption: 'NoAutoUpgrade' },
  exposure: { kind: 'publication', publication: { gatewayId: 'gateway_1', tokensPerMinute: 12000, tokenQuota: null, tokenQuotaPeriod: null, keysEnabled: true, entraEnabled: true }, pool: null },
  guardrails: { productionOptIn: false, schedule: null, minimumAgeHours: 24, maxAutomaticDeployments: 3, maxInputPrice: null, maxOutputPrice: null, maxMonthlyCost: null },
}
export const policy: OnboardingPolicy = { ...policyInput, id: 'policy_1', revision: 2, createdAt: time, updatedAt: time }
export const plan: OnboardingPlan = {
  id: 'plan_1', policyId: 'policy_1', policyRevision: 2, policy: policyInput, status: 'staged', reason: null, notBefore: null,
  resolution: {
    resolvedAt: time, digest: 'd'.repeat(64), endpointName: 'Fictional OpenAI', location: 'eastus2', environment: 'production', environmentName: 'Production', production: true,
    configuration: { deploymentName: 'gpt-4.1-2025-04-14', model: catalogEvent.model, skuName: 'GlobalStandard', capacity: 150, versionUpgradeOption: 'NoAutoUpgrade' },
    quota: { usageName: 'OpenAI.GlobalStandard.gpt-4.1', currentValue: 0, limit: 450, available: 450, blocked: false },
    price: { inputPerMillion: 2, outputPerMillion: 8, monthlyCost: null, source: 'seed', reason: null },
    exposure: { kind: 'publication', publication: policyInput.exposure.publication, gatewayId: 'gateway_1', gatewayName: 'Fictional gateway', poolId: null, poolName: null, poolModelName: null, joinsExistingModel: false },
    existingDeployments: ['gpt-4o'], checks: [{ code: 'canDeploy', result: 'pass', message: 'MOSAIC may create deployments on this account.' }],
  },
  steps: [{ kind: 'deploy', status: 'pending', message: null, runId: null }, { kind: 'publish', status: 'pending', message: null, runId: null }],
  automatic: false, decidedBy: null, completedAt: null, revision: 1, history: [{ at: time, actor: 'system:model-onboarding', action: 'prepared', note: null }],
}
export const view = (changes: Partial<OnboardingPlan> = {}): CatalogEventView => {
  const changed = { ...plan, ...changes }
  return { event: catalogEvent, outcome: changed.status, plan: changed }
}
export const reported: CatalogEventView = { event: catalogEvent, outcome: 'reported', plan: null }
export const status: OnboardingStatus = {
  settings: { revision: 3, watchEnabled: true, watchIntervalHours: 24, automationEnabled: false },
  supportedEndpoints: 2, lastCheckedAt: time, failedEndpoints: [], automaticPolicies: 0, automationBlockedReason: null,
}
export const choices: OnboardingChoices = {
  endpoints: [
    { id: 'endpoint_1', name: 'Fictional OpenAI', provider: 'azureOpenAi', location: 'eastus2', environment: 'production', production: true, managed: true },
    { id: 'endpoint_2', name: 'Fictional Foundry', provider: 'azureAiFoundry', location: 'westus3', environment: 'development', production: false, managed: false },
  ],
  publishers: ['Meta', 'OpenAI'], capabilities: ['chatCompletion', 'embeddings'], skuNames: ['DataZoneStandard', 'GlobalStandard', 'ProvisionedManaged'],
}
