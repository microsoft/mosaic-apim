import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  buildApi, buildGateway, buildProduct, buildSighting, buildSubscription, buildUser,
} from '../test/governed-apis'
import type { GovernedApi, GovernedApiCandidate, GovernedApiDetail } from '../types'
import { ApisPage } from './ApisPage'

const api = {
  listGovernedApis: vi.fn(),
  getGovernedApi: vi.fn(),
  updateGovernedApi: vi.fn(),
  deleteGovernedApi: vi.fn(),
  listGovernedApiCandidates: vi.fn(),
  importGovernedApis: vi.fn(),
  listGateways: vi.fn(),
  listGatewayApis: vi.fn(),
  listGatewayProducts: vi.fn(),
  listGatewaySubscriptions: vi.fn(),
  listGatewayUsers: vi.fn(),
  listEnvironmentFindings: vi.fn(),
  getEnvironmentCatalog: vi.fn(),
}
vi.mock('../api', () => ({ useMosaicApi: () => api, ApiError: class extends Error {} }))

const orders = buildApi()
const status = buildApi({
  id: 'api_status', apiName: 'status-page', displayName: 'Service status', subscriptionRequired: false,
  summary: null, owningTeam: null, contactUrl: null, operationCount: 1,
})

function detailOf(record: GovernedApi, overrides: Partial<GovernedApiDetail> = {}): GovernedApiDetail {
  return {
    api: record,
    inLatestSync: true,
    lastSyncedAt: '2026-12-01T12:05:00Z',
    operations: [
      { id: 'op_1', apiName: record.apiName, name: 'get-order', displayName: 'Get an order', method: 'GET', urlTemplate: '/orders/{id}' },
      { id: 'op_2', apiName: record.apiName, name: 'start-return', displayName: 'Start a return', method: 'POST', urlTemplate: '/returns' },
    ],
    ...overrides,
  }
}

function candidate(overrides: Partial<GovernedApiCandidate> = {}): GovernedApiCandidate {
  return {
    apiName: 'hr-directory', displayName: 'HR directory', path: 'hr', subscriptionRequired: true,
    operationCount: 2, productNames: [], aiKind: 'none', governedAs: null, inLatestSync: true, ...overrides,
  }
}

function LocationProbe() {
  const location = useLocation()
  return <span data-testid="location">{`${location.pathname}${location.search}`}</span>
}

function renderPage(entry = '/apis') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '*', element: <><ApisPage /><LocationProbe /></> }], { initialEntries: [entry] })
  return render(<QueryClientProvider client={queryClient}><RouterProvider router={router} /></QueryClientProvider>)
}

async function details() {
  const region = await screen.findByRole('region', { name: 'API details' })
  await within(region).findByRole('heading', { level: 3 })
  return region
}

const query = () => new URLSearchParams(screen.getByTestId('location').textContent?.split('?')[1])

describe('ApisPage', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.listGovernedApis.mockResolvedValue([orders, status])
    api.getGovernedApi.mockImplementation(async (id: string) => detailOf(id === status.id ? status : orders))
    api.listGateways.mockResolvedValue([buildGateway()])
    api.listGatewayApis.mockResolvedValue([
      buildSighting(), buildSighting({ id: 'observed_status', name: 'status-page', subscriptionRequired: false }),
    ])
    api.listGatewayProducts.mockResolvedValue([buildProduct({ apiNames: ['orders-api', 'orders-mcp'] })])
    api.listGatewaySubscriptions.mockResolvedValue([
      buildSubscription({ id: 'partner', displayName: 'Fulfilment partner', scopeKind: 'product', scopeName: 'partners', ownerLabel: 'diego' }),
      buildSubscription({ id: 'old', displayName: 'Retired shop', state: 'cancelled' }),
    ])
    api.listGatewayUsers.mockResolvedValue([buildUser()])
    api.listEnvironmentFindings.mockResolvedValue({ items: [], limitations: [], generatedAt: '2026-12-01T12:00:00Z' })
    api.getEnvironmentCatalog.mockResolvedValue({
      environments: [{
        key: 'production', displayName: 'Production', description: null, color: 'success', production: true,
        aliases: [], acceptsEndpointsFrom: [], order: 10, builtIn: true,
        usage: { gateways: 1, modelEndpoints: 0, mcpEndpoints: 0 },
      }],
      requireClassification: false,
      unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
      compatibility: [],
      updatedAt: null,
    })
  })

  it('lists each API with its gateway, owner, key rule and how many keys work today', async () => {
    renderPage()
    const list = await screen.findByRole('region', { name: 'API list' })
    const row = await within(list).findByRole('button', { name: /Orders API/ })
    await waitFor(() => expect(row).toHaveTextContent('Order fulfilment · Key required · 1 existing key'))
    expect(row).toHaveTextContent('Production gateway · Production')
    expect(within(list).getByRole('button', { name: /Service status/ }))
      .toHaveTextContent('No owning team recorded · No key required · 0 existing keys')
  })

  it('shows the description, owner, key rule and existing keys, with the rest collapsed', async () => {
    renderPage('/apis?selected=api_orders')
    const region = await details()
    expect(within(region).getByText('Look up customer orders.')).toBeVisible()
    expect(within(region).getByText(/^Order fulfilment/)).toBeVisible()
    expect(within(region).getByRole('link', { name: 'Contact' })).toHaveAttribute('href', 'mailto:orders@example.test')
    expect(await within(region).findByText('Key required')).toBeVisible()

    const keys = await within(region).findByRole('table', { name: 'Keys that already reach this API' })
    const [, partner, retired] = within(keys).getAllByRole('row')
    await waitFor(() => expect(partner).toHaveTextContent('Diego Siciliani'))
    expect(partner).toHaveTextContent('This API and 1 other, through the Partner APIs product')
    expect(retired).toHaveTextContent('Nothing now: Cancelled')
    // MOSAIC only shows these keys, so nothing here acts on one.
    expect(within(keys).queryByRole('button')).not.toBeInTheDocument()

    expect(await within(region).findByText('Get an order')).not.toBeVisible()
    expect(within(region).getByText('Backend address')).not.toBeVisible()
    await userEvent.click(within(region).getByText('2 operations'))
    expect(within(region).getByText('Get an order')).toBeVisible()
  })

  it('says plainly when an API can be called without a key', async () => {
    renderPage('/apis?selected=api_status')
    const region = await details()
    expect(await within(region).findByText('No key required')).toBeVisible()
    expect(within(region).getByText(/This API asks for no key\. Unless a policy checks callers/)).toBeVisible()
    expect(within(region).getByText('Not recorded yet')).toBeVisible()
    expect(await within(region).findByText('MOSAIC has seen no key that opens this API.')).toBeVisible()
  })

  it('names the open product that lets callers in without a key', async () => {
    api.listGatewayProducts.mockResolvedValue([buildProduct({ displayName: 'Open data', subscriptionRequired: false })])
    renderPage('/apis?selected=api_orders')
    const region = await details()
    expect(await within(region).findByText(/The Open data product lets callers use this API without a key\./)).toBeVisible()
    expect(within(region).getByText('No key required')).toBeVisible()
  })

  // The record says a key is needed. The setting may have changed since, or a product may be open.
  it.each([
    ['APIs', api.listGatewayApis],
    ['products', api.listGatewayProducts],
  ])('does not guess whether a key is needed when the saved %s cannot be loaded', async (_, request) => {
    request.mockRejectedValue(new Error('The saved list is unavailable.'))
    renderPage('/apis?selected=api_orders')
    const region = await details()
    expect(await within(region).findByText('Unable to tell whether callers need a key')).toBeVisible()
    expect(within(region).getByText('Unavailable')).toBeVisible()
    expect(within(region).queryByText(/^(No key|Key) required$/)).not.toBeInTheDocument()
    const row = screen.getByRole('button', { name: /Orders API/ })
    expect(row).toHaveTextContent('Key setting unavailable')
    expect(row).not.toHaveTextContent('Key required')
  })

  it('says when the technical details are from the import, not the last sync', async () => {
    api.listGatewayApis.mockRejectedValue(new Error('The saved list is unavailable.'))
    renderPage('/apis?selected=api_orders')
    const region = await details()
    await userEvent.click(within(region).getByText('Technical details'))
    expect(await within(region).findByText(/These are the details from when the API was imported/)).toBeVisible()
  })

  it.each([
    ['keys', api.listGatewaySubscriptions],
    ['products', api.listGatewayProducts],
    ['key holders', api.listGatewayUsers],
    ['gateways', api.listGateways],
  ])('reports that the %s could not be loaded instead of saying there are no keys', async (_, request) => {
    request.mockRejectedValue(new Error('The key list is unavailable.'))
    renderPage('/apis?selected=api_orders')
    const region = await details()
    const keys = within(region).getByRole('region', { name: 'Keys that already reach this API' })
    expect(await within(keys).findByText('The key list is unavailable.')).toBeVisible()
    expect(within(keys).queryByText(/seen no key/)).not.toBeInTheDocument()
    expect(within(keys).queryByRole('table')).not.toBeInTheDocument()
    const row = screen.getByRole('button', { name: /Orders API/ })
    expect(row).toHaveTextContent('Existing keys unavailable')
    expect(row).not.toHaveTextContent(/\d existing key/)
  })

  it('waits for the gateway before counting its built-in all-access key', async () => {
    let answer: (gateways: unknown) => void = () => {}
    api.listGateways.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    api.listGatewaySubscriptions.mockResolvedValue([buildSubscription({
      displayName: 'Built-in all-access', scopeKind: 'unknown', scope: `${buildGateway().azureResourceId}/`,
    })])
    renderPage('/apis?selected=api_orders')
    const region = await details()
    await within(region).findByText('Key required')
    expect(within(region).queryByText(/seen no key/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Orders API/ })).not.toHaveTextContent('existing key')

    answer([buildGateway()])
    expect(await within(region).findByRole('row', { name: /Built-in all-access.*Every API on the gateway/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /Orders API/ })).toHaveTextContent('1 existing key')
  })

  it("says when an API's gateway is not in MOSAIC instead of loading forever", async () => {
    api.listGateways.mockResolvedValue([buildGateway({ id: 'gateway_other' })])
    renderPage('/apis?selected=api_orders')
    expect(await within(await details()).findByText(/gateway isn.t in MOSAIC/)).toBeVisible()
  })

  it('does not count a key whose holder is blocked', async () => {
    api.listGatewayUsers.mockResolvedValue([buildUser({ state: 'blocked' })])
    renderPage('/apis?selected=api_orders')
    const region = await details()
    expect(await within(region).findByRole('row', { name: /Fulfilment partner.*Nothing now: Holder blocked/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /Orders API/ })).toHaveTextContent('0 existing keys')
  })

  it.each([
    ['the API is gone', { inLatestSync: false }, null, /no longer found this API/],
    ['the sync could not confirm the API', { inLatestSync: null }, null, /couldn.t read everything/],
    ['the gateway reported a problem', { inLatestSync: true }, 'Subscriptions could not be read.', /couldn.t read everything/],
  ])('warns when %s', async (_, overrides, lastSyncError, message) => {
    api.getGovernedApi.mockResolvedValue(detailOf(orders, overrides))
    api.listGateways.mockResolvedValue([buildGateway({ lastSyncError })])
    renderPage('/apis?selected=api_orders')
    expect(await within(await details()).findByText(message)).toBeVisible()
  })

  it.each([
    ['loading', () => new Promise<GovernedApiDetail>(() => {})],
    ['unavailable', () => Promise.reject(new Error('The record is unavailable.'))],
  ])("warns about the gateway's last sync while the API's own details are %s", async (_, answer) => {
    api.getGovernedApi.mockImplementation(answer)
    api.listGateways.mockResolvedValue([buildGateway({ lastSyncError: 'Subscriptions could not be read.' })])
    renderPage('/apis?selected=api_orders')
    const region = await details()
    expect(await within(region).findByText(/couldn.t read everything/)).toBeVisible()
    expect(within(region).getByRole('link', { name: 'See what it reported' })).toHaveAttribute('href', '/gateways/gateway_1')
  })

  it('does not warn after a complete sync that saw the API', async () => {
    renderPage('/apis?selected=api_orders')
    const region = await details()
    await within(region).findByText('Get an order')
    expect(within(region).queryByText(/last sync/i)).not.toBeInTheDocument()
  })

  it('sends only what an administrator changed, and clears a field they emptied', async () => {
    const user = userEvent.setup()
    api.updateGovernedApi.mockResolvedValue(orders)
    renderPage('/apis?selected=api_orders')
    await user.click(within(await details()).getByRole('button', { name: 'Describe' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'Describe Orders API' })
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()

    await user.clear(within(dialog).getByRole('textbox', { name: 'Owning team' }))
    await user.type(within(dialog).getByRole('textbox', { name: 'What this API is for' }), ' And returns.')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(api.updateGovernedApi).toHaveBeenCalledExactlyOnceWith('api_orders', {
      summary: 'Look up customer orders. And returns.', owningTeam: null,
    }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('locks the fields while it saves, so nothing typed after Save is lost', async () => {
    const user = userEvent.setup()
    let finish: (record: GovernedApi) => void = () => {}
    api.updateGovernedApi.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    renderPage('/apis?selected=api_orders')
    await user.click(within(await details()).getByRole('button', { name: 'Describe' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'Describe Orders API' })
    const fields = within(dialog).getAllByRole('textbox')
    expect(fields).toHaveLength(3)
    for (const field of fields) expect(field).toBeEnabled()
    await user.type(fields[0], ' More.')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => { for (const field of fields) expect(field).toBeDisabled() })
    finish(orders)
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('keeps the draft and shows the reason when saving is refused', async () => {
    const user = userEvent.setup()
    api.updateGovernedApi.mockRejectedValue(new Error('Enter a link that starts with https://, http:// or mailto:'))
    renderPage('/apis?selected=api_orders')
    await user.click(within(await details()).getByRole('button', { name: 'Describe' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'Describe Orders API' })
    const contact = within(dialog).getByRole('textbox', { name: 'How to reach the team' })
    await user.clear(contact)
    await user.type(contact, 'orders channel')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))

    expect(await within(dialog).findByText(/Enter a link that starts with/)).toBeVisible()
    expect(contact).toHaveValue('orders channel')
    expect(contact).toBeEnabled()
  })

  it('removes a record only after it is confirmed', async () => {
    const user = userEvent.setup()
    api.deleteGovernedApi.mockResolvedValue(undefined)
    renderPage('/apis?selected=api_orders')
    await user.click(within(await details()).getByRole('button', { name: 'Remove record' }))
    let dialog = await screen.findByRole('alertdialog', { name: 'Remove the record of Orders API?' })
    expect(dialog).toHaveTextContent('The API and its keys stay as they are.')
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(api.deleteGovernedApi).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())

    await user.click(within(await details()).getByRole('button', { name: 'Remove record' }))
    dialog = await screen.findByRole('alertdialog', { name: 'Remove the record of Orders API?' })
    api.listGovernedApis.mockResolvedValue([status])
    await user.click(within(dialog).getByRole('button', { name: 'Remove record' }))

    expect(await screen.findByText('Removed the record of Orders API. Nothing changed in API Management.')).toBeVisible()
    expect(api.deleteGovernedApi).toHaveBeenCalledExactlyOnceWith('api_orders')
    await waitFor(() => expect(screen.queryByRole('button', { name: /Orders API/ })).not.toBeInTheDocument())
    expect(query().has('selected')).toBe(false)
  })

  it('imports from the gateway its Import menu named and selects what was imported', async () => {
    const user = userEvent.setup()
    const hr = buildApi({ id: 'api_hr', apiName: 'hr-directory', displayName: 'HR directory' })
    api.listGateways.mockResolvedValue([buildGateway({ id: 'gateway_0', name: 'Other gateway' }), buildGateway()])
    api.listGovernedApiCandidates.mockResolvedValue({
      gatewayId: 'gateway_1',
      candidates: [
        candidate(),
        candidate({ apiName: 'chat', displayName: 'Chat', aiKind: 'azureOpenAi' }),
        candidate({ apiName: 'foundry', displayName: 'Foundry', aiKind: 'azureOpenAi', governedAs: 'modelApi' }),
        candidate({ apiName: 'orders-api', displayName: 'Orders API', governedAs: 'api' }),
        candidate({ apiName: 'legacy', displayName: 'Legacy', inLatestSync: null }),
      ],
    })
    api.importGovernedApis.mockResolvedValue([hr])
    renderPage('/apis?import=gateway_1')

    expect(await screen.findByRole('heading', { name: 'Import APIs from a gateway' })).toBeVisible()
    expect(screen.getByRole('heading', { level: 1, name: 'APIs' })).toBeVisible()
    const pick = await screen.findByRole('checkbox', { name: 'Import HR directory' })
    expect(api.listGovernedApiCandidates).toHaveBeenCalledExactlyOnceWith('gateway_1')
    // Nothing is chosen for the administrator, and an API managed elsewhere can't be chosen at all.
    expect(pick).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Import Chat' })).not.toBeChecked()
    expect(screen.getByText('Looks like a model API (Azure OpenAI). It usually belongs in Models.')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: 'Import Foundry' })).toBeDisabled()
    expect(screen.getByText('Managed under Models')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: 'Import Orders API' })).toBeDisabled()
    expect(screen.getByText(/couldn.t confirm that this API is still on the gateway/)).toBeVisible()

    api.listGovernedApis.mockResolvedValue([orders, status, hr])
    await user.click(pick)
    expect(screen.getByText(/^Importing records that MOSAIC governs this API\. It creates nothing in Azure/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Import 1' }))

    expect(await screen.findByText('Put 1 API on record. Nothing changed in API Management.')).toBeVisible()
    expect(api.importGovernedApis).toHaveBeenCalledExactlyOnceWith('gateway_1', ['hr-directory'])
    expect(await screen.findByRole('heading', { level: 3, name: 'HR directory' })).toBeVisible()
    expect(query().get('selected')).toBe('api_hr')
    expect(query().has('mode')).toBe(false)
    expect(query().has('importGateway')).toBe(false)
    expect(screen.getByRole('region', { name: 'API details' })).toHaveFocus()
  })

  it('says in the import list only what the API itself shows about keys', async () => {
    api.listGovernedApiCandidates.mockResolvedValue({
      gatewayId: 'gateway_1', lastSyncedAt: '2026-12-01T12:05:00Z', lastSyncError: null,
      candidates: [
        // An open product may let callers in without a key, and this list doesn't have the products.
        candidate({ productNames: ['starter'] }),
        candidate({ apiName: 'status', displayName: 'Status', subscriptionRequired: false, operationCount: 1 }),
      ],
    })
    renderPage('/apis?import=gateway_1')
    await screen.findByRole('checkbox', { name: 'Import HR directory' })
    expect(screen.getByText('1 operation · No key required')).toBeVisible()
    expect(screen.getByText('2 operations')).toBeVisible()
    expect(screen.queryByText(/Key required/)).not.toBeInTheDocument()
  })

  it('puts focus on the list heading when an import is left with nothing selected', async () => {
    const user = userEvent.setup()
    api.listGovernedApiCandidates.mockResolvedValue({
      gatewayId: 'gateway_1', lastSyncedAt: '2026-12-01T12:05:00Z', lastSyncError: null, candidates: [candidate()],
    })
    renderPage('/apis?import=gateway_1')
    await screen.findByRole('checkbox', { name: 'Import HR directory' })
    await user.click(screen.getByRole('button', { name: 'Back' }))
    expect(await screen.findByRole('heading', { level: 2, name: 'APIs on record' })).toHaveFocus()
  })

  it('invites a first import when nothing is on record, and asks no gateway for anything', async () => {
    api.listGovernedApis.mockResolvedValue([])
    renderPage()
    expect(await screen.findByRole('heading', { name: 'No APIs on record yet' })).toBeVisible()
    expect(api.listGatewaySubscriptions).not.toHaveBeenCalled()
  })

  it('shows why the list could not be loaded', async () => {
    api.listGovernedApis.mockRejectedValue(new Error('The records are unavailable.'))
    renderPage()
    expect(await screen.findByText('The records are unavailable.')).toBeVisible()
    expect(screen.queryByText('No APIs on record yet')).not.toBeInTheDocument()
  })
})
