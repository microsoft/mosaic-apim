import { atLeast } from './at-least'
import { formatCost } from './cost-format'
import type { BudgetPeriod, BudgetRole, BudgetUnit, RoleLimit, RoleLimitStatus } from './types'

export const PERIOD_LABELS: Record<BudgetPeriod, string> = {
  day: 'today',
  week: 'this week',
  month: 'this month',
}

/** A role while it's edited: amounts stay as typed, and each row keeps a stable key. */
export interface RoleDraft extends Omit<BudgetRole, 'limits'> {
  limits: { key: string; unit: BudgetUnit; period: BudgetPeriod; amount: string }[]
}

let next = 0
const key = (prefix: string) => `${prefix}_${Date.now().toString(36)}${(next += 1)}`

export function newRole(isDefault = false): RoleDraft {
  return {
    id: key('role'),
    name: isDefault ? 'Everyone else' : '',
    default: isDefault,
    members: [],
    limits: [{ key: key('limit'), unit: 'usd', period: 'month', amount: '' }],
  }
}

export function draftsFrom(roles: BudgetRole[]): RoleDraft[] {
  return roles.map((role) => ({
    ...role,
    limits: role.limits.map((limit) => ({ ...limit, key: key('limit'), amount: String(limit.amount) })),
  }))
}

/** The roles to save, or what to fix first. */
export function rolesFrom(drafts: RoleDraft[]): BudgetRole[] | string {
  const names = new Set<string>()
  const roles: BudgetRole[] = []
  for (const draft of drafts) {
    const name = draft.name.trim()
    if (!name) return 'Name every role.'
    if (names.has(name.toLowerCase())) return `Two roles are named ${name}.`
    names.add(name.toLowerCase())
    if (!draft.default && draft.members.length === 0) return `Add an Entra group or a person to ${name}.`
    const limits: RoleLimit[] = []
    const kinds = new Set<string>()
    for (const { unit, period, amount } of draft.limits) {
      const value = Number(amount)
      if (unit === 'usd' && !(Number.isFinite(value) && value >= 0.01)) {
        return `Enter an amount in US dollars for ${name}, at least $0.01.`
      }
      if (unit === 'tokens' && !(Number.isInteger(value) && value >= 1)) {
        return `Enter a whole number of tokens for ${name}.`
      }
      if (kinds.has(`${unit}:${period}`)) return `${name} has two amounts in the same unit and period.`
      kinds.add(`${unit}:${period}`)
      limits.push({ unit, period, amount: value })
    }
    roles.push({ id: draft.id, name, default: draft.default, members: draft.members, limits })
  }
  return roles
}

export function formatBudgetAmount(value: number | null, unit: BudgetUnit): string {
  if (unit === 'usd') return formatCost(value)
  return value == null ? '—' : `${value.toLocaleString('en-US')} tokens`
}

/** "$12.50 of $50.00", "28,152 of 500,000 tokens", or "At least $20.00 of $100.00" when some usage has no price or may be missing. */
export function roleUsedText({ used, amount, unit, lowerBound, bestEffort }: RoleLimitStatus): string {
  const of = `of ${formatBudgetAmount(amount, unit)}`
  if (used == null) return `Not priced, out ${of}`
  const value = unit === 'tokens' ? used.toLocaleString('en-US') : formatBudgetAmount(used, unit)
  return `${atLeast(value, lowerBound || bestEffort)} ${of}`
}

/** "$50.00 per month" */
export function roleLimitText(limit: RoleLimit): string {
  return `${formatBudgetAmount(limit.amount, limit.unit)} per ${limit.period}`
}
