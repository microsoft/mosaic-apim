import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SelfHostedCheckState, SelfHostedRuntimeReview } from '../types'
import { RuntimeEvidence } from './RuntimeEvidence'

const api = { recordSelfHostedEvidence: vi.fn() }
vi.mock('../api', () => ({ useMosaicApi: () => api }))

const names = ['ingress', 'topology', 'backend', 'policy', 'telemetry'] as const
const checks = (state: SelfHostedCheckState['state'], only: readonly string[] = names): SelfHostedCheckState[] =>
  names.map((check, index) => ({
    check, neededFor: index < 2 ? 'qualifying' : 'open',
    ...(only.includes(check)
      ? { state, checkedAt: '2026-12-19T14:20:00Z', expiresAt: '2027-01-18T14:20:00Z' } : { state: 'unproven' }),
  }))
const review: SelfHostedRuntimeReview = {
  runtimeId: 'runtime_1', gatewayName: 'plant-edge', imageVersion: '2.13.2',
  ingressOrigin: 'https://plant.edge.example.test', parentName: 'Field Lab APIM', parentResourceId: '/apim',
  apiName: 'chat', associationId: '/link', bindingId: '/binding', operationPath: '/chat',
  blockers: [], stage: 'closed', appliedStage: null, narrowing: false,
  checks: checks('unproven'), limits: ['tokenLimit'], observedLimits: [],
}
const onRecorded = vi.fn()
function show(changes: Partial<SelfHostedRuntimeReview> = {}) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false } } })}>
    <RuntimeEvidence gatewayId="gateway_1" runtime={{ ...review, ...changes }} onRecorded={onRecorded} />
  </QueryClientProvider>)
}
const report = (value: unknown) => new File([JSON.stringify(value)], 'proof.json', { type: 'application/json' })

describe('RuntimeEvidence', () => {
  beforeEach(() => { api.recordSelfHostedEvidence.mockReset(); onRecorded.mockReset() })

  it('says a first plan attaches closed, and offers no recording until it is applied', () => {
    show()
    expect(screen.getByText('Apply attaches this API closed')).toBeVisible()
    expect(within(screen.getByRole('list', { name: 'Stages' })).getByText(/Attached closed/).closest('li'))
      .toHaveAttribute('aria-current', 'step')
    expect(screen.getAllByText('Not proven')).toHaveLength(5)
    expect(screen.queryByRole('button', { name: 'Record proof run' })).not.toBeInTheDocument()
  })

  it('limits a qualifying plan to the administrator and shows when each check was measured', () => {
    show({ stage: 'qualifying', appliedStage: 'closed', checks: checks('confirmed', ['ingress', 'topology']) })
    expect(screen.getByText('Apply is allowed for your own grant only')).toBeVisible()
    expect(screen.getByText('Qualifying · 2 of 5 confirmed')).toBeVisible()
    expect(within(screen.getByRole('row', { name: /Local ingress/ })).getByText('Confirmed')).toBeVisible()
    expect(within(screen.getByRole('row', { name: /Backend identity/ })).getByText('Not proven')).toBeVisible()
  })

  it('says what a private model server’s checks measure, including its network boundary', () => {
    show({
      privateBackend: { server: 'nim', address: 'nim.plant.internal:8443', protection: 'networkBoundary' },
      checks: [...checks('unproven'), { check: 'boundary', neededFor: 'open', state: 'failed' }],
    })
    expect(within(screen.getByRole('row', { name: /Network boundary/ })).getByText('Failed')).toBeVisible()
    expect(screen.getByRole('row', { name: /Model server.*checks no credential/ })).toBeVisible()
    expect(screen.queryByText(/its own workload identity/)).not.toBeInTheDocument()
  })

  it('lists what blocks opening, and names a limit nobody has seen enforced', () => {
    show({ stage: 'open', appliedStage: 'qualifying', checks: checks('confirmed'), blockers: ['No proof run has seen it.'] })
    expect(screen.getByText('Apply blocked')).toBeVisible()
    expect(screen.getByText('No proof run has seen it.')).toBeVisible()
    expect(screen.getByText('Not seen working yet: tokens-per-minute limit')).toBeVisible()
    expect(screen.queryByText('Every check is confirmed')).not.toBeInTheDocument()
  })

  it('does not present removing access as a proven runtime', () => {
    show({ stage: 'open', appliedStage: 'open', narrowing: true, checks: checks('expired') })
    expect(screen.getByText('This plan only removes access')).toBeVisible()
    expect(screen.getAllByText('Expired')).toHaveLength(5)
    expect(screen.queryByText('Every check is confirmed')).not.toBeInTheDocument()
  })

  it('records only the report fields MOSAIC keeps, then asks for a fresh plan', async () => {
    api.recordSelfHostedEvidence.mockResolvedValue({ id: 'evidence_1' })
    show({ appliedStage: 'closed' })
    await userEvent.upload(screen.getByLabelText('Proof run report (.json)'), report({
      format: 'mosaic-self-hosted-proof/1', publicationId: 'publication_1', rulesRevision: 'self-hosted-chat/2',
      evidenceScope: 'a'.repeat(64), checkedAt: '2026-12-22T10:00:00Z', results: { ingress: 'confirmed' },
      fence: 'notRun', observedLimits: [], steps: { S1: 'confirmed' }, verifierVersion: '1.0', note: 'stays here',
    }))
    expect(await screen.findByText('Proof run recorded.')).toBeVisible()
    const [gateway, runtime, sent] = api.recordSelfHostedEvidence.mock.calls[0]
    expect([gateway, runtime]).toEqual(['gateway_1', 'runtime_1'])
    expect(sent).toMatchObject({ publicationId: 'publication_1', results: { ingress: 'confirmed' } })
    expect(sent.reportSha256).toMatch(/^[0-9a-f]{64}$/)
    expect(sent).not.toHaveProperty('note')
    expect(onRecorded).toHaveBeenCalledOnce()
  })

  it('refuses a file that is not a report without calling MOSAIC', async () => {
    show({ appliedStage: 'closed' })
    await userEvent.upload(screen.getByLabelText('Proof run report (.json)'), report({ hello: 'world' }))
    expect(await screen.findByText(/not a proof run report/)).toBeVisible()
    expect(api.recordSelfHostedEvidence).not.toHaveBeenCalled()
  })
})
