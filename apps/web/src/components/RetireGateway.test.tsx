import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Gateway, SelfHostedGateway, SelfHostedRetirement, SelfHostedRetirementPublication } from '../types'
import { SelfHostedGateways } from './SelfHostedGateways'
import { useWorkbenchLocation } from './useWorkbenchLocation'

const api = {
  listSelfHostedGateways: vi.fn(), getSelfHostedRetirement: vi.fn(), reportSelfHostedGone: vi.fn(),
  withdrawSelfHostedGone: vi.fn(), removeSelfHostedGateway: vi.fn(), recordSelfHostedEvidence: vi.fn(),
  getSelfHostedEvidence: vi.fn(), getRuntimeUsage: vi.fn(), listModelEndpoints: vi.fn(),
  deletePublication: vi.fn(), deleteMcpPublication: vi.fn(), planUnpublishPublication: vi.fn(),
  unpublishPublication: vi.fn(), getPublishRun: vi.fn(),
}
vi.mock('../api', () => ({ useMosaicApi: () => api, ApiError: class extends Error {} }))

const HOUR = 3_600_000
const ago = (hours: number) => new Date(Date.now() - hours * HOUR).toISOString()
const shown = (value: string) => new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const parent = { id: 'gateway_1', name: 'Field Lab APIM', managementMode: 'manage', capabilities: { skuName: 'Developer' } } as Gateway
const runtime = {
  id: 'runtime_1', parentGatewayId: 'gateway_1', gatewayName: 'plant-edge', imageVersion: '2.13.2', createdAt: ago(900),
} as SelfHostedGateway
const assistant = (values: Partial<SelfHostedRetirementPublication> = {}): SelfHostedRetirementPublication => ({
  publicationId: 'pub_1', target: 'model', displayName: 'Plant assistant', state: 'closed', since: ago(1),
  callers: ['Megan Bowen', 'Adele Vance'], canUnpublish: false, blockedReason: 'localGatewayNotFenced', ...values,
})
const closed: SelfHostedRetirement = {
  runtimeId: 'runtime_1', gone: null, gatewayInApim: true, publications: [assistant()], readyAt: ago(-23),
  quietHours: 24, callsCounted: true, approvedModelServers: [],
}
const gone = {
  cause: 'clusterDeleted' as const, statements: ['noCopyRunning' as const], declaredBy: 'admin', declaredAt: ago(0.5), gatewayInApim: true,
}
const waiting: SelfHostedRetirement = { ...closed, gone, publications: [assistant({ blockedReason: 'goneWaiting', blockedMessage: 'Not yet.' })] }

function Page() {
  const location = useLocation()
  return <><SelfHostedGateways parents={[parent]} workbench={useWorkbenchLocation({ section: 'self-hosted' })} />
    <output aria-label="Address">{location.pathname}{location.search}</output></>
}
const start = '/gateways?tab=self-hosted&service=gateway_1&selected=runtime_1'
function show(value: SelfHostedRetirement, address = `${start}&mode=edit`) {
  api.getSelfHostedRetirement.mockResolvedValue(value)
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}>
    <MemoryRouter initialEntries={[address]}><Page /></MemoryRouter>
  </QueryClientProvider>)
}
/** The step to take now, once the page knows. */
const now = () => waitFor(() => {
  const step = document.querySelector<HTMLElement>('[aria-current="step"]')
  expect(step).not.toBeNull()
  return within(step!)
})
const title = async () => (await now()).getByRole('heading').textContent

describe('RetireGateway', () => {
  beforeEach(() => {
    Object.values(api).forEach((mock) => mock.mockReset())
    api.listSelfHostedGateways.mockResolvedValue([runtime])
    api.getSelfHostedEvidence.mockResolvedValue({ runtimeId: 'runtime_1', publications: [], records: [] })
    api.getRuntimeUsage.mockResolvedValue({ state: 'notCounted', canCount: true })
    api.listModelEndpoints.mockResolvedValue([])
  })

  it('opens from the gateway at an address to come back to', async () => {
    show(closed, start)
    expect(screen.queryByRole('button', { name: 'Forget runtime' })).not.toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: 'Retire this gateway' }))
    expect(await screen.findByRole('heading', { name: 'Retire plant-edge' })).toBeVisible()
    expect(screen.getByLabelText('Address')).toHaveTextContent(/service=gateway_1.*selected=runtime_1.*mode=edit/)
    await userEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(await screen.findByRole('heading', { name: 'plant-edge' })).toBeVisible()
  })

  it('says on the gateway that it was reported, and leads back to where that got to', async () => {
    api.listSelfHostedGateways.mockResolvedValue([{ ...runtime, gone }])
    show(waiting, start)
    const list = await screen.findByRole('list', { name: 'Registered self-hosted gateways' })
    expect(within(list).getByText('Reported as gone')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Continue retiring' }))
    expect(await title()).toMatch(/^Wait until/)
  })

  it('starts with who can still call it, and where to turn that off', async () => {
    show({ ...closed, readyAt: null, publications: [assistant({ state: 'enabled', since: null }), assistant({ publicationId: 'pub_2', target: 'mcp', displayName: 'Work orders' })] })
    const step = await now()
    expect(step.getByRole('heading')).toHaveTextContent('Turn off everyone’s access')
    expect(step.getByText('Megan Bowen and Adele Vance can call it')).toBeVisible()
    expect(step.getByRole('link', { name: 'Open Plant assistant' })).toHaveAttribute('href', '/models?tab=published&selected=pub_1')
    expect(step.queryByText('Work orders')).not.toBeInTheDocument()
    expect(screen.queryByRole('radio')).not.toBeInTheDocument()
  })

  it('reports a gateway only once everything has been said', async () => {
    api.reportSelfHostedGone.mockResolvedValue({ ...runtime, gone })
    show(closed)
    await userEvent.click(await screen.findByRole('radio', { name: 'No, it no longer exists' }))
    expect(screen.getByText(`Plant assistant was closed to everyone on ${shown(closed.publications[0].since!)}.`)).toBeVisible()
    expect(screen.getByText('No call or proof run has been seen since then.')).toBeVisible()
    expect(screen.getByText(/cut off from Azure before it was closed, it still answers Megan Bowen and Adele Vance/)).toBeVisible()
    expect(screen.getByText(`You can then unpublish from ${shown(closed.readyAt!)}.`)).toBeVisible()

    const report = screen.getByRole('button', { name: 'Report as gone' })
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'What happened to it?' }), 'Its cluster was deleted')
    await userEvent.click(screen.getByRole('checkbox', { name: 'No copy of plant-edge is running' }))
    await userEvent.type(screen.getByRole('textbox', { name: 'Type plant-edge to confirm' }), 'plant-edg')
    expect(report).toBeDisabled()
    await userEvent.type(screen.getByRole('textbox', { name: 'Type plant-edge to confirm' }), 'e')
    expect(report).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox', { name: 'The Azure portal shows no connected instance of it' }))
    api.getSelfHostedRetirement.mockResolvedValue(waiting)
    await userEvent.click(report)
    expect(api.reportSelfHostedGone).toHaveBeenCalledWith('gateway_1', 'runtime_1', {
      gatewayName: 'plant-edge', cause: 'clusterDeleted', noCopyRunning: true, noInstanceInPortal: true,
    })
    await waitFor(async () => expect(await title()).toBe(`Wait until ${shown(waiting.readyAt!)}`))
    expect(screen.getByRole('heading', { name: /^Wait until/ })).toHaveFocus()
    expect(screen.getByRole('progressbar', { name: 'Time waited' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Unpublish Plant assistant' })).toBeDisabled()
  })

  it('keeps what was typed when MOSAIC refuses the report', async () => {
    api.reportSelfHostedGone.mockRejectedValue(new Error('A run on this gateway started or finished.'))
    show(closed)
    await userEvent.click(await screen.findByRole('radio', { name: 'No, it no longer exists' }))
    await userEvent.selectOptions(screen.getByRole('combobox'), 'lost')
    for (const box of screen.getAllByRole('checkbox')) await userEvent.click(box)
    await userEvent.type(screen.getByRole('textbox'), 'plant-edge')
    await userEvent.click(screen.getByRole('button', { name: 'Report as gone' }))
    expect(await screen.findByText(/A run on this gateway started or finished/)).toBeVisible()
    expect(screen.getByRole('textbox')).toHaveValue('plant-edge')
  })

  it('warns more plainly when the gateway was deleted while people had access', async () => {
    api.reportSelfHostedGone.mockResolvedValue({ ...runtime, gone })
    show({ ...closed, gatewayInApim: false, readyAt: null, callsCounted: false, publications: [assistant({ state: 'notAttached', since: null })] })
    expect(await screen.findByRole('heading', { name: 'Access can’t be turned off here' })).toBeVisible()
    await userEvent.click(screen.getByRole('radio', { name: 'No, it no longer exists' }))
    expect(screen.getByText(/API Management no longer has plant-edge, so MOSAIC can’t close Plant assistant/)).toBeVisible()
    expect(screen.getByText(/If one is, it still answers Megan Bowen and Adele Vance/)).toBeVisible()
    expect(screen.getByText(/isn’t counting calls on this gateway/)).toBeVisible()
    expect(screen.getByText('You can unpublish 24 hours after you report it.')).toBeVisible()
    expect(screen.queryByRole('checkbox', { name: /Azure portal/ })).not.toBeInTheDocument()
    await userEvent.selectOptions(screen.getByRole('combobox'), 'removed')
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.type(screen.getByRole('textbox'), 'plant-edge')
    await userEvent.click(screen.getByRole('button', { name: 'Report as gone' }))
    expect(api.reportSelfHostedGone.mock.calls[0][2]).toEqual({ gatewayName: 'plant-edge', cause: 'removed', noCopyRunning: true })
  })

  it('doesn’t offer the report when the gateway answered after it was closed', async () => {
    const answeredAt = ago(0.2)
    show({ ...closed, publications: [assistant({ state: 'answered', answeredAt })] })
    await userEvent.click(await screen.findByRole('radio', { name: 'No, it no longer exists' }))
    expect(screen.getByText(new RegExp(`still running on ${shown(answeredAt)}`))).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Report as gone' })).not.toBeInTheDocument()
  })

  it('takes a proof run from a gateway that still runs, with no wait', async () => {
    show(closed)
    await userEvent.click(await screen.findByRole('radio', { name: /^Yes\./ }))
    expect(screen.getByRole('button', { name: 'Record proof run' })).toBeVisible()
    api.recordSelfHostedEvidence.mockResolvedValue({})
    api.getSelfHostedRetirement.mockResolvedValue({ ...closed, publications: [assistant({ state: 'answered', canUnpublish: true, blockedReason: null })] })
    const report = new File([JSON.stringify({ format: 'mosaic-self-hosted-proof/1' })], 'proof.json', { type: 'application/json' })
    await userEvent.upload(screen.getByLabelText('Proof run report (.json)'), report)
    expect(await screen.findByRole('heading', { name: 'A proof run shows it refuses everyone' })).toBeVisible()
    expect(screen.getByText('Not needed after a proof run.')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Unpublish Plant assistant' })).toBeEnabled()
  })

  it('withdraws a report that no longer counts', async () => {
    api.withdrawSelfHostedGone.mockResolvedValue(undefined)
    show({ ...waiting, voided: 'This gateway was still running on 24 December 2026', publications: [assistant({ blockedReason: 'goneReportVoided' })] })
    expect(await title()).toBe('The report no longer counts')
    await userEvent.click(screen.getByRole('button', { name: 'Withdraw report' }))
    const dialog = await screen.findByRole('alertdialog')
    api.getSelfHostedRetirement.mockResolvedValue(closed)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Withdraw report' }))
    expect(api.withdrawSelfHostedGone).toHaveBeenCalledWith('gateway_1', 'runtime_1')
    await waitFor(async () => expect(await title()).toBe('Is it still running?'))
  })

  it.each([
    ['a gateway that took its name', assistant({ blockedReason: 'goneGatewayReplaced', blockedMessage: 'Detach it in the Azure portal.' }), /Detach it in the Azure portal/],
    ['a run that was cut off', assistant({ state: 'interrupted', since: null, blockedReason: null }), /The last run on Plant assistant was cut off/],
  ])('says what is in the way: %s', async (_, publication, message) => {
    show({ ...waiting, readyAt: null, publications: [publication] })
    const step = await now()
    expect(step.getByRole('heading')).toHaveTextContent('Something is in the way')
    expect(step.getByText(message)).toBeVisible()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  })

  it('unpublishes with the usual review, then removes the record', async () => {
    api.planUnpublishPublication.mockReturnValue(new Promise(() => undefined))
    api.deletePublication.mockResolvedValue(undefined)
    show({ ...waiting, publications: [assistant({ canUnpublish: true, blockedReason: null }), assistant({ publicationId: 'pub_2', displayName: 'Old chat', state: 'notPublished' })] })
    expect(await title()).toBe('Unpublish what’s on it')
    await userEvent.click(screen.getByRole('button', { name: 'Remove the record of Old chat' }))
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove record' }))
    expect(api.deletePublication).toHaveBeenCalledWith('pub_2')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    await userEvent.click(screen.getByRole('button', { name: 'Unpublish Plant assistant' }))
    expect(await screen.findByRole('alertdialog', { name: /Unpublish Plant assistant/ })).toBeVisible()
    expect(api.planUnpublishPublication).toHaveBeenCalledWith('pub_1')
  })

  it.each([
    ['on the next thing to do for it', [assistant({ state: 'notPublished' })], 'button', 'Remove the record of Plant assistant'],
    ['on the next step once nothing is left', [], 'heading', 'Forget the gateway'],
  ] as const)('leaves the keyboard %s after an unpublish', async (_, publications, role, name) => {
    const run = { id: 'run_1', planId: 'plan_1', status: 'succeeded', steps: [], orphanedResources: [], errors: [], rolledBack: false }
    api.planUnpublishPublication.mockResolvedValue({ id: 'plan_1', operation: 'unpublish', steps: [], facets: [], warnings: [] })
    api.unpublishPublication.mockResolvedValue(run)
    api.getPublishRun.mockResolvedValue(run)
    show({ ...waiting, publications: [assistant({ canUnpublish: true, blockedReason: null })] })
    await userEvent.click(await screen.findByRole('button', { name: 'Unpublish Plant assistant' }))
    const confirm = await screen.findByRole('button', { name: 'Unpublish model' })
    api.getSelfHostedRetirement.mockResolvedValue({ ...waiting, publications: [...publications] })
    await userEvent.click(confirm)
    await screen.findByText('Unpublish finished')
    const dialog = screen.getByRole('alertdialog')
    await waitFor(() => expect(api.getSelfHostedRetirement).toHaveBeenCalledTimes(2))
    expect(dialog).toContainElement(document.activeElement as HTMLElement)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.getByRole(role, { name })).toHaveFocus())
  })

  it('leaves the keyboard on the next step after removing the last record', async () => {
    api.deletePublication.mockResolvedValue(undefined)
    show({ ...waiting, publications: [assistant({ state: 'notPublished' })] })
    await userEvent.click(await screen.findByRole('button', { name: 'Remove the record of Plant assistant' }))
    api.getSelfHostedRetirement.mockResolvedValue({ ...waiting, publications: [] })
    await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Remove record' }))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Forget the gateway' })).toHaveFocus())
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('forgets the gateway last, and goes back to the list', async () => {
    api.removeSelfHostedGateway.mockResolvedValue(undefined)
    show({ ...waiting, publications: [] })
    expect(await title()).toBe('Forget the gateway')
    api.listSelfHostedGateways.mockResolvedValue([])
    await userEvent.click(screen.getByRole('button', { name: 'Forget plant-edge' }))
    expect(api.removeSelfHostedGateway).toHaveBeenCalledWith('gateway_1', 'runtime_1')
    expect(await screen.findByText('No self-hosted gateways registered')).toBeVisible()
    expect(screen.getByLabelText('Address')).not.toHaveTextContent('selected=')
  })

  it('has one step for a gateway nothing is published on, after its model servers', async () => {
    show({ ...closed, publications: [], approvedModelServers: ['Plant vLLM'] })
    expect(await screen.findByRole('heading', { name: 'Nothing is published here' })).toBeVisible()
    expect(screen.getByText(/Remove Plant vLLM first: it’s approved for/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Forget plant-edge' })).toBeDisabled()
    expect(screen.queryByRole('radio')).not.toBeInTheDocument()
  })

  it('offers another try when MOSAIC couldn’t check', async () => {
    api.getSelfHostedRetirement.mockRejectedValueOnce(new Error('Azure didn’t answer.'))
    api.getSelfHostedRetirement.mockResolvedValue(closed)
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[`${start}&mode=edit`]}><Page /></MemoryRouter></QueryClientProvider>)
    expect(await screen.findByText(/Azure didn’t answer/)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await title()).toBe('Is it still running?')
  })
})
