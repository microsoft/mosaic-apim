import { FluentProvider, webLightTheme } from '@fluentui/react-components'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { costCenterChangeRequest } from '../test/cost-center-fixtures'
import { CostCenterChangeReview, CostCenterChangeSummary } from './CostCenterChangeReview'

const api = vi.hoisted(() => ({
  getCostCenterChangeRequest: vi.fn(), approveCostCenterChangeRequest: vi.fn(), denyCostCenterChangeRequest: vi.fn(),
  applyCostCenterChangeRequest: vi.fn(), closeCostCenterChangeRequest: vi.fn(),
}))
vi.mock('../api', () => ({ useMosaicApi: () => api }))

function mount(element: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '*', element: <QueryClientProvider client={client}>
    <FluentProvider theme={webLightTheme}>{element}</FluentProvider>
  </QueryClientProvider> }])
  render(<RouterProvider router={router} />)
}
const approved = { ...costCenterChangeRequest, state: 'approved' as const, applyState: 'applied' as const, revision: 'review-2' }

beforeEach(() => {
  vi.resetAllMocks()
  api.getCostCenterChangeRequest.mockResolvedValue(costCenterChangeRequest)
  api.approveCostCenterChangeRequest.mockResolvedValue(approved)
})

describe('cost-center change review', () => {
  it('compares today with the request and approves the reviewed version at another amount', async () => {
    const user = userEvent.setup()
    const back = vi.fn()
    mount(<CostCenterChangeReview requestId="request_fictional_change" onBack={back} />)
    expect(await screen.findByRole('heading', { name: 'Raise Research’s shared budget to $200.00 a month' })).toBeVisible()
    expect(screen.getByText('Today: $140.00 a month')).toBeVisible()
    expect(screen.getByText(/The month so far would be 61% of it, and the forecast stays under it/)).toBeVisible()
    expect(screen.getByText(/its technical contact and billing contact/)).toBeVisible()
    await user.type(screen.getByRole('spinbutton', { name: /Approve a different amount/ }), '150')
    expect(screen.getByText('You would approve: $150.00 a month')).toBeVisible()
    expect(screen.getByText(/the forecast still passes it/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Approve and apply' }))
    await waitFor(() => expect(api.approveCostCenterChangeRequest).toHaveBeenCalledWith(
      'request_fictional_change', { revision: 'review-1', amount: 150 }))
    await waitFor(() => expect(back).toHaveBeenCalled())
  })

  it('needs a reason to deny', async () => {
    const user = userEvent.setup()
    api.denyCostCenterChangeRequest.mockResolvedValue({ ...costCenterChangeRequest, state: 'denied' })
    mount(<CostCenterChangeReview requestId="request_fictional_change" onBack={vi.fn()} />)
    await user.click(await screen.findByRole('button', { name: 'Deny request' }))
    expect(screen.getByText('Say why you are denying this.')).toBeVisible()
    expect(api.denyCostCenterChangeRequest).not.toHaveBeenCalled()
    await user.type(screen.getByRole('textbox', { name: /Note to the contacts/ }), 'Not this quarter')
    await user.click(screen.getByRole('button', { name: 'Deny request' }))
    await waitFor(() => expect(api.denyCostCenterChangeRequest).toHaveBeenCalledWith(
      'request_fictional_change', { revision: 'review-1', note: 'Not this quarter' }))
  })

  it('keeps an approved change open until it is applied or closed', async () => {
    const user = userEvent.setup()
    const back = vi.fn()
    const failed = { ...approved, applyState: 'failed' as const, applyError: 'Budgets are being checked.', needsAdministratorAttention: true }
    api.approveCostCenterChangeRequest.mockResolvedValue(failed)
    api.applyCostCenterChangeRequest.mockResolvedValue(approved)
    mount(<CostCenterChangeReview requestId="request_fictional_change" onBack={back} />)
    await user.click(await screen.findByRole('button', { name: 'Approve and apply' }))
    expect(await screen.findByText(/Budgets are being checked\. The decision is recorded/)).toBeVisible()
    expect(back).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: 'Deny request' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Close without applying' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Apply again' }))
    await waitFor(() => expect(api.applyCostCenterChangeRequest).toHaveBeenCalledWith('request_fictional_change', { revision: 'review-2' }))
    await waitFor(() => expect(back).toHaveBeenCalled())
  })

  it('offers neither apply nor close while another apply is under way', async () => {
    api.getCostCenterChangeRequest.mockResolvedValue({ ...approved, applyState: 'pending', needsAdministratorAttention: true, applying: true })
    mount(<CostCenterChangeReview requestId="request_fictional_change" onBack={vi.fn()} />)
    expect(await screen.findByText(/is being applied right now/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Apply again' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Close without applying' })).toBeDisabled()
  })

  it('says what changed, who is gone, and what blocks approval', async () => {
    api.getCostCenterChangeRequest.mockResolvedValue({
      ...costCenterChangeRequest, requesterIsContact: false, blockedReason: 'This role no longer exists in the cost center.', current: null,
      change: { kind: 'roleBudget', roleId: 'daily', limits: [{ unit: 'usd', period: 'month', amount: 30 }] },
      before: { amount: null, action: 'continue', roleName: 'Analyst', limits: [{ unit: 'usd', period: 'month', amount: 20 }] },
    })
    mount(<CostCenterChangeReview requestId="request_fictional_change" onBack={vi.fn()} />)
    expect(await screen.findByText(/This role no longer exists in the cost center\. You can still deny/)).toBeVisible()
    expect(screen.getByText(/is no longer a contact/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Approve and apply' })).toBeDisabled()
    expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument()
  })

  it('reloads the request after a stale review is refused', async () => {
    const user = userEvent.setup()
    api.approveCostCenterChangeRequest.mockRejectedValue(new Error('Reload it before deciding.'))
    mount(<CostCenterChangeReview requestId="request_fictional_change" onBack={vi.fn()} />)
    await user.click(await screen.findByRole('button', { name: 'Approve and apply' }))
    expect(await screen.findByText('Reload it before deciding.')).toBeVisible()
    await waitFor(() => expect(api.getCostCenterChangeRequest).toHaveBeenCalledTimes(2))
  })

  it('summarizes a finished request without offering another decision', () => {
    mount(<CostCenterChangeSummary request={{ ...approved, decidedAt: '2026-11-04T09:00:00Z', decidedByName: 'Fictional admin' }} onReview={vi.fn()} />)
    expect(screen.getByText('Approved and applied')).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
