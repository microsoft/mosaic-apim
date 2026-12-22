import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { FluentProvider, webLightTheme } from '@fluentui/react-components'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AccessRequest, AdminCostCenterRequest, Entitlement, EnvironmentCatalogView, Principal } from '../types'
import { GOVERNED_COUNTER_KEY, callRateError, describeLimits } from '../entitlement-limits'
import { EntitlementsPage } from './EntitlementsPage'
import { accessPlan, connectionInfo, directGrant, modelPublication, publishedModelApi } from '../test/model-access'
import { ApiError } from '../api'
import type { ApprovalPreview } from '../admin-types'
import { anthropicPool, governedAnthropicPool } from '../test/pool-fixtures'
import { costCenterChangeRequest, costCenterCreationRequest, costCenterMembershipRequest, readyCostCenter } from '../test/cost-center-fixtures'

const entitlement: Entitlement = {
  id: 'entitlement_1', tenantId: 'tenant',
  subject: { kind: 'group', id: 'group_1' },
  resource: { kind: 'modelApi', id: 'modelApi_1' },
  enabled: true, binding: null, notes: 'Engineering evaluation',
  enforcement: { tokens: { counterKeyExpression: '@(context.Subscription?.Key)', tokensPerMinute: 10000, tokenQuota: 5000000, tokenQuotaPeriod: 'Monthly', estimatePromptTokens: true } },
  createdAt: '2026-01-01T00:00:00Z', updatedAt: '2026-01-01T00:00:00Z',
}
const request: AccessRequest = {
  id: 'request_1', tenantId: 'tenant', requesterObjectId: 'USER-OBJECT-1',
  requesterPrincipalId: null, resource: { kind: 'modelApi', id: 'modelApi_1' },
  justification: 'Support bot evaluation', state: 'pending',
  createdAt: '2026-09-01T12:00:00Z', updatedAt: '2026-09-01T12:00:00Z',
}
const catalog: EnvironmentCatalogView = {
  environments: [
    {
      key: 'development', displayName: 'Development', color: 'brand', production: false,
      aliases: [], acceptsEndpointsFrom: [], order: 10, builtIn: true,
      usage: { gateways: 1, modelEndpoints: 1, mcpEndpoints: 0 },
    },
    {
      key: 'production', displayName: 'Production', color: 'danger', production: true,
      aliases: [], acceptsEndpointsFrom: [], order: 50, builtIn: true,
      usage: { gateways: 1, modelEndpoints: 1, mcpEndpoints: 0 },
    },
  ],
  requireClassification: false, unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 }, compatibility: [], updatedAt: null,
}
const api = {
  getEnvironmentCatalog: vi.fn(), listEntitlements: vi.fn(), listPrincipals: vi.fn(),
  listGroups: vi.fn(), listModelApis: vi.fn(), listModelPools: vi.fn(), listMcpServers: vi.fn(),
  listCostCenters: vi.fn(), getCostCenterSettings: vi.fn(), listMcpPublications: vi.fn(),
  listGateways: vi.fn(), listModelEndpoints: vi.fn(), listAccessRequests: vi.fn(), getAccessRequest: vi.fn(),
  listPublications: vi.fn(), resolveEntitlements: vi.fn(), createEntitlement: vi.fn(),
  updateEntitlement: vi.fn(), deleteEntitlement: vi.fn(), getPublication: vi.fn(),
  createPublishPlan: vi.fn(), applyPublishPlan: vi.fn(), updatePublication: vi.fn(),
  linkPublicationModelApi: vi.fn(), approveAccessRequest: vi.fn(), denyAccessRequest: vi.fn(),
  getGrantOverlaps: vi.fn(), getMcpConnection: vi.fn(), getEntitlementConnection: vi.fn(),
  createEntitlementKey: vi.fn(), rotateEntitlementKey: vi.fn(), deleteEntitlementKey: vi.fn(),
  revealEntitlementKey: vi.fn(),
  getRequestCounts: vi.fn(), listCostCenterRequests: vi.fn(), getCostCenterRequest: vi.fn(),
  approveCostCenterRequest: vi.fn(), denyCostCenterRequest: vi.fn(),
  getCostCenterGroupCapabilities: vi.fn(),
  listCostCenterMembershipRequests: vi.fn(), getCostCenterMembershipRequest: vi.fn(),
  listCostCenterChangeRequests: vi.fn(), getCostCenterChangeRequest: vi.fn(),
  approveCostCenterMembershipRequest: vi.fn(), denyCostCenterMembershipRequest: vi.fn(), resumeCostCenterMembershipRequest: vi.fn(),
  getCostCenter: vi.fn(), getDirectoryObject: vi.fn(),
  previewBulkApprovals: vi.fn(), getApprovalRecommendations: vi.fn(),
}
vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

function renderPage(initial = '/entitlements') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const router = createMemoryRouter([{
    path: '*', element: <QueryClientProvider client={queryClient}>
      <FluentProvider theme={webLightTheme}><EntitlementsPage /></FluentProvider>
    </QueryClientProvider>,
  }], { initialEntries: [initial] })
  render(<RouterProvider router={router} />)
  return { queryClient, router, params: () => new URLSearchParams(router.state.location.search) }
}

async function selectGrant(user: ReturnType<typeof userEvent.setup>, subject = 'Engineering') {
  const list = await screen.findByRole('list', { name: 'Grants' })
  await user.click(await within(list).findByRole('button', { name: new RegExp(subject) }))
  return screen.findByRole('region', { name: 'Selected grant' })
}
async function openApproval(user: ReturnType<typeof userEvent.setup>) {
  const detail = await screen.findByRole('region', { name: 'Selected access request' })
  const approve = await within(detail).findByRole('button', { name: 'Approve' })
  await waitFor(() => expect(approve).toBeEnabled())
  await user.click(approve)
  return screen.findByRole('region', { name: 'Approve access request' })
}
async function menu(user: ReturnType<typeof userEvent.setup>, scope: HTMLElement) {
  await user.click(within(scope).getByRole('button', { name: /^More actions/ }))
}

/** Identifiers and sign-in evidence stay closed until someone asks for them. */
async function openTechnicalDetails(user: ReturnType<typeof userEvent.setup>, detail: HTMLElement) {
  expect(within(detail).queryByText('Request ID')).not.toBeInTheDocument()
  await user.click(await within(detail).findByRole('button', { name: 'Technical details' }))
}

describe('Entitlements workbench', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.listEntitlements.mockResolvedValue([entitlement])
    api.listPrincipals.mockResolvedValue([{ id: 'principal_1', objectId: 'user-object-1', kind: 'user', label: 'Ada Lovelace' }])
    api.listGroups.mockResolvedValue([{ id: 'group_1', name: 'Engineering' }])
    api.getEnvironmentCatalog.mockResolvedValue(catalog)
    api.listGateways.mockResolvedValue([{ id: 'gateway_1', environment: 'production' }])
    api.listModelEndpoints.mockResolvedValue([])
    api.listModelApis.mockResolvedValue([{ ...publishedModelApi, publicationId: null }])
    api.listModelPools.mockResolvedValue([])
    api.listMcpServers.mockResolvedValue([])
    api.listCostCenters.mockResolvedValue([{ id: 'cc_general', name: 'General', code: 'general', limits: [] }])
    api.getCostCenterSettings.mockResolvedValue({ defaultCostCenterId: 'cc_general' })
    api.listMcpPublications.mockResolvedValue([])
    api.listAccessRequests.mockResolvedValue([])
    api.getRequestCounts.mockResolvedValue({ pendingResourceCount: 0, pendingCostCenterCount: 0, pendingCount: 0 })
    api.listCostCenterRequests.mockResolvedValue([])
    api.listCostCenterMembershipRequests.mockResolvedValue([])
    api.listCostCenterChangeRequests.mockResolvedValue([])
    api.getDirectoryObject.mockResolvedValue({ displayName: 'Fictional analyst', kind: 'user' })
    api.getCostCenter.mockResolvedValue(readyCostCenter)
    api.getCostCenterRequest.mockResolvedValue(costCenterCreationRequest)
    api.getCostCenterGroupCapabilities.mockResolvedValue({ available: false, canReadGroups: false, canCreateGroups: false })
    api.listPublications.mockResolvedValue([])
    api.resolveEntitlements.mockResolvedValue([])
    api.getGrantOverlaps.mockResolvedValue({ overlaps: [], membershipChecked: true, skipped: [] })
    api.createPublishPlan.mockResolvedValue(accessPlan)
    api.getPublication.mockResolvedValue(modelPublication)
    api.createEntitlement.mockResolvedValue({ ...entitlement, id: 'saved_grant' })
    api.updateEntitlement.mockResolvedValue(entitlement)
    api.approveAccessRequest.mockResolvedValue({ ...request, state: 'approved' })
    api.getApprovalRecommendations.mockResolvedValue([])
  })

  it('deep-links to membership review independently from resource and creation requests', async () => {
    const user = userEvent.setup()
    const membership = { ...costCenterMembershipRequest, id: costCenterCreationRequest.id }
    api.listCostCenterRequests.mockResolvedValue([costCenterCreationRequest])
    api.listCostCenterMembershipRequests.mockResolvedValue([membership])
    api.getCostCenterMembershipRequest.mockResolvedValue(membership)
    const { params } = renderPage(`/entitlements?tab=requests&selected=${membership.id}&requestKind=costCenterMembership`)
    const detail = await screen.findByRole('region', { name: 'Selected cost-center request' })
    expect(await within(detail).findByRole('heading', { name: 'Join Research' })).toBeVisible()
    await user.click(within(detail).getByRole('button', { name: 'Review membership request' }))
    expect(params().get('mode')).toBe('review')
    expect(params().get('requestKind')).toBe('costCenterMembership')
    expect(await screen.findByRole('heading', { name: 'Review membership request' })).toBeVisible()
    expect(api.approveAccessRequest).not.toHaveBeenCalled()
  })

  it('deep-links to a contact’s change request and keeps an unapplied one in Pending', async () => {
    const user = userEvent.setup()
    const change = { ...costCenterChangeRequest, state: 'approved', applyState: 'failed', applyError: 'Try again.', needsAdministratorAttention: true }
    api.listCostCenterChangeRequests.mockResolvedValue([change, { ...costCenterChangeRequest, id: 'finished', state: 'denied' }])
    api.getCostCenterChangeRequest.mockResolvedValue(change)
    const { params } = renderPage(`/entitlements?tab=requests&selected=${change.id}&requestKind=costCenterChange`)
    const list = await screen.findByRole('list', { name: 'Requests' })
    expect(await within(list).findByText('Cost-center change')).toBeVisible()
    expect(within(list).getByText('Action needed')).toBeVisible()
    expect(within(list).getAllByRole('listitem')).toHaveLength(1)
    await user.click(await screen.findByRole('button', { name: 'Finish applying this change' }))
    expect(params().get('requestKind')).toBe('costCenterChange')
    expect(await screen.findByRole('heading', { name: 'Apply an approved change' })).toBeVisible()
    expect(api.approveAccessRequest).not.toHaveBeenCalled()
  })

  it('retains approved membership requests with unknown outcomes in Pending for recovery', async () => {
    const membership = { ...costCenterMembershipRequest, state: 'approved', membershipState: 'unknown', operationId: 'recorded-operation' }
    api.listCostCenterMembershipRequests.mockResolvedValue([membership])
    api.getCostCenterMembershipRequest.mockResolvedValue(membership)
    renderPage(`/entitlements?tab=requests&selected=${membership.id}&requestKind=costCenterMembership`)
    const list = await screen.findByRole('list', { name: 'Requests' })
    expect(await within(list).findByText('Cost-center membership')).toBeVisible()
    expect(within(list).getByText('Action needed')).toBeVisible()
    expect(await screen.findByRole('button', { name: 'Resume recorded membership approval' })).toBeVisible()
  })

  it('keeps the list slim and moves limits, bindings, notes and actions into the selected detail', async () => {
    const user = userEvent.setup()
    renderPage()
    const list = await screen.findByRole('list', { name: 'Grants' })
    expect(within(list).queryByText('Not bound')).not.toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Entitlements' })).not.toBeInTheDocument()
    expect(screen.queryByText('Live data')).not.toBeInTheDocument()
    const detail = await selectGrant(user)
    expect(within(detail).getByText('Not bound')).toBeVisible()
    expect(within(detail).getByText('Engineering evaluation')).toBeVisible()
    expect(within(detail).getByText('Limits usage to 10,000 tokens per minute.')).toBeVisible()
    expect(within(detail).getByRole('button', { name: 'Edit grant' })).toBeVisible()
    expect(within(list).getByRole('button')).toHaveAttribute('aria-pressed', 'true')
  })

  it('selects grants through URLs and restores selection with browser Back and Forward', async () => {
    const user = userEvent.setup()
    api.listEntitlements.mockResolvedValue([entitlement, { ...directGrant, id: 'second' }])
    const { router, params } = renderPage('/entitlements?selected=entitlement_1&costCenter=cc_general&custom=keep')
    expect(await screen.findByText('Engineering evaluation')).toBeVisible()
    await selectGrant(user, 'Ada')
    expect(params().get('selected')).toBe('second')
    expect(params().get('custom')).toBe('keep')
    await act(() => router.navigate(-1))
    await waitFor(() => expect(params().get('selected')).toBe('entitlement_1'))
    await act(() => router.navigate(1))
    await waitFor(() => expect(params().get('selected')).toBe('second'))
    expect(params().get('costCenter')).toBe('cc_general')
  })

  it('clears cross-section selection atomically while preserving filters', async () => {
    const user = userEvent.setup()
    const { params } = renderPage('/entitlements?selected=entitlement_1&costCenter=cc_general&custom=keep')
    await user.click(screen.getByRole('button', { name: 'Requests' }))
    expect(params().get('tab')).toBe('requests')
    expect(params().has('selected')).toBe(false)
    expect(params().get('costCenter')).toBe('cc_general')
    expect(params().get('custom')).toBe('keep')
    expect(api.getGrantOverlaps).not.toHaveBeenCalled()
  })

  it('shows an honest missing grant state without selecting a different grant', async () => {
    renderPage('/entitlements?selected=deleted')
    expect(await screen.findByText('Grant unavailable')).toBeVisible()
    expect(screen.queryByText('Engineering evaluation')).not.toBeInTheDocument()
  })

  it('preserves URL environment and cost-center filters', async () => {
    const user = userEvent.setup()
    const { params } = renderPage('/entitlements?environment=production&costCenter=cc_general&custom=keep')
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Filter grants by environment' })).toHaveValue('production'))
    expect(api.listEntitlements).toHaveBeenCalledWith({ costCenter: 'cc_general' })
    await user.selectOptions(screen.getByRole('combobox', { name: 'Filter grants by environment' }), 'development')
    expect(params().get('environment')).toBe('development')
    expect(params().get('custom')).toBe('keep')
    expect(await screen.findByText('No grants match these filters')).toBeVisible()
  })

  it('keeps applied metadata distinct from pending desired intent', async () => {
    api.listEntitlements.mockResolvedValue([{ ...directGrant, runtime: { ...directGrant.runtime!, status: 'pending' } }])
    api.listPublications.mockResolvedValue([modelPublication])
    renderPage(`/entitlements?selected=${directGrant.id}`)
    expect(await screen.findByText('Desired: enabled')).toBeVisible()
    expect(screen.getByText('Saved, not applied')).toBeVisible()
    expect(screen.getByText('An earlier configuration was applied; saved changes are pending.')).toBeVisible()
    expect(screen.getByText('Last applied methods: Subscription key OR Entra token')).toBeVisible()
  })

  it.each(['applying', 'unknown'] as const)('locks grant editing, recovery and revocation while runtime is %s', async (status) => {
    const user = userEvent.setup()
    api.listEntitlements.mockResolvedValue([{ ...directGrant, runtime: { ...directGrant.runtime, publicationId: modelPublication.id, status } }])
    api.listPublications.mockResolvedValue([modelPublication])
    renderPage(`/entitlements?selected=${directGrant.id}`)
    const detail = await screen.findByRole('region', { name: 'Selected grant' })
    await waitFor(() => expect(within(detail).getByRole('button', { name: 'Edit grant' })).toBeDisabled())
    await menu(user, detail)
    expect(await screen.findByRole('menuitem', { name: 'Revoke' })).toHaveAttribute('aria-disabled', 'true')
    expect(api.updateEntitlement).not.toHaveBeenCalled()
  })

  it('revokes managed grants as disabled intent without deleting applied access', async () => {
    const user = userEvent.setup()
    api.listEntitlements.mockResolvedValue([directGrant])
    api.listPublications.mockResolvedValue([modelPublication])
    renderPage(`/entitlements?selected=${directGrant.id}`)
    const detail = await screen.findByRole('region', { name: 'Selected grant' })
    await within(detail).findByText('Desired: enabled')
    await menu(user, detail)
    await user.click(await screen.findByRole('menuitem', { name: 'Revoke' }))
    await waitFor(() => expect(api.updateEntitlement).toHaveBeenCalledWith(directGrant.id, { enabled: false }))
    expect(api.deleteEntitlement).not.toHaveBeenCalled()
    expect(await screen.findByText(/Managed revocation is pending/)).toBeVisible()
  })

  it('removes desired-only group grants without claiming runtime revocation', async () => {
    const user = userEvent.setup()
    renderPage('/entitlements?selected=entitlement_1')
    const detail = await screen.findByRole('region', { name: 'Selected grant' })
    await within(detail).findByText('Not bound')
    await menu(user, detail)
    await user.click(await screen.findByRole('menuitem', { name: 'Revoke' }))
    await waitFor(() => expect(api.deleteEntitlement).toHaveBeenCalledWith(entitlement.id))
    expect(await screen.findByText('Removed the desired-state grant. API Management is unchanged.')).toBeVisible()
  })

  it('opens Manage model in the settings section with its model selected', async () => {
    const user = userEvent.setup()
    api.listEntitlements.mockResolvedValue([directGrant])
    api.listPublications.mockResolvedValue([modelPublication])
    const { params } = renderPage(`/entitlements?selected=${directGrant.id}`)
    const detail = await screen.findByRole('region', { name: 'Selected grant' })
    await within(detail).findByText('Desired: enabled')
    await menu(user, detail)
    await user.click(await screen.findByRole('menuitem', { name: 'Manage model' }))
    expect(params().get('tab')).toBe('settings')
    expect(params().get('selected')).toBe(modelPublication.id)
    expect(await screen.findByRole('combobox', { name: 'Published model' })).toHaveValue(modelPublication.id)
  })

  it('excludes managed cost-center groups from unsupported legacy grant subjects', async () => {
    const user = userEvent.setup()
    api.listGroups.mockResolvedValue([
      { id: 'group_1', name: 'Engineering' },
      { id: 'managed-group', name: 'Cost center: Support', purpose: 'costCenter', costCenterId: 'cc-support' },
    ])
    renderPage()
    const newGrant = screen.getByRole('button', { name: 'New grant' })
    await waitFor(() => expect(newGrant).toBeEnabled())
    await user.click(newGrant)
    const editor = await screen.findByRole('region', { name: 'New grant' })
    expect(await within(editor).findByRole('option', { name: 'Engineering (MOSAIC group)' })).toBeVisible()
    expect(within(editor).queryByRole('option', { name: /Cost center: Support/ })).not.toBeInTheDocument()
    expect(api.createEntitlement).not.toHaveBeenCalled()
  })

  it('creates in the full workspace and returns with the saved grant selected, preserving filters', async () => {
    const user = userEvent.setup()
    api.createEntitlement.mockImplementation(async () => {
      const saved = { ...entitlement, id: 'saved_grant', subject: { kind: 'user', id: 'principal_1' } }
      api.listEntitlements.mockResolvedValue([saved])
      return saved
    })
    const { params } = renderPage('/entitlements?costCenter=cc_general&custom=keep')
    const newGrant = screen.getByRole('button', { name: 'New grant' })
    await waitFor(() => expect(newGrant).toBeEnabled())
    await user.click(newGrant)
    const editor = await screen.findByRole('region', { name: 'New grant' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await within(editor).findByRole('option', { name: 'Ada Lovelace (Person)' })
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Subject' }), { target: { value: 'principal_1' } })
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Resource' }), { target: { value: 'modelApi_1' } })
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Cost center' }), { target: { value: 'cc_general' } })
    await user.click(within(editor).getByRole('button', { name: 'Grant access' }))
    await waitFor(() => expect(params().get('selected')).toBe('saved_grant'))
    expect(params().has('mode')).toBe(false)
    expect(params().get('costCenter')).toBe('cc_general')
    expect(params().get('custom')).toBe('keep')
    expect(api.createEntitlement).toHaveBeenCalledWith(expect.objectContaining({ costCenterId: 'cc_general' }))
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('supports direct New grant links and protects drafts across section navigation', async () => {
    const user = userEvent.setup()
    const { params } = renderPage('/entitlements?mode=new&custom=keep')
    const editor = await screen.findByRole('region', { name: 'New grant' })
    await user.type(within(editor).getByRole('textbox', { name: 'Notes' }), 'Draft only')
    await user.click(screen.getByRole('button', { name: 'Requests' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    expect(params().get('mode')).toBe('new')
    await user.click(screen.getByRole('button', { name: 'Stay' }))
    expect(within(editor).getByRole('textbox', { name: 'Notes' })).toHaveValue('Draft only')
    await user.click(within(editor).getByRole('button', { name: 'Cancel' }))
    await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(params().has('mode')).toBe(false))
    expect(api.createEntitlement).not.toHaveBeenCalled()
    expect(params().get('custom')).toBe('keep')
  })

  it('edits limits and notes without changing immutable subject, resource or cost center', async () => {
    const user = userEvent.setup()
    const { params } = renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    expect(within(editor).getByRole('combobox', { name: 'Subject' })).toBeDisabled()
    expect(within(editor).getByRole('combobox', { name: 'Resource' })).toBeDisabled()
    expect(within(editor).getByRole('combobox', { name: 'Cost center' })).toBeDisabled()
    await user.clear(within(editor).getByRole('textbox', { name: 'Notes' }))
    await user.type(within(editor).getByRole('textbox', { name: 'Notes' }), 'Updated notes')
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    await waitFor(() => expect(api.updateEntitlement).toHaveBeenCalledWith(entitlement.id, expect.objectContaining({ notes: 'Updated notes' })))
    await waitFor(() => expect(params().has('mode')).toBe(false))
    expect(params().get('selected')).toBe(entitlement.id)
  })

  it('keeps failed grant saves in the workspace without promising applied access', async () => {
    const user = userEvent.setup()
    api.updateEntitlement.mockRejectedValue(new Error('Grant save failed'))
    renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    expect(await within(editor).findByText('Grant save failed')).toBeVisible()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('retains existing call rates and call quotas on a notes-only edit', async () => {
    const user = userEvent.setup()
    const enforcement = { requests: { calls: 30, renewalPeriodSeconds: 60, callQuota: 500, callQuotaPeriod: 'Monthly' as const, counterKeyExpression: GOVERNED_COUNTER_KEY } }
    api.listEntitlements.mockResolvedValue([{ ...entitlement, enforcement }])
    renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    expect(within(editor).getByRole('spinbutton', { name: 'Calls' })).toHaveValue(30)
    expect(within(editor).getByRole('spinbutton', { name: 'Call quota' })).toHaveValue(500)
    await user.type(within(editor).getByRole('textbox', { name: 'Notes' }), ' added')
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    await waitFor(() => expect(api.updateEntitlement).toHaveBeenCalledWith(entitlement.id, { notes: 'Engineering evaluation added' }))
  })

  it('edits the quota and period without resetting the rate or saved policy metadata', async () => {
    const user = userEvent.setup()
    const enforcement = {
      tokens: { ...entitlement.enforcement!.tokens!, estimatePromptTokens: false },
      requests: { calls: 30, renewalPeriodSeconds: 60, callQuota: 500, callQuotaPeriod: 'Monthly' as const, counterKeyExpression: '@("retained-call-counter")' },
    }
    api.listEntitlements.mockResolvedValue([{ ...entitlement, enforcement }])
    renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    const summary = within(editor).getByRole('complementary', { name: 'Decision summary' })
    expect(within(summary).getByText('Before: Saved explicit limits')).toBeVisible()
    await user.clear(within(editor).getByRole('spinbutton', { name: 'Call quota' }))
    await user.type(within(editor).getByRole('spinbutton', { name: 'Call quota' }), '1000')
    await user.selectOptions(within(editor).getByRole('combobox', { name: 'Call quota period' }), 'Weekly')
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    await waitFor(() => expect(api.updateEntitlement).toHaveBeenCalledWith(entitlement.id, {
      notes: entitlement.notes,
      enforcement: { ...enforcement, requests: { ...enforcement.requests, callQuota: 1000, callQuotaPeriod: 'Weekly' } },
    }))
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('clears only the quota and preserves an untouched legacy rate window', async () => {
    const user = userEvent.setup()
    const enforcement = { requests: { calls: 30, renewalPeriodSeconds: 900, callQuota: 500, callQuotaPeriod: 'Monthly' as const, counterKeyExpression: GOVERNED_COUNTER_KEY } }
    api.listEntitlements.mockResolvedValue([{ ...entitlement, enforcement }])
    renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    await user.click(within(editor).getByRole('button', { name: 'Remove call quota' }))
    expect(within(editor).getByRole('combobox', { name: 'Call quota period' })).toBeDisabled()
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    await waitFor(() => expect(api.updateEntitlement).toHaveBeenCalledWith(entitlement.id, {
      notes: entitlement.notes,
      enforcement: { requests: { counterKeyExpression: GOVERNED_COUNTER_KEY, calls: 30, renewalPeriodSeconds: 900 } },
    }))
  })

  it('retains quota and period after a failed save and never puts the draft in a URL', async () => {
    const user = userEvent.setup()
    api.updateEntitlement.mockRejectedValue(new Error('Quota save failed'))
    const { params } = renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    await user.type(within(editor).getByRole('spinbutton', { name: 'Call quota' }), '1000')
    await user.selectOptions(within(editor).getByRole('combobox', { name: 'Call quota period' }), 'Weekly')
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    expect(await within(editor).findByText('Quota save failed')).toBeVisible()
    expect(within(editor).getByRole('spinbutton', { name: 'Call quota' })).toHaveValue(1000)
    expect(within(editor).getByRole('combobox', { name: 'Call quota period' })).toHaveValue('Weekly')
    expect(params().toString()).not.toMatch(/1000|Weekly/)
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('keeps imported-only direct grants desired-only', async () => {
    api.listEntitlements.mockResolvedValue([{ ...directGrant, runtime: null, binding: null }])
    renderPage(`/entitlements?selected=${directGrant.id}`)
    expect(await screen.findByText('No runtime orchestration. APIM is unchanged by this grant.')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Manage model' })).not.toBeInTheDocument()
  })

  it('uses the captured null enforcement baseline after a concurrent refetch and omits metadata-only enforcement', async () => {
    const user = userEvent.setup()
    const initial = { ...entitlement, enforcement: null }
    api.listEntitlements.mockResolvedValue([initial])
    const { queryClient } = renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    await waitFor(() => expect(within(editor).getByRole('spinbutton', { name: 'Call quota' })).toHaveValue(null))
    await act(() => queryClient.setQueryData(['entitlements', { costCenter: 'all' }], [{
      ...initial,
      enforcement: { requests: { counterKeyExpression: GOVERNED_COUNTER_KEY, calls: 30, renewalPeriodSeconds: 900, callQuota: 500, callQuotaPeriod: 'Monthly' } },
    }]))
    const summary = within(editor).getByRole('complementary', { name: 'Decision summary' })
    expect(within(summary).queryByText('Before: Saved explicit limits')).not.toBeInTheDocument()
    expect(within(editor).getByRole('spinbutton', { name: 'Call quota' })).toHaveValue(null)
    await user.type(within(editor).getByRole('textbox', { name: 'Notes' }), ' reviewed')
    await user.click(within(editor).getByRole('button', { name: 'Save grant' }))
    await waitFor(() => expect(api.updateEntitlement).toHaveBeenCalledWith(entitlement.id, { notes: 'Engineering evaluation reviewed' }))
  })

  it.each(['product', 'modelDeployment'] as const)('makes no managed-apply claim while editing desired-only %s grants', async kind => {
    api.listEntitlements.mockResolvedValue([{ ...entitlement, resource: { kind, id: 'observed-resource', scopeId: 'gateway_1' } }])
    renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    const summary = within(editor).getByRole('complementary', { name: 'Decision summary' })
    expect(within(summary).getByText('Saving records desired state only. No managed gateway plan is generated for this resource.')).toBeVisible()
    expect(within(summary).queryByText(/affected gateway plan/)).not.toBeInTheDocument()
  })

  it('refuses half-filled call limits in the grant workspace', async () => {
    const user = userEvent.setup()
    renderPage('/entitlements?selected=entitlement_1&mode=edit')
    const editor = await screen.findByRole('region', { name: 'Edit grant' })
    await user.type(within(editor).getByRole('spinbutton', { name: 'Calls' }), '30')
    await user.clear(within(editor).getByRole('spinbutton', { name: 'Per how many seconds' }))
    expect(within(editor).getByRole('button', { name: 'Save grant' })).toBeDisabled()
    expect(api.updateEntitlement).not.toHaveBeenCalled()
  })

  it('clears hidden token limits when choosing MCP and sends only call limits', async () => {
    const user = userEvent.setup()
    api.listMcpServers.mockResolvedValue([{ id: 'mcp_1', displayName: 'Docs search' }])
    renderPage('/entitlements?mode=new')
    const editor = await screen.findByRole('region', { name: 'New grant' })
    await within(editor).findByRole('option', { name: 'Docs search (MCP server)' })
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Subject' }), { target: { value: 'principal_1' } })
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Resource' }), { target: { value: 'modelApi_1' } })
    await user.type(within(editor).getByRole('spinbutton', { name: 'Tokens per minute' }), '1000')
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Resource' }), { target: { value: 'mcp_1' } })
    expect(within(editor).queryByRole('spinbutton', { name: 'Tokens per minute' })).not.toBeInTheDocument()
    await user.type(within(editor).getByRole('spinbutton', { name: 'Calls' }), '30')
    await user.click(within(editor).getByRole('button', { name: 'Grant access' }))
    await waitFor(() => expect(api.createEntitlement).toHaveBeenCalledWith(expect.objectContaining({
      resource: { kind: 'mcpServer', id: 'mcp_1' },
      enforcement: { requests: { calls: 30, renewalPeriodSeconds: 60, counterKeyExpression: '@(context.Subscription?.Key)' } },
    })))
  })

  it('preserves pool-model scope and the shared safeguard', async () => {
    const user = userEvent.setup()
    api.listModelPools.mockResolvedValue([anthropicPool])
    renderPage('/entitlements?mode=new')
    const editor = await screen.findByRole('region', { name: 'New grant' })
    const option = await within(editor).findByRole('option', { name: /Claude Opus 4.5 in Anthropic Claude/ })
    fireEvent.change(within(editor).getByRole('combobox', { name: 'Subject' }), { target: { value: 'principal_1' } })
    await user.selectOptions(within(editor).getByRole('combobox', { name: 'Resource' }), option)
    expect(within(editor).getByText(/shared token limit still applies/)).toBeVisible()
    await user.click(within(editor).getByRole('button', { name: 'Grant access' }))
    await waitFor(() => expect(api.createEntitlement).toHaveBeenCalledWith(expect.objectContaining({
      resource: { kind: 'poolModel', id: anthropicPool.models[0].id, scopeId: anthropicPool.id },
    })))
  })

  it('selects the EXACT notification request, not the first request in the queue', async () => {
    api.listAccessRequests.mockResolvedValue([{ ...request, id: 'first', justification: 'Wrong request' }, { ...request, id: 'notification-target', justification: 'Exact requested review' }])
    const { params } = renderPage('/entitlements?tab=requests&selected=notification-target&custom=keep')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByText('Exact requested review')).toBeVisible()
    await openTechnicalDetails(userEvent.setup(), detail)
    expect(within(detail).getByText('notification-target')).toBeVisible()
    expect(within(detail).queryByText('Wrong request')).not.toBeInTheDocument()
    expect(params().get('selected')).toBe('notification-target')
    expect(params().get('custom')).toBe('keep')
  })

  it('resolves an exact decided request outside the pending filter and keeps decisions final', async () => {
    api.listAccessRequests.mockImplementation(async (state?: string) => state === 'pending' ? [] : [{ ...request, state: 'approved', decisionNote: 'Already decided' }])
    renderPage('/entitlements?tab=requests&selected=request_1')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByText('Note: Already decided')).toBeVisible()
    expect(within(detail).queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    expect(within(detail).queryByRole('button', { name: 'Deny' })).not.toBeInTheDocument()
    expect(api.listAccessRequests).toHaveBeenCalledWith()
  })

  it('combines both request kinds and keeps equal raw IDs distinct in selection and deep links', async () => {
    const user = userEvent.setup()
    const centerRequest = { ...costCenterCreationRequest, id: request.id, requesterObjectId: request.requesterObjectId }
    api.listAccessRequests.mockResolvedValue([request])
    api.listCostCenterRequests.mockResolvedValue([centerRequest])
    api.getCostCenterRequest.mockResolvedValue(centerRequest)
    api.getRequestCounts.mockResolvedValue({ pendingResourceCount: 1, pendingCostCenterCount: 1, pendingCount: 2 })
    const { params } = renderPage('/entitlements?tab=requests&custom=keep')
    const list = await screen.findByRole('list', { name: 'Requests' })
    await waitFor(() => expect(within(list).getAllByRole('button')).toHaveLength(2))
    expect(await screen.findByText('2 pending requests')).toBeVisible()
    await user.click(within(list).getByRole('button', { name: /Research Cost-center creation/ }))
    const center = await screen.findByRole('region', { name: 'Selected cost-center request' })
    expect(await within(center).findByText(costCenterCreationRequest.justification)).toBeVisible()
    expect(params().get('selected')).toBe(request.id)
    expect(params().get('requestKind')).toBe('costCenter')
    expect(params().get('custom')).toBe('keep')
    expect(within(center).queryByText('Chat completions')).not.toBeInTheDocument()
    await user.click(within(list).getByRole('button', { name: /Chat completions .*Resource access/ }))
    const resource = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(resource).findByText('Support bot evaluation')).toBeVisible()
    expect(params().has('requestKind')).toBe(false)
    expect(params().get('selected')).toBe(request.id)
  })

  it('loads the exact decided cost-center request outside the pending filter and exposes its partial outcome', async () => {
    const partial: AdminCostCenterRequest = {
      ...costCenterCreationRequest, state: 'approved', setupState: 'setupRequired', needsAdministratorAttention: true,
      preparationError: 'Directory write consent missing',
      costCenter: { id: readyCostCenter.id, name: readyCostCenter.name, code: readyCostCenter.code },
      requesterMembershipState: 'unknown',
    }
    api.getCostCenterRequest.mockResolvedValue(partial)
    const { params } = renderPage(`/entitlements?tab=requests&selected=${partial.id}&requestKind=costCenter`)
    const detail = await screen.findByRole('region', { name: 'Selected cost-center request' })
    expect(await within(detail).findByText(/Approval is saved, but setup is incomplete/)).toBeVisible()
    expect(within(detail).getByText(/Do not repeat requester enrollment/)).toBeVisible()
    expect(within(detail).getByRole('link', { name: 'Open saved center: Research' })).toHaveAttribute('href', `/cost-centers/${readyCostCenter.id}`)
    expect(api.getCostCenterRequest).toHaveBeenCalledWith(partial.id)
    expect(api.listCostCenterRequests).toHaveBeenCalledWith('pending')
    expect(params().get('requestStatus')).toBeNull()
    expect(api.approveAccessRequest).not.toHaveBeenCalled()
  })

  it('uses shared full-workspace review and returns to a partial approval without claiming ready or creating grants', async () => {
    const user = userEvent.setup()
    api.listCostCenterRequests.mockResolvedValue([costCenterCreationRequest])
    api.approveCostCenterRequest.mockImplementation(async (_id, reviewed) => {
      const partial: AdminCostCenterRequest = {
        ...costCenterCreationRequest, state: 'approved', setupState: 'setupRequired', needsAdministratorAttention: true,
        approval: { ...reviewed, costCenterId: readyCostCenter.id, decidedByObjectId: 'admin', startedAt: '2026-11-02T10:00:00Z' },
        costCenter: { id: readyCostCenter.id, name: readyCostCenter.name, code: readyCostCenter.code },
      }
      api.listCostCenterRequests.mockResolvedValue([])
      api.getCostCenterRequest.mockResolvedValue(partial)
      return partial
    })
    const { params, queryClient } = renderPage(`/entitlements?tab=requests&selected=${costCenterCreationRequest.id}&requestKind=costCenter&mode=review`)
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const editor = await screen.findByRole('region', { name: 'Review cost-center request' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(within(editor).getByRole('checkbox', { name: 'Add requester to the Entra group' })).not.toBeChecked()
    await user.click(within(editor).getByRole('button', { name: 'Approve cost-center request' }))
    const detail = await screen.findByRole('region', { name: 'Selected cost-center request' })
    expect(await within(detail).findByText(/Approval is saved, but setup is incomplete/)).toBeVisible()
    expect(params().has('mode')).toBe(false)
    expect(api.approveCostCenterRequest).toHaveBeenCalledWith(costCenterCreationRequest.id, expect.objectContaining({ addRequester: false }))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['request-counts'] })
    expect(api.createEntitlement).not.toHaveBeenCalled()
    expect(api.approveAccessRequest).not.toHaveBeenCalled()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
    await user.click(within(detail).getByRole('button', { name: 'Resume recorded approval' }))
    const resumed = await screen.findByRole('region', { name: 'Resume cost-center approval' })
    expect(within(resumed).getByLabelText('Name')).toBeDisabled()
  })

  it('shows an inaccessible exact cost-center request instead of selecting a resource with the same ID', async () => {
    api.listAccessRequests.mockResolvedValue([request])
    api.getCostCenterRequest.mockRejectedValue(new ApiError('Cost-center request is inaccessible', 404))
    renderPage(`/entitlements?tab=requests&selected=${request.id}&requestKind=costCenter`)
    expect(await screen.findByText('Cost-center request is inaccessible')).toBeVisible()
    expect(screen.queryByText('Support bot evaluation')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry selected request' })).toBeVisible()
  })

  it('preserves the reviewed approval through a failed authoritative refresh and resumes only its recorded configuration', async () => {
    const user = userEvent.setup()
    const approval = {
      costCenter: { name: 'Research', code: 'research', description: 'Fictional research center', owners: [], keysAllowed: true, resourceAccess: [] },
      addRequester: true, note: null,
    }
    const reserved: AdminCostCenterRequest = {
      ...costCenterCreationRequest,
      approval: { ...approval, costCenterId: readyCostCenter.id, decidedByObjectId: 'admin', startedAt: '2026-11-02T10:00:00Z' },
    }
    api.listCostCenterRequests.mockResolvedValue([costCenterCreationRequest])
    api.getCostCenterRequest.mockResolvedValueOnce(costCenterCreationRequest)
      .mockRejectedValueOnce(new Error('Recorded request temporarily unavailable')).mockResolvedValue(reserved)
    api.approveCostCenterRequest.mockRejectedValueOnce(new Error('Approval response lost')).mockResolvedValueOnce(reserved)
    renderPage(`/entitlements?tab=requests&selected=${costCenterCreationRequest.id}&requestKind=costCenter&mode=review`)
    const editor = await screen.findByRole('region', { name: 'Review cost-center request' })
    await user.click(within(editor).getByRole('checkbox', { name: 'Add requester to the Entra group' }))
    await user.click(within(editor).getByRole('button', { name: 'Approve cost-center request' }))
    expect(await screen.findByText('Recorded request temporarily unavailable')).toBeVisible()
    const locked = screen.getByRole('region', { name: 'Resume cost-center approval' })
    expect(within(locked).getByLabelText('Name')).toBeDisabled()
    expect(within(locked).getByRole('button', { name: 'Resume unchanged approval' })).toBeDisabled()
    await user.click(within(locked).getByRole('button', { name: 'Refresh recorded request' }))
    await waitFor(() => expect(within(locked).getByRole('button', { name: 'Resume unchanged approval' })).toBeEnabled())
    await user.click(within(locked).getByRole('button', { name: 'Resume unchanged approval' }))
    await waitFor(() => expect(api.approveCostCenterRequest).toHaveBeenCalledTimes(2))
    expect(api.approveCostCenterRequest.mock.calls[0]).toEqual([costCenterCreationRequest.id, approval])
    expect(api.approveCostCenterRequest.mock.calls[1]).toEqual(api.approveCostCenterRequest.mock.calls[0])
  })

  it.each(['', '&mode=edit'])('protects managed Automatic group grants from ordinary editing and revocation%s', async (mode) => {
    api.listEntitlements.mockResolvedValue([{ ...directGrant, managedBy: 'costCenterAutomatic', costCenterId: readyCostCenter.id }])
    renderPage(`/entitlements?selected=${directGrant.id}${mode}`)
    const detail = await screen.findByRole('region', { name: 'Selected grant' })
    expect(await within(detail).findByText(/managed by the cost center's exact Automatic resource configuration/)).toBeVisible()
    expect(within(detail).getByRole('link', { name: 'Manage automatic access in cost center' })).toHaveAttribute('href', `/cost-centers/${readyCostCenter.id}?tab=access`)
    expect(within(detail).queryByRole('button', { name: 'Edit grant' })).not.toBeInTheDocument()
    expect(within(detail).queryByRole('button', { name: /^More actions/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Edit grant' })).not.toBeInTheDocument()
    expect(api.updateEntitlement).not.toHaveBeenCalled()
    expect(api.deleteEntitlement).not.toHaveBeenCalled()
  })

  it('reports an inaccessible exact request rather than silently selecting another request', async () => {
    api.listAccessRequests.mockResolvedValue([request])
    renderPage('/entitlements?tab=requests&selected=missing')
    expect(await screen.findByText('Request unavailable')).toBeVisible()
    expect(screen.queryByText('Support bot evaluation')).not.toBeInTheDocument()
  })

  it('opens substantive approval in the workspace and saves only grant intent', async () => {
    const user = userEvent.setup()
    api.listAccessRequests.mockResolvedValue([request])
    api.listPublications.mockResolvedValue([modelPublication])
    const { params, queryClient } = renderPage('/entitlements?tab=requests&selected=request_1&custom=keep')
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const editor = await openApproval(user)
    expect(params().get('mode')).toBe('review')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(within(editor).getByRole('spinbutton', { name: 'Tokens per minute' })).toHaveValue(12000)
    await user.click(within(editor).getByRole('button', { name: 'Approve and create grant' }))
    await waitFor(() => expect(api.approveAccessRequest).toHaveBeenCalledWith(request.id, expect.objectContaining({
      enforcement: { tokens: { counterKeyExpression: GOVERNED_COUNTER_KEY, tokensPerMinute: 12000, estimatePromptTokens: true } },
    })))
    await waitFor(() => expect(params().has('mode')).toBe(false))
    expect(params().get('selected')).toBe(request.id)
    expect(params().get('custom')).toBe('keep')
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['access-requests'] })
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
    expect(await screen.findByText(/API Management is unchanged; review and apply/)).toBeVisible()
  })

  it('reconstructs a directly linked approval workspace and preserves approval finality', async () => {
    api.listAccessRequests.mockResolvedValue([{ ...request, state: 'denied' }])
    renderPage('/entitlements?tab=requests&selected=request_1&mode=review')
    const editor = await screen.findByRole('region', { name: 'Approve access request' })
    expect(within(editor).getByRole('button', { name: 'Approve and create grant' })).toBeDisabled()
    expect(api.approveAccessRequest).not.toHaveBeenCalled()
  })

  it('keeps a rejected approval open with its real error', async () => {
    const user = userEvent.setup()
    api.listAccessRequests.mockResolvedValue([request])
    api.approveAccessRequest.mockRejectedValue(new ApiError('This request has already been decided.', 409))
    renderPage('/entitlements?tab=requests&selected=request_1')
    const editor = await openApproval(user)
    await user.click(within(editor).getByRole('button', { name: 'Approve and create grant' }))
    expect(await within(editor).findByText('This request has already been decided.')).toBeVisible()
    expect(editor).toBeVisible()
    expect(screen.queryByText(/Approved the request and created/)).not.toBeInTheDocument()
  })

  it('resolves requester names case-insensitively but retains the exact object ID in details', async () => {
    api.listAccessRequests.mockResolvedValue([request])
    renderPage('/entitlements?tab=requests&selected=request_1')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByRole('heading', { name: /^Ada Lovelace asked for / })).toBeVisible()
    await openTechnicalDetails(userEvent.setup(), detail)
    expect(within(detail).getByText('USER-OBJECT-1')).toBeVisible()
  })

  it('uses token identity in the queue, selected C detail, approval and outcome without posting display fields', async () => {
    const user = userEvent.setup()
    api.listPrincipals.mockResolvedValue([])
    api.listAccessRequests.mockResolvedValue([{ ...request, requesterPrincipalId: 'removed-principal', requesterName: 'Jordan Rowan', requesterUsername: 'jordan@example.invalid' }])
    renderPage('/entitlements?tab=requests&selected=request_1')
    const list = await screen.findByRole('list', { name: 'Requests' })
    expect(await within(list).findByText('Jordan Rowan')).toBeVisible()
    expect(within(list).getByText('jordan@example.invalid')).toBeVisible()
    const detail = screen.getByRole('region', { name: 'Selected access request' })
    await openTechnicalDetails(user, detail)
    expect(within(detail).getByText('Label for new registration')).toBeVisible()
    const snapshot = within(detail).getByRole('region', { name: 'Sign-in identity at request time' })
    expect(within(snapshot).getByText('Jordan Rowan')).toBeVisible()
    expect(within(snapshot).getByText('USER-OBJECT-1')).toBeVisible()
    expect(api.getDirectoryObject).not.toHaveBeenCalled()
    const editor = await openApproval(user)
    expect(within(editor).getByText('Label for new registration')).toBeVisible()
    await user.click(within(editor).getByRole('button', { name: 'Approve and create grant' }))
    await waitFor(() => expect(api.approveAccessRequest).toHaveBeenCalledOnce())
    const [id, body] = api.approveAccessRequest.mock.calls[0]
    expect(id).toBe(request.id)
    expect(body).not.toHaveProperty('requesterName')
    expect(body).not.toHaveProperty('requesterUsername')
    expect(body).not.toHaveProperty('requesterObjectId')
    expect(await screen.findByText(/registered Jordan Rowan as a user principal/)).toBeVisible()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('keeps the current registered label distinct from a different request-time name', async () => {
    api.listAccessRequests.mockResolvedValue([{ ...request, requesterName: 'Jordan Rowan', requesterUsername: 'jordan@example.invalid' }])
    renderPage('/entitlements?tab=requests&selected=request_1')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByRole('heading', { name: /^Ada Lovelace asked for / })).toBeVisible()
    // A different sign-in name is visible before anything is opened.
    expect(within(detail).getByText('jordan@example.invalid')).toBeVisible()
    await openTechnicalDetails(userEvent.setup(), detail)
    expect(within(detail).getByText('MOSAIC label')).toBeVisible()
    const snapshot = within(detail).getByRole('region', { name: 'Sign-in identity at request time' })
    expect(within(snapshot).getByText('Jordan Rowan')).toBeVisible()
    expect(within(snapshot).getByText('jordan@example.invalid')).toBeVisible()
    expect(within(detail).queryByText('Label for new registration')).not.toBeInTheDocument()
    expect(api.getDirectoryObject).not.toHaveBeenCalled()
  })

  it('keeps registration unknown while the registry loads, then shows the confirmed current label', async () => {
    let resolvePrincipals!: (principals: Principal[]) => void
    api.listPrincipals.mockReturnValue(new Promise<Principal[]>((resolve) => { resolvePrincipals = resolve }))
    api.listAccessRequests.mockResolvedValue([{ ...request, requesterPrincipalId: 'known-principal', requesterName: 'Jordan Rowan', requesterUsername: 'jordan@example.invalid' }])
    renderPage('/entitlements?tab=requests&selected=request_1')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    await openTechnicalDetails(userEvent.setup(), detail)
    expect(await within(detail).findByText('Checking MOSAIC registration...')).toBeVisible()
    expect(within(detail).queryByText('Label for new registration')).not.toBeInTheDocument()
    expect(within(detail).queryByText(/Not registered in MOSAIC/)).not.toBeInTheDocument()
    const snapshot = within(detail).getByRole('region', { name: 'Sign-in identity at request time' })
    expect(within(snapshot).getByText('Jordan Rowan')).toBeVisible()
    expect(within(snapshot).getByText('jordan@example.invalid')).toBeVisible()
    expect(within(snapshot).getByText(request.requesterObjectId)).toBeVisible()
    expect(within(detail).getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(api.getDirectoryObject).not.toHaveBeenCalled()
    await act(async () => resolvePrincipals([{
      id: 'known-principal', tenantId: request.tenantId, objectId: request.requesterObjectId.toLowerCase(),
      label: 'Current administrator label', kind: 'user', createdAt: request.createdAt, updatedAt: request.updatedAt,
    }]))
    expect(await within(detail).findByText('Current administrator label')).toBeVisible()
    expect(within(detail).getByText('MOSAIC label')).toBeVisible()
    expect(within(detail).queryByText('Checking MOSAIC registration...')).not.toBeInTheDocument()
    expect(within(detail).queryByText('Label for new registration')).not.toBeInTheDocument()
    await waitFor(() => expect(within(detail).getByRole('button', { name: 'Approve' })).toBeEnabled())
  })

  it.each([null, 'known-principal'])('does not infer registration from a stored principal reference when the registry fails: %s', async (requesterPrincipalId) => {
    api.listPrincipals.mockRejectedValue(new Error('Registry unavailable'))
    api.listAccessRequests.mockResolvedValue([{ ...request, requesterPrincipalId, requesterName: 'Jordan Rowan', requesterUsername: 'jordan@example.invalid' }])
    renderPage('/entitlements?tab=requests&selected=request_1')
    expect(await screen.findByText('Registry unavailable')).toBeVisible()
    const detail = screen.getByRole('region', { name: 'Selected access request' })
    await openTechnicalDetails(userEvent.setup(), detail)
    expect(within(detail).getByText('MOSAIC registration status unavailable.')).toBeVisible()
    expect(within(detail).queryByText('Label for new registration')).not.toBeInTheDocument()
    expect(within(detail).queryByText(/Not registered in MOSAIC/)).not.toBeInTheDocument()
    const snapshot = within(detail).getByRole('region', { name: 'Sign-in identity at request time' })
    expect(within(snapshot).getByText('Jordan Rowan')).toBeVisible()
    expect(within(snapshot).getByText('jordan@example.invalid')).toBeVisible()
    expect(within(detail).getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(api.getDirectoryObject).not.toHaveBeenCalled()
  })

  it.each(['detail', 'single review', 'bulk review'])('discards cached registry evidence after a failed refetch in %s', async (view) => {
    const user = userEvent.setup()
    api.listPrincipals.mockResolvedValueOnce([]).mockRejectedValue(new Error('Registry refetch failed'))
    const requested: AccessRequest = {
      ...request, requesterName: 'Jordan Rowan', requesterUsername: 'jordan@example.invalid',
      resourceSnapshot: { displayName: 'Fictional model', gatewayId: null, gatewayName: null },
    }
    api.listAccessRequests.mockResolvedValue([requested])
    const preview: ApprovalPreview = {
      request: requested, blockers: [], revision: { contextRevision: 'request-context' },
      production: false, mutationLocked: false, limitsSource: 'unrestricted',
      requiresPlanApply: true, effectiveEnforcement: null, currentEnvironment: null,
    }
    api.previewBulkApprovals.mockResolvedValue({ items: [preview], unavailable: [] })
    const { queryClient } = renderPage('/entitlements?tab=requests&selected=request_1')
    let detail = await screen.findByRole('region', { name: 'Selected access request' })
    await openTechnicalDetails(user, detail)
    expect(await within(detail).findByText('Label for new registration')).toBeVisible()
    if (view === 'single review') {
      detail = await openApproval(user)
      expect(within(detail).getByText('Label for new registration')).toBeVisible()
    } else if (view === 'bulk review') {
      await user.click(screen.getByRole('button', { name: 'Bulk resource approval review' }))
      await user.click(await screen.findByRole('checkbox', { name: 'Jordan Rowan · Fictional model' }))
      await user.click(screen.getByRole('button', { name: 'Review 1 requests' }))
      detail = await screen.findByRole('region', { name: 'Review bulk approvals' })
      expect(await within(detail).findByText('Label for new registration')).toBeVisible()
    }
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: ['principals'], exact: true })
    })
    expect(queryClient.getQueryState(['principals'])?.status).toBe('error')
    expect(queryClient.getQueryData(['principals'])).toEqual([])
    expect(await within(detail).findByText('MOSAIC registration status unavailable.')).toBeVisible()
    expect(within(detail).queryByText('Label for new registration')).not.toBeInTheDocument()
    expect(within(detail).queryByText(/Not registered in MOSAIC/)).not.toBeInTheDocument()
    const snapshot = within(detail).getByRole('region', { name: 'Sign-in identity at request time' })
    expect(within(snapshot).getByText('Jordan Rowan')).toBeVisible()
    expect(within(snapshot).getByText('jordan@example.invalid')).toBeVisible()
    if (view === 'detail') {
      expect(screen.getByText('Registry refetch failed')).toBeVisible()
      expect(within(detail).getByRole('button', { name: 'Approve' })).toBeDisabled()
    }
    expect(api.getDirectoryObject).not.toHaveBeenCalled()
    expect(api.approveAccessRequest).not.toHaveBeenCalled()
  })

  it('does not fabricate requester names when principals fail', async () => {
    api.listPrincipals.mockRejectedValue(new Error('Directory unavailable'))
    api.getDirectoryObject.mockRejectedValue(new Error('Directory unavailable'))
    api.listAccessRequests.mockResolvedValue([request])
    renderPage('/entitlements?tab=requests&selected=request_1')
    expect(await screen.findByText('Directory unavailable')).toBeVisible()
    const detail = screen.getByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByRole('heading', { name: /^Someone whose name is unavailable asked for / })).toBeVisible()
    await openTechnicalDetails(userEvent.setup(), detail)
    expect(within(detail).getByText('USER-OBJECT-1')).toBeVisible()
    expect(within(detail).getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(within(screen.getByRole('list', { name: 'Requests' })).getByText('Requester name unavailable')).toBeVisible()
  })

  it('says a policy decided, names it, and shows only the answers it checked', async () => {
    const user = userEvent.setup()
    const choice = (id: string, label: string) => ({ id, kind: 'singleChoice' as const, label, helpText: null, required: true, maxLength: null, options: [{ id: 'ok', label: `${label} OK` }, { id: 'no', label: 'No' }] })
    const decided = {
      ...request, state: 'approved' as const, decidedAt: request.createdAt, decidedByObjectId: 'system:approval-policies', grantedEntitlementId: 'grant',
      requestFormSummary: { revision: 3, questionCount: 2, answerCount: 2 },
      approvalProvenance: { origin: 'policy' as const, policyId: 'policy', policyRevision: 2, policyName: 'Synthetic data' },
    }
    api.listAccessRequests.mockResolvedValue([decided])
    api.getAccessRequest.mockResolvedValue({
      ...decided,
      recordedForm: { formatVersion: 1, revision: 3, questions: [{ ...choice('data', 'Data class'), helpText: 'Fictional data only.' }, choice('region', 'Region')], answers: [{ questionId: 'data', value: 'ok' }, { questionId: 'region', value: 'ok' }] },
      approvalProvenance: { ...decided.approvalProvenance, answerEvidence: { formRevision: 3, conditions: [{ questionId: 'data', operator: 'oneOf', optionIds: ['ok'] }] } },
    })
    renderPage('/entitlements?tab=requests&selected=request_1&requestStatus=approved')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByText('Approved automatically')).toBeVisible()
    expect(within(detail).getByText('Synthetic data')).toBeVisible()
    expect(within(detail).getByText(/No person reviewed it/)).toBeVisible()
    const checked = await within(detail).findByRole('region', { name: 'Answers the policy checked' })
    expect(await within(checked).findByText('Data class OK')).toBeVisible()
    expect(within(checked).getByText('The policy accepts: Data class OK')).toBeVisible()
    expect(within(checked).getByText('The form said: Fictional data only.')).toBeVisible()
    expect(within(detail).queryByText('Region OK')).not.toBeInTheDocument()
    expect(within(detail).queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    await user.click(within(detail).getByRole('button', { name: 'Other answers (1)' }))
    expect(within(detail).getByText('Region OK')).toBeVisible()
    await openTechnicalDetails(user, detail)
    expect(within(detail).getByText('system:approval-policies')).toBeVisible()
  })

  it('loads the checks a policy relied on when an open request is approved in the background', async () => {
    const waiting = { ...request, requestFormSummary: { revision: 3, questionCount: 1, answerCount: 1 } }
    const recordedForm = {
      formatVersion: 1, revision: 3, answers: [{ questionId: 'data', value: 'ok' }],
      questions: [{ id: 'data', kind: 'singleChoice', label: 'Data class', helpText: null, required: true, maxLength: null, options: [{ id: 'ok', label: 'Public' }] }],
    }
    api.listAccessRequests.mockResolvedValue([waiting])
    api.getAccessRequest.mockResolvedValue({ ...waiting, recordedForm })
    const { queryClient } = renderPage('/entitlements?tab=requests&selected=request_1&requestStatus=all')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    expect(await within(detail).findByRole('region', { name: 'Their answers' })).toBeVisible()
    await within(detail).findByText('Public')

    const approvalProvenance = { origin: 'policy', policyId: 'policy', policyRevision: 2, policyName: 'Synthetic data' }
    const approved = { ...waiting, state: 'approved', decidedAt: '2026-12-22T10:00:00Z', updatedAt: '2026-12-22T10:00:00Z', approvalProvenance }
    api.listAccessRequests.mockResolvedValue([approved])
    api.getAccessRequest.mockResolvedValue({ ...approved, recordedForm, approvalProvenance: {
      ...approvalProvenance, answerEvidence: { formRevision: 3, conditions: [{ questionId: 'data', operator: 'oneOf', optionIds: ['ok'] }] },
    } })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['access-requests'] }) })
    const checked = await within(detail).findByRole('region', { name: 'Answers the policy checked' })
    expect(await within(checked).findByText('The policy accepts: Public')).toBeVisible()
  })

  it('denies without creating a grant and invalidates the shell pending key', async () => {
    const user = userEvent.setup()
    api.listAccessRequests.mockResolvedValue([request])
    const { queryClient } = renderPage('/entitlements?tab=requests&selected=request_1')
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const detail = await screen.findByRole('region', { name: 'Selected access request' })
    await within(detail).findByText('Support bot evaluation')
    await user.click(within(detail).getByRole('button', { name: 'Deny' }))
    expect(api.denyAccessRequest).not.toHaveBeenCalled()
    await user.click(await screen.findByRole('button', { name: 'Deny request' }))
    expect(await screen.findByText('Denied the access request. No grant was created, and API Management is unchanged.')).toBeVisible()
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['access-requests'] })
    expect(api.createEntitlement).not.toHaveBeenCalled()
  })

  it('opens model review without applying and keeps the complete access snapshot', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([modelPublication])
    api.listModelApis.mockResolvedValue([publishedModelApi])
    renderPage(`/entitlements?tab=settings&selected=${modelPublication.id}`)
    const review = await screen.findByRole('button', { name: 'Review model changes' })
    await waitFor(() => expect(review).toBeEnabled())
    await user.click(review)
    expect(await screen.findByRole('table', { name: 'All target model grants' })).toBeVisible()
    expect(api.createPublishPlan).toHaveBeenCalledWith(modelPublication.id)
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('does not invent an access snapshot when planning fails', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([modelPublication])
    api.createPublishPlan.mockRejectedValue(new Error('Planning failed'))
    renderPage(`/entitlements?tab=settings&selected=${modelPublication.id}`)
    const review = await screen.findByRole('button', { name: 'Review model changes' })
    await waitFor(() => expect(review).toBeEnabled())
    await user.click(review)
    expect(await screen.findByText('Planning failed')).toBeVisible()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('retains effective-access diagnostics and atomically selects a grant from overlaps', async () => {
    const user = userEvent.setup()
    api.getGrantOverlaps.mockResolvedValue({
      membershipChecked: false, skipped: ['Directory permission missing'],
      overlaps: [{
        kind: 'directAndGroup', resource: entitlement.resource, resourceLabel: 'Chat completions',
        reason: 'Direct grants take precedence', winner: { entitlementId: entitlement.id, subjectLabel: 'Engineering', enforcement: entitlement.enforcement }, shadowed: [],
      }],
    })
    const { params } = renderPage('/entitlements?tab=effective&custom=keep')
    expect(await screen.findByText(/Microsoft Graph membership was not checked/)).toBeVisible()
    await user.click(screen.getByRole('link', { name: /Go to the Engineering grant/ }))
    expect(params().get('tab')).toBe('grants')
    expect(params().get('selected')).toBe(entitlement.id)
    expect(params().get('custom')).toBe('keep')
    expect(await screen.findByText('Engineering evaluation')).toBeVisible()
  })

  it('tears down credential connection state when selection or section changes', async () => {
    const user = userEvent.setup()
    api.listEntitlements.mockResolvedValue([directGrant, entitlement])
    api.listPublications.mockResolvedValue([modelPublication])
    api.getEntitlementConnection.mockResolvedValue(connectionInfo)
    renderPage(`/entitlements?selected=${directGrant.id}`)
    const detail = await screen.findByRole('region', { name: 'Selected grant' })
    const connection = await within(detail).findByRole('button', { name: 'Connection info' })
    await user.click(connection)
    expect(await screen.findByRole('dialog')).toBeVisible()
    // Programmatic navigation covers notification/sidebar/Back changes while a reveal is mounted.
    fireEvent.click(screen.getByRole('button', { name: 'Requests', hidden: true }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.revealEntitlementKey).not.toHaveBeenCalled()
  })

  it('keeps pool grants linked to their owning pool plan', async () => {
    api.listModelPools.mockResolvedValue([governedAnthropicPool])
    api.listEntitlements.mockResolvedValue([{
      ...entitlement, resource: { kind: 'poolModel', id: governedAnthropicPool.models[0].id, scopeId: governedAnthropicPool.id },
    }])
    renderPage('/entitlements?selected=entitlement_1')
    expect((await screen.findAllByText(/Claude Opus 4.5 in Anthropic Claude/)).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/Pool:/).length).toBeGreaterThan(0)
  })
})

describe('Grant limit wording and validation', () => {
  it('does not equate absent limits with unrestricted gateway access', () => {
    expect(describeLimits({ enforcement: null })).toEqual(['No grant-specific limit is configured.'])
  })
  it('refuses half-filled call rates', () => {
    expect(callRateError({ calls: '30', renewalPeriodSeconds: '' })).toMatch(/how many seconds/)
    expect(callRateError({ calls: '', renewalPeriodSeconds: '' })).toBeNull()
    expect(callRateError({ calls: '30', renewalPeriodSeconds: '60' })).toBeNull()
  })
})
