import {
  Badge,
  AnnounceProvider,
  Button,
  Checkbox,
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
  MessageBarTitle,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
  Text,
  Title3,
} from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import { creationContext, useEditContext } from '../change-review'
import { describeLimits } from '../entitlement-limits'
import { environmentBlockedVerdict, lookupCompatibility, useEnvironmentCatalog } from '../environments'
import { ENTITLEMENT_SUBJECT_KIND_LABELS, PRINCIPAL_KIND_LABELS } from '../labels'
import { runtimeConfig } from '../runtime-config'
import type {
  Gateway,
  GatewayRuntimeChoice,
  McpEndpoint,
  McpPublication,
  PublishAction,
  PublishedResourceKind,
  PublishPlan,
  PublishRun,
  PublishRunStatus,
  PublishStepStatus,
} from '../types'
import { ErrorState, Loading } from './AsyncState'
import { useFocusAwareAnnounce } from './useFocusAwareAnnounce'
import { PolicyCapabilityError } from './PolicyCapabilityFeedback'
import { ChangeReview, TechnicalExecution } from './ChangeReview'
import { GatewayRuntimePicker, azureManaged, runtimeRefusal, useGatewayRuntimes } from './GatewayRuntimePicker'
import { EnvironmentBadge } from './EnvironmentBadge'
import { ModelAccessRecovery } from './ModelAccessRecovery'
import { PolicyFacetItem } from './PolicyFacets'
import {
  WorkspaceDialog,
  WorkspaceDialogActions,
  WorkspaceDialogBody,
  WorkspaceDialogContent,
  WorkspaceDialogSurface,
} from './WorkspaceDialog'
import styles from './ImportFromGatewayDialog.module.css'
import mcpStyles from '../pages/McpsPage.module.css'

type Step = 'choose' | 'configure' | 'review' | 'apply'

type FormState = {
  displayName: string
  apiName: string
  apiPath: string
}

const actionLabels: Record<PublishAction, string> = {
  create: 'Create',
  update: 'Update',
  delete: 'Delete',
  noChange: 'No change',
}

const kindLabels: Record<PublishedResourceKind, string> = {
  gatewayApi: 'Gateway–API association',
  publicationBinding: 'APIM publication binding',
  namedValue: 'Named value',
  policyFragment: 'Policy fragment',
  backend: 'Backend',
  backendPool: 'Backend pool',
  api: 'API',
  apiOperation: 'Operation',
  apiPolicy: 'API policy',
  apiOperationPolicy: 'Operation policy',
  product: 'Product',
  productApi: 'Product link',
  subscription: 'Subscription',
}

const stepStatusLabels: Record<PublishStepStatus, string> = {
  pending: 'Not attempted',
  succeeded: 'Succeeded',
  failed: 'Failed',
  skipped: 'Skipped — replaced an existing resource, so it was left in place',
  rolledBack: 'Rolled back',
  rollbackFailed: 'Rollback failed',
}

const terminalRunStatuses: PublishRunStatus[] = [
  'succeeded',
  'failed',
  'rolledBack',
  'rollbackFailed',
  'interrupted',
]

function slug(value: string): string {
  const cleaned = value
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/^-+|-+$/g, '')
  return cleaned || 'server'
}

function defaultsFor(endpoint: McpEndpoint | null): FormState {
  const name = endpoint?.name ?? ''
  const base = slug(name)
  return {
    displayName: name,
    apiName: base ? `mosaic-mcp-${base}` : '',
    apiPath: base ? `mosaic/mcp/${base}` : '',
  }
}

// API Management adds /mcp to a backend's URL when it forwards a call, so the API points the backend
// at the server's URL without its final /mcp, and refuses a server it couldn't reach that way.
function backendUrlBlocker(url: string): string | null {
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return null
  }
  if (parsed.search || parsed.hash) {
    return "MOSAIC can't publish an MCP server registered with a query string or fragment. Register it by a URL without one."
  }
  if (parsed.pathname.replace(/\/+$/, '').split('/').pop() !== 'mcp') {
    return 'MOSAIC can publish an MCP server only if its URL ends in /mcp, because API Management adds /mcp when it forwards a call. Register its Streamable HTTP endpoint that ends in /mcp.'
  }
  return null
}

function endpointBlockers(endpoint: McpEndpoint | null): string[] {
  if (!endpoint) return []
  const reasons: string[] = []
  if (endpoint.authMode === 'apiKey') {
    reasons.push("MOSAIC can't publish an MCP server that needs an API key yet.")
  }
  if (endpoint.authMode === 'managedIdentity' && !endpoint.resourceAudience) {
    reasons.push('Managed identity publishing needs the backend token audience on the registered server.')
  }
  if (endpoint.capabilities.transportType === 'sse') {
    reasons.push('SSE servers cannot be published. Register a Streamable HTTP endpoint instead.')
  }
  if (endpoint.status === 'unsupportedTransport') {
    reasons.push('This server answered with a transport MOSAIC cannot publish.')
  }
  if (endpoint.status === 'unsupportedProtocol') {
    reasons.push('This server speaks an MCP protocol version MOSAIC cannot publish.')
  }
  const backendUrl = backendUrlBlocker(endpoint.endpoint)
  if (backendUrl) reasons.push(backendUrl)
  return reasons
}

function RunResult({ run }: { run: PublishRun }) {
  const orphans = run.orphanedResources ?? []
  return (
    <div className={styles.nameCell}>
      {run.status === 'interrupted' && (
        <MessageBar intent="warning">
          <MessageBarBody>
            <MessageBarTitle>Apply interrupted — runtime state unknown</MessageBarTitle>
            Some changes may have reached API Management. Gateway access is not confirmed.
            Reconcile this run before attempting another apply.
          </MessageBarBody>
        </MessageBar>
      )}
      {run.status === 'interrupted' && <ModelAccessRecovery publicationId={run.publicationId} runId={run.id} target="mcp" />}
      {run.status === 'failed' && (
        <MessageBar intent="error">
          <MessageBarBody>Apply failed. The gateway should deny calls until this MCP publication is applied again.</MessageBarBody>
        </MessageBar>
      )}
      {run.status === 'succeeded' && (
        <MessageBar intent={runtimeConfig.authMode === 'local' ? 'warning' : 'success'}>
          <MessageBarBody>
            {runtimeConfig.authMode === 'local'
              ? 'Local development service reported completion; live APIM apply is not verified.'
              : 'The service reports the MCP plan applied. Allow for gateway propagation; live invocation is not verified.'}
          </MessageBarBody>
        </MessageBar>
      )}
      {(run.status === 'rollbackFailed' || orphans.length > 0) && (
        <MessageBar intent="error">
          <MessageBarBody>
            <MessageBarTitle>Resources left behind in API Management</MessageBarTitle>
            These resources were left behind in API Management:{' '}
            {orphans.map((resource) => resource.name).join(', ') || 'unknown resources'}.
          </MessageBarBody>
        </MessageBar>
      )}
      {run.errors.map((error) => (
        <MessageBar key={error} intent="error">
          <MessageBarBody>{error}</MessageBarBody>
        </MessageBar>
      ))}
      <div className={styles.tableScroll}>
        <Table size="small" aria-label="MCP publish run steps">
          <TableHeader>
            <TableRow>
              <TableHeaderCell>Resource</TableHeaderCell>
              <TableHeaderCell>Action</TableHeaderCell>
              <TableHeaderCell>Status</TableHeaderCell>
            </TableRow>
          </TableHeader>
          <TableBody>
            {run.steps.map((step, index) => (
              <TableRow key={`${step.kind}-${step.name}-${step.stage ?? 'default'}-${index}`}>
                <TableCell>
                  <div className={styles.nameCell}>
                    <Text weight="semibold">{kindLabels[step.kind]}</Text>
                    <Text size={200}>{step.name}</Text>
                    {step.stage && <Text size={200}>Stage: {step.stage}</Text>}
                  </div>
                </TableCell>
                <TableCell>{actionLabels[step.action]}</TableCell>
                <TableCell>
                  {stepStatusLabels[step.status]}
                  {step.error ? <Text block size={200}>{step.error}</Text> : null}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  )
}

function McpAccessReview({ plan }: { plan: PublishPlan }) {
  const api = useMosaicApi()
  const snapshot = plan.mcpAccessSnapshot
  const principals = useQuery({
    queryKey: ['principals'],
    queryFn: () => api.listPrincipals(),
    enabled: Boolean(snapshot),
  })
  if (!snapshot) return null
  const subjectKindLabel = (subject: (typeof snapshot.grants)[number]['subject']) => {
    const principal = principals.data?.find((item) => item.id === subject.id)
    return principal ? PRINCIPAL_KIND_LABELS[principal.kind] : ENTITLEMENT_SUBJECT_KIND_LABELS[subject.kind]
  }
  return (
    <section className={styles.nameCell} aria-label="MCP access review">
      <Title3 as="h3">MCP access changes</Title3>
      <Text>
        This plan applies the complete target grant set for this MCP server. The gateway enforces
        {snapshot.azureCloud === 'government' ? ' subscription keys' : ' Entra tokens'} and per-grant call limits; MCP token limits are not supported.
      </Text>
      {snapshot.azureCloud === 'government' && <Text>
        Azure Government needs direct grants and a key-enabled cost center. Initial keys are prepared only after this reviewed plan applies successfully.
      </Text>}
      <Text size={200}>Access version: {plan.previousAccessVersion ?? 'none'} → {snapshot.version}</Text>
      {snapshot.azureCloud !== 'government' && <><Text size={200}>Audience: {snapshot.audience}</Text>
      <Text size={200}>Delegated scope: api://{snapshot.audience}/{snapshot.delegatedScope}</Text>
      <Text size={200}>Application role: {snapshot.applicationRole}</Text></>}
      <Text size={200}>
        {snapshot.modelCaller
          ? `Model-calling identity: ${snapshot.modelCaller.displayName} · ${snapshot.modelCaller.objectId}. The server receives each call's reference to pass on to its model calls.`
          : 'Model-calling identity: none.'}
      </Text>
      <Text size={200}>The identity this server uses when it calls a model.</Text>
      {snapshot.grants.length === 0 ? (
        <Text>No grants are in this target. The gateway will deny callers.</Text>
      ) : (
        <div className={styles.tableScroll}>
          <Table size="small" aria-label="All target MCP grants">
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Subject</TableHeaderCell>
                <TableHeaderCell>Target access</TableHeaderCell>
                <TableHeaderCell>Grant path</TableHeaderCell>
                <TableHeaderCell>Call limits</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {snapshot.grants.map((grant) => (
                <TableRow key={grant.entitlementId}>
                  <TableCell>
                    <Text block weight="semibold">{grant.displayName}</Text>
                    <Text block size={200}>{subjectKindLabel(grant.subject)} · {grant.objectId}</Text>
                    <Text block size={200}>Grant: {grant.entitlementId}</Text>
                  </TableCell>
                  <TableCell>{grant.enabled ? 'Enabled' : 'Disabled — revoke at the gateway'}</TableCell>
                  <TableCell>{grant.subject.kind === 'securityGroup' ? 'Security group' : 'Direct'}</TableCell>
                  <TableCell>
                    {describeLimits({ enforcement: grant.enforcement }).map((limit) => (
                      <Text block key={limit}>{limit}</Text>
                    ))}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  )
}

type PublishMcpServerDialogProps = {
  open: boolean
  surface?: 'dialog' | 'workspace'
  initialEndpointId?: string | null
  mutationKey?: readonly unknown[]
  onClose: () => void
  onPublished: (message: string) => void
  initialReview?: {
    publication: McpPublication
    plan: PublishPlan
    message?: string
  } | null
}

// Commit the opening step before Fluent focuses it. Retain that session during the close animation;
// the next opening gets fresh state, including when it reviews the same publication again.
export function PublishMcpServerDialog({ open, mutationKey, onClose, onPublished, initialReview, surface = 'dialog', initialEndpointId }: PublishMcpServerDialogProps) {
  const review = initialReview ?? null
  const [session, setSession] = useState({ open, review, key: 0 })
  if (open && (!session.open || review !== session.review)) {
    setSession({ open, review, key: session.key + 1 })
  } else if (!open && session.open) {
    setSession({ ...session, open })
  }
  return (
    <PublishMcpServerSession key={session.key} open={open} mutationKey={mutationKey} initialReview={session.review}
      surface={surface} initialEndpointId={initialEndpointId}
      onClose={onClose} onPublished={onPublished} />
  )
}

function PublishMcpServerSession({ open, mutationKey, onClose, onPublished, initialReview, surface, initialEndpointId }: PublishMcpServerDialogProps) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const [step, setStep] = useState<Step>(initialReview ? 'review' : 'choose')
  const [gatewayId, setGatewayId] = useState(initialReview?.publication.gatewayId ?? '')
  const [runtimeChoice, setRuntimeChoice] = useState<GatewayRuntimeChoice>(
    initialReview?.publication.runtimeTarget ?? azureManaged,
  )
  const [endpointId, setEndpointId] = useState(initialEndpointId ?? '')
  const [form, setForm] = useState<FormState>(() => defaultsFor(null))
  const [publication, setPublication] = useState<McpPublication | null>(initialReview?.publication ?? null)
  const [plan, setPlan] = useState<PublishPlan | null>(initialReview?.plan ?? null)
  const [reviewMessage, setReviewMessage] = useState(initialReview?.message ?? '')
  const [runId, setRunId] = useState('')
  const [refreshError, setRefreshError] = useState<Error | null>(null)
  const [invalidPlan, setInvalidPlan] = useState(false)
  const [editContext, setEditContext] = useEditContext(initialReview?.publication.id)
  const [configurationChanged, setConfigurationChanged] = useState(false)
  const appliedGatewayRef = useRef(false)
  const notifiedRunRef = useRef('')
  const reviewingExistingPlan = Boolean(initialReview)

  const gateways = useQuery({
    queryKey: ['gateways'],
    queryFn: () => api.listGateways(),
    enabled: open && !reviewingExistingPlan,
  })
  const gatewayOptions: Gateway[] = useMemo(() => gateways.data ?? [], [gateways.data])
  const catalog = useEnvironmentCatalog()
  const selectedGateway = gatewayOptions.find((gateway) => gateway.id === gatewayId)
  const runtimes = useGatewayRuntimes(gatewayId, open && !initialReview)
  const localId = runtimeChoice.kind === 'selfHosted' ? runtimeChoice.runtimeId : null
  const localRuntime = runtimes.data?.find((item) => item.id === localId)
  const runtimeUnavailable = Boolean(localId &&
    (!localRuntime || runtimes.isError || runtimeRefusal(selectedGateway, localRuntime)))

  useEffect(() => {
    if (!open || reviewingExistingPlan) {
      appliedGatewayRef.current = false
      return
    }
    if (!appliedGatewayRef.current && gatewayOptions.length > 0) {
      appliedGatewayRef.current = true
      setGatewayId(gatewayOptions.find((gateway) => gateway.managementMode === 'manage')?.id ?? '')
    }
  }, [gatewayOptions, open, reviewingExistingPlan])

  const endpoints = useQuery({
    queryKey: ['mcp-endpoints'],
    queryFn: () => api.listMcpEndpoints(),
    enabled: open && !reviewingExistingPlan,
  })
  const capability = useQuery({
    queryKey: ['mcp-publishing-capability', gatewayId],
    queryFn: () => api.getMcpPublishingCapability(gatewayId),
    enabled: open && !reviewingExistingPlan && gatewayId !== '',
  })
  const endpoint = (endpoints.data ?? []).find((item) => item.id === endpointId) ?? null
  function blockersFor(candidate: McpEndpoint | null) {
    const blockers = endpointBlockers(candidate)
    if (localId && candidate && (candidate.authMode !== 'managedIdentity'
      || candidate.capabilities.transportType !== 'streamable' || !candidate.resourceAudience)) {
      blockers.push('Self-hosted publishing requires Streamable HTTP and a workload identity audience.')
    }
    return blockers
  }
  const localBlockers = blockersFor(endpoint)
  const selectedEnvironmentVerdict = lookupCompatibility(catalog.data, selectedGateway?.environment, endpoint?.environment)
  const environmentBlocked = selectedEnvironmentVerdict?.level === 'blocked'

  useEffect(() => {
    if (!endpoint) return
    setForm(defaultsFor(endpoint))
  }, [endpoint])

  const createAndPlan = useMutation({
    mutationKey,
    mutationFn: async () => {
      if (!endpoint) throw new Error('Choose an MCP server before reviewing the plan.')
      if (runtimeUnavailable || localBlockers.length) {
        throw new Error('Review the selected MCP server and runtime before requesting a plan.')
      }
      const apiName = form.apiName.trim()
      const apiPath = form.apiPath.trim()
      const displayName = form.displayName.trim() || endpoint.name
      // Reuse the draft an earlier attempt in this dialog created, so going back or retrying a
      // failed plan doesn't collide with it. Names that shape API Management resources can't be
      // edited in place, so a draft that no longer matches the form is replaced. It was never
      // applied, and the service refuses the delete if it owns gateway state.
      let draft = publication
      if (
        draft &&
        (draft.gatewayId !== gatewayId ||
          draft.mcpEndpointId !== endpoint.id ||
          (draft.runtimeTarget?.kind === 'selfHosted' ? draft.runtimeTarget.runtimeId : null) !== localId ||
          draft.apiName !== apiName ||
          draft.apiPath !== apiPath)
      ) {
        await api.deleteMcpPublication(draft.id)
        setPublication(null)
        draft = null
      }
      if (draft && draft.displayName !== displayName) {
        draft = await api.updateMcpPublication(draft.id, { displayName })
        setPublication(draft)
      }
      if (!draft) {
        draft = await api.createMcpPublication({
          gatewayId,
          mcpEndpointId: endpoint.id,
          displayName: form.displayName.trim() || undefined,
          apiName: apiName || undefined,
          apiPath: apiPath || undefined,
          ...(localId ? { runtimeTarget: runtimeChoice } : {}),
        })
        setPublication(draft)
      }
      const createdPlan = await api.planMcpPublication(draft.id)
      return { created: draft, createdPlan }
    },
    onSuccess: ({ created, createdPlan }) => {
      setEditContext(creationContext(createdPlan))
      setPublication(created)
      setPlan(createdPlan)
      setReviewMessage('')
      setInvalidPlan(false)
      setRefreshError(null)
      setStep('review')
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['mcp-publications'] })
    },
  })

  const refreshedRunRef = useRef('')
  const refreshTerminalRun = useCallback((completedRun: PublishRun) => {
    if (!terminalRunStatuses.includes(completedRun.status) || refreshedRunRef.current === completedRun.id) return
    refreshedRunRef.current = completedRun.id
    for (const key of ['mcp-publications', 'mcp-servers', 'entitlements', 'entitlement-connection']) {
      void queryClient.invalidateQueries({ queryKey: [key] })
    }
  }, [queryClient])

  const apply = useMutation({
    mutationKey,
    mutationFn: async () => {
      if (!publication || !plan) throw new Error('Review the plan before applying it.')
      return await api.applyMcpPublication(publication.id, plan.id)
    },
    onSuccess: (run) => {
      setRunId(run.id)
      setReviewMessage('')
      setStep('apply')
      // Mutation callbacks survive a keyed-session unmount; a terminal apply must still refresh caches.
      if (terminalRunStatuses.includes(run.status)) refreshTerminalRun(run)
      else void queryClient.invalidateQueries({ queryKey: ['mcp-publications'] })
    },
    onError: async (error) => {
      if (!publication || (error as { status?: number }).status !== 409) return
      if (environmentBlockedVerdict(error)) return
      setInvalidPlan(true)
      setReviewMessage(error instanceof Error ? error.message : 'The publish plan is stale.')
      try {
        const freshPlan = await api.planMcpPublication(publication.id)
        setPlan(freshPlan)
        setInvalidPlan(false)
        setStep('review')
      } catch (refreshFailure) {
        setRefreshError(refreshFailure instanceof Error ? refreshFailure : new Error('Unable to refresh this plan. Close and review again.'))
      }
      void queryClient.invalidateQueries({ queryKey: ['mcp-publications'] })
    },
  })
  const applyError =
    apply.error && ((apply.error as { status?: number }).status !== 409 || environmentBlockedVerdict(apply.error)) ? apply.error : null
  const refreshEvidence = useMutation({
    mutationFn: () => api.planMcpPublication(publication!.id),
    onSuccess: (freshPlan) => {
      setPlan(freshPlan)
      setInvalidPlan(false)
      setRefreshError(null)
    },
    onError: (error) => { setInvalidPlan(true); setRefreshError(error) },
  })

  const run = useQuery({
    queryKey: ['mcp-publish-run', publication?.id, runId],
    queryFn: () => api.getMcpPublishRun(publication!.id, runId),
    enabled: Boolean(open && publication && runId),
    refetchInterval: (query) =>
      query.state.data && terminalRunStatuses.includes(query.state.data.status) ? false : 1000,
  })
  const currentRun = run.data ?? apply.data ?? null

  useEffect(() => {
    if (currentRun && terminalRunStatuses.includes(currentRun.status) && notifiedRunRef.current !== currentRun.id) {
      notifiedRunRef.current = currentRun.id
      refreshTerminalRun(currentRun)
      // Closed sessions still refresh terminal results, but must not announce completion.
      if (open && currentRun.status === 'succeeded') {
        onPublished(runtimeConfig.authMode === 'local'
          ? 'Local development service reported completion. Live APIM apply is not verified.'
          : 'The service reports the MCP plan applied. Allow for APIM propagation; live invocation is not verified.')
      }
    }
  }, [currentRun, onPublished, open, refreshTerminalRun])

  // Step changes remove the focused control. Move to the new step or outcome so focus and Escape
  // stay inside the modal, but leave initial focus to Fluent and don't interrupt an edited field.
  const stepRef = useRef<HTMLElement>(null)
  const outcomeRef = useRef<HTMLDivElement>(null)
  const announcement = useFocusAwareAnnounce(outcomeRef)
  const finishedRun = currentRun && terminalRunStatuses.includes(currentRun.status) ? currentRun : null
  const outcome = {
    choose: null,
    configure: createAndPlan.error,
    review: apply.error,
    apply: finishedRun?.id ?? null,
  }[step]
  const shownRef = useRef({ step, outcome })
  useLayoutEffect(() => {
    if (!open) return
    const shown = shownRef.current
    shownRef.current = { step, outcome }
    // Retrying clears the outcome; the busy button keeps focus until there is a new result.
    if (step === shown.step && (outcome === null || Object.is(outcome, shown.outcome))) return
    if (document.activeElement?.matches('input, select, textarea')) return
    const target = outcomeRef.current ?? stepRef.current
    target?.focus()
  }, [open, step, outcome])

  const canConfigure = Boolean(
    gatewayId &&
    endpoint &&
    capability.data?.supported &&
    localBlockers.length === 0 &&
    !environmentBlocked && !runtimeUnavailable,
  )
  const canReview = Boolean(form.apiName.trim() && form.apiPath.trim()
    && !environmentBlocked && !runtimeUnavailable && !localBlockers.length)
  const missingAccessReview = Boolean(plan && !plan.mcpAccessSnapshot)
  const createEnvironmentBlocked = environmentBlockedVerdict(createAndPlan.error)
  const applyEnvironmentBlocked = environmentBlockedVerdict(apply.error)
  const nothingToApply = Boolean(
    plan && plan.steps.length > 0 && plan.steps.every((planStep) => planStep.action === 'noChange'),
  )

  const workspace = surface === 'workspace'
  const Surface = workspace ? WorkspaceDialogSurface : DialogSurface
  const Body = workspace ? WorkspaceDialogBody : DialogBody
  const Content = workspace ? WorkspaceDialogContent : DialogContent
  const Actions = workspace ? WorkspaceDialogActions : DialogActions
  const pending = createAndPlan.isPending || apply.isPending || (step === 'apply' && (!currentRun || currentRun.status === 'running'))
  const title = initialReview ? 'Review MCP access' : 'Publish an MCP server'
  const renderContent = (requestClose: () => void) => (
      <Surface onChangeCapture={() => setConfigurationChanged(true)}>
        <Body>
          {!workspace && <DialogTitle>{title}</DialogTitle>}
          <Content>
            <div className={styles.intro}>
              <Text>Plan the API Management resources first, then explicitly apply the plan.</Text>
              <Text>Preview the changes MOSAIC would apply. Nothing changes until you apply all pending changes.</Text>
              <Text ref={stepRef} tabIndex={-1} size={200}>Step {['choose', 'configure', 'review', 'apply'].indexOf(step) + 1} of 4</Text>
            </div>

            {step === 'choose' && (
              <div className={workspace ? mcpStyles.editorForm : styles.nameCell}>
                <Field label="Gateway">
                  <Select
                    aria-label="Gateway"
                    value={gatewayId}
                    onChange={(event) => setGatewayId(event.target.value)}
                  >
                    {gatewayOptions.length === 0 && <option value="">No gateways registered</option>}
                    {gatewayOptions.map((gateway) => (
                      <option
                        key={gateway.id}
                        value={gateway.id}
                        disabled={gateway.managementMode !== 'manage'}
                      >
                        {gateway.name}
                        {gateway.managementMode !== 'manage'
                          ? ' — switch to managed mode and verify write access first'
                          : ''}
                      </option>
                    ))}
                  </Select>
                </Field>
                {selectedGateway && <GatewayRuntimePicker gateway={selectedGateway} choice={runtimeChoice}
                  onChange={setRuntimeChoice}
                  runtimes={runtimes} path="mcp" />}
                {gateways.isPending && <Loading label="Loading gateways" />}
                {selectedGateway && (
                  <Text size={200}>
                    Gateway environment:{' '}
                    <EnvironmentBadge azureCloud={selectedGateway.azureCloud ?? 'commercial'} environment={selectedGateway.environment} catalog={catalog.data} size="small" />
                  </Text>
                )}
                {gateways.isError && <ErrorState error={gateways.error} />}
                {capability.isPending && gatewayId && <Loading label="Checking gateway capability" />}
                {capability.isError && <ErrorState error={capability.error} />}
                {capability.data?.reasons.map((reason) => (
                  <MessageBar key={reason} intent="error">
                    <MessageBarBody><MessageBarTitle>Gateway cannot publish MCP servers</MessageBarTitle>{reason}</MessageBarBody>
                  </MessageBar>
                ))}
                {capability.data?.warnings.map((warning) => (
                  <MessageBar key={warning} intent="warning">
                    <MessageBarBody><MessageBarTitle>Capability warning</MessageBarTitle>{warning}</MessageBarBody>
                  </MessageBar>
                ))}
                {endpoints.isPending && <Loading label="Loading registered MCP servers" />}
                {endpoints.isError && <ErrorState error={endpoints.error} />}
                {endpoints.data && endpoints.data.length === 0 && (
                  <Text>No registered MCP servers are available. Register a server before publishing it.</Text>
                )}
                {endpoints.data && endpoints.data.length > 0 && (
                  <div className={styles.tableScroll}>
                    <Table size="small" aria-label="Publishable MCP servers">
                      <TableHeader>
                        <TableRow>
                          <TableHeaderCell>Choose</TableHeaderCell>
                          <TableHeaderCell>Server</TableHeaderCell>
                          <TableHeaderCell>Publishing readiness</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {endpoints.data.map((item) => {
                          const blockers = blockersFor(item)
                          const environmentVerdict = lookupCompatibility(catalog.data, selectedGateway?.environment, item.environment)
                          const blockedByEnvironment = environmentVerdict?.level === 'blocked'
                          const warningByEnvironment = environmentVerdict?.level === 'warning'
                          return (
                            <TableRow key={item.id}>
                              <TableCell>
                                <Checkbox
                                  aria-label={`Publish ${item.name}`}
                                  checked={endpointId === item.id}
                                  disabled={blockers.length > 0 || blockedByEnvironment}
                                  onChange={(_, data) => setEndpointId(data.checked ? item.id : '')}
                                />
                              </TableCell>
                              <TableCell>
                                <div className={styles.nameCell}>
                                  <Text weight="semibold">{item.name}</Text>
                                  <Text size={200}>{item.endpoint}</Text>
                                  <Text size={200}>{item.inventory.tools} tools · {item.authMode}</Text>
                                  <Text size={200}>
                                    Server environment:{' '}
                                    <EnvironmentBadge azureCloud={item.azureCloud ?? 'commercial'} environment={item.environment} catalog={catalog.data} size="small" />
                                  </Text>
                                </div>
                              </TableCell>
                              <TableCell>
                                {blockers.length === 0 && !blockedByEnvironment ? (
                                  <Badge appearance="tint">Ready to plan</Badge>
                                ) : (
                                  <div className={styles.nameCell}>
                                    <Badge appearance="tint" color="warning">Not publishable</Badge>
                                    {blockers.map((reason) => <Text key={reason} size={200}>{reason}</Text>)}
                                    {blockedByEnvironment && <Text size={200}>{environmentVerdict.reason}</Text>}
                                  </div>
                                )}
                                {warningByEnvironment && <Text block size={200}>{environmentVerdict.reason}</Text>}
                              </TableCell>
                            </TableRow>
                          )
                        })}
                      </TableBody>
                    </Table>
                  </div>
                )}
              </div>
            )}

            {step === 'configure' && (
              <div className={workspace ? mcpStyles.editorForm : styles.nameCell}>
                <Text size={200}>
                  Defaults are shown below. Leave a field unchanged to use the computed publication names.
                </Text>
                <Field label="Display name">
                  <Input value={form.displayName} onChange={(_, data) => setForm({ ...form, displayName: data.value })} />
                </Field>
                <Field label="API name" required>
                  <Input value={form.apiName} onChange={(_, data) => setForm({ ...form, apiName: data.value })} />
                </Field>
                <Field label="API path" required>
                  <Input value={form.apiPath} onChange={(_, data) => setForm({ ...form, apiPath: data.value })} />
                </Field>
                {createAndPlan.isError && (
                  <AnnounceProvider value={announcement}><div ref={outcomeRef} tabIndex={-1}>
                    {createEnvironmentBlocked ? (
                      <MessageBar intent="error">
                        <MessageBarBody>
                          <MessageBarTitle>Environment rules block this publication</MessageBarTitle>
                          {createEnvironmentBlocked.reason}
                        </MessageBarBody>
                      </MessageBar>
                    ) : (
                      <PolicyCapabilityError title="Unable to save or plan MCP publication"
                        error={createAndPlan.error} announcementKey={createAndPlan.submittedAt} />
                    )}
                  </div></AnnounceProvider>
                )}
              </div>
            )}

            {step === 'review' && plan && (
              <div className={styles.nameCell}>
                {reviewMessage && (
                  <AnnounceProvider value={announcement}><div ref={applyError ? undefined : outcomeRef} tabIndex={-1}>
                    <MessageBar intent="warning">
                      <MessageBarBody>
                        <MessageBarTitle>MOSAIC didn't apply the plan you reviewed</MessageBarTitle>
                        {reviewMessage}
                        {!invalidPlan && (
                          <Text block>MOSAIC has already re-planned. Review the fresh plan below before you apply it.</Text>
                        )}
                      </MessageBarBody>
                    </MessageBar>
                  </div></AnnounceProvider>
                )}
                {nothingToApply && (
                  <MessageBar intent="info">
                    <MessageBarBody>This plan lists no resource operations. Shared MCP discovery may still be checked and repaired during apply; gateway behavior is not live-verified.</MessageBarBody>
                  </MessageBar>
                )}
                <ChangeReview plan={plan} context={editContext}
                  onEvidenceRecorded={() => refreshEvidence.mutate()} />
                {plan.warnings.map((warning) => (
                  <MessageBar key={warning} intent="warning" layout="multiline">
                    <MessageBarBody><MessageBarTitle>Plan warning</MessageBarTitle>{warning}</MessageBarBody>
                  </MessageBar>
                ))}
                {missingAccessReview && (
                  <MessageBar intent="error">
                    <MessageBarBody>The MCP access snapshot is missing. Close and request a fresh plan; access changes cannot be applied without reviewing all target grants.</MessageBarBody>
                  </MessageBar>
                )}
                <TechnicalExecution plan={plan}>
                <McpAccessReview plan={plan} />
                <Title3 as="h3">Plan steps</Title3>
                <div className={styles.tableScroll}>
                  <Table size="small" aria-label="MCP publish plan steps">
                    <TableHeader>
                      <TableRow>
                        <TableHeaderCell>Resource</TableHeaderCell>
                        <TableHeaderCell>Action</TableHeaderCell>
                        <TableHeaderCell>Reason</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {plan.steps.map((planStep, index) => (
                        <TableRow key={`${planStep.kind}-${planStep.name}-${planStep.stage ?? 'default'}-${index}`}>
                          <TableCell>
                            {kindLabels[planStep.kind]} · {planStep.name}
                            {planStep.stage && <Text block size={200}>Stage: {planStep.stage}</Text>}
                          </TableCell>
                          <TableCell><Badge appearance="tint">{actionLabels[planStep.action]}</Badge></TableCell>
                          <TableCell>{planStep.reason}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
                {plan.facets.length > 0 && (
                  <>
                    <Title3 as="h3">Policy facets</Title3>
                    <ul>
                      {plan.facets.map((facet, index) => (
                        <PolicyFacetItem key={`${facet.element}-${index}`} facet={facet} />
                      ))}
                    </ul>
                  </>
                )}
                </TechnicalExecution>
                {applyError && (
                  <AnnounceProvider value={announcement}><div ref={outcomeRef} tabIndex={-1}>
                    {applyEnvironmentBlocked ? (
                      <MessageBar intent="error">
                        <MessageBarBody>
                          <MessageBarTitle>Environment rules block this publication</MessageBarTitle>
                          {applyEnvironmentBlocked.reason}
                        </MessageBarBody>
                      </MessageBar>
                    ) : <PolicyCapabilityError title="Unable to apply MCP publication" error={applyError} announcementKey={apply.submittedAt} />}
                  </div></AnnounceProvider>
                )}
                {refreshError && <ErrorState context="action" title="Unable to refresh the MCP publish plan" error={refreshError} announcementKey={apply.submittedAt} />}
              </div>
            )}

            {step === 'apply' && (
              <div className={styles.nameCell}>
                {!currentRun || currentRun.status === 'running' ? <Loading label="Applying MCP publish plan" /> : null}
                {run.isError && <ErrorState title="Unable to refresh the MCP publish run" error={run.error} announcementKey={`${runId}:${run.error.message}`} />}
                {currentRun && (
                  <AnnounceProvider value={announcement}><div ref={finishedRun ? outcomeRef : undefined} tabIndex={-1}>
                    <RunResult run={currentRun} />
                  </div></AnnounceProvider>
                )}
              </div>
            )}
          </Content>
          <Actions className={plan?.runtimeReview ? styles.runtimeReviewActions : undefined}>
            <Button appearance="secondary" onClick={requestClose}>Close</Button>
            {step === 'configure' && <Button appearance="secondary" disabled={workspace && pending} onClick={() => setStep('choose')}>{workspace ? 'Previous step' : 'Back'}</Button>}
            {step === 'review' && !reviewingExistingPlan && <Button appearance="secondary" disabled={workspace && pending} onClick={() => setStep('configure')}>{workspace ? 'Previous step' : 'Back'}</Button>}
            {step === 'choose' && (
              <Button appearance="primary" disabled={!canConfigure} onClick={() => setStep('configure')}>Configure</Button>
            )}
            {step === 'configure' && (
              <Button
                appearance="primary"
                disabled={!canReview}
                disabledFocusable={createAndPlan.isPending}
                onClick={() => {
                  apply.reset()
                  createAndPlan.mutate()
                }}
              >
                {createAndPlan.isPending ? 'Creating plan…' : 'Review plan'}
              </Button>
            )}
            {step === 'review' && (
              <Button appearance="primary" disabled={invalidPlan || missingAccessReview || nothingToApply || refreshEvidence.isPending || Boolean(plan?.runtimeReview?.blockers.length)}
                disabledFocusable={apply.isPending} onClick={() => apply.mutate()}>
                {apply.isPending ? 'Applying…' : 'Apply all pending changes'}
              </Button>
            )}
            {step === 'review' && plan?.runtimeReview && <Button disabledFocusable={refreshEvidence.isPending}
              onClick={() => { if (!refreshEvidence.isPending) refreshEvidence.mutate() }}>Refresh evidence</Button>}
          </Actions>
        </Body>
      </Surface>
  )
  return workspace ? (
    <WorkspaceDialog open={open} title={title}
      description="Prepare and review gateway changes before applying them."
      onOpenChange={(_, data) => !data.open && onClose()}
      dirty={(Boolean(endpointId) || configurationChanged) && step !== 'apply'} pending={pending}>
      {renderContent}
    </WorkspaceDialog>
  ) : (
    <Dialog open={open} onOpenChange={(_, data) => !data.open && onClose()}>
      {renderContent(onClose)}
    </Dialog>
  )
}
