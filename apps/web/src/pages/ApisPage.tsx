import {
  Badge,
  Button,
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogSurface,
  DialogTitle,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Text,
  Textarea,
  Title3,
} from '@fluentui/react-components'
import { ArrowDownloadRegular, EditRegular } from '@fluentui/react-icons'
import { useMutation, useQueries, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { type RefObject, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { EmptyState, ErrorState, Loading } from '../components/AsyncState'
import { EnvironmentBadge } from '../components/EnvironmentBadge'
import { ImportFromGatewayDialog } from '../components/ImportFromGatewayDialog'
import { PageHeader } from '../components/PageHeader'
import { RemovalDialog } from '../components/RemovalDialog'
import { ResourceWorkbench } from '../components/ResourceWorkbench'
import { useDialogFocusReturn } from '../components/useDialogFocusReturn'
import { useWorkbenchLocation } from '../components/useWorkbenchLocation'
import { environmentLabel, useEnvironmentCatalog } from '../environments'
import {
  existingKeys, type GatewaySightings, keyRule, type KeyRule, plural, sightingOf,
} from '../governed-apis'
import { formatTimestamp } from '../publication-state'
import type {
  EnvironmentCatalogView, Gateway, GovernedApi, GovernedApiDetail, GovernedApiUpdate,
} from '../types'
import styles from './ApisPage.module.css'

const DETAIL_LABEL = 'API details'

interface GatewayView {
  gateway?: Gateway
  sightings: GatewaySightings
  /** Why the keys can't be listed, when they can't. */
  keysError: unknown
  /** Why the page can't say whether callers need a key, when it can't. */
  ruleError: unknown
  /** Why the API's current settings can't be shown, when they can't. */
  apisError: unknown
}

/** What the last sync of each gateway saved. MOSAIC answers these from its own records, not from Azure. */
function useGatewayViews(
  apis: readonly GovernedApi[] | undefined, gateways: UseQueryResult<Gateway[]>,
) {
  const client = useMosaicApi()
  const ids = useMemo(() => [...new Set((apis ?? []).map((item) => item.gatewayId))].sort(), [apis])
  const observed = useQueries({
    queries: ids.map((id) => ({ queryKey: ['gateway-apis', id], queryFn: () => client.listGatewayApis(id) })),
  })
  const products = useQueries({
    queries: ids.map((id) => ({ queryKey: ['gateway-products', id], queryFn: () => client.listGatewayProducts(id) })),
  })
  const subscriptions = useQueries({
    queries: ids.map((id) => ({
      queryKey: ['gateway-subscriptions', id], queryFn: () => client.listGatewaySubscriptions(id),
    })),
  })
  const users = useQueries({
    queries: ids.map((id) => ({ queryKey: ['gateway-users', id], queryFn: () => client.listGatewayUsers(id) })),
  })
  const views = new Map<string, GatewayView>()
  ids.forEach((id, index) => {
    const gateway = gateways.data?.find((item) => item.id === id)
    const gatewayError = gateways.data
      ? gateway ? null : new Error("This API's gateway isn't in MOSAIC, so its keys can't be matched.")
      : gateways.error
    views.set(id, {
      gateway,
      sightings: {
        apis: observed[index]?.data,
        products: products[index]?.data,
        subscriptions: subscriptions[index]?.data,
        users: users[index]?.data,
      },
      keysError: subscriptions[index]?.error ?? products[index]?.error ?? users[index]?.error ?? gatewayError,
      ruleError: observed[index]?.error ?? products[index]?.error ?? null,
      apisError: observed[index]?.error ?? null,
    })
  })
  return views
}

const NO_VIEW: GatewayView = { sightings: {}, keysError: null, ruleError: null, apisError: null }

function KeyBadge({ rule, error }: { rule: KeyRule | undefined; error: unknown }) {
  if (!rule) return <span className={styles.muted}>{error ? 'Unavailable' : 'Loading...'}</span>
  return rule.required
    ? <Badge appearance="tint" color="informative">Key required</Badge>
    : <Badge appearance="tint" color="warning">No key required</Badge>
}

function accessToday(rule: KeyRule): string {
  if (rule.required) {
    return 'MOSAIC keeps a record of this API. The API\'s own settings decide who can call it, and MOSAIC issues no keys for it.'
  }
  const reason = rule.openProduct
    ? `The ${rule.openProduct} product lets callers use this API without a key.`
    : 'This API asks for no key.'
  return `${reason} Unless a policy checks callers some other way, anyone who can reach the gateway can call it. MOSAIC changes nothing about that.`
}

function AccessToday({ rule, error }: { rule: KeyRule | undefined; error: unknown }) {
  if (rule) return <Text>{accessToday(rule)}</Text>
  return error
    ? <ErrorState title="Unable to tell whether callers need a key" error={error} />
    : <Loading label="Loading whether callers need a key..." />
}

function SyncNotice({ gatewayId, detail, gateway }: {
  gatewayId: string; detail?: GovernedApiDetail; gateway?: Gateway
}) {
  const gone = detail?.inLatestSync === false
  // The gateway's own error is enough to warn, even while the API's details are loading or unavailable.
  const incomplete = Boolean(gateway?.lastSyncError) || (detail !== undefined && detail.inLatestSync !== true)
  if (!gone && !incomplete) return null
  return (
    <MessageBar intent="warning">
      <MessageBarBody>
        {gone
          ? 'The last sync no longer found this API on the gateway. The record stays until you remove it.'
          : <>
              The last sync couldn&apos;t read everything on this gateway, so what you see here may be out of date.{' '}
              <Link className={styles.link} to={`/gateways/${gatewayId}`}>See what it reported</Link>
            </>}
      </MessageBarBody>
    </MessageBar>
  )
}

function Owner({ api }: { api: GovernedApi }) {
  if (!api.owningTeam && !api.contactUrl) return <span className={styles.muted}>Not recorded yet</span>
  return (
    <>
      {api.owningTeam}
      {api.owningTeam && api.contactUrl && ' · '}
      {api.contactUrl && <a className={styles.link} href={api.contactUrl}
        {...(api.contactUrl.startsWith('mailto:') ? {} : { target: '_blank', rel: 'noreferrer' })}>
        {api.owningTeam ? 'Contact' : 'Contact the owner'}
      </a>}
    </>
  )
}

function ExistingKeys({ api, view }: { api: GovernedApi; view: GatewayView }) {
  const keys = existingKeys(api, view.sightings, view.gateway)
  const title = 'Keys that already reach this API'
  return (
    <section className={styles.section} aria-label={title}>
      <h4>{title}</h4>
      {keys === undefined
        ? view.keysError
          ? <ErrorState title="Unable to load the keys" error={view.keysError} />
          : <Loading label="Loading keys..." />
        : keys.length === 0
          ? <Text className={styles.muted}>MOSAIC has seen no key that opens this API.</Text>
          : (
            <div className={styles.tableScroll}>
              <Table size="small" aria-label={title}>
                <TableHeader><TableRow>
                  <TableHeaderCell>Key</TableHeaderCell>
                  <TableHeaderCell>Issued to</TableHeaderCell>
                  <TableHeaderCell>What it opens</TableHeaderCell>
                </TableRow></TableHeader>
                <TableBody>
                  {keys.map((key) => (
                    <TableRow key={key.id}>
                      <TableCell><Text weight="semibold">{key.label}</Text></TableCell>
                      <TableCell>{key.issuedTo ?? <span className={styles.muted}>Not recorded</span>}</TableCell>
                      <TableCell>{key.active ? key.opens : `Nothing now: ${key.state}`}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
      <Text size={200} className={styles.muted}>
        These keys were issued in API Management. MOSAIC lists them and never changes or deletes them. It
        can&apos;t see the key values.
      </Text>
    </section>
  )
}

function Operations({ count, detail }: { count: number; detail: UseQueryResult<GovernedApiDetail> }) {
  const operations = detail.data?.operations
  return (
    <details className={styles.disclosure}>
      <summary>{plural(operations?.length ?? count, 'operation')}</summary>
      {operations ? (
        operations.length === 0
          ? <Text className={styles.muted}>MOSAIC has seen no operations on this API.</Text>
          : <ul className={styles.operations}>
              {operations.map((operation) => (
                <li key={operation.id}>
                  <span className={styles.method}>{operation.method}</span>
                  <span>{operation.displayName}</span>
                  <span className={styles.muted}>{operation.urlTemplate}</span>
                </li>
              ))}
            </ul>
      ) : detail.isError
        ? <ErrorState title="Unable to load the operations" error={detail.error} />
        : <Loading label="Loading operations..." />}
    </details>
  )
}

function TechnicalDetails({ api, view }: { api: GovernedApi; view: GatewayView }) {
  const seen = sightingOf(api, view.sightings) ?? api
  const products = seen.productNames.map(
    (name) => view.sightings.products?.find((product) => product.name === name)?.displayName ?? name,
  )
  const rows: [string, string][] = [
    ['Name in API Management', api.apiName],
    ['Path', `/${seen.path}`],
    ['Backend address', seen.serviceUrl || 'Not set'],
    ['Revision', seen.apiRevision || 'Not set'],
    ['Version', seen.apiVersion || 'Not set'],
    ['Protocols', seen.protocols.join(', ') || 'Not set'],
    ['Products that include it', products.join(', ') || 'None'],
  ]
  return (
    <details className={styles.disclosure}>
      <summary>Technical details</summary>
      {view.apisError && !view.sightings.apis ? (
        <Text className={styles.muted}>
          What the last sync saw couldn&apos;t be loaded. These are the details from when the API was imported.
        </Text>
      ) : null}
      <dl className={styles.facts}>
        {rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>
    </details>
  )
}

type Description = Required<Pick<GovernedApiUpdate, 'summary' | 'owningTeam' | 'contactUrl'>>

function DescribeForm({ api, onClose, onBusy }: {
  api: GovernedApi; onClose: () => void; onBusy: (busy: boolean) => void
}) {
  const client = useMosaicApi()
  const queryClient = useQueryClient()
  const [saved] = useState({
    summary: api.summary ?? '', owningTeam: api.owningTeam ?? '', contactUrl: api.contactUrl ?? '',
  })
  const [draft, setDraft] = useState(saved)
  const failureRef = useRef<HTMLDivElement>(null)
  // Only what changed is sent, so this can't undo an edit someone else made to another field.
  const changes: Partial<Description> = {}
  for (const field of ['summary', 'owningTeam', 'contactUrl'] as const) {
    if (draft[field].trim() !== saved[field]) changes[field] = draft[field].trim() || null
  }
  const save = useMutation({
    mutationFn: () => client.updateGovernedApi(api.id, changes),
    onMutate: () => onBusy(true),
    onSettled: () => onBusy(false),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['governed-apis'] }),
        queryClient.invalidateQueries({ queryKey: ['governed-api', api.id] }),
      ])
      onClose()
    },
  })
  useEffect(() => { if (save.isError) failureRef.current?.focus() }, [save.isError, save.submittedAt])
  const unchanged = Object.keys(changes).length === 0
  return (
    <DialogBody>
      <DialogTitle>Describe {api.displayName}</DialogTitle>
      <DialogContent>
        <div className={styles.form}>
          <Text>These details live in MOSAIC. Saving them changes nothing on the gateway.</Text>
          {save.isError && <div ref={failureRef} tabIndex={-1}>
            <ErrorState context="action" title="Unable to save" error={save.error} announcementKey={save.submittedAt} />
          </div>}
          <Field label="What this API is for">
            <Textarea value={draft.summary} rows={3} maxLength={2000} disabled={save.isPending}
              onChange={(_, data) => setDraft({ ...draft, summary: data.value })} />
          </Field>
          <Field label="Owning team">
            <Input value={draft.owningTeam} maxLength={200} disabled={save.isPending}
              onChange={(_, data) => setDraft({ ...draft, owningTeam: data.value })} />
          </Field>
          <Field label="How to reach the team" hint="A web link, or mailto: followed by an address.">
            <Input value={draft.contactUrl} maxLength={2000} disabled={save.isPending}
              onChange={(_, data) => setDraft({ ...draft, contactUrl: data.value })} />
          </Field>
        </div>
      </DialogContent>
      <DialogActions>
        <Button appearance="secondary" disabledFocusable={save.isPending} onClick={() => { if (!save.isPending) onClose() }}>Cancel</Button>
        <Button appearance="primary" disabled={unchanged && !save.isPending} disabledFocusable={save.isPending}
          onClick={() => { if (!save.isPending) save.mutate() }}>
          {save.isPending ? 'Saving...' : 'Save'}
        </Button>
      </DialogActions>
    </DialogBody>
  )
}

function DescribeDialog({ api, open, onClose }: { api: GovernedApi; open: boolean; onClose: () => void }) {
  const surfaceRef = useRef<HTMLDivElement>(null)
  const motion = useDialogFocusReturn({ open, surfaceRef })
  const [busy, setBusy] = useState(false)
  return (
    <Dialog modalType="alert" open={open} surfaceMotion={motion}
      onOpenChange={(_, data) => { if (!data.open && !busy) onClose() }}>
      <DialogSurface ref={surfaceRef}>
        <DescribeForm api={api} onClose={onClose} onBusy={setBusy} />
      </DialogSurface>
    </Dialog>
  )
}

function ApiDetails({ api, view, catalog, onRemoved, removalFocusRef }: {
  api: GovernedApi
  view: GatewayView
  catalog?: EnvironmentCatalogView
  onRemoved: () => void
  removalFocusRef: RefObject<HTMLElement | null>
}) {
  const client = useMosaicApi()
  const queryClient = useQueryClient()
  const [describing, setDescribing] = useState(false)
  const [removing, setRemoving] = useState(false)
  const detail = useQuery({ queryKey: ['governed-api', api.id], queryFn: () => client.getGovernedApi(api.id) })
  const remove = useMutation({
    mutationFn: () => client.deleteGovernedApi(api.id),
    onSuccess: async () => {
      setRemoving(false)
      onRemoved()
      queryClient.removeQueries({ queryKey: ['governed-api', api.id] })
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['governed-apis'] }),
        queryClient.invalidateQueries({ queryKey: ['import-candidates'] }),
      ])
    },
  })
  const rule = keyRule(api, view.sightings)
  const { gateway } = view
  return (
    <div className={styles.stack}>
      <div className={styles.detailHeader}>
        <Title3 as="h3">{api.displayName}</Title3>
        <div className={styles.actions}>
          <Button icon={<EditRegular />} onClick={() => setDescribing(true)}>Describe</Button>
          <Button appearance="subtle" onClick={() => { remove.reset(); setRemoving(true) }}>Remove record</Button>
        </div>
      </div>
      <SyncNotice gatewayId={api.gatewayId} detail={detail.data} gateway={gateway} />
      <Text className={styles.summary}>
        {api.summary ?? <span className={styles.muted}>No description yet. Choose Describe to say what this API is for.</span>}
      </Text>
      <dl className={styles.facts}>
        <div><dt>Owning team</dt><dd><Owner api={api} /></dd></div>
        <div><dt>Gateway</dt><dd>
          <Link className={styles.link} to={`/gateways/${api.gatewayId}`}>{gateway?.name ?? 'Gateway unavailable'}</Link>
          {gateway && <>{' '}<EnvironmentBadge azureCloud={gateway.azureCloud ?? 'commercial'}
            environment={gateway.environment} catalog={catalog} size="small" /></>}
        </dd></div>
        <div><dt>Key</dt><dd><KeyBadge rule={rule} error={view.ruleError} /></dd></div>
        <div><dt>On record since</dt><dd>{formatTimestamp(api.createdAt)}</dd></div>
      </dl>
      <AccessToday rule={rule} error={view.ruleError} />
      <ExistingKeys api={api} view={view} />
      <Operations count={api.operationCount} detail={detail} />
      <TechnicalDetails api={api} view={view} />
      <DescribeDialog api={api} open={describing} onClose={() => setDescribing(false)} />
      <RemovalDialog open={removing} title={`Remove the record of ${api.displayName}?`}
        confirmLabel="Remove record" refusalTitle="Unable to remove the record"
        pending={remove.isPending} error={remove.error} fallbackFocusRef={removalFocusRef}
        onConfirm={() => remove.mutate()} onCancel={() => setRemoving(false)}>
        <Text>
          This deletes only what MOSAIC stored, including the description and owner written here. The API and
          its keys stay as they are.
        </Text>
      </RemovalDialog>
    </div>
  )
}

function placeOf(view: GatewayView, catalog: EnvironmentCatalogView | undefined): string {
  return view.gateway
    ? `${view.gateway.name} · ${environmentLabel(catalog, view.gateway.environment)}`
    : 'Gateway unavailable'
}

function ApiRow({ api, view, catalog }: { api: GovernedApi; view: GatewayView; catalog?: EnvironmentCatalogView }) {
  const working = existingKeys(api, view.sightings, view.gateway)?.filter((key) => key.active).length
  const rule = keyRule(api, view.sightings)
  const facts = [
    api.owningTeam ?? 'No owning team recorded',
    ...(rule ? [rule.required ? 'Key required' : 'No key required'] : view.ruleError ? ['Key setting unavailable'] : []),
    ...(working !== undefined ? [plural(working, 'existing key')] : view.keysError ? ['Existing keys unavailable'] : []),
  ]
  return (
    <div className={styles.row}>
      <span className={styles.name}>{api.displayName}</span>
      <span className={styles.secondary}>{placeOf(view, catalog)}</span>
      <span className={styles.secondary}>{facts.join(' · ')}</span>
    </div>
  )
}

export function ApisPage() {
  const client = useMosaicApi()
  const location = useLocation()
  const navigate = useNavigate()
  const workbench = useWorkbenchLocation({ section: 'apis' })
  const params = useMemo(() => new URLSearchParams(location.search), [location.search])
  const [banner, setBannerState] = useState<{ text: string; key: number } | null>(null)
  const setBanner = useCallback(
    (text: string) => setBannerState((current) => ({ text, key: (current?.key ?? 0) + 1 })), [],
  )
  const headingRef = useRef<HTMLElement>(null)

  const apis = useQuery({ queryKey: ['governed-apis'], queryFn: () => client.listGovernedApis() })
  const gateways = useQuery({ queryKey: ['gateways'], queryFn: () => client.listGateways() })
  const catalog = useEnvironmentCatalog()
  const views = useGatewayViews(apis.data, gateways)
  const viewOf = (api: GovernedApi) => views.get(api.gatewayId) ?? NO_VIEW

  const go = useCallback((next: URLSearchParams) => navigate(
    { pathname: location.pathname, search: next.toString(), hash: location.hash },
    { replace: true, preventScrollReset: true },
  ), [navigate, location.pathname, location.hash])

  // The gateway page's Import menu hands off here with ?import=<gateway>.
  useEffect(() => {
    if (!params.has('import')) return
    const next = new URLSearchParams(params)
    const gatewayId = next.get('import')
    next.delete('import')
    if (gatewayId) next.set('importGateway', gatewayId)
    next.set('mode', 'import')
    next.set('workbench', `${location.pathname}:apis`)
    go(next)
  }, [params, go, location.pathname])

  // Leaving the import puts the reader on what they imported, or on the list's heading when nothing is
  // selected, because a narrow page hides the empty details.
  const previousMode = useRef(workbench.mode)
  useEffect(() => {
    if (previousMode.current && !workbench.mode) {
      const target = workbench.selectedId === null
        ? headingRef.current
        : document.querySelector<HTMLElement>(`[aria-label="${DETAIL_LABEL}"]`)
      target?.focus({ preventScroll: true })
    }
    previousMode.current = workbench.mode
  }, [workbench.mode, workbench.selectedId])

  function closeImport(importedId?: string) {
    const next = new URLSearchParams(params)
    next.delete('mode')
    next.delete('importGateway')
    if (importedId) {
      next.set('selected', importedId)
      next.set('workbench', `${location.pathname}:apis`)
    }
    if (!next.has('selected')) next.delete('workbench')
    go(next)
  }

  return (
    <section className={styles.page}>
      <PageHeader title="APIs"
        description="Ordinary APIs on your gateways that MOSAIC keeps a record of, next to models and MCP servers."
        source="live" />
      {banner && (
        <MessageBar key={banner.key} intent="success" politeness="polite">
          <MessageBarBody>{banner.text}</MessageBarBody>
        </MessageBar>
      )}
      {/* The import takes over its parent, so this keeps the page's title and messages in view. */}
      <div className={styles.page}>
        {workbench.mode === 'import' ? (
          <ImportFromGatewayDialog surface="workspace" kind="governedApis" open
            initialGatewayId={params.get('importGateway')} onClose={closeImport}
            onImported={(count) => setBanner(`Put ${plural(count, 'API')} on record. Nothing changed in API Management.`)} />
        ) : (
          <>
            {apis.isError && <ErrorState error={apis.error} />}
            {gateways.isError && <ErrorState title="Unable to load the gateways" error={gateways.error} />}
            <ResourceWorkbench title="APIs on record" focusReturnRef={headingRef}
              description="Ordinary APIs a gateway already hosts. Importing one records it in MOSAIC and changes nothing in Azure."
              actions={<Button appearance="primary" icon={<ArrowDownloadRegular />}
                onClick={() => workbench.open('import')}>Import from gateway</Button>}
              items={apis.data ?? []} getId={(api) => api.id}
              selectedId={workbench.selectedId} onSelect={workbench.select}
              listLabel="API list" detailLabel={DETAIL_LABEL}
              emptySelection="Select an API to see its details."
              missingSelection={apis.isPending
                ? <Loading label="Loading the selected API..." />
                : <EmptyState title="API not on record">Select another API or return to the list.</EmptyState>}
              emptyList={apis.isPending
                ? <Loading label="Loading APIs..." />
                : apis.isError
                  ? <Text>The APIs on record couldn&apos;t be loaded.</Text>
                  : <EmptyState title="No APIs on record yet">
                      Import the ordinary APIs you want MOSAIC to keep a record of from a synchronised gateway.
                    </EmptyState>}
              renderListItem={(api) => <ApiRow api={api} view={viewOf(api)} catalog={catalog.data} />}
              renderDetail={(api) => (
                <ApiDetails key={api.id} api={api} view={viewOf(api)} catalog={catalog.data} removalFocusRef={headingRef}
                  onRemoved={() => {
                    workbench.select(null)
                    setBanner(`Removed the record of ${api.displayName}. Nothing changed in API Management.`)
                  }} />
              )} />
          </>
        )}
      </div>
    </section>
  )
}
