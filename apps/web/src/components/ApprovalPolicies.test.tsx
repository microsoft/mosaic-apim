import { FluentProvider, webLightTheme } from '@fluentui/react-components'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApprovalPolicy, ApprovalPolicyEvaluation } from '../admin-types'
import { carryRule, describeWindow } from '../approval-policy'
import type { RequestFormConfiguration } from '../types'
import { ApprovalPolicies } from './ApprovalPolicies'

const api = vi.hoisted(() => ({
  listApprovalPolicies: vi.fn(), getApprovalEvaluator: vi.fn(), getEnvironmentCatalog: vi.fn(),
  listCostCenters: vi.fn(), listAccessRequests: vi.fn(), saveApprovalPolicy: vi.fn(),
  dryRunApprovalPolicy: vi.fn(), listPrincipals: vi.fn(), getRequestForm: vi.fn(), getRequestFormRevision: vi.fn(),
}))
vi.mock('../api', () => ({ useMosaicApi: () => api }))

const policy: ApprovalPolicy = {
  id: 'policy-test', revision: 7, name: 'Sandbox quota', description: 'Original description',
  enabled: false, productionOptIn: false,
  scope: { environments: ['development'], resourceKinds: ['modelApi'], resourceIds: [], costCenterIds: [] },
  schedule: { timeZone: 'UTC', windows: [{ daysOfWeek: [0], startTime: '09:00', endTime: '17:00' }] },
  minimumRequestAgeSeconds: 3600,
  grantTemplate: { enforcement: { requests: {
    counterKeyExpression: '@("retained-template-counter")', calls: 30, renewalPeriodSeconds: 900,
    callQuota: 1000, callQuotaPeriod: 'Weekly',
  } } },
}
const scope = { resourceKinds: [], resources: [], environments: [] }
const form: RequestFormConfiguration = { revision: 3, definition: { formatVersion: 2, enabled: true, questions: [
  { id: 'use', kind: 'paragraph', label: 'Intended use', helpText: null, required: true, maxLength: 2000, scope },
  { id: 'data', kind: 'singleChoice', label: 'Data class', helpText: null, required: true, allowCustomAnswer: true, scope,
    options: [{ id: 'synthetic', label: 'Public / synthetic' }, { id: 'internal', label: 'Internal' }] },
  { id: 'ack', kind: 'acknowledgment', label: 'I follow the data policy.', helpText: null, required: true, scope },
] } }
const rule = { formRevision: 3, conditions: [{ questionId: 'data', operator: 'oneOf' as const, optionIds: ['synthetic'] }] }
const request = {
  id: 'request-1', tenantId: 'tenant', requesterObjectId: 'person', requesterName: 'Ada Lovelace', resource: { kind: 'modelApi', id: 'model' },
  resourceSummary: { displayName: 'Fictional model' }, state: 'pending', createdAt: '2026-12-01T10:00:00Z', updatedAt: '2026-12-01T10:00:00Z',
}
function evaluation(change: Partial<ApprovalPolicyEvaluation>): ApprovalPolicyEvaluation {
  return { id: 'evaluation', requestId: request.id, policyId: 'draft', policyRevision: 1, outcome: 'eligible', evaluatedAt: request.createdAt, explanation: '', blockers: [], ...change }
}

function mount(query = 'selected=policy-test&mode=edit') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<FluentProvider theme={webLightTheme}><QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[`/entitlements?tab=approvalPolicies&${query}`]}>
      <ApprovalPolicies resources={[{ resource: { kind: 'modelApi', id: 'model' }, label: 'Fictional model' }]} />
    </MemoryRouter>
  </QueryClientProvider></FluentProvider>)
  return userEvent.setup()
}
async function open(user: ReturnType<typeof userEvent.setup>, part: string) {
  const edit = await screen.findByRole('button', { name: `Edit ${part}` })
  await waitFor(() => expect(edit).toBeEnabled())
  await user.click(edit)
  return screen.findByRole('dialog')
}
const save = () => screen.getByRole('button', { name: 'Save' })
const { id, revision, ...input } = policy

beforeEach(() => {
  vi.resetAllMocks()
  api.listApprovalPolicies.mockResolvedValue([policy])
  api.getApprovalEvaluator.mockResolvedValue({ paused: true, pendingCount: 0 })
  api.getEnvironmentCatalog.mockResolvedValue({
    environments: [{ key: 'development', displayName: 'Development', production: false }, { key: 'production', displayName: 'Production', production: true }],
    compatibility: [], updatedAt: null,
  })
  api.listCostCenters.mockResolvedValue([])
  api.listPrincipals.mockResolvedValue([])
  api.listAccessRequests.mockResolvedValue([])
  api.getRequestForm.mockResolvedValue(form)
  api.saveApprovalPolicy.mockResolvedValue(policy)
})

describe('approval policy summary', () => {
  it('names midnight and an overnight end plainly', () => {
    expect(describeWindow({ daysOfWeek: [0], startTime: '12:00', endTime: '00:00' })).toMatch(/ to midnight$/)
    expect(describeWindow({ daysOfWeek: [0], startTime: '22:00', endTime: '06:00' })).toMatch(/ the next day$/)
  })

  it('reads as plain sentences without raw values', async () => {
    mount()
    expect(await screen.findByText('Models in Development, charged to any cost center')).toBeVisible()
    expect(screen.getByText('Only requests with no form answers. Requests with answers wait for a person.')).toBeVisible()
    expect(screen.getByText('Allows 1,000 calls per week.')).toBeVisible()
    expect(screen.getByText('UTC time, at least 1 hour after the request')).toBeVisible()
    expect(document.body.textContent).not.toMatch(/modelApi|3600/)
  })

  it('preserves the full saved policy on a description-only save', async () => {
    const user = mount()
    await user.click(await screen.findByRole('button', { name: 'Name and description' }))
    await user.clear(screen.getByRole('textbox', { name: 'Description' }))
    await user.type(screen.getByRole('textbox', { name: 'Description' }), 'Revised description')
    await user.click(save())
    await waitFor(() => expect(api.saveApprovalPolicy).toHaveBeenCalledWith(id, {
      ...input, description: 'Revised description', expectedRevision: revision, enableConfirmed: false,
    }))
    expect(api.dryRunApprovalPolicy).not.toHaveBeenCalled()
  })

  it('removes one limit without rewriting another, and Cancel leaves the policy alone', async () => {
    const user = mount()
    let dialog = await open(user, 'what they get')
    expect(within(dialog).getByRole('spinbutton', { name: 'Call allowance' })).toHaveValue(1000)
    expect(within(dialog).getByRole('combobox', { name: 'Call allowance period' })).toHaveValue('Weekly')
    await user.clear(within(dialog).getByRole('spinbutton', { name: 'Call allowance' }))
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByText('Allows 1,000 calls per week.')).toBeVisible()
    dialog = await open(user, 'what they get')
    await user.clear(within(dialog).getByRole('spinbutton', { name: 'Call allowance' }))
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByText('Allows 1,000 calls per week.')).not.toBeInTheDocument())
    await user.click(save())
    await waitFor(() => expect(api.saveApprovalPolicy).toHaveBeenCalledOnce())
    expect(api.saveApprovalPolicy.mock.calls[0][1].grantTemplate.enforcement).toEqual({
      requests: { counterKeyExpression: '@("retained-template-counter")', calls: 30, renewalPeriodSeconds: 900 },
    })
  })

  it('asks before leaving while a pop-up holds unfinished edits', async () => {
    const user = mount()
    const leaves = () => { const event = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(event); return !event.defaultPrevented }
    const dialog = await open(user, 'when it runs')
    expect(leaves()).toBe(true)
    await user.click(within(dialog).getByRole('checkbox', { name: 'Tuesday' }))
    expect(leaves()).toBe(false)
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(leaves()).toBe(true))
  })

  it('needs a separate yes for production, and drops it when production is removed', async () => {
    const user = mount()
    const dialog = await open(user, 'which requests')
    await user.click(within(dialog).getByRole('checkbox', { name: 'Production' }))
    expect(within(dialog).getByRole('button', { name: 'Done' })).toBeDisabled()
    await user.click(within(dialog).getByRole('checkbox', { name: 'Yes, let this policy approve production access' }))
    expect(within(dialog).getByRole('button', { name: 'Done' })).toBeEnabled()
    await user.click(within(dialog).getByRole('checkbox', { name: 'Production' }))
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    await user.click(save())
    await waitFor(() => expect(api.saveApprovalPolicy).toHaveBeenCalledOnce())
    expect(api.saveApprovalPolicy.mock.calls[0][1].productionOptIn).toBe(false)
  })
})

describe('answers', () => {
  it('builds a rule from the active form and never offers typed answers', async () => {
    const user = mount()
    const dialog = await open(user, 'which answers are ok')
    expect(within(dialog).queryByRole('switch', { name: 'Check Intended use' })).not.toBeInTheDocument()
    expect(within(dialog).getByText(/Intended use\. It can approve a request without anyone reading them/)).toBeVisible()
    await user.click(within(dialog).getByRole('switch', { name: 'Check Data class' }))
    expect(within(dialog).getByRole('button', { name: 'Done' })).toBeDisabled()
    await user.click(within(dialog).getByRole('checkbox', { name: 'Public / synthetic' }))
    await user.click(within(dialog).getByRole('switch', { name: 'Check I follow the data policy' }))
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    expect(await screen.findByText('Data class: Public / synthetic')).toBeVisible()
    await user.click(save())
    await waitFor(() => expect(api.saveApprovalPolicy).toHaveBeenCalledOnce())
    expect(api.saveApprovalPolicy.mock.calls[0][1].answerRule).toEqual({ formRevision: 3, conditions: [
      { questionId: 'data', operator: 'oneOf', optionIds: ['synthetic'] }, { questionId: 'ack', operator: 'acknowledged', optionIds: [] },
    ] })
  })

  it('warns about a changed form and carries over only unchanged checks', async () => {
    const changed = structuredClone(form)
    changed.revision = 4
    changed.definition.questions[2].label = 'I follow the new data policy.'
    api.getRequestForm.mockResolvedValue(changed)
    api.getRequestFormRevision.mockResolvedValue(form)
    api.listApprovalPolicies.mockResolvedValue([{ ...policy, answerRule: { formRevision: 3, conditions: [
      ...rule.conditions, { questionId: 'ack', operator: 'acknowledged', optionIds: [] },
    ] } }])
    const user = mount()
    expect(await screen.findByText(/Requests sent since then wait for a person until you recheck/)).toBeVisible()
    const dialog = await open(user, 'which answers are ok')
    expect(api.getRequestFormRevision).toHaveBeenCalledWith(3)
    await user.click(within(dialog).getByRole('button', { name: 'Use the new form' }))
    expect(within(dialog).getByRole('switch', { name: 'Check Data class' })).toBeChecked()
    expect(within(dialog).getByRole('switch', { name: 'Check I follow the new data policy' })).not.toBeChecked()
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    await user.click(save())
    await waitFor(() => expect(api.saveApprovalPolicy).toHaveBeenCalledOnce())
    expect(api.saveApprovalPolicy.mock.calls[0][1].answerRule).toEqual({ ...rule, formRevision: 4 })
  })
})

describe('moving a rule to a new form', () => {
  const acknowledged = { formRevision: 3, conditions: [{ questionId: 'ack', operator: 'acknowledged' as const, optionIds: [] }] }
  const withHelp = (id: string, helpText: string | null) => form.definition.questions.map(item => item.id === id ? { ...item, helpText } : item)

  it('drops a check when only the help text changed', () => {
    const before = form.definition.questions
    expect(carryRule(acknowledged, before, withHelp('ack', 'You also accept external storage.'))).toEqual([])
    expect(carryRule(rule, before, withHelp('data', 'Internal now counts as public.'))).toEqual([])
    expect(carryRule(acknowledged, before, withHelp('ack', ''))).toEqual(acknowledged.conditions)
  })

  it('shows the help text beside each question', async () => {
    api.getRequestForm.mockResolvedValue({ ...form, definition: { ...form.definition, questions: withHelp('ack', 'Fictional data only.') } })
    const user = mount()
    const dialog = await open(user, 'which answers are ok')
    expect(within(dialog).getByText('Fictional data only.')).toBeVisible()
  })
})

describe('preview and turning a policy on', () => {
  beforeEach(() => {
    api.listAccessRequests.mockResolvedValue([request, { ...request, id: 'request-2', requesterName: 'Grace Hopper' }])
    api.listApprovalPolicies.mockResolvedValue([{ ...policy, answerRule: rule }])
    api.dryRunApprovalPolicy.mockResolvedValue([
      evaluation({ requestId: 'request-2', outcome: 'blocked', blockers: [{ code: 'answerWriteIn', message: 'server text' }],
        answers: { formRevision: 3, recordedFormRevision: 3, conditions: [{ questionId: 'data', status: 'writeIn' }] } }),
      evaluation({ answers: { formRevision: 3, recordedFormRevision: 3, conditions: [{ questionId: 'data', status: 'matched' }] } }),
    ])
  })

  it('explains each waiting request without approving any', async () => {
    const user = mount()
    expect(await screen.findAllByText(/Would approve 1 of the 2 requests waiting now/)).not.toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'See preview' }))
    const rows = within(await screen.findByRole('dialog')).getAllByRole('row')
    expect(rows[1]).toHaveTextContent('Ada LovelaceFictional modelApproveAll the answers are OK.')
    expect(rows[2]).toHaveTextContent('Grace HopperFictional modelA person decidesThey typed their own answer for “Data class”.')
    expect(api.saveApprovalPolicy).not.toHaveBeenCalled()
  })

  it('keeps the preview a table for a screen reader when its rows stack', async () => {
    const user = mount()
    await screen.findAllByText(/Would approve 1 of the 2/)
    await user.click(screen.getByRole('button', { name: 'See preview' }))
    const table = within(await screen.findByRole('dialog')).getByRole('table')
    // Written out, because a stacked row no longer has a table's display to imply them.
    const roles = (selector: string) => [...table.querySelectorAll(selector)].map(part => part.getAttribute('role'))
    expect(table).toHaveAttribute('role', 'table')
    expect(roles('thead, tbody')).toEqual(['rowgroup', 'rowgroup'])
    expect(roles('tr')).toEqual(['row', 'row', 'row'])
    expect(within(table).getAllByRole('columnheader').map(part => part.textContent)).toEqual(['Person', 'Asked for', 'Result', 'Why'])
    expect(roles('thead th')).toEqual(Array(4).fill('columnheader'))
    expect(roles('tbody th')).toEqual(['rowheader', 'rowheader'])
    expect(roles('td')).toEqual(Array(6).fill('cell'))
  })

  it('confirms the whole policy before turning it on, and again after a later edit', async () => {
    const user = mount()
    await screen.findAllByText(/Would approve 1 of the 2/)
    await user.click(screen.getByRole('switch', { name: 'Turn this policy on' }))
    let dialog = await screen.findByRole('dialog', { name: 'Turn on this policy?' })
    expect(within(dialog).getByText('Data class: Public / synthetic')).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: 'Not yet' }))
    expect(screen.getByRole('switch', { name: 'Turn this policy on' })).not.toBeChecked()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await user.click(screen.getByRole('switch', { name: 'Turn this policy on' }))
    dialog = await screen.findByRole('dialog', { name: 'Turn on this policy?' })
    await user.click(within(dialog).getByRole('button', { name: 'Turn on' }))
    expect(await screen.findByText(/This policy will be on once you save/)).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    dialog = await open(user, 'when it runs')
    await user.click(within(dialog).getByRole('checkbox', { name: 'Tuesday' }))
    await user.click(within(dialog).getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await user.click(save())
    expect(api.saveApprovalPolicy).not.toHaveBeenCalled()
    dialog = await screen.findByRole('dialog', { name: 'Save and keep this policy on?' })
    const keep = within(dialog).getByRole('button', { name: 'Save and keep on' })
    await waitFor(() => expect(keep).toBeEnabled())
    await user.click(keep)
    await waitFor(() => expect(api.saveApprovalPolicy).toHaveBeenCalledWith(id, expect.objectContaining({
      enabled: true, enableConfirmed: true, answerRule: rule,
    })))
  })

  it('will not turn a policy on when its preview failed', async () => {
    api.dryRunApprovalPolicy.mockRejectedValue(new Error('Preview unavailable'))
    const user = mount()
    await screen.findAllByText(/The preview couldn't be loaded/)
    await user.click(screen.getByRole('switch', { name: 'Turn this policy on' }))
    expect(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Turn on' })).toBeDisabled()
  })
})
