import {
  Badge, Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle, MessageBar, MessageBarBody, MessageBarTitle, Text, ToggleButton,
} from '@fluentui/react-components'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useId, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  type Adoption, type AdoptionStatus, accessLabel, historyLabel, limitsSentence, price, ruleNews, STATUS_LABELS,
} from '../adoption'
import { ApiError, useMosaicApi } from '../api'
import { shortTime } from '../model-onboarding'
import { ErrorState, Loading } from './AsyncState'
import { useClassLabels } from './useClassLabels'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import styles from './Adoption.module.css'
import shared from './ModelOnboarding.module.css'

const COLORS = { held: 'warning', blocked: 'danger', added: 'success', dismissed: 'informative', superseded: 'informative' } as const
const OPEN: AdoptionStatus[] = ['held', 'blocked']
const ADDED: AdoptionStatus[] = ['added']
const PAGE = 500

function useAdds(status: AdoptionStatus[], costCenterId?: string) {
  const api = useMosaicApi()
  const query = useInfiniteQuery({
    queryKey: ['adoptions', costCenterId ?? null, status],
    queryFn: ({ pageParam }) => api.listAdoptions({ status, costCenterId, skip: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => last.length === PAGE ? pages.length * PAGE : undefined,
    refetchInterval: 30_000,
  })
  const items = useMemo(() => {
    // One that arrives between two pages moves the rest along, so the same one can come twice.
    const found = new Map((query.data?.pages.flat() ?? []).map((item) => [item.id, item]))
    return [...found.values()].sort((left, right) => status.indexOf(left.status) - status.indexOf(right.status)
      || left.modelName.localeCompare(right.modelName) || left.costCenterName.localeCompare(right.costCenterName))
  }, [query.data, status])
  return { query, items, count: `${items.length}${query.hasNextPage ? '+' : ''}` }
}

interface Outcome { intent: 'success' | 'warning' | 'error'; title: string; text: string; apply?: Adoption }
type Action = 'approve' | 'check' | 'dismiss'
const PREPARING = 'MOSAIC is still preparing access for the group. It tries again every five minutes.'

function outcomeOf(action: Action, before: Adoption, after: Adoption): Outcome {
  const where = `${before.modelName} for ${before.costCenterName}`
  if (after.status === 'superseded') {
    return { intent: 'warning', title: `${where} is no longer needed.`, text: after.history.at(-1)?.note ?? 'The model or the cost center changed.' }
  }
  if (action === 'approve') {
    // Until the group has its grant, the plan wouldn't give anyone access.
    return {
      intent: 'success', title: `${before.modelName} was added to ${before.costCenterName}.`,
      text: after.accessSynced === false ? PREPARING : '', apply: after.accessSynced ? after : undefined,
    }
  }
  if (action === 'dismiss') return { intent: 'success', title: `${where} was dismissed.`, text: 'Nothing was added.' }
  return after.status === 'blocked'
    ? { intent: 'warning', title: `${where} still can’t be added.`, text: 'Its details say what to fix.' }
    : { intent: 'success', title: `${where} can be approved.`, text: '' }
}

/** Where someone applies the plan that lets a cost center's members call the model. */
function ApplyLink({ add }: { add: Adoption }) {
  const api = useMosaicApi()
  const models = useQuery({ queryKey: ['model-apis'], queryFn: () => api.listModelApis() })
  const publicationId = models.data?.find((item) => item.id === add.resource.id)?.publicationId
  return <Link to={`/entitlements?tab=settings${publicationId ? `&selected=${encodeURIComponent(publicationId)}` : ''}`}>Review and apply the gateway plan</Link>
}

function Technical({ add }: { add: Adoption }) {
  const api = useMosaicApi()
  const principals = useQuery({ queryKey: ['principals'], queryFn: () => api.listPrincipals() })
  const who = (objectId: string) => objectId.startsWith('system:') ? 'MOSAIC'
    : principals.data?.find((item) => item.objectId === objectId)?.label ?? objectId
  return <dl className={shared.facts}>
    <div><dt>Rule written by</dt><dd>{who(add.savedBy)}</dd></div>
    <div><dt>Proposed</dt><dd>{shortTime(add.createdAt)}</dd></div>
    {add.history.map((item, index) => <div key={index}><dt>{historyLabel(item.action)}</dt>
      <dd>{shortTime(item.at)} by {who(item.actor)}{item.note && <span className={styles.sub}>{item.note}</span>}</dd></div>)}
    <div><dt>Model ID</dt><dd>{add.resource.id}</dd></div>
    <div><dt>Record ID</dt><dd>{add.id}</dd></div>
  </dl>
}

function AddDetail({ add, labels, busy, onCheck }: { add: Adoption; labels: ReadonlyMap<string, string>; busy: boolean; onCheck: () => void }) {
  const [technical, setTechnical] = useState(false)
  const news = ruleNews(add)
  const open = OPEN.includes(add.status)
  const blocks = add.checks.filter((item) => item.result === 'block')
  const holds = add.checks.filter((item) => item.result === 'hold' && item !== news)
  return <div className={shared.stack}>
    {open && news && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      <MessageBarTitle>The rule changed after this was proposed</MessageBarTitle>{news.message} Approving adds the model as it&apos;s shown here.
    </MessageBarBody></MessageBar>}
    {open && blocks.length > 0 && <div className={shared.tight}><strong>Fix this first</strong>
      <ul className={styles.reasons}>{blocks.map((item, index) => <li key={index}>{item.message}</li>)}</ul></div>}
    {open && holds.length > 0 && <div className={shared.tight}><strong>Why it waits for someone</strong>
      <ul className={styles.reasons}>{holds.map((item, index) => <li key={index}>{item.message}</li>)}</ul></div>}
    <dl className={shared.facts} style={{ margin: 0 }}>
      <div><dt>Price</dt><dd>{add.inputPrice === null && add.outputPrice === null ? 'Not on the price list'
        : `${price(add.inputPrice)} in and ${price(add.outputPrice)} out, for a million tokens`}</dd></div>
      <div><dt>Class</dt><dd>{labels.get(add.classKey) ?? add.classKey}</dd></div>
      <div><dt>Rule</dt><dd>{add.rule.name}</dd></div>
      {add.decidedAt && <div><dt>{STATUS_LABELS[add.status]}</dt><dd>{shortTime(add.decidedAt)}</dd></div>}
    </dl>
    {add.access === 'automatic' && open && <Text>After you approve, someone still applies the plan to the gateway. Nobody can call the model until then.</Text>}
    {add.status === 'added' && add.accessSynced === false && <Text>{PREPARING}</Text>}
    {add.status === 'added' && add.accessSynced && <Text>Nobody can call the model until the plan is applied. <ApplyLink add={add} /></Text>}
    {open && <div><Button size="small" disabled={busy} onClick={onCheck}>Check again</Button></div>}
    <details className={shared.technical} onToggle={(event) => setTechnical(event.currentTarget.open)}><summary>Technical details</summary>
      {technical && <Technical add={add} />}</details>
  </div>
}

/** New models that cost centers' rules matched: what waits for a person, and what was added. */
export function NewModelAdds({ costCenterId, off = false }: { costCenterId?: string; off?: boolean }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const headingId = useId()
  const [view, setView] = useState<'open' | 'added'>('open')
  const waiting = useAdds(OPEN, costCenterId)
  const added = useAdds(ADDED, costCenterId)
  const settings = useQuery({ queryKey: ['adoption-settings'], queryFn: () => api.getAdoptionSettings(), enabled: !costCenterId })
  const { labels, error: classesError } = useClassLabels()
  const [selected, setSelected] = useState<string | null>(null)
  const [dismissing, setDismissing] = useState<Adoption | null>(null)
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const surface = useRef<HTMLDivElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const motion = useDialogFocusReturn({ open: dismissing !== null, surfaceRef: surface, fallbackRef: heading })
  const turnedOff = costCenterId ? off : settings.data?.enabled === false

  const decide = useMutation({
    mutationFn: ({ action, add }: { action: Action; add: Adoption }) => action === 'approve' ? api.approveAdoption(add.id, add.digest)
      : action === 'check' ? api.checkAdoption(add.id) : api.dismissAdoption(add.id),
    onMutate: () => setOutcome(null),
    onSuccess: (after, { action, add }) => {
      setOutcome(outcomeOf(action, add, after))
      // Its row goes, and focus would go with it.
      if (!OPEN.includes(after.status)) { setSelected(null); heading.current?.focus() }
    },
    onError: (error, { action, add }) => {
      const look = error instanceof ApiError && ['adoptionChanged', 'blocked'].includes(String(error.body?.details?.reason))
      if (look) setSelected(add.id)
      setOutcome({
        intent: look ? 'warning' : 'error',
        title: action === 'approve' ? `${add.modelName} wasn’t added to ${add.costCenterName}.` : 'Nothing was changed.',
        text: error instanceof Error ? error.message : 'An unexpected error occurred.',
      })
    },
    onSettled: () => Promise.all(['adoptions', 'cost-centers', 'entitlements', 'adoption-preview'].map((key) => client.invalidateQueries({ queryKey: [key] }))),
  })
  const { query, items } = view === 'open' ? waiting : added
  const columns = costCenterId ? 4 : 5

  return <section className={shared.card} aria-labelledby={headingId}>
    <div className={shared.cardHead}>
      <h3 id={headingId} className={styles.title} ref={heading} tabIndex={-1}>{costCenterId ? 'New models for this cost center' : 'New models that cost centers’ rules matched'}</h3>
      <div className={shared.toggles} role="group" aria-label="Show">
        <ToggleButton size="small" shape="circular" checked={view === 'open'} onClick={() => setView('open')}>Waiting ({waiting.count})</ToggleButton>
        <ToggleButton size="small" shape="circular" checked={view === 'added'} onClick={() => setView('added')}>Added ({added.count})</ToggleButton>
      </div>
    </div>
    {!costCenterId && <Text className={shared.muted}>
      Each row is a model for one cost center. Nothing is added until someone approves it. The rules are on each cost center&apos;s page.
    </Text>}
    {turnedOff && !costCenterId && <MessageBar intent="info" layout="multiline"><MessageBarBody>
      Holding new models is off, so nothing here can be approved. <Link to="/settings?tab=newModels">Turn it on in Settings</Link>
    </MessageBarBody></MessageBar>}
    {outcome && <MessageBar intent={outcome.intent} politeness={outcome.intent === 'success' ? 'polite' : 'assertive'} layout="multiline"><MessageBarBody>
      <strong>{outcome.title}</strong> {outcome.text}
      {outcome.apply && <>Nobody can call it until the plan is applied. <ApplyLink add={outcome.apply} /></>}
    </MessageBarBody></MessageBar>}
    {classesError && <ErrorState title="Class names couldn’t be loaded" error={classesError} />}
    {query.isError && <ErrorState title="New models couldn’t be loaded" error={query.error} />}
    {query.isPending ? <Loading label="Loading new models" /> : items.length === 0
      ? !query.isError && <Text className={shared.muted}>{view === 'open' ? 'Nothing is waiting.' : 'No rule has added a model yet.'}</Text>
      : <div className={shared.scroll}><table className={shared.table} aria-labelledby={headingId}>
        <thead><tr><th>Model</th>{!costCenterId && <th>Cost center</th>}<th>{view === 'open' ? 'It would get' : 'It got'}</th><th>Status</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>{items.map((item) => {
          const shown = item.id === selected
          const which = `${item.modelName} for ${item.costCenterName}`
          const open = OPEN.includes(item.status)
          return <Fragment key={item.id}>
            <tr className={shown ? styles.open : undefined}>
              <td><strong>{item.modelName}</strong><span className={styles.sub}>{labels.get(item.classKey) ?? item.classKey}</span></td>
              {!costCenterId && <td><Link to={`/cost-centers/${encodeURIComponent(item.costCenterId)}?tab=newModels`}>{item.costCenterName}</Link></td>}
              <td>{accessLabel(item.access)}<span className={styles.sub}>{limitsSentence(item.person, item.pool)}</span></td>
              <td><Badge appearance="tint" color={COLORS[item.status]}>{STATUS_LABELS[item.status]}</Badge>
                {open && ruleNews(item) && <span className={styles.sub}>The rule changed since</span>}
                {item.status === 'blocked' && <span className={styles.sub}>{item.checks.find((check) => check.result === 'block')?.message}</span>}</td>
              <td><div className={styles.rowActions}>
                {open && <Button size="small" appearance="primary" aria-label={`Approve ${which}`} disabled={decide.isPending || turnedOff || item.status === 'blocked'}
                  onClick={() => decide.mutate({ action: 'approve', add: item })}>Approve</Button>}
                {open && <Button size="small" aria-label={`Dismiss ${which}`} disabled={decide.isPending} onClick={() => setDismissing(item)}>Dismiss</Button>}
                <Button size="small" appearance="subtle" aria-expanded={shown} aria-label={`Details of ${which}`}
                  onClick={() => setSelected(shown ? null : item.id)}>{shown ? 'Hide details' : 'Details'}</Button>
              </div></td>
            </tr>
            {shown && <tr className={styles.detail}><td colSpan={columns}>
              <AddDetail add={item} labels={labels} busy={decide.isPending || turnedOff} onCheck={() => decide.mutate({ action: 'check', add: item })} />
            </td></tr>}
          </Fragment>
        })}</tbody>
      </table></div>}
    {query.hasNextPage && <div><Button disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show more</Button></div>}
    <Dialog open={dismissing !== null} surfaceMotion={motion} onOpenChange={(_, data) => { if (!data.open) setDismissing(null) }}>
      <DialogSurface ref={surface}><DialogBody>
        <DialogTitle>Dismiss {dismissing?.modelName} for {dismissing?.costCenterName}?</DialogTitle>
        <DialogContent>Nothing is added, and the rules won&apos;t propose this model here again. You can still add it to the cost center by hand.</DialogContent>
        <DialogActions>
          <Button onClick={() => setDismissing(null)}>Cancel</Button>
          <Button appearance="primary" onClick={() => { if (dismissing) decide.mutate({ action: 'dismiss', add: dismissing }); setDismissing(null) }}>Dismiss</Button>
        </DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </section>
}
