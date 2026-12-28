import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configure, getConfig, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Gateway, ModelEndpoint, OpenAiCoveredGateway } from '../types'
import { ModelsPage } from './ModelsPage'

const api = vi.hoisted(() => ({
  getEnvironmentCatalog: vi.fn(), listGateways: vi.fn(), listAzureConnections: vi.fn(),
  listPublications: vi.fn(), listModelApis: vi.fn(), listModelEndpoints: vi.fn(),
  listSuggestedModelEndpoints: vi.fn(), listEndpointPools: vi.fn(), registerModelEndpoint: vi.fn(),
  updateModelEndpoint: vi.fn(), preflightModelEndpoint: vi.fn(),
}))
const originalAsyncTimeout = getConfig().asyncUtilTimeout
vi.mock('../api', () => ({ useMosaicApi: () => api, ApiError: class extends Error {} }))

const MODEL_ID = 'gpt-4.1-2025-04-14'
const AUDIENCE = 'api://fictional-openai'
const NEW_IDENTITY = '33333333-aaaa-bbbb-cccc-333333333333'

function gateway(name: string, principalId: string, changes: Partial<Gateway> = {}): Gateway {
  return {
    id: `gateway_${name.split(' ')[0].toLowerCase()}`, name, environment: 'development', azureCloud: 'commercial',
    capabilities: { skuName: 'Developer', principalId, principalSystemAssigned: true, identityObserved: true },
    ...changes,
  } as unknown as Gateway
}
const east = gateway('East gateway', '11111111-aaaa-bbbb-cccc-111111111111')
const west = gateway('West gateway', '22222222-aaaa-bbbb-cccc-222222222222')
const tick = (item: Gateway, serviceAccountId: string): OpenAiCoveredGateway =>
  ({ gatewayId: item.id, objectId: item.capabilities.principalId!, serviceAccountId })

function keyless(gateways: OpenAiCoveredGateway[], overrides: Partial<ModelEndpoint> = {}): ModelEndpoint {
  return {
    id: 'endpoint_openai', name: 'Support assistant', tenantId: 'fictional-tenant', provider: 'openAi',
    endpoint: 'https://api.openai.com/', environment: 'development', authMode: 'managedIdentity',
    status: 'pending',
    openAi: { federation: { identityProviderId: 'wip_fictional', entraAudience: AUDIENCE, gateways } },
    declaredDeployments: [{
      deploymentName: MODEL_ID, modelName: MODEL_ID, apiShape: 'openAiChat',
      declaredAt: '2026-12-28T12:00:00Z', declaredBy: 'fictional-admin',
    }],
    access: {
      canRead: false, evaluation: 'notEvaluated', missingActions: [],
      message: 'Not proven on a real gateway: keyless sign-in to OpenAI.',
      unprovenChecks: ['Keyless sign-in to OpenAI'],
    },
    runtimeAccess: [], capabilities: { managementApiVersion: '2024-10-01', notes: [] },
    inventory: { deployments: 0, availableModels: 0, succeededDeployments: 0, deprecatedDeployments: 0 },
    createdAt: '2026-12-28T12:00:00Z', updatedAt: '2026-12-28T12:00:00Z',
    ...overrides,
  }
}

type User = ReturnType<typeof userEvent.setup>

function renderPage(entry = '/models?tab=endpoints') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '*', element: <ModelsPage /> }], { initialEntries: [entry] })
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>)
}

async function openForm(user: User) {
  renderPage('/models?register=1')
  const form = within(await screen.findByRole('region', { name: 'Register model endpoint' }))
  await user.click(form.getByRole('tab', { name: 'OpenAI API' }))
  return form
}
type Scope = Awaited<ReturnType<typeof openForm>>

async function fill(user: User, scope: Scope, values: Record<string, string>) {
  for (const [label, value] of Object.entries(values)) {
    const field = scope.getByLabelText(new RegExp(`^${label}`))
    await user.clear(field)
    await user.click(field)
    await user.paste(value)
  }
}

const withoutKey = (user: User, form: Scope) => user.click(form.getByRole('radio', { name: /^Without a key/ }))
const check = async (user: User, scope: Scope, name: string) =>
  user.click(await scope.findByRole('checkbox', { name }))
const register = (user: User, form: Scope) => user.click(form.getByRole('button', { name: 'Register' }))
const SETTINGS = {
  'OpenAI identity provider ID': 'wip_fictional',
  'Microsoft Entra application ID URI': AUDIENCE,
}

describe('An OpenAI API endpoint without a key', () => {
  afterEach(() => configure({ asyncUtilTimeout: originalAsyncTimeout }))
  beforeEach(() => {
    configure({ asyncUtilTimeout: 10_000 })
    vi.resetAllMocks()
    api.getEnvironmentCatalog.mockResolvedValue({
      environments: [{ key: 'development', displayName: 'Development', order: 1, production: false }],
      requireClassification: false, unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
      compatibility: [], updatedAt: null,
    })
    api.listGateways.mockResolvedValue([east, west])
    api.listAzureConnections.mockResolvedValue([])
    api.listPublications.mockResolvedValue([])
    api.listModelApis.mockResolvedValue([])
    api.listModelEndpoints.mockResolvedValue([])
    api.listSuggestedModelEndpoints.mockResolvedValue({
      suggestions: [], scanIssues: [], partialScans: [], subscriptionsScanned: 0,
      scanStatus: 'notConfigured', scanMessage: null, scanRemediation: [],
    })
    api.listEndpointPools.mockResolvedValue([])
    api.registerModelEndpoint.mockResolvedValue(keyless([]))
  })

  it('is registered with a service account for each ticked gateway, and no key', { timeout: 15_000 }, async () => {
    const user = userEvent.setup()
    const form = await openForm(user)
    expect(form.getByRole('radio', { name: 'With a project key' })).toBeChecked()
    await fill(user, form, { 'OpenAI project key': 'fictional-openai-KEY-for-tests-3456' })
    await user.selectOptions(form.getByRole('combobox', { name: 'OpenAI region' }), 'Europe')

    await withoutKey(user, form)
    expect(form.queryByLabelText(/^OpenAI project key/)).not.toBeInTheDocument()
    expect(form.getByText(/a token that lasts an hour at most/)).toBeVisible()
    expect(form.getByText(/don't say whether signing in without a key works with a regional address/)).toBeVisible()
    await fill(user, form, SETTINGS)

    // The box comes with the tick, in the gateway's own row.
    const listed = within(form.getByRole('group', { name: 'Gateways with a mapping at OpenAI' }))
    expect(listed.queryByRole('textbox')).not.toBeInTheDocument()
    await check(user, form, 'East gateway')
    await check(user, form, 'West gateway')
    expect(listed.getByRole('checkbox', { name: 'East gateway' })).toHaveAccessibleDescription(
      east.capabilities.principalId!,
    )
    expect(listed.getAllByRole('textbox')).toHaveLength(2)
    await fill(user, form, {
      'Service account ID for East gateway': ' svc_acct_east ',
      'Service account ID for West gateway': 'svc_acct_west',
      'Model 1 ID': MODEL_ID,
    })
    expect(form.queryByText(/have the same service account/)).not.toBeInTheDocument()
    await register(user, form)

    await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
    expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
      provider: 'openAi',
      endpoint: 'https://eu.api.openai.com',
      openAi: {
        federation: {
          identityProviderId: 'wip_fictional',
          entraAudience: AUDIENCE,
          gateways: [tick(east, 'svc_acct_east'), tick(west, 'svc_acct_west')],
        },
      },
      name: undefined,
      environment: 'development',
      deployments: [{ deploymentName: MODEL_ID, modelName: MODEL_ID, apiShape: 'openAiChat' }],
    })
  })

  it('is not sent while a ticked gateway has no service account', { timeout: 15_000 }, async () => {
    const user = userEvent.setup()
    const form = await openForm(user)
    await withoutKey(user, form)
    await fill(user, form, SETTINGS)
    await check(user, form, 'East gateway')
    const account = form.getByLabelText(/^Service account ID for East gateway/)
    expect(account).toBeRequired()
    expect(form.queryByText(/^Enter the service account ID/)).not.toBeInTheDocument()

    await fill(user, form, { 'Service account ID for East gateway': 'two words' })
    await register(user, form)
    expect(await form.findByText(/^Enter the service account ID as OpenAI shows it/)).toBeVisible()
    expect(account).toBeInvalid()
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()

    // Unticked, there's nothing left to give.
    await check(user, form, 'East gateway')
    await register(user, form)
    await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
    expect(api.registerModelEndpoint.mock.calls[0][0].openAi.federation.gateways).toEqual([])
  })

  it('points out wrong settings before sending anything', async () => {
    const user = userEvent.setup()
    const form = await openForm(user)
    await withoutKey(user, form)
    await fill(user, form, {
      'OpenAI identity provider ID': 'wip fictional',
      'Microsoft Entra application ID URI': 'https://management.azure.com',
    })
    await register(user, form)
    expect(await form.findByText(/^Enter the identity provider ID as OpenAI shows it/)).toBeVisible()
    expect(form.getByText(/^Enter the application ID URI/)).toBeVisible()
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()
  })

  it('warns about one service account for two gateways, and still sends it', { timeout: 15_000 }, async () => {
    const user = userEvent.setup()
    const form = await openForm(user)
    await withoutKey(user, form)
    await fill(user, form, SETTINGS)
    await check(user, form, 'East gateway')
    await check(user, form, 'West gateway')
    await fill(user, form, {
      'Service account ID for East gateway': 'svc_acct_one', 'Service account ID for West gateway': 'svc_acct_one ',
    })
    expect(form.getByText('East gateway and West gateway have the same service account')).toBeVisible()
    expect(form.getByText(/check that each of them can sign in/)).toBeVisible()
    await register(user, form)

    await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
    expect(api.registerModelEndpoint.mock.calls[0][0].openAi.federation.gateways).toEqual([
      tick(east, 'svc_acct_one'), tick(west, 'svc_acct_one'),
    ])
  })

  it('warns about Azure Government without stopping anyone, and asks for no connection', { timeout: 15_000 }, async () => {
    const user = userEvent.setup()
    const government = gateway('Government gateway', NEW_IDENTITY, { azureCloud: 'government' })
    api.listGateways.mockResolvedValue([east, government])
    const form = await openForm(user)
    await withoutKey(user, form)
    await fill(user, form, SETTINGS)
    await check(user, form, 'East gateway')
    await fill(user, form, { 'Service account ID for East gateway': 'svc_acct_east' })

    await user.click(form.getByRole('radio', { name: /^Azure Government gateways/ }))
    expect(form.queryByRole('combobox', { name: /Azure Government connection/ })).not.toBeInTheDocument()
    expect(form.getByText('Requests leave Azure Government for the OpenAI API')).toBeVisible()
    const warning = form.getByText(/OpenAI processes prompts and responses outside Azure/)
    expect(warning).toHaveTextContent(/identity token goes to OpenAI too/)
    expect(warning).toHaveTextContent(/don’t say whether it accepts one from Azure Government/)
    expect(warning).toHaveTextContent(/hasn’t been tested from an Azure Government gateway/)
    expect(form.queryByRole('checkbox', { name: 'East gateway' })).not.toBeInTheDocument()
    await check(user, form, 'Government gateway')
    await fill(user, form, { 'Service account ID for Government gateway': 'svc_acct_gov' })
    await register(user, form)

    await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
    const sent = api.registerModelEndpoint.mock.calls[0][0]
    expect(sent.azureCloud).toBe('government')
    expect(sent).not.toHaveProperty('azureConnectionId')
    expect(sent.openAi.federation.gateways).toEqual([tick(government, 'svc_acct_gov')])
  })

  it('shows how it signs in, and speaks of no key to check, replace or add', async () => {
    const user = userEvent.setup()
    const endpoint = keyless([tick(east, 'svc_acct_east')])
    api.listModelEndpoints.mockResolvedValue([endpoint])
    api.preflightModelEndpoint.mockResolvedValue(endpoint)
    renderPage()

    const region = await screen.findByRole('region', { name: 'Model endpoint details' })
    const details = within(region)
    expect(details.getByText('Keyless sign-in to OpenAI')).toBeVisible()
    expect(details.getByRole('heading', { name: 'Signs in without a key' })).toBeVisible()
    expect(details.getByText('1 gateway check not proven')).toBeVisible()
    expect(await details.findByRole('checkbox', { name: 'East gateway' })).toBeChecked()
    expect(details.getByText('Service account ID: svc_acct_east')).toBeVisible()
    expect(details.getByRole('checkbox', { name: 'West gateway' })).not.toBeChecked()
    expect(details.queryByRole('textbox')).not.toBeInTheDocument()
    await user.click(details.getByText('Sign-in settings'))
    expect(details.getByText('wip_fictional')).toBeVisible()
    for (const name of ['Check key', 'Check access', 'Replace API key', 'Model discovery']) {
      expect(details.queryByRole('button', { name })).not.toBeInTheDocument()
    }
    // Every mention of a key on the page says there is none.
    const mentions = region.textContent.match(/[^.]*\bkey\b[^.]*/gi) ?? []
    expect(mentions.length).toBeGreaterThan(0)
    for (const mention of mentions) expect(mention).toMatch(/without a key|No key is stored/)

    await user.click(details.getByRole('button', { name: 'Check configuration' }))
    expect(await screen.findByText(/^The saved settings are complete/)).toBeVisible()
    expect(screen.queryByText(/^Key check completed/)).not.toBeInTheDocument()

    await user.click(details.getByRole('button', { name: /^More actions for/ }))
    expect(screen.queryByRole('menuitem', { name: 'Sync models' })).not.toBeInTheDocument()
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'Remove Support assistant?' })
    expect(dialog).toHaveTextContent('Nothing changes at OpenAI: your mappings stay there until you remove them.')
    expect(dialog).not.toHaveTextContent(/\bkey\b/)
  })

  it('says who can sign in once that is proven, and warns on its page about Azure Government', async () => {
    api.listModelEndpoints.mockResolvedValue([keyless([], {
      azureCloud: 'government', access: {
        ...keyless([]).access, unprovenChecks: [], freshness: 'current',
        checkedAt: '2026-12-28T12:00:00Z', rulesRevision: 'fictional', currentRulesRevision: 'fictional',
      },
    })])
    renderPage()

    const details = within(await screen.findByRole('region', { name: 'Model endpoint details' }))
    expect(details.getByText('Only the gateway can sign in to OpenAI')).toBeVisible()
    expect(details.getByText(/for a short-lived OpenAI token\. No OpenAI key is stored/)).toBeVisible()
    expect(details.getByText('Requests leave Azure Government for the OpenAI API')).toBeVisible()
    expect(details.queryByText(/Azure Government Key Vault/)).not.toBeInTheDocument()
  })

  it('saves a new tick with its service account, and an untick at once', { timeout: 15_000 }, async () => {
    const user = userEvent.setup()
    const first = tick(east, 'svc_acct_east')
    const second = tick(west, 'svc_acct_west')
    api.listModelEndpoints.mockResolvedValueOnce([keyless([first])]).mockResolvedValue([keyless([first, second])])
    api.updateModelEndpoint.mockResolvedValue(keyless([first, second]))
    renderPage()
    const details = within(await screen.findByRole('region', { name: 'Model endpoint details' }))

    await check(user, details, 'West gateway')
    await user.click(details.getByRole('button', { name: 'Save West gateway' }))
    expect(await details.findByText(/^Enter the service account ID/)).toBeVisible()
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()

    await fill(user, details, { 'Service account ID for West gateway': 'svc_acct_east' })
    expect(details.getByText('East gateway and West gateway have the same service account')).toBeVisible()
    await fill(user, details, { 'Service account ID for West gateway': ' svc_acct_west' })
    await user.keyboard('{Enter}')
    await waitFor(() => expect(api.updateModelEndpoint).toHaveBeenCalledTimes(1))
    expect(api.updateModelEndpoint).toHaveBeenLastCalledWith('endpoint_openai', { openAi: { gateways: [first, second] } })
    expect(await details.findByText('Service account ID: svc_acct_west')).toBeVisible()
    expect(details.queryByRole('textbox')).not.toBeInTheDocument()

    api.listModelEndpoints.mockResolvedValue([keyless([second])])
    api.updateModelEndpoint.mockResolvedValue(keyless([second]))
    await check(user, details, 'East gateway')
    await waitFor(() => expect(api.updateModelEndpoint).toHaveBeenCalledTimes(2))
    expect(api.updateModelEndpoint).toHaveBeenLastCalledWith('endpoint_openai', { openAi: { gateways: [second] } })
    await waitFor(() => expect(details.getByRole('checkbox', { name: 'East gateway' })).not.toBeChecked())
  })

  it('keeps a tick that waits for its service account while another gateway is unticked', async () => {
    const user = userEvent.setup()
    api.listModelEndpoints.mockResolvedValueOnce([keyless([tick(east, 'svc_acct_east')])])
      .mockResolvedValue([keyless([])])
    api.updateModelEndpoint.mockResolvedValue(keyless([]))
    renderPage()
    const details = within(await screen.findByRole('region', { name: 'Model endpoint details' }))
    await check(user, details, 'West gateway')
    await fill(user, details, { 'Service account ID for West gateway': 'svc_acct_we' })

    await check(user, details, 'East gateway')
    await waitFor(() => expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_openai', { openAi: { gateways: [] } }))
    await waitFor(() => expect(details.getByRole('checkbox', { name: 'East gateway' })).not.toBeChecked())
    expect(details.getByLabelText(/^Service account ID for West gateway/)).toHaveValue('svc_acct_we')

    // Unticking one that was never saved changes nothing at the API.
    await check(user, details, 'West gateway')
    expect(details.queryByRole('textbox')).not.toBeInTheDocument()
    expect(api.updateModelEndpoint).toHaveBeenCalledTimes(1)
  })

  it('asks for a new tick when a gateway’s identity changed, and offers its account again', async () => {
    const user = userEvent.setup()
    const replaced = { ...east, capabilities: { ...east.capabilities, principalId: NEW_IDENTITY } }
    const updated = keyless([tick(west, 'svc_acct_west'), tick(replaced, 'svc_acct_east')])
    api.listGateways.mockResolvedValue([replaced, west])
    api.listModelEndpoints.mockResolvedValueOnce([
      keyless([tick(east, 'svc_acct_east'), tick(west, 'svc_acct_west')]),
    ]).mockResolvedValue([updated])
    api.updateModelEndpoint.mockResolvedValue(updated)
    renderPage()
    const details = within(await screen.findByRole('region', { name: 'Model endpoint details' }))
    const box = await details.findByRole('checkbox', { name: 'East gateway' })
    expect(box).not.toBeChecked()
    expect(box).toHaveAccessibleDescription(new RegExp(`${NEW_IDENTITY}.*Put this new object ID in its mapping at OpenAI`))

    await user.click(box)
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()
    expect(details.getByLabelText(/^Service account ID for East gateway/)).toHaveValue('svc_acct_east')
    expect(details.queryByText(/Its identity changed/)).not.toBeInTheDocument()
    await user.click(details.getByRole('button', { name: 'Save East gateway' }))
    await waitFor(() => expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_openai', {
      openAi: { gateways: [tick(west, 'svc_acct_west'), tick(replaced, 'svc_acct_east')] },
    }))
  })

  it('says why MOSAIC refused a change, and keeps what was typed', async () => {
    const user = userEvent.setup()
    api.listModelEndpoints.mockResolvedValue([keyless([])])
    api.updateModelEndpoint.mockRejectedValue(new Error('East gateway’s identity has changed.'))
    renderPage()
    const details = within(await screen.findByRole('region', { name: 'Model endpoint details' }))
    await check(user, details, 'East gateway')
    await fill(user, details, { 'Service account ID for East gateway': 'svc_acct_east' })
    await user.click(details.getByRole('button', { name: 'Save East gateway' }))

    expect(await details.findByText('MOSAIC didn’t save this change')).toBeVisible()
    expect(details.getByText('East gateway’s identity has changed.')).toBeVisible()
    expect(details.getByLabelText(/^Service account ID for East gateway/)).toHaveValue('svc_acct_east')
  })
})
