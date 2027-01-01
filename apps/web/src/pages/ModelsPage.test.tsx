import { AnnounceProvider } from '@fluentui/react-components'
import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query'
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, type LoaderFunction, RouterProvider, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ModelsPage } from './ModelsPage'
import { bedrockKey } from '../test/bedrock-key-fixtures'
import { accessPlan, modelPublication } from '../test/model-access'
import { anthropicPool, draftPool, poolGateway } from '../test/pool-fixtures'
import type {
  AccessRemediation,
  Gateway,
  GatewayRuntimeAccess,
  ModelApi,
  ModelEndpoint,
  ModelEndpointSuggestion,
  ModelEndpointSuggestionView,
  Publication,
  PublishPlan,
  PublishRun,
  SubscriptionScanIssue,
} from '../types'

const RESOURCE_ID =
  '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-contoso-dev' +
  '/providers/Microsoft.ApiManagement/service/apim-contoso-dev'

const gateway: Gateway = {
  id: 'gateway_1',
  tenantId: 'tenant-test',
  name: 'Development gateway',
  provider: 'apim',
  azureResourceId: RESOURCE_ID,
  subscriptionId: '00000000-0000-0000-0000-000000000000',
  resourceGroup: 'rg-contoso-dev',
  serviceName: 'apim-contoso-dev',
  environment: null,
  azureEnvironmentTag: null,
  environmentLabel: 'dev',
  managementMode: 'observe',
  status: 'connected',
  access: {
    canRead: true,
    canWrite: false,
    evaluation: 'effectivePermissions',
    checkedAt: '2026-09-01T12:00:00Z',
    missingActions: [],
    remediation: null,
    message: 'MOSAIC can read this gateway.',
  },
  capabilities: {
    skuName: 'Developer',
    skuCapacity: 1,
    provisioningState: 'Succeeded',
    location: 'eastus2',
    gatewayUrl: 'https://apim-contoso-dev.azure-api.net',
    managementApiVersion: '2024-05-01',
    aiGatewayPolicies: 'available',
    mcpServers: 'available',
      identityObserved: true,
    notes: [],
  },
  inventory: {
    apis: 2,
    aiApis: 1,
    mcpServers: 2,
    operations: 2,
    products: 1,
    subscriptions: 1,
    users: 1,
    groups: 1,
    backends: 1,
    namedValues: 1,
    policyDocuments: 3,
    policyFragments: 1,
    recognizedFacets: 4,
    unrecognizedFacets: 1,
    mosaicManagedFacets: 1,
  },
  lastSyncedAt: '2026-09-01T12:05:00Z',
  lastSyncError: null,
  createdAt: '2026-09-01T11:00:00Z',
  updatedAt: '2026-09-01T12:05:00Z',
}

const modelApi: ModelApi = {
  id: 'modelApi_1',
  tenantId: 'tenant-test',
  gatewayId: 'gateway_1',
  apiName: 'chat-api',
  displayName: 'Chat completions',
  path: 'openai',
  serviceUrl: 'https://contoso.openai.azure.com/openai',
  protocols: ['https'],
  aiKind: 'azureOpenAi',
  aiSignals: ['Backend URL points at Azure OpenAI.'],
  subscriptionRequired: true,
  operationCount: 1,
  productNames: ['Gold tier'],
  visibility: 'catalog',
  selection: 'detected',
  importedFromSnapshotId: 'snapshot_1',
  importedAt: '2026-09-01T12:10:00Z',
  importedBy: 'admin-object-id',
  createdAt: '2026-09-01T12:10:00Z',
  updatedAt: '2026-09-01T12:10:00Z',
}


const publication: Publication = {
  accessState: 'pending',
  id: 'pub_1',
  tenantId: 'tenant-test',
  entityType: 'publication',
  gatewayId: 'gateway_1',
  modelEndpointId: 'endpoint_1',
  deploymentName: 'gpt-4o-prod',
  provider: 'azureOpenAi',
  displayName: 'GPT-4o production',
  apiName: 'gpt-4o-api',
  apiPath: 'models/gpt-4o',
  backendName: 'backend',
  fragmentName: 'fragment',
  productName: 'product',
  subscriptionName: 'subscription',
  subscriptionRequired: true,
  enforcement: {
    counterKeyExpression: '@(context.Subscription.Id)',
    tokensPerMinute: 12000,
    estimatePromptTokens: true,
  },
  shapeVersion: '1',
  status: 'published',
  resources: [],
  lastPlanId: 'plan_1',
  lastPlanDigest: 'digest',
  lastRunId: 'run_1',
  lastAppliedAt: '2026-09-01T12:30:00Z',
  lastError: null,
  createdAt: '2026-09-01T12:00:00Z',
  updatedAt: '2026-09-01T12:30:00Z',
}

const publishPlan: PublishPlan = {
  id: 'plan_1',
  tenantId: 'tenant-test',
  entityType: 'publishPlan',
  publicationId: 'pub_1',
  gatewayId: 'gateway_1',
  digest: 'digest',
  steps: [
    {
      kind: 'api',
      name: 'gpt-4o-api',
      action: 'create',
      reason: 'Create the API for this deployment.',
      resourceId: '/apis/gpt-4o-api',
      existed: false,
    },
  ],
  facets: [],
  policyContentSha256: null,
  warnings: ['Review runtime access before applying.'],
  createdAt: '2026-09-01T12:00:00Z',
  updatedAt: '2026-09-01T12:00:00Z',
}

function publishRun(overrides: Partial<PublishRun> = {}): PublishRun {
  return {
    id: 'run_1', tenantId: 'tenant-test', entityType: 'publishRun', publicationId: 'pub_1', gatewayId: 'gateway_1',
    planId: 'plan_1', planDigest: 'digest', status: 'running', startedAt: '2026-09-01T12:00:00Z', completedAt: null,
    durationMs: null, steps: [], rolledBack: false, orphanedResources: [], errors: [],
    createdAt: '2026-09-01T12:00:00Z', updatedAt: '2026-09-01T12:00:00Z',
    ...overrides,
  }
}

const unpublishPlan: PublishPlan = {
  ...publishPlan,
  id: 'unpublish_plan_1',
  operation: 'unpublish',
  digest: 'unpublish-digest',
  steps: [
    {
      kind: 'api',
      name: 'gpt-4o-api',
      action: 'delete',
      reason: 'Delete the API that fronts this model. The gateway stops serving it.',
      resourceId: '/apis/gpt-4o-api',
      existed: true,
    },
  ],
  warnings: [],
  accessSnapshot: null,
}

const api = {
  listBedrockKeys: vi.fn(),
  lookAtBedrockKey: vi.fn(),
  listAzureConnections: vi.fn().mockImplementation(async () => [{
    id: 'host', name: 'Host managed identity', azureCloud: 'commercial',
    azureTenantId: 'tenant-test', authentication: 'managedIdentity', clientId: null,
    status: 'ready', statusMessage: null, revision: 1, inUse: true,
  }]),
  getEnvironmentCatalog: vi.fn(),
  listEnvironmentFindings: vi.fn(),
  listGateways: vi.fn(),
  listModelApis: vi.fn(),
  listModelPools: vi.fn(),
  getModelClasses: vi.fn(),
  updateModelApiCatalog: vi.fn(),
  linkPublicationModelApi: vi.fn(),
  deletePublication: vi.fn(),
  planUnpublishPublication: vi.fn(),
  unpublishPublication: vi.fn(),
  listPrincipals: vi.fn(),
  getPublishRun: vi.fn(),
  applyPublishPlan: vi.fn(),
  createPublishPlan: vi.fn(),
  createPublication: vi.fn(),
  listPublishableModels: vi.fn(),
  listPublications: vi.fn(),
  deleteModelApi: vi.fn(),
  listImportableApis: vi.fn(),
  importModelApis: vi.fn(),
  listModelEndpoints: vi.fn(),
  listSuggestedModelEndpoints: vi.fn(),
  registerModelEndpoint: vi.fn(),
  updateModelEndpoint: vi.fn(),
  assignEnvironments: vi.fn(),
  syncModelEndpoint: vi.fn(),
  preflightModelEndpoint: vi.fn(),
  getModelEndpointRuntimeAccess: vi.fn(),
  deleteModelEndpoint: vi.fn(),
  listModelDeployments: vi.fn(),
  getModelDeploymentAccess: vi.fn(),
  getDeployableModels: vi.fn(),
  listModelDeploymentRuns: vi.fn(),
  planModelDeployment: vi.fn(),
  applyModelDeployment: vi.fn(),
  declareModelDeployment: vi.fn(),
  removeDeclaredModelDeployment: vi.fn(),
  listEndpointPools: vi.fn(),
}

const { TestApiError } = vi.hoisted(() => ({
  TestApiError: class ApiError extends Error {
    readonly status: number
    readonly body?: { message?: string; details?: Record<string, unknown> }

    constructor(
      message: string,
      status: number,
      body?: { message?: string; details?: Record<string, unknown> },
    ) {
      super(message)
      this.status = status
      this.body = body
    }
  },
}))

vi.mock('../api', () => ({
  useMosaicApi: () => api,
  ApiError: TestApiError,
}))

function LocationProbe() {
  const location = useLocation()
  const navigate = useNavigate()
  return <>
    <span data-testid="location">{`${location.pathname}${location.search}`}</span>
    <button onClick={() => navigate(-1)}>Back in test</button>
    <button onClick={() => navigate(1)}>Forward in test</button>
  </>
}

function UnrelatedPendingMutation() {
  const mutation = useMutation({
    mutationKey: ['unrelated'],
    mutationFn: () => new Promise<void>(() => {}),
  })
  return <button onClick={() => mutation.mutate()}>Start unrelated operation</button>
}

function renderModelsPage(
  entry = '/models', includeUnrelatedMutation = false, loader?: LoaderFunction,
  announce: (message: string) => void = () => undefined,
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const router = createMemoryRouter([{ path: '*', loader, hydrateFallbackElement: <span>Loading models</span>, element: <>
        <ModelsPage />
        {includeUnrelatedMutation && <UnrelatedPendingMutation />}
        <LocationProbe />
      </> }], { initialEntries: [entry] })
  return {
    ...render(<QueryClientProvider client={queryClient}>
      <AnnounceProvider value={{ announce }}><RouterProvider router={router} /></AnnounceProvider>
    </QueryClientProvider>),
    queryClient, router,
  }
}

const renderPage = renderModelsPage

async function openRowMenu(user: ReturnType<typeof userEvent.setup>, scope: HTMLElement) {
  await user.click(await within(scope).findByRole('button', { name: /^More actions for/ }))
}

describe('ModelsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getModelDeploymentAccess.mockResolvedValue({
      canDeploy: true, evaluation: 'allowed', requiredActions: [], missingActions: [],
      message: 'Deployment permissions verified.', quotaStatus: 'read',
    })
    api.listGateways.mockResolvedValue([gateway])
    api.listEnvironmentFindings.mockResolvedValue({
      items: [],
      limitations: [],
      generatedAt: '2026-09-01T12:00:00Z',
    })
    api.getEnvironmentCatalog.mockResolvedValue({
      environments: [
        {
          key: 'development',
          displayName: 'Development',
          description: null,
          color: 'brand',
          production: false,
          aliases: [],
          acceptsEndpointsFrom: [],
          order: 10,
          builtIn: true,
          usage: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
        },
      ],
      requireClassification: false,
      unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
      compatibility: [],
      updatedAt: null,
    })
    api.listModelPools.mockResolvedValue([])
    api.listModelApis.mockResolvedValue([])
    api.listPublications.mockResolvedValue([])
    api.listModelEndpoints.mockResolvedValue([])
    api.listSuggestedModelEndpoints.mockResolvedValue(suggestionView())
    api.listModelDeployments.mockResolvedValue([])
    api.listEndpointPools.mockResolvedValue([])
    api.listImportableApis.mockResolvedValue({
      gatewayId: gateway.id,
      snapshotId: 'snapshot_1',
      lastSyncedAt: gateway.lastSyncedAt,
      candidates: [
        {
          apiName: 'chat-api',
          displayName: 'Chat completions',
          path: 'openai',
          serviceUrl: 'https://contoso.openai.azure.com/openai',
          aiKind: 'azureOpenAi',
          aiSignals: ['Backend URL points at Azure OpenAI.'],
          operationCount: 1,
          productNames: [],
          recommended: true,
          alreadyImported: false,
        },
        {
          apiName: 'echo-api',
          displayName: 'Echo',
          path: 'echo',
          serviceUrl: 'https://echo.contoso.com',
          aiKind: 'none',
          aiSignals: [],
          operationCount: 1,
          productNames: [],
          recommended: false,
          alreadyImported: false,
        },
      ],
    })
    api.importModelApis.mockResolvedValue([modelApi])
    api.listPublishableModels.mockResolvedValue([])
    api.createPublication.mockResolvedValue(publication)
    api.createPublishPlan.mockResolvedValue(publishPlan)
    api.applyPublishPlan.mockResolvedValue({ id: 'run_1', tenantId: 'tenant-test', entityType: 'publishRun', publicationId: 'pub_1', gatewayId: 'gateway_1', planId: 'plan_1', planDigest: 'digest', status: 'running', startedAt: '2026-09-01T12:00:00Z', completedAt: null, durationMs: null, steps: [], rolledBack: false, orphanedResources: [], errors: [], createdAt: '2026-09-01T12:00:00Z', updatedAt: '2026-09-01T12:00:00Z' })
    api.getPublishRun.mockResolvedValue({ id: 'run_1', tenantId: 'tenant-test', entityType: 'publishRun', publicationId: 'pub_1', gatewayId: 'gateway_1', planId: 'plan_1', planDigest: 'digest', status: 'succeeded', startedAt: '2026-09-01T12:00:00Z', completedAt: '2026-09-01T12:00:01Z', durationMs: 1000, steps: [], rolledBack: false, orphanedResources: [], errors: [], createdAt: '2026-09-01T12:00:00Z', updatedAt: '2026-09-01T12:00:01Z' })
    api.unpublishPublication.mockResolvedValue(publishRun({ id: 'run_2', planId: 'unpublish_plan_1' }))
    api.planUnpublishPublication.mockResolvedValue(unpublishPlan)
    api.listPrincipals.mockResolvedValue([])
    api.deletePublication.mockResolvedValue(undefined)
  })

  it('allows section changes while an unrelated mutation is pending', async () => {
    const user = userEvent.setup()
    renderPage('/models', true)

    await user.click(screen.getByRole('button', { name: 'Start unrelated operation' }))
    await user.click(screen.getByRole('button', { name: 'Imported model APIs' }))

    expect(await screen.findByText('No model APIs imported yet')).toBeVisible()
  })

  it('selects one real section, preserves query filters, and supports history', async () => {
    const user = userEvent.setup()
    renderPage('/models?filter=keep')
    expect(await screen.findByText('No models published yet')).toBeVisible()
    expect(screen.queryByRole('heading', { name: 'Imported model APIs' })).not.toBeInTheDocument()
    expect(api.listModelEndpoints).not.toHaveBeenCalled()
    expect(api.listModelApis).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Imported model APIs' }))
    expect(await screen.findByText('No model APIs imported yet')).toBeVisible()
    expect(screen.queryByRole('heading', { name: 'Published models' })).not.toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('filter=keep&tab=imported')
    await user.click(screen.getByRole('button', { name: 'Model endpoints' }))
    expect(await screen.findByRole('button', { name: 'Register endpoint' })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Publish a model' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Import from gateway' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Back in test' }))
    expect(await screen.findByText('No model APIs imported yet')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Forward in test' }))
    expect(await screen.findByRole('button', { name: 'Register endpoint' })).toBeVisible()
  })

  it('opens the classes of every model', async () => {
    const user = userEvent.setup()
    api.getModelClasses.mockResolvedValue({ revision: null, classes: [{ key: 'small', label: 'Small' }], assignments: [] })
    renderPage()
    await user.click(screen.getByRole('button', { name: 'Classes' }))
    expect(await screen.findByRole('heading', { name: 'Classes' })).toBeVisible()
    expect(screen.getByTestId('location')).toHaveTextContent('tab=classes')
  })

  it('keeps a pending plan attached to its section until it can be reviewed', async () => {
    const user = userEvent.setup()
    let finish!: (plan: PublishPlan) => void
    api.listPublications.mockResolvedValue([publication])
    api.createPublishPlan.mockReturnValueOnce(new Promise<PublishPlan>((resolve) => { finish = resolve }))
    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Review changes' }))
    await user.click(screen.getByRole('button', { name: 'Imported model APIs' }))
    expect(screen.getByRole('region', { name: 'Published model details' })).toBeVisible()
    expect(screen.queryByRole('heading', { name: 'Imported model APIs' })).not.toBeInTheDocument()
    finish(publishPlan)
    expect(await screen.findByRole('table', { name: 'Publish plan steps' })).toBeVisible()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('invites an import when nothing has been adopted yet', async () => {
    renderPage('/models?tab=imported')

    expect(await screen.findByText('No model APIs imported yet')).toBeVisible()
  })

  it('lists imported model APIs with the provider MOSAIC detected', async () => {
    api.listModelApis.mockResolvedValue([modelApi])

    renderPage('/models?tab=imported')

    // Scoped to the live table: the sample preview below also mentions Azure OpenAI.
    const table = await screen.findByRole('region', { name: 'Imported model API details' })
    expect(within(table).getByText('Chat completions')).toBeVisible()
    expect(within(table).getByText('Azure OpenAI')).toBeVisible()
    expect(within(table).getByRole('link', { name: 'Development gateway' })).toBeVisible()
  })

  it('opens the import dialog from the gateway query and preselects detected APIs', async () => {
    renderPage('/models?import=gateway_1')

    expect(await screen.findByRole('region', { name: 'Import model APIs from a gateway' })).toBeVisible()
    const recommended = await screen.findByRole('checkbox', {
      name: 'Import Chat completions',
    })
    const notRecommended = screen.getByRole('checkbox', { name: 'Import Echo' })

    // Detection pre-checks, but an unrecognised API is still offered and simply starts unchecked.
    expect(recommended).toBeChecked()
    expect(notRecommended).not.toBeChecked()
  })

  it('lets an administrator adopt an API MOSAIC did not recognise', async () => {
    const user = userEvent.setup()
    renderPage('/models?import=gateway_1')

    await user.click(await screen.findByRole('checkbox', { name: 'Import Echo' }))
    await user.click(screen.getByRole('button', { name: 'Import 2' }))

    await waitFor(() => {
      expect(api.importModelApis).toHaveBeenCalledWith('gateway_1', ['chat-api', 'echo-api'])
    })
  })

  it('clears the import query when the dialog closes', async () => {
    const user = userEvent.setup()
    renderPage('/models?import=gateway_1')

    await screen.findByRole('region', { name: 'Import model APIs from a gateway' })
    await user.click(screen.getByRole('button', { name: 'Cancel' }))

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/models?tab=imported')
    })
    expect(screen.getByRole('button', { name: 'Imported model APIs' })).toHaveAttribute('aria-current', 'page')
  })


  it('lists published models with gateway and API path', async () => {
    api.listPublications.mockResolvedValue([publication])

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    expect(within(table).getByText('GPT-4o production')).toBeVisible()
    expect(within(table).getByText('Published')).toBeVisible()
    expect(within(table).getByRole('link', { name: 'Development gateway' })).toBeVisible()
    expect(within(table).getByText('/models/gpt-4o')).toBeVisible()
  })

  it('opens the fresh plan for review when an administrator re-plans', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([publication])

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))

    await waitFor(() => expect(api.createPublishPlan).toHaveBeenCalledWith('pub_1'))
    const steps = await screen.findByRole('table', { name: 'Publish plan steps' })
    const dialog = screen.getByRole('region', { name: 'Review model changes' })
    expect(dialog).toContainElement(steps)
    expect(within(steps).getByText('Create the API for this deployment.')).toBeVisible()
    expect(within(dialog).getByText('Review runtime access before applying.')).toBeVisible()
    expect(within(dialog).getByRole('button', { name: 'Apply all pending changes' })).toBeEnabled()
    expect(within(dialog).queryByText(/Nothing to apply/)).not.toBeInTheDocument()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('applies only the plan the administrator reviewed, never the saved one', async () => {
    const user = userEvent.setup()
    // A legacy publication with a saved plan, which the table used to apply without showing it.
    api.listPublications.mockResolvedValue([publication])
    api.createPublishPlan.mockResolvedValue({ ...publishPlan, id: 'plan_2' })

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    expect(within(table).queryByRole('button', { name: 'Apply' })).not.toBeInTheDocument()
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))

    const applyPlan = await screen.findByRole('button', { name: 'Apply all pending changes' })
    expect(screen.getByRole('table', { name: 'Publish plan steps' })).toBeVisible()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()

    await user.click(applyPlan)

    await waitFor(() => expect(api.applyPublishPlan).toHaveBeenCalledTimes(1))
    expect(api.applyPublishPlan).toHaveBeenCalledWith('pub_1', 'plan_2')
  })

  it('always reviews the complete governed-access snapshot before applying an existing plan', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([modelPublication])
    api.createPublishPlan.mockResolvedValue(accessPlan)
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))
    expect(await screen.findByRole('table', { name: 'All target model grants' })).toBeVisible()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('moves focus into the model access review it opens', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([modelPublication])
    api.createPublishPlan.mockResolvedValue(accessPlan)
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))

    expect(await screen.findByRole('table', { name: 'All target model grants' })).toBeVisible()
    await waitFor(() => {
      expect(screen.getByRole('region', { name: 'Review model access' })).toContainElement(
        document.activeElement as HTMLElement,
      )
    })
  })

  it('moves focus into the publish plan review it opens for a legacy publication', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([publication])
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))

    expect(await screen.findByRole('table', { name: 'Publish plan steps' })).toBeVisible()
    await waitFor(() => {
      expect(screen.getByRole('region', { name: 'Review model changes' })).toContainElement(
        document.activeElement as HTMLElement,
      )
    })
  })

  it('moves focus to the applied plan result and returns to the selected publication with Close', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([publication])
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))
    await user.click(await screen.findByRole('button', { name: 'Apply all pending changes' }))

    expect(
      await screen.findByText('Local development service reported completion; live APIM apply is not verified.'),
    ).toBeVisible()
    await waitFor(() => {
      const dialog = screen.getByRole('region', { name: 'Review model changes' })
      const focused = document.activeElement as HTMLElement
      expect(dialog).toContainElement(focused)
      expect(focused).not.toBe(dialog)
      expect(focused).toContainElement(screen.getByRole('table', { name: 'Publish run steps' }))
    })

    await user.click(screen.getByRole('button', { name: 'Close' }))

    await waitFor(() => expect(screen.getByRole('region', { name: 'Published model details' })).toBeVisible())
    expect(screen.queryByRole('region', { name: 'Review model changes' })).not.toBeInTheDocument()
    expect(api.createPublishPlan).toHaveBeenCalledExactlyOnceWith('pub_1')
  })

  it('moves focus to why MOSAIC refused the reviewed plan, above the fresh plan it made', async () => {
    const user = userEvent.setup()
    const refusal =
      'This publication changed after the plan was produced. Re-plan it and review the new changes before applying.'
    api.listPublications.mockResolvedValue([publication])
    api.createPublishPlan.mockResolvedValueOnce({ ...publishPlan, id: 'plan_2' }).mockResolvedValueOnce({ ...publishPlan, id: 'plan_3' })
    api.applyPublishPlan.mockRejectedValueOnce(new TestApiError(refusal, 409))
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))
    await user.click(await screen.findByRole('button', { name: 'Apply all pending changes' }))

    expect(
      await screen.findByText('MOSAIC has already re-planned. Review the fresh plan below before you apply it.'),
    ).toBeVisible()
    await waitFor(() => {
      const dialog = screen.getByRole('region', { name: 'Review model changes' })
      const focused = document.activeElement as HTMLElement
      expect(dialog).toContainElement(focused)
      expect(focused).not.toBe(dialog)
      expect(focused).toHaveTextContent("MOSAIC didn't apply the plan you reviewed")
      expect(focused).toHaveTextContent(refusal)
      expect(focused).not.toContainElement(screen.getByRole('table', { name: 'Publish plan steps' }))
    })
  })

  it('does not describe an interrupted apply as still running or successful', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([publication])
    const interrupted = publishRun({ id: 'run_2', status: 'interrupted', errors: ['Worker stopped after policy install.'] })
    api.applyPublishPlan.mockResolvedValue(interrupted)
    api.getPublishRun.mockResolvedValue(interrupted)
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))
    await user.click(await screen.findByRole('button', { name: 'Apply all pending changes' }))
    expect(await screen.findByText('Apply interrupted — runtime state unknown')).toBeVisible()
    expect(screen.getByText('Worker stopped after policy install.')).toBeVisible()
    expect(screen.queryByText(/Run started/)).not.toBeInTheDocument()
    expect(screen.queryByText(/reported completion|reports the model plan applied/)).not.toBeInTheDocument()
  })

  it('says why MOSAIC refused the reviewed plan and reviews the fresh one it made', async () => {
    const user = userEvent.setup()
    const refusal =
      'This publication changed after the plan was produced. Re-plan it and review the new changes before applying.'
    const freshPlan: PublishPlan = {
      ...publishPlan,
      id: 'plan_3',
      steps: [{ ...publishPlan.steps[0], action: 'update', reason: 'Replace the API that fronts this model.', existed: true }],
    }
    api.listPublications.mockResolvedValue([publication])
    api.createPublishPlan.mockResolvedValueOnce({ ...publishPlan, id: 'plan_2' }).mockResolvedValueOnce(freshPlan)
    api.applyPublishPlan.mockRejectedValueOnce(new TestApiError(refusal, 409))

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))
    await user.click(await screen.findByRole('button', { name: 'Apply all pending changes' }))

    expect(
      await screen.findByText('MOSAIC has already re-planned. Review the fresh plan below before you apply it.'),
    ).toBeVisible()
    expect(screen.getByText("MOSAIC didn't apply the plan you reviewed")).toBeVisible()
    expect(screen.getByText(refusal)).toBeVisible()
    expect(screen.queryByText(/earlier plan was rejected/)).not.toBeInTheDocument()
    expect(screen.getByText('Replace the API that fronts this model.')).toBeVisible()
    expect(api.applyPublishPlan).toHaveBeenCalledWith('pub_1', 'plan_2')

    await user.click(screen.getByRole('button', { name: 'Apply all pending changes' }))

    await waitFor(() => expect(api.applyPublishPlan).toHaveBeenLastCalledWith('pub_1', 'plan_3'))
  })

  it('reports no resource operations without claiming live gateway verification and blocks apply', async () => {
    const user = userEvent.setup()
    const unchanged: PublishPlan = {
      ...publishPlan,
      id: 'plan_2',
      warnings: [],
      steps: [{ ...publishPlan.steps[0], action: 'noChange', reason: 'The API already matches this publication.', existed: true }],
    }
    api.listPublications.mockResolvedValue([publication])
    api.createPublishPlan.mockResolvedValue(unchanged)

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))

    expect(
      await screen.findByText('This plan lists no resource operations. It is not a live verification of gateway behavior.'),
    ).toBeVisible()
    expect(screen.queryByText('API Management already matches this publication. Nothing to apply.')).not.toBeInTheDocument()
    expect(within(screen.getByRole('table', { name: 'Publish plan steps' })).getByText('No change')).toBeVisible()
    const applyPlan = screen.getByRole('button', { name: 'Apply all pending changes' })
    expect(applyPlan).toBeDisabled()
    await user.click(applyPlan)
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it.each(['failed', 'rolledBack'] as const)(
    'retries a %s publication through a review of a fresh plan',
    async (status) => {
      const user = userEvent.setup()
      api.listPublications.mockResolvedValue([{ ...publication, status, lastAppliedAt: null }])
      api.createPublishPlan.mockResolvedValue({ ...publishPlan, id: 'plan_2' })

      renderPage()

      const table = await screen.findByRole('region', { name: 'Published model details' })
      await user.click(within(table).getByRole('button', { name: /Review changes|Review publish plan/ }))
      const applyPlan = await screen.findByRole('button', { name: 'Apply all pending changes' })
      expect(api.applyPublishPlan).not.toHaveBeenCalled()
      await user.click(applyPlan)

      await waitFor(() => expect(api.applyPublishPlan).toHaveBeenCalledWith('pub_1', 'plan_2'))
    },
  )

  it('does not claim the models page never changes API Management', async () => {
    renderPage()

    expect(
      await screen.findByText(/Reviewing does not apply changes to API Management/i),
    ).toBeVisible()
    expect(
      screen.queryByText(/MOSAIC never changes API Management or your model resources/i),
    ).not.toBeInTheDocument()
  })

  it('asks before removing a publication record', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([{ ...publication, status: 'draft' }])

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Remove MOSAIC record' }))

    const dialog = await screen.findByRole('alertdialog', { name: 'Remove GPT-4o production?' })
    expect(dialog).toHaveTextContent(
      'MOSAIC deletes its record of this publication. Nothing changes in API Management.',
    )
    expect(api.deletePublication).not.toHaveBeenCalled()

    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(api.deletePublication).not.toHaveBeenCalled()

    // The rest of the page stays hidden from assistive technology for a moment after the modal
    // dialog is gone, so the first role query outside it has to wait.
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Remove MOSAIC record' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Remove publication',
      }),
    )

    await waitFor(() => expect(api.deletePublication).toHaveBeenCalledWith('pub_1'))
    expect(
      await screen.findByText(
        'Removed the publication record. Nothing changed in API Management.',
      ),
    ).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('keeps publication write blockers in the secondary action menu', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([{ ...publication, accessState: 'unknown' }])
    renderPage()
    const table = await screen.findByRole('region', { name: 'Published model details' })
    expect(within(table).getByRole('button', { name: 'Review changes' })).toBeDisabled()
    await openRowMenu(user, table)
    const unpublish = await screen.findByRole('menuitem', { name: 'Unpublish' })
    expect(unpublish).toHaveAttribute('aria-disabled', 'true')
    await user.click(unpublish)
    expect(api.planUnpublishPublication).not.toHaveBeenCalled()
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('surfaces the conflict message when removing a publication that still owns resources', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([publication])
    api.deletePublication.mockRejectedValue(
      new TestApiError('Unpublish before removing this publication.', 409),
    )

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Remove MOSAIC record' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: 'Remove publication' }))

    const refusal = await within(dialog).findByRole('group', { name: "MOSAIC didn't remove this publication" })
    expect(screen.getByRole('alertdialog', { name: 'Remove GPT-4o production?' })).toBe(dialog)
    expect(dialog).toBeVisible()
    expect(refusal).toHaveTextContent("MOSAIC didn't remove this publication")
    expect(refusal).toHaveTextContent('Unpublish before removing this publication.')
    expect(screen.queryByText('Unable to load data')).not.toBeInTheDocument()
  })

  it('asks before unpublishing, and unpublishes only the plan it reviewed', async () => {
    const user = userEvent.setup()
    api.listPublications.mockResolvedValue([publication])

    renderPage()

    const table = await screen.findByRole('region', { name: 'Published model details' })
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Unpublish' }))

    const dialog = await screen.findByRole('alertdialog', { name: 'Unpublish GPT-4o production?' })
    expect(await within(dialog).findByRole('table', { name: 'Unpublish plan steps' })).toHaveTextContent(
      'Delete the API that fronts this model. The gateway stops serving it.',
    )
    expect(api.planUnpublishPublication).toHaveBeenCalledWith('pub_1')
    expect(api.unpublishPublication).not.toHaveBeenCalled()

    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(api.unpublishPublication).not.toHaveBeenCalled()
    // The persistent overflow trigger, not the unmounted menu item, restores dialog focus.
    expect(within(table).getByRole('button', { name: /^More actions for/, hidden: true })).toHaveAttribute(
      'data-tabster',
      expect.stringContaining('restorer'),
    )

    // The page stays hidden from assistive technology for a moment after the modal closes.
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Unpublish' }))
    const reopened = await screen.findByRole('alertdialog')
    await user.click(await within(reopened).findByRole('button', { name: 'Unpublish model' }))

    await waitFor(() => expect(api.unpublishPublication).toHaveBeenCalledWith('pub_1', 'unpublish_plan_1'))
    expect(api.unpublishPublication).toHaveBeenCalledTimes(1)
    expect(api.planUnpublishPublication).toHaveBeenCalledTimes(2)
  })

  it('shows when a publication was unpublished, and keeps Re-plan to publish it again', async () => {
    const user = userEvent.setup()
    const unpublishedAt = '2026-09-30T11:20:00Z'
    api.listPublications.mockResolvedValue([
      { ...publication, status: 'draft', unpublishedAt },
      // Unpublished before MOSAIC recorded when: a draft that was applied once and owns nothing.
      { ...publication, id: 'pub_2', displayName: 'Older unpublish', status: 'draft' },
    ])

    renderPage()

    const details = await screen.findByRole('region', { name: 'Published model details' })
    expect(await within(details).findByText(`Unpublished ${new Date(unpublishedAt).toLocaleString()}`)).toBeVisible()
    expect(within(details).getByText('Unpublished')).toBeVisible()
    await user.click(within(screen.getByRole('list', { name: 'Published models' })).getByRole('button', { name: /Older unpublish/ }))
    expect(within(details).getAllByText('Unpublished')).toHaveLength(2)
    expect(within(details).queryByText('Draft')).not.toBeInTheDocument()
    expect(within(details).queryByText(new Date(publication.lastAppliedAt!).toLocaleString())).not.toBeInTheDocument()
    await user.click(within(screen.getByRole('list', { name: 'Published models' })).getByRole('button', { name: /GPT-4o production/ }))
    await user.click(within(details).getByRole('button', { name: /Review changes|Review publish plan/ }))

    await waitFor(() => expect(api.createPublishPlan).toHaveBeenCalledWith('pub_1'))
    expect(await screen.findByRole('button', { name: 'Apply all pending changes' })).toBeEnabled()
  })

  it.each(['published', 'imported'])('edits the exact %s catalog offering through Write and Review without publishing', async (section) => {
    const user = userEvent.setup()
    let record: ModelApi = { ...modelApi, publicationId: publication.id, visibility: 'private', summary: 'Before editing' }
    api.listModelApis.mockImplementation(async () => [record])
    api.listPublications.mockResolvedValue([{ ...publication, modelApiId: record.id }])
    api.updateModelApiCatalog.mockImplementation(async (_id: string, payload: { summary: string | null }) => {
      record = { ...record, ...payload }
      return record
    })
    renderPage(`/models?tab=${section}&filter=keep`)
    await user.click(await screen.findByRole('button', { name: `Edit catalog summary for ${section === 'published' ? publication.displayName : record.displayName}` }))
    const editor = await screen.findByRole('region', { name: 'Edit catalog summary' })
    const input = within(editor).getByRole('textbox', { name: 'Catalog summary (optional)' })
    await user.clear(input)
    await user.type(input, 'New catalog copy')
    await user.click(within(editor).getByRole('button', { name: 'Review summary' }))
    expect(api.updateModelApiCatalog).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Save summary' }))
    await waitFor(() => expect(api.updateModelApiCatalog).toHaveBeenCalledExactlyOnceWith(record.id, { summary: 'New catalog copy' }))
    expect(await screen.findByText('Catalog summary saved.')).toBeVisible()
    await waitFor(() => expect(screen.getByTestId('location')).not.toHaveTextContent('mode=edit'))
    expect(screen.getByTestId('location')).toHaveTextContent(`selected=${section === 'published' ? publication.id : record.id}`)
    expect(screen.getByTestId('location')).toHaveTextContent('filter=keep')
    expect(record.visibility).toBe('private')
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
    expect(api.createPublishPlan).not.toHaveBeenCalled()
    expect(api.linkPublicationModelApi).not.toHaveBeenCalled()
  })

  it('says an imported model API is hidden from the portal while its publication is unpublished', async () => {
    const user = userEvent.setup()
    const unpublishedApi = { ...modelApi, id: 'modelApi_2', displayName: 'Unpublished chat', importedFromSnapshotId: null, publicationId: 'pub_1' }
    const liveApi = { ...modelApi, id: 'modelApi_3', displayName: 'Live chat', importedFromSnapshotId: null, publicationId: 'pub_2' }
    api.listModelApis.mockResolvedValue([modelApi, unpublishedApi, liveApi])
    api.listPublications.mockResolvedValue([
      { ...publication, status: 'draft', unpublishedAt: '2026-09-30T11:20:00Z' },
      {
        ...publication,
        id: 'pub_2',
        resources: [
          { kind: 'api', name: publication.apiName, resourceId: '/apis/gpt-4o-api', createdByMosaic: true, appliedAt: '2026-09-01T12:30:00Z' },
        ],
      },
    ])

    renderPage('/models?tab=imported')

    const table = await screen.findByRole('region', { name: 'Imported model API details' })
    const note = "Hidden from the portal catalog while it isn't published."
    const select = async (name: string) => user.click(within(screen.getByRole('list', { name: 'Imported model APIs' })).getByRole('button', { name: new RegExp(name) }))
    await select('Unpublished chat')
    expect(await within(table).findByText(note)).toBeVisible()
    await select('Live chat')
    expect(within(table).queryByText(note)).not.toBeInTheDocument()
    await select('Chat completions')
    expect(within(table).queryByText(note)).not.toBeInTheDocument()
  })

  it('opens the registration dialog from the shell query and clears it when closed', async () => {
    const user = userEvent.setup()
    renderPage('/models?register=1')

    expect(await screen.findByRole('region', { name: 'Register model endpoint' })).toBeVisible()
    expect(await screen.findByLabelText(/Azure resource ID/i)).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Cancel' }))

    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/models')
    })
  })

  it('keeps model identity in a selectable list and secondary metadata in the selected detail', async () => {
    const user = userEvent.setup()
    api.listModelApis.mockResolvedValue([modelApi, { ...modelApi, id: 'modelApi_2', displayName: 'Embeddings' }])
    renderPage('/models?tab=imported&filter=keep')
    const list = await screen.findByRole('list', { name: 'Imported model APIs' })
    expect(within(list).queryByText(modelApi.serviceUrl!)).not.toBeInTheDocument()
    expect(within(list).queryByRole('combobox')).not.toBeInTheDocument()
    await user.click(within(list).getByRole('button', { name: /Embeddings/ }))
    const details = screen.getByRole('region', { name: 'Imported model API details' })
    expect(within(details).getByRole('heading', { name: 'Embeddings' })).toBeVisible()
    expect(within(details).getByText(modelApi.serviceUrl!)).toBeVisible()
    expect(screen.getByTestId('location')).toHaveTextContent('selected=modelApi_2')
    expect(screen.getByTestId('location')).toHaveTextContent('filter=keep')
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('shows an unavailable selection instead of silently choosing a different model', async () => {
    api.listModelApis.mockResolvedValue([modelApi])
    renderPage('/models?tab=imported&selected=deleted&filter=keep')
    expect(await screen.findByText('This resource is no longer available.')).toBeVisible()
    expect(screen.queryByRole('combobox', { name: /Catalog visibility/ })).not.toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('selected=deleted')
  })

  it('loads a directly linked review once and never applies it on opening', async () => {
    api.listPublications.mockResolvedValue([publication])
    renderPage('/models?tab=published&mode=review&selected=pub_1&filter=keep')
    expect(await screen.findByRole('region', { name: 'Review model changes' })).toBeVisible()
    expect(await screen.findByRole('table', { name: 'Publish plan steps' })).toBeVisible()
    expect(api.createPublishPlan).toHaveBeenCalledExactlyOnceWith('pub_1')
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('filter=keep')
  })

  it('returns from import with the imported model selected and the original filters intact', async () => {
    const user = userEvent.setup()
    api.listModelApis.mockResolvedValueOnce([]).mockResolvedValue([modelApi])
    renderPage('/models?tab=imported&mode=import&filter=keep')
    await user.click(await screen.findByRole('button', { name: 'Import 1' }))
    const details = await screen.findByRole('region', { name: 'Imported model API details' })
    expect(await within(details).findByRole('heading', { name: 'Chat completions' })).toBeVisible()
    expect(screen.getByTestId('location')).toHaveTextContent('selected=modelApi_1')
    expect(screen.getByTestId('location')).toHaveTextContent('filter=keep')
    expect(screen.getByTestId('location')).not.toHaveTextContent('mode=import')
    expect(api.importModelApis).toHaveBeenCalledExactlyOnceWith('gateway_1', ['chat-api'])
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('protects dirty registration on section navigation and keeps credentials out of the URL', async () => {
    const user = userEvent.setup()
    renderPage('/models?tab=endpoints&mode=new&filter=keep')
    const editor = await screen.findByRole('region', { name: 'Register model endpoint' })
    await user.click(within(editor).getByRole('tab', { name: 'Azure AI with an API key' }))
    await user.type(within(editor).getByLabelText(/^API key/), 'fictional-ephemeral-key')
    expect(screen.getByTestId('location')).not.toHaveTextContent('fictional-ephemeral-key')
    await user.click(screen.getByRole('button', { name: 'Published models' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Stay' }))
    expect(within(editor).getByLabelText(/^API key/)).toHaveValue('fictional-ephemeral-key')
    await user.click(within(editor).getByRole('button', { name: 'Back' }))
    await user.click(screen.getByRole('button', { name: 'Discard changes' }))
    expect(await screen.findByRole('button', { name: 'Register endpoint' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Register endpoint' }))
    const reopened = await screen.findByRole('region', { name: 'Register model endpoint' })
    await user.click(within(reopened).getByRole('tab', { name: 'Azure AI with an API key' }))
    expect(within(reopened).getByLabelText(/^API key/)).toHaveValue('')
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })

  it('edits endpoint metadata in the workspace and returns with the saved endpoint selected', async () => {
    const user = userEvent.setup()
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
    api.updateModelEndpoint.mockResolvedValue(modelEndpoint({ name: 'Renamed models' }))
    renderPage('/models?tab=endpoints&selected=endpoint_1&mode=edit&filter=keep')
    const editor = await screen.findByRole('region', { name: 'Edit Contoso models' })
    await user.clear(within(editor).getByRole('textbox', { name: 'Display name' }))
    await user.type(within(editor).getByRole('textbox', { name: 'Display name' }), 'Renamed models')
    await user.click(within(editor).getByRole('button', { name: 'Save endpoint' }))
    await waitFor(() => expect(api.updateModelEndpoint).toHaveBeenCalledExactlyOnceWith('endpoint_1', { name: 'Renamed models' }))
    expect(await screen.findByRole('list', { name: 'Registered model endpoints' })).toBeVisible()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('selected=endpoint_1')
    expect(screen.getByTestId('location')).toHaveTextContent('filter=keep')
    expect(screen.getByTestId('location')).not.toHaveTextContent('mode=edit')
    expect(api.applyPublishPlan).not.toHaveBeenCalled()
  })
})


const AI_RESOURCE_ID =
  '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-contoso-ai' +
  '/providers/Microsoft.CognitiveServices/accounts/contoso-aoai'

const CURRENT_CHECK = {
  rulesRevision: 'test-rules/1',
  currentRulesRevision: 'test-rules/1',
  freshness: 'current',
} as const

function modelEndpoint(overrides: Partial<ModelEndpoint> = {}): ModelEndpoint {
  return {
    id: 'endpoint_1',
    tenantId: 'tenant-test',
    name: 'Contoso models',
    provider: 'azureOpenAi',
    endpoint: 'https://contoso-aoai.openai.azure.com/',
    detailEvidence: {
      endpointSource: 'account', providerSource: 'accountKind',
      endpointConfirmedAt: '2026-09-01T12:00:00Z',
      providerConfirmedAt: '2026-09-01T12:00:00Z',
      accountReadAt: '2026-09-01T12:00:00Z',
    },
    azureResourceId: AI_RESOURCE_ID,
    subscriptionId: '00000000-0000-0000-0000-000000000000',
    resourceGroup: 'rg-contoso-ai',
    accountName: 'contoso-aoai',
    projectName: null,
    environment: null,
    azureEnvironmentTag: null,
    environmentLabel: 'dev',
    authMode: 'managedIdentity',
    credentialReferenceId: null,
    status: 'connected',
    access: {
      ...CURRENT_CHECK,
      canRead: true,
      evaluation: 'effectivePermissions',
      checkedAt: '2026-09-01T12:00:00Z',
      missingActions: [],
      remediation: null,
      message: 'MOSAIC can enumerate models on this endpoint.',
    },
    runtimeAccess: [],
    capabilities: {
      kind: 'OpenAI',
      skuName: 'S0',
      location: 'eastus2',
      provisioningState: 'Succeeded',
      publicNetworkAccess: 'Enabled',
      localAuthDisabled: false,
      managementApiVersion: '2024-10-01',
      notes: [],
    },
    inventory: {
      deployments: 2,
      availableModels: 3,
      succeededDeployments: 2,
      deprecatedDeployments: 0,
    },
    lastSyncedAt: '2026-09-01T12:05:00Z',
    lastSyncError: null,
    createdAt: '2026-09-01T11:00:00Z',
    updatedAt: '2026-09-01T12:05:00Z',
    ...overrides,
  }
}

function runtimeAccess(
  overrides: Partial<GatewayRuntimeAccess> = {},
): GatewayRuntimeAccess {
  return {
    ...CURRENT_CHECK,
    gatewayId: 'gateway_1',
    gatewayName: 'Development gateway',
    apimPrincipalId: '11111111-1111-1111-1111-111111111111',
    canInvoke: false,
    evaluation: 'roleAssignments',
    checkedAt: '2026-09-01T12:00:00Z',
    requiredRoleName: 'Cognitive Services OpenAI User',
    requiredRoleDefinitionId: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd',
    assignmentScope: null,
    inherited: false,
    remediation: {
      roleName: 'Cognitive Services OpenAI User',
      roleDefinitionId: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd',
      scope: AI_RESOURCE_ID,
      principalId: '11111111-1111-1111-1111-111111111111',
      command: 'az role assignment create --assignee-object-id "11111111-1111-1111-1111-111111111111"',
    },
    message:
      "The gateway's managed identity does not hold Cognitive Services OpenAI User on this endpoint.",
    ...overrides,
  }
}

function suggestionView(
  overrides: Partial<ModelEndpointSuggestionView> = {},
): ModelEndpointSuggestionView {
  return {
    suggestions: [],
    scanIssues: [],
    partialScans: [],
    subscriptionsScanned: 0,
    scanStatus: 'notConfigured',
    scanMessage: null,
    scanRemediation: [],
    ...overrides,
  }
}

function gatewaySuggestion(): ModelEndpointSuggestion {
  return {
    source: 'gatewayBackend',
    endpoint: 'https://other-account.openai.azure.com/',
    azureResourceId: null,
    accountName: null,
    resourceGroup: null,
    subscriptionId: null,
    kind: null,
    location: null,
    provider: 'azureOpenAi',
    alreadyRegistered: false,
    modelEndpointId: null,
    reason: 'The gateway apim-contoso-dev routes traffic to this host.',
  }
}

function scannedAzureSuggestion(): ModelEndpointSuggestion {
  return {
    source: 'subscriptionScan',
    endpoint: 'https://contoso-aoai.openai.azure.com/',
    azureResourceId: AI_RESOURCE_ID,
    accountName: 'contoso-aoai',
    resourceGroup: 'rg-contoso-ai',
    subscriptionId: '00000000-0000-0000-0000-000000000000',
    kind: 'OpenAI',
    location: 'eastus2',
    provider: 'azureOpenAi',
    alreadyRegistered: false,
    modelEndpointId: null,
    reason: 'Found in an accessible subscription.',
    azureEnvironmentTag: 'dev',
    suggestedEnvironment: 'development',
  }
}

function readerAtSubscription(subscriptionId: string): AccessRemediation {
  const scope = `/subscriptions/${subscriptionId}`
  return {
    roleName: 'Reader',
    roleDefinitionId: 'acdd72a7-3385-48ef-bd42-f606fba81ae7',
    scope,
    principalId: 'mosaic-mi',
    command:
      'az role assignment create --assignee-object-id "mosaic-mi"' +
      ` --assignee-principal-type ServicePrincipal --role "Reader" --scope "${scope}"`,
  }
}

const SCAN_EXPLANATION =
  'Endpoints can still be registered by pasting a resource ID, and granting Reader at ' +
  'subscription scope lets MOSAIC suggest them.'

const SCAN_ROLE_DELAY =
  'Azure can take several minutes, and occasionally longer, to apply a new role. If the scan ' +
  'still reports this right after the grant, wait a few minutes and refresh this page.'

function partialScan(subscriptionId: string, displayName: string | null): SubscriptionScanIssue {
  return {
    subscriptionId,
    displayName,
    message:
      'MOSAIC can read only some resources in this subscription, so any Azure AI resources it ' +
      'cannot read are not suggested here. Endpoints can still be registered by resource ID.',
    remediation: readerAtSubscription(subscriptionId),
  }
}

function subscriptionSuggestion(): ModelEndpointSuggestion {
  return {
    source: 'subscriptionScan',
    endpoint: 'https://contoso-aoai.openai.azure.com/',
    azureResourceId: AI_RESOURCE_ID,
    accountName: 'contoso-aoai',
    resourceGroup: 'rg-contoso-ai',
    subscriptionId: '00000000-0000-0000-0000-000000000000',
    kind: 'OpenAI',
    location: 'eastus2',
    provider: 'azureOpenAi',
    alreadyRegistered: false,
    modelEndpointId: null,
    reason: 'Found in subscription 00000000-0000-0000-0000-000000000000.',
  }
}

const PROJECT_RESOURCE_ID = `${AI_RESOURCE_ID}/projects/team-a`
const SUBSCRIPTION_SCOPE = '/subscriptions/00000000-0000-0000-0000-000000000000'
const FOUNDRY_USER = '53ca6127-db72-4b80-b1b0-d745d6d5456d'
const OPENAI_USER = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
const CHAT_ACTION = 'Microsoft.CognitiveServices/accounts/OpenAI/deployments/chat/completions/action'
const EMBEDDINGS_ACTION =
  'Microsoft.CognitiveServices/accounts/OpenAI/deployments/embeddings/action'

/** Matches the innermost element whose text, across child elements, is exactly `text`. */
function sentence(text: string) {
  return (_content: string, element: Element | null) =>
    element?.textContent === text &&
    Array.from(element.children).every((child) => child.textContent !== text)
}

function grantAt(scope: string, roleName: string, roleDefinitionId: string): AccessRemediation {
  return {
    roleName,
    roleDefinitionId,
    scope,
    principalId: '11111111-1111-1111-1111-111111111111',
    command:
      'az role assignment create --assignee-object-id "11111111-1111-1111-1111-111111111111"' +
      ` --assignee-principal-type ServicePrincipal --role "${roleName}" --scope "${scope}"`,
  }
}

describe('ModelsPage model endpoints', () => {
  function renderPage(entry = '/models?tab=endpoints') {
    return renderModelsPage(entry)
  }
  beforeEach(() => {
    vi.clearAllMocks()
    api.listGateways.mockResolvedValue([gateway])
    api.listEnvironmentFindings.mockResolvedValue({
      items: [],
      limitations: [],
      generatedAt: '2026-09-01T12:00:00Z',
    })
    api.getEnvironmentCatalog.mockResolvedValue({
      environments: [
        {
          key: 'development',
          displayName: 'Development',
          description: null,
          color: 'brand',
          production: false,
          aliases: [],
          acceptsEndpointsFrom: [],
          order: 10,
          builtIn: true,
          usage: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
        },
      ],
      requireClassification: false,
      unclassified: { gateways: 0, modelEndpoints: 0, mcpEndpoints: 0 },
      compatibility: [],
      updatedAt: null,
    })
    api.listModelApis.mockResolvedValue([])
    api.listPublications.mockResolvedValue([])
    api.listModelEndpoints.mockResolvedValue([])
    api.listSuggestedModelEndpoints.mockResolvedValue(suggestionView())
    api.listModelDeployments.mockResolvedValue([])
    api.listModelDeploymentRuns.mockResolvedValue([])
    api.getModelDeploymentAccess.mockResolvedValue({
      canDeploy: true, evaluation: 'allowed', requiredActions: [], missingActions: [],
      message: 'Deployment permissions verified.', quotaStatus: 'read',
    })
    api.getDeployableModels.mockResolvedValue({
      endpointId: 'endpoint_1', target: null, models: [], raiPolicies: [],
      checkedAt: '2026-09-01T12:00:00Z',
      access: {
        canDeploy: true, evaluation: 'allowed', requiredActions: [], missingActions: [],
        checkedAt: '2026-09-01T12:00:00Z', message: 'Deployment permissions verified.',
      },
    })
    api.listEndpointPools.mockResolvedValue([])
  })

  it('distinguishes opt-in Azure deployment from publishing and inference', async () => {
    renderPage()

    expect(
      await screen.findByText(/deploy new models to opted-in Azure accounts/i),
    ).toBeVisible()
    expect(screen.getByText(/publishing through API Management remains a separate action/i)).toBeVisible()
  })

  it('qualifies placeholders and keeps superseded advice explicitly historical without checking on read', async () => {
    const user = userEvent.setup()
    const original = modelEndpoint()
    api.listModelEndpoints.mockResolvedValue([modelEndpoint({
      provider: 'azureAiFoundry',
      endpoint: 'https://contoso-aoai.cognitiveservices.azure.com/',
      detailEvidence: { endpointSource: 'resourceIdPlaceholder', providerSource: 'default' },
      access: { ...original.access, rulesRevision: 'older', freshness: 'stale',
        remediation: runtimeAccess().remediation },
    })])
    renderPage()

    expect(await screen.findByText('MOSAIC access check out of date')).toBeVisible()
    expect(screen.getAllByText('Unconfirmed')).toHaveLength(2)
    expect(screen.getByText('Placeholder generated from the resource ID.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Copy historical command' })).not.toBeVisible()
    await user.click(screen.getByText('Previous MOSAIC access check and role advice — historical, not current'))
    expect(screen.getByRole('button', { name: 'Copy historical command' })).toBeVisible()
    expect(api.preflightModelEndpoint).not.toHaveBeenCalled()
    expect(api.getModelEndpointRuntimeAccess).not.toHaveBeenCalled()
  })

  it('distinguishes a never-checked record from legacy facts whose confirmation was not recorded', async () => {
    api.listModelEndpoints.mockResolvedValue([modelEndpoint({
      detailEvidence: null,
      access: { canRead: false, evaluation: 'notEvaluated', missingActions: [] },
    })])
    renderPage()

    expect(await screen.findByText('No access check recorded for MOSAIC access')).toBeVisible()
    expect(screen.getAllByText('Confirmation not recorded')).toHaveLength(2)
    expect(screen.queryByText('MOSAIC access check out of date')).not.toBeInTheDocument()
    expect(api.preflightModelEndpoint).not.toHaveBeenCalled()
  })

  it('runs explicit preflight with pending and unchanged-result feedback while retaining action focus', async () => {
    const user = userEvent.setup()
    const endpoint = modelEndpoint()
    api.listModelEndpoints.mockResolvedValue([endpoint])
    let finish!: (value: ModelEndpoint) => void
    api.preflightModelEndpoint.mockImplementation(() => new Promise<ModelEndpoint>(resolve => { finish = resolve }))
    renderPage()

    const button = await screen.findByRole('button', { name: 'Check access' })
    await user.click(button)
    expect(screen.getByRole('button', { name: 'Checking access…' })).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveFocus()
    expect(api.preflightModelEndpoint).toHaveBeenCalledExactlyOnceWith(endpoint.id)
    expect(api.getModelEndpointRuntimeAccess).not.toHaveBeenCalled()

    await act(async () => finish(endpoint))

    expect(await screen.findByText(/Access check completed at/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Check access' })).toHaveFocus()
    expect(screen.queryByText('Access granted')).not.toBeInTheDocument()
  })

  it('shows a failed explicit check without discarding the previous evidence', async () => {
    const user = userEvent.setup()
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
    api.preflightModelEndpoint.mockRejectedValue(new Error('The saved check could not be updated.'))
    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Check access' }))

    expect(await screen.findByText('MOSAIC could not complete this access check')).toBeVisible()
    expect(screen.getByText('MOSAIC can enumerate models on this endpoint.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Check access' })).toHaveFocus()
  })

  it('invites registration when nothing is onboarded', async () => {
    renderPage()

    expect(await screen.findByText('No model endpoints yet')).toBeVisible()
  })

  it('asks before removing an endpoint and says what goes with it', async () => {
    const user = userEvent.setup()
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({ inventory: { deployments: 6, availableModels: 3, succeededDeployments: 6, deprecatedDeployments: 0 } }),
    ])
    api.deleteModelEndpoint.mockResolvedValue(undefined)

    renderPage()

    const table = await screen.findByRole('region', { name: 'Model endpoint details' })
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))

    const dialog = await screen.findByRole('alertdialog', { name: 'Remove Contoso models?' })
    expect(dialog).toHaveTextContent(
      'MOSAIC deletes its record of this endpoint, its 6 synced models and its sync history. ' +
        'Nothing changes in Azure: the resource and its deployments stay as they are.',
    )
    expect(api.deleteModelEndpoint).not.toHaveBeenCalled()

    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(api.deleteModelEndpoint).not.toHaveBeenCalled()

    // The rest of the page stays hidden from assistive technology for a moment after the modal
    // dialog is gone, so the first role query outside it has to wait.
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Remove endpoint',
      }),
    )

    await waitFor(() => expect(api.deleteModelEndpoint).toHaveBeenCalledWith('endpoint_1'))
    expect(
      await screen.findByText('Removed Contoso models from MOSAIC. Nothing changed in Azure.'),
    ).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('keeps the dialog open and lists the publications when removal is refused', async () => {
    const user = userEvent.setup()
    const message =
      'Unpublish the models published from Contoso models before removing it. Their APIs ' +
      'would keep serving traffic in API Management with nothing in MOSAIC to change or ' +
      'remove them.'
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
    api.deleteModelEndpoint.mockRejectedValue(
      new TestApiError(message, 409, {
        message,
        details: {
          id: 'endpoint_1',
          name: 'Contoso models',
          publications: [
            { id: 'pub_1', displayName: 'GPT-4o production', status: 'published', gatewayId: 'gateway_1' },
            { id: 'pub_2', displayName: 'Embeddings', status: 'failed', gatewayId: 'gateway_1' },
          ],
        },
      }),
    )

    renderPage()

    const table = await screen.findByRole('region', { name: 'Model endpoint details' })
    await openRowMenu(user, table)
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: 'Remove endpoint' }))

    const refusal = await within(dialog).findByRole('group', { name: "MOSAIC didn't remove this endpoint" })
    // Queries within a dialog that has closed still find its detached content, so check it's still
    // the open dialog on the page.
    expect(screen.getByRole('alertdialog', { name: 'Remove Contoso models?' })).toBe(dialog)
    expect(refusal).toHaveTextContent("MOSAIC didn't remove this endpoint")
    expect(refusal).toHaveTextContent(message)
    const blocking = within(dialog).getByRole('list', { name: 'Publications blocking removal' })
    expect(
      within(blocking)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(['GPT-4o production (Published)', 'Embeddings (Failed)'])
    expect(screen.queryByText('Unable to load data')).not.toBeInTheDocument()
    // The open modal dialog hides the rest of the page from assistive technology, so include hidden
    // elements to find the table behind it.
    expect(
      document.querySelector('[aria-label="Model endpoint details"]'),
    ).toHaveTextContent('Contoso models')
  })

  it('shows why the Register dialog was refused', async () => {
    const user = userEvent.setup()
    const message =
      "MOSAIC already lists this resource's models through Team A project, a Foundry project " +
      "on it. A Foundry project's models are deployed on its parent resource, so registering " +
      'both would list every deployment twice.'
    api.registerModelEndpoint.mockRejectedValue(
      new TestApiError(message, 409, {
        message,
        details: { id: 'endpoint_project', name: 'Team A project' },
      }),
    )

    renderPage('/models?register=1')

    const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
    await user.click(within(dialog).getByLabelText(/Azure resource ID/i))
    await user.paste(AI_RESOURCE_ID)
    await user.click(within(dialog).getByRole('button', { name: 'Register' }))

    await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalled())
    expect(api.registerModelEndpoint.mock.calls[0][0]).toMatchObject({
      azureResourceId: AI_RESOURCE_ID,
    })
    expect(await within(dialog).findByText(message)).toBeVisible()
    expect(within(dialog).getByText("MOSAIC didn't register this endpoint")).toBeVisible()
    expect(screen.queryByText('Unable to load data')).not.toBeInTheDocument()
  })

  it("opens a suggestion's registration dialog with the suggested environment", async () => {
    const user = userEvent.setup()
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({
        suggestions: [
          scannedAzureSuggestion(),
        ],
        subscriptionsScanned: 1,
        scanStatus: 'scanned',
      }),
    )

    renderPage()

    const heading = await screen.findByRole('heading', { name: 'Endpoints MOSAIC found' })
    const card = heading.closest('.fui-Card') as HTMLElement
    await user.click(within(card).getByRole('button', { name: 'Register' }))

    const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
    expect(within(dialog).getByDisplayValue(AI_RESOURCE_ID)).toBeVisible()
    expect(within(dialog).getByText(/Suggested: Development/)).toBeVisible()
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()
  })

  it.each([
    ['a Commercial account', {}, true],
    ['an Azure Government account', { azureCloud: 'government', azureConnectionId: 'connection-gov' }, true],
    ['an account reached with an API key', { azureResourceId: null, authMode: 'apiKey' }, false],
    ['the Anthropic API', { azureResourceId: null, authMode: 'apiKey', provider: 'anthropic' }, true],
    ['the OpenAI API', { azureResourceId: null, authMode: 'apiKey', provider: 'openAi' }, true],
    ['the Anthropic API, with its key in Azure Government', { azureResourceId: null, authMode: 'apiKey', provider: 'anthropic', azureCloud: 'government' }, false],
    ['AWS Bedrock', { azureResourceId: null, authMode: 'apiKey', provider: 'awsBedrock' }, true],
    ['Google Vertex AI', { azureResourceId: null, authMode: 'apiKey', provider: 'googleVertex' }, false],
  ] as const)('offers model discovery only where MOSAIC can read the catalog: %s', async (_, overrides, offered) => {
    api.listModelEndpoints.mockResolvedValue([modelEndpoint(overrides)])
    renderPage('/models?tab=endpoints&selected=endpoint_1')
    const details = await screen.findByRole('region', { name: 'Model endpoint details' })
    expect(within(details).queryAllByRole('button', { name: 'Model discovery' })).toHaveLength(offered ? 1 : 0)
  })

  it('registers a discovered resource before deployment and keeps it when deployment is cancelled', async () => {
    const user = userEvent.setup()
    const registered = modelEndpoint({ managementMode: 'observe' })
    api.listModelEndpoints.mockResolvedValueOnce([]).mockResolvedValue([registered])
    api.listSuggestedModelEndpoints.mockResolvedValue(suggestionView({
      suggestions: [scannedAzureSuggestion()], subscriptionsScanned: 1, scanStatus: 'scanned',
    }))
    api.registerModelEndpoint.mockResolvedValue(registered)
    let completeNavigation!: () => void
    const navigation = new Promise<void>((resolve) => { completeNavigation = resolve })
    const { queryClient, router } = renderModelsPage('/models?tab=endpoints', false, ({ request }) =>
      new URL(request.url).searchParams.has('selected') ? navigation : null)

    await user.click(await screen.findByRole('button', { name: 'Register and deploy' }))
    const registration = await screen.findByRole('region', { name: 'Register model endpoint' })
    expect(within(registration).getByDisplayValue(AI_RESOURCE_ID)).toBeVisible()
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    expect(api.applyModelDeployment).not.toHaveBeenCalled()
    await user.click(within(registration).getByRole('button', { name: 'Register and continue' }))

    try {
      await waitFor(() => expect(router.state.navigation.state).toBe('loading'))
      await waitFor(() => expect(queryClient.isMutating()).toBe(0))
      expect(registration).toBeVisible()
      expect(screen.queryByRole('region', { name: 'Deploy a model' })).not.toBeInTheDocument()
    } finally {
      completeNavigation()
    }
    const deployment = await screen.findByRole('region', { name: 'Deploy a model' })
    await within(deployment).findByText('Deployment permissions verified.')
    expect(api.registerModelEndpoint.mock.calls[0][0]).toMatchObject({
      azureResourceId: AI_RESOURCE_ID, environment: 'development',
    })
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()
    expect(api.applyModelDeployment).not.toHaveBeenCalled()
    await user.click(within(deployment).getByRole('button', { name: 'Cancel' }))

    const details = await screen.findByRole('region', { name: 'Model endpoint details' })
    expect(within(details).getByText('Contoso models')).toBeVisible()
    expect(within(details).getByRole('button', { name: 'Deploy model' })).toBeEnabled()
    expect(api.deleteModelEndpoint).not.toHaveBeenCalled()
    expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1)
    expect(api.planModelDeployment).not.toHaveBeenCalled()
    expect(api.applyModelDeployment).not.toHaveBeenCalled()
  })

  it('clears deployment continuation when switching to an unsupported registration kind', async () => {
    const user = userEvent.setup()
    api.listSuggestedModelEndpoints.mockResolvedValue(suggestionView({
      suggestions: [scannedAzureSuggestion()], subscriptionsScanned: 1, scanStatus: 'scanned',
    }))
    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Register and deploy' }))
    const registration = await screen.findByRole('region', { name: 'Register model endpoint' })
    await user.click(within(registration).getByRole('tab', { name: 'OpenAI compatible' }))
    expect(within(registration).queryByRole('button', { name: 'Register and continue' })).not.toBeInTheDocument()
    expect(within(registration).getByRole('button', { name: 'Register' })).toBeVisible()
    expect(api.registerModelEndpoint).not.toHaveBeenCalled()
  })

  it('lists registered endpoints with their discovered model count', async () => {
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])

    renderPage()

    const list = await screen.findByRole('list', { name: 'Registered model endpoints' })
    expect(within(list).getByText('Contoso models')).toBeVisible()
    expect(within(list).getByText('Azure OpenAI · 2 models')).toBeVisible()
    expect(within(list).getByText('Connected')).toBeVisible()
  })

  it('separates MOSAIC read access from gateway runtime access', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({ runtimeAccess: [runtimeAccess()] }),
    ])

    renderPage()

    // MOSAIC being able to read the endpoint must not imply the gateway can call it.
    expect(await screen.findByText('MOSAIC can read this endpoint')).toBeVisible()
    expect(
      screen.getByText(/does not hold Cognitive Services OpenAI User/i),
    ).toBeVisible()
  })

  it('explains account and subscription deployment permissions separately from gateway access', async () => {
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
    api.getModelDeploymentAccess.mockResolvedValue({
      canDeploy: false, evaluation: 'denied', scope: AI_RESOURCE_ID,
      missingActions: ['Microsoft.CognitiveServices/accounts/deployments/write'], quotaStatus: 'empty',
    })

    renderPage()

    const readiness = await screen.findByRole('region', { name: 'Deployment readiness' })
    expect(await within(readiness).findByText('Create deployments')).toBeVisible()
    expect(within(readiness).getByText('Action needed')).toBeVisible()
    expect(screen.getByText('Microsoft.CognitiveServices/accounts/deployments/write')).toBeVisible()
    expect(screen.getByText('Cognitive Services Usages Reader')).toBeVisible()
    expect(screen.getByText('subscription scope')).toBeVisible()
    expect(screen.getByText(/This does not mean quota is exhausted/)).toBeVisible()
    expect(screen.getByText('Gateways calling this endpoint')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Deploy model' })).toBeEnabled()
    await userEvent.click(within(readiness).getByRole('button', { name: 'Recheck deployment permissions' }))
    await waitFor(() => expect(api.getModelDeploymentAccess).toHaveBeenCalledTimes(2))
    expect(api.updateModelEndpoint).not.toHaveBeenCalled()
  })

  it('offers a runnable command when the gateway is missing its role', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({ runtimeAccess: [runtimeAccess()] }),
    ])

    renderPage()

    const command = await screen.findByText(/az role assignment create/)
    expect(command.textContent).toContain('11111111-1111-1111-1111-111111111111')
  })

  it('labels an inherited assignment rather than showing it as direct', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        runtimeAccess: [
          runtimeAccess({
            canInvoke: true,
            inherited: true,
            assignmentScope: '/subscriptions/00000000-0000-0000-0000-000000000000',
            remediation: null,
            message: 'Holds the role through an inherited assignment.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText(/Inherited from/)).toBeVisible()
  })

  it('does not report a denial when access could not be evaluated', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        runtimeAccess: [
          runtimeAccess({
            evaluation: 'notEvaluated',
            message: 'MOSAIC cannot confirm whether the gateway can call it.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText(/cannot confirm/i)).toBeVisible()
  })

  it('names the role that satisfied the check and where it is assigned', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        runtimeAccess: [
          runtimeAccess({
            canInvoke: true,
            reason: 'granted',
            // Any sufficient role counts, not only the recommended one.
            grantedRoleName: 'Cognitive Services User',
            grantedRoleDefinitionId: 'a97b65f3-24c7-4388-baec-2e87135dc908',
            assignmentScope: AI_RESOURCE_ID,
            evaluatedScope: AI_RESOURCE_ID,
            requiredDataActions: [CHAT_ACTION],
            roleFindings: [
              {
                kind: 'sufficient',
                roleName: 'Cognitive Services User',
                roleDefinitionId: 'a97b65f3-24c7-4388-baec-2e87135dc908',
                scope: AI_RESOURCE_ID,
                inherited: false,
                missingDataActions: [],
              },
            ],
            remediation: null,
            message:
              "The gateway's managed identity holds Cognitive Services User on this resource, " +
              'which covers every operation MOSAIC publishes from it.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText('Development gateway: can invoke')).toBeVisible()
    expect(
      screen.getByText(
        sentence('Satisfied by Cognitive Services User, assigned directly on contoso-aoai.'),
      ),
    ).toBeVisible()
    expect(screen.queryByText('Role assignments MOSAIC found')).not.toBeInTheDocument()
    expect(screen.queryByText(/Recommended: grant/)).not.toBeInTheDocument()
    // Registered at the account, so the scope checked is the scope registered.
    expect(screen.queryByText(/Checked at/)).not.toBeInTheDocument()
  })

  it('reports a grant inherited from a broader scope as inherited', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        runtimeAccess: [
          runtimeAccess({
            canInvoke: true,
            reason: 'granted',
            grantedRoleName: 'Cognitive Services OpenAI User',
            grantedRoleDefinitionId: OPENAI_USER,
            assignmentScope: SUBSCRIPTION_SCOPE,
            inherited: true,
            evaluatedScope: AI_RESOURCE_ID,
            remediation: null,
            message: 'Holds the role through an inherited assignment.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(
      await screen.findByText(
        sentence(
          'Satisfied by Cognitive Services OpenAI User, inherited from subscription ' +
            '00000000-0000-0000-0000-000000000000. It works, but it is broader than an ' +
            'assignment made directly on the resource.',
        ),
      ),
    ).toBeVisible()
    // The short name is for reading; the full scope stays available.
    expect(screen.getByTitle(SUBSCRIPTION_SCOPE)).toHaveTextContent(
      'subscription 00000000-0000-0000-0000-000000000000',
    )
  })

  it('explains that a project-scoped grant does not reach the parent resource', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        provider: 'azureAiFoundry',
        azureResourceId: PROJECT_RESOURCE_ID,
        projectName: 'team-a',
        capabilities: {
          ...modelEndpoint().capabilities,
          kind: 'AIServices',
        },
        runtimeAccess: [
          runtimeAccess({
            reason: 'narrowerScope',
            requiredRoleName: 'Foundry User',
            requiredRoleDefinitionId: FOUNDRY_USER,
            evaluatedScope: AI_RESOURCE_ID,
            requiredDataActions: [
              'Microsoft.CognitiveServices/accounts/MaaS/chat/completions/action',
              CHAT_ACTION,
            ],
            roleFindings: [
              {
                kind: 'narrowerScope',
                roleName: 'Foundry User',
                roleDefinitionId: FOUNDRY_USER,
                scope: PROJECT_RESOURCE_ID,
                inherited: false,
                missingDataActions: [],
              },
            ],
            remediation: grantAt(AI_RESOURCE_ID, 'Foundry User', FOUNDRY_USER),
            message:
              "The gateway's managed identity holds Foundry User at the project, which is " +
              'narrower than what the published API needs.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText('Development gateway: cannot invoke')).toBeVisible()
    expect(
      screen.getByText(
        sentence(
          'Checked at contoso-aoai, the resource the published API calls. ' +
            "A Foundry project's models are deployed on its parent resource.",
        ),
      ),
    ).toBeVisible()
    expect(
      screen.getByText(
        'Foundry User at project team-a is assigned below the resource the published API ' +
          'calls, so it does not apply there.',
      ),
    ).toBeVisible()
    expect(
      screen.getByText(
        sentence(
          'Recommended: grant Foundry User on contoso-aoai. Any role that grants the data ' +
            'actions the published API needs is also accepted. Someone with permission to ' +
            'assign roles must run:',
        ),
      ),
    ).toBeVisible()
    expect(screen.getByText(/--scope "[^"]*\/accounts\/contoso-aoai"$/)).toBeInTheDocument()
    expect(screen.getByText('Data actions the published API needs')).toBeVisible()
  })

  it('names the data actions a held role does not grant', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        runtimeAccess: [
          runtimeAccess({
            reason: 'missingRole',
            evaluatedScope: AI_RESOURCE_ID,
            requiredDataActions: [CHAT_ACTION, EMBEDDINGS_ACTION],
            roleFindings: [
              {
                kind: 'insufficient',
                roleName: 'Reader',
                roleDefinitionId: 'acdd72a7-3385-48ef-bd42-f606fba81ae7',
                scope: AI_RESOURCE_ID,
                inherited: false,
                missingDataActions: [CHAT_ACTION, EMBEDDINGS_ACTION],
              },
            ],
            remediation: grantAt(AI_RESOURCE_ID, 'Cognitive Services OpenAI User', OPENAI_USER),
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText('Development gateway: cannot invoke')).toBeVisible()
    expect(screen.getByText('Role assignments MOSAIC found')).toBeVisible()
    expect(
      screen.getByText(`Reader at contoso-aoai does not grant ${CHAT_ACTION} and 1 more.`),
    ).toBeVisible()
  })

  it('does not count a conditional assignment as access, nor report it as a denial', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        runtimeAccess: [
          runtimeAccess({
            evaluation: 'notEvaluated',
            reason: 'conditional',
            evaluatedScope: AI_RESOURCE_ID,
            roleFindings: [
              {
                kind: 'conditional',
                roleName: 'Cognitive Services OpenAI User',
                roleDefinitionId: OPENAI_USER,
                scope: AI_RESOURCE_ID,
                inherited: false,
                missingDataActions: [],
              },
            ],
            remediation: grantAt(AI_RESOURCE_ID, 'Cognitive Services OpenAI User', OPENAI_USER),
            message: 'Holds the role only under an ABAC condition MOSAIC cannot prove holds.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText('Development gateway: not confirmed')).toBeVisible()
    expect(screen.queryByText(/can invoke|cannot invoke/)).not.toBeInTheDocument()
    expect(
      screen.getByText(
        'Cognitive Services OpenAI User at contoso-aoai is assigned under an ABAC condition ' +
          'MOSAIC cannot prove holds for these calls, so it is not counted as access.',
      ),
    ).toBeVisible()
  })

  it('reports a gateway with no network path as unable to invoke, whatever its role', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        capabilities: {
          ...modelEndpoint().capabilities,
          publicNetworkAccess: 'Disabled',
        },
        runtimeAccess: [
          runtimeAccess({
            reason: 'networkUnreachable',
            grantedRoleName: 'Cognitive Services OpenAI User',
            grantedRoleDefinitionId: OPENAI_USER,
            assignmentScope: AI_RESOURCE_ID,
            evaluatedScope: AI_RESOURCE_ID,
            networkReachability: 'unreachable',
            roleFindings: [
              {
                kind: 'sufficient',
                roleName: 'Cognitive Services OpenAI User',
                roleDefinitionId: OPENAI_USER,
                scope: AI_RESOURCE_ID,
                inherited: false,
                missingDataActions: [],
              },
            ],
            remediation: null,
            message:
              'Public network access to this resource is disabled, and Development gateway is ' +
              'not connected to a virtual network, so it has no network path to the resource ' +
              'whatever roles it holds.',
          }),
        ],
      }),
    ])

    renderPage()

    expect(await screen.findByText('Development gateway: cannot invoke')).toBeVisible()
    expect(screen.getByText(/has no network path to the resource/)).toBeVisible()
    // The role is not what is missing, so MOSAIC neither lists findings nor recommends one.
    expect(
      screen.getByText(
        sentence(
          'The role requirement is met by Cognitive Services OpenAI User, assigned directly on ' +
            'contoso-aoai.',
        ),
      ),
    ).toBeVisible()
    expect(screen.queryByText('Role assignments MOSAIC found')).not.toBeInTheDocument()
    expect(screen.queryByText(/Recommended: grant/)).not.toBeInTheDocument()
  })

  it('shows the endpoint settings that decide whether a gateway can reach it', async () => {
    const keyNote =
      'Key authentication is enabled on this endpoint. Disabling it forces callers, including ' +
      'the gateway, onto managed identity.'
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        capabilities: {
          ...modelEndpoint().capabilities,
          networkDefaultAction: 'Deny',
          networkIpRules: ['203.0.113.0/24'],
          networkVirtualNetworkRuleCount: 2,
          notes: [keyNote],
        },
      }),
    ])

    renderPage()

    const settings = await screen.findByRole('region', { name: 'Endpoint settings' })
    const fact = (label: string) => within(settings).getByText(label).nextElementSibling
    expect(fact('Resource kind')).toHaveTextContent('OpenAI')
    expect(fact('Public network access')).toHaveTextContent('Enabled')
    expect(fact('Key authentication')).toHaveTextContent('Enabled')
    expect(fact('Firewall')).toHaveTextContent(
      'Admits only listed networks (1 address rule, 2 virtual network rules)',
    )
    expect(within(settings).getByText(keyNote)).toBeVisible()
  })

  it('says when the resource kind is not known yet', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        capabilities: {
          managementApiVersion: '2024-10-01',
          notes: [],
        },
      }),
    ])

    renderPage()

    const settings = await screen.findByRole('region', { name: 'Endpoint settings' })
    expect(
      within(settings).getByText('Not confirmed by an account read.'),
    ).toBeVisible()
  })

  it('renders discovered deployments', async () => {
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
    api.listModelDeployments.mockResolvedValue([
      {
        id: 'obsdeployment_1',
        endpointId: 'endpoint_1',
        deploymentName: 'gpt-4o-prod',
        modelName: 'gpt-4o',
        modelVersion: '2024-11-20',
        modelFormat: 'OpenAI',
        modelPublisher: 'OpenAI',
        skuName: 'Standard',
        skuCapacity: 50,
        capacityType: 'payAsYouGo',
        processingScope: 'regional',
        spilloverDeploymentName: null,
        provisioningState: 'Succeeded',
        raiPolicyName: 'Microsoft.DefaultV2',
        capabilities: { chatCompletion: 'true' },
        requestPaths: ['/chat/completions'],
        observedAt: '2026-09-01T12:05:00Z',
      },
    ])

    renderPage()

    expect(await screen.findByText('gpt-4o-prod')).toBeVisible()
    expect(screen.getByText('gpt-4o')).toBeVisible()
    expect(screen.getByText('/chat/completions')).toBeVisible()
    expect(screen.getByText('Pay-as-you-go')).toBeVisible()
    expect(screen.getByText('Standard 50')).toBeVisible()
    expect(screen.getByText('Regional')).toBeVisible()
  })

  it('shows capacity type, processing scope, and Azure spillover on each deployment', async () => {
    api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
    api.listModelDeployments.mockResolvedValue([
      {
        id: 'obsdeployment_ptu',
        endpointId: 'endpoint_1',
        deploymentName: 'gpt-4o-ptu',
        modelName: 'gpt-4o',
        skuName: 'GlobalProvisionedManaged',
        skuCapacity: 100,
        capacityType: 'provisioned',
        processingScope: 'global',
        spilloverDeploymentName: 'gpt-4o-standard',
        provisioningState: 'Succeeded',
        capabilities: {},
        requestPaths: [],
        observedAt: '2026-09-01T12:05:00Z',
      },
      {
        id: 'obsdeployment_dev',
        endpointId: 'endpoint_1',
        deploymentName: 'gpt-4o-dev',
        modelName: 'gpt-4o',
        skuName: 'DeveloperTier',
        capacityType: 'unknown',
        processingScope: 'unknown',
        provisioningState: 'Succeeded',
        capabilities: {},
        requestPaths: [],
        observedAt: '2026-09-01T12:05:00Z',
      },
    ])

    renderPage()

    const table = await screen.findByRole('table', { name: 'Discovered model deployments' })
    const row = (name: string) => within(table).getByText(name).closest('tr') as HTMLElement
    const provisioned = row('gpt-4o-ptu')
    expect(within(provisioned).getByText('Provisioned')).toBeVisible()
    expect(within(provisioned).getByText('GlobalProvisionedManaged 100')).toBeVisible()
    expect(within(provisioned).getByText('Azure spillover to gpt-4o-standard')).toBeVisible()
    expect(within(provisioned).getByText('Global')).toBeVisible()
    // An SKU MOSAIC doesn't recognize is shown as it is, and never guessed at.
    const unrecognized = row('gpt-4o-dev')
    expect(within(unrecognized).getAllByText('Unknown')).toHaveLength(2)
    expect(within(unrecognized).getByText('DeveloperTier')).toBeVisible()
    expect(within(unrecognized).queryByText(/Azure spillover/)).toBeNull()
  })

  describe('the pools that use an endpoint', () => {
    const WARNING =
      'gpt-4o-ptu is also published on its own as Contoso GPT-4o, so portal users would see ' +
      'GPT-4o twice. Make the publication private, or unlist the model in Contoso chat.'

    function observed(deploymentName: string) {
      return {
        id: `obsdeployment_${deploymentName}`,
        endpointId: 'endpoint_1',
        deploymentName,
        modelName: 'gpt-4o',
        modelVersion: '2024-11-20',
        skuName: 'GlobalStandard',
        skuCapacity: 50,
        capacityType: 'standard',
        processingScope: 'global',
        provisioningState: 'Succeeded',
        capabilities: {},
        requestPaths: [],
        observedAt: '2026-09-01T12:05:00Z',
      }
    }

    beforeEach(() => {
      api.listModelEndpoints.mockResolvedValue([modelEndpoint()])
      api.listModelDeployments.mockResolvedValue([observed('gpt-4o-ptu'), observed('gpt-4o-dev')])
    })

    it('links each deployment to the pools that use it', async () => {
      api.listEndpointPools.mockResolvedValue([
        {
          pool: { ...anthropicPool, id: 'modelpool_chat', displayName: 'Contoso chat' },
          gatewayName: 'Contoso AI gateway',
          deployments: [
            {
              deploymentName: 'gpt-4o-ptu',
              poolModelId: 'poolmodel_gpt4o',
              publicName: 'gpt-4o',
              modelDisplayName: 'GPT-4o',
              drained: false,
              warning: WARNING,
            },
          ],
        },
        {
          pool: { ...draftPool, visibility: 'hidden' },
          gatewayName: null,
          deployments: [
            {
              // A pool names a deployment however its administrator typed it.
              deploymentName: 'GPT-4o-PTU',
              poolModelId: 'poolmodel_backup',
              publicName: 'gpt-4o',
              modelDisplayName: 'GPT-4o',
              drained: true,
              warning: null,
            },
          ],
        },
      ])

      renderPage()

      const table = await screen.findByRole('table', { name: 'Discovered model deployments' })
      expect(await within(table).findByRole('columnheader', { name: 'Pools' })).toBeVisible()
      const row = (name: string) => within(table).getByText(name).closest('tr') as HTMLElement
      const pooled = row('gpt-4o-ptu')
      const chat = within(pooled).getByRole('link', { name: 'Contoso chat' })
      expect(chat).toHaveAttribute('href', '/pools/modelpool_chat')
      expect(chat.parentElement).toHaveTextContent(/^Contoso chat$/)
      const backup = within(pooled).getByRole('link', { name: 'OpenAI chat' })
      expect(backup).toHaveAttribute('href', '/pools/modelpool_openai')
      expect(backup.parentElement).toHaveTextContent('OpenAI chat · drained')
      expect(within(row('gpt-4o-dev')).getByText('—')).toBeVisible()
      expect(api.listEndpointPools).toHaveBeenCalledWith('endpoint_1')
    })

    it('lists the pools with their gateway, deployments, and status, and warns of a model shown twice', async () => {
      api.listEndpointPools.mockResolvedValue([
        {
          pool: { ...anthropicPool, id: 'modelpool_chat', displayName: 'Contoso chat' },
          gatewayName: 'Contoso AI gateway',
          deployments: [
            {
              deploymentName: 'gpt-4o-ptu',
              poolModelId: 'poolmodel_gpt4o',
              publicName: 'gpt-4o',
              modelDisplayName: 'GPT-4o',
              drained: false,
              warning: WARNING,
            },
          ],
        },
        {
          pool: { ...draftPool, visibility: 'hidden' },
          gatewayName: null,
          deployments: [
            {
              deploymentName: 'gpt-4o-ptu',
              poolModelId: 'poolmodel_backup',
              publicName: 'gpt-4o',
              modelDisplayName: 'GPT-4o',
              drained: true,
              warning: null,
            },
            {
              deploymentName: 'gpt-4o-dev',
              poolModelId: 'poolmodel_dev',
              publicName: 'gpt-4o-dev',
              modelDisplayName: 'GPT-4o (dev)',
              drained: false,
              warning: null,
            },
          ],
        },
      ])

      renderPage()

      expect(await screen.findByRole('heading', { name: 'Used by pools' })).toBeVisible()
      const uses = screen.getByRole('table', { name: 'Pools that use Contoso models' })
      const use = (name: string) =>
        within(uses).getByRole('link', { name }).closest('tr') as HTMLElement
      const chat = use('Contoso chat')
      expect(within(chat).getByText('Contoso AI gateway')).toBeVisible()
      expect(within(chat).getByText('gpt-4o-ptu for GPT-4o')).toBeVisible()
      expect(within(chat).getByText('Published')).toBeVisible()
      expect(within(chat).queryByText('Hidden from the portal catalog')).toBeNull()
      const backup = use('OpenAI chat')
      expect(within(backup).getByText('Hidden from the portal catalog')).toBeVisible()
      // Without the gateway's name, the pool still says which gateway it's on.
      expect(within(backup).getByText(poolGateway.id)).toBeVisible()
      expect(backup).toHaveTextContent('gpt-4o-ptu for GPT-4o · drained')
      expect(within(backup).getByText('gpt-4o-dev for GPT-4o (dev)')).toBeVisible()
      expect(within(backup).getByText('Draft')).toBeVisible()
      expect(screen.getByText('Portal users would see a model twice')).toBeVisible()
      expect(screen.getByText(WARNING)).toBeVisible()
    })

    it('says nothing about pools when none uses the endpoint', async () => {
      renderPage()

      const table = await screen.findByRole('table', { name: 'Discovered model deployments' })
      await waitFor(() => expect(api.listEndpointPools).toHaveBeenCalledWith('endpoint_1'))
      expect(within(table).queryByRole('columnheader', { name: 'Pools' })).toBeNull()
      expect(screen.queryByRole('heading', { name: 'Used by pools' })).toBeNull()
    })

    it('says when MOSAIC could not list the pools', async () => {
      api.listEndpointPools.mockRejectedValue(new TestApiError('The pool store is unavailable.', 503))

      renderPage()

      expect(
        await screen.findByText('MOSAIC couldn’t list the pools that use this endpoint'),
      ).toBeVisible()
      expect(screen.getByRole('heading', { name: 'Used by pools' })).toBeVisible()
    })
  })

  it('shows MOSAIC remediation when it cannot read the endpoint', async () => {
    api.listModelEndpoints.mockResolvedValue([
      modelEndpoint({
        status: 'unauthorized',
        access: {
          ...CURRENT_CHECK,
          canRead: false,
          evaluation: 'effectivePermissions',
          checkedAt: '2026-09-01T12:00:00Z',
          missingActions: ['Microsoft.CognitiveServices/accounts/deployments/read'],
          remediation: {
            roleName: 'Reader',
            roleDefinitionId: 'acdd72a7-3385-48ef-bd42-f606fba81ae7',
            scope: AI_RESOURCE_ID,
            principalId: 'mosaic-mi',
            command: 'az role assignment create --role "Reader"',
            customRoleDefinition: { properties: { roleName: 'MOSAIC Model Deployment Reader' } },
          },
          message:
            "MOSAIC's managed identity is missing permissions needed to enumerate models on " +
            'this endpoint. Grant it the role shown below. Azure can take several minutes, and ' +
            'occasionally longer, to apply a new role. If Check access still fails right after ' +
            'the grant, wait a few minutes and try again.',
        },
      }),
    ])

    renderPage()

    expect(await screen.findByText('MOSAIC cannot read this endpoint')).toBeVisible()
    // The API's message carries the advice to wait, since a new role is rarely applied at once.
    expect(screen.getByText(/If Check access still fails right after the grant/)).toBeVisible()
    expect(screen.getByText(/without also granting/i)).toBeVisible()
  })

  it('surfaces actionable suggestions and retains their evidence without redundant source badges', async () => {
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({
        suggestions: [
          gatewaySuggestion(),
          {
            source: 'subscriptionScan',
            endpoint: 'https://contoso-aoai.openai.azure.com/',
            azureResourceId: AI_RESOURCE_ID,
            accountName: 'contoso-aoai',
            resourceGroup: 'rg-contoso-ai',
            subscriptionId: '00000000-0000-0000-0000-000000000000',
            kind: 'OpenAI',
            location: 'eastus2',
            provider: 'azureOpenAi',
            alreadyRegistered: false,
            modelEndpointId: null,
            reason: 'Found in subscription 00000000-0000-0000-0000-000000000000.',
          },
        ],
        subscriptionsScanned: 1,
        scanStatus: 'scanned',
      }),
    )

    renderPage()

    const suggestions = (await screen.findByRole('heading', { name: 'Endpoints MOSAIC found' })).closest('div')!
    expect(within(suggestions).getByText(/The gateway apim-contoso-dev routes traffic to this host/)).toBeVisible()
    expect(within(suggestions).getByText(/Found in subscription 00000000-0000-0000-0000-000000000000/)).toBeVisible()
    expect(within(suggestions).queryByText('Used by a gateway')).not.toBeInTheDocument()
    expect(within(suggestions).queryByText('Found in a subscription')).not.toBeInTheDocument()
    // A hostname alone cannot be registered, so no action is offered for it.
    expect(screen.getByText('Needs a resource ID')).toBeVisible()
    expect(screen.getByText('Scanned 1 subscription.')).toBeVisible()
  })

  it('explains a subscription it could not scan instead of hiding it', async () => {
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({
        scanIssues: [
          {
            subscriptionId: '00000000-0000-0000-0000-000000000000',
            displayName: 'Contoso dev',
            message: 'MOSAIC could not list Azure AI resources in this subscription.',
            remediation: {
              roleName: 'Reader',
              roleDefinitionId: 'acdd72a7-3385-48ef-bd42-f606fba81ae7',
              scope: '/subscriptions/00000000-0000-0000-0000-000000000000',
              principalId: 'mosaic-mi',
              command: 'az role assignment create --role "Reader" --scope "/subscriptions/x"',
            },
          },
        ],
        subscriptionsScanned: 0,
        scanStatus: 'scanned',
      }),
    )

    renderPage()

    const heading = await screen.findByText('Subscriptions MOSAIC could not scan')
    expect(heading).toBeVisible()
    expect(screen.getByText(/az role assignment create/)).toBeVisible()
    const card = heading.closest('.fui-Card') as HTMLElement
    expect(within(card).getByText(SCAN_ROLE_DELAY)).toBeVisible()
    // Scanning none of them is already what the card above says, so no count restates it.
    expect(screen.queryByText('Endpoints MOSAIC found')).not.toBeInTheDocument()
  })

  it("explains that MOSAIC can't see any subscriptions and offers Reader on each", async () => {
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({
        scanStatus: 'noVisibleSubscriptions',
        scanRemediation: [
          readerAtSubscription('11111111-2222-3333-4444-555555555555'),
          readerAtSubscription('66666666-7777-8888-9999-000000000000'),
        ],
      }),
    )

    renderPage()

    const heading = await screen.findByRole('heading', {
      name: "MOSAIC can't see any subscriptions",
    })
    const card = heading.closest('.fui-Card') as HTMLElement
    expect(card).toHaveTextContent(SCAN_EXPLANATION)
    expect(
      within(card)
        .getAllByText(/az role assignment create/)
        .map((command) => command.textContent),
    ).toEqual([
      readerAtSubscription('11111111-2222-3333-4444-555555555555').command,
      readerAtSubscription('66666666-7777-8888-9999-000000000000').command,
    ])
    expect(within(card).getAllByRole('button', { name: 'Copy command' })).toHaveLength(2)
    // Said once for the card, not once per command.
    expect(within(card).getAllByText(SCAN_ROLE_DELAY)).toHaveLength(1)
    expect(
      screen.queryByRole('heading', { name: "MOSAIC couldn't list subscriptions" }),
    ).not.toBeInTheDocument()
  })

  it("explains why MOSAIC couldn't list subscriptions", async () => {
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({
        scanStatus: 'listFailed',
        scanMessage: "MOSAIC's identity is not authorized for this Azure resource.",
        scanRemediation: [readerAtSubscription('<subscription-id>')],
      }),
    )

    renderPage()

    const heading = await screen.findByRole('heading', {
      name: "MOSAIC couldn't list subscriptions",
    })
    const card = heading.closest('.fui-Card') as HTMLElement
    expect(
      within(card).getByText("MOSAIC's identity is not authorized for this Azure resource."),
    ).toBeVisible()
    expect(card).toHaveTextContent(SCAN_EXPLANATION)
    expect(
      within(card).getByText(/--scope "\/subscriptions\/<subscription-id>"/),
    ).toBeVisible()
    expect(within(card).getByText(SCAN_ROLE_DELAY)).toBeVisible()
    expect(
      screen.queryByRole('heading', { name: "MOSAIC can't see any subscriptions" }),
    ).not.toBeInTheDocument()
  })

  it('reports how many subscriptions it scanned even when nothing is new', async () => {
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({ scanStatus: 'scanned', subscriptionsScanned: 3 }),
    )

    renderPage()

    expect(
      await screen.findByText('Scanned 3 subscriptions. Nothing new to register.'),
    ).toBeVisible()
    expect(screen.getByRole('heading', { name: 'Endpoints MOSAIC found' })).toBeVisible()
    // Nothing asks for a grant, so there is nothing to wait for.
    expect(screen.queryByText(SCAN_ROLE_DELAY)).not.toBeInTheDocument()
  })

  it("says MOSAIC can read only part of a subscription instead of 'nothing new'", async () => {
    // Observed live: ARM answered with no accounts because it had silently left out every account
    // MOSAIC could not read.
    const subscriptionId = '00000000-0000-0000-0000-000000000000'
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({
        scanStatus: 'scanned',
        subscriptionsScanned: 1,
        partialScans: [partialScan(subscriptionId, 'Contoso dev')],
      }),
    )

    renderPage()

    expect(
      await screen.findByText(
        'Scanned 1 subscription. MOSAIC can read only some resources in it, so any Azure AI ' +
          "resources it can't read are missing from this list.",
      ),
    ).toBeVisible()
    expect(screen.queryByText(/Nothing new to register/)).not.toBeInTheDocument()
    const heading = screen.getByRole('heading', {
      name: 'MOSAIC can read only part of a subscription',
    })
    const card = heading.closest('.fui-Card') as HTMLElement
    expect(card).toHaveTextContent(SCAN_EXPLANATION)
    expect(within(card).getByText('Contoso dev')).toBeVisible()
    expect(
      within(card).getByText(readerAtSubscription(subscriptionId).command),
    ).toBeVisible()
    expect(within(card).getAllByRole('button', { name: 'Copy command' })).toHaveLength(1)
    expect(within(card).getByText(SCAN_ROLE_DELAY)).toBeVisible()
    // It was listed, so it is not among the subscriptions MOSAIC could not scan.
    expect(
      screen.queryByRole('heading', { name: 'Subscriptions MOSAIC could not scan' }),
    ).not.toBeInTheDocument()
  })

  it.each([
    [2, 1, 'in 1 of them'],
    [3, 2, 'in 2 of them'],
    [2, 2, 'in each of them'],
  ])(
    'counts %i scanned subscriptions with %i readable only in part',
    async (scanned, partial, where) => {
      const partialScans = [
        partialScan('11111111-2222-3333-4444-555555555555', 'Contoso prod'),
        partialScan('66666666-7777-8888-9999-000000000000', null),
      ].slice(0, partial)
      api.listSuggestedModelEndpoints.mockResolvedValue(
        suggestionView({
          suggestions: [subscriptionSuggestion()],
          scanStatus: 'scanned',
          subscriptionsScanned: scanned,
          partialScans,
        }),
      )

      renderPage()

      expect(
        await screen.findByText(
          `Scanned ${scanned} subscriptions. MOSAIC can read only some resources ${where}, so ` +
            "any Azure AI resources it can't read are missing from this list.",
        ),
      ).toBeVisible()
      // What MOSAIC could read is still offered.
      expect(screen.getByRole('button', { name: 'Register' })).toBeVisible()
      const heading = screen.getByRole('heading', {
        name:
          partial === 1
            ? 'MOSAIC can read only part of a subscription'
            : `MOSAIC can read only part of ${partial} subscriptions`,
      })
      const card = heading.closest('.fui-Card') as HTMLElement
      expect(
        within(card)
          .getAllByText(/az role assignment create/)
          .map((command) => command.textContent),
      ).toEqual(partialScans.map((scan) => scan.remediation?.command))
      expect(within(card).getAllByRole('button', { name: 'Copy command' })).toHaveLength(
        partial,
      )
      // Said once for the card, however many subscriptions it lists.
      expect(within(card).getAllByText(SCAN_ROLE_DELAY)).toHaveLength(1)
      // A subscription without a display name is named by its ID.
      if (partial === 2) {
        expect(within(card).getByText('66666666-7777-8888-9999-000000000000')).toBeVisible()
      }
    },
  )

  it('says nothing about subscriptions when the scan is not configured', async () => {
    api.listSuggestedModelEndpoints.mockResolvedValue(
      suggestionView({ suggestions: [gatewaySuggestion()], scanStatus: 'notConfigured' }),
    )

    renderPage()

    // The gateway suggestion proves the view arrived before asserting what it left out.
    expect(await screen.findByText(/The gateway apim-contoso-dev routes traffic to this host/)).toBeVisible()
    expect(screen.queryByText(/^Scanned \d+ subscription/)).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /subscriptions/i })).not.toBeInTheDocument()
  })

  describe('an Azure endpoint reached with an API key', () => {
    const PROJECT_URL =
      'https://fabrikam-foundry.services.ai.azure.com/api/projects/partner-models'
    const SECRET_URI = 'https://kv-contoso-ai.vault.azure.net/secrets/fabrikam-foundry-key'
    const VAULT_ID =
      '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-contoso-ai' +
      '/providers/Microsoft.KeyVault/vaults/kv-contoso-ai'
    const GRANT_COMMAND =
      'az role assignment create --assignee-object-id "11111111-1111-1111-1111-111111111111"' +
      ' --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User"' +
      ` --scope "${VAULT_ID}"`

    function keyEndpoint(overrides: Partial<ModelEndpoint> = {}): ModelEndpoint {
      return modelEndpoint({
        id: 'endpoint_key',
        name: 'Fabrikam partner Foundry',
        provider: 'azureAiFoundry',
        endpoint: 'https://fabrikam-foundry.services.ai.azure.com/',
        azureResourceId: null,
        subscriptionId: null,
        resourceGroup: null,
        accountName: 'fabrikam-foundry',
        projectName: 'partner-models',
        authMode: 'apiKey',
        credentialReferenceId: 'credential_1',
        declaredDeployments: [
          {
            deploymentName: 'claude-sonnet-4-5',
            modelName: 'claude-sonnet-4-5',
            apiShape: 'anthropicMessages',
            declaredAt: '2026-09-01T12:00:00Z',
            declaredBy: 'admin-object-id',
          },
        ],
        access: {
          ...CURRENT_CHECK,
          canRead: true,
          evaluation: 'probe',
          checkedAt: '2026-09-01T12:00:00Z',
          missingActions: [],
          remediation: null,
          message: 'MOSAIC read the API key from Key Vault and checked it with a request that runs no model.',
        },
        runtimeAccess: [
          runtimeAccess({
            reason: 'missingRole',
            requiredRoleName: 'Key Vault Secrets User',
            requiredRoleDefinitionId: '4633458b-17de-408a-b874-0445c86b69e6',
            evaluatedScope: VAULT_ID,
            requiredDataActions: ['Microsoft.KeyVault/vaults/secrets/getSecret/action'],
            remediation: {
              roleName: 'Key Vault Secrets User',
              roleDefinitionId: '4633458b-17de-408a-b874-0445c86b69e6',
              scope: VAULT_ID,
              principalId: '11111111-1111-1111-1111-111111111111',
              command: GRANT_COMMAND,
            },
            message:
              "Development gateway's managed identity holds no role on Key Vault kv-contoso-ai " +
              "that reads secrets, so the gateway can't read this endpoint's API key.",
          }),
        ],
        capabilities: { managementApiVersion: '2024-10-01', notes: [] },
        detailEvidence: { endpointSource: 'registeredUrl', providerSource: 'urlInference' },
        inventory: {
          deployments: 0,
          availableModels: 0,
          succeededDeployments: 0,
          deprecatedDeployments: 0,
        },
        lastSyncedAt: null,
        ...overrides,
      })
    }

    async function openKeyTab(user: ReturnType<typeof userEvent.setup>) {
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: 'Azure AI with an API key' }))
      return dialog
    }

    // Fictional, and recognisable, so a test can tell where it went.
    const API_KEY = 'fictional-key-VALUE-for-tests-1234'

    it('offers the key path as an explicit alternative to the resource ID', async () => {
      const user = userEvent.setup()
      const dialog = await openKeyTab(user)

      expect(
        within(dialog).getByText("Only when MOSAIC can't reach the resource"),
      ).toBeVisible()
      expect(within(dialog).getByText(/for example when the resource is in another/)).toBeVisible()
      expect(within(dialog).getByLabelText(/Endpoint URL/)).toBeVisible()
      expect(within(dialog).queryByLabelText(/Azure resource ID/)).not.toBeInTheDocument()
      // Pasting the key is the default; a key already in Key Vault is the alternative.
      expect(within(dialog).getByRole('radio', { name: 'Paste the API key' })).toBeChecked()
      const key = within(dialog).getByLabelText(/^API key/)
      expect(key).toHaveAttribute('type', 'password')
      expect(key).toHaveAttribute('autocomplete', 'new-password')
      expect(within(dialog).getByText(/stores it as a secret in its own Key Vault/)).toBeVisible()
      expect(within(dialog).getByText(/never shows the key again/)).toBeVisible()
      expect(within(dialog).queryByLabelText(/Key Vault secret URI/)).not.toBeInTheDocument()

      await user.click(within(dialog).getByRole('radio', { name: 'Use a key already in Key Vault' }))

      expect(within(dialog).getByLabelText(/Key Vault secret URI/)).toBeVisible()
      expect(within(dialog).getByText(/The secret you stored the resource's API key in/)).toBeVisible()
      expect(within(dialog).queryByLabelText(/^API key/)).not.toBeInTheDocument()
    })

    it('registers the URL, the secret URI and the declared deployments', { timeout: 10_000 }, async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(keyEndpoint())
      const dialog = await openKeyTab(user)

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste(PROJECT_URL)
      await user.click(within(dialog).getByRole('radio', { name: 'Use a key already in Key Vault' }))
      await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
      await user.paste(SECRET_URI)
      await user.type(within(dialog).getByLabelText('Deployment 1 name'), 'claude-sonnet-4-5')
      await user.type(within(dialog).getByLabelText('Deployment 1 model'), 'claude-sonnet-4-5')
      // A Claude model takes the Anthropic Messages API unless the administrator says otherwise.
      expect(within(dialog).getByLabelText('Deployment 1 API')).toHaveValue('anthropicMessages')
      await user.click(within(dialog).getByRole('button', { name: 'Add a deployment' }))
      await user.type(within(dialog).getByLabelText('Deployment 2 name'), 'gpt-4-1')
      await user.type(within(dialog).getByLabelText('Deployment 2 model'), 'gpt-4.1')
      await user.selectOptions(within(dialog).getByLabelText('Deployment 2 API'), 'azureOpenAi')
      await user.click(within(dialog).getByRole('button', { name: 'Add a deployment' }))
      await user.click(within(dialog).getByRole('button', { name: 'Remove deployment 3' }))
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        endpoint: PROJECT_URL,
        credentialSecretUri: SECRET_URI,
        name: undefined,
        environment: 'development',
        deployments: [
          {
            deploymentName: 'claude-sonnet-4-5',
            modelName: 'claude-sonnet-4-5',
            apiShape: 'anthropicMessages',
          },
          { deploymentName: 'gpt-4-1', modelName: 'gpt-4.1', apiShape: 'azureOpenAi' },
        ],
      })
      await waitFor(() => expect(screen.queryByRole('region', { name: 'Register model endpoint' })).not.toBeInTheDocument())
    })

    it('registers a pasted key, and never keeps it in the form', async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(keyEndpoint({ keyStoredByMosaic: true }))
      const dialog = await openKeyTab(user)

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste(PROJECT_URL)
      await user.click(within(dialog).getByLabelText(/^API key/))
      // A key copied from the portal often brings a space or line break along.
      await user.paste(`  ${API_KEY}\n`)
      await user.type(within(dialog).getByLabelText('Deployment 1 name'), 'claude-sonnet-4-5')
      await user.type(within(dialog).getByLabelText('Deployment 1 model'), 'claude-sonnet-4-5')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        endpoint: PROJECT_URL,
        apiKey: API_KEY,
        name: undefined,
        environment: 'development',
        deployments: [
          {
            deploymentName: 'claude-sonnet-4-5',
            modelName: 'claude-sonnet-4-5',
            apiShape: 'anthropicMessages',
          },
        ],
      })
      await waitFor(() => expect(screen.queryByRole('region', { name: 'Register model endpoint' })).not.toBeInTheDocument())

      await user.click(await screen.findByRole('button', { name: 'Register endpoint' }))
      const reopened = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(reopened).getByRole('tab', { name: 'Azure AI with an API key' }))
      expect(within(reopened).getByLabelText(/^API key/)).toHaveValue('')
    })

    it('asks for the key before registering', async () => {
      const user = userEvent.setup()
      const dialog = await openKeyTab(user)

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste(PROJECT_URL)
      // An empty field is caught by the form itself; one holding only spaces by MOSAIC.
      expect(within(dialog).getByLabelText(/^API key/)).toBeRequired()
      await user.click(within(dialog).getByLabelText(/^API key/))
      await user.paste('   ')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      expect(await within(dialog).findByText("Paste the resource's API key.")).toBeVisible()
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('forgets a key typed into a dialog that was cancelled', async () => {
      const user = userEvent.setup()
      const dialog = await openKeyTab(user)

      await user.click(within(dialog).getByLabelText(/^API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
      await waitFor(() => expect(screen.queryByRole('region', { name: 'Register model endpoint' })).not.toBeInTheDocument())

      await user.click(await screen.findByRole('button', { name: 'Register endpoint' }))
      const reopened = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(reopened).getByRole('tab', { name: 'Azure AI with an API key' }))
      expect(within(reopened).getByLabelText(/^API key/)).toHaveValue('')
    })

    it('offers an Azure OpenAI resource only the Azure OpenAI API', async () => {
      const user = userEvent.setup()
      const dialog = await openKeyTab(user)

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste('https://fabrikam-aoai.openai.azure.com')

      const shape = within(dialog).getByLabelText('Deployment 1 API')
      expect(within(shape).getAllByRole('option').map((option) => option.textContent)).toEqual([
        'Azure OpenAI',
      ])
    })

    it('keeps the Register button focusable while busy and moves focus to a refusal', async () => {
      const user = userEvent.setup()
      let refuse: (reason: unknown) => void = () => undefined
      api.registerModelEndpoint.mockReturnValue(
        new Promise((_, reject) => {
          refuse = reject
        }),
      )
      const dialog = await openKeyTab(user)
      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste(PROJECT_URL)
      await user.click(within(dialog).getByLabelText(/^API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      const busy = await within(dialog).findByRole('button', { name: 'Registering…' })
      expect(busy).toHaveAttribute('aria-disabled', 'true')

      const message = 'This resource is already registered with an API key, as Fabrikam.'
      refuse(new TestApiError(message, 409, { message }))
      const refusal = await within(dialog).findByText(message)
      await waitFor(() => expect(refusal.closest('[tabindex="-1"]')).toHaveFocus())
      expect(within(dialog).getByText("MOSAIC didn't register this endpoint")).toBeVisible()
    })

    it('shows the key path, what to grant, and the declared deployments', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([keyEndpoint()])

      renderPage()

      const table = await screen.findByRole('region', { name: 'Model endpoint details' })
      const row = table
      expect(within(row).getByText('API key from Key Vault')).toBeVisible()
      expect(within(row).getByText('1 declared')).toBeVisible()
      // An API key can't list deployments, so there is nothing to sync.
      await openRowMenu(user, row)
      expect(screen.queryByRole('menuitem', { name: 'Sync models' })).not.toBeInTheDocument()
      await user.keyboard('{Escape}')
      expect(within(row).getByRole('button', { name: 'Check access' })).toBeVisible()

      expect(screen.getByText('The endpoint accepts the key')).toBeVisible()
      expect(screen.getByText(/Authentication: API key from Key Vault/)).toBeVisible()
      // MOSAIC doesn't hold this key, so it can't replace it.
      expect(screen.queryByRole('button', { name: 'Replace API key' })).not.toBeInTheDocument()
      expect(screen.getByText("Development gateway: can't read the key")).toBeVisible()
      expect(screen.getByText(/sends the endpoint's API key, which it reads from Key Vault/)).toBeVisible()
      expect(screen.getByText(GRANT_COMMAND)).toBeVisible()
      expect(screen.getByText('Key Vault kv-contoso-ai')).toBeVisible()
      expect(screen.getByText('Any role that can read secrets is also accepted.', { exact: false })).toBeVisible()

      const declared = screen.getByRole('table', { name: 'Declared model deployments' })
      const [, declaredRow] = within(declared).getAllByRole('row')
      expect(within(declaredRow).getAllByText('claude-sonnet-4-5')).toHaveLength(2)
      expect(within(declaredRow).getByText('Anthropic Messages API (Claude)')).toBeVisible()
      expect(within(declaredRow).getByText('Declared, not discovered')).toBeVisible()
      expect(screen.queryByRole('heading', { name: /Models on/ })).not.toBeInTheDocument()
      expect(api.listModelDeployments).not.toHaveBeenCalled()
    })

    it('declares a deployment and returns focus to the button that opened the dialog', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([keyEndpoint()])
      api.declareModelDeployment.mockResolvedValue(keyEndpoint())

      renderPage()

      const opener = await screen.findByRole('button', { name: 'Declare a deployment' })
      await user.click(opener)
      const dialog = await screen.findByRole('dialog', {
        name: 'Declare a deployment on Fabrikam partner Foundry',
      })
      await user.type(within(dialog).getByLabelText(/Deployment name/), 'phi-4')
      await user.type(within(dialog).getByLabelText(/^Model/), 'Phi-4')
      expect(within(dialog).getByLabelText(/^API/)).toHaveValue('foundryModels')
      await user.click(within(dialog).getByRole('button', { name: 'Declare deployment' }))

      await waitFor(() =>
        expect(api.declareModelDeployment).toHaveBeenCalledWith('endpoint_key', {
          deploymentName: 'phi-4',
          modelName: 'Phi-4',
          apiShape: 'foundryModels',
        }),
      )
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      // Fluent returns focus to the button that opened the dialog when it closes.
      expect(opener).toHaveAttribute('data-tabster', expect.stringContaining('restorer'))
    })

    it('says why a deployment was not removed and moves focus there', async () => {
      const user = userEvent.setup()
      const message =
        'Unpublish claude-sonnet-4-5 before removing it. Its API would keep serving traffic in ' +
        'API Management with nothing in MOSAIC to change or remove it.'
      api.listModelEndpoints.mockResolvedValue([keyEndpoint()])
      api.removeDeclaredModelDeployment.mockRejectedValue(
        new TestApiError(message, 409, { message }),
      )

      renderPage()

      await user.click(await screen.findByRole('button', { name: 'Remove claude-sonnet-4-5' }))

      await waitFor(() =>
        expect(api.removeDeclaredModelDeployment).toHaveBeenCalledWith(
          'endpoint_key',
          'claude-sonnet-4-5',
        ),
      )
      const refusal = await screen.findByText(message)
      expect(screen.getByText("MOSAIC didn't remove this deployment")).toBeVisible()
      await waitFor(() => expect(refusal.closest('[tabindex="-1"]')).toHaveFocus())
    })

    it('moves focus to the outcome when a deployment is removed', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([keyEndpoint()])
      api.removeDeclaredModelDeployment.mockResolvedValue(keyEndpoint({ declaredDeployments: [] }))

      renderPage()

      await user.click(await screen.findByRole('button', { name: 'Remove claude-sonnet-4-5' }))

      const outcome = await screen.findByRole('status')
      expect(outcome).toHaveTextContent(
        'Removed claude-sonnet-4-5 from Fabrikam partner Foundry. Nothing changed in Azure.',
      )
      await waitFor(() => expect(outcome).toHaveFocus())
    })

    it('links a declared deployment to the pools that use it', async () => {
      api.listModelEndpoints.mockResolvedValue([keyEndpoint()])
      api.listEndpointPools.mockResolvedValue([
        {
          pool: anthropicPool,
          gatewayName: 'Contoso AI gateway',
          deployments: [
            {
              deploymentName: 'claude-sonnet-4-5',
              poolModelId: 'poolmodel_sonnet',
              publicName: 'claude-sonnet-4-5',
              modelDisplayName: 'Claude Sonnet 4.5',
              drained: false,
              warning: null,
            },
          ],
        },
      ])

      renderPage()

      const table = await screen.findByRole('table', { name: 'Declared model deployments' })
      expect(await within(table).findByRole('columnheader', { name: 'Pools' })).toBeVisible()
      expect(within(table).getByRole('link', { name: 'Anthropic Claude' })).toHaveAttribute(
        'href',
        '/pools/modelpool_anthropic',
      )
      const uses = screen.getByRole('table', { name: 'Pools that use Fabrikam partner Foundry' })
      expect(within(uses).getByText('claude-sonnet-4-5 for Claude Sonnet 4.5')).toBeVisible()
      expect(api.listEndpointPools).toHaveBeenCalledWith('endpoint_key')
    })

    describe('a key MOSAIC keeps', () => {
      it('says where the key is and replaces it as the next version of the same secret', async () => {
        const user = userEvent.setup()
        api.listModelEndpoints.mockResolvedValue([keyEndpoint({ keyStoredByMosaic: true })])
        api.updateModelEndpoint.mockResolvedValue(keyEndpoint({ keyStoredByMosaic: true }))

        renderPage()

        expect(
          await screen.findByText(/Authentication: API key MOSAIC keeps in its own Key Vault/),
        ).toBeVisible()
        expect(screen.getByText(/Nobody can read it back from MOSAIC/)).toBeVisible()
        const opener = screen.getByRole('button', { name: 'Replace API key' })
        await user.click(opener)
        const dialog = await screen.findByRole('dialog', {
          name: 'Replace the API key for Fabrikam partner Foundry',
        })
        expect(within(dialog).getByText(/next version of the same Key Vault secret/)).toBeVisible()
        expect(within(dialog).getByText(/paste the resource's other key/)).toBeVisible()
        const field = within(dialog).getByLabelText(/New API key/)
        expect(field).toHaveAttribute('type', 'password')
        await user.click(field)
        await user.paste(` ${API_KEY} `)
        await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))

        await waitFor(() =>
          expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_key', { apiKey: API_KEY }),
        )
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
        expect(
          await screen.findByText(
            'Stored the new key for Fabrikam partner Foundry, and the endpoint accepts it. API ' +
              'Management picks it up within four hours.',
          ),
        ).toBeVisible()
        // Fluent returns focus to the button that opened the dialog when it closes.
        expect(opener).toHaveAttribute('data-tabster', expect.stringContaining('restorer'))
      })

      it('keeps the button focusable while busy and moves focus to a refusal', async () => {
        const user = userEvent.setup()
        let refuse: (reason: unknown) => void = () => undefined
        api.listModelEndpoints.mockResolvedValue([keyEndpoint({ keyStoredByMosaic: true })])
        api.updateModelEndpoint.mockReturnValue(
          new Promise((_, reject) => {
            refuse = reject
          }),
        )

        renderPage()

        await user.click(await screen.findByRole('button', { name: 'Replace API key' }))
        const dialog = await screen.findByRole('dialog')
        await user.click(within(dialog).getByLabelText(/New API key/))
        await user.paste(API_KEY)
        await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))

        const busy = await within(dialog).findByRole('button', { name: 'Storing…' })
        expect(busy).toHaveAttribute('aria-disabled', 'true')
        expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveAttribute(
          'aria-disabled',
          'true',
        )

        const message =
          "MOSAIC isn't allowed to store secrets in Key Vault kv-contoso-ai. Grant its identity " +
          'Key Vault Secrets Officer on the vault.'
        refuse(new TestApiError(message, 403, { message }))
        const refusal = await within(dialog).findByText(message)
        await waitFor(() => expect(refusal.closest('[tabindex="-1"]')).toHaveFocus())
        expect(within(dialog).getByText("MOSAIC didn't replace the key")).toBeVisible()
      })

      it("treats an unrecorded replacement as using the new key", async () => {
        const user = userEvent.setup()
        const message =
          "MOSAIC stored the new key in Key Vault, and MOSAIC and API Management use it from " +
          "now on, but MOSAIC couldn't record the change. Check access to refresh this " +
          "endpoint's status."
        api.listModelEndpoints.mockResolvedValue([keyEndpoint({ keyStoredByMosaic: true })])
        api.updateModelEndpoint.mockRejectedValueOnce(
          new TestApiError(message, 503, {
            message,
            details: { reason: 'keyReplacedNotRecorded' },
          }),
        )

        renderPage()

        await user.click(await screen.findByRole('button', { name: 'Replace API key' }))
        const dialog = await screen.findByRole('dialog')
        await user.click(within(dialog).getByLabelText(/New API key/))
        await user.paste(API_KEY)
        await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))

        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
        expect(await screen.findByText(message)).toBeVisible()
        expect(screen.queryByText("MOSAIC didn't replace the key")).not.toBeInTheDocument()
      })

      it('asks for the new key before sending anything', async () => {
        const user = userEvent.setup()
        api.listModelEndpoints.mockResolvedValue([keyEndpoint({ keyStoredByMosaic: true })])

        renderPage()

        await user.click(await screen.findByRole('button', { name: 'Replace API key' }))
        const dialog = await screen.findByRole('dialog')
        expect(within(dialog).getByLabelText(/New API key/)).toBeRequired()
        await user.click(within(dialog).getByLabelText(/New API key/))
        await user.paste('  ')
        await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))

        expect(await within(dialog).findByText("Paste the resource's new API key.")).toBeVisible()
        expect(api.updateModelEndpoint).not.toHaveBeenCalled()
      })
    })
  })

  describe('native Vertex and governed custom chat', () => {
    const secret = 'https://fictional-vault.vault.azure.net/secrets/fictional-reference'
    const account = 'fictional@fictional-proof-project.iam.gserviceaccount.com'
    const audience = '//iam.googleapis.com/projects/000000000000/locations/global/workloadIdentityPools/fictional/providers/fictional'
    const entraAudience = 'api://00000000-1111-2222-3333-444444444444'

    async function pasteField(user: ReturnType<typeof userEvent.setup>, workspace: HTMLElement, name: string, value: string) {
      await user.click(within(workspace).getByRole('textbox', { name }))
      await user.paste(value)
    }

    async function openExternal(user: ReturnType<typeof userEvent.setup>, tab: string) {
      renderPage('/models?register=1')
      const workspace = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(workspace).getByRole('tab', { name: tab }))
      return workspace
    }

    it('saves explicit Vertex federation intent without credentials, discovery or publication', async () => {
      const user = userEvent.setup()
      const saved = modelEndpoint({
        provider: 'googleVertex',
        vertex: {
          projectId: 'fictional-proof-project', location: 'us', apiVersion: 'v1',
          authMode: 'workloadIdentityFederation', serviceAccount: account,
          workloadIdentityAudience: audience, entraAudience,
        },
      })
      api.registerModelEndpoint.mockResolvedValue(saved)
      api.listModelEndpoints.mockResolvedValueOnce([]).mockResolvedValue([saved])
      const workspace = await openExternal(user, 'Google Vertex AI')
      expect(within(workspace).getByRole('navigation', { name: 'Guided release' })).toBeVisible()
      await pasteField(user, workspace, 'Google Cloud project ID', 'fictional-proof-project')
      await user.click(within(workspace).getByRole('textbox', { name: 'Google service account' }))
      await user.paste(account)
      await pasteField(user, workspace, 'Google identity provider', audience)
      await pasteField(user, workspace, 'Microsoft Entra application ID URI', entraAudience)
      expect(within(workspace).getByText('Your data leaves Azure')).toBeVisible()
      expect(within(workspace).queryByLabelText('Key Vault secret URI')).not.toBeInTheDocument()
      await user.click(within(workspace).getByRole('button', { name: 'Register' }))
      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledOnce())
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        provider: 'googleVertex', endpoint: 'https://aiplatform.us.rep.googleapis.com',
        vertex: {
          projectId: 'fictional-proof-project', location: 'us', apiVersion: 'v1',
          authMode: 'workloadIdentityFederation', serviceAccount: account,
          workloadIdentityAudience: audience, entraAudience,
        },
        name: undefined, environment: 'development',
        deployments: [{
          deploymentName: 'gemini-3.8-flash', modelName: 'gemini-3.8-flash', apiShape: 'vertexGemini',
        }],
      })
      expect(api.createPublication).not.toHaveBeenCalled()
      expect(api.createPublishPlan).not.toHaveBeenCalled()
      expect(api.applyPublishPlan).not.toHaveBeenCalled()
      expect(api.syncModelEndpoint).not.toHaveBeenCalled()
      expect(await screen.findByRole('button', { name: 'Review publication eligibility' })).toBeVisible()
      expect(api.listModelDeployments).not.toHaveBeenCalled()
      expect(screen.getByTestId('location').textContent).not.toContain('fictional-proof-project')
    })

    it('offers only keyless sign-in, and calls a stored Google credential unsupported', async () => {
      const user = userEvent.setup()
      const saved = modelEndpoint({
        provider: 'googleVertex', status: 'pending',
        vertex: { projectId: 'fictional-proof-project', location: 'us', apiVersion: 'v1', authMode: 'serviceAccountKey', serviceAccount: account },
        access: { canRead: false, evaluation: 'notEvaluated', missingActions: [], message: 'It can’t be published.' },
      })
      api.listModelEndpoints.mockResolvedValue([saved])
      const workspace = await openExternal(user, 'Google Vertex AI')
      expect(within(workspace).queryByLabelText('Google authentication')).not.toBeInTheDocument()
      expect(within(workspace).queryByRole('textbox', { name: /Key Vault/ })).not.toBeInTheDocument()
      cleanup()
      renderPage('/models?tab=endpoints')
      expect(await screen.findByText('Stored Google credential (not supported)')).toBeVisible()
      expect(screen.getByRole('heading', { name: 'Ready to publish?' })).toBeVisible()
      expect(screen.getByText('It can’t be published.')).toBeVisible()
    })

    it('opts custom chat in explicitly and preserves slash-qualified model IDs as JSON values', async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(modelEndpoint({ provider: 'openAiCompatible', compatibleChat: true }))
      const workspace = await openExternal(user, 'OpenAI compatible')
      await pasteField(user, workspace, 'Endpoint URL', 'https://fictional-models.example.com/v1')
      await pasteField(user, workspace, 'Key Vault secret URI', secret)
      await pasteField(user, workspace, 'Model 1 ID', 'fictional/Exact-Model')
      await user.click(within(workspace).getByRole('button', { name: 'Register' }))
      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledOnce())
      expect(api.registerModelEndpoint.mock.calls[0][0]).toMatchObject({
        provider: 'openAiCompatible', compatibleChat: true, environment: 'development',
        endpoint: 'https://fictional-models.example.com/v1', credentialSecretUri: secret,
        deployments: [{ deploymentName: 'fictional/Exact-Model', modelName: 'fictional/Exact-Model', apiShape: 'openAiChat' }],
      })
      expect(api.createPublishPlan).not.toHaveBeenCalled()
      expect(api.preflightModelEndpoint).not.toHaveBeenCalled()
      expect(api.applyPublishPlan).not.toHaveBeenCalled()
    })

    const chatEndpoint = (unprovenChecks?: string[]) => modelEndpoint({
      provider: 'openAiCompatible', compatibleChat: true, authMode: 'apiKey', status: 'pending',
      azureResourceId: null, endpoint: 'https://fictional-models.example.com/openai/v1',
      access: {
        ...(unprovenChecks ? {} : { ...CURRENT_CHECK, checkedAt: '2026-12-22T12:00:00Z' }),
        canRead: false, evaluation: 'notEvaluated', missingActions: [], unprovenChecks,
        message: unprovenChecks ? 'Not proven on a real gateway.' : 'MOSAIC read the API key from Key Vault.',
      },
    })

    it('says how many gateway checks an unproven endpoint is waiting for', async () => {
      const user = userEvent.setup()
      const endpoint = chatEndpoint(['Calls reach only the approved host', 'Token limits and usage'])
      api.listModelEndpoints.mockResolvedValue([endpoint])
      renderPage('/models?tab=endpoints')
      await user.click(await screen.findByRole('button', { name: new RegExp(`^${endpoint.name}`) }))
      expect(await screen.findByRole('heading', { name: 'Ready to publish?' })).toBeVisible()
      expect(screen.getByText('2 gateway checks not proven')).toBeVisible()
      expect(screen.getByRole('button', { name: 'Check configuration' })).toBeVisible()
      expect(screen.queryByRole('heading', { name: 'Access' })).not.toBeInTheDocument()
    })

    it.each([['neverChecked', 0], ['stale', 1]] as const)(
      'follows the API when it calls a blocked endpoint %s', async (freshness, outOfDate) => {
        const endpoint = chatEndpoint(['Calls reach only the approved host'])
        api.listModelEndpoints.mockResolvedValue([{ ...endpoint, access: { ...endpoint.access, freshness } }])
        renderPage('/models?tab=endpoints')
        // Its recorded status is always "Not checked"; the badge by its name says it too, or not.
        expect(await screen.findAllByText('Not checked')).toHaveLength(2 - outOfDate)
        expect(screen.queryAllByText('Check out of date')).toHaveLength(outOfDate)
      },
    )

    it('shows ordinary key and gateway access once every check is proven', async () => {
      const user = userEvent.setup()
      const endpoint = chatEndpoint()
      api.listModelEndpoints.mockResolvedValue([endpoint])
      renderPage('/models?tab=endpoints')
      await user.click(await screen.findByRole('button', { name: new RegExp(`^${endpoint.name}`) }))
      expect(await screen.findByText(/MOSAIC doesn't check this key with the provider/)).toBeVisible()
      expect(screen.getByRole('button', { name: 'Check access' })).toBeVisible()
      expect(screen.queryByRole('heading', { name: 'Ready to publish?' })).not.toBeInTheDocument()
    })

    it('drops a credential reference when changing provider', async () => {
      const user = userEvent.setup()
      const workspace = await openExternal(user, 'OpenAI compatible')
      await pasteField(user, workspace, 'Key Vault secret URI', secret)
      await user.click(within(workspace).getByRole('tab', { name: 'Google Vertex AI' }))
      await user.click(within(workspace).getByRole('tab', { name: 'OpenAI compatible' }))
      expect(within(workspace).getByRole('textbox', { name: 'Key Vault secret URI' })).toHaveValue('')
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
      expect(screen.getByTestId('location').textContent).not.toContain('fictional-reference')
    })
  })

  describe('an AWS Bedrock endpoint', () => {
    const BEDROCK_URL = 'https://bedrock-runtime.us-east-1.amazonaws.com'
    const SECRET_URI = 'https://kv-contoso-ai.vault.azure.net/secrets/bedrock-us-west-2-key'
    const SONNET_ID = 'us.anthropic.claude-sonnet-4-5-20250929-v1:0'
    const OPUS_ID = 'us.anthropic.claude-opus-4-5-20251101-v1:0'
    // Fictional, and recognisable, so a test can tell where it went.
    const API_KEY = 'fictional-bedrock-KEY-for-tests-5678'

    function bedrockEndpoint(overrides: Partial<ModelEndpoint> = {}): ModelEndpoint {
      return modelEndpoint({
        id: 'endpoint_bedrock',
        name: 'Bedrock us-east-1',
        provider: 'awsBedrock',
        endpoint: 'https://bedrock-runtime.us-east-1.amazonaws.com/',
        azureResourceId: null,
        subscriptionId: null,
        resourceGroup: null,
        accountName: null,
        projectName: null,
        authMode: 'apiKey',
        credentialReferenceId: 'credential_bedrock',
        keyStoredByMosaic: true,
        status: 'pending',
        declaredDeployments: [
          {
            deploymentName: SONNET_ID,
            modelName: 'claude-sonnet-4-5',
            apiShape: 'anthropicMessages',
            declaredAt: '2026-09-01T12:00:00Z',
            declaredBy: 'admin-object-id',
          },
        ],
        access: {
          ...CURRENT_CHECK,
          canRead: false,
          evaluation: 'notEvaluated',
          checkedAt: '2026-09-01T12:00:00Z',
          missingActions: [],
          remediation: null,
          message:
            'MOSAIC read the Bedrock API key from Key Vault. What AWS and each gateway did with it is ' +
            'under API key.',
        },
        runtimeAccess: [],
        detailEvidence: { endpointSource: 'registeredUrl', providerSource: 'registrationHint' },
        capabilities: { managementApiVersion: '2024-10-01', notes: [] },
        inventory: {
          deployments: 0,
          availableModels: 0,
          succeededDeployments: 0,
          deprecatedDeployments: 0,
        },
        lastSyncedAt: null,
        ...overrides,
      })
    }

    async function openTab(user: ReturnType<typeof userEvent.setup>, tab: string) {
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: tab }))
      return dialog
    }

    it('says requests leave Azure, and registers a pasted key with the models to pool', { timeout: 10_000 }, async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(bedrockEndpoint())
      const dialog = await openTab(user, 'AWS Bedrock')

      expect(within(dialog).getByText('Requests leave Azure')).toBeVisible()
      expect(within(dialog).getByText(/Prompts and responses for these models go to AWS/)).toBeVisible()
      expect(within(dialog).getByRole('radio', { name: 'Paste the Bedrock API key' })).toBeChecked()
      const key = within(dialog).getByLabelText(/^Bedrock API key/)
      expect(key).toHaveAttribute('type', 'password')
      expect(key).toHaveAttribute('autocomplete', 'new-password')
      expect(within(dialog).getByText(/AWS recommends short-term keys for production/)).toBeVisible()
      expect(within(dialog).getByText('Models to serve')).toBeVisible()
      // Bedrock is reached only through the Anthropic Messages API, so there's no API to choose.
      expect(within(dialog).queryByRole('combobox', { name: /API/ })).not.toBeInTheDocument()

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste(BEDROCK_URL)
      await user.click(key)
      // A key copied from AWS often brings a space or line break along.
      await user.paste(`  ${API_KEY}\n`)
      await user.click(within(dialog).getByLabelText('Model 1 ID'))
      await user.paste(SONNET_ID)
      // The model a Bedrock ID serves is offered as Azure names it, so the two pool together.
      expect(within(dialog).getByLabelText('Model 1 name')).toHaveValue('claude-sonnet-4-5')
      await user.click(within(dialog).getByRole('button', { name: 'Add a model' }))
      await user.type(within(dialog).getByLabelText('Model 2 ID'), OPUS_ID)
      expect(within(dialog).getByLabelText('Model 2 name')).toHaveValue('claude-opus-4-5')
      await user.click(within(dialog).getByRole('button', { name: 'Add a model' }))
      await user.click(within(dialog).getByRole('button', { name: 'Remove model 3' }))
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        endpoint: BEDROCK_URL,
        provider: 'awsBedrock',
        apiKey: API_KEY,
        name: undefined,
        environment: 'development',
        deployments: [
          { deploymentName: SONNET_ID, modelName: 'claude-sonnet-4-5', apiShape: 'anthropicMessages' },
          { deploymentName: OPUS_ID, modelName: 'claude-opus-4-5', apiShape: 'anthropicMessages' },
        ],
      })
      await waitFor(() => expect(screen.queryByRole('region', { name: 'Register model endpoint' })).not.toBeInTheDocument())

      await user.click(await screen.findByRole('button', { name: 'Register endpoint' }))
      const reopened = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(reopened).getByRole('tab', { name: 'AWS Bedrock' }))
      expect(within(reopened).getByLabelText(/^Bedrock API key/)).toHaveValue('')
      expect(within(reopened).getByLabelText('Model 1 ID')).toHaveValue('')
    })

    it('registers a key already in Key Vault', async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(bedrockEndpoint({ keyStoredByMosaic: false }))
      const dialog = await openTab(user, 'AWS Bedrock')

      await user.click(within(dialog).getByRole('radio', { name: 'Use a key already in Key Vault' }))
      expect(within(dialog).queryByLabelText(/^Bedrock API key/)).not.toBeInTheDocument()
      expect(
        within(dialog).getByText(/The secret holding your operator-managed Bedrock API key/),
      ).toBeVisible()
      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste('https://bedrock-mantle.us-west-2.api.aws')
      await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
      await user.paste(SECRET_URI)
      await user.click(within(dialog).getByLabelText('Model 1 ID'))
      await user.paste('global.anthropic.claude-haiku-4-5-20251001-v1:0')
      await user.click(within(dialog).getByLabelText(/^Display name/))
      await user.paste('Bedrock us-west-2')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        endpoint: 'https://bedrock-mantle.us-west-2.api.aws',
        provider: 'awsBedrock',
        credentialSecretUri: SECRET_URI,
        name: 'Bedrock us-west-2',
        environment: 'development',
        deployments: [
          {
            deploymentName: 'global.anthropic.claude-haiku-4-5-20251001-v1:0',
            modelName: 'claude-haiku-4-5',
            apiShape: 'anthropicMessages',
          },
        ],
      })
    })

    describe('for Azure Government gateways', () => {
      const GOV_URL = 'https://bedrock-mantle.us-gov-west-1.api.aws'
      const GOV_SECRET_URI = 'https://kv-contoso-gov.vault.usgovcloudapi.net/secrets/bedrock-key'
      const HOST = {
        id: 'host', name: 'Host managed identity', azureCloud: 'commercial' as const,
        azureTenantId: 'tenant-test', authentication: 'managedIdentity', clientId: null,
        status: 'ready', statusMessage: null, revision: 1, inUse: true,
      }
      const GOVERNMENT = {
        ...HOST, id: 'connection_gov', name: 'Government management',
        azureCloud: 'government' as const, authentication: 'servicePrincipal',
      }

      async function chooseGovernment(user: ReturnType<typeof userEvent.setup>) {
        const dialog = await openTab(user, 'AWS Bedrock')
        expect(within(dialog).getByRole('radio', { name: /^Azure Commercial gateways/ })).toBeChecked()
        await waitFor(() => expect(api.listAzureConnections).toHaveBeenCalled())
        await user.click(within(dialog).getByRole('radio', { name: /^Azure Government gateways/ }))
        return dialog
      }

      afterEach(() => {
        api.listAzureConnections.mockImplementation(async () => [HOST])
      })

      it('registers a key in an Azure Government vault, and never takes a pasted one', async () => {
        const user = userEvent.setup()
        api.listAzureConnections.mockResolvedValue([HOST, GOVERNMENT])
        api.registerModelEndpoint.mockResolvedValue(bedrockEndpoint({ azureCloud: 'government', keyStoredByMosaic: false }))
        const dialog = await chooseGovernment(user)

        expect(within(dialog).queryByRole('radio', { name: 'Paste the Bedrock API key' })).not.toBeInTheDocument()
        expect(within(dialog).queryByLabelText(/^Bedrock API key/)).not.toBeInTheDocument()
        expect(within(dialog).getByText('Requests leave Azure Government')).toBeVisible()
        expect(within(dialog).getByText(/MOSAIC never reads the key or sends it to AWS/)).toBeVisible()
        await user.selectOptions(
          within(dialog).getByRole('combobox', { name: /Azure Government connection/ }), 'connection_gov',
        )
        await user.click(within(dialog).getByLabelText(/Endpoint URL/))
        await user.paste(GOV_URL)
        expect(within(dialog).getByText('Requests leave Azure Government for AWS GovCloud (US)')).toBeVisible()
        // The URL says where prompts enter AWS, which isn't always where they're processed.
        expect(within(dialog).getByText(
          /enter AWS in us-gov-west-1\. With a cross-region model ID, such as one that starts with us-gov\., AWS may process them in other regions too\./,
        )).toBeVisible()
        await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
        await user.paste(GOV_SECRET_URI)
        await user.click(within(dialog).getByLabelText('Model 1 ID'))
        await user.paste('anthropic.claude-sonnet-5-5')
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))

        await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
        expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
          endpoint: GOV_URL,
          provider: 'awsBedrock',
          azureCloud: 'government',
          azureConnectionId: 'connection_gov',
          credentialSecretUri: GOV_SECRET_URI,
          name: undefined,
          environment: 'development',
          deployments: [{
            deploymentName: 'anthropic.claude-sonnet-5-5', modelName: 'claude-sonnet-5-5',
            apiShape: 'anthropicMessages',
          }],
        })
      })

      it('says plainly when prompts would go to a commercial AWS region, and still allows it', async () => {
        const user = userEvent.setup()
        api.listAzureConnections.mockResolvedValue([HOST, GOVERNMENT])
        const dialog = await chooseGovernment(user)
        await user.click(within(dialog).getByLabelText(/Endpoint URL/))
        await user.paste(BEDROCK_URL)
        expect(within(dialog).getByText(
          'Requests leave Azure Government for a commercial AWS region (us-east-1)',
        )).toBeVisible()
        expect(within(dialog).getByText(
          /It isn't AWS GovCloud\. With a cross-region model ID, such as one that starts with us\. or global\., AWS may process them in other regions too\./,
        )).toBeVisible()
        expect(within(dialog).getByRole('button', { name: 'Register' })).toBeEnabled()
      })

      it('needs a connection, and says so', async () => {
        const user = userEvent.setup()
        const dialog = await chooseGovernment(user)
        expect(await within(dialog).findByText(/Add one in Settings first/)).toBeVisible()
        await user.click(within(dialog).getByLabelText(/Endpoint URL/))
        await user.paste(GOV_URL)
        await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
        await user.paste(GOV_SECRET_URI)
        await user.click(within(dialog).getByLabelText('Model 1 ID'))
        await user.paste('anthropic.claude-sonnet-5-5')
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))
        expect(api.registerModelEndpoint).not.toHaveBeenCalled()
      })

      it('never carries a key entered for one cloud to the other', async () => {
        const user = userEvent.setup()
        api.listAzureConnections.mockResolvedValue([HOST, GOVERNMENT])
        const dialog = await openTab(user, 'AWS Bedrock')
        await user.click(within(dialog).getByLabelText(/^Bedrock API key/))
        await user.paste(API_KEY)
        await user.click(within(dialog).getByRole('radio', { name: /^Azure Government gateways/ }))
        await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
        await user.paste(GOV_SECRET_URI)
        await user.click(within(dialog).getByRole('radio', { name: /^Azure Commercial gateways/ }))
        expect(within(dialog).getByLabelText(/^Bedrock API key/)).toHaveValue('')
        await user.click(within(dialog).getByRole('radio', { name: 'Use a key already in Key Vault' }))
        expect(within(dialog).getByLabelText(/Key Vault secret URI/)).toHaveValue('')
      })

      it('shows where a registered endpoint sends requests, and that its key is never read', async () => {
        api.listModelEndpoints.mockResolvedValue([bedrockEndpoint({
          azureCloud: 'government', keyStoredByMosaic: false, endpoint: `${GOV_URL}/`,
        })])
        renderPage()
        expect(await screen.findByText("MOSAIC doesn't read keys kept in Azure Government")).toBeVisible()
        expect(screen.getByText('Requests leave Azure Government for AWS GovCloud (US)')).toBeVisible()
        expect(screen.getByText(/checks that the secret exists and never reads it/)).toBeVisible()
      })
    })

    it.each(['Azure Commercial gateways', 'Azure Government gateways'])(
      'refuses a FIPS host with the reason, for %s', async (gateways) => {
        const user = userEvent.setup()
        const dialog = await openTab(user, 'AWS Bedrock')
        await user.click(within(dialog).getByRole('radio', { name: new RegExp(`^${gateways}`) }))
        await user.click(within(dialog).getByLabelText(/Endpoint URL/))
        await user.paste('https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com')
        expect(within(dialog).getByText(/doesn't say whether a FIPS host serves it/)).toBeVisible()
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))
        expect(api.registerModelEndpoint).not.toHaveBeenCalled()
      })

    it('offers the model an ID serves, and never replaces a name the administrator typed', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user, 'AWS Bedrock')
      const id = within(dialog).getByLabelText('Model 1 ID')
      const name = within(dialog).getByLabelText('Model 1 name')

      await user.click(id)
      await user.paste(SONNET_ID)
      expect(name).toHaveValue('claude-sonnet-4-5')
      // The offer follows the ID for as long as the name is still the one offered.
      await user.clear(id)
      await user.paste(OPUS_ID)
      expect(name).toHaveValue('claude-opus-4-5')

      await user.clear(name)
      await user.type(name, 'claude-opus-4-1')
      await user.clear(id)
      await user.paste(SONNET_ID)
      expect(name).toHaveValue('claude-opus-4-1')
    })

    it('sends an Azure endpoint to the tab that registers it', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user, 'AWS Bedrock')

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste('https://fabrikam-foundry.services.ai.azure.com')
      expect(
        within(dialog).getByText(
          "That's an Azure AI endpoint. Register it on the Azure AI with an API key tab, or by " +
            'resource ID.',
        ),
      ).toBeVisible()
      await user.click(within(dialog).getByLabelText(/^Bedrock API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('names the Bedrock hosts when the URL is on neither', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user, 'AWS Bedrock')

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste('https://models.example.com/v1')
      // A URL still being typed isn't refused.
      expect(within(dialog).queryByText(/^MOSAIC reaches AWS Bedrock at/)).not.toBeInTheDocument()
      await user.click(within(dialog).getByLabelText(/^Bedrock API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      expect(
        await within(dialog).findByText(
          'MOSAIC reaches AWS Bedrock at https://bedrock-runtime.<region>.amazonaws.com or ' +
            'https://bedrock-mantle.<region>.api.aws.',
        ),
      ).toBeVisible()
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('sends a Bedrock URL on the API key tab to the AWS Bedrock tab', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user, 'Azure AI with an API key')

      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste(BEDROCK_URL)
      expect(
        within(dialog).getByText(
          "That's an AWS Bedrock endpoint. Register it on the AWS Bedrock tab.",
        ),
      ).toBeVisible()
      await user.click(within(dialog).getByLabelText(/^API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      // Only the Bedrock tab says that requests leave Azure.
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('never carries a pasted key from one tab to another', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user, 'AWS Bedrock')

      await user.click(within(dialog).getByLabelText(/^Bedrock API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('tab', { name: 'Azure AI with an API key' }))
      expect(within(dialog).getByLabelText(/^API key/)).toHaveValue('')
      await user.click(within(dialog).getByRole('tab', { name: 'AWS Bedrock' }))
      expect(within(dialog).getByLabelText(/^Bedrock API key/)).toHaveValue('')
    })

    it('says where the key got to, and lists the declared models', async () => {
      const user = userEvent.setup()
      api.listBedrockKeys.mockResolvedValue([bedrockKey()])
      api.lookAtBedrockKey.mockResolvedValue(bedrockKey())
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])

      renderPage()

      const table = await screen.findByRole('region', { name: 'Model endpoint details' })
      const row = table
      expect(within(row).getByText('AWS Bedrock')).toBeVisible()
      expect(within(row).getByText('API key from Key Vault')).toBeVisible()
      expect(within(row).getByText('1 declared')).toBeVisible()
      expect(within(row).getByText('Not checked')).toBeVisible()
      // A Bedrock API key can't list models, so there is nothing to sync.
      await openRowMenu(user, row)
      expect(screen.queryByRole('menuitem', { name: 'Sync models' })).not.toBeInTheDocument()
      await user.keyboard('{Escape}')

      expect(screen.getByText('MOSAIC can read the key in Key Vault')).toBeVisible()
      const key = await screen.findByRole('region', { name: 'API key' })
      expect(await within(key).findByText(/^This key works until/)).toBeVisible()
      expect(await screen.findAllByText('Current')).toHaveLength(2)
      expect(
        screen.getByText(/Authentication: Bedrock API key MOSAIC keeps in its own Key Vault/),
      ).toBeVisible()
      expect(screen.getByRole('button', { name: 'Replace API key' })).toBeVisible()
      // There's no Azure resource to read settings from.
      expect(screen.queryByText('Endpoint settings')).not.toBeInTheDocument()

      expect(screen.getByRole('heading', { name: 'Models on Bedrock us-east-1' })).toBeVisible()
      const declared = screen.getByRole('table', { name: 'Declared Bedrock models' })
      expect(within(declared).getByRole('columnheader', { name: 'Model ID' })).toBeVisible()
      const [, declaredRow] = within(declared).getAllByRole('row')
      expect(within(declaredRow).getByText(SONNET_ID)).toBeVisible()
      expect(within(declaredRow).getByText('claude-sonnet-4-5')).toBeVisible()
      expect(within(declaredRow).getByText('Anthropic Messages API (Claude)')).toBeVisible()
      expect(screen.getByRole('button', { name: 'Declare a model' })).toBeVisible()
      expect(api.listModelDeployments).not.toHaveBeenCalled()
    })

    it("reports a key MOSAIC can't use, and offers no replacement for a key it doesn't keep", async () => {
      const message =
        'The API key in Key Vault kv-contoso-ai starts or ends with a space or a line break, ' +
        'which no API key has. Store the key alone, and if you store it from a file, without a ' +
        'line break at its end.'
      api.listModelEndpoints.mockResolvedValue([
        bedrockEndpoint({
          keyStoredByMosaic: false,
          status: 'degraded',
          access: {
            ...CURRENT_CHECK,
            canRead: false,
            evaluation: 'probe',
            checkedAt: '2026-09-01T12:00:00Z',
            missingActions: [],
            remediation: null,
            message,
          },
        }),
      ])

      renderPage()

      expect(await screen.findByText("MOSAIC can't use the key")).toBeVisible()
      expect(screen.getByText(message)).toBeVisible()
      expect(
        screen.getByText(
          /^Authentication: Bedrock API key from Key Vault\. MOSAIC reads it to follow its expiry/,
        ),
      ).toBeVisible()
      expect(screen.queryByRole('button', { name: 'Replace API key' })).not.toBeInTheDocument()
    })

    it("reports a key MOSAIC couldn't read", async () => {
      const message =
        "MOSAIC isn't allowed to read secrets in Key Vault kv-contoso-ai, so it can't confirm " +
        'the Bedrock API key is there.'
      api.listModelEndpoints.mockResolvedValue([
        bedrockEndpoint({
          keyStoredByMosaic: false,
          status: 'unauthorized',
          access: {
            ...CURRENT_CHECK,
            canRead: false,
            evaluation: 'notEvaluated',
            checkedAt: '2026-09-01T12:00:00Z',
            missingActions: [],
            remediation: null,
            message,
          },
        }),
      ])

      renderPage()

      expect(await screen.findByText("MOSAIC couldn't read the key")).toBeVisible()
      expect(screen.queryByText('MOSAIC can read the key in Key Vault')).not.toBeInTheDocument()
    })

    it('declares a model, offering the model its ID serves', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])
      api.declareModelDeployment.mockResolvedValue(bedrockEndpoint())

      renderPage()

      const opener = await screen.findByRole('button', { name: 'Declare a model' })
      await user.click(opener)
      const dialog = await screen.findByRole('dialog', {
        name: 'Declare a model on Bedrock us-east-1',
      })
      expect(within(dialog).getByText(/MOSAIC can't check it with AWS/)).toBeVisible()
      // Bedrock is reached only through the Anthropic Messages API, so there's no API to choose.
      expect(within(dialog).queryByRole('combobox')).not.toBeInTheDocument()
      await user.click(within(dialog).getByLabelText(/^Model ID/))
      await user.paste(OPUS_ID)
      expect(within(dialog).getByLabelText(/^Model(?! ID)/)).toHaveValue('claude-opus-4-5')
      await user.click(within(dialog).getByRole('button', { name: 'Declare model' }))

      await waitFor(() =>
        expect(api.declareModelDeployment).toHaveBeenCalledWith('endpoint_bedrock', {
          deploymentName: OPUS_ID,
          modelName: 'claude-opus-4-5',
          apiShape: 'anthropicMessages',
        }),
      )
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      // Fluent returns focus to the button that opened the dialog when it closes.
      expect(opener).toHaveAttribute('data-tabster', expect.stringContaining('restorer'))
    })

    it('removes a declared model, saying nothing changed in AWS', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])
      api.removeDeclaredModelDeployment.mockResolvedValue(
        bedrockEndpoint({ declaredDeployments: [] }),
      )

      renderPage()

      await user.click(await screen.findByRole('button', { name: `Remove ${SONNET_ID}` }))

      await waitFor(() =>
        expect(api.removeDeclaredModelDeployment).toHaveBeenCalledWith(
          'endpoint_bedrock',
          SONNET_ID,
        ),
      )
      // The API key card has a status of its own, so this one is found by what it says.
      const outcome = await waitFor(() => {
        const found = screen.getAllByRole('status').find((item) => item.textContent?.startsWith('Removed'))
        expect(found).toHaveTextContent(
          `Removed ${SONNET_ID} from Bedrock us-east-1. Nothing changed in AWS.`,
        )
        return found
      })
      await waitFor(() => expect(outcome).toHaveFocus())
    })

    it('says why a model a published pool uses was not removed', async () => {
      const user = userEvent.setup()
      const message =
        `Remove ${SONNET_ID} from the model pool that uses it, and publish it again, before ` +
        'removing it. API Management would keep routing traffic to it with nothing in MOSAIC to ' +
        'change or remove the route.'
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])
      api.removeDeclaredModelDeployment.mockRejectedValue(
        new TestApiError(message, 409, { message }),
      )

      renderPage()

      await user.click(await screen.findByRole('button', { name: `Remove ${SONNET_ID}` }))

      const refusal = await screen.findByText(message)
      expect(screen.getByText("MOSAIC didn't remove this model")).toBeVisible()
      await waitFor(() => expect(refusal.closest('[tabindex="-1"]')).toHaveFocus())
    })

    it('replaces the key without checking it with AWS', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])
      api.updateModelEndpoint.mockResolvedValue(bedrockEndpoint())

      renderPage()

      await user.click(await screen.findByRole('button', { name: 'Replace API key' }))
      const dialog = await screen.findByRole('dialog', {
        name: 'Replace the API key for Bedrock us-east-1',
      })
      expect(within(dialog).getByText(/sends it to AWS\s+only when you choose Check key/)).toBeVisible()
      const field = within(dialog).getByLabelText(/^New Bedrock API key/)
      expect(field).toHaveAttribute('type', 'password')
      await user.click(field)
      await user.paste('  ')
      await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))
      expect(await within(dialog).findByText('Paste the new Bedrock API key.')).toBeVisible()
      expect(api.updateModelEndpoint).not.toHaveBeenCalled()

      await user.clear(field)
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))

      await waitFor(() =>
        expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_bedrock', {
          apiKey: API_KEY,
        }),
      )
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(
        await screen.findByText(
          "Stored the new key for Bedrock us-east-1. The API key section shows what's known about " +
            'each gateway and AWS.',
        ),
      ).toBeVisible()
    })

    it('says removing the endpoint changes nothing in AWS', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])
      api.deleteModelEndpoint.mockResolvedValue(undefined)

      renderPage()

      const table = await screen.findByRole('region', { name: 'Model endpoint details' })
      await openRowMenu(user, table)
      await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
      const dialog = await screen.findByRole('alertdialog', { name: 'Remove Bedrock us-east-1?' })
      expect(dialog).toHaveTextContent(
        'MOSAIC deletes its record of this endpoint and the 1 model declared on it, and the Key ' +
          'Vault secret it keeps the Bedrock API key in. Nothing changes in AWS: the key keeps ' +
          'working there until you delete it.',
      )
      expect(dialog).toHaveTextContent(
        'Model pools that are still drafts drop its models. MOSAIC refuses while a published ' +
          'model pool uses one of them.',
      )
      await user.click(within(dialog).getByRole('button', { name: 'Remove endpoint' }))

      await waitFor(() => expect(api.deleteModelEndpoint).toHaveBeenCalledWith('endpoint_bedrock'))
      expect(
        await screen.findByText('Removed Bedrock us-east-1 from MOSAIC. Nothing changed in AWS.'),
      ).toBeVisible()
    })

    it('names the published model pools that keep the endpoint', async () => {
      const user = userEvent.setup()
      const message =
        'Remove Bedrock us-east-1 from the model pool that uses it, and publish it again, before ' +
        'removing it. API Management would keep routing traffic to it with nothing in MOSAIC to ' +
        'change or remove the route.'
      api.listModelEndpoints.mockResolvedValue([bedrockEndpoint()])
      api.deleteModelEndpoint.mockRejectedValue(
        new TestApiError(message, 409, {
          message,
          details: {
            id: 'endpoint_bedrock',
            name: 'Bedrock us-east-1',
            modelPools: [
              {
                id: 'pool_1',
                displayName: 'Anthropic Claude',
                status: 'published',
                gatewayId: 'gateway_1',
              },
            ],
          },
        }),
      )

      renderPage()

      const table = await screen.findByRole('region', { name: 'Model endpoint details' })
      await openRowMenu(user, table)
      await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Remove endpoint' }))

      const refusal = await within(dialog).findByRole('group', { name: "MOSAIC didn't remove this endpoint" })
      expect(refusal).toHaveTextContent("MOSAIC didn't remove this endpoint")
      expect(refusal).toHaveTextContent(message)
      expect(within(dialog).getByText('Take it out of these model pools first')).toBeVisible()
      const blocking = within(dialog).getByRole('list', { name: 'Model pools blocking removal' })
      expect(
        within(blocking)
          .getAllByRole('listitem')
          .map((item) => item.textContent),
      ).toEqual(['Anthropic Claude (Published)'])
      expect(
        within(dialog).queryByRole('list', { name: 'Publications blocking removal' }),
      ).not.toBeInTheDocument()
    })
  })

  describe('an OpenAI API endpoint', () => {
    const MODEL_ID = 'gpt-4.1-2025-04-14'
    // Fictional, and recognisable, so a test can tell where it went.
    const API_KEY = 'fictional-openai-KEY-for-tests-3456'
    const WAITING = ['Streamed calls report their tokens']

    function openAiEndpoint(overrides: Partial<ModelEndpoint> = {}): ModelEndpoint {
      return modelEndpoint({
        id: 'endpoint_openai',
        name: 'Support assistant',
        provider: 'openAi',
        endpoint: 'https://eu.api.openai.com/',
        azureResourceId: null,
        subscriptionId: null,
        resourceGroup: null,
        accountName: null,
        projectName: null,
        authMode: 'apiKey',
        credentialReferenceId: 'credential_openai',
        keyStoredByMosaic: true,
        status: 'pending',
        declaredDeployments: [
          {
            deploymentName: MODEL_ID,
            modelName: MODEL_ID,
            apiShape: 'openAiChat',
            declaredAt: '2026-09-01T12:00:00Z',
            declaredBy: 'admin-object-id',
          },
        ],
        access: {
          ...CURRENT_CHECK,
          canRead: false,
          evaluation: 'notEvaluated',
          checkedAt: '2026-09-01T12:00:00Z',
          missingActions: [],
          remediation: null,
          message: "MOSAIC hasn't checked the key with OpenAI yet.",
          unprovenChecks: WAITING,
        },
        runtimeAccess: [],
        detailEvidence: { endpointSource: 'registeredUrl', providerSource: 'registrationHint' },
        capabilities: { managementApiVersion: '2024-10-01', notes: [] },
        inventory: {
          deployments: 0,
          availableModels: 0,
          succeededDeployments: 0,
          deprecatedDeployments: 0,
        },
        lastSyncedAt: null,
        ...overrides,
      })
    }

    async function openTab(user: ReturnType<typeof userEvent.setup>) {
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: 'OpenAI API' }))
      return dialog
    }

    it('scrolls the row of providers to the chosen tab, not the one chosen before it', { timeout: 10_000 }, async () => {
      // jsdom has no layout, so this lays the tabs out 100 pixels wide in a row that shows three.
      const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
        const row = this.closest('[role="tablist"]')
        const place = row ? [...row.querySelectorAll('[role="tab"]')].indexOf(this) : -1
        return new DOMRect(row && place >= 0 ? place * 100 - row.scrollLeft : 0, 0, 100, 44)
      })
      const visible = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(300)
      const wide = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100)
      try {
        const dialog = await openTab(userEvent.setup())
        const chosen = within(dialog).getByRole('tab', { name: 'OpenAI API' })
        expect(chosen).toHaveAttribute('aria-selected', 'true')
        // The fifth tab starts 400 pixels in. With 300 left of it, it sits in the middle.
        expect(chosen.closest('[role="tablist"]')).toHaveProperty('scrollLeft', 300)
      } finally {
        for (const spy of [rect, visible, wide]) spy.mockRestore()
      }
    })

    it('registers a region, a pasted key and model IDs without asking for an address', { timeout: 10_000 }, async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(openAiEndpoint())
      const dialog = await openTab(user)

      expect(within(dialog).getByText('Requests leave Azure')).toBeVisible()
      expect(within(dialog).queryByLabelText(/Endpoint URL/)).not.toBeInTheDocument()
      const region = within(dialog).getByRole('combobox', { name: 'OpenAI region' })
      expect(region).toHaveValue('api.openai.com')
      expect(within(dialog).getByText(/doesn't promise a country/)).toBeVisible()
      await user.selectOptions(region, 'Canada (storage only)')
      expect(within(dialog).getByText(/may process requests in other countries/)).toBeVisible()
      await user.selectOptions(region, 'Europe')
      expect(within(dialog).getByText(/stores and processes these requests in this region: Europe/)).toBeVisible()

      const key = within(dialog).getByLabelText(/^OpenAI project key/)
      expect(key).toHaveAttribute('type', 'password')
      await user.click(key)
      await user.paste('   ')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))
      expect(await within(dialog).findByText('Paste the OpenAI project key.')).toBeVisible()
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()

      await user.click(key)
      await user.paste(` ${API_KEY}\n`)
      await user.click(within(dialog).getByLabelText('Model 1 ID'))
      await user.paste(` ${MODEL_ID} `)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        provider: 'openAi',
        endpoint: 'https://eu.api.openai.com',
        apiKey: API_KEY,
        name: undefined,
        environment: 'development',
        deployments: [{ deploymentName: MODEL_ID, modelName: MODEL_ID, apiShape: 'openAiChat' }],
      })
      // The key goes to OpenAI only when an administrator chooses Check key.
      expect(api.preflightModelEndpoint).not.toHaveBeenCalled()
    })

    it.each(['Azure AI with an API key', 'OpenAI compatible'])('sends an OpenAI URL on the %s tab to its own', async (tab) => {
      const user = userEvent.setup()
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: tab }))
      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste('https://api.openai.com/v1')
      expect(within(dialog).getByText("That's the OpenAI API. Register it on the OpenAI API tab.")).toBeVisible()
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('shows what publishing waits for beside a key it can already check', async () => {
      const user = userEvent.setup()
      const checked = openAiEndpoint({
        status: 'connected',
        access: {
          ...openAiEndpoint().access,
          canRead: true,
          evaluation: 'probe',
          message: 'OpenAI accepted the API key.',
        },
      })
      api.listModelEndpoints.mockResolvedValueOnce([openAiEndpoint()]).mockResolvedValue([checked])
      api.preflightModelEndpoint.mockResolvedValue(checked)

      renderPage()

      const details = await screen.findByRole('region', { name: 'Model endpoint details' })
      expect(within(details).getByText('OpenAI API')).toBeVisible()
      expect(within(details).getByText('1 gateway check not proven')).toBeVisible()
      // Each section draws a line above itself, so one inside the other would draw two.
      const access = within(details).getByRole('heading', { name: 'Access' }).closest('section')!
      expect(within(access).queryByRole('heading', { name: 'Ready to publish?' })).not.toBeInTheDocument()
      expect(within(details).getByText('Key not checked yet')).toBeVisible()
      const table = within(details).getByRole('table', { name: 'Declared OpenAI models' })
      expect(table).toBeVisible()
      // Written out, because the stacked layout can take away the ones these elements come with.
      expect(table).toHaveAttribute('role', 'table')
      for (const [parts, role] of [['thead, tbody', 'rowgroup'], ['tr', 'row'], ['th', 'columnheader'], ['td', 'cell']]) {
        for (const part of table.querySelectorAll(parts)) expect(part).toHaveAttribute('role', role)
      }
      expect(within(details).getByText(/Model pools can't use them yet/)).toBeVisible()

      await user.click(within(details).getByRole('button', { name: 'Check key' }))

      expect(await screen.findByText('OpenAI accepts the key')).toBeVisible()
      expect(screen.getByText('1 gateway check not proven')).toBeVisible()
    })

    it('declares a model by its ID alone', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([openAiEndpoint()])
      api.declareModelDeployment.mockResolvedValue(openAiEndpoint())

      renderPage()

      await user.click(await screen.findByRole('button', { name: 'Declare a model' }))
      const dialog = await screen.findByRole('dialog', { name: 'Declare a model on Support assistant' })
      expect(within(dialog).getByText(/exactly as OpenAI writes it/)).toBeVisible()
      expect(within(dialog).queryByRole('combobox')).not.toBeInTheDocument()
      await user.click(within(dialog).getByLabelText(/Model ID/))
      await user.paste('ft:gpt-4.1-mini:contoso::Abc123')
      await user.click(within(dialog).getByRole('button', { name: /^Declare/ }))

      await waitFor(() =>
        expect(api.declareModelDeployment).toHaveBeenCalledWith('endpoint_openai', {
          deploymentName: 'ft:gpt-4.1-mini:contoso::Abc123',
          modelName: 'ft:gpt-4.1-mini:contoso::Abc123',
          apiShape: 'openAiChat',
        }),
      )
    })

    it('says removing the endpoint changes nothing at OpenAI', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([openAiEndpoint()])

      renderPage()

      const details = await screen.findByRole('region', { name: 'Model endpoint details' })
      await openRowMenu(user, details)
      await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
      const dialog = await screen.findByRole('alertdialog', { name: 'Remove Support assistant?' })
      expect(within(dialog).getByText(/Nothing changes at OpenAI: the key keeps working there/)).toBeVisible()
      expect(within(dialog).queryByText(/model pool/)).not.toBeInTheDocument()
    })
  })

  describe('a provider outside Azure, for Azure Government gateways', () => {
    const SECRET_URI = 'https://kv-contoso-gov.vault.usgovcloudapi.net/secrets/provider-key'
    const COMPATIBLE_URL = 'https://models.example.com/v1'
    const GOVERNMENT = {
      id: 'connection_gov', name: 'Government management', azureCloud: 'government' as const,
      azureTenantId: 'tenant-test', authentication: 'servicePrincipal', clientId: null,
      status: 'ready', statusMessage: null, revision: 1, inUse: true,
    }
    const PROVIDERS = [
      {
        tab: 'Anthropic API', notice: 'Requests leave Azure Government for the Anthropic API',
        commercial: 'Requests leave Azure', url: null, limits: true,
        sent: { provider: 'anthropic', deployments: [] },
      },
      {
        tab: 'OpenAI API', notice: 'Requests leave Azure Government for the OpenAI API',
        commercial: 'Requests leave Azure', url: null, limits: false,
        sent: { provider: 'openAi', endpoint: 'https://api.openai.com', deployments: [] },
      },
      {
        tab: 'OpenAI compatible', notice: "MOSAIC can't tell where this server runs",
        commercial: 'Your data leaves Azure', url: COMPATIBLE_URL, limits: false,
        sent: { provider: 'openAiCompatible', compatibleChat: true, endpoint: COMPATIBLE_URL, deployments: [] },
      },
    ]

    async function openTab(user: ReturnType<typeof userEvent.setup>, tab: string) {
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: tab }))
      return dialog
    }
    const gateways = (dialog: HTMLElement, cloud: 'Commercial' | 'Government') =>
      within(dialog).getByRole('radio', { name: new RegExp(`^Azure ${cloud} gateways`) })

    beforeEach(() => { api.listAzureConnections.mockResolvedValue([GOVERNMENT]) })

    it.each([
      ['government', 'Access check completed for Partner model. MOSAIC access was observed.'],
      ['commercial', 'Offline configuration checked for Partner model.'],
    ] as const)('announces what a check in Azure %s did', async (azureCloud, outcome) => {
      const user = userEvent.setup()
      const announce = vi.fn<(message: string) => void>()
      for (const provider of ['openAi', 'openAiCompatible'] as const) {
        const endpoint = modelEndpoint({
          id: 'endpoint_partner', name: 'Partner model', provider, azureCloud, authMode: 'apiKey',
          compatibleChat: provider === 'openAiCompatible', azureResourceId: null, keyStoredByMosaic: false,
          access: { ...modelEndpoint().access, canRead: true, unprovenChecks: [] },
        })
        // A commercial OpenAI key is checked with OpenAI, which has an announcement of its own.
        if (provider === 'openAi' && azureCloud === 'commercial') continue
        api.listModelEndpoints.mockResolvedValue([endpoint])
        api.preflightModelEndpoint.mockResolvedValue(endpoint)
        announce.mockClear()
        const page = renderModelsPage('/models?tab=endpoints', false, undefined, announce)
        const details = await screen.findByRole('region', { name: 'Model endpoint details' })
        await user.click(within(details).getByRole('button', { name: 'Check access' }))
        await waitFor(() => expect(announce).toHaveBeenCalledWith(
          expect.stringContaining(outcome), expect.anything(),
        ))
        page.unmount()
      }
    })
    afterEach(() => { api.listAzureConnections.mockImplementation(async () => []) })

    it.each(PROVIDERS)('registers $tab with its key in an Azure Government vault', { timeout: 10_000 }, async (
      { tab, notice, commercial, url, limits, sent },
    ) => {
      const user = userEvent.setup()
      const dialog = await openTab(user, tab)
      expect(gateways(dialog, 'Commercial')).toBeChecked()
      expect(within(dialog).getByText(commercial)).toBeVisible()
      expect(within(dialog).queryByText(notice)).not.toBeInTheDocument()

      // The only connection is chosen, so there is nothing more to answer.
      await waitFor(async () => {
        await user.click(gateways(dialog, 'Commercial'))
        await user.click(gateways(dialog, 'Government'))
        expect(within(dialog).getByRole('combobox', { name: /Azure Government connection/ })).toHaveValue('connection_gov')
      })
      expect(within(dialog).getByText(notice)).toBeVisible()
      expect(within(dialog).queryByText(commercial)).not.toBeInTheDocument()
      expect(within(dialog).queryAllByText(/Call limits, not token limits/)).toHaveLength(limits ? 1 : 0)
      // MOSAIC never reads this key, so it can't be pasted.
      expect(within(dialog).queryByRole('radio', { name: 'Paste the API key' })).not.toBeInTheDocument()
      expect(within(dialog).queryByLabelText(/^(Anthropic API|OpenAI project) key/)).not.toBeInTheDocument()

      if (url) {
        expect(within(dialog).getByText(/Requests go to the address you enter\./)).toBeVisible()
        await user.click(within(dialog).getByLabelText(/Endpoint URL/))
        await user.paste(url)
        expect(within(dialog).getByText(/Requests go to models\.example\.com\. Assume prompts/)).toBeVisible()
      }
      const secret = within(dialog).getByLabelText(/Key Vault secret URI/)
      expect(secret).toHaveAttribute('placeholder', expect.stringContaining('.vault.usgovcloudapi.net/'))
      await user.click(secret)
      await user.paste(SECRET_URI)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        ...sent, azureCloud: 'government', azureConnectionId: 'connection_gov',
        credentialSecretUri: SECRET_URI, name: undefined, environment: 'development',
      })
    })

    it.each(PROVIDERS)('registers nothing for $tab until a connection is chosen', async ({ tab, url }) => {
      const user = userEvent.setup()
      api.listAzureConnections.mockResolvedValue([GOVERNMENT, { ...GOVERNMENT, id: 'other', name: 'Other' }])
      const dialog = await openTab(user, tab)
      await user.click(gateways(dialog, 'Government'))
      if (url) {
        await user.click(within(dialog).getByLabelText(/Endpoint URL/))
        await user.paste(url)
      }
      await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
      await user.paste(SECRET_URI)
      // With two connections, neither is chosen for the administrator.
      const connection = within(dialog).getByRole('combobox', { name: /Azure Government connection/ })
      expect(connection).toHaveValue('')
      expect(connection).toBeInvalid()
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('never carries a key entered for one cloud to the other', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user, 'Anthropic API')
      await user.click(within(dialog).getByLabelText(/^Anthropic API key/))
      await user.paste('fictional-key-for-tests')
      await user.click(gateways(dialog, 'Government'))
      await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
      await user.paste(SECRET_URI)
      await user.click(gateways(dialog, 'Commercial'))
      expect(within(dialog).getByLabelText(/^Anthropic API key/)).toHaveValue('')
      await user.click(within(dialog).getByRole('radio', { name: 'Use a key already in Key Vault' }))
      expect(within(dialog).getByLabelText(/Key Vault secret URI/)).toHaveValue('')
    })
  })

  describe('an Anthropic API endpoint', () => {
    const MODEL_ID = 'claude-opus-4-5-20251101'
    const SECRET_URI = 'https://kv-contoso-ai.vault.azure.net/secrets/anthropic-research-key'
    // Fictional, and recognisable, so a test can tell where it went.
    const API_KEY = 'fictional-anthropic-KEY-for-tests-9012'
    const NOT_CHECKED =
      "MOSAIC read the API key from Key Vault, and hasn't checked it with Anthropic yet. Check " +
      'key sends it there once, in a request that runs no model.'

    function access(overrides: Partial<ModelEndpoint['access']> = {}): ModelEndpoint['access'] {
      return {
        ...CURRENT_CHECK,
        canRead: false,
        evaluation: 'notEvaluated',
        checkedAt: '2026-09-01T12:00:00Z',
        missingActions: [],
        remediation: null,
        message: NOT_CHECKED,
        ...overrides,
      }
    }

    function anthropicEndpoint(overrides: Partial<ModelEndpoint> = {}): ModelEndpoint {
      return modelEndpoint({
        id: 'endpoint_anthropic',
        name: 'Claude research',
        provider: 'anthropic',
        endpoint: 'https://api.anthropic.com/',
        azureResourceId: null,
        subscriptionId: null,
        resourceGroup: null,
        accountName: null,
        projectName: null,
        authMode: 'apiKey',
        credentialReferenceId: 'credential_anthropic',
        keyStoredByMosaic: true,
        status: 'pending',
        declaredDeployments: [
          {
            deploymentName: MODEL_ID,
            modelName: 'claude-opus-4-5',
            apiShape: 'anthropicMessages',
            declaredAt: '2026-09-01T12:00:00Z',
            declaredBy: 'admin-object-id',
          },
        ],
        access: access(),
        runtimeAccess: [],
        detailEvidence: { endpointSource: 'registeredUrl', providerSource: 'registrationHint' },
        capabilities: { managementApiVersion: '2024-10-01', notes: [] },
        inventory: {
          deployments: 0,
          availableModels: 0,
          succeededDeployments: 0,
          deprecatedDeployments: 0,
        },
        lastSyncedAt: null,
        ...overrides,
      })
    }

    async function openTab(user: ReturnType<typeof userEvent.setup>) {
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: 'Anthropic API' }))
      return dialog
    }

    it('registers a pasted key and its models without asking for an address', { timeout: 10_000 }, async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(anthropicEndpoint())
      const dialog = await openTab(user)

      expect(within(dialog).getByText('Requests leave Azure')).toBeVisible()
      expect(within(dialog).getByText(/go to Anthropic, which processes them/)).toBeVisible()
      // Anthropic has one address, and every model takes one API, so neither is asked for.
      expect(within(dialog).queryByLabelText(/Endpoint URL/)).not.toBeInTheDocument()
      expect(within(dialog).queryByRole('combobox', { name: /API/ })).not.toBeInTheDocument()
      expect(within(dialog).getByRole('switch', { name: /Require US processing/ })).not.toBeChecked()

      const key = within(dialog).getByLabelText(/^Anthropic API key/)
      expect(key).toHaveAttribute('type', 'password')
      expect(key).toHaveAttribute('autocomplete', 'new-password')
      await user.click(key)
      await user.paste(`  ${API_KEY}\n`)
      await user.click(within(dialog).getByLabelText('Model 1 ID'))
      await user.paste(` ${MODEL_ID} `)
      await user.click(within(dialog).getByRole('button', { name: 'Add a model' }))
      await user.type(within(dialog).getByLabelText('Model 2 ID'), 'claude-sonnet-5-6')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        provider: 'anthropic',
        apiKey: API_KEY,
        name: undefined,
        environment: 'development',
        deployments: [
          { deploymentName: MODEL_ID, modelName: 'claude-opus-4-5', apiShape: 'anthropicMessages' },
          { deploymentName: 'claude-sonnet-5-6', modelName: 'claude-sonnet-5-6', apiShape: 'anthropicMessages' },
        ],
      })
      // The key goes to Anthropic only when an administrator chooses Check key.
      expect(api.preflightModelEndpoint).not.toHaveBeenCalled()
    })

    it('registers a key already in Key Vault, and requires US processing', async () => {
      const user = userEvent.setup()
      api.registerModelEndpoint.mockResolvedValue(anthropicEndpoint({ keyStoredByMosaic: false }))
      const dialog = await openTab(user)

      await user.click(within(dialog).getByRole('radio', { name: 'Use a key already in Key Vault' }))
      expect(within(dialog).queryByLabelText(/^Anthropic API key/)).not.toBeInTheDocument()
      await user.click(within(dialog).getByLabelText(/Key Vault secret URI/))
      await user.paste(SECRET_URI)
      await user.click(within(dialog).getByRole('switch', { name: /Require US processing/ }))
      await user.click(within(dialog).getByLabelText('Display name'))
      await user.paste('Claude research')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))

      await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
        provider: 'anthropic',
        credentialSecretUri: SECRET_URI,
        anthropic: { usProcessingOnly: true },
        name: 'Claude research',
        environment: 'development',
        deployments: [],
      })
    })

    it('asks for the key before sending anything, and forgets it on another tab', async () => {
      const user = userEvent.setup()
      const dialog = await openTab(user)

      await user.click(within(dialog).getByLabelText(/^Anthropic API key/))
      await user.paste('   ')
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))
      expect(await within(dialog).findByText('Paste the Anthropic API key.')).toBeVisible()
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()

      await user.click(within(dialog).getByLabelText(/^Anthropic API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('tab', { name: 'AWS Bedrock' }))
      expect(within(dialog).getByLabelText(/^Bedrock API key/)).toHaveValue('')
      await user.click(within(dialog).getByRole('tab', { name: 'Anthropic API' }))
      expect(within(dialog).getByLabelText(/^Anthropic API key/)).toHaveValue('')
    })

    it('sends an Anthropic URL on the API key tab to the Anthropic API tab', async () => {
      const user = userEvent.setup()
      renderPage('/models?register=1')
      const dialog = await screen.findByRole('region', { name: 'Register model endpoint' })
      await user.click(within(dialog).getByRole('tab', { name: 'Azure AI with an API key' }))
      await user.click(within(dialog).getByLabelText(/Endpoint URL/))
      await user.paste('https://api.anthropic.com/v1/messages')
      expect(
        within(dialog).getByText("That's the Anthropic API. Register it on the Anthropic API tab."),
      ).toBeVisible()
      await user.click(within(dialog).getByLabelText(/^API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Register' }))
      expect(api.registerModelEndpoint).not.toHaveBeenCalled()
    })

    it('checks the key only when asked, and says only that Anthropic accepted it', async () => {
      const user = userEvent.setup()
      const checked = anthropicEndpoint({
        status: 'connected',
        access: access({
          canRead: true,
          evaluation: 'probe',
          message: 'Anthropic accepted the API key.',
        }),
      })
      api.listModelEndpoints.mockResolvedValueOnce([anthropicEndpoint()]).mockResolvedValue([checked])
      api.preflightModelEndpoint.mockResolvedValue(checked)

      renderPage()

      const details = await screen.findByRole('region', { name: 'Model endpoint details' })
      expect(within(details).getByText('Anthropic API')).toBeVisible()
      expect(within(details).getByText('Key not checked yet')).toBeVisible()
      expect(within(details).getByText(NOT_CHECKED)).toBeVisible()
      expect(within(details).getByText(/only when you choose Check key/)).toBeVisible()
      expect(within(details).queryByRole('button', { name: 'Check access' })).not.toBeInTheDocument()
      expect(api.preflightModelEndpoint).not.toHaveBeenCalled()

      await user.click(within(details).getByRole('button', { name: 'Check key' }))

      await waitFor(() => expect(api.preflightModelEndpoint).toHaveBeenCalledTimes(1))
      expect(api.preflightModelEndpoint.mock.calls[0][0]).toBe('endpoint_anthropic')
      expect(await screen.findByText('Anthropic accepts the key')).toBeVisible()
      expect(screen.getByText(/^Key check completed at .*Anthropic accepted the API key\./)).toBeVisible()
      expect(screen.queryByText('MOSAIC access was observed.')).not.toBeInTheDocument()
    })

    it('offers no key check for Azure Government, where its key is never read', async () => {
      const user = userEvent.setup()
      const message = "The secret is in Key Vault kv-contoso-gov. MOSAIC doesn't read it."
      const government = anthropicEndpoint({
        azureCloud: 'government', azureConnectionId: 'gov-connection', keyStoredByMosaic: false,
        access: access({ message }),
      })
      api.listModelEndpoints.mockResolvedValue([government])
      api.preflightModelEndpoint.mockResolvedValue(government)

      renderPage()

      const details = await screen.findByRole('region', { name: 'Model endpoint details' })
      expect(within(details).getByText("MOSAIC doesn't read keys kept in Azure Government")).toBeVisible()
      expect(within(details).getByText(/checks that the secret exists and never reads it/)).toBeVisible()
      expect(within(details).queryByText(/Check key/)).not.toBeInTheDocument()
      expect(within(details).getByText('Requests leave Azure Government for the Anthropic API')).toBeVisible()

      await user.click(within(details).getByRole('button', { name: 'Check access' }))

      expect(await screen.findByText(/^Access check completed at /)).toBeVisible()
      expect(screen.queryByText(/^Key check completed/)).not.toBeInTheDocument()
    })

    it.each([
      ['a refusal', 'unauthorized', 'probe', 'Anthropic refused the key'],
      ['an answer that settles nothing', 'degraded', 'notEvaluated', "MOSAIC couldn't check the key"],
      ['a provider it cannot reach', 'unreachable', 'notEvaluated', "MOSAIC couldn't check the key"],
      ['a secret that is missing', 'degraded', 'probe', "MOSAIC can't use the key"],
    ] as const)('names %s for what it is', async (_, status, evaluation, title) => {
      api.listModelEndpoints.mockResolvedValue([
        anthropicEndpoint({ status, access: access({ evaluation, message: 'What the API said.' }) }),
      ])

      renderPage()

      expect(await screen.findByText(title)).toBeVisible()
      expect(screen.getByText('What the API said.')).toBeVisible()
    })

    it('changes US processing on the endpoint, and says what must be applied again', async () => {
      const user = userEvent.setup()
      const required = anthropicEndpoint({ anthropic: { usProcessingOnly: true } })
      api.listModelEndpoints.mockResolvedValueOnce([anthropicEndpoint()]).mockResolvedValue([required])
      api.updateModelEndpoint.mockResolvedValue(required)

      renderPage()

      const us = await screen.findByRole('switch', { name: /Require US processing/ })
      expect(us).not.toBeChecked()
      expect(screen.getByText(/It charges 10% more/)).toBeVisible()
      await user.click(us)

      await waitFor(() =>
        expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_anthropic', {
          anthropic: { usProcessingOnly: true },
        }),
      )
      expect(await screen.findByText('Saved, but not in use yet')).toBeVisible()
      expect(
        screen.getByText(/Review and apply each published model and pool that uses this endpoint/),
      ).toBeVisible()
      expect(screen.getByRole('switch', { name: /Require US processing/ })).toBeChecked()
    })

    it('keeps the setting as it was when MOSAIC refuses the change', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([anthropicEndpoint()])
      api.updateModelEndpoint.mockRejectedValue(new TestApiError('Someone else changed it.', 409, {}))

      renderPage()

      await user.click(await screen.findByRole('switch', { name: /Require US processing/ }))

      expect(await screen.findByText("MOSAIC didn't save this setting")).toBeVisible()
      expect(screen.getByRole('switch', { name: /Require US processing/ })).not.toBeChecked()
      expect(screen.queryByText('Saved, but not in use yet')).not.toBeInTheDocument()
    })

    it('declares a model by its ID alone', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([anthropicEndpoint()])
      api.declareModelDeployment.mockResolvedValue(anthropicEndpoint())

      renderPage()

      const declared = await screen.findByRole('table', { name: 'Declared Claude models' })
      expect(within(declared).getByText(MODEL_ID)).toBeVisible()
      await user.click(screen.getByRole('button', { name: 'Declare a model' }))
      const dialog = await screen.findByRole('dialog', { name: 'Declare a model on Claude research' })
      expect(within(dialog).queryByRole('combobox')).not.toBeInTheDocument()
      await user.click(within(dialog).getByLabelText(/Model ID/))
      await user.paste('claude-haiku-4-5-20251001')
      await user.click(within(dialog).getByRole('button', { name: /^Declare/ }))

      await waitFor(() =>
        expect(api.declareModelDeployment).toHaveBeenCalledWith('endpoint_anthropic', {
          deploymentName: 'claude-haiku-4-5-20251001',
          modelName: 'claude-haiku-4-5',
          apiShape: 'anthropicMessages',
        }),
      )
    })

    it('replaces the key, and leaves checking it to the administrator', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([anthropicEndpoint()])
      api.updateModelEndpoint.mockResolvedValue(anthropicEndpoint())

      renderPage()

      await user.click(await screen.findByRole('button', { name: 'Replace API key' }))
      const dialog = await screen.findByRole('dialog', {
        name: 'Replace the API key for Claude research',
      })
      expect(within(dialog).getByText(/sends it to Anthropic only when you choose Check key/)).toBeVisible()
      await user.click(within(dialog).getByLabelText(/^New API key/))
      await user.paste('  ')
      await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))
      expect(await within(dialog).findByText('Paste the new Anthropic API key.')).toBeVisible()
      await user.clear(within(dialog).getByLabelText(/^New API key/))
      await user.paste(API_KEY)
      await user.click(within(dialog).getByRole('button', { name: 'Store new key' }))

      await waitFor(() =>
        expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_anthropic', { apiKey: API_KEY }),
      )
      expect(
        await screen.findByText(
          'Stored the new key for Claude research. Choose Check key to see whether Anthropic ' +
            'accepts it. API Management picks it up within four hours.',
        ),
      ).toBeVisible()
      expect(api.preflightModelEndpoint).not.toHaveBeenCalled()
    })

    it('says removing the endpoint changes nothing at Anthropic', async () => {
      const user = userEvent.setup()
      api.listModelEndpoints.mockResolvedValue([anthropicEndpoint()])
      api.deleteModelEndpoint.mockResolvedValue(undefined)

      renderPage()

      const details = await screen.findByRole('region', { name: 'Model endpoint details' })
      await openRowMenu(user, details)
      expect(screen.queryByRole('menuitem', { name: 'Sync models' })).not.toBeInTheDocument()
      await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
      const dialog = await screen.findByRole('alertdialog', { name: 'Remove Claude research?' })
      expect(dialog).toHaveTextContent(
        'MOSAIC deletes its record of this endpoint and the 1 model declared on it, and the Key ' +
          'Vault secret it keeps the API key in. Nothing changes at Anthropic: the key keeps ' +
          'working there until you delete it.',
      )
      await user.click(within(dialog).getByRole('button', { name: 'Remove endpoint' }))

      expect(
        await screen.findByText(
          'Removed Claude research from MOSAIC. Nothing changed in your Anthropic account.',
        ),
      ).toBeVisible()
    })

    describe('that signs in without a key', () => {
      const ORGANIZATION = '00000000-1111-2222-3333-444444444444'
      const AUDIENCE = 'api://fictional-anthropic'
      const IDENTITY = '11111111-aaaa-bbbb-cccc-111111111111'
      const NEW_IDENTITY = '22222222-aaaa-bbbb-cccc-222222222222'

      function gatewayNamed(
        name: string, principalId: string | null, changes: Partial<Gateway> = {},
      ): Gateway {
        return {
          ...gateway,
          id: `gateway_${name.replaceAll(' ', '_')}`,
          name,
          capabilities: {
            ...gateway.capabilities, principalId,
            principalSystemAssigned: principalId === null ? null : true,
            identityObserved: principalId !== null,
          },
          ...changes,
        }
      }
      const east = gatewayNamed('East gateway', IDENTITY)
      const ticked = { gatewayId: east.id, objectId: IDENTITY }

      function keylessEndpoint(
        gateways = [ticked], overrides: Partial<ModelEndpoint> = {},
      ): ModelEndpoint {
        return anthropicEndpoint({
          authMode: 'managedIdentity',
          credentialReferenceId: null,
          keyStoredByMosaic: false,
          anthropic: {
            usProcessingOnly: false,
            federation: {
              organizationId: ORGANIZATION, ruleId: 'fdrl_01Fictional', entraAudience: AUDIENCE, gateways,
            },
          },
          access: access({
            message: 'Not proven on a real gateway: keyless sign-in to Anthropic.',
            unprovenChecks: ['Keyless sign-in to Anthropic'],
          }),
          ...overrides,
        })
      }

      async function chooseKeyless(user: ReturnType<typeof userEvent.setup>) {
        const dialog = await openTab(user)
        await user.click(within(dialog).getByRole('radio', { name: /Without a key/ }))
        return dialog
      }

      async function fill(
        user: ReturnType<typeof userEvent.setup>, dialog: HTMLElement, values: Record<string, string>,
      ) {
        for (const [label, value] of Object.entries(values)) {
          await user.click(within(dialog).getByLabelText(new RegExp(`^${label}`)))
          await user.paste(value)
        }
      }

      const SETTINGS = {
        'Anthropic organization ID': ORGANIZATION,
        'Sign-in rule ID': 'fdrl_01Fictional',
        'Microsoft Entra application ID URI': AUDIENCE,
      }

      it('registers the settings and the ticked gateways, and no key', { timeout: 15_000 }, async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east, gatewayNamed('West gateway', NEW_IDENTITY)])
        api.registerModelEndpoint.mockResolvedValue(keylessEndpoint())
        const dialog = await openTab(user)
        await user.click(within(dialog).getByLabelText(/^Anthropic API key/))
        await user.paste(API_KEY)

        await user.click(within(dialog).getByRole('radio', { name: /Without a key/ }))
        expect(within(dialog).queryByLabelText(/^Anthropic API key/)).not.toBeInTheDocument()
        await fill(user, dialog, { ...SETTINGS, 'Workspace ID': 'wrkspc_01Fictional' })
        await user.click(await within(dialog).findByRole('checkbox', { name: 'East gateway' }))
        await fill(user, dialog, { 'Model 1 ID': MODEL_ID })
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))

        await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
        expect(api.registerModelEndpoint.mock.calls[0][0]).toEqual({
          provider: 'anthropic',
          anthropic: {
            usProcessingOnly: false,
            federation: {
              organizationId: ORGANIZATION,
              ruleId: 'fdrl_01Fictional',
              workspaceId: 'wrkspc_01Fictional',
              entraAudience: AUDIENCE,
              gateways: [ticked],
            },
          },
          name: undefined,
          environment: 'development',
          deployments: [
            { deploymentName: MODEL_ID, modelName: 'claude-opus-4-5', apiShape: 'anthropicMessages' },
          ],
        })
      })

      it('names each checkbox after its gateway, with the object ID to copy', async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([
          east,
          gatewayNamed('Unread gateway', null),
          gatewayNamed('Bare gateway', null, {
            capabilities: { ...gateway.capabilities, principalId: null, identityObserved: true },
          }),
          gatewayNamed('User-assigned gateway', null, {
            capabilities: {
              ...gateway.capabilities, principalId: NEW_IDENTITY, principalSystemAssigned: false,
              identityObserved: true,
            },
          }),
        ])
        const dialog = await chooseKeyless(user)
        const list = within(dialog).getByRole('group', { name: 'Gateways this rule covers' })
        expect(list).toHaveTextContent('if the rule itself is wrong, the first call fails with a 502 error')

        const box = await within(list).findByRole('checkbox', { name: 'East gateway' })
        expect(box).toBeEnabled()
        expect(box).not.toBeChecked()
        expect(box).toHaveAccessibleDescription(IDENTITY)
        expect(within(list).getByRole('button', { name: 'Copy object ID of East gateway' })).toBeVisible()

        // One whose identity MOSAIC doesn't know can't be ticked, and says why.
        const unread = within(list).getByRole('checkbox', { name: 'Unread gateway' })
        expect(unread).toBeDisabled()
        expect(unread).toHaveAccessibleDescription(/hasn’t read its identity yet.*choose Check access first/)
        const bare = within(list).getByRole('checkbox', { name: 'Bare gateway' })
        expect(bare).toBeDisabled()
        expect(bare).toHaveAccessibleDescription(/Turn on its system-assigned managed identity/)
        // The object ID MOSAIC read isn't the one it would sign in as, so it isn't shown to copy.
        const userAssigned = within(list).getByRole('checkbox', { name: 'User-assigned gateway' })
        expect(userAssigned).toBeDisabled()
        expect(userAssigned).toHaveAccessibleDescription(/^It has only user-assigned identities/)
        expect(within(list).getAllByRole('button')).toHaveLength(1)
      })

      it('points out what is wrong before sending anything', async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east])
        const dialog = await chooseKeyless(user)
        expect(within(dialog).getByLabelText(/^Anthropic organization ID/)).toBeRequired()
        expect(within(dialog).getByLabelText(/^Workspace ID/)).not.toBeRequired()
        await fill(user, dialog, {
          'Anthropic organization ID': 'contoso',
          'Sign-in rule ID': 'rule_01',
          'Workspace ID': 'default',
          'Microsoft Entra application ID URI': 'https://management.azure.com',
        })
        expect(within(dialog).queryByText(/^Enter the rule ID/)).not.toBeInTheDocument()
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))

        expect(await within(dialog).findByText('Enter the rule ID. It starts with fdrl_.')).toBeVisible()
        expect(within(dialog).getByText(/^Enter the organization ID/)).toBeVisible()
        expect(within(dialog).getByText(/^A workspace ID starts with wrkspc_/)).toBeVisible()
        expect(within(dialog).getByText(/^Enter the application ID URI/)).toBeVisible()
        expect(api.registerModelEndpoint).not.toHaveBeenCalled()
      })

      it('warns about Azure Government, and offers only that cloud’s gateways', { timeout: 15_000 }, async () => {
        const user = userEvent.setup()
        const government = gatewayNamed('Government gateway', NEW_IDENTITY, { azureCloud: 'government' })
        api.listGateways.mockResolvedValue([east, government])
        api.registerModelEndpoint.mockResolvedValue(keylessEndpoint([]))
        const dialog = await chooseKeyless(user)
        await fill(user, dialog, SETTINGS)
        await user.click(await within(dialog).findByRole('checkbox', { name: 'East gateway' }))
        expect(within(dialog).queryByText(/^Requests leave Azure Government/)).not.toBeInTheDocument()

        // One question for both ways to sign in. Without a key there's no vault to check, so no connection.
        await user.click(within(dialog).getByRole('radio', { name: /^Azure Government gateways/ }))
        expect(within(dialog).getAllByRole('radiogroup', { name: /Which gateways will call/ })).toHaveLength(1)
        expect(within(dialog).queryByRole('combobox', { name: /Azure Government connection/ })).not.toBeInTheDocument()
        expect(within(dialog).getByText('Requests leave Azure Government for the Anthropic API')).toBeVisible()
        expect(within(dialog).getByText(/hasn’t been tested from an Azure Government gateway/)).toBeVisible()
        expect(within(dialog).queryByRole('checkbox', { name: 'East gateway' })).not.toBeInTheDocument()
        await user.click(within(dialog).getByRole('checkbox', { name: 'Government gateway' }))
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))

        await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
        const sent = api.registerModelEndpoint.mock.calls[0][0]
        expect(sent.azureCloud).toBe('government')
        expect(sent).not.toHaveProperty('azureConnectionId')
        // What was ticked for the other cloud isn't sent.
        expect(sent.anthropic.federation.gateways).toEqual([
          { gatewayId: government.id, objectId: NEW_IDENTITY },
        ])
      })

      it('sends no gateway of the cloud another tab moved the form away from', { timeout: 15_000 }, async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east])
        api.listAzureConnections.mockResolvedValue([{
          id: 'connection_gov', name: 'Government management', azureCloud: 'government',
          azureTenantId: 'tenant-test', authentication: 'servicePrincipal', clientId: null,
          status: 'ready', statusMessage: null, revision: 1, inUse: true,
        }])
        api.registerModelEndpoint.mockResolvedValue(keylessEndpoint([]))
        const dialog = await chooseKeyless(user)
        await fill(user, dialog, SETTINGS)
        await user.click(await within(dialog).findByRole('checkbox', { name: 'East gateway' }))

        await user.click(within(dialog).getByRole('tab', { name: 'Azure AI' }))
        await user.selectOptions(
          await within(dialog).findByRole('combobox', { name: /Azure connection/ }), 'connection_gov',
        )
        await user.click(within(dialog).getByRole('tab', { name: 'Anthropic API' }))
        expect(within(dialog).queryByRole('checkbox', { name: 'East gateway' })).not.toBeInTheDocument()
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))

        await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
        const sent = api.registerModelEndpoint.mock.calls[0][0]
        expect([sent.azureCloud, sent.anthropic.federation.gateways]).toEqual(['government', []])
      })

      it('can be registered for Azure Government before any of its gateways', { timeout: 15_000 }, async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east])
        api.registerModelEndpoint.mockResolvedValue(keylessEndpoint([]))
        const dialog = await chooseKeyless(user)
        await fill(user, dialog, SETTINGS)
        await user.click(within(dialog).getByRole('radio', { name: /^Azure Government gateways/ }))
        expect(within(dialog).getByText(/No gateway is registered in this cloud yet/)).toBeVisible()
        await user.click(within(dialog).getByRole('button', { name: 'Register' }))

        await waitFor(() => expect(api.registerModelEndpoint).toHaveBeenCalledTimes(1))
        const sent = api.registerModelEndpoint.mock.calls[0][0]
        expect([sent.azureCloud, sent.anthropic.federation.gateways]).toEqual(['government', []])
      })

      it('shows how the endpoint signs in, and no key to check or replace', async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east])
        api.listModelEndpoints.mockResolvedValue([keylessEndpoint()])
        api.preflightModelEndpoint.mockResolvedValue(keylessEndpoint())

        renderPage()

        const details = await screen.findByRole('region', { name: 'Model endpoint details' })
        expect(within(details).getByText('Keyless sign-in to Anthropic')).toBeVisible()
        expect(within(details).getByRole('heading', { name: 'Signs in without a key' })).toBeVisible()
        expect(within(details).getByText('1 gateway check not proven')).toBeVisible()
        expect(await within(details).findByRole('checkbox', { name: 'East gateway' })).toBeChecked()
        expect(within(details).getByText('fdrl_01Fictional')).not.toBeVisible()
        await user.click(within(details).getByText('Sign-in settings'))
        expect(within(details).getByText('fdrl_01Fictional')).toBeVisible()
        // Reading Anthropic's model list takes a key too.
        for (const name of ['Check key', 'Check access', 'Replace API key', 'Model discovery']) {
          expect(within(details).queryByRole('button', { name })).not.toBeInTheDocument()
        }
        expect(screen.queryByText(/Model discovery shows what/)).not.toBeInTheDocument()
        expect(screen.getByText(/Model pools can't use them yet/)).toBeVisible()

        await user.click(within(details).getByRole('button', { name: 'Check configuration' }))
        expect(await screen.findByText(/^The saved settings are complete/)).toBeVisible()
        expect(screen.queryByText(/^Key check completed/)).not.toBeInTheDocument()
      })

      it('says the settings are complete once the sign-in is proven too', async () => {
        const user = userEvent.setup()
        const proven = keylessEndpoint([ticked], { access: access({ unprovenChecks: [] }) })
        api.listGateways.mockResolvedValue([east])
        api.listModelEndpoints.mockResolvedValue([proven])
        api.preflightModelEndpoint.mockResolvedValue(proven)

        renderPage()

        const details = await screen.findByRole('region', { name: 'Model endpoint details' })
        await user.click(within(details).getByRole('button', { name: 'Check configuration' }))
        expect(await screen.findByText(/^The saved settings are complete/)).toBeVisible()
        expect(screen.queryByText(/^(Key|Access) check completed/)).not.toBeInTheDocument()
      })

      it('warns on its page that requests leave Azure Government, tested or not', async () => {
        api.listGateways.mockResolvedValue([east])
        api.listModelEndpoints.mockResolvedValue([keylessEndpoint([], { azureCloud: 'government' })])

        renderPage()

        const details = await screen.findByRole('region', { name: 'Model endpoint details' })
        expect(within(details).getByText('Requests leave Azure Government for the Anthropic API')).toBeVisible()
        expect(within(details).getByText(/hasn’t been tested from an Azure Government gateway/)).toBeVisible()
        expect(within(details).queryByText(/Azure Government Key Vault/)).not.toBeInTheDocument()
      })

      it('asks for a new tick when a gateway’s identity changed, and saves it at once', async () => {
        const user = userEvent.setup()
        const replaced = { ...east, capabilities: { ...east.capabilities, principalId: NEW_IDENTITY } }
        const west = gatewayNamed('West gateway', IDENTITY)
        const other = { gatewayId: west.id, objectId: IDENTITY }
        const updated = keylessEndpoint([other, { gatewayId: east.id, objectId: NEW_IDENTITY }])
        api.listGateways.mockResolvedValue([replaced, west])
        api.listModelEndpoints.mockResolvedValueOnce([keylessEndpoint([ticked, other])])
          .mockResolvedValue([updated])
        api.updateModelEndpoint.mockResolvedValue(updated)

        renderPage()

        const box = await screen.findByRole('checkbox', { name: 'East gateway' })
        expect(box).not.toBeChecked()
        expect(box).toHaveAccessibleDescription(new RegExp(`${NEW_IDENTITY}.*Its identity changed`))
        await user.click(box)

        await waitFor(() =>
          expect(api.updateModelEndpoint).toHaveBeenCalledWith('endpoint_anthropic', {
            anthropic: { gateways: [other, { gatewayId: east.id, objectId: NEW_IDENTITY }] },
          }),
        )
        await waitFor(() => expect(screen.getByRole('checkbox', { name: 'East gateway' })).toBeChecked())
        expect(screen.queryByText(/Its identity changed/)).not.toBeInTheDocument()
      })

      it('says why MOSAIC refused a tick, and shows the list as it is', async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east])
        api.listModelEndpoints.mockResolvedValue([keylessEndpoint([])])
        api.updateModelEndpoint.mockRejectedValue(
          new TestApiError('East gateway’s identity has changed.', 409, {}),
        )

        renderPage()

        await user.click(await screen.findByRole('checkbox', { name: 'East gateway' }))
        expect(await screen.findByText('MOSAIC didn’t save this change')).toBeVisible()
        expect(screen.getByRole('checkbox', { name: 'East gateway' })).not.toBeChecked()
      })

      it('removes the endpoint without speaking of a key', async () => {
        const user = userEvent.setup()
        api.listGateways.mockResolvedValue([east])
        api.listModelEndpoints.mockResolvedValue([keylessEndpoint()])

        renderPage()

        const details = await screen.findByRole('region', { name: 'Model endpoint details' })
        await openRowMenu(user, details)
        await user.click(await screen.findByRole('menuitem', { name: 'Remove' }))
        const dialog = await screen.findByRole('alertdialog', { name: 'Remove Claude research?' })
        expect(dialog).toHaveTextContent('Nothing changes at Anthropic: your sign-in rule stays there')
        expect(dialog).not.toHaveTextContent(/\bkey\b/)
      })
    })
  })
})
