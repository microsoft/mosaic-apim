import { Badge, Button, Popover, PopoverSurface, PopoverTrigger, Spinner, Text } from '@fluentui/react-components'
import { PersonClockRegular } from '@fluentui/react-icons'
import { useQuery } from '@tanstack/react-query'
import { useId, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { changeRequestsKey, requestCountsText } from '../cost-center-changes'
import { adminRequestKey, adminRequestLink, combineAdminRequests, isOpenRequest, requestKindLabels, requestSubject } from '../request-queue'
import { requesterDisplay } from '../requester-display'
import type { AdminRequest, Principal } from '../types'
import styles from './RequestNotifications.module.css'

const actionLabels = {
  resource: 'Requests access to', costCenter: 'Requests cost center', costCenterMembership: 'Requests to join', costCenterChange: 'Asks to:',
} as const

function RequestItem({ item, principals, principalsReady, onSelect }: {
  item: AdminRequest
  principals: Principal[] | undefined
  principalsReady: boolean
  onSelect: () => void
}) {
  const api = useMosaicApi()
  const request = item.request
  const requester = requesterDisplay(request, principals)
  const directory = useQuery({
    queryKey: ['directory-object', request.requesterObjectId],
    queryFn: () => api.getDirectoryObject(request.requesterObjectId),
    enabled: principalsReady && !requester.displayName,
    retry: false,
    throwOnError: false,
    staleTime: 300_000,
  })
  const name = requester.displayName || directory.data?.displayName?.trim()
  const resource = requestSubject(item, (access) =>
    access.resourceSummary?.displayName ?? access.resourceSnapshot?.displayName ?? 'Resource details unavailable')
  return (
    <li>
      <Button appearance="subtle" className={styles.request} onClick={onSelect}>
        <span className={styles.requestName}>{name || (!principalsReady || directory.isPending ? 'Loading requester name...' : 'Requester name unavailable')}</span>
        <span className={styles.resource}>{actionLabels[item.requestKind]} {resource}</span>
        <span className={styles.context}>{requestKindLabels[item.requestKind]}</span>
        <span className={styles.context}>
          {item.requestKind === 'resource' && item.request.costCenter?.name && <span>{item.request.costCenter.name} · </span>}
          <time dateTime={request.createdAt}>{new Date(request.createdAt).toLocaleString()}</time>
        </span>
      </Button>
      {directory.isError && !requester.displayName && (
        <div className={styles.lookupError}>
          <Text size={200}>Requester lookup unavailable.</Text>
          <Button size="small" appearance="subtle" onClick={() => void directory.refetch()}>Retry name lookup</Button>
        </div>
      )}
    </li>
  )
}

export function RequestNotifications() {
  const api = useMosaicApi()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const headingId = useId()
  const counts = useQuery({
    queryKey: ['request-counts'],
    queryFn: () => api.getRequestCounts(),
    throwOnError: false,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
  })
  const requests = useQuery({
    queryKey: ['access-requests', 'pending'],
    queryFn: () => api.listAccessRequests('pending'),
    throwOnError: false,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    enabled: open,
  })
  const centers = useQuery({
    queryKey: ['cost-center-requests', 'pending'],
    queryFn: () => api.listCostCenterRequests('pending'),
    throwOnError: false,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    enabled: open,
  })
  const memberships = useQuery({
    queryKey: ['cost-center-membership-requests', 'notifications'],
    queryFn: () => api.listCostCenterMembershipRequests(),
    throwOnError: false, refetchInterval: 60_000, refetchIntervalInBackground: false, enabled: open,
  })
  const changes = useQuery({
    queryKey: [...changeRequestsKey, 'list'], queryFn: api.listCostCenterChangeRequests,
    throwOnError: false, refetchInterval: 60_000, refetchIntervalInBackground: false, enabled: open,
  })
  const queue = combineAdminRequests(requests.data ?? [], centers.data ?? [],
    (memberships.data ?? []).filter((item) => item.state === 'pending'
      || (item.state === 'approved' && (item.needsAdministratorAttention || item.membershipState !== 'succeeded'))), (changes.data ?? []).filter(isOpenRequest))
  const principals = useQuery({
    queryKey: ['principals'],
    queryFn: api.listPrincipals,
    enabled: open && queue.length > 0,
    throwOnError: false,
  })
  function openQueue(id?: string, kind: AdminRequest['requestKind'] = 'resource') {
    setOpen(false)
    navigate(adminRequestLink(kind, id))
  }
  const notificationLabel = counts.isSuccess
    ? `Pending approvals, ${counts.data.pendingCount} pending ${counts.data.pendingCount === 1 ? 'request' : 'requests'}`
    : 'Pending approvals'
  return (
    <Popover open={open} onOpenChange={(_, data) => setOpen(data.open)} positioning="below-end" trapFocus>
      <PopoverTrigger disableButtonEnhancement>
        <Button appearance="subtle" icon={<PersonClockRegular />} aria-label={notificationLabel}>
          {counts.isSuccess && counts.data.pendingCount > 0 && <Badge color="important" appearance="filled">{counts.data.pendingCount}</Badge>}
        </Button>
      </PopoverTrigger>
      <PopoverSurface className={styles.popover} aria-labelledby={headingId}>
        <h2 id={headingId}>Requests</h2>
        {counts.isSuccess && <Text>{requestCountsText(counts.data)}</Text>}
        {counts.isError && <Button onClick={() => void counts.refetch()}>Pending count unavailable — retry</Button>}
        {(requests.isPending || centers.isPending || memberships.isPending || changes.isPending) && <Spinner size="tiny" label="Checking pending requests" />}
        {(requests.isError || centers.isError || memberships.isError || changes.isError) && <Button onClick={() => { void requests.refetch(); void centers.refetch(); void memberships.refetch(); void changes.refetch() }}>Requests unavailable — retry</Button>}
        {requests.isSuccess && centers.isSuccess && memberships.isSuccess && changes.isSuccess && queue.length === 0 && <Text>No pending requests</Text>}
        {principals.isError && <Text className={styles.lookupError}>Registered names unavailable; using captured names or directory lookup where available.</Text>}
        {queue.length > 0 && <ul className={styles.list}>
          {queue.slice(0, 5).map((item) => (
            <RequestItem key={adminRequestKey(item.requestKind, item.request.id)} item={item} principals={principals.data} principalsReady={!principals.isPending}
              onSelect={() => openQueue(item.request.id, item.requestKind)} />
          ))}
        </ul>}
        <Button appearance="subtle" onClick={() => openQueue()}>Review requests</Button>
      </PopoverSurface>
    </Popover>
  )
}
