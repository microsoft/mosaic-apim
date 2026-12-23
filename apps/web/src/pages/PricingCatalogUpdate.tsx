import {
  Badge, Button, Checkbox, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, Field,
  Input, MessageBar, MessageBarBody, MessageBarTitle, Radio, RadioGroup, Spinner, Textarea,
} from '@fluentui/react-components'
import { ArrowDownloadRegular, ArrowCircleUpRegular, InfoRegular, WarningFilled } from '@fluentui/react-icons'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, type RefObject, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError, useMosaicApi } from '../api'
import { ErrorState, Loading } from '../components/AsyncState'
import { useDialogFocusReturn } from '../components/useDialogFocusReturn'
import {
  completeWorkspaceNavigation, type RequestWorkspaceLeave, WorkspaceLeaveGuard,
} from '../components/WorkspaceLeaveGuard'
import { plural } from '../labels'
import { regionLabel, typeLabel } from '../pricing-labels'
import type { PublicCatalogApproval, PublicCatalogDraft, PublicCatalogStatus } from '../types'
import { Changes, Note, TechnicalDetails, Trust } from './PricingCatalogParts'
import { cloudName, dateLabel, today } from './pricing-catalog-format'
import { usePublicCatalogUpdates } from './usePublicCatalogUpdates'
import styles from './PricingCatalogWorkspace.module.css'

export type CatalogStage = 'validate' | 'review'
type SelectDraft = (id: string | null, stage?: CatalogStage) => void
type Leave = RefObject<RequestWorkspaceLeave>

const STEPS = ['Where from', 'What changes', 'Start date']
const MAX_FILE_BYTES = 15 * 1024 * 1024

function LeaveBridge({ leave, requestLeave }: { leave: Leave; requestLeave: RequestWorkspaceLeave }) {
  useLayoutEffect(() => { leave.current = requestLeave }, [leave, requestLeave])
  return null
}

function Frame({ leave, title, step, dirty, pending, pendingLabel, error, actions, children }: {
  leave: Leave; title: ReactNode; step: 0 | 1 | 2 | 3; dirty: boolean; pending: boolean; pendingLabel: string
  error?: Error | null; actions: ReactNode; children: ReactNode
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  const problem = useRef<HTMLDivElement>(null)
  const shown = useRef(step)
  useEffect(() => {
    if (shown.current !== step) heading.current?.focus()
    shown.current = step
  }, [step])
  useEffect(() => { if (error) problem.current?.focus() }, [error])
  const issues = error instanceof ApiError ? error.body?.details?.issues : undefined
  return <WorkspaceLeaveGuard dirty={dirty} pending={pending}>{(requestLeave) => <>
    <LeaveBridge leave={leave} requestLeave={requestLeave} />
    <DialogBody data-workspace-editor aria-busy={pending || undefined}>
      <DialogTitle ref={heading} tabIndex={-1} action={null}>{title}</DialogTitle>
      <DialogContent><div className={styles.stack}>
        {step < 3 && <ol className={styles.steps} aria-label="Steps">{STEPS.map((label, index) =>
          <li key={label} aria-current={index === step ? 'step' : undefined}>
            <span aria-hidden>{index < step ? '✓' : index + 1}</span>{label}{index < step && <span className="sr-only">, done</span>}
          </li>)}</ol>}
        {error && <div ref={problem} tabIndex={-1}><MessageBar intent="error" layout="multiline"><MessageBarBody>{error.message}
          {typeof issues === 'string' && <details className={styles.fold}><summary>What to fix in the file</summary>{issues}</details>}
        </MessageBarBody></MessageBar></div>}
        {children}
        {pending && <Spinner size="tiny" labelPosition="after" label={pendingLabel} />}
      </div></DialogContent>
      <DialogActions>{actions}</DialogActions>
    </DialogBody>
  </>}</WorkspaceLeaveGuard>
}

type Source = 'mosaic' | 'file' | 'azure'

function Choose({ status, leave, onSelectDraft, onClose }: {
  status: PublicCatalogStatus; leave: Leave; onSelectDraft: SelectDraft; onClose: () => void
}) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const { check } = usePublicCatalogUpdates()
  const { updates } = status
  const online = updates.supported && updates.onlineEnabled
  const [source, setSource] = useState<Source>(online ? 'mosaic' : 'file')
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState('')
  const template = useQuery({ queryKey: ['pricing', 'catalog-template'], queryFn: api.getPublicCatalogTemplate, enabled: source === 'file' })
  const next = useMutation({
    mutationFn: async () => {
      if (source === 'azure') return (await api.refreshPublicCatalog(status.revision)).id
      if (source === 'file') return (await api.importPublicCatalog(await file!.text(), status.revision)).id
      const found = await check.mutateAsync()
      return found.state === 'available' ? found.draftId : null
    },
    retry: false,
    onSuccess: async (id) => {
      if (!id) return
      await client.invalidateQueries({ queryKey: ['pricing', 'catalog'] })
      completeWorkspaceNavigation(() => onSelectDraft(id, 'validate'))
    },
  })
  function choose(value: string) {
    if (next.isPending) return
    setSource(value as Source); setFile(null); setFileError(''); next.reset()
  }
  function download(kind: 'example' | 'schema') {
    if (!template.data) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(template.data[kind], null, 2)], { type: 'application/json' }))
    const anchor = document.createElement('a')
    anchor.href = url; anchor.download = `mosaic-public-catalog-${kind}.json`; anchor.click()
    URL.revokeObjectURL(url)
  }
  const looked = source === 'mosaic' && next.isSuccess
  const card = (value: Source, title: ReactNode, text: string, disabled = false) =>
    <Radio className={styles.choice} value={value} disabled={disabled || next.isPending}
      label={<span><strong>{title}</strong><span className={styles.muted}>{text}</span></span>} />
  return <Frame leave={leave} title="Update prices" step={0} dirty={Boolean(file)} pending={next.isPending}
    pendingLabel={source === 'mosaic' ? 'Checking for new prices…' : source === 'azure' ? 'Reading Azure’s prices. This can take a minute…' : 'Checking the file…'}
    error={next.error}
    actions={<>
      <Button onClick={() => leave.current(onClose)}>{looked ? 'Close' : 'Cancel'}</Button>
      <Button appearance="primary" disabledFocusable={next.isPending} disabled={source === 'mosaic' ? !online || looked : source === 'file' && (!file || Boolean(fileError))}
        onClick={() => { if (!next.isPending) next.mutate() }}>{source === 'mosaic' ? 'Check for new prices' : 'Next'}</Button>
    </>}>
    <RadioGroup className={styles.choices} aria-label="Where from" value={source} onChange={(_, data) => choose(data.value)}>
      {card('mosaic', <>From MOSAIC <Badge appearance="tint" color="success">Signed</Badge></>,
        !updates.supported ? 'This version of MOSAIC can’t check online yet. You can still import a file.'
          : online ? 'New list prices, reviewed and published by the MOSAIC project.'
            : 'Online checks are off. Turn them on beside New prices to use this.', !online)}
      {card('file', 'From a file', 'For an installation without internet access, or prices you wrote yourself.')}
      {card('azure', 'Straight from Azure', 'Reads today’s Azure Commercial list prices for the models MOSAIC knows. For Azure Government, use a file.')}
    </RadioGroup>
    {source === 'mosaic' && updates.state === 'available' && updates.draftId && !next.isPending && <div className={styles.actions}>
      <span>Version {updates.release?.revision} is already here.</span>
      <Button size="small" onClick={() => completeWorkspaceNavigation(() => onSelectDraft(updates.draftId, 'validate'))}>Review it</Button></div>}
    {looked && updates.state === 'upToDate' && <MessageBar intent="success"><MessageBarBody>You have the latest prices.</MessageBarBody></MessageBar>}
    {looked && updates.state === 'needsUpgrade' && <UpgradeNote updates={updates} />}
    {looked && updates.state === 'failed' && <MessageBar intent="error" layout="multiline"><MessageBarBody><MessageBarTitle>The check didn’t work</MessageBarTitle>{updates.message} Your prices haven’t changed.</MessageBarBody></MessageBar>}
    {source === 'file' && <>
      <Field label="Price file" required validationState={fileError ? 'error' : 'none'}
        validationMessage={fileError || undefined} hint="A MOSAIC price file (.json), up to 15 MiB.">
        <input type="file" className={styles.fileInput} aria-label="Price file" accept=".json,application/json" disabled={next.isPending} onChange={(event) => {
          if (next.isPending) return
          const selected = event.target.files?.[0] ?? null
          setFile(selected)
          setFileError(selected && selected.size > MAX_FILE_BYTES ? 'This file is larger than 15 MiB.'
            : selected && !selected.name.toLowerCase().endsWith('.json') ? 'Choose a .json file.' : '')
          next.reset()
        }} />
      </Field>
      <details className={styles.fold}><summary>Write your own file</summary>
        <p>Start from the example. Each price needs its cloud, model, deployment type, units, source and date. Don’t include bills or credentials.</p>
        {template.isError && <ErrorState error={template.error} />}
        <div className={styles.actions}><Button icon={<ArrowDownloadRegular />} disabled={!template.data} onClick={() => download('example')}>Example</Button>
          <Button icon={<ArrowDownloadRegular />} disabled={!template.data} onClick={() => download('schema')}>JSON schema</Button></div>
      </details>
    </>}
  </Frame>
}

export function UpgradeNote({ updates }: { updates: PublicCatalogStatus['updates'] }) {
  return <Note icon={<ArrowCircleUpRegular aria-hidden />} title="Upgrade MOSAIC to get these prices"><p>{updates.message}</p></Note>
}

function draftTitle(draft: PublicCatalogDraft) {
  if (draft.signature) return `MOSAIC prices, version ${draft.signature.revision}`
  if (draft.method === 'retail') return 'Today’s Azure list prices'
  return draft.method === 'recovery' ? 'Prices you used before' : 'Prices from a file'
}

function Origin({ draft }: { draft: PublicCatalogDraft }) {
  if (draft.signature) return <>
    <div className={styles.actions}><Trust signed /><span className={styles.muted}>Published {dateLabel(draft.signature.publishedAt)}. These are exactly the prices MOSAIC published.</span></div>
    {draft.newerRevision && <Note icon={<InfoRegular aria-hidden />} title={`Version ${draft.newerRevision} is newer`}><p>You’re looking at an older version. You can still use it.</p></Note>}
  </>
  if (draft.method === 'supplied') return <Note tone="warning" icon={<WarningFilled aria-hidden />} title="Not signed by MOSAIC">
    <p>MOSAIC can’t tell who wrote this file or whether it was changed. Continue only if you trust where it came from. Your name is recorded with the import.</p></Note>
  return <span className={styles.muted}>{draft.method === 'retail' ? `Read from Azure on ${dateLabel(draft.acquiredAt)}.` : 'Using them again starts on the date you choose. It doesn’t change what earlier days cost.'}</span>
}

function Review({ draftId, stage, leave, onSelectDraft, onClose }: {
  draftId: string; stage: CatalogStage; leave: Leave; onSelectDraft: SelectDraft; onClose: () => void
}) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const [firstDate] = useState(today)
  const [effectiveFrom, setEffectiveFrom] = useState(firstDate)
  const [note, setNote] = useState('')
  const [checked, setChecked] = useState(false)
  const [backdateAccepted, setBackdateAccepted] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [recordedId, setRecordedId] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [submitted, setSubmitted] = useState<PublicCatalogApproval | null>(null)
  const result = useRef<HTMLDivElement>(null)
  const draft = useQuery({ queryKey: ['pricing', 'catalog-draft', draftId], queryFn: () => api.getPublicCatalogDraft(draftId) })
  const validDate = /^\d{4}-\d{2}-\d{2}$/.test(effectiveFrom) && !Number.isNaN(Date.parse(`${effectiveFrom}T00:00:00Z`))
  const preview = useInfiniteQuery({
    queryKey: ['pricing', 'catalog-preview', draftId, effectiveFrom],
    queryFn: ({ pageParam }) => api.previewPublicCatalog(draftId, effectiveFrom, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.nextOffset,
    enabled: !recordedId && validDate && draft.data?.status === 'readyForReview',
    retry: false,
  })
  const plan = preview.data?.pages[0]
  async function invalidatePricing() {
    await Promise.all(['pricing', 'analytics', 'dashboard', 'budgets'].map((key) => client.invalidateQueries({
      queryKey: [key], predicate: (query) => query.queryKey[1] !== 'catalog-preview',
    })))
  }
  const activate = useMutation({
    mutationFn: (approval: PublicCatalogApproval) => api.activatePublicCatalog(draftId, approval),
    retry: false,
    onSuccess: async (activation) => {
      client.setQueryData<PublicCatalogDraft>(['pricing', 'catalog-draft', draftId],
        (saved) => saved ? { ...saved, status: 'activated', activationId: activation.id } : saved)
      setRecordedId(activation.id); setUncertain(false); setMessage('')
      await invalidatePricing()
    },
    onError: (error) => { if (!(error instanceof ApiError) || error.status >= 500) setUncertain(true) },
  })
  const readAzure = useMutation({
    mutationFn: () => api.refreshPublicCatalog(draft.data?.baseRevision ?? null, draftId),
    retry: false,
    onSuccess: async (created) => {
      await client.invalidateQueries({ queryKey: ['pricing', 'catalog'] })
      completeWorkspaceNavigation(() => onSelectDraft(created.id, 'validate'))
    },
  })
  const checking = useMutation({
    mutationFn: () => api.getPublicCatalogDraft(draftId),
    onSuccess: async (latest) => {
      client.setQueryData(['pricing', 'catalog-draft', draftId], latest)
      if (latest.status !== 'activated') {
        setMessage('MOSAIC hasn’t recorded the change yet. Check again, or send the same change once more.')
        return
      }
      setRecordedId(latest.activationId); activate.reset(); setUncertain(false); setMessage('')
      await invalidatePricing()
    },
  })
  const recorded = Boolean(recordedId) || draft.data?.status === 'activated'
  const pending = activate.isPending || readAzure.isPending || checking.isPending
  const backdated = plan?.backdated ?? effectiveFrom < today()
  const stale = activate.error instanceof ApiError && activate.error.status === 409
  const dirty = !recorded && (Boolean(note || checked || backdateAccepted) || effectiveFrom !== firstDate || uncertain)
  const blocked = !plan || preview.isError || preview.isFetching || !validDate || !note.trim() || !checked
    || (backdated && !backdateAccepted) || stale || uncertain
  useEffect(() => { if (recorded) result.current?.focus() }, [recorded])

  function submit() {
    if (!plan || blocked || pending) return
    const approval: PublicCatalogApproval = {
      draftVersion: plan.draft.version, baseRevision: plan.baseRevision, previewDigest: plan.previewDigest,
      effectiveFrom, note: note.trim(), acknowledgeSourceAndGaps: checked, acknowledgeBackdateImpact: backdateAccepted,
    }
    setSubmitted(approval)
    activate.mutate(approval)
  }
  async function reload() {
    // A refusal is an answer, so an earlier send is no longer in doubt. If that one was saved, the
    // draft read here says so.
    activate.reset(); setUncertain(false); setMessage('')
    setChecked(false); setBackdateAccepted(false)
    await Promise.all([draft.refetch(), preview.refetch(), client.invalidateQueries({ queryKey: ['pricing', 'catalog'] })])
  }
  function changeDate(value: string) {
    setEffectiveFrom(value); setChecked(false); setBackdateAccepted(false); activate.reset()
  }
  const go = (next: CatalogStage) => completeWorkspaceNavigation(() => onSelectDraft(draftId, next))
  const close = () => leave.current(onClose)
  const frame = { leave, dirty, pending }

  if (!draft.data) return <Frame {...frame} title="New prices" step={1} pendingLabel="" actions={<Button onClick={close}>Close</Button>}>
    {draft.isError ? <ErrorState error={draft.error} /> : <Loading label="Loading these prices" />}</Frame>
  const current = draft.data
  // Opened from History, or again after a reload. These prices may have been replaced since.
  if (recorded && !(recordedId && submitted)) return <Frame {...frame} title={draftTitle(current)} step={3} pendingLabel=""
    actions={<Button appearance="primary" onClick={onClose}>Close</Button>}>
    <div ref={result} tabIndex={-1} role="status" aria-label="Price update result"><MessageBar layout="multiline"><MessageBarBody>
      These prices have already been put to use. History shows when, and lets you use earlier prices again.
    </MessageBarBody></MessageBar></div>
    <TechnicalDetails draft={current} />
  </Frame>
  if (recorded && submitted) return <Frame {...frame} title={submitted.effectiveFrom > today() ? 'New prices are scheduled' : 'New prices are in use'} step={3} pendingLabel=""
    actions={<Button appearance="primary" onClick={onClose}>Done</Button>}>
    <div ref={result} tabIndex={-1} role="status" aria-label="Price update result"><MessageBar intent="success" layout="multiline"><MessageBarBody>
      {draftTitle(current)}, from {dateLabel(submitted.effectiveFrom)}. You can go back to earlier prices from History.
    </MessageBarBody></MessageBar></div>
    <TechnicalDetails draft={current} />
  </Frame>
  if (current.status === 'invalid') return <Frame {...frame} title="These prices can’t be used" step={1} pendingLabel=""
    actions={<Button onClick={close}>Close</Button>}>
    <MessageBar intent="error" layout="multiline"><MessageBarBody>{current.error} Your prices haven’t changed.</MessageBarBody></MessageBar>
  </Frame>

  const total = plan ? plan.added + plan.changed : 0
  const rows = preview.data?.pages.flatMap((page) => page.changes).filter((item) => item.change !== 'unchanged') ?? []
  const gaps = preview.data?.pages.flatMap((page) => page.gaps) ?? []
  const sum = (key: 'deployments' | 'pricedBefore' | 'pricedAfter') => plan?.coverage.reduce((value, row) => value + row[key], 0) ?? 0
  const kept = plan ? plan.protectedManual + plan.protectedBilling : 0
  const problem = preview.isError && <>
    <ErrorState error={preview.error} />
    <p>If someone else changed the prices, close this and choose <strong>Update prices</strong> again.</p>
    <div className={styles.actions}><Button onClick={() => { void reload() }}>Try again</Button></div>
  </>

  if (stage === 'validate') return <Frame {...frame} title={draftTitle(current)} step={1} error={readAzure.error}
    pendingLabel="Reading Azure’s prices. This can take a minute…"
    actions={<><Button onClick={close}>Cancel</Button><Button appearance="primary" disabled={!plan || preview.isError || pending} onClick={() => go('review')}>Next</Button></>}>
    <Origin draft={current} />
    {problem}
    {!plan && !preview.isError && <Loading label="Working out what changes" />}
    {plan && !preview.isError && <>
      <ul className={styles.headline}>
        <li><strong>{plan.added}</strong> new {plan.added === 1 ? 'price' : 'prices'}</li>
        <li><strong>{plan.changed}</strong> changed {plan.changed === 1 ? 'price' : 'prices'}</li>
        <li><strong>{kept}</strong> of your own {kept === 1 ? 'price' : 'prices'} kept</li>
        <li><strong>{sum('pricedAfter')} of {sum('deployments')}</strong> deployments with a price{sum('pricedAfter') !== sum('pricedBefore') && `, ${sum('pricedBefore')} now`}</li>
      </ul>
      <Changes rows={rows} total={total} unchanged={plan.unchanged} startsOn={effectiveFrom}
        loading={preview.isFetchingNextPage} onMore={() => { void preview.fetchNextPage() }} />
      {plan.totalGaps > 0 && <details className={styles.fold}><summary>{plural(plan.totalGaps, 'deployment')} would still have no price</summary>
        <ul className={styles.sources}>{gaps.map((gap) => <li key={gap.key}>
          <strong>{gap.model ?? 'Unknown model'}</strong>
          <span className={styles.muted}>{typeLabel(gap.deploymentType, 'Unknown type')}, {gap.region ? regionLabel(gap.region) : 'unknown region'}, {cloudName(gap.cloud)}</span>
          <span>{gap.message}</span></li>)}</ul>
        {gaps.length < plan.totalGaps && <div className={styles.under}><Button size="small" disabled={preview.isFetchingNextPage} onClick={() => { void preview.fetchNextPage() }}>
          Show {Math.min(100, plan.totalGaps - gaps.length)} more deployments</Button></div>}</details>}
      {current.missingPrices.length > 0 && <details className={styles.fold}><summary>{plural(current.missingPrices.length, 'model')} in this set {current.missingPrices.length === 1 ? 'has' : 'have'} no new price</summary>
        <p>If MOSAIC already has a price for one, it keeps that price.</p>
        <ul>{current.missingPrices.map((item) => <li key={item}>{item}</li>)}</ul></details>}
    </>}
    <TechnicalDetails draft={current}>
      {current.method === 'supplied' && !current.signature && <div className={styles.actions}>
        <Button disabled={pending} onClick={() => { if (!pending) readAzure.mutate() }}>Read Azure’s prices for these models</Button></div>}
    </TechnicalDetails>
  </Frame>

  return <Frame {...frame} title={draftTitle(current)} step={2} error={activate.error ?? checking.error}
    pendingLabel={activate.isPending ? 'Saving…' : 'Checking…'}
    actions={<><Button disabled={pending || uncertain} onClick={() => go('validate')}>Back</Button><Button onClick={close}>Cancel</Button>
      {!uncertain && <Button appearance="primary" disabled={blocked} disabledFocusable={pending} onClick={submit}>Use these prices</Button>}</>}>
    <div className={styles.actions}>{(current.signature || current.method === 'supplied') && <Trust signed={Boolean(current.signature)} />}
      {plan && <span>{plan.added} new, {plan.changed} changed</span>}</div>
    {problem}
    <Field label="Use these prices from" required validationState={validDate ? 'none' : 'error'} validationMessage={validDate ? undefined : 'Choose a date.'}
      hint={!validDate ? undefined : effectiveFrom === today() ? 'Today’s costs can change. Earlier days keep their prices.'
        : backdated ? `MOSAIC works out costs again from ${dateLabel(effectiveFrom)} to today. Reports and budgets can change.` : 'Your current prices stay in use until then. Days start at midnight UTC.'}>
      <Input className={styles.date} type="date" value={effectiveFrom} disabled={pending || uncertain} onChange={(_, data) => changeDate(data.value)} />
    </Field>
    <Field label="Note for the history" required><Textarea value={note} maxLength={500} resize="vertical" placeholder="Why you’re making this change" disabled={pending || uncertain} onChange={(_, data) => setNote(data.value)} /></Field>
    <div>
      <Checkbox checked={checked} disabled={pending || uncertain} onChange={(_, data) => setChecked(data.checked === true)} label="I checked the changes and where they come from." />
      {backdated && validDate && <div><Checkbox checked={backdateAccepted} disabled={pending || uncertain} onChange={(_, data) => setBackdateAccepted(data.checked === true)} label="I understand this changes past costs and can change which budgets block calls." /></div>}
    </div>
    {stale && <div className={styles.actions}><Button onClick={() => { void reload() }}>Reload and check again</Button></div>}
    {uncertain && <MessageBar intent="warning" layout="multiline"><MessageBarBody><MessageBarTitle>MOSAIC didn’t confirm the change</MessageBarTitle>
      {message || 'It may have been saved. Check before you try again.'}
      <div className={styles.actions}><Button disabled={pending} onClick={() => checking.mutate()}>Check now</Button>
        {message && submitted && <Button disabled={pending} onClick={() => activate.mutate(submitted)}>Send the same change again</Button>}</div>
    </MessageBarBody></MessageBar>}
  </Frame>
}

/** Three steps: where the prices come from, what they change, and when they start. */
export function PricingCatalogUpdate({ open, status, draftId, stage, onSelectDraft, onClose, fallbackRef }: {
  open: boolean; status: PublicCatalogStatus; draftId: string | null; stage: CatalogStage
  onSelectDraft: SelectDraft; onClose: () => void; fallbackRef: RefObject<HTMLElement | null>
}) {
  const surfaceRef = useRef<HTMLDivElement>(null)
  const leave = useRef<RequestWorkspaceLeave>((proceed) => proceed())
  const surfaceMotion = useDialogFocusReturn({ open, surfaceRef, fallbackRef })
  return <Dialog open={open} surfaceMotion={surfaceMotion} onOpenChange={(_, data) => { if (!data.open) leave.current(onClose) }}>
    <DialogSurface ref={surfaceRef} className={styles.dialog}>
      {draftId ? <Review key={draftId} draftId={draftId} stage={stage} leave={leave} onSelectDraft={onSelectDraft} onClose={onClose} />
        : <Choose status={status} leave={leave} onSelectDraft={onSelectDraft} onClose={onClose} />}
    </DialogSurface>
  </Dialog>
}
