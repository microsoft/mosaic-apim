import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { CostCenter, Gateway, ModelDiscoveryRun, ModelEndpoint, ModelProposalContext, ModelProposalDetail } from '../types'
import { ModelDiscoveryWorkbench } from './ModelDiscoveryWorkbench'

const api = vi.hoisted(() => ({
  listModelProposals: vi.fn(),
  getModelProposal: vi.fn(),
  discoverModelChanges: vi.fn(),
  saveModelProposalContext: vi.fn(),
  updateModelEndpoint: vi.fn(),
  listBedrockKeys: vi.fn(),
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

function openWorkbench(shown: ModelEndpoint = endpoint) {
  const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={cache}><MemoryRouter>
    <ModelDiscoveryWorkbench endpoint={shown} onClose={vi.fn()} />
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
    pools: [{ id: 'pool', displayName: 'Shared chat', gatewayId: 'gw_dev', drained: false, servesModel: true }],
  }
  api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: evidence, lastComplete: evidence, evidenceCurrent: true, items: [proposal, pooled],
  })
  openWorkbench()
  expect(await screen.findByText('In pool Shared chat')).toBeVisible()
  expect(screen.getByText('By existing grants')).toBeVisible()
  expect(screen.getByText('Applied on 1 gateway')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'New or changed (1)' }))
  expect(screen.queryByText('o3-mini')).not.toBeInTheDocument()
  expect(screen.getByRole('button', versionRow)).toBeVisible()
})

it("gives no access through a pool that doesn't serve the version yet, and counts a gateway once", async () => {
  const pool = { id: 'pool', displayName: 'Shared chat', gatewayId: 'gw_dev', drained: false, servesModel: false }
  const published = (deploymentName: string) => ({ gatewayId: 'gw_dev', deploymentName, status: 'applied', appliedApiRecorded: true })
  const open = (changes: object) => {
    cleanup()
    api.listModelProposals.mockResolvedValue({
      supported: true, latestAttempt: evidence, lastComplete: evidence, evidenceCurrent: true,
      items: [{ ...proposal, deploymentStatus: 'observed' as const, deployments: [{ name: 'o3', provisioningState: 'Succeeded' }], ...changes }],
    })
    openWorkbench()
  }
  open({ pools: [pool] })
  expect(await screen.findByText('In pool Shared chat')).toBeVisible()
  expect(screen.getByText('Not published')).toBeVisible()
  expect(screen.getByText('No access')).toBeVisible()
  open({ pools: [{ ...pool, servesModel: true }], publications: [published('o3'), published('o3-second')] })
  expect(await screen.findByText('Applied on 1 gateway')).toBeVisible()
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

describe('a provider reached with its own API key', () => {
  const declared = (id: string) => ({ deploymentName: id, modelName: id, apiShape: 'anthropicMessages' as const, declaredAt: time })
  const claude = (enabled: boolean | null, ...ids: string[]): ModelEndpoint => ({
    ...endpoint, name: 'Claude research', provider: 'anthropic', authMode: 'apiKey', endpoint: 'https://api.anthropic.com/',
    modelList: enabled === null ? null : { enabled, changedBy: 'admin', changedAt: time },
    declaredDeployments: ids.map(declared),
  })
  const listEvidence: ModelDiscoveryRun = {
    ...evidence, source: { ...evidence.source, provider: 'anthropic', location: null, accountScope: 'api.anthropic.com' },
  }
  const model = (id: string, overrides: Partial<ModelProposalDetail> = {}): ModelProposalDetail => ({
    ...proposal, id: `modelproposal_${id}`, model: { modelFormat: 'Anthropic', modelName: id, modelVersion: id },
    displayName: `Name of ${id}`, lifecycleStatus: 'active', change: 'unchanged', evidence: listEvidence, ...overrides,
  })
  const isDeclared = (id: string) => ({ deploymentStatus: 'observed' as const, deployments: [{ name: id, provisioningState: null }] })
  const show = (...items: ModelProposalDetail[]) => api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: listEvidence, lastComplete: listEvidence, evidenceCurrent: true, items,
  })
  const never = () => api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: null, lastComplete: null, evidenceCurrent: false, items: [],
  })
  const theSwitch = () => screen.findByRole('switch', { name: "Let MOSAIC read Anthropic's model list" })

  it('offers nothing to turn on where the key is kept in Azure Government', async () => {
    const reason = "Reading a provider's model list takes the endpoint's API key, and MOSAIC never reads a key kept in Azure Government."
    api.listModelProposals.mockResolvedValue({
      supported: false, unsupportedReason: reason, latestAttempt: null, lastComplete: null, evidenceCurrent: false, items: [],
    })
    openWorkbench({ ...claude(null, 'claude-sonnet-5-6'), azureCloud: 'government' })
    expect(await screen.findByText(reason)).toBeVisible()
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
  })

  it('is off until an administrator confirms what is sent and kept', async () => {
    const user = userEvent.setup()
    never()
    api.updateModelEndpoint.mockResolvedValue(claude(true))
    openWorkbench(claude(null))
    expect(await theSwitch()).not.toBeChecked()
    expect(await screen.findByText("MOSAIC doesn't read this endpoint's model list")).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()

    await user.click(await theSwitch())
    const dialog = await screen.findByRole('dialog')
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()
    for (const text of [/api\.anthropic\.com/, /ID, name and status, and its release, deprecation and retirement dates/,
      /isn't proof that this key can call it/, /never sends it on a schedule/]) {
      expect(within(dialog).getByText(text)).toBeVisible()
    }
    await user.click(within(dialog).getByRole('button', { name: 'Turn on' }))
    expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_demo', { readModelList: true })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.discoverModelChanges).not.toHaveBeenCalled()
  })

  it('changes nothing when the confirmation is cancelled, and turns off without one', async () => {
    const user = userEvent.setup()
    never()
    api.updateModelEndpoint.mockResolvedValue(claude(false))
    openWorkbench(claude(false))
    await user.click(await theSwitch())
    await user.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()
    cleanup()

    openWorkbench(claude(true))
    expect(await screen.findByRole('button', { name: 'Discover changes' })).toBeEnabled()
    await user.click(await theSwitch())
    expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_demo', { readModelList: false })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('tells listed and declared models apart, and says what changed', async () => {
    show(
      model('claude-new', { change: 'new' }),
      model('claude-both', { ...isDeclared('claude-both'), change: 'changed', retirementAdded: true, retiresOn: '2027-02-14' }),
      model('claude-alias', { ...isDeclared('claude-alias'), listed: false, change: 'deploymentOnly', displayName: null, lifecycleStatus: null }),
      model('claude-gone', { listed: false, change: 'unlisted' }),
    )
    openWorkbench(claude(true, 'claude-both', 'claude-alias', 'claude-later'))
    const row = async (name: RegExp) => within((await screen.findByRole('rowheader', { name })).closest('tr')!)

    const fresh = await row(/claude-new/)
    expect(fresh.getByText('New on the list')).toBeVisible()
    expect(fresh.getByText('Listed by Anthropic')).toBeVisible()
    expect(fresh.queryByText('Declared by you')).not.toBeInTheDocument()
    const both = await row(/claude-both/)
    expect(both.getByText('Retirement date added')).toBeVisible()
    expect(both.getByText('Listed by Anthropic')).toBeVisible()
    expect(both.getByText('Declared by you')).toBeVisible()
    // The day the provider gave, wherever the browser is.
    expect(both.getByText(/^Retires .*14.*2027/)).toBeVisible()
    const alias = await row(/claude-alias/)
    expect(alias.getByText('Not on the list as written')).toBeVisible()
    expect(alias.queryByText('Listed by Anthropic')).not.toBeInTheDocument()
    expect((await row(/claude-gone/)).getAllByText('No longer listed')).toHaveLength(2)
    // Declared after the read, so there is no record to open and nothing is claimed about it.
    const later = await row(/claude-later/)
    expect(later.getByText('Not on the last list')).toBeVisible()
    expect(later.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByText('Azure deployment')).not.toBeInTheDocument()
  })

  it('keeps the last list when reading is turned off, and says so', async () => {
    show(model('claude-one'))
    openWorkbench(claude(false))
    expect(await screen.findByText(/Reading is turned off, so this is the last list MOSAIC read/)).toBeVisible()
    expect(screen.getByRole('rowheader', { name: /claude-one/ })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
  })

  it('says where a model came from, and what a draft leaves to do', async () => {
    const user = userEvent.setup()
    show(model('claude-one'))
    api.getModelProposal.mockResolvedValue(model('claude-one', { releasedOn: '2026-10-06', retiresOn: '2027-02-14' }))
    openWorkbench(claude(true))
    await user.click(await screen.findByRole('button', { name: /claude-one/ }))
    expect(await screen.findByText("Anthropic's model list · api.anthropic.com")).toBeVisible()
    expect(screen.getByText(/^Released .*2026\. Retires .*2027\.$/)).toBeVisible()
    expect(screen.getByText(/Someone still has to declare it, publish it, and grant access/)).toBeVisible()
    expect(screen.queryByText(/Azure account catalog/)).not.toBeInTheDocument()
  })

  it("says an OpenAI fine-tuned model's ID can name the organization", async () => {
    const user = userEvent.setup()
    never()
    openWorkbench({ ...claude(null), provider: 'openAi', endpoint: 'https://eu.api.openai.com/' })
    await user.click(await screen.findByRole('switch', { name: "Let MOSAIC read OpenAI's model list" }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/can include your organization's name/)).toBeVisible()
    expect(within(dialog).getByText(/eu\.api\.openai\.com/)).toBeVisible()
  })
})

describe('AWS Bedrock, read with the role that renews its key', () => {
  const ROLE = 'arn:aws:iam::111122223333:role/fictional-keys'
  const SONNET = 'anthropic.claude-example-5-v1:0'
  const bedrock = (modelList: ModelEndpoint['modelList'], ...ids: string[]): ModelEndpoint => ({
    ...endpoint, name: 'Fictional Bedrock', provider: 'awsBedrock', authMode: 'apiKey',
    endpoint: 'https://bedrock-runtime.us-west-2.amazonaws.com/', modelList,
    declaredDeployments: ids.map(id => ({ deploymentName: id, modelName: 'claude-example-5', apiShape: 'anthropicMessages' as const, declaredAt: time })),
  })
  const on = { enabled: true, changedBy: 'admin', changedAt: time, roleArn: ROLE, renewalId: 'renewal-1' }
  const renews = (roleArn: string | null, renewalId = 'renewal-1') => api.listBedrockKeys.mockResolvedValue([{
    endpointId: 'endpoint_demo', renewal: roleArn ? 'on' : 'off', roleArn, renewalId: roleArn ? renewalId : null,
    checkedAt: time, recordedSince: null, revision: 0,
  }])
  const run: ModelDiscoveryRun = {
    ...evidence,
    source: { ...evidence.source, provider: 'awsBedrock', location: 'us-west-2', accountScope: 'bedrock.us-west-2.amazonaws.com', readAs: ROLE },
  }
  const model = (id: string, overrides: Partial<ModelProposalDetail> = {}): ModelProposalDetail => ({
    ...proposal, id: `modelproposal_${id}`, model: { modelFormat: 'Anthropic', modelName: id, modelVersion: id },
    displayName: `Name of ${id}`, lifecycleStatus: 'ACTIVE', change: 'unchanged', evidence: run, profiles: [`us.${id}`], ...overrides,
  })
  const show = (...items: ModelProposalDetail[]) => api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: run, lastComplete: run, evidenceCurrent: true, items,
  })
  const never = () => api.listModelProposals.mockResolvedValue({
    supported: true, latestAttempt: null, lastComplete: null, evidenceCurrent: false, items: [],
  })
  const theSwitch = () => screen.findByRole('switch', { name: "Let MOSAIC read AWS's model list" })

  it('names the role, what is kept and the permissions before it is turned on', async () => {
    const user = userEvent.setup()
    never()
    renews(ROLE)
    api.updateModelEndpoint.mockResolvedValue(bedrock(on))
    openWorkbench(bedrock(null))
    expect(await theSwitch()).not.toBeChecked()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
    await user.click(await theSwitch())
    const dialog = within(await screen.findByRole('dialog'))
    // The whole ARN, because roles in two AWS accounts can share a name.
    expect(dialog.getByText(ROLE)).toBeVisible()
    for (const text of [/sends no API key, and it runs no model/, /the day it stops working/,
      /isn't proof that this account can call it/, /never reads it on a schedule/,
      /keys made from this role could read the list too/, /hasn't been proven with a live AWS account/]) {
      expect(dialog.getByText(text)).toBeVisible()
    }
    // The API writes the same statement into the role's policy.
    expect(JSON.parse(dialog.getByLabelText('Permissions to add').textContent!)).toEqual({
      Effect: 'Allow', Action: ['bedrock:ListFoundationModels', 'bedrock:ListInferenceProfiles'], Resource: '*',
    })
    expect(dialog.queryByText(/first permissions on AWS's main Bedrock service/)).not.toBeInTheDocument()
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()
    await user.click(dialog.getByRole('button', { name: 'Turn on' }))
    expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_demo', { readModelList: true, modelListRole: ROLE })
    // What the page has may be another role's, so it's asked for again.
    await waitFor(() => expect(api.listModelProposals).toHaveBeenCalledTimes(2))
  })

  it('keeps the confirmation open and says why when another role renews the key by then', async () => {
    const user = userEvent.setup()
    never()
    renews(ROLE)
    api.updateModelEndpoint.mockRejectedValue(new Error('Another AWS role renews this key now.'))
    openWorkbench(bedrock(null))
    await user.click(await theSwitch())
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn on' }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(await dialog.findByText("MOSAIC didn't save this setting")).toBeVisible()
    expect(dialog.getByText(ROLE)).toBeVisible()
  })

  it("says so where they're the role's first permissions on Bedrock itself", async () => {
    const user = userEvent.setup()
    never()
    renews(ROLE)
    openWorkbench({ ...bedrock(null), endpoint: 'https://bedrock-mantle.us-west-2.api.aws/' })
    await user.click(await theSwitch())
    expect(within(await screen.findByRole('dialog')).getByText(/first permissions on AWS's main Bedrock service/)).toBeVisible()
  })

  it('has no switch without a role, and keeps the last list', async () => {
    never()
    renews(null)
    openWorkbench(bedrock(null))
    expect(await screen.findByText('This endpoint has no AWS role')).toBeVisible()
    expect(screen.getByText('Renew automatically')).toBeVisible()
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
    expect(screen.queryByText("MOSAIC doesn't read this endpoint's model list")).not.toBeInTheDocument()
    cleanup()

    show(model(SONNET))
    openWorkbench(bedrock(on))
    expect(await screen.findByText(/Reading is turned off, so this is the last list/)).toBeVisible()
    expect(screen.getByRole('rowheader', { name: new RegExp(SONNET) })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
  })

  it('is off again once another role renews the key', async () => {
    never()
    renews('arn:aws:iam::111122223333:role/newer-role')
    openWorkbench(bedrock(on))
    expect(await theSwitch()).not.toBeChecked()
    expect(screen.getByText(/turned on for AWS role arn:aws:iam::111122223333:role\/fictional-keys, and arn:aws:iam::111122223333:role\/newer-role renews/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
    cleanup()

    // The same role, after renewal was turned off and on.
    renews(ROLE, 'renewal-2')
    openWorkbench(bedrock(on))
    expect(await theSwitch()).not.toBeChecked()
    expect(screen.getByText(/Key renewal was changed after this was turned on/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Discover changes' })).not.toBeInTheDocument()
  })

  it('shows a declared profile on its model, and when the model stops working', async () => {
    const user = userEvent.setup()
    const OLD = 'anthropic.claude-example-3-v1:0'
    const old = model(OLD, {
      lifecycleStatus: 'LEGACY', retiresOn: '2027-02-14', retirementAdded: true, change: 'changed',
      deploymentStatus: 'observed', deployments: [{ name: `us.${OLD}`, provisioningState: null }],
    })
    show(model(SONNET, { profiles: [`us.${SONNET}`, `global.${SONNET}`] }), old)
    api.getModelProposal.mockResolvedValue(old)
    renews(ROLE)
    openWorkbench(bedrock(on, `us.${OLD}`))
    expect(await screen.findByRole('button', { name: 'Discover changes' })).toBeEnabled()
    expect(screen.getByText(/AWS listed 2 Anthropic models and 3 inference profiles in us-west-2/)).toBeVisible()
    const row = within(screen.getByRole('rowheader', { name: new RegExp(OLD) }).closest('tr')!)
    expect(row.getByText('End date added')).toBeVisible()
    expect(row.getByText('Listed by AWS')).toBeVisible()
    expect(row.getByText('Declared by you')).toBeVisible()
    expect(row.getByText('Legacy')).toBeVisible()
    expect(row.getByText(/^Stops working .*14.*2027/)).toBeVisible()
    // The declared profile is on its model's row, so it has none of its own.
    expect(screen.getAllByRole('rowheader')).toHaveLength(2)

    await user.click(screen.getByRole('button', { name: new RegExp(OLD) }))
    const profiles = within((await screen.findByRole('heading', { name: 'Inference profiles for this model' })).closest('section')!)
    expect(profiles.getByText(`us.${OLD}`)).toBeVisible()
    expect(profiles.getByText('Declared by you')).toBeVisible()
    expect(profiles.queryByText(/You declared the model's own ID/)).not.toBeInTheDocument()
    // The whole ARN, as in the confirmation.
    expect(screen.getByText(/us-west-2 · read with AWS role/)).toHaveTextContent(ROLE)
    // AWS gives a moment and MOSAIC keeps its day, so requests can already fail on that day.
    expect(screen.getByText(/end of life is .*14.*2027 \(UTC\)\. Requests to it can fail on or after that day/)).toBeVisible()
  })

  it("doesn't call a model that left the list current", async () => {
    const user = userEvent.setup()
    const gone = model(SONNET, { listed: false, change: 'unlisted', lifecycleStatus: null })
    show(gone)
    api.getModelProposal.mockResolvedValue(gone)
    renews(ROLE)
    openWorkbench(bedrock(on))
    await user.click(await screen.findByRole('button', { name: new RegExp(SONNET) }))
    const profiles = within((await screen.findByRole('heading', { name: 'Inference profiles for this model' })).closest('section')!)
    expect(profiles.getByText(/doesn't list this model any more/)).toBeVisible()
    expect(profiles.getByText('No longer listed')).toBeVisible()
    expect(profiles.queryByText('Listed by AWS')).not.toBeInTheDocument()
    expect(profiles.queryByText(/route to this model\./)).not.toBeInTheDocument()
  })

  it('says only what the last list says about an ID AWS has no entry for', async () => {
    const user = userEvent.setup()
    const typo = 'us.anthropic.claude-mistyped-v1:0'
    const unknown = model(typo, {
      listed: false, change: 'deploymentOnly', lifecycleStatus: null, displayName: null, profiles: [],
      deploymentStatus: 'observed', deployments: [{ name: typo, provisioningState: null }],
    })
    show(model(SONNET), unknown)
    api.getModelProposal.mockResolvedValue(unknown)
    renews(ROLE)
    openWorkbench(bedrock(on, typo))
    await user.click(await screen.findByRole('button', { name: new RegExp(typo) }))
    const section = within((await screen.findByRole('heading', { name: "Not on AWS's list" })).closest('section')!)
    expect(section.getByText(/AWS's list has no model or inference profile with that ID/)).toBeVisible()
    // It could have been listed before, so that's one of the reasons given.
    expect(section.getByText(/mistyped, no longer offered, or not offered in this region/)).toBeVisible()
    for (const claim of [/any more/, /No longer listed/, /model's own/, /routed to it/]) {
      expect(screen.queryByText(claim)).not.toBeInTheDocument()
    }
    expect(screen.queryByRole('heading', { name: 'Inference profiles for this model' })).not.toBeInTheDocument()
  })

  it('counts gateways, not the IDs published on them', async () => {
    const published = (name: string, gatewayId: string, appliedApiRecorded = true) =>
      ({ gatewayId, deploymentName: name, status: 'applied', appliedApiRecorded })
    const ids = [`us.${SONNET}`, `global.${SONNET}`]
    const row = (...publications: ModelProposalDetail['publications']) => {
      show(model(SONNET, { profiles: ids, deployments: ids.map(name => ({ name, provisioningState: null })), publications }))
      renews(ROLE)
      openWorkbench(bedrock(on, ...ids))
    }
    row(published(ids[0], 'gateway_a'), published(ids[1], 'gateway_a'), published(ids[1], 'gateway_c', false))
    expect(await screen.findByText('Applied on 1 gateway')).toBeVisible()
    cleanup()
    row(published(ids[0], 'gateway_a'), published(ids[1], 'gateway_b'))
    expect(await screen.findByText('Applied on 2 gateways')).toBeVisible()
  })

  it.each([
    ['AWS', () => bedrock(on, SONNET)],
    ['Anthropic', () => ({ ...bedrock({ ...on, roleArn: null }, SONNET), provider: 'anthropic' as const, endpoint: 'https://api.anthropic.com/' })],
    ['OpenAI', () => ({ ...bedrock({ ...on, roleArn: null }, SONNET), provider: 'openAi' as const, endpoint: 'https://api.openai.com/' })],
  ])("counts a gateway that serves the model only through a pool on %s's list", async (_, registered) => {
    const pool = (gatewayId: string, changes = {}) => ({
      id: `pool_${gatewayId}`, displayName: `Pool ${gatewayId}`, gatewayId, drained: false, servesModel: true, ...changes,
    })
    const open = (overrides: Partial<ModelProposalDetail>) => {
      cleanup()
      show(model(SONNET, { deployments: [{ name: SONNET, provisioningState: null }], publications: [], ...overrides }))
      renews(ROLE)
      openWorkbench(registered())
    }
    open({ pools: [pool('gateway_a')] })
    expect(await screen.findByText('Applied on 1 gateway')).toBeVisible()
    expect(screen.getByText('In pool Pool gateway_a')).toBeVisible()
    // Its own publication on the same gateway isn't another gateway.
    open({
      pools: [pool('gateway_a'), pool('gateway_b')],
      publications: [{ gatewayId: 'gateway_a', deploymentName: SONNET, status: 'applied', appliedApiRecorded: true }],
    })
    expect(await screen.findByText('Applied on 2 gateways')).toBeVisible()
    // The API says a pool serves nothing until an apply finishes, and once this deployment is drained.
    open({ pools: [pool('gateway_a', { servesModel: false }), pool('gateway_b', { drained: true, servesModel: false })] })
    expect(await screen.findByText('Not published')).toBeVisible()
  })

  it("doesn't call the model's own ID a profile", async () => {
    const user = userEvent.setup()
    const own = model(SONNET, { deploymentStatus: 'observed', deployments: [{ name: SONNET, provisioningState: null }] })
    show(own)
    api.getModelProposal.mockResolvedValue(own)
    renews(ROLE)
    openWorkbench(bedrock(on, SONNET))
    await user.click(await screen.findByRole('button', { name: new RegExp(SONNET) }))
    const profiles = within((await screen.findByRole('heading', { name: 'Inference profiles for this model' })).closest('section')!)
    expect(profiles.getAllByRole('listitem')).toHaveLength(1)
    expect(profiles.getByText(`You declared the model's own ID, ${SONNET}.`)).toBeVisible()
  })

  it("says why an endpoint can't have a role", async () => {
    api.listModelProposals.mockResolvedValue({
      supported: false, unsupportedReason: "MOSAIC can't renew this one's.", latestAttempt: null, lastComplete: null,
      evidenceCurrent: false, items: [],
    })
    renews(null)
    openWorkbench(bedrock(null))
    expect(await screen.findByText("MOSAIC can't renew this one's.")).toBeVisible()
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
    expect(screen.queryByText('This endpoint has no AWS role')).not.toBeInTheDocument()
  })
})
