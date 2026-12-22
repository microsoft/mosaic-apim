import { Badge, Button, Checkbox, Field, MessageBar, MessageBarBody, Select, Textarea } from '@fluentui/react-components'
import { useMsal } from '@azure/msal-react'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, Navigate, useParams, useSearchParams } from 'react-router-dom'
import { ApiError, usePortalApi } from '../api'
import { approvalPath, approvalsKey, roleLabel, stateLabel, type ReviewDetail, type ReviewKind } from '../approvals'
import { EmptyState, ErrorState, Loading } from '../components/AsyncState'
import { centerPath } from '../contact-centers'
import { PageHeader } from '../components/PageHeader'
import { RequestFormAnswers } from '../components/RequestFormAnswers'
import { UnsavedChanges } from '../components/UnsavedChanges'
import './approvals.css'

function isKind(kind: string | undefined): kind is ReviewKind {
  return kind === 'resourceAccess' || kind === 'costCenterMembership'
}

export function ApprovalsPage() {
  const { kind, requestId } = useParams()
  if (!requestId) return <QueueRedirect />
  if (!isKind(kind)) return <Unavailable />
  return <ReviewDesk key={`${kind}:${requestId}`} kind={kind} requestId={requestId} />
}

function Unavailable() {
  return <><PageHeader title="Approval unavailable" description="This request does not exist or is outside your current reviewer assignments." />
    <Link to="/approvals">Back to approvals</Link></>
}

/** Earlier links opened the queue on its own page. It now sits in the center's workspace. */
function QueueRedirect() {
  const [params] = useSearchParams()
  const center = params.get('center')
  const next = new URLSearchParams({ tab: 'approvals' })
  const state = params.get('state')
  if (state) next.set('state', state)
  return <Navigate to={`${center ? centerPath(center) : '/managed-cost-centers'}?${next}`} replace />
}

/** One center's queue of requests its contacts can decide. */
export function ReviewQueue({ centerId, account }: { centerId: string; account: string | undefined }) {
  const api = usePortalApi()
  const [params, setParams] = useSearchParams()
  const wantedState = params.get('state')
  const state = wantedState === 'approved' || wantedState === 'denied' || wantedState === 'withdrawn' ? wantedState : 'pending'
  const queue = useInfiniteQuery({
    queryKey: [...approvalsKey, account, 'queue', centerId, state],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) => api.listApprovals(centerId, state, pageParam),
    getNextPageParam: page => page.nextCursor ?? undefined,
    retry: false,
  })
  const items = queue.data?.pages.flatMap(page => page.items) ?? []
  return <>
    <div className="approval-filters">
      <Field label="Request status"><Select value={state} onChange={(_, data) => setParams(previous => {
        const next = new URLSearchParams(previous)
        next.set('state', data.value)
        return next
      })}>
        {Object.entries(stateLabel).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </Select></Field>
    </div>
    {queue.isPending && <Loading label="Loading the approval queue" />}
    {queue.isError && <><ErrorState error={queue.error} /><Button onClick={() => void queue.refetch()}>Reload queue</Button></>}
    {queue.isSuccess && (!items.length
      ? <EmptyState title={`No ${stateLabel[state].toLowerCase()} requests`}>Your own requests stay in My requests for someone else to review.</EmptyState>
      : <ul className="cost-center-list" aria-label="Approval queue">
        {items.map(item => <li key={`${item.kind}:${item.id}`} className="approval-queue-row">
          <div><Link to={`${approvalPath(item.kind, item.id)}?state=${state}`}>{item.title}</Link>
            <p>{item.requester ?? 'Requester name unavailable'} · {item.kind === 'resourceAccess' ? 'Resource access' : 'Membership'}</p></div>
          <Badge appearance="outline">{stateLabel[item.state]}</Badge>
        </li>)}
      </ul>)}
    {queue.isSuccess && queue.hasNextPage && <Button disabled={queue.isFetchingNextPage} onClick={() => void queue.fetchNextPage()}>Load more requests</Button>}
  </>
}

function ReviewDesk({ kind, requestId }: { kind: ReviewKind; requestId: string }) {
  const api = usePortalApi()
  const { accounts } = useMsal()
  const queryClient = useQueryClient()
  const [params] = useSearchParams()
  const key = [...approvalsKey, accounts[0]?.homeAccountId, kind, requestId]
  const detail = useQuery({
    queryKey: key, queryFn: () => api.getApproval(kind, requestId),
    retry: false, gcTime: 0, refetchOnMount: 'always',
  })
  const [reason, setReason] = useState('')
  const [acknowledged, setAcknowledged] = useState(false)
  const decide = useMutation({
    mutationFn: ({ outcome, revision }: { outcome: 'approve' | 'deny'; revision: string }) =>
      api.decideApproval(kind, requestId, outcome, {
        revision, reason: reason.trim(), acknowledgeMembershipChanges: acknowledged,
      }),
    retry: false,
    onSuccess: saved => {
      queryClient.setQueryData(key, saved)
      setReason('')
      setAcknowledged(false)
      for (const list of ['queue', 'waiting']) {
        void queryClient.invalidateQueries({ queryKey: [...approvalsKey, accounts[0]?.homeAccountId, list] })
      }
    },
    onError: () => { void detail.refetch() },
  })
  if (detail.isError) {
    if (detail.error instanceof ApiError && detail.error.status === 404) return <Unavailable />
    return <><PageHeader title="Review request" /><ErrorState error={detail.error} />
      <Button onClick={() => void detail.refetch()}>Reload request</Button> <Link to="/approvals">Back to approvals</Link></>
  }
  if (detail.isPending) return <Loading label="Checking access to this request" />
  const request = detail.data
  const member = request.kind === 'costCenterMembership'
  const blocked = decide.isPending || detail.isFetching || !reason.trim()
  const back = new URLSearchParams({ tab: 'approvals', state: params.get('state') ?? 'pending' })
  return <>
    <UnsavedChanges dirty={request.canDecide && (Boolean(reason.trim()) || acknowledged)} title="Discard this decision draft?" />
    <Link className="approval-back" to={`${centerPath(request.scope.center.id)}?${back}`}>Back to {request.scope.center.name} approvals</Link>
    <PageHeader title={request.scope.center.name}
      description={`Review desk · ${request.scope.roles.map(role => roleLabel[role]).join(' and ')} · This cost center only`} />
    <article className="approval-dossier" aria-labelledby="review-title">
      <header className="approval-heading">
        <div><h2 id="review-title">{request.title}</h2><p>{request.requester ?? 'Requester name unavailable'}
          {request.environment ? ` · ${request.environment}` : ''}</p></div>
        <Badge appearance="outline">{stateLabel[request.state]}</Badge>
      </header>
      <div className="approval-evidence">
        <div>
          {request.justification && <><h3>Requester justification</h3><p className="approval-long-text">{request.justification}</p></>}
          {request.recordedForm ? <RequestFormAnswers form={request.recordedForm} reviewer />
            : !member && <p>No governance answers were recorded for this request.</p>}
          {request.decisionAt && <section><h3>Decision history</h3>
            <p>{stateLabel[request.state]}{request.decidedByYou ? ' by you' : ''} · {new Date(request.decisionAt).toLocaleString()}</p>
            {request.decisionReason && <p className="approval-long-text">{request.decisionReason}</p>}
            <MembershipOutcome request={request} />
          </section>}
        </div>
        <aside className="approval-effect" aria-labelledby="approval-effect-title">
          <h3 id="approval-effect-title">Boundary &amp; effect</h3>
          <p>Only <strong>{request.scope.center.name}</strong> is in scope. Denying does not create access.</p>
          {member ? <p>Approval authorizes adding this requester to the center’s Entra group. Confirmed membership and gateway access are separate. Request-only offerings still need their own approval.</p>
            : <><p>Approval records one grant for this exact offering and cost center. The gateway is unchanged until an administrator reviews and applies the plan.</p>
              <p>{request.hasPersonLimits ? 'The center’s configured per-person limits apply. You cannot override them.'
                : 'No per-person limits are configured for this offering. Other existing controls still apply.'}</p></>}
          {request.canDecide && request.approvalBlocked && <MessageBar intent="warning"><MessageBarBody>
            This request cannot be approved here. Ask an administrator to review it.
          </MessageBarBody></MessageBar>}
        </aside>
      </div>
      {decide.isError && <ErrorState error={decide.error} />}
      {request.canDecide && <form className="approval-decision" onSubmit={event => event.preventDefault()}>
        <div>
          <Field label="Decision reason" required>
            <Textarea value={reason} onChange={(_, data) => setReason(data.value)} maxLength={2000}
              disabled={decide.isPending} resize="vertical" />
          </Field>
          {member && <Checkbox label="I acknowledge the directory membership change" checked={acknowledged}
            disabled={decide.isPending} onChange={(_, data) => setAcknowledged(data.checked === true)} />}
        </div>
        <div className="approval-actions">
          <Button type="button" disabled={blocked} onClick={() => decide.mutate({ revision: request.revision, outcome: 'deny' })}>Deny request</Button>
          <Button type="button" appearance="primary" disabled={blocked || request.approvalBlocked || (member && !acknowledged)}
            onClick={() => decide.mutate({ revision: request.revision, outcome: 'approve' })}>
            {member ? 'Approve membership' : 'Approve resource access'}
          </Button>
        </div>
        <p>Portal and administrator reviewers share one decision. Your current assignment is checked again when you decide.</p>
      </form>}
    </article>
  </>
}

function MembershipOutcome({ request }: { request: ReviewDetail }) {
  if (request.kind !== 'costCenterMembership' || request.state !== 'approved') return null
  if (request.membershipState === 'succeeded') return <p>Directory membership confirmed. Gateway access is separate.</p>
  if (request.membershipState === 'pending') return <p>Membership is not yet confirmed.</p>
  return <p>Membership could not be confirmed. An administrator can review the directory operation.</p>
}
