import { resourceKey } from './attribution'
import type { CostCenterLimit, EntitlementResource, ModelProvider, PersonLimits, PooledQuota, QuotaPeriod } from './types'

/** Rules for new models. See ADR 0058. The names here are the API's own. */
export const MAX_RULES = 20
export const MAX_RULE_NAME = 120

export type AdoptionMode = 'hold' | 'add'
export type AdoptedAccess = 'requestOnly' | 'automatic'
export type AdoptionStatus = 'held' | 'blocked' | 'added' | 'dismissed' | 'superseded'
export type AdoptionOutcome = 'nothing' | 'hold' | 'add' | 'blocked'

export interface ClassBound { classKey: string; most: AdoptionMode }
export interface Ceilings {
  maxPersonTokensPerMinute: number | null
  maxPersonMonthlyTokens: number | null
  maxPersonCallsPerMinute: number | null
  maxPersonMonthlyCalls: number | null
  maxPooledMonthlyTokens: number | null
  maxPooledMonthlyCalls: number | null
  maxInputPrice: number | null
  maxOutputPrice: number | null
  maxMonthlyCost: number | null
}
export interface AdoptionBounds extends Ceilings {
  classes: ClassBound[]
  automaticAccessAllowed: boolean
  productionAllowed: boolean
  pooledQuotaRequired: boolean
  budgetRequired: boolean
  maxAdds: number
}
/** One cost center's own bounds. Null keeps the tenant's. */
export interface CenterBounds extends Ceilings {
  costCenterId: string
  classes: ClassBound[] | null
  automaticAccessAllowed: boolean | null
  productionAllowed: boolean | null
  pooledQuotaRequired: boolean | null
  budgetRequired: boolean | null
  maxAdds: number | null
}
export interface AdoptionSettings {
  revision: number
  enabled: boolean
  automationEnabled: boolean
  contactsMayWrite: boolean
  startedAt: string | null
  bounds: AdoptionBounds
  centerBounds: CenterBounds[]
}
export interface AdoptionSettingsUpdate extends Pick<AdoptionSettings,
  'enabled' | 'automationEnabled' | 'contactsMayWrite' | 'bounds' | 'centerBounds'> { expectedRevision: number }

export interface AdoptionRule {
  name: string
  classes: string[]
  /** Empty means any. */
  providers: ModelProvider[]
  mode: AdoptionMode
  /** Null in General, where anyone can already ask for any model. */
  access: AdoptedAccess | null
  limits: { kind: 'explicit'; person: PersonLimits | null; pool: PooledQuota | null } | { kind: 'copy'; resource: EntitlementResource }
}
export interface AdoptionPolicy {
  costCenterId: string
  enabled: boolean
  rules: AdoptionRule[]
  savedBy: string
  savedAt: string
  /** What the next save has to name. */
  version: string
}
export interface AdoptionPolicySave {
  expectedVersion: string | null
  enabled: boolean
  enableConfirmed: boolean
  rules: AdoptionRule[]
}
export interface AdoptionCheck { code: string; result: 'hold' | 'block'; message: string }
export interface Adoption {
  id: string
  costCenterId: string
  costCenterName: string
  resource: EntitlementResource
  modelName: string
  classKey: string
  rule: AdoptionRule
  savedBy: string
  access: AdoptedAccess | null
  person: PersonLimits | null
  pool: PooledQuota | null
  inputPrice: number | null
  outputPrice: number | null
  checks: AdoptionCheck[]
  /** Stands for everything a person approves. */
  digest: string
  status: AdoptionStatus
  accessSynced: boolean | null
  decidedBy: string | null
  decidedAt: string | null
  createdAt: string
  history: { at: string; actor: string; action: string; note: string | null }[]
}
export interface AdoptionDecision { outcome: AdoptionOutcome; reason: string | null; checks: AdoptionCheck[] }
export interface AdoptionPreviewItem {
  resource: EntitlementResource
  modelName: string
  classKey: string
  rule: string | null
  whenOn: AdoptionDecision
}
export interface AdoptionPreview { items: AdoptionPreviewItem[]; unclassifiedModels: number; nextSkip: number | null }

// -- how the pages say it ------------------------------------------------------------------------

export const STATUS_LABELS: Record<AdoptionStatus, string> = {
  held: 'Waiting for approval', blocked: 'Can’t be added yet', added: 'Added', dismissed: 'Dismissed', superseded: 'No longer needed',
}
export const MODE_LABELS: Record<AdoptionMode, string> = { hold: 'Ask first', add: 'Add without asking' }
export const ACCESS_LABELS: Record<AdoptedAccess, string> = { requestOnly: 'Members ask for it', automatic: 'Every member gets it' }
export const PERIOD_LABELS: Record<QuotaPeriod, string> = { Hourly: 'an hour', Daily: 'a day', Weekly: 'a week', Monthly: 'a month', Yearly: 'a year' }
const HISTORY_LABELS: Record<string, string> = {
  held: 'Held for approval', blocked: 'Couldn’t be added', checked: 'Checked again', approved: 'Approved', dismissed: 'Dismissed', superseded: 'Closed',
  accessFinished: 'Access for the group prepared', accessNotNeeded: 'Access for the group no longer needed',
}

export const accessLabel = (access: AdoptedAccess | null) => access ? ACCESS_LABELS[access] : 'Limits only'
export const historyLabel = (action: string) => HISTORY_LABELS[action] ?? action
export const price = (value: number | null) => value === null ? 'not known' : `$${value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`
export const classNames = (keys: readonly string[], labels: ReadonlyMap<string, string>) => keys.map((key) => labels.get(key) ?? key).join(', ')

/** Limits the way someone would say them. */
export function limitsSentence(person: PersonLimits | null, pool: PooledQuota | null) {
  const parts: string[] = []
  const say = (value: number | null | undefined, what: string) => { if (value) parts.push(`${value.toLocaleString('en-US')} ${what}`) }
  say(person?.tokensPerMinute, 'tokens a minute for each person')
  say(person?.tokenQuota, `tokens ${PERIOD_LABELS[person?.tokenQuotaPeriod ?? 'Monthly']} for each person`)
  say(person?.callsPerMinute, 'calls a minute for each person')
  say(person?.callQuota, `calls ${PERIOD_LABELS[person?.callQuotaPeriod ?? 'Monthly']} for each person`)
  say(pool?.monthlyTokens, 'tokens a month for everyone together')
  say(pool?.monthlyCalls, 'calls a month for everyone together')
  return parts.join(', ') || 'No limits'
}

/** Says that the rule changed since. It never stops an approval, but the person has to see it. */
export const ruleNews = (add: Adoption) => add.checks.find((item) => item.code === 'ruleChanged' || item.code === 'ruleOff')

// True of every model until adding without asking can be turned on, so any other reason says more.
const SAYS_LITTLE = new Set(['automationOff', 'notAlwaysRunning'])

/** What would happen, and the reason that matters most: what to fix, or else why it waits. */
export function previewSays(decision: AdoptionDecision, automationEnabled: boolean): { label: string; why: string } {
  if (decision.outcome === 'nothing') return { label: 'Nothing', why: decision.reason ?? '' }
  const blocks = decision.checks.filter((item) => item.result === 'block')
  if (decision.outcome === 'blocked') return { label: 'Couldn’t be added', why: blocks.map((item) => item.message).join(' ') }
  const telling = decision.checks.find((item) => !SAYS_LITTLE.has(item.code))
  if (telling) return { label: 'Would wait for approval', why: telling.message }
  if (!automationEnabled) return { label: 'Would wait for approval', why: 'Every new model waits for now.' }
  return decision.outcome === 'add' ? { label: 'Would be added', why: '' } : { label: 'Would wait for approval', why: decision.checks[0]?.message ?? '' }
}

// -- rules while someone edits them --------------------------------------------------------------

const PERSON_FIELDS = ['tokensPerMinute', 'tokenQuota', 'callsPerMinute', 'callQuota'] as const
const POOL_FIELDS = ['monthlyTokens', 'monthlyCalls'] as const
export type LimitField = typeof PERSON_FIELDS[number] | typeof POOL_FIELDS[number]

/** A rule as it's typed. Numbers stay text until they're saved. */
export interface RuleDraft extends Record<LimitField, string> {
  id: string
  name: string
  classes: string[]
  providers: ModelProvider[]
  mode: AdoptionMode
  access: AdoptedAccess
  tokenQuotaPeriod: QuotaPeriod
  callQuotaPeriod: QuotaPeriod
  /** The model whose limits are copied, or null when they're set here. */
  copyFrom: EntitlementResource | null
}

const text = (value: number | null | undefined) => value == null ? '' : value.toLocaleString('en-US', { maximumFractionDigits: 20 })
/** A typed number without its commas. "1,000" and "1000" are the same, and "1,5" stays as it is, which no number does. */
const plain = (value: string) => {
  const trimmed = value.trim()
  return /^\d{1,3}(,\d{3})+(\.\d+)?$/.test(trimmed) ? trimmed.replaceAll(',', '') : trimmed
}

export function ruleDraft(id: string, rule?: AdoptionRule): RuleDraft {
  const set = rule?.limits.kind === 'explicit' ? rule.limits : null
  return {
    id,
    name: rule?.name ?? '',
    classes: rule?.classes ?? [],
    providers: rule?.providers ?? [],
    mode: rule?.mode ?? 'hold',
    access: rule?.access ?? 'requestOnly',
    tokensPerMinute: text(set?.person?.tokensPerMinute),
    tokenQuota: text(set?.person?.tokenQuota),
    tokenQuotaPeriod: set?.person?.tokenQuotaPeriod ?? 'Monthly',
    callsPerMinute: text(set?.person?.callsPerMinute),
    callQuota: text(set?.person?.callQuota),
    callQuotaPeriod: set?.person?.callQuotaPeriod ?? 'Monthly',
    monthlyTokens: text(set?.pool?.monthlyTokens),
    monthlyCalls: text(set?.pool?.monthlyCalls),
    copyFrom: rule?.limits.kind === 'copy' ? rule.limits.resource : null,
  }
}

/** A whole number above zero, null for nothing, or undefined for anything else. */
export function wholeNumber(value: string): number | null | undefined {
  const trimmed = plain(value)
  if (!trimmed) return null
  const parsed = Number(trimmed)
  return /^\d+$/.test(trimmed) && parsed > 0 && Number.isSafeInteger(parsed) ? parsed : undefined
}

/** Why these rules can't be saved yet, or null. */
export function rulesProblem(drafts: readonly RuleDraft[]): string | null {
  const names = new Set<string>()
  for (const [index, draft] of drafts.entries()) {
    const name = draft.name.trim()
    const which = name || `Rule ${index + 1}`
    if (!name) return `${which} needs a name.`
    if (names.has(name.toLowerCase())) return `Two rules are called ${name}. Give each its own name.`
    names.add(name.toLowerCase())
    if (draft.classes.length === 0) return `Choose at least one class for ${which}.`
    if (draft.copyFrom) continue
    const values = [...PERSON_FIELDS, ...POOL_FIELDS].map((field) => wholeNumber(draft[field]))
    if (values.includes(undefined)) return `The limits of ${which} have to be whole numbers above zero.`
    if (values.every((value) => value === null)) return `${which} needs at least one limit.`
  }
  return null
}

/** Call it only when `rulesProblem` finds nothing. */
export function rulesToSave(drafts: readonly RuleDraft[], general: boolean): AdoptionRule[] {
  return drafts.map((draft) => {
    const value = (field: LimitField) => wholeNumber(draft[field]) ?? null
    const person = PERSON_FIELDS.some((field) => value(field) !== null) ? {
      tokensPerMinute: value('tokensPerMinute'),
      tokenQuota: value('tokenQuota'),
      tokenQuotaPeriod: value('tokenQuota') === null ? null : draft.tokenQuotaPeriod,
      callsPerMinute: value('callsPerMinute'),
      callQuota: value('callQuota'),
      callQuotaPeriod: value('callQuota') === null ? null : draft.callQuotaPeriod,
    } : null
    const pool = POOL_FIELDS.some((field) => value(field) !== null)
      ? { monthlyTokens: value('monthlyTokens'), monthlyCalls: value('monthlyCalls') } : null
    return {
      name: draft.name.trim(),
      classes: draft.classes,
      providers: draft.providers,
      mode: draft.mode,
      access: general ? null : draft.access,
      limits: draft.copyFrom ? { kind: 'copy', resource: draft.copyFrom } : { kind: 'explicit', person, pool },
    }
  })
}

/** Whether two lists of drafts would save the same, whatever the page calls them. */
export function sameRules(left: readonly RuleDraft[], right: readonly RuleDraft[]) {
  const bare = (drafts: readonly RuleDraft[]) => JSON.stringify(drafts.map((draft) => ({
    ...draft, id: '', ...Object.fromEntries([...PERSON_FIELDS, ...POOL_FIELDS].map((field) => [field, plain(draft[field])])),
  })))
  return bare(left) === bare(right)
}

/** The cost center's limits a rule can copy, and the one it already copies even if that's gone. */
export function limitsToCopy(limits: readonly CostCenterLimit[], current: EntitlementResource | null): EntitlementResource[] {
  const found = limits.filter((item) => item.resource.kind !== 'mcpServer').map((item): EntitlementResource => item.resource)
  return current && !found.some((item) => resourceKey(item) === resourceKey(current)) ? [...found, current] : found
}

// -- what rules may do, while someone edits it ---------------------------------------------------

export const CEILINGS: { field: keyof Ceilings; label: string; money?: boolean }[] = [
  { field: 'maxPersonTokensPerMinute', label: 'Tokens a minute, each person' },
  { field: 'maxPersonMonthlyTokens', label: 'Tokens a month, each person' },
  { field: 'maxPooledMonthlyTokens', label: 'Tokens a month, everyone together' },
  { field: 'maxPersonCallsPerMinute', label: 'Calls a minute, each person' },
  { field: 'maxPersonMonthlyCalls', label: 'Calls a month, each person' },
  { field: 'maxPooledMonthlyCalls', label: 'Calls a month, everyone together' },
  { field: 'maxInputPrice', label: 'Price in, a million tokens', money: true },
  { field: 'maxOutputPrice', label: 'Price out, a million tokens', money: true },
  { field: 'maxMonthlyCost', label: 'Cost a month, everyone together', money: true },
]

type BoundSwitch = 'automaticAccessAllowed' | 'productionAllowed' | 'pooledQuotaRequired' | 'budgetRequired'
export interface BoundsDraft extends Record<keyof Ceilings, string>, Pick<AdoptionBounds, BoundSwitch | 'classes'> { maxAdds: string }

export function boundsDraft(bounds: AdoptionBounds): BoundsDraft {
  return {
    classes: bounds.classes,
    automaticAccessAllowed: bounds.automaticAccessAllowed,
    productionAllowed: bounds.productionAllowed,
    pooledQuotaRequired: bounds.pooledQuotaRequired,
    budgetRequired: bounds.budgetRequired,
    maxAdds: String(bounds.maxAdds),
    ...Object.fromEntries(CEILINGS.map(({ field }) => [field, text(bounds[field])])) as Record<keyof Ceilings, string>,
  }
}

/** A price of zero or more, null for nothing, or undefined for anything else. */
function dollars(value: string): number | null | undefined {
  const trimmed = plain(value)
  if (!trimmed) return null
  return /^\d+(\.\d+)?$/.test(trimmed) ? Number(trimmed) : undefined
}

const ceiling = (draft: BoundsDraft, { field, money }: typeof CEILINGS[number]) => money ? dollars(draft[field]) : wholeNumber(draft[field])

export function boundsProblem(draft: BoundsDraft): string | null {
  const wrong = CEILINGS.find((item) => ceiling(draft, item) === undefined)
  if (wrong) return wrong.money ? `“${wrong.label}” has to be an amount in dollars, or empty.` : `“${wrong.label}” has to be a whole number above zero, or empty.`
  return /^\d+$/.test(draft.maxAdds.trim()) && Number(draft.maxAdds) <= 100 ? null : 'The number of models added without asking has to be from 0 to 100.'
}

/** Call it only when `boundsProblem` finds nothing. */
export function boundsToSave(draft: BoundsDraft): AdoptionBounds {
  return {
    ...draft,
    maxAdds: Number(draft.maxAdds),
    ...Object.fromEntries(CEILINGS.map((item) => [item.field, ceiling(draft, item) ?? null])) as unknown as Ceilings,
  }
}

/** The classes any rule here may cover: the tenant's, less what this cost center's own bounds leave out. */
export function allowedClasses(settings: AdoptionSettings, costCenterId: string): Set<string> {
  const own = settings.centerBounds.find((item) => item.costCenterId === costCenterId)?.classes
  return new Set(settings.bounds.classes.map((item) => item.classKey).filter((key) => !own || own.some((item) => item.classKey === key)))
}
