import { changeTitle, type AdminCostCenterChangeRequest } from './cost-center-changes'
import type { AccessRequest, AdminCostCenterRequest, AdminCostCenterMembershipRequest, AdminRequest } from './types'

export function membershipNeedsAttention(request: AdminCostCenterMembershipRequest) {
  return request.needsAdministratorAttention || (request.state === 'approved' && request.membershipState !== 'succeeded')
}

export const requestKindLabels = {
  resource: 'Resource access', costCenter: 'Cost-center creation',
  costCenterMembership: 'Cost-center membership', costCenterChange: 'Cost-center change',
} as const satisfies Record<AdminRequest['requestKind'], string>

/** Still in the Pending list: undecided, or approved with something left to do. */
export function isOpenRequest(request: { state: string; needsAdministratorAttention: boolean }) {
  return request.state === 'pending' || request.needsAdministratorAttention
}

/** What a request is about, in a row. A resource request's name depends on the page that lists it. */
export function requestSubject(item: AdminRequest, resourceName: (request: AccessRequest) => string): string {
  switch (item.requestKind) {
    case 'costCenter': return item.request.name
    case 'costCenterMembership': return item.request.costCenter.name
    case 'costCenterChange': return changeTitle(item.request)
    case 'resource': return resourceName(item.request)
  }
}

export function adminRequestKey(kind: AdminRequest['requestKind'], id: string) {
  return `${kind}:${id}`
}

export function combineAdminRequests(resources: AccessRequest[], centers: AdminCostCenterRequest[], memberships: AdminCostCenterMembershipRequest[] = [],
  changes: AdminCostCenterChangeRequest[] = []): AdminRequest[] {
  return [
    ...resources.map((request): AdminRequest => ({ requestKind: 'resource', request })),
    ...centers.map((request): AdminRequest => ({ requestKind: 'costCenter', request })),
    ...memberships.map((request): AdminRequest => ({ requestKind: 'costCenterMembership', request })),
    ...changes.map((request): AdminRequest => ({ requestKind: 'costCenterChange', request })),
  ].sort((a, b) => b.request.createdAt.localeCompare(a.request.createdAt) || adminRequestKey(a.requestKind, a.request.id).localeCompare(adminRequestKey(b.requestKind, b.request.id)))
}

export function adminRequestLink(kind: AdminRequest['requestKind'], id?: string) {
  const params = new URLSearchParams({ tab: 'requests' })
  if (id) params.set('selected', id)
  if (kind !== 'resource') params.set('requestKind', kind)
  return `/entitlements?${params}`
}
