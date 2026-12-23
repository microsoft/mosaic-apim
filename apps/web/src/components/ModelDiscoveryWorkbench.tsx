import { Badge, Button, MessageBar, MessageBarBody, MessageBarTitle, ToggleButton } from '@fluentui/react-components'
import {
  ArrowLeftRegular, ArrowSyncRegular, ChevronDownRegular, ChevronRightRegular,
} from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useEffect, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import { endpointKeyCompany } from '../provider-key-check'
import { declaredSince, hasRecord, listChange, notProof } from '../provider-model-list'
import { formatTimestamp } from '../publication-state'
import type { ModelEndpoint, ModelProposalDetail, ModelProposalSummary } from '../types'
import { EmptyState, ErrorState, Loading } from './AsyncState'
import { AwsEvidence, AwsListSetting, InferenceProfiles } from './AwsModelList'
import { Fact } from './DiscoveryFact'
import { ModelDiscoveryDraft } from './ModelDiscoveryDraft'
import { DeclaredSinceFacts, ListedModelFacts, ListEvidence, ModelListSwitch } from './ProviderModelList'
import { useAwsListRole } from './useAwsListRole'
import { WorkspaceLeaveGuard } from './WorkspaceLeaveGuard'
import styles from './ModelDiscoveryWorkbench.module.css'

const changes: Record<ModelProposalSummary['change'], string> = {
  baseline: 'Baseline listing', new: 'New catalog version', changed: 'Catalog facts changed',
  unchanged: 'Listing unchanged', unlisted: 'No longer listed', deploymentOnly: 'Deployment only',
}
const changeColors = {
  baseline: 'informative', new: 'brand', changed: 'warning',
  unchanged: 'informative', unlisted: 'danger', deploymentOnly: 'informative',
} as const
const outcomes = {
  running: 'Discovery in progress', complete: 'Discovery recorded',
  partial: 'Discovery incomplete', failed: 'Discovery failed', interrupted: 'Discovery interrupted',
}
const drafts = {
  incomplete: { label: 'Incomplete', color: 'informative' },
  recorded: { label: 'Saved', color: 'success' },
  outOfDate: { label: 'Out of date', color: 'warning' },
} as const
// Azure's value when there is nothing to warn about. Preview, Deprecated and the rest are shown.
const GENERALLY_AVAILABLE = 'GenerallyAvailable'

function count(items: number, name: string): string {
  return `${items} ${name}${items === 1 ? '' : 's'}`
}

type Filter = 'all' | 'review' | 'deployed' | 'unlisted'
const filters: { key: Filter; label: string; listLabel?: string; test: (item: ModelProposalSummary) => boolean }[] = [
  { key: 'all', label: 'All versions', listLabel: 'All models', test: () => true },
  { key: 'review', label: 'New or changed', test: item => item.change === 'new' || item.change === 'changed' },
  { key: 'deployed', label: 'Deployed', listLabel: 'Declared', test: item => item.deploymentStatus === 'observed' },
  { key: 'unlisted', label: 'Not in catalog', listLabel: 'Not on the list', test: item => !item.listed },
]

function VersionFacts({ item }: { item: ModelProposalSummary }) {
  const applied = item.publications.filter(publication => publication.appliedApiRecorded).length
  const pooled = item.pools.some(pool => pool.appliedBackendRecorded && !pool.drained)
  const unconfirmed = item.deploymentStatus === 'unconfirmed'
  return <>
    <td><Fact state={item.listed ? 'yes' : 'gone'}
      detail={item.lifecycleStatus !== GENERALLY_AVAILABLE && item.lifecycleStatus}>
      {item.listed ? 'Listed' : 'Not listed'}</Fact></td>
    <td>{item.deployments.length
      ? <Fact state="yes">{item.deployments.map(deployment => <span key={deployment.name} className={styles.line}
        data-resource-name={deployment.name}>{deployment.name}</span>)}</Fact>
      : <Fact state={unconfirmed ? 'unknown' : 'no'}>{unconfirmed ? 'Not confirmed' : 'Not deployed'}</Fact>}</td>
    <td><Fact state={applied ? 'yes' : unconfirmed ? 'unknown' : 'no'}
      detail={item.pools.length > 0 && `In ${item.pools.length === 1 ? 'pool' : 'pools'} ${item.pools.map(pool => pool.displayName).join(', ')}`}>
      {applied ? `Applied on ${applied} gateway${applied === 1 ? '' : 's'}`
        : unconfirmed ? 'Not confirmed' : item.publications.length ? 'Saved, not applied' : 'Not published'}</Fact></td>
    <td><Fact state={applied || pooled ? 'yes' : unconfirmed ? 'unknown' : 'no'}>
      {applied || pooled ? 'By existing grants' : unconfirmed ? 'Not confirmed' : 'No access'}</Fact></td>
  </>
}

function DraftCell({ item }: { item: ModelProposalSummary }) {
  return <td>{item.contextStatus === 'notSaved' ? <span className={styles.muted}>None</span>
    : <Badge appearance="tint" color={drafts[item.contextStatus].color}>{drafts[item.contextStatus].label}</Badge>}</td>
}

function VersionName({ item, company }: { item: ModelProposalSummary; company: string | null }) {
  if (!company) return <span><strong>{item.model.modelName}</strong>{' '}
    <small>{item.model.modelPublisher ?? item.model.modelFormat} · {item.model.modelVersion}</small></span>
  return <span><strong>{item.displayName ?? item.model.modelName}</strong>{' '}
    {item.displayName && <small>{item.model.modelName}</small>}</span>
}

function Evidence({ proposal }: { proposal: ModelProposalDetail }) {
  const { evidence } = proposal
  return <div className={styles.evidence}>
    <h4>Source and freshness</h4>
    <p>Azure account catalog · {evidence.source.location ?? 'Unknown region'} · {evidence.source.cloud === 'government' ? 'Azure Government' : 'Commercial'}</p>
    <p>Catalog read {formatTimestamp(evidence.catalogObservedAt)}. Deployments read {formatTimestamp(evidence.deploymentsObservedAt)}.</p>
    <p>Gateway access to this endpoint: {
      proposal.runtimeFreshness === 'stale' ? 'the last check is out of date' :
        proposal.runtimeFreshness === 'current' ? `checked ${formatTimestamp(proposal.runtimeCheckedAt)}` :
          'no check recorded for the chosen gateway'
    }. Discovery doesn’t check quota, capacity, or deployment permission.</p>
    <details>
      <summary>Source details</summary>
      <p data-resource-name={evidence.source.accountScope}>{evidence.source.accountScope}</p>
      <p>Azure management API {evidence.source.apiVersion}. Discovery rules {evidence.rulesRevision}.</p>
      {proposal.model.source && <p data-resource-name={proposal.model.source}>Model source: {proposal.model.source}</p>}
      {proposal.model.sourceAccount && <p data-resource-name={proposal.model.sourceAccount}>Model source account: {proposal.model.sourceAccount}</p>}
    </details>
  </div>
}

export function ModelDiscoveryWorkbench({ endpoint, onClose }: { endpoint: ModelEndpoint; onClose: () => void }) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const back = useRef<HTMLButtonElement>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const [openId, setOpenId] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  const lastRequest = useRef<string | null>(null)
  const listKey = ['model-discovery', endpoint.id]
  const list = useQuery({ queryKey: listKey, queryFn: () => api.listModelProposals(endpoint.id) })
  const detail = useQuery({
    queryKey: [...listKey, openId],
    queryFn: () => api.getModelProposal(endpoint.id, openId!),
    enabled: openId !== null,
  })
  useEffect(() => { back.current?.focus() }, [])
  const discover = useMutation({
    mutationFn: () => api.discoverModelChanges(endpoint.id, lastRequest.current ??= crypto.randomUUID()),
    onSuccess: run => { if (run.status !== 'running') lastRequest.current = null },
    onSettled: async () => { await cache.invalidateQueries({ queryKey: listKey }) },
  })
  const latest = list.data?.latestAttempt
  const historical = Boolean(list.data?.lastComplete && !list.data.evidenceCurrent)
  const busy = discover.isPending
  // These providers have a list to read, not an account.
  const bedrock = endpoint.provider === 'awsBedrock'
  const company = bedrock ? 'AWS' : endpointKeyCompany(endpoint)
  const aws = useAwsListRole(endpoint)
  const reads = !company || (bedrock ? aws.reads : endpoint.modelList?.enabled === true)
  // Whether there's a switch to turn on. Without a role, the page says what to do first.
  const canTurnOn = !bedrock || aws.role !== null
  const recorded = list.data?.items ?? []
  const items = company && list.data?.lastComplete ? [...recorded, ...declaredSince(endpoint, recorded)] : recorded
  const columns = company ? 6 : 7
  const shown = items.filter(filters.find(item => item.key === filter)!.test)
  function startDiscovery() {
    if (latest?.status === 'running') { void cache.invalidateQueries({ queryKey: listKey }); return }
    if (latest?.requestId === lastRequest.current) lastRequest.current = null
    discover.mutate()
  }
  return <WorkspaceLeaveGuard dirty={dirty}>{requestLeave => <section className={styles.page} aria-labelledby="model-discovery-title">
    <Button className={styles.back} ref={back} appearance="subtle" icon={<ArrowLeftRegular />}
      onClick={() => requestLeave(onClose)}>Back to model endpoint</Button>
    <header className={styles.header}>
      <div>
        <h2 id="model-discovery-title">Discover model changes</h2>
        <p>{endpoint.name} · {bedrock ? 'AWS Bedrock' : company ? `${company} API` : endpoint.provider === 'azureAiFoundry' ? 'Azure AI Foundry' : endpoint.provider === 'azureOpenAi' ? 'Azure OpenAI' : 'Registered endpoint'}.
          {' '}Discovery and drafts never {company ? 'declare' : 'deploy'}, publish, or give anyone access.</p>
      </div>
      {list.data?.supported && reads && <Button appearance="primary" icon={<ArrowSyncRegular />} aria-busy={busy} disabled={busy}
        onClick={() => requestLeave(startDiscovery)}
      >{busy ? 'Discovering changes…' : latest?.status === 'running' ? 'Check discovery status' : 'Discover changes'}</Button>}
    </header>
    {bedrock ? list.data?.supported && <AwsListSetting endpoint={endpoint} aws={aws} />
      : company && <ModelListSwitch endpoint={endpoint} company={company} />}
    {list.isPending && <Loading label="Loading saved discovery" />}
    {list.isError && <ErrorState error={list.error} />}
    {discover.isError && <ErrorState context="action" title="MOSAIC could not complete discovery" error={discover.error} />}
    {latest && <MessageBar intent={latest.status === 'complete' ? 'info' : 'warning'} layout="multiline">
      <MessageBarBody><MessageBarTitle>{outcomes[latest.status]}</MessageBarTitle>
        {formatTimestamp(latest.startedAt)}. {historical && 'Showing the last complete read. Drafts can’t be saved until discovery completes.'}
        {bedrock && list.data?.lastComplete && `AWS listed ${count(recorded.filter(item => item.listed).length, 'Anthropic model')} and ${
          count(new Set(recorded.flatMap(item => item.listed ? item.profiles ?? [] : [])).size, 'inference profile')} in ${list.data.lastComplete.source.location}. `}
        {company && list.data?.lastComplete && (reads ? notProof(endpoint.provider)
          : `Reading is turned off, so this is the last list MOSAIC read. ${notProof(endpoint.provider)}`)}
        {latest.findings.map(finding => <p key={finding}>{finding}</p>)}
      </MessageBarBody>
    </MessageBar>}
    {list.data && !items.length && (!list.data.supported || reads || canTurnOn) && <EmptyState title={!list.data.supported ? 'Discovery unsupported' :
      !reads ? "MOSAIC doesn't read this endpoint's model list" :
      list.data.lastComplete ? 'No model versions observed' : latest ? 'No complete discovery yet' : 'No discovery recorded'}>
      {!list.data.supported ? list.data.unsupportedReason ?? 'Use an Azure OpenAI or Foundry endpoint registered by resource ID.' :
        !reads ? `Turn it on above to see what ${company} lists beside the models you declared. Until then, declare model IDs on the endpoint.` :
        company ? list.data.lastComplete ? `${company} listed no models, and none are declared.`
          : `Choose Discover changes to read ${company}'s model list. Opening this page only shows MOSAIC's saved records.` :
        list.data.lastComplete ? 'The last complete account read contained no catalog entries or matching deployments.' :
          'Choose Discover changes to read the account catalog and deployments. Opening this view only reads MOSAIC’s saved records.'}
    </EmptyState>}
    {items.length > 0 && <>
      <div className={styles.filters} role="group" aria-label="Filter versions">
        {filters.map(item => <ToggleButton key={item.key} size="small" shape="circular" checked={filter === item.key}
          onClick={() => requestLeave(() => { setFilter(item.key); setOpenId(null) })}>
          {company && item.listLabel ? item.listLabel : item.label} ({items.filter(item.test).length})</ToggleButton>)}
      </div>
      <div className={styles.tableScroll} role="region" aria-label="Discovered model versions" tabIndex={0}>
        <table className={styles.table}>
          <thead><tr>
            {company ? <>
              <th scope="col">Model</th><th scope="col">Change</th><th scope="col">Source</th>
              <th scope="col">{company}&apos;s list</th><th scope="col">Publication</th><th scope="col">Draft</th>
            </> : <>
              <th scope="col">Model version</th><th scope="col">Change</th><th scope="col">Provider catalog</th>
              <th scope="col">Azure deployment</th><th scope="col">Publication</th>
              <th scope="col">Caller access</th><th scope="col">Draft</th>
            </>}
          </tr></thead>
          <tbody>
            {shown.map(item => {
              const open = openId === item.id
              return <Fragment key={item.id}>
                <tr className={open ? styles.openRow : undefined}>
                  <th scope="row">{hasRecord(item) ? <button type="button" className={styles.expander} aria-expanded={open}
                    onClick={() => requestLeave(() => setOpenId(open ? null : item.id))}>
                    {open ? <ChevronDownRegular aria-hidden /> : <ChevronRightRegular aria-hidden />}
                    <VersionName item={item} company={company} />
                  </button> : <VersionName item={item} company={company} />}</th>
                  <td><Badge appearance="tint" color={changeColors[item.change]}>{company ? listChange(item, endpoint.provider) : changes[item.change]}</Badge></td>
                  {!company ? <VersionFacts item={item} /> : hasRecord(item) ? <ListedModelFacts item={item} provider={endpoint.provider} />
                    : <DeclaredSinceFacts />}
                  <DraftCell item={item} />
                </tr>
                {open && <tr className={styles.expandedRow}><td className={styles.expanded} colSpan={columns}><div className={styles.panel} data-workspace-editor>
                  {detail.isPending && <Loading label="Loading exact-version evidence" />}
                  {detail.isError && <ErrorState error={detail.error} />}
                  {detail.data && <>
                    <div>
                      {bedrock && <InferenceProfiles endpoint={endpoint} proposal={detail.data} />}
                      <h3>Onboarding draft</h3>
                      <p>{company
                        ? 'Record what you intend for this model, then save it. Someone still has to declare it, publish it, and grant access.'
                        : 'Record what you intend for this version, then save it. Someone still has to deploy, publish, and grant access.'}</p>
                      <ModelDiscoveryDraft key={item.id} endpoint={endpoint} proposal={detail.data} onDirty={setDirty}
                        onSaved={saved => {
                          cache.setQueryData([...listKey, saved.id], saved)
                          void cache.invalidateQueries({ queryKey: listKey, exact: true })
                        }} />
                    </div>
                    {bedrock ? <AwsEvidence proposal={detail.data} /> : company ? <ListEvidence proposal={detail.data} company={company} /> : <Evidence proposal={detail.data} />}
                  </>}
                </div></td></tr>}
              </Fragment>
            })}
            {!shown.length && <tr><td colSpan={columns} className={styles.muted}>No {company ? 'models' : 'versions'} match this filter.</td></tr>}
          </tbody>
        </table>
      </div>
    </>}
  </section>}</WorkspaceLeaveGuard>
}
