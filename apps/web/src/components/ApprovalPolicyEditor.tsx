import {
  Accordion, AccordionHeader, AccordionItem, AccordionPanel, Badge, Button, Checkbox, Dialog, DialogActions, DialogBody,
  DialogContent, DialogSurface, DialogTitle, Dropdown, Field, Input, MessageBar, MessageBarBody, Option, Select, Switch, Text, Textarea,
} from '@fluentui/react-components'
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query'
import { type ReactNode, useRef, useState } from 'react'
import { limitInputError, validTimeZone } from '../admin-governance'
import type {
  ApprovalAnswerCondition, ApprovalAnswerRule, ApprovalPolicy, ApprovalPolicyEvaluation, ApprovalPolicyInput, WeeklyTimeWindow,
} from '../admin-types'
import { useMosaicApi } from '../api'
import {
  carryRule, checkFor, DAY_NAMES, describeAnswers, describeGrant, describeScope, describeTiming, isCheckable, kindLabel, optionLabels,
  type PolicyNames, previewReason, previewResult, questionName, questionOptions, REQUESTABLE_KINDS, splitWait, WAIT_UNITS, type WaitUnit,
  zoneLabel,
} from '../approval-policy'
import {
  buildEnforcement, callOnlyLimitForm, emptyLimitForm, hasLimitValues, limitFieldErrors, limitFormFromEnforcement, type LimitForm,
  type LimitNumberField, QUOTA_PERIODS,
} from '../entitlement-limits'
import { useEnvironmentCatalog } from '../environments'
import { requesterDisplay } from '../requester-display'
import type { EntitlementResource, EntitlementResourceKind, QuotaPeriod, RequestQuestion } from '../types'
import styles from './ApprovalPolicyEditor.module.css'
import { ErrorState, Loading } from './AsyncState'
import { PolicyCapabilityFeedback } from './PolicyCapabilityFeedback'
import { useDialogFocusReturn } from './useDialogFocusReturn'
import { WorkspaceEditorFrame } from './WorkspaceEditorFrame'

export interface PolicyResource { resource: EntitlementResource; label: string }
type PartKey = 'scope' | 'answers' | 'grant' | 'timing' | 'preview'

/** What the editor holds. Limits stay in their form shape so a half-typed number is never lost. */
interface Draft { policy: ApprovalPolicyInput; limits: LimitForm }
interface PartProps { draft: Draft; onChange: (next: Draft) => void }

const PERIOD_NAMES: Record<QuotaPeriod, string> = { Hourly: 'hour', Daily: 'day', Weekly: 'week', Monthly: 'month', Yearly: 'year' }
const MAX_WAIT = 31_536_000
const TIME_ZONES = ['UTC', ...Intl.supportedValuesOf('timeZone').filter(zone => zone !== 'UTC')]

function newPolicy(): ApprovalPolicyInput {
  return {
    name: '', description: '', enabled: false,
    scope: { environments: [], resourceKinds: ['modelApi'], resourceIds: [], costCenterIds: [] }, productionOptIn: false,
    schedule: { timeZone: 'UTC', windows: [{ daysOfWeek: [0, 1, 2, 3, 4], startTime: '09:00', endTime: '17:00' }] },
    minimumRequestAgeSeconds: 3600, grantTemplate: { enforcement: {} },
  }
}
function savedInput(value: ApprovalPolicy): ApprovalPolicyInput {
  return structuredClone({
    name: value.name, description: value.description, enabled: value.enabled, scope: value.scope, productionOptIn: value.productionOptIn,
    schedule: value.schedule, minimumRequestAgeSeconds: value.minimumRequestAgeSeconds, grantTemplate: value.grantTemplate,
    ...(value.answerRule ? { answerRule: value.answerRule } : {}),
  })
}

function Row({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <div className={styles.field}><div className={styles.fieldLabel}>{label}{hint && <small>{hint}</small>}</div><div>{children}</div></div>
}

function toggled<T>(values: T[], value: T, on: boolean) {
  return on ? [...values, value] : values.filter(item => item !== value)
}

function ScopePart({ draft, onChange, names, resources, savedKinds, production }: PartProps & {
  names: PolicyNames; resources: PolicyResource[]; savedKinds: EntitlementResourceKind[]; production: boolean
}) {
  const { policy } = draft
  const setScope = (change: Partial<ApprovalPolicyInput['scope']>) => onChange({ ...draft, policy: { ...policy, scope: { ...policy.scope, ...change } } })
  const kinds = [...REQUESTABLE_KINDS.map(item => item.key), ...savedKinds.filter(kind => !REQUESTABLE_KINDS.some(item => item.key === kind))]
  const items = [...new Map(resources.filter(item => policy.scope.resourceKinds.includes(item.resource.kind)).map(item => [item.resource.id, item.label])),
    ...policy.scope.resourceIds.filter(id => !resources.some(item => item.resource.id === id && policy.scope.resourceKinds.includes(item.resource.kind)))
      .map((id): [string, string] => [id, resources.find(item => item.resource.id === id)?.label ?? 'Unavailable item'])]
  const chosen = (ids: string[], label: (id: string) => string | undefined) => ids.map(id => label(id) ?? 'Unavailable').join(', ')
  return <div>
    <Row label="Environment"><div className={styles.tight}>
      <div className={styles.checks} role="group" aria-label="Environment">{names.catalog?.environments.filter(item => item.key !== 'unclassified').map(item => <Checkbox key={item.key} label={item.displayName}
        checked={policy.scope.environments.includes(item.key)}
        onChange={(_, data) => setScope({ environments: toggled(policy.scope.environments, item.key, data.checked === true) })} />)}</div>
      {production && <MessageBar intent="warning"><MessageBarBody><Checkbox label="Yes, let this policy approve production access" checked={policy.productionOptIn}
        onChange={(_, data) => onChange({ ...draft, policy: { ...policy, productionOptIn: data.checked === true } })} /></MessageBarBody></MessageBar>}
    </div></Row>
    <Row label="What they can ask for"><div className={styles.tight} role="group" aria-label="What they can ask for">
      {kinds.map(kind => <Checkbox key={kind} checked={policy.scope.resourceKinds.includes(kind)}
        label={<>{kindLabel(kind)} <span className={styles.muted}>· {REQUESTABLE_KINDS.find(item => item.key === kind)?.hint ?? 'Not offered in the portal'}</span></>}
        onChange={(_, data) => onChange({
          policy: { ...policy, scope: { ...policy.scope, resourceKinds: toggled(policy.scope.resourceKinds, kind, data.checked === true) } },
          limits: kind === 'mcpServer' && data.checked ? callOnlyLimitForm(draft.limits) : draft.limits,
        })} />)}
      {policy.scope.resourceKinds.includes('mcpServer') && <Text size={200} className={styles.muted}>MCP servers count calls, not tokens, so this policy can only limit calls.</Text>}
    </div></Row>
    <Row label="Specific items"><Dropdown multiselect aria-label="Specific items" placeholder="Any" selectedOptions={policy.scope.resourceIds}
      value={chosen(policy.scope.resourceIds, id => items.find(item => item[0] === id)?.[1])}
      onOptionSelect={(_, data) => setScope({ resourceIds: data.selectedOptions })}>
      {items.map(([id, label]) => <Option key={id} value={id}>{label}</Option>)}</Dropdown></Row>
    <Row label="Cost centers"><Dropdown multiselect aria-label="Cost centers" placeholder="Any cost center" selectedOptions={policy.scope.costCenterIds}
      value={chosen(policy.scope.costCenterIds, id => names.centers?.find(center => center.id === id)?.name)}
      onOptionSelect={(_, data) => setScope({ costCenterIds: data.selectedOptions })}>
      {names.centers?.map(center => <Option key={center.id} value={center.id}>{center.name}</Option>)}</Dropdown></Row>
  </div>
}

function AnswersPart({ draft, onChange, questions, revision, activeRevision, activeQuestions }: PartProps & {
  questions: RequestQuestion[]; revision: number; activeRevision: number; activeQuestions: RequestQuestion[]
}) {
  const [moved, setMoved] = useState(false)
  const rule = draft.policy.answerRule
  const setRule = (formRevision: number, conditions: ApprovalAnswerCondition[]) => {
    const policy = { ...draft.policy }
    delete policy.answerRule
    onChange({ ...draft, policy: conditions.length ? { ...policy, answerRule: { formRevision, conditions } } : policy })
  }
  const conditions = rule?.conditions ?? []
  const set = (questionId: string, next: ApprovalAnswerCondition | null) => setRule(revision, next
    ? conditions.some(item => item.questionId === questionId) ? conditions.map(item => item.questionId === questionId ? next : item) : [...conditions, next]
    : conditions.filter(item => item.questionId !== questionId))
  if (!questions.length) return <Text>There is no request form yet, so this policy covers requests with no form answers. Set one up under <strong>Request form</strong> to check answers here.</Text>
  const typed = questions.filter(item => !isCheckable(item))
  const writeIn = questions.some(item => 'allowCustomAnswer' in item && item.allowCustomAnswer)
  return <div className={styles.answers}>
    {rule && revision !== activeRevision && <MessageBar intent="warning" layout="multiline"><MessageBarBody>
      The request form changed after this policy was written, so requests sent since then wait for a person.{' '}
      <Button size="small" onClick={() => { setRule(activeRevision, carryRule(rule, questions, activeQuestions)); setMoved(true) }}>Use the new form</Button>
    </MessageBarBody></MessageBar>}
    {moved && <MessageBar intent="info"><MessageBarBody>These are the new form's questions. Checks stay only where the question, its help text and its choices didn't change, so look over each one.</MessageBarBody></MessageBar>}
    {!rule && <Text>No answers are checked yet. Until you check one, this policy covers only requests with no form answers.</Text>}
    {questions.filter(isCheckable).map(question => {
      const condition = conditions.find(item => item.questionId === question.id)
      const name = questionName(question)
      return <section className={styles.answer} key={question.id} aria-label={name}>
        <div className={styles.tight}><h3>{name}</h3>
          {question.helpText && <Text size={200} className={styles.muted}>{question.helpText}</Text>}
          <Switch aria-label={`Check ${name}`} label={condition ? 'Checked' : 'Not checked'} checked={Boolean(condition)}
            onChange={(_, data) => set(question.id, data.checked ? { questionId: question.id, operator: checkFor(question), optionIds: [] } : null)} /></div>
        {question.kind === 'acknowledgment'
          ? <div className={styles.tight}><Text>The person must have ticked this box.</Text><Text size={200} className={styles.muted}>It's their own statement, not proof.</Text></div>
          : <div className={styles.tight} role="group" aria-label={`OK answers for ${name}`}>
            <Text className={styles.muted}>{question.kind === 'multipleChoice' ? 'OK if they picked only these:' : 'OK if they picked:'}</Text>
            <div className={styles.checks}>{questionOptions(question).map(option => <Checkbox key={option.id} label={option.label} disabled={!condition}
              checked={condition?.optionIds.includes(option.id) ?? false}
              onChange={(_, data) => { if (condition) set(question.id, { ...condition, optionIds: toggled(condition.optionIds, option.id, data.checked === true) }) }} />)}</div>
            {condition && !condition.optionIds.length && <Text role="alert">Pick at least one OK answer.</Text>}
          </div>}
      </section>
    })}
    {(typed.length > 0 || writeIn) && <div className={styles.typed}>{typed.length > 0 && <div><strong>This policy can't check typed answers:</strong>{' '}
        {typed.map(questionName).join(', ')}. It can approve a request without anyone reading them.</div>}
      {writeIn && <div>If someone types their own answer under “Other” to a question you check, their request waits for a person.</div>}</div>}
  </div>
}

function GrantPart({ draft, onChange, names, original }: PartProps & { names: PolicyNames; original?: LimitForm }) {
  const { limits, policy } = draft
  const errors = limitFieldErrors(limits, original)
  const setLimits = (change: Partial<LimitForm>) => onChange({ ...draft, limits: { ...limits, ...change } })
  const setTemplate = (change: Partial<ApprovalPolicyInput['grantTemplate']>) => onChange({ ...draft, policy: { ...policy, grantTemplate: { ...policy.grantTemplate, ...change } } })
  const amount = (key: LimitNumberField, label: string) => <Field validationState={errors[key] ? 'error' : undefined} validationMessage={errors[key]}>
    <Input className={styles.number} type="number" min={1} step={1} aria-label={label} placeholder={key === 'renewalPeriodSeconds' ? undefined : 'No limit'} value={limits[key]}
      onChange={event => setLimits({ [key]: event.target.value, invalidNumbers: { ...limits.invalidNumbers, [key]: event.target.validity.badInput } })} /></Field>
  const period = (key: 'tokenQuotaPeriod' | 'callQuotaPeriod', label: string, enabled: boolean) =>
    <Select aria-label={label} value={limits[key]} disabled={!enabled} onChange={(_, data) => setLimits({ [key]: data.value as QuotaPeriod })}>
      {QUOTA_PERIODS.map(value => <option key={value} value={value}>{PERIOD_NAMES[value]}</option>)}</Select>
  return <div>
    {!policy.scope.resourceKinds.includes('mcpServer') && <>
      <Row label="Token speed"><div className={styles.inline}>{amount('tokensPerMinute', 'Tokens per minute')}<Text>tokens a minute</Text></div></Row>
      <Row label="Token allowance"><div className={styles.inline}>{amount('tokenQuota', 'Token allowance')}<Text>tokens per</Text>{period('tokenQuotaPeriod', 'Token allowance period', Boolean(limits.tokenQuota))}</div></Row>
    </>}
    <Row label="Call speed"><div className={styles.inline}>{amount('calls', 'Calls')}<Text>calls every</Text>{amount('renewalPeriodSeconds', 'Call speed seconds')}<Text>seconds</Text></div></Row>
    <Row label="Call allowance"><div className={styles.inline}>{amount('callQuota', 'Call allowance')}<Text>calls per</Text>{period('callQuotaPeriod', 'Call allowance period', Boolean(limits.callQuota))}</div></Row>
    <Row label="Charged to"><Select aria-label="Charged to" value={policy.grantTemplate.costCenterId ?? ''} onChange={(_, data) => setTemplate({ costCenterId: data.value || null })}>
      <option value="">The cost center on the request</option>
      {names.centers?.map(center => <option key={center.id} value={center.id}>{center.name}</option>)}</Select></Row>
    <Row label="Note on each approval"><Input aria-label="Note on each approval" value={policy.grantTemplate.note ?? ''} maxLength={1000} style={{ width: '100%' }}
      onChange={(_, data) => setTemplate({ note: data.value || null })} /></Row>
    {!hasLimitValues(limits) && <Text role="alert">Set at least one limit. Automatic approvals always have one.</Text>}
    <Text size={200} block className={styles.muted}>Allowances restart on UTC calendar boundaries; weeks start on Monday.</Text>
  </div>
}

function TimingPart({ draft, onChange }: PartProps) {
  const { policy } = draft
  const [wait, setWait] = useState(() => splitWait(policy.minimumRequestAgeSeconds))
  const setPolicy = (change: Partial<ApprovalPolicyInput>) => onChange({ ...draft, policy: { ...policy, ...change } })
  const setWindows = (windows: WeeklyTimeWindow[]) => setPolicy({ schedule: { ...policy.schedule, windows } })
  function changeWait(next: { amount: number; unit: WaitUnit }) {
    setWait(next)
    setPolicy({ minimumRequestAgeSeconds: next.amount * (WAIT_UNITS.find(item => item.key === next.unit)?.seconds ?? 1) })
  }
  const { windows, timeZone } = policy.schedule
  return <div>
    <Row label="Approval hours"><div className={styles.stack}>
      {windows.map((window, index) => {
        const name = windows.length > 1 ? ` ${index + 1}` : ''
        const update = (change: Partial<WeeklyTimeWindow>) => setWindows(windows.map((item, i) => i === index ? { ...item, ...change } : item))
        return <div className={styles.window} key={index}>
          <div className={styles.checks} role="group" aria-label={`Days${name}`}>{DAY_NAMES.map((day, value) => <Checkbox key={day} label={day.slice(0, 3)} aria-label={day}
            checked={window.daysOfWeek.includes(value)} onChange={(_, data) => update({ daysOfWeek: toggled(window.daysOfWeek, value, data.checked === true).sort() })} />)}</div>
          <div className={styles.inline}><Input type="time" aria-label={`Start time${name}`} value={window.startTime} onChange={(_, data) => update({ startTime: data.value })} />
            <Text>to</Text><Input type="time" aria-label={`End time${name}`} value={window.endTime} onChange={(_, data) => update({ endTime: data.value })} />
            {window.endTime < window.startTime && <Text>the next day</Text>}
            {windows.length > 1 && <Button onClick={() => setWindows(windows.filter((_, i) => i !== index))}>Remove hours {index + 1}</Button>}</div>
        </div>
      })}
      <Button style={{ justifySelf: 'start' }} disabled={windows.length >= 28} onClick={() => setWindows([...windows, { daysOfWeek: [0], startTime: '09:00', endTime: '17:00' }])}>Add more hours</Button>
    </div></Row>
    <Row label="Time zone"><Select aria-label="Time zone" value={timeZone} onChange={(_, data) => setPolicy({ schedule: { ...policy.schedule, timeZone: data.value } })}>
      {[...(TIME_ZONES.includes(timeZone) ? [] : [timeZone]), ...TIME_ZONES].map(zone => <option key={zone} value={zone}>{zoneLabel(zone)}</option>)}</Select></Row>
    <Row label="Wait first" hint="Time for a person to step in"><div className={styles.inline}>
      <Input className={styles.number} type="number" min={0} aria-label="Wait" value={String(wait.amount)} onChange={(_, data) => changeWait({ ...wait, amount: Number(data.value) })} />
      <Select aria-label="Wait unit" value={wait.unit} onChange={(_, data) => changeWait({ ...wait, unit: data.value as WaitUnit })}>
        {WAIT_UNITS.map(unit => <option key={unit.key}>{unit.key}</option>)}</Select><Text>after the request arrives</Text></div></Row>
  </div>
}

function scopeProblem(policy: ApprovalPolicyInput, production: boolean) {
  if (!policy.scope.environments.length) return 'Choose an environment.'
  if (!policy.scope.resourceKinds.length) return 'Choose what people can ask for.'
  return production && !policy.productionOptIn ? 'Confirm that this policy may approve production access.' : null
}
function answersProblem(rule: ApprovalAnswerRule | null | undefined, questions: RequestQuestion[] | undefined) {
  const empty = rule?.conditions.find(item => item.operator !== 'acknowledged' && !item.optionIds.length)
  if (empty) return 'Pick at least one OK answer for each question you check.'
  return rule && questions && rule.conditions.some(item => optionLabels(questions.find(question => question.id === item.questionId), item.optionIds).includes('Unavailable choice'))
    ? 'A checked answer is no longer on the form.' : null
}
function timingProblem(policy: ApprovalPolicyInput) {
  const { windows, timeZone } = policy.schedule
  if (!validTimeZone(timeZone)) return 'Choose a time zone.'
  if (windows.some(item => !item.daysOfWeek.length || !item.startTime || !item.endTime || item.startTime === item.endTime)) return 'Give each set of hours a day, a start and a different end.'
  const wait = policy.minimumRequestAgeSeconds
  return Number.isInteger(wait) && wait >= 0 && wait <= MAX_WAIT ? null : 'The wait must be a whole number, up to 365 days.'
}

export function ApprovalPolicyEditor({ value, resources, onBack, onSaved }: {
  value?: ApprovalPolicy; resources: PolicyResource[]; onBack: () => void; onSaved: (id: string) => void
}) {
  const api = useMosaicApi()
  const catalog = useEnvironmentCatalog()
  const centers = useQuery({ queryKey: ['cost-centers'], queryFn: () => api.listCostCenters() })
  const pending = useQuery({ queryKey: ['access-requests', 'pending'], queryFn: () => api.listAccessRequests('pending') })
  const principals = useQuery({ queryKey: ['principals'], queryFn: () => api.listPrincipals() })
  const activeForm = useQuery({ queryKey: ['request-form'], queryFn: api.getRequestForm, retry: false, refetchOnWindowFocus: false })
  // Everything compares with the revision this draft began from, even if the list refetches.
  const [saved] = useState(() => value ? savedInput(value) : newPolicy())
  const [expectedRevision] = useState(value?.revision)
  const original = value ? limitFormFromEnforcement(saved.grantTemplate.enforcement) : undefined
  const [draft, setDraft] = useState<Draft>(() => ({ policy: structuredClone(saved), limits: original ? { ...original } : { ...emptyLimitForm } }))
  const [part, setPart] = useState<PartKey | null>(null)
  const [working, setWorking] = useState<Draft>(draft)
  const [confirming, setConfirming] = useState<'turnOn' | 'save' | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const partSurface = useRef<HTMLDivElement>(null)
  const confirmSurface = useRef<HTMLDivElement>(null)
  const partMotion = useDialogFocusReturn({ open: part !== null, surfaceRef: partSurface })
  const confirmMotion = useDialogFocusReturn({ open: confirming !== null, surfaceRef: confirmSurface })

  // The open pop-up edits its own copy, so Cancel there leaves the policy alone.
  const shown = part ? working : draft
  const revision = shown.policy.answerRule?.formRevision ?? activeForm.data?.revision ?? 0
  const pinned = useQuery({
    queryKey: ['request-form-revision', revision], queryFn: () => api.getRequestFormRevision(revision),
    enabled: revision > 0 && activeForm.isSuccess && revision !== activeForm.data.revision, staleTime: Infinity, retry: false,
  })
  const form = revision === activeForm.data?.revision ? activeForm.data : pinned.data
  const formError = activeForm.error ?? pinned.error
  const formReady = Boolean(form) || (activeForm.isSuccess && revision === 0)
  const questions = form && (shown.policy.answerRule || form.definition.enabled) ? form.definition.questions : []
  const names: PolicyNames = {
    catalog: catalog.data, centers: centers.data, questions: form?.definition.questions,
    resources: resources.map(item => ({ id: item.resource.id, label: item.label })),
  }
  const isProduction = (policy: ApprovalPolicyInput) => Boolean(catalog.data?.environments.some(item => item.production && policy.scope.environments.includes(item.key)))
  const enforcement = (limits: LimitForm) => buildEnforcement(limits, true, value ? saved.grantTemplate.enforcement : undefined) ?? {}
  const body = (source: Draft): ApprovalPolicyInput => ({
    ...source.policy, grantTemplate: { ...source.policy.grantTemplate, enforcement: enforcement(source.limits) },
  })
  const problemsIn = (source: Draft): Partial<Record<PartKey, string | null>> => ({
    scope: scopeProblem(source.policy, isProduction(source.policy)),
    answers: answersProblem(source.policy.answerRule, form?.definition.questions),
    grant: limitInputError(source.limits, original) ?? (hasLimitValues(source.limits) ? null : 'Set at least one limit.'),
    timing: timingProblem(source.policy),
  })
  const problems = problemsIn(draft)
  const problem = Object.values(problems).find(Boolean)
  const nameMissing = !draft.policy.name.trim()

  const requestIds = pending.data?.slice(0, 100).map(item => item.id) ?? []
  const previewed = JSON.stringify([requestIds, problem ? null : { ...body(draft), name: 'preview', description: null, enabled: false }])
  const preview = useQuery({
    queryKey: ['approval-policy-preview', previewed], enabled: !problem && requestIds.length > 0, retry: false, placeholderData: keepPreviousData,
    queryFn: () => api.dryRunApprovalPolicy(requestIds, { ...body(draft), name: draft.policy.name.trim() || 'New approval policy' }),
  })
  const count = (outcome: ApprovalPolicyEvaluation['outcome']) => preview.data?.filter(item => item.outcome === outcome).length ?? 0
  const later = count('waiting')
  const previewFailed = pending.isError || preview.isError
  const previewReady = pending.isSuccess && !problem && (!requestIds.length || (preview.isSuccess && !preview.isPlaceholderData))
  const previewText = problem ? 'Finish the policy to see a preview'
    : previewFailed ? "The preview couldn't be loaded"
      : pending.isSuccess && !requestIds.length ? 'No requests are waiting now'
        : !previewReady ? 'Checking the requests waiting now'
          : `Would approve ${count('eligible')} of the ${requestIds.length} request${requestIds.length === 1 ? '' : 's'} waiting now${later ? `, and ${later} more later` : ''}`

  const save = useMutation({
    mutationFn: () => api.saveApprovalPolicy(value?.id ?? null, {
      ...body(draft), name: draft.policy.name.trim(), expectedRevision, enableConfirmed: draft.policy.enabled,
    }),
    onSuccess: policy => onSaved(policy.id),
  })
  function change(policy: Partial<ApprovalPolicyInput>) {
    setDraft(current => ({ ...current, policy: { ...current.policy, ...policy } }))
  }
  function openPart(key: PartKey) {
    setWorking(structuredClone(draft))
    setPart(key)
  }
  function finishPart() {
    const next = { ...working, policy: { ...working.policy, productionOptIn: working.policy.productionOptIn && isProduction(working.policy) } }
    if (JSON.stringify(next) !== JSON.stringify(draft)) setConfirmed(false)
    setDraft(next)
    setPart(null)
  }
  const parts: { key: Exclude<PartKey, 'preview'>; title: string; text: string[] }[] = [
    { key: 'scope', title: 'Which requests', text: [describeScope(draft.policy, names)] },
    { key: 'answers', title: 'Which answers are OK', text: formReady || !draft.policy.answerRule ? describeAnswers(draft.policy.answerRule, form?.definition.questions) : [formError ? "The form version this policy reads couldn't be loaded." : 'Loading the request form'] },
    { key: 'grant', title: 'What they get', text: describeGrant(hasLimitValues(draft.limits) && !limitInputError(draft.limits, original) ? enforcement(draft.limits) : null, draft.policy.grantTemplate.costCenterId, centers.data) },
    { key: 'timing', title: 'When it runs', text: problems.timing ? [problems.timing] : describeTiming(draft.policy) },
  ]
  const partProps = { draft: working, onChange: setWorking }
  const workingProblem = part && part !== 'preview' ? problemsIn(working)[part] : null
  const stale = Boolean(draft.policy.answerRule && activeForm.data && draft.policy.answerRule.formRevision !== activeForm.data.revision)
  const errors = [catalog.error, centers.error, formError].filter(Boolean)
  const on = draft.policy.enabled
  // Edits in an open pop-up aren't in the draft yet, but leaving the page would lose them too.
  const partDirty = part !== null && part !== 'preview' && JSON.stringify(working) !== JSON.stringify(draft)

  function trySave() {
    if (on && !confirmed) setConfirming('save')
    else save.mutate()
  }

  return <WorkspaceEditorFrame title={draft.policy.name.trim() || 'New approval policy'} backLabel="Policies" onBack={onBack} onCancel={onBack}
    dirty={partDirty || JSON.stringify(draft.policy) !== JSON.stringify(saved) || JSON.stringify(draft.limits) !== JSON.stringify(original ?? emptyLimitForm)}
    pending={save.isPending} primaryAction={{ label: 'Save', onClick: trySave, disabled: Boolean(problem) || nameMissing }}
    errorKey={save.submittedAt} error={save.isError ? <PolicyCapabilityFeedback title="Unable to save approval policy" error={save.error} /> : undefined}>
    <div className={styles.stack}>
      <div className={styles.switchRow}>
        <Switch aria-label="Turn this policy on" label={on ? 'On' : 'Off'} checked={on} disabled={!on && Boolean(problem)}
          onChange={(_, data) => { if (data.checked) setConfirming('turnOn'); else { change({ enabled: false }); setConfirmed(false) } }} />
        <Text>{on ? saved.enabled ? 'This policy can approve matching requests on its own.' : 'This policy will be on once you save.'
          : saved.enabled ? 'This policy will be off once you save.' : 'This policy is off. Turn it on when the preview looks right.'}{' '}
        <span className={styles.muted} role="status">{previewText}.</span></Text>
      </div>
      {errors.map((error, index) => <ErrorState key={index} error={error} />)}
      {stale && <MessageBar intent="warning"><MessageBarBody>The request form changed after this policy was written. Requests sent since then wait for a person until you recheck <strong>Which answers are OK</strong>.</MessageBarBody></MessageBar>}
      <dl className={styles.rows}>
        {parts.map(item => <div className={styles.row} key={item.key}><dt>{item.title}</dt><dd>{item.text.map((line, index) => <span key={index}>{line}</span>)}</dd>
          <Button aria-label={`Edit ${item.title.toLowerCase()}`} disabled={item.key === 'answers' && !formReady} onClick={() => openPart(item.key)}>Edit</Button></div>)}
        <div className={styles.row}><dt>Preview</dt><dd><span>{previewText}.</span></dd>
          <Button aria-label="See preview" disabled={!previewReady || !requestIds.length} onClick={() => openPart('preview')}>See</Button></div>
      </dl>
      <Accordion collapsible defaultOpenItems={value ? [] : ['name']} className={styles.fold}><AccordionItem value="name">
        <AccordionHeader>Name and description</AccordionHeader>
        <AccordionPanel><div className={styles.stack}>
          <Field label="Policy name" required><Input value={draft.policy.name} maxLength={120} onChange={(_, data) => change({ name: data.value })} /></Field>
          <Field label="Description"><Textarea value={draft.policy.description ?? ''} maxLength={1000} onChange={(_, data) => change({ description: data.value })} /></Field>
        </div></AccordionPanel>
      </AccordionItem></Accordion>
      {(problem || nameMissing) && <Text role="status">Before you can save: {nameMissing ? 'Name the policy.' : problem}</Text>}
    </div>

    <Dialog open={part !== null} surfaceMotion={partMotion} onOpenChange={(_, data) => { if (!data.open) setPart(null) }}>
      <DialogSurface ref={partSurface} className={styles.dialog}><DialogBody>
        <DialogTitle>{part === 'preview' ? 'Preview' : parts.find(item => item.key === part)?.title}</DialogTitle>
        <DialogContent>
          {part === 'scope' && <ScopePart {...partProps} names={names} resources={resources} savedKinds={saved.scope.resourceKinds} production={isProduction(working.policy)} />}
          {part === 'answers' && (formReady ? <AnswersPart {...partProps} questions={questions} revision={revision}
            activeRevision={activeForm.data?.revision ?? 0} activeQuestions={activeForm.data?.definition.enabled ? activeForm.data.definition.questions : []} />
            : formError ? <ErrorState error={formError} /> : <Loading label="Loading the request form" />)}
          {part === 'grant' && <GrantPart {...partProps} names={names} original={original} />}
          {part === 'timing' && <TimingPart {...partProps} />}
          {part === 'preview' && <div className={styles.stack}>
            <div className={styles.big}>{previewText}.</div>
            {/* Stacking the rows on a phone changes how each element displays, and a browser can then stop
                treating them as a table. The roles keep it one for a screen reader. */}
            <div className={styles.scroll}><table role="table" className={styles.table}>
              <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">Person</th><th role="columnheader" scope="col">Asked for</th><th role="columnheader" scope="col">Result</th><th role="columnheader" scope="col">Why</th></tr></thead>
              <tbody role="rowgroup">{[...(preview.data ?? [])].sort((a, b) => ORDER[a.outcome] - ORDER[b.outcome]).map(item => {
                const request = pending.data?.find(entry => entry.id === item.requestId)
                const result = previewResult(item)
                return <tr role="row" key={item.requestId}><th role="rowheader" scope="row">{(request && requesterDisplay(request, principals.data).displayName) ?? 'Name unavailable'}</th>
                  <td role="cell">{request?.resourceSummary?.displayName ?? request?.resourceSnapshot?.displayName ?? 'Unavailable'}</td>
                  <td role="cell"><Badge appearance="tint" color={result.color}>{result.label}</Badge></td><td role="cell">{previewReason(item, form?.definition.questions)}</td></tr>
              })}</tbody></table></div>
            <Text className={styles.muted}>This is only a preview. Nothing is approved here.{(pending.data?.length ?? 0) > 100 && ' It covers the first 100 requests.'}</Text>
          </div>}
        </DialogContent>
        <DialogActions>{part === 'preview' ? <Button appearance="primary" onClick={() => setPart(null)}>Close</Button> : <>
          <Button onClick={() => setPart(null)}>Cancel</Button>
          <Button appearance="primary" disabled={Boolean(workingProblem)} onClick={finishPart}>Done</Button></>}</DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>

    <Dialog open={confirming !== null} surfaceMotion={confirmMotion} onOpenChange={(_, data) => { if (!data.open) setConfirming(null) }}>
      <DialogSurface ref={confirmSurface}><DialogBody>
        <DialogTitle>{confirming === 'save' ? 'Save and keep this policy on?' : 'Turn on this policy?'}</DialogTitle>
        <DialogContent><div className={styles.stack}>
          <Text>MOSAIC will be able to approve these requests without a person:</Text>
          <dl className={styles.rows}>{parts.map(item => <div className={styles.row} key={item.key}><dt>{item.title}</dt><dd>{item.text.map((line, index) => <span key={index}>{line}</span>)}</dd></div>)}</dl>
          <Text>{previewText}. An administrator still has to apply access before it works.</Text>
        </div></DialogContent>
        <DialogActions><Button onClick={() => setConfirming(null)}>Not yet</Button>
          <Button appearance="primary" disabled={!previewReady} onClick={() => {
            const saving = confirming === 'save'
            setConfirmed(true); setConfirming(null)
            if (saving) save.mutate()
            else change({ enabled: true })
          }}>{confirming === 'save' ? 'Save and keep on' : 'Turn on'}</Button></DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </WorkspaceEditorFrame>
}

const ORDER: Record<ApprovalPolicyEvaluation['outcome'], number> = { eligible: 0, waiting: 1, blocked: 2, ambiguous: 2, notMatched: 3 }
