import { describe, expect, it } from 'vitest'
import { currentStep, lookAgainIn, nameList, publicationPath } from './gateway-retirement'
import type { SelfHostedRetirement, SelfHostedRetirementPublication } from './types'

const item = (values: Partial<SelfHostedRetirementPublication> = {}): SelfHostedRetirementPublication => ({
  publicationId: 'pub_1', target: 'model', displayName: 'Plant assistant', state: 'closed', callers: [], recordOnly: false, grants: 0,
  canUnpublish: false, canRemove: false, ...values,
})
const gone = { cause: 'removed' as const, statements: [], declaredBy: 'admin', declaredAt: '2026-12-24T10:00:00Z', gatewayInApim: true }
const value = (values: Partial<SelfHostedRetirement> = {}): SelfHostedRetirement => ({
  runtimeId: 'runtime_1', gatewayInApim: true, publications: [item()], quietHours: 24, callsCounted: true, approvedModelServers: [], mcpSignInAttached: false, ...values,
})
const waiting = item({ blockedReason: 'goneWaiting' })

describe('currentStep', () => {
  it.each([
    ['someone can still call it', value({ publications: [item({ state: 'enabled' })] }), 1],
    ['an apply is running', value({ publications: [item({ state: 'running' }), item({ canUnpublish: true })] }), 1],
    ['it is closed', value(), 2],
    ['only one of two has a proof run', value({ publications: [item({ canUnpublish: true }), item()] }), 2],
    ['the gateway was deleted while open', value({ publications: [item({ state: 'notAttached' })] }), 2],
    ['the report no longer counts', value({ gone, voided: 'Still running', publications: [waiting] }), 2],
    ['it waits', value({ gone, publications: [waiting] }), 3],
    ['a run was cut off', value({ gone, publications: [item({ state: 'interrupted' })] }), 3],
    ['it can be unpublished', value({ gone, publications: [item({ canUnpublish: true })] }), 4],
    ['a proof run allows it', value({ publications: [item({ canUnpublish: true })] }), 4],
    ['an unpublish is under way', value({ gone, publications: [item({ state: 'unpublishing' })] }), 4],
    ['one waits while an unpublish that removed everything hasn’t finished', value({ gone, publications: [waiting, item({ state: 'unpublishing' })] }), 3],
    ['only its record is left', value({ publications: [item({ state: 'notPublished' })] }), 4],
    ['nothing is left', value({ gone, publications: [] }), 5],
    ['a record has to wait like the rest', value({ gone, publications: [item({ recordOnly: true, blockedReason: 'goneWaiting' })] }), 3],
    ['a record may go', value({ gone, publications: [item({ recordOnly: true, canRemove: true })] }), 4],
    ['only its grants are in the way', value({ publications: [item({ state: 'notPublished', recordOnly: true, grants: 2, blockedReason: 'grantsLeft' })] }), 4],
    ['only the API Management service is in the way', value({ publications: [item({ blockedReason: 'parentReadOnly' })] }), 4],
  ] as const)('when %s', (_, given, step) => expect(currentStep(given)).toBe(step))
})

describe('lookAgainIn', () => {
  const now = Date.parse('2026-12-24T10:00:00Z')
  it('looks as the wait ends, and never overflows a timer', () => {
    const ends = (readyAt: string) => lookAgainIn(value({ gone, publications: [waiting], readyAt }), now)
    expect(ends('2026-12-24T10:01:00Z')).toBe(61_000)
    expect(ends('2027-12-24T10:01:00Z')).toBe(2_147_483_647)
    // The service's clock decides, so a page that's ahead of it keeps asking.
    expect(ends('2026-12-24T09:59:00Z')).toBe(30_000)
  })
  it('looks again while a proof run is what allows it, because that lasts an hour', () => {
    const ready = [item({ canUnpublish: true })]
    expect(lookAgainIn(value({ publications: ready }), now)).toBe(60_000)
    expect(lookAgainIn(value({ publications: [item({ canUnpublish: true }), item()] }), now)).toBe(60_000)
    expect(lookAgainIn(value({ publications: [item({ recordOnly: true, canRemove: true })] }), now)).toBe(60_000)
    expect(lookAgainIn(value({ gone, publications: ready, readyAt: '2026-12-24T12:00:00Z' }), now)).toBe(60_000)
    expect(lookAgainIn(value({ gone, publications: ready, readyAt: '2026-12-24T09:00:00Z' }), now)).toBe(false)
  })
  it('follows a run, less often once it looks cut off, and otherwise leaves it alone', () => {
    expect(lookAgainIn(value({ publications: [item({ state: 'unpublishing', runStartedAt: '2026-12-24T09:59:00Z' })] }), now)).toBe(5000)
    expect(lookAgainIn(value({ publications: [item({ state: 'running', runStartedAt: '2026-12-24T09:00:00Z' })] }), now)).toBe(60_000)
    expect(lookAgainIn(value(), now)).toBe(false)
    expect(lookAgainIn(undefined, now)).toBe(false)
  })
  it.each(['notAttached', 'enabled', 'answered'] as const)('follows whatever holds the lock of one that is %s, until it lets go', (state) => {
    const held = (runStartedAt: string | null) => lookAgainIn(value({ gone, readyAt: '2026-12-24T09:00:00Z', publications: [item({ state, runStartedAt })] }), now)
    expect(held('2026-12-24T09:59:00Z')).toBe(5000)
    expect(held('2026-12-24T09:50:01Z')).toBe(5000)
    expect(held('2026-12-24T09:50:00Z')).toBe(60_000)
    expect(held(null)).toBe(false)
  })
  it('doesn’t wait for a run that was cut off, because only an operator ends that', () => {
    const cutOff = item({ state: 'interrupted', runStartedAt: '2026-12-24T09:59:00Z' })
    expect(lookAgainIn(value({ publications: [cutOff] }), now)).toBe(false)
    expect(lookAgainIn(value({ publications: [cutOff, item({ state: 'notAttached', runStartedAt: '2026-12-24T09:00:00Z' })] }), now)).toBe(60_000)
  })
})

it('names a few people and counts the rest', () => {
  expect(nameList(['Ann'])).toBe('Ann')
  expect(nameList(['Ann', 'Ben', 'Cy'], 3)).toBe('Ann, Ben and Cy')
  expect(nameList(['Ann', 'Ben', 'Cy', 'Di', 'Ed'], 3)).toBe('Ann, Ben and 3 more')
})

it('opens a publication where it is managed', () => {
  expect(publicationPath(item({ target: 'mcp', publicationId: 'a b' }))).toBe('/mcps?tab=published&selected=a%20b')
})
