import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, Link, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import type { ModelClassSettings, ModelClassSettingsUpdate } from '../model-classes'
import { ModelClasses } from './ModelClasses'

const api = {
  getModelClasses: vi.fn(),
  updateModelClasses: vi.fn(),
  listModelApis: vi.fn(),
  listModelPools: vi.fn(),
  listPublications: vi.fn(),
  listGateways: vi.fn(),
}
vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

const MADE = '2026-12-01T09:30:00.123456Z'
const AGAIN = '2026-12-30T10:00:00.654321Z'
const record = (id: string, publicationId: string | null, createdAt = MADE) =>
  ({ id, displayName: id, gatewayId: 'gw', publicationId, aiKind: 'azureOpenAi', createdAt })
const publication = (id: string, displayName: string, deploymentName: string) =>
  ({ id, displayName, deploymentName, modelEndpointId: `endpoint-${id}`, provider: 'azureOpenAi', status: 'published', resources: [], lastAppliedAt: MADE })
const given = (id: string, classKey: string) =>
  ({ resource: { kind: 'modelApi' as const, id }, classKey, modelCreatedAt: MADE, setBy: 'someone', setAt: MADE })
const start: ModelClassSettings = {
  revision: 'r1',
  classes: [{ key: 'frontier', label: 'Frontier' }, { key: 'small', label: 'Small', description: 'Cheap and quick' }, { key: 'embedding', label: 'Embedding' }],
  assignments: [given('mini', 'small'), given('imported', 'frontier')],
}
const refused = (reason: string, details = {}) => new ApiError('Refused', 409, { details: { reason, ...details } })

let refresh: (key: string) => Promise<void>

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([
    { path: '/', element: <><Link to="/other">Leave</Link><ModelClasses /></> }, { path: '/other', element: <p>Elsewhere</p> },
  ])
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>)
  // What a refresh behind the page does, such as when its window gets focus again.
  refresh = (key) => act(() => client.refetchQueries({ queryKey: [key] }))
  return userEvent.setup()
}
const sent = () => api.updateModelClasses.mock.lastCall![0] as ModelClassSettingsUpdate
const choice = (name: string) => screen.getByRole('combobox', { name: `Class of ${name}` })
const names = () => within(screen.getByRole('table')).getAllByRole('combobox').map((item) => item.getAttribute('aria-label'))
const save = (user: ReturnType<typeof userEvent.setup>) => user.click(screen.getByRole('button', { name: 'Save classes' }))

describe('ModelClasses', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.getModelClasses.mockResolvedValue(start)
    api.updateModelClasses.mockImplementation(async (payload: ModelClassSettingsUpdate) => ({
      ...payload, revision: 'r2', assignments: payload.assignments.map((item) => ({ ...item, setBy: 'me', setAt: MADE })),
    }))
    api.listModelApis.mockResolvedValue([record('mini', 'p1'), record('gov', 'p2'), record('imported', null), record('big', 'p3')])
    api.listPublications.mockResolvedValue([
      publication('p1', 'GPT-4o mini', 'gpt-4o-mini'), publication('p2', 'GPT-4o mini (Government)', 'gpt-4o-mini'), publication('p3', 'GPT-4o', 'gpt-4o'),
    ])
    api.listModelPools.mockResolvedValue([{
      id: 'pool', displayName: 'Search pool', status: 'published', resources: [], lastAppliedAt: MADE, vendor: 'openAi',
      models: [{ id: 'embed', displayName: 'Embeddings', publicName: 'embeddings', modelName: 'text-embedding-3-large' }],
    }])
    api.listGateways.mockResolvedValue([{ id: 'gw', name: 'Contoso Gateway' }])
  })

  it('lists models with no class first, from publications, imports and pools', async () => {
    open()
    expect(await screen.findByRole('heading', { name: '3 of 5 models have no class' })).toBeVisible()
    expect(names()).toEqual([
      'Class of Embeddings in Search pool', 'Class of GPT-4o in Contoso Gateway', 'Class of GPT-4o mini (Government) in Contoso Gateway',
      'Class of GPT-4o mini in Contoso Gateway', 'Class of imported in Contoso Gateway',
    ])
    expect(screen.queryByRole('button', { name: 'Save classes' })).not.toBeInTheDocument()
  })

  it('uses every suggestion, then saves once and keeps every other class', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Use all 2 suggestions' }))
    expect(choice('GPT-4o mini (Government) in Contoso Gateway')).toHaveValue('small')
    expect(screen.getByText('2 models changed. Nothing is saved yet.')).toBeVisible()
    expect(api.updateModelClasses).not.toHaveBeenCalled()
    await save(user)
    expect(await screen.findByText('Saved.')).toBeVisible()
    expect(api.updateModelClasses).toHaveBeenCalledOnce()
    expect(sent()).toEqual({
      revision: 'r1',
      classes: start.classes,
      assignments: [
        { resource: { kind: 'modelApi', id: 'mini' }, classKey: 'small', modelCreatedAt: MADE },
        { resource: { kind: 'modelApi', id: 'imported' }, classKey: 'frontier', modelCreatedAt: MADE },
        { resource: { kind: 'poolModel', id: 'embed', scopeId: 'pool' }, classKey: 'embedding' },
        { resource: { kind: 'modelApi', id: 'gov' }, classKey: 'small', modelCreatedAt: MADE },
      ],
    })
    expect(screen.getByRole('heading', { name: '1 of 5 models has no class' })).toBeVisible()
  })

  it('takes a class off, and discards without saving', async () => {
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o mini in Contoso Gateway'), '')
    expect(screen.getByRole('heading', { name: '4 of 5 models have no class' })).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Discard' }))
    expect(choice('GPT-4o mini in Contoso Gateway')).toHaveValue('small')
    expect(api.updateModelClasses).not.toHaveBeenCalled()
  })

  it('shows only the models with no class', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Show only models with no class' }))
    expect(names()).toHaveLength(3)
    await user.click(screen.getByRole('button', { name: 'Show all models' }))
    expect(names()).toHaveLength(5)
  })

  it('keeps every choice when a save fails', async () => {
    api.updateModelClasses.mockRejectedValue(new ApiError('The service is busy.', 503))
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    await save(user)
    expect(await screen.findByText('The service is busy.')).toBeVisible()
    expect(choice('GPT-4o in Contoso Gateway')).toHaveValue('frontier')
    expect(screen.getByRole('button', { name: 'Save classes' })).toBeEnabled()
  })

  it('puts the changes on top of someone else’s save, and never over it without asking', async () => {
    api.updateModelClasses.mockRejectedValueOnce(refused('modelClassesChanged'))
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    api.getModelClasses.mockResolvedValue({ ...start, revision: 'r9', assignments: [given('mini', 'frontier'), given('imported', 'frontier')] })
    await save(user)
    expect(await screen.findByText(/The classes changed since you opened this page/)).toBeVisible()
    expect(choice('GPT-4o mini in Contoso Gateway')).toHaveValue('frontier')
    expect(choice('GPT-4o in Contoso Gateway')).toHaveValue('frontier')
    await save(user)
    await waitFor(() => expect(sent().revision).toBe('r9'))
    expect(sent().assignments.map((item) => [item.resource.id, item.classKey])).toEqual([['mini', 'frontier'], ['imported', 'frontier'], ['big', 'frontier']])
  })

  it('asks again for a model that was published again, and keeps the other choices', async () => {
    api.updateModelClasses.mockRejectedValueOnce(refused('modelReplaced', { resource: { kind: 'modelApi', id: 'big' } }))
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    await user.selectOptions(choice('Embeddings in Search pool'), 'embedding')
    api.listModelApis.mockResolvedValue([record('mini', 'p1'), record('gov', 'p2'), record('imported', null), record('big', 'p3', AGAIN)])
    await save(user)
    expect(await screen.findByText('GPT-4o was removed and published again since you opened this page.')).toBeVisible()
    await waitFor(() => expect(choice('GPT-4o in Contoso Gateway')).toHaveValue(''))
    expect(choice('Embeddings in Search pool')).toHaveValue('embedding')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'small')
    await save(user)
    await waitFor(() => expect(sent().assignments).toContainEqual({ resource: { kind: 'modelApi', id: 'big' }, classKey: 'small', modelCreatedAt: AGAIN }))
  })

  it('asks before leaving with changes that aren’t saved', async () => {
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    await user.click(screen.getByRole('link', { name: 'Leave' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    expect(screen.queryByText('Elsewhere')).not.toBeInTheDocument()
  })

  it('renames, adds and removes classes without touching unsaved choices', async () => {
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    await user.click(screen.getByRole('button', { name: 'Edit classes' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Classes' }))
    expect(dialog.getByRole('button', { name: 'Remove Small' })).toBeDisabled()
    await user.click(dialog.getByRole('button', { name: 'Remove Embedding' }))
    await user.clear(dialog.getByRole('textbox', { name: 'Name of class 1' }))
    expect(dialog.getByRole('button', { name: 'Save classes' })).toBeDisabled()
    await user.type(dialog.getByRole('textbox', { name: 'Name of class 1' }), 'Best')
    await user.click(dialog.getByRole('button', { name: 'Add a class' }))
    await user.type(dialog.getByRole('textbox', { name: 'Name of class 3' }), 'Long context')
    await user.click(dialog.getByRole('button', { name: 'Save classes' }))
    await waitFor(() => expect(api.updateModelClasses).toHaveBeenCalledOnce())
    expect(sent().classes).toEqual([
      { key: 'frontier', label: 'Best', description: null }, { key: 'small', label: 'Small', description: 'Cheap and quick' },
      { key: 'long-context', label: 'Long context', description: null },
    ])
    expect(sent().assignments.map((item) => item.resource.id)).toEqual(['mini', 'imported'])
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Classes' })).not.toBeInTheDocument())
    expect(choice('GPT-4o in Contoso Gateway')).toHaveValue('frontier')
    expect(screen.getByText('1 model changed. Nothing is saved yet.')).toBeVisible()
  })

  it('saves the editor against what it opened on, never over a save it didn’t show', async () => {
    const user = open()
    await screen.findByRole('table')
    await user.click(screen.getByRole('button', { name: 'Edit classes' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Classes' }))
    await user.type(dialog.getByRole('textbox', { name: 'Name of class 1' }), ' models')
    api.getModelClasses.mockResolvedValue({ ...start, revision: 'r9', classes: [...start.classes, { key: 'theirs', label: 'Theirs' }] })
    await refresh('model-classes')
    await user.click(dialog.getByRole('button', { name: 'Save classes' }))
    await waitFor(() => expect(api.updateModelClasses).toHaveBeenCalledOnce())
    expect(sent().revision).toBe('r1')
  })

  it('says which choices went because someone removed their class', async () => {
    api.updateModelClasses.mockRejectedValueOnce(refused('modelClassesChanged'))
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('Embeddings in Search pool'), 'embedding')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    api.getModelClasses.mockResolvedValue({ ...start, revision: 'r9', classes: start.classes.filter((item) => item.key !== 'embedding') })
    await save(user)
    expect(await screen.findByText(/The class you chose for Embeddings was removed, so choose another\. Your other changes are still here/)).toBeVisible()
    expect(choice('Embeddings in Search pool')).toHaveValue('')
    expect(choice('GPT-4o in Contoso Gateway')).toHaveValue('frontier')
  })

  it('doesn’t say the latest has a choice whose class was removed', async () => {
    api.updateModelClasses.mockRejectedValueOnce(refused('modelClassesChanged'))
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('Embeddings in Search pool'), 'embedding')
    api.getModelClasses.mockResolvedValue({ ...start, revision: 'r9', classes: start.classes.filter((item) => item.key !== 'embedding') })
    await save(user)
    expect(await screen.findByText(/The class you chose for Embeddings was removed/)).toBeVisible()
    expect(screen.queryByText(/already has what you chose/)).not.toBeInTheDocument()
  })

  it('says which choices went when a refresh finds the model replaced or gone', async () => {
    const user = open()
    await screen.findByRole('table')
    await user.selectOptions(choice('GPT-4o in Contoso Gateway'), 'frontier')
    await user.selectOptions(choice('GPT-4o mini (Government) in Contoso Gateway'), 'small')
    await user.selectOptions(choice('Embeddings in Search pool'), 'embedding')
    api.listModelApis.mockResolvedValue([record('mini', 'p1'), record('imported', null), record('big', 'p3', AGAIN)])
    await refresh('model-apis')
    expect(await screen.findByText(/Choose a class for GPT-4o again/)).toBeVisible()
    expect(screen.getByText(/Your choice for GPT-4o mini \(Government\) was dropped/)).toBeVisible()
    expect(choice('GPT-4o in Contoso Gateway')).toHaveValue('')
    expect(screen.getByText('1 model changed. Nothing is saved yet.')).toBeVisible()
  })

  it('keeps focus on the page when a suggestion’s button goes', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: /^Use it: Embedding for Embeddings/ }))
    expect(choice('Embeddings in Search pool')).toHaveFocus()
    await user.click(screen.getByRole('button', { name: 'Use the suggestion' }))
    expect(screen.getByRole('button', { name: 'Show only models with no class' })).toHaveFocus()
  })

  it('asks when Escape would drop what was typed in the editor, and closes at once when nothing was', async () => {
    const user = open()
    await user.click(await screen.findByRole('button', { name: 'Edit classes' }))
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Classes' })).not.toBeInTheDocument())
    await user.click(screen.getByRole('button', { name: 'Edit classes' }))
    await user.type(await screen.findByRole('textbox', { name: 'Name of class 1' }), ' tier')
    await user.keyboard('{Escape}')
    let question = await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })
    await user.click(within(question).getByRole('button', { name: 'Stay' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Discard unsaved changes?' })).not.toBeInTheDocument())
    expect(screen.getByRole('textbox', { name: 'Name of class 1' })).toHaveValue('Frontier tier')
    await user.click(screen.getByRole('textbox', { name: 'Name of class 1' }))
    await user.keyboard('{Escape}')
    question = await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })
    await user.click(within(question).getByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.updateModelClasses).not.toHaveBeenCalled()
  })

  it('asks before a reload throws away what was typed in the editor, until it’s closed', async () => {
    const reload = () => !window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
    const user = open()
    await screen.findByRole('table')
    await user.click(screen.getByRole('button', { name: 'Edit classes' }))
    const dialog = within(await screen.findByRole('dialog', { name: 'Classes' }))
    expect(reload()).toBe(false)
    await user.type(dialog.getByRole('textbox', { name: 'Name of class 1' }), '!')
    expect(reload()).toBe(true)
    await user.click(dialog.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(reload()).toBe(false))
  })

  it('says why a class a rule names can’t be removed, and starts over when the classes changed', async () => {
    const user = open()
    await screen.findByRole('table')
    const remove = async () => {
      await user.click(screen.getByRole('button', { name: 'Edit classes' }))
      const dialog = within(await screen.findByRole('dialog', { name: 'Classes' }))
      await user.click(dialog.getByRole('button', { name: 'Remove Embedding' }))
      await user.click(dialog.getByRole('button', { name: 'Save classes' }))
      return dialog
    }
    api.updateModelClasses.mockRejectedValueOnce(new ApiError('Cost centers’ rules still name it.', 409, { details: { reason: 'classInRules' } }))
    let dialog = await remove()
    expect(await dialog.findByText('Cost centers’ rules still name it.')).toBeVisible()
    await user.click(dialog.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Classes' })).not.toBeInTheDocument())
    api.updateModelClasses.mockRejectedValueOnce(refused('modelClassesChanged'))
    dialog = await remove()
    expect(await dialog.findByText(/changed since you opened this, so nothing was saved/)).toBeVisible()
    expect(dialog.getByRole('button', { name: 'Save classes' })).toBeDisabled()
  })
})
