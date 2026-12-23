import {
  Button,
  Card,
  MessageBar,
  MessageBarActions,
  MessageBarBody,
  MessageBarTitle,
  Switch,
  Text,
  Title3,
  useRestoreFocusTarget,
} from '@fluentui/react-components'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, type Ref, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { PublishNotificationRun } from '../components/NotificationOperationRun'
import { HistoryRegular, HeartPulseRegular, InfoRegular, LayerRegular, ShieldKeyholeRegular } from '@fluentui/react-icons'
import { useMosaicApi } from '../api'
import { poolReviewValues, rememberEdit } from '../change-review'
import { EmptyState, ErrorState, Loading } from '../components/AsyncState'
import { CopyButton } from '../components/CopyButton'
import { CatalogSummaryDetails, CatalogSummaryEditor } from '../components/CatalogSummaryEditor'
import { EnvironmentBadge } from '../components/EnvironmentBadge'
import { ModelAccessRecovery } from '../components/ModelAccessRecovery'
import { PageHeader } from '../components/PageHeader'
import { PlaceTags } from '../components/PlaceTags'
import { SectionLayout, usePageSection } from '../components/SectionLayout'
import { PolicyFacetItem } from '../components/PolicyFacets'
import { PoolAccessCard } from '../components/PoolAccessCard'
import {
  PoolCapacityBadgeView,
  PoolMemberAccessBadges,
  PoolReadinessBadge,
  PoolRunStatusBadge,
  PoolStatusBadge,
  UnappliedChangesBadge,
} from '../components/PoolBadges'
import { PoolEditorDialog } from '../components/PoolEditorDialog'
import { PoolHealthCard } from '../components/PoolHealthCard'
import { PoolPlanDialog } from '../components/PoolPlanDialog'
import type { PoolPlanMode } from '../components/PoolPlanDialog'
import { PoolTypeDiagram } from '../components/PoolTypeDiagram'
import { RemovalDialog } from '../components/RemovalDialog'
import { RowActions } from '../components/RowActions'
import { useWorkbenchLocation } from '../components/useWorkbenchLocation'
import { useEnvironmentCatalog } from '../environments'
import { CAPACITY_TYPE_LABELS, PROCESSING_SCOPE_LABELS, plural } from '../labels'
import {
  BREAKER_PRESET_DESCRIPTIONS,
  BREAKER_PRESET_LABELS,
  LINEAR_PRESET_DESCRIPTIONS,
  POOL_TYPE_DESCRIPTIONS,
  POOL_TYPE_LABELS,
  POOL_VISIBILITY_LABELS,
  describeRetries,
  describeSafeguard,
  formatRunDuration,
  keyedRouting,
  keyedTurn,
  memberPositions,
  memberShares,
  newestRunsFirst,
  poolChangeLockReason,
  poolFamilyLabel,
  poolRequestExample,
  poolRunOperation,
  poolWriteBlocker,
  specsWithMemberDrained,
  triesInOrder,
} from '../pools'
import type { PoolLocationState } from '../pools'
import { formatTimestamp, isUnpublished, lastAppliedLabel } from '../publication-state'
import type {
  EnvironmentCatalogView,
  ModelPool,
  ModelPoolDetail,
  ModelPoolType,
  PoolModel,
  PoolMemberView,
  PoolModelView,
  PublishRun,
} from '../types'
import styles from './PoolDetailPage.module.css'

const POOL_DETAIL_MUTATION_KEY = ['pool-detail'] as const

/** How many runs the history shows. Older runs stay in the audit log. */
const RUN_HISTORY_LIMIT = 10

interface DrainChange {
  pool: ModelPool
  model: PoolModelView
  member: PoolMemberView
  drained: boolean
}

function memberLabel(member: PoolMemberView): string {
  return `${member.deploymentName} on ${member.endpointName ?? member.modelEndpointId}`
}

/** What a saved drain does, and when the gateway catches up with it. */
function drainNotice({ member, drained }: DrainChange, published: boolean): string {
  const subject = memberLabel(member)
  if (!published) {
    return drained
      ? `${subject} is drained. It takes effect when you publish the pool.`
      : `${subject} is back in the pool. It takes effect when you publish the pool.`
  }
  return drained
    ? `${subject} is drained in the saved pool. The gateway keeps sending it requests until you review and apply a plan.`
    : `${subject} is back in the saved pool. The gateway sends it requests once you review and apply a plan.`
}

function shareLabel(poolType: ModelPoolType, member: PoolMemberView, share: number | null): string {
  if (share == null) return 'No requests'
  if (poolType === 'preferential' && (member.priority ?? 1) > 1) return `${share}% of overflow`
  return `${share}% of requests`
}

function capacityDetail(member: PoolMemberView): string {
  const parts: string[] = []
  if (member.skuName) parts.push(member.skuCapacity != null ? `${member.skuName} ${member.skuCapacity}` : member.skuName)
  if (member.processingScope !== 'unknown') parts.push(PROCESSING_SCOPE_LABELS[member.processingScope])
  return parts.join(' · ')
}

function MemberRow({
  poolType,
  member,
  position,
  share,
  turn,
  catalog,
  drainDisabled,
  onDrain,
}: {
  poolType: ModelPoolType
  member: PoolMemberView
  position: string
  share: number | null
  /** When a breaker or preferential pool tries a member it reaches with an API key, which has no weight. */
  turn: string | null
  catalog?: EnvironmentCatalogView
  drainDisabled: boolean
  onDrain: (drained: boolean) => void
}) {
  const detail = capacityDetail(member)
  const verdict = member.environmentVerdict
  return (
    <tr className={member.drained ? styles.drainedRow : undefined}>
      {poolType !== 'breaker' && <td>{position}</td>}
      <td>
        <div className={styles.cellStack}>
          <Text weight="semibold">{member.deploymentName}</Text>
          <Text size={200} className={styles.muted}>
            {member.endpointName ?? member.modelEndpointId}
            {member.modelVersion ? ` · version ${member.modelVersion}` : ''}
          </Text>
          <PoolMemberAccessBadges
            apiKey={member.apiKey}
            declared={member.declared}
            provider={member.provider}
          />
        </div>
      </td>
      <td>
        <div className={styles.cellStack}>
          <Text>{member.region ?? 'Region unknown'}</Text>
          <EnvironmentBadge azureCloud={member.azureCloud ?? 'commercial'} environment={member.environment ?? null} catalog={catalog} size="small" />
        </div>
      </td>
      <td>
        <div className={styles.cellStack}>
          <Text>{CAPACITY_TYPE_LABELS[member.capacityType]}</Text>
          {detail && <Text size={200} className={styles.muted}>{detail}</Text>}
        </div>
      </td>
      {!triesInOrder(poolType) && (
        <td>
          <div className={styles.cellStack}>
            <Text>{turn == null ? member.weight : '—'}</Text>
            <Text size={200} className={styles.muted}>{turn ?? shareLabel(poolType, member, share)}</Text>
          </div>
        </td>
      )}
      <td>
        <div className={styles.cellStack}>
          <PoolReadinessBadge readiness={member.readiness} />
          {member.readinessMessage && <Text size={200}>{member.readinessMessage}</Text>}
          {verdict && verdict.level !== 'allowed' && <Text size={200}>{verdict.reason}</Text>}
        </div>
      </td>
      <td>
        <Switch
          checked={member.drained}
          disabled={drainDisabled}
          aria-label={`Drain ${memberLabel(member)}`}
          onChange={(_, data) => onDrain(data.checked)}
        />
      </td>
    </tr>
  )
}

function PoolModelCard({
  poolId,
  poolType,
  model,
  catalog,
  drainDisabled,
  onDrain,
  onEditSummary,
  summaryEditRef,
}: {
  poolId: string
  poolType: ModelPoolType
  model: PoolModelView
  catalog?: EnvironmentCatalogView
  drainDisabled: boolean
  onDrain: (member: PoolMemberView, drained: boolean) => void
  onEditSummary: () => void
  summaryEditRef?: Ref<HTMLButtonElement>
}) {
  const shares = memberShares(poolType, model.members)
  const positions = memberPositions(poolType, model.members)
  const active = model.members.filter((member) => !member.drained).length
  // A breaker or preferential pool tries each active member it reaches with an API key once, after
  // its backend pool's attempts, or in order when every active member has a key.
  const keyed = model.members.filter((member) => member.apiKey && !member.drained).length
  const afterBackendPool = model.members.some((member) => !member.apiKey && !member.drained)
  const turn = (member: PoolMemberView) =>
    !triesInOrder(poolType) && member.apiKey
      ? keyedTurn(member.drained ? null : member.order, keyed, afterBackendPool)
      : null
  const headingId = `pool-model-${model.id}`
  const chain = poolType === 'fallback' ? (model.tierModels ?? []) : []
  const tierName = (tier: number) => chain.find((item) => item.tier === tier)?.modelName ?? `Tier ${tier}`
  return (
    <Card className={styles.card} aria-labelledby={headingId}>
      <div className={styles.modelHeader}>
        <div className={styles.modelHeading}>
          <Title3 as="h3" id={headingId}>{model.displayName}</Title3>
          <Text size={200}>
            Callers send <span className={styles.code}>{model.publicName}</span>
            {chain.length > 1
              ? ` · ${chain.map((item) => item.modelName).join(' → ')}`
              : `${model.modelName && model.modelName !== model.publicName ? ` · ${model.modelName}` : ''}${
                  model.expectedVersion ? ` · version ${model.expectedVersion}` : ''
                }`}
          </Text>
          {chain.length > 1 && (
            <Text size={200} className={styles.muted}>
              Falls back tier by tier. Each response’s <span className={styles.code}>x-mosaic-served-model</span> header
              names the model that answered.
            </Text>
          )}
          <Text size={200} className={styles.muted}>
            {active} of {plural(model.members.length, 'deployment')} active
            {model.listed ? '' : ' · Hidden from the portal catalog'}
          </Text>
          <Text size={200}>
            Tags: <PlaceTags place={{ resource: { kind: 'poolModel', id: model.id, scopeId: poolId } }} />
          </Text>
        </div>
        <div className={styles.modelBadges}>
          <PoolCapacityBadgeView capacity={model.capacity} />
        </div>
      </div>
      <CatalogSummaryDetails displayName={model.displayName} summary={model.summary}
        disabled={drainDisabled} onEdit={onEditSummary} editRef={summaryEditRef} />
      <div className="table-scroll">
        <table aria-label={`Deployments serving ${model.displayName}`}>
          <thead>
            <tr>
              {triesInOrder(poolType) && <th>Order</th>}
              {poolType === 'preferential' && <th>Priority</th>}
              <th>Deployment</th>
              <th>Region</th>
              <th>Capacity</th>
              {!triesInOrder(poolType) && <th>Weight</th>}
              <th>Readiness</th>
              <th>Drained</th>
            </tr>
          </thead>
          <tbody>
            {model.members.map((member, index) => {
              const tier = member.tier ?? 1
              const firstOfTier =
                chain.length > 1 && (index === 0 || (model.members[index - 1].tier ?? 1) !== tier)
              return (
                <Fragment key={`${member.modelEndpointId}::${member.deploymentName}`}>
                  {firstOfTier && (
                    <tr className={styles.tierRow}>
                      <th scope="rowgroup" colSpan={7}>
                        Tier {tier} · {tierName(tier)}
                        {tier === 1 ? ' · tried first' : ' · when the tiers before it can’t answer'}
                      </th>
                    </tr>
                  )}
                  <MemberRow
                    poolType={poolType}
                    member={member}
                    position={positions[index]}
                    share={shares[index]}
                    turn={turn(member)}
                    catalog={catalog}
                    drainDisabled={drainDisabled}
                    onDrain={(drained) => onDrain(member, drained)}
                  />
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function ConnectionCard({ detail, published }: { detail: ModelPoolDetail; published: boolean }) {
  const { pool } = detail
  const model = detail.models.find((candidate) => candidate.listed) ?? detail.models[0]
  const example = detail.baseUrl && model ? poolRequestExample(pool.apiShape, detail.baseUrl, model.publicName) : null
  return (
    <Card className={styles.card} aria-labelledby="pool-connection-heading">
      <div className={styles.sectionHeading}>
        <Title3 as="h2" id="pool-connection-heading">How callers connect</Title3>
        <Text size={200} className={styles.muted}>
          Callers see one API and the pool’s model names. They never see the deployments behind them.
        </Text>
      </div>
      {detail.baseUrl ? (
        <div className={styles.urlRow}>
          <Text weight="semibold">Base URL</Text>
          <span className={styles.code}>{detail.baseUrl}</span>
          <CopyButton value={detail.baseUrl} label="base URL" />
        </div>
      ) : (
        <Text>
          MOSAIC hasn’t read the gateway’s URL yet. Sync the gateway, and the pool’s base URL appears here.
        </Text>
      )}
      {!published && (
        <Text>The pool isn’t published, so the gateway doesn’t serve it yet. Publish it to give callers this URL.</Text>
      )}
      {example && model && (
        <div className={styles.example}>
          <Text weight="semibold">Calling {model.displayName}</Text>
          <pre className={styles.request}>
            {`${example.method} ${example.url}`}
            {example.body ? `\n\n${example.body}` : ''}
          </pre>
          <Text size={200}>{example.note}</Text>
        </div>
      )}
      {governedConnectionText(pool) ?? (
        <Text size={200}>
          Callers use the pool’s subscription, <span className={styles.code}>{pool.subscriptionName}</span>, on the{' '}
          <span className={styles.code}>{pool.productName}</span> product. Copy its key from the Azure portal and send it
          in the Ocp-Apim-Subscription-Key header. To give each caller their own access instead, turn on governed access.
        </Text>
      )}
    </Card>
  )
}

/** How callers sign in once a plan has applied governed access, or null while they share the pool's key. */
function governedConnectionText(pool: ModelPool) {
  const settings = pool.appliedAccess?.settings
  if (!settings) return null
  const methods = [
    settings.keysEnabled && 'the key from their grant in the Ocp-Apim-Subscription-Key header',
    settings.entraEnabled && 'a Microsoft Entra token in the Authorization header',
  ].filter(Boolean)
  return (
    <Text size={200}>
      {methods.length
        ? `Each caller uses their own grant: ${methods.join(', or ')}. People find their models, keys, and examples in the portal.`
        : 'Both sign-in methods are off, so the gateway refuses every call.'}
    </Text>
  )
}

function RunHistory({ runs }: { runs: PublishRun[] }) {
  const shown = newestRunsFirst(runs).slice(0, RUN_HISTORY_LIMIT)
  if (shown.length === 0) {
    return <Text>No runs yet. Publishing the pool records a run here.</Text>
  }
  return (
    <div className="table-scroll">
      <table aria-label="Pool runs">
        <thead>
          <tr>
            <th>Started</th>
            <th>Operation</th>
            <th>Status</th>
            <th>Duration</th>
            <th>Changes</th>
            <th>Errors</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((run) => {
            const changes = run.steps.filter((step) => step.action !== 'noChange').length
            return (
              <tr key={run.id}>
                <td>{formatTimestamp(run.startedAt)}</td>
                <td>{poolRunOperation(run) === 'unpublish' ? 'Unpublish' : 'Publish'}</td>
                <td>
                  <PoolRunStatusBadge status={run.status} />
                </td>
                <td>{formatRunDuration(run.durationMs)}</td>
                <td>{changes ? plural(changes, 'change') : 'No changes'}</td>
                <td>
                  {run.errors.length ? (
                    <div className={styles.cellStack}>
                      {run.errors.map((error, index) => (
                        <Text key={index} size={200}>{error}</Text>
                      ))}
                    </div>
                  ) : (
                    '—'
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

const poolDetailSections = [
  { value: 'overview', label: 'Overview', icon: <InfoRegular /> },
  { value: 'models', label: 'Models and deployments', icon: <LayerRegular /> },
  { value: 'access', label: 'Access and connection', icon: <ShieldKeyholeRegular /> },
  { value: 'health', label: 'Health', icon: <HeartPulseRegular /> },
  { value: 'plans', label: 'Policy and runs', icon: <HistoryRegular />, description: 'Reviewing a plan does not apply it. Unpublishing removes MOSAIC-owned gateway resources; removing a record only changes MOSAIC.' },
]

function PoolDetail({ poolId, embedded = false, onSummarySaved }: {
  poolId: string; embedded?: boolean; onSummarySaved?: () => void
}) {
  const pendingOperations = useIsMutating({ mutationKey: POOL_DETAIL_MUTATION_KEY })
  const [section] = usePageSection(poolDetailSections, 'overview', embedded ? 'poolTab' : 'tab')
  const [params, setParams] = useSearchParams()
  const workbench = useWorkbenchLocation({ section: embedded ? 'pools' : 'pool-detail' })
  const summaryWorkspace = useWorkbenchLocation({
    section: `pool-catalog:${poolId}`, selectedParameter: 'summaryModel',
    modeParameter: 'summaryMode', scopeParameter: 'summaryWorkbench',
  })
  const summaryFocus = useRef(new Map<string, HTMLButtonElement>())
  const [summaryTarget, setSummaryTarget] = useState<PoolModel | null>(null)
  function closeSummary() {
    summaryWorkspace.close()
  }
  function selectSection(value: string) {
    setParams((current) => {
      const next = new URLSearchParams(current)
      next.set(embedded ? 'poolTab' : 'tab', value)
      return next
    })
  }
  const api = useMosaicApi()
  const navigate = useNavigate()
  const location = useLocation()
  const returnState = location.state as (PoolLocationState & { poolReturnTo?: string }) | null
  const returnTo = returnState?.poolReturnTo
  const listUrl = returnTo === '/pools' || returnTo?.startsWith('/pools?')
    ? returnTo : `/pools?selected=${encodeURIComponent(poolId)}`
  const queryClient = useQueryClient()
  const catalog = useEnvironmentCatalog()
  const restoreFocus = useRestoreFocusTarget()
  // A pool the list just saved with "Save and review plan" opens its plan once it loads.
  const planMode: PoolPlanMode | null = workbench.mode === 'review'
    ? params.get('planAction') === 'unpublish' ? 'unpublish' : 'publish'
    : (location.state as PoolLocationState | null)?.openPlan ? 'publish' : null
  function setPlanMode(mode: PoolPlanMode | null) {
    setParams((current) => {
      const next = new URLSearchParams(current)
      if (mode) {
        next.set('mode', 'review')
        next.delete('workbench')
        next.set('selected', poolId)
        next.set('planAction', mode)
      } else {
        next.delete('mode')
        next.delete('planAction')
      }
      return next
    }, { replace: mode === null, preventScrollReset: true })
  }
  const editing = workbench.mode === 'edit'
  const [removing, setRemoving] = useState(false)
  const [notice, setNotice] = useState('')

  useEffect(() => {
    if ((location.state as PoolLocationState | null)?.openPlan) {
      const next = new URLSearchParams(location.search)
      next.set('mode', 'review')
      next.delete('workbench')
      next.set('selected', poolId)
      navigate({ pathname: location.pathname, search: `?${next}` }, {
        replace: true, state: { ...(location.state as PoolLocationState), openPlan: false }, preventScrollReset: true,
      })
    }
  }, [embedded, poolId, location.pathname, location.search, location.state, navigate])

  const detail = useQuery({
    queryKey: ['model-pools', 'detail', poolId],
    queryFn: () => api.getModelPoolDetail(poolId),
    refetchInterval: (query) => (query.state.data?.pool.status === 'applying' ? 5000 : false),
  })
  const applying = detail.data?.pool.status === 'applying'
  const runs = useQuery({
    queryKey: ['model-pools', 'runs', poolId],
    queryFn: () => api.listModelPoolRuns(poolId),
    refetchInterval: applying ? 5000 : false,
  })
  const gateways = useQuery({ queryKey: ['gateways'], queryFn: () => api.listGateways() })
  const summaryDetailReady = Boolean(detail.data)

  useEffect(() => {
    const modelId = summaryWorkspace.selectedId
    if (summaryWorkspace.mode !== null || section !== 'models' || !modelId || !summaryDetailReady) return
    const frame = requestAnimationFrame(() => summaryFocus.current.get(modelId)?.focus())
    return () => cancelAnimationFrame(frame)
  }, [summaryWorkspace.mode, summaryWorkspace.selectedId, section, summaryDetailReady])
  useEffect(() => {
    if (summaryWorkspace.mode !== 'edit') setSummaryTarget(null)
    else if (summaryTarget?.id !== summaryWorkspace.selectedId) {
      const target = detail.data?.pool.models.find((model) => model.id === summaryWorkspace.selectedId)
      if (target) setSummaryTarget(target)
    }
  }, [summaryWorkspace.mode, summaryWorkspace.selectedId, detail.data, summaryTarget])

  const drain = useMutation({
    mutationKey: POOL_DETAIL_MUTATION_KEY,
    mutationFn: (change: DrainChange) =>
      api.updateModelPool(poolId, {
        models: specsWithMemberDrained(
          change.pool,
          change.model.id,
          change.member.modelEndpointId,
          change.member.deploymentName,
          change.drained,
        ),
      }),
    onMutate: () => setNotice(''),
    onSuccess: async (saved, change) => {
      const keyedEndpointIds = new Set(detail.data?.models.flatMap((model) =>
        model.members.filter((member) => member.apiKey).map((member) => member.modelEndpointId)))
      rememberEdit(saved.id, poolReviewValues(change.pool, keyedEndpointIds), poolReviewValues(saved, keyedEndpointIds))
      setNotice(drainNotice(change, saved.resources.some((resource) => resource.createdByMosaic)))
      await queryClient.invalidateQueries({ queryKey: ['model-pools'] })
    },
  })

  const remove = useMutation({
    mutationKey: POOL_DETAIL_MUTATION_KEY,
    mutationFn: () => api.deleteModelPool(poolId),
    onSuccess: () => {
      if (embedded) workbench.close(null)
      else {
        const next = new URLSearchParams(listUrl.split('?')[1])
        next.delete('selected')
        next.delete('mode')
        next.delete('workbench')
        navigate({ pathname: '/pools', search: `?${next}` }, { replace: true })
      }
      queryClient.removeQueries({ queryKey: ['model-pools', 'detail', poolId] })
      queryClient.removeQueries({ queryKey: ['model-pools', 'runs', poolId] })
      queryClient.removeQueries({ queryKey: ['model-pools', 'health', poolId] })
      void queryClient.invalidateQueries({ queryKey: ['model-pools'] })
    },
  })

  const backLink = !embedded && (
    <Link className={styles.backLink} to={listUrl}>
      ← Back to pools
    </Link>
  )

  if (detail.isPending) {
    return (
      <div className={styles.page}>
        {backLink}
        <Loading label="Loading pool" />
      </div>
    )
  }
  if (detail.isError && !detail.data) {
    return (
      <div className={styles.page}>
        {backLink}
        {embedded && workbench.mode && <Button onClick={() => workbench.close()}>Back to pools</Button>}
        <ErrorState error={detail.error} title="Unable to load the pool" />
      </div>
    )
  }

  const { pool } = detail.data
  const gateway = gateways.data?.find((candidate) => candidate.id === pool.gatewayId)
  const published = pool.resources.some((resource) => resource.createdByMosaic)
  const writeBlocker = poolWriteBlocker(gateway)
  const { problems, warnings } = detail.data
  const unknownAccess = pool.accessState === 'unknown'
  const lockReason = poolChangeLockReason(pool)
  const changesLocked = Boolean(lockReason)
  const planBlocked = changesLocked || problems.length > 0 || Boolean(writeBlocker)
  const lastRun = runs.data?.find((run) => run.id === pool.lastRunId)
  const interrupted = lastRun?.status === 'interrupted' ? lastRun : null
  const family = pool.models.length ? poolFamilyLabel(pool.vendor, pool.apiShape) : 'No models yet'
  const preset = BREAKER_PRESET_LABELS[pool.breakerPreset]
  const presetDescription =
    pool.poolType === 'linear'
      ? LINEAR_PRESET_DESCRIPTIONS[pool.breakerPreset]
      : BREAKER_PRESET_DESCRIPTIONS[pool.breakerPreset]
  const activeMembers = detail.data.models.reduce(
    (count, model) => count + model.members.filter((member) => !member.drained).length,
    0,
  )

  if (summaryWorkspace.mode === 'edit') {
    const model = summaryTarget?.id === summaryWorkspace.selectedId ? summaryTarget :
      pool.models.find((item) => item.id === summaryWorkspace.selectedId)
    if (!model) return <div className={styles.page}>
      <Button onClick={closeSummary}>Back to models</Button>
      <EmptyState title="Catalog entry unavailable">This model is no longer available in this pool. Return to the model list and refresh it before editing.</EmptyState>
    </div>
    const listed = model.listed && pool.visibility === 'listed' && Boolean(pool.governedAccess)
    const servesModel = Boolean(pool.appliedModelIds?.includes(model.id)) &&
      pool.models.some((item) => item.id === model.id) &&
      pool.resources.some((resource) => resource.kind === 'api' &&
        resource.name === pool.apiName && resource.createdByMosaic)
    return <>
      {detail.isError && <ErrorState error={detail.error} title="Unable to refresh pool details" />}
      <CatalogSummaryEditor key={`${pool.id}:${model.id}`}
        displayName={model.displayName} summary={model.summary}
        context={<EnvironmentBadge azureCloud={pool.azureCloud ?? 'commercial'}
          environment={detail.data.gatewayEnvironment ?? null} catalog={catalog.data} />}
        visibilityLabel={listed ? 'Listed' : 'Hidden'}
        availabilityNote={!listed || !servesModel
          ? 'This offering is hidden while it is unlisted or this model is not published through its pool. Saving a summary does not publish it.'
          : undefined}
        mutationKey={POOL_DETAIL_MUTATION_KEY}
        onSave={async (summary) => {
          const saved = await api.updatePoolModelCatalog(pool.id, model.id, { summary })
          queryClient.setQueryData<ModelPoolDetail>(['model-pools', 'detail', pool.id], (current) => current && ({
            ...current, pool: saved, models: current.models.map((view) => {
              const stored = saved.models.find((item) => item.id === view.id)
              return stored ? { ...view, summary: stored.summary } : view
            }),
          }))
          void queryClient.invalidateQueries({ queryKey: ['model-pools'] })
        }}
        onClose={closeSummary} onSaved={() => {
          closeSummary()
          if (onSummarySaved) onSummarySaved()
          else setNotice('Catalog summary saved.')
        }}
      />
    </>
  }

  if (editing && changesLocked) return <div className={styles.page}>
    <Button onClick={() => workbench.close()}>Back to pool</Button>
    <MessageBar intent="warning"><MessageBarBody><MessageBarTitle>Pool changes are locked</MessageBarTitle>
      {lockReason}
    </MessageBarBody></MessageBar>
    {(unknownAccess || interrupted) && <ModelAccessRecovery
      publicationId={pool.id} runId={interrupted?.id ?? pool.lastRunId} target="pool" />}
  </div>
  if (editing) return <PoolEditorDialog pool={pool} onClose={() => workbench.close()}
    onSaved={(_saved, review) => { if (review) setPlanMode('publish'); else workbench.close(pool.id) }} />
  if (planMode) return <PoolPlanDialog pool={pool} mode={planMode} locked={changesLocked}
    interruptedRunId={interrupted?.id} onClose={() => setPlanMode(null)} />

  return (
    <div className={styles.page}>
      {backLink}
      <PageHeader
        title={pool.displayName}
        description={pool.description || `${family} · ${POOL_TYPE_LABELS[pool.poolType]} routing`}
        actions={
          <div className={styles.headerActions}>
            <PoolStatusBadge pool={pool} />
            {detail.data.unappliedChanges && <UnappliedChangesBadge />}
            <EnvironmentBadge azureCloud={detail.data.pool.azureCloud ?? 'commercial'} environment={detail.data.gatewayEnvironment ?? null} catalog={catalog.data} />
            <RowActions
              label={`More actions for ${pool.displayName}`}
              primary={<Button appearance="primary" title="Preview changes. Nothing changes until you select Apply plan."
                disabled={planBlocked} onClick={() => setPlanMode('publish')} {...restoreFocus}>
              {published ? 'Review changes' : 'Review publish plan'}
              </Button>}
              actions={[{
                label: 'Edit',
                disabled: changesLocked,
                onClick: () => workbench.open('edit', pool.id),
              }]}
            />
            {embedded && <Link className={styles.backLink} to={`/pools/${pool.id}`}
              state={{ poolReturnTo: `${location.pathname}${location.search}` }}>Open full detail</Link>}
          </div>
        }
      />

      <div className={styles.messages}>
        {detail.isError && <ErrorState error={detail.error} title="Unable to refresh pool details" />}
        {(unknownAccess || interrupted) && (
          <>
            <MessageBar intent="warning">
              <MessageBarBody>
                <MessageBarTitle>{interrupted
                  ? 'The last run was interrupted. The gateway’s state is unknown.'
                  : 'The gateway’s access state is unknown.'}</MessageBarTitle>
                Some changes may have reached API Management. Reconcile the run before you change the pool again.
              </MessageBarBody>
            </MessageBar>
            <ModelAccessRecovery publicationId={pool.id} runId={interrupted?.id ?? pool.lastRunId} target="pool" />
          </>
        )}
        {applying && !interrupted && !unknownAccess && (
          <MessageBar intent="info">
            <MessageBarBody>
              <MessageBarTitle>Applying a plan</MessageBarTitle>
              MOSAIC is changing this pool in API Management. This page refreshes when the run finishes.
            </MessageBarBody>
          </MessageBar>
        )}
        {writeBlocker && (
          <MessageBar intent="warning">
            <MessageBarBody>
              <MessageBarTitle>MOSAIC can’t change this pool in API Management</MessageBarTitle>
              {writeBlocker}
            </MessageBarBody>
          </MessageBar>
        )}
        {problems.length > 0 && (
          <MessageBar intent="error">
            <MessageBarBody>
              <MessageBarTitle>{published ? 'Fix these before you apply changes' : 'Fix these before you publish'}</MessageBarTitle>
              <ul className={styles.findings}>
                {problems.map((problem) => (
                  <li key={problem}>{problem}</li>
                ))}
              </ul>
            </MessageBarBody>
          </MessageBar>
        )}
        {detail.data.unappliedChanges && (
          <MessageBar intent="info">
            <MessageBarBody>
              <MessageBarTitle>{unknownAccess
                ? 'Saved changes are not confirmed active'
                : 'Saved changes aren’t running yet'}</MessageBarTitle>
              {unknownAccess
                ? 'Saved changes are not confirmed active. Recover the interrupted run before reviewing another plan.'
                : 'The gateway still runs the pool as it was last applied. Review a plan to apply your changes.'}
            </MessageBarBody>
            <MessageBarActions>
              <Button size="small" disabled={planBlocked} onClick={() => setPlanMode('publish')} {...restoreFocus}>
                Review changes
              </Button>
            </MessageBarActions>
          </MessageBar>
        )}
        {warnings.length > 0 && (
          <MessageBar intent="warning">
            <MessageBarBody>
              <MessageBarTitle>{published ? 'Worth checking' : 'Before you publish'}</MessageBarTitle>
              <ul className={styles.findings}>
                {warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            </MessageBarBody>
          </MessageBar>
        )}
        {pool.lastError && (pool.status === 'failed' || pool.status === 'rolledBack') && (
          <MessageBar intent="error">
            <MessageBarBody>
              <MessageBarTitle>
                {pool.status === 'failed' ? 'The last run failed' : 'The last run was rolled back'}
              </MessageBarTitle>
              {pool.lastError}
            </MessageBarBody>
          </MessageBar>
        )}
        {drain.isError && <ErrorState error={drain.error} title="MOSAIC didn’t save the change" />}
        <div role="status">
          {notice && (
            <MessageBar intent="success">
              <MessageBarBody>{notice}</MessageBarBody>
            </MessageBar>
          )}
        </div>
      </div>

      {pendingOperations > 0 && <Text role="status">Finish the current operation before changing sections.</Text>}
      <SectionLayout label="Pool" sections={poolDetailSections} active={section} orientation={embedded ? 'horizontal' : 'vertical'}
        onSelect={(value) => { if (!pendingOperations) selectSection(value) }}>
      {section === 'overview' && <div className={styles.overview}>
        <Card className={styles.card} aria-labelledby="pool-routing-heading">
          <Title3 as="h2" id="pool-routing-heading">Routing</Title3>
          <div className={styles.routingType}>
            <PoolTypeDiagram type={pool.poolType} className={styles.diagram} />
            <div>
              <Text block weight="semibold">{POOL_TYPE_LABELS[pool.poolType]}</Text>
              <Text block size={200}>{POOL_TYPE_DESCRIPTIONS[pool.poolType]}</Text>
            </div>
          </div>
          <dl className={styles.summaryList}>
            <dt>When a deployment fails</dt>
            <dd>
              {preset}. {presetDescription}
            </dd>
            <dt>Retries</dt>
            <dd>{describeRetries(pool.poolType, pool.maxRetries, keyedRouting(detail.data.models))}</dd>
            <dt>Safeguard</dt>
            <dd>{describeSafeguard(pool.safeguard)}</dd>
          </dl>
        </Card>
        <Card className={styles.card} aria-labelledby="pool-gateway-heading">
          <Title3 as="h2" id="pool-gateway-heading">In API Management</Title3>
          <dl className={styles.summaryList}>
            <dt>Gateway</dt>
            <dd>
              <Link to={`/gateways/${pool.gatewayId}`}>{detail.data.gatewayName ?? pool.gatewayId}</Link>
            </dd>
            <dt>Serves</dt>
            <dd>{family}</dd>
            <dt>API</dt>
            <dd>
              <span className={styles.code}>{pool.apiName}</span> at{' '}
              <span className={styles.code}>/{pool.apiPath}</span>
            </dd>
            <dt>Product</dt>
            <dd className={styles.code}>{pool.productName}</dd>
            <dt>Subscription</dt>
            <dd>
              <span className={styles.code}>{pool.subscriptionName}</span>
              {pool.appliedAccess
                ? ', suspended by governed access'
                : pool.governedAccess
                  ? ', suspended when a plan applies governed access'
                  : ''}
            </dd>
            <dt>Portal</dt>
            <dd>
              {POOL_VISIBILITY_LABELS[pool.visibility]}.{' '}
              {pool.showCapacity ? 'Users see each model’s capacity.' : 'Users don’t see capacity.'}
            </dd>
            <dt>Last applied</dt>
            <dd>{lastAppliedLabel(pool)}</dd>
          </dl>
        </Card>
      </div>}

      {section === 'models' && <section className={styles.section} aria-labelledby="pool-models-heading">
        <div className={styles.sectionHeading}>
          <Title3 as="h2" id="pool-models-heading">Models</Title3>
          <Text size={200} className={styles.muted}>
            {plural(detail.data.models.length, 'model')}, served by {plural(activeMembers, 'active deployment')}.
            Draining a deployment saves the change; the gateway follows once you apply a plan.
          </Text>
        </div>
        {detail.data.models.length === 0 ? (
          <EmptyState title="No models yet">
            Edit the pool to add models. Each model gathers deployments of the same model, on any endpoint this
            gateway can reach, behind the one name callers send.
          </EmptyState>
        ) : (
          detail.data.models.map((model) => (
            <PoolModelCard
              poolId={pool.id}
              key={model.id}
              poolType={pool.poolType}
              model={model}
              catalog={catalog.data}
              drainDisabled={changesLocked || drain.isPending}
              onDrain={(member, drained) => drain.mutate({ pool, model, member, drained })}
              onEditSummary={() => {
                const target = pool.models.find((item) => item.id === model.id)
                if (target) setSummaryTarget(target)
                summaryWorkspace.open('edit', model.id)
              }}
              summaryEditRef={(button) => {
                if (button) summaryFocus.current.set(model.id, button)
                else summaryFocus.current.delete(model.id)
              }}
            />
          ))
        )}
      </section>}

      {section === 'health' && (detail.data.models.length > 0
        ? <PoolHealthCard poolId={pool.id} models={detail.data.models} />
        : <EmptyState title="No models to monitor">Add models to the pool before checking deployment health.</EmptyState>)}

      {section === 'access' && <>
      <PoolAccessCard
        key={JSON.stringify(pool.governedAccess ?? null)}
        pool={pool}
        onSaved={setNotice}
      />

      <ConnectionCard detail={detail.data} published={published} />
      </>}

      {section === 'plans' && <>
      <PublishNotificationRun publicationId={pool.id} target="pool" />
      {detail.data.facets.length > 0 && (
        <Card className={styles.card} aria-labelledby="pool-policy-heading">
          <div className={styles.sectionHeading}>
            <Title3 as="h2" id="pool-policy-heading">What the policy does</Title3>
            <Text size={200} className={styles.muted}>From the saved pool, as a plan would write it.</Text>
          </div>
          <ul className={styles.facetList}>
            {detail.data.facets.map((facet, index) => (
              <PolicyFacetItem key={`${facet.element}-${index}`} facet={facet} />
            ))}
          </ul>
        </Card>
      )}

      <Card className={styles.card} aria-labelledby="pool-runs-heading">
        <div className={styles.sectionHeading}>
          <Title3 as="h2" id="pool-runs-heading">Run history</Title3>
          <Text size={200} className={styles.muted}>
            Each time MOSAIC published or unpublished the pool, newest first.
          </Text>
        </div>
        {runs.isPending && <Loading label="Loading runs" />}
        {runs.isError && <ErrorState error={runs.error} title="Unable to load runs" />}
        {runs.data && <RunHistory runs={runs.data} />}
      </Card>
      <div className={styles.lifecycleActions}>
        <RowActions
          label={`More lifecycle actions for ${pool.displayName}`}
          primary={published ? <Button appearance="secondary" disabled={changesLocked || Boolean(writeBlocker)}
            onClick={() => setPlanMode('unpublish')} {...restoreFocus}>Unpublish</Button>
            : <Button appearance="subtle" disabled={changesLocked || published}
              onClick={() => setRemoving(true)} {...restoreFocus}>Remove MOSAIC record</Button>}
          destructiveActions={published ? [{
            label: 'Remove MOSAIC record',
            disabled: changesLocked || published,
            onClick: () => setRemoving(true),
          }] : []}
        />
        <Text size={200}>Unpublish first if the pool still owns gateway resources. Record removal never changes API Management.</Text>
      </div>
      </>}
      </SectionLayout>

      <RemovalDialog
        open={removing}
        title={`Remove ${pool.displayName}?`}
        confirmLabel="Remove pool"
        refusalTitle="MOSAIC didn’t remove this pool"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() => remove.mutate()}
        onCancel={() => {
          setRemoving(false)
          remove.reset()
        }}
      >
        {isUnpublished(pool)
          ? 'The pool was unpublished, so nothing changes in API Management.'
          : 'The pool was never published, so nothing changes in API Management.'}{' '}
        MOSAIC forgets its models and routing, and records the removal in the audit log.
      </RemovalDialog>
    </div>
  )
}

/** One pool: its models and the deployments behind them, how it routes, and how callers reach it. */
export function PoolDetailPage({ poolId: selectedPoolId, embedded = false, onSummarySaved }: {
  poolId?: string; embedded?: boolean; onSummarySaved?: () => void
} = {}) {
  const { poolId: routePoolId = '' } = useParams()
  const poolId = selectedPoolId ?? routePoolId
  // Keyed so moving between pools starts each with fresh state.
  return <PoolDetail key={poolId} poolId={poolId} embedded={embedded} onSummarySaved={onSummarySaved} />
}
