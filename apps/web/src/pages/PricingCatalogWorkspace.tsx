import { Button, MessageBar, MessageBarBody, Spinner, Switch } from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import { ErrorState, Loading } from '../components/AsyncState'
import { plural } from '../labels'
import type { PublicCatalogDraft, PublicCatalogStatus } from '../types'
import { Mappings, Sources, Trust } from './PricingCatalogParts'
import { type CatalogStage, PricingCatalogUpdate } from './PricingCatalogUpdate'
import { dateLabel, timeLabel, today } from './pricing-catalog-format'
import { usePublicCatalogUpdates } from './usePublicCatalogUpdates'
import styles from './PricingCatalogWorkspace.module.css'

interface Props {
  draftId: string | null
  stage: CatalogStage
  onSelectDraft: (id: string | null, stage?: CatalogStage) => void
  onShowUnpriced: () => void
}

function Row({ label, action, children }: { label: string; action?: ReactNode; children: ReactNode }) {
  return <div className={styles.row}><dt>{label}</dt><dd>{children}</dd>{action && <dd className={styles.rowAction}>{action}</dd>}</div>
}

function PricesInUse({ data }: { data: PublicCatalogStatus }) {
  const active = data.history.find((item) => item.id === data.revision)
  if (!data.revision) return <><span>The prices built into this version of MOSAIC</span><span className={styles.muted}>Azure’s list prices on {dateLabel(data.seedLastUpdated)}</span></>
  const name = data.activeSignature ? `MOSAIC prices, version ${data.activeSignature.revision}` : 'Prices your administrators reviewed'
  return <><span>{name}{active && `, ${active.effectiveFrom > today() ? 'starting' : 'since'} ${dateLabel(active.effectiveFrom)}`}</span>
    {active && <span className={styles.muted}>{active.note}</span>}</>
}

function NewPrices({ data }: { data: PublicCatalogStatus }) {
  const api = useMosaicApi()
  const { updates } = data
  const { release, draftId } = updates
  const day = today()
  const waiting = updates.state === 'available'
  const plan = useQuery({
    queryKey: ['pricing', 'catalog-preview', draftId, day, 'counts'],
    queryFn: () => api.previewPublicCatalog(draftId!, day), enabled: waiting && Boolean(draftId), retry: false,
  })
  if (waiting && release) return <>
    <span className={styles.status}><strong>Version {release.revision} is ready to review</strong><Trust signed /></span>
    <span className={styles.muted}>{plan.data && `${plural(plan.data.added, 'new price')}, ${plan.data.changed} changed. `}Published {dateLabel(release.publishedAt)}.</span>
    {updates.message && <span className={styles.muted}>{updates.message}</span>}</>
  if (updates.state === 'needsUpgrade') return <>
    <strong>{release ? `Version ${release.revision} needs a newer MOSAIC` : 'New prices need a newer MOSAIC'}</strong>
    <span className={styles.muted}>{updates.message}</span></>
  if (!updates.supported) return <span>This version of MOSAIC can’t check online yet. You can still import a file.</span>
  if (!updates.onlineEnabled) return <span>Online checks are off.</span>
  const checked = updates.lastCheckedAt && <span className={styles.muted}>Checked {timeLabel(updates.lastCheckedAt)}</span>
  if (updates.state === 'failed') return <><strong>The last check didn’t work</strong><span className={styles.muted}>{updates.message} Your prices haven’t changed.</span>{checked}</>
  return <><span>{updates.state === 'upToDate' ? 'You have the latest prices.' : updates.message ?? (updates.lastCheckedAt ? 'Check again to see if there are new prices.' : 'Not checked yet.')}</span>{checked}</>
}

function draftSource(draft: PublicCatalogDraft) {
  if (draft.signature) return `MOSAIC, version ${draft.signature.revision}`
  return draft.method === 'retail' ? 'Azure' : draft.method === 'recovery' ? 'Earlier prices' : 'File, not signed by MOSAIC'
}

function History({ data, onOpen }: { data: PublicCatalogStatus; onOpen: (id: string) => void }) {
  const api = useMosaicApi()
  const client = useQueryClient()
  const again = useMutation({
    mutationFn: (revision: string) => api.recoverPublicCatalog(revision), retry: false,
    onSuccess: async (created) => {
      await client.invalidateQueries({ queryKey: ['pricing', 'catalog'] })
      onOpen(created.id)
    },
  })
  const source = (draftId: string) => {
    const draft = data.drafts.find((item) => item.id === draftId)
    return draft && draftSource(draft)
  }
  return <section className={styles.panel} aria-labelledby="catalog-history">
    <h3 id="catalog-history">History</h3>
    {again.isError && <ErrorState error={again.error} />}
    {data.history.length === 0 ? <p className={styles.muted}>MOSAIC has only used its built-in prices.</p>
      : <div className={styles.scroll} tabIndex={0} role="region" aria-label="Prices used">
        <table className={styles.table} aria-label="Prices used"><thead><tr><th scope="col">From</th><th scope="col">Prices</th><th scope="col">Note</th><th scope="col"><span className="sr-only">Action</span></th></tr></thead><tbody>
          {data.history.map((item) => <tr key={item.id}>
            <th scope="row">{dateLabel(item.effectiveFrom)}<small>Saved {dateLabel(item.createdAt)}{item.backdated && ', changed past costs'}</small></th>
            <td>{item.recoveredFrom ? 'Earlier prices' : source(item.draftId) ?? 'Reviewed prices'}</td>
            <td>{item.note}</td>
            <td>{item.id === data.revision ? <span className={styles.muted}>{item.effectiveFrom > today() ? 'Scheduled' : 'In use'}</span>
              : <Button size="small" disabled={again.isPending} onClick={() => again.mutate(item.id)}>Use again</Button>}</td>
          </tr>)}
        </tbody></table></div>}
    {data.drafts.length > 0 && <details className={styles.fold}><summary>Imports and checks ({data.drafts.length})</summary>
      <div className={styles.scroll} tabIndex={0} role="region" aria-label="Imports and checks">
        <table className={styles.table} aria-label="Imports and checks"><thead><tr><th scope="col">Date</th><th scope="col">From</th><th scope="col">Result</th><th scope="col"><span className="sr-only">Action</span></th></tr></thead><tbody>
          {data.drafts.map((draft) => <tr key={draft.id}>
            <th scope="row">{dateLabel(draft.acquiredAt)}</th><td>{draftSource(draft)}</td>
            <td>{draft.status === 'activated' ? 'Used' : draft.status === 'invalid' ? draft.error ?? 'Couldn’t be used' : draft.baseRevision === data.revision ? 'Ready to review' : 'Out of date. Your prices changed since.'}</td>
            <td>{(draft.status === 'activated' || (draft.status === 'readyForReview' && draft.baseRevision === data.revision))
              && <Button size="small" onClick={() => onOpen(draft.id)}>{draft.status === 'activated' ? 'Details' : 'Review'}</Button>}</td>
          </tr>)}
        </tbody></table></div></details>}
  </section>
}

export function PricingCatalogWorkspace({ draftId, stage, onSelectDraft, onShowUnpriced }: Props) {
  const api = useMosaicApi()
  const [choosing, setChoosing] = useState(false)
  const [panel, setPanel] = useState<'history' | 'sources' | null>(null)
  const [offset, setOffset] = useState(0)
  const updateButton = useRef<HTMLButtonElement>(null)
  const { online, check } = usePublicCatalogUpdates()
  // The rows always describe the newest page. Paging changes only the open panel.
  const status = useQuery({ queryKey: ['pricing', 'catalog', 0], queryFn: () => api.getPublicCatalog(0) })
  const older = useQuery({
    queryKey: ['pricing', 'catalog', offset], queryFn: () => api.getPublicCatalog(offset),
    placeholderData: (previous) => previous,
  })
  // Only when there is nothing to show. A failed refresh must not close an update someone is filling in.
  if (!status.data) return status.isError
    ? <><ErrorState error={status.error} /><Button onClick={() => { void status.refetch() }}>Try again</Button></>
    : <Loading label="Loading the public catalog" />
  const data = status.data
  const page = older.data ?? data
  const { updates } = data
  const problem = online.error ?? check.error ?? status.error ?? older.error
  const toggle = (name: 'history' | 'sources') => { setPanel(panel === name ? null : name); setOffset(0) }
  const open = (id: string) => onSelectDraft(id, 'validate')
  return <div className={styles.stack}>
    <div className={styles.top}>
      <div><h2>Public catalog</h2><p className={styles.muted}>List prices MOSAIC uses when you haven’t entered or approved your own.</p></div>
      <Button ref={updateButton} appearance="primary" size="large" onClick={() => setChoosing(true)}>Update prices</Button>
    </div>
    {problem && <MessageBar intent="error"><MessageBarBody>{problem.message}</MessageBarBody></MessageBar>}
    <dl className={styles.rows}>
      <Row label="Prices in use" action={<Button aria-expanded={panel === 'history'} onClick={() => toggle('history')}>History</Button>}><PricesInUse data={data} /></Row>
      <Row label="New prices" action={updates.state === 'available' && updates.draftId
        ? <Button appearance="primary" onClick={() => open(updates.draftId!)}>Review</Button>
        : updates.supported && updates.onlineEnabled && <Button disabledFocusable={check.isPending} icon={check.isPending ? <Spinner size="tiny" /> : undefined}
          onClick={() => { if (!check.isPending) { online.reset(); check.mutate() } }}>{check.isPending ? 'Checking…' : 'Check now'}</Button>}>
        <div role="status"><NewPrices data={data} /></div>
        <Switch className={styles.switch} checked={updates.onlineEnabled} disabled={online.isPending || (!updates.supported && !updates.onlineEnabled)} label="Check for new prices online"
          onChange={(_, value) => { check.reset(); online.mutate(value.checked) }} />
        <span className={styles.address}>MOSAIC checks only when you ask, and sends nothing about your installation. It reads <code>{updates.address}</code></span>
      </Row>
      <Row label="Deployments with a price" action={data.pricedDeployments < data.deployments && <Button onClick={onShowUnpriced}>See the rest</Button>}>
        <span>{data.pricedDeployments} of {data.deployments}</span></Row>
      <Row label="Where prices come from" action={<Button aria-expanded={panel === 'sources'} onClick={() => toggle('sources')}>{panel === 'sources' ? 'Hide' : 'Show'}</Button>}>
        <span>{plural(data.sources.length, 'source')}, {plural(data.definitions, 'model definition')}</span></Row>
    </dl>
    {panel === 'history' && <History data={page} onOpen={open} />}
    {panel === 'sources' && <section className={styles.panel} aria-labelledby="catalog-sources">
      <h3 id="catalog-sources">Where prices come from</h3>
      <Sources sources={data.sources} />
      <details className={styles.fold}><summary>Models MOSAIC can price from Azure’s list ({data.definitions})</summary><Mappings key={offset} mappings={page.mappings} label="Model definitions" /></details>
    </section>}
    {panel && (page.nextOffset !== null || offset > 0) && <div className={styles.actions}>
      <Button size="small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 100))}>Previous page</Button>
      <Button size="small" disabled={page.nextOffset === null || older.isPlaceholderData} onClick={() => { if (page.nextOffset !== null) setOffset(page.nextOffset) }}>Next page</Button></div>}
    <PricingCatalogUpdate open={choosing || Boolean(draftId)} status={data} draftId={draftId} stage={stage} fallbackRef={updateButton}
      onSelectDraft={onSelectDraft} onClose={() => { setChoosing(false); if (draftId) onSelectDraft(null) }} />
  </div>
}
