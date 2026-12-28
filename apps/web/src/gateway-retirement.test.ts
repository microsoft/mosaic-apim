import { describe, expect, it } from 'vitest'
import { currentStep, lookAgainIn, nameList, publicationPath } from './gateway-retirement'
import type { SelfHostedRetirement, SelfHostedRetirementPublication } from './types'

const item = (values: Partial<SelfHostedRetirementPublication> = {}): SelfHostedRetirementPublication => ({
  publicationId: 'pub_1', target: 'model', displayName: 'Plant assistant', state: 'closed', callers: [], canUnpublish: false, ...values,
})
const gone = { cause: 'removed' as const, statements: [], declaredBy: 'admin', declaredAt: '2026-12-24T10:00:00Z', gatewayInApim: true }
const value = (values: Partial<SelfHostedRetirement> = {}): SelfHostedRetirement => ({
  runtimeId: 'runtime_1', gatewayInApim: true, publications: [item()], quietHours: 24, callsCounted: true, approvedModelServers: [], ...values,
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
    ['only its record is left', value({ publications: [item({ state: 'notPublished' })] }), 4],
    ['nothing is left', value({ gone, publications: [] }), 5],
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
  it('follows a run, and otherwise leaves it alone', () => {
    expect(lookAgainIn(value({ publications: [item({ state: 'unpublishing' })] }), now)).toBe(5000)
    expect(lookAgainIn(value(), now)).toBe(false)
    expect(lookAgainIn(undefined, now)).toBe(false)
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
