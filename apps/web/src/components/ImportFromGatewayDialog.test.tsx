import { Button } from '@fluentui/react-components'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Gateway, ModelApiCandidateList } from '../types'
import { ImportFromGatewayDialog } from './ImportFromGatewayDialog'

const api = {
  listGateways: vi.fn(),
  listImportableApis: vi.fn(),
  importModelApis: vi.fn(),
  listEnvironmentFindings: vi.fn(),
}
vi.mock('../api', () => ({ useMosaicApi: () => api }))

const gateway: Gateway = {
  id: 'gateway_1',
  tenantId: 'tenant-test',
  name: 'Test gateway',
  provider: 'apim',
  azureResourceId:
    '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test' +
    '/providers/Microsoft.ApiManagement/service/apim-test',
  subscriptionId: '00000000-0000-0000-0000-000000000000',
  resourceGroup: 'rg-test',
  serviceName: 'apim-test',
  environment: 'development',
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
    gatewayUrl: 'https://apim-test.example.test',
    managementApiVersion: '2024-05-01',
    aiGatewayPolicies: 'available',
    mcpServers: 'available',
    identityObserved: true,
    notes: [],
  },
  inventory: {
    apis: 2,
    aiApis: 1,
    mcpServers: 0,
    operations: 2,
    products: 0,
    subscriptions: 0,
    users: 0,
    groups: 0,
    backends: 0,
    namedValues: 0,
    policyDocuments: 0,
    policyFragments: 0,
    recognizedFacets: 0,
    unrecognizedFacets: 0,
    mosaicManagedFacets: 0,
  },
  lastSyncedAt: '2026-09-01T12:05:00Z',
  lastSyncError: null,
  createdAt: '2026-09-01T11:00:00Z',
  updatedAt: '2026-09-01T12:05:00Z',
}

const importable: ModelApiCandidateList = {
  gatewayId: gateway.id,
  snapshotId: 'snapshot_1',
  lastSyncedAt: gateway.lastSyncedAt,
  candidates: [
    {
      apiName: 'chat-api',
      displayName: 'Chat completions',
      path: 'openai',
      serviceUrl: 'https://models.example.test/openai',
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
      serviceUrl: 'https://echo.example.test',
      aiKind: 'none',
      aiSignals: [],
      operationCount: 1,
      productNames: [],
      recommended: false,
      alreadyImported: false,
    },
  ],
}

const failure = 'The gateway changed since its last sync. Sync it, then import again.'

// A page that opens the dialog, as the models page does.
function renderDialog() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Page() {
    const [open, setOpen] = useState(true)
    return (
      <>
        <Button onClick={() => setOpen(true)}>Import from a gateway</Button>
        <ImportFromGatewayDialog
          kind="apis"
          open={open}
          initialGatewayId={gateway.id}
          onClose={() => setOpen(false)}
          onImported={() => {}}
        />
      </>
    )
  }
  return render(
    <QueryClientProvider client={queryClient}>
      <Page />
    </QueryClientProvider>,
  )
}

// The element that has focus, which has to be inside the open dialog: Fluent closes a dialog on Escape
// only when the key is pressed inside it. The dialog itself contains everything, so it doesn't count.
function focused() {
  const element = document.activeElement as HTMLElement
  const dialog = screen.getByRole('region', { name: 'Import model APIs from a gateway' })
  expect(element).not.toBe(document.body)
  expect(element).not.toBe(dialog)
  expect(dialog).toContainElement(element)
  return element
}

async function expectClosed() {
  // The page stays aria-hidden for a moment after a modal closes.
  await screen.findByRole('button', { name: 'Import from a gateway' })
  expect(screen.queryByRole('region', { name: 'Import model APIs from a gateway' })).not.toBeInTheDocument()
}

describe('ImportFromGatewayDialog', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.listGateways.mockResolvedValue([gateway])
    api.listImportableApis.mockResolvedValue(importable)
    api.importModelApis.mockResolvedValue([])
    api.listEnvironmentFindings.mockResolvedValue({
      items: [],
      limitations: [],
      generatedAt: '2026-09-01T12:00:00Z',
    })
  })

  it('keeps focus on Import while it works, without letting it be pressed again', async () => {
    const user = userEvent.setup()
    api.importModelApis.mockReturnValue(new Promise(() => {}))
    renderDialog()

    await user.click(await screen.findByRole('button', { name: 'Import 1' }))

    // A browser takes focus off a button that becomes disabled, so a busy button stays focusable instead.
    const importing = await screen.findByRole('button', { name: 'Importing...' })
    expect(importing).toHaveFocus()
    expect(importing).toHaveAttribute('aria-disabled', 'true')
    expect(importing).not.toBeDisabled()
    await user.click(importing)
    await user.keyboard('{Enter}')
    expect(api.importModelApis).toHaveBeenCalledExactlyOnceWith(gateway.id, ['chat-api'])
  })

  it('protects a pending import from leaving or discarding', async () => {
    const user = userEvent.setup()
    api.importModelApis.mockReturnValue(new Promise(() => {}))
    renderDialog()
    await user.click(await screen.findByRole('button', { name: 'Import 1' }))
    const importing = await screen.findByRole('button', { name: 'Importing...' })
    expect(focused()).toBe(importing)

    await user.click(screen.getByRole('button', { name: 'Back' }))
    const confirmation = await screen.findByRole('dialog', { name: 'Operation in progress' })
    expect(confirmation).toHaveTextContent('Wait for the current operation')
    expect(screen.queryByRole('button', { name: 'Discard changes' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Stay' }))
    expect(screen.getByRole('button', { name: 'Importing...' })).toHaveAttribute('aria-disabled', 'true')
  })

  it('moves focus to an import failure and returns with Back', async () => {
    const user = userEvent.setup()
    api.importModelApis.mockRejectedValue(new Error(failure))
    renderDialog()

    await user.click(await screen.findByRole('button', { name: 'Import 1' }))

    await waitFor(() => expect(focused()).toHaveTextContent(failure))
    expect(screen.getByRole('button', { name: 'Import 1' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Back' }))
    await expectClosed()
  })

  it('moves focus from a checkbox the administrator moved to, to the reason an import failed', async () => {
    const user = userEvent.setup()
    let refuse: (error: Error) => void = () => {}
    api.importModelApis.mockReturnValue(new Promise((_, reject) => { refuse = reject }))
    renderDialog()
    await user.click(await screen.findByRole('button', { name: 'Import 1' }))
    await screen.findByRole('button', { name: 'Importing...' })
    const echo = screen.getByRole('checkbox', { name: 'Import Echo' })
    await user.click(echo)
    expect(echo).toHaveFocus()

    refuse(new Error(failure))

    // The message bar doesn't announce itself, so the reason takes focus even from a field, to be read.
    await waitFor(() => expect(focused()).toHaveTextContent(failure))
    expect(echo).toBeChecked()
  })

  it('reopens with fresh error state and the workspace heading focused', async () => {
    const user = userEvent.setup()
    api.importModelApis.mockRejectedValue(new Error(failure))
    renderDialog()
    await user.click(await screen.findByRole('button', { name: 'Import 1' }))
    await waitFor(() => expect(focused()).toHaveTextContent(failure))
    await user.click(screen.getByRole('button', { name: 'Back' }))

    await user.click(await screen.findByRole('button', { name: 'Import from a gateway' }))

    await waitFor(() => expect(screen.getByRole('heading', { name: 'Import model APIs from a gateway' })).toHaveFocus())
    expect(screen.queryByText(failure)).not.toBeInTheDocument()
  })

  it('keeps focus on Clear once it leaves nothing to clear', async () => {
    const user = userEvent.setup()
    renderDialog()
    await screen.findByRole('button', { name: 'Import 1' })
    const clear = screen.getByRole('button', { name: 'Clear' })

    await user.click(clear)

    // A browser takes focus off a button that becomes disabled, so Clear stays focusable instead.
    expect(await screen.findByRole('button', { name: 'Import 0' })).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: 'Import Chat completions' })).not.toBeChecked()
    expect(clear).toHaveFocus()
    expect(clear).toHaveAttribute('aria-disabled', 'true')
    expect(clear).not.toBeDisabled()
    await user.click(clear)
    expect(screen.getByText('0 selected')).toBeVisible()

    await user.click(screen.getByRole('button', { name: 'Select all' }))
    expect(await screen.findByRole('button', { name: 'Import 2' })).toBeEnabled()
    expect(clear).not.toHaveAttribute('aria-disabled')

    await user.click(clear)
    expect(clear).toHaveFocus()
    await user.click(screen.getByRole('button', { name: 'Back' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Discard changes' }))
    await expectClosed()
  })
})
