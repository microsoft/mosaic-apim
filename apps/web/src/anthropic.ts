import { blankDeclaration, type DeclarationDraft } from './key-endpoint'
import type { AnthropicFederation, AzureCloud, CoveredGateway, Gateway } from './types'

export const ANTHROPIC_ADDRESS = 'https://api.anthropic.com'

/** Whether a URL is on the Anthropic API's own host. */
export function isAnthropicHost(url: string): boolean {
  try {
    return new URL(url.trim()).hostname.toLowerCase().replace(/\.$/, '') === 'api.anthropic.com'
  } catch {
    return false
  }
}

/**
 * The model name Azure gives the Claude model an Anthropic model ID serves, such as
 * `claude-opus-4-5` for `claude-opus-4-5-20251101`. The two pool together when the names match.
 */
export function anthropicModelName(modelId: string): string {
  return modelId.trim().toLowerCase().replace(/-\d{8}$/, '')
}

/** What a sign-in without a key needs. The IDs come from the customer's Claude Console. */
export interface AnthropicSignInDraft {
  organizationId: string
  ruleId: string
  workspaceId: string
  entraAudience: string
  gateways: CoveredGateway[]
  /** The cloud of the gateways that will call the endpoint. */
  azureCloud: AzureCloud
}

/** What the Anthropic API tab holds beside the key and the fields every tab shares. */
export interface AnthropicDraft {
  models: DeclarationDraft[]
  usProcessingOnly: boolean
  keyless: boolean
  signIn: AnthropicSignInDraft
}

export function blankAnthropicDraft(): AnthropicDraft {
  return {
    models: [blankDeclaration('anthropic')],
    usProcessingOnly: false,
    keyless: false,
    signIn: {
      organizationId: '', ruleId: '', workspaceId: '', entraAudience: '', gateways: [],
      azureCloud: 'commercial',
    },
  }
}

type SignInField = 'organizationId' | 'ruleId' | 'workspaceId' | 'entraAudience'

/** What's wrong with each field, in words that say how a right one looks. */
export function signInProblems(draft: AnthropicSignInDraft): Partial<Record<SignInField, string>> {
  const problems: Partial<Record<SignInField, string>> = {}
  if (!/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(draft.organizationId.trim())) {
    problems.organizationId = 'Enter the organization ID, like 00000000-0000-0000-0000-000000000000.'
  }
  if (!/^fdrl_[A-Za-z0-9]{1,64}$/.test(draft.ruleId.trim())) {
    problems.ruleId = 'Enter the rule ID. It starts with fdrl_.'
  }
  if (draft.workspaceId.trim() && !/^wrkspc_[A-Za-z0-9]{1,64}$/.test(draft.workspaceId.trim())) {
    problems.workspaceId = 'A workspace ID starts with wrkspc_. Leave this empty if the rule covers one workspace.'
  }
  if (!/^api:\/\/[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$/.test(draft.entraAudience.trim())) {
    problems.entraAudience = 'Enter the application ID URI. It starts with api://.'
  }
  return problems
}

/** The draft as the API takes it. */
export function toFederation(draft: AnthropicSignInDraft, gateways: Gateway[]): AnthropicFederation {
  const workspaceId = draft.workspaceId.trim()
  return {
    organizationId: draft.organizationId.trim(),
    ruleId: draft.ruleId.trim(),
    ...(workspaceId ? { workspaceId } : {}),
    entraAudience: draft.entraAudience.trim(),
    // The list can be read again while the form is open, so only ticks that still show are sent.
    gateways: currentTicks(draft.gateways, gateways),
  }
}

/**
 * The ticks that still hold: each gateway is registered and has the identity it was ticked with.
 * A gateway with a new identity isn't covered until its new object ID is in the rule.
 */
export function currentTicks(ticked: CoveredGateway[], gateways: Gateway[]): CoveredGateway[] {
  return ticked.filter((item) => gateways.some((gateway) =>
    gateway.id === item.gatewayId
    && signInIdentity(gateway)?.toLowerCase() === item.objectId.toLowerCase()))
}

const usesConsumption = (gateway: Gateway) =>
  gateway.capabilities.skuName?.toLowerCase() === 'consumption'

/**
 * The object ID a gateway shows Anthropic: its system-assigned identity, because the policy names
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

export const US_PROCESSING_LABEL = 'Require US processing'
export const US_PROCESSING_HINT =
  'Anthropic runs every message in the United States, whatever the caller asks for. It charges ' +
  '10% more, which MOSAIC adds to the cost, and needs Claude 4.6 or later.'
