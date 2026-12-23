import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import { newTag } from '../tags'
import type { CostCenter, TagDefinition, TagSettings, TagSettingsUpdate } from '../types'
import { PlaceTags } from './PlaceTags'
import { Tags } from './Tags'

const api = {
  getTags: vi.fn(),
  updateTags: vi.fn(),
  previewTag: vi.fn(),
  listModelApis: vi.fn(),
  listMcpServers: vi.fn(),
  listModelPools: vi.fn(),
}
vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

const centers = [{ id: 'insights', name: 'Customer Insights', code: 'CI-204' }, { id: 'support', name: 'Customer Support', code: 'CS-110' }] as CostCenter[]
const none: TagSettings = {
  revision: 'r1', enabled: true, personalClaimsAllowed: false, definitions: [], personalKeys: [], policyBytes: 0, policyLimitBytes: 32768, publications: [],
}
const department: TagDefinition = { ...newTag(), key: 'department', label: 'Department', claim: 'department' }
const program: TagDefinition = {
  ...newTag(), key: 'program', label: 'Program', source: 'static', everywhere: false, claim: null, uses: [{ costCenterId: 'insights', value: 'apollo' }],
}
const some: TagSettings = {
  ...none, definitions: [department, program], policyBytes: 1024,
  publications: [
    { kind: 'model', id: 'pub-chat', name: 'Chat', gatewayId: 'gw', appliedKeys: [], waitingKeys: ['department'] },
    { kind: 'pool', id: 'pool-1', name: 'Fast', gatewayId: 'gw', appliedKeys: ['department'], waitingKeys: [] },
  ],
}

function open(element = <Tags costCenters={centers} />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '/', element }])
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>)
  return userEvent.setup()
}
const saved = () => api.updateTags.mock.lastCall![0] as TagSettingsUpdate
const row = (name: string) => screen.getByRole('row', { name: new RegExp(`^${name}`) })

describe('Tags', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.getTags.mockResolvedValue(none)
    api.updateTags.mockImplementation(async (payload: TagSettingsUpdate) => ({ ...none, ...payload, revision: 'r2' }))
    api.previewTag.mockResolvedValue({ value: 'human-resources', personal: false })
    api.listModelApis.mockResolvedValue([
      { id: 'model-1', displayName: 'Chat', publicationId: 'pub-chat' }, { id: 'model-2', displayName: 'Imported model', publicationId: null },
    ])
    api.listMcpServers.mockResolvedValue([{ id: 'mcp-1', displayName: 'Docs Search', publicationId: 'pub-docs' }])
    api.listModelPools.mockResolvedValue([{ id: 'pool-1', displayName: 'Fast', models: [{ id: 'model-1', displayName: 'Claude' }] }])
  })

  it('adds a tag from the token on every call, showing what a value becomes', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Add a tag' }))
    const add = screen.getByRole('button', { name: 'Add tag' })
    expect(add).toBeDisabled()
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Department')
    await user.type(screen.getByRole('textbox', { name: 'Token claim' }), 'department')
    await user.type(screen.getByRole('textbox', { name: 'Try a value' }), 'Human Resources')
    expect(await screen.findByText('human-resources')).toBeVisible()
    await user.click(add)
    await waitFor(() => expect(api.updateTags).toHaveBeenCalledOnce())
    expect(saved()).toEqual({
      revision: 'r1', enabled: true, personalClaimsAllowed: false,
      definitions: [{ key: 'department', label: 'Department', source: 'claim', everywhere: true, uses: [], claim: 'department', fallback: 'unknown', maxLength: 40, values: [] }],
    })
    expect(await screen.findByText('Saved.')).toBeVisible()
  })

  it('sets a value on a cost center, a pool model and an MCP server', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Add a tag' }))
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Program')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Where the value comes from' }), 'static')
    expect(screen.queryByRole('textbox', { name: 'Token claim' })).not.toBeInTheDocument()
    for (const [group, place] of [[null, 'Customer Insights'], ['Models in pools', 'Claude in Fast'], ['MCP servers', 'Docs Search']] as const) {
      if (group) await user.click(screen.getByText(group))
      await user.click(screen.getByRole('checkbox', { name: place }))
      await user.type(screen.getByRole('textbox', { name: `Value for ${place}` }), 'Apollo')
    }
    await user.click(screen.getByRole('button', { name: 'Add tag' }))
    await waitFor(() => expect(api.updateTags).toHaveBeenCalledOnce())
    expect(saved().definitions[0]).toMatchObject({
      key: 'program', source: 'static', claim: null, everywhere: false,
      uses: [
        { costCenterId: 'insights', value: 'apollo' },
        { resource: { kind: 'poolModel', id: 'model-1', scopeId: 'pool-1' }, value: 'apollo' },
        { resource: { kind: 'mcpServer', id: 'mcp-1' }, value: 'apollo' },
      ],
    })
    expect(api.previewTag).not.toHaveBeenCalled()
  })

  it('offers a tag from the token only where MOSAIC writes the gateway policy', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Add a tag' }))
    await user.click(screen.getByRole('radio', { name: /^Chosen cost centers/ }))
    await user.click(screen.getByText('Models'))
    // Fluent draws its checkbox over a transparent input, so the open group is what shows it.
    expect(screen.getByRole('checkbox', { name: 'Chat' }).closest('details')).toHaveAttribute('open')
    expect(screen.queryByRole('checkbox', { name: 'Imported model' })).not.toBeInTheDocument()
  })

  it('explains a claim that can’t be used and never saves it', async () => {
    api.previewTag.mockRejectedValue(new ApiError("The claim oid can't be a tag: it decides access", 422))
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Add a tag' }))
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Who')
    await user.type(screen.getByRole('textbox', { name: 'Token claim' }), 'oid')
    expect(await screen.findByText(/can't be a tag/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Add tag' })).toBeDisabled()
  })

  it('asks before a claim that identifies a person is recorded', async () => {
    api.previewTag.mockResolvedValue({ value: 'unknown', personal: true })
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Add a tag' }))
    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Who')
    await user.type(screen.getByRole('textbox', { name: 'Token claim' }), 'upn')
    const allow = await screen.findByRole('checkbox', { name: /^Allow claims that identify a person/ })
    expect(screen.getByRole('button', { name: 'Add tag' })).toBeDisabled()
    await user.click(allow)
    await user.click(screen.getByRole('button', { name: 'Add tag' }))
    await waitFor(() => expect(saved().personalClaimsAllowed).toBe(true))
  })

  it('says which gateways still use the old tags and links to each review', async () => {
    api.getTags.mockResolvedValue(some)
    open()
    expect(await screen.findByText(/1 gateway policy still uses the old tags/)).toBeVisible()
    expect(screen.getByRole('link', { name: 'Chat' })).toHaveAttribute('href', '/models?tab=published&selected=pub-chat')
    expect(screen.queryByRole('link', { name: 'Fast' })).not.toBeInTheDocument()
    expect(within(row('Department')).getByText('Not applied yet')).toBeVisible()
    expect(within(row('Department')).getByText('Every call')).toBeVisible()
    expect(within(row('Program')).getByText('In reports')).toBeVisible()
    expect(within(row('Program')).getByText('Customer Insights')).toBeVisible()
  })

  it('turns recording off without losing the tags', async () => {
    api.getTags.mockResolvedValue(some)
    const user = open()
    await user.click(await screen.findByRole('switch', { name: 'Record tags on calls' }))
    await waitFor(() => expect(api.updateTags).toHaveBeenCalledOnce())
    expect(saved()).toMatchObject({ enabled: false, definitions: [department, program] })
  })

  it('edits one tag without renaming it in the logs, and asks before removing one', async () => {
    api.getTags.mockResolvedValue(some)
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Edit Department' }))
    const name = screen.getByRole('textbox', { name: 'Name' })
    await user.clear(name)
    await user.type(name, 'Business unit')
    await user.click(screen.getByRole('button', { name: 'Save tag' }))
    await waitFor(() => expect(saved().definitions[0]).toMatchObject({ key: 'department', label: 'Business unit' }))
    await user.click(await screen.findByRole('button', { name: 'Remove Program' }))
    expect(api.updateTags).toHaveBeenCalledOnce()
    await user.click(screen.getByRole('button', { name: 'Remove tag' }))
    await waitFor(() => expect(saved().definitions.map((tag) => tag.key)).toEqual(['department']))
  })

  it('refuses a name another tag has, whatever its case, but keeps a tag its own', async () => {
    api.getTags.mockResolvedValue(some)
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Edit Department' }))
    const name = screen.getByRole('textbox', { name: 'Name' })
    const save = screen.getByRole('button', { name: 'Save tag' })
    expect(save).toBeEnabled()
    await user.clear(name)
    await user.type(name, 'PROGRAM')
    expect(screen.getByText('Another tag is already named Program. Choose a different name.')).toBeVisible()
    expect(name).toBeInvalid()
    expect(save).toBeDisabled()
    await user.type(name, 's')
    expect(screen.queryByText(/already named/)).not.toBeInTheDocument()
    expect(save).toBeEnabled()
  })

  it('offers to reload when someone else changed the tags', async () => {
    api.getTags.mockResolvedValue(some)
    api.updateTags.mockRejectedValue(new ApiError('The tags changed since you opened them.', 409, { details: { reason: 'tagsChanged' } }))
    const user = open()
    await user.click(await screen.findByRole('switch', { name: 'Record tags on calls' }))
    await user.click(await screen.findByRole('button', { name: 'Reload tags' }))
    await waitFor(() => expect(api.getTags).toHaveBeenCalledTimes(2))
  })
})

describe('PlaceTags', () => {
  beforeEach(() => { vi.resetAllMocks(); api.getTags.mockResolvedValue(some) })

  it('shows a place’s tags and where to manage them', async () => {
    open(<PlaceTags place={{ costCenterId: 'insights' }} />)
    expect(await screen.findByText('apollo')).toBeVisible()
    expect(screen.getByText('from the sign-in token')).toBeVisible()
    expect(screen.getByRole('link', { name: 'Manage tags' })).toHaveAttribute('href', '/cost-centers?tab=tags')
  })

  it('leaves out tags from the token where nothing reads one', async () => {
    open(<PlaceTags place={{ resource: { kind: 'mcpServer', id: 'imported' } }} governed={false} />)
    expect(await screen.findByText(/^None/)).toBeVisible()
  })
})
