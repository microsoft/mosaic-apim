import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import type { AttributionPolicy as Policy, CostCenter } from '../types'
import { AttributionPolicy } from './AttributionPolicy'

const api = {
  getAttributionPolicy: vi.fn(),
  updateAttributionPolicy: vi.fn(),
  checkAttribution: vi.fn(),
  listModelApis: vi.fn(),
  listMcpServers: vi.fn(),
  listModelPools: vi.fn(),
  listPrincipals: vi.fn(),
  listEntitlements: vi.fn(),
}
vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

const center = (id: string, name: string, builtIn = false) =>
  ({ id, name, code: id.toUpperCase(), builtIn }) as CostCenter
const centers = [center('general', 'General', true), center('support', 'Support'), center('research', 'Research')]
const unset: Policy = {
  revision: 'r1', mode: 'header-optional', undecided: 'pick', order: [], priorities: [], exceptions: [], headerConflict: false,
}

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '/', element: <AttributionPolicy costCenters={centers} /> }])
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>)
  return userEvent.setup()
}

const saveButton = () => screen.getByRole('button', { name: 'Save attribution' })
const names = (label: string) => within(screen.getByRole('list', { name: label })).getAllByRole('listitem')
  .map((item) => item.textContent?.replace(/^\d/, '').split(' ')[0])

describe('AttributionPolicy', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.getAttributionPolicy.mockResolvedValue(unset)
    api.updateAttributionPolicy.mockImplementation(async (payload) => ({ ...unset, ...payload, priorities: [], exceptions: [], revision: 'r2' }))
    api.listModelApis.mockResolvedValue([{ id: 'model-1', displayName: 'Chat' }])
    api.listMcpServers.mockResolvedValue([{ id: 'mcp-1', displayName: 'Tickets' }])
    api.listModelPools.mockResolvedValue([{ id: 'pool-1', displayName: 'Fast', models: [{ id: 'model-1', displayName: 'Chat' }] }])
    api.listPrincipals.mockResolvedValue([
      { id: 'ada', objectId: 'oid-ada', kind: 'user', label: 'Ada' },
      { id: 'team', objectId: 'oid-team', kind: 'securityGroup', label: 'Analysts' },
    ])
    api.listEntitlements.mockResolvedValue([
      { id: 'grant-1', subject: { kind: 'user', id: 'ada' }, resource: { kind: 'modelApi', id: 'model-1' }, costCenterId: 'research' },
    ])
  })

  it('says what happens today and saves nothing until something changes', async () => {
    open()
    expect(await screen.findByRole('radio', { name: /^Header optional/ })).toBeChecked()
    expect(screen.getByText(/No order is set/)).toBeVisible()
    expect(saveButton()).toBeDisabled()
  })

  it('saves the mode, an order and what to do when nothing decides', async () => {
    const user = open()
    await user.click(await screen.findByRole('radio', { name: /^Header required/ }))
    await user.click(screen.getByRole('button', { name: 'Set an order' }))
    // Custom cost centers come first; everyone's fallback comes last.
    expect(names('Order')).toEqual(['Research', 'Support', 'General'])
    expect(screen.getByRole('button', { name: 'Move Research up' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Move Support up' }))
    await user.click(screen.getByRole('button', { name: 'Remove General from the order' }))
    await user.selectOptions(screen.getByRole('combobox', { name: 'When nothing decides between two cost centers' }), 'refuse')
    await user.click(saveButton())
    await waitFor(() => expect(api.updateAttributionPolicy).toHaveBeenCalledWith({
      revision: 'r1', mode: 'header-required', undecided: 'refuse', order: ['support', 'research'], priorities: [], exceptions: [],
    }))
    expect(await screen.findByText(/The gateways keep the old rules until you/)).toBeVisible()
    expect(saveButton()).toBeDisabled()
  })

  it('adds a priority for a group and an exception for one grant', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Add a priority' }))
    const priority = screen.getByRole('group', { name: 'New priority' })
    expect(within(priority).getByRole('button', { name: 'Add priority' })).toBeDisabled()
    await user.selectOptions(within(priority).getByRole('combobox', { name: 'Who' }), 'team')
    const add = () => within(priority).getByRole('combobox', { name: 'Add to the priority' })
    await user.selectOptions(add(), 'research')
    await user.selectOptions(add(), 'general')
    await user.click(within(priority).getByRole('button', { name: 'Add priority' }))
    expect(screen.getByText('Research, then General')).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Add an exception' }))
    const exception = screen.getByRole('group', { name: 'New exception' })
    await user.selectOptions(within(exception).getByRole('combobox', { name: 'Scope' }), 'entitlement')
    await user.selectOptions(within(exception).getByRole('combobox', { name: 'Applies to' }), 'Ada · Chat · Research')
    await user.selectOptions(within(exception).getByRole('combobox', { name: 'Cost center header' }), 'infer-only')
    await user.click(within(exception).getByRole('button', { name: 'Add exception' }))
    await user.click(saveButton())
    await waitFor(() => expect(api.updateAttributionPolicy).toHaveBeenCalledWith(expect.objectContaining({
      priorities: [{ principalId: 'team', costCenterIds: ['research', 'general'] }],
      exceptions: [{ scope: 'entitlement', entitlementId: 'grant-1', mode: 'infer-only' }],
    })))
  })

  it('tells a pool model from the same model on its own, and offers each target once', async () => {
    api.getAttributionPolicy.mockResolvedValue({
      ...unset,
      exceptions: [{ scope: 'resource', resource: { kind: 'poolModel', id: 'model-1', scopeId: 'pool-1' }, mode: 'infer-only', setBy: 'Adele Vance' }],
    })
    const user = open()
    const row = (await screen.findByRole('cell', { name: 'Chat · Fast pool' })).closest('tr')!
    expect(row).toHaveTextContent('Automatic only')
    expect(row).toHaveTextContent('Adele Vance')
    await user.click(screen.getByRole('button', { name: 'Add an exception' }))
    await user.selectOptions(screen.getByRole('combobox', { name: 'Scope' }), 'resource')
    const options = within(screen.getByRole('combobox', { name: 'Applies to' })).getAllByRole('option').map((item) => item.textContent)
    expect(options).toEqual(['Choose', 'Chat', 'Tickets · MCP server'])
  })

  it('warns when some grants need the header and others ignore it', async () => {
    api.getAttributionPolicy.mockResolvedValue({
      ...unset, exceptions: [{ scope: 'costCenter', costCenterId: 'support', mode: 'header-required' }],
    })
    const user = open()
    await screen.findByRole('radio', { name: /^Header optional/ })
    expect(screen.queryByText(/can never charge the grant that requires it/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /^Chosen automatically only/ }))
    expect(screen.getByText(/can never charge the grant that requires it/)).toBeVisible()
  })

  it("keeps an administrator's draft when someone else saved first", async () => {
    api.updateAttributionPolicy.mockRejectedValue(new ApiError('The attribution settings changed since you opened them.', 409, {
      code: 'conflict', message: '', details: { reason: 'attributionChanged' },
    }))
    const user = open()
    await user.click(await screen.findByRole('radio', { name: /^Header required/ }))
    await user.click(saveButton())
    expect(await screen.findByText(/changed since you opened them/)).toBeVisible()
    expect(screen.getByRole('radio', { name: /^Header required/ })).toBeChecked()
    await user.click(screen.getByRole('button', { name: 'Reload settings' }))
    await waitFor(() => expect(screen.getByRole('radio', { name: /^Header optional/ })).toBeChecked())
  })

  it('checks who pays for one caller, from the applied policy', async () => {
    const held = [
      { id: 'general', name: 'General', code: 'GENERAL', mode: 'header-optional' },
      { id: 'support', name: 'Support', code: 'SUPPORT', mode: 'header-required' },
    ]
    api.checkAttribution.mockResolvedValue({
      charged: held[0], reason: 'default', refusal: null, headerIgnored: false, held, groupsKnown: false, applied: true, tokensAccepted: true,
    })
    const user = open()
    const card = await screen.findByRole('region', { name: 'Who pays?' })
    // A group never calls, so it isn't offered.
    expect(within(card).queryByRole('option', { name: 'Analysts' })).not.toBeInTheDocument()
    await user.selectOptions(within(card).getByRole('combobox', { name: 'Caller' }), 'ada')
    await user.selectOptions(within(card).getByRole('combobox', { name: 'Resource' }), 'Chat')
    await user.click(within(card).getByRole('button', { name: 'Check' }))
    expect(api.checkAttribution).toHaveBeenCalledWith({ principalId: 'ada', resource: { kind: 'modelApi', id: 'model-1' } })
    const result = await within(card).findByRole('status')
    expect(result).toHaveTextContent('Without the header: General')
    expect(result).toHaveTextContent('General is their default cost center.')
    expect(result).toHaveTextContent('Support is never chosen automatically')
    expect(result).toHaveTextContent("couldn't read their groups")
    await user.selectOptions(within(card).getByRole('combobox', { name: 'Resource' }), 'Tickets · MCP server')
    expect(within(card).queryByRole('status')).not.toBeInTheDocument()

    // A resource that takes only keys refuses the token, so no cost center is named.
    api.checkAttribution.mockResolvedValue({ headerIgnored: false, held: [], groupsKnown: true, applied: true, tokensAccepted: false })
    await user.click(within(card).getByRole('button', { name: 'Check' }))
    expect(await within(card).findByText("This resource doesn't accept Microsoft Entra tokens.")).toBeVisible()
    expect(within(card).getByRole('status')).not.toHaveTextContent('Without the header')
  })
})
