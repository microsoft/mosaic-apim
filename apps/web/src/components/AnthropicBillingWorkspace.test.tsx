import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import type { AnthropicBillingConnectionView } from '../types'
import { AnthropicBillingWorkspace } from './AnthropicBillingWorkspace'

const ORGANIZATION = '3f7c1a52-9d40-4e1b-8c26-51a0b7e2d914'
const OBJECT_ID = '6f1d2c3a-0b4e-4c8d-9a7e-2b5c1d0e9f31'
const SIGN_IN = {
  organizationId: ORGANIZATION,
  ruleId: 'fdrl_01FictionalBilling',
  workspaceId: 'wrkspc_01Fictional',
  entraAudience: 'api://8b1f6f0e-3c55-4a0d-9b6e-0a4f7a1c2d3e',
}
const saved: AnthropicBillingConnectionView = {
  id: 'billconn_claude',
  name: 'Contoso Claude billing',
  pricingCloud: 'anthropic',
  pricingCloudLabel: 'Anthropic',
  signIn: SIGN_IN,
  schedule: { enabled: true, dayOfMonth: 9, timeUtc: '05:30', timeZone: 'Europe/Berlin', lastError: 'Old error' },
  status: 'ready',
  revision: 2,
  createdAt: '2026-12-08T04:00:00Z',
  updatedAt: '2026-12-08T04:00:00Z',
  version: 'etag-2',
}

const api = {
  getDirectoryStatus: vi.fn(),
  getAnthropicBillingConnection: vi.fn(),
  createAnthropicBillingConnection: vi.fn(),
  updateAnthropicBillingConnection: vi.fn(),
}

vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

function open(props: Partial<Parameters<typeof AnthropicBillingWorkspace>[0]> = {}) {
  const onClose = vi.fn()
  const onUpload = vi.fn()
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <AnthropicBillingWorkspace connection={null} notice={null} onClose={onClose} onUpload={onUpload} {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { onClose, onUpload, user: userEvent.setup() }
}

type User = ReturnType<typeof userEvent.setup>
const box = (name: RegExp) => screen.getByRole('textbox', { name })
const fetchThem = () => screen.getByRole('radio', { name: 'MOSAIC fetches them' })

async function replace(user: User, field: HTMLElement, text: string) {
  await user.clear(field)
  await user.click(field)
  await user.paste(text)
}

async function fillIds(user: User) {
  await replace(user, box(/Connection name/), ' Contoso Claude billing ')
  await replace(user, box(/Anthropic organization ID/), ORGANIZATION)
  await replace(user, box(/Workspace ID/), SIGN_IN.workspaceId)
  await replace(user, box(/Billing rule ID/), SIGN_IN.ruleId)
  await replace(user, box(/application ID URI/), SIGN_IN.entraAudience)
}

describe('AnthropicBillingWorkspace', { timeout: 15000 }, () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getDirectoryStatus.mockResolvedValue({ apiIdentity: { objectId: OBJECT_ID }, permissions: [] })
    api.createAnthropicBillingConnection.mockResolvedValue(saved)
    api.updateAnthropicBillingConnection.mockResolvedValue(saved)
  })

  it('says what each way means before either is chosen, and offers nothing to save', () => {
    open()
    expect(fetchThem()).not.toBeChecked()
    expect(screen.getByRole('radio', { name: 'You export a file and upload it' })).not.toBeChecked()
    const table = within(screen.getByRole('table', { name: 'The two ways compared' }))
    expect(table.getByText(/can manage the whole organization/)).toBeVisible()
    expect(table.getByText(/could manage the organization until you archive the rule/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Create connection' })).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(api.getDirectoryStatus).not.toHaveBeenCalled()
  })

  it('leads to the upload without asking for anything', async () => {
    const { user, onUpload } = open()
    await user.click(screen.getByRole('radio', { name: 'You export a file and upload it' }))
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create connection' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Import billing file' }))
    expect(onUpload).toHaveBeenCalledOnce()
  })

  it('asks before the upload drops what was filled in', async () => {
    const { user, onUpload } = open()
    await user.click(fetchThem())
    await fillIds(user)
    await user.click(screen.getByRole('radio', { name: 'You export a file and upload it' }))
    await user.click(screen.getByRole('button', { name: 'Import billing file' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' }))
    expect(onUpload).not.toHaveBeenCalled()
    await user.click(dialog.getByRole('button', { name: 'Stay' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(onUpload).not.toHaveBeenCalled()
    await user.click(fetchThem())
    expect(box(/Billing rule ID/)).toHaveValue(SIGN_IN.ruleId)

    await user.click(screen.getByRole('radio', { name: 'You export a file and upload it' }))
    await user.click(screen.getByRole('button', { name: 'Import billing file' }))
    await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(onUpload).toHaveBeenCalledOnce())
  })

  it('doesn’t go to the upload while a connection is being created', async () => {
    let finish = (_: AnthropicBillingConnectionView) => {}
    api.createAnthropicBillingConnection.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const { user, onClose, onUpload } = open()
    await user.click(fetchThem())
    await fillIds(user)
    await user.click(screen.getByRole('button', { name: 'Create connection' }))
    await user.click(screen.getByRole('radio', { name: 'You export a file and upload it' }))
    await user.click(screen.getByRole('button', { name: 'Import billing file' }))
    expect(await screen.findByRole('dialog', { name: 'Operation in progress' })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Discard changes' })).not.toBeInTheDocument()
    finish(saved)
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
    expect(onUpload).not.toHaveBeenCalled()
  })

  it('says what each field needs instead of saving something incomplete', async () => {
    const { user } = open({ initialName: 'Typed before' })
    await user.click(fetchThem())
    expect(box(/Connection name/)).toHaveValue('Typed before')
    expect(screen.queryByText('Enter the rule ID. It starts with fdrl_.')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Create connection' }))
    expect(await screen.findByText('Enter the rule ID. It starts with fdrl_.')).toBeVisible()
    expect(screen.getByText('Enter the workspace ID. It starts with wrkspc_.')).toBeVisible()
    expect(screen.getByText('Enter the application ID URI. It starts with api://.')).toBeVisible()
    expect(api.createAnthropicBillingConnection).not.toHaveBeenCalled()
  })

  it('creates a connection that fetches only when asked, unless the schedule is ticked', async () => {
    const { user, onClose } = open()
    await user.click(fetchThem())
    await fillIds(user)
    expect(screen.getByRole('checkbox', { name: 'Fetch last month’s figures every month' })).not.toBeChecked()
    await user.click(screen.getByRole('button', { name: 'Create connection' }))
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce())
    expect(api.createAnthropicBillingConnection).toHaveBeenCalledExactlyOnceWith({
      name: 'Contoso Claude billing', signIn: SIGN_IN, schedule: { enabled: false },
    })
  })

  it('suggests day 8 for the schedule and refuses a day that some months don’t have', async () => {
    const { user } = open()
    await user.click(fetchThem())
    await fillIds(user)
    await user.click(screen.getByRole('checkbox', { name: 'Fetch last month’s figures every month' }))
    const day = screen.getByRole('spinbutton', { name: /Day of month/ })
    expect(day).toHaveValue(8)
    await replace(user, day, '31')
    await user.click(screen.getByRole('button', { name: 'Create connection' }))
    expect(await screen.findByText('Enter a day from 1 to 28.')).toBeVisible()
    expect(api.createAnthropicBillingConnection).not.toHaveBeenCalled()
    await replace(user, day, '10')
    await user.click(screen.getByRole('button', { name: 'Create connection' }))
    await waitFor(() => expect(api.createAnthropicBillingConnection).toHaveBeenCalledWith(expect.objectContaining({
      schedule: { enabled: true, dayOfMonth: 10, timeUtc: '04:00', timeZone: 'UTC' },
    })))
  })

  it('gives the object ID that the rule needs, or says where to find it', async () => {
    const { user } = open()
    await user.click(fetchThem())
    await user.click(screen.getByText('How to set this up in the Claude Console'))
    expect(await screen.findByText(OBJECT_ID)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Copy object ID' })).toBeVisible()
  })

  it.each([
    ['the API doesn’t know it', () => api.getDirectoryStatus.mockResolvedValue({ apiIdentity: null, permissions: [] })],
    ['it can’t be read', () => api.getDirectoryStatus.mockRejectedValue(new Error('No answer'))],
  ])('says where to find the object ID when %s', async (_, answer) => {
    answer()
    const { user } = open()
    await user.click(fetchThem())
    await user.click(screen.getByText('How to set this up in the Claude Console'))
    expect(await screen.findByText(/couldn’t read the object ID of its API’s identity/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Copy object ID' })).not.toBeInTheDocument()
  })

  it('shows what the API says about Azure Government before a way is chosen, and only then', async () => {
    const { user } = open({ notice: 'MOSAIC’s API runs in Azure Government, and Anthropic doesn’t.' })
    expect(screen.getByText('MOSAIC’s API runs in Azure Government, and Anthropic doesn’t.')).toBeVisible()
    await user.click(fetchThem())
    await user.click(screen.getByText('How to set this up in the Claude Console'))
    expect(screen.getByText('https://login.microsoftonline.us/<tenant ID>/v2.0')).toBeVisible()
  })

  it('says nothing about Azure Government when the API doesn’t', async () => {
    const { user } = open()
    await user.click(fetchThem())
    expect(screen.queryByText(/Azure Government/)).not.toBeInTheDocument()
  })

  it('opens a saved connection without the choice, and keeps its organization and workspace', () => {
    open({ connection: saved })
    expect(screen.getByRole('heading', { name: 'Edit Contoso Claude billing' })).toBeVisible()
    expect(screen.queryByRole('radio')).not.toBeInTheDocument()
    expect(screen.getByText(ORGANIZATION)).toBeVisible()
    expect(screen.getByText(SIGN_IN.workspaceId)).toBeVisible()
    expect(screen.queryByRole('textbox', { name: /organization ID|Workspace ID/ })).not.toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: /Day of month/ })).toHaveValue(9)
    expect(box(/^Time zone/)).toHaveValue('Europe/Berlin')
  })

  it('leaves the sign-in out of a rename, and sends all of it when the rule changes', async () => {
    const { user } = open({ connection: saved })
    await replace(user, box(/Connection name/), 'Claude, production')
    await user.click(screen.getByRole('button', { name: 'Save connection' }))
    const schedule = { enabled: true, dayOfMonth: 9, timeUtc: '05:30', timeZone: 'Europe/Berlin' }
    await waitFor(() => expect(api.updateAnthropicBillingConnection).toHaveBeenLastCalledWith('billconn_claude', {
      name: 'Claude, production', schedule, version: 'etag-2',
    }))
    await replace(user, box(/Billing rule ID/), 'fdrl_01Another')
    await user.click(screen.getByRole('button', { name: 'Save connection' }))
    await waitFor(() => expect(api.updateAnthropicBillingConnection).toHaveBeenLastCalledWith('billconn_claude', {
      name: 'Claude, production', schedule, version: 'etag-2', signIn: { ...SIGN_IN, ruleId: 'fdrl_01Another' },
    }))
  })

  it('loads the latest settings after someone else changed them', async () => {
    api.updateAnthropicBillingConnection.mockRejectedValueOnce(new ApiError('It changed since you opened it.', 409))
    api.getAnthropicBillingConnection.mockResolvedValue({ ...saved, name: 'Renamed by someone', version: 'etag-3' })
    const { user } = open({ connection: saved })
    await user.click(screen.getByRole('button', { name: 'Save connection' }))
    expect(await screen.findByText('It changed since you opened it.')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Reload latest connection' }))
    await waitFor(() => expect(box(/Connection name/)).toHaveValue('Renamed by someone'))
    await user.click(screen.getByRole('button', { name: 'Save connection' }))
    await waitFor(() => expect(api.updateAnthropicBillingConnection).toHaveBeenLastCalledWith(
      'billconn_claude', expect.objectContaining({ version: 'etag-3' }),
    ))
  })

  it('says so when the latest version can’t be loaded, and keeps what was typed', async () => {
    api.updateAnthropicBillingConnection.mockRejectedValueOnce(new ApiError('It changed since you opened it.', 409, {}))
    api.getAnthropicBillingConnection.mockRejectedValueOnce(new ApiError('Billing connection was not found', 404, {}))
    const { user } = open({ connection: saved })
    await replace(user, box(/Connection name/), 'My new name')
    await user.click(screen.getByRole('button', { name: 'Save connection' }))
    await user.click(await screen.findByRole('button', { name: 'Reload latest connection' }))
    expect(await screen.findByText('Billing connection was not found')).toBeVisible()
    expect(box(/Connection name/)).toHaveValue('My new name')
  })

  it('doesn’t offer to reload when the rule is a gateway’s, because that changes nothing', async () => {
    api.updateAnthropicBillingConnection.mockRejectedValueOnce(
      new ApiError('The gateways of the endpoint Contoso Claude sign in with this rule.', 409, { details: { reason: 'ruleInUse' } }),
    )
    const { user } = open({ connection: saved })
    await replace(user, box(/Billing rule ID/), 'fdrl_01Gateways')
    await user.click(screen.getByRole('button', { name: 'Save connection' }))
    expect(await screen.findByText(/sign in with this rule/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Reload latest connection' })).not.toBeInTheDocument()
    expect(box(/Billing rule ID/)).toHaveValue('fdrl_01Gateways')
  })
})
