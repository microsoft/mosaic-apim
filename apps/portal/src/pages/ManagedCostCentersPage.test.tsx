import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import type { ContactBudgets, ContactChangeRequest, ContactSummary, ContactUsage } from '../contact-centers'
import { notificationPreferences } from '../test/notification-fixtures'
import { ApprovalsPage } from './ApprovalsPage'
import { ChangeRequestPage } from './ChangeRequestPage'
import { ManagedCostCentersPage } from './ManagedCostCentersPage'

const mocks = vi.hoisted(() => ({
  listReviewCenters: vi.fn(), listApprovals: vi.fn(), getContactSummary: vi.fn(), getContactUsage: vi.fn(),
  getContactBudgets: vi.fn(), listContactChangeRequests: vi.fn(), getContactChangeRequest: vi.fn(),
  createContactChangeRequest: vi.fn(), withdrawContactChangeRequest: vi.fn(), getNotificationPreferences: vi.fn(),
}))
vi.mock('@azure/msal-react', () => ({ useMsal: () => ({ accounts: [{ homeAccountId: 'contact' }] }) }))
vi.mock('../api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api')>(), usePortalApi: () => mocks,
}))

const insights = { center: { id: 'insights', code: 'CI-204', name: 'Customer Insights' }, roles: ['technical', 'billing'] as ('technical' | 'billing')[] }
const support = { center: { id: 'support', code: 'CS-110', name: 'Customer Support' }, roles: ['billing'] as ('technical' | 'billing')[] }
const budget = {
  amount: 140, currency: 'USD' as const, thresholds: [80, 100], action: 'block' as const, level: 'warning' as const, month: '2026-12',
  monthToDate: 122.5, forecast: 174.7, used: 0.875, unpricedTokens: 0, blocked: false, evaluatedAt: null,
}
const summary: ContactSummary = {
  scope: insights, month: { requests: 10249, totalTokens: 19_540_391, cost: 122.5 }, forecast: 174.7, budget,
  dataSource: 'logAnalytics', notes: [],
}
const budgets: ContactBudgets = {
  scope: insights, budget, keysAllowed: true,
  roleBudgets: {
    action: 'continue', peopleTotal: 1, uncovered: 2, unresolved: 0, notes: [],
    roles: [{ id: 'analyst', name: 'Analyst', default: true, limits: [{ unit: 'usd', period: 'month', amount: 20 }, { unit: 'tokens', period: 'day', amount: 250_000 }] }],
    people: [{ name: null, roleId: 'analyst', roleName: 'Analyst', level: 'ok', limits: [
      { unit: 'usd', period: 'month', amount: 20, used: 11.3, share: 0.565, lowerBound: false, resetsAt: '2027-01-01T00:00:00Z' }] }],
  },
  limits: [{ name: 'GPT-4o', kind: 'modelApi', person: null, pool: { monthlyTokens: 1000, monthlyCalls: null }, usedTokens: 250, usedCalls: 3, used: 0.25 }],
}
const usage: ContactUsage = {
  scope: insights, range: '30d', totals: { requests: 13, totalTokens: 99, cost: 166 }, previous: null,
  trend: [{ start: '2026-12-01T00:00:00Z', requests: 3, totalTokens: 9, cost: 6 }, { start: '2026-12-02T00:00:00Z', requests: 10, totalTokens: 90, cost: 160 }],
  callers: [{ name: 'Market Research Agent', kind: 'agent', requests: 12, totalTokens: 90, cost: 150, costShare: 0.9 }],
  unidentifiedRequests: 0, truncated: false,
  resources: [{ name: 'Docs Search', kind: 'mcp', gatewayName: 'Contoso', requests: 1, totalTokens: 0, cost: null, costShare: null }],
  dataSource: 'logAnalytics', notes: ['Refusals are left out.'],
}
const change: ContactChangeRequest = {
  id: 'change/1', requestKind: 'costCenterChange', costCenter: insights.center, change: { kind: 'sharedBudget', amount: 200 },
  before: { amount: 140, action: 'block', roleName: null, limits: [] }, justification: 'The pilot runs on.', requesterName: 'Lidia',
  requestedByYou: true, state: 'pending', createdAt: '2026-12-20T10:00:00Z', decidedAt: null, decidedByName: null, decisionNote: null,
  approvedAmount: null, applyState: 'notApplicable', appliedAt: null,
}

function open(path: string) {
  const router = createMemoryRouter([
    { path: '/approvals', element: <ApprovalsPage /> },
    { path: '/managed-cost-centers', element: <ManagedCostCentersPage /> },
    { path: '/managed-cost-centers/:centerId', element: <ManagedCostCentersPage /> },
    { path: '/managed-cost-centers/:centerId/change', element: <ChangeRequestPage /> },
  ], { initialEntries: [path] })
  render(<QueryClientProvider client={new QueryClient()}><RouterProvider router={router} /></QueryClientProvider>)
  return router
}

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset()
  mocks.listReviewCenters.mockResolvedValue([insights, support])
  mocks.listApprovals.mockResolvedValue({ items: [{ id: 'r1', kind: 'resourceAccess', title: 'GPT-4o mini', requester: 'Patti', state: 'pending', createdAt: '2026-12-20T10:00:00Z' }], nextCursor: null })
  mocks.getContactSummary.mockResolvedValue(summary)
  mocks.getContactUsage.mockResolvedValue(usage)
  mocks.getContactBudgets.mockResolvedValue(budgets)
  mocks.listContactChangeRequests.mockResolvedValue([change])
  mocks.getNotificationPreferences.mockResolvedValue(notificationPreferences())
})

describe('cost centers a contact manages', () => {
  it('opens the first assigned center with its month, what is waiting, and the opt-in hint', async () => {
    const router = open('/managed-cost-centers')
    expect(await screen.findByRole('heading', { name: 'Customer Insights' })).toBeVisible()
    expect(router.state.location.pathname).toBe('/managed-cost-centers/insights')
    expect(screen.getByText(/technical contact and billing contact · Only this cost center/)).toBeVisible()
    expect(await screen.findByText('$34.70 over the budget')).toBeVisible()
    expect(within(await screen.findByRole('article', { name: 'Waiting for you' })).getByText('1 to review')).toBeVisible()
    expect(within(screen.getByRole('article', { name: 'Change requests' })).getByText(/Raise the shared budget to \$200.00/)).toBeVisible()
    expect(await screen.findByText(/To also get them by email or Teams/)).toBeVisible()
    await userEvent.setup().selectOptions(screen.getByRole('combobox', { name: 'Cost center' }), 'support')
    await waitFor(() => expect(mocks.getContactSummary).toHaveBeenLastCalledWith('support'))
  })

  it('shows who and what is spending without treating an unpriced call as free', async () => {
    open('/managed-cost-centers/insights?tab=usage&range=7d')
    const callers = await screen.findByRole('region', { name: 'Who is spending' })
    expect(within(callers).getByRole('rowheader', { name: /Market Research Agent/ })).toHaveTextContent('Agent')
    expect(within(callers).getByText('90%')).toBeVisible()
    expect(within(screen.getByRole('region', { name: 'What it is spent on' })).getByText('No price')).toBeVisible()
    expect(screen.getByRole('img', { name: /Spend by day for Customer Insights, from Dec 1 to Dec 2\. Highest: \$160\.00/ })).toBeVisible()
    expect(mocks.getContactUsage).toHaveBeenCalledWith('insights', '7d')
  })

  it('says when a large center’s list is only its busiest callers', async () => {
    mocks.getContactUsage.mockResolvedValue({ ...usage, truncated: true })
    open('/managed-cost-centers/insights?tab=usage')
    expect(await screen.findByText(/Only the busiest callers are listed/)).toBeVisible()
  })

  it('shows the shared budget, each person by role, and pooled use', async () => {
    open('/managed-cost-centers/insights?tab=budgets')
    const roles = await screen.findByRole('region', { name: 'Budgets by role' })
    expect(within(roles).getByText('$20.00 a month · 250,000 tokens a day')).toBeVisible()
    expect(within(roles).getByText('$11.30 of $20.00 this month')).toBeVisible()
    expect(within(roles).getByRole('rowheader', { name: 'Name unavailable' })).toBeVisible()
    expect(within(roles).getByText(/2 more used this cost center without a role/)).toBeVisible()
    expect(screen.getByText('250 of 1,000 tokens')).toBeVisible()
  })

  it('says which figures may be missing a self-hosted gateway’s calls', async () => {
    const minimum = { ...budget, bestEffort: true }
    mocks.getContactSummary.mockResolvedValue({ ...summary, budget: minimum, month: { ...summary.month, bestEffort: true } })
    mocks.getContactUsage.mockResolvedValue({
      ...usage, totals: { ...usage.totals, bestEffort: true },
      callers: [{ ...usage.callers[0], bestEffort: true }, { ...usage.callers[0], name: 'Lidia' }],
    })
    mocks.getContactBudgets.mockResolvedValue({ ...budgets, budget: minimum, limits: [{ ...budgets.limits[0], bestEffort: true }] })
    open('/managed-cost-centers/insights?tab=usage')
    expect(await screen.findByText(/At least \$166\.00 in all/)).toBeVisible()
    const month = await screen.findByRole('group', { name: 'This month so far' })
    expect(within(month).getAllByText('At least')).toHaveLength(3)
    expect(screen.getByRole('rowheader', { name: /Market Research Agent.*At least: a self-hosted gateway can lose calls/ })).toBeVisible()
    expect(screen.getByRole('rowheader', { name: /Lidia/ })).not.toHaveTextContent('At least')
    cleanup()
    open('/managed-cost-centers/insights?tab=budgets')
    expect(await screen.findByText('At least $122.50 of $140.00 this month')).toBeVisible()
    expect(screen.getByText('At least 250 of 1,000 tokens')).toBeVisible()
  })

  it.each([['/managed-cost-centers/other', 'not assigned'], ['/managed-cost-centers/insights', 'revoked since the list was read']])(
    'shows nothing about %s when %s', async (path) => {
      mocks.getContactSummary.mockRejectedValue(new ApiError('Cost center not found', 404))
      open(path)
      expect(await screen.findByRole('heading', { name: 'Cost center unavailable' })).toBeVisible()
      expect(screen.queryByText('$122.50')).not.toBeInTheDocument()
      if (path.endsWith('other')) expect(mocks.getContactSummary).not.toHaveBeenCalled()
    })

  it('says how to become a contact when nothing is assigned', async () => {
    mocks.listReviewCenters.mockResolvedValue([])
    open('/managed-cost-centers')
    expect(await screen.findByRole('heading', { name: 'No cost centers to manage' })).toBeVisible()
  })

  it('keeps earlier approval-queue links working', async () => {
    const router = open('/approvals?center=insights&state=denied')
    expect(await screen.findByRole('list', { name: 'Approval queue' })).toBeVisible()
    expect(router.state.location.pathname + router.state.location.search).toBe('/managed-cost-centers/insights?tab=approvals&state=denied')
    expect(mocks.listApprovals).toHaveBeenCalledWith('insights', 'denied', undefined)
    expect(screen.getByRole('link', { name: 'GPT-4o mini' })).toHaveAttribute('href', '/approvals/resourceAccess/r1?state=denied')
  })
})

describe('change requests', () => {
  it('opens only the linked request, and withdraws it after a second click', async () => {
    const user = userEvent.setup()
    mocks.getContactChangeRequest.mockResolvedValue(change)
    mocks.withdrawContactChangeRequest.mockResolvedValue({ ...change, state: 'withdrawn' })
    open('/managed-cost-centers/insights?tab=changes&request=change%2F1')
    const card = await screen.findByRole('group', { name: 'Raise the shared budget to $200.00 a month' })
    expect(mocks.getContactChangeRequest).toHaveBeenCalledWith('insights', 'change/1')
    expect(within(card).getByText('Waiting for an administrator')).toBeVisible()
    await user.click(within(card).getByRole('button', { name: 'Withdraw request' }))
    expect(mocks.withdrawContactChangeRequest).not.toHaveBeenCalled()
    await user.click(within(card).getByRole('button', { name: 'Withdraw' }))
    expect(mocks.withdrawContactChangeRequest).toHaveBeenCalledWith('insights', 'change/1')
  })

  it('tells a contact the decision without claiming an unapplied change is live', async () => {
    mocks.listContactChangeRequests.mockResolvedValue([
      { ...change, state: 'approved', applyState: 'failed', approvedAmount: 180, decidedAt: '2026-12-21T10:00:00Z', decidedByName: 'Adele Vance', decisionNote: 'Agreed.', requestedByYou: false },
    ])
    open('/managed-cost-centers/insights?tab=changes')
    const card = await screen.findByRole('group', { name: /Raise the shared budget/ })
    expect(within(card).getByText('Approved, not applied yet')).toBeVisible()
    expect(within(card).getByText('$180.00 a month')).toBeVisible()
    expect(within(card).getByText(/Approved by Adele Vance on .* Agreed\./)).toBeVisible()
    expect(within(card).queryByRole('button', { name: /Withdraw/ })).not.toBeInTheDocument()
  })

  it('asks for a new shared budget only once it is valid and different', async () => {
    const user = userEvent.setup()
    mocks.createContactChangeRequest.mockResolvedValue(change)
    const router = open('/managed-cost-centers/insights/change')
    const amount = await screen.findByRole('spinbutton', { name: /New shared budget/ })
    expect(amount).toHaveValue(140)
    await user.click(screen.getByRole('button', { name: 'Send to administrators' }))
    expect(screen.getByText(/That is what it is set to today/)).toBeVisible()
    expect(screen.getByText(/Explain why/)).toBeVisible()
    await user.clear(amount)
    await user.type(amount, '200')
    await user.type(screen.getByRole('textbox', { name: /Why/ }), 'The pilot runs on.')
    expect(screen.getByText(/from \$140\.00 a month to \$200\.00 a month\./)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Send to administrators' }))
    await waitFor(() => expect(mocks.createContactChangeRequest).toHaveBeenCalledWith('insights', {
      change: { kind: 'sharedBudget', amount: 200 }, justification: 'The pilot runs on.', idempotencyKey: expect.any(String),
    }))
    await waitFor(() => expect(router.state.location.search).toBe('?tab=changes'))
  })

  it('retries an uncertain failure with the same key, and a refusal with a new one', async () => {
    const user = userEvent.setup()
    mocks.createContactChangeRequest
      .mockRejectedValueOnce(new ApiError('Saved, but can’t be read back.', 503))
      .mockRejectedValueOnce(new ApiError('A request about this is already waiting.', 409))
      .mockRejectedValueOnce(new ApiError('A request about this is already waiting.', 409))
    open('/managed-cost-centers/insights/change')
    const amount = await screen.findByRole('spinbutton', { name: /New shared budget/ })
    await user.clear(amount)
    await user.type(amount, '200')
    await user.type(screen.getByRole('textbox', { name: /Why/ }), 'Pilot')
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      await user.click(screen.getByRole('button', { name: 'Send to administrators' }))
      await waitFor(() => expect(mocks.createContactChangeRequest).toHaveBeenCalledTimes(attempt))
      await waitFor(() => expect(screen.getByRole('button', { name: 'Send to administrators' })).toBeEnabled())
    }
    const keys = mocks.createContactChangeRequest.mock.calls.map(([, payload]) => payload.idempotencyKey)
    expect(keys[1]).toBe(keys[0])
    expect(keys[2]).not.toBe(keys[1])
  })

  it('asks for one role’s amounts and keeps the draft when the server refuses', async () => {
    const user = userEvent.setup()
    mocks.createContactChangeRequest.mockRejectedValue(new ApiError('A request about this is already waiting.', 409))
    open('/managed-cost-centers/insights/change')
    await user.click(await screen.findByRole('radio', { name: 'A role’s budget for each person' }))
    const dollars = screen.getByRole('spinbutton', { name: /US dollars a month/ })
    await user.clear(dollars)
    await user.type(dollars, '30')
    await user.type(screen.getByRole('textbox', { name: /Why/ }), 'They run out')
    await user.click(screen.getByRole('button', { name: 'Send to administrators' }))
    expect(await screen.findByText(/already waiting\. Your draft is still here/)).toBeVisible()
    expect(mocks.createContactChangeRequest).toHaveBeenCalledWith('insights', expect.objectContaining({ change: {
      kind: 'roleBudget', roleId: 'analyst',
      limits: [{ unit: 'usd', period: 'month', amount: 30 }, { unit: 'tokens', period: 'day', amount: 250_000 }],
    } }))
    expect(dollars).toHaveValue(30)
  })
})
