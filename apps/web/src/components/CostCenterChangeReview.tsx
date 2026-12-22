import { Badge, Button, Field, Input, MessageBar, MessageBarBody, MessageBarTitle, ProgressBar, Text, Textarea, Title3 } from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { formatPercent } from '../budgets'
import {
  changeOutcome, changeRequestsKey, changeTitle, contactRoleText, proposedText, valueText,
  type AdminCostCenterChangeDetail, type AdminCostCenterChangeRequest,
} from '../cost-center-changes'
import { formatCost } from '../cost-format'
import { ErrorState, Loading } from './AsyncState'
import { completeWorkspaceNavigation } from './WorkspaceLeaveGuard'
import { WorkspaceEditorFrame } from './WorkspaceEditorFrame'
import styles from './CostCenterSetup.module.css'

const when = (value: string) => new Date(value).toLocaleString()
const actionText = { block: 'blocks calls', continue: 'lets calls continue, and warns' } as const

function Badges({ request }: { request: AdminCostCenterChangeRequest }) {
  return <div className={styles.actions}>
    <Badge appearance="outline">Cost-center change</Badge><Badge appearance="tint">{request.state}</Badge>
    {request.needsAdministratorAttention && <Badge color="warning" appearance="tint">Not applied yet</Badge>}
  </div>
}

function Technical({ request }: { request: AdminCostCenterChangeRequest }) {
  return <details><summary>Technical details</summary><dl className={styles.facts}>
    <div><dt>Request ID</dt><dd>{request.id}</dd></div>
    <div><dt>Contact&apos;s object ID</dt><dd>{request.requesterObjectId}</dd></div>
    {request.decidedByObjectId && <div><dt>Decided by</dt><dd>{request.decidedByObjectId}</dd></div>}
  </dl></details>
}

/** The selected change request beside the queue. */
export function CostCenterChangeSummary({ request, onReview }: { request: AdminCostCenterChangeRequest; onReview?: () => void }) {
  const { change } = request
  return <section className={styles.stack} aria-label="Cost-center change request">
    <Title3 as="h3">{changeTitle(request)}</Title3>
    <Badges request={request} />
    <dl className={styles.facts}>
      <div><dt>Asked by</dt><dd>{request.requesterName ?? 'Name unavailable'}, {contactRoleText(request.requesterRoles)}, on {when(request.createdAt)}</dd></div>
      {change.kind !== 'other' && <div><dt>When asked</dt><dd>{valueText(change, request.before)}</dd></div>}
      <div><dt>Asked for</dt><dd>{proposedText(change)}</dd></div>
      <div><dt>Why</dt><dd>{request.justification}</dd></div>
      <div><dt>Outcome</dt><dd>{changeOutcome(request)}</dd></div>
      {request.approvedAmount && <div><dt>Approved amount</dt><dd>{formatCost(request.approvedAmount)} a month</dd></div>}
      {request.decidedAt && <div><dt>{request.state === 'withdrawn' ? 'Withdrawn' : 'Decided'}</dt><dd>{request.decidedByName ? `${request.decidedByName}, ` : ''}{when(request.decidedAt)}</dd></div>}
      {request.decisionNote && <div><dt>Note</dt><dd>{request.decisionNote}</dd></div>}
    </dl>
    <Link to={`/cost-centers/${encodeURIComponent(request.costCenter.id)}?tab=${change.kind === 'other' ? 'overview' : 'budget'}`}>Open {request.costCenter.name}</Link>
    {onReview && (request.state === 'pending' || request.needsAdministratorAttention) && <div><Button appearance="primary" onClick={onReview}>
      {request.state === 'pending' ? 'Review change request' : 'Finish applying this change'}</Button></div>}
    <Technical request={request} />
  </section>
}

function Comparison({ detail, amount }: { detail: AdminCostCenterChangeDetail; amount: number | null }) {
  const { change, current, standing } = detail
  if (change.kind === 'other') return <dl className={styles.facts}><div><dt>Asked for</dt><dd>{change.description}</dd></div></dl>
  const shared = change.kind === 'sharedBudget'
  const target = shared ? amount ?? change.amount : null
  return <div className={styles.grid}>
    <div className={styles.stack}>
      <Text weight="semibold">Today: {valueText(change, current)}</Text>
      {shared && standing && <ProgressBar aria-label={`${formatPercent(standing.used)} of today's budget used`} thickness="large" max={1}
        value={Math.min(standing.used ?? 0, 1)} color={(standing.used ?? 0) >= 1 ? 'error' : (standing.used ?? 0) >= 0.8 ? 'warning' : 'success'} />}
      {shared && standing && <Text>{formatCost(standing.monthToDate, 'Not priced yet')} spent this month, {formatPercent(standing.used)} of it.
        {standing.forecast !== null && ` Forecast ${formatCost(standing.forecast)}.`}</Text>}
      {shared && current?.action && <Text className={styles.muted}>At 100% it {actionText[current.action]}.</Text>}
    </div>
    <div className={styles.stack}>
      <Text weight="semibold">{amount !== null && shared ? 'You would approve' : 'Asked for'}: {target !== null ? `${formatCost(target)} a month` : proposedText(change)}</Text>
      {shared && target !== null && standing?.monthToDate != null && <Text>The month so far would be {formatPercent(standing.monthToDate / target)} of it
        {standing.forecast !== null && `, and the forecast ${standing.forecast <= target ? 'stays under it' : 'still passes it'}`}.</Text>}
      {shared && change.action && change.action !== current?.action && <Text>At 100% it would change to: {actionText[change.action]}.</Text>}
      <Text className={styles.muted}>{shared ? 'Warning levels and who is emailed stay as they are.' : 'Who holds the role, and the other roles, stay as they are.'}</Text>
    </div>
  </div>
}

/** Full-workspace review. The server re-reads the request and today's value before it decides or applies. */
export function CostCenterChangeReview({ requestId, onBack }: { requestId: string; onBack: () => void }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const key = [...changeRequestsKey, 'selected', requestId]
  const detail = useQuery({ queryKey: key, queryFn: () => api.getCostCenterChangeRequest(requestId), retry: false, refetchOnMount: 'always' })
  const [note, setNote] = useState('')
  const [amount, setAmount] = useState('')
  const [noteError, setNoteError] = useState(false)
  const act = useMutation({
    mutationFn: ({ action, revision }: { action: 'approve' | 'deny' | 'apply' | 'close'; revision: string }) => {
      const trimmed = note.trim()
      if (action === 'approve') return api.approveCostCenterChangeRequest(requestId, {
        revision, ...(trimmed ? { note: trimmed } : {}), ...(amount.trim() ? { amount: Number(amount) } : {}),
      })
      if (action === 'deny') return api.denyCostCenterChangeRequest(requestId, { revision, note: trimmed })
      return action === 'apply' ? api.applyCostCenterChangeRequest(requestId, { revision })
        : api.closeCostCenterChangeRequest(requestId, { revision })
    },
    retry: false,
    onSuccess: (saved) => {
      client.setQueryData(key, saved)
      // A change that was approved but not applied stays open here, with what to do next.
      if (!saved.needsAdministratorAttention) completeWorkspaceNavigation(onBack)
      else { setNote(''); setAmount('') }
    },
    onError: () => { void detail.refetch() },
    onSettled: () => Promise.all([
      client.invalidateQueries({ queryKey: [...changeRequestsKey, 'list'] }),
      client.invalidateQueries({ queryKey: ['request-counts'] }),
      client.invalidateQueries({ queryKey: ['budgets'] }),
      client.invalidateQueries({ queryKey: ['cost-centers'] }),
    ]),
  })
  const request = detail.data
  if (!request) return <WorkspaceEditorFrame title="Review cost-center change" onBack={onBack} backLabel="Back to requests">
    {detail.isError ? <><ErrorState title="Change request unavailable" error={detail.error} /><Button onClick={() => void detail.refetch()}>Retry</Button></>
      : <Loading label="Reading the request and today's value" />}
  </WorkspaceEditorFrame>
  const pending = request.state === 'pending'
  const typed = amount.trim() ? Number(amount) : null
  const amountError = typed !== null && !(typed >= 0.01)
  const busy = act.isPending || detail.isFetching
  const run = (action: 'approve' | 'deny' | 'apply' | 'close') => {
    if (action === 'deny' && !note.trim()) { setNoteError(true); return }
    act.mutate({ action, revision: request.revision })
  }
  const byHand = request.change.kind === 'other'
  return <WorkspaceEditorFrame title={pending ? 'Review cost-center change' : 'Apply an approved change'}
    description={`${request.costCenter.name} (${request.costCenter.code}) · asked by ${request.requesterName ?? 'a contact'}, its ${contactRoleText(request.requesterRoles)}, on ${when(request.createdAt)}`}
    onBack={onBack} onCancel={onBack} backLabel="Back to requests" dirty={Boolean(note.trim() || amount.trim())}
    pending={act.isPending} pendingLabel="Saving the decision…" error={act.error?.message}
    primaryAction={pending || request.needsAdministratorAttention ? {
      label: pending ? (byHand ? 'Approve request' : 'Approve and apply') : 'Apply again',
      disabled: busy || amountError || request.applying || Boolean(request.blockedReason), onClick: () => run(pending ? 'approve' : 'apply'),
    } : undefined}>
    <div className={styles.stack}>
      <Title3 as="h3">{changeTitle(request)}</Title3>
      <Badges request={request} />
      {request.applyState === 'failed' && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
        <MessageBarTitle>Approved, but not applied</MessageBarTitle> {request.applyError} The decision is recorded. Apply it again, or close it if it&apos;s no longer needed.
      </MessageBarBody></MessageBar>}
      {request.applying && <MessageBar intent="info"><MessageBarBody>
        This change is being applied right now. If it doesn&apos;t finish within five minutes, you can apply it again or close it.
        {' '}<Button size="small" disabled={busy} onClick={() => void detail.refetch()}>Check again</Button>
      </MessageBarBody></MessageBar>}
      {request.blockedReason && <MessageBar intent="warning"><MessageBarBody>{request.blockedReason} {pending ? 'You can still deny the request.' : 'Close it without applying.'}</MessageBarBody></MessageBar>}
      {request.changedSinceRequest && !request.blockedReason && <MessageBar intent="warning"><MessageBarBody>
        This has changed since it was asked for: it was {valueText(request.change, request.before)} then.
      </MessageBarBody></MessageBar>}
      {!request.requesterIsContact && <MessageBar intent="info"><MessageBarBody>
        {request.requesterName ?? 'The person who asked'} is no longer a contact for this cost center, and won&apos;t be told the outcome.
      </MessageBarBody></MessageBar>}
      <Comparison detail={request} amount={typed !== null && !amountError ? typed : null} />
      <dl className={styles.facts}><div><dt>Why</dt><dd>{request.justification}</dd></div></dl>
      {pending && <>
        <MessageBar intent="info"><MessageBarBody>
          {byHand ? 'Approving only records your decision. Make the change yourself in the cost center.'
            : 'Approving saves the new amount straight away, under your name. Nothing else about the budget changes.'}
          {' '}The cost center&apos;s contacts are told the outcome.
        </MessageBarBody></MessageBar>
        <div className={styles.grid}>
          {request.change.kind === 'sharedBudget' && <Field label="Approve a different amount (optional)" hint="Leave empty to approve the amount asked for."
            validationState={amountError ? 'error' : 'none'} validationMessage={amountError ? 'Enter at least $0.01.' : undefined}>
            <Input type="number" min={0.01} step="0.01" contentBefore="$" placeholder={String(request.change.amount)} value={amount} disabled={act.isPending} onChange={(_, data) => setAmount(data.value)} />
          </Field>}
          <Field label="Note to the contacts" hint="Required when you deny." validationState={noteError ? 'error' : 'none'} validationMessage={noteError ? 'Say why you are denying this.' : undefined}>
            <Textarea rows={2} maxLength={2000} value={note} disabled={act.isPending} onChange={(_, data) => { setNote(data.value); setNoteError(false) }} />
          </Field>
        </div>
        <div><Button disabled={busy} onClick={() => run('deny')}>Deny request</Button></div>
      </>}
      {request.needsAdministratorAttention && <div><Button disabled={busy || request.applying} onClick={() => run('close')}>Close without applying</Button></div>}
      <Technical request={request} />
    </div>
  </WorkspaceEditorFrame>
}
