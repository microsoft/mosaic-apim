import {
  Badge,
  AnnounceProvider,
  Button,
  Checkbox,
  Dialog,
  DialogBody,
  DialogSurface,
  DialogTitle,
  Field,
  Input,
  Link,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Select,
  Switch,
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
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMosaicApi } from '../api'
import { creationContext, useEditContext } from '../change-review'
import { environmentBlockedVerdict, useEnvironmentCatalog } from '../environments'
import { isGatewayPolicyCapabilities } from '../policy-capabilities'
import { CANNOT_INVOKE, NOT_CONFIRMED, checkFreshness, runtimeVerdict } from '../runtime-access'
import { runtimeConfig } from '../runtime-config'
import type {
  ApiShape,
  Gateway,
  GatewayRuntimeChoice,
  PublishedResourceKind,
  Publication,
  PublishableModel,
  PublishAction,
  PublishPlan,
  PublishRun,
  PublishRunStatus,
  PublishStepStatus,
  PolicyCapability,
  TokenEnforcement,
} from '../types'
import { ErrorState, Loading } from './AsyncState'
import { useFocusAwareAnnounce } from './useFocusAwareAnnounce'
import { PolicyCapabilityError } from './PolicyCapabilityFeedback'
import { ChangeReview, TechnicalExecution } from './ChangeReview'
import { GatewayRuntimePicker, azureManaged, runtimeRefusal, useGatewayRuntimes } from './GatewayRuntimePicker'
import { EnvironmentBadge } from './EnvironmentBadge'
import { PolicyFacetItem } from './PolicyFacets'
import { ModelAccessReview } from './ModelAccessReview'
import { ModelAccessRecovery } from './ModelAccessRecovery'
import { GuidedRelease } from './GuidedRelease'
import { ExecutionReadiness, ExternalEndpointGuidance } from './ExternalEndpointFields'
import { isExternalModelProvider } from '../key-endpoint'
import { WorkspaceDialog, WorkspaceDialogActions, WorkspaceDialogContent } from './WorkspaceDialog'
import styles from './ImportFromGatewayDialog.module.css'

type Step = 'choose' | 'configure' | 'review' | 'apply'
type QuotaPeriod = NonNullable<TokenEnforcement['tokenQuotaPeriod']>

type FormState = {
  displayName: string
  apiName: string
  apiPath: string
  productName: string
  subscriptionRequired: boolean
  counterKeyExpression: string
  tokensPerMinute: string
  tokenQuota: string
  tokenQuotaPeriod: '' | QuotaPeriod
  estimatePromptTokens: boolean
  tokenLimits: boolean
}

const quotaPeriods: QuotaPeriod[] = ['Hourly', 'Daily', 'Weekly', 'Monthly', 'Yearly']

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

const shapeLabels: Record<ApiShape, string> = {
  azureOpenAi: 'Azure OpenAI API',
  foundryModels: 'Foundry Models API',
  anthropicMessages: 'Anthropic Messages API',
  vertexGemini: 'Google Vertex Gemini API',
  openAiChat: 'OpenAI-compatible Chat Completions',
}

function tokenCapability(model: PublishableModel | null, gatewayId: string): PolicyCapability | null {
  const result = model?.policyCapabilities
  return isGatewayPolicyCapabilities(result)
    && result.gatewayId === gatewayId
    && result.apiShape !== null
    && result.apiShape === model?.apiShape
    ? result.policies['llm-token-limit']
    : null
}

function supportsTokenLimits(model: PublishableModel | null, gatewayId: string): boolean {
  return tokenCapability(model, gatewayId)?.support === 'available'
}

/** Whether a self-hosted gateway can serve this model: a private server names the only one that may. */
function selfHostedModel(model: PublishableModel, runtimeId?: string) {
  if (model.selfHostedRuntimeId) return model.selfHostedRuntimeId === runtimeId
  return model.provider === 'azureOpenAi' && model.apiShape === 'azureOpenAi'
    && model.capability === 'chat' && !model.declared
}

function isPublishable(model: PublishableModel, gatewayId: string): boolean {
  const support = tokenCapability(model, gatewayId)?.support
  return model.publishable === true && (
    support === 'available'
    || (support === 'unavailable' && model.tokenLimitsSupported === false)
  )
}

function isReviewable(model: PublishableModel, gatewayId: string): boolean {
  return isPublishable(model, gatewayId) || model.reviewable === true
}

function publicationBlockReason(model: PublishableModel, gatewayId: string): string {
  if (model.publishable === false && model.unpublishableReason) return model.unpublishableReason
  const capability = tokenCapability(model, gatewayId)
  return capability && capability.support !== 'available'
    ? capability.message
    : 'MOSAIC has not confirmed publication support for this deployment. Sync the gateway and model endpoint, then refresh models.'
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

function parsePositiveInteger(value: string): number | undefined {
  const trimmed = value.trim()
  if (!trimmed) return undefined
  const parsed = Number(trimmed)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : undefined
}

function buildEnforcement(form: FormState): TokenEnforcement {
  const tokenQuota = parsePositiveInteger(form.tokenQuota)
  return {
    counterKeyExpression: form.counterKeyExpression.trim(),
    tokensPerMinute: parsePositiveInteger(form.tokensPerMinute),
    tokenQuota,
    tokenQuotaPeriod: tokenQuota === undefined ? undefined : (form.tokenQuotaPeriod || undefined),
    estimatePromptTokens: form.estimatePromptTokens,
  }
}

function initialForm(model: PublishableModel | null, gatewayId: string): FormState {
  return {
    displayName: model ? `${model.endpointName} ${model.deploymentName}` : '',
    apiName: model?.suggestedApiName ?? '',
    apiPath: model?.suggestedApiPath ?? '',
    productName: '',
    subscriptionRequired: true,
    counterKeyExpression: '@(context.Subscription.Id)',
    tokensPerMinute: '12000',
    tokenQuota: '',
    tokenQuotaPeriod: '',
    estimatePromptTokens: true,
    tokenLimits: supportsTokenLimits(model, gatewayId),
  }
}

function RuntimeAccessNote({ model }: { model: PublishableModel }) {
  const access = model.runtimeAccess
  if (!access) {
    return (
      <MessageBar intent="warning">
        <MessageBarBody>
          <MessageBarTitle>Runtime access not evaluated</MessageBarTitle>
          MOSAIC has not evaluated whether this gateway can call the model.
        </MessageBarBody>
      </MessageBar>
    )
  }
  if (checkFreshness(access) === 'stale') {
    return (
      <MessageBar intent="warning">
        <MessageBarBody>
          <MessageBarTitle>Runtime access check out of date</MessageBarTitle>
          Run Check access on the endpoint before relying on its recorded result.
          Previous verdicts and role advice are historical, not current recommendations.
        </MessageBarBody>
      </MessageBar>
    )
  }
  const verdict = runtimeVerdict(access)
  if (verdict === NOT_CONFIRMED) {
    return (
      <MessageBar intent="warning">
        <MessageBarBody>
          <MessageBarTitle>Runtime access not confirmed</MessageBarTitle>
          {access.message ?? 'MOSAIC has not evaluated whether this gateway can call the model.'}
        </MessageBarBody>
      </MessageBar>
    )
  }
  if (verdict === CANNOT_INVOKE) {
    return (
      <MessageBar intent="warning">
        <MessageBarBody>
          <MessageBarTitle>Gateway may not be able to call this model</MessageBarTitle>
          {access.message ?? 'MOSAIC evaluated runtime access and did not observe the required access.'}
        </MessageBarBody>
      </MessageBar>
    )
  }
  return (
    <MessageBar intent="success">
      <MessageBarBody>
        <MessageBarTitle>Runtime permissions observed</MessageBarTitle>
        {access.message ?? 'MOSAIC observed runtime permissions for this gateway.'}
        {' '}Permission metadata is not a successful live model invocation.
      </MessageBarBody>
    </MessageBar>
  )
}

function RunResult({ run }: { run: PublishRun }) {
  const orphans = run.orphanedResources ?? []
  return (
    <div className={styles.nameCell}>
      {run.status === 'interrupted' && (
        <MessageBar intent="warning">
          <MessageBarBody>
            <MessageBarTitle>Apply interrupted — runtime state unknown</MessageBarTitle>
            Some changes may have reached API Management. Access and revocation are not confirmed.
            Reconcile this run before attempting another apply.
          </MessageBarBody>
        </MessageBar>
      )}
      {run.status === 'interrupted' && <ModelAccessRecovery publicationId={run.publicationId} runId={run.id} />}
      {run.status === 'failed' && (
        <MessageBar intent="error">
          <MessageBarBody>Apply failed. Do not assume the target access or revocation is active.</MessageBarBody>
        </MessageBar>
      )}
      {run.status === 'succeeded' && (
        <MessageBar intent={runtimeConfig.authMode === 'local' ? 'warning' : 'success'}>
          <MessageBarBody>
            {runtimeConfig.authMode === 'local'
              ? 'Local development service reported completion; live APIM apply is not verified.'
              : 'The service reports the plan applied. Allow for gateway propagation; a live model invocation has not been verified.'}
          </MessageBarBody>
        </MessageBar>
      )}
      {run.rolledBack && (
        <MessageBar intent="warning">
          <MessageBarBody>
            <MessageBarTitle>Rolled back</MessageBarTitle>
            {run.accessSnapshot
              ? 'Created resources were rolled back where possible. Restrictive policy changes may remain; consult the recorded runtime state before retrying.'
              : 'MOSAIC undid what it created during this publish run.'}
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
        <Table size="small" aria-label="Publish run steps">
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

type ModelReview = {
  publication: Publication
  plan: PublishPlan
  message?: string
}

type PublishModelDialogProps = {
  open: boolean
  mutationKey?: readonly unknown[]
  onClose: () => void
  onPublished: (message: string) => void
  initialReview?: ModelReview | null
  surface?: 'workspace' | 'dialog'
}

// Every opening starts a new session, so the first frame the dialog commits is already the step it opens on,
// and Fluent moves focus into that step. Closing keeps the session, with the review it opened, until the
// dialog next opens, so nothing in it changes while Fluent animates the dialog out.
export function PublishModelDialog({ open, mutationKey, onClose, onPublished, initialReview, surface }: PublishModelDialogProps) {
  const review = initialReview ?? null
  const [session, setSession] = useState({ open, review, key: 0 })
  if (open && (!session.open || review !== session.review)) {
    setSession({ open, review, key: session.key + 1 })
  } else if (!open && session.open) {
    setSession({ ...session, open })
  }
  return (
    <PublishModelSession
      key={session.key}
      open={open}
      mutationKey={mutationKey}
      initialReview={session.review}
      onClose={onClose}
      onPublished={onPublished}
      surface={surface}
    />
  )
}

function PublishModelSession({ open, mutationKey, onClose, onPublished, initialReview, surface = 'workspace' }: PublishModelDialogProps) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const [step, setStep] = useState<Step>(initialReview ? 'review' : 'choose')
  const [gatewayId, setGatewayId] = useState(initialReview?.publication.gatewayId ?? '')
  const [runtimeChoice, setRuntimeChoice] = useState<GatewayRuntimeChoice>(
    initialReview?.publication.runtimeTarget ?? azureManaged,
  )
  const [modelKey, setModelKey] = useState('')
  const [form, setForm] = useState<FormState>(() => initialForm(null, ''))
  const [publication, setPublication] = useState<Publication | null>(initialReview?.publication ?? null)
  const [plan, setPlan] = useState<PublishPlan | null>(initialReview?.plan ?? null)
  const [reviewMessage, setReviewMessage] = useState(initialReview?.message ?? '')
  const [runId, setRunId] = useState('')
  const [refreshError, setRefreshError] = useState<Error | null>(null)
  const [invalidPlan, setInvalidPlan] = useState(false)
  const [editContext, setEditContext] = useEditContext(initialReview?.publication.id)
  const [showEnvironmentBlocked, setShowEnvironmentBlocked] = useState(false)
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
  const runtimes = useGatewayRuntimes(gatewayId, open && !reviewingExistingPlan)
  const isLocal = runtimeChoice.kind === 'selfHosted'
  const localRuntime = isLocal ? runtimes.data?.find((row) => row.id === runtimeChoice.runtimeId) : undefined
  const runtimeUnavailable = isLocal && (!localRuntime || runtimes.isError || Boolean(runtimeRefusal(selectedGateway, localRuntime)))

  useEffect(() => {
    if (!open || reviewingExistingPlan) {
      appliedGatewayRef.current = false
      return
    }
    if (!appliedGatewayRef.current && gatewayOptions.length > 0) {
      appliedGatewayRef.current = true
      setGatewayId(gatewayOptions.find((gateway) => gateway.managementMode === 'manage')?.id ?? '')
    }
  }, [open, gatewayOptions, reviewingExistingPlan])

  const publishable = useQuery({
    queryKey: ['publishable-models', gatewayId],
    queryFn: () => api.listPublishableModels(gatewayId),
    enabled: open && !reviewingExistingPlan && gatewayId !== '',
  })

  const models = publishable.data ?? []
  const environmentBlockedModels = models.filter((model) => model.environmentVerdict.level === 'blocked')
  const visibleModels = showEnvironmentBlocked
    ? models
    : models.filter((model) => model.environmentVerdict.level !== 'blocked')
  const selectedModel = models.find(
    (model) => `${model.modelEndpointId}:${model.deploymentName}` === modelKey,
  ) ?? null
  const bedrock = (publication?.provider ?? selectedModel?.provider) === 'awsBedrock'
  const externalProvider = publication?.provider ?? selectedModel?.provider
  const external = isExternalModelProvider(externalProvider)
  const guided = bedrock || external

  function canReviewModel(model: PublishableModel): boolean {
    // Choosing a model on a private server chooses the gateway approved to call it.
    if (model.selfHostedRuntimeId) return isReviewable(model, gatewayId)
    return isLocal
      ? selfHostedModel(model, runtimeChoice.runtimeId) && isPublishable(model, gatewayId)
      : isReviewable(model, gatewayId)
  }

  const createAndPlan = useMutation({
    mutationKey,
    mutationFn: async () => {
      if (!selectedModel) throw new Error('Choose a model before reviewing the plan.')
      if (runtimeUnavailable || (isLocal
        ? !selfHostedModel(selectedModel, runtimeChoice.runtimeId) : selectedModel.selfHostedRuntimeId)) {
        throw new Error('The selected self-hosted runtime or model is unavailable. Choose a supported runtime explicitly.')
      }
      if (!canReviewModel(selectedModel)
        || form.tokenLimits !== supportsTokenLimits(selectedModel, gatewayId)) {
        throw new Error('Publication support has changed or is not confirmed. Your draft is retained. Return to the model list, refresh models, and select the deployment again.')
      }
      const created = await api.createPublication({
        gatewayId,
        modelEndpointId: selectedModel.modelEndpointId,
        deploymentName: selectedModel.deploymentName,
        displayName: form.displayName.trim() || undefined,
        apiName: form.apiName.trim() || undefined,
        apiPath: form.apiPath.trim() || undefined,
        productName: isLocal ? undefined : form.productName.trim() || undefined,
        subscriptionRequired: isLocal ? false : form.subscriptionRequired,
        runtimeTarget: runtimeChoice,
        ...(isLocal ? { governedAccess: { keysEnabled: false, entraEnabled: true } } : {}),
        enforcement: form.tokenLimits ? buildEnforcement(form) : null,
        // A self-hosted gateway admits people by their own Entra token, and Azure Government gateways
        // take subscription keys only.
        ...(guided && !isLocal ? { governedAccess: {
          keysEnabled: true, entraEnabled: selectedGateway?.azureCloud !== 'government',
        } } : {}),
      })
      const createdPlan = guided ? null : await api.createPublishPlan(created.id)
      return { created, createdPlan }
    },
    onSuccess: ({ created, createdPlan }) => {
      if (createdPlan) setEditContext(creationContext(createdPlan))
      setPublication(created)
      setPlan(createdPlan)
      setReviewMessage('')
      setStep('review')
      void queryClient.invalidateQueries({ queryKey: ['publications'] })
    },
  })
  const reviewSaved = useMutation({
    onMutate: () => { apply.reset() },
    mutationFn: async () => {
      if (!publication) throw new Error('Save the publication draft before reviewing.')
      return api.createPublishPlan(publication.id)
    },
    onSuccess: (freshPlan) => {
      setPlan(freshPlan)
      setInvalidPlan(false)
      setReviewMessage('')
      setStep('review')
    },
  })

  const apply = useMutation({
    mutationKey,
    mutationFn: async () => {
      if (!publication || !plan) throw new Error('Review the plan before applying it.')
      return await api.applyPublishPlan(publication.id, plan.id)
    },
    onSuccess: (run) => {
      setRunId(run.id)
      setReviewMessage('')
      setStep('apply')
      void queryClient.invalidateQueries({ queryKey: ['publications'] })
    },
    onError: async (error) => {
      if (!publication || (error as { status?: number }).status !== 409) return
      setInvalidPlan(true)
      setRefreshError(null)
      setReviewMessage(error instanceof Error ? error.message : 'The publish plan is stale.')
      if (publication.provider === 'awsBedrock' || isExternalModelProvider(publication.provider)) {
        setStep('review')
        return
      }
      try {
        const freshPlan = await api.createPublishPlan(publication.id)
        setPlan(freshPlan)
        setInvalidPlan(false)
        setStep('review')
      } catch (refreshFailure) {
        setRefreshError(refreshFailure instanceof Error ? refreshFailure : new Error('Unable to refresh this plan. Close and review again.'))
      }
      void queryClient.invalidateQueries({ queryKey: ['publications'] })
    },
  })
  const applyError =
    apply.error && (apply.error as { status?: number }).status !== 409 ? apply.error : null
  const refreshEvidence = useMutation({
    mutationFn: () => api.createPublishPlan(publication!.id),
    onSuccess: (freshPlan) => {
      setPlan(freshPlan)
      setInvalidPlan(false)
      setRefreshError(null)
    },
    onError: (error) => { setInvalidPlan(true); setRefreshError(error) },
  })

  const run = useQuery({
    queryKey: ['publish-run', publication?.id, runId],
    queryFn: () => api.getPublishRun(publication!.id, runId),
    enabled: Boolean(open && publication && runId),
    refetchInterval: (query) =>
      query.state.data && terminalRunStatuses.includes(query.state.data.status) ? false : 1000,
  })

  const currentRun = run.data ?? apply.data ?? null

  useEffect(() => {
    // A closed session stays mounted until the dialog next opens. Don't announce an apply that finishes
    // after the dialog closed.
    if (!open) return
    if (currentRun && terminalRunStatuses.includes(currentRun.status) && notifiedRunRef.current !== currentRun.id) {
      notifiedRunRef.current = currentRun.id
      void queryClient.invalidateQueries({ queryKey: ['publications'] })
      void queryClient.invalidateQueries({ queryKey: ['entitlements'] })
      void queryClient.invalidateQueries({ queryKey: ['model-apis'] })
      void queryClient.invalidateQueries({ queryKey: ['entitlement-connection'] })
      if (currentRun.status === 'succeeded') {
        onPublished(runtimeConfig.authMode === 'local'
          ? 'Local development service reported completion. Live APIM apply is not verified.'
          : 'The service reports the model plan applied. Allow for APIM propagation; live invocation is not verified.')
      }
    }
  }, [currentRun, onPublished, open, queryClient])

  // Moving to another step replaces the controls that had focus, such as the button that moved it, and a
  // plan or apply that finishes brings an outcome with it. Focus would otherwise fall out of the dialog,
  // where Escape no longer closes it, and a screen reader wouldn't be taken to what changed. So move focus
  // to the new outcome, which a screen reader then reads, or else to the top of the new step. Fluent moves
  // focus into the step the dialog opens on, and a field the administrator is typing in keeps focus.
  const stepRef = useRef<HTMLElement>(null)
  const outcomeRef = useRef<HTMLDivElement>(null)
  const announcement = useFocusAwareAnnounce(outcomeRef)
  const finishedRun = currentRun && terminalRunStatuses.includes(currentRun.status) ? currentRun : null
  const outcome = {
    choose: null,
    configure: createAndPlan.error,
    review: apply.error ?? reviewSaved.error ?? reviewSaved.data ?? null,
    apply: finishedRun?.id ?? null,
  }[step]
  const shownRef = useRef({ step, outcome })
  useLayoutEffect(() => {
    if (!open) return
    const shown = shownRef.current
    shownRef.current = { step, outcome }
    // Trying again clears the last outcome, and focus stays on the busy button until the next one.
    if (step === shown.step && (outcome === null || Object.is(outcome, shown.outcome))) return
    if (document.activeElement?.matches('input, select, textarea')) return
    const target = outcomeRef.current ?? stepRef.current
    target?.focus()
  }, [open, step, outcome])

  const canConfigure = Boolean(gatewayId && selectedModel && !runtimeUnavailable
    && canReviewModel(selectedModel))
  const tokenLimits = form.tokenLimits
  const capabilityChanged = !canConfigure || tokenLimits !== supportsTokenLimits(selectedModel, gatewayId)
  const selectedCapability = tokenCapability(selectedModel, gatewayId)
  const canReview = Boolean(
    !capabilityChanged && form.apiName.trim() && form.apiPath.trim()
    && (!tokenLimits || form.counterKeyExpression.trim()),
  )
  const runtimeBlocked = Boolean(plan?.runtimeReview?.blockers.length)
  const executionBlocked = Boolean(plan && (
    plan.executable === false || (external && plan.executable !== true)
    || (plan.executionBlockedReasons?.length ?? 0) > 0
  ))
  const missingAccessReview = Boolean(!executionBlocked && publication?.governedAccess && !plan?.accessSnapshot)
  const createEnvironmentBlocked = environmentBlockedVerdict(createAndPlan.error)
  const applyEnvironmentBlocked = environmentBlockedVerdict(apply.error)
  // Applying writes every step, unchanged ones included, so a plan that changes nothing can't be applied.
  const nothingToApply = Boolean(
    plan && plan.steps.length > 0 && plan.steps.every((planStep) => planStep.action === 'noChange'),
  )

  // Where calls go outside Azure is the first thing to know, so there that warning leads.
  const planWarnings = (plan?.warnings ?? []).filter(warning => !executionBlocked
    || !plan?.executionBlockedReasons?.includes(warning)).map((warning) => (
    <MessageBar key={warning} intent="warning" layout="multiline">
      <MessageBarBody><MessageBarTitle>Plan warning</MessageBarTitle>{warning}</MessageBarBody>
    </MessageBar>
  ))

  const title = executionBlocked ? 'Offline review'
    : initialReview?.plan.accessSnapshot ? 'Review model access' : initialReview ? 'Review model changes' : 'Publish a model'
  const pending = createAndPlan.isPending || reviewSaved.isPending || apply.isPending
    || Boolean(runId && (!currentRun || currentRun.status === 'running'))
  const actions = (requestClose: () => void) => <WorkspaceDialogActions
    className={plan?.runtimeReview ? styles.runtimeReviewActions : undefined}>
    <Button appearance="secondary" disabled={pending} onClick={requestClose}>Close</Button>
    {step === 'configure' && <Button onClick={() => setStep('choose')}>Previous step</Button>}
    {step === 'review' && !reviewingExistingPlan && !guided && <Button onClick={() => setStep('configure')}>Previous step</Button>}
    {step === 'choose' && <Button appearance="primary" disabled={!canConfigure} onClick={() => setStep('configure')}>Configure</Button>}
    {step === 'configure' && <Button appearance="primary" disabled={!canReview} disabledFocusable={createAndPlan.isPending}
      onClick={() => createAndPlan.mutate()}>{createAndPlan.isPending ? (guided ? 'Saving draft…' : 'Creating plan…') : guided ? 'Save publication draft' : 'Review plan'}</Button>}
    {step === 'review' && guided && (!plan || invalidPlan) && <Button appearance="primary"
      disabledFocusable={reviewSaved.isPending} onClick={() => reviewSaved.mutate()}>
      {reviewSaved.isPending ? 'Reviewing…' : 'Review publication'}
    </Button>}
    {step === 'review' && plan?.runtimeReview && <Button disabledFocusable={refreshEvidence.isPending}
      onClick={() => { if (!refreshEvidence.isPending) refreshEvidence.mutate() }}>Refresh evidence</Button>}
    {step === 'review' && (!guided || (plan && !invalidPlan)) && <Button appearance="primary"
      disabled={invalidPlan || missingAccessReview || nothingToApply || executionBlocked
        || runtimeBlocked || refreshEvidence.isPending} disabledFocusable={apply.isPending}
      onClick={() => apply.mutate()}>{apply.isPending ? 'Applying…' : guided ? 'Apply reviewed plan' : 'Apply all pending changes'}</Button>}
  </WorkspaceDialogActions>
  const content = (requestClose: () => void) => (
        <>
          <WorkspaceDialogContent>
            <GuidedRelease enabled={guided} stage={step === 'apply'
              ? currentRun?.status === 'succeeded' ? 'connect' : 'apply' : 'review'}
              guidance={external ? <ExternalEndpointGuidance vertex={externalProvider === 'googleVertex'} /> : <>
                <h3>What changes access</h3>
                <p>Saving registers configuration or publication intent. It does not call AWS,
                  change the gateway or grant access.</p>
                <p>Review shows the exact changes and affected grants. Only Apply reviewed plan
                  changes API Management.</p>
                <p>A connection is usable only with an applied grant, an allowed authentication
                  method and working upstream credentials. Approval alone is not runtime access.</p>
                <h3>Native Messages</h3>
                <p>Client-side tools, images, adaptive thinking and prompt caching use native JSON
                  and SSE. Your application executes tools. Thinking consumes output tokens.</p>
                <p>Aggregate call and token limits are safeguards, not a per-request generation cap.
                  Cache cost is unknown without separate read and write counts.</p>
              </>}>
            <div className={styles.intro}>
              <Text>{executionBlocked
                ? 'Review the saved settings and what Apply is waiting for.'
                : 'Preview the changes MOSAIC would apply. Nothing changes until you apply all pending changes.'}</Text>
              {runtimeConfig.authMode === 'local' && (
                <Text>Local development mode: responses may be simulated and do not prove a live APIM change.</Text>
              )}
              <Text ref={stepRef} tabIndex={-1} size={200}>
                {guided ? 'Endpoint registration is saved. Publication and access are separate.'
                  : `Step ${['choose', 'configure', 'review', 'apply'].indexOf(step) + 1} of 4`}
              </Text>
            </div>

            {step === 'choose' && (
              <div className={styles.nameCell}>
                <Field label="Gateway">
                  <Select
                    aria-label="Gateway"
                    value={gatewayId}
                    onChange={(event) => {
                      setGatewayId(event.target.value)
                      setModelKey('')
                    }}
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
                  onChange={(choice) => {
                    setRuntimeChoice(choice)
                    // A model on a private server goes with one gateway, so another choice drops it.
                    const chosenId = choice.kind === 'selfHosted' ? choice.runtimeId : null
                    if (selectedModel?.selfHostedRuntimeId && selectedModel.selfHostedRuntimeId !== chosenId) setModelKey('')
                  }} runtimes={runtimes} />}
                {selectedGateway && (
                  <Text size={200}>
                    Gateway environment:{' '}
                    <EnvironmentBadge azureCloud={selectedGateway.azureCloud ?? 'commercial'} environment={selectedGateway.environment} catalog={catalog.data} size="small" />
                  </Text>
                )}
                {gateways.isPending && <Loading label="Loading gateways" />}
                {gateways.isError && <ErrorState error={gateways.error} />}
                {publishable.isPending && gatewayId && <Loading label="Loading publishable models" />}
                {publishable.isError && <ErrorState error={publishable.error} />}
                {gatewayId && (
                  <Button disabledFocusable={publishable.isFetching} onClick={() => {
                    if (!publishable.isFetching) void publishable.refetch()
                  }}>Refresh models</Button>
                )}
                {publishable.isSuccess && models.length === 0 && (
                  <Text>No publishable models were found for this gateway.</Text>
                )}
                {environmentBlockedModels.length > 0 && (
                  <Button
                    appearance="secondary"
                    aria-expanded={showEnvironmentBlocked}
                    onClick={() => setShowEnvironmentBlocked((current) => !current)}
                  >
                    {showEnvironmentBlocked ? 'Hide' : 'Show'} {environmentBlockedModels.length}{' '}
                    {environmentBlockedModels.length === 1 ? 'deployment' : 'deployments'} blocked by environment rules
                  </Button>
                )}
                {models.length > 0 && (
                  <div className={styles.tableScroll}>
                    <Table size="small" aria-label="Publishable models">
                      <TableHeader>
                        <TableRow>
                          <TableHeaderCell>Choose</TableHeaderCell>
                          <TableHeaderCell>Model</TableHeaderCell>
                          <TableHeaderCell>Runtime access</TableHeaderCell>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {visibleModels.map((model) => {
                          const key = `${model.modelEndpointId}:${model.deploymentName}`
                          const privateServer = Boolean(model.selfHostedRuntimeId)
                          const approvedGateway = runtimes.data?.find((row) => row.id === model.selfHostedRuntimeId)?.gatewayName
                          const localUnsupported = isLocal && !privateServer && !selfHostedModel(model)
                          const publishableRow = isPublishable(model, gatewayId) && !localUnsupported
                          const reviewableRow = canReviewModel(model)
                          const environmentBlocked = model.environmentVerdict.level === 'blocked'
                          const environmentWarning = model.environmentVerdict.level === 'warning'
                          const blockedReasons = [
                            localUnsupported ? 'The selected self-hosted runtime supports governed Azure OpenAI Chat, and model servers approved for it.' : !publishableRow
                              ? publicationBlockReason(model, gatewayId)
                              : null,
                            environmentBlocked ? model.environmentVerdict.reason : null,
                          ]
                            .filter(Boolean)
                            .join(' ')
                          return (
                            <TableRow key={key}>
                              <TableCell>
                                <Checkbox
                                  aria-label={`Publish ${model.deploymentName}`}
                                  checked={modelKey === key}
                                  disabled={!reviewableRow || environmentBlocked}
                                  onChange={(_, data) => {
                                    setModelKey(data.checked ? key : '')
                                    if (data.checked) setForm(initialForm(model, gatewayId))
                                    if (data.checked && model.selfHostedRuntimeId) {
                                      setRuntimeChoice({ kind: 'selfHosted', runtimeId: model.selfHostedRuntimeId })
                                    }
                                  }}
                                />
                              </TableCell>
                              <TableCell>
                                <div className={styles.nameCell}>
                                  <Text weight="semibold">{model.deploymentName}</Text>
                                  <Text size={200}>
                                    {model.modelName ?? 'Unknown model'}
                                    {model.modelFormat ? ` · ${model.modelFormat}` : ''}
                                  </Text>
                                  <Text size={200}>/{model.suggestedApiPath}</Text>
                                  {model.apiShape && <Badge appearance="outline">{shapeLabels[model.apiShape]}</Badge>}
                                  {model.declared && <Badge appearance="outline">Declared</Badge>}
                                  {approvedGateway && <Text size={200}>On your network. Only {approvedGateway} may call it, so choosing this model selects that gateway.</Text>}
                                  {model.publicationStatus && <Badge appearance="tint">{model.publicationStatus}</Badge>}
                                  {(!publishableRow || environmentBlocked) && (
                                    <>
                                      <Badge appearance="tint" color="warning">{reviewableRow ? 'Review only' : 'Not publishable'}</Badge>
                                      <Text size={200}>
                                        {blockedReasons}
                                      </Text>
                                    </>
                                  )}
                                  {environmentWarning && <Text size={200}>{model.environmentVerdict.reason}</Text>}
                                </div>
                              </TableCell>
                              <TableCell>{isLocal || privateServer
                                ? <Text size={200}>Verify the selected runtime in review</Text>
                                : <RuntimeAccessNote model={model} />}</TableCell>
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
              <div className={styles.formSection}>
                <Field label="Display name">
                  <Input value={form.displayName} onChange={(_, data) => setForm({ ...form, displayName: data.value })} />
                </Field>
                <Field label="API name" required>
                  <Input value={form.apiName} onChange={(_, data) => setForm({ ...form, apiName: data.value })} />
                </Field>
                <Field label="API path" required>
                  <Input value={form.apiPath} onChange={(_, data) => setForm({ ...form, apiPath: data.value })} />
                </Field>
                {!isLocal && <><Field label="Product name">
                  <Input value={form.productName} onChange={(_, data) => setForm({ ...form, productName: data.value })} />
                </Field>
                <Switch
                  checked={form.subscriptionRequired}
                  label="Subscription required"
                  onChange={(_, data) => setForm({ ...form, subscriptionRequired: Boolean(data.checked) })}
                /></>}
                {isLocal && <Text block>Entra only. This publication has no APIM product or caller subscription key.</Text>}
                {capabilityChanged && (
                  <MessageBar intent="warning">
                    <MessageBarBody>
                      <MessageBarTitle>Publication support needs review</MessageBarTitle>
                      {selectedCapability && selectedCapability.support !== 'available'
                        ? `${selectedCapability.message} `
                        : 'Publication support has changed or is not confirmed. '}
                      Your draft is retained. Return to the model list, refresh models, and select
                      the deployment again before reviewing a plan.
                    </MessageBarBody>
                  </MessageBar>
                )}
                {!tokenLimits && !capabilityChanged && (
                  <MessageBar intent="warning">
                    <MessageBarBody>
                      <MessageBarTitle>Token limits unavailable</MessageBarTitle>
                      {selectedModel?.tokenLimitsNote
                        ?? "This gateway can't apply token limits to this model, so this publication applies none."}
                    </MessageBarBody>
                  </MessageBar>
                )}
                {tokenLimits && (
                  <>
                    <Field label="Counter key expression" required>
                      <Textarea
                        resize="vertical"
                        value={form.counterKeyExpression}
                        onChange={(_, data) => setForm({ ...form, counterKeyExpression: data.value })}
                      />
                    </Field>
                    <div className={styles.controls}>
                      <Field label="Tokens per minute" className={styles.gatewayField}>
                        <Input type="number" min={1} value={form.tokensPerMinute} onChange={(_, data) => setForm({ ...form, tokensPerMinute: data.value })} />
                      </Field>
                      <Field label="Token quota" className={styles.gatewayField}>
                        <Input type="number" min={1} value={form.tokenQuota} onChange={(_, data) => setForm({ ...form, tokenQuota: data.value })} />
                      </Field>
                      <Field label="Quota period" className={styles.gatewayField}>
                        <Select value={form.tokenQuotaPeriod} onChange={(event) => setForm({ ...form, tokenQuotaPeriod: event.target.value as FormState['tokenQuotaPeriod'] })}>
                          <option value="">None</option>
                          {quotaPeriods.map((period) => <option key={period} value={period}>{period}</option>)}
                        </Select>
                      </Field>
                    </div>
                    <Switch
                      checked={form.estimatePromptTokens}
                      label="Estimate prompt tokens"
                      onChange={(_, data) => setForm({ ...form, estimatePromptTokens: Boolean(data.checked) })}
                    />
                  </>
                )}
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
                      <PolicyCapabilityError title="Unable to save or plan publication"
                        error={createAndPlan.error} announcementKey={createAndPlan.submittedAt} />
                    )}
                  </div></AnnounceProvider>
                )}
              </div>
            )}

            {step === 'review' && guided && (!plan || invalidPlan) && <div role="status"
              ref={outcomeRef} tabIndex={-1}>
              <Title3 as="h3">{invalidPlan ? 'Review required again' : 'Publication draft saved'}</Title3>
              <Text block>{invalidPlan ? reviewMessage : 'No gateway changes or access grants have been applied. Review publication to inspect the exact proposed changes.'}</Text>
            </div>}
            {reviewSaved.isError && <div ref={outcomeRef} tabIndex={-1}>
              <ErrorState context="action" title="Unable to review publication"
                error={reviewSaved.error} announcementKey={reviewSaved.submittedAt} />
            </div>}
            {step === 'review' && plan && (!guided || !invalidPlan) && (
              <div className={styles.nameCell} ref={guided ? outcomeRef : undefined}
                tabIndex={guided ? -1 : undefined}>
                {reviewMessage && (
                  <AnnounceProvider value={announcement}><div ref={applyError ? undefined : outcomeRef} tabIndex={-1}>
                    <MessageBar intent="warning">
                      <MessageBarBody>
                        <MessageBarTitle>MOSAIC didn't apply the plan you reviewed</MessageBarTitle>
                        {reviewMessage}
                        {!invalidPlan && !guided && (
                          <Text block>MOSAIC has already re-planned. Review the fresh plan below before you apply it.</Text>
                        )}
                      </MessageBarBody>
                    </MessageBar>
                  </div></AnnounceProvider>
                )}
                {nothingToApply && (
                  <MessageBar intent="info">
                    <MessageBarBody>This plan lists no resource operations. It is not a live verification of gateway behavior.</MessageBarBody>
                  </MessageBar>
                )}
                {executionBlocked && (
                  <ExecutionReadiness plan={plan} />
                )}
                {external && planWarnings.slice(0, 1)}
                <ChangeReview plan={plan} context={editContext}
                  onEvidenceRecorded={() => refreshEvidence.mutate()} />
                {planWarnings.slice(external ? 1 : 0)}
                {missingAccessReview && (
                  <MessageBar intent="error">
                    <MessageBarBody>The governed-access snapshot is missing. Close and request a fresh model plan; access changes cannot be applied without reviewing all target grants.</MessageBarBody>
                  </MessageBar>
                )}
                {!executionBlocked && <TechnicalExecution plan={plan}>
                <ModelAccessReview plan={plan} />
                <Title3 as="h3">Plan steps</Title3>
                <div className={styles.tableScroll}>
                  <Table size="small" aria-label="Publish plan steps">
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
                            {planStep.entitlementId && <Text block size={200}>Grant: {planStep.entitlementId}</Text>}
                            {planStep.subscriptionState && <Text block size={200}>Subscription state: {planStep.subscriptionState}</Text>}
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
                </TechnicalExecution>}
                {applyEnvironmentBlocked && (
                  <MessageBar intent="error">
                    <MessageBarBody>
                      <MessageBarTitle>Environment rules block this publication</MessageBarTitle>
                      {applyEnvironmentBlocked.reason}
                    </MessageBarBody>
                  </MessageBar>
                )}
                {applyError && !applyEnvironmentBlocked && (
                  <AnnounceProvider value={announcement}><div ref={outcomeRef} tabIndex={-1}>
                    <PolicyCapabilityError title="Unable to apply publication" error={applyError} announcementKey={apply.submittedAt} />
                  </div></AnnounceProvider>
                )}
                {refreshError && <ErrorState context="action" title="Unable to refresh the publish plan" error={refreshError} announcementKey={apply.submittedAt} />}
              </div>
            )}

            {step === 'apply' && (
              <div className={styles.nameCell}>
                {!currentRun || currentRun.status === 'running' ? <Loading label="Applying publish plan" /> : null}
                {run.isError && <ErrorState title="Unable to refresh the publish run" error={run.error} announcementKey={`${runId}:${run.error.message}`} />}
                {currentRun && (
                  <AnnounceProvider value={announcement}><div ref={finishedRun ? outcomeRef : undefined} tabIndex={-1}>
                    <RunResult run={currentRun} />
                  </div></AnnounceProvider>
                )}
                {guided && currentRun?.status === 'succeeded' && <section>
                  <Title3 as="h3">Grant and connect</Title3>
                  <Text block>Publication apply is complete. Review the applied grant snapshot above;
                    it determines who has access. Saving or approving another grant does not apply it.</Text>
                  <Text block>Create or select a grant, then review and apply its model access changes.
                    Callers get connection details through their existing portal access.</Text>
                  <Link href="/entitlements">Manage access grants</Link>
                </section>}
              </div>
            )}
            </GuidedRelease>
          </WorkspaceDialogContent>
          {surface === 'dialog' && actions(requestClose)}
        </>
  )
  if (surface === 'dialog') {
    return <Dialog open={open} onOpenChange={(_, data) => !data.open && !pending && onClose()}>
      <DialogSurface><DialogBody><DialogTitle>{title}</DialogTitle>{content(onClose)}</DialogBody></DialogSurface>
    </Dialog>
  }
  return <WorkspaceDialog open={open} title={title} pending={pending} actions={actions}
    dirty={step === 'configure' || (step === 'choose' && Boolean(modelKey))}
    onOpenChange={(_, data) => !data.open && onClose()}>
    {content}
  </WorkspaceDialog>
}
