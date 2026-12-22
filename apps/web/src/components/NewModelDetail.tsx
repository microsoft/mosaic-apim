import { Badge, Button, MessageBar, MessageBarBody, Spinner, Text } from '@fluentui/react-components'
import { CheckmarkCircleFilled, CircleRegular, DismissCircleRegular, SparkleRegular, WarningRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMosaicApi } from '../api'
import {
  capabilityLabel, describeDismissal, describeLimit, describePrice, historyLabel, KIND_LABELS, mayBeDeployed, modelTitle, outcomeBadge, publisherOf, regionLabel, shortTime, skuLabel, upgradeLabel,
} from '../model-onboarding'
import type { CatalogEventView, OnboardingPlan, PlanCheck } from '../onboarding-api'
import { ErrorState } from './AsyncState'
import styles from './ModelOnboarding.module.css'

function Card({ title, aside, className, children }: { title: ReactNode; aside?: ReactNode; className?: string; children: ReactNode }) {
  return <section className={`${styles.card} ${className ?? ''}`}><div className={styles.cardHead}><h4>{title}</h4>{aside}</div>{children}</section>
}

/** What the plan does, in the order it does it. Approving runs exactly this. */
function PlanSentences({ plan, done }: { plan: OnboardingPlan; done?: boolean }) {
  const { configuration, endpointName, exposure, existingDeployments } = plan.resolution
  if (!configuration) return <Text>There is no deployment to describe yet. The checks below say why.</Text>
  return <>
    <ol className={styles.steps}>
      <li><strong>{done ? 'Deployed' : 'Deploy'} in Azure.</strong> {configuration.model.modelName} ({configuration.model.modelVersion}) on {endpointName} as{' '}
        <span className={styles.name}>{configuration.deploymentName}</span>: {skuLabel(configuration.skuName)}, capacity {configuration.capacity.toLocaleString()}.{' '}
        {upgradeLabel(configuration.versionUpgradeOption)}.</li>
      {exposure.publication && <li><strong>{done ? 'Published' : 'Publish'}.</strong> On {exposure.gatewayName ?? 'a gateway'}, limited to {describeLimit(exposure.publication)}.</li>}
      {exposure.kind === 'pool' && <li><strong>{done ? 'Added' : 'Add'} to a pool.</strong> {exposure.joinsExistingModel
        ? <>{exposure.poolName}, as another deployment of {exposure.poolModelName}. It takes no traffic until someone turns it on.</>
        : <>{exposure.poolName}, as a new model of its own.</>}</li>}
    </ol>
    {!done && existingDeployments.length > 0 && <Text className={styles.muted}>
      {existingDeployments.join(', ')} {existingDeployments.length === 1 ? 'keeps' : 'keep'} running. Nothing is replaced, resized or retired.</Text>}
    <div className={styles.note}><strong>Not included.</strong> Nobody can call it until a cost center is given access.</div>
  </>
}

const checkIcons = { pass: CheckmarkCircleFilled, review: WarningRegular, block: DismissCircleRegular }
const checkWords = { pass: 'Fine', review: 'Look at this', block: 'Stops the plan' }
function Checks({ checks }: { checks: PlanCheck[] }) {
  const order = { block: 0, review: 1, pass: 2 }
  return <ul className={styles.checks}>{[...checks].sort((a, b) => order[a.result] - order[b.result]).map(check => {
    const Icon = checkIcons[check.result]
    return <li key={check.code}><Icon className={styles[check.result]} aria-label={checkWords[check.result]} /><span>{check.message}</span></li>
  })}</ul>
}

const stepNames = { deploy: 'Deploy in Azure', publish: 'Publish on the gateway', joinPool: 'Add to the pool' }
function Progress({ plan }: { plan: OnboardingPlan }) {
  return <Card title="Progress"><ul className={styles.checks} aria-live="polite">{plan.steps.map(step => <li key={step.kind}>
    {step.status === 'running' && plan.status === 'applying' ? <Spinner size="extra-tiny" aria-label="Working" />
      : step.status === 'succeeded' ? <CheckmarkCircleFilled className={styles.pass} aria-label="Done" />
        : step.status === 'failed' ? <DismissCircleRegular className={styles.block} aria-label="Failed" />
          : step.status === 'needsAttention' ? <WarningRegular className={styles.review} aria-label="Needs attention" />
            : <CircleRegular className={styles.pending} aria-label="Not started" />}
    <span>{step.message ?? stepNames[step.kind]}</span></li>)}</ul></Card>
}

function Summary({ view }: { view: CatalogEventView }) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const key = ['model-summary', view.event.id]
  const summary = useQuery({ queryKey: key, queryFn: () => api.getModelSummary(view.event.id), retry: false })
  const write = useMutation({ mutationFn: () => api.writeModelSummary(view.event.id), onSuccess: value => cache.setQueryData(key, value) })
  const { advisory, available } = summary.data ?? {}
  // Without a governed model set up there is nothing to offer, and nothing here depends on it.
  if (!advisory && !available) return null
  return <Card className={styles.advice} title={<><SparkleRegular aria-hidden /> AI summary</>} aside={<Badge appearance="outline">Advice only</Badge>}>
    {write.isError && <ErrorState context="action" title="The summary couldn't be written" error={write.error} />}
    {advisory ? <>
      <p>{advisory.output.summary}</p>
      {advisory.output.points.length > 0 && <ul>{advisory.output.points.map(point => <li key={point.explanation}>{point.explanation}</li>)}</ul>}
      {advisory.output.missingInformation.length > 0 && <Text className={styles.muted}>Not known: {advisory.output.missingInformation.join('; ')}</Text>}
      <Text size={200} className={styles.muted}>Written by {advisory.advisorName ?? 'your governed model'} on {shortTime(advisory.generatedAt)} from the facts on this page.
        It doesn't decide anything.{summary.data?.outOfDate && ' The facts have changed since.'}</Text>
    </> : <Text>Ask your governed model to say what this model is, what it costs and how it compares. It gets only the facts on this page.</Text>}
    {available && <div className={styles.actions}><Button disabled={write.isPending} onClick={() => write.mutate()}>
      {write.isPending ? 'Writing a summary…' : advisory ? 'Write it again' : 'Write a summary'}</Button></div>}
  </Card>
}

export function NewModelDetail({ view, onWritePolicy }: { view: CatalogEventView; onWritePolicy: () => void }) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const navigate = useNavigate()
  const { event, plan, outcome } = view
  const settled = () => cache.invalidateQueries({ queryKey: ['catalog-events'] })
  const act = useMutation({
    mutationFn: (action: 'approve' | 'dismiss' | 'refresh' | 'continue' | 'acknowledge') => ({
      approve: () => api.approveOnboardingPlan(event.id, plan!.resolution.digest),
      dismiss: () => api.dismissOnboardingPlan(event.id), refresh: () => api.refreshOnboardingPlan(event.id),
      continue: () => api.continueOnboardingPlan(event.id), acknowledge: () => api.acknowledgeCatalogEvent(event.id),
    }[action]()),
    onSettled: settled,
  })
  const badge = outcomeBadge(view)
  const blocked = plan?.resolution.checks.some(check => check.result === 'block') ?? false
  const deployFailed = plan?.steps.some(step => step.kind === 'deploy' && step.status === 'failed') ?? false
  const button = (label: string, action: Parameters<typeof act.mutate>[0], primary = false, disabled = false) =>
    <Button appearance={primary ? 'primary' : 'secondary'} disabled={disabled || act.isPending} onClick={() => act.mutate(action)}>{label}</Button>
  const byHand = (label: string, primary = false) => <Button appearance={primary ? 'primary' : 'subtle'}
    onClick={() => navigate(`/models?tab=endpoints&selected=${encodeURIComponent(event.endpointId)}`)}>{label}</Button>

  return <div className={styles.stack}>
    <div className={styles.headline}><h3>{modelTitle(event.model)}</h3>
      <Badge appearance="outline" color={event.kind === 'newModel' ? 'brand' : 'informative'}>{KIND_LABELS[event.kind]}</Badge>
      <Badge appearance="tint" color={badge.color}>{badge.label}</Badge></div>
    <Text className={styles.muted}>{[publisherOf(event.model), event.endpointName, regionLabel(event.location), plan?.resolution.environmentName, `found ${shortTime(event.detectedAt)}`].filter(Boolean).join(' · ')}</Text>
    {event.addedSkuName && <Text>Azure now offers {skuLabel(event.addedSkuName)} for this version.</Text>}
    {act.isError && <ErrorState context="action" title="Nothing was changed" error={act.error} announcementKey={act.submittedAt} />}

    {!plan && <>
      <p className={styles.lead}>{outcome === 'acknowledged' ? 'Marked as seen.' : 'No policy covers this, so nothing was prepared.'}</p>
      <div className={styles.actions}>{byHand('Deploy it yourself', true)}<Button onClick={onWritePolicy}>Write a policy for models like this</Button>
        {outcome === 'reported' && button('Mark as seen', 'acknowledge')}</div>
      <Card title="What Azure lists"><Text>{event.capabilities.length ? event.capabilities.map(capabilityLabel).join(', ') : 'No capabilities'} ·{' '}
        {event.skuNames.length ? event.skuNames.map(skuLabel).join(', ') : 'no deployment types'} · {event.lifecycleStatus === 'GenerallyAvailable' ? 'generally available' : event.lifecycleStatus ?? 'no lifecycle status'}</Text></Card>
    </>}

    {plan && (outcome === 'staged' || outcome === 'waiting') && <>
      {plan.reason && <MessageBar intent="warning" layout="multiline"><MessageBarBody>{plan.reason}{plan.policy.mode === 'autoApply' && ' So it is waiting for you.'}</MessageBarBody></MessageBar>}
      <p className={styles.lead}>{outcome === 'waiting' ? `This deploys automatically after ${shortTime(plan.notBefore)}.`
        : blocked ? "This plan can't run yet." : 'A plan is ready. Approve it and MOSAIC does the rest.'}</p>
      <Card title="What will happen" aside={<Text className={styles.muted}>From the policy “{plan.policy.name}”</Text>}><PlanSentences plan={plan} /></Card>
      <div className={styles.actions}>
        {button(outcome === 'waiting' ? 'Deploy it now' : 'Approve and deploy', 'approve', true, blocked)}
        {button('Dismiss', 'dismiss')}{button('Check again', 'refresh')}{byHand('Deploy it yourself instead')}
      </div>
      <Text className={styles.muted}>{act.isPending ? 'Checking Azure again…' : 'Approving creates a billed Azure deployment.'}</Text>
      <Card title="Checked for this plan" aside={<Text className={styles.muted}>{shortTime(plan.resolution.resolvedAt)}</Text>}>
        <Checks checks={plan.resolution.checks} />
        <Text>Price: {describePrice(plan.resolution.price)}</Text>
        <Text className={styles.muted}>MOSAIC checks all of this again when you approve. If anything has changed, it stops and shows you the new plan.</Text>
      </Card>
      <Summary view={view} />
    </>}

    {plan && outcome === 'applying' && <><p className={styles.lead}>MOSAIC is deploying it now.</p>
      <Progress plan={plan} /><Text className={styles.muted}>This can take several minutes. You can leave this page.</Text>
      <Card title="What will happen"><PlanSentences plan={plan} /></Card></>}

    {plan && (outcome === 'failed' || outcome === 'needsAttention') && <>
      <MessageBar intent={outcome === 'failed' ? 'error' : 'warning'} layout="multiline"><MessageBarBody>{plan.reason}</MessageBarBody></MessageBar>
      <Progress plan={plan} />
      <div className={styles.actions}>{deployFailed ? button('Check again and start over', 'refresh', true) : button('Continue', 'continue', true)}
        {byHand('Open the endpoint')}{button('Dismiss', 'dismiss')}</div>
      <Text className={styles.muted}>Continuing never creates the deployment a second time.{mayBeDeployed(plan) && " Dismissing doesn't delete it from Azure."}</Text>
    </>}

    {plan && outcome === 'applied' && <>
      <p className={styles.lead}>{plan.automatic ? `Done without asking, by “${plan.policy.name}”.` : 'Done.'}</p>
      <Card title="What was created"><PlanSentences plan={plan} done /></Card>
      <div className={styles.actions}><Button appearance="primary" onClick={() => navigate('/entitlements?tab=grants')}>Give access</Button>{byHand('Open the endpoint')}</div>
    </>}

    {plan && (outcome === 'dismissed' || outcome === 'superseded') && <>
      <p className={styles.lead}>{outcome === 'dismissed' ? describeDismissal(plan) : plan.reason ?? 'This plan is no longer needed.'}</p>
      {outcome === 'dismissed' && <div className={styles.actions}>{mayBeDeployed(plan)
        ? <>{button('Continue', 'continue')}{byHand('Open the endpoint')}</> : button('Prepare it again', 'refresh')}</div>}
    </>}

    {plan && <Card title="What happened"><ol className={styles.history}>
      <li><span className={styles.muted}>{shortTime(event.detectedAt)}</span><span>{event.detectedBy === 'schedule' ? 'Found by the scheduled check' : 'Found when an administrator read the catalog'}</span></li>
      {plan.history.map((item, index) => <li key={index}><span className={styles.muted}>{shortTime(item.at)}</span>
        <span>{historyLabel(item.action)}{item.note && `. ${item.note}`}</span></li>)}</ol></Card>}
    <details className={styles.technical}><summary>Technical details</summary><dl className={styles.facts}>
      <div><dt>Model format</dt><dd>{event.model.modelFormat}</dd></div>
      <div><dt>Deployment types</dt><dd>{event.skuNames.join(', ') || 'None'}</dd></div>
      {plan?.resolution.quota && <div><dt>Quota meter</dt><dd>{plan.resolution.quota.usageName}</dd></div>}
      {plan && <div><dt>Plan</dt><dd>{plan.id}</dd></div>}
      {plan && <div><dt>Policy revision</dt><dd>{plan.policyRevision}</dd></div>}
      {plan?.decidedBy && <div><dt>Decided by</dt><dd>{plan.automatic ? 'The policy' : plan.decidedBy}</dd></div>}
      <div><dt>Catalog read</dt><dd>{event.runId}</dd></div>
    </dl></details>
  </div>
}
