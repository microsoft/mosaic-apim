import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configure, getConfig, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Gateway, ModelEndpoint, SelfHostedGateway } from '../types'
import { ModelsPage } from './ModelsPage'

const api = vi.hoisted(() => ({
  getEnvironmentCatalog: vi.fn(), listGateways: vi.fn(), listSelfHostedGateways: vi.fn(),
  listPublications: vi.fn(), listModelApis: vi.fn(), listModelEndpoints: vi.fn(),
  listSuggestedModelEndpoints: vi.fn(), listEndpointPools: vi.fn(), registerModelEndpoint: vi.fn(),
  updateModelEndpoint: vi.fn(), preflightModelEndpoint: vi.fn(), createPublication: vi.fn(),
}))
const originalAsyncTimeout = getConfig().asyncUtilTimeout
vi.mock('../api', () => ({ useMosaicApi: () => api, ApiError: class extends Error {} }))

const parent = {
  id: 'gateway_1', name: 'Plant APIM', environment: 'production', azureCloud: 'commercial',
  managementMode: 'manage', capabilities: { skuName: 'Developer' },
} as unknown as Gateway
const runtime = {
  id: 'runtime_1', parentGatewayId: 'gateway_1', gatewayName: 'plant-edge', imageVersion: '2.13.2',
  ingressOrigin: 'https://plant.edge.example.test', createdAt: '2026-12-01T00:00:00Z',
} as unknown as SelfHostedGateway

const ADDRESS = 'https://nim.models.plant.internal:8443'
const server: ModelEndpoint = {
  id: 'endpoint_nim', name: 'Plant NIM', tenantId: 'fictional-tenant', provider: 'openAiCompatible', compatibleChat: true,
  endpoint: `${ADDRESS}/v1`, environment: 'production', authMode: 'none', status: 'pending',
  selfHosted: {
    gatewayId: 'gateway_1', runtimeId: 'runtime_1', runtimeName: 'plant-edge', server: 'nim', protection: 'mutualTls',
    clientCertificateId: 'plant-edge-client',
    approval: {
      runtimeId: 'runtime_1', address: 'nim.models.plant.internal:8443', approvedBy: 'fictional-admin',
      approvedAt: '2026-12-22T12:00:00Z',
    },
  },
  declaredDeployments: [{
    deploymentName: 'fictional/Chat', modelName: 'fictional/Chat', apiShape: 'openAiChat',
    declaredAt: '2026-12-22T12:00:00Z', declaredBy: 'fictional-admin',
  }],
  access: {
    canRead: false, evaluation: 'notEvaluated', missingActions: [], message: 'Not proven on a real gateway.',
    unprovenChecks: ['The gateway reaches only the approved server', 'Token limits and usage'],
  },
  runtimeAccess: [], capabilities: { managementApiVersion: '2024-10-01', notes: [] },
  inventory: { deployments: 0, availableModels: 0, succeededDeployments: 0, deprecatedDeployments: 0 },
  createdAt: '2026-12-22T12:00:00Z', updatedAt: '2026-12-22T12:00:00Z',
}

function renderPage(entry = '/models?tab=endpoints') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '*', element: <ModelsPage /> }], { initialEntries: [entry] })
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>)
}

async function openTab(user: ReturnType<typeof userEvent.setup>) {
  renderPage()
  await user.click((await screen.findAllByRole('button', { name: /Register (model )?endpoint/ }))[0])
  const form = await screen.findByRole('region', { name: 'Register model endpoint' })
  await user.click(within(form).getByRole('tab', { name: 'Self-hosted' }))
  await within(form).findByRole('option', { name: 'plant-edge · Plant APIM' })
  return within(form)
}
async function paste(user: ReturnType<typeof userEvent.setup>, field: HTMLElement, value: string) {
  await user.clear(field)
  await user.click(field)
  await user.paste(value)
}

describe('Self-hosted model servers', () => {
  afterEach(() => configure({ asyncUtilTimeout: originalAsyncTimeout }))
  beforeEach(() => {
    configure({ asyncUtilTimeout: 10_000 })
    vi.resetAllMocks()
    api.getEnvironmentCatalog.mockResolvedValue({
      environments: [{ key: 'production', displayName: 'Production', color: 'brand', production: true, aliases: [], acceptsEndpointsFrom: [], order: 10, builtIn: true, usage: {} }],
      requireClassification: false, unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
      compatibility: [], updatedAt: null,
    })
    api.listGateways.mockResolvedValue([parent])
    api.listSelfHostedGateways.mockResolvedValue([runtime])
    for (const list of [api.listPublications, api.listModelApis, api.listModelEndpoints, api.listEndpointPools]) list.mockResolvedValue([])
    api.listSuggestedModelEndpoints.mockResolvedValue({
      suggestions: [], scanIssues: [], partialScans: [], subscriptionsScanned: 0,
      scanStatus: 'notConfigured', scanMessage: null, scanRemediation: [],
    })
    api.registerModelEndpoint.mockResolvedValue(server)
  })

  it('approves one exact address for one gateway as part of registering', async () => {
    const user = userEvent.setup()
    const form = await openTab(user)
    expect(form.getByRole('checkbox')).toBeDisabled()
    expect(form.queryByText('Your data leaves Azure')).not.toBeInTheDocument()
    expect(form.queryByRole('combobox', { name: 'Environment' })).not.toBeInTheDocument()

    await user.selectOptions(form.getByRole('combobox', { name: 'Self-hosted gateway' }), 'runtime_1')
    await paste(user, form.getByRole('textbox', { name: 'Server address' }), 'https://vllm.models.plant.internal:8443')
    // The test library puts a space beside each element inside a label, and the address can wrap at one.
    const approve = form.getByRole('checkbox', { name: /^I approve plant-edge to call vllm\.models\.plant\.internal\s?:8443\s?\. No other gateway may\.$/ })
    await user.click(approve)
    await paste(user, form.getByRole('textbox', { name: 'Key Vault secret URI' }), 'https://fictional.vault.azure.net/secrets/vllm')
    await paste(user, form.getByRole('textbox', { name: 'Model 1 ID' }), 'fictional/Chat')
    await user.click(form.getByRole('button', { name: 'Register' }))

    await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledOnce())
    expect(api.registerModelEndpoint.mock.calls[0][0]).toMatchObject({
      endpoint: 'https://vllm.models.plant.internal:8443', environment: 'production',
      selfHosted: { runtimeId: 'runtime_1', server: 'vllm', protection: 'apiKey', approvedAddress: 'vllm.models.plant.internal:8443' },
    })
    expect(api.createPublication).not.toHaveBeenCalled()
  })

  it('asks again when the address changes after it was approved', async () => {
    const user = userEvent.setup()
    const form = await openTab(user)
    await user.selectOptions(form.getByRole('combobox', { name: 'Self-hosted gateway' }), 'runtime_1')
    await paste(user, form.getByRole('textbox', { name: 'Server address' }), 'https://vllm.plant.internal:8443')
    await user.click(form.getByRole('checkbox'))
    expect(form.getByRole('checkbox')).toBeChecked()
    await paste(user, form.getByRole('textbox', { name: 'Server address' }), 'https://other.plant.internal:8443')
    expect(form.getByRole('checkbox', { name: /other\.plant\.internal\s?:8443/ })).not.toBeChecked()
    // The browser stops the form at an empty required field, so fill the rest in.
    await paste(user, form.getByRole('textbox', { name: 'Key Vault secret URI' }), 'https://fictional.vault.azure.net/secrets/vllm')
    await paste(user, form.getByRole('textbox', { name: 'Model 1 ID' }), 'fictional/Chat')
    await user.click(form.getByRole('button', { name: 'Register' }))
    expect(form.getByRole('alert')).toHaveTextContent('Tick to approve this address before you register it.')
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()
  })

  it('refuses this machine and plain HTTP while the address is typed', async () => {
    const user = userEvent.setup()
    const form = await openTab(user)
    await user.selectOptions(form.getByRole('combobox', { name: 'Self-hosted gateway' }), 'runtime_1')
    await paste(user, form.getByRole('textbox', { name: 'Server address' }), 'https://localhost:8000')
    expect(form.getByText('A loopback address is never allowed.')).toBeVisible()
    await paste(user, form.getByRole('textbox', { name: 'Server address' }), 'http://vllm.plant.internal:8000')
    expect(form.getByText('The address must use HTTPS.')).toBeVisible()
    expect(form.getByRole('checkbox')).toBeDisabled()
  })

  it('makes a server without a key say what keeps other callers out', async () => {
    const user = userEvent.setup()
    const form = await openTab(user)
    await user.selectOptions(form.getByRole('combobox', { name: 'Model server' }), 'nim')
    expect(form.queryByRole('textbox', { name: 'Key Vault secret URI' })).not.toBeInTheDocument()
    expect(form.getByRole('textbox', { name: 'Client certificate ID in API Management' })).toBeVisible()
    await user.click(form.getByRole('radio', { name: /The network\./ }))
    expect(form.queryByRole('textbox', { name: 'Client certificate ID in API Management' })).not.toBeInTheDocument()
    expect(form.getByText('Your word isn’t enough for this one')).toBeVisible()
    // vLLM checks a key itself, so going back to it brings the key back.
    await user.selectOptions(form.getByRole('combobox', { name: 'Model server' }), 'vllm')
    expect(form.queryByRole('radio', { name: /The network\./ })).not.toBeInTheDocument()
    expect(form.getByRole('textbox', { name: 'Key Vault secret URI' })).toBeVisible()
  })

  it('shows the approved gateway, address and protection on the endpoint page', async () => {
    api.listModelEndpoints.mockResolvedValue([server])
    renderPage(`/models?tab=endpoints&selected=${server.id}`)
    const panel = within(await screen.findByRole('region', { name: 'Approved gateway' }))
    expect(panel.getByRole('heading', { name: 'Only plant-edge may call this server' })).toBeVisible()
    expect(panel.getByText('nim.models.plant.internal:8443')).toBeVisible()
    expect(panel.getByText('No key · client certificate (plant-edge-client)')).toBeVisible()
    expect(panel.getByText('2 gateway checks not proven')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Check configuration' })).toBeVisible()
    expect(screen.queryByText('Host managed identity')).not.toBeInTheDocument()
  })

  it('changes how a keyless server is protected without touching its address', async () => {
    const user = userEvent.setup()
    api.listModelEndpoints.mockResolvedValue([server])
    api.updateModelEndpoint.mockResolvedValue(server)
    renderPage(`/models?tab=endpoints&selected=${server.id}&mode=edit&workbench=${encodeURIComponent('/models:endpoints')}`)
    const editor = within(await screen.findByRole('region', { name: 'Edit Plant NIM' }))
    expect(editor.queryByRole('radio', { name: /An API key/ })).not.toBeInTheDocument()
    await user.click(editor.getByRole('radio', { name: /The network\./ }))
    expect(editor.getByText(/needs a new review and Apply/)).toBeVisible()
    await user.click(editor.getByRole('button', { name: 'Save endpoint' }))
    await waitFor(() => expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_nim', {
      name: 'Plant NIM', selfHosted: { protection: 'networkBoundary' },
    }))
  })
})
