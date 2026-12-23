import {
  Accordion, AccordionHeader, AccordionItem, AccordionPanel, Badge, Button, Checkbox, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface,
  DialogTitle, Field, Input, MessageBar, MessageBarBody, Radio, RadioGroup, Select, Switch, Text, Textarea,
} from '@fluentui/react-components'
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query'
import { type ReactNode, useRef, useState } from 'react'
import type { WeeklyTimeWindow } from '../admin-types'
import { useMosaicApi } from '../api'
import { DAY_NAMES, zoneLabel } from '../approval-policy'
import { environmentLabel } from '../environments'
import {
  capabilityLabel, describeDeployment, describeEndpoints, describeExposure, describeMatch, describeMode, describePreview, describeSafety, isProvisioned,
  modelTitle, newPolicy, newPublication, type PolicyNames, type PolicyPart, policyProblems, PREVIEW_LABELS, regionLabel, skuLabel, upgradeLabel,
} from '../model-onboarding'
import type { CatalogEvent, OnboardingChoices, OnboardingPolicy, OnboardingPolicyInput } from '../onboarding-api'
import type { Gateway, ModelPool } from '../types'
import { ErrorState } from './AsyncState'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { WorkspaceEditorFrame } from './WorkspaceEditorFrame'
import styles from './ModelOnboarding.module.css'

type PartKey = PolicyPart
interface PartProps { policy: OnboardingPolicyInput; onChange: (policy: OnboardingPolicyInput) => void }
const TIME_ZONES = ['UTC', 'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles', 'Europe/London', 'Europe/Paris', 'Asia/Kolkata', 'Asia/Singapore', 'Asia/Tokyo', 'Australia/Sydney']
const LOCAL_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone

export function PolicyRows({ parts, onEdit, after }: {
  parts: { key: string; title: string; text: string[] }[]; onEdit?: (key: string) => void; after?: ReactNode
}) {
  return <dl className={styles.rows}>{parts.map(item => <div className={styles.row} key={item.key}><dt>{item.title}</dt>
    <dd>{item.text.map((line, index) => <span key={index}>{line}</span>)}</dd>
    {onEdit && <Button aria-label={`Change ${item.title.toLowerCase().replace('?', '')}`} onClick={() => onEdit(item.key)}>Change</Button>}</div>)}{after}</dl>
}
function Row({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <div className={styles.field}><div className={styles.fieldLabel}>{label}{hint && <small>{hint}</small>}</div><div>{children}</div></div>
}
function toggled<T>(values: T[], value: T, on: boolean) {
  return on ? [...values.filter(item => item !== value), value] : values.filter(item => item !== value)
}
function Boxes<T extends string>({ label, options, values, onChange, name = value => value, any }: {
  label: string; options: readonly T[]; values: T[]; onChange: (values: T[]) => void; name?: (value: T) => string; any?: string
}) {
  const all = [...options, ...values.filter(item => !options.includes(item))]
  return <div className={styles.tight}><div className={styles.boxes} role="group" aria-label={label}>{all.map(item => <Checkbox key={item} label={name(item)}
    checked={values.includes(item)} onChange={(_, data) => onChange(toggled(values, item, data.checked === true))} />)}
    {!all.length && <Text className={styles.muted}>Nothing to choose until an endpoint's catalog has been read.</Text>}</div>
    {any && all.length > 0 && !values.length && <Text size={200} className={styles.muted}>{any}</Text>}</div>
}
/** Blank is "no value". Anything that isn't a number above zero stays for the problem line to name. */
function NumberInput({ label, value, onChange, placeholder, step = 1 }: {
  label: string; value: number | null; onChange: (value: number | null) => void; placeholder?: string; step?: number
}) {
  return <Input className={styles.number} type="number" min={0} step={step} aria-label={label} placeholder={placeholder} value={value == null || Number.isNaN(value) ? '' : String(value)}
    onChange={(_, data) => onChange(data.value === '' ? null : Number(data.value))} />
}

function WhenPart({ policy, onChange, choices }: PartProps & { choices?: OnboardingChoices }) {
  const { match } = policy
  const set = (change: Partial<typeof match>) => onChange({ ...policy, match: { ...match, ...change } })
  return <div>
    <Row label="What is new"><Boxes label="What is new" options={['newModel', 'newVersion', 'newDeploymentType'] as const} values={match.events} onChange={events => set({ events })}
      name={kind => ({ newModel: 'New models', newVersion: 'New versions of a model', newDeploymentType: 'New deployment types' })[kind]} /></Row>
    <Row label="From"><Boxes label="Publishers" options={choices?.publishers ?? []} values={match.publishers} onChange={publishers => set({ publishers })} any="None ticked, so any publisher." /></Row>
    <Row label="Name" hint="Separate with commas"><div className={styles.tight}>
      <Input aria-label="Model names" value={match.namePatterns.join(', ')} placeholder="Any name"
        onChange={(_, data) => set({ namePatterns: data.value.split(',').map((item, index, all) => index === all.length - 1 ? item.trimStart() : item.trim()).filter((item, index, all) => item || index === all.length - 1 && all.length > 1) })} />
      <Text size={200} className={styles.muted}>Use * for the part that varies. gpt-4* covers every name that starts with gpt-4.</Text></div></Row>
    <Row label="That does" hint="All of these"><Boxes label="Capabilities" options={choices?.capabilities ?? []} values={match.capabilities} onChange={capabilities => set({ capabilities })} name={capabilityLabel} any="None ticked, so anything." /></Row>
    <Row label="Previews"><Checkbox label="Include models that aren't generally available yet" checked={match.includePreview} onChange={(_, data) => set({ includePreview: data.checked === true })} /></Row>
  </div>
}

function WherePart({ policy, onChange, choices, names }: PartProps & { choices?: OnboardingChoices; names: PolicyNames }) {
  const endpoints = choices?.endpoints ?? []
  const readOnly = endpoints.filter(item => policy.endpointIds.includes(item.id) && !item.managed)
  return <div className={styles.stack}>
    <div className={styles.tight} role="group" aria-label="Endpoints">{endpoints.map(item => <Checkbox key={item.id} checked={policy.endpointIds.includes(item.id)}
      label={<>{item.name} <span className={styles.muted}>· {regionLabel(item.location)} · {environmentLabel(names.environments, item.environment)}{!item.managed && ' · Read-only'}</span></>}
      onChange={(_, data) => onChange({ ...policy, endpointIds: toggled(policy.endpointIds, item.id, data.checked === true) })} />)}
      {!endpoints.length && <Text>No endpoint has a model catalog MOSAIC can check on a schedule. Register a Commercial Azure OpenAI or Foundry resource first.</Text>}</div>
    <Text className={styles.muted}>A policy covers only the endpoints you name, so one registered later isn't included.</Text>
    {readOnly.length > 0 && <MessageBar intent="warning" layout="multiline"><MessageBarBody>{readOnly.map(item => item.name).join(', ')} {readOnly.length === 1 ? 'is' : 'are'} Read-only in MOSAIC, so plans there can't run. Turn on Manage deployments on the endpoint.</MessageBarBody></MessageBar>}
  </div>
}

function DeployPart({ policy, onChange, choices }: PartProps & { choices?: OnboardingChoices }) {
  const { deployment } = policy
  const { capacity, skuPreference } = deployment
  const set = (change: Partial<typeof deployment>) => onChange({ ...policy, deployment: { ...deployment, ...change } })
  const offered = [...new Set([...(choices?.skuNames ?? []), ...skuPreference])]
  const slots = Math.min(skuPreference.length + 1, offered.length, 4)
  const pick = (index: number, value: string) => set({ skuPreference: value
    ? [...skuPreference.slice(0, index), value, ...skuPreference.slice(index + 1).filter(item => item !== value)] : skuPreference.slice(0, index) })
  return <div>
    <Row label="Deployment type" hint="The first with free quota"><div className={styles.inline}>
      {offered.length ? Array.from({ length: slots }, (_, index) => <Select key={index} aria-label={`Choice ${index + 1}`} value={skuPreference[index] ?? ''} onChange={(_, data) => pick(index, data.value)}>
        <option value="">{index ? 'Nothing else' : 'Choose a type'}</option>
        {offered.filter(item => item === skuPreference[index] || !skuPreference.slice(0, index).includes(item)).map(item => <option key={item} value={item}>{index ? 'then ' : ''}{skuLabel(item)}</option>)}</Select>)
        : <Text className={styles.muted}>Nothing to choose until an endpoint's catalog has been read.</Text>}</div></Row>
    <Row label="Capacity" hint="In Azure's own units"><div className={styles.tight}>
      <RadioGroup aria-label="How much" value={capacity.strategy} onChange={(_, data) => set({ capacity: data.value === 'fixed' ? { strategy: 'fixed', fixed: null, ceiling: null } : { strategy: 'maxAvailable', fixed: null, ceiling: null } })}>
        <Radio value="maxAvailable" label="All the free quota" /><Radio value="fixed" label="A set amount" /></RadioGroup>
      <div className={styles.inline}>{capacity.strategy === 'fixed'
        ? <><Text>Capacity</Text><NumberInput label="Capacity" value={capacity.fixed} onChange={fixed => set({ capacity: { ...capacity, fixed } })} /></>
        : <><Text>but no more than</Text><NumberInput label="Most capacity" placeholder="No ceiling" value={capacity.ceiling} onChange={ceiling => set({ capacity: { ...capacity, ceiling } })} /></>}</div>
      <Text size={200} className={styles.muted}>For most pay-as-you-go models, one unit is 1,000 tokens a minute. Taking all the free quota leaves none for the next model.</Text></div></Row>
    <Row label="Name"><div className={styles.tight}><Input aria-label="Deployment name" value={deployment.nameTemplate} onChange={(_, data) => set({ nameTemplate: data.value })} />
      <Text size={200} className={styles.muted}>{'{model} and {version} are filled in, and are both needed so that versions never share a name. {sku} adds the deployment type.'}</Text></div></Row>
    <Row label="Later upgrades" hint="Of this deployment"><Select aria-label="Later upgrades" value={deployment.versionUpgradeOption} onChange={(_, data) => set({ versionUpgradeOption: data.value as typeof deployment.versionUpgradeOption })}>
      {['NoAutoUpgrade', 'OnceCurrentVersionExpired', 'OnceNewDefaultVersionAvailable'].map(item => <option key={item} value={item}>{upgradeLabel(item)}</option>)}</Select></Row>
  </div>
}

function ThenPart({ policy, onChange, gateways, pools }: PartProps & { gateways: Gateway[]; pools: ModelPool[] }) {
  const { exposure } = policy
  const { publication } = exposure
  const set = (next: Partial<typeof exposure>) => onChange({ ...policy, exposure: { kind: 'none', publication: null, pool: null, ...next } })
  const setPublication = (change: Partial<NonNullable<typeof publication>>) => publication && set({ kind: 'publication', publication: { ...publication, ...change } })
  return <div>
    <Row label="After it is deployed"><RadioGroup aria-label="After it is deployed" value={exposure.kind} onChange={(_, data) => {
      if (data.value === 'publication') set({ kind: 'publication', publication: newPublication(gateways[0]?.id ?? '') })
      else if (data.value === 'pool') set({ kind: 'pool', pool: { poolId: pools[0]?.id ?? '' } })
      else set({})
    }}><Radio value="none" label="Leave it unpublished" /><Radio value="publication" label="Publish it on a gateway" disabled={!gateways.length} />
      <Radio value="pool" label="Add it to a pool" disabled={!pools.length} /></RadioGroup></Row>
    {publication && <>
      <Row label="Gateway"><Select aria-label="Gateway" value={publication.gatewayId} onChange={(_, data) => setPublication({ gatewayId: data.value })}>
        {gateways.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</Select></Row>
      <Row label="Limit" hint="For each subscription"><div className={styles.tight}>
        <div className={styles.inline}><NumberInput label="Tokens a minute" placeholder="No limit" value={publication.tokensPerMinute} onChange={tokensPerMinute => setPublication({ tokensPerMinute })} /><Text>tokens a minute</Text></div>
        <div className={styles.inline}><NumberInput label="Token allowance" placeholder="No limit" value={publication.tokenQuota} onChange={tokenQuota => setPublication({ tokenQuota, tokenQuotaPeriod: tokenQuota == null ? null : publication.tokenQuotaPeriod ?? 'Monthly' })} />
          <Text>tokens</Text><Select aria-label="Token allowance period" disabled={publication.tokenQuota == null} value={publication.tokenQuotaPeriod ?? 'Monthly'} onChange={(_, data) => setPublication({ tokenQuotaPeriod: data.value as typeof publication.tokenQuotaPeriod })}>
            {[['Hourly', 'an hour'], ['Daily', 'a day'], ['Weekly', 'a week'], ['Monthly', 'a month'], ['Yearly', 'a year']].map(([value, label]) => <option key={value} value={value}>{label}</option>)}</Select></div>
      </div></Row>
      <Row label="Callers sign in with"><div className={styles.boxes}><Checkbox label="Keys" checked={publication.keysEnabled} onChange={(_, data) => setPublication({ keysEnabled: data.checked === true })} />
        <Checkbox label="Microsoft Entra ID" checked={publication.entraEnabled} onChange={(_, data) => setPublication({ entraEnabled: data.checked === true })} /></div></Row>
    </>}
    {exposure.pool && <Row label="Pool"><div className={styles.tight}><Select aria-label="Pool" value={exposure.pool.poolId} onChange={(_, data) => set({ kind: 'pool', pool: { poolId: data.value } })}>
      {pools.map(item => <option key={item.id} value={item.id}>{item.displayName}</option>)}</Select>
      <Text size={200} className={styles.muted}>If the pool already serves the model, the new deployment joins it and takes no traffic until someone turns it on. Otherwise the pool gains a new model.</Text></div></Row>}
    <Text className={styles.muted}>Nobody can call it until a cost center is given access. A policy never does that.</Text>
  </div>
}

function HowPart({ policy, onChange }: PartProps) {
  return <RadioGroup aria-label="Ask first?" value={policy.mode} onChange={(_, data) => onChange({ ...policy, mode: data.value as OnboardingPolicyInput['mode'] })}>
    <Radio value="stageForApproval" label={<><strong>Yes, ask first.</strong> MOSAIC prepares a plan, and an administrator approves it with one click.</>} />
    <Radio value="autoApply" label={<><strong>No, deploy without asking.</strong> Only inside the safety limits. Anything outside them waits for an administrator.</>} />
  </RadioGroup>
}

function SafetyPart({ policy, onChange }: PartProps) {
  const { guardrails } = policy
  const set = (change: Partial<typeof guardrails>) => onChange({ ...policy, guardrails: { ...guardrails, ...change } })
  if (policy.mode !== 'autoApply') return <Text>This policy asks first, so nothing is deployed until an administrator approves it. Safety limits apply only when it deploys without asking.</Text>
  const { schedule } = guardrails
  const setWindows = (windows: WeeklyTimeWindow[]) => schedule && set({ schedule: { ...schedule, windows } })
  return <div>
    <Row label="Production"><Checkbox label="Allow this policy to deploy on production endpoints" checked={guardrails.productionOptIn} onChange={(_, data) => set({ productionOptIn: data.checked === true })} /></Row>
    <Row label="Hours" hint="Outside them it waits"><div className={styles.stack}>
      <Switch label={schedule ? 'Only in these hours' : 'At any time'} checked={Boolean(schedule)} onChange={(_, data) => set({ schedule: data.checked
        ? { timeZone: LOCAL_ZONE || 'UTC', windows: [{ daysOfWeek: [0, 1, 2, 3, 4], startTime: '09:00', endTime: '17:00' }] } : null })} />
      {schedule?.windows.map((window, index) => {
        const name = schedule.windows.length > 1 ? ` ${index + 1}` : ''
        const update = (change: Partial<WeeklyTimeWindow>) => setWindows(schedule.windows.map((item, i) => i === index ? { ...item, ...change } : item))
        return <div className={styles.window} key={index}>
          <div className={styles.boxes} role="group" aria-label={`Days${name}`}>{DAY_NAMES.map((day, value) => <Checkbox key={day} label={day.slice(0, 3)} aria-label={day} checked={window.daysOfWeek.includes(value)}
            onChange={(_, data) => update({ daysOfWeek: toggled(window.daysOfWeek, value, data.checked === true).sort() })} />)}</div>
          <div className={styles.inline}><Input type="time" aria-label={`Start time${name}`} value={window.startTime} onChange={(_, data) => update({ startTime: data.value })} /><Text>to</Text>
            <Input type="time" aria-label={`End time${name}`} value={window.endTime} onChange={(_, data) => update({ endTime: data.value })} />
            {schedule.windows.length > 1 && <Button onClick={() => setWindows(schedule.windows.filter((_, i) => i !== index))}>Remove hours {index + 1}</Button>}</div></div>
      })}
      {schedule && <div className={styles.inline}><Select aria-label="Time zone" value={schedule.timeZone} onChange={(_, data) => set({ schedule: { ...schedule, timeZone: data.value } })}>
        {[...new Set([schedule.timeZone, LOCAL_ZONE, ...TIME_ZONES])].filter(Boolean).map(zone => <option key={zone} value={zone}>{zoneLabel(zone)}</option>)}</Select>
        <Button onClick={() => setWindows([...schedule.windows, { daysOfWeek: [5], startTime: '09:00', endTime: '17:00' }])}>Add more hours</Button></div>}
    </div></Row>
    <Row label="Wait first" hint="Time for a person to step in"><div className={styles.inline}><NumberInput label="Hours to wait" value={guardrails.minimumAgeHours} onChange={value => set({ minimumAgeHours: value ?? NaN })} /><Text>hours after the model appears</Text></div></Row>
    <Row label="How many"><div className={styles.inline}><Text>At most</Text><NumberInput label="Deployments in 30 days" value={guardrails.maxAutomaticDeployments} onChange={value => set({ maxAutomaticDeployments: value ?? NaN })} /><Text>automatic deployments in any 30 days</Text></div></Row>
    <Row label="Cost" hint="From the price list"><div className={styles.tight}>
      <div className={styles.inline}><Text>Only if input costs at most $</Text><NumberInput label="Most for input" step={0.01} placeholder="Any price" value={guardrails.maxInputPrice} onChange={maxInputPrice => set({ maxInputPrice })} /><Text>per million tokens</Text></div>
      <div className={styles.inline}><Text>and output at most $</Text><NumberInput label="Most for output" step={0.01} placeholder="Any price" value={guardrails.maxOutputPrice} onChange={maxOutputPrice => set({ maxOutputPrice })} /><Text>per million tokens</Text></div>
      {policy.deployment.skuPreference.some(isProvisioned) && <div className={styles.inline}><Text>and provisioned capacity at most $</Text><NumberInput label="Most each month" placeholder="Not allowed" value={guardrails.maxMonthlyCost} onChange={maxMonthlyCost => set({ maxMonthlyCost })} /><Text>a month</Text></div>}
      <Text size={200} className={styles.muted}>A model the price list has no price for is never deployed automatically. Provisioned capacity is billed even when idle, so it needs a monthly limit.</Text></div></Row>
    <MessageBar intent="info"><MessageBarBody>When a limit isn't met, MOSAIC prepares the plan and waits for you instead.</MessageBarBody></MessageBar>
  </div>
}

function editable(policy: OnboardingPolicy): OnboardingPolicyInput {
  const { name, description, enabled, mode, match, endpointIds, deployment, exposure, guardrails } = policy
  return { name, description: description ?? null, enabled, mode, match, endpointIds, deployment,
    exposure: { kind: exposure.kind, publication: exposure.publication ?? null, pool: exposure.pool ?? null }, guardrails: { ...guardrails, schedule: guardrails.schedule ?? null } }
}

export function OnboardingPolicyEditor({ value, seed, names, choices, gateways, pools, loadError, onBack, onSaved }: {
  value?: OnboardingPolicy; seed?: CatalogEvent; names: PolicyNames; choices?: OnboardingChoices; gateways: Gateway[]; pools: ModelPool[]
  loadError?: unknown; onBack: () => void; onSaved: (id: string) => void
}) {
  const api = useMosaicApi()
  const [saved] = useState(() => value ? editable(value) : newPolicy(seed))
  const [expectedRevision] = useState(value?.revision)
  const [policy, setPolicy] = useState(() => structuredClone(saved))
  const [part, setPart] = useState<PartKey | 'preview' | null>(null)
  const [working, setWorking] = useState(policy)
  const [confirming, setConfirming] = useState<'turnOn' | 'save' | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const partSurface = useRef<HTMLDivElement>(null)
  const confirmSurface = useRef<HTMLDivElement>(null)
  const partMotion = useDialogFocusReturn({ open: part !== null, surfaceRef: partSurface })
  const confirmMotion = useDialogFocusReturn({ open: confirming !== null, surfaceRef: confirmSurface })
  const problems = policyProblems(policy)
  const problem = Object.values(problems)[0]
  const nameMissing = !policy.name.trim()

  const previewed = JSON.stringify(problem ? null : { ...policy, name: 'preview', description: null, enabled: false })
  const preview = useQuery({
    queryKey: ['onboarding-policy-preview', value?.id, previewed], enabled: !problem, retry: false, placeholderData: keepPreviousData, staleTime: 60_000,
    queryFn: () => api.previewOnboardingPolicy({ ...policy, name: policy.name.trim() || 'New policy', enabled: false, policyId: value?.id }),
  })
  const previewReady = !problem && preview.isSuccess && !preview.isPlaceholderData
  const previewText = problem ? 'Finish the policy to see a preview' : preview.isError ? "The preview couldn't be loaded"
    : previewReady ? describePreview(preview.data) : 'Checking the new models against Azure'
  const save = useMutation({
    mutationFn: () => api.saveOnboardingPolicy(value?.id ?? null, { ...policy, name: policy.name.trim(), expectedRevision, enableConfirmed: policy.enabled }),
    onSuccess: result => onSaved(result.id),
  })

  const parts: { key: PartKey; title: string; text: string[] }[] = [
    { key: 'when', title: 'When', text: describeMatch(policy) }, { key: 'where', title: 'On', text: describeEndpoints(policy, names) },
    { key: 'deploy', title: 'Deploy as', text: describeDeployment(policy) }, { key: 'then', title: 'Then', text: describeExposure(policy, names) },
    { key: 'how', title: 'Ask first?', text: describeMode(policy) }, { key: 'safety', title: 'Safety limits', text: describeSafety(policy) },
  ]
  const automatic = policy.mode === 'autoApply'
  const on = policy.enabled
  const partProps = { policy: working, onChange: setWorking }
  const workingProblem = part && part !== 'preview' ? policyProblems(working)[part] : undefined
  function openPart(key: string) { setWorking(structuredClone(policy)); setPart(key as PartKey | 'preview') }
  function finishPart() {
    const next = { ...working, match: { ...working.match, namePatterns: working.match.namePatterns.map(item => item.trim()).filter(Boolean) } }
    if (JSON.stringify(next) !== JSON.stringify(policy)) setConfirmed(false)
    setPolicy(next)
    setPart(null)
  }

  return <WorkspaceEditorFrame title={policy.name.trim() || 'New onboarding policy'} description="What MOSAIC does when Azure lists something new. It never changes a deployment that is already running."
    backLabel="Policies" onBack={onBack} onCancel={onBack} dirty={JSON.stringify(policy) !== JSON.stringify(saved)} pending={save.isPending}
    primaryAction={{ label: 'Save', onClick: () => { if (on && !confirmed) setConfirming('save'); else save.mutate() }, disabled: Boolean(problem) || nameMissing }}
    errorKey={save.submittedAt} error={save.isError ? <ErrorState context="action" title="The policy wasn't saved" error={save.error} /> : undefined}>
    <div className={styles.stack}>
      <div className={styles.switchRow}>
        <Switch aria-label="Turn this policy on" label={on ? 'On' : 'Off'} checked={on} disabled={!on && Boolean(problem)}
          onChange={(_, data) => { if (data.checked) setConfirming('turnOn'); else { setPolicy(current => ({ ...current, enabled: false })); setConfirmed(false) } }} />
        <Text><strong>{automatic ? 'Deploys without asking.' : 'Asks before it deploys.'}</strong>{' '}
          {on !== saved.enabled && `It will be ${on ? 'on' : 'off'} once you save. `}<span className={styles.muted} role="status">{previewText}.</span></Text>
      </div>
      {loadError != null && <ErrorState error={loadError} />}
      <PolicyRows parts={parts} onEdit={openPart} after={<div className={styles.row}><dt>Preview</dt><dd><span>{previewText}.</span></dd>
        <Button aria-label="See each model" disabled={!previewReady || !preview.data?.items.length} onClick={() => openPart('preview')}>See each</Button></div>} />
      <Accordion collapsible defaultOpenItems={value ? [] : ['name']}><AccordionItem value="name"><AccordionHeader>Name and description</AccordionHeader>
        <AccordionPanel><div className={styles.stack}>
          <Field label="Policy name" required><Input value={policy.name} maxLength={120} onChange={(_, data) => setPolicy(current => ({ ...current, name: data.value }))} /></Field>
          <Field label="Description"><Textarea value={policy.description ?? ''} maxLength={1000} onChange={(_, data) => setPolicy(current => ({ ...current, description: data.value || null }))} /></Field>
        </div></AccordionPanel></AccordionItem></Accordion>
      {(problem || nameMissing) && <Text role="status">Before you can save: {problem ?? 'Name the policy.'}</Text>}
    </div>

    <Dialog open={part !== null} surfaceMotion={partMotion} onOpenChange={(_, data) => { if (!data.open) setPart(null) }}>
      <DialogSurface ref={partSurface} className={styles.dialog}><DialogBody>
        <DialogTitle>{part === 'preview' ? 'Preview' : parts.find(item => item.key === part)?.title}</DialogTitle>
        <DialogContent>
          {part === 'when' && <WhenPart {...partProps} choices={choices} />}
          {part === 'where' && <WherePart {...partProps} choices={choices} names={names} />}
          {part === 'deploy' && <DeployPart {...partProps} choices={choices} />}
          {part === 'then' && <ThenPart {...partProps} gateways={gateways} pools={pools} />}
          {part === 'how' && <HowPart {...partProps} />}
          {part === 'safety' && <SafetyPart {...partProps} />}
          {part === 'preview' && <div className={styles.stack}><p className={styles.lead}>{previewText}.</p>
            <div className={styles.scroll}><table className={styles.table}><thead><tr><th scope="col">Model</th><th scope="col">Endpoint</th><th scope="col">Result</th><th scope="col">Why</th></tr></thead>
              <tbody>{preview.data?.items.map(item => <tr key={item.eventId}><th scope="row">{modelTitle(item.model)}</th><td>{item.endpointName}</td>
                <td><Badge appearance="tint" color={PREVIEW_LABELS[item.outcome].color}>{PREVIEW_LABELS[item.outcome].label}</Badge></td><td>{item.reasons.join(' ') || 'Everything the policy asks for is met.'}</td></tr>)}</tbody></table></div>
            <Text className={styles.muted}>This is only a preview. Nothing is prepared or deployed here.{preview.data?.truncated && ' It covers the 20 newest models.'}</Text></div>}
        </DialogContent>
        <DialogActions>{part === 'preview' ? <Button appearance="primary" onClick={() => setPart(null)}>Close</Button> : <>
          {workingProblem && <Text role="status">{workingProblem}</Text>}<Button onClick={() => setPart(null)}>Cancel</Button>
          <Button appearance="primary" disabled={Boolean(workingProblem)} onClick={finishPart}>Done</Button></>}</DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>

    <Dialog open={confirming !== null} surfaceMotion={confirmMotion} onOpenChange={(_, data) => { if (!data.open) setConfirming(null) }}>
      <DialogSurface ref={confirmSurface} className={styles.dialog}><DialogBody>
        <DialogTitle>{confirming === 'save' ? 'Save and keep this policy on?' : 'Turn on this policy?'}</DialogTitle>
        <DialogContent><div className={styles.stack}>
          {automatic ? <MessageBar intent="warning" layout="multiline"><MessageBarBody>This policy can create billed Azure deployments without asking anyone.</MessageBarBody></MessageBar>
            : <Text>MOSAIC will prepare plans for these models. Nothing is deployed until an administrator approves one.</Text>}
          <PolicyRows parts={parts} /><Text>{previewText}.</Text></div></DialogContent>
        <DialogActions><Button onClick={() => setConfirming(null)}>Not yet</Button>
          <Button appearance="primary" disabled={!previewReady} onClick={() => {
            const saving = confirming === 'save'
            setConfirmed(true); setConfirming(null)
            if (saving) save.mutate(); else setPolicy(current => ({ ...current, enabled: true }))
          }}>{confirming === 'save' ? 'Save and keep on' : 'Turn on'}</Button></DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </WorkspaceEditorFrame>
}
