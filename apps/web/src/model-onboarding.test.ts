import { describe, expect, it } from 'vitest'
import { notificationTarget } from './admin-governance'
import {
  capabilityLabel, describeDeployment, describeExposure, describeMatch, describePreview, describePrice, describeSafety, newPolicy, outcomeBadge,
  policyProblems, regionLabel, skuLabel,
} from './model-onboarding'
import type { OnboardingPolicyInput } from './onboarding-api'
import { plan, policyInput, view } from './test/onboarding-fixtures'

const automatic = (guardrails: Partial<OnboardingPolicyInput['guardrails']> = {}, skus = ['GlobalStandard']): OnboardingPolicyInput => ({
  ...policyInput, mode: 'autoApply', deployment: { ...policyInput.deployment, skuPreference: skus }, guardrails: { ...policyInput.guardrails, ...guardrails },
})

describe('names people read', () => {
  it('never shows raw values', () => {
    expect(['GlobalStandard', 'DataZoneStandard', 'ProvisionedManaged', 'GlobalProvisionedManaged'].map(skuLabel))
      .toEqual(['Global Standard', 'Data Zone Standard', 'Provisioned', 'Global Provisioned'])
    expect(['chatCompletion', 'embeddings', 'somethingNew'].map(capabilityLabel)).toEqual(['Chat', 'Embeddings', 'Something New'])
    expect(['eastus2', 'northcentralus', 'uksouth', 'swedencentral', 'futureplace', null].map(regionLabel))
      .toEqual(['East US 2', 'North Central US', 'UK South', 'Sweden Central', 'futureplace', 'Unknown region'])
  })
  it('says who deployed a model', () => {
    expect(outcomeBadge(view({ status: 'applied', automatic: true })).label).toBe('Deployed automatically')
    expect(outcomeBadge(view({ status: 'applied' })).label).toBe('Deployed')
  })
})

describe('a policy in sentences', () => {
  it('reads what it covers and does', () => {
    expect(describeMatch(policyInput)).toEqual(['Azure lists a new model or a new version', 'from OpenAI', 'whose name starts with gpt-4', 'that is generally available'])
    expect(describeDeployment(policyInput)[1]).toBe('All free quota, up to capacity 150')
    expect(describeExposure(policyInput, { gateways: [{ id: 'gateway_1', name: 'Fictional gateway' }] })[1]).toBe('Limited to 12,000 tokens a minute for each subscription')
    expect(describeExposure(policyInput, { gateways: [] })[0]).toContain('no longer registered')
  })
  it('spells out every safety limit, including the ones left open', () => {
    expect(describeSafety(policyInput)).toEqual(['Nothing is deployed until someone approves'])
    expect(describeSafety(automatic())).toEqual([
      'Never in production', 'At any time of day', 'Waits 24 hours after a model appears', 'At most 3 in any 30 days', 'Any price, if the price list has one',
    ])
    expect(describeSafety(automatic({}, ['ProvisionedManaged'])).at(-1)).toBe('Never provisioned capacity, because no monthly limit is set')
    expect(describeSafety(automatic({ maxInputPrice: 1 })).at(-1)).toBe('Only if input costs at most $1.00 per million tokens')
  })
  it('sums up a preview', () => {
    const item = { eventId: 'e', model: plan.resolution.configuration!.model, endpointName: 'x', reasons: [] }
    expect(describePreview({ items: [], truncated: false })).toBe('No new models are waiting now')
    expect(describePreview({ items: [{ ...item, outcome: 'wouldDeploy' }, { ...item, outcome: 'wouldPrepare' }, { ...item, outcome: 'notCovered' }], truncated: false }))
      .toBe('Today this would deploy 1 now and prepare 1 plan for you, and leave 1 alone')
    expect(describePreview({ items: [{ ...item, outcome: 'notCovered' }], truncated: false })).toBe('Today this covers none of the 1 new model')
  })
  it('states a price, or why there is none', () => {
    expect(describePrice(plan.resolution.price)).toBe('$2.00 in and $8.00 out per million tokens, from the price list.')
    expect(describePrice({ inputPerMillion: null, outputPerMillion: null, monthlyCost: null, source: null, reason: 'No price.' })).toBe('No price.')
  })
})

describe('what stops a policy being saved', () => {
  it('starts unfinished and passes when complete', () => {
    expect(Object.keys(policyProblems(newPolicy()))).toEqual(['where', 'deploy'])
    expect(policyProblems(policyInput)).toEqual({})
    expect(policyProblems(automatic())).toEqual({})
  })
  it.each([
    ['when', { match: { ...policyInput.match, events: [] } }],
    ['when', { match: { ...policyInput.match, namePatterns: ['gpt 4'] } }],
    ['deploy', { deployment: { ...policyInput.deployment, nameTemplate: '{model}' } }],
    ['deploy', { deployment: { ...policyInput.deployment, capacity: { strategy: 'fixed', fixed: null, ceiling: null } } }],
    ['deploy', { deployment: { ...policyInput.deployment, capacity: { strategy: 'maxAvailable', fixed: null, ceiling: 1.5 } } }],
    ['then', { deployment: { ...policyInput.deployment, skuPreference: ['GlobalBatch'] } }],
    ['then', { exposure: { ...policyInput.exposure, publication: { ...policyInput.exposure.publication!, tokensPerMinute: null } } }],
    ['safety', automatic({ minimumAgeHours: NaN })],
    ['safety', automatic({ maxAutomaticDeployments: 0 })],
    ['safety', automatic({ maxInputPrice: -1 })],
    ['safety', automatic({ schedule: { timeZone: 'Nowhere/Real', windows: [] } })],
  ] as [string, Partial<OnboardingPolicyInput>][])('names the part to fix: %s', (part, changes) => {
    expect(Object.keys(policyProblems({ ...policyInput, ...changes }))).toEqual([part])
  })
})

it('opens a model from its notification', () => {
  expect(notificationTarget({ catalogEventId: 'event_1', endpointId: 'endpoint_1', endpointKind: 'model' })).toBe('/models?tab=newModels&selected=event_1')
  expect(notificationTarget({ integration: 'modelCatalog', endpointId: 'endpoint_1', endpointKind: 'model' })).toBe('/models?tab=newModels')
})
