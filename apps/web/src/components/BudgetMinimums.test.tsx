import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { roleUsedText } from '../role-budgets'
import { researchBudgetFixture } from '../test/budget-fixtures'
import { BudgetMeter } from './BudgetEditor'

describe('a budget a self-hosted gateway spends from', () => {
  it('shows spend as a minimum, on screen and to a screen reader', () => {
    const { status } = researchBudgetFixture
    render(<BudgetMeter budget={{ ...researchBudgetFixture, status: { ...status, bestEffort: true } }} label="Research" />)
    expect(screen.getByText('At least $4,320.00')).toBeVisible()
    expect(screen.getByText(/^At least 108% used/)).toBeVisible()
    expect(screen.getByRole('progressbar', { name: 'Research: At least 108% of its monthly budget used' })).toBeVisible()
  })

  it('has no minimum to show before there are figures', () => {
    const { status } = researchBudgetFixture
    render(<BudgetMeter budget={{ ...researchBudgetFixture, status: { ...status, bestEffort: true, monthToDate: null, used: null } }} label="Research" />)
    expect(screen.getByText('No figures yet')).toBeVisible()
    expect(document.body).not.toHaveTextContent(/At least/)
  })

  it("shows a person's use as a minimum", () => {
    const limit = { unit: 'tokens', period: 'month', amount: 500_000, used: 28_152, share: 0.06, lowerBound: false, resetsAt: '2026-04-01T00:00:00Z' } as const
    expect(roleUsedText({ ...limit, bestEffort: true })).toBe('At least 28,152 of 500,000 tokens')
    expect(roleUsedText(limit)).toBe('28,152 of 500,000 tokens')
  })
})
