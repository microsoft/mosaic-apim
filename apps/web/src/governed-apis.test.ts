import { describe, expect, it } from 'vitest'
import { existingKeys, keyRule } from './governed-apis'
import {
  buildApi, buildGateway, buildProduct, buildSighting, buildSubscription, buildUser,
} from './test/governed-apis'

const gateway = buildGateway()

describe('existingKeys', () => {
  it('lists keys for the API, a product that includes it and every API, and leaves out the rest', () => {
    const keys = existingKeys(buildApi(), {
      users: [],
      products: [
        buildProduct({ name: 'partners', displayName: 'Partner APIs', apiNames: ['orders-api', 'returns-api'] }),
        buildProduct({ name: 'internal', displayName: 'Internal', apiNames: ['hr-directory'] }),
      ],
      subscriptions: [
        buildSubscription({ id: 'one', displayName: 'Shop', scopeKind: 'api', scopeName: 'orders-api' }),
        buildSubscription({ id: 'two', displayName: 'Partner', scopeKind: 'product', scopeName: 'partners' }),
        buildSubscription({ id: 'three', displayName: 'Operations', scopeKind: 'allApis' }),
        buildSubscription({ id: 'four', displayName: 'HR portal', scopeKind: 'api', scopeName: 'hr-directory' }),
        buildSubscription({ id: 'five', displayName: 'Internal', scopeKind: 'product', scopeName: 'internal' }),
        buildSubscription({ id: 'six', displayName: 'Longer name', scopeKind: 'api', scopeName: 'orders-api-v2' }),
      ],
    }, gateway)

    expect(keys?.map((key) => [key.label, key.opens])).toEqual([
      ['Shop', 'This API only'],
      ['Partner', 'This API and 1 other, through the Partner APIs product'],
      ['Operations', 'Every API on the gateway'],
    ])
  })

  it('counts the built-in all-access key, whose scope is the service itself', () => {
    const scoped = (scope: string) => existingKeys(buildApi(), {
      users: [], products: [], subscriptions: [buildSubscription({ scopeKind: 'unknown', scope })],
    }, gateway)

    expect(scoped(`${gateway.azureResourceId}/`)).toMatchObject([{ opens: 'Every API on the gateway' }])
    expect(scoped(gateway.azureResourceId.toUpperCase())).toHaveLength(1)
    expect(scoped(`${gateway.azureResourceId}/workspaces/other`)).toEqual([])
    expect(scoped('')).toEqual([])
  })

  it('matches names whatever their case, as API Management does', () => {
    const keys = existingKeys(buildApi(), {
      users: [],
      products: [buildProduct({ name: 'Partners', apiNames: ['Orders-API'] })],
      subscriptions: [
        buildSubscription({ id: 'one', scopeKind: 'api', scopeName: 'ORDERS-api' }),
        buildSubscription({ id: 'two', scopeKind: 'product', scopeName: 'partners' }),
      ],
    }, gateway)
    expect(keys).toHaveLength(2)
  })

  it('puts keys that open nothing last and says why', () => {
    const keys = existingKeys(buildApi(), {
      users: [],
      products: [],
      subscriptions: [
        buildSubscription({ id: 'one', displayName: 'Old', scopeKind: 'allApis', state: 'suspended' }),
        buildSubscription({ id: 'two', displayName: 'Current', scopeKind: 'allApis', state: 'active' }),
        buildSubscription({ id: 'three', displayName: 'Asked', scopeKind: 'allApis', state: 'submitted' }),
      ],
    }, gateway)
    expect(keys?.map((key) => [key.label, key.active, key.state])).toEqual([
      ['Current', true, null],
      ['Old', false, 'Suspended'],
      ['Asked', false, 'Waiting for approval'],
    ])
  })

  it('names the holder, falls back to what the gateway calls them, and says when there is none', () => {
    const keys = existingKeys(buildApi(), {
      products: [],
      users: [buildUser({ name: 'diego', displayName: 'Diego Siciliani' })],
      subscriptions: [
        buildSubscription({ id: 'one', scopeKind: 'allApis', ownerLabel: 'diego' }),
        buildSubscription({ id: 'two', scopeKind: 'allApis', ownerLabel: 'unknown-user' }),
        buildSubscription({ id: 'three', scopeKind: 'allApis', ownerLabel: null }),
      ],
    }, gateway)
    expect(keys?.map((key) => key.issuedTo)).toEqual(['Diego Siciliani', 'unknown-user', null])
  })

  it('lists a key whose holder is blocked with those that open nothing, and says why', () => {
    const held = (state: string | null) => existingKeys(buildApi(), {
      products: [],
      users: [buildUser({ name: 'diego', state })],
      subscriptions: [
        buildSubscription({ id: 'one', displayName: 'Held', scopeKind: 'allApis', ownerLabel: 'Diego' }),
        buildSubscription({ id: 'two', displayName: 'Unheld', scopeKind: 'allApis' }),
      ],
    }, gateway)?.map((key) => [key.label, key.active, key.state])
    expect(held('blocked')).toEqual([['Unheld', true, null], ['Held', false, 'Holder blocked']])
    expect(held('Blocked')).toEqual(held('blocked'))
    // API Management says only that a blocked user can't call.
    for (const state of ['active', 'pending', null]) {
      expect(held(state)).toEqual([['Held', true, null], ['Unheld', true, null]])
    }
  })

  it("keeps a key's own state when its holder is blocked too", () => {
    const keys = existingKeys(buildApi(), {
      products: [], users: [buildUser({ state: 'blocked' })],
      subscriptions: [buildSubscription({ ownerLabel: 'diego', state: 'suspended' })],
    }, gateway)
    expect(keys).toMatchObject([{ active: false, state: 'Suspended' }])
  })

  it('answers nothing until the keys, products, holders and gateway are all known', () => {
    const known = { products: [], subscriptions: [], users: [] }
    expect(existingKeys(buildApi(), known, gateway)).toEqual([])
    expect(existingKeys(buildApi(), { ...known, products: undefined }, gateway)).toBeUndefined()
    expect(existingKeys(buildApi(), { ...known, subscriptions: undefined }, gateway)).toBeUndefined()
    expect(existingKeys(buildApi(), { ...known, users: undefined }, gateway)).toBeUndefined()
    expect(existingKeys(buildApi(), known, undefined)).toBeUndefined()
  })
})

describe('keyRule', () => {
  it('goes by the last sync, not by what was true when the API was imported', () => {
    const api = buildApi({ subscriptionRequired: true })
    expect(keyRule(api, { apis: [buildSighting({ subscriptionRequired: false })], products: [] }))
      .toEqual({ required: false, openProduct: null })
    expect(keyRule(buildApi({ subscriptionRequired: false }), { apis: [buildSighting()], products: [] }))
      .toEqual({ required: true })
  })

  it('goes by the record for an API the last sync no longer found', () => {
    expect(keyRule(buildApi({ subscriptionRequired: false }), { apis: [], products: [] }))
      .toEqual({ required: false, openProduct: null })
  })

  it.each([true, false])('answers nothing from the record alone, when it says %s', (subscriptionRequired) => {
    const api = buildApi({ subscriptionRequired })
    expect(keyRule(api, {})).toBeUndefined()
    expect(keyRule(api, { products: [] })).toBeUndefined()
  })

  it('waits for the products before saying a key is needed, because one could be open', () => {
    expect(keyRule(buildApi(), { apis: [buildSighting()] })).toBeUndefined()
    expect(keyRule(buildApi(), { apis: [buildSighting({ subscriptionRequired: false })] }))
      .toEqual({ required: false, openProduct: null })
  })

  it('says no key is needed when a product that includes the API asks for none, published or not', () => {
    const rule = (state: string, apiNames: string[]) => keyRule(buildApi(), {
      apis: [buildSighting()],
      products: [buildProduct({ displayName: 'Open data', subscriptionRequired: false, state, apiNames })],
    })
    expect(rule('published', ['orders-api'])).toEqual({ required: false, openProduct: 'Open data' })
    expect(rule('notPublished', ['orders-api'])).toEqual({ required: false, openProduct: 'Open data' })
    expect(rule('published', ['hr-directory'])).toEqual({ required: true })
  })
})
