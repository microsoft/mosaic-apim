import { Button, Checkbox, Field, Input, MessageBar, MessageBarBody, Select } from '@fluentui/react-components'
import { CheckmarkCircleRegular, EditRegular } from '@fluentui/react-icons'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useMosaicApi } from '../api'
import { useEnvironmentCatalog } from '../environments'
import { formatTimestamp } from '../publication-state'
import type { CostCenter, Gateway, ModelEndpoint, ModelProposalContext, ModelProposalDetail } from '../types'
import { ErrorState, Loading } from './AsyncState'
import styles from './ModelDiscoveryWorkbench.module.css'

const SEARCH_FROM = 8

function sameContext(left: ModelProposalContext, right: ModelProposalContext): boolean {
  return left.environment === right.environment && left.gatewayId === right.gatewayId
    && left.allCostCenters === right.allCostCenters
    && left.costCenterIds.length === right.costCenterIds.length
    && left.costCenterIds.every(id => right.costCenterIds.includes(id))
}

/** A model can serve several cost centers, one, or none: publishing it needs none. */
function CostCenterChoices({ centers, context, disabled, onChange }: {
  centers: CostCenter[]
  context: ModelProposalContext
  disabled: boolean
  onChange: (change: Pick<ModelProposalContext, 'allCostCenters' | 'costCenterIds'>) => void
}) {
  const [search, setSearch] = useState('')
  const ordered = [...centers].sort((left, right) =>
    Number(right.builtIn) - Number(left.builtIn) || left.name.localeCompare(right.name))
  const missing = context.costCenterIds.filter(id => !centers.some(center => center.id === id))
  const query = search.trim().toLowerCase()
  const shown = ordered.filter(center => `${center.name} ${center.code}`.toLowerCase().includes(query))
  const chosen = (id: string) => context.allCostCenters || context.costCenterIds.includes(id)
  const toggle = (id: string, checked: boolean) => {
    // Clearing one box while all are chosen keeps every other one.
    const current = context.allCostCenters ? centers.map(center => center.id) : context.costCenterIds
    onChange({ allCostCenters: false, costCenterIds: checked ? [...current, id] : current.filter(item => item !== id) })
  }
  return <fieldset className={styles.centers} disabled={disabled}>
    <legend>Cost centers to give access</legend>
    <p>Optional. Publishing a model needs no cost center, and one model can serve several.</p>
    <Checkbox label="All cost centers, including ones added later" disabled={disabled}
      checked={context.allCostCenters ? true : context.costCenterIds.length ? 'mixed' : false}
      onChange={(_, data) => onChange({ allCostCenters: data.checked === true, costCenterIds: [] })} />
    {centers.length > SEARCH_FROM && <Input value={search} placeholder="Find a cost center" aria-label="Find a cost center"
      onChange={(_, data) => setSearch(data.value)} />}
    <div className={styles.centerList}>
      {shown.map(center => <Checkbox key={center.id} disabled={disabled} checked={chosen(center.id)}
        label={center.builtIn ? `${center.name} (built in)` : center.name}
        onChange={(_, data) => toggle(center.id, data.checked === true)} />)}
      {missing.map(id => <Checkbox key={id} checked disabled={disabled} label="Cost center no longer available"
        onChange={() => toggle(id, false)} />)}
      {!shown.length && <p>No cost center matches.</p>}
    </div>
  </fieldset>
}

function DraftForm({ endpoint, proposal, gateways, centers, environments, onDirty, onSaved }: {
  endpoint: ModelEndpoint
  proposal: ModelProposalDetail
  gateways: Gateway[]
  centers: CostCenter[]
  environments: { key: string; displayName: string }[]
  onDirty: (dirty: boolean) => void
  onSaved: (proposal: ModelProposalDetail) => void
}) {
  const api = useMosaicApi()
  const start = (item: ModelProposalDetail): ModelProposalContext => item.savedContext?.context ?? {
    environment: null, gatewayId: null, allCostCenters: false,
    costCenterIds: centers.filter(center => center.builtIn).map(center => center.id),
  }
  // The evidence and revision being reviewed stay put while there are edits, even if a refetch
  // brings newer ones: saving must refer to what the administrator saw.
  const [review, setReview] = useState(proposal)
  const [context, setContext] = useState(() => start(proposal))
  const dirty = !sameContext(context, start(review))
  const moved = review.evidence.id !== proposal.evidence.id || review.contextRevision !== proposal.contextRevision
  if (review !== proposal && !dirty) {
    setReview(proposal)
    setContext(start(proposal))
  }
  const save = useMutation({
    mutationFn: () => api.saveModelProposalContext(endpoint.id, review.id, {
      ...context, evidenceRunId: review.evidence.id, evidenceDigest: review.evidenceDigest,
      expectedRevision: review.contextRevision,
    }),
    onSuccess: saved => {
      setReview(saved)
      setContext(start(saved))
      onSaved(saved)
    },
  })
  useEffect(() => { onDirty(dirty || save.isPending) }, [dirty, save.isPending, onDirty])
  useEffect(() => () => onDirty(false), [onDirty])

  const saved = review.savedContext
  const stale = review.contextStatus === 'outOfDate'
  const environmentName = (key?: string | null) => environments.find(item => item.key === key)?.displayName ?? 'Unclassified'
  const gateway = gateways.find(item => item.id === context.gatewayId)
  const mismatch = Boolean(gateway && context.environment && gateway.environment !== context.environment)
  const choices = gateways.filter(item => (item.azureCloud ?? 'commercial') === (endpoint.azureCloud ?? 'commercial')
    && (!context.environment || item.environment === context.environment || item.id === context.gatewayId))
  const locked = save.isPending || !proposal.evidenceCurrent
  const canSave = !locked && !mismatch && !(dirty && moved) && (dirty || !saved || stale)
  return <div className={styles.draft}>
    <div className={styles.draftFields}>
      <Field label="Environment">
        <Select value={context.environment ?? ''} disabled={locked}
          onChange={event => setContext(current => ({ ...current, environment: event.target.value || null }))}>
          <option value="">Not decided</option>
          {context.environment && !environments.some(item => item.key === context.environment) &&
            <option value={context.environment}>Previous choice unavailable</option>}
          {environments.map(item => <option key={item.key} value={item.key}>{item.displayName}</option>)}
        </Select>
      </Field>
      <Field label="Gateway to publish on" validationState={mismatch ? 'error' : 'none'}
        validationMessage={mismatch ? `This gateway is ${environmentName(gateway?.environment)}. Choose a ${environmentName(context.environment)} gateway.` : undefined}>
        <Select value={context.gatewayId ?? ''} disabled={locked}
          onChange={event => setContext(current => ({ ...current, gatewayId: event.target.value || null }))}>
          <option value="">Not decided</option>
          {context.gatewayId && !gateway && <option value={context.gatewayId}>Previous choice unavailable</option>}
          {choices.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </Select>
      </Field>
    </div>
    <CostCenterChoices centers={centers} context={context} disabled={locked}
      onChange={change => setContext(current => ({ ...current, ...change }))} />
    {!dirty && review.contextNotes.map(note => <p key={note}>{note}</p>)}
    {!proposal.evidenceCurrent && <p role="status">This evidence is out of date. Choose Discover changes, then save.</p>}
    {dirty && moved && <MessageBar intent="warning"><MessageBarBody>
      This version was read again, or someone else saved its draft, while you were editing.{' '}
      <Button size="small" onClick={() => setReview(proposal)}>Keep my choices</Button>
    </MessageBarBody></MessageBar>}
    {save.isError && <ErrorState context="action" title="The draft was not saved" error={save.error} />}
    <div className={styles.saveBar} data-unsaved={dirty || !saved || stale || undefined}>
      <span role="status">
        {dirty || !saved || stale ? <EditRegular aria-hidden /> : <CheckmarkCircleRegular aria-hidden />}
        {save.isPending ? 'Saving…' : dirty ? 'You have unsaved changes' : !saved ? 'Not saved yet'
          : stale ? 'Saved earlier. Something changed since, so check it and save again'
            : `Saved ${formatTimestamp(saved.updatedAt)}`}
      </span>
      <span className={styles.saveActions}>
        {dirty && <Button disabled={save.isPending} onClick={() => setContext(start(review))}>Discard changes</Button>}
        <Button appearance="primary" disabled={!canSave} onClick={() => save.mutate()}>
          {save.isPending ? 'Saving…' : canSave || !saved || dirty ? 'Save draft' : 'Draft saved'}
        </Button>
      </span>
    </div>
  </div>
}

/** What an administrator intends for one exact version. Saving it changes nothing outside MOSAIC. */
export function ModelDiscoveryDraft(props: {
  endpoint: ModelEndpoint
  proposal: ModelProposalDetail
  onDirty: (dirty: boolean) => void
  onSaved: (proposal: ModelProposalDetail) => void
}) {
  const api = useMosaicApi()
  const catalog = useEnvironmentCatalog()
  const gateways = useQuery({ queryKey: ['gateways'], queryFn: api.listGateways })
  const centers = useQuery({ queryKey: ['cost-centers'], queryFn: api.listCostCenters })
  const error = catalog.error ?? gateways.error ?? centers.error
  if (error) return <ErrorState error={error} />
  if (!catalog.data || !gateways.data || !centers.data) return <Loading label="Loading draft choices" />
  return <DraftForm {...props} gateways={gateways.data} centers={centers.data} environments={catalog.data.environments} />
}
