import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import type { CatalogEventView } from '../onboarding-api'
import { choices, plan, policy, reported, status, view } from '../test/onboarding-fixtures'
import { NewModels } from './NewModels'

const api = vi.hoisted(() => Object.fromEntries([
  'getOnboardingStatus', 'saveOnboardingSettings', 'getOnboardingChoices', 'listOnboardingPolicies', 'saveOnboardingPolicy', 'deleteOnboardingPolicy',
  'previewOnboardingPolicy', 'listCatalogEvents', 'acknowledgeCatalogEvent', 'approveOnboardingPlan', 'dismissOnboardingPlan', 'refreshOnboardingPlan',
  'continueOnboardingPlan', 'getModelSummary', 'writeModelSummary', 'listGateways', 'listModelPools',
].map(name => [name, vi.fn()])))
vi.mock('../api', () => ({ useMosaicApi: () => api, ApiError: class extends Error {} }))
vi.mock('../environments', async original => ({
  ...await original<typeof import('../environments')>(),
  useEnvironmentCatalog: () => ({ data: { environments: [{ key: 'production', displayName: 'Production' }, { key: 'development', displayName: 'Development' }] } }),
}))

function open(path = '/models?tab=newModels') {
  const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={[path]}><NewModels /></MemoryRouter></QueryClientProvider>)
  return userEvent.setup()
}
const selected = '/models?tab=newModels&selected=event_1&workbench=/models:newModels'
const show = (value: CatalogEventView) => { api.listCatalogEvents.mockResolvedValue([value]); return open(selected) }

beforeEach(() => {
  vi.resetAllMocks()
  api.getOnboardingStatus.mockResolvedValue(status)
  api.getOnboardingChoices.mockResolvedValue(choices)
  api.listOnboardingPolicies.mockResolvedValue([policy])
  api.listCatalogEvents.mockResolvedValue([view()])
  api.listGateways.mockResolvedValue([{ id: 'gateway_1', name: 'Fictional gateway' }])
  api.listModelPools.mockResolvedValue([])
  api.getModelSummary.mockResolvedValue({ available: false, unavailableReason: 'Not set up', outOfDate: false, advisory: null })
  api.previewOnboardingPolicy.mockResolvedValue({ items: [], truncated: false })
})

it('says what a plan will do and approves exactly the plan that was read', async () => {
  const user = show(view())
  expect(await screen.findByText('A plan is ready. Approve it and MOSAIC does the rest.')).toBeVisible()
  const will = screen.getByRole('heading', { name: 'What will happen' }).closest('section')!
  expect(will).toHaveTextContent('Deploy in Azure. gpt-4.1 (2025-04-14) on Fictional OpenAI as gpt-4.1-2025-04-14: Global Standard, capacity 150.')
  expect(will).toHaveTextContent('Publish. On Fictional gateway, limited to 12,000 tokens a minute for each subscription.')
  expect(will).toHaveTextContent('gpt-4o keeps running. Nothing is replaced, resized or retired.')
  expect(will).toHaveTextContent('Nobody can call it until a cost center is given access.')
  expect(screen.getByText('Approving creates a billed Azure deployment.')).toBeVisible()
  // With no governed model set up, the page doesn't offer a summary.
  expect(screen.queryByText('AI summary')).not.toBeInTheDocument()
  api.approveOnboardingPlan.mockResolvedValue(view({ status: 'applying' }))
  await user.click(screen.getByRole('button', { name: 'Approve and deploy' }))
  expect(api.approveOnboardingPlan).toHaveBeenCalledExactlyOnceWith('event_1', plan.resolution.digest)
})

it('shows a refusal and reloads the plan when something changed', async () => {
  const user = show(view())
  api.approveOnboardingPlan.mockRejectedValue(new Error('Something changed since this plan was prepared.'))
  await user.click(await screen.findByRole('button', { name: 'Approve and deploy' }))
  expect(await screen.findByText(/Something changed since/)).toBeVisible()
  expect(screen.getByText('Nothing was changed')).toBeVisible()
  await waitFor(() => expect(api.listCatalogEvents).toHaveBeenCalledTimes(2))
})

it('does not offer approval while a check blocks the plan', async () => {
  show(view({ resolution: { ...plan.resolution, checks: [...plan.resolution.checks, { code: 'nameTaken', result: 'block', message: 'A deployment with this name already exists.' }] } }))
  expect(await screen.findByText("This plan can't run yet.")).toBeVisible()
  expect(screen.getByRole('button', { name: 'Approve and deploy' })).toBeDisabled()
  const checks = screen.getByRole('heading', { name: 'Checked for this plan' }).closest('section')!
  expect(within(checks).getAllByRole('listitem')[0]).toHaveTextContent('already exists')
})

it('explains why an automatic policy stopped, and how to go on after a failure', async () => {
  const user = show(view({ status: 'failed', automatic: true, reason: 'gpt-4.1 is deployed, but publishing it stopped.', steps: [
    { kind: 'deploy', status: 'succeeded', message: 'Deployed as gpt-4.1-2025-04-14.', runId: 'run' }, { kind: 'publish', status: 'failed', message: 'The gateway is busy.', runId: null },
  ] }))
  expect(await screen.findByText('gpt-4.1 is deployed, but publishing it stopped.')).toBeVisible()
  api.continueOnboardingPlan.mockResolvedValue(view({ status: 'applying' }))
  await user.click(screen.getByRole('button', { name: 'Continue' }))
  expect(api.continueOnboardingPlan).toHaveBeenCalledWith('event_1')
  expect(screen.getByText("Continuing never creates the deployment a second time. Dismissing doesn't delete it from Azure.")).toBeVisible()
})

const deploy = (status: 'succeeded' | 'needsAttention' | 'failed' | 'pending', runId: string | null) => [
  { kind: 'deploy' as const, status, message: null, runId }, { kind: 'publish' as const, status: 'pending' as const, message: null, runId: null },
]
it.each([
  ['a finished deployment', deploy('succeeded', 'run'), /gpt-4\.1-2025-04-14 is still deployed in Azure and billed as usual/, 'Continue'],
  ['an unconfirmed deployment', deploy('needsAttention', 'run'), /may exist in Azure and be billed/, 'Continue'],
  ['a refused deployment', deploy('failed', 'run'), /^Dismissed after the deployment failed\.$/, 'Prepare it again'],
  ['a plan that never started', deploy('pending', null), /^Dismissed\. Nothing was created\.$/, 'Prepare it again'],
])('says what a dismissed plan left behind, and offers only what works: %s', async (_name, steps, text, action) => {
  const user = show(view({ status: 'dismissed', steps }))
  expect(await screen.findByText(text)).toBeVisible()
  const [offered, other] = action === 'Continue' ? [api.continueOnboardingPlan, 'Prepare it again'] : [api.refreshOnboardingPlan, 'Continue']
  expect(screen.queryByRole('button', { name: other })).not.toBeInTheDocument()
  offered.mockResolvedValue(view())
  await user.click(screen.getByRole('button', { name: action }))
  expect(offered).toHaveBeenCalledExactlyOnceWith('event_1')
})

it('keeps looking while nothing is running, so scheduled work shows up by itself', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    api.listCatalogEvents.mockResolvedValue([])
    open()
    expect(await screen.findByText(/Nothing new yet/)).toBeVisible()
    api.listCatalogEvents.mockResolvedValue([view({ status: 'waiting' })])
    await vi.advanceTimersByTimeAsync(30_000)
    expect(await screen.findByRole('button', { name: /gpt-4\.1/ })).toBeVisible()
    expect(api.getOnboardingStatus).toHaveBeenCalledTimes(2)
  } finally { vi.useRealTimers() }
})

it('only reports a model no policy covers, and starts a policy from it', async () => {
  const user = show(reported)
  expect(await screen.findByText('No policy covers this, so nothing was prepared.')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Write a policy for models like this' }))
  expect(await screen.findByRole('heading', { name: 'New onboarding policy' })).toBeVisible()
  expect(screen.getByText('from OpenAI')).toBeVisible()
  expect(screen.getByText('Fictional OpenAI · East US 2 · Production')).toBeVisible()
  expect(screen.getByText('Before you can save: Choose a deployment type.')).toBeVisible()
})

it('writes a summary only when asked', async () => {
  api.getModelSummary.mockResolvedValue({ available: true, unavailableReason: null, outOfDate: false, advisory: null })
  api.writeModelSummary.mockResolvedValue({ available: true, unavailableReason: null, outOfDate: true, advisory: {
    advisorName: 'GPT-4o', generatedAt: '2026-12-22T11:00:00Z', output: { summary: 'A newer chat model.', points: [{ explanation: 'It costs less.' }], missingInformation: ['Retirement date'] },
  } })
  const user = show(view())
  const write = await screen.findByRole('button', { name: 'Write a summary' })
  expect(api.writeModelSummary).not.toHaveBeenCalled()
  await user.click(write)
  expect(await screen.findByText('A newer chat model.')).toBeVisible()
  expect(screen.getByText(/doesn't decide anything\. The facts have changed since\./)).toBeVisible()
})

it('turns watching and automatic deployment on separately', async () => {
  api.getOnboardingStatus.mockResolvedValue({ ...status, settings: { ...status.settings, watchEnabled: false } })
  api.saveOnboardingSettings.mockResolvedValue(status)
  const user = open()
  expect(await screen.findByText(/reads a catalog only when someone selects Discover changes/)).toBeVisible()
  expect(screen.getByText('Off. Every policy asks first, whatever it says.')).toBeVisible()
  await user.click(screen.getByRole('switch', { name: 'Check for new models' }))
  expect(api.saveOnboardingSettings).toHaveBeenCalledWith({ expectedRevision: 3, watchEnabled: true, watchIntervalHours: 24, automationEnabled: false })
  expect(await screen.findByText(/2 endpoints\. Last read/)).toBeVisible()
})

it('lists policies in plain words and deletes one after confirming', async () => {
  const user = open('/models?tab=newModels&view=policies')
  await user.click(await screen.findByRole('button', { name: /GPT-4 family/ }))
  expect(screen.getByText('whose name starts with gpt-4')).toBeVisible()
  expect(screen.getByText('Yes. Prepare a plan and wait for an administrator to approve it')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Delete' }))
  api.deleteOnboardingPolicy.mockResolvedValue(undefined)
  await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
  expect(api.deleteOnboardingPolicy).toHaveBeenCalledWith('policy_1', 2)
})

it('confirms what a policy may do before turning it on, and saves what was read', async () => {
  api.listOnboardingPolicies.mockResolvedValue([{ ...policy, enabled: false, mode: 'autoApply' }])
  api.saveOnboardingPolicy.mockResolvedValue(policy)
  const user = open('/models?tab=newModels&view=policies&mode=edit&selected=policy_1&workbench=/models:newModels')
  await user.click(await screen.findByRole('switch', { name: 'Turn this policy on' }))
  const confirm = await screen.findByRole('dialog', { name: 'Turn on this policy?' })
  expect(confirm).toHaveTextContent('can create billed Azure deployments without asking anyone')
  expect(confirm).toHaveTextContent('Never in production')
  await user.click(within(confirm).getByRole('button', { name: 'Turn on' }))
  await user.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(api.saveOnboardingPolicy).toHaveBeenCalledWith('policy_1', expect.objectContaining({ enabled: true, enableConfirmed: true, expectedRevision: 2, mode: 'autoApply' })))
})

it('previews a saved policy as itself, so its recent deployments count', async () => {
  open('/models?tab=newModels&view=policies&mode=edit&selected=policy_1&workbench=/models:newModels')
  await waitFor(() => expect(api.previewOnboardingPolicy).toHaveBeenCalledWith(expect.objectContaining({ policyId: 'policy_1', enabled: false })))
})

it('asks again when an enabled policy changes, and keeps the change out until Done', async () => {
  api.saveOnboardingPolicy.mockResolvedValue(policy)
  const user = open('/models?tab=newModels&view=policies&mode=edit&selected=policy_1&workbench=/models:newModels')
  await user.click(await screen.findByRole('button', { name: 'Change ask first' }))
  await user.click(screen.getByRole('radio', { name: /No, deploy without asking/ }))
  await user.click(screen.getByRole('button', { name: 'Done' }))
  await user.click(screen.getByRole('button', { name: 'Change safety limits' }))
  await user.clear(screen.getByRole('spinbutton', { name: 'Most for input' }))
  await user.type(screen.getByRole('spinbutton', { name: 'Most for input' }), '1.5')
  await user.click(screen.getByRole('button', { name: 'Done' }))
  expect(await screen.findByText('Only if input costs at most $1.50 per million tokens')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Save' }))
  expect(api.saveOnboardingPolicy).not.toHaveBeenCalled()
  await user.click(within(await screen.findByRole('dialog', { name: 'Save and keep this policy on?' })).getByRole('button', { name: 'Save and keep on' }))
  await waitFor(() => expect(api.saveOnboardingPolicy).toHaveBeenCalledWith('policy_1', expect.objectContaining({
    mode: 'autoApply', guardrails: expect.objectContaining({ maxInputPrice: 1.5 }),
  })))
})
