import type {
  Gateway,
  GovernedApi,
  ObservedApi,
  ObservedApimUser,
  ObservedProduct,
  ObservedSubscription,
} from './types'

/** What the last sync saved about one gateway. A part that hasn't loaded, or couldn't, is undefined. */
export interface GatewaySightings {
  apis?: readonly ObservedApi[]
  products?: readonly ObservedProduct[]
  subscriptions?: readonly ObservedSubscription[]
  users?: readonly ObservedApimUser[]
}

/** A key issued in API Management that covers an API. MOSAIC never reads the key's value. */
export interface ExistingKey {
  id: string
  label: string
  issuedTo: string | null
  /** False when the key opens nothing: it's suspended, cancelled or not approved, or its holder is blocked. */
  active: boolean
  state: string | null
  opens: string
}

const KEY_STATES: Record<string, string> = {
  suspended: 'Suspended',
  submitted: 'Waiting for approval',
  rejected: 'Rejected',
  cancelled: 'Cancelled',
  expired: 'Expired',
}

// API Management treats resource names as case-insensitive.
function same(left: string | null | undefined, right: string | null | undefined): boolean {
  return left != null && right != null && left.toLowerCase() === right.toLowerCase()
}

function includesApi(product: ObservedProduct, apiName: string): boolean {
  return product.apiNames.some((name) => same(name, apiName))
}

export function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`
}

/**
 * Whether a key opens every API on the gateway. API Management's built-in all-access key is scoped to
 * the service itself, which the sync records as an unknown scope.
 */
function opensEveryApi(subscription: ObservedSubscription, gateway: Gateway): boolean {
  if (subscription.scopeKind === 'allApis') return true
  return subscription.scopeKind === 'unknown'
    && same(subscription.scope.replace(/\/+$/, ''), gateway.azureResourceId.replace(/\/+$/, ''))
}

/** What a key opens, in words, or null when it doesn't cover this API. */
function opens(
  subscription: ObservedSubscription,
  apiName: string,
  products: readonly ObservedProduct[],
  gateway: Gateway,
): string | null {
  if (opensEveryApi(subscription, gateway)) return 'Every API on the gateway'
  if (subscription.scopeKind === 'api') return same(subscription.scopeName, apiName) ? 'This API only' : null
  if (subscription.scopeKind !== 'product') return null
  const product = products.find((item) => same(item.name, subscription.scopeName))
  if (!product || !includesApi(product, apiName)) return null
  const others = product.apiNames.length - 1
  return others > 0
    ? `This API and ${plural(others, 'other')}, through the ${product.displayName} product`
    : `This API, through the ${product.displayName} product`
}

/**
 * The keys that cover an API, those that work now first. Undefined until everything that decides it is
 * known: a key for a product covers this API only if the product includes it, the built-in key is told
 * apart by the gateway's own ID, and API Management refuses calls from a blocked holder.
 * https://learn.microsoft.com/azure/api-management/api-management-howto-create-or-invite-developers
 */
export function existingKeys(
  api: GovernedApi, sightings: GatewaySightings, gateway: Gateway | undefined,
): ExistingKey[] | undefined {
  const { subscriptions, products, users } = sightings
  if (!subscriptions || !products || !users || !gateway) return undefined
  const keys: ExistingKey[] = []
  for (const subscription of subscriptions) {
    const reach = opens(subscription, api.apiName, products, gateway)
    if (reach === null) continue
    const owner = users.find((user) => same(user.name, subscription.ownerLabel))
    const state = subscription.state?.toLowerCase()
    const usable = !state || state === 'active'
    const blocked = owner?.state?.toLowerCase() === 'blocked'
    keys.push({
      id: subscription.id,
      label: subscription.displayName || subscription.name,
      issuedTo: owner?.displayName || owner?.email || subscription.ownerLabel || null,
      active: usable && !blocked,
      state: !usable ? KEY_STATES[state] ?? subscription.state ?? null : blocked ? 'Holder blocked' : null,
      opens: reach,
    })
  }
  return keys.sort((left, right) => Number(right.active) - Number(left.active))
}

/** The API as the last sync saw it, or undefined when it's gone or not loaded yet. */
export function sightingOf(api: GovernedApi, sightings: GatewaySightings): ObservedApi | undefined {
  return sightings.apis?.find((item) => same(item.name, api.apiName))
}

export type KeyRule =
  | { required: true }
  | { required: false; openProduct: string | null }

/**
 * Whether a caller needs a key. The last sync answers before the record, which keeps what was true
 * when the API was imported. API Management also accepts a call without a key when a product that
 * includes the API asks for none, whatever the API itself says and whether or not the product is
 * published: unpublishing only hides a product from the developer portal.
 * https://learn.microsoft.com/azure/api-management/api-management-subscriptions
 *
 * Undefined while what decides it isn't known. The record alone never answers: its setting may have
 * changed since. It does answer for an API the last sync no longer found, which has nothing newer.
 */
export function keyRule(api: GovernedApi, sightings: GatewaySightings): KeyRule | undefined {
  if (!sightings.apis) return undefined
  if (!(sightingOf(api, sightings) ?? api).subscriptionRequired) return { required: false, openProduct: null }
  if (!sightings.products) return undefined
  const open = sightings.products.find(
    (product) => !product.subscriptionRequired && includesApi(product, api.apiName),
  )
  return open ? { required: false, openProduct: open.displayName } : { required: true }
}
