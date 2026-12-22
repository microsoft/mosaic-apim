import type { AccessRequestState, BudgetAction, CostCenterRef, RequestCounts, RoleLimit } from './types'
import { formatCost } from './cost-format'
import { roleLimitText } from './role-budgets'

export type ProposedChange =
  | { kind: 'sharedBudget'; amount: number; action?: BudgetAction | null }
  | { kind: 'roleBudget'; roleId: string; limits: RoleLimit[] }
  | { kind: 'other'; topic: 'limits' | 'resourceAccess' | 'members' | 'other'; description: string }

export interface ChangeValue { amount: number | null; action: BudgetAction | null; roleName: string | null; limits: RoleLimit[] }

/** A cost-center contact's request to change a budget or setting. */
export interface AdminCostCenterChangeRequest {
  id: string
  requestKind: 'costCenterChange'
  costCenter: CostCenterRef
  requesterObjectId: string
  requesterName: string | null
  requesterRoles: ('technical' | 'billing')[]
  change: ProposedChange
  before: ChangeValue
  justification: string
  state: AccessRequestState
  createdAt: string
  updatedAt: string
  decidedByObjectId: string | null
  decidedByName: string | null
  decidedAt: string | null
  decisionNote: string | null
  approvedAmount: number | null
  applyState: 'notApplicable' | 'pending' | 'applied' | 'failed' | 'closed'
  appliedAt: string | null
  applyError: string | null
  needsAdministratorAttention: boolean
}

export interface AdminCostCenterChangeDetail extends AdminCostCenterChangeRequest {
  current: ChangeValue | null
  changedSinceRequest: boolean
  standing: { monthToDate: number | null; forecast: number | null; used: number | null } | null
  requesterIsContact: boolean
  /** An apply is under way, so nobody can apply or close it yet. */
  applying: boolean
  blockedReason: string | null
  revision: string
}

export const changeRequestsKey = ['cost-center-change-requests'] as const
export const changeTopicLabels = {
  limits: 'Limits or pooled quotas', resourceAccess: 'Which models or MCP servers are available',
  members: 'Who is in the cost center', other: 'Something else',
} as const
export const contactRoleText = (roles: AdminCostCenterChangeRequest['requesterRoles']) =>
  roles.map((role) => (role === 'technical' ? 'technical contact' : 'billing contact')).join(' and ')

export function proposedText(change: ProposedChange): string {
  if (change.kind === 'other') return change.description
  return change.kind === 'sharedBudget' ? `${formatCost(change.amount)} a month` : change.limits.map(roleLimitText).join(' · ')
}

/** The value a budget change would replace. */
export function valueText(change: ProposedChange, value: ChangeValue | null): string {
  if (!value) return 'No longer exists'
  if (change.kind === 'sharedBudget') return value.amount === null ? 'No shared budget' : `${formatCost(value.amount)} a month`
  return value.limits.map(roleLimitText).join(' · ')
}

export function changeTitle({ change, before, costCenter }: Pick<AdminCostCenterChangeRequest, 'change' | 'before' | 'costCenter'>): string {
  if (change.kind === 'sharedBudget') {
    if (before.amount === change.amount) return `Change what happens when ${costCenter.name} uses up its budget`
    return `${before.amount === null ? 'Set' : before.amount < change.amount ? 'Raise' : 'Lower'} ${costCenter.name}’s shared budget to ${formatCost(change.amount)} a month`
  }
  if (change.kind === 'roleBudget') return `Change each person’s budget in ${costCenter.name}’s ${before.roleName ?? ''} role`.replace('  ', ' ')
  return `${costCenter.name}: ${changeTopicLabels[change.topic].toLowerCase()}`
}

export function changeOutcome(request: Pick<AdminCostCenterChangeRequest, 'state' | 'applyState'>): string {
  if (request.state !== 'approved') return { pending: 'Waiting for a decision', denied: 'Denied', withdrawn: 'Withdrawn' }[request.state]
  return {
    applied: 'Approved and applied', notApplicable: 'Approved. Make this change by hand.', pending: 'Approved, not applied yet',
    failed: 'Approved, but it couldn’t be applied', closed: 'Approved, then closed without applying',
  }[request.applyState]
}

/** "5 resource · 1 cost-center creation · 1 membership", and change requests when there are any. */
export function requestCountsText(counts: RequestCounts): string {
  const changes = counts.pendingChangeCount ?? 0
  return `${counts.pendingResourceCount} resource · ${counts.pendingCostCenterCount} cost-center creation · ${counts.pendingMembershipCount ?? 0} membership${changes ? ` · ${changes} cost-center change` : ''}`
}
