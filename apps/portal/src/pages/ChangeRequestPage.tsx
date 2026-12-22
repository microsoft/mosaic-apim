import { Button, Field, Input, MessageBar, MessageBarBody, MessageBarTitle, Radio, RadioGroup, Select, Text, Textarea } from '@fluentui/react-components'
import { ArrowLeftRegular } from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, usePortalApi } from '../api'
import { ErrorState, Loading } from '../components/AsyncState'
import { PageHeader } from '../components/PageHeader'
import { UnsavedChanges } from '../components/UnsavedChanges'
import {
  centerPath, contactCenterKey, describeChange, dollars, topicLabels,
  type BudgetAction, type ChangeTopic, type ContactBudgets, type ProposedChange,
} from '../contact-centers'
import { useManagedCenter } from '../use-managed-center'
import { CenterUnavailable } from './ManagedCostCentersPage'
import './managed-cost-centers.css'

type Kind = ProposedChange['kind']
type Errors = Partial<Record<'amount' | 'role' | 'description' | 'why', string>>
const REFUSED = new Set([400, 403, 404, 409, 422])
const actionLabels: Record<BudgetAction, string> = {
  block: 'Block calls until the budget is raised or the month ends', continue: 'Let calls continue, and warn',
}

export function ChangeRequestPage() {
  const api = usePortalApi()
  const { account, centerId, scopes, scope } = useManagedCenter()
  const id = scope?.center.id ?? ''
  const budgets = useQuery({
    queryKey: [...contactCenterKey(account, id), 'budgets'],
    queryFn: () => api.getContactBudgets(id), enabled: Boolean(scope), retry: false,
  })
  if (scopes.isPending) return <Loading label="Checking your cost centers" />
  if (scopes.isError) return <><ErrorState error={scopes.error} /><Button onClick={() => void scopes.refetch()}>Retry cost centers</Button></>
  if (!scope || !centerId || (budgets.error instanceof ApiError && budgets.error.status === 404)) return <CenterUnavailable assigned={scopes.data.length > 0} />
  if (budgets.isError) return <><ErrorState error={budgets.error} /><Button onClick={() => void budgets.refetch()}>Retry today’s budgets</Button></>
  if (budgets.isPending) return <Loading label="Reading today’s budgets" />
  // The draft starts from the values read first, so a background refresh can't rewrite it.
  return <ChangeForm key={id} account={account} budgets={budgets.data} />
}

function ChangeForm({ account, budgets: latest }: { account: string | undefined; budgets: ContactBudgets }) {
  const [budgets] = useState(latest)
  const api = usePortalApi()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { center } = budgets.scope
  const { budget } = budgets
  const roles = budgets.roleBudgets.roles
  const back = `${centerPath(center.id)}?tab=budgets`
  const [kind, setKind] = useState<Kind>('sharedBudget')
  const [amount, setAmount] = useState(budget ? String(budget.amount) : '')
  const [action, setAction] = useState<BudgetAction>(budget?.action ?? 'continue')
  const [roleId, setRoleId] = useState(roles[0]?.id ?? '')
  const [roleAmounts, setRoleAmounts] = useState<Record<string, string>>({})
  const [topic, setTopic] = useState<ChangeTopic>('limits')
  const [description, setDescription] = useState('')
  const [why, setWhy] = useState('')
  const [errors, setErrors] = useState<Errors>({})
  const [attempt, setAttempt] = useState(0)
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID())
  const form = useRef<HTMLFormElement>(null)
  const errorRef = useRef<HTMLDivElement>(null)
  const role = roles.find((item) => item.id === roleId)
  const limitKey = (limit: { unit: string; period: string }) => `${roleId}:${limit.unit}:${limit.period}`
  const send = useMutation({
    mutationFn: (change: ProposedChange) => api.createContactChangeRequest(center.id, { change, justification: why.trim(), idempotencyKey }),
    retry: false,
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: contactCenterKey(account, center.id) }) },
    // A refusal saved nothing, so the edited draft is a new submission. After a server or network
    // failure it may have been saved, and only the same key finds it again.
    onError: (error) => { if (error instanceof ApiError && REFUSED.has(error.status)) setIdempotencyKey(crypto.randomUUID()) },
  })
  const dirty = !send.isSuccess && (Boolean(why || description) || amount !== (budget ? String(budget.amount) : '') ||
    action !== (budget?.action ?? 'continue') || Object.keys(roleAmounts).length > 0)
  useEffect(() => {
    if (send.isSuccess) navigate(`${centerPath(center.id)}?tab=changes`, { replace: true })
  }, [send.isSuccess, navigate, center.id])
  useEffect(() => { if (send.isError) errorRef.current?.focus() }, [send.isError, send.error])
  useEffect(() => { if (attempt) form.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus() }, [attempt])

  /** The proposal as typed, or null while it isn't one yet. */
  function proposal(): ProposedChange | null {
    if (kind === 'sharedBudget') {
      const value = Number(amount)
      if (!amount.trim() || !Number.isFinite(value) || value < 0.01) return null
      return { kind, amount: value, ...(budget && action === budget.action ? {} : { action }) }
    }
    if (kind === 'roleBudget') {
      if (!role) return null
      const limits = role.limits.map((limit) => ({ ...limit, amount: Number(roleAmounts[limitKey(limit)] ?? limit.amount) }))
      return limits.every((limit) => Number.isFinite(limit.amount) && limit.amount >= (limit.unit === 'usd' ? 0.01 : 1) &&
        (limit.unit === 'usd' || Number.isInteger(limit.amount))) ? { kind, roleId: role.id, limits } : null
    }
    return description.trim() ? { kind, topic, description: description.trim() } : null
  }
  const change = proposal()
  const before = {
    amount: kind === 'sharedBudget' ? budget?.amount ?? null : null, action: budget?.action ?? null,
    roleName: role?.name ?? null, limits: role?.limits ?? [],
  }
  const unchanged = change !== null && (change.kind === 'sharedBudget'
    ? change.amount === budget?.amount && !change.action
    : change.kind === 'roleBudget' && change.limits.every((limit, index) => limit.amount === role?.limits[index].amount))
  const text = change && !unchanged ? describeChange({ change, before }) : null

  function submit(event: FormEvent) {
    event.preventDefault()
    if (send.isPending) return
    const found: Errors = {}
    const same = 'That is what it is set to today. Enter a different value.'
    if (kind === 'sharedBudget' && (!change || unchanged)) found.amount = change ? same : 'Enter an amount in US dollars, at least $0.01.'
    if (kind === 'roleBudget' && (!change || unchanged)) found.role = change ? same : 'Enter an amount for each budget. Tokens are whole numbers.'
    if (kind === 'other' && !change) found.description = 'Describe the change you need.'
    if (!why.trim()) found.why = 'Explain why, so an administrator can decide.'
    setErrors(found)
    if (Object.keys(found).length || !change) { setAttempt((value) => value + 1); return }
    send.mutate(change)
  }

  return <>
    <UnsavedChanges dirty={dirty} title="Discard this change request?" />
    <div className="workspace-back"><Button appearance="subtle" icon={<ArrowLeftRegular />} onClick={() => navigate(back)}>Back to {center.name}</Button></div>
    <PageHeader title="Request a change" description={`${center.name} (${center.code}) · An administrator reviews and applies it`} />
    <form ref={form} className="cost-center-request-form" onSubmit={submit} noValidate aria-label="Request a change">
      {send.isError && <div ref={errorRef} tabIndex={-1}><MessageBar intent="error"><MessageBarBody>
        <MessageBarTitle>Request not sent</MessageBarTitle>{send.error.message} Your draft is still here.
      </MessageBarBody></MessageBar></div>}
      <section className="request-form-section"><div className="request-form-fields">
        <Field label="What should change">
          <RadioGroup value={kind} layout="horizontal" disabled={send.isPending}
            onChange={(_, data) => { setKind(data.value as Kind); setErrors({}) }}>
            <Radio value="sharedBudget" label="The shared monthly budget" />
            <Radio value="roleBudget" label="A role’s budget for each person" disabled={!roles.length} />
            <Radio value="other" label="Another setting" />
          </RadioGroup>
        </Field>
        {kind === 'sharedBudget' && <>
          <Field label="New shared budget, US dollars a month" validationMessage={errors.amount} validationState={errors.amount ? 'error' : 'none'}
            hint={budget ? `Today: ${dollars(budget.amount)} a month. ${dollars(budget.monthToDate)} spent so far${budget.forecast === null ? '' : `, forecast ${dollars(budget.forecast)}`}.` : 'There is no shared budget today.'}>
            <Input type="number" min={0.01} step="0.01" contentBefore="$" value={amount} disabled={send.isPending} onChange={(_, data) => setAmount(data.value)} />
          </Field>
          <Field label="When it’s used up">
            <Select value={action} disabled={send.isPending} onChange={(_, data) => setAction(data.value as BudgetAction)}>
              {(['continue', 'block'] as const).map((value) => <option key={value} value={value}>{actionLabels[value]}{budget?.action === value ? ' (today’s setting)' : ''}</option>)}
            </Select>
          </Field>
        </>}
        {kind === 'roleBudget' && role && <>
          <Field label="Role"><Select value={roleId} disabled={send.isPending} onChange={(_, data) => { setRoleId(data.value); setErrors({}) }}>
            {roles.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </Select></Field>
          {role.limits.map((limit, index) => <Field key={limitKey(limit)}
            label={`Each person, ${limit.unit === 'usd' ? 'US dollars' : 'tokens'} a ${limit.period}`}
            hint={`Today: ${limit.unit === 'usd' ? dollars(limit.amount) : limit.amount.toLocaleString('en-US')}`}
            validationMessage={index === 0 ? errors.role : undefined} validationState={errors.role ? 'error' : 'none'}>
            <Input type="number" min={limit.unit === 'usd' ? 0.01 : 1} step={limit.unit === 'usd' ? '0.01' : '1'} contentBefore={limit.unit === 'usd' ? '$' : undefined}
              value={roleAmounts[limitKey(limit)] ?? String(limit.amount)} disabled={send.isPending}
              onChange={(_, data) => setRoleAmounts((current) => ({ ...current, [limitKey(limit)]: data.value }))} />
          </Field>)}
        </>}
        {kind === 'other' && <>
          <Field label="About"><Select value={topic} disabled={send.isPending} onChange={(_, data) => setTopic(data.value as ChangeTopic)}>
            {Object.entries(topicLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </Select></Field>
          <Field label="What you need" required validationMessage={errors.description} validationState={errors.description ? 'error' : 'none'}
            hint="An administrator makes this kind of change by hand.">
            <Textarea maxLength={2000} rows={3} resize="vertical" value={description} disabled={send.isPending} onChange={(_, data) => setDescription(data.value)} />
          </Field>
        </>}
        <Field label="Why" required hint="Administrators read this when they decide." validationMessage={errors.why} validationState={errors.why ? 'error' : 'none'}>
          <Textarea maxLength={2000} rows={3} resize="vertical" value={why} disabled={send.isPending} onChange={(_, data) => setWhy(data.value)} />
        </Field>
      </div></section>
      {text?.before && <MessageBar intent="info"><MessageBarBody>
        You are asking for {center.name} to go from {text.before} to {text.after}.
      </MessageBarBody></MessageBar>}
      <div className="request-actions">
        <Button appearance="primary" type="submit" disabled={send.isPending}>{send.isPending ? 'Sending…' : 'Send to administrators'}</Button>
        <Button disabled={send.isPending} onClick={() => navigate(back)}>Cancel</Button>
        <Text size={200} className="budget-banner-note">Nothing changes until an administrator approves. You can withdraw the request while it waits.</Text>
      </div>
    </form>
  </>
}
