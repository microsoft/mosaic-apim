import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import type { CostCenter, Gateway, ModelDiscoveryRun, ModelEndpoint, ModelProposalContext, ModelProposalDetail } from '../types'
import { ModelDiscoveryWorkbench } from './ModelDiscoveryWorkbench'

const api = vi.hoisted(() => ({
  listModelProposals: vi.fn(),
  getModelProposal: vi.fn(),
  discoverModelChanges: vi.fn(),
  saveModelProposalContext: vi.fn(),
  listGateways: vi.fn(),
  listCostCenters: vi.fn(),
}))
vi.mock('../api', () => ({ useMosaicApi: () => api }))
vi.mock('../environments', () => ({
  useEnvironmentCatalog: () => ({ data: { environments: [{ key: 'development', displayName: 'Development' }, { key: 'production', displayName: 'Production' }] } }),
}))

const endpoint: ModelEndpoint = {
  id: 'endpoint_demo', tenantId: 'demo', name: 'Fictional Azure account',
  provider: 'azureOpenAi', endpoint: 'https://fictional.openai.azure.com/',
  environment: null, authMode: 'managedIdentity', managementMode: 'observe', status: 'connected',
  access: { canRead: true, evaluation: 'effectivePermissions', missingActions: [] },
  runtimeAccess: [], capabilities: { managementApiVersion: '2024-10-01', notes: [] },
  inventory: { deployments: 0, availableModels: 0, succeededDeployments: 0, deprecatedDeployments: 0 },
  createdAt: '', updatedAt: '',
}
const time = '2026-10-01T12:00:00Z'
const evidence: ModelDiscoveryRun = {
  id: 'discoveryrun_demo', status: 'complete',
  source: { provider: 'azureOpenAi', cloud: 'commercial', location: 'eastus2', accountScope: 'fictional', connectionId: null, apiVersion: '2024-10-01' },
  rulesRevision: 'model-lifecycle/1', startedAt: time, completedAt: time,
  catalogObservedAt: time, deploymentsObservedAt: time, findings: [],
}
const proposal: ModelProposalDetail = {
  id: 'modelproposal_demo', model: { modelName: 'gpt-4o', modelFormat: 'OpenAI', modelVersion: '2024-11-20' },
  listed: true, change: 'new', deploymentStatus: 'notObserved', contextRevision: 0,
  evidence, evidenceDigest: 'a'.repeat(64), evidenceCurrent: true,
  lifecycleStatus: null, deployments: [], publications: [], pools: [], savedContext: null,
  contextStatus: 'notSaved', contextNotes: [], runtimeFreshness: null,
  runtimeCheckedAt: null, runtimeRulesRevision: null,
}

const center = (id: string, name: string, builtIn = false) => ({ id, name, code: id, builtIn }) as CostCenter
const gateway = (id: string, name: string, environment: string) => ({ id, name, environment }) as Gateway
const withDraft = (context: ModelProposalContext, revision = 1): ModelProposalDetail => ({
  ...proposal, contextRevision: revision, contextStatus: 'recorded', savedContext: { context, revision, updatedAt: time },
})
const versionRow = { name: /gpt-4o.*2024-11-20/ }

function openWorkbench() {
  const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={cache}><MemoryRouter>
    <ModelDiscoveryWorkbench endpoint={endpoint} onClose={vi.fn()} />
  </MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  vi.resetAllMocks()
  api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: evidence, lastComplete: evidence, evidenceCurrent: true, items: [proposal],
  })
  api.getModelProposal.mockResolvedValue(proposal)
  api.listGateways.mockResolvedValue([gateway('gw_dev', 'Dev gateway', 'development'), gateway('gw_prod', 'Prod gateway', 'production')])
  api.listCostCenters.mockResolvedValue([center('finance', 'Finance'), center('general', 'General', true), center('support', 'Support')])
  api.discoverModelChanges.mockResolvedValue(evidence)
})

it('reads saved evidence until triggered, and starts a draft from General only', async () => {
  const user = userEvent.setup()
  openWorkbench()
  const row = await screen.findByRole('button', versionRow)
  expect(screen.getByText('Not deployed')).toBeVisible()
  expect(screen.getByText('Not published')).toBeVisible()
  expect(screen.getByText('No access')).toBeVisible()
  expect(api.discoverModelChanges).not.toHaveBeenCalled()
  await user.click(row)

  expect(await screen.findByText('Not saved yet')).toBeVisible()
  expect(screen.getByRole('checkbox', { name: 'General (built in)' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: 'Finance' })).not.toBeChecked()
  await user.click(screen.getByRole('checkbox', { name: 'Finance' }))
  await user.selectOptions(screen.getByRole('combobox', { name: 'Environment' }), 'development')
  expect(screen.getByText('You have unsaved changes')).toBeVisible()

  const context = { environment: 'development', gatewayId: null, allCostCenters: false, costCenterIds: ['general', 'finance'] }
  api.saveModelProposalContext.mockResolvedValue(withDraft(context))
  api.getModelProposal.mockResolvedValue(withDraft(context))
  await user.click(screen.getByRole('button', { name: 'Save draft' }))
  expect(api.saveModelProposalContext).toHaveBeenCalledWith(endpoint.id, proposal.id, {
    ...context, evidenceRunId: evidence.id, evidenceDigest: proposal.evidenceDigest, expectedRevision: 0,
  })
  expect(await screen.findByRole('button', { name: 'Draft saved' })).toBeDisabled()
  expect(screen.getByText(/^Saved /)).toBeVisible()
  expect(api.discoverModelChanges).not.toHaveBeenCalled()
})

it('takes every cost center, all but one, or none', async () => {
  const user = userEvent.setup()
  openWorkbench()
  await user.click(await screen.findByRole('button', versionRow))
  const all = await screen.findByRole('checkbox', { name: /^All cost centers/ })
  const save = screen.getByRole('button', { name: 'Save draft' })
  const sent = () => api.saveModelProposalContext.mock.calls.at(-1)![2]
  api.saveModelProposalContext.mockRejectedValue(new Error('Kept open for the next choice'))

  await user.click(all)
  for (const name of ['General (built in)', 'Finance', 'Support']) expect(screen.getByRole('checkbox', { name })).toBeChecked()
  await user.click(save)
  expect(sent()).toMatchObject({ allCostCenters: true, costCenterIds: [] })

  await waitFor(() => expect(screen.getByRole('checkbox', { name: 'Support' })).toBeEnabled())
  await user.click(screen.getByRole('checkbox', { name: 'Support' }))
  await user.click(save)
  expect(sent()).toMatchObject({ allCostCenters: false, costCenterIds: ['finance', 'general'] })

  await waitFor(() => expect(screen.getByRole('checkbox', { name: 'Finance' })).toBeEnabled())
  await user.click(screen.getByRole('checkbox', { name: 'Finance' }))
  await user.click(screen.getByRole('checkbox', { name: 'General (built in)' }))
  await user.click(save)
  expect(sent()).toMatchObject({ allCostCenters: false, costCenterIds: [] })
})

it('asks before leaving unsaved changes and can discard them', async () => {
  const user = userEvent.setup()
  openWorkbench()
  const row = await screen.findByRole('button', versionRow)
  await user.click(row)
  await user.click(await screen.findByRole('checkbox', { name: 'Finance' }))
  await user.click(row)
  await user.click(await screen.findByRole('button', { name: 'Stay' }))
  expect(await screen.findByRole('checkbox', { name: 'Finance' })).toBeChecked()
  await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
  expect(screen.getByRole('checkbox', { name: 'Finance' })).not.toBeChecked()
  await user.click(row)
  await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Finance' })).not.toBeInTheDocument())
  expect(api.saveModelProposalContext).not.toHaveBeenCalled()
})

it('offers gateways in the chosen environment and refuses a mismatch', async () => {
  const user = userEvent.setup()
  api.getModelProposal.mockResolvedValue(withDraft({
    environment: 'development', gatewayId: 'gw_dev', allCostCenters: false, costCenterIds: [],
  }))
  openWorkbench()
  await user.click(await screen.findByRole('button', versionRow))
  expect(await screen.findByRole('option', { name: 'Dev gateway' })).toBeInTheDocument()
  expect(screen.queryByRole('option', { name: 'Prod gateway' })).not.toBeInTheDocument()
  await user.selectOptions(screen.getByRole('combobox', { name: 'Environment' }), 'production')
  expect(screen.getByText('This gateway is Development. Choose a Production gateway.')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Save draft' })).toBeDisabled()
  await user.selectOptions(screen.getByRole('combobox', { name: /Gateway/ }), 'gw_prod')
  expect(screen.getByRole('button', { name: 'Save draft' })).toBeEnabled()
})

it('shows a pool that already serves the deployment, and filters versions', async () => {
  const user = userEvent.setup()
  const pooled = {
    ...proposal, id: 'pooled', change: 'unchanged' as const, deploymentStatus: 'observed' as const,
    model: { ...proposal.model, modelName: 'o3-mini' }, deployments: [{ name: 'o3', provisioningState: 'Succeeded' }],
    pools: [{ id: 'pool', displayName: 'Shared chat', gatewayId: 'gw_dev', drained: false, appliedBackendRecorded: true }],
  }
  api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: evidence, lastComplete: evidence, evidenceCurrent: true, items: [proposal, pooled],
  })
  openWorkbench()
  expect(await screen.findByText('In pool Shared chat')).toBeVisible()
  expect(screen.getByText('By existing grants')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'New or changed (1)' }))
  expect(screen.queryByText('o3-mini')).not.toBeInTheDocument()
  expect(screen.getByRole('button', versionRow)).toBeVisible()
})

it('labels historical evidence after a partial scan and blocks saving', async () => {
  api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: { ...evidence, status: 'partial' },
    lastComplete: evidence, evidenceCurrent: false, items: [proposal],
  })
  api.getModelProposal.mockResolvedValue({ ...proposal, evidenceCurrent: false })
  openWorkbench()
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', versionRow))
  expect(await screen.findByText(/Showing the last complete read/)).toBeVisible()
  expect(await screen.findByRole('button', { name: 'Save draft' })).toBeDisabled()
  expect(screen.getByRole('checkbox', { name: 'Finance' })).toBeDisabled()
  expect(api.discoverModelChanges).not.toHaveBeenCalled()
})

it.each([['commercial', 'Commercial'], ['government', 'Azure Government']] as const)('names the cloud a %s version was read in', async (cloud, label) => {
  const user = userEvent.setup()
  api.getModelProposal.mockResolvedValue({ ...proposal, evidence: { ...evidence, source: { ...evidence.source, cloud } } })
  openWorkbench()
  await user.click(await screen.findByRole('button', versionRow))
  expect(await screen.findByText(`Azure account catalog · eastus2 · ${label}`)).toBeVisible()
})

it('says why an endpoint cannot be read, and offers no read', async () => {
  const unsupportedReason = 'This endpoint was registered with an API key.'
  api.listModelProposals.mockResolvedValue({
    supported: false, unsupportedReason, latestAttempt: null, lastComplete: null, evidenceCurrent: false, items: [],
  })
  openWorkbench()
  expect(await screen.findByText(unsupportedReason)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
})

it('retries an unconfirmed request but starts a fresh scan after its terminal status is observed', async () => {
  const user = userEvent.setup()
  api.discoverModelChanges.mockRejectedValueOnce(new Error('Connection lost'))
    .mockRejectedValueOnce(new Error('Connection lost'))
  openWorkbench()
  const discover = await screen.findByRole('button', { name: 'Discover changes' })
  await user.click(discover)
  await waitFor(() => expect(discover).toBeEnabled())
  const requestId = api.discoverModelChanges.mock.calls[0][1]
  const running = { ...evidence, id: 'new-run', requestId, status: 'running' }
  api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: running, lastComplete: evidence, evidenceCurrent: false, items: [],
  })

  await user.click(discover)
  expect(api.discoverModelChanges).toHaveBeenLastCalledWith(endpoint.id, requestId)
  const check = await screen.findByRole('button', { name: 'Check discovery status' })
  const complete = { ...running, status: 'complete' }
  api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: complete, lastComplete: complete, evidenceCurrent: true, items: [],
  })
  await user.click(check)
  expect(api.discoverModelChanges).toHaveBeenCalledTimes(2)
  await user.click(await screen.findByRole('button', { name: 'Discover changes' }))
  expect(api.discoverModelChanges).toHaveBeenCalledTimes(3)
  expect(api.discoverModelChanges.mock.calls[2][1]).not.toBe(requestId)
})
