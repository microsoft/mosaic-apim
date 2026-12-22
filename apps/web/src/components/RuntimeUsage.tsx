import { Badge, Button, Field, Input, MessageBar, MessageBarBody, MessageBarTitle, Select, Text } from '@fluentui/react-components'
import { CheckmarkCircleFilled, CircleRegular, DismissCircleRegular, WarningRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useMosaicApi } from '../api'
import { atLeast } from '../at-least'
import type { RuntimeUsage as Usage, RuntimeUsageCheck, RuntimeUsageState, SelfHostedGateway } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { CopyButton } from './CopyButton'
import styles from './RuntimeUsage.module.css'

const usageKey = (runtime: SelfHostedGateway) => ['self-hosted-usage', runtime.parentGatewayId, runtime.id] as const
const states: Record<RuntimeUsageState, { label: string; color: 'success' | 'warning' | 'danger' | 'informative' }> = {
  counted: { label: 'Counted', color: 'success' },
  starting: { label: 'Starting', color: 'informative' },
  waiting: { label: 'Waiting', color: 'informative' },
  failing: { label: 'Can’t be read', color: 'danger' },
  notCounted: { label: 'Not counted', color: 'warning' },
}
const marks: Record<RuntimeUsageCheck['status'], { label: string; icon: ReactNode; className: string }> = {
  ok: { label: 'Passed', icon: <CheckmarkCircleFilled />, className: styles.good },
  warning: { label: 'Needs attention', icon: <WarningRegular />, className: styles.warn },
  error: { label: 'Problem', icon: <DismissCircleRegular />, className: styles.bad },
  unknown: { label: 'Not known yet', icon: <CircleRegular />, className: styles.muted },
}
const OTHER = 'other'
const STARTING_POLL_MS = 15_000
const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 })

/** Whether MOSAIC counts a self-hosted gateway's calls, and the guided setup that turns it on. */
export function RuntimeUsage({ runtime }: { runtime: SelfHostedGateway }) {
  const api = useMosaicApi()
  const [editing, setEditing] = useState(false)
  const usage = useQuery({
    queryKey: usageKey(runtime),
    queryFn: () => api.getRuntimeUsage(runtime.parentGatewayId, runtime.id),
    // The first figures arrive within minutes, so the panel shows them without a reload.
    refetchInterval: (query) => query.state.data?.state === 'starting' ? STARTING_POLL_MS : false,
  })
  if (usage.isPending) return <Loading label="Loading usage reporting" />
  if (usage.isError) return <ErrorState error={usage.error} title="Unable to load usage reporting" />
  const data = usage.data
  if (editing) return <SetUp runtime={runtime} usage={data} onDone={() => setEditing(false)} />
  const { source, totals } = data
  return <section className={styles.panel} aria-label="Usage reporting">
    <div className={styles.head}>
      <div className={styles.row}>
        <h3>Usage</h3>
        <Badge appearance="tint" color={states[data.state].color}>{states[data.state].label}</Badge>
      </div>
      {data.canCount && <Button appearance={source ? 'secondary' : 'primary'} onClick={() => setEditing(true)}>
        {source ? 'Change' : 'Set up usage reporting'}
      </Button>}
    </div>
    {!data.canCount
      ? <Text>Calls here are missing from usage, cost and budgets. This deployment doesn’t read gateway telemetry.</Text>
      : !source || !totals
      ? <Text>Calls here are missing from usage, cost and budgets.</Text>
      : <>
        {data.state === 'failing' && <MessageBar intent="error" layout="multiline"><MessageBarBody>
          <MessageBarTitle>New calls aren’t being counted</MessageBarTitle>{data.rollup?.lastError}
        </MessageBarBody></MessageBar>}
        {data.state === 'waiting'
          ? <Text>Nothing is published on this gateway yet. MOSAIC starts counting once something is.</Text>
          : data.state === 'starting'
          ? <Text>MOSAIC is reading back up to {data.historyDays} days. The first figures can take a few minutes.</Text>
          : <dl className={styles.facts}>
            <div><dt>Calls, last {totals.days} days</dt><dd>{atLeast(totals.requests.toLocaleString(), true)}</dd></div>
            <div><dt>Tokens</dt><dd>{atLeast(compact.format(totals.totalTokens), true)}</dd></div>
            <div><dt>Last call reported</dt><dd>{totals.lastCallAt
              ? new Date(totals.lastCallAt).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : 'None yet'}</dd></div>
          </dl>}
        <Text size={200} className={styles.muted}>
          Read from <span title={source.resourceId}>{source.name}</span>. Figures that include this gateway say “At least”, because it can lose calls.
        </Text>
      </>}
  </section>
}

function SetUp({ runtime, usage, onDone }: { runtime: SelfHostedGateway; usage: Usage; onDone: () => void }) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const [parent, id] = [runtime.parentGatewayId, runtime.id]
  const [picked, setPicked] = useState<string | null>(usage.source?.resourceId ?? null)
  const [typed, setTyped] = useState('')
  const [entered, setEntered] = useState('')
  const found = useQuery({ queryKey: [...usageKey(runtime), 'resources'], queryFn: () => api.getRuntimeUsageResources(parent, id) })
  const options = [...(found.data?.resources ?? [])]
  if (usage.source && !options.some((item) => sameId(item.resourceId, usage.source?.resourceId))) options.unshift(usage.source)
  // The first resource API Management sends to is chosen until someone picks another.
  const choice = options.find((item) => sameId(item.resourceId, picked))?.resourceId
    ?? (picked === OTHER ? OTHER : options[0]?.resourceId ?? OTHER)
  const resourceId = found.isPending ? '' : choice === OTHER ? entered : choice
  const checks = useQuery({
    queryKey: [...usageKey(runtime), 'checks', resourceId],
    queryFn: () => api.checkRuntimeUsage(parent, id, resourceId),
    enabled: Boolean(resourceId),
    retry: false,
  })
  const finish = (saved: Usage) => {
    cache.setQueryData(usageKey(runtime), saved)
    void cache.invalidateQueries({ queryKey: ['analytics'] })
    onDone()
  }
  const save = useMutation({ mutationFn: () => api.countRuntimeUsage(parent, id, resourceId), onSuccess: finish })
  const stop = useMutation({ mutationFn: () => api.stopRuntimeUsage(parent, id), onSuccess: finish })
  const busy = save.isPending || stop.isPending
  const unchanged = sameId(resourceId, usage.source?.resourceId)
  return <section className={styles.panel} aria-label="Set up usage reporting">
    <div className={styles.head}><h3>{usage.source ? 'Change usage reporting' : 'Set up usage reporting'}</h3>
      <Button onClick={onDone}>Cancel</Button></div>
    <ol className={styles.steps}>
      <li>
        <h4>Where does this gateway send its telemetry?</h4>
        {found.isPending ? <Loading label="Asking API Management" /> : <>
          {found.isError ? <ErrorState error={found.error} /> : found.data.problem && <Text block>{found.data.problem}</Text>}
          {options.length > 0 && <Field label="Application Insights resource"
            hint={found.data?.resources.some((item) => item.resourceId === choice) ? 'API Management already sends this gateway’s telemetry here.' : undefined}>
            <Select value={choice} onChange={(event) => setPicked(event.target.value)}>
              {options.map((item) => <option key={item.resourceId} value={item.resourceId}>{item.name}</option>)}
              <option value={OTHER}>Another resource…</option>
            </Select>
          </Field>}
          {choice === OTHER && <form className={styles.entry} onSubmit={(event) => {
            event.preventDefault()
            setEntered(typed.trim())
          }}>
            <Field label="Application Insights resource ID" hint="In the Azure portal, open the resource, then Properties.">
              <Input value={typed} onChange={(_, data) => { setTyped(data.value); setEntered('') }} />
            </Field>
            <Button type="submit" disabled={!typed.trim()}>Check</Button>
          </form>}
        </>}
      </li>
      <li>
        <h4>Is everything arriving?</h4>
        {!resourceId ? <Text className={styles.muted}>MOSAIC checks the resource once you choose it.</Text>
          : checks.isPending ? <Loading label="Checking the resource" />
          : checks.isError ? <ErrorState error={checks.error} />
          : <>
            <ul className={styles.checks}>{checks.data.checks.map((item) => <Check key={item.id} item={item} />)}</ul>
            {!checks.data.ready && <div className={styles.row}>
              <Button size="small" disabledFocusable={checks.isFetching} onClick={() => { if (!checks.isFetching) void checks.refetch() }}>
                {checks.isFetching ? 'Checking…' : 'Check again'}
              </Button>
              <Text size={200} className={styles.muted}>You can start now. Figures appear once this is fixed.</Text>
            </div>}
          </>}
      </li>
      <li>
        <h4>What to expect</h4>
        <Text>This gateway reports its own calls. If it loses its connection to Azure, some never arrive, so MOSAIC marks each figure it affects with “At least”.</Text>
      </li>
    </ol>
    {(save.isError || stop.isError) && <ErrorState error={save.error ?? stop.error} />}
    <div className={styles.row}>
      <Button appearance="primary" disabled={!resourceId || checks.isError || unchanged} disabledFocusable={busy}
        onClick={() => { if (!busy) save.mutate() }}>
        {save.isPending ? 'Saving…' : usage.source ? 'Use this resource' : 'Start counting this gateway'}
      </Button>
      {usage.source && <Button disabledFocusable={busy} onClick={() => { if (!busy) stop.mutate() }}>
        {stop.isPending ? 'Stopping…' : 'Stop counting'}
      </Button>}
      <Text size={200} className={styles.muted}>
        {usage.source ? 'Calls already counted are kept.' : `Reads back up to ${usage.historyDays} days.`}
      </Text>
    </div>
  </section>
}

function Check({ item }: { item: RuntimeUsageCheck }) {
  const mark = marks[item.status]
  return <li>
    <span role="img" aria-label={mark.label} className={mark.className}>{mark.icon}</span>
    <div>
      <Text>{item.title}</Text>
      {item.status !== 'ok' && <Text block size={200}>{item.detail}</Text>}
      {item.command && <details>
        <summary>Command that gives access</summary>
        <code>{item.command}</code>
        <CopyButton value={item.command} label="command" />
      </details>}
    </div>
  </li>
}

function sameId(left?: string | null, right?: string | null) {
  return Boolean(left) && left?.toLowerCase() === right?.toLowerCase()
}
