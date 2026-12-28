import type { AzureCloud, CoveredGateway, Gateway } from './types'

/** The gateways an endpoint in one Azure cloud can be used by. */
export function gatewaysIn(gateways: Gateway[], azureCloud: AzureCloud): Gateway[] {
  return gateways.filter((gateway) => (gateway.azureCloud ?? 'commercial') === azureCloud)
}

/**
 * The ticks that still hold: each gateway is registered and has the identity it was ticked with.
 * A gateway with a new identity isn't covered until its new object ID is at the provider.
 */
export function currentTicks<Tick extends CoveredGateway>(ticked: Tick[], gateways: Gateway[]): Tick[] {
  return ticked.filter((item) => gateways.some((gateway) =>
    gateway.id === item.gatewayId
    && signInIdentity(gateway)?.toLowerCase() === item.objectId.toLowerCase()))
}

const usesConsumption = (gateway: Gateway) =>
  gateway.capabilities.skuName?.toLowerCase() === 'consumption'

/**
 * The object ID a gateway shows a provider: its system-assigned identity, because the policy names
 * none. A Consumption gateway can't sign in, because it has no built-in cache to keep the token in.
 */
export function signInIdentity(gateway: Gateway): string | null {
  const { principalId, principalSystemAssigned } = gateway.capabilities
  return principalId && principalSystemAssigned && !usesConsumption(gateway) ? principalId : null
}

/** Why a gateway can't be ticked, or null when it can. */
export function cannotSignIn(gateway: Gateway): string | null {
  if (signInIdentity(gateway)) return null
  if (usesConsumption(gateway)) {
    return 'A Consumption gateway can’t sign in without a key. It has no built-in cache to keep the token in.'
  }
  const { principalId, principalSystemAssigned, identityObserved } = gateway.capabilities
  if (!identityObserved || (principalId && principalSystemAssigned == null)) {
    return 'MOSAIC hasn’t read its identity yet. Open the gateway and choose Check access first.'
  }
  return principalId
    ? 'It has only user-assigned identities. Turn on its system-assigned managed identity, then choose Check access on the gateway.'
    : 'It has no Azure identity. Turn on its system-assigned managed identity, then choose Check access on the gateway.'
}

/** What's wrong with the application a gateway asks Microsoft Entra for a token for, if anything. */
export function entraAudienceProblem(value: string): string | undefined {
  return /^api:\/\/[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$/.test(value.trim())
    ? undefined
    : 'Enter the application ID URI. It starts with api://.'
}
