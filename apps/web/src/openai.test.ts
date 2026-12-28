import { describe, expect, it } from 'vitest'
import {
  awaitsGatewayProof,
  isExternalModelProvider,
  isKeylessOpenAi,
  shapesFor,
  suggestedShape,
  toDeclarations,
  usesDeclaredModels,
} from './key-endpoint'
import {
  OPENAI_REGIONS,
  blankOpenAiDraft,
  isOpenAiHost,
  openAiRegion,
  openAiSignInProblems,
  regionLabel,
  regionNotice,
  serviceAccountProblem,
  sharedServiceAccounts,
  toOpenAiFederation,
} from './openai'
import { endpointKeyCompany, keyCheckCompany } from './provider-key-check'
import type { Gateway, ModelEndpoint } from './types'

describe('the OpenAI API', () => {
  it('is only its own hosts', () => {
    expect(isOpenAiHost(' https://API.openai.com/v1 ')).toBe(true)
    expect(isOpenAiHost('https://eu.api.openai.com./')).toBe(true)
    expect(isOpenAiHost('https://fr.api.openai.com/')).toBe(false)
    expect(isOpenAiHost('https://api.openai.com.example.com/')).toBe(false)
    expect(isOpenAiHost('https://contoso.openai.azure.com/')).toBe(false)
    expect(isOpenAiHost('api.openai.com')).toBe(false)
  })

  it('says beside each region what it does not promise', () => {
    const labels = OPENAI_REGIONS.map(regionLabel)
    expect(labels[0]).toBe('Global (no region promised)')
    expect(labels).toContain('Europe')
    expect(labels.filter((label) => label.endsWith('(storage only)'))).toEqual([
      'Canada (storage only)',
      'Singapore (storage only)',
      'South Korea (storage only)',
      'United Kingdom (storage only)',
    ])
    expect(regionNotice(openAiRegion('api.openai.com'))).toMatch(/doesn't promise a country/)
    expect(regionNotice(openAiRegion('eu.api.openai.com'))).toMatch(/stores and processes these requests in this region: Europe/)
    expect(regionNotice(openAiRegion('ca.api.openai.com'))).toMatch(/may process requests in other countries/)
  })

  it('takes Chat Completions and no other API', () => {
    expect(shapesFor('openAi')).toEqual(['openAiChat'])
    expect(suggestedShape('claude-sonnet-5-6', 'openAi')).toBe('openAiChat')
    expect(toDeclarations(blankOpenAiDraft().models, 'openAi')).toEqual([])
  })

  it('answers a key check, and is reviewed as a model outside Azure', () => {
    expect(keyCheckCompany('openAi')).toBe('OpenAI')
    expect(isExternalModelProvider('openAi')).toBe(true)
    expect(isExternalModelProvider('anthropic')).toBe(false)
  })
})

describe('signing in to OpenAI without a key', () => {
  const gateway = (id: string, principalId = `identity-${id}`) =>
    ({ id, capabilities: { principalId, principalSystemAssigned: true } }) as unknown as Gateway
  const tick = (id: string, serviceAccountId: string) =>
    ({ gatewayId: id, objectId: `identity-${id}`, serviceAccountId })
  const signIn = {
    identityProviderId: ' wip_example ',
    entraAudience: ' api://fictional-openai ',
    gateways: [tick('east', ' svc_acct_east '), tick('west', 'svc_acct_west')],
  }

  it('sends the trimmed settings, with each gateway’s own service account', () => {
    expect(toOpenAiFederation(signIn, [gateway('east'), gateway('west')])).toEqual({
      identityProviderId: 'wip_example',
      entraAudience: 'api://fictional-openai',
      gateways: [tick('east', 'svc_acct_east'), tick('west', 'svc_acct_west')],
    })
  })

  it('sends nothing while a ticked gateway has no service account', () => {
    const missing = { ...signIn, gateways: [tick('east', 'svc_acct_east'), tick('west', ' ')] }
    expect(toOpenAiFederation(missing, [gateway('east'), gateway('west')])).toBeNull()
    // One the form stopped showing can't be filled in, so it holds nothing back, and isn't sent.
    for (const listed of [[gateway('east')], [gateway('east'), gateway('west', 'replaced')]]) {
      expect(toOpenAiFederation(missing, listed)?.gateways).toEqual([tick('east', 'svc_acct_east')])
    }
  })

  it.each([
    ['identityProviderId', 'wip example'],
    ['identityProviderId', ''],
    ['entraAudience', 'fictional-openai'],
  ] as const)('says how a right %s looks, and sends nothing for %j', (field, value) => {
    const wrong = { ...signIn, [field]: value }
    expect(Object.keys(openAiSignInProblems(wrong))).toEqual([field])
    expect(toOpenAiFederation(wrong, [gateway('east'), gateway('west')])).toBeNull()
  })

  it('needs no prefix on an ID, because OpenAI documents none', () => {
    for (const id of ['svc_acct_example', 'sa-1.a:b', 'x'.repeat(128)]) {
      expect(serviceAccountProblem(id)).toBeUndefined()
    }
    for (const id of ['', ' ', 'two words', 'a/b', 'a"b', 'x'.repeat(129)]) {
      expect(serviceAccountProblem(id)).toMatch(/like svc_acct_example/)
    }
  })

  it('finds the gateways that share a service account, and none that have yet to be given one', () => {
    const [a, b, c] = [tick('a', 'svc_acct_1'), tick('b', ' svc_acct_1 '), tick('c', 'SVC_ACCT_1')]
    expect(sharedServiceAccounts([a, b, c])).toEqual([[a, b]])
    expect(sharedServiceAccounts([tick('a', ''), tick('b', '')])).toEqual([])
  })

  it('says whose project a region needs, and what is not known about regions', () => {
    const europe = openAiRegion('eu.api.openai.com')
    expect(regionNotice(europe)).toMatch(/The key's project/)
    expect(regionNotice(europe, true)).not.toMatch(/key's/)
    expect(regionNotice(europe, true)).toMatch(/The service account's project.*don't say whether/)
    const everywhere = openAiRegion('api.openai.com')
    expect(regionNotice(everywhere, true)).toBe(regionNotice(everywhere))
  })

  it('is no endpoint with a key: there is none to check, and it waits for its proof', () => {
    const endpoint = {
      provider: 'openAi',
      authMode: 'managedIdentity',
      openAi: { federation: toOpenAiFederation(signIn, []) },
      access: { unprovenChecks: ['Keyless sign-in to OpenAI'] },
    } as unknown as ModelEndpoint
    expect(isKeylessOpenAi(endpoint)).toBe(true)
    expect(usesDeclaredModels(endpoint)).toBe(true)
    expect(endpointKeyCompany(endpoint)).toBeNull()
    expect(awaitsGatewayProof(endpoint)).toBe(true)
    const proven = { ...endpoint, access: { unprovenChecks: [] } } as unknown as ModelEndpoint
    expect(awaitsGatewayProof(proven)).toBe(false)
    expect(awaitsGatewayProof({ ...proven, openAi: null })).toBe(true)

    const keyed = { ...endpoint, authMode: 'apiKey', openAi: null } as ModelEndpoint
    expect(isKeylessOpenAi(keyed)).toBe(false)
    expect(endpointKeyCompany(keyed)).toBe('OpenAI')
    expect(awaitsGatewayProof(keyed)).toBe(false)
  })
})
