import { FluentProvider, webLightTheme } from '@fluentui/react-components'
import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { specsWithMemberDrained } from '../pools'
import {
  anthropicPool,
  anthropicPoolDetail,
  anthropicPoolHealth,
  bedrockAnthropicPoolDetail,
  draftPool,
  governedAnthropicPool,
  governedAnthropicPoolDetail,
  keyedAnthropicPoolDetail,
  notConfiguredPoolHealth,
  observedGateway,
  poolGateway,
  poolPlan,
  poolRun,
} from '../test/pool-fixtures'
import type { ModelPoolDetail, PoolHealth, PublishRun } from '../types'
import { PoolDetailPage } from './PoolDetailPage'

const api = {
  getEnvironmentCatalog: vi.fn(),
  getModelPoolDetail: vi.fn(),
  listModelPoolRuns: vi.fn(),
  listGateways: vi.fn(),
  updateModelPool: vi.fn(),
  updatePoolModelCatalog: vi.fn(),
  deleteModelPool: vi.fn(),
  planModelPool: vi.fn(),
  planUnpublishModelPool: vi.fn(),
  applyModelPool: vi.fn(),
  unpublishModelPool: vi.fn(),
  getModelPoolRun: vi.fn(),
  getModelPoolLock: vi.fn(),
  recoverModelPool: vi.fn(),
  getModelPoolHealth: vi.fn(),
}

vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

const draftDetail: ModelPoolDetail = {
  ...anthropicPoolDetail,
  pool: draftPool,
  baseUrl: 'https://apim-contoso-ai.example.test/mosaic/pool-openai-chat',
  models: [],
  warnings: [],
}

type Entry = string | { pathname: string; state: unknown }

function renderPoolPage(entry: Entry = `/pools/${anthropicPool.id}`, includeUnrelatedMutation = false) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <FluentProvider theme={webLightTheme}>
        <MemoryRouter initialEntries={[entry]}>
          {includeUnrelatedMutation && <UnrelatedPendingMutation />}
          <Routes>
            <Route path="/pools" element={<p>Pool list</p>} />
            <Route path="/pools/:poolId" element={<PoolDetailPage />} />
          </Routes>
        </MemoryRouter>
      </FluentProvider>
    </QueryClientProvider>,
  )
}

function UnrelatedPendingMutation() {
  const mutation = useMutation({
    mutationKey: ['unrelated'],
    mutationFn: () => new Promise<void>(() => {}),
  })
  return <button onClick={() => mutation.mutate()}>Start unrelated operation</button>
}

const renderPage = renderPoolPage

describe('PoolDetailPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getEnvironmentCatalog.mockResolvedValue({
      environments: [],
      requireClassification: false,
      unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
      compatibility: [],
      updatedAt: null,
    })
    api.getModelPoolDetail.mockResolvedValue(anthropicPoolDetail)
    api.listModelPoolRuns.mockResolvedValue([poolRun])
    api.listGateways.mockResolvedValue([poolGateway])
    api.getModelPoolHealth.mockResolvedValue(notConfiguredPoolHealth)
    api.planModelPool.mockResolvedValue(poolPlan)
    api.planUnpublishModelPool.mockResolvedValue({ ...poolPlan, operation: 'unpublish' })
    api.getModelPoolRun.mockResolvedValue(poolRun)
  })

  it('saves catalog copy for the exact pool model without changing routing or reviewing a gateway plan', async () => {
    const user = userEvent.setup()
    const target = anthropicPool.models[0]
    api.updatePoolModelCatalog.mockImplementation(async (_poolId: string, modelId: string, payload: { summary: string | null }) => ({
      ...anthropicPool, models: anthropicPool.models.map((model) => model.id === modelId ? { ...model, ...payload } : model),
    }))
    renderPage(`/pools/${anthropicPool.id}?tab=models&filter=keep`)
    await user.click(await screen.findByRole('button', { name: `Edit catalog summary for ${target.displayName}` }))
    await user.type(screen.getByRole('textbox', { name: 'Catalog summary (optional)' }), 'Pool model public copy')
    await user.click(screen.getByRole('button', { name: 'Review summary' }))
    expect(api.updatePoolModelCatalog).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Save summary' }))
    await waitFor(() => expect(api.updatePoolModelCatalog).toHaveBeenCalledExactlyOnceWith(
      anthropicPool.id, target.id, { summary: 'Pool model public copy' },
    ))
    expect(await screen.findByText('Catalog summary saved.')).toBeVisible()
    expect(api.updateModelPool).not.toHaveBeenCalled()
    expect(api.planModelPool).not.toHaveBeenCalled()
    expect(api.applyModelPool).not.toHaveBeenCalled()
  })
  it.each(['unapplied model', 'different API', 'missing applied IDs'] as const)(
    'warns that a listed model is not published when it has %s',
    async (reason) => {
      const user = userEvent.setup()
      const model = governedAnthropicPool.models[0]
      const pool = {
        ...governedAnthropicPool,
        appliedModelIds: reason === 'unapplied model' ? ['previous-model'] :
          reason === 'missing applied IDs' ? undefined : [model.id],
        apiName: reason === 'different API' ? 'different-pool-api' : governedAnthropicPool.apiName,
      }
      api.getModelPoolDetail.mockResolvedValue({ ...governedAnthropicPoolDetail, pool })
      renderPage(`/pools/${pool.id}?tab=models`)
      await user.click(await screen.findByRole('button', { name: `Edit catalog summary for ${model.displayName}` }))
      expect(screen.getByText(/This offering is hidden/)).toBeVisible()
      await user.type(screen.getByRole('textbox', { name: 'Catalog summary (optional)' }), 'Public catalog draft')
      await user.click(screen.getByRole('button', { name: 'Review summary' }))
      expect(screen.getByText(/This offering is hidden/)).toBeVisible()
      expect(api.updatePoolModelCatalog).not.toHaveBeenCalled()
      expect(api.planModelPool).not.toHaveBeenCalled()
      expect(api.applyModelPool).not.toHaveBeenCalled()
    },
  )
  it('does not show an unpublished warning for an applied model on its matching pool API', async () => {
    const user = userEvent.setup()
    const model = governedAnthropicPool.models[0]
    api.getModelPoolDetail.mockResolvedValue(governedAnthropicPoolDetail)
    renderPage(`/pools/${governedAnthropicPool.id}?tab=models`)
    await user.click(await screen.findByRole('button', { name: `Edit catalog summary for ${model.displayName}` }))
    expect(screen.queryByText(/This offering is hidden/)).not.toBeInTheDocument()
  })

  it('refuses a direct edit workspace while a pool apply is in progress', async () => {
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail, pool: { ...anthropicPool, status: 'applying' } })
    renderPage(`/pools/${anthropicPool.id}?mode=edit`)
    expect(await screen.findByText('Pool changes are locked')).toBeVisible()
    expect(screen.queryByRole('region', { name: 'Edit Anthropic Claude' })).not.toBeInTheDocument()
    expect(api.updateModelPool).not.toHaveBeenCalled()
  })

  it.each(['publish', 'unpublish'] as const)('refuses a new %s review during another active run', async (mode) => {
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail, pool: { ...anthropicPool, status: 'applying' } })
    renderPage(`/pools/${anthropicPool.id}?mode=review&planAction=${mode}`)

    expect(await screen.findByRole('region', { name: 'Pool changes are locked' })).toBeVisible()
    expect(api.planModelPool).not.toHaveBeenCalled()
    expect(api.planUnpublishModelPool).not.toHaveBeenCalled()
    expect(api.applyModelPool).not.toHaveBeenCalled()
    expect(api.unpublishModelPool).not.toHaveBeenCalled()
  })

  it.each([
    ['publish', 'applying'], ['unpublish', 'applying'],
    ['publish', 'unknown'], ['unpublish', 'unknown'],
  ] as const)('keeps its %s run and navigation guard when pool refresh reports %s', async (mode, accessState) => {
    const user = userEvent.setup()
    const running: PublishRun = { ...poolRun, status: 'running', completedAt: null, durationMs: null, steps: [] }
    const apply = mode === 'publish' ? api.applyModelPool : api.unpublishModelPool
    const plan = mode === 'publish' ? api.planModelPool : api.planUnpublishModelPool
    apply.mockResolvedValue(running)
    let finishRun!: (run: PublishRun) => void
    api.getModelPoolRun.mockImplementationOnce(() => new Promise<PublishRun>((resolve) => { finishRun = resolve }))
    api.getModelPoolDetail.mockResolvedValueOnce(anthropicPoolDetail)
      .mockResolvedValue({ ...anthropicPoolDetail, pool: { ...anthropicPool,
        status: accessState === 'unknown' ? 'failed' : 'applying', accessState } })
    renderPage(`/pools/${anthropicPool.id}?mode=review&planAction=${mode}`)

    await user.click(await screen.findByRole('button', { name: mode === 'publish' ? 'Apply all pending changes' : 'Unpublish pool' }))

    await waitFor(() => expect(api.getModelPoolDetail).toHaveBeenCalledTimes(2))
    expect(await screen.findByText(mode === 'publish' ? 'Applying the plan for Anthropic Claude' : 'Unpublishing Anthropic Claude')).toBeVisible()
    expect(screen.queryByRole('region', { name: 'Pool changes are locked' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Back to pool' }))
    expect(await screen.findByRole('dialog', { name: 'Operation in progress' })).toBeVisible()
    await waitFor(() => expect(api.getModelPoolRun).toHaveBeenCalledWith(anthropicPool.id, running.id))

    await act(async () => finishRun(accessState === 'unknown' ? { ...poolRun, status: 'interrupted' } : poolRun))

    await waitFor(() => expect(screen.queryByRole('dialog', { hidden: true })).not.toBeInTheDocument())
    expect(await screen.findByText(accessState === 'unknown'
      ? `${mode === 'publish' ? 'Apply' : 'Unpublish'} interrupted. The gateway’s state is unknown.`
      : mode === 'publish' ? 'Apply finished' : 'Unpublish finished')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Back to pool' })).toBeEnabled()
    expect(plan).toHaveBeenCalledTimes(1)
    expect(apply).toHaveBeenCalledExactlyOnceWith(anthropicPool.id, poolPlan.id)
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByRole('heading', { name: 'Anthropic Claude', level: 1 })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Review changes' })).toBeDisabled()
  })

  it.each(['edit', 'publish', 'unpublish'] as const)('blocks a direct %s workspace with unknown access even without run history', async (mode) => {
    const user = userEvent.setup()
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail,
      pool: { ...anthropicPool, status: 'failed', accessState: 'unknown', lastRunId: null } })
    api.listModelPoolRuns.mockRejectedValue(new Error('Run history unavailable.'))
    api.getModelPoolLock.mockResolvedValue({ ownerId: 'publishrun_retained_owner' })
    api.recoverModelPool.mockResolvedValue({ ...poolRun, id: 'publishrun_retained_owner', status: 'interrupted' })
    renderPage(`/pools/${anthropicPool.id}?mode=${mode === 'edit' ? 'edit' : 'review'}&planAction=${mode}`)

    expect(await screen.findByText("The gateway's access state is unknown. Recover the interrupted run before editing or reviewing another plan.")).toBeVisible()
    expect(screen.queryByRole('region', { name: 'Edit Anthropic Claude' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Plan review' })).not.toBeInTheDocument()
    expect(screen.queryByText(/A plan is being applied/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Check recovery status (diagnostic only)' }))

    await waitFor(() => expect(api.recoverModelPool).toHaveBeenCalledExactlyOnceWith(anthropicPool.id, {
      runId: 'publishrun_retained_owner', confirmQuiesced: false,
    }))
    expect(api.getModelPoolLock).toHaveBeenCalledWith(anthropicPool.id)
    expect(api.updateModelPool).not.toHaveBeenCalled()
    expect(api.planModelPool).not.toHaveBeenCalled()
    expect(api.planUnpublishModelPool).not.toHaveBeenCalled()
    expect(api.applyModelPool).not.toHaveBeenCalled()
    expect(api.unpublishModelPool).not.toHaveBeenCalled()
  })

  it('blocks a legacy save-and-review entry with unknown access', async () => {
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail,
      pool: { ...anthropicPool, status: 'failed', accessState: 'unknown' } })
    api.listModelPoolRuns.mockResolvedValue([])
    renderPage({ pathname: `/pools/${anthropicPool.id}`, state: { openPlan: true } })

    expect(await screen.findByRole('region', { name: 'Pool changes are locked' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Check recovery status (diagnostic only)' })).toBeVisible()
    expect(api.planModelPool).not.toHaveBeenCalled()
  })

  it('locks every detail action for unknown access and does not claim saved changes are running', async () => {
    const user = userEvent.setup()
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail, unappliedChanges: true,
      pool: { ...anthropicPool, status: 'failed', accessState: 'unknown' } })
    api.listModelPoolRuns.mockResolvedValue([])
    renderPage(`/pools/${anthropicPool.id}?tab=models`)

    expect(await screen.findByText('The gateway’s access state is unknown.')).toBeVisible()
    expect(screen.getByText('Saved changes are not confirmed active')).toBeVisible()
    expect(screen.queryByText('Saved changes aren’t running yet')).not.toBeInTheDocument()
    expect(screen.getByText('Saved changes are not confirmed active. Recover the interrupted run before reviewing another plan.')).toBeVisible()
    for (const button of screen.getAllByRole('button', { name: 'Review changes' })) expect(button).toBeDisabled()
    for (const control of screen.getAllByRole('switch')) expect(control).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'More actions for Anthropic Claude' }))
    expect(await screen.findByRole('menuitem', { name: 'Edit' })).toHaveAttribute('aria-disabled', 'true')
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: 'Policy and runs' }))
    expect(screen.getByRole('button', { name: 'Unpublish' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'More lifecycle actions for Anthropic Claude' }))
    expect(await screen.findByRole('menuitem', { name: 'Remove MOSAIC record' })).toHaveAttribute('aria-disabled', 'true')
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: 'Access and connection' }))
    const access = await screen.findByRole('group', { name: 'Who can call it' })
    for (const control of within(access).getAllByRole('switch')) expect(control).toBeDisabled()
    expect(within(access).getByRole('button', { name: 'Turn on governed access' })).toBeDisabled()
    expect(api.updateModelPool).not.toHaveBeenCalled()
  })

  it('locks record removal for an unknown-state pool without recorded resources', async () => {
    api.getModelPoolDetail.mockResolvedValue({ ...draftDetail,
      pool: { ...draftPool, status: 'failed', accessState: 'unknown' } })
    api.listModelPoolRuns.mockResolvedValue([])
    renderPage(`/pools/${draftPool.id}?tab=plans`)

    expect(await screen.findByRole('button', { name: 'Remove MOSAIC record' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Review publish plan' })).toBeDisabled()
    expect(api.deleteModelPool).not.toHaveBeenCalled()
  })

  it('does not invent a recovery run or unlock unknown access when no write lock is held', async () => {
    const user = userEvent.setup()
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail,
      pool: { ...anthropicPool, status: 'failed', accessState: 'unknown', lastRunId: null } })
    api.listModelPoolRuns.mockImplementation(() => new Promise<PublishRun[]>(() => {}))
    api.getModelPoolLock.mockResolvedValue({ ownerId: null })
    renderPage(`/pools/${anthropicPool.id}?mode=review`)

    await user.click(await screen.findByRole('button', { name: 'Check recovery status (diagnostic only)' }))

    expect(await screen.findByText('No pool write lock is currently held.')).toBeVisible()
    expect(screen.getByRole('region', { name: 'Pool changes are locked' })).toBeVisible()
    expect(api.recoverModelPool).not.toHaveBeenCalled()
    expect(api.planModelPool).not.toHaveBeenCalled()
  })

  it('allows section changes while an unrelated mutation is pending', async () => {
    const user = userEvent.setup()
    renderPage(`/pools/${anthropicPool.id}`, true)

    await user.click(screen.getByRole('button', { name: 'Start unrelated operation' }))
    await user.click(screen.getByRole('button', { name: 'Models and deployments' }))

    expect(await screen.findByText('2 of 3 deployments active')).toBeVisible()
  })

  it('shows each model’s deployments, how the pool routes, and how callers connect', async () => {
    const user = userEvent.setup()
    renderPage()

    expect(await screen.findByRole('heading', { name: 'Anthropic Claude', level: 1 })).toBeVisible()
    expect(screen.getByText('Up to 3 retries, each on another deployment')).toBeVisible()
    expect(screen.getByText('200,000 tokens per minute, for each model')).toBeVisible()
    expect(api.getModelPoolHealth).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Models and deployments' }))
    expect(screen.getByRole('heading', { name: 'Claude Opus 4.5', level: 3 })).toBeVisible()
    expect(screen.getByText('2 of 3 deployments active')).toBeVisible()

    const deployments = screen.getByRole('table', { name: 'Deployments serving Claude Opus 4.5' })
    const [, eastUs2, northCentral, westUs3] = within(deployments).getAllByRole('row')
    expect(within(eastUs2).getByText('67% of requests')).toBeVisible()
    expect(within(northCentral).getByText('33% of requests')).toBeVisible()
    expect(within(westUs3).getByText('No requests')).toBeVisible()
    expect(within(westUs3).getByRole('switch', { name: 'Drain claude-opus-4-5 on foundry-westus3' })).toBeChecked()
    expect(within(eastUs2).getByRole('switch', { name: 'Drain claude-opus-4-5 on foundry-eastus2' })).not.toBeChecked()

    await user.click(screen.getByRole('button', { name: 'Access and connection' }))
    expect(screen.getByText(anthropicPoolDetail.baseUrl ?? '')).toBeVisible()
    expect(screen.getByText(/never see the deployments behind them/)).toBeVisible()
    expect(screen.getByText('Worth checking')).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Policy and runs' }))
    const runs = await screen.findByRole('table', { name: 'Pool runs' })
    const [, latest] = within(runs).getAllByRole('row')
    expect(within(latest).getByText('Publish')).toBeVisible()
    expect(within(latest).getByText('20.0 s')).toBeVisible()
    expect(within(latest).getByText('1 change')).toBeVisible()

    expect(screen.getByRole('button', { name: 'Review changes' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Unpublish' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'More lifecycle actions for Anthropic Claude' }))
    expect(await screen.findByRole('menuitem', { name: 'Remove MOSAIC record' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('places deployments reached with an API key after the backend pool, without weights', async () => {
    api.getModelPoolDetail.mockResolvedValue(keyedAnthropicPoolDetail)
    renderPage(`/pools/${anthropicPool.id}?tab=models`)

    const deployments = await screen.findByRole('table', { name: 'Deployments serving Claude Opus 4.5' })
    const [, eastUs2, northCentral, sweden, norway] = within(deployments).getAllByRole('row')
    const cells = (row: HTMLElement) => within(row).getAllByRole('cell')

    expect(cells(eastUs2)[0]).toHaveTextContent(/^1$/)
    expect(within(eastUs2).getByText('100% of requests')).toBeVisible()
    expect(cells(northCentral)[0]).toHaveTextContent(/^2$/)
    expect(within(northCentral).getByText('100% of overflow')).toBeVisible()
    expect(within(northCentral).queryByText('API key')).not.toBeInTheDocument()

    expect(cells(sweden)[0]).toHaveTextContent(/^3$/)
    expect(within(sweden).getByText('API key')).toBeVisible()
    expect(within(sweden).getByText('Declared')).toBeVisible()
    expect(within(sweden).getByText('Tried first after the backend pool')).toBeVisible()
    expect(cells(norway)[0]).toHaveTextContent(/^4$/)
    expect(within(norway).getByText('Tried second after the backend pool')).toBeVisible()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Overview' }))
    expect(screen.getByText('Up to 3 retries in the backend pool, then one attempt on each deployment reached with an API key')).toBeVisible()
  })

  it('marks a deployment on AWS Bedrock, which the pool tries once after Azure', async () => {
    api.getModelPoolDetail.mockResolvedValue(bedrockAnthropicPoolDetail)
    renderPage(`/pools/${anthropicPool.id}?tab=models`)

    const deployments = await screen.findByRole('table', { name: 'Deployments serving Claude Opus 4.5' })
    const [, eastUs2, , bedrock] = within(deployments).getAllByRole('row')

    expect(within(bedrock).getByText('us.anthropic.claude-opus-4-5-20251101-v1:0')).toBeVisible()
    expect(within(bedrock).getByText('AWS Bedrock')).toBeVisible()
    expect(within(bedrock).queryByText('API key')).not.toBeInTheDocument()
    expect(within(bedrock).queryByText('Declared')).not.toBeInTheDocument()
    expect(within(bedrock).getByText('Tried once, after the backend pool')).toBeVisible()
    expect(within(bedrock).getByText(/That doesn't show that AWS accepts the key/)).toBeVisible()
    expect(
      within(bedrock).getByRole('switch', {
        name: 'Drain us.anthropic.claude-opus-4-5-20251101-v1:0 on bedrock-us-east-1',
      }),
    ).not.toBeChecked()
    expect(within(eastUs2).queryByText('AWS Bedrock')).not.toBeInTheDocument()
  })

  it('saves a drained deployment and says the gateway follows once a plan is applied', async () => {
    const user = userEvent.setup()
    api.updateModelPool.mockResolvedValue(anthropicPool)
    renderPage(`/pools/${anthropicPool.id}?tab=models`)

    await user.click(await screen.findByRole('switch', { name: 'Drain claude-opus-4-5 on foundry-northcentralus' }))

    await waitFor(() => {
      expect(api.updateModelPool).toHaveBeenCalledWith(anthropicPool.id, {
        models: specsWithMemberDrained(
          anthropicPool,
          'poolmodel_opus',
          'endpoint_northcentralus',
          'claude-opus-4-5',
          true,
        ),
      })
    })
    expect(
      await screen.findByText(
        'claude-opus-4-5 on foundry-northcentralus is drained in the saved pool. The gateway keeps sending it requests until you review and apply a plan.',
      ),
    ).toBeVisible()
  })

  it('copies the base URL', async () => {
    const user = userEvent.setup()
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue()
    renderPage(`/pools/${anthropicPool.id}?tab=access`)

    await user.click(await screen.findByRole('button', { name: 'Copy base URL' }))

    expect(writeText).toHaveBeenCalledWith(anthropicPoolDetail.baseUrl)
    expect(await screen.findByRole('button', { name: 'Copied base URL' })).toBeVisible()
  })

  it('removes a pool that was never published and returns to the list', async () => {
    const user = userEvent.setup()
    api.getModelPoolDetail.mockResolvedValue(draftDetail)
    api.listModelPoolRuns.mockResolvedValue([])
    api.deleteModelPool.mockResolvedValue(undefined)
    renderPage(`/pools/${draftPool.id}?tab=plans`)

    expect(await screen.findByText('No runs yet. Publishing the pool records a run here.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Review publish plan' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Unpublish' })).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Remove MOSAIC record' }))
    const dialog = await screen.findByRole('alertdialog', { name: 'Remove OpenAI chat?' })
    expect(within(dialog).getByText(/never published, so nothing changes in API Management/)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: 'Remove pool' }))

    expect(await screen.findByText('Pool list')).toBeVisible()
    expect(api.deleteModelPool).toHaveBeenCalledWith(draftPool.id)
  })

  it('opens the publish plan when the list saved the pool for review', async () => {
    api.getModelPoolDetail.mockResolvedValue(draftDetail)
    api.listModelPoolRuns.mockResolvedValue([])
    api.planModelPool.mockResolvedValue({ ...poolPlan, publicationId: draftPool.id })
    renderPage({ pathname: `/pools/${draftPool.id}`, state: { openPlan: true } })

    expect(await screen.findByRole('region', { name: 'Review OpenAI chat' })).toBeVisible()
    expect(api.planModelPool).toHaveBeenCalledWith(draftPool.id)
  })

  it('blocks plans while MOSAIC only observes the gateway', async () => {
    api.listGateways.mockResolvedValue([{ ...observedGateway, id: poolGateway.id }])
    renderPage(`/pools/${anthropicPool.id}?tab=plans`)

    expect(await screen.findByText('MOSAIC can’t change this pool in API Management')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Review changes' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Unpublish' })).toBeDisabled()
    await userEvent.setup().click(screen.getByRole('button', { name: 'More actions for Anthropic Claude' }))
    expect(await screen.findByRole('menuitem', { name: 'Edit' })).not.toHaveAttribute('aria-disabled', 'true')
  })

  it('asks for fixes before any plan', async () => {
    api.getModelPoolDetail.mockResolvedValue({
      ...anthropicPoolDetail,
      problems: ['Claude Opus 4.5 has no active deployments.'],
      unappliedChanges: true,
    })
    renderPage()

    expect(await screen.findByText('Fix these before you apply changes')).toBeVisible()
    expect(screen.getByText('Claude Opus 4.5 has no active deployments.')).toBeVisible()
    for (const button of screen.getAllByRole('button', { name: 'Review changes' })) {
      expect(button).toBeDisabled()
    }
  })

  it('says when saved changes aren’t running, and reviews a plan for them', async () => {
    const user = userEvent.setup()
    api.getModelPoolDetail.mockResolvedValue({ ...anthropicPoolDetail, unappliedChanges: true })
    api.planModelPool.mockResolvedValue(poolPlan)
    renderPage()

    expect(await screen.findByText('Saved changes aren’t running yet')).toBeVisible()
    const [, fromNotice] = screen.getAllByRole('button', { name: 'Review changes' })
    await user.click(fromNotice)

    expect(await screen.findByRole('region', { name: 'Review Anthropic Claude' })).toBeVisible()
    expect(api.planModelPool).toHaveBeenCalledWith(anthropicPool.id)
  })

  it('offers recovery when the last run was interrupted', async () => {
    const interrupted: PublishRun = {
      ...poolRun,
      id: anthropicPool.lastRunId ?? '',
      status: 'interrupted',
      completedAt: null,
      durationMs: null,
    }
    api.listModelPoolRuns.mockResolvedValue([interrupted])
    renderPage()

    expect(await screen.findByText('The last run was interrupted. The gateway’s state is unknown.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Check recovery status (diagnostic only)' })).toBeVisible()
  })

  it('keeps the way back when the pool doesn’t load', async () => {
    api.getModelPoolDetail.mockRejectedValue(new Error('Pool not found.'))
    renderPage()

    expect(await screen.findByText('Unable to load the pool')).toBeVisible()
    expect(screen.getByRole('link', { name: '← Back to pools' })).toHaveAttribute('href', `/pools?selected=${anthropicPool.id}`)
  })

  it('turns on governed access, warning that it can’t be turned off', async () => {
    const user = userEvent.setup()
    api.updateModelPool.mockResolvedValue({
      ...anthropicPool,
      governedAccess: { keysEnabled: false, entraEnabled: true },
    })
    renderPage(`/pools/${anthropicPool.id}?tab=access`)

    const access = await screen.findByRole('group', { name: 'Who can call it' })
    expect(within(access).getByText('Shared key')).toBeVisible()
    expect(within(access).getByText('Governed access can’t be turned off')).toBeVisible()
    expect(within(access).queryByRole('link', { name: 'Grant access on the Entitlements page' })).not.toBeInTheDocument()
    expect(screen.getByText(/To give each caller their own access instead, turn on governed access\./)).toBeVisible()

    await user.click(within(access).getByRole('switch', { name: 'Dedicated subscription keys' }))
    await user.click(within(access).getByRole('button', { name: 'Turn on governed access' }))

    await waitFor(() => {
      expect(api.updateModelPool).toHaveBeenCalledWith(anthropicPool.id, {
        governedAccess: { keysEnabled: false, entraEnabled: true },
      })
    })
    expect(
      await screen.findByText(
        'Saved governed access for the pool. Callers keep using its shared subscription until you review and apply a plan.',
      ),
    ).toBeVisible()
  })

  it('lists the grants in force once a plan applied governed access', async () => {
    api.getModelPoolDetail.mockResolvedValue(governedAnthropicPoolDetail)
    renderPage(`/pools/${anthropicPool.id}?tab=access`)

    const access = await screen.findByRole('group', { name: 'Who can call it' })
    expect(within(access).getByText('Governed')).toBeVisible()
    expect(within(access).queryByText('Governed access can’t be turned off')).not.toBeInTheDocument()
    expect(within(access).getByRole('button', { name: 'Save access settings' })).toBeDisabled()
    expect(within(access).getByRole('link', { name: 'Grant access on the Entitlements page' })).toHaveAttribute(
      'href',
      '/entitlements',
    )
    expect(within(access).getByText('Grants in force: 2 grants')).toBeVisible()

    const grants = within(access).getByRole('table', { name: 'Grants in force' })
    const [, megan, research] = within(grants).getAllByRole('row')
    expect(within(megan).getByText('Megan Bowen')).toBeVisible()
    expect(within(megan).getByText('mosaic-pool-anthropic-claude-megan')).toBeVisible()
    expect(within(megan).getByText('FIN-001')).toBeVisible()
    expect(within(megan).getByText('Limits usage to 20,000 tokens per minute.')).toBeVisible()
    expect(within(research).getByText('Security group')).toBeVisible()
    expect(within(research).getByText('Entra token')).toBeVisible()
    expect(within(research).getByText('No grant-specific limit is configured.')).toBeVisible()
    expect(within(access).getByText('Claude Opus 4.5: FIN-001 shares 5,000,000 tokens a month')).toBeVisible()

    await userEvent.setup().click(screen.getByRole('button', { name: 'Overview' }))
    expect(screen.getByText(/suspended by governed access/)).toBeVisible()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Access and connection' }))
    expect(
      screen.getByText(
        'Each caller uses their own grant: the key from their grant in the Ocp-Apim-Subscription-Key header, or a Microsoft Entra token in the Authorization header. People find their models, keys, and examples in the portal.',
      ),
    ).toBeVisible()
  })

  it('locks access settings while MOSAIC doesn’t know what the gateway enforces', async () => {
    api.getModelPoolDetail.mockResolvedValue({
      ...governedAnthropicPoolDetail,
      pool: { ...governedAnthropicPool, accessState: 'unknown' },
    })
    renderPage(`/pools/${anthropicPool.id}?tab=access`)

    const access = await screen.findByRole('group', { name: 'Who can call it' })
    expect(within(access).getByText('Governed, gateway state unknown')).toBeVisible()
    expect(within(access).getByText(/doesn’t know which grants the gateway enforces/)).toBeVisible()
    expect(within(access).getByRole('switch', { name: 'Dedicated subscription keys' })).toBeDisabled()
    expect(within(access).getByRole('button', { name: 'Save access settings' })).toBeDisabled()
  })

  describe('health', () => {
    function renderPage(entry: Entry = `/pools/${anthropicPool.id}?tab=health`) {
      return renderPoolPage(entry)
    }
    const [opus] = anthropicPoolHealth.models
    const figure = (card: HTMLElement, term: string) =>
      within(card).getByText(term, { selector: 'dt' }).nextElementSibling?.textContent
    const cells = (row: HTMLElement) => within(row).getAllByRole('cell').map((cell) => cell.textContent)

    it('shows how each model’s calls ended and how each deployment answered them', async () => {
      api.getModelPoolHealth.mockResolvedValue(anthropicPoolHealth)
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(await within(card).findByRole('heading', { name: 'Claude Opus 4.5', level: 3 })).toBeVisible()
      expect(api.getModelPoolHealth).toHaveBeenCalledWith(anthropicPool.id, 24)
      expect(within(card).getByRole('combobox', { name: 'Range' })).toHaveValue('24')
      expect(within(card).getByText(/^Since .+\. The newest calls can take a few minutes to show\.$/)).toBeVisible()

      expect(figure(card, 'Calls')).toBe('1,240')
      expect(figure(card, 'Succeeded')).toBe('1,198 96.6%')
      expect(figure(card, 'Unavailable')).toBe('30 2.4%')
      expect(figure(card, 'Client errors')).toBe('12')
      expect(figure(card, 'Retried')).toBe('88')
      expect(within(card).queryByText('Answered by overflow')).not.toBeInTheDocument()
      expect(
        within(card).getByText(
          'The gateway answered 3 attempts itself, because no deployment in the backend pool was available.',
        ),
      ).toBeVisible()

      const table = within(card).getByRole('table', { name: 'How each deployment answered Claude Opus 4.5' })
      expect(within(table).getByRole('columnheader', { name: 'Breaker tripped' })).toBeVisible()
      const [, eastUs2, northCentral, westUs3] = within(table).getAllByRole('row')
      expect(within(eastUs2).getByText('foundry-eastus2 · eastus2')).toBeVisible()
      expect(cells(eastUs2).slice(1, 7)).toEqual(['860', '790 91.9%', '58', '4', '8', '6 minutes'])
      expect(cells(northCentral).slice(1, 7)).toEqual(['470', '408 86.8%', '52', '6', '4', 'None'])
      expect(within(westUs3).getByText('Drained')).toBeVisible()
      expect(cells(westUs3).slice(1)).toEqual(['0', '0', '0', '0', '0', 'None', '—'])

      expect(within(card).getByText(/^Throttled attempts got a 429/)).toHaveTextContent(
        /Breaker trips are estimates: MOSAIC counts the minutes in which a deployment failed often enough to trip its breaker\.$/,
      )
      expect(within(card).queryByText(/Overflow deployments take a call/)).not.toBeInTheDocument()
    })

    it('reads the range someone picks', async () => {
      const user = userEvent.setup()
      api.getModelPoolHealth.mockResolvedValue(anthropicPoolHealth)
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      await user.selectOptions(within(card).getByRole('combobox', { name: 'Range' }), 'Last 7 days')

      await waitFor(() => expect(api.getModelPoolHealth).toHaveBeenCalledWith(anthropicPool.id, 168))
      expect(within(card).getByRole('combobox', { name: 'Range' })).toHaveValue('168')
    })

    it('shows overflow, and no breaker, for a linear pool', async () => {
      const linear: PoolHealth = {
        ...anthropicPoolHealth,
        models: [
          {
            ...opus,
            overflowed: 120,
            exhausted: 0,
            members: opus.members.map((member, index) => ({
              ...member,
              overflow: index > 0 && !member.drained,
              trippedMinutes: null,
            })),
          },
        ],
      }
      api.getModelPoolHealth.mockResolvedValue(linear)
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      const table = await within(card).findByRole('table', { name: 'How each deployment answered Claude Opus 4.5' })
      expect(within(table).queryByRole('columnheader', { name: 'Breaker tripped' })).not.toBeInTheDocument()
      const [, eastUs2, northCentral] = within(table).getAllByRole('row')
      expect(within(northCentral).getByText('Overflow')).toBeVisible()
      expect(within(eastUs2).queryByText('Overflow')).not.toBeInTheDocument()
      expect(figure(card, 'Answered by overflow')).toBe('120')
      expect(within(card).queryByText(/The gateway answered/)).not.toBeInTheDocument()
      expect(within(card).getByText(/^Throttled attempts got a 429/)).toHaveTextContent(
        /Overflow deployments take a call only once the others can’t\.$/,
      )
    })

    it('leaves out calls without an attempt trace, and says when a model had no calls', async () => {
      api.getModelPoolHealth.mockResolvedValue({
        ...anthropicPoolHealth,
        untraced: 1,
        models: [
          opus,
          {
            ...opus,
            modelId: 'poolmodel_sonnet',
            publicName: 'claude-sonnet-4-5',
            displayName: 'Claude Sonnet 4.5',
            requests: 0,
            succeeded: 0,
            unavailable: 0,
            clientErrors: 0,
            retried: 0,
            exhausted: 0,
            members: [],
          },
        ],
      } satisfies PoolHealth)
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(
        await within(card).findByText(
          '1 call reached a deployment without leaving an attempt trace, so these figures leave it out.',
        ),
      ).toBeVisible()
      expect(within(card).getByRole('heading', { name: 'Claude Sonnet 4.5', level: 3 })).toBeVisible()
      expect(within(card).getByText('No calls reached Claude Sonnet 4.5 in this range.')).toBeVisible()
      expect(within(card).getAllByRole('table')).toHaveLength(1)
    })

    it('asks for a fresh apply when no call carries an attempt trace', async () => {
      const message = 'Calls reached the pool, but none carries an attempt trace. Apply the pool again so its policy writes them.'
      api.getModelPoolHealth.mockResolvedValue({ ...notConfiguredPoolHealth, status: 'ok', untraced: 40, message })
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(await within(card).findByText(message)).toBeVisible()
      expect(within(card).queryByRole('table')).not.toBeInTheDocument()
    })

    it.each([
      ['notConfigured', "This deployment doesn't read gateway telemetry."],
      ['notPublished', 'The pool isn’t on its gateway, so no calls reach it.'],
      ['noData', 'The gateway logged no calls to this pool in the last 24 hours.'],
    ] as const)('says why there are no figures when the status is %s', async (status, message) => {
      api.getModelPoolHealth.mockResolvedValue({ ...notConfiguredPoolHealth, status, message })
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(await within(card).findByText(message)).toBeVisible()
      expect(within(card).queryByRole('table')).not.toBeInTheDocument()
    })

    it('offers the command that lets MOSAIC read the gateway’s logs', async () => {
      const user = userEvent.setup()
      const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue()
      const command =
        'az role assignment create --assignee-object-id 00000000-0000-0000-0000-000000000000 ' +
        '--assignee-principal-type ServicePrincipal --role "Monitoring Reader" --scope /subscriptions/sub/apim'
      api.getModelPoolHealth.mockResolvedValue({
        ...notConfiguredPoolHealth,
        status: 'accessDenied',
        message: 'MOSAIC’s identity may not read this gateway’s logs.',
        command,
      })
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(await within(card).findByText('MOSAIC can’t read the gateway’s logs')).toBeVisible()
      expect(within(card).getByText('MOSAIC’s identity may not read this gateway’s logs.')).toBeVisible()
      expect(within(card).getByText(command)).toBeVisible()

      await user.click(within(card).getByRole('button', { name: 'Copy command' }))
      expect(writeText).toHaveBeenCalledWith(command)
    })

    it('says when MOSAIC couldn’t read the logs', async () => {
      api.getModelPoolHealth.mockResolvedValue({
        ...notConfiguredPoolHealth,
        status: 'error',
        message: 'The pool’s gateway is no longer registered with MOSAIC.',
      })
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(await within(card).findByText('MOSAIC couldn’t read the gateway’s logs')).toBeVisible()
      expect(within(card).getByText('The pool’s gateway is no longer registered with MOSAIC.')).toBeVisible()
    })

    it('says when the health doesn’t load', async () => {
      api.getModelPoolHealth.mockRejectedValue(new Error('The request timed out.'))
      renderPage()

      const card = await screen.findByRole('group', { name: 'Health' })
      expect(await within(card).findByText('Unable to load the pool’s health')).toBeVisible()
      expect(within(card).getByText('The request timed out.')).toBeVisible()
    })

    it('isn’t shown for a pool with no models', async () => {
      api.getModelPoolDetail.mockResolvedValue(draftDetail)
      api.listModelPoolRuns.mockResolvedValue([])
      renderPage(`/pools/${draftPool.id}?tab=models`)

      expect(await screen.findByRole('heading', { name: 'No models yet', level: 3 })).toBeVisible()
      expect(screen.queryByRole('group', { name: 'Health' })).not.toBeInTheDocument()
      expect(api.getModelPoolHealth).not.toHaveBeenCalled()
    })
  })
})
