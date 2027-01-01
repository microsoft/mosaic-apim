import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import {
  budgetOverviewFixture,
  emptyBudgetOverviewFixture,
  emptyRoleBudgetsFixture,
  roleBudgetsFixture,
  organizationBudgetFixture,
  researchBudgetFixture,
} from '../test/budget-fixtures'
import { memberOperation, readyCostCenter } from '../test/cost-center-fixtures'
import { anthropicPool, draftPool, governedAnthropicPool } from '../test/pool-fixtures'
import type { CostCenter, Principal } from '../types'
import { CostCenterDetailPage, CostCentersPage } from './CostCentersPage'

const general: CostCenter = {
  id: 'cc-general',
  tenantId: 'tenant',
  entityType: 'costCenter',
  name: 'General',
  code: 'general',
  description: null,
  owners: ['owner@example.com'],
  setupState: 'exempt',
  resourceAccess: [],
  members: [],
  keysAllowed: true,
  limits: [],
  builtIn: true,
  createdAt: '',
  updatedAt: '',
  isTenantDefault: true,
  memberDetails: [],
  grantCount: 2,
  enabledGrantCount: 1,
  defaultFor: 1,
}

const principal: Principal = {
  id: 'principal-1',
  tenantId: 'tenant',
  objectId: 'object-1',
  kind: 'user',
  label: 'Ada Lovelace',
  createdAt: '',
  updatedAt: '',
}

const api = {
  listCostCenters: vi.fn(),
  createCostCenter: vi.fn(),
  getCostCenter: vi.fn(),
  updateCostCenter: vi.fn(),
  deleteCostCenter: vi.fn(),
  addCostCenterMember: vi.fn(),
  removeCostCenterMember: vi.fn(),
  updateCostCenterLimits: vi.fn(),
  recheckCostCenter: vi.fn(),
  getCostCenterSettings: vi.fn(),
  updateCostCenterSettings: vi.fn(),
  getAttributionPolicy: vi.fn(),
  listPrincipals: vi.fn(),
  listModelApis: vi.fn(),
  listMcpServers: vi.fn(),
  listModelPools: vi.fn(),
  listPublications: vi.fn(),
  listMcpPublications: vi.fn(),
  listEntitlements: vi.fn(),
  listGateways: vi.fn(),
  getCostCenterGroupCapabilities: vi.fn(),
  listCostCenterDirectoryOperations: vi.fn(),
  retryCostCenterDirectoryOperation: vi.fn(),
  recoverCostCenterDirectoryOperation: vi.fn(),
  getBudgets: vi.fn(),
  getCostCenterBudget: vi.fn(),
  setCostCenterBudget: vi.fn(),
  deleteCostCenterBudget: vi.fn(),
  getRoleBudgets: vi.fn(),
  setRoleBudgets: vi.fn(),
  deleteRoleBudgets: vi.fn(),
  searchDirectory: vi.fn(),
  setOrganizationBudget: vi.fn(),
  deleteOrganizationBudget: vi.fn(),
}

vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

function renderRoute(initial = '/cost-centers') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([
    { path: '/cost-centers', element: <><CostCentersPage /><LocationProbe /></> },
    { path: '/cost-centers/:costCenterId', element: <><CostCenterDetailPage /><LocationProbe /></> },
    { path: '/identity', element: <LocationProbe /> },
  ], { initialEntries: [initial] })
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { queryClient, router }
}

function LocationProbe() {
  const location = useLocation()
  return <output aria-label="Cost center query">{location.search}</output>
}

describe('Cost centers pages', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.listCostCenters.mockResolvedValue([general])
    api.getCostCenter.mockResolvedValue(general)
    api.getCostCenterSettings.mockResolvedValue({ id: 'settings', tenantId: 'tenant', defaultCostCenterId: general.id })
    api.getAttributionPolicy.mockResolvedValue({
      revision: null, mode: 'header-optional', undecided: 'pick', order: [], priorities: [], headerConflict: false,
      exceptions: [{ scope: 'costCenter', costCenterId: 'cc-ready', mode: 'header-required' }],
    })
    api.listPrincipals.mockResolvedValue([principal])
    api.listModelApis.mockResolvedValue([{ id: 'model-1', displayName: 'Chat' }])
    api.listMcpServers.mockResolvedValue([{ id: 'mcp-1', displayName: 'Ticket tools' }])
    api.listModelPools.mockResolvedValue([])
    api.listPublications.mockResolvedValue([])
    api.listMcpPublications.mockResolvedValue([])
    api.listEntitlements.mockResolvedValue([])
    api.listGateways.mockResolvedValue([])
    api.listCostCenterDirectoryOperations.mockResolvedValue([])
    api.getCostCenterGroupCapabilities.mockResolvedValue({ available: false, canReadGroups: false, canCreateGroups: false })
    api.createCostCenter.mockResolvedValue(general)
    api.updateCostCenterSettings.mockResolvedValue({ id: 'settings', tenantId: 'tenant', defaultCostCenterId: general.id })
    api.addCostCenterMember.mockResolvedValue(general)
    api.removeCostCenterMember.mockResolvedValue(general)
    api.updateCostCenterLimits.mockResolvedValue(general)
    api.getBudgets.mockResolvedValue(emptyBudgetOverviewFixture)
    api.getCostCenterBudget.mockResolvedValue(null)
    api.getRoleBudgets.mockResolvedValue(emptyRoleBudgetsFixture)
    api.searchDirectory.mockResolvedValue([])
  })

  it('does not expose legacy MOSAIC groups as an editable Entra roster', async () => {
    api.getCostCenter.mockResolvedValue({ ...general, groupId: 'managed/group', membershipRevision: 3 })
    renderRoute('/cost-centers/cc-general?tab=members')
    expect(await screen.findByText(/does not offer a local shadow roster/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'View membership group' })).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Add member' })).not.toBeInTheDocument()
  })

  it('requires setup for a custom center even if it is named General or flagged built in', async () => {
    api.getCostCenter.mockResolvedValue({ ...general, setupState: 'setupRequired', groupId: 'managed-group' })
    renderRoute('/cost-centers/cc-general?tab=members')
    expect(await screen.findByRole('button', { name: 'Finish group setup' })).toBeVisible()
    expect(api.addCostCenterMember).not.toHaveBeenCalled()
    expect(api.removeCostCenterMember).not.toHaveBeenCalled()
  })

  it('does not show managed-group controls for legacy centers', async () => {
    renderRoute('/cost-centers/cc-general?tab=members')
    await screen.findByText(/does not offer a local shadow roster/)
    expect(screen.queryByRole('button', { name: 'View membership group' })).not.toBeInTheDocument()
  })

  it.each([
    { action: 'retry', state: 'failed' as const, button: 'Retry recorded failed operation' },
    { action: 'recovery', state: 'unknown' as const, button: 'Recover without repeating write' },
  ])('refreshes the mounted list and default eligibility after successful group-creation $action', async ({ action, state, button }) => {
    const user = userEvent.setup()
    const incomplete = { ...readyCostCenter, setupState: 'setupRequired' as const, entraBinding: null }
    const completed = { ...memberOperation, kind: 'createGroup' as const, memberObjectId: null, memberKind: null }
    const recorded = { ...completed, state, directoryUpdated: false, canRetry: action === 'retry' }
    api.listCostCenters.mockResolvedValue([general, incomplete])
    api.getCostCenter.mockResolvedValue(incomplete)
    api.listCostCenterDirectoryOperations.mockResolvedValue([recorded])
    const reconcile = action === 'retry' ? api.retryCostCenterDirectoryOperation : api.recoverCostCenterDirectoryOperation
    reconcile.mockImplementation(async () => {
      api.listCostCenters.mockResolvedValue([general, readyCostCenter])
      api.getCostCenter.mockResolvedValue(readyCostCenter)
      api.listCostCenterDirectoryOperations.mockResolvedValue([completed])
      return completed
    })
    renderRoute()
    const centers = await screen.findByRole('list', { name: 'Cost centers' })
    expect(within(within(centers).getByRole('button', { name: /Research/ })).getByText('Setup required')).toBeVisible()
    await user.click(screen.getByText('Tenant default', { selector: 'summary' }))
    expect(screen.getByRole('option', { name: /Research \(research\)/ })).toBeDisabled()
    await user.click(within(centers).getByRole('button', { name: /Research/ }))
    await user.click(await screen.findByRole('button', { name: button }))
    await waitFor(() => expect(reconcile).toHaveBeenCalledWith(readyCostCenter.id, recorded.id))
    const detail = screen.getByRole('region', { name: 'Selected cost center' })
    expect(await within(detail).findByText('Group ready')).toBeVisible()
    await waitFor(() => expect(within(within(centers).getByRole('button', { name: /Research/ })).getByText('Group ready')).toBeVisible())
    expect(screen.getByRole('option', { name: 'Research (research)' })).toBeEnabled()
    expect(api.listCostCenters).toHaveBeenCalledTimes(2)
    expect(api.getCostCenter).toHaveBeenCalledTimes(2)
    expect(api.createCostCenter).not.toHaveBeenCalled()
  })

  it('opens exact read-only offerings inside a selected center without losing the center or pool scope', async () => {
    const user = userEvent.setup()
    const first = { ...governedAnthropicPool, id: 'pool-one', displayName: 'First pool' }
    const second = { ...governedAnthropicPool, id: 'pool-two', displayName: 'Second pool' }
    const center: CostCenter = {
      ...readyCostCenter, name: 'Customer Insights',
      resourceAccess: [
        { resource: { kind: 'poolModel', id: first.models[0].id, scopeId: first.id }, mode: 'automatic' },
        { resource: { kind: 'poolModel', id: second.models[0].id, scopeId: second.id }, mode: 'requestOnly' },
      ],
    }
    api.listCostCenters.mockResolvedValue([general, center])
    api.getCostCenter.mockResolvedValue(center)
    api.listModelPools.mockResolvedValue([first, second])
    api.listModelApis.mockResolvedValue([])
    api.listMcpServers.mockResolvedValue([])
    const { router } = renderRoute()
    const centers = await screen.findByRole('list', { name: 'Cost centers' })
    await user.click(within(centers).getByRole('button', { name: /Customer Insights/ }))
    await user.click(await screen.findByRole('button', { name: 'Resource access' }))
    const offerings = await screen.findByRole('list', { name: 'Exact resource offerings' })
    await user.click(within(offerings).getByRole('button', { name: /Second pool/ }))
    const detail = screen.getByRole('region', { name: 'Selected resource access' })
    expect(within(detail).getByRole('combobox', { name: /Access mode for/ })).toHaveValue('requestOnly')
    expect(within(detail).getByRole('combobox', { name: /Access mode for/ })).toBeDisabled()
    expect(within(detail).getByText('pool-two')).toBeVisible()
    expect(within(detail).queryByText('pool-one')).not.toBeInTheDocument()
    expect(new URLSearchParams(router.state.location.search).get('selected')).toBe(center.id)
    await user.click(within(detail).getByText('Back to list'))
    expect(within(offerings).getByRole('button', { name: /Second pool/ })).toHaveFocus()
    await user.click(within(offerings).getByRole('button', { name: /First pool/ }))
    expect(within(detail).getByRole('combobox', { name: /Access mode for/ })).toHaveValue('automatic')
    expect(within(detail).getByText('pool-one')).toBeVisible()
    expect(api.updateCostCenter).not.toHaveBeenCalled()
  })

  it('sets a budget that blocks at 100%, emailing the owners and anyone else', async () => {
    const user = userEvent.setup()
    api.setCostCenterBudget.mockResolvedValue(researchBudgetFixture)
    renderRoute('/cost-centers/cc-general?tab=budget')

    expect(await screen.findByText('No budget')).toBeVisible()
    await user.type(screen.getByLabelText('Monthly amount (USD)'), '4000')
    await user.clear(screen.getByLabelText('Warn at (%)'))
    await user.type(screen.getByLabelText('Warn at (%)'), '100, 50 , 80')
    await user.type(screen.getByLabelText('Also email'), 'finance@contoso.com, ops@fabrikam.com')
    expect(screen.getByRole('switch', { name: 'Email the owners (1)' })).toBeChecked()
    await user.click(screen.getByRole('radio', { name: /Block calls at the gateway/ }))
    await user.click(screen.getByRole('button', { name: 'Set budget' }))

    await waitFor(() =>
      expect(api.setCostCenterBudget).toHaveBeenCalledWith('cc-general', {
        amount: 4000,
        thresholds: [50, 80, 100],
        recipients: ['finance@contoso.com', 'ops@fabrikam.com'],
        notifyOwners: true,
        action: 'block',
      }),
    )
    // Saving judges the budget at once, so everything that shows budgets reloads.
    await waitFor(() => expect(api.getCostCenterBudget).toHaveBeenCalledTimes(2))
  })

  it('refuses an amount or thresholds it can not judge, before saving', async () => {
    const user = userEvent.setup()
    renderRoute('/cost-centers/cc-general?tab=budget')

    await screen.findByText('No budget')
    await user.click(screen.getByRole('button', { name: 'Set budget' }))
    expect(screen.getByText('Enter a monthly amount in US dollars, at least $0.01.')).toBeVisible()
    // Under a cent rounds to nothing.
    await user.type(screen.getByLabelText('Monthly amount (USD)'), '0.004')
    await user.click(screen.getByRole('button', { name: 'Set budget' }))
    expect(screen.getByText('Enter a monthly amount in US dollars, at least $0.01.')).toBeVisible()
    await user.clear(screen.getByLabelText('Monthly amount (USD)'))
    await user.type(screen.getByLabelText('Monthly amount (USD)'), '100')
    await user.clear(screen.getByLabelText('Warn at (%)'))
    await user.type(screen.getByLabelText('Warn at (%)'), 'half')
    await user.click(screen.getByRole('button', { name: 'Set budget' }))
    expect(screen.getByText(/Warn at one to five whole percentages/)).toBeVisible()
    expect(api.setCostCenterBudget).not.toHaveBeenCalled()
  })

  it('shows a blocked budget, where it is enforced, the emails it sent, and removes it', async () => {
    const user = userEvent.setup()
    api.getCostCenterBudget.mockResolvedValue(researchBudgetFixture)
    api.deleteCostCenterBudget.mockResolvedValue(undefined)
    renderRoute('/cost-centers/cc-general?tab=budget')

    expect(await screen.findByText('$4,320.00')).toBeVisible()
    expect(screen.getByText('of $4,000.00')).toBeVisible()
    expect(screen.getByText('Blocked')).toBeVisible()
    expect(screen.getByText(/refused at the gateway until an administrator raises the budget/)).toBeVisible()
    const gateways = screen.getByRole('list', { name: 'Gateways that enforce this budget' })
    expect(within(gateways).getByText('Production gateway')).toBeVisible()
    expect(within(gateways).getByText('Refusing calls')).toBeVisible()
    const emails = screen.getByRole('list', { name: 'Budget emails this month' })
    expect(within(emails).getByText('Block notice sent to 2 people')).toBeVisible()
    expect(within(emails).getByText('80% email sent to 2 people')).toBeVisible()
    expect(screen.getByLabelText('Monthly amount (USD)')).toHaveValue(4000)
    expect(screen.getByRole('radio', { name: /Block calls at the gateway/ })).toBeChecked()

    await user.click(screen.getByRole('button', { name: 'Remove budget' }))
    await waitFor(() => expect(api.deleteCostCenterBudget).toHaveBeenCalledWith('cc-general'))
  })

  it('gives each role its own amount per person, beneath the shared budget', async () => {
    const user = userEvent.setup()
    api.getCostCenterBudget.mockResolvedValue(researchBudgetFixture)
    api.searchDirectory.mockResolvedValue([{ objectId: 'g-eng', kind: 'securityGroup', displayName: 'Engineers' }])
    api.setRoleBudgets.mockResolvedValue(roleBudgetsFixture)
    renderRoute('/cost-centers/cc-general?tab=budget')

    // The shared budget is still there, and roles are optional.
    expect(await screen.findByRole('button', { name: 'Save budget' })).toBeVisible()
    await user.click(await screen.findByRole('button', { name: 'Add roles' }))
    const form = screen.getByRole('form', { name: 'Roles' })
    await user.type(within(form).getByLabelText('Amount 1 for Everyone else'), '50')
    await user.click(within(form).getByRole('button', { name: 'Add role' }))
    await user.click(within(form).getByRole('button', { name: 'Save roles' }))
    expect(screen.getByText('Name every role.')).toBeVisible()
    await user.type(within(form).getByLabelText('Name of role 1'), 'Engineer')
    await user.type(within(form).getByLabelText('Search for a group to add to Engineer'), 'Eng')
    await user.click(await within(form).findByRole('button', { name: 'Engineers' }))
    await user.type(within(form).getByLabelText('Amount 1 for Engineer'), '100')
    await user.click(within(form).getByRole('button', { name: 'Add another amount for Engineer' }))
    await user.type(within(form).getByLabelText('Amount 2 for Engineer'), '2000000')
    await user.click(within(form).getByRole('radio', { name: /Block only that person/ }))
    await user.click(within(form).getByRole('button', { name: 'Save roles' }))

    await waitFor(() => expect(api.setRoleBudgets).toHaveBeenCalledTimes(1))
    expect(api.setRoleBudgets).toHaveBeenCalledWith('cc-general', {
      action: 'block',
      roles: [
        {
          id: expect.any(String),
          name: 'Engineer',
          default: false,
          members: [{ kind: 'group', objectId: 'g-eng', name: 'Engineers' }],
          limits: [
            { unit: 'usd', period: 'month', amount: 100 },
            { unit: 'tokens', period: 'day', amount: 2000000 },
          ],
        },
        {
          id: expect.any(String),
          name: 'Everyone else',
          default: true,
          members: [],
          limits: [{ unit: 'usd', period: 'month', amount: 50 }],
        },
      ],
    })
    const people = await screen.findByRole('table', { name: 'People and their budgets' })
    expect(within(people).getByText('Ada Lovelace')).toBeVisible()
    expect(within(people).getByText('Blocked')).toBeVisible()
    expect(api.setCostCenterBudget).not.toHaveBeenCalled()
  })

  it('shows partly priced spend as a minimum, never as on track', async () => {
    const [ada] = roleBudgetsFixture.people
    api.getCostCenterBudget.mockResolvedValue(researchBudgetFixture)
    api.getRoleBudgets.mockResolvedValue({
      ...roleBudgetsFixture,
      blocked: 0,
      people: [
        { ...ada!, level: 'ok', blockedAt: null, limits: [{ ...ada!.limits[0]!, used: 20, share: 0.2, lowerBound: true }] },
      ],
    })
    renderRoute('/cost-centers/cc-general?tab=budget')

    const table = await screen.findByRole('table', { name: 'People and their budgets' })
    expect(within(table).getByText(/At least \$20\.00 of \$100\.00/)).toBeVisible()
    expect(within(table).getByText('Not fully priced')).toBeVisible()
    expect(screen.getByText(/Some usage has no price/)).toBeVisible()
  })

  it('removes the roles and leaves the shared budget', async () => {
    const user = userEvent.setup()
    api.getCostCenterBudget.mockResolvedValue(researchBudgetFixture)
    api.getRoleBudgets.mockResolvedValueOnce(roleBudgetsFixture)
    api.deleteRoleBudgets.mockResolvedValue(undefined)
    renderRoute('/cost-centers/cc-general?tab=budget')

    const roles = await screen.findByRole('list', { name: 'Roles' })
    expect(within(roles).getByText('$100.00 per month')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Remove all roles' }))

    expect(await screen.findByText('No roles')).toBeVisible()
    expect(api.deleteRoleBudgets).toHaveBeenCalledWith('cc-general')
    expect(api.deleteCostCenterBudget).not.toHaveBeenCalled()
  })

  it('badges budgets near or past their limit, and sets an organization budget that only warns', async () => {
    const user = userEvent.setup()
    api.listCostCenters.mockResolvedValue([{ ...general, id: 'costCenter_research', name: 'Research', code: 'RES', isTenantDefault: false }])
    api.getBudgets.mockResolvedValue({ ...budgetOverviewFixture, organization: null })
    api.setOrganizationBudget.mockResolvedValue(organizationBudgetFixture)
    renderRoute()

    const list = await screen.findByRole('list', { name: 'Cost centers' })
    expect(await within(list).findByText('Blocked')).toBeVisible()
    expect(screen.queryByRole('form', { name: 'Organization budget' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Organization-wide budget' }))
    expect(screen.queryByRole('list', { name: 'Cost centers' })).not.toBeInTheDocument()
    expect(screen.getByText('Warn-only · Never blocks')).toBeVisible()
    const form = screen.getByRole('form', { name: 'Organization budget' })
    expect(within(form).queryByRole('radio')).not.toBeInTheDocument()
    expect(within(form).queryByRole('switch')).not.toBeInTheDocument()
    await user.type(within(form).getByLabelText('Monthly amount (USD)'), '50000')
    await user.type(within(form).getByLabelText('Email'), 'cfo@contoso.com')
    await user.click(within(form).getByRole('button', { name: 'Set budget' }))

    await waitFor(() =>
      expect(api.setOrganizationBudget).toHaveBeenCalledWith({
        amount: 50000,
        thresholds: [80, 100],
        recipients: ['cfo@contoso.com'],
        notifyOwners: false,
        action: 'continue',
      }),
    )
  })

  it('lists cost centers and validates codes before creating', async () => {
    const user = userEvent.setup()
    api.createCostCenter.mockImplementation(async (payload: Pick<CostCenter, 'name' | 'code' | 'description' | 'owners' | 'keysAllowed'>) => {
      const created = { ...general, ...payload, id: 'cc-support', builtIn: false, isTenantDefault: false, defaultFor: 0, grantCount: 0, enabledGrantCount: 0 }
      api.listCostCenters.mockResolvedValue([general, created])
      api.getCostCenter.mockResolvedValue(created)
      return created
    })
    renderRoute()

    expect(await screen.findByRole('button', { name: /General/ })).toBeVisible()
    expect(screen.queryByRole('textbox', { name: 'Name' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'New cost center' }))
    expect(screen.getByRole('region', { name: 'New cost center' })).toBeVisible()
    expect(screen.queryByRole('list', { name: 'Cost centers' })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await user.type(screen.getByLabelText('Name'), 'Support')
    await user.type(screen.getByLabelText('Code'), 'bad code')
    expect(screen.getByText('Use only A-Z, a-z, 0-9, dot, underscore, or hyphen.')).toBeVisible()
    await user.clear(screen.getByLabelText('Code'))
    await user.type(screen.getByLabelText('Code'), 'support')
    await user.type(screen.getByLabelText('Description'), 'Support billing')
    await user.type(screen.getByLabelText('Owners'), 'owner-one@example.com, owner-two@example.com')
    await user.click(screen.getByRole('switch', { name: 'Keys allowed' }))
    await user.click(screen.getByRole('button', { name: 'Create cost center' }))
    await waitFor(() => expect(api.createCostCenter).toHaveBeenCalledWith({
      name: 'Support', code: 'support', description: 'Support billing',
      owners: ['owner-one@example.com', 'owner-two@example.com'], keysAllowed: false,
      resourceAccess: [],
    }))
    expect(await screen.findByRole('button', { name: /Support/, pressed: true })).toBeVisible()
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('selected=cc-support')
    expect(screen.queryByRole('region', { name: 'New cost center' })).not.toBeInTheDocument()
  })

  it('shows codeInUse and saves the default setting', async () => {
    const user = userEvent.setup()
    api.createCostCenter.mockRejectedValue(new ApiError('conflict', 409, { details: { reason: 'codeInUse' } }))
    renderRoute()

    await screen.findByRole('button', { name: /General/ })
    await user.click(screen.getByRole('button', { name: 'New cost center' }))
    await user.type(screen.getByLabelText('Name'), 'General two')
    await user.type(screen.getByLabelText('Code'), 'general')
    await user.click(screen.getByRole('button', { name: 'Create cost center' }))
    expect(await screen.findByText('That code is already used by another cost center. Choose a unique code.')).toBeVisible()
    expect(screen.getByLabelText('Name')).toHaveValue('General two')
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { hidden: true })).not.toBeInTheDocument())
    await user.click(await screen.findByText('Tenant default', { selector: 'summary' }))
    const listed = api.listCostCenters.mock.calls.length
    await user.click(await screen.findByRole('button', { name: 'Save default' }))
    await waitFor(() => expect(api.updateCostCenterSettings).toHaveBeenCalledWith({ defaultCostCenterId: 'cc-general' }))
    // Which cost center is badged as the tenant default changes with it.
    await waitFor(() => expect(api.listCostCenters.mock.calls.length).toBeGreaterThan(listed))
  })

  it('keeps existing cost-center limits independent of directory membership', async () => {
    const user = userEvent.setup()
    api.getCostCenter.mockResolvedValue({
      ...general,
      memberDetails: [{ principalId: principal.id, objectId: principal.objectId, label: principal.label ?? null, kind: principal.kind, explicit: true, isDefault: false, addedAt: null }],
    })
    api.deleteCostCenter.mockRejectedValue(new ApiError('conflict', 409, { details: { reason: 'hasGrants' } }))
    renderRoute('/cost-centers/cc-general')

    expect(await screen.findByRole('heading', { name: 'General' })).toBeVisible()
    await user.click(await screen.findByRole('button', { name: 'Limits' }))
    await user.selectOptions(screen.getByLabelText('Resource'), 'modelApi:model-1')
    await user.type(screen.getByLabelText('Tokens per minute'), '1000')
    await user.click(screen.getByRole('button', { name: 'Add limit' }))
    await user.click(screen.getByRole('button', { name: 'Save limits' }))
    await waitFor(() => expect(api.updateCostCenterLimits).toHaveBeenCalledWith('cc-general', expect.arrayContaining([expect.objectContaining({ resource: { kind: 'modelApi', id: 'model-1' } })]), undefined))
  })

  it('says which grants wait for a recheck, and checks them again', async () => {
    const user = userEvent.setup()
    const pending: CostCenter = {
      ...general,
      pendingRechecks: [
        { id: 'recheck-1', reason: 'memberRemoved', subjectId: null, entitlementIds: ['grant-1', 'grant-2'], requestedAt: '', requestedBy: 'admin' },
      ],
    }
    api.getCostCenter.mockResolvedValueOnce(pending).mockResolvedValue(general)
    api.recheckCostCenter.mockResolvedValue(general)
    renderRoute('/cost-centers/cc-general')

    expect(await screen.findByText(/2 grants under this cost center may no longer be chargeable here/)).toBeVisible()
    expect(screen.getAllByText('Recheck pending').length).toBeGreaterThan(0)
    await user.click(screen.getByRole('button', { name: 'Check grants again' }))

    await waitFor(() => expect(api.recheckCostCenter).toHaveBeenCalledWith('cc-general'))
    await waitFor(() => expect(screen.queryByText(/may no longer be chargeable here/)).not.toBeInTheDocument())
  })

  it('marks a cost center whose grants wait for a recheck in the list', async () => {
    api.listCostCenters.mockResolvedValue([
      { ...general, pendingRechecks: [{ id: 'recheck-1', reason: 'tenantDefaultChanged', subjectId: null, entitlementIds: null, requestedAt: '', requestedBy: null }] },
    ])
    renderRoute()

    expect(await screen.findByText('Recheck pending')).toBeVisible()
  })

  it('opens persistent cost-center details and edits the complete record in the workspace', async () => {
    const user = userEvent.setup()
    const updated = { ...general, description: 'Support billing', owners: ['finance@example.com'], keysAllowed: false }
    api.updateCostCenter.mockImplementation(async () => {
      api.getCostCenter.mockResolvedValue(updated)
      return updated
    })
    renderRoute('/cost-centers?scope=kept')
    await user.click(await screen.findByRole('button', { name: /General/ }))
    expect(await screen.findByRole('heading', { name: 'General' })).toBeVisible()
    expect(screen.getByRole('list', { name: 'Cost centers' })).toBeVisible()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open cost center' })).toHaveAttribute('href', '/cost-centers/cc-general')
    await user.click(screen.getByRole('button', { name: 'Edit cost center' }))
    expect(await screen.findByRole('region', { name: 'Edit General' })).toBeVisible()
    expect(screen.queryByRole('list', { name: 'Cost centers' })).not.toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveValue('General')
    expect(screen.getByLabelText('Code')).toHaveValue('general')
    await user.type(screen.getByLabelText('Description'), 'Support billing')
    await user.clear(screen.getByLabelText('Owners'))
    await user.type(screen.getByLabelText('Owners'), 'finance@example.com')
    await user.click(screen.getByRole('switch', { name: 'Keys allowed' }))
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(api.updateCostCenter).toHaveBeenCalledWith('cc-general', {
      name: 'General', code: 'general', description: 'Support billing', owners: ['finance@example.com'], keysAllowed: false,
    }))
    expect(await screen.findByRole('list', { name: 'Cost centers' })).toBeVisible()
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('scope=kept')
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('selected=cc-general')
    expect(screen.getByLabelText('Cost center query')).not.toHaveTextContent('mode=edit')
  })

  it('guards an unsaved New workspace across section changes and restores its draft', async () => {
    const user = userEvent.setup()
    renderRoute('/cost-centers?tab=centers&scope=kept&mode=new')
    const name = await screen.findByLabelText('Name')
    await user.type(name, 'Unsaved center')
    await user.click(screen.getByRole('button', { name: 'Organization-wide budget' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Stay' }))
    expect(name).toHaveValue('Unsaved center')
    await waitFor(() => expect(name).toHaveFocus())
    expect(api.createCostCenter).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Organization-wide budget' }))
    await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { hidden: true })).not.toBeInTheDocument())
    expect(await screen.findByRole('heading', { name: 'Organization-wide budget' })).toBeVisible()
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('scope=kept')
    expect(screen.getByLabelText('Cost center query')).not.toHaveTextContent('mode=new')
  })

  it('restores selected details from the URL and keeps nested tabs scoped to the cost center', async () => {
    const user = userEvent.setup()
    renderRoute('/cost-centers?tab=centers&selected=cc-general&scope=kept')
    expect(await screen.findByRole('heading', { name: 'General' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Members' }))
    expect(await screen.findByText(/does not offer a local shadow roster/)).toBeVisible()
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('selected=cc-general')
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('tab=centers')
    expect(screen.getByLabelText('Cost center query')).toHaveTextContent('centerTab=members')
    expect(screen.getByRole('list', { name: 'Cost centers' })).toBeVisible()
  })

  it('discards staged limits only after confirmation and returns to saved limits', async () => {
    const user = userEvent.setup()
    renderRoute('/cost-centers/cc-general?tab=limits')
    await screen.findByRole('heading', { name: 'General' })
    await user.selectOptions(screen.getByLabelText('Resource'), 'modelApi:model-1')
    await user.type(screen.getByLabelText('Tokens per minute'), '1000')
    await user.click(screen.getByRole('button', { name: 'Add limit' }))
    await user.click(screen.getByRole('button', { name: 'Overview' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Stay' }))
    expect(screen.getByText('Chat (model API) · 1,000 tokens per minute')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Overview' }))
    await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
    expect(await screen.findByRole('heading', { name: 'Summary' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Limits' }))
    expect(screen.queryByText('Chat (model API) · 1,000 tokens per minute')).not.toBeInTheDocument()
    expect(screen.getByText('No cost-center defaults are set.')).toBeVisible()
    expect(api.updateCostCenterLimits).not.toHaveBeenCalled()
  })

  it('saves limits over the version the draft started from, and says so when someone changed them', async () => {
    const user = userEvent.setup()
    api.getCostCenter.mockResolvedValue({ ...general, limitsVersion: 'opened' })
    const { queryClient } = renderRoute('/cost-centers/cc-general?tab=limits')
    await user.selectOptions(await screen.findByLabelText('Resource'), 'modelApi:model-1')
    await user.type(screen.getByLabelText('Tokens per minute'), '1000')
    await user.click(screen.getByRole('button', { name: 'Add limit' }))

    // An approval lands, and the page reads it behind the draft.
    const approved = { resource: { kind: 'mcpServer', id: 'mcp-1' }, person: null, pool: { monthlyTokens: null, monthlyCalls: 50 } }
    api.getCostCenter.mockResolvedValue({ ...general, limits: [approved], limitsVersion: 'approved' })
    await act(() => queryClient.refetchQueries({ queryKey: ['cost-centers', 'cc-general'] }))
    expect(screen.getByText('Chat (model API) · 1,000 tokens per minute')).toBeVisible()

    api.updateCostCenterLimits.mockRejectedValue(new ApiError('Read them again.', 409, { message: '', details: { reason: 'limitsChanged' } }))
    await user.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(await screen.findByText(/Someone changed these limits since you opened them/)).toBeVisible()
    expect(api.updateCostCenterLimits.mock.calls[0][2]).toBe('opened')
    // Trying again without looking is refused too.
    await user.click(screen.getByRole('button', { name: 'Save limits' }))
    await waitFor(() => expect(api.updateCostCenterLimits).toHaveBeenCalledTimes(2))
    expect(api.updateCostCenterLimits.mock.calls[1][2]).toBe('opened')

    // Leaving and coming back shows the latest, and saves over that.
    await user.click(screen.getByRole('button', { name: 'Overview' }))
    await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await user.click(await screen.findByRole('button', { name: 'Limits' }))
    expect(await screen.findByText(/Ticket tools \(MCP server\) ·/)).toBeVisible()
    expect(screen.queryByText('Chat (model API) · 1,000 tokens per minute')).not.toBeInTheDocument()
    api.updateCostCenterLimits.mockResolvedValue({ ...general, limits: [approved], limitsVersion: 'saved' })
    await user.click(screen.getByRole('button', { name: 'Save limits' }))
    await waitFor(() => expect(api.updateCostCenterLimits.mock.calls[2]).toEqual(['cc-general', [approved], 'approved']))
  })

  it('keeps the version while a limit is still being entered', async () => {
    const user = userEvent.setup()
    api.getCostCenter.mockResolvedValue({ ...general, limitsVersion: 'opened' })
    const { queryClient } = renderRoute('/cost-centers/cc-general?tab=limits')
    await user.selectOptions(await screen.findByLabelText('Resource'), 'modelApi:model-1')
    await user.type(screen.getByLabelText('Tokens per minute'), '1000')

    // An approval adds a limit for the same model before this one is added to the list.
    api.getCostCenter.mockResolvedValue({ ...general, limitsVersion: 'approved', limits: [
      { resource: { kind: 'modelApi', id: 'model-1' }, person: null, pool: { monthlyTokens: 700, monthlyCalls: null } },
    ] })
    await act(() => queryClient.refetchQueries({ queryKey: ['cost-centers', 'cc-general'] }))
    await user.click(screen.getByRole('button', { name: 'Add limit' }))
    await user.click(screen.getByRole('button', { name: 'Save limits' }))
    await waitFor(() => expect(api.updateCostCenterLimits).toHaveBeenCalledOnce())
    expect(api.updateCostCenterLimits.mock.calls[0][2]).toBe('opened')
  })

  it('reads the latest access after a refused save, so opening the form again helps', async () => {
    const user = userEvent.setup()
    const shown = { ...readyCostCenter, resourceAccessVersion: 'opened' }
    api.getCostCenter.mockResolvedValue(shown)
    api.updateCostCenter.mockRejectedValue(new ApiError('Read it again.', 409, { message: '', details: { reason: 'resourceAccessChanged' } }))
    renderRoute(`/cost-centers/${readyCostCenter.id}?mode=edit`)
    await user.type(await screen.findByLabelText('Name'), ' two')
    const before = api.getCostCenter.mock.calls.length
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    expect(await screen.findByText(/Someone changed this cost center’s access/)).toBeVisible()
    await waitFor(() => expect(api.getCostCenter.mock.calls.length).toBeGreaterThan(before))
    expect(screen.getByLabelText('Name')).toHaveValue(`${readyCostCenter.name} two`)
  })

  it('adds a pool-only limit and refuses an empty limit', async () => {
    const user = userEvent.setup()
    renderRoute('/cost-centers/cc-general?tab=limits')

    expect(await screen.findByRole('heading', { name: 'General' })).toBeVisible()
    await user.selectOptions(screen.getByLabelText('Resource'), 'modelApi:model-1')
    await user.click(screen.getByRole('button', { name: 'Add limit' }))

    expect(screen.getByText('Set per-person limits, a pooled quota, or both.')).toBeVisible()
    expect(screen.queryByText(/Pooled quota:/)).not.toBeInTheDocument()

    await user.type(screen.getByLabelText('Monthly pooled tokens'), '40000000')
    await user.click(screen.getByRole('button', { name: 'Add limit' }))
    expect(screen.getByText('Chat (model API) · Pooled quota: 40,000,000 tokens per month')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Save limits' }))

    await waitFor(() => expect(api.updateCostCenterLimits).toHaveBeenCalledWith('cc-general', [
      {
        resource: { kind: 'modelApi', id: 'model-1' },
        person: null,
        pool: { monthlyTokens: 40_000_000, monthlyCalls: null },
      },
    ], undefined))
  })

  it('limits a pool model, naming its pool so a model ID another pool shares stays apart', async () => {
    const user = userEvent.setup()
    // Both pools serve a model with the same ID.
    api.listModelPools.mockResolvedValue([anthropicPool, { ...draftPool, models: anthropicPool.models }])
    api.getCostCenter.mockResolvedValue({
      ...general,
      limits: [{
        resource: { kind: 'poolModel', id: 'poolmodel_opus', scopeId: draftPool.id },
        person: { tokensPerMinute: 500, tokenQuota: null, tokenQuotaPeriod: null, callsPerMinute: null, callQuota: null, callQuotaPeriod: null },
        pool: null,
      }],
    })
    renderRoute('/cost-centers/cc-general?tab=limits')

    expect(await screen.findByText('Claude Opus 4.5 in OpenAI chat (pool model) · 500 tokens per minute')).toBeVisible()
    await user.selectOptions(screen.getByLabelText('Resource'), 'Claude Opus 4.5 in Anthropic Claude (pool model)')
    await user.type(screen.getByLabelText('Tokens per minute'), '1000')
    await user.type(screen.getByLabelText('Monthly pooled tokens'), '5000000')
    await user.click(screen.getByRole('button', { name: 'Add limit' }))

    // The second pool's limit is its own, so adding the first pool's leaves it in place.
    expect(screen.getByText('Claude Opus 4.5 in OpenAI chat (pool model) · 500 tokens per minute')).toBeVisible()
    expect(screen.getByText(
      'Claude Opus 4.5 in Anthropic Claude (pool model) · 1,000 tokens per minute · Pooled quota: 5,000,000 tokens per month',
    )).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Save limits' }))

    await waitFor(() => expect(api.updateCostCenterLimits).toHaveBeenCalledWith('cc-general', [
      {
        resource: { kind: 'poolModel', id: 'poolmodel_opus', scopeId: draftPool.id },
        person: { tokensPerMinute: 500, tokenQuota: null, tokenQuotaPeriod: null, callsPerMinute: null, callQuota: null, callQuotaPeriod: null },
        pool: null,
      },
      {
        resource: { kind: 'poolModel', id: 'poolmodel_opus', scopeId: anthropicPool.id },
        person: {
          tokensPerMinute: 1000,
          tokenQuota: null,
          tokenQuotaPeriod: null,
          callsPerMinute: null,
          callQuota: null,
          callQuotaPeriod: null,
        },
        pool: { monthlyTokens: 5_000_000, monthlyCalls: null },
      },
    ], undefined))
  })
})
