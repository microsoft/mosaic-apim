import { describe, expect, it } from 'vitest'
import { notificationTarget } from './admin-governance'
import {
  type AdoptionBounds, type AdoptionDecision, type AdoptionRule, type AdoptionSettings, allowedClasses, boundsDraft, boundsProblem, boundsToSave,
  limitsSentence, limitsToCopy, previewSays, ruleDraft, rulesProblem, rulesToSave, sameRules, wholeNumber,
} from './adoption'

const rule: AdoptionRule = {
  name: 'Small models', classes: ['small'], providers: ['anthropic'], mode: 'hold', access: 'automatic',
  limits: {
    kind: 'explicit',
    person: { tokensPerMinute: 1000, tokenQuota: 5000, tokenQuotaPeriod: 'Daily', callsPerMinute: null, callQuota: null, callQuotaPeriod: null },
    pool: { monthlyTokens: 2_000_000, monthlyCalls: null },
  },
}
const copy: AdoptionRule = { ...rule, name: 'Copied', limits: { kind: 'copy', resource: { kind: 'modelApi', id: 'mini' } } }
const bounds: AdoptionBounds = {
  classes: [{ classKey: 'small', most: 'add' }, { classKey: 'frontier', most: 'hold' }], automaticAccessAllowed: true, productionAllowed: false,
  pooledQuotaRequired: true, budgetRequired: false, maxAdds: 3, maxPersonTokensPerMinute: 50_000, maxPersonMonthlyTokens: null, maxPersonCallsPerMinute: null,
  maxPersonMonthlyCalls: null, maxPooledMonthlyTokens: null, maxPooledMonthlyCalls: null, maxInputPrice: 2.5, maxOutputPrice: 0, maxMonthlyCost: null,
}
const decision = (outcome: AdoptionDecision['outcome'], ...checks: [string, 'hold' | 'block', string][]): AdoptionDecision =>
  ({ outcome, reason: null, checks: checks.map(([code, result, message]) => ({ code, result, message })) })

describe('rules for new models', () => {
  it('saves a rule as it was read', () => {
    const drafts = [ruleDraft('a', rule), ruleDraft('b', copy)]
    expect(rulesProblem(drafts)).toBeNull()
    expect(rulesToSave(drafts, false)).toEqual([rule, copy])
    // In General a rule only sets limits.
    expect(rulesToSave(drafts, true).map((item) => item.access)).toEqual([null, null])
  })

  it('says what is missing, and which rule it is', () => {
    const good = ruleDraft('a', rule)
    expect(rulesProblem([{ ...good, name: ' ' }])).toBe('Rule 1 needs a name.')
    expect(rulesProblem([good, { ...good, name: 'SMALL models' }])).toMatch('Two rules are called SMALL models')
    expect(rulesProblem([{ ...good, classes: [] }])).toBe('Choose at least one class for Small models.')
    expect(rulesProblem([{ ...good, monthlyTokens: '1.5' }])).toMatch('whole numbers above zero')
    expect(rulesProblem([{ ...good, tokensPerMinute: '', tokenQuota: '', monthlyTokens: '' }])).toBe('Small models needs at least one limit.')
    expect(rulesProblem([])).toBeNull()
  })

  it('takes only whole numbers above zero', () => {
    expect(['', ' 12 ', '1,000', '12,000,000', '0', '-1', '1e3', '1.5', '1,5', '10,00', '99999999999999999999'].map(wholeNumber))
      .toEqual([null, 12, 1000, 12_000_000, undefined, undefined, undefined, undefined, undefined, undefined, undefined])
  })

  it('compares rules by what they say', () => {
    expect(sameRules([ruleDraft('a', rule)], [ruleDraft('b', rule)])).toBe(true)
    expect(sameRules([ruleDraft('a', rule)], [{ ...ruleDraft('a', rule), tokensPerMinute: ' 1000' }])).toBe(true)
    expect(sameRules([ruleDraft('a', rule)], [ruleDraft('a', copy)])).toBe(false)
    expect(sameRules([ruleDraft('a', rule), ruleDraft('b', copy)], [ruleDraft('b', copy), ruleDraft('a', rule)])).toBe(false)
  })

  it('offers the limits of models only, and keeps one that is gone', () => {
    const limits = [{ resource: { kind: 'mcpServer', id: 'docs' } }, { resource: { kind: 'modelApi', id: 'mini' } }] as unknown as Parameters<typeof limitsToCopy>[0]
    expect(limitsToCopy(limits, null)).toEqual([{ kind: 'modelApi', id: 'mini' }])
    expect(limitsToCopy(limits, { kind: 'modelApi', id: 'mini', scopeId: null })).toHaveLength(1)
    expect(limitsToCopy(limits, { kind: 'modelApi', id: 'gone' })).toHaveLength(2)
  })

  it('says every limit', () => {
    expect(limitsSentence(rule.limits.kind === 'explicit' ? rule.limits.person : null, { monthlyTokens: 2_000_000, monthlyCalls: 10 })).toBe(
      '1,000 tokens a minute for each person, 5,000 tokens a day for each person, 2,000,000 tokens a month for everyone together, 10 calls a month for everyone together')
    expect(limitsSentence(null, null)).toBe('No limits')
  })

  it('gives the reason that matters most in a preview', () => {
    expect(previewSays(decision('blocked', ['priceUnknown', 'hold', 'No price.'], ['budgetMissing', 'block', 'No budget.'], ['noRoom', 'block', 'Full.']), false))
      .toEqual({ label: 'Couldn’t be added', why: 'No budget. Full.' })
    expect(previewSays(decision('hold', ['notAlwaysRunning', 'hold', 'Not running.'], ['production', 'hold', 'In production.']), true).why).toBe('In production.')
    // Nothing is added without asking yet, so the page must not say that it would be.
    expect(previewSays(decision('add'), false)).toEqual({ label: 'Would wait for approval', why: 'Every new model waits for now.' })
    expect(previewSays(decision('hold', ['notAlwaysRunning', 'hold', 'Not running.']), false).why).toBe('Every new model waits for now.')
    expect(previewSays(decision('add'), true).label).toBe('Would be added')
    expect(previewSays({ outcome: 'nothing', reason: 'No rule covers it.', checks: [] }, true)).toEqual({ label: 'Nothing', why: 'No rule covers it.' })
  })

  it('saves what rules may do as it was read, and knows what it can’t save', () => {
    const draft = boundsDraft(bounds)
    expect(boundsProblem(draft)).toBeNull()
    expect(boundsToSave(draft)).toEqual(bounds)
    expect(boundsProblem({ ...draft, maxInputPrice: 'ten' })).toMatch('“Price in, a million tokens” has to be an amount in dollars')
    expect(boundsProblem({ ...draft, maxPersonTokensPerMinute: '1.5' })).toMatch('whole number above zero')
    expect(boundsProblem({ ...draft, maxAdds: '101' })).toMatch('from 0 to 100')
    expect(boundsProblem({ ...draft, maxAdds: '' })).toMatch('from 0 to 100')
  })

  it('leaves out the classes a cost center may not use', () => {
    const settings = { bounds, centerBounds: [{ costCenterId: 'strict', classes: [{ classKey: 'small', most: 'hold' }] }, { costCenterId: 'same', classes: null }] } as unknown as AdoptionSettings
    expect([...allowedClasses(settings, 'strict')]).toEqual(['small'])
    expect([...allowedClasses(settings, 'same')]).toEqual(['small', 'frontier'])
    expect([...allowedClasses(settings, 'other')]).toEqual(['small', 'frontier'])
  })

  it('opens the right page from a notice', () => {
    const resource = { kind: 'modelApi' as const, id: 'phi' }
    expect(notificationTarget({ integration: 'modelAdoption', resource })).toBe('/entitlements?tab=newModels')
    expect(notificationTarget({ integration: 'modelAdoption', resource, costCenterId: 'cc/1' })).toBe('/cost-centers/cc%2F1?tab=newModels')
  })
})
