import { Badge, Button, MessageBar, MessageBarBody, MessageBarTitle, Text } from '@fluentui/react-components'
import {
  ArrowUploadRegular, CheckmarkCircleFilled, CircleRegular, ClockRegular, DismissCircleRegular, LockClosedRegular,
} from '@fluentui/react-icons'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef } from 'react'
import { useMosaicApi } from '../api'
import { confirmedCount, evidenceQueryKey, parseProofReport, stageLabel } from '../self-hosted-evidence'
import type { SelfHostedCheckName, SelfHostedLimitKind, SelfHostedRuntimeReview, SelfHostedStage } from '../types'
import { ErrorState } from './AsyncState'
import styles from './RuntimeEvidence.module.css'

const checks: Record<SelfHostedCheckName, { label: string; detail: string }> = {
  ingress: { label: 'Local ingress', detail: 'The local address answers over TLS, and Azure-managed ingress refuses this API' },
  topology: { label: 'Topology', detail: 'One replica serves the runtime' },
  backend: { label: 'Backend identity', detail: 'The runtime reaches its backend with its own workload identity, no key' },
  policy: { label: 'Policy', detail: 'Calls, streaming, refusals and limits behave on this runtime' },
  telemetry: { label: 'Attribution', detail: 'Calls and refusals are traced to grants, and a budget block arrives' },
  discovery: { label: 'OAuth discovery', detail: 'MCP clients are sent to the local address to sign in' },
}
const limitLabels: Record<SelfHostedLimitKind, string> = {
  callLimit: 'call limit', callQuota: 'call quota', tokenLimit: 'tokens-per-minute limit', tokenQuota: 'token quota',
}
const stages: { stage: SelfHostedStage; note: string }[] = [
  { stage: 'closed', note: 'No caller. Needs no runtime evidence.' },
  { stage: 'qualifying', note: 'Only your own grant. Needs local ingress and topology.' },
  { stage: 'open', note: 'Any grant. Needs every check, renewed every 30 days.' },
]
const states = {
  confirmed: { label: 'Confirmed', icon: <CheckmarkCircleFilled aria-hidden />, className: styles.good },
  failed: { label: 'Failed', icon: <DismissCircleRegular aria-hidden />, className: styles.bad },
  expired: { label: 'Expired', icon: <ClockRegular aria-hidden />, className: styles.warn },
  unproven: { label: 'Not proven', icon: <CircleRegular aria-hidden />, className: styles.warn },
}

const day = (value?: string | null) => value ? new Date(value).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '—'

export function RecordProofRun({ gatewayId, runtimeId, onRecorded }: {
  gatewayId: string
  runtimeId: string
  onRecorded?: () => void
}) {
  const api = useMosaicApi()
  const cache = useQueryClient()
  const input = useRef<HTMLInputElement>(null)
  const record = useMutation({
    mutationFn: async (file: File) => api.recordSelfHostedEvidence(gatewayId, runtimeId, await parseProofReport(file)),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: evidenceQueryKey(gatewayId, runtimeId) })
      onRecorded?.()
    },
  })
  return <div className={styles.record}>
    <input ref={input} type="file" hidden accept=".json,application/json" aria-label="Proof run report (.json)"
      onChange={(event) => {
        const file = event.target.files?.[0]
        event.target.value = ''
        if (file) record.mutate(file)
      }} />
    <Button icon={<ArrowUploadRegular />} disabledFocusable={record.isPending}
      onClick={() => { if (!record.isPending) input.current?.click() }}>
      {record.isPending ? 'Recording…' : 'Record proof run'}
    </Button>
    {record.isSuccess && <Text role="status" size={200}>Proof run recorded.</Text>}
    {record.isError && <ErrorState error={record.error} />}
  </div>
}

function Verdict({ runtime }: { runtime: SelfHostedRuntimeReview }) {
  if (runtime.blockers.length) return <MessageBar intent="warning" layout="multiline">
    <MessageBarBody><MessageBarTitle>Apply blocked</MessageBarTitle>
      <ul className={styles.blockers}>{runtime.blockers.map((reason) => <li key={reason}>{reason}</li>)}</ul>
    </MessageBarBody>
  </MessageBar>
  const [title, body] = runtime.narrowing
    ? ['This plan only removes access', 'Removing access never waits for evidence. Everyone who keeps access keeps it unchanged.']
    : runtime.stage === 'closed'
      ? ['Apply attaches this API closed', 'No caller is enabled, so the runtime refuses every call. That is enough to confirm its ingress and topology.']
      : runtime.stage === 'qualifying'
        ? ['Apply is allowed for your own grant only', `This plan enables one caller: you. Call ${runtime.gatewayName} to prove the remaining checks. Anyone else’s grant stays blocked until every check is confirmed.`]
        : ['Every check is confirmed', `${runtime.gatewayName} can serve the callers in this plan.`]
  return <MessageBar intent={runtime.stage === 'open' && !runtime.narrowing ? 'success' : 'info'} layout="multiline">
    <MessageBarBody><MessageBarTitle>{title}</MessageBarTitle> {body}</MessageBarBody>
  </MessageBar>
}

/** Where a self-hosted publication stands, what has been measured on its runtime, and what this plan still needs. */
export function RuntimeEvidence({ gatewayId, runtime, onRecorded }: {
  gatewayId: string
  runtime: SelfHostedRuntimeReview
  onRecorded?: () => void
}) {
  const current = stages.findIndex((item) => item.stage === runtime.stage)
  const latest = runtime.checks.map((item) => item.checkedAt ?? '').sort().at(-1)
  const unseen = runtime.limits.filter((kind) => !runtime.observedLimits.includes(kind))
  return <div className={styles.evidence}>
    <div className={styles.heading}>
      <h3>Runtime evidence</h3>
      <Badge appearance="tint" color={runtime.blockers.length ? 'warning' : 'informative'}>
        {stageLabel(runtime.stage)} · {confirmedCount(runtime.checks)}
      </Badge>
    </div>
    <ol className={styles.stages} aria-label="Stages">
      {stages.map((item, index) => <li key={item.stage} aria-current={index === current ? 'step' : undefined}
        className={index < current ? styles.past : index === current ? styles.now : styles.later}>
        <span className={styles.stage}>
          {index < current ? <CheckmarkCircleFilled aria-hidden /> : index === current
            ? <CircleRegular aria-hidden /> : <LockClosedRegular aria-hidden />}
          {index + 1}. {stageLabel(item.stage)}
        </span>
        <Text size={200}>{item.note}</Text>
      </li>)}
    </ol>
    <Verdict runtime={runtime} />
    <div className={styles.scroll} tabIndex={0} role="region" aria-label="Runtime checks">
      <table className={styles.table}>
        <thead><tr>
          <th scope="col">Check</th><th scope="col">State</th><th scope="col">Needed to</th>
          <th scope="col">Measured</th><th scope="col">Expires</th>
        </tr></thead>
        <tbody>{runtime.checks.map((item) => {
          const state = states[item.state]
          return <tr key={item.check}>
            <th scope="row"><strong>{checks[item.check].label}</strong>
              <Text block size={200}>{checks[item.check].detail}</Text>
              {item.check === 'policy' && item.state === 'confirmed' && unseen.length > 0 && <Text block size={200}>
                Not seen working yet: {unseen.map((kind) => limitLabels[kind]).join(', ')}
              </Text>}
            </th>
            <td><span className={state.className}>{state.icon} {state.label}</span></td>
            <td>{item.neededFor === 'qualifying' ? 'Qualify' : 'Open'}</td>
            <td>{day(item.checkedAt)}</td>
            <td>{day(item.expiresAt)}</td>
          </tr>
        })}</tbody>
      </table>
    </div>
    {runtime.appliedStage
      ? <RecordProofRun gatewayId={gatewayId} runtimeId={runtime.runtimeId} onRecorded={onRecorded} />
      : <Text block size={200}>After you apply, run the self-hosted verifier from a machine that can reach {runtime.ingressOrigin}, then record its report here.</Text>}
    <Text block size={200}>{latest ? `Last measured ${new Date(latest).toLocaleString()}. ` : ''}MOSAIC records what
      the verifier measured. It does not call the local gateway itself.</Text>
  </div>
}
