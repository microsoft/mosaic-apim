import { FluentProvider, webLightTheme } from '@fluentui/react-components'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PersonalBudget } from '../types'
import { PersonalBudgets } from './PersonalBudgets'

const mocks = vi.hoisted(() => ({ getMyRoleBudgets: vi.fn() }))
vi.mock('../api', () => ({ usePortalApi: () => mocks }))

const engineer: PersonalBudget = {
  costCenter: { id: 'research', name: 'Research', code: 'RES' },
  roleName: 'Engineer',
  level: 'ok',
  action: 'block',
  limits: [
    { unit: 'usd', period: 'month', amount: 100, used: 41.5, share: 0.415, lowerBound: false, resetsAt: '2026-04-01T00:00:00Z' },
    { unit: 'tokens', period: 'day', amount: 2_000_000, used: 250_000, share: 0.125, lowerBound: false, resetsAt: '2026-03-19T00:00:00Z' },
  ],
}

function show(alertsOnly = false) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <FluentProvider theme={webLightTheme}>
        <PersonalBudgets alertsOnly={alertsOnly} />
      </FluentProvider>
    </QueryClientProvider>,
  )
}

describe('PersonalBudgets', () => {
  beforeEach(() => vi.resetAllMocks())

  it('shows what you have used of each amount, and when it resets', async () => {
    mocks.getMyRoleBudgets.mockResolvedValue([engineer])
    show()

    expect(await screen.findByText('Your Research budget')).toBeVisible()
    expect(screen.getByText('$41.50 of $100.00 this month')).toBeVisible()
    expect(screen.getByText('250,000 of 2,000,000 tokens today')).toBeVisible()
    expect(screen.getByText('Resets Apr 1 (UTC)')).toBeVisible()
    expect(screen.getByText('Resets Mar 19 (UTC)')).toBeVisible()
  })

  it('shows partly priced spend as a minimum, never as on track', async () => {
    const [dollars, tokens] = engineer.limits
    mocks.getMyRoleBudgets.mockResolvedValue([
      { ...engineer, limits: [{ ...dollars!, used: 20, share: 0.2, lowerBound: true }, tokens!] },
    ])
    show()

    expect(await screen.findByText('At least $20.00 of $100.00 this month')).toBeVisible()
    expect(screen.getByText('Not fully priced')).toBeVisible()
    expect(screen.queryByText('On track')).toBeNull()
    expect(screen.getByText(/you may have used more of your dollar budget/)).toBeVisible()
    expect(screen.getByRole('progressbar', { name: /at least 20% of your dollar budget/ })).toBeVisible()
  })

  it('shows use that may be missing calls as a minimum, and is still on track', async () => {
    const [dollars, tokens] = engineer.limits
    mocks.getMyRoleBudgets.mockResolvedValue([
      { ...engineer, limits: [dollars!, { ...tokens!, bestEffort: true }] },
    ])
    show()

    expect(await screen.findByText('At least 250,000 of 2,000,000 tokens today')).toBeVisible()
    expect(screen.getByText('$41.50 of $100.00 this month')).toBeVisible()
    expect(screen.getByText(/a gateway whose reports can be lost/)).toBeVisible()
    expect(screen.getByRole('progressbar', { name: /at least 12% of your token budget/ })).toBeVisible()
    // Nothing is missing a price, so it doesn't say so.
    expect(screen.getByText('On track')).toBeVisible()
    expect(screen.queryByText(/has no price/)).toBeNull()
  })

  it('says a blocked budget stops only your own calls', async () => {
    mocks.getMyRoleBudgets.mockResolvedValue([{ ...engineer, level: 'blocked' }])
    show(true)

    expect(await screen.findByText(/Your calls charged to RES are refused until the budget resets/)).toBeVisible()
  })

  it('stays out of the way when only alerts are wanted, or there is no budget', async () => {
    mocks.getMyRoleBudgets.mockResolvedValue([engineer])
    const { container } = show(true)

    await waitFor(() => expect(mocks.getMyRoleBudgets).toHaveBeenCalled())
    expect(container.querySelector('section')).toBeNull()
  })
})
