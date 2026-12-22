import { validTimeZone } from './admin-governance'
import type { WeeklyTimeWindow } from './admin-types'
import { DAY_NAMES, zoneLabel } from './approval-policy'
import { environmentLabel } from './environments'
import type { CatalogEvent, CatalogEventKind, CatalogEventView, EventOutcome, OnboardingPlan, OnboardingPolicyInput, PolicyPreview } from './onboarding-api'
import type { DeploymentModelRef, EnvironmentCatalogView } from './types'

const list = new Intl.ListFormat('en', { type: 'conjunction' })
const either = new Intl.ListFormat('en', { type: 'disjunction' })
const spaced = (value: string) => value.replace(/([a-z0-9])([A-Z])/g, '$1 $2')

/** Azure's deployment types in words. "Managed" is on every provisioned type, so it says nothing. */
export const skuLabel = (name: string) => spaced(name.replace(/Managed$/, ''))
export const isProvisioned = (name: string) => /provisioned/i.test(name)
export const isBatch = (name: string) => /batch/i.test(name)

const CAPABILITIES: Record<string, string> = {
  chatcompletion: 'Chat', completion: 'Text completion', embeddings: 'Embeddings', imagegenerations: 'Images',
  audio: 'Audio', realtime: 'Realtime', responses: 'Responses', finetune: 'Fine-tuning', assistants: 'Assistants',
}
export const capabilityLabel = (name: string) => CAPABILITIES[name.toLowerCase()]
  ?? spaced(name).replace(/^./, letter => letter.toUpperCase())

const REGION_WORDS = ['north', 'south', 'east', 'west', 'central', 'us', 'uk', 'europe', 'asia', 'australia', 'canada', 'japan',
  'korea', 'france', 'germany', 'sweden', 'switzerland', 'norway', 'india', 'brazil', 'poland', 'spain', 'italy', 'southeast', 'northeast']
/** "eastus2" as "East US 2". A region it can't split stays as Azure writes it. */
export function regionLabel(region: string | null | undefined) {
  if (!region) return 'Unknown region'
  const pattern = new RegExp(`^(?:(?:${[...REGION_WORDS].sort((a, b) => b.length - a.length).join('|')})|\\d)+$`)
  if (!pattern.test(region)) return region
  const words = region.match(new RegExp(`${[...REGION_WORDS].sort((a, b) => b.length - a.length).join('|')}|\\d+`, 'g')) ?? [region]
  return words.map(word => word === 'us' || word === 'uk' ? word.toUpperCase() : word.replace(/^./, letter => letter.toUpperCase())).join(' ')
}

export const publisherOf = (model: DeploymentModelRef) => model.modelPublisher ?? model.modelFormat
export const modelTitle = (model: DeploymentModelRef) => `${model.modelName} · ${model.modelVersion}`

/** Short enough for a list row, and without seconds nobody needs. */
export const shortTime = (value?: string | null) => value ? new Date(value).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }) : 'Never'

export const KIND_LABELS: Record<CatalogEventKind, string> = {
  newModel: 'New model', newVersion: 'New version', newDeploymentType: 'New deployment type',
}
type BadgeColor = 'warning' | 'success' | 'informative' | 'brand' | 'danger'
/** Whether the plan's deployment exists, or may: it was sent and not refused. The API continues such a plan and never starts it over. */
export function mayBeDeployed(plan: OnboardingPlan): boolean {
  const step = plan.steps.find(item => item.kind === 'deploy')
  return step !== undefined && step.status !== 'failed' && (step.status === 'succeeded' || step.runId !== null)
}

export function describeDismissal(plan: OnboardingPlan): string {
  const step = plan.steps.find(item => item.kind === 'deploy')
  const name = plan.resolution.configuration?.deploymentName ?? 'The deployment'
  if (step?.status === 'succeeded') return `Dismissed. ${name} is still deployed in Azure and billed as usual. Continue to finish the plan, or delete the deployment in Azure.`
  if (mayBeDeployed(plan)) return `Dismissed before its deployment was confirmed. ${name} may exist in Azure and be billed. Check Deployment history on the endpoint.`
  return step?.status === 'failed' ? 'Dismissed after the deployment failed.' : 'Dismissed. Nothing was created.'
}

export function outcomeBadge(view: Pick<CatalogEventView, 'outcome' | 'plan'>): { label: string; color: BadgeColor } {
  const labels: Record<EventOutcome, { label: string; color: BadgeColor }> = {
    reported: { label: 'Told you only', color: 'informative' },
    acknowledged: { label: 'Seen', color: 'informative' },
    staged: { label: 'Needs your approval', color: 'warning' },
    waiting: { label: 'Waiting to deploy', color: 'brand' },
    applying: { label: 'Deploying now', color: 'brand' },
    applied: view.plan?.automatic ? { label: 'Deployed automatically', color: 'success' } : { label: 'Deployed', color: 'success' },
    failed: { label: 'Stopped', color: 'danger' },
    needsAttention: { label: 'Needs attention', color: 'warning' },
    dismissed: { label: 'Dismissed', color: 'informative' },
    superseded: { label: 'Deployed another way', color: 'informative' },
  }
  return labels[view.outcome]
}

export const price = (value: number) => value.toLocaleString('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: 4 })
export function describePrice(value: OnboardingPlan['resolution']['price']) {
  if (value.reason) return value.reason
  if (value.monthlyCost != null) return `${price(value.monthlyCost)} a month while it exists, from the price list.`
  const parts = [
    value.inputPerMillion != null && `${price(value.inputPerMillion)} in`,
    value.outputPerMillion != null && `${price(value.outputPerMillion)} out`,
  ].filter(Boolean)
  return `${parts.join(' and ')} per million tokens, from the price list.`
}

function clock(value: string) {
  const [hour, minute] = value.split(':').map(Number)
  return new Date(2026, 0, 1, hour, minute).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
}
export function describeWindow(window: WeeklyTimeWindow) {
  const days = [...window.daysOfWeek].sort().join('')
  const names = days === '01234' ? 'weekdays' : days === '0123456' ? 'every day' : list.format(window.daysOfWeek.map(day => DAY_NAMES[day]))
  return `${names || 'no days'}, ${clock(window.startTime)} to ${clock(window.endTime)}${window.endTime < window.startTime ? ' the next day' : ''}`
}

export interface PolicyNames {
  endpoints?: { id: string; name: string; location: string | null; environment: string | null }[]
  gateways?: { id: string; name: string }[]
  pools?: { id: string; displayName: string }[]
  environments?: EnvironmentCatalogView
}

const UPGRADES = {
  NoAutoUpgrade: 'Azure never upgrades it on its own',
  OnceNewDefaultVersionAvailable: 'Azure upgrades it when a new default version appears',
  OnceCurrentVersionExpired: 'Azure upgrades it when its version is retired',
} as const
export const upgradeLabel = (value: string | null | undefined) => UPGRADES[value as keyof typeof UPGRADES] ?? 'Azure decides when to upgrade it'

const EVENT_WORDS: Record<CatalogEventKind, string> = {
  newModel: 'a new model', newVersion: 'a new version', newDeploymentType: 'a new deployment type for a version',
}
function patternWords(pattern: string) {
  const plain = pattern.replaceAll('*', '')
  if (!pattern.includes('*')) return `is ${plain}`
  if (pattern === `${plain}*`) return `starts with ${plain}`
  if (pattern === `*${plain}`) return `ends with ${plain}`
  return pattern === `*${plain}*` ? `contains ${plain}` : `matches ${pattern}`
}
export function describeMatch({ match }: OnboardingPolicyInput) {
  return [
    `Azure lists ${either.format(match.events.map(item => EVENT_WORDS[item]))}`,
    match.publishers.length ? `from ${either.format(match.publishers)}` : 'from any publisher',
    ...(match.namePatterns.length ? [`whose name ${either.format(match.namePatterns.map(patternWords))}`] : []),
    ...(match.capabilities.length ? [`that does ${list.format(match.capabilities.map(item => capabilityLabel(item).toLowerCase()))}`] : []),
    ...(match.regions.length ? [`in ${either.format(match.regions.map(regionLabel))}`] : []),
    match.includePreview ? 'including previews' : 'that is generally available',
  ]
}
export function describeEndpoints(policy: OnboardingPolicyInput, names: PolicyNames) {
  if (!policy.endpointIds.length) return ['No endpoint chosen']
  return policy.endpointIds.map(id => {
    const endpoint = names.endpoints?.find(item => item.id === id)
    if (!endpoint) return names.endpoints ? 'An endpoint that is no longer available' : 'Loading'
    return `${endpoint.name} · ${regionLabel(endpoint.location)} · ${environmentLabel(names.environments, endpoint.environment)}`
  })
}
export function describeDeployment({ deployment }: OnboardingPolicyInput) {
  const { capacity, skuPreference } = deployment
  const example = deployment.nameTemplate.replace('{model}', 'gpt-4.1').replace('{version}', '2025-04-14').replace('{sku}', skuPreference[0] ?? 'Standard')
  return [
    skuPreference.length > 1 ? `${skuPreference.map(skuLabel).join(', then ')}: the first with free quota` : skuPreference.length ? `${skuLabel(skuPreference[0])} only` : 'No deployment type chosen',
    capacity.strategy === 'fixed' ? `Capacity ${capacity.fixed?.toLocaleString() ?? 'not set'}` : `All free quota${capacity.ceiling ? `, up to capacity ${capacity.ceiling.toLocaleString()}` : ''}`,
    `Named like ${example}. ${upgradeLabel(deployment.versionUpgradeOption)}`,
  ]
}
export function describeLimit(choice: NonNullable<OnboardingPolicyInput['exposure']['publication']>) {
  const parts = [
    choice.tokensPerMinute != null && `${choice.tokensPerMinute.toLocaleString()} tokens a minute`,
    choice.tokenQuota != null && `${choice.tokenQuota.toLocaleString()} tokens ${{ Hourly: 'an hour', Daily: 'a day', Weekly: 'a week', Monthly: 'a month', Yearly: 'a year' }[choice.tokenQuotaPeriod ?? 'Monthly']}`,
  ].filter(Boolean)
  return `${parts.join(' and ')} for each subscription`
}
export function describeExposure({ exposure }: OnboardingPolicyInput, names: PolicyNames) {
  if (exposure.publication) return [
    `Publish on ${names.gateways?.find(item => item.id === exposure.publication!.gatewayId)?.name ?? (names.gateways ? 'a gateway that is no longer registered' : 'a gateway')}`,
    `Limited to ${describeLimit(exposure.publication)}`,
    'Nobody can call it until a cost center is given access',
  ]
  if (exposure.pool) return [
    `Join ${names.pools?.find(item => item.id === exposure.pool!.poolId)?.displayName ?? (names.pools ? 'a pool that no longer exists' : 'a pool')}`,
    'Added to a model the pool already serves, it takes no traffic until someone turns it on',
  ]
  return ['Nothing. It is deployed in Azure and left unpublished']
}
export const describeMode = ({ mode }: OnboardingPolicyInput) => mode === 'autoApply'
  ? ['No. Deploy without asking, inside the safety limits'] : ['Yes. Prepare a plan and wait for an administrator to approve it']
export function describeSafety(policy: OnboardingPolicyInput) {
  if (policy.mode !== 'autoApply') return ['Nothing is deployed until someone approves']
  const limits = policy.guardrails
  return [
    limits.productionOptIn ? 'Production is allowed' : 'Never in production',
    limits.schedule ? `Only ${limits.schedule.windows.map(describeWindow).join('; ')} (${zoneLabel(limits.schedule.timeZone)})` : 'At any time of day',
    limits.minimumAgeHours ? `Waits ${limits.minimumAgeHours} hour${limits.minimumAgeHours === 1 ? '' : 's'} after a model appears` : 'As soon as a model appears',
    `At most ${limits.maxAutomaticDeployments} in any 30 days`,
    limits.maxInputPrice != null || limits.maxOutputPrice != null
      ? `Only if ${[limits.maxInputPrice != null && `input costs at most ${price(limits.maxInputPrice)}`, limits.maxOutputPrice != null && `output costs at most ${price(limits.maxOutputPrice)}`].filter(Boolean).join(' and ')} per million tokens`
      : 'Any price, if the price list has one',
    ...(policy.deployment.skuPreference.some(isProvisioned)
      ? [limits.maxMonthlyCost != null ? `Provisioned capacity up to ${price(limits.maxMonthlyCost)} a month` : 'Never provisioned capacity, because no monthly limit is set'] : []),
  ]
}

const many = (count: number, one: string, more = `${one}s`) => `${count} ${count === 1 ? one : more}`
export function describePreview(preview: PolicyPreview) {
  const count = (outcome: PolicyPreview['items'][number]['outcome']) => preview.items.filter(item => item.outcome === outcome).length
  if (!preview.items.length) return 'No new models are waiting now'
  const parts = [
    count('wouldDeploy') && `deploy ${count('wouldDeploy')} now`,
    count('wouldWait') && `deploy ${count('wouldWait')} later`,
    count('wouldPrepare') && `prepare ${many(count('wouldPrepare'), 'plan')} for you`,
    count('blocked') && `prepare ${many(count('blocked'), 'plan')} that can't run yet`,
  ].filter((item): item is string => Boolean(item))
  const left = count('notCovered')
  return parts.length
    ? `Today this would ${list.format(parts)}${left ? `, and leave ${left} alone` : ''}`
    : `Today this covers none of the ${many(left, 'new model')}`
}
export const PREVIEW_LABELS: Record<PolicyPreview['items'][number]['outcome'], { label: string; color: BadgeColor }> = {
  wouldDeploy: { label: 'Would deploy', color: 'success' }, wouldWait: { label: 'Would deploy later', color: 'brand' },
  wouldPrepare: { label: 'Would ask you', color: 'warning' }, blocked: { label: "Can't run yet", color: 'danger' },
  notCovered: { label: 'Not covered', color: 'informative' },
}

export function newPolicy(event?: CatalogEvent): OnboardingPolicyInput {
  return {
    name: '', description: null, enabled: false, mode: 'stageForApproval',
    match: {
      events: ['newModel', 'newVersion'], providers: [], publishers: event ? [publisherOf(event.model)] : [], namePatterns: [],
      capabilities: [], regions: [], includePreview: false,
    },
    endpointIds: event ? [event.endpointId] : [],
    deployment: {
      skuPreference: [], capacity: { strategy: 'maxAvailable', fixed: null, ceiling: null },
      nameTemplate: '{model}-{version}', versionUpgradeOption: 'NoAutoUpgrade',
    },
    exposure: { kind: 'none', publication: null, pool: null },
    guardrails: {
      productionOptIn: false, schedule: null, minimumAgeHours: 24, maxAutomaticDeployments: 3,
      maxInputPrice: null, maxOutputPrice: null, maxMonthlyCost: null,
    },
  }
}
export const newPublication = (gatewayId: string) => ({
  gatewayId, tokensPerMinute: 12_000, tokenQuota: null, tokenQuotaPeriod: null, keysEnabled: true, entraEnabled: true,
})

const HISTORY: Record<string, string> = {
  prepared: 'Plan prepared', refreshed: 'Checked again', approved: 'Approved', started: 'Started automatically', waiting: 'Waiting for its time',
  handedOver: 'Left for a person', returned: 'Sent back before anything was created', deploySucceeded: 'Deployed', publishSucceeded: 'Published',
  joinPoolSucceeded: 'Added to the pool', applied: 'Finished', failed: 'Stopped', needsAttention: 'Needs attention', continued: 'Continued',
  dismissed: 'Dismissed', superseded: 'No longer needed',
}
export const historyLabel = (action: string) => HISTORY[action] ?? spaced(action)

export type PolicyPart = 'when' | 'where' | 'deploy' | 'then' | 'how' | 'safety'
const whole = (value: number | null) => value != null && Number.isInteger(value) && value >= 1
const NAME_PATTERN = /^[A-Za-z0-9*][A-Za-z0-9._*-]{0,119}$/
export function policyProblems(policy: OnboardingPolicyInput): Partial<Record<PolicyPart, string>> {
  const { match, deployment, exposure, guardrails } = policy
  const { capacity } = deployment
  const problems: Partial<Record<PolicyPart, string>> = {}
  if (!match.events.length) problems.when = 'Choose at least one kind of news.'
  else if (match.namePatterns.some(item => !NAME_PATTERN.test(item))) problems.when = 'A name can use letters, digits, dots, hyphens, underscores and *.'
  if (!policy.endpointIds.length) problems.where = 'Choose at least one endpoint.'
  if (!deployment.skuPreference.length) problems.deploy = 'Choose a deployment type.'
  else if (capacity.strategy === 'fixed' ? !whole(capacity.fixed) : capacity.ceiling != null && !whole(capacity.ceiling)) problems.deploy = 'Capacity must be a whole number, 1 or more.'
  else if (!deployment.nameTemplate.includes('{model}') || !deployment.nameTemplate.includes('{version}')
    || /[{}]/.test(deployment.nameTemplate.replace(/\{(model|version|sku)\}/g, ''))) problems.deploy = 'The name needs {model} and {version}, and can add only {sku}.'
  if (exposure.publication) {
    const { tokensPerMinute, tokenQuota, keysEnabled, entraEnabled } = exposure.publication
    if (tokensPerMinute == null && tokenQuota == null) problems.then = 'Set at least one token limit.'
    else if ([tokensPerMinute, tokenQuota].some(item => item != null && !whole(item))) problems.then = 'Token limits must be whole numbers, 1 or more.'
    else if (!keysEnabled && !entraEnabled) problems.then = 'Choose keys, Microsoft Entra ID, or both.'
  }
  if (exposure.kind !== 'none' && deployment.skuPreference.some(isBatch)) problems.then = "A batch deployment can't be published or join a pool."
  if (policy.mode === 'autoApply') {
    const windows = guardrails.schedule?.windows
    if (guardrails.schedule && !validTimeZone(guardrails.schedule.timeZone)) problems.safety = 'Choose a time zone.'
    else if (windows?.some(item => !item.daysOfWeek.length || !item.startTime || !item.endTime || item.startTime === item.endTime)) problems.safety = 'Give each set of hours a day, a start and a different end.'
    else if (!Number.isInteger(guardrails.minimumAgeHours) || guardrails.minimumAgeHours < 0 || guardrails.minimumAgeHours > 1440) problems.safety = 'The wait must be a whole number of hours, up to 1,440.'
    else if (!whole(guardrails.maxAutomaticDeployments) || guardrails.maxAutomaticDeployments > 50) problems.safety = 'The number of deployments must be from 1 to 50.'
    else if ([guardrails.maxInputPrice, guardrails.maxOutputPrice, guardrails.maxMonthlyCost].some(item => item != null && !(item >= 0))) problems.safety = 'Cost limits must be 0 or more.'
  }
  return problems
}
