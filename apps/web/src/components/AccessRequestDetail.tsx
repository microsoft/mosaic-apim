import {
  Accordion, AccordionHeader, AccordionItem, AccordionPanel, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface,
  DialogTitle, MessageBar, MessageBarBody, Text,
} from '@fluentui/react-components'
import { useRef, useState } from 'react'
import { optionLabels, questionName } from '../approval-policy'
import { cloudLabel } from '../cloud-label'
import { environmentLabel } from '../environments'
import { requesterDisplay } from '../requester-display'
import type { AccessRequest, EnvironmentCatalogView, Principal, RequestFormSnapshotView, RequestQuestionView } from '../types'
import styles from './AccessRequestDetail.module.css'
import { AccessRequestRequester } from './AccessRequestRequester'
import { ErrorState, Loading } from './AsyncState'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { useRecordedRequestForm } from './useRecordedRequestForm'

const moment = (value: string) => new Date(value).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })
const day = (value: string) => new Date(value).toLocaleDateString([], { dateStyle: 'medium' })

function answerText(form: RequestFormSnapshotView, question: RequestQuestionView) {
  const value = form.answers.find(item => item.questionId === question.id)?.value
  if (value === undefined) return 'Not answered'
  if (typeof value === 'boolean') return value ? 'Agreed' : 'Not agreed'
  if (typeof value === 'string') return question.kind === 'singleChoice' ? optionLabels(question, [value])[0] : value
  return [...optionLabels(question, value.optionIds), ...(value.customText === undefined ? [] : [`Other: “${value.customText}”`])].join(', ')
}

function Answers({ form, questions, accepted }: {
  form: RequestFormSnapshotView; questions: RequestQuestionView[]; accepted?: Map<string, string[]>
}) {
  return <dl className={styles.answers}>{questions.map(question => <div key={question.id}><dt>{questionName(question)}</dt>
    <dd>{answerText(form, question)}
      {question.helpText && <small>The form said: {question.helpText}</small>}
      {Boolean(accepted?.get(question.id)?.length) &&
      <small>The policy accepts: {optionLabels(question, accepted?.get(question.id) ?? []).join(', ')}</small>}</dd></div>)}</dl>
}

/** What was asked, what was decided and why come first. Identifiers wait behind Technical details. */
export function AccessRequestDetail({ request, resourceName, principals, principalsPending, catalog, canApprove, busy, onApprove, onDeny, onShowGrant }: {
  request: AccessRequest; resourceName: string; principals?: Principal[]; principalsPending: boolean; catalog?: EnvironmentCatalogView
  canApprove: boolean; busy: boolean; onApprove: () => void; onDeny: () => void; onShowGrant: (id: string) => void
}) {
  const [denying, setDenying] = useState(false)
  const denySurface = useRef<HTMLDivElement>(null)
  const denyMotion = useDialogFocusReturn({ open: denying, surfaceRef: denySurface })
  const { hasForm, form, detail } = useRecordedRequestForm(request)
  const provenance = detail.data?.approvalProvenance ?? request.approvalProvenance
  const automatic = request.state === 'approved' && provenance?.origin === 'policy'
  const accepted = automatic ? provenance?.answerEvidence : null
  const checks = accepted ? new Map(accepted.conditions.map(item => [item.questionId, item.optionIds])) : undefined
  const requester = requesterDisplay(request, principals)
  const person = requester.displayName ?? 'Someone whose name is unavailable'
  const decidedBy = principals?.find(item => item.objectId.toLowerCase() === request.decidedByObjectId?.toLowerCase())?.label
  const current = request.resourceSummary?.environment ?? null
  const moved = (request.requestedEnvironment ?? null) !== current
  const cloud = request.resourceSummary?.azureCloud ?? request.resourceSnapshot?.azureCloud ?? 'commercial'
  const pending = request.state === 'pending'
  const others = form && checks ? form.questions.filter(item => !checks.has(item.id)) : []
  const outcome = {
    pending: 'Waiting for your decision', withdrawn: 'Withdrawn by the requester',
    approved: automatic ? 'Approved automatically' : decidedBy ? `Approved by ${decidedBy}` : 'Approved',
    denied: decidedBy ? `Denied by ${decidedBy}` : 'Denied',
  }[request.state]
  return <div className={styles.detail}>
    <div className={styles.head}>
      <div><h3>{person} asked for {resourceName}</h3>
        {requester.username && requester.username !== person && <Text className={styles.muted}><bdi>{requester.username}</bdi></Text>}</div>
      <div className={styles.actions}>
        {pending && <><Button appearance="primary" disabled={!canApprove || busy} onClick={onApprove}>Approve</Button>
          <Button disabled={busy} onClick={() => setDenying(true)}>Deny</Button></>}
        {request.grantedEntitlementId && <Button onClick={() => onShowGrant(request.grantedEntitlementId!)}>See their access</Button>}
      </div>
    </div>
    <div className={styles.outcome} data-state={request.state}>
      <div>{outcome}</div>
      <Text>{pending ? `Sent ${moment(request.createdAt)}.` : automatic
        ? <>{provenance?.policyName ? <>The policy <strong>{provenance.policyName}</strong></> : 'An approval policy'} approved this{request.decidedAt && ` on ${moment(request.decidedAt)}`}. No person reviewed it.</>
        : request.decidedAt ? `Decided ${moment(request.decidedAt)}.` : `Updated ${moment(request.updatedAt)}.`}
      {request.state === 'approved' && " Check their access to see if it's ready to use."}</Text>
      {request.decisionNote && <Text>Note: {request.decisionNote}</Text>}
    </div>
    {pending && request.resourceSummary?.available === false && <MessageBar intent="warning"><MessageBarBody>This is no longer available, so the request can't be approved.</MessageBarBody></MessageBar>}
    {pending && moved && <MessageBar intent="warning"><MessageBarBody>It moved from {environmentLabel(catalog, request.requestedEnvironment ?? null)} to {environmentLabel(catalog, current)} after they asked.</MessageBarBody></MessageBar>}
    <dl className={styles.facts}>
      <div><dt>Environment</dt><dd>{environmentLabel(catalog, request.requestedEnvironment ?? null)}</dd></div>
      <div><dt>Cost center</dt><dd>{request.costCenter?.name ?? 'Their default'}</dd></div>
      <div><dt>Requested</dt><dd>{day(request.createdAt)}</dd></div>
      {cloud === 'government' && <div><dt>Cloud</dt><dd>{cloudLabel(cloud)}</dd></div>}
    </dl>
    <section className={styles.section}><h4>Why they need it</h4><Text>{request.justification?.trim() || 'They gave no reason.'}</Text></section>
    {hasForm && <section className={styles.section} aria-label={checks ? 'Answers the policy checked' : 'Their answers'}><h4>{checks ? 'Answers the policy checked' : 'Their answers'}</h4>
      {form ? <><Answers form={form} questions={checks ? form.questions.filter(item => checks.has(item.id)) : form.questions} accepted={checks} />
        <Text size={200} className={styles.muted}>These are the requester's own statements, not proof that they're allowed or that their data is safe.</Text></>
        : detail.isError ? <><ErrorState error={detail.error} /><div><Button onClick={() => void detail.refetch()}>Retry answers</Button></div></>
          : detail.isSuccess ? <Text role="alert">Their recorded answers are unavailable. Don't use today's form in their place.</Text>
            : <Loading label="Loading their answers" />}
    </section>}
    <Accordion collapsible multiple className={styles.fold}>
      {form && others.length > 0 && <AccordionItem value="others"><AccordionHeader>Other answers ({others.length})</AccordionHeader>
        <AccordionPanel><Answers form={form} questions={others} /></AccordionPanel></AccordionItem>}
      <AccordionItem value="technical"><AccordionHeader>Technical details</AccordionHeader><AccordionPanel>
        <AccessRequestRequester requester={requester} registrationPending={principalsPending} />
        <dl className={styles.technical}>
          <div><dt>Request ID</dt><dd className="mono">{request.id}</dd></div>
          {form && <div><dt>Form version</dt><dd>{form.revision}</dd></div>}
          {automatic && <><div><dt>Policy ID</dt><dd className="mono">{provenance?.policyId}</dd></div>
            <div><dt>Policy revision</dt><dd>{provenance?.policyRevision}</dd></div></>}
          {request.decidedByObjectId && <div><dt>Decided by</dt><dd className="mono">{request.decidedByObjectId}</dd></div>}
          <div><dt>Current environment</dt><dd>{environmentLabel(catalog, current)}</dd></div>
          <div><dt>Cloud</dt><dd>{cloudLabel(cloud)}</dd></div>
          <div><dt>Requested (UTC)</dt><dd>{request.createdAt}</dd></div>
          {request.decidedAt && <div><dt>Decided (UTC)</dt><dd>{request.decidedAt}</dd></div>}
          <div><dt>Updated (UTC)</dt><dd>{request.updatedAt}</dd></div>
        </dl>
      </AccordionPanel></AccordionItem>
    </Accordion>
    <Dialog open={denying} surfaceMotion={denyMotion} onOpenChange={(_, data) => setDenying(data.open)}><DialogSurface ref={denySurface}><DialogBody>
      <DialogTitle>Deny this request?</DialogTitle>
      <DialogContent>{person} won't get access to {resourceName}. They can send a new request later.</DialogContent>
      <DialogActions><Button onClick={() => setDenying(false)}>Cancel</Button>
        <Button appearance="primary" onClick={() => { setDenying(false); onDeny() }}>Deny request</Button></DialogActions>
    </DialogBody></DialogSurface></Dialog>
  </div>
}
