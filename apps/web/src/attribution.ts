import type {
  AttributionException,
  AttributionMode,
  AttributionPolicy,
  AttributionPolicyUpdate,
  AttributionReason,
  ConnectionAttribution,
  EntitlementResource,
} from './types'

export const ATTRIBUTION_MODES: { value: AttributionMode; label: string; short: string; help: string }[] = [
  {
    value: 'header-optional',
    label: 'Header optional',
    short: 'Optional',
    help: 'Use the header when a call sends it. Otherwise the gateway chooses a cost center from the order below.',
  },
  {
    value: 'header-required',
    label: 'Header required',
    short: 'Required',
    help: 'Refuse a token call that names no cost center. Nothing is chosen automatically. Keys are unaffected.',
  },
  {
    value: 'infer-only',
    label: 'Chosen automatically only',
    short: 'Automatic only',
    help: 'Ignore the header. The cost center always comes from group membership and the order below.',
  },
]

export function modeLabel(mode: AttributionMode) {
  return ATTRIBUTION_MODES.find((item) => item.value === mode)!.short
}

export function modeColor(mode: AttributionMode): 'informative' | 'warning' | 'brand' {
  return mode === 'header-required' ? 'warning' : mode === 'infer-only' ? 'brand' : 'informative'
}

/** One exception's identity: what it's for, whatever its mode. */
export function exceptionKey(item: Pick<AttributionException, 'scope' | 'costCenterId' | 'entitlementId' | 'resource'>) {
  if (item.scope === 'costCenter') return `costCenter:${item.costCenterId}`
  if (item.scope === 'entitlement') return `entitlement:${item.entitlementId}`
  return `resource:${item.resource ? resourceKey(item.resource) : ''}`
}

/** Pool model IDs are unique only within their pool, so a pool model's key names its pool too. */
export function resourceKey(resource: EntitlementResource) {
  return `${resource.kind}:${resource.scopeId ?? ''}:${resource.id}`
}

export function policyUpdate(policy: AttributionPolicy): AttributionPolicyUpdate {
  return {
    revision: policy.revision,
    mode: policy.mode,
    undecided: policy.undecided,
    order: policy.order,
    priorities: policy.priorities.map(({ principalId, costCenterIds }) => ({ principalId, costCenterIds })),
    exceptions: policy.exceptions.map(({ scope, costCenterId, resource, entitlementId, mode }) => ({
      scope,
      mode,
      ...(costCenterId ? { costCenterId } : {}),
      ...(resource ? { resource } : {}),
      ...(entitlementId ? { entitlementId } : {}),
    })),
  }
}

/** Whether someone can hold a grant only the header reaches and one that makes it ignored. */
export function headerConflict(policy: Pick<AttributionPolicy, 'mode' | 'exceptions'>) {
  const modes = new Set([policy.mode, ...policy.exceptions.map((item) => item.mode)])
  return modes.has('header-required') && modes.has('infer-only')
}

/** Why the gateway chose a cost center, said about someone else. */
export function reasonText(reason: AttributionReason | null | undefined, name: string) {
  switch (reason) {
    case 'priority':
      return `An administrator put ${name} first for them or one of their groups.`
    case 'default':
      return `${name} is their default cost center.`
    case 'order':
      return `${name} comes first in the organization's order of cost centers.`
    case 'oldest':
      return 'It is their oldest individual grant.'
    case 'generous':
      return 'It is the most generous of their group grants.'
    default:
      return ''
  }
}

export const REFUSAL_TEXT: Record<string, string> = {
  'cost-center-required': 'Refused. The header is required, so the call must name a cost center.',
  'cost-center-ambiguous': 'Refused. Nothing decides between the cost centers they hold.',
}

const SCOPE_TEXT: Record<NonNullable<ConnectionAttribution['modeScope']>, string> = {
  organization: 'Set for the whole organization',
  costCenter: 'Set for this cost center',
  resource: 'Set for this resource',
  entitlement: 'Set for this grant',
}

export const HEADER_LABELS: Record<ConnectionAttribution['header'], string> = {
  optional: 'Optional',
  required: 'Required',
  ignored: 'Ignored',
}

export function scopeText(attribution: ConnectionAttribution) {
  return attribution.modeScope ? SCOPE_TEXT[attribution.modeScope] : 'As last applied to the gateway'
}
