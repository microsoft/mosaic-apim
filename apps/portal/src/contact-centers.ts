import { formatNumber } from './entitlement-format'
import type { PocRole, ReviewCenter } from './approvals'
import type { CostCenterRef, PersonalBudgetLimit } from './types'
import { formatCurrency } from './usage-format'

/** What a cost-center contact reads about their own center. The API leaves out IDs and addresses. */
export type BudgetLevel = 'ok' | 'warning' | 'exceeded' | 'blocked'
export type BudgetAction = 'block' | 'continue'
export type ContactUsageRange = '7d' | '30d' | '90d'

export interface ContactBudget {
  amount: number
  currency: 'USD'
  thresholds: number[]
  action: BudgetAction
  level: BudgetLevel
  month: string
  monthToDate: number | null
  forecast: number | null
  used: number | null
  unpricedTokens: number
  blocked: boolean
  /** Some of the calls may not have been reported, so at least this much was spent. */
  bestEffort?: boolean
  evaluatedAt: string | null
}

export interface ContactFigures {
  requests: number
  totalTokens: number
  cost: number | null
  /** They cover a self-hosted gateway, whose calls can go unreported, so they're at least this much. */
  bestEffort?: boolean
}

export interface ContactSummary {
  scope: ReviewCenter
  month: ContactFigures
  forecast: number | null
  budget: ContactBudget | null
  dataSource: 'logAnalytics' | 'notConfigured'
  notes: string[]
}

export interface ContactTrendPoint { start: string; requests: number | null; totalTokens: number | null; cost: number | null }
export interface ContactCaller extends ContactFigures {
  name: string | null
  kind: 'person' | 'application' | 'agent'
  costShare: number | null
}
export interface ContactResource extends ContactFigures {
  name: string
  kind: 'model' | 'mcp' | 'pool' | null
  gatewayName: string
  costShare: number | null
}
export interface ContactUsage {
  scope: ReviewCenter
  range: ContactUsageRange
  totals: ContactFigures
  previous: ContactFigures | null
  trend: ContactTrendPoint[]
  callers: ContactCaller[]
  unidentifiedRequests: number
  resources: ContactResource[]
  /** Only the busiest callers are listed; the totals count everyone. */
  truncated: boolean
  dataSource: 'logAnalytics' | 'notConfigured'
  notes: string[]
}

export interface RoleLimit { unit: 'usd' | 'tokens'; period: 'day' | 'week' | 'month'; amount: number }
export interface ContactRole { id: string; name: string; default: boolean; limits: RoleLimit[] }
export interface ContactLimit {
  name: string | null
  kind: 'modelApi' | 'mcpServer' | 'poolModel' | 'product'
  person: {
    tokensPerMinute: number | null
    tokenQuota: number | null
    tokenQuotaPeriod: string | null
    callsPerMinute: number | null
    callQuota: number | null
    callQuotaPeriod: string | null
  } | null
  pool: { monthlyTokens: number | null; monthlyCalls: number | null } | null
  usedTokens: number | null
  usedCalls: number | null
  used: number | null
  bestEffort?: boolean
}
export interface ContactBudgets {
  scope: ReviewCenter
  budget: ContactBudget | null
  roleBudgets: {
    action: BudgetAction
    roles: ContactRole[]
    people: { name: string | null; roleId: string; roleName: string; level: BudgetLevel; limits: PersonalBudgetLimit[] }[]
    peopleTotal: number
    uncovered: number
    unresolved: number
    notes: string[]
  }
  limits: ContactLimit[]
  keysAllowed: boolean
}

export type ChangeTopic = 'limits' | 'resourceAccess' | 'members' | 'other'
export type ProposedChange =
  | { kind: 'sharedBudget'; amount: number; action?: BudgetAction | null }
  | { kind: 'roleBudget'; roleId: string; limits: RoleLimit[] }
  | { kind: 'other'; topic: ChangeTopic; description: string }

export interface ContactChangeRequest {
  id: string
  requestKind: 'costCenterChange'
  costCenter: CostCenterRef
  change: ProposedChange
  before: { amount: number | null; action: BudgetAction | null; roleName: string | null; limits: RoleLimit[] }
  justification: string
  requesterName: string | null
  requestedByYou: boolean
  state: 'pending' | 'approved' | 'denied' | 'withdrawn'
  createdAt: string
  decidedAt: string | null
  decidedByName: string | null
  decisionNote: string | null
  approvedAmount: number | null
  applyState: 'notApplicable' | 'pending' | 'applied' | 'failed' | 'closed'
  appliedAt: string | null
}
export interface ChangeRequestCreate { change: ProposedChange; justification: string; idempotencyKey: string }

export const contactCenterKey = (account: string | undefined, centerId: string) =>
  ['portal', 'contact-center', account, centerId] as const
export const centerPath = (centerId: string) => `/managed-cost-centers/${encodeURIComponent(centerId)}`

export const dollars = (value: number | null | undefined) => formatCurrency(value ?? null, 'USD')
export const levelLabels = {
  ok: { label: 'On track', color: 'success' },
  warning: { label: 'Near its limit', color: 'warning' },
  exceeded: { label: 'Over budget', color: 'danger' },
  blocked: { label: 'Blocked', color: 'danger' },
} as const satisfies Record<BudgetLevel, { label: string; color: 'success' | 'warning' | 'danger' }>
export const usedPeriods = { day: 'today', week: 'this week', month: 'this month' } as const
export const topicLabels: Record<ChangeTopic, string> = {
  limits: 'Limits or pooled quotas', resourceAccess: 'Which models or MCP servers are available',
  members: 'Who is in the cost center', other: 'Something else',
}
const contactRoles: Record<PocRole, string> = { technical: 'technical contact', billing: 'billing contact' }

export function contactLine(roles: PocRole[]) {
  return `You are its ${roles.map((role) => contactRoles[role]).join(' and ')}`
}

export function limitAmount({ unit, amount }: Pick<RoleLimit, 'unit' | 'amount'>) {
  return unit === 'usd' ? dollars(amount) : `${formatNumber(amount)} tokens`
}

export const limitsText = (limits: RoleLimit[]) =>
  limits.map((limit) => `${limitAmount(limit)} a ${limit.period}`).join(' · ')

const atLimit = (action: BudgetAction | null | undefined) =>
  action === 'block' ? 'block calls at 100%' : 'let calls continue past 100%'

/** A request in words: what it is about, what is set today, and what was asked for. */
export function describeChange({ change, before, approvedAmount }: Pick<ContactChangeRequest, 'change' | 'before'> & { approvedAmount?: number | null }) {
  if (change.kind === 'sharedBudget') {
    // What happens at 100% is worth saying only when it would change.
    const switches = Boolean(change.action && change.action !== before.action)
    return {
      title: before.amount === change.amount
        ? `Change what happens when the shared budget is used up`
        : `${before.amount === null ? 'Set' : before.amount < change.amount ? 'Raise' : 'Lower'} the shared budget to ${dollars(change.amount)} a month`,
      subject: 'Shared budget',
      before: before.amount === null ? 'No shared budget' : `${dollars(before.amount)} a month${switches ? ` that would ${atLimit(before.action)}` : ''}`,
      after: `${dollars(change.amount)} a month${switches ? ` that would ${atLimit(change.action)}` : ''}`,
      approved: approvedAmount ? `${dollars(approvedAmount)} a month` : null,
    }
  }
  if (change.kind === 'roleBudget') {
    const name = before.roleName ?? 'a role'
    return {
      title: `Change each person’s budget in the ${name} role`,
      subject: `${name} role`,
      before: limitsText(before.limits),
      after: limitsText(change.limits),
      approved: null,
    }
  }
  return { title: topicLabels[change.topic], subject: 'Another setting', before: null, after: change.description, approved: null }
}

/** The one state a contact needs: is it waiting, done, or not happening? */
export function changeStatus(request: Pick<ContactChangeRequest, 'state' | 'applyState'>) {
  if (request.state === 'pending') return { label: 'Waiting for an administrator', color: 'informative' } as const
  if (request.state === 'denied') return { label: 'Denied', color: 'danger' } as const
  if (request.state === 'withdrawn') return { label: 'Withdrawn', color: 'informative' } as const
  return ({
    applied: { label: 'Approved and applied', color: 'success' },
    notApplicable: { label: 'Approved', color: 'success' },
    pending: { label: 'Approved, not applied yet', color: 'warning' },
    failed: { label: 'Approved, not applied yet', color: 'warning' },
    closed: { label: 'Approved, then closed without applying', color: 'informative' },
  } as const)[request.applyState]
}
