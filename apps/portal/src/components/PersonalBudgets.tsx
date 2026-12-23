import { Badge, ProgressBar, Text } from '@fluentui/react-components'
import { useQuery } from '@tanstack/react-query'
import { usePortalApi } from '../api'
import { formatNumber } from '../entitlement-format'
import type { PersonalBudget, PersonalBudgetLimit } from '../types'
import { atLeast, formatCurrency } from '../usage-format'

const PERIODS = { day: 'today', week: 'this week', month: 'this month' } as const
const LEVELS = {
  ok: { label: 'On track', color: 'success', bar: 'success' },
  warning: { label: 'Nearly used up', color: 'warning', bar: 'warning' },
  exceeded: { label: 'Used up', color: 'danger', bar: 'error' },
  blocked: { label: 'Blocked', color: 'danger', bar: 'error' },
} as const
// Usage without a price could use up more of a budget than shown, so it isn't confirmed on track.
const NOT_PRICED = { label: 'Not fully priced', color: 'informative' } as const

/** "$12.50 of $50.00 today", "250,000 of 2,000,000 tokens this week", "At least $20.00 of $100.00 today" */
function usedText({ used, amount, unit, period, lowerBound, bestEffort }: PersonalBudgetLimit) {
  const format = (value: number) => (unit === 'usd' ? formatCurrency(value, 'USD') : formatNumber(value))
  const tokens = unit === 'tokens' ? ' tokens' : ''
  return `${used === null ? 'Not priced, out' : atLeast(format(used), lowerBound || bestEffort)} of ${format(amount)}${tokens} ${PERIODS[period]}`
}

// Budgets reset at midnight UTC, so the reset is a UTC date, not a local one.
function resets(value: string) {
  return new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' }).format(new Date(value))
}

function consequence(budget: PersonalBudget): string | null {
  const { code } = budget.costCenter
  if (budget.level === 'blocked') {
    return `Your calls charged to ${code} are refused until the budget resets or an administrator changes it.`
  }
  if (budget.level === 'ok') return null
  if (budget.action === 'continue') return `This budget only warns, so it doesn’t stop your calls.`
  return budget.level === 'exceeded'
    ? `Once MOSAIC’s next check blocks it, your calls charged to ${code} are refused until the budget resets.`
    : `At 100%, your calls charged to ${code} are refused until the budget resets.`
}

/**
 * Your own budgets, from your role in each of your cost centers. Shows nothing when you have none,
 * or when they can't be read. ``alertsOnly`` leaves out the ones on track.
 */
export function PersonalBudgets({ alertsOnly = false }: { alertsOnly?: boolean }) {
  const api = usePortalApi()
  const budgets = useQuery({
    queryKey: ['portal', 'role-budgets'],
    queryFn: () => api.getMyRoleBudgets(),
    staleTime: 60_000,
  })
  const shown = (budgets.data ?? []).filter((item) => !alertsOnly || item.level !== 'ok')
  if (shown.length === 0) return null
  return (
    <section className="personal-budgets" aria-label="Your budgets">
      {shown.map((budget) => {
        const partial = budget.limits.some((limit) => limit.lowerBound)
        const level = partial && budget.level === 'ok' ? NOT_PRICED : LEVELS[budget.level]
        const note = consequence(budget)
        return (
          <article key={budget.costCenter.id} className="personal-budget">
            <header>
              <span>
                <strong>Your {budget.costCenter.name} budget</strong>
                <Text size={200} className="budget-banner-note"> {budget.roleName}</Text>
              </span>
              <Badge appearance="tint" color={level.color}>{level.label}</Badge>
            </header>
            {budget.limits.map((limit) => (
              <div key={`${limit.unit}:${limit.period}`} className="personal-budget-limit">
                <Text>{usedText(limit)}</Text>
                <ProgressBar
                  aria-label={`${budget.costCenter.name}, ${PERIODS[limit.period]}: ${limit.lowerBound || limit.bestEffort ? 'at least ' : ''}${Math.floor((limit.share ?? 0) * 100)}% of your ${limit.unit === 'usd' ? 'dollar' : 'token'} budget used`}
                  value={Math.min(limit.share ?? 0, 1)}
                  max={1}
                  thickness="large"
                  color={(limit.share ?? 0) >= 1 ? 'error' : (limit.share ?? 0) >= 0.8 ? 'warning' : 'success'}
                />
                <Text size={200} className="budget-banner-note">Resets {resets(limit.resetsAt)} (UTC)</Text>
              </div>
            ))}
            {partial && (
              <Text size={200}>Some of your usage has no price, so you may have used more of your dollar budget than this shows.</Text>
            )}
            {budget.limits.some((limit) => limit.bestEffort) && (
              <Text size={200}>Some of your calls go through a gateway whose reports can be lost, so you may have used more than this shows.</Text>
            )}
            {note && <Text size={200}>{note}</Text>}
          </article>
        )
      })}
    </section>
  )
}
