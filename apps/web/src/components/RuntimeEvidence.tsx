import { Badge, Button, MessageBar, MessageBarBody, MessageBarTitle, Text } from '@fluentui/react-components'
import {
  ArrowUploadRegular, CheckmarkCircleFilled, CircleRegular, LockClosedRegular,
} from '@fluentui/react-icons'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef } from 'react'
import { useMosaicApi } from '../api'
import { confirmedCount, evidenceQueryKey, parseProofReport, stageLabel } from '../self-hosted-evidence'
import type { BackendProtection, SelfHostedCheckName, SelfHostedLimitKind, SelfHostedRuntimeReview, SelfHostedStage } from '../types'
import { ErrorState } from './AsyncState'
import { ReadinessChecklist } from './ReadinessChecklist'
import styles from './RuntimeEvidence.module.css'

const checks: Record<SelfHostedCheckName, { label: string; detail: string }> = {
  ingress: { label: 'Local ingress', detail: 'The local address answers over TLS, and Azure-managed ingress refuses this API' },
  topology: { label: 'Topology', detail: 'One replica serves the runtime' },
  backend: { label: 'Backend identity', detail: 'The runtime reaches its backend with its own workload identity, no key' },
  boundary: { label: 'Network boundary', detail: 'A caller’s machine can’t open a connection to the model server' },
  policy: { label: 'Policy', detail: 'Calls, streaming, refusals and limits behave on this runtime' },
  telemetry: { label: 'Attribution', detail: 'Calls and refusals are traced to grants, and a budget block arrives' },
  discovery: { label: 'OAuth discovery', detail: 'MCP clients are sent to the local address to sign in' },
}
// A private model server doesn't take the runtime's workload identity, so what is measured differs.
const privateBackendDetails: Record<BackendProtection, string> = {
  apiKey: 'The runtime reaches the model server with its key, and the server refuses a call without one',
  mutualTls: 'The runtime reaches the model server with its certificate, and the server refuses a call without one',
  networkBoundary: 'The runtime reaches the model server, which checks no credential',
}
const limitLabels: Record<SelfHostedLimitKind, string> = {
  callLimit: 'call limit', callQuota: 'call quota', tokenLimit: 'tokens-per-minute limit', tokenQuota: 'token quota',
}
const stages: { stage: SelfHostedStage; note: string }[] = [
  { stage: 'closed', note: 'No caller. Needs no runtime evidence.' },
  { stage: 'qualifying', note: 'Only your own grant. Needs local ingress and topology.' },
  { stage: 'open', note: 'Any grant. Needs every check, renewed every 30 days.' },
]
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
    ? ['This plan only removes access', 'It needs no new evidence. Everyone who keeps access keeps it unchanged.']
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
    <ReadinessChecklist label="Runtime checks" items={runtime.checks.map((item) => ({
      key: item.check,
      ...checks[item.check],
      ...(item.check === 'backend' && runtime.privateBackend
        ? { label: 'Model server', detail: privateBackendDetails[runtime.privateBackend.protection] } : {}),
      state: item.state,
      neededTo: item.neededFor === 'qualifying' ? 'Qualify' : 'Open',
      checkedAt: item.checkedAt ?? null,
      expiresAt: item.expiresAt ?? null,
      note: item.check === 'policy' && item.state === 'confirmed' && unseen.length > 0
        && `Not seen working yet: ${unseen.map((kind) => limitLabels[kind]).join(', ')}`,
    }))} />
    {runtime.appliedStage
      ? <RecordProofRun gatewayId={gatewayId} runtimeId={runtime.runtimeId} onRecorded={onRecorded} />
      : <Text block size={200}>After you apply, run the self-hosted verifier from a machine that can reach {runtime.ingressOrigin}, then record its report here.</Text>}
    <Text block size={200}>{latest ? `Last measured ${new Date(latest).toLocaleString()}. ` : ''}MOSAIC records what
      the verifier measured. It does not call the local gateway itself.</Text>
  </div>
}
