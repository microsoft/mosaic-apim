import {
  Badge, Button, Checkbox, Field, Input, MessageBar, MessageBarBody, ProgressBar, Radio, RadioGroup,
  Select, Text,
} from '@fluentui/react-components'
import { CheckmarkCircleFilled, InfoRegular, SubtractCircleRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, type Ref, type RefObject, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMosaicApi } from '../api'
import {
  blocked, currentStep, latest, lookAgainIn, maybeCutOff, moment, nameList, onlyWaiting, publicationNames,
  publicationPath, retirementQueryKey, stillPublished, unfinished, type RetireStep,
} from '../gateway-retirement'
import type {
  SelfHostedGateway, SelfHostedGoneCause, SelfHostedRetirement, SelfHostedRetirementPublication,
} from '../types'
import { ErrorState, Loading } from './AsyncState'
import { runtimeQueryKey } from './GatewayRuntimePicker'
import { RecordProofRun } from './RuntimeEvidence'
import { RemovalDialog } from './RemovalDialog'
import { UnpublishDialog } from './UnpublishDialog'
import { restoreFocusTo } from './useDialogFocusReturn'
import { WorkspaceEditorFrame } from './WorkspaceEditorFrame'
import styles from './RetireGateway.module.css'

const causes: Record<SelfHostedGoneCause, string> = {
  removed: 'We removed the gateway',
  clusterDeleted: 'Its cluster was deleted',
  lost: 'We lost access to where it ran',
}
const kind = (item: SelfHostedRetirementPublication) => item.target === 'mcp' ? 'MCP server' : 'Model'
const be = (items: unknown[], one: string, more: string) => items.length === 1 ? one : more

/** What a publication's row says beside its name: that there's only a record, and which grants go before it. */
function rowNote(item: SelfHostedRetirementPublication) {
  const unpublished = item.state === 'notPublished' ? 'Not published' : ''
  if (!item.grants) return unpublished
  const which = item.grants === 1 ? 'grant' : `${item.grants} grants`
  const disabled = item.grants === 1 ? 'even if it’s disabled' : 'disabled ones too'
  return `${unpublished && `${unpublished}. `}${item.recordOnly ? `Remove its ${which} first, ${disabled}.`
    : `Before its record can go, remove its ${which}, ${disabled}.`}`
}

type StepState = 'done' | 'now' | 'later' | 'skipped'

function Step({ number, state, title, note, headingRef, children }: {
  number: RetireStep; state: StepState; title: string; note?: ReactNode
  headingRef?: Ref<HTMLHeadingElement>; children?: ReactNode
}) {
  return <li className={styles[state]} aria-current={state === 'now' ? 'step' : undefined}>
    {state === 'done' ? <span className={styles.mark} role="img" aria-label="Done"><CheckmarkCircleFilled fontSize={28} /></span>
      : state === 'skipped' ? <span className={styles.mark} role="img" aria-label="Not needed"><SubtractCircleRegular fontSize={24} /></span>
        : <span className={styles.mark}>{number}</span>}
    <div className={styles.body}>
      <h3 ref={headingRef} tabIndex={-1}>{title}</h3>
      {note && <Text block className={styles.muted}>{note}</Text>}
      {children}
    </div>
  </li>
}

function Fact({ good, children }: { good?: boolean; children: ReactNode }) {
  return <li><span className={good ? styles.good : styles.info} role="img" aria-label={good ? 'Checked' : 'Note'}>
    {good ? <CheckmarkCircleFilled fontSize={20} /> : <InfoRegular fontSize={20} />}</span><div>{children}</div></li>
}

function OpenLinks({ items }: { items: SelfHostedRetirementPublication[] }) {
  return <span className={styles.row}>{items.map((item) =>
    <Link key={item.publicationId} to={publicationPath(item)}>Open {item.displayName}</Link>)}</span>
}

/** When the report lets the first unpublish through, in words that hold before it's made. */
function thenWhat(value: SelfHostedRetirement) {
  const left = stillPublished(value)
  if (left.some((item) => item.state === 'interrupted' || unfinished(item))) {
    return `Its interrupted run can then be recovered. The ${value.quietHours} hours start when that’s done.`
  }
  if (left.some((item) => item.state === 'notAttached') || !value.readyAt) {
    return `You can unpublish ${value.quietHours} hours after you report it.`
  }
  return Date.parse(value.readyAt) <= Date.now()
    ? 'You can then unpublish straight away.' : `You can then unpublish from ${moment(value.readyAt)}.`
}

function GoneForm({ runtime, value, onReported }: {
  runtime: SelfHostedGateway; value: SelfHostedRetirement; onReported: () => void
}) {
  const api = useMosaicApi()
  const [cause, setCause] = useState<SelfHostedGoneCause | ''>('')
  const [stopped, setStopped] = useState(false)
  const [portal, setPortal] = useState(false)
  const [name, setName] = useState('')
  const report = useMutation({
    mutationFn: (chosen: SelfHostedGoneCause) => api.reportSelfHostedGone(runtime.parentGatewayId, runtime.id, {
      gatewayName: name, cause: chosen, noCopyRunning: true, ...(value.gatewayInApim ? { noInstanceInPortal: true } : {}),
    }),
    onSuccess: onReported,
  })
  const left = stillPublished(value)
  const answered = left.filter((item) => item.state === 'answered')
  if (answered.length) return <MessageBar intent="warning" layout="multiline"><MessageBarBody>
    {runtime.gatewayName} was still running on {moment(latest(answered.map((item) => item.answeredAt)) ?? '')}, after
    it was closed. If it’s gone now, apply {publicationNames(answered)} again with every grant disabled. The wait
    starts again from then. <OpenLinks items={answered} />
  </MessageBarBody></MessageBar>

  const closed = left.filter((item) => item.state === 'closed' || item.state === 'recovered')
  const cutLoose = left.filter((item) => item.state === 'notAttached')
  const people = nameList([...new Set(left.flatMap((item) => item.callers))], 3) || 'the people who had access'
  const ready = cause && stopped && (portal || !value.gatewayInApim) && name === runtime.gatewayName
  return <div className={styles.form}>
    <ul className={styles.facts}>
      {closed.length > 0 && <>
        <Fact good>{publicationNames(closed)} {be(closed, 'was', 'were')} closed to everyone{closed.length > 1 && ', the last'} on {moment(latest(closed.map((item) => item.since)) ?? '')}.</Fact>
        <Fact good>{value.callsCounted ? 'No call or proof run has been seen since then.' : 'No proof run has been recorded since then.'}</Fact>
      </>}
      {!value.callsCounted && <Fact>MOSAIC isn’t counting calls on this gateway, so it wouldn’t see one.</Fact>}
      {cutLoose.length > 0 && <Fact>API Management no longer has {value.gatewayInApim
        ? `${publicationNames(cutLoose)} attached to ${runtime.gatewayName}` : runtime.gatewayName}, so MOSAIC can’t close {publicationNames(cutLoose)} to anyone.</Fact>}
      <Fact>MOSAIC can’t see whether a copy is still running. If one is{cutLoose.length ? '' : ', and it was cut off from Azure before it was closed'}, it still answers {people}.</Fact>
    </ul>
    <div className={styles.pair}>
      <Field label="What happened to it?" required>
        <Select value={cause} onChange={(event) => setCause(event.target.value as SelfHostedGoneCause | '')}>
          <option value="">Choose one</option>
          {Object.entries(causes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </Select>
      </Field>
      <Field label={`Type ${runtime.gatewayName} to confirm`} required>
        <Input value={name} onChange={(_, data) => setName(data.value)} autoComplete="off" />
      </Field>
    </div>
    <div className={styles.checks}>
      <Checkbox checked={stopped} onChange={(_, data) => setStopped(data.checked === true)}
        label={`No copy of ${runtime.gatewayName} is running`} />
      {value.gatewayInApim && <Checkbox checked={portal} onChange={(_, data) => setPortal(data.checked === true)}
        label="The Azure portal shows no connected instance of it" />}
    </div>
    {report.isError && <ErrorState context="action" title="The gateway wasn’t reported as gone" error={report.error} announcementKey={report.submittedAt} />}
    <div className={styles.row}>
      <Button appearance="primary" disabled={!ready} disabledFocusable={report.isPending}
        onClick={() => { if (ready && !report.isPending) report.mutate(cause) }}>
        {report.isPending ? 'Reporting…' : 'Report as gone'}</Button>
      <Text size={200} className={styles.muted}>{thenWhat(value)}</Text>
    </div>
  </div>
}

/**
 * What to do about a run that may never finish. Nothing marks one whose process died, and recovering
 * it on a gateway that's gone needs the report first, so this is the way to make that.
 */
function CutOffRun({ runtime, value, links = false, onReported }: {
  runtime: SelfHostedGateway; value: SelfHostedRetirement; links?: boolean; onReported: () => void
}) {
  const [reporting, setReporting] = useState(false)
  const runs = value.publications.filter((item) => maybeCutOff(item))
  if (!runs.length) return null
  // MOSAIC refuses a report while somebody can still call something here.
  const open = value.publications.some((item) => item.state === 'enabled')
  return <>
    <Text block>MOSAIC can’t tell whether the run on {publicationNames(runs)} was cut off, for example by a restart. If it was,
      an operator has to recover it. {value.gone && !value.voided ? 'The report allows that now.'
        : 'That needs a proof run from the last hour, or a report that the gateway is gone.'} {links && <OpenLinks items={runs} />}</Text>
    {!value.gone && !open && !reporting && <Button size="small" onClick={() => setReporting(true)}>It was cut off, and the gateway is gone</Button>}
    {!value.gone && !open && reporting && <GoneForm runtime={runtime} value={value} onReported={onReported} />}
  </>
}

function AccessStep({ runtime, value, step, headingRef, onChanged }: {
  runtime: SelfHostedGateway; value: SelfHostedRetirement; step: RetireStep
  headingRef?: Ref<HTMLHeadingElement>; onChanged: () => void
}) {
  const left = stillPublished(value)
  if (step === 1) {
    const open = left.filter((item) => item.state === 'enabled' || item.state === 'running')
    return <Step number={1} state="now" title="Turn off everyone’s access" headingRef={headingRef}
      note={`Disable every grant on each of these, then review and apply it. The ${value.quietHours} hours count from the last one.`}>
      <ul className={styles.items}>{open.map((item) => <li key={item.publicationId}>
        <span>{item.displayName} <Badge appearance="tint" color="informative">{kind(item)}</Badge>{' '}
          <Text size={200} className={styles.muted}>{item.state === 'running'
            ? `A change to it hasn’t finished.${item.runStartedAt ? ` It started on ${moment(item.runStartedAt)}.` : ''}`
            : `${nameList(item.callers, 3)} can call it`}</Text></span>
        <Link to={publicationPath(item)}>Open {item.displayName}</Link>
      </li>)}</ul>
      <CutOffRun runtime={runtime} value={value} onReported={onChanged} />
    </Step>
  }
  const interrupted = left.filter((item) => item.state === 'interrupted')
  if (interrupted.length) return <Step number={1} state="skipped" title="MOSAIC can’t tell whether access is off"
    note={`The last run on ${publicationNames(interrupted)} was cut off.`} />
  const cutLoose = left.filter((item) => item.state === 'notAttached')
  if (cutLoose.length) return <Step number={1} state="skipped" title="Access can’t be turned off here"
    note={`API Management no longer has what MOSAIC needs to close ${publicationNames(cutLoose)}.`} />
  const since = latest(left.map((item) => item.since))
  return <Step number={1} state="done" title="Everyone’s access is off"
    note={!left.length ? 'Nothing here is published any more.' : since ? `${publicationNames(left)} · closed on ${moment(since)}` : publicationNames(left)} />
}

function RunningStep({ runtime, value, step, headingRef, focusRef, onChanged }: {
  runtime: SelfHostedGateway; value: SelfHostedRetirement; step: RetireStep
  headingRef?: Ref<HTMLHeadingElement>; focusRef: RefObject<HTMLHeadingElement | null>; onChanged: () => void
}) {
  const api = useMosaicApi()
  const left = stillPublished(value)
  const [answer, setAnswer] = useState(left.some((item) => !blocked(item)) ? 'yes' : '')
  const [withdrawing, setWithdrawing] = useState(false)
  const withdraw = useMutation({
    mutationFn: () => api.withdrawSelfHostedGone(runtime.parentGatewayId, runtime.id),
    onSuccess: () => { setWithdrawing(false); setAnswer(''); onChanged() },
  })
  const startsAgain = left.some((item) => item.state === 'notAttached')
  const cutOff = left.filter((item) => item.state === 'interrupted')
  const confirm = <RemovalDialog fallbackFocusRef={focusRef} open={withdrawing} title={`Withdraw the report on ${runtime.gatewayName}?`}
    confirmLabel="Withdraw report" refusalTitle="The report wasn’t withdrawn" pending={withdraw.isPending} error={withdraw.error}
    onConfirm={() => withdraw.mutate()} onCancel={() => { setWithdrawing(false); withdraw.reset() }}>
    <Text block>MOSAIC goes back to expecting a proof run before anything here is unpublished. Nothing changes in API Management.</Text>
    <Text block>{startsAgain ? `If you report it again, the ${value.quietHours} hours start again.` : 'You can report it again later.'}</Text>
  </RemovalDialog>

  if (value.gone && value.voided) return <Step number={2} state={step === 2 ? 'now' : 'later'} title="The report no longer counts" headingRef={headingRef}>
    <MessageBar intent="warning" layout="multiline"><MessageBarBody>{value.voided}. Withdraw the report. If the gateway is gone now, report it again.</MessageBarBody></MessageBar>
    <Button appearance="primary" onClick={() => setWithdrawing(true)}>Withdraw report</Button>
    {confirm}
  </Step>
  if (value.gone) return <Step number={2} state="done" title="Reported as gone">
    <div className={styles.row}><Text className={styles.muted}>On {moment(value.gone.declaredAt)}. Nobody can be given access here.</Text>
      <Button size="small" appearance="transparent" onClick={() => setWithdrawing(true)}>Withdraw</Button></div>
    {confirm}
  </Step>
  if (step === 1) return <Step number={2} state="later" title="Is it still running?" note="Answer this once everyone’s access is off." />
  if (!left.length) return <Step number={2} state="skipped" title="Is it still running?" note="No need to check. Nothing here is published any more." />
  if (step > 2) return <Step number={2} state="done" title="A proof run shows it refuses everyone" note="Unpublish within an hour of that run." />
  return <Step number={2} state="now" title="Is it still running?" headingRef={headingRef}>
    <RadioGroup value={answer} aria-label={`Is ${runtime.gatewayName} still running?`} onChange={(_, data) => setAnswer(data.value)}>
      <Radio value="yes" label="Yes. I’ll record a proof run that shows it refuses everyone" />
      <Radio value="no" label="No, it no longer exists" />
    </RadioGroup>
    {answer === 'yes' && <>
      {cutOff.length > 0 && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
        The last run on {publicationNames(cutOff)} was cut off. An operator has to recover it before it can be unpublished,
        and that needs a proof run from the last hour. <OpenLinks items={cutOff} />
      </MessageBarBody></MessageBar>}
      <Text block>Run the verifier with <code>--stage fence</code> for each one, then record its report here. A proof run counts for an hour.</Text>
      {(left.length > 1 || cutOff.length > 0) && <ul className={styles.facts}>{left.map((item) => <Fact key={item.publicationId} good={!blocked(item)}>
        {item.displayName}{!blocked(item) ? ' refuses everyone' : item.state === 'interrupted' ? ' has to be recovered first' : ' still needs a proof run'}</Fact>)}</ul>}
      <RecordProofRun gatewayId={runtime.parentGatewayId} runtimeId={runtime.id} onRecorded={onChanged} />
    </>}
    {answer === 'no' && <GoneForm runtime={runtime} value={value} onReported={onChanged} />}
  </Step>
}

function WaitStep({ value, step, headingRef }: { value: SelfHostedRetirement; step: RetireStep; headingRef?: Ref<HTMLHeadingElement> }) {
  const title = `Wait ${value.quietHours} hours`
  const watching = 'MOSAIC looks for calls and proof runs. If one shows that the gateway still runs, it stops here.'
  const left = stillPublished(value)
  if (!value.gone) return step > 3
    ? <Step number={3} state="skipped" title={title} note={left.length ? 'Not needed after a proof run.' : 'Not needed. Nothing here is published any more.'} />
    : <Step number={3} state="later" title={title} note={`${watching} A proof run needs no wait.`} />
  if (step < 3) return <Step number={3} state="later" title={title} note={watching} />
  if (step > 3) return <Step number={3} state="done" title="The wait is over" />
  if (onlyWaiting(value) && value.readyAt) {
    const length = value.quietHours * 3_600_000
    const passed = 1 - (Date.parse(value.readyAt) - Date.now()) / length
    return <Step number={3} state="now" title={`Wait until ${moment(value.readyAt)}`} note={watching} headingRef={headingRef}>
      <ProgressBar className={styles.progress} value={Math.min(1, Math.max(0.01, passed))} aria-label="Time waited" />
    </Step>
  }
  const interrupted = left.filter((item) => item.state === 'interrupted')
  const reasons = [...new Set(left.filter((item) => item.blockedMessage && item.blockedReason !== 'goneNeedsRecovery')
    .map((item) => item.blockedMessage!))]
  return <Step number={3} state="now" title="Something is in the way" headingRef={headingRef}>
    {interrupted.length > 0 && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      The last run on {publicationNames(interrupted)} was cut off. An operator has to recover it, which the report allows
      now. The {value.quietHours} hours start when that’s done. <OpenLinks items={interrupted} />
    </MessageBarBody></MessageBar>}
    {!interrupted.length && reasons.map((reason) => <MessageBar key={reason} intent="warning" layout="multiline"><MessageBarBody>{reason}</MessageBarBody></MessageBar>)}
  </Step>
}

function UnpublishStep({ runtime, value, step, headingRef, onChanged }: {
  runtime: SelfHostedGateway; value: SelfHostedRetirement; step: RetireStep
  headingRef: RefObject<HTMLHeadingElement | null>; onChanged: () => void
}) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const [unpublishing, setUnpublishing] = useState<SelfHostedRetirementPublication | null>(null)
  const [removing, setRemoving] = useState<SelfHostedRetirementPublication | null>(null)
  const remove = useMutation({
    mutationFn: (item: SelfHostedRetirementPublication) => item.target === 'mcp'
      ? api.deleteMcpPublication(item.publicationId) : api.deletePublication(item.publicationId),
    onSuccess: (_, item) => {
      setRemoving(null)
      void cache.invalidateQueries({ queryKey: [item.target === 'mcp' ? 'mcp-publications' : 'publications'] })
      onChanged()
    },
  })
  return <Step number={4} state={step === 4 ? 'now' : step > 4 ? 'done' : 'later'}
    title={step > 4 ? 'Nothing is left on it' : 'Unpublish what’s on it'} headingRef={step === 4 ? headingRef : undefined}
    note={step === 4 ? 'Unpublish each one, then remove its saved record.' : undefined}>
    {value.publications.length > 0 && <ul className={styles.items}>{value.publications.map((item) => <li key={item.publicationId}>
      <span>{item.displayName} <Badge appearance="tint" color="informative">{kind(item)}</Badge>{' '}
        {rowNote(item) && <Text size={200} className={styles.muted}>{rowNote(item)}</Text>}</span>
      {item.recordOnly && item.grants > 0 && !blocked(item)
        ? <Link to="/entitlements?tab=grants">Open grants</Link>
        : item.recordOnly
          ? <Button size="small" aria-label={`Remove the record of ${item.displayName}`} disabled={!item.canRemove} onClick={() => { remove.reset(); setRemoving(item) }}>Remove record</Button>
          : item.state === 'unpublishing' ? <Text size={200} className={styles.muted}>{item.runStartedAt ? `Unpublishing since ${moment(item.runStartedAt)}` : 'Unpublishing…'}</Text>
          : <Button size="small" aria-label={`Unpublish ${item.displayName}`} disabled={!item.canUnpublish} onClick={() => setUnpublishing(item)}>Unpublish</Button>}
    </li>)}</ul>}
    {step === 4 && <CutOffRun links runtime={runtime} value={value} onReported={onChanged} />}
    <UnpublishDialog fallbackFocusRef={headingRef} open={unpublishing !== null} target={unpublishing?.target ?? 'model'}
      publication={unpublishing && { id: unpublishing.publicationId, displayName: unpublishing.displayName }}
      onClose={() => { setUnpublishing(null); onChanged() }} onUnpublished={onChanged} />
    <RemovalDialog fallbackFocusRef={headingRef} open={removing !== null} title={`Remove ${removing?.displayName ?? 'this publication'}?`}
      confirmLabel="Remove record" refusalTitle="MOSAIC didn’t remove it" pending={remove.isPending} error={remove.error}
      onConfirm={() => removing && remove.mutate(removing)} onCancel={() => setRemoving(null)}>
      <Text block>MOSAIC deletes its saved record of this publication. Nothing changes in API Management.</Text>
    </RemovalDialog>
  </Step>
}

function Forget({ runtime, value, onForgotten }: {
  runtime: SelfHostedGateway; value: SelfHostedRetirement; onForgotten: () => void
}) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const forget = useMutation({
    mutationFn: () => api.removeSelfHostedGateway(runtime.parentGatewayId, runtime.id),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: runtimeQueryKey(runtime.parentGatewayId) })
      onForgotten()
    },
  })
  const servers = value.approvedModelServers
  return <>
    {servers.length > 0 && <Text block>Remove {nameList(servers)} first: {be(servers, 'it’s', 'they’re')} approved for
      this gateway only. <Link to="/models?tab=endpoints">Open model endpoints</Link></Text>}
    {value.mcpSignInAttached && <Text block>MOSAIC’s sign-in API for MCP servers was left on it. If {runtime.gatewayName} still exists in API
      Management, detach <code>mosaic-mcp-metadata</code> from it in the Azure portal first. MOSAIC checks before it forgets the gateway.</Text>}
    {forget.isError && <ErrorState context="action" title="MOSAIC didn’t forget the gateway" error={forget.error} announcementKey={forget.submittedAt} />}
    <Button appearance="primary" disabled={servers.length > 0} disabledFocusable={forget.isPending}
      onClick={() => { if (!forget.isPending && !servers.length) forget.mutate() }}>
      {forget.isPending ? 'Forgetting…' : `Forget ${runtime.gatewayName}`}</Button>
  </>
}

const forgetNote = 'Removes its record from MOSAIC. API Management isn’t changed, and usage already counted stays in your reports.'

/**
 * One page that takes a self-hosted gateway from open to forgotten, whether it still runs or not.
 * It takes a day when the gateway is gone, so it always says where that has got to. MOSAIC decides
 * what's allowed; a step is offered only when the service would accept it.
 */
export function RetireGateway({ runtime, parentName, onBack, onForgotten }: {
  runtime: SelfHostedGateway; parentName?: string; onBack: () => void; onForgotten: () => void
}) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const key = retirementQueryKey(runtime.parentGatewayId, runtime.id)
  const found = useQuery({
    queryKey: key,
    queryFn: () => api.getSelfHostedRetirement(runtime.parentGatewayId, runtime.id),
    staleTime: 0,
    refetchInterval: (query) => lookAgainIn(query.state.data),
  })
  const value = found.data
  const step = value && currentStep(value)

  // What someone just did replaces the control they used, so focus goes to the step it led to.
  // Nothing they didn't ask for moves it, such as the wait ending while they read, and an open
  // dialog keeps it until it closes.
  const heading = useRef<HTMLHeadingElement>(null)
  const acted = useRef(false)
  const shown = useRef(step)
  useEffect(() => {
    const lost = !document.activeElement || document.activeElement === document.body
    if (acted.current && shown.current && (shown.current !== step || lost)) restoreFocusTo(null, heading.current)
    acted.current = false
    shown.current = step
  }, [step, found.dataUpdatedAt])
  const changed = () => {
    acted.current = true
    void cache.invalidateQueries({ queryKey: key })
    void cache.invalidateQueries({ queryKey: runtimeQueryKey(runtime.parentGatewayId) })
  }

  const unused = value && !value.gone && !value.publications.length
  const service = parentName ?? 'the API Management service'
  return <WorkspaceEditorFrame title={`Retire ${runtime.gatewayName}`} onBack={onBack}
    description={`Take everything off this self-hosted gateway${parentName ? ` of ${parentName}` : ''}, then remove it from MOSAIC. You can leave and come back.`}>
    {found.isPending && <Loading label="Checking what’s left on this gateway" />}
    {found.isError && <ErrorState title="MOSAIC couldn’t check this gateway" error={found.error} />}
    {found.isError && <div><Button onClick={() => void found.refetch()}>Try again</Button></div>}
    {value?.readOnly && value.publications.some((item) => !item.recordOnly) && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      {value.readOnly} Until then, MOSAIC can’t turn off access or unpublish here.{' '}
      <Link to={`/gateways?tab=registered&selected=${encodeURIComponent(runtime.parentGatewayId)}`}>Open {service}</Link>
    </MessageBarBody></MessageBar>}
    {value && step && (unused ? <div className={styles.body}>
      <h3 ref={heading} tabIndex={-1}>Nothing is published here</h3>
      <Text block className={styles.muted}>{forgetNote}</Text>
      <Forget runtime={runtime} value={value} onForgotten={onForgotten} />
    </div> : <ol className={styles.steps} aria-label="Steps">
      <AccessStep runtime={runtime} value={value} step={step} onChanged={changed} headingRef={step === 1 ? heading : undefined} />
      <RunningStep key={value.gone?.declaredAt ?? ''} runtime={runtime} value={value} step={step} onChanged={changed} focusRef={heading} headingRef={step === 2 ? heading : undefined} />
      <WaitStep value={value} step={step} headingRef={step === 3 ? heading : undefined} />
      <UnpublishStep runtime={runtime} value={value} step={step} onChanged={changed} headingRef={heading} />
      <Step number={5} state={step === 5 ? 'now' : 'later'} title="Forget the gateway" note={forgetNote} headingRef={step === 5 ? heading : undefined}>
        {step === 5 && <Forget runtime={runtime} value={value} onForgotten={onForgotten} />}
      </Step>
    </ol>)}
  </WorkspaceEditorFrame>
}
