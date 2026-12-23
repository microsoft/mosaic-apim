import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { RuntimeUsage as Usage, RuntimeUsageCheck, SelfHostedGateway } from '../types'
import { RuntimeUsage } from './RuntimeUsage'

const api = {
  getRuntimeUsage: vi.fn(), getRuntimeUsageResources: vi.fn(), checkRuntimeUsage: vi.fn(),
  countRuntimeUsage: vi.fn(), stopRuntimeUsage: vi.fn(),
}
vi.mock('../api', () => ({ useMosaicApi: () => api }))

const id = (name: string) => `/subscriptions/s/resourceGroups/rg/providers/Microsoft.Insights/components/${name}`
const lab = { resourceId: id('appi-field-lab'), name: 'appi-field-lab' }
const shared = { resourceId: id('appi-shared'), name: 'appi-shared' }
const runtime = { id: 'runtime_1', parentGatewayId: 'gateway_1', gatewayName: 'plant-edge' } as SelfHostedGateway
const off: Usage = {
  gatewayId: 'gateway_1', runtimeId: 'runtime_1', state: 'notCounted', canCount: true, source: null,
  sourceSetAt: null, historyDays: 90, totals: null, rollup: null,
}
const on: Usage = {
  ...off, state: 'counted', source: lab, sourceSetAt: '2026-12-01T09:00:00Z',
  totals: { days: 30, requests: 12840, totalTokens: 9_200_000, lastCallAt: '2026-12-22T14:05:00Z' },
}
const passing: RuntimeUsageCheck[] = [
  { id: 'access', status: 'ok', title: 'MOSAIC can read it', detail: 'Hidden while it passes' },
  { id: 'calls', status: 'ok', title: 'Calls are arriving', detail: 'Hidden while it passes' },
]
const denied: RuntimeUsageCheck[] = [{
  id: 'access', status: 'error', title: 'MOSAIC can’t read it yet',
  detail: 'Give MOSAIC’s identity Monitoring Reader on appi-field-lab.', command: 'az role assignment create',
}]
const checked = (checks: RuntimeUsageCheck[]) =>
  ({ source: lab, ready: checks.every((item) => item.status === 'ok'), checkedAt: '2026-12-22T15:00:00Z', checks })

function show() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}>
    <RuntimeUsage runtime={runtime} />
  </QueryClientProvider>)
}
const setUp = async (name = 'Set up usage reporting') => {
  show()
  await userEvent.click(await screen.findByRole('button', { name }))
}

describe('RuntimeUsage', () => {
  beforeEach(() => {
    Object.values(api).forEach((mock) => mock.mockReset())
    api.getRuntimeUsage.mockResolvedValue(off)
    api.getRuntimeUsageResources.mockResolvedValue({ resources: [lab, shared], problem: null })
    api.checkRuntimeUsage.mockResolvedValue(checked(passing))
  })

  it('says calls are missing until reporting is set up', async () => {
    show()
    expect(await screen.findByText('Not counted')).toBeVisible()
    expect(screen.getByText('Calls here are missing from usage, cost and budgets.')).toBeVisible()
  })

  it('shows what was reported as a minimum, and where it is read from', async () => {
    api.getRuntimeUsage.mockResolvedValue(on)
    show()
    expect(await screen.findByText('Counted')).toBeVisible()
    expect(screen.getByText('At least 12,840')).toBeVisible()
    expect(screen.getByText('At least 9.2M')).toBeVisible()
    expect(screen.getByText('appi-field-lab')).toHaveAttribute('title', lab.resourceId)
  })

  it('starts counting from the resource API Management already uses', async () => {
    api.countRuntimeUsage.mockResolvedValue({ ...on, state: 'starting' })
    await setUp()
    expect(await screen.findByRole('combobox', { name: 'Application Insights resource' })).toHaveDisplayValue('appi-field-lab')
    expect(await screen.findByText('Calls are arriving')).toBeVisible()
    expect(screen.getAllByRole('img', { name: 'Passed' })).toHaveLength(2)
    expect(screen.queryByText('Hidden while it passes')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Stop counting' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Start counting this gateway' }))
    expect(api.countRuntimeUsage).toHaveBeenCalledWith('gateway_1', 'runtime_1', lab.resourceId)
    expect(await screen.findByText('Starting')).toBeVisible()
    expect(screen.getByText(/reading back up to 90 days/)).toBeVisible()
  })

  it('moves on from starting by itself', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      api.getRuntimeUsage.mockResolvedValueOnce({ ...on, state: 'starting' }).mockResolvedValue(on)
      show()
      expect(await screen.findByText('Starting')).toBeVisible()
      await vi.advanceTimersByTimeAsync(15_000)
      expect(await screen.findByText('Counted')).toBeVisible()
      await vi.advanceTimersByTimeAsync(60_000)
      expect(api.getRuntimeUsage).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('waits for something to be published', async () => {
    api.getRuntimeUsage.mockResolvedValue({ ...on, state: 'waiting' })
    show()
    expect(await screen.findByText('Waiting')).toBeVisible()
    expect(screen.getByText(/Nothing is published on this gateway yet/)).toBeVisible()
    expect(screen.queryByText('Last call reported')).not.toBeInTheDocument()
  })

  it('checks whichever resource is chosen', async () => {
    await setUp()
    await userEvent.selectOptions(await screen.findByRole('combobox'), 'appi-shared')
    await waitFor(() => expect(api.checkRuntimeUsage).toHaveBeenLastCalledWith('gateway_1', 'runtime_1', shared.resourceId))
  })

  it('names what to fix without standing in the way', async () => {
    api.checkRuntimeUsage.mockResolvedValue(checked(denied))
    await setUp()
    expect(await screen.findByRole('img', { name: 'Problem' })).toBeVisible()
    expect(screen.getByText(/Monitoring Reader on appi-field-lab/)).toBeVisible()
    expect(screen.getByText('az role assignment create')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start counting this gateway' })).toBeEnabled()

    api.checkRuntimeUsage.mockResolvedValue(checked(passing))
    await userEvent.click(screen.getByRole('button', { name: 'Check again' }))
    expect(await screen.findByText('MOSAIC can read it')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Check again' })).not.toBeInTheDocument()
  })

  it('takes a resource ID when API Management names none, and checks it before it can be used', async () => {
    api.getRuntimeUsageResources.mockResolvedValue({ resources: [], problem: 'API Management has no Application Insights setting.' })
    await setUp()
    expect(await screen.findByText('API Management has no Application Insights setting.')).toBeVisible()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    const start = screen.getByRole('button', { name: 'Start counting this gateway' })
    await userEvent.type(screen.getByRole('textbox', { name: 'Application Insights resource ID' }), ` ${shared.resourceId} `)
    expect(api.checkRuntimeUsage).not.toHaveBeenCalled()
    expect(start).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Check' }))
    expect(api.checkRuntimeUsage).toHaveBeenCalledWith('gateway_1', 'runtime_1', shared.resourceId)
    await waitFor(() => expect(start).toBeEnabled())
  })

  it('refuses a resource the server can’t accept', async () => {
    api.checkRuntimeUsage.mockRejectedValue(new Error('Expected an Application Insights resource ID'))
    await setUp()
    expect(await screen.findByText('Expected an Application Insights resource ID')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Start counting this gateway' })).toBeDisabled()
  })

  it('changes or stops a source, keeping what was counted', async () => {
    api.getRuntimeUsage.mockResolvedValue({ ...on, source: shared })
    api.getRuntimeUsageResources.mockResolvedValue({ resources: [lab], problem: null })
    api.stopRuntimeUsage.mockResolvedValue(off)
    await setUp('Change')
    // The current resource stays on the list even once API Management sends elsewhere.
    expect(await screen.findByRole('combobox')).toHaveDisplayValue('appi-shared')
    expect(screen.getByRole('button', { name: 'Use this resource' })).toBeDisabled()
    expect(screen.getByText('Calls already counted are kept.')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Stop counting' }))
    expect(api.stopRuntimeUsage).toHaveBeenCalledWith('gateway_1', 'runtime_1')
    expect(await screen.findByText('Not counted')).toBeVisible()
  })

  it('says why new calls stopped being counted, and keeps the figures', async () => {
    api.getRuntimeUsage.mockResolvedValue({ ...on, state: 'failing', rollup: { lastError: 'MOSAIC’s identity needs Monitoring Reader' } })
    show()
    const panel = await screen.findByRole('region', { name: 'Usage reporting' })
    expect(within(panel).getByText('New calls aren’t being counted')).toBeVisible()
    expect(within(panel).getByText('MOSAIC’s identity needs Monitoring Reader')).toBeVisible()
    expect(within(panel).getByText('At least 12,840')).toBeVisible()
  })

  it('offers nothing to set up where MOSAIC reads no telemetry', async () => {
    api.getRuntimeUsage.mockResolvedValue({ ...off, canCount: false })
    show()
    expect(await screen.findByText(/doesn’t read gateway telemetry/)).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
