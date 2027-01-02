import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { createMemoryRouter, Link, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Adoption, AdoptionPolicy, AdoptionPolicySave, AdoptionRule, AdoptionSettings, AdoptionSettingsUpdate } from '../adoption'
import { ApiError } from '../api'
import type { CostCenter } from '../types'
import { CostCenterNewModels } from './CostCenterNewModels'
import { NewModelAdds } from './NewModelAdds'
import { NewModelSettings } from './NewModelSettings'

const api = {
  getAdoptionSettings: vi.fn(), updateAdoptionSettings: vi.fn(), getAdoptionPolicy: vi.fn(), saveAdoptionPolicy: vi.fn(), previewAdoptionPolicy: vi.fn(),
  listAdoptions: vi.fn(), checkAdoption: vi.fn(), approveAdoption: vi.fn(), dismissAdoption: vi.fn(),
  getModelClasses: vi.fn(), listModelApis: vi.fn(), listModelPools: vi.fn(), listPrincipals: vi.fn(),
}
vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, useMosaicApi: () => api }
})

const AT = '2026-12-31T21:00:00Z'
const settings: AdoptionSettings = {
  revision: 4, enabled: true, automationEnabled: false, contactsMayWrite: false, startedAt: AT, centerBounds: [],
  bounds: {
    classes: [{ classKey: 'small', most: 'add' }], automaticAccessAllowed: true, productionAllowed: false, pooledQuotaRequired: true, budgetRequired: true, maxAdds: 3,
    maxPersonTokensPerMinute: 50_000, maxPersonMonthlyTokens: null, maxPersonCallsPerMinute: null, maxPersonMonthlyCalls: null, maxPooledMonthlyTokens: null,
    maxPooledMonthlyCalls: null, maxInputPrice: null, maxOutputPrice: null, maxMonthlyCost: null,
  },
}
const person = { tokensPerMinute: 20_000, tokenQuota: null, tokenQuotaPeriod: null, callsPerMinute: null, callQuota: null, callQuotaPeriod: null }
const rule: AdoptionRule = {
  name: 'Small models', classes: ['small'], providers: [], mode: 'add', access: 'automatic', limits: { kind: 'explicit', person, pool: { monthlyTokens: 50_000_000, monthlyCalls: null } },
}
const second: AdoptionRule = { ...rule, name: 'Bigger models', classes: ['frontier'], mode: 'hold', access: 'requestOnly' }
const policy: AdoptionPolicy = { costCenterId: 'support', enabled: true, rules: [rule, second], savedBy: 'me', savedAt: AT, version: 'v1' }
const add = (id: string, values: Partial<Adoption> = {}): Adoption => ({
  id, costCenterId: 'support', costCenterName: 'Customer Support', resource: { kind: 'modelApi', id: 'phi' }, modelName: 'Phi-4', classKey: 'small', rule, savedBy: 'ana-id',
  access: 'requestOnly', person, pool: null, inputPrice: 0.5, outputPrice: null, checks: [{ code: 'ruleHolds', result: 'hold', message: 'The rule asks first.' }], digest: `digest-${id}`,
  status: 'held', accessSynced: null, decidedBy: null, decidedAt: null, createdAt: AT, history: [], ...values,
})
const support = { id: 'support', name: 'Customer Support', code: 'CS', setupState: 'ready', limits: [{ resource: { kind: 'modelApi', id: 'mini' }, person, pool: null }] } as unknown as CostCenter
const refused = (reason: string, message = 'Refused', status = 409, details = {}) => new ApiError(message, status, { details: { reason, ...details } })

function open(page: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const router = createMemoryRouter([{ path: '/', element: <><Link to="/other">Leave</Link>{page}</> }, { path: '*', element: <p>Elsewhere</p> }])
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>)
  return userEvent.setup()
}
const button = (name: string | RegExp) => screen.getByRole('button', { name })
/** What waits, then what was added. */
function listed(waiting: Adoption[], added: Adoption[] = []) {
  api.listAdoptions.mockImplementation(async ({ status }: { status: string[] }) => status.includes('added') ? added : waiting)
}

beforeEach(() => {
  vi.resetAllMocks()
  api.getAdoptionSettings.mockResolvedValue(settings)
  api.updateAdoptionSettings.mockImplementation(async ({ expectedRevision, ...rest }: AdoptionSettingsUpdate) => ({ ...settings, ...rest, revision: expectedRevision + 1 }))
  api.getAdoptionPolicy.mockResolvedValue(policy)
  api.saveAdoptionPolicy.mockImplementation(async (_: string, body: AdoptionPolicySave) => ({ ...policy, enabled: body.enabled, rules: body.rules, version: 'v2' }))
  api.previewAdoptionPolicy.mockResolvedValue({ items: [], unclassifiedModels: 0, nextSkip: null })
  api.getModelClasses.mockResolvedValue({ revision: 'r1', classes: [{ key: 'small', label: 'Small' }, { key: 'frontier', label: 'Frontier' }], assignments: [] })
  api.listModelApis.mockResolvedValue([{ id: 'phi', displayName: 'Phi-4', publicationId: 'pub-phi' }, { id: 'mini', displayName: 'GPT-4o mini', publicationId: 'pub-mini' }])
  api.listModelPools.mockResolvedValue([])
  api.listPrincipals.mockResolvedValue([{ id: 'p1', objectId: 'ana-id', label: 'Ana' }])
  listed([])
})

describe('what waits for approval', () => {
  it('lists each model and cost center, with what it would get', async () => {
    listed([add('b', { status: 'blocked', costCenterName: 'Finance', checks: [{ code: 'budgetMissing', result: 'block', message: 'Finance has no monthly budget.' }] }), add('a')])
    open(<NewModelAdds />)
    const rows = within(await screen.findByRole('table')).getAllByRole('row').slice(1)
    expect(rows[0]).toHaveTextContent(/Phi-4Small.*Customer Support.*Members ask for it20,000 tokens a minute for each person.*Waiting for approval/)
    expect(rows[1]).toHaveTextContent(/Finance.*Can’t be added yetFinance has no monthly budget\./)
    expect(button('Approve Phi-4 for Finance')).toBeDisabled()
    expect(button('Dismiss Phi-4 for Finance')).toBeEnabled()
    expect(button('Waiting (2)')).toBeVisible()
  })

  it('approves what was shown, and says that a plan still has to be applied', async () => {
    const automatic = add('a', { access: 'automatic' })
    listed([automatic])
    api.approveAdoption.mockImplementation(async () => { listed([], [automatic]); return { ...automatic, status: 'added', accessSynced: true } })
    const user = open(<NewModelAdds />)
    await user.click(await screen.findByRole('button', { name: 'Approve Phi-4 for Customer Support' }))
    expect(api.approveAdoption).toHaveBeenCalledWith('a', 'digest-a')
    expect(await screen.findByText('Phi-4 was added to Customer Support.')).toBeVisible()
    await waitFor(() => expect(screen.getByRole('link', { name: 'Review and apply the gateway plan' })).toHaveAttribute('href', '/entitlements?tab=settings&selected=pub-phi'))
    expect(await screen.findByText('Nothing is waiting.')).toBeVisible()
    expect(screen.getByRole('heading', { name: /New models that/ })).toHaveFocus()
  })

  it('offers the plan only once the group’s access is ready', async () => {
    const automatic = add('a', { access: 'automatic' })
    listed([automatic])
    api.approveAdoption.mockResolvedValue({ ...automatic, status: 'added', accessSynced: false })
    const user = open(<NewModelAdds />)
    await user.click(await screen.findByRole('button', { name: /^Approve/ }))
    expect(await screen.findByText('Phi-4 was added to Customer Support.')).toBeVisible()
    expect(screen.getByText(/MOSAIC is still preparing access for the group/)).toBeVisible()
    expect(screen.queryByRole('link', { name: 'Review and apply the gateway plan' })).not.toBeInTheDocument()
  })

  it('shows what changed when an approval is refused, and approves that the next time', async () => {
    listed([add('a')])
    api.approveAdoption.mockImplementationOnce(async () => {
      listed([add('a', { digest: 'newer', checks: [{ code: 'ruleChanged', result: 'hold', message: 'Customer Support’s rules changed.' }] })])
      throw refused('adoptionChanged', 'This has changed since you looked at it. Look at it again first.')
    }).mockResolvedValueOnce(add('a', { status: 'added' }))
    const user = open(<NewModelAdds />)
    await user.click(await screen.findByRole('button', { name: /^Approve/ }))
    expect(await screen.findByText('Phi-4 wasn’t added to Customer Support.')).toBeVisible()
    expect(await screen.findByText('The rule changed after this was proposed')).toBeVisible()
    expect(screen.getByText('The rule changed since')).toBeVisible()
    await user.click(button(/^Approve/))
    expect(api.approveAdoption).toHaveBeenLastCalledWith('a', 'newer')
  })

  it('asks before it dismisses one', async () => {
    listed([add('a')])
    api.dismissAdoption.mockResolvedValue(add('a', { status: 'dismissed' }))
    const user = open(<NewModelAdds />)
    await user.click(await screen.findByRole('button', { name: /^Dismiss/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Dismiss Phi-4 for Customer Support?' })
    expect(api.dismissAdoption).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'Dismiss' }))
    expect(await screen.findByText('Phi-4 for Customer Support was dismissed.')).toBeVisible()
  })

  it('checks one again and keeps technical details closed until asked', async () => {
    listed([add('a', { history: [{ at: AT, actor: 'system:model-adoption', action: 'checked', note: null }] })])
    api.checkAdoption.mockResolvedValue(add('a', { status: 'blocked' }))
    const user = open(<NewModelAdds />)
    await user.click(await screen.findByRole('button', { name: /^Details/ }))
    expect(screen.getByText('$0.50 in and not known out, for a million tokens')).toBeVisible()
    expect(api.listPrincipals).not.toHaveBeenCalled()
    await user.click(screen.getByText('Technical details'))
    expect(await screen.findByText('Ana')).toBeVisible()
    expect(screen.getByText(/by MOSAIC/)).toBeVisible()
    await user.click(button('Check again'))
    expect(await screen.findByText('Phi-4 for Customer Support still can’t be added.')).toBeVisible()
  })

  it('can’t approve while holding new models is off', async () => {
    api.getAdoptionSettings.mockResolvedValue({ ...settings, enabled: false })
    listed([add('a')])
    open(<NewModelAdds />)
    expect(await screen.findByText(/Holding new models is off/)).toBeVisible()
    expect(button(/^Approve/)).toBeDisabled()
    expect(button(/^Dismiss/)).toBeEnabled()
  })

  it('gets the next 500', async () => {
    const many = Array.from({ length: 501 }, (_, index) => add(`a${index}`, { modelName: `Model ${index}` }))
    api.listAdoptions.mockImplementation(async ({ status, skip = 0 }: { status: string[]; skip?: number }) => status.includes('added') ? [] : many.slice(skip, skip + 500))
    const user = open(<NewModelAdds costCenterId="support" />)
    await user.click(await screen.findByRole('button', { name: 'Show more' }, { timeout: 15_000 }))
    await waitFor(() => expect(button('Waiting (501)')).toBeVisible(), { timeout: 15_000 })
    expect(api.listAdoptions).toHaveBeenCalledWith({ status: ['held', 'blocked'], costCenterId: 'support', skip: 500 })
  }, 60_000)
})

describe('a cost center’s rules', () => {
  const page = <CostCenterNewModels costCenter={support} />
  const sent = () => api.saveAdoptionPolicy.mock.lastCall![1] as AdoptionPolicySave

  it('changes a rule in its row and saves it over the version that was read', async () => {
    const user = open(page)
    const tokens = await screen.findByRole('textbox', { name: 'Tokens a minute for each person by Small models' })
    await user.clear(tokens)
    await user.type(tokens, '9000')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Who gets it by Small models' }), 'requestOnly')
    await user.click(button('Move Small models down'))
    expect(screen.getByText(/These rules are on, so your changes count as soon as you save/)).toBeVisible()
    await user.click(button('Save rules'))
    expect(await screen.findByText(/Rules saved/)).toBeVisible()
    expect(sent()).toEqual({ expectedVersion: 'v1', enabled: true, enableConfirmed: true, rules: [
      second, { ...rule, access: 'requestOnly', limits: { kind: 'explicit', person: { ...person, tokensPerMinute: 9000 }, pool: { monthlyTokens: 50_000_000, monthlyCalls: null } } },
    ] })
    expect(screen.queryByRole('button', { name: 'Save rules' })).not.toBeInTheDocument()
  })

  it('writes a first rule, then asks before it turns the rules on', async () => {
    api.getAdoptionPolicy.mockRejectedValue(new ApiError('None', 404))
    const user = open(page)
    expect(await screen.findByText('No rules yet.')).toBeVisible()
    expect(screen.getByRole('switch')).toBeDisabled()
    await user.click(button('Add a rule'))
    expect(screen.getByText('Rule 1 needs a name.')).toBeVisible()
    await user.type(screen.getByRole('textbox', { name: 'Name of the rule' }), 'New ones')
    await user.click(screen.getByRole('checkbox', { name: 'Small' }))
    expect(screen.getByRole('checkbox', { name: 'Frontier (not allowed in Settings)' })).toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: /Copy this cost center/ }))
    expect(screen.getByRole('combobox', { name: 'Copy the limits on' })).toHaveDisplayValue('GPT-4o mini')
    await user.click(button('Save rules'))
    await screen.findByText(/Rules saved/)
    expect(sent()).toMatchObject({ expectedVersion: null, enabled: false, enableConfirmed: false, rules: [{ name: 'New ones', limits: { kind: 'copy', resource: { id: 'mini' } } }] })
    await user.click(screen.getByRole('switch'))
    const dialog = await screen.findByRole('dialog', { name: 'Use these rules for new models?' })
    expect(api.saveAdoptionPolicy).toHaveBeenCalledTimes(1)
    await user.click(within(dialog).getByRole('button', { name: 'Turn on' }))
    await waitFor(() => expect(sent()).toMatchObject({ expectedVersion: 'v2', enabled: true, enableConfirmed: true }))
    await waitFor(() => expect(screen.getByRole('switch', { hidden: true })).toBeChecked())
  })

  it('turns the rules off at once, and keeps what isn’t saved', async () => {
    const user = open(page)
    await user.click(await screen.findByRole('button', { name: 'Remove Bigger models' }))
    await user.click(screen.getByRole('switch'))
    await waitFor(() => expect(sent()).toEqual({ expectedVersion: 'v1', enabled: false, enableConfirmed: false, rules: [rule, second] }))
    await waitFor(() => expect(screen.getByRole('switch')).not.toBeChecked())
    await user.click(button('Save rules'))
    await waitFor(() => expect(sent()).toEqual({ expectedVersion: 'v2', enabled: false, enableConfirmed: false, rules: [rule] }))
  })

  it('says which rule goes past what’s allowed', async () => {
    api.saveAdoptionPolicy.mockRejectedValue(refused('outsideBounds', 'Past', 422, { problems: [{ rule: 'Small models', message: 'It allows 60,000. The most is 50,000.' }] }))
    const user = open(page)
    await user.click(await screen.findByRole('button', { name: 'Remove Bigger models' }))
    await user.click(button('Save rules'))
    expect(await screen.findByText('Small models: It allows 60,000. The most is 50,000.')).toBeVisible()
    expect(button('Save rules')).toBeEnabled()
  })

  it('never saves over someone else’s change', async () => {
    api.saveAdoptionPolicy.mockRejectedValue(refused('adoptionPolicyChanged'))
    const user = open(page)
    await user.click(await screen.findByRole('button', { name: 'Remove Bigger models' }))
    await user.click(button('Save rules'))
    expect(await screen.findByText(/Someone else changed these rules/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Save rules' })).not.toBeInTheDocument()
    // What was typed stays until the latest has loaded.
    api.getAdoptionPolicy.mockRejectedValue(new ApiError('Unavailable', 503))
    await user.click(button('Load the latest rules'))
    expect(await screen.findByText(/couldn’t be loaded. Your changes are still here/)).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Remove Bigger models' })).not.toBeInTheDocument()
    expect(screen.getByText(/Someone else changed these rules/)).toBeVisible()
    api.getAdoptionPolicy.mockResolvedValue({ ...policy, rules: [second], version: 'v9' })
    await user.click(button('Load the latest rules'))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Remove Small models' })).not.toBeInTheDocument())
    expect(button('Remove Bigger models')).toBeEnabled()
  })

  it('previews the saved rules, and unsaved ones when asked', async () => {
    api.previewAdoptionPolicy.mockImplementation(async (_: string, rules: AdoptionRule[]) => ({
      items: [{ resource: { kind: 'modelApi', id: 'mini' }, modelName: 'GPT-4o mini', classKey: 'small', rule: rules[0].name, whenOn: { outcome: 'add', reason: null, checks: [] } }],
      unclassifiedModels: 1, nextSkip: null,
    }))
    const user = open(page)
    expect(await screen.findByText('Every new model waits for now.')).toBeVisible()
    expect(screen.getByText(/1 more has no class/)).toBeVisible()
    await user.click(button('Remove Small models'))
    expect(api.previewAdoptionPolicy).toHaveBeenCalledTimes(1)
    await user.click(button('Preview'))
    expect(await screen.findByText('This preview is of your unsaved rules.')).toBeVisible()
    await waitFor(() => expect(api.previewAdoptionPolicy).toHaveBeenLastCalledWith('support', [second], 0))
    expect(await screen.findByRole('cell', { name: 'Bigger models' })).toBeVisible()
    // One more change, and it isn't a preview of what would be saved any more.
    await user.type(screen.getByRole('textbox', { name: 'Tokens a minute for each person by Bigger models' }), '1')
    expect(screen.queryByText('This preview is of your unsaved rules.')).not.toBeInTheDocument()
    expect(await screen.findByRole('cell', { name: 'Small models' })).toBeVisible()
    expect(screen.queryByRole('cell', { name: 'Bigger models' })).not.toBeInTheDocument()
  })

  it('asks before leaving with unsaved rules', async () => {
    const user = open(page)
    await user.click(await screen.findByRole('button', { name: 'Remove Bigger models' }))
    await user.click(screen.getByRole('link', { name: 'Leave' }))
    expect(await screen.findByRole('dialog', { name: 'Discard unsaved changes?' })).toBeVisible()
    expect(screen.queryByText('Elsewhere')).not.toBeInTheDocument()
  })

  it('leaves out who gets a model in General', async () => {
    api.getAdoptionPolicy.mockResolvedValue({ ...policy, rules: [{ ...rule, access: null }] })
    const user = open(<CostCenterNewModels costCenter={{ ...support, setupState: 'exempt' }} />)
    await user.selectOptions(await screen.findByRole('combobox', { name: 'What Small models does' }), 'hold')
    expect(screen.queryByRole('columnheader', { name: 'Who gets it' })).not.toBeInTheDocument()
    await user.click(button('Save rules'))
    await waitFor(() => expect(sent().rules[0]).toMatchObject({ mode: 'hold', access: null }))
  })
})

describe('what rules may do', () => {
  const sent = () => api.updateAdoptionSettings.mock.lastCall![0] as AdoptionSettingsUpdate

  it('saves the bounds over the revision that was read, and keeps cost centers’ own', async () => {
    const own = [{ costCenterId: 'finance', maxAdds: 1 }]
    api.getAdoptionSettings.mockResolvedValue({ ...settings, centerBounds: own })
    const user = open(<NewModelSettings />)
    await user.selectOptions(await screen.findByRole('combobox', { name: 'What a rule may do with Frontier models' }), 'hold')
    await user.click(screen.getByRole('switch', { name: 'The cost center must have a budget' }))
    await user.click(screen.getByText('Highest limits and prices'))
    await user.type(screen.getByRole('textbox', { name: 'Price in, a million tokens' }), '2.5')
    await user.click(button('Save'))
    expect(await screen.findByText('Saved.')).toBeVisible()
    expect(sent()).toEqual({
      expectedRevision: 4, enabled: true, automationEnabled: false, contactsMayWrite: false, centerBounds: own,
      bounds: { ...settings.bounds, budgetRequired: false, maxInputPrice: 2.5, classes: [{ classKey: 'small', most: 'add' }, { classKey: 'frontier', most: 'hold' }] },
    })
    expect(screen.getByText(/1 cost center has stricter limits of its own/)).toBeVisible()
  })

  it('has nothing to save once a choice is put back', async () => {
    const user = open(<NewModelSettings />)
    const small = await screen.findByRole('combobox', { name: 'What a rule may do with Small models' })
    await user.selectOptions(small, 'none')
    expect(button('Save')).toBeEnabled()
    await user.selectOptions(small, 'add')
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
  })

  it('asks before it stops holding new models, and turns it on at once', async () => {
    const user = open(<NewModelSettings />)
    await user.click(await screen.findByRole('switch', { name: 'Hold new models for cost centers' }))
    const dialog = await screen.findByRole('dialog', { name: 'Stop holding new models?' })
    expect(api.updateAdoptionSettings).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'Turn off' }))
    await waitFor(() => expect(sent()).toMatchObject({ expectedRevision: 4, enabled: false, bounds: settings.bounds }))
    await user.click(await screen.findByRole('switch', { name: 'Hold new models for cost centers', checked: false }))
    await waitFor(() => expect(sent()).toMatchObject({ expectedRevision: 5, enabled: true }))
  })

  it('shows the two switches that come later, and neither can be turned on', async () => {
    open(<NewModelSettings />)
    expect(await screen.findByRole('switch', { name: 'Add without asking' })).toBeDisabled()
    expect(screen.getByRole('switch', { name: 'Contacts write their cost center’s rules' })).toBeDisabled()
  })

  it('never saves over someone else’s change', async () => {
    api.updateAdoptionSettings.mockRejectedValue(refused('adoptionSettingsChanged'))
    const user = open(<NewModelSettings />)
    await user.click(await screen.findByRole('switch', { name: 'The cost center must have a budget' }))
    await user.click(button('Save'))
    expect(await screen.findByText(/Someone else changed these settings/)).toBeVisible()
    api.getAdoptionSettings.mockRejectedValue(new ApiError('Unavailable', 503))
    await user.click(button('Load the latest'))
    expect(await screen.findByText(/couldn’t be loaded. Your changes are still here/)).toBeVisible()
    expect(screen.getByRole('switch', { name: 'The cost center must have a budget' })).not.toBeChecked()
    expect(screen.getByText(/Someone else changed these settings/)).toBeVisible()
    api.getAdoptionSettings.mockResolvedValue({ ...settings, revision: 9 })
    await user.click(button('Load the latest'))
    await waitFor(() => expect(screen.getByRole('switch', { name: 'The cost center must have a budget' })).toBeChecked())
  })
})
