import { describe, expect, it } from 'vitest'
import {
  anthropicModelName,
  blankAnthropicDraft,
  isAnthropicHost,
  signInProblems,
  toFederation,
} from './anthropic'
import { cannotSignIn, currentTicks, signInIdentity } from './covered-gateways'
import {
  awaitsGatewayProof,
  isKeylessAnthropic,
  shapesFor,
  suggestedShape,
  toDeclarations,
  usesBackendKey,
  usesDeclaredModels,
} from './key-endpoint'
import { outsideAzureLabel } from './labels'
import { endpointKeyCompany, keyCheckCompany } from './provider-key-check'
import type { Gateway, ModelEndpoint } from './types'

describe('the Anthropic API', () => {
  it('is only its own host', () => {
    expect(isAnthropicHost(' https://API.anthropic.com/v1/messages ')).toBe(true)
    expect(isAnthropicHost('https://api.anthropic.com./')).toBe(true)
    expect(isAnthropicHost('https://api.anthropic.com.example.com/')).toBe(false)
    expect(isAnthropicHost('https://example.com/api.anthropic.com')).toBe(false)
    expect(isAnthropicHost('api.anthropic.com')).toBe(false)
  })

  it('names a dated model ID as Azure names the model, so the two pool together', () => {
    expect(anthropicModelName(' claude-opus-4-5-20251101 ')).toBe('claude-opus-4-5')
    expect(anthropicModelName('claude-sonnet-5-6')).toBe('claude-sonnet-5-6')
    expect(anthropicModelName('')).toBe('')
  })

  it('takes the Anthropic Messages API and no other', () => {
    expect(shapesFor('anthropic')).toEqual(['anthropicMessages'])
    expect(suggestedShape('gpt-4o', 'anthropic')).toBe('anthropicMessages')
    expect(toDeclarations(blankAnthropicDraft().models, 'anthropic')).toEqual([])
  })

  it('is outside Azure, and answers a key check, unlike AWS Bedrock', () => {
    expect(outsideAzureLabel('anthropic')).toBe('Anthropic API')
    expect(outsideAzureLabel('awsBedrock')).toBe('AWS Bedrock')
    expect(outsideAzureLabel('azureAiFoundry')).toBeNull()
    expect(outsideAzureLabel(null)).toBeNull()
    expect(keyCheckCompany('anthropic')).toBe('Anthropic')
    expect(keyCheckCompany('awsBedrock')).toBeNull()
  })

  it('answers no key check for Azure Government, where MOSAIC never reads the key', () => {
    const endpoint = { provider: 'anthropic', authMode: 'apiKey', azureCloud: 'commercial' } as ModelEndpoint
    expect(endpointKeyCompany(endpoint)).toBe('Anthropic')
    expect(endpointKeyCompany({ ...endpoint, azureCloud: 'government' })).toBeNull()
  })
})

describe('signing in to Anthropic without a key', () => {
  const ORGANIZATION = '00000000-1111-2222-3333-444444444444'
  const IDENTITY = '11111111-aaaa-bbbb-cccc-111111111111'
  const signIn = {
    organizationId: ` ${ORGANIZATION} `,
    ruleId: ' fdrl_01Fictional ',
    workspaceId: ' ',
    entraAudience: ' api://fictional-anthropic ',
    gateways: [{ gatewayId: 'gateway_1', objectId: IDENTITY }],
  }
  const covered = {
    id: 'gateway_1',
    capabilities: { principalId: IDENTITY, principalSystemAssigned: true, identityObserved: true },
  } as unknown as Gateway

  it('sends the trimmed settings, and a workspace only when there is one', () => {
    expect(signInProblems(signIn)).toEqual({})
    expect(toFederation(signIn, [covered])).toEqual({
      organizationId: ORGANIZATION,
      ruleId: 'fdrl_01Fictional',
      entraAudience: 'api://fictional-anthropic',
      gateways: [{ gatewayId: 'gateway_1', objectId: IDENTITY }],
    })
    expect(toFederation({ ...signIn, workspaceId: 'wrkspc_01' }, [covered]).workspaceId).toBe('wrkspc_01')
  })

  it('sends no tick that the form stopped showing after the gateways were read again', () => {
    const changed = { ...covered, capabilities: { ...covered.capabilities, principalId: ORGANIZATION } }
    for (const gateways of [[changed], []]) {
      expect(toFederation(signIn, gateways).gateways).toEqual([])
    }
  })

  it.each([
    ['organizationId', 'contoso'],
    ['ruleId', 'rule_01'],
    ['workspaceId', 'default'],
    ['entraAudience', 'https://management.azure.com'],
  ] as const)('says how a right %s looks', (field, value) => {
    expect(Object.keys(signInProblems({ ...signIn, [field]: value }))).toEqual([field])
  })

  it('asks for everything but the workspace', () => {
    expect(Object.keys(signInProblems(blankAnthropicDraft().signIn))).toEqual([
      'organizationId',
      'ruleId',
      'entraAudience',
    ])
  })

  it('keeps a tick only while the gateway has the identity it was ticked with', () => {
    const gateway = (id: string, principalId: string | null) =>
      ({ id, capabilities: { principalId, principalSystemAssigned: true } }) as unknown as Gateway
    const ticked = ['same', 'changed', 'unread', 'removed'].map((gatewayId) => ({
      gatewayId,
      objectId: IDENTITY,
    }))
    const gateways = [
      gateway('same', IDENTITY.toUpperCase()),
      gateway('changed', ORGANIZATION),
      gateway('unread', null),
    ]
    expect(currentTicks(ticked, gateways).map((item) => item.gatewayId)).toEqual(['same'])
  })

  it('signs in only as a system-assigned identity, and never on the Consumption tier', () => {
    const gateway = (capabilities: Partial<Gateway['capabilities']>) =>
      ({ capabilities: { identityObserved: true, ...capabilities } }) as unknown as Gateway
    const system = { principalId: IDENTITY, principalSystemAssigned: true }
    expect(signInIdentity(gateway(system))).toBe(IDENTITY)
    expect(cannotSignIn(gateway(system))).toBeNull()
    for (const [capabilities, why] of [
      [{ ...system, skuName: 'Consumption' }, /Consumption gateway can’t sign in without a key/],
      [{ principalId: IDENTITY, principalSystemAssigned: false }, /only user-assigned identities/],
      [{ principalId: null }, /It has no Azure identity/],
      // Read before MOSAIC recorded which kind it is, or never read.
      [{ principalId: IDENTITY }, /hasn’t read its identity yet/],
      [{ principalId: null, identityObserved: false }, /hasn’t read its identity yet/],
    ] as const) {
      expect(signInIdentity(gateway(capabilities))).toBeNull()
      expect(cannotSignIn(gateway(capabilities))).toMatch(why)
    }
  })

  it('is no endpoint with a key: there is none to check, and it waits for its proof', () => {
    const endpoint = {
      provider: 'anthropic',
      authMode: 'managedIdentity',
      anthropic: { usProcessingOnly: false, federation: toFederation(signIn, [covered]) },
      access: { unprovenChecks: ['Keyless sign-in to Anthropic'] },
    } as unknown as ModelEndpoint
    expect(isKeylessAnthropic(endpoint)).toBe(true)
    expect(usesBackendKey(endpoint)).toBe(false)
    expect(usesDeclaredModels(endpoint)).toBe(true)
    expect(endpointKeyCompany(endpoint)).toBeNull()
    expect(awaitsGatewayProof(endpoint)).toBe(true)
    const proven = { ...endpoint, access: { unprovenChecks: [] } } as unknown as ModelEndpoint
    expect(awaitsGatewayProof(proven)).toBe(false)
    expect(awaitsGatewayProof({ ...proven, anthropic: null })).toBe(true)

    const keyed = { ...endpoint, authMode: 'apiKey', anthropic: null } as ModelEndpoint
    expect(isKeylessAnthropic(keyed)).toBe(false)
    expect(endpointKeyCompany(keyed)).toBe('Anthropic')
    expect(awaitsGatewayProof(keyed)).toBe(false)
  })
})
