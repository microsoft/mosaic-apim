import { Badge, Button, MessageBar, MessageBarBody, Select, Switch, Text, ToggleButton } from '@fluentui/react-components'
import { AddRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMosaicApi } from '../api'
import { useEnvironmentCatalog } from '../environments'
import {
  describeDeployment, describeEndpoints, describeExposure, describeMatch, describeMode, describeSafety, KIND_LABELS, modelTitle, outcomeBadge, type PolicyNames, shortTime,
} from '../model-onboarding'
import type { CatalogEvent, CatalogEventView, OnboardingPolicy, OnboardingStatus } from '../onboarding-api'
import { ErrorState, Loading } from './AsyncState'
import { NewModelDetail } from './NewModelDetail'
import { OnboardingPolicyEditor, PolicyRows } from './OnboardingPolicyEditor'
import { RemovalDialog } from './RemovalDialog'
import { ResourceWorkbench } from './ResourceWorkbench'
import { useWorkbenchLocation } from './useWorkbenchLocation'
import { completeWorkspaceNavigation } from './WorkspaceLeaveGuard'
import styles from './ModelOnboarding.module.css'

const INTERVALS = [[1, 'every hour'], [6, 'every 6 hours'], [12, 'every 12 hours'], [24, 'every day'], [168, 'every week']] as const
const POLL_MS = 3000
// The worker finds models and starts waiting plans by itself, so the page keeps looking when nothing is running.
const IDLE_POLL_MS = 30_000

function Switches({ status }: { status: OnboardingStatus }) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const { settings } = status
  const save = useMutation({
    mutationFn: (change: Partial<OnboardingStatus['settings']>) => api.saveOnboardingSettings({
      expectedRevision: settings.revision, watchEnabled: settings.watchEnabled, watchIntervalHours: settings.watchIntervalHours,
      automationEnabled: settings.automationEnabled, ...change,
    }),
    onSuccess: value => cache.setQueryData(['onboarding-status'], value),
    onError: () => cache.invalidateQueries({ queryKey: ['onboarding-status'] }),
  })
  const hours = settings.watchIntervalHours
  return <div className={styles.stack}>
    {save.isError && <ErrorState context="action" title="The setting wasn't saved" error={save.error} announcementKey={save.submittedAt} />}
    <div className={styles.switches}>
      <div className={styles.switchRow}>
        <Switch label="Check for new models" checked={settings.watchEnabled} disabled={save.isPending} onChange={(_, data) => save.mutate({ watchEnabled: data.checked })} />
        <div className={styles.inline}>
          {settings.watchEnabled && <Select size="small" aria-label="How often" value={hours} disabled={save.isPending} onChange={(_, data) => save.mutate({ watchIntervalHours: Number(data.value) })}>
            {[...(INTERVALS.some(([value]) => value === hours) ? [] : [[hours, `every ${hours} hours`] as const]), ...INTERVALS].map(([value, label]) => <option key={value} value={value}>{label}</option>)}</Select>}
          <Text className={styles.muted}>{settings.watchEnabled
            ? `${status.supportedEndpoints} endpoint${status.supportedEndpoints === 1 ? '' : 's'}. ${status.lastCheckedAt ? `Last read ${shortTime(status.lastCheckedAt)}.` : 'Not read yet.'}`
            : 'Off. MOSAIC reads a catalog only when someone selects Discover changes.'}</Text></div>
      </div>
      <div className={styles.switchRow}>
        <Switch label="Automatic deployment" checked={settings.automationEnabled} disabled={save.isPending} onChange={(_, data) => save.mutate({ automationEnabled: data.checked })} />
        <Text className={styles.muted}>{!settings.automationEnabled ? 'Off. Every policy asks first, whatever it says.'
          : `${status.automaticPolicies === 0 ? 'No policy may' : status.automaticPolicies === 1 ? '1 policy may' : `${status.automaticPolicies} policies may`} deploy without asking. Turn this off to stop it at once.`}</Text>
      </div>
    </div>
    {status.automationBlockedReason && <MessageBar intent="warning"><MessageBarBody>{status.automationBlockedReason}</MessageBarBody></MessageBar>}
    {status.failedEndpoints.length > 0 && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      The last read of {status.failedEndpoints.join(', ')} didn't finish. MOSAIC tries again within the hour. Model discovery on the endpoint says why.</MessageBarBody></MessageBar>}
  </div>
}

type Filter = 'all' | 'needsYou' | 'deployed' | 'told'
const filters: { key: Filter; label: string; test: (item: CatalogEventView) => boolean }[] = [
  { key: 'all', label: 'All', test: () => true },
  { key: 'needsYou', label: 'Needs you', test: item => ['staged', 'failed', 'needsAttention'].includes(item.outcome) },
  { key: 'deployed', label: 'Deployed', test: item => item.outcome === 'applied' },
  { key: 'told', label: 'Told you only', test: item => item.outcome === 'reported' },
]

export function NewModels() {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const [params, setParams] = useSearchParams()
  const workbench = useWorkbenchLocation({ section: 'newModels' })
  const [filter, setFilter] = useState<Filter>('all')
  const [seed, setSeed] = useState<CatalogEvent>()
  const [removing, setRemoving] = useState<OnboardingPolicy | null>(null)
  const showPolicies = params.get('view') === 'policies'

  const status = useQuery({ queryKey: ['onboarding-status'], queryFn: api.getOnboardingStatus, refetchInterval: IDLE_POLL_MS })
  const events = useQuery({
    queryKey: ['catalog-events'], queryFn: api.listCatalogEvents,
    refetchInterval: query => query.state.data?.some(item => item.outcome === 'applying') ? POLL_MS : IDLE_POLL_MS,
  })
  const policies = useQuery({ queryKey: ['onboarding-policies'], queryFn: api.listOnboardingPolicies })
  const choices = useQuery({ queryKey: ['onboarding-choices'], queryFn: api.getOnboardingChoices })
  const gateways = useQuery({ queryKey: ['gateways'], queryFn: api.listGateways })
  const pools = useQuery({ queryKey: ['model-pools'], queryFn: () => api.listModelPools() })
  const environments = useEnvironmentCatalog()
  const names: PolicyNames = { endpoints: choices.data?.endpoints, gateways: gateways.data, pools: pools.data, environments: environments.data }
  const refreshPolicies = () => Promise.all(['onboarding-policies', 'onboarding-status'].map(key => cache.invalidateQueries({ queryKey: [key] })))
  const remove = useMutation({
    mutationFn: (policy: OnboardingPolicy) => api.deleteOnboardingPolicy(policy.id, policy.revision),
    onSuccess: async () => { setRemoving(null); workbench.select(null); await refreshPolicies() },
  })

  function show(view: 'events' | 'policies') {
    setParams(current => {
      const next = new URLSearchParams(current)
      for (const key of ['selected', 'workbench', 'mode', 'view']) next.delete(key)
      if (view === 'policies') next.set('view', view)
      return next
    })
  }
  function writePolicy(event?: CatalogEvent) {
    setSeed(event)
    setParams(current => {
      const next = new URLSearchParams(current)
      next.set('view', 'policies'); next.set('mode', 'new'); next.set('workbench', '/models:newModels'); next.delete('selected')
      return next
    })
  }

  const editing = workbench.mode === 'edit' ? policies.data?.find(item => item.id === workbench.selectedId) : undefined
  if (showPolicies && (workbench.mode === 'new' || editing)) {
    if (choices.isPending || gateways.isPending || pools.isPending) return <Loading label="Loading what a policy can choose" />
    return <OnboardingPolicyEditor key={editing?.id ?? 'new'} value={editing} seed={seed} names={names} choices={choices.data}
      gateways={gateways.data ?? []} pools={pools.data ?? []} loadError={choices.error ?? gateways.error ?? pools.error}
      onBack={() => { setSeed(undefined); workbench.close() }}
      onSaved={async id => { setSeed(undefined); completeWorkspaceNavigation(() => workbench.close(id)); await refreshPolicies() }} />
  }

  const found = events.data ?? []
  const shown = found.filter(filters.find(item => item.key === filter)!.test)
  const needsYou = found.filter(filters[1].test).length
  return <div className={styles.stack}>
    {status.isError ? <ErrorState error={status.error} /> : status.data ? <Switches status={status.data} /> : <Loading label="Loading onboarding settings" />}
    <div className={styles.toggles} role="group" aria-label="View">
      <ToggleButton shape="circular" checked={!showPolicies} onClick={() => show('events')}>What was found ({found.length})</ToggleButton>
      <ToggleButton shape="circular" checked={showPolicies} onClick={() => show('policies')}>Policies ({policies.data?.length ?? 0})</ToggleButton>
    </div>
    {showPolicies ? <ResourceWorkbench title="Onboarding policies" description="What MOSAIC does when Azure lists something new. A model that no policy covers is only reported."
      actions={<Button appearance="primary" icon={<AddRegular />} onClick={() => writePolicy()}>New policy</Button>}
      items={policies.data ?? []} getId={item => item.id} selectedId={workbench.selectedId} onSelect={workbench.select} listLabel="Onboarding policies" detailLabel="Selected policy"
      emptyList={policies.isPending ? <Loading label="Loading policies" /> : policies.isError ? <ErrorState error={policies.error} /> : 'No policies yet. New models are reported and nothing is prepared.'}
      emptySelection="Select a policy to read what it does." missingSelection="This policy is no longer available."
      renderListItem={item => <div className={styles.listRow}><strong>{item.name}</strong>
        <span className={styles.listMeta}>{describeEndpoints(item, names).map(line => line.split(' · ')[0]).join(', ')}</span>
        <span className={styles.badges}><Badge appearance="tint" color={item.enabled ? 'success' : 'informative'}>{item.enabled ? 'On' : 'Off'}</Badge>
          <Badge appearance="outline" color={item.mode === 'autoApply' ? 'warning' : 'informative'}>{item.mode === 'autoApply' ? 'Automatic' : 'Asks first'}</Badge></span></div>}
      renderDetail={item => <div className={styles.stack}>
        <div className={styles.headline}><h3>{item.name}</h3>
          <Badge appearance="tint" color={item.enabled ? 'success' : 'informative'}>{item.enabled ? 'On' : 'Off'}</Badge></div>
        <Text>{!item.enabled ? 'This policy is off, so it does nothing.' : item.mode === 'stageForApproval' ? 'This policy asks before it deploys.'
          : status.data?.settings.automationEnabled ? 'This policy deploys without asking.' : 'This policy would deploy without asking, but automatic deployment is off. It asks first.'}</Text>
        {item.description && <Text>{item.description}</Text>}
        <PolicyRows parts={[
          { key: 'when', title: 'When', text: describeMatch(item) }, { key: 'where', title: 'On', text: describeEndpoints(item, names) },
          { key: 'deploy', title: 'Deploy as', text: describeDeployment(item) }, { key: 'then', title: 'Then', text: describeExposure(item, names) },
          { key: 'how', title: 'Ask first?', text: describeMode(item) }, { key: 'safety', title: 'Safety limits', text: describeSafety(item) },
        ]} />
        <div className={styles.actions}><Button appearance="primary" onClick={() => workbench.open('edit', item.id)}>Edit</Button><Button onClick={() => setRemoving(item)}>Delete</Button></div>
        <Text size={200} className={styles.muted}>Last changed {shortTime(item.updatedAt)}. Plans already prepared keep the policy as it was.</Text>
      </div>} />
      : <ResourceWorkbench title="New models" description="Everything MOSAIC found on your Azure endpoints since their first read, and what happened to it."
        toolbar={<div className={styles.toggles} role="group" aria-label="Filter">{filters.map(item => <ToggleButton key={item.key} size="small" shape="circular" checked={filter === item.key}
          onClick={() => { setFilter(item.key); workbench.select(null) }}>{item.label} ({found.filter(item.test).length})</ToggleButton>)}</div>}
        items={shown} getId={item => item.event.id} selectedId={workbench.selectedId} onSelect={workbench.select} listLabel="New models" detailLabel="Selected model" boundedList
        emptyList={events.isPending ? <Loading label="Loading new models" /> : events.isError ? <ErrorState error={events.error} />
          : found.length ? 'No models match this filter.' : 'Nothing new yet. The first read of each endpoint is the starting point, and later reads show what changed.'}
        emptySelection={needsYou ? `${needsYou} ${needsYou === 1 ? 'model needs' : 'models need'} you. Select one to see its plan.` : 'Select a model to see what was found and what MOSAIC did about it.'}
        missingSelection={events.isPending ? <Loading label="Loading this model" /> : filter !== 'all' ? "This model doesn't match the filter." : 'This model is no longer listed here.'}
        renderListItem={item => { const badge = outcomeBadge(item); return <div className={styles.listRow}><strong>{modelTitle(item.event.model)}</strong>
          <span className={styles.listMeta}>{item.event.endpointName} · {shortTime(item.event.detectedAt)}</span>
          <span className={styles.badges}><Badge appearance="outline" color={item.event.kind === 'newModel' ? 'brand' : 'informative'}>{KIND_LABELS[item.event.kind]}</Badge>
            <Badge appearance="tint" color={badge.color}>{badge.label}</Badge></span></div> }}
        renderDetail={item => <NewModelDetail key={item.event.id} view={item} onWritePolicy={() => writePolicy(item.event)} />} />}
    <RemovalDialog open={removing !== null} title={`Delete ${removing?.name ?? 'this policy'}?`} confirmLabel="Delete policy" refusalTitle="The policy wasn't deleted"
      pending={remove.isPending} error={remove.error} onConfirm={() => removing && remove.mutate(removing)} onCancel={() => { setRemoving(null); remove.reset() }}>
      <Text>New models it covered are only reported from now on. Deployments it made stay, and so do plans already prepared.</Text>
    </RemovalDialog>
  </div>
}
