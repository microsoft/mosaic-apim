import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api'
import type {
  PublicCatalogDraft, PublicCatalogPreview, PublicCatalogSignature, PublicCatalogStatus, PublicCatalogUpdates,
} from '../types'
import { PricingCatalogWorkspace } from './PricingCatalogWorkspace'

const api = vi.hoisted(() => ({
  getPublicCatalog: vi.fn(),
  getPublicCatalogTemplate: vi.fn(),
  importPublicCatalog: vi.fn(),
  refreshPublicCatalog: vi.fn(),
  getPublicCatalogDraft: vi.fn(),
  previewPublicCatalog: vi.fn(),
  activatePublicCatalog: vi.fn(),
  recoverPublicCatalog: vi.fn(),
  setPublicCatalogOnline: vi.fn(),
  checkPublicCatalogUpdates: vi.fn(),
}))
vi.mock('../api', async (original) => ({ ...await original<object>(), useMosaicApi: () => api }))

const today = () => new Date().toISOString().slice(0, 10)
const signature: PublicCatalogSignature = {
  revision: 2, publishedAt: '2026-11-16T09:00:00Z', minimumAppVersion: '0.4.0', sourceCommit: 'a'.repeat(40),
  keyId: 'mosaic-prices-0123456789abcdef', sha256: 'b'.repeat(64),
}
const draft: PublicCatalogDraft = {
  id: 'draft-file', version: 'draft-etag', baseRevision: 'current-revision',
  method: 'supplied', status: 'readyForReview', error: null, acquiredAt: '2026-11-17T12:00:00Z',
  activationId: null, signature: null, newerRevision: null, definitions: 1, prices: 1, missingPrices: [],
  mappings: [{
    cloud: 'government', publisher: 'ExampleAI', model: 'example-chat', deploymentType: 'Standard', kind: 'tokens',
    meters: { product: 'Example product', input: 'Example input', output: 'Example output' },
  }],
  sources: [{
    id: 'sample', title: 'Fictional Government price evidence', url: 'https://example.invalid/gov',
    retrievedOn: '2026-11-15', method: 'supplied', acquiredAt: '2026-11-17T12:00:00Z', ageDays: 2,
  }],
  evidence: [{
    sourceId: 'sample', cloud: 'government', priceIds: ['sample-price'],
    excerpt: 'Fictional Government input USD 3 and output USD 12 per million tokens.',
  }],
}
const signedDraft: PublicCatalogDraft = { ...draft, id: 'draft-signed', signature }
const change = (id: string, kind: 'added' | 'changed' | 'unchanged' = 'changed'): PublicCatalogPreview['changes'][number] => ({
  price: {
    id, cloud: 'government', model: `example-${id}`, deploymentType: 'Standard', regions: ['usgovvirginia'],
    inputPerMillion: 3, outputPerMillion: 12, effectiveFrom: '2026-01-01', sourceIds: ['sample'],
  },
  previous: null, previousLabel: 'No public rate', change: kind, effectiveFrom: '2026-01-02',
})
const preview: PublicCatalogPreview = {
  draft, baseRevision: 'current-revision', previewDigest: 'a'.repeat(64), effectiveFrom: '2026-11-17',
  totalChanges: 2, added: 0, changed: 1, unchanged: 1, retained: 20, protectedManual: 2, protectedBilling: 4,
  backdated: false, sourceDatesPrecedeActivation: true, nextOffset: null, totalGaps: 1,
  coverage: [
    { cloud: 'commercial', deployments: 2, pricedBefore: 2, pricedAfter: 2 },
    { cloud: 'government', deployments: 2, pricedBefore: 0, pricedAfter: 1 },
  ],
  gaps: [{
    key: 'missing', cloud: 'government', model: 'example-unpriced', region: 'usgovvirginia',
    deploymentType: 'Standard', reason: 'noPrice', message: 'No matching Government public price.',
  }],
  changes: [change('chat'), change('same', 'unchanged')],
}
const updates: PublicCatalogUpdates = {
  supported: true, onlineEnabled: false, address: 'https://example.invalid/latest.json', appVersion: '0.4.0',
  lastCheckedAt: null, state: 'notChecked', message: null, release: null, draftId: null,
}
const available: PublicCatalogUpdates = {
  ...updates, onlineEnabled: true, state: 'available', release: signature, draftId: signedDraft.id,
  lastCheckedAt: '2026-11-17T12:00:00Z',
}
const status: PublicCatalogStatus = {
  revision: 'current-revision', activeSignature: null, updates, seedLastUpdated: '2026-09-30',
  sources: draft.sources, definitions: 1, mappings: draft.mappings, deployments: 4, pricedDeployments: 2,
  drafts: [draft], nextOffset: null,
  history: [
    { id: 'current-revision', draftId: 'newer-draft', previousRevision: 'prior-revision', effectiveFrom: '2026-10-05', createdAt: '2026-10-05T12:00:00Z', recordedBy: 'demo-admin', note: 'October prices', backdated: false },
    { id: 'prior-revision', draftId: 'old-draft', previousRevision: null, effectiveFrom: '2026-09-30', createdAt: '2026-09-30T12:00:00Z', recordedBy: 'demo-admin', note: 'September prices', backdated: false },
  ],
}

const onShowUnpriced = vi.fn()
function renderWorkspace(
  initialDraft: string | null = null, initialStage: 'validate' | 'review' = 'validate',
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } }),
) {
  function Harness() {
    const [id, setId] = useState(initialDraft)
    const [stage, setStage] = useState(initialStage)
    return <PricingCatalogWorkspace draftId={id} stage={stage} onShowUnpriced={onShowUnpriced}
      onSelectDraft={(next, nextStage) => { setId(next); setStage(nextStage ?? 'validate') }} />
  }
  return render(<MemoryRouter><QueryClientProvider client={client}><Harness /></QueryClientProvider></MemoryRouter>)
}
const withUpdates = (next: PublicCatalogUpdates) => api.getPublicCatalog.mockResolvedValue({ ...status, updates: next })
const useThem = () => screen.getByRole('button', { name: 'Use these prices' })

async function openUpdate(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Update prices' }))
  return screen.findByRole('dialog', { name: 'Update prices' })
}
async function fill(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText(/Note for the history/), 'Reviewed')
  await user.click(screen.getByRole('checkbox', { name: /I checked the changes/ }))
}
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((success, failure) => { resolve = success; reject = failure })
  return { promise, resolve, reject }
}
const priceFile = (content = '{"format":"mosaicPublicCatalog"}', name = 'prices.json') =>
  new File([content], name, { type: 'application/json' })

beforeEach(() => {
  vi.clearAllMocks()
  api.getPublicCatalog.mockResolvedValue(status)
  api.getPublicCatalogDraft.mockImplementation(async (id: string) => id === signedDraft.id ? signedDraft : { ...draft, id })
  api.getPublicCatalogTemplate.mockResolvedValue({ schema: {}, example: { format: 'mosaicPublicCatalog' } })
  api.importPublicCatalog.mockResolvedValue(draft)
  api.refreshPublicCatalog.mockResolvedValue({ ...draft, id: 'draft-azure', method: 'retail' })
  api.recoverPublicCatalog.mockResolvedValue({ ...draft, id: 'draft-again', method: 'recovery' })
  api.previewPublicCatalog.mockImplementation(async (_id: string, effectiveFrom: string) => ({
    ...preview, effectiveFrom, backdated: effectiveFrom < today(),
  }))
  api.activatePublicCatalog.mockResolvedValue({ id: 'new-activation', draftId: draft.id, note: 'Reviewed', effectiveFrom: today() })
  api.setPublicCatalogOnline.mockImplementation(async (onlineEnabled: boolean) => ({ ...updates, onlineEnabled }))
  api.checkPublicCatalogUpdates.mockResolvedValue(available)
})

describe('Public catalog page', () => {
  it('shows what is in use and leads to deployments without a price', async () => {
    const user = userEvent.setup()
    renderWorkspace()
    expect(await screen.findByText('Prices your administrators reviewed, since Oct 5, 2026')).toBeVisible()
    expect(screen.getByText('2 of 4')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'See the rest' }))
    expect(onShowUnpriced).toHaveBeenCalledOnce()
    await user.click(screen.getByRole('button', { name: 'Show' }))
    expect(screen.getByRole('link', { name: 'Fictional Government price evidence' })).toBeVisible()
  })

  it('keeps online checks off until an administrator turns them on, and then checks only when asked', async () => {
    const user = userEvent.setup()
    renderWorkspace()
    expect(await screen.findByText('Online checks are off.')).toBeVisible()
    expect(screen.getByText(updates.address)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Check now' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('switch', { name: 'Check for new prices online' }))
    expect(api.setPublicCatalogOnline).toHaveBeenCalledWith(true)
    const check = await screen.findByRole('button', { name: 'Check now' })
    expect(api.checkPublicCatalogUpdates).not.toHaveBeenCalled()
    withUpdates(available)
    await user.click(check)
    expect(await screen.findByText('Version 2 is ready to review')).toBeVisible()
    expect(screen.getByText('Signed by MOSAIC')).toBeVisible()
    expect(api.checkPublicCatalogUpdates).toHaveBeenCalledOnce()
    expect(api.activatePublicCatalog).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Review' }))
    expect(await screen.findByRole('dialog', { name: 'MOSAIC prices, version 2' })).toBeVisible()
  })

  it('says why a check failed, or was refused, without hiding the prices', async () => {
    const user = userEvent.setup()
    withUpdates({ ...updates, onlineEnabled: true, state: 'failed', message: 'The signature doesn’t match.' })
    api.checkPublicCatalogUpdates.mockRejectedValue(new ApiError('Try again in a minute.', 429))
    renderWorkspace()
    expect(await screen.findByText(/The signature doesn’t match\. Your prices haven’t changed/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Check now' }))
    expect(await screen.findByText('Try again in a minute.')).toBeVisible()
    expect(screen.getByText('2 of 4')).toBeVisible()
  })

  it('asks for an upgrade when only a newer MOSAIC can use the prices', async () => {
    withUpdates({
      ...updates, onlineEnabled: true, state: 'needsUpgrade', message: 'Needs MOSAIC 0.9.0 or later. This is 0.4.0.',
      release: { ...signature, revision: 7, minimumAppVersion: '0.9.0' },
    })
    renderWorkspace()
    expect(await screen.findByText('Version 7 needs a newer MOSAIC')).toBeVisible()
    expect(screen.getByText('Needs MOSAIC 0.9.0 or later. This is 0.4.0.')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Review' })).not.toBeInTheDocument()
  })

  it('offers files, but no online check, in a release that ships no key', async () => {
    const user = userEvent.setup()
    withUpdates({ ...updates, supported: false })
    renderWorkspace()
    expect(await screen.findByRole('switch', { name: 'Check for new prices online' })).toBeDisabled()
    const dialog = await openUpdate(user)
    expect(within(dialog).getByRole('radio', { name: /From MOSAIC/ })).toBeDisabled()
    expect(within(dialog).getByRole('radio', { name: /From a file/ })).toBeChecked()
  })

  it('reviews earlier prices again instead of switching back to them at once', async () => {
    const user = userEvent.setup()
    renderWorkspace()
    await user.click(await screen.findByRole('button', { name: 'History' }))
    const history = screen.getByRole('table', { name: 'Prices used' })
    expect(within(history).getByText('In use')).toBeVisible()
    await user.click(within(history).getByRole('button', { name: 'Use again' }))
    expect(api.recoverPublicCatalog).toHaveBeenCalledWith('prior-revision')
    api.getPublicCatalogDraft.mockResolvedValue({ ...draft, id: 'draft-again', method: 'recovery' })
    expect(await screen.findByRole('dialog')).toBeVisible()
    expect(api.activatePublicCatalog).not.toHaveBeenCalled()
  })

  it('pages through a long history without losing what is in use', async () => {
    const user = userEvent.setup()
    api.getPublicCatalog.mockImplementation(async (offset: number) => offset === 0
      ? { ...status, nextOffset: 100 }
      : { ...status, drafts: [], history: [{ ...status.history[1], id: 'oldest', note: 'First prices' }] })
    renderWorkspace()
    await user.click(await screen.findByRole('button', { name: 'History' }))
    await user.click(screen.getByRole('button', { name: 'Next page' }))
    expect(await screen.findByText('First prices')).toBeVisible()
    expect(screen.getByText('Prices your administrators reviewed, since Oct 5, 2026')).toBeVisible()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled())
    await user.click(screen.getByRole('button', { name: 'Previous page' }))
    expect(within(await screen.findByRole('table', { name: 'Prices used' })).getByText('September prices')).toBeVisible()
  })

  it('lets someone return to prices they imported and left', async () => {
    const user = userEvent.setup()
    renderWorkspace()
    await user.click(await screen.findByRole('button', { name: 'History' }))
    await user.click(screen.getByText('Imports and checks (1)'))
    const imports = screen.getByRole('table', { name: 'Imports and checks' })
    expect(within(imports).getByText('File, not signed by MOSAIC')).toBeVisible()
    await user.click(within(imports).getByRole('button', { name: 'Review' }))
    expect(await screen.findByRole('dialog', { name: 'Prices from a file' })).toBeVisible()
  })
})

describe('Update prices', () => {
  it('goes from an online check to the changes, a start date, and only then a save', async () => {
    const user = userEvent.setup()
    withUpdates({ ...updates, onlineEnabled: true })
    renderWorkspace()
    const dialog = await openUpdate(user)
    expect(within(dialog).getByRole('radio', { name: /From MOSAIC/ })).toBeChecked()
    await user.click(within(dialog).getByRole('button', { name: 'Check for new prices' }))
    expect(await screen.findByRole('dialog', { name: 'MOSAIC prices, version 2' })).toBeVisible()
    expect(within(screen.getByRole('dialog')).getByText('Signed by MOSAIC')).toBeVisible()
    const changes = await screen.findByRole('table', { name: 'Price changes' })
    expect(within(changes).getByText('example-chat')).toBeVisible()
    expect(within(changes).getByText(/US Gov Virginia/)).toBeVisible()
    expect(within(changes).queryByText('example-same')).not.toBeInTheDocument()
    expect(screen.getByText('1 other price is the same as now.')).toBeVisible()
    expect(screen.getByText('1 deployment would still have no price')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Next' }))
    expect(useThem()).toBeDisabled()
    await fill(user)
    await user.click(useThem())
    expect(await screen.findByRole('dialog', { name: 'New prices are in use' })).toBeVisible()
    expect(api.activatePublicCatalog).toHaveBeenCalledExactlyOnceWith(signedDraft.id, {
      draftVersion: 'draft-etag', baseRevision: 'current-revision', previewDigest: 'a'.repeat(64), effectiveFrom: today(),
      note: 'Reviewed', acknowledgeSourceAndGaps: true, acknowledgeBackdateImpact: false,
    })
    await waitFor(() => expect(screen.getByRole('status', { name: 'Price update result' })).toHaveFocus())
    await user.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('says so when there is nothing newer', async () => {
    const user = userEvent.setup()
    withUpdates({ ...updates, onlineEnabled: true })
    const latest = { ...updates, onlineEnabled: true, state: 'upToDate' as const }
    api.checkPublicCatalogUpdates.mockResolvedValue(latest)
    renderWorkspace()
    const dialog = await openUpdate(user)
    withUpdates(latest)
    await user.click(within(dialog).getByRole('button', { name: 'Check for new prices' }))
    expect(await within(dialog).findByText('You have the latest prices.')).toBeVisible()
    expect(within(dialog).getByRole('button', { name: 'Check for new prices' })).toBeDisabled()
  })

  it('warns that MOSAIC did not sign an imported file', async () => {
    const user = userEvent.setup()
    renderWorkspace()
    const dialog = await openUpdate(user)
    expect(within(dialog).getByRole('button', { name: 'Next' })).toBeDisabled()
    await user.upload(within(dialog).getByLabelText('Price file'), priceFile())
    await user.click(within(dialog).getByRole('button', { name: 'Next' }))
    expect(await screen.findByRole('dialog', { name: 'Prices from a file' })).toBeVisible()
    expect(api.importPublicCatalog).toHaveBeenCalledWith('{"format":"mosaicPublicCatalog"}', 'current-revision')
    expect(screen.getByRole('note')).toHaveTextContent('Not signed by MOSAIC')
    expect(screen.getByRole('note')).toHaveTextContent('Your name is recorded with the import.')
    await screen.findByRole('table', { name: 'Price changes' })
    await user.click(screen.getByRole('button', { name: 'Next' }))
    expect(within(screen.getByRole('dialog')).getByText('Not signed by MOSAIC')).toBeVisible()
    expect(api.refreshPublicCatalog).not.toHaveBeenCalled()
    expect(api.activatePublicCatalog).not.toHaveBeenCalled()
  })

  it('says when signed prices are older than ones MOSAIC has seen', async () => {
    api.getPublicCatalogDraft.mockResolvedValue({ ...signedDraft, newerRevision: 3 })
    renderWorkspace(signedDraft.id)
    expect(await screen.findByText('Version 3 is newer')).toBeVisible()
  })

  it('keeps the file and the choice fixed while MOSAIC reads them', async () => {
    const user = userEvent.setup()
    const imported = deferred<PublicCatalogDraft>()
    api.importPublicCatalog.mockReturnValueOnce(imported.promise)
    renderWorkspace()
    const dialog = await openUpdate(user)
    const input = within(dialog).getByLabelText<HTMLInputElement>('Price file')
    await user.upload(input, priceFile())
    await user.click(within(dialog).getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(api.importPublicCatalog).toHaveBeenCalledOnce())
    expect(input).toBeDisabled()
    expect(within(dialog).getByRole('radio', { name: /Straight from Azure/ })).toBeDisabled()
    await user.click(within(dialog).getByRole('button', { name: 'Next' }))
    expect(api.importPublicCatalog).toHaveBeenCalledOnce()
    await act(async () => { imported.resolve(draft); await imported.promise })
    expect(await screen.findByRole('dialog', { name: 'Prices from a file' })).toBeVisible()
  })

  it('shows what is wrong with a file and takes a corrected one', async () => {
    const user = userEvent.setup()
    api.importPublicCatalog.mockRejectedValueOnce(new ApiError('The pricing package is invalid', 422, {
      details: { draftId: 'x', issues: 'priceList.prices.0: a price needs a source' },
    }))
    renderWorkspace()
    const dialog = await openUpdate(user)
    await user.upload(within(dialog).getByLabelText('Price file'), priceFile('{}'))
    await user.click(within(dialog).getByRole('button', { name: 'Next' }))
    expect(await within(dialog).findByText('The pricing package is invalid')).toBeVisible()
    await user.click(within(dialog).getByText('What to fix in the file'))
    expect(within(dialog).getByText('priceList.prices.0: a price needs a source')).toBeVisible()
    await user.upload(within(dialog).getByLabelText('Price file'), priceFile('{"fixed":1}'))
    await user.click(within(dialog).getByRole('button', { name: 'Next' }))
    expect(await screen.findByRole('dialog', { name: 'Prices from a file' })).toBeVisible()
    expect(api.importPublicCatalog).toHaveBeenLastCalledWith('{"fixed":1}', 'current-revision')
  })

  it('reads Azure only when asked, once', async () => {
    const user = userEvent.setup()
    renderWorkspace(draft.id)
    await user.click(await screen.findByText('Technical details'))
    expect(screen.getByText('Evidence in the file (1)')).toBeVisible()
    expect(api.refreshPublicCatalog).not.toHaveBeenCalled()
    const read = deferred<PublicCatalogDraft>()
    api.refreshPublicCatalog.mockReturnValueOnce(read.promise)
    await user.dblClick(screen.getByRole('button', { name: 'Read Azure’s prices for these models' }))
    expect(api.refreshPublicCatalog).toHaveBeenCalledExactlyOnceWith('current-revision', draft.id)
    api.getPublicCatalogDraft.mockResolvedValue({ ...draft, id: 'draft-azure', method: 'retail' })
    await act(async () => { read.resolve({ ...draft, id: 'draft-azure', method: 'retail' }); await read.promise })
    expect(await screen.findByRole('dialog', { name: 'Today’s Azure list prices' })).toBeVisible()
  })

  it('loads the rest of a long list of changes when asked', async () => {
    const user = userEvent.setup()
    const page = (start: number, nextOffset: number | null) => ({
      ...preview, changed: 150, nextOffset, changes: Array.from({ length: start ? 50 : 100 }, (_, index) => change(String(start + index))),
    })
    api.previewPublicCatalog.mockImplementation(async (_id: string, _day: string, offset = 0) => page(offset, offset ? null : 100))
    renderWorkspace(draft.id)
    const table = await screen.findByRole('table', { name: 'Price changes' })
    expect(within(table).getAllByRole('row')).toHaveLength(6)
    await user.click(screen.getByRole('button', { name: 'Show all 150' }))
    expect(within(table).getAllByRole('row')).toHaveLength(101)
    await user.click(screen.getByRole('button', { name: 'Show 50 more' }))
    await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(151))
  })

  it('asks twice before changing past costs, and keeps the date field usable when empty', async () => {
    const user = userEvent.setup()
    renderWorkspace(draft.id, 'review')
    const date = await screen.findByLabelText(/Use these prices from/)
    await user.clear(date)
    expect(screen.getByText('Choose a date.')).toBeVisible()
    expect(useThem()).toBeDisabled()
    await user.type(date, '2020-01-01')
    await waitFor(() => expect(api.previewPublicCatalog).toHaveBeenLastCalledWith(draft.id, '2020-01-01', 0))
    await fill(user)
    expect(useThem()).toBeDisabled()
    await user.click(screen.getByRole('checkbox', { name: /changes past costs/ }))
    await user.click(useThem())
    await waitFor(() => expect(api.activatePublicCatalog).toHaveBeenCalledWith(draft.id, expect.objectContaining({
      effectiveFrom: '2020-01-01', acknowledgeSourceAndGaps: true, acknowledgeBackdateImpact: true,
    })))
  })

  it('keeps the note but needs a new check after someone else changed prices', async () => {
    const user = userEvent.setup()
    api.activatePublicCatalog.mockRejectedValueOnce(new ApiError('The pricing preview changed', 409))
    renderWorkspace(draft.id, 'review')
    await fill(user)
    await user.click(useThem())
    expect(await screen.findByText('The pricing preview changed')).toBeVisible()
    expect(screen.getByLabelText(/Note for the history/)).toHaveValue('Reviewed')
    expect(useThem()).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Reload and check again' }))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /I checked the changes/ })).not.toBeChecked())
    expect(api.activatePublicCatalog).toHaveBeenCalledOnce()
  })

  it('checks before sending again when the answer never arrived', async () => {
    const user = userEvent.setup()
    api.activatePublicCatalog.mockRejectedValueOnce(new Error('Connection interrupted'))
    renderWorkspace(draft.id, 'review')
    await fill(user)
    await user.click(useThem())
    expect(await screen.findByText('MOSAIC didn’t confirm the change')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Use these prices' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send the same change again' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Check now' }))
    expect(await screen.findByRole('button', { name: 'Send the same change again' })).toBeEnabled()
    api.getPublicCatalogDraft.mockResolvedValue({ ...draft, status: 'activated', activationId: 'recorded' })
    await user.click(screen.getByRole('button', { name: 'Check now' }))
    expect(await screen.findByRole('dialog', { name: 'New prices are in use' })).toBeVisible()
    expect(api.activatePublicCatalog).toHaveBeenCalledOnce()
  })

  it('can start over after a change that was sent again is refused', async () => {
    const user = userEvent.setup()
    api.activatePublicCatalog.mockRejectedValueOnce(new Error('Connection interrupted'))
      .mockRejectedValueOnce(new ApiError('The public catalog changed', 409))
    renderWorkspace(draft.id, 'review')
    await fill(user)
    await user.click(useThem())
    await user.click(await screen.findByRole('button', { name: 'Check now' }))
    await user.click(await screen.findByRole('button', { name: 'Send the same change again' }))
    expect(await screen.findByText('The public catalog changed')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Reload and check again' }))
    expect(await screen.findByRole('button', { name: 'Use these prices' })).toBeDisabled()
    expect(screen.queryByText('MOSAIC didn’t confirm the change')).not.toBeInTheDocument()
    expect(screen.getByLabelText(/Note for the history/)).toHaveValue('Reviewed')
    await user.click(screen.getByRole('checkbox', { name: /I checked the changes/ }))
    await waitFor(() => expect(useThem()).toBeEnabled())
  })

  it('doesn’t call prices current when an earlier import is opened', async () => {
    api.getPublicCatalogDraft.mockResolvedValue({ ...signedDraft, status: 'activated', activationId: 'long-ago' })
    renderWorkspace(signedDraft.id)
    expect(await screen.findByRole('dialog', { name: 'MOSAIC prices, version 2' })).toBeVisible()
    expect(screen.getByText(/already been put to use/)).toBeVisible()
    expect(screen.queryByText(/are in use/)).not.toBeInTheDocument()
    expect(api.previewPublicCatalog).not.toHaveBeenCalled()
  })

  it('names the publisher of each price, so two with the same model can be told apart', async () => {
    const [chat] = preview.changes
    api.previewPublicCatalog.mockResolvedValue({ ...preview, changed: 2, changes: ['ExampleAI', 'OtherAI'].map((publisher) => ({
      ...chat, price: { ...chat.price, id: publisher, publisher, version: '2026-01-01' },
    })) })
    renderWorkspace(draft.id)
    const table = await screen.findByRole('table', { name: 'Price changes' })
    expect(within(table).getByRole('rowheader', { name: /example-chat.*ExampleAI, 2026-01-01/ })).toBeVisible()
    expect(within(table).getByRole('rowheader', { name: /example-chat.*OtherAI, 2026-01-01/ })).toBeVisible()
  })

  it('doesn’t say that nothing changes when only the models or dates do', async () => {
    api.previewPublicCatalog.mockResolvedValue({ ...preview, changed: 0, changes: [change('same', 'unchanged')] })
    renderWorkspace(draft.id)
    expect(await screen.findByText(/No price amounts change\. Using this set can still change which models have a price/)).toBeVisible()
    expect(screen.queryByText(/Nothing changes/)).not.toBeInTheDocument()
  })

  it('keeps an open update and what was typed when the page can’t refresh', async () => {
    const user = userEvent.setup()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    renderWorkspace(draft.id, 'review', client)
    await fill(user)
    api.getPublicCatalog.mockRejectedValue(new ApiError('The connection dropped', 503))
    await act(async () => { await client.invalidateQueries({ queryKey: ['pricing', 'catalog', 0] }) })
    expect(await screen.findByText('The connection dropped')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Prices from a file' })).toBeVisible()
    expect(screen.getByLabelText(/Note for the history/)).toHaveValue('Reviewed')
  })

  it('lists every deployment that would have no price', async () => {
    const user = userEvent.setup()
    const gaps = (start: number, size: number) => Array.from({ length: size }, (_, index) => ({
      ...preview.gaps[0], key: `gap-${start + index}`, model: `unpriced-${start + index}`,
    }))
    api.previewPublicCatalog.mockImplementation(async (_id: string, _day: string, offset = 0) => offset
      ? { ...preview, changes: [], totalGaps: 130, gaps: gaps(100, 30), nextOffset: null }
      : { ...preview, totalGaps: 130, gaps: gaps(0, 100), nextOffset: 100 })
    renderWorkspace(draft.id)
    await user.click(await screen.findByText('130 deployments would still have no price'))
    await user.click(screen.getByRole('button', { name: 'Show 30 more deployments' }))
    expect(await screen.findByText('unpriced-129')).toBeVisible()
    expect(screen.queryByRole('button', { name: /more deployments/ })).not.toBeInTheDocument()
  })

  it('asks before throwing away what was typed', async () => {
    const user = userEvent.setup()
    renderWorkspace(draft.id, 'review')
    await fill(user)
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    const confirm = await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })
    await user.click(within(confirm).getByRole('button', { name: 'Stay' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Discard unsaved changes?' })).not.toBeInTheDocument())
    expect(screen.getByLabelText(/Note for the history/)).toHaveValue('Reviewed')
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    await user.click(within(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).getByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('explains prices that can’t be used', async () => {
    api.getPublicCatalogDraft.mockResolvedValue({ ...draft, status: 'invalid', error: 'A price has no source.' })
    renderWorkspace(draft.id)
    expect(await screen.findByRole('dialog', { name: 'These prices can’t be used' })).toBeVisible()
    expect(screen.getByText(/A price has no source\. Your prices haven’t changed/)).toBeVisible()
    expect(api.previewPublicCatalog).not.toHaveBeenCalled()
  })
})
