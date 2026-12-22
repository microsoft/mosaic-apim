import { Badge, Button, Card } from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiError, usePortalApi } from '../api'
import { centerPath, changeStatus, contactCenterKey, describeChange, type ContactChangeRequest } from '../contact-centers'
import { EmptyState, ErrorState, Loading } from './AsyncState'

const shortDate = (value: string) => new Date(value).toLocaleDateString(undefined, { dateStyle: 'medium' })

/** The center's change requests, or the one a notification linked to. */
export function ContactChangeRequests({ centerId, account }: { centerId: string; account: string | undefined }) {
  const api = usePortalApi()
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const linked = params.get('request')
  const [confirming, setConfirming] = useState<string | null>(null)
  const key = [...contactCenterKey(account, centerId), 'changes']
  const list = useQuery({ queryKey: key, queryFn: () => api.listContactChangeRequests(centerId), retry: false, enabled: !linked })
  const one = useQuery({
    queryKey: [...key, linked], queryFn: () => api.getContactChangeRequest(centerId, linked!),
    retry: false, enabled: Boolean(linked), refetchOnMount: 'always',
  })
  const withdraw = useMutation({
    mutationFn: (id: string) => api.withdrawContactChangeRequest(centerId, id),
    retry: false,
    onSettled: () => { setConfirming(null); void queryClient.invalidateQueries({ queryKey: key }) },
  })
  const active = linked ? one : list
  const requests: ContactChangeRequest[] = linked ? (one.data ? [one.data] : []) : list.data ?? []
  function showAll() {
    const next = new URLSearchParams(params)
    next.delete('request')
    setParams(next)
  }
  return <>
    {linked && <p className="request-filters">Showing the linked request. <Button onClick={showAll}>Show all change requests</Button></p>}
    {active.isPending && <Loading label="Loading change requests" />}
    {active.isError && (linked && active.error instanceof ApiError && active.error.status === 404
      ? <EmptyState title="Request unavailable">This request doesn’t exist or isn’t for this cost center.</EmptyState>
      : <div className="request-load-error"><ErrorState error={active.error} /><Button onClick={() => void active.refetch()}>Retry change requests</Button></div>)}
    {withdraw.isError && <ErrorState error={withdraw.error} />}
    {list.isSuccess && !linked && !requests.length && <EmptyState title="No change requests">
      <Link to={`${centerPath(centerId)}/change`}>Request a change</Link> to ask an administrator for a new budget or setting.
    </EmptyState>}
    <div className="request-list">{requests.map((request) => {
      const text = describeChange(request)
      const status = changeStatus(request)
      return <Card key={request.id} className="request-card" role="group" aria-label={text.title}>
        <div className="section-header">
          <div><h2>{text.title}</h2><p>{text.subject} · asked by {request.requestedByYou ? 'you' : request.requesterName ?? 'another contact'} on {shortDate(request.createdAt)}</p></div>
          <Badge className="card-header-badge" appearance="tint" color={status.color}>{status.label}</Badge>
        </div>
        <dl className="metadata-list center-facts">
          {text.before && <div><dt>When asked</dt><dd>{text.before}</dd></div>}
          <div><dt>Asked for</dt><dd>{text.after}</dd></div>
          {text.approved && <div><dt>Approved</dt><dd>{text.approved}</dd></div>}
          <div><dt>Why</dt><dd>{request.justification}</dd></div>
          {request.decidedAt && request.state !== 'withdrawn' && <div><dt>Decision</dt>
            <dd>{request.state === 'approved' ? 'Approved' : 'Denied'} by {request.decidedByName ?? 'an administrator'} on {shortDate(request.decidedAt)}.
              {request.decisionNote && ` ${request.decisionNote}`}</dd></div>}
        </dl>
        {request.state === 'approved' && request.applyState === 'notApplicable' &&
          <p className="connection-note">An administrator makes this kind of change by hand.</p>}
        {request.state === 'pending' && request.requestedByYou && <div className="request-actions">
          {confirming === request.id ? <>
            <span>Withdraw this request?</span>
            <Button appearance="primary" disabled={withdraw.isPending} onClick={() => withdraw.mutate(request.id)}>Withdraw</Button>
            <Button disabled={withdraw.isPending} onClick={() => setConfirming(null)}>Keep it</Button>
          </> : <Button onClick={() => setConfirming(request.id)}>Withdraw request</Button>}
        </div>}
      </Card>
    })}</div>
  </>
}
