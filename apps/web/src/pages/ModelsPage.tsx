import {
  AnnounceProvider,
  Badge,
  Button,
  Card,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Radio,
  RadioGroup,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Tab,
  TabList,
  Text,
  Title3,
  Tooltip,
  useAnnounce,
  useRestoreFocusTarget,
} from '@fluentui/react-components'
import { AddRegular, ArrowDownloadRegular, ArrowUploadRegular, ServerRegular, SparkleRegular } from '@fluentui/react-icons'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { environmentLabel, lookupCompatibility, useEnvironmentCatalog } from '../environments'
import { EmptyState, ErrorState, Loading } from '../components/AsyncState'
import { EnvironmentBadge } from '../components/EnvironmentBadge'
import { AzureConnectionPicker, type ConnectionSelection } from '../components/AzureConnectionPicker'
import { BEDROCK_FIPS_REASON, isBedrockFipsHost, isGovernmentBedrock } from '../bedrock-cloud'
import { BedrockNotice, LeavesGovernmentNotice } from '../components/BedrockGateways'
import { GatewayChoice, ProviderLeavesGovernmentNotice } from '../components/GatewayChoice'
import { EnvironmentPicker } from '../components/EnvironmentPicker'
import { ImportFromGatewayDialog } from '../components/ImportFromGatewayDialog'
import { AnthropicEndpointFields, UsProcessingControl } from '../components/AnthropicEndpoint'
import { AnthropicSignInSection } from '../components/AnthropicSignIn'
import { OpenAiEndpointFields } from '../components/OpenAiEndpoint'
import { OpenAiSignInSection } from '../components/OpenAiSignIn'
import type { KeySource } from '../components/ProviderFields'
import { BedrockKeyBadge, BedrockKeyCard } from '../components/BedrockKeyCard'
import { DeclarationFields, DeclaredDeploymentsCard, StoredKeyActions } from '../components/KeyEndpoint'
import { DeploymentPoolsCell, EndpointPoolsCard } from '../components/EndpointPools'
import { poolsByDeployment, useEndpointPools } from '../endpoint-pools'
import { GuidedRelease, GuidedReleaseProgress } from '../components/GuidedRelease'
import { ApprovedServerPanel, SelfHostedModelFields } from '../components/SelfHostedModels'
import {
  blankSelfHostedDraft, protectionSummary, selfHostedRegistration, SERVER_LABELS, type SelfHostedDraft,
} from '../self-hosted-model'
import {
  BoundaryNotice, ExternalEndpointGuidance, ExternalEndpointReadiness, VertexEndpointFields,
} from '../components/ExternalEndpointFields'
import {
  blankDeclaration,
  awaitsGatewayProof,
  initialVertex,
  isBedrockHost,
  isExternalModelProvider,
  keyedProvider,
  secretField,
  toDeclarations,
  isKeylessAnthropic,
  isKeylessOpenAi,
  signsInWithoutKey,
  ticksGateways,
  usesBackendKey,
  usesDeclaredModels,
  type DeclarationDraft,
} from '../key-endpoint'
import {
  blankAnthropicDraft,
  isAnthropicHost,
  signInProblems,
  toFederation,
  type AnthropicDraft,
} from '../anthropic'
import { gatewaysIn } from '../covered-gateways'
import { blankOpenAiDraft, isOpenAiHost, toOpenAiFederation, type OpenAiDraft } from '../openai'
import { endpointKeyCompany, keyCheckCompany, keyCheckResult, keyHandling } from '../provider-key-check'
import { PublishModelDialog } from '../components/PublishModelDialog'
import { PageHeader } from '../components/PageHeader'
import { PlaceTags } from '../components/PlaceTags'
import { SectionLayout, usePageSection } from '../components/SectionLayout'
import { RemovalDialog } from '../components/RemovalDialog'
import { RowActions } from '../components/RowActions'
import { EndpointNotificationRun, PublishNotificationRun } from '../components/NotificationOperationRun'
import { ResourceWorkbench } from '../components/ResourceWorkbench'
import { useWorkbenchLocation } from '../components/useWorkbenchLocation'
import { WorkspaceDialog } from '../components/WorkspaceDialog'
import { ModelEndpointEditor, ModelEndpointEnvironmentEditor } from '../components/ModelEndpointEditor'
import { DeployModelWorkspace } from '../components/DeployModelWorkspace'
import { ModelDiscoveryWorkbench } from '../components/ModelDiscoveryWorkbench'
import { NewModels } from '../components/NewModels'
import { DeploymentIdentity, DeploymentReadiness } from '../components/DeploymentReadiness'
import { completeWorkspaceNavigation } from '../components/WorkspaceLeaveGuard'
import { UnpublishDialog } from '../components/UnpublishDialog'
import { CatalogSummaryDetails, CatalogSummaryEditor } from '../components/CatalogSummaryEditor'
import { useFocusAwareAnnounce } from '../components/useFocusAwareAnnounce'
import { AI_KIND_LABELS, CAPACITY_TYPE_LABELS, PROCESSING_SCOPE_LABELS } from '../labels'
import {
  PUBLICATION_STATUS_LABELS,
  formatTimestamp,
  holdsApi,
  isUnpublished,
  lastAppliedLabel,
  publicationStatusLabel,
} from '../publication-state'
import { CAN_INVOKE, checkFreshness, describeScope, environmentRuntimeVerdict, findingSummary, recordedRuntimeVerdict, runtimeVerdict } from '../runtime-access'
import type {
  CatalogVisibility,
  EndpointAccess,
  EndpointDetailEvidence,
  Gateway,
  GatewayRuntimeAccess,
  EnvironmentCompatibilityCell,
  ModelEndpoint,
  ModelApi,
  ModelEndpointCapabilities,
  ModelEndpointSuggestion,
  ModelEndpointStatus,
  ModelProvider,
  Publication,
  PublishPlan,
  PublicationStatus,
  SubscriptionScanStatus,
  VertexConfiguration,
} from '../types'
import styles from './ModelsPage.module.css'

const MODELS_PAGE_MUTATION_KEY = ['models-page'] as const
// Explicit checks announce one outcome; reading their static evidence must not repeat it.
const SNAPSHOT_ANNOUNCEMENT = { announce: () => {} }

const statusLabels: Record<ModelEndpointStatus, string> = {
  pending: 'Not checked',
  connected: 'Connected',
  degraded: 'Partial data',
  unauthorized: 'Access needed',
  unreachable: 'Unreachable',
}

const statusClasses: Record<ModelEndpointStatus, string> = {
  pending: styles.pendingBadge,
  connected: styles.connectedBadge,
  degraded: styles.degradedBadge,
  unauthorized: styles.attentionBadge,
  unreachable: styles.attentionBadge,
}

const providerLabels: Record<ModelProvider, string> = {
  azureOpenAi: 'Azure OpenAI',
  azureAiFoundry: 'Azure AI Foundry',
  openAiCompatible: 'OpenAI compatible',
  awsBedrock: 'AWS Bedrock',
  googleVertex: 'Google Vertex AI',
  anthropic: 'Anthropic API',
  openAi: 'OpenAI API',
}

function providerLabel(provider: string): string {
  return Object.hasOwn(providerLabels, provider) ? providerLabels[provider as ModelProvider] : provider
}

function endpointProviderLabel(endpoint: ModelEndpoint): string {
  return endpoint.selfHosted ? `${SERVER_LABELS[endpoint.selfHosted.server]}, self-hosted` : providerLabels[endpoint.provider]
}

function supportsModelDeployment(endpoint: ModelEndpoint): boolean {
  return Boolean(endpoint.azureResourceId && endpoint.authMode === 'managedIdentity'
    && ['azureOpenAi', 'azureAiFoundry'].includes(endpoint.provider))
}

// A scan with nothing to read is explained. One that was never configured has nothing to say.
const scanVisibilityTitles: Partial<Record<SubscriptionScanStatus, string>> = {
  noVisibleSubscriptions: "MOSAIC can't see any subscriptions",
  listFailed: "MOSAIC couldn't list subscriptions",
}

const REGISTRATION_REFUSED = "MOSAIC didn't register this endpoint"

// Registering by resource ID is the default. The key path is the explicit alternative for a
// resource MOSAIC's managed identity can't reach, such as one in another Microsoft Entra tenant.
// AWS Bedrock is reached with a Bedrock API key the same way, and served only through model pools.
// A self-hosted server is on the customer's own network, so it's registered with the one gateway
// approved to call it.
type RegistrationMode = 'azure' | 'key' | 'bedrock' | 'compatible' | 'vertex' | 'anthropic' | 'openai'
  | 'selfHosted'

const BEDROCK_HOSTS =
  'https://bedrock-runtime.<region>.amazonaws.com or https://bedrock-mantle.<region>.api.aws'


function PublicationStatusBadge({ publication }: { publication: Publication }) {
  const { status } = publication
  const attention = status === 'failed' || status === 'rolledBack'
  const active = status === 'applying' || status === 'planned'
  const unpublished = status === 'draft' && isUnpublished(publication)
  return (
    <Badge
      appearance="tint"
      className={
        attention
          ? styles.statusAttention
          : active
            ? styles.statusSyncing
            : unpublished
              ? styles.statusStopped
              : styles.statusReady
      }
    >
      {publicationStatusLabel(publication)}
    </Badge>
  )
}

function ModelSummaryWorkspace({
  record, gateway, hidden, onClose, onSaved,
}: {
  record: ModelApi
  gateway?: Gateway
  hidden?: boolean
  onClose: () => void
  onSaved: () => void
}) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const catalog = useEnvironmentCatalog()
  return <CatalogSummaryEditor
    displayName={record.displayName} summary={record.summary}
    context={gateway ? <EnvironmentBadge azureCloud={gateway.azureCloud ?? 'commercial'}
      environment={gateway.environment} catalog={catalog.data} /> :
      <Text size={200}>Gateway context unavailable</Text>}
    visibilityLabel={record.visibility === 'catalog' ? 'Discoverable' : 'Entitled users only'}
    availabilityNote={hidden ? "Hidden from the portal catalog while it isn't published." : undefined}
    mutationKey={MODELS_PAGE_MUTATION_KEY}
    onSave={async (summary) => {
      const saved = await api.updateModelApiCatalog(record.id, { summary })
      queryClient.setQueryData<ModelApi[]>(['model-apis'], (current) =>
        current?.map((item) => item.id === saved.id ? saved : item))
      void queryClient.invalidateQueries({ queryKey: ['model-apis'] })
    }}
    onClose={onClose} onSaved={onSaved}
  />
}

function PublishedModels({ onMessage, onPublish }: { onMessage: (message: string) => void; onPublish: () => void }) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const restoreFocus = useRestoreFocusTarget()
  const focusFallback = useRef<HTMLElement>(null)
  const workspace = useWorkbenchLocation({ section: 'published' })
  const catalog = useEnvironmentCatalog()
  const [removing, setRemoving] = useState<Publication | null>(null)
  const [unpublishing, setUnpublishing] = useState<Publication | null>(null)
  const [review, setReview] = useState<{ publication: Publication; plan: PublishPlan } | null>(null)
  const previousReviewMode = useRef(workspace.mode)
  const summaryFocus = useRef<HTMLButtonElement>(null)
  const [summaryTarget, setSummaryTarget] = useState<{ publication: Publication; record: ModelApi } | null>(null)

  useEffect(() => {
    const exitedReview = previousReviewMode.current === 'review' && workspace.mode !== 'review'
    previousReviewMode.current = workspace.mode
    if (exitedReview) setReview(null)
  }, [workspace.mode])

  const publications = useQuery({
    queryKey: ['publications'],
    queryFn: () => api.listPublications(),
  })
  const gateways = useQuery({
    queryKey: ['gateways'],
    queryFn: () => api.listGateways(),
  })
  const modelApis = useQuery({
    queryKey: ['model-apis'], queryFn: () => api.listModelApis(),
    enabled: Boolean(workspace.selectedId) && Boolean(publications.data?.length),
  })
  function modelApiFor(publication: Publication) {
    return modelApis.data?.find((record) => record.id === publication.modelApiId) ??
      modelApis.data?.find((record) => record.publicationId === publication.id)
  }
  function closeSummary() {
    workspace.close()
    requestAnimationFrame(() => summaryFocus.current?.focus())
  }
  const linkCatalog = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: (id: string) => api.linkPublicationModelApi(id),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['model-apis'] })
      await queryClient.invalidateQueries({ queryKey: ['publications'] })
      onMessage('Linked the catalog entry. Nothing changed in API Management.')
    },
  })

  const gatewaysById = useMemo(() => {
    const map = new Map<string, Gateway>()
    for (const gateway of gateways.data ?? []) map.set(gateway.id, gateway)
    return map
  }, [gateways.data])
  const initializedSelection = useRef(false)
  useEffect(() => {
    if (!publications.isSuccess || initializedSelection.current) return
    initializedSelection.current = true
    if (!workspace.selectedId && !workspace.mode && publications.data[0]) workspace.close(publications.data[0].id)
  }, [publications.isSuccess, publications.data, workspace])
  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: ['publications'] })
    await queryClient.invalidateQueries({ queryKey: ['publishable-models'] })
    await queryClient.invalidateQueries({ queryKey: ['entitlements'] })
    await queryClient.invalidateQueries({ queryKey: ['model-apis'] })
    await queryClient.invalidateQueries({ queryKey: ['entitlement-connection'] })
  }

  // Review opens a fresh plan in the workspace; only Apply plan applies it. Unpublish works
  // the same way: its dialog plans the unpublish, and only its confirm button runs that plan.
  const reviewPlan = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: async (publication: Publication) => ({
      publication,
      plan: await api.createPublishPlan(publication.id),
    }),
    onSuccess: ({ publication, plan }) => {
      setReview({ publication, plan })
      workspace.open('review', publication.id)
      void queryClient.invalidateQueries({ queryKey: ['publications'] })
    },
  })
  const remove = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: (publicationId: string) => api.deletePublication(publicationId),
    onSuccess: async () => {
      setRemoving(null)
      await refresh()
      onMessage('Removed the publication record. Nothing changed in API Management.')
    },
    onError: async () => {
      await refresh()
    },
  })

  function confirmRemoval(publication: Publication) {
    remove.reset()
    setRemoving(publication)
  }

  const requestedReview = useRef<string | null>(null)
  useEffect(() => {
    if (workspace.mode !== 'review') { requestedReview.current = null; return }
    const target = publications.data?.find((item) => item.id === workspace.selectedId)
    if (!target || review?.publication.id === target.id || requestedReview.current === target.id) return
    requestedReview.current = target.id
    if (target.status !== 'applying' && target.accessState !== 'applying' && target.accessState !== 'unknown') {
      reviewPlan.mutate(target)
    }
  }, [workspace.mode, workspace.selectedId, publications.data, review, reviewPlan])

  const summaryPublication = publications.data?.find((item) => item.id === workspace.selectedId)
  const summaryRecord = summaryPublication && modelApiFor(summaryPublication)
  useEffect(() => {
    if (workspace.mode !== 'edit') setSummaryTarget(null)
    else if (summaryTarget?.publication.id !== workspace.selectedId && summaryPublication && summaryRecord) {
      setSummaryTarget({ publication: summaryPublication, record: summaryRecord })
    }
  }, [workspace.mode, workspace.selectedId, summaryPublication, summaryRecord, summaryTarget])

  if (workspace.mode === 'edit') {
    const active = summaryTarget?.publication.id === workspace.selectedId ? summaryTarget : null
    const publication = active?.publication ?? summaryPublication
    const record = active?.record ?? summaryRecord
    if (!active && (publications.isPending || (publication && modelApis.isPending))) return <Loading label="Loading catalog summary" />
    if (!publication || !record) return <>
      <Button onClick={closeSummary}>Back to published models</Button>
      {modelApis.isError ? <ErrorState error={modelApis.error} title="Unable to load catalog metadata" /> :
        <EmptyState title="Catalog entry unavailable">Return to the model details to refresh or recover its catalog entry. Nothing has been published or changed.</EmptyState>}
    </>
    return <>
      {modelApis.isError && <ErrorState error={modelApis.error} title="Unable to refresh catalog metadata" />}
      <ModelSummaryWorkspace key={record.id} record={record}
        gateway={gatewaysById.get(publication.gatewayId)} hidden={!holdsApi(publication)}
        onClose={closeSummary} onSaved={() => { closeSummary(); onMessage('Catalog summary saved.') }} />
    </>
  }

  return (
    <>
      {reviewPlan.isError && <ErrorState error={reviewPlan.error} />}
      {publications.isPending && <Loading label="Loading published models" />}
      {publications.isError && <ErrorState error={publications.error} />}
      {modelApis.isError && <div>
        <ErrorState error={modelApis.error} title="Unable to refresh catalog metadata" />
        <Button onClick={() => void modelApis.refetch()}>Retry catalog metadata</Button>
      </div>}
      {!publications.isPending && (!publications.data?.length || workspace.selectedId || initializedSelection.current) && <ResourceWorkbench focusReturnRef={focusFallback} title="Published models"
        description="Publish registered deployments through reviewed plans. Reviewing does not apply changes to API Management."
        actions={<Button appearance="primary" icon={<AddRegular />} onClick={onPublish}>Publish a model</Button>}
        items={publications.data ?? []} getId={(item) => item.id}
        selectedId={workspace.selectedId}
        onSelect={workspace.select} listLabel="Published models" detailLabel="Published model details"
        emptyList={
          <EmptyState title="No models published yet">
            Publish a registered model deployment to create APIM resources through an explicit plan and apply flow.
          </EmptyState>
        }
        renderListItem={(publication) => <div className={styles.resourceRow}
          data-resource-name={publication.displayName}
          data-publication-path={`/${publication.apiPath}`}
          data-publication-gateway={gatewaysById.get(publication.gatewayId)?.name ?? publication.gatewayId}>
          <span className={styles.primaryCell}>{publication.displayName}</span>
          <span className={styles.secondaryCell}>{publication.deploymentName} · {providerLabel(publication.provider)}</span>
          <div className={styles.resourceBadges}><PublicationStatusBadge publication={publication} />
            <EnvironmentBadge azureCloud={gatewaysById.get(publication.gatewayId)?.azureCloud ?? 'commercial'} environment={gatewaysById.get(publication.gatewayId)?.environment ?? null} catalog={catalog.data} /></div>
        </div>}
        renderDetail={(publication) => <div className={styles.selectedDetail}>
          <Title3 as="h3">{publication.displayName}</Title3>
          <PublishNotificationRun publicationId={publication.id} target="model" />
          <div className={styles.inlineActions}><PublicationStatusBadge publication={publication} />
            <Badge appearance="outline">Access: {publication.accessState}</Badge></div>
                      {publication.accessState === 'unknown' && (
                        <Text block size={200}>Runtime unknown — retained apply lock. Use the recovery instructions in Entitlements before retrying.</Text>
                      )}
          <dl className={styles.detailList}>
            <div><dt>Deployment</dt><dd>{publication.deploymentName}</dd></div>
            <div><dt>Provider</dt><dd>{providerLabel(publication.provider)}</dd></div>
            <div><dt>Environment</dt><dd><EnvironmentBadge azureCloud={gatewaysById.get(publication.gatewayId)?.azureCloud ?? 'commercial'} environment={gatewaysById.get(publication.gatewayId)?.environment ?? null} catalog={catalog.data} /></dd></div>
            <div><dt>Gateway</dt><dd>
                      <Link to={`/gateways/${publication.gatewayId}`}>
                        {gatewaysById.get(publication.gatewayId)?.name ?? publication.gatewayId}
                      </Link>
            </dd></div>
            <div><dt>API path</dt><dd>/{publication.apiPath}</dd></div>
            <div><dt>Last applied</dt><dd>{lastAppliedLabel(publication)}</dd></div>
            {publication.modelApiId && <div><dt>Tags</dt><dd><PlaceTags place={{ resource: { kind: 'modelApi', id: publication.modelApiId } }} /></dd></div>}
          </dl>
          {modelApis.isPending ? <Loading label="Loading catalog metadata" /> :
            modelApiFor(publication) ? <CatalogSummaryDetails
              displayName={publication.displayName} summary={modelApiFor(publication)?.summary}
              editRef={summaryFocus} onEdit={() => {
                const record = modelApiFor(publication)
                if (record) setSummaryTarget({ publication, record })
                workspace.open('edit', publication.id)
              }} /> :
              <div className={styles.selectedDetail}>
                <Text>Catalog metadata is unavailable until this publication has a linked model API.</Text>
                <div className={styles.inlineActions}>
                  <Button onClick={() => void modelApis.refetch()}>Refresh catalog entry</Button>
                  {modelApis.isSuccess && publication.status === 'published' && holdsApi(publication) &&
                    publication.accessState !== 'applying' && publication.accessState !== 'unknown' &&
                    <Button disabled={linkCatalog.isPending} onClick={() => linkCatalog.mutate(publication.id)}>Link catalog entry</Button>}
                </div>
                {linkCatalog.isError && <ErrorState error={linkCatalog.error} title="Unable to link the catalog entry" />}
              </div>}
                      <RowActions
                        label={`More actions for ${publication.displayName}`}
                        primary={<Tooltip content="Preview the changes MOSAIC would apply. Nothing changes until you select Apply plan." relationship="description"><Button
                          appearance="secondary"
                          disabled={reviewPlan.isPending || publication.status === 'applying' || publication.accessState === 'applying' || publication.accessState === 'unknown'}
                          onClick={() => reviewPlan.mutate(publication)}
                          {...restoreFocus}
                        >
                          {reviewPlan.isPending && reviewPlan.variables?.id === publication.id ? 'Planning…' : publication.status === 'published' || holdsApi(publication) ? 'Review changes' : 'Review publish plan'}
                        </Button></Tooltip>}
                        destructiveActions={[
                          {
                            label: 'Unpublish',
                            disabled: publication.status === 'applying' || publication.accessState === 'applying' || publication.accessState === 'unknown',
                            onClick: () => setUnpublishing(publication),
                          },
                          {
                            label: 'Remove MOSAIC record',
                            disabled: remove.isPending,
                            onClick: () => confirmRemoval(publication),
                          },
                        ]}
                      />
          <Text>Preview the changes MOSAIC would apply. Nothing changes until you select Apply plan.</Text>
          {publication.lastError && <MessageBar intent="error"><MessageBarBody>{publication.lastError}</MessageBarBody></MessageBar>}
        </div>}
      />}
    <PublishModelDialog
      open={workspace.mode === 'review' && review?.publication.id === workspace.selectedId}
      mutationKey={MODELS_PAGE_MUTATION_KEY}
      initialReview={review}
      onClose={() => workspace.close()}
      onPublished={onMessage}
    />
    <UnpublishDialog
      open={unpublishing !== null}
      target="model"
      mutationKey={MODELS_PAGE_MUTATION_KEY}
      publication={unpublishing}
      onClose={() => setUnpublishing(null)}
      onUnpublished={onMessage}
    />
    <RemovalDialog
      fallbackFocusRef={focusFallback}
      open={removing !== null}
      title={`Remove ${removing?.displayName ?? 'this publication'}?`}
      confirmLabel="Remove publication"
      refusalTitle="MOSAIC didn't remove this publication"
      pending={remove.isPending}
      error={remove.error}
      onConfirm={() => removing && remove.mutate(removing.id)}
      onCancel={() => setRemoving(null)}
    >
      <Text block>
        MOSAIC deletes its record of this publication. Nothing changes in API Management.
      </Text>
      <Text block>
        MOSAIC refuses while the publication still owns resources there. Unpublish it first so
        MOSAIC can remove them.
      </Text>
    </RemovalDialog>
    </>
  )
}

function EndpointStatusBadge({ status }: { status: ModelEndpointStatus }) {
  return (
    <Badge appearance="tint" className={statusClasses[status]}>
      {statusLabels[status]}
    </Badge>
  )
}

function EndpointAccessBadge({ endpoint }: { endpoint: ModelEndpoint }) {
  const freshness = endpoint.runtimeAccess.some(row => checkFreshness(row) === 'stale')
    ? 'stale' : checkFreshness(endpoint.access)
  if (freshness === 'current') return <EndpointStatusBadge status={endpoint.status} />
  return <Badge appearance="tint" color={freshness === 'stale' ? 'warning' : 'informative'} className={freshness === 'stale' ? styles.degradedBadge : styles.pendingBadge}>
    {freshness === 'stale' ? 'Check out of date' : 'Not checked'}
  </Badge>
}

function EndpointFactEvidence({ endpoint, field }: { endpoint: ModelEndpoint; field: 'endpoint' | 'provider' }) {
  const evidence = endpoint.detailEvidence
  const confirmedAt = field === 'endpoint' ? evidence?.endpointConfirmedAt : evidence?.providerConfirmedAt
  const source = field === 'endpoint' ? evidence?.endpointSource : evidence?.providerSource
  const registered = source === 'registeredUrl' || (!endpoint.azureResourceId && field === 'endpoint')
  const confirmed = Boolean(confirmedAt && (source === 'account' || source === 'accountKind'))
  const label = confirmed ? 'Account-confirmed'
    : registered ? 'Registered URL'
      : source === 'urlInference' ? 'Inferred from URL'
        : source === 'registrationHint' ? 'Registered, not account-confirmed'
          : source ? 'Unconfirmed' : 'Confirmation not recorded'
  const explanation = confirmed ? `Last confirmed ${formatTimestamp(confirmedAt)}.`
    : source === 'resourceIdPlaceholder' ? 'Placeholder generated from the resource ID.'
      : source === 'default' ? 'Default label. MOSAIC has not confirmed the account kind.'
        : 'This is not verification of model runtime or API-schema support.'
  return <div className={styles.factEvidence}>
    <Badge appearance="tint" color={confirmed ? 'success' : registered ? 'informative' : 'warning'}>{label}</Badge>
    <Text size={200} className={styles.muted}>{explanation}</Text>
  </div>
}

function CheckEvidence({ access, title, children }: {
  access: EndpointAccess | GatewayRuntimeAccess
  title: string
  children: ReactNode
}) {
  const freshness = checkFreshness(access)
  if (freshness === 'neverChecked') return <AnnounceProvider value={SNAPSHOT_ANNOUNCEMENT}><MessageBar intent="info"><MessageBarBody>
    <MessageBarTitle>No access check recorded for {title}</MessageBarTitle>
    Run Check access to evaluate and record this relationship. No model is called.
  </MessageBarBody></MessageBar></AnnounceProvider>
  const checkedAt = access.checkedAt ? formatTimestamp(access.checkedAt) : 'Time unavailable'
  const stamp = <>Last checked: {checkedAt}. Recorded rules: {access.rulesRevision ?? 'not recorded'}.
    {' '}Current rules: {access.currentRulesRevision ?? 'unavailable'}.</>
  if (freshness === 'stale') return <AnnounceProvider value={SNAPSHOT_ANNOUNCEMENT}><div className={styles.evidence}>
    <MessageBar intent="warning"><MessageBarBody>
      <MessageBarTitle>{title} check out of date</MessageBarTitle>
      {stamp} Run Check access before relying on this result.
    </MessageBarBody></MessageBar>
    <details className={styles.historicalEvidence}>
      <summary>Previous {title} check and role advice — historical, not current</summary>
      <div className={styles.evidence}>{children}</div>
    </details>
  </div></AnnounceProvider>
  return <AnnounceProvider value={SNAPSHOT_ANNOUNCEMENT}><div className={styles.evidence}>
    <Text size={200} className={styles.muted}>{stamp} This is recorded evidence, not a live model call.</Text>
    {children}
  </div></AnnounceProvider>
}

function CommandBlock({ command, historical = false }: { command: string; historical?: boolean }) {
  const [copied, setCopied] = useState(false)

  async function copy() {
    try {
      await navigator.clipboard?.writeText(command)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  return (
    <div className={styles.remediation}>
      <pre className={styles.commandBlock}>{command}</pre>
      <Button appearance="secondary" onClick={() => void copy()}>
        {copied ? 'Copied' : historical ? 'Copy historical command' : 'Copy command'}
      </Button>
    </div>
  )
}

/** What an administrator can do about a subscription scan that cannot see everything. */
function ScanReaderExplanation() {
  return (
    <Text>
      Endpoints can still be registered by pasting a resource ID, and granting{' '}
      <strong>Reader</strong> at subscription scope lets MOSAIC suggest them.
    </Text>
  )
}

/** A role granted to MOSAIC is rarely in effect by the time the page is reloaded. */
function ScanRoleDelayNote() {
  return (
    <Text size={200} className={styles.muted}>
      Azure can take several minutes, and occasionally longer, to apply a new role. If the scan
      still reports this right after the grant, wait a few minutes and refresh this page.
    </Text>
  )
}

function ImportedModelApis({ onRemoved, onImport }: { onRemoved: (message: string) => void; onImport: () => void }) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const workspace = useWorkbenchLocation({ section: 'imported' })
  const summaryFocus = useRef<HTMLButtonElement>(null)
  const [summaryTarget, setSummaryTarget] = useState<ModelApi | null>(null)
  function closeSummary() {
    workspace.close()
    requestAnimationFrame(() => summaryFocus.current?.focus())
  }

  const modelApis = useQuery({
    queryKey: ['model-apis'],
    queryFn: () => api.listModelApis(),
  })
  const gateways = useQuery({
    queryKey: ['gateways'],
    queryFn: () => api.listGateways(),
  })
  // A model API MOSAIC publishes is listed in the portal only while its publication holds its API.
  const publications = useQuery({
    queryKey: ['publications'],
    queryFn: () => api.listPublications(),
  })
  const catalog = useEnvironmentCatalog()
  const initializedSelection = useRef(false)
  useEffect(() => {
    if (!modelApis.isSuccess || initializedSelection.current) return
    initializedSelection.current = true
    if (!workspace.selectedId && !workspace.mode && modelApis.data[0]) workspace.close(modelApis.data[0].id)
  }, [modelApis.isSuccess, modelApis.data, workspace])

  const gatewaysById = useMemo(() => {
    const map = new Map<string, Gateway>()
    for (const gateway of gateways.data ?? []) {
      map.set(gateway.id, gateway)
    }
    return map
  }, [gateways.data])

  function hiddenFromPortal(record: { publicationId?: string | null }): boolean {
    if (!record.publicationId || !publications.isSuccess) return false
    const publication = publications.data.find((item) => item.id === record.publicationId)
    return !publication || !holdsApi(publication)
  }

  const removeMutation = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: (id: string) => api.deleteModelApi(id),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['model-apis'] })
      workspace.select(null)
      onRemoved('Stopped governing that API. Nothing changed in API Management.')
    },
  })

  const visibilityMutation = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: ({ id, visibility }: { id: string; visibility: CatalogVisibility }) =>
      api.updateModelApiCatalog(id, { visibility }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['model-apis'] })
      onRemoved('Updated who can discover this API in the portal catalog.')
    },
  })

  const selectedSummaryRecord = modelApis.data?.find((item) => item.id === workspace.selectedId)
  useEffect(() => {
    if (workspace.mode !== 'edit') setSummaryTarget(null)
    else if (summaryTarget?.id !== workspace.selectedId && selectedSummaryRecord) setSummaryTarget(selectedSummaryRecord)
  }, [workspace.mode, workspace.selectedId, selectedSummaryRecord, summaryTarget])

  if (workspace.mode === 'edit') {
    if (!summaryTarget && modelApis.isPending) return <Loading label="Loading catalog summary" />
    const record = summaryTarget?.id === workspace.selectedId ? summaryTarget : selectedSummaryRecord
    if (!record) return <>
      <Button onClick={closeSummary}>Back to imported model APIs</Button>
      {modelApis.isError ? <ErrorState error={modelApis.error} title="Unable to load catalog metadata" /> :
        <EmptyState title="Catalog entry unavailable">This model API is no longer available. Return to the list and refresh it before editing.</EmptyState>}
    </>
    return <>
      {modelApis.isError && <ErrorState error={modelApis.error} title="Unable to refresh catalog metadata" />}
      <ModelSummaryWorkspace key={record.id} record={record}
        gateway={gatewaysById.get(record.gatewayId)} hidden={hiddenFromPortal(record)}
        onClose={closeSummary} onSaved={() => { closeSummary(); onRemoved('Catalog summary saved.') }} />
    </>
  }

  return (
    <>
      {removeMutation.isError && <ErrorState error={removeMutation.error} />}
      {visibilityMutation.isError && <ErrorState error={visibilityMutation.error} />}
      {modelApis.isPending && <Loading label="Loading imported model APIs..." />}
      {modelApis.isError && <ErrorState error={modelApis.error} />}
      {!modelApis.isPending && (!modelApis.data?.length || workspace.selectedId || initializedSelection.current) && <ResourceWorkbench title="Imported model APIs"
        description="Govern APIs already on a gateway. Importing does not change API Management."
        actions={<Button appearance="primary" icon={<ArrowDownloadRegular />} onClick={onImport}>Import from gateway</Button>}
        items={modelApis.data ?? []} getId={(item) => item.id}
        selectedId={workspace.selectedId} onSelect={workspace.select}
        listLabel="Imported model APIs" detailLabel="Imported model API details"
        emptyList={
          <EmptyState title="No model APIs imported yet">
            Synchronise a gateway, then import the APIs that front your models. MOSAIC pre-selects
            the ones it recognises, and you decide what to adopt.
          </EmptyState>
        }
        renderListItem={(record) => <div className={styles.resourceRow} data-resource-name={record.displayName}>
          <span className={styles.primaryCell}>{record.displayName}</span>
          <span className={styles.secondaryCell}>{AI_KIND_LABELS[record.aiKind] || 'Not recognised'} · {record.operationCount} operations</span>
          <Badge appearance="outline">{environmentLabel(catalog.data, gatewaysById.get(record.gatewayId)?.environment ?? null)}</Badge>
        </div>}
        renderDetail={(record) => <div key={record.id} className={styles.selectedDetail}>
          <Title3 as="h3">{record.displayName}</Title3>
          <Text>{AI_KIND_LABELS[record.aiKind] || 'Not recognised'}</Text>
                        {record.selection === 'manual' && (
                          <Text>Chosen by an administrator</Text>
                        )}
          <dl className={styles.detailList}>
            <div><dt>API path</dt><dd>/{record.path}</dd></div>
            <div><dt>Backend URL</dt><dd>{record.serviceUrl || 'Not reported'}</dd></div>
            <div><dt>Operations</dt><dd>{record.operationCount}</dd></div>
            <div><dt>Subscription required</dt><dd>{record.subscriptionRequired ? 'Yes' : 'No'}</dd></div>
            <div><dt>Protocols</dt><dd>{record.protocols.join(', ') || 'Not reported'}</dd></div>
            <div><dt>Products</dt><dd>{record.productNames.join(', ') || 'None'}</dd></div>
            <div><dt>Imported</dt><dd>{formatTimestamp(record.importedAt)}</dd></div>
            <div><dt>Gateway</dt><dd>
                      <Link to={`/gateways/${record.gatewayId}`}>
                        {gatewaysById.get(record.gatewayId)?.name ?? record.gatewayId}
                      </Link>
            </dd></div>
            <div><dt>Environment</dt><dd>
                      {(() => {
                        const gateway = gatewaysById.get(record.gatewayId)
                        return gateway ? (
                          <Text size={200}>
                            Environment: {environmentLabel(catalog.data, gateway.environment)} (from
                            gateway {gateway.name})
                          </Text>
                        ) : (
                          '—'
                        )
                      })()}
            </dd></div>
          </dl>
          {record.aiSignals.map((signal) => <Text key={signal} size={200}>{signal}</Text>)}
          <CatalogSummaryDetails displayName={record.displayName} summary={record.summary}
            editRef={summaryFocus} onEdit={() => { setSummaryTarget(record); workspace.open('edit', record.id) }} />
          <Field label="Catalog visibility">
                      <Select
                        aria-label={`Catalog visibility for ${record.displayName}`}
                        value={record.visibility}
                        disabled={visibilityMutation.isPending}
                        onChange={(_, data) =>
                          visibilityMutation.mutate({
                            id: record.id,
                            visibility: data.value as CatalogVisibility,
                          })
                        }
                      >
                        <option value="catalog">Discoverable</option>
                        <option value="private">Entitled users only</option>
                      </Select>
                      {hiddenFromPortal(record) && (
                        <Text block size={200} className={styles.muted}>
                          Hidden from the portal catalog while it isn&apos;t published.
                        </Text>
                      )}
          </Field>
                      <Button
                        appearance="subtle"
                        disabled={removeMutation.isPending}
                        onClick={() => removeMutation.mutate(record.id)}
                      >
                        Remove import
                      </Button>
          <Text size={200}>Removing this import stops MOSAIC governance. Nothing changes in API Management.</Text>
        </div>}
      />}
    </>
  )
}

function DeploymentAccessSection({ endpoint }: { endpoint: ModelEndpoint }) {
  const api = useMosaicApi()
  const access = useQuery({
    queryKey: ['model-deployment-access', endpoint.id],
    queryFn: () => api.getModelDeploymentAccess(endpoint.id),
  })

  return <section className={styles.accessSection} aria-label="Deployment readiness">
    <div className={styles.suggestionHeading}>
      <Text weight="semibold">Deployment readiness</Text>
      <Button disabled={access.isFetching} onClick={() => { void access.refetch() }}>Recheck deployment permissions</Button>
    </div>
    <DeploymentIdentity endpoint={endpoint} />
    {access.isPending && <Loading label="Checking deployment permissions and quota access" />}
    {access.isError && <ErrorState title="MOSAIC could not check deployment permissions" error={access.error} />}
    {access.isSuccess && <DeploymentReadiness endpoint={endpoint} access={access.data} />}
    {access.isSuccess && (!access.data.canDeploy || access.data.quotaStatus !== 'read') &&
      <Text size={200} className={styles.muted}>You can browse the model catalogue while deployment is blocked.</Text>}
  </section>
}

// MOSAIC's management checks do not establish that the gateway can call existing models.
function AccessPanel({
  endpoint,
  onMessage,
}: {
  endpoint: ModelEndpoint
  onMessage: (message: string) => void
}) {
  const api = useMosaicApi()
  const { access, runtimeAccess } = endpoint
  const historical = checkFreshness(access) === 'stale'
  const keyed = usesBackendKey(endpoint)
  const bedrock = endpoint.provider === 'awsBedrock'
  const keptByMosaic = keyed && endpoint.keyStoredByMosaic === true
  const governmentBedrock = isGovernmentBedrock(endpoint)
  // Only a provider outside Azure is reached with a key from Azure Government.
  const governmentKey = keyed && endpoint.azureCloud === 'government'
  const company = endpointKeyCompany(endpoint)
  const keyCheck = company ? keyCheckResult(endpoint, company) : null
  const catalog = useEnvironmentCatalog()
  const gateways = useQuery({ queryKey: ['gateways'], queryFn: () => api.listGateways() })
  const gatewaysById = useMemo(() => {
    const map = new Map<string, Gateway>()
    for (const gateway of gateways.data ?? []) map.set(gateway.id, gateway)
    return map
  }, [gateways.data])
  const compatible = endpoint.compatibleChat === true
  const federated = signsInWithoutKey(endpoint)
  const signsInTo = keyCheckCompany(endpoint.provider) ?? 'Google'
  // MOSAIC never sends these keys to the provider, so a key it read is as far as it can check.
  const providerUnchecked = (bedrock || compatible || governmentKey) && endpoint.status === 'pending' && access.evaluation === 'notEvaluated'
  // A key check MOSAIC couldn't finish is not a denial, so it isn't shown as one.
  const accessIntent = keyCheck ? keyCheck.intent : access.canRead
    ? 'success'
    : providerUnchecked || federated
      ? 'info'
      : keyed && access.evaluation === 'notEvaluated'
        ? 'warning'
        : 'error'
  const accessTitle = keyCheck ? keyCheck.title
    : federated ? `Only the gateway can sign in to ${signsInTo}` : bedrock || compatible || governmentKey
    ? providerUnchecked
      ? governmentKey
        ? "MOSAIC doesn't read keys kept in Azure Government"
        : bedrock ? 'MOSAIC can read the key in Key Vault' : "MOSAIC doesn't check this key with the provider"
      : access.evaluation === 'notEvaluated'
        ? "MOSAIC couldn't read the key"
        : "MOSAIC can't use the key"
    : keyed
      ? access.canRead
        ? 'The endpoint accepts the key'
        : "MOSAIC can't confirm the key"
      : access.canRead
        ? 'MOSAIC can read this endpoint'
        : 'MOSAIC cannot read this endpoint'

  if (endpoint.selfHosted) return <ApprovedServerPanel endpoint={endpoint} />
  const leavesGovernment = governmentBedrock
    ? <LeavesGovernmentNotice url={endpoint.endpoint} />
    : endpoint.azureCloud === 'government' && (keyed || federated)
      ? <ProviderLeavesGovernmentNotice provider={endpoint.provider} url={endpoint.endpoint}
          keyless={ticksGateways(endpoint)} />
      : null
  if (awaitsGatewayProof(endpoint)) return <>{leavesGovernment}<ExternalEndpointReadiness endpoint={endpoint} /></>

  return (
    <>
    {/* Its key can be checked before a gateway may use it, so both answers are shown. */}
    {company && (access.unprovenChecks?.length ?? 0) > 0 && <ExternalEndpointReadiness endpoint={endpoint} />}
    <section className={styles.detailSection}>
      <Title3 as="h3">Access</Title3>
      {gateways.isError && <ErrorState title="MOSAIC could not load gateway context" error={gateways.error} />}

      {supportsModelDeployment(endpoint) && <DeploymentAccessSection endpoint={endpoint} />}
      {leavesGovernment}

      <section className={styles.accessSection}>
        <CheckEvidence access={access} title="MOSAIC access">
        <MessageBar intent={historical ? 'info' : accessIntent} layout="multiline">
          <MessageBarBody>
            <MessageBarTitle>{historical ? `Previous result: ${accessTitle}` : accessTitle}</MessageBarTitle>
            {access.message}
          </MessageBarBody>
        </MessageBar>
        <Text size={200} className={styles.muted}>
          {company ? keyHandling(endpoint, company) : bedrock
            ? keptByMosaic
              ? 'Authentication: Bedrock API key MOSAIC keeps in its own Key Vault. Nobody can ' +
                'read it back from MOSAIC. MOSAIC reads it to follow its expiry, and sends it to AWS ' +
                'only to check it. API Management reads it from Key Vault and sends it to AWS.'
              : governmentBedrock
                ? 'Authentication: Bedrock API key from an Azure Government Key Vault. MOSAIC ' +
                  'checks that the secret exists and never reads it. API Management reads it from ' +
                  'Key Vault and sends it to AWS.'
              : 'Authentication: Bedrock API key from Key Vault. MOSAIC reads it to follow its ' +
                'expiry, never keeps it, and sends it to AWS only when you choose Check key. API ' +
                'Management reads it from Key Vault and sends it to AWS.'
            : governmentKey
              ? 'Authentication: API key from an Azure Government Key Vault. MOSAIC checks that ' +
                'the secret exists and never reads it. API Management reads it from Key Vault ' +
                'and sends it to the registered address.'
            : compatible
              ? 'Authentication: API key from Key Vault. MOSAIC reads it only to confirm it’s ' +
                'there, never keeps it and never sends it to the provider. API Management reads ' +
                'it from Key Vault and sends it to the registered address.'
            : keptByMosaic
              ? 'Authentication: API key MOSAIC keeps in its own Key Vault. Nobody can read it ' +
                'back from MOSAIC. MOSAIC reads it only to check it, and API Management reads it ' +
                'from Key Vault itself.'
              : keyed
                ? 'Authentication: API key from Key Vault. MOSAIC reads the key only to check it ' +
                  'and never keeps it. API Management reads it from Key Vault itself.'
                : federated
                  ? `Authentication: the gateway swaps its Azure identity for a short-lived ${signsInTo} token. No ${signsInTo} key is stored.`
                  : 'This is what lets MOSAIC list the models deployed here. It grants no ability to call them.'}
        </Text>
        {access.remediation && (
          <>
            <Text block>
              {historical ? 'Previous advice: grant' : 'Grant'} the <strong>{access.remediation.roleName}</strong> role to MOSAIC
              {keyed ? ' on the vault' : ' at this scope'}. Someone with permission to assign roles
              must run:
            </Text>
            <CommandBlock command={access.remediation.command} historical={historical} />
            {access.remediation.customRoleDefinition && (
              <Text size={200} className={styles.muted}>
                Reader is the narrowest built-in role that grants this without also granting
                inference or key access. A tighter custom role is possible, but it omits the
                role-assignment read that the gateway check below depends on.
              </Text>
            )}
          </>
        )}
        </CheckEvidence>
        {keptByMosaic && !bedrock && <StoredKeyActions endpoint={endpoint} onReplaced={onMessage} />}
      </section>

      {bedrock && <BedrockKeyCard endpoint={endpoint} onMessage={onMessage} />}

      {endpoint.azureResourceId && <EndpointSettings capabilities={endpoint.capabilities} evidence={endpoint.detailEvidence} />}

      {!federated && <section className={styles.accessSection}>
        <Text weight="semibold">Gateways calling this endpoint</Text>
        <Text size={200} className={styles.muted}>
          {keyed
            ? "At runtime the gateway sends the endpoint's API key, which it reads from Key Vault " +
              'with its own managed identity, so it needs a role on the vault that reads secrets. ' +
              'MOSAIC reports this and never assigns it.'
            : 'At runtime the gateway authenticates as itself, not as MOSAIC, so it needs its own ' +
              'role on this endpoint. MOSAIC reports this and never assigns it.'}
        </Text>
        {runtimeAccess.length === 0 ? (
          <Text size={200}>{gateways.data?.length === 0
            ? 'No gateways are registered yet.'
            : `No gateway access results are recorded. Run ${company ? 'Check key' : 'Check access'} to evaluate the registered gateways.`}</Text>
        ) : (
          runtimeAccess.map((entry) => (
            <RuntimeAccessRow
              key={entry.gatewayId}
              access={entry}
              keyAccess={keyed}
              registeredScope={endpoint.azureResourceId}
              environmentCell={lookupCompatibility(catalog.data, gatewaysById.get(entry.gatewayId)?.environment, endpoint.environment)}
            />
          ))
        )}
      </section>}
    </section>
    </>
  )
}

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`
}

/**
 * What MOSAIC read about the resource itself. Network settings decide whether a gateway can reach
 * the endpoint at all, whatever roles it holds, so they sit beside the gateway verdicts.
 */
function EndpointSettings({ capabilities, evidence }: {
  capabilities: ModelEndpointCapabilities
  evidence?: EndpointDetailEvidence | null
}) {
  const facts: Array<[string, string]> = [
    ['Resource kind', capabilities.kind ?? 'Not confirmed by an account read.'],
  ]
  if (capabilities.publicNetworkAccess) {
    facts.push(['Public network access', capabilities.publicNetworkAccess])
  }
  if (capabilities.networkDefaultAction) {
    const addressRules = plural(capabilities.networkIpRules?.length ?? 0, 'address rule')
    const networkRules = plural(
      capabilities.networkVirtualNetworkRuleCount ?? 0,
      'virtual network rule',
    )
    facts.push([
      'Firewall',
      capabilities.networkDefaultAction.toLowerCase() === 'deny'
        ? `Admits only listed networks (${addressRules}, ${networkRules})`
        : 'Admits all networks',
    ])
  }
  if (capabilities.localAuthDisabled != null) {
    facts.push(['Key authentication', capabilities.localAuthDisabled ? 'Disabled' : 'Enabled'])
  }

  return (
    <section className={styles.accessSection} aria-label="Endpoint settings">
      <Text weight="semibold">Endpoint settings</Text>
      <Text size={200} className={styles.muted}>
        {evidence?.accountReadAt
          ? `Last account read: ${formatTimestamp(evidence.accountReadAt)}. These are last-observed settings.`
          : 'Account-read confirmation was not recorded. These saved settings are not current verification.'}
        {' '}Network settings decide whether a gateway can reach it at all, whatever roles it holds.
      </Text>
      <dl className={styles.settingsList}>
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {capabilities.notes.map((note) => (
        <Text key={note} size={200}>
          {note}
        </Text>
      ))}
    </section>
  )
}

function ScopeName({ scope }: { scope: string }) {
  return <span title={scope}>{describeScope(scope)}</span>
}

function sameScope(left?: string | null, right?: string | null): boolean {
  const normalize = (scope?: string | null) => (scope ?? '').replace(/\/+$/, '').toLowerCase()
  return normalize(left) === normalize(right)
}

function RuntimeAccessRow({
  access,
  keyAccess = false,
  registeredScope,
  environmentCell,
}: {
  access: GatewayRuntimeAccess
  /** The row says whether the gateway can read a key from Key Vault, not call with its identity. */
  keyAccess?: boolean
  registeredScope?: string | null
  environmentCell?: EnvironmentCompatibilityCell
}) {
  const historical = checkFreshness(access) === 'stale'
  const verdict = historical ? recordedRuntimeVerdict(access) : runtimeVerdict(access)
  const verdictLabel = keyAccess
    ? verdict === CAN_INVOKE
      ? 'can read the key'
      : verdict.intent === 'error'
        ? "can't read the key"
        : verdict.label
    : verdict.label
  const environmentVerdict = environmentRuntimeVerdict(environmentCell)
  const grantedRole = access.grantedRoleName ?? access.grantedRoleDefinitionId
  // Findings explain why nothing satisfied the check, so they are noise once something has.
  const findings = grantedRole ? [] : (access.roleFindings ?? [])
  const requiredDataActions = access.requiredDataActions ?? []
  // An access-policy vault is fixed with a policy, which is not a role assignment.
  const accessPolicy = keyAccess && access.remediation?.roleDefinitionId === ''

  return (
    <div className={styles.runtimeRow}>
      <CheckEvidence access={access} title={access.gatewayName}>
      <MessageBar intent={historical ? 'info' : verdict.intent} layout="multiline">
        <MessageBarBody>
          <MessageBarTitle>
            {historical ? 'Previous result — ' : ''}{access.gatewayName}: {verdictLabel}
          </MessageBarTitle>
          {access.message}
        </MessageBarBody>
      </MessageBar>
      {grantedRole && access.assignmentScope ? (
        <Text size={200}>
          {verdict === CAN_INVOKE ? 'Satisfied by' : 'The role requirement is met by'}{' '}
          <strong>{grantedRole}</strong>,{' '}
          {access.inherited ? (
            <>
              inherited from <ScopeName scope={access.assignmentScope} />. It works, but it is
              broader than an assignment made directly on the resource.
            </>
          ) : (
            <>
              assigned directly on <ScopeName scope={access.assignmentScope} />.
            </>
          )}
        </Text>
      ) : (
        access.inherited &&
        access.assignmentScope && (
          <Text size={200} className={styles.muted}>
            Inherited from {access.assignmentScope}. It works, but it is broader than an assignment
            made directly on this endpoint.
          </Text>
        )
      )}
      {registeredScope &&
        access.evaluatedScope &&
        !sameScope(access.evaluatedScope, registeredScope) && (
          <Text size={200} className={styles.muted}>
            Checked at <ScopeName scope={access.evaluatedScope} />, the resource the published API
            calls. A Foundry project&apos;s models are deployed on its parent resource.
          </Text>
        )}
      {findings.length > 0 && (
        <div className={styles.findings}>
          <Text size={200} weight="semibold">
            Role assignments MOSAIC found
          </Text>
          <ul className={styles.findingList}>
            {findings.map((finding, index) => (
              <li key={`${finding.roleDefinitionId ?? 'role'}-${finding.scope}-${index}`}>
                <Text size={200}>{findingSummary(finding)}</Text>
              </li>
            ))}
          </ul>
        </div>
      )}
      {access.remediation && (
        <>
          <Text size={200}>
            {accessPolicy ? (
              <>
                Recommended: add <strong>{access.remediation.roleName}</strong> for the gateway
                on {access.remediation.scope}. Someone with permission to change the vault&apos;s
                access policies must run:
              </>
            ) : (
              <>
                {historical ? 'Previous advice: grant' : 'Recommended: grant'} <strong>{access.remediation.roleName}</strong> on{' '}
                <ScopeName scope={access.remediation.scope} />.{' '}
                {keyAccess
                  ? 'Any role that can read secrets is also accepted.'
                  : 'Any role that grants the data actions the published API needs is also accepted.'}{' '}
                Someone with permission to assign roles must run:
              </>
            )}
          </Text>
          <CommandBlock command={access.remediation.command} historical={historical} />
          {requiredDataActions.length > 0 && !accessPolicy && (
            <details className={styles.dataActions}>
              <summary>
                {keyAccess ? 'Data actions reading the key needs' : 'Data actions the published API needs'}
              </summary>
              <ul className={styles.findingList}>
                {requiredDataActions.map((action) => (
                  <li key={action}>
                    <code>{action}</code>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
      </CheckEvidence>
      <AnnounceProvider value={SNAPSHOT_ANNOUNCEMENT}><MessageBar intent={environmentVerdict.intent} layout="multiline">
        <MessageBarBody>
          <MessageBarTitle>Environment rules: {environmentVerdict.label}</MessageBarTitle>
          {environmentCell?.reason ?? 'MOSAIC has not evaluated the gateway and endpoint environments yet.'}
        </MessageBarBody>
      </MessageBar></AnnounceProvider>
    </div>
  )
}

function ModelEndpoints({ onMessage, onReview }: {
  onMessage: (message: string) => void
  onReview: () => void
}) {
  const { announce } = useAnnounce()
  const checkOutcomeRef = useRef<HTMLDivElement>(null)
  const checkAnnouncement = useFocusAwareAnnounce(checkOutcomeRef)
  const focusFallback = useRef<HTMLElement>(null)
  const api = useMosaicApi()
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const restoreFocus = useRestoreFocusTarget()
  const workspace = useWorkbenchLocation({ section: 'endpoints' })
  const discoveryEndpoint = new URLSearchParams(location.search).get('discoveryEndpoint')
  const dialogOpen = workspace.mode === 'new'
  // Where the last registration came from, so a refusal is shown next to the button that asked.
  const [registerOrigin, setRegisterOrigin] = useState<'dialog' | 'suggestion'>('dialog')
  const [removing, setRemoving] = useState<ModelEndpoint | null>(null)
  const [deploying, setDeploying] = useState<ModelEndpoint | null>(null)
  const [deployAfterRegistration, setDeployAfterRegistration] = useState(false)
  const [mode, setMode] = useState<RegistrationMode>('azure')
  const [vertex, setVertex] = useState<VertexConfiguration>(initialVertex)
  const [compatibleDeclarations, setCompatibleDeclarations] = useState<DeclarationDraft[]>(() => [
    blankDeclaration('openAiCompatible'),
  ])
  const [connection, setConnection] = useState<ConnectionSelection>({ azureCloud: 'commercial', azureConnectionId: null })
  const [resourceId, setResourceId] = useState('')
  const [endpointUrl, setEndpointUrl] = useState('')
  const governmentGateways = connection.azureCloud === 'government'
  const compatibleSecret = secretField(
    governmentGateways,
    'Store the API key in Key Vault and paste its secret identifier. MOSAIC stores only this URI, never the key.',
    'https://my-vault.vault.azure.net/secrets/model-key',
  )
  const [secretUri, setSecretUri] = useState('')
  const [keySource, setKeySource] = useState<KeySource>('paste')
  // Held only while the dialog is open, and cleared when it closes or the key is registered.
  const [apiKey, setApiKey] = useState('')
  const [apiKeyTouched, setApiKeyTouched] = useState(false)
  /** A pasted key isn't kept once the gateway is to sign in without one, or as another's. */
  function forgetKey() {
    setApiKey('')
    setApiKeyTouched(false)
    setSecretUri('')
  }
  function chooseGateways(selection: ConnectionSelection) {
    // Each cloud's gateways read the key from a vault of their own, so what was entered for one is
    // never sent as the other's.
    if (selection.azureCloud !== connection.azureCloud) {
      forgetKey()
      // A gateway in one cloud can't use an endpoint registered for the other.
      setAnthropic((draft) => ({ ...draft, signIn: { ...draft.signIn, gateways: [] } }))
      setOpenAi((draft) => ({ ...draft, signIn: { ...draft.signIn, gateways: [] } }))
    }
    setConnection(selection)
  }
  const [declarations, setDeclarations] = useState<DeclarationDraft[]>(() => [
    blankDeclaration(null),
  ])
  // Kept apart from the Azure declarations: a Bedrock model ID is no Azure deployment name.
  const [bedrockDeclarations, setBedrockDeclarations] = useState<DeclarationDraft[]>(() => [
    blankDeclaration('awsBedrock'),
  ])
  const [anthropic, setAnthropic] = useState<AnthropicDraft>(blankAnthropicDraft)
  const [signInChecked, setSignInChecked] = useState(false)
  const [openAi, setOpenAi] = useState<OpenAiDraft>(blankOpenAiDraft)
  const [selfHosted, setSelfHosted] = useState<SelfHostedDraft>(blankSelfHostedDraft)
  const [selfHostedModels, setSelfHostedModels] = useState<DeclarationDraft[]>(() => [
    blankDeclaration('openAiCompatible'),
  ])
  const [selfHostedChecked, setSelfHostedChecked] = useState(false)
  // On a phone the providers' tabs scroll sideways, so the chosen one is kept in view. It's found by
  // its value, because the tabs don't mark the new one as selected until after this has run.
  const providerTabs = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const tabs = providerTabs.current
    const chosen = tabs?.querySelector<HTMLElement>(`[role="tab"][value="${mode}"]`)
    if (tabs && chosen) {
      tabs.scrollLeft += chosen.getBoundingClientRect().left - tabs.getBoundingClientRect().left
        - (tabs.clientWidth - chosen.offsetWidth) / 2
    }
  }, [mode, dialogOpen])
  // Set once Register was pressed, so a half-typed URL isn't called the wrong kind of endpoint.
  const [endpointUrlChecked, setEndpointUrlChecked] = useState(false)
  const [name, setName] = useState('')
  const [environment, setEnvironment] = useState<string | null>(null)
  const [environmentTouched, setEnvironmentTouched] = useState(false)
  const environmentFilter = new URLSearchParams(location.search).get('environment') ?? 'all'
  const [suggestionEnvironment, setSuggestionEnvironment] = useState<
    { environment: string; evidence: string } | undefined
  >()

  const endpoints = useQuery({
    queryKey: ['model-endpoints'],
    queryFn: api.listModelEndpoints,
  })
  const catalog = useEnvironmentCatalog()
  const suggestions = useQuery({
    queryKey: ['model-endpoint-suggestions', connection],
    queryFn: () => api.listSuggestedModelEndpoints(connection),
    enabled: discoveryEndpoint === null || discoveryEndpoint !== workspace.selectedId,
  })

  const initializedSelection = useRef(false)
  useEffect(() => {
    if (!endpoints.isSuccess || initializedSelection.current) return
    initializedSelection.current = true
    const first = endpoints.data.find((item) => environmentFilter === 'all' || (environmentFilter === '__unclassified__' ? item.environment == null : item.environment === environmentFilter))
    if (!workspace.selectedId && !workspace.mode && first) workspace.close(first.id)
  }, [endpoints.isSuccess, endpoints.data, environmentFilter, workspace])
  const selected = endpoints.data?.find((item) => item.id === workspace.selectedId) ?? null

  const deployments = useQuery({
    queryKey: ['model-deployments', selected?.id],
    queryFn: () => api.listModelDeployments(selected!.id),
    enabled: Boolean(selected) && !(selected && usesDeclaredModels(selected)),
  })
  const endpointPools = useEndpointPools(selected?.id)
  const deploymentPools = useMemo(
    () => (endpointPools.data ? poolsByDeployment(endpointPools.data) : undefined),
    [endpointPools.data],
  )
  const showPools = Boolean(deploymentPools?.size)

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: ['model-endpoints'] })
    await queryClient.invalidateQueries({ queryKey: ['bedrock-keys'] })
    await queryClient.invalidateQueries({ queryKey: ['model-endpoint-suggestions'] })
    await queryClient.invalidateQueries({ queryKey: ['model-deployments'] })
    // A pool's candidates are the models on these endpoints.
    await queryClient.invalidateQueries({ queryKey: ['model-pools'] })
    await queryClient.invalidateQueries({ queryKey: ['publishable-models'] })
  }

  const register = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: api.registerModelEndpoint,
    onSuccess: async (endpoint) => {
      setResourceId('')
      setEndpointUrl('')
      setEndpointUrlChecked(false)
      setSecretUri('')
      setApiKey('')
      setApiKeyTouched(false)
      setKeySource('paste')
      setDeclarations([blankDeclaration(null)])
      setBedrockDeclarations([blankDeclaration('awsBedrock')])
      setCompatibleDeclarations([blankDeclaration('openAiCompatible')])
      setVertex(initialVertex)
      setName('')
      setEnvironment(null)
      setEnvironmentTouched(false)
      setSuggestionEnvironment(undefined)
      completeWorkspaceNavigation(() => workspace.close(endpoint.id))
      if (deployAfterRegistration && supportsModelDeployment(endpoint)) setDeploying(endpoint)
      setDeployAfterRegistration(false)
      if (endpoint.selfHosted) {
        onMessage(`Registered ${endpoint.name}, and approved ${endpoint.selfHosted.runtimeName} to call ${endpoint.selfHosted.approval.address}. Nothing was called and nobody has access yet.`)
      } else if (signsInWithoutKey(endpoint) || endpoint.compatibleChat) {
        onMessage(`Saved ${endpoint.name}. Configuration only: no provider calls, gateway changes or access grants. Review publication eligibility before continuing.`)
      }
      await refresh()
    },
    onError: async () => {
      // A refusal can mean the suggestions are out of date, such as an account now covered.
      await queryClient.invalidateQueries({ queryKey: ['model-endpoint-suggestions'] })
    },
  })

  const sync = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: api.syncModelEndpoint,
    onSuccess: refresh,
  })
  // A refusal says why at the top of the dialog, and takes focus so a screen reader reads it.
  const registerErrorRef = useRef<HTMLDivElement>(null)
  const shownRegisterError = useRef<unknown>(null)
  useEffect(() => {
    const shown = shownRegisterError.current
    shownRegisterError.current = register.error
    if (!register.error || Object.is(register.error, shown) || registerOrigin !== 'dialog') return
    registerErrorRef.current?.focus()
  }, [register.error, registerOrigin])
  const recheck = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: (id: string) => api.preflightModelEndpoint(id),
    onSuccess: async (checked) => {
      queryClient.setQueryData<ModelEndpoint[]>(['model-endpoints'], current =>
        current?.map(endpoint => endpoint.id === checked.id ? checked : endpoint))
      announce(
        endpointKeyCompany(checked)
          ? `Key check completed for ${checked.name}. ${checked.access.message ?? ''} Inspect the separate gateway results.`
          : awaitsGatewayProof(checked) || ticksGateways(checked)
            // For Azure Government, MOSAIC checks the vault and the gateways' access to it in Azure.
            || (isExternalModelProvider(checked.provider)
              && !(checked.azureCloud === 'government' && usesBackendKey(checked)))
          ? `Offline configuration checked for ${checked.name}. No provider, credential or gateway execution was verified.`
          : `Access check completed for ${checked.name}. ` +
        `${checked.access.canRead ? 'MOSAIC access was observed.' : 'MOSAIC access is not confirmed or was refused.'} ` +
        'Inspect the separate gateway results.',
        { polite: true },
      )
      await refresh()
    },
  })
  const remove = useMutation({
    mutationKey: MODELS_PAGE_MUTATION_KEY,
    mutationFn: (endpoint: ModelEndpoint) => api.deleteModelEndpoint(endpoint.id),
    onSuccess: async (_, endpoint) => {
      setRemoving(null)
      workspace.select(null)
      onMessage(
        `Removed ${endpoint.name} from MOSAIC. Nothing changed in ` +
          `${keyCheckCompany(endpoint.provider) ? `your ${keyCheckCompany(endpoint.provider)} account` : endpoint.provider === 'awsBedrock' ? 'AWS' : endpoint.provider === 'googleVertex' ? 'Google Cloud' : endpoint.provider === 'openAiCompatible' ? 'the backend' : 'Azure'}.`,
      )
      await refresh()
      await queryClient.invalidateQueries({ queryKey: ['publications'] })
    },
    onError: async () => {
      await queryClient.invalidateQueries({ queryKey: ['publications'] })
    },
  })

  function confirmRemoval(endpoint: ModelEndpoint) {
    remove.reset()
    setRemoving(endpoint)
  }

  function openDialog() {
    register.reset()
    setDeployAfterRegistration(false)
    setSuggestionEnvironment(undefined)
    workspace.open('new')
  }

  function registerSuggestion(item: ModelEndpointSuggestion, thenDeploy = false) {
    setDeployAfterRegistration(thenDeploy)
    setRegisterOrigin('suggestion')
    register.reset()
    setMode('azure')
    setConnection({ azureCloud: item.azureCloud ?? 'commercial', azureConnectionId: item.azureConnectionId ?? null })
    setResourceId(item.azureResourceId ?? '')
    setName(item.accountName ?? '')
    setEnvironment(item.suggestedEnvironment ?? null)
    setEnvironmentTouched(false)
    setSuggestionEnvironment(item.suggestedEnvironment && item.azureEnvironmentTag
      ? { environment: item.suggestedEnvironment, evidence: `Azure tag environment = "${item.azureEnvironmentTag}"` }
      : undefined)
    workspace.open('new')
  }

  /** The gateways a sign-in form lists. Another tab can change the cloud, so no other is sent. */
  function listedGateways() {
    return gatewaysIn(queryClient.getQueryData<Gateway[]>(['gateways']) ?? [], connection.azureCloud)
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    if (register.isPending) return
    setRegisterOrigin('dialog')
    if (mode === 'selfHosted') {
      // Its environment is the gateway's, so there is none to choose.
      setSelfHostedChecked(true)
      const registration = selfHostedRegistration(selfHosted, name, selfHostedModels)
      if (registration) register.mutate(registration)
      return
    }
    setEnvironmentTouched(true)
    if (!environment) return
    if (mode === 'azure') {
      register.mutate({
        azureResourceId: resourceId.trim(),
        ...(connection.azureConnectionId || connection.azureCloud !== 'commercial' ? connection : {}),
        name: name.trim() || undefined,
        environment,
      })
      return
    }
    if (mode === 'key') {
      // These have tabs of their own, which ask for what the provider needs.
      if (isBedrockHost(endpointUrl) || isAnthropicHost(endpointUrl) || isOpenAiHost(endpointUrl)) return
      const pastedKey = apiKey.trim()
      if (keySource === 'paste' && !pastedKey) {
        setApiKeyTouched(true)
        return
      }
      register.mutate({
        endpoint: endpointUrl.trim(),
        ...(connection.azureConnectionId || connection.azureCloud !== 'commercial' ? connection : {}),
        ...(keySource === 'paste'
          ? { apiKey: pastedKey }
          : { credentialSecretUri: secretUri.trim() }),
        name: name.trim() || undefined,
        environment,
        deployments: toDeclarations(declarations, keyedProvider(endpointUrl)),
      })
      return
    }
    if (mode === 'bedrock') {
      setEndpointUrlChecked(true)
      if (!isBedrockHost(endpointUrl) || isBedrockFipsHost(endpointUrl)) return
      if (governmentGateways && !connection.azureConnectionId) return
      const pastedKey = apiKey.trim()
      const pasting = keySource === 'paste' && !governmentGateways
      if (pasting && !pastedKey) {
        setApiKeyTouched(true)
        return
      }
      register.mutate({
        endpoint: endpointUrl.trim(),
        provider: 'awsBedrock',
        ...(governmentGateways ? connection : {}),
        ...(pasting
          ? { apiKey: pastedKey }
          : { credentialSecretUri: secretUri.trim() }),
        name: name.trim() || undefined,
        environment,
        deployments: toDeclarations(bedrockDeclarations, 'awsBedrock'),
      })
      return
    }
    if (mode === 'anthropic' && anthropic.keyless) {
      const { signIn } = anthropic
      setSignInChecked(true)
      if (Object.keys(signInProblems(signIn)).length > 0) return
      register.mutate({
        provider: 'anthropic',
        // No connection: there's no key, so no vault for MOSAIC to check.
        ...(governmentGateways ? { azureCloud: connection.azureCloud } : {}),
        anthropic: {
          usProcessingOnly: anthropic.usProcessingOnly,
          federation: toFederation(signIn, listedGateways()),
        },
        name: name.trim() || undefined,
        environment,
        deployments: toDeclarations(anthropic.models, 'anthropic'),
      })
      return
    }
    if (mode === 'anthropic') {
      setEndpointUrlChecked(true)
      if (governmentGateways && !connection.azureConnectionId) return
      const pastedKey = apiKey.trim()
      const pasting = keySource === 'paste' && !governmentGateways
      if (pasting && !pastedKey) {
        setApiKeyTouched(true)
        return
      }
      register.mutate({
        provider: 'anthropic',
        ...(governmentGateways ? connection : {}),
        ...(pasting
          ? { apiKey: pastedKey }
          : { credentialSecretUri: secretUri.trim() }),
        ...(anthropic.usProcessingOnly ? { anthropic: { usProcessingOnly: true } } : {}),
        name: name.trim() || undefined,
        environment,
        deployments: toDeclarations(anthropic.models, 'anthropic'),
      })
      return
    }
    if (mode === 'openai' && openAi.keyless) {
      setSignInChecked(true)
      const federation = toOpenAiFederation(openAi.signIn, listedGateways())
      if (!federation) return
      register.mutate({
        provider: 'openAi',
        // No connection: there's no key, so no vault for MOSAIC to check.
        ...(governmentGateways ? { azureCloud: connection.azureCloud } : {}),
        endpoint: `https://${openAi.host}`,
        openAi: { federation },
        name: name.trim() || undefined,
        environment,
        deployments: toDeclarations(openAi.models, 'openAi'),
      })
      return
    }
    if (mode === 'openai') {
      setEndpointUrlChecked(true)
      if (governmentGateways && !connection.azureConnectionId) return
      const pastedKey = apiKey.trim()
      const pasting = keySource === 'paste' && !governmentGateways
      if (pasting && !pastedKey) {
        setApiKeyTouched(true)
        return
      }
      register.mutate({
        provider: 'openAi',
        ...(governmentGateways ? connection : {}),
        endpoint: `https://${openAi.host}`,
        ...(pasting
          ? { apiKey: pastedKey }
          : { credentialSecretUri: secretUri.trim() }),
        name: name.trim() || undefined,
        environment,
        deployments: toDeclarations(openAi.models, 'openAi'),
      })
      return
    }
    if (mode === 'vertex') {
      register.mutate({
        provider: 'googleVertex',
        endpoint: 'https://aiplatform.us.rep.googleapis.com',
        vertex: {
          ...vertex,
          projectId: vertex.projectId.trim(),
          ...(vertex.serviceAccount ? { serviceAccount: vertex.serviceAccount.trim() } : {}),
          ...(vertex.workloadIdentityAudience ? { workloadIdentityAudience: vertex.workloadIdentityAudience.trim() } : {}),
          ...(vertex.entraAudience ? { entraAudience: vertex.entraAudience.trim() } : {}),
        },
        name: name.trim() || undefined,
        environment,
        deployments: [{
          deploymentName: 'gemini-3.8-flash', modelName: 'gemini-3.8-flash', apiShape: 'vertexGemini',
        }],
      })
      return
    }
    setEndpointUrlChecked(true)
    if (isOpenAiHost(endpointUrl)) return
    if (governmentGateways && !connection.azureConnectionId) return
    register.mutate({
      provider: 'openAiCompatible',
      ...(governmentGateways ? connection : {}),
      compatibleChat: true,
      endpoint: endpointUrl.trim(),
      credentialSecretUri: secretUri.trim(),
      name: name.trim() || undefined,
      environment,
      deployments: toDeclarations(compatibleDeclarations, 'openAiCompatible'),
    })
  }

  const pending = (suggestions.data?.suggestions ?? []).filter(
    (item) => !item.alreadyRegistered,
  )
  const filteredEndpoints = (endpoints.data ?? []).filter((endpoint) => {
    if (environmentFilter === 'all') return true
    if (environmentFilter === '__unclassified__') return endpoint.environment == null
    return endpoint.environment === environmentFilter
  })
  const scanIssues = suggestions.data?.scanIssues ?? []
  const partialScans = suggestions.data?.partialScans ?? []
  const scanStatus = suggestions.data?.scanStatus
  const scanRemediation = suggestions.data?.scanRemediation ?? []
  const scanVisibilityTitle = scanStatus ? scanVisibilityTitles[scanStatus] : undefined
  const subscriptionsScanned = suggestions.data?.subscriptionsScanned ?? 0
  // A count of zero would only restate the subscriptions listed as unscannable below.
  const scanSummary =
    scanStatus === 'scanned' && subscriptionsScanned > 0
      ? `Scanned ${subscriptionsScanned} subscription${subscriptionsScanned === 1 ? '' : 's'}.`
      : null
  // Azure leaves out what MOSAIC cannot read and still answers, so a partly readable
  // subscription must never be summarised as having nothing new in it.
  const partlyReadIn =
    subscriptionsScanned <= 1
      ? 'it'
      : partialScans.length >= subscriptionsScanned
        ? 'each of them'
        : `${partialScans.length} of them`
  const scanOutcome =
    partialScans.length > 0
      ? `MOSAIC can read only some resources in ${partlyReadIn}, so any Azure AI resources it ` +
        "can't read are missing from this list."
      : pending.length > 0
        ? null
        : 'Nothing new to register.'

  useEffect(() => {
    if (dialogOpen && !environment && !suggestionEnvironment && catalog.data?.environments[0]) {
      setEnvironment(catalog.data.environments[0].key)
    }
  }, [dialogOpen, environment, suggestionEnvironment, catalog.data])

  function closeDialog() {
    workspace.close()
    setResourceId('')
    setEndpointUrl('')
    setEndpointUrlChecked(false)
    setSecretUri('')
    setApiKey('')
    setApiKeyTouched(false)
    setKeySource('paste')
    setDeclarations([blankDeclaration(null)])
    setBedrockDeclarations([blankDeclaration('awsBedrock')])
    setCompatibleDeclarations([blankDeclaration('openAiCompatible')])
    setVertex(initialVertex)
    setName('')
    setEnvironment(null)
    setEnvironmentTouched(false)
    setSuggestionEnvironment(undefined)
  }

  function openEndpointEditor(endpoint: ModelEndpoint, environmentOnly = false) {
    const params = new URLSearchParams(location.search)
    params.set('selected', endpoint.id)
    params.set('mode', 'edit')
    params.set('workbench', `${location.pathname}:endpoints`)
    if (environmentOnly) params.set('endpointEditor', 'environment')
    else params.delete('endpointEditor')
    navigate({ pathname: location.pathname, search: `?${params}`, hash: location.hash })
  }

  useEffect(() => {
    if (!dialogOpen) {
      setApiKey('')
      setApiKeyTouched(false)
      setKeySource('paste')
      setSecretUri('')
      setResourceId('')
      setEndpointUrl('')
      setEndpointUrlChecked(false)
      setName('')
      setEnvironment(null)
      setEnvironmentTouched(false)
      setSuggestionEnvironment(undefined)
      setDeclarations([blankDeclaration(null)])
      setBedrockDeclarations([blankDeclaration('awsBedrock')])
      setAnthropic(blankAnthropicDraft())
      setSignInChecked(false)
      setOpenAi(blankOpenAiDraft())
      setSelfHosted(blankSelfHostedDraft())
      setSelfHostedModels([blankDeclaration('openAiCompatible')])
      setSelfHostedChecked(false)
    }
  }, [dialogOpen])

  const discoveryOpen = selected != null
    && discoveryEndpoint === selected.id
  function showDiscovery(endpointId: string | null) {
    const params = new URLSearchParams(location.search)
    if (endpointId) params.set('discoveryEndpoint', endpointId)
    else params.delete('discoveryEndpoint')
    navigate({ pathname: location.pathname, search: `?${params}`, hash: location.hash })
  }
  if (discoveryOpen && selected) return <ModelDiscoveryWorkbench key={selected.id} endpoint={selected}
    onClose={() => {
      showDiscovery(null)
      requestAnimationFrame(() => document.getElementById('open-model-discovery')?.focus())
    }} />

  return (
    <>
        {endpoints.isPending && <Loading label="Loading model endpoints" />}
        {endpoints.isError && <ErrorState error={endpoints.error} />}
        {sync.isError && <ErrorState error={sync.error} />}
        {!endpoints.isPending && (!filteredEndpoints.length || workspace.selectedId || initializedSelection.current) && <ResourceWorkbench focusReturnRef={focusFallback} title="Model endpoints"
          description="Discover provider models and deploy new models to opted-in Azure accounts. Publishing through API Management remains a separate action; MOSAIC never calls a model."
          actions={<Button appearance="primary" icon={<AddRegular />} onClick={openDialog} {...restoreFocus}>Register endpoint</Button>}
          toolbar={
              <Field label="Environment filter">
                <Select
                  aria-label="Filter model endpoints by environment"
                  value={environmentFilter}
                  onChange={(event) => {
                    const params = new URLSearchParams(location.search)
                    if (event.target.value === 'all') params.delete('environment')
                    else params.set('environment', event.target.value)
                    params.delete('selected')
                    navigate({ pathname: location.pathname, search: `?${params}`, hash: location.hash })
                  }}
                >
                  <option value="all">All</option>
                  {catalog.data?.environments.map((item) => (
                    <option key={item.key} value={item.key}>{item.displayName}</option>
                  ))}
                  <option value="__unclassified__">Unclassified</option>
                </Select>
              </Field>
          }
          items={filteredEndpoints} getId={(item) => item.id}
          selectedId={workspace.selectedId} onSelect={workspace.select}
          listLabel="Registered model endpoints" detailLabel="Model endpoint details"
          emptyList={<EmptyState title={endpoints.data?.length ? 'No endpoints match this environment' : 'No model endpoints yet'}>
            Register a provider endpoint to see its models, or choose another environment.
          </EmptyState>}
          renderListItem={(endpoint) => <div className={styles.resourceRow} data-resource-name={endpoint.name}>
            <span className={styles.primaryCell}>{endpoint.name}</span>
            <span className={styles.secondaryCell}>{endpoint.azureResourceId && !endpoint.detailEvidence?.providerConfirmedAt
              ? endpoint.detailEvidence ? 'Provider unconfirmed' : 'Provider confirmation not recorded'
              : endpointProviderLabel(endpoint)} · {usesDeclaredModels(endpoint) ? `${endpoint.declaredDeployments?.length ?? 0} declared models` : endpoint.lastSyncedAt ? `${endpoint.inventory.deployments} models` : 'Not synced'}</span>
            <div className={styles.resourceBadges}>{endpoint.provider === 'awsBedrock'
              ? <BedrockKeyBadge endpointId={endpoint.id} fallback={<EndpointAccessBadge endpoint={endpoint} />} />
              : <EndpointAccessBadge endpoint={endpoint} />}<EnvironmentBadge azureCloud={endpoint.azureCloud ?? 'commercial'} environment={endpoint.environment} catalog={catalog.data} /></div>
          </div>}
          renderDetail={(endpoint) => <div key={endpoint.id} className={styles.selectedDetail}>
            <Title3 as="h3">{endpoint.name}</Title3>
            <EndpointNotificationRun endpointId={endpoint.id} kind="model" />
            <dl className={styles.detailList}>
              <div><dt>Endpoint URL</dt><dd>{endpoint.endpoint}<EndpointFactEvidence endpoint={endpoint} field="endpoint" /></dd></div>
              {endpoint.azureResourceId && <div><dt>Azure resource ID</dt><dd>{endpoint.azureResourceId}</dd></div>}
              <div><dt>Provider</dt><dd>{endpointProviderLabel(endpoint)}{!endpoint.selfHosted && <EndpointFactEvidence endpoint={endpoint} field="provider" />}</dd></div>
              <div><dt>Environment</dt><dd><EnvironmentBadge azureCloud={endpoint.azureCloud ?? 'commercial'} environment={endpoint.environment} catalog={catalog.data} /></dd></div>
              <div><dt>Recorded status</dt><dd><EndpointStatusBadge status={endpoint.status} /><Text block size={200}>Inventory/registration status, not proof of current gateway access.</Text></dd></div>
              <div><dt>Models</dt><dd>{usesDeclaredModels(endpoint) ? `${endpoint.declaredDeployments?.length ?? 0} declared` : endpoint.lastSyncedAt ? endpoint.inventory.deployments : 'Not synced'}</dd></div>
              <div><dt>Authentication configuration</dt><dd>{endpoint.selfHosted ? protectionSummary(endpoint.selfHosted) : endpoint.vertex
                ? endpoint.vertex.authMode === 'workloadIdentityFederation'
                  ? 'Keyless sign-in to Google' : 'Stored Google credential (not supported)'
                : ticksGateways(endpoint) ? `Keyless sign-in to ${keyCheckCompany(endpoint.provider)}`
                : usesBackendKey(endpoint) ? 'API key from Key Vault' : endpoint.azureConnectionId ? 'Selected Azure connection' : 'Host managed identity'}</dd></div>
              {supportsModelDeployment(endpoint) && <div><dt>Deployment management</dt><dd>{endpoint.managementMode === 'manage' ? 'Manage deployments' : 'Read-only'}</dd></div>}
              <div><dt>Last synced</dt><dd>{usesDeclaredModels(endpoint) ? 'Not applicable — declared models' : formatTimestamp(endpoint.lastSyncedAt)}</dd></div>
              {endpoint.environmentLabel && <div><dt>Legacy label</dt><dd>{endpoint.environmentLabel}</dd></div>}
            </dl>
            <RowActions label={`More actions for ${endpoint.name}`} wrap
              primary={<>
                {supportsModelDeployment(endpoint) && <Button appearance="primary" onClick={() => setDeploying(endpoint)}>Deploy model</Button>}
                {(supportsModelDeployment(endpoint) || endpointKeyCompany(endpoint) || endpoint.provider === 'awsBedrock') && <Button id="open-model-discovery"
                  onClick={() => showDiscovery(endpoint.id)}>Model discovery</Button>}
                {(signsInWithoutKey(endpoint) || endpoint.compatibleChat || endpoint.provider === 'openAi') && <Button appearance="primary"
                  onClick={onReview}>Review publication eligibility</Button>}
                <Button
                  onClick={() => { if (!recheck.isPending) recheck.mutate(endpoint.id) }}
                  disabledFocusable={recheck.isPending}
                  aria-busy={recheck.isPending && recheck.variables === endpoint.id}
                >{endpointKeyCompany(endpoint)
                  ? recheck.isPending && recheck.variables === endpoint.id ? 'Checking key…' : 'Check key'
                  : recheck.isPending && recheck.variables === endpoint.id ? 'Checking access…' : awaitsGatewayProof(endpoint) || ticksGateways(endpoint) || endpoint.selfHosted ? 'Check configuration' : 'Check access'}</Button>
              </>}
              actions={[
                { label: 'Edit endpoint', onClick: () => openEndpointEditor(endpoint) },
                ...(!usesDeclaredModels(endpoint) ? [{ label: 'Sync models', disabled: sync.isPending || !endpoint.access.canRead, onClick: () => sync.mutate(endpoint.id) }] : []),
                { label: 'Change environment', onClick: () => openEndpointEditor(endpoint, true) },
              ]}
              destructiveActions={[{ label: 'Remove', disabled: remove.isPending, onClick: () => confirmRemoval(endpoint) }]}
            />
            {recheck.variables === endpoint.id && recheck.isError && <AnnounceProvider value={checkAnnouncement}>
              <div ref={checkOutcomeRef} tabIndex={-1}>
                <ErrorState context="action" title="MOSAIC could not complete this access check"
                  error={recheck.error} announcementKey={recheck.submittedAt} />
              </div>
            </AnnounceProvider>}
            {recheck.variables === endpoint.id && recheck.isSuccess && (awaitsGatewayProof(recheck.data) || ticksGateways(endpoint)) && <Text block>
              The saved settings are complete. MOSAIC didn’t read a key, or contact the provider or a gateway.
            </Text>}
            {recheck.variables === endpoint.id && recheck.isSuccess && endpointKeyCompany(endpoint) && <Text block>
              Key check completed at {formatTimestamp(recheck.data.access.checkedAt)}. {recheck.data.access.message}
              {' '}Inspect the separate gateway results below.
            </Text>}
            {recheck.variables === endpoint.id && recheck.isSuccess && !awaitsGatewayProof(recheck.data) && !ticksGateways(endpoint) && !endpointKeyCompany(endpoint) && <Text block>
              Access check completed at {formatTimestamp(recheck.data.access.checkedAt)}.
              {' '}{recheck.data.access.canRead ? 'MOSAIC access was observed.' : 'MOSAIC access is not confirmed or was refused.'}
              {' '}Inspect the separate gateway results below.
            </Text>}
            <Text size={200}>Removing an endpoint deletes only what MOSAIC stored about it. Nothing changes at the provider. MOSAIC refuses while a model from it is still published, on its own or in a model pool.</Text>
            {isKeylessAnthropic(endpoint) && <AnthropicSignInSection key={`sign-in-${endpoint.id}`} endpoint={endpoint} />}
            {isKeylessOpenAi(endpoint) && <OpenAiSignInSection key={`sign-in-${endpoint.id}`} endpoint={endpoint} />}
            {endpoint.provider === 'anthropic' && <UsProcessingControl key={endpoint.id} endpoint={endpoint} />}
            <AccessPanel endpoint={endpoint} onMessage={onMessage} />
            {usesDeclaredModels(endpoint) ? <DeclaredDeploymentsCard endpoint={endpoint} className={styles.detailSection} /> : (
              <section className={styles.detailSection}>
                <Title3 as="h3">Models on {endpoint.name}</Title3>
                {endpoint.lastSyncError && <MessageBar intent="warning"><MessageBarBody>
                  <MessageBarTitle>The last sync was incomplete</MessageBarTitle>{endpoint.lastSyncError}
                </MessageBarBody></MessageBar>}
                {deployments.isPending && <Loading label="Loading models" />}
                {deployments.isError && <ErrorState error={deployments.error} />}
                {deployments.data?.length === 0 && <EmptyState title="No models discovered yet">Run a sync to read the deployments on this endpoint.</EmptyState>}
                {Boolean(deployments.data?.length) && <div className={styles.tableWrap}>
                  <Table aria-label="Discovered model deployments">
                    <TableHeader><TableRow>
                      <TableHeaderCell>Deployment</TableHeaderCell><TableHeaderCell>Model</TableHeaderCell>
                      <TableHeaderCell>Version</TableHeaderCell><TableHeaderCell>Capacity</TableHeaderCell>
                      <TableHeaderCell>Processing</TableHeaderCell><TableHeaderCell>State</TableHeaderCell>
                      {showPools && <TableHeaderCell>Pools</TableHeaderCell>}
                    </TableRow></TableHeader>
                    <TableBody>{deployments.data?.map((deployment) => <TableRow key={deployment.id}>
                      <TableCell><div className={styles.cellStack}>
                        <span className={styles.primaryCell}>{deployment.deploymentName}</span>
                        {deployment.requestPaths.length > 0 && <span className={styles.secondaryCell}>{deployment.requestPaths.join(', ')}</span>}
                      </div></TableCell>
                      <TableCell>{deployment.modelName ?? 'Unknown'}</TableCell>
                      <TableCell>{deployment.modelVersion ?? '—'}</TableCell>
                      <TableCell><div className={styles.cellStack}>
                        <span>{CAPACITY_TYPE_LABELS[deployment.capacityType ?? 'unknown']}</span>
                        {deployment.skuName && <span className={styles.secondaryCell}>
                          {deployment.skuCapacity != null ? `${deployment.skuName} ${deployment.skuCapacity}` : deployment.skuName}
                        </span>}
                        {deployment.spilloverDeploymentName && <span className={styles.secondaryCell}>Azure spillover to {deployment.spilloverDeploymentName}</span>}
                      </div></TableCell>
                      <TableCell>{PROCESSING_SCOPE_LABELS[deployment.processingScope ?? 'unknown']}</TableCell>
                      <TableCell>{deployment.provisioningState ?? 'Unknown'}</TableCell>
                      {showPools && <TableCell><DeploymentPoolsCell deploymentName={deployment.deploymentName} pools={deploymentPools} /></TableCell>}
                    </TableRow>)}</TableBody>
                  </Table>
                </div>}
              </section>
            )}
            <EndpointPoolsCard endpoint={endpoint} className={styles.detailSection} />
          </div>}
        />}

      <AzureConnectionPicker value={connection} onChange={setConnection} />
      {(pending.length > 0 || scanSummary) && (
        <Card className={styles.panel}>
          <Title3 as="h2">Endpoints MOSAIC found</Title3>
          {scanSummary && (
            <Text size={200} className={styles.muted}>
              {scanOutcome ? `${scanSummary} ${scanOutcome}` : scanSummary}
            </Text>
          )}
          {registerOrigin === 'suggestion' && register.isError && (
            <ErrorState title={REGISTRATION_REFUSED} error={register.error} />
          )}
          {pending.map((item) => (
            <div
              key={item.azureResourceId ?? item.endpoint ?? item.reason}
              className={styles.suggestionRow}
            >
              <div className={styles.suggestionText}>
                <div className={styles.suggestionHeading}>
                  <Text weight="semibold">
                    {item.accountName ?? item.endpoint ?? 'Unidentified endpoint'}
                  </Text>
                </div>
                <Text size={200} className={styles.muted}>
                  {item.reason}
                  {item.provider ? ` ${providerLabels[item.provider]}.` : ''}
                </Text>
              </div>
              {item.azureResourceId ? (
                <div className={styles.resourceBadges}>
                <Button
                  appearance="primary"
                  onClick={() => registerSuggestion(item)}
                  disabled={register.isPending}
                >
                  Register
                </Button>
                <Button onClick={() => registerSuggestion(item, true)} disabled={register.isPending}>
                  Register and deploy
                </Button>
                </div>
              ) : (
                <Text size={200} className={styles.muted}>
                  Needs a resource ID
                </Text>
              )}
            </div>
          ))}
        </Card>
      )}

      {partialScans.length > 0 && (
        <Card className={styles.panel}>
          <Title3 as="h2">
            {partialScans.length === 1
              ? 'MOSAIC can read only part of a subscription'
              : `MOSAIC can read only part of ${partialScans.length} subscriptions`}
          </Title3>
          <ScanReaderExplanation />
          {partialScans.map((scan) => (
            <div key={scan.subscriptionId} className={styles.scanIssue}>
              <Text size={200} weight="semibold">
                {scan.displayName ?? scan.subscriptionId}
              </Text>
              {scan.remediation && <CommandBlock command={scan.remediation.command} />}
            </div>
          ))}
          {partialScans.some((scan) => scan.remediation) && <ScanRoleDelayNote />}
        </Card>
      )}

      {scanIssues.length > 0 && (
        <Card className={styles.panel}>
          <Title3 as="h2">Subscriptions MOSAIC could not scan</Title3>
          {scanIssues.map((issue) => (
            <div key={issue.subscriptionId} className={styles.scanIssue}>
              <Text size={200}>
                <strong>{issue.displayName ?? issue.subscriptionId}</strong> — {issue.message}
              </Text>
              {issue.remediation && <CommandBlock command={issue.remediation.command} />}
            </div>
          ))}
          {scanIssues.some((issue) => issue.remediation) && <ScanRoleDelayNote />}
        </Card>
      )}

      {scanVisibilityTitle && (
        <Card className={styles.panel}>
          <Title3 as="h2">{scanVisibilityTitle}</Title3>
          {scanStatus === 'listFailed' && suggestions.data?.scanMessage && (
            <Text size={200} className={styles.muted}>
              {suggestions.data.scanMessage}
            </Text>
          )}
          <ScanReaderExplanation />
          {scanRemediation.map((remediation) => (
            <CommandBlock key={remediation.scope} command={remediation.command} />
          ))}
          {scanRemediation.length > 0 && <ScanRoleDelayNote />}
        </Card>
      )}

      <WorkspaceDialog open={dialogOpen} title="Register model endpoint"
        description={deployAfterRegistration
          ? 'First register the endpoint, then configure and review an Azure model deployment. Registration stays in MOSAIC if you cancel deployment. Nothing is deployed by this registration step.'
          : mode === 'anthropic'
          ? 'Registration saves the endpoint and its models without calling Anthropic. It does not publish a model, change API Management or grant access.'
          : mode === 'openai'
          ? 'Registration saves the endpoint and its models without calling OpenAI. It does not publish a model, change API Management or grant access.'
          : mode === 'bedrock'
          ? 'Registration saves the endpoint and declared models without calling AWS. It does not publish a model, change API Management or grant access.'
          : mode === 'selfHosted'
          ? 'Register a model server you run on your own network, and approve the one gateway that may call it. Nothing is called, published or granted.'
          : mode === 'vertex' || mode === 'compatible'
          ? 'Save endpoint configuration and exact declarations only. No provider calls, deployment, gateway changes or access grants.'
          : 'Registration records and discovers the endpoint. It does not publish a model or change API Management.'}
        pending={register.isPending}
        onOpenChange={(_, data) => !data.open && closeDialog()}>
        {(requestClose) => (
          <form onSubmit={submit}>
            <GuidedRelease enabled={mode === 'vertex' || mode === 'compatible'} stage="register"
              guidance={<ExternalEndpointGuidance vertex={mode === 'vertex'} />}>
              <div className={styles.dialogForm}>
                {mode === 'bedrock' && <GuidedReleaseProgress stage="register" />}
                <TabList
                  ref={providerTabs}
                  className={styles.registrationTabs}
                  selectedValue={mode}
                  onTabSelect={(_, data) => {
                    setMode(data.value as RegistrationMode)
                    if (data.value !== 'azure') setDeployAfterRegistration(false)
                    // A key pasted for one kind of endpoint is never sent as another's.
                    setApiKey('')
                    setApiKeyTouched(false)
                    setEndpointUrlChecked(false)
                    setSecretUri('')
                    setEndpointUrl('')
                    setSelfHostedChecked(false)
                    setSignInChecked(false)
                  }}
                >
                  <Tab value="azure">Azure AI</Tab>
                  <Tab value="key">Azure AI with an API key</Tab>
                  <Tab value="bedrock">AWS Bedrock</Tab>
                  <Tab value="anthropic">Anthropic API</Tab>
                  <Tab value="openai">OpenAI API</Tab>
                  <Tab value="vertex">Google Vertex AI</Tab>
                  <Tab value="compatible">OpenAI compatible</Tab>
                  <Tab value="selfHosted">Self-hosted</Tab>
                </TabList>

                {mode === 'azure' && (
                  <>
                  <AzureConnectionPicker value={connection} onChange={(selection) => { setConnection(selection); setResourceId('') }} />
                  <Field
                    label="Azure resource ID"
                    required
                    hint="An Azure OpenAI or Azure AI Foundry resource. MOSAIC reads it with the selected connection."
                  >
                    <Input
                      value={resourceId}
                      onChange={(_, data) => setResourceId(data.value)}
                      placeholder="/subscriptions/.../providers/Microsoft.CognitiveServices/accounts/my-account"
                    />
                  </Field>
                  </>
                )}
                {mode === 'key' && (
                  <>
                    <AzureConnectionPicker value={connection} onChange={setConnection} />
                    <MessageBar intent="info">
                      <MessageBarBody>
                        <MessageBarTitle>Only when MOSAIC can&apos;t reach the resource</MessageBarTitle>
                        Register by resource ID whenever you can: MOSAIC then reads the deployments
                        with the selected connection, and no runtime key is involved. Use an API key when that
                        isn&apos;t possible, for example when the resource is in another Microsoft
                        Entra tenant.
                      </MessageBarBody>
                    </MessageBar>
                    <Field
                      label="Endpoint URL"
                      required
                      hint="The resource endpoint, such as https://<resource>.services.ai.azure.com, or a Foundry project endpoint ending in /api/projects/<project>. MOSAIC publishes from the resource."
                      validationMessage={
                        isBedrockHost(endpointUrl)
                          ? "That's an AWS Bedrock endpoint. Register it on the AWS Bedrock tab."
                          : isAnthropicHost(endpointUrl)
                            ? "That's the Anthropic API. Register it on the Anthropic API tab."
                          : isOpenAiHost(endpointUrl)
                            ? "That's the OpenAI API. Register it on the OpenAI API tab."
                            : undefined
                      }
                    >
                      <Input
                        value={endpointUrl}
                        onChange={(_, data) => setEndpointUrl(data.value)}
                        placeholder="https://my-resource.services.ai.azure.com/api/projects/my-project"
                      />
                    </Field>
                    <Field label="How MOSAIC gets the key">
                      <RadioGroup
                        value={keySource}
                        onChange={(_, data) => setKeySource(data.value as KeySource)}
                      >
                        <Radio value="paste" label="Paste the API key" />
                        <Radio value="vault" label="Use a key already in Key Vault" />
                      </RadioGroup>
                    </Field>
                    {keySource === 'paste' ? (
                      <Field
                        label="API key"
                        required
                        hint="Copy it from the resource's Keys and Endpoint page. MOSAIC stores it as a secret in its own Key Vault, keeps only the secret's URI, and never shows the key again. API Management reads it from Key Vault."
                        validationMessage={
                          apiKeyTouched && !apiKey.trim() ? "Paste the resource's API key." : undefined
                        }
                      >
                        <Input
                          type="password"
                          autoComplete="new-password"
                          spellCheck={false}
                          value={apiKey}
                          onChange={(_, data) => setApiKey(data.value)}
                        />
                      </Field>
                    ) : (
                      <Field
                        label="Key Vault secret URI"
                        required
                        hint="The secret you stored the resource's API key in. MOSAIC keeps only this URI, and API Management reads the key from Key Vault. MOSAIC and each gateway need Key Vault Secrets User on the vault."
                      >
                        <Input
                          value={secretUri}
                          onChange={(_, data) => setSecretUri(data.value)}
                          placeholder="https://my-vault.vault.azure.net/secrets/foundry-key"
                        />
                      </Field>
                    )}
                    <DeclarationFields
                      drafts={declarations}
                      provider={keyedProvider(endpointUrl)}
                      onChange={setDeclarations}
                    />
                  </>
                )}
                {mode === 'bedrock' && (
                  <>
                    <GatewayChoice provider="awsBedrock" value={connection}
                      onChange={chooseGateways} checked={endpointUrlChecked} />
                    <BedrockNotice government={governmentGateways} url={endpointUrl} />
                    <Field
                      label="Endpoint URL"
                      required
                      hint={`The Bedrock runtime for one AWS region: ${BEDROCK_HOSTS}. A host can be registered once for each Azure cloud.`}
                      validationMessage={
                        keyedProvider(endpointUrl)
                          ? "That's an Azure AI endpoint. Register it on the Azure AI with an API " +
                            'key tab, or by resource ID.'
                          : isBedrockFipsHost(endpointUrl)
                            ? BEDROCK_FIPS_REASON
                          : endpointUrlChecked && !isBedrockHost(endpointUrl)
                            ? `MOSAIC reaches AWS Bedrock at ${BEDROCK_HOSTS}.`
                            : undefined
                      }
                    >
                      <Input
                        value={endpointUrl}
                        onChange={(_, data) => setEndpointUrl(data.value)}
                        placeholder={governmentGateways
                          ? 'https://bedrock-mantle.us-gov-west-1.api.aws'
                          : 'https://bedrock-runtime.us-east-1.amazonaws.com'}
                      />
                    </Field>
                    {!governmentGateways && <Field label="How MOSAIC gets the key">
                      <RadioGroup
                        value={keySource}
                        onChange={(_, data) => setKeySource(data.value as KeySource)}
                      >
                        <Radio value="paste" label="Paste the Bedrock API key" />
                        <Radio value="vault" label="Use a key already in Key Vault" />
                      </RadioGroup>
                    </Field>}
                    {keySource === 'paste' && !governmentGateways ? (
                      <Field
                        label="Bedrock API key"
                        required
                        hint="AWS recommends short-term keys for production; long-term keys are for exploration. MOSAIC stores the key in Key Vault and never shows it again. After you register, the endpoint's page shows when the key ends and can turn on automatic renewal."
                        validationMessage={
                          apiKeyTouched && !apiKey.trim() ? 'Paste the Bedrock API key.' : undefined
                        }
                      >
                        <Input
                          type="password"
                          autoComplete="new-password"
                          spellCheck={false}
                          value={apiKey}
                          onChange={(_, data) => setApiKey(data.value)}
                        />
                      </Field>
                    ) : (
                      <Field
                        label="Key Vault secret URI"
                        required
                        hint={governmentGateways
                          ? "A secret in an Azure Government Key Vault that holds your Bedrock API key. MOSAIC keeps only this URI and never reads the key. Each gateway needs Key Vault Secrets User on the vault. Rotate the key by adding a new version of the secret, and plan around API Management's refresh delay."
                          : "The secret holding your operator-managed Bedrock API key. MOSAIC keeps only this URI. MOSAIC and each gateway need Key Vault Secrets User on the vault. MOSAIC shows when the key ends, and you store each new one. API Management may take four hours to read it."}
                      >
                        <Input
                          value={secretUri}
                          onChange={(_, data) => setSecretUri(data.value)}
                          placeholder={governmentGateways
                            ? 'https://my-vault.vault.usgovcloudapi.net/secrets/bedrock-key'
                            : 'https://my-vault.vault.azure.net/secrets/bedrock-key'}
                        />
                      </Field>
                    )}
                    <DeclarationFields
                      drafts={bedrockDeclarations}
                      provider="awsBedrock"
                      onChange={setBedrockDeclarations}
                    />
                  </>
                )}
                {mode === 'anthropic' && (
                  <>
                    <GatewayChoice provider={anthropic.keyless ? 'anthropicKeyless' : 'anthropic'}
                      value={connection} onChange={chooseGateways} checked={endpointUrlChecked} />
                    <AnthropicEndpointFields
                      draft={anthropic}
                      signInChecked={signInChecked}
                      onChange={(draft) => {
                        if (draft.keyless && !anthropic.keyless) forgetKey()
                        setAnthropic(draft)
                      }}
                      keySource={keySource}
                      onKeySource={setKeySource}
                      apiKey={apiKey}
                      onApiKey={setApiKey}
                      keyMissing={apiKeyTouched && !apiKey.trim()}
                      secretUri={secretUri}
                      onSecretUri={setSecretUri}
                      government={governmentGateways}
                    />
                  </>
                )}
                {mode === 'openai' && (
                  <>
                    <GatewayChoice provider={openAi.keyless ? 'openAiKeyless' : 'openAi'}
                      value={connection} onChange={chooseGateways} checked={endpointUrlChecked} />
                    <OpenAiEndpointFields
                      draft={openAi}
                      signInChecked={signInChecked}
                      onChange={(draft) => {
                        if (draft.keyless && !openAi.keyless) forgetKey()
                        setOpenAi(draft)
                      }}
                      keySource={keySource}
                      onKeySource={setKeySource}
                      apiKey={apiKey}
                      onApiKey={setApiKey}
                      keyMissing={apiKeyTouched && !apiKey.trim()}
                      secretUri={secretUri}
                      onSecretUri={setSecretUri}
                      government={governmentGateways}
                    />
                  </>
                )}
                {mode === 'compatible' && (
                  <GatewayChoice provider="openAiCompatible" value={connection}
                    onChange={chooseGateways} checked={endpointUrlChecked} />
                )}
                {mode === 'compatible' && governmentGateways
                  ? <ProviderLeavesGovernmentNotice provider="openAiCompatible" url={endpointUrl} />
                  : (mode === 'vertex' || mode === 'compatible') && <BoundaryNotice vertex={mode === 'vertex'} />}
                {mode === 'vertex' && <>
                  <VertexEndpointFields value={vertex} onChange={setVertex} />
                </>}
                {mode === 'compatible' && (
                  <>
                    <Field label="Endpoint URL" required
                      hint="The provider’s public HTTPS address with its base path, such as https://api.groq.com/openai/v1. Leave out /chat/completions. MOSAIC uses /v1 if you give no path."
                      validationMessage={isOpenAiHost(endpointUrl)
                        ? "That's the OpenAI API. Register it on the OpenAI API tab."
                        : undefined}>
                      <Input
                        value={endpointUrl}
                        onChange={(_, data) => setEndpointUrl(data.value)}
                        placeholder="https://models.example.com/v1"
                      />
                    </Field>
                    <Field
                      label="Key Vault secret URI"
                      required
                      hint={compatibleSecret.hint}
                    >
                      <Input
                        value={secretUri}
                        onChange={(_, data) => setSecretUri(data.value)}
                        placeholder={compatibleSecret.placeholder}
                      />
                    </Field>
                    <DeclarationFields drafts={compatibleDeclarations} provider="openAiCompatible"
                      onChange={setCompatibleDeclarations} />
                  </>
                )}

                {mode === 'selfHosted' && <>
                  <SelfHostedModelFields draft={selfHosted} checked={selfHostedChecked} onChange={setSelfHosted} />
                  <DeclarationFields drafts={selfHostedModels} provider="openAiCompatible"
                    note="Enter each model’s exact ID, as the server lists it. You can declare more later."
                    onChange={setSelfHostedModels} />
                </>}

                <Field label="Display name" hint={mode === 'anthropic'
                  ? 'Tells this workspace apart from others you register, because every one has the same address.'
                  : mode === 'openai'
                    ? 'Tells this project apart from others you register, because projects share an address.'
                    : undefined}>
                  <Input value={name} onChange={(_, data) => setName(data.value)} />
                </Field>
                {mode !== 'selfHosted' && <EnvironmentPicker
                  catalog={catalog.data}
                  value={environment}
                  onChange={(value) => { setEnvironment(value); setEnvironmentTouched(true) }}
                  required
                  label="Environment"
                  suggestion={suggestionEnvironment}
                  validationMessage={environmentTouched && !environment ? 'Choose an environment.' : undefined}
                />}

                {registerOrigin === 'dialog' && register.isError && (
                  <div ref={registerErrorRef} tabIndex={-1}>
                    <ErrorState title={REGISTRATION_REFUSED} error={register.error} />
                  </div>
                )}
              </div>
            </GuidedRelease>
              <div className={styles.formActions}>
                <Button appearance="primary" type="submit" disabledFocusable={register.isPending}>
                  {register.isPending ? 'Registering…' : deployAfterRegistration ? 'Register and continue' : 'Register'}
                </Button>
                <Button appearance="secondary" disabled={register.isPending} onClick={requestClose}>Cancel registration</Button>
              </div>
          </form>
        )}
      </WorkspaceDialog>
      {deploying && !dialogOpen && <DeployModelWorkspace key={deploying.id} endpoint={deploying} onClose={() => setDeploying(null)} />}
      {workspace.mode === 'edit' && selected && new URLSearchParams(location.search).get('endpointEditor') !== 'environment' && <ModelEndpointEditor endpoint={selected}
        mutationKey={MODELS_PAGE_MUTATION_KEY} onClose={() => workspace.close()}
        onSaved={async (endpoint) => {
          completeWorkspaceNavigation(() => workspace.close(endpoint.id))
          onMessage(`Updated ${endpoint.name}. Nothing changed at the provider or gateway.`)
          await refresh()
        }} />}

      <RemovalDialog
        fallbackFocusRef={focusFallback}
        open={removing !== null}
        title={`Remove ${removing?.name ?? 'this endpoint'}?`}
        confirmLabel="Remove endpoint"
        refusalTitle="MOSAIC didn't remove this endpoint"
        pending={remove.isPending}
        error={remove.error}
        statusLabel={(status) =>
          PUBLICATION_STATUS_LABELS[status as PublicationStatus] ?? status
        }
        onConfirm={() => removing && remove.mutate(removing)}
        onCancel={() => setRemoving(null)}
      >
        {removing?.selfHosted ? (
          <>
            <Text block>
              MOSAIC deletes its record of this server, the{' '}
              {plural(removing.declaredDeployments?.length ?? 0, 'model')} declared on it and its
              approval for {removing.selfHosted.runtimeName}. Nothing changes on the server.
            </Text>
            <Text block>MOSAIC refuses while a model from it is still published.</Text>
          </>
        ) : removing && keyCheckCompany(removing.provider) ? (
          <>
            <Text block>
              MOSAIC deletes its record of this endpoint and the{' '}
              {plural(removing.declaredDeployments?.length ?? 0, 'model')} declared on it
              {removing.keyStoredByMosaic
                ? ', and the Key Vault secret it keeps the API key in'
                : ''}
              . Nothing changes at {keyCheckCompany(removing.provider)}: {isKeylessAnthropic(removing)
                ? 'your sign-in rule stays there until you remove it.'
                : isKeylessOpenAi(removing)
                ? 'your mappings stay there until you remove them.'
                : 'the key keeps working there until you delete it.'}
            </Text>
            <Text block>
              {isExternalModelProvider(removing.provider)
                ? 'MOSAIC refuses while a model from it is still published.'
                : 'MOSAIC refuses while a model from it is still published, on its own or in a model pool.'}
            </Text>
          </>
        ) : removing?.provider === 'awsBedrock' ? (
          <>
            <Text block>
              MOSAIC deletes its record of this endpoint and the{' '}
              {plural(removing.declaredDeployments?.length ?? 0, 'model')} declared on it
              {removing.keyStoredByMosaic
                ? ', and the Key Vault secret it keeps the Bedrock API key in'
                : ''}
              . Nothing changes in AWS: the key keeps working there until you delete it.
            </Text>
            <Text block>
              Model pools that are still drafts drop its models. MOSAIC refuses while a published
              model pool uses one of them.
            </Text>
          </>
        ) : (
          <>
            <Text block>
              MOSAIC deletes its record of this endpoint, its{' '}
              {removing ? plural(removing.inventory.deployments, 'synced model') : 'synced models'}{' '}
              and its sync history. Nothing changes in Azure: the resource and its deployments stay
              as they are.
            </Text>
            <Text block>
              Publication records from this endpoint that own nothing in API Management, such as
              drafts, are deleted with it. MOSAIC refuses while a model from it is still published,
              on its own or in a model pool.
            </Text>
          </>
        )}
      </RemovalDialog>
      {workspace.mode === 'edit' && selected && new URLSearchParams(location.search).get('endpointEditor') === 'environment' && (
        <ModelEndpointEnvironmentEditor
          mutationKey={MODELS_PAGE_MUTATION_KEY}
          endpoint={selected}
          onClose={() => workspace.close()}
          onSaved={async () => {
            completeWorkspaceNavigation(() => workspace.close(selected.id))
            onMessage(`Updated ${selected.name}'s environment.`)
            await refresh()
          }}
        />
      )}
    </>
  )
}

const modelSections = [
  { value: 'published', label: 'Published models', icon: <ArrowUploadRegular /> },
  { value: 'imported', label: 'Imported model APIs', icon: <ArrowDownloadRegular /> },
  { value: 'newModels', label: 'New models', icon: <SparkleRegular /> },
  { value: 'endpoints', label: 'Model endpoints', icon: <ServerRegular /> },
]

export function ModelsPage() {
  const pendingOperations = useIsMutating({ mutationKey: MODELS_PAGE_MUTATION_KEY })
  const location = useLocation()
  const navigate = useNavigate()
  const hasConsumedImportQueryRef = useRef(false)
  const [liveBanner, setLiveBannerState] = useState<{ text: string; key: number } | null>(null)
  const bannerKey = useRef(0)
  const setLiveBanner = useCallback((text: string | null) => {
    setLiveBannerState(text ? { text, key: ++bannerKey.current } : null)
  }, [])
  const params = useMemo(() => new URLSearchParams(location.search), [location.search])
  const [section, selectSection] = usePageSection(modelSections,
    params.has('import') ? 'imported' : params.get('register') === '1' ? 'endpoints' : 'published')
  const workspace = useWorkbenchLocation({ section })

  const requestedImportGatewayId = useMemo(
    () => new URLSearchParams(location.search).get('import'),
    [location.search],
  )

  useEffect(() => {
    const registrationRequested = params.get('register') === '1'
    if (registrationRequested || (requestedImportGatewayId && !hasConsumedImportQueryRef.current)) {
      if (requestedImportGatewayId) hasConsumedImportQueryRef.current = true
      const target = requestedImportGatewayId ? 'imported' : 'endpoints'
      const next = new URLSearchParams(location.search)
      next.delete('register')
      next.set('tab', target)
      next.set('mode', target === 'imported' ? 'import' : 'new')
      next.set('workbench', `${location.pathname}:${target}`)
      navigate({ pathname: location.pathname, search: `?${next}`, hash: location.hash }, { replace: true })
    }
    if (!requestedImportGatewayId) {
      hasConsumedImportQueryRef.current = false
    }
  }, [requestedImportGatewayId, params, location, navigate])

  function removeImportQueryIfPresent(importedId?: string) {
    const params = new URLSearchParams(location.search)
    params.delete('import')
    params.delete('mode')
    if (importedId) {
      params.set('selected', importedId)
      params.set('workbench', `${location.pathname}:imported`)
    }
    if (!params.has('selected')) params.delete('workbench')
    const nextSearch = params.toString()
    navigate(
      {
        pathname: location.pathname,
        search: nextSearch ? `?${nextSearch}` : '',
        hash: location.hash,
      },
      { replace: true },
    )
  }

  return (
    <section className={styles.page}>
      <PageHeader
        title="Models"
        description="Manage model publication, imported APIs, and provider endpoints."
      />

      {liveBanner && (
        <MessageBar key={liveBanner.key} intent="success" politeness="polite">
          <MessageBarBody>{liveBanner.text}</MessageBarBody>
        </MessageBar>
      )}

      {pendingOperations > 0 && <Text role="status">Finish the current operation before changing sections.</Text>}
      <SectionLayout label="Models" sections={modelSections} active={section}
        onSelect={(value) => { if (!pendingOperations) selectSection(value) }}>
        {section === 'published' && <PublishedModels onMessage={setLiveBanner} onPublish={() => workspace.open('publish')} />}
        {section === 'imported' && <ImportedModelApis onRemoved={setLiveBanner} onImport={() => workspace.open('import')} />}
        {section === 'newModels' && <NewModels />}
        {section === 'endpoints' && <ModelEndpoints onMessage={setLiveBanner} onReview={() => {
          const next = new URLSearchParams(location.search)
          next.set('tab', 'published')
          next.set('mode', 'publish')
          next.set('workbench', `${location.pathname}:published`)
          next.delete('selected')
          navigate({ pathname: location.pathname, search: `?${next}`, hash: location.hash })
        }} />}
      <PublishModelDialog
        open={section === 'published' && workspace.mode === 'publish'}
        mutationKey={MODELS_PAGE_MUTATION_KEY}
        onClose={() => workspace.close()}
        onPublished={setLiveBanner}
      />

      <ImportFromGatewayDialog
        kind="apis"
        mutationKey={MODELS_PAGE_MUTATION_KEY}
        open={section === 'imported' && workspace.mode === 'import'}
        initialGatewayId={requestedImportGatewayId}
        onClose={(importedId) => {
          removeImportQueryIfPresent(importedId)
        }}
        onImported={(count) =>
          setLiveBanner(
            `Imported ${count} model API${count === 1 ? '' : 's'}. MOSAIC recorded them as ` +
              'governed; API Management is unchanged.',
          )
        }
      />
      </SectionLayout>
    </section>
  )
}
