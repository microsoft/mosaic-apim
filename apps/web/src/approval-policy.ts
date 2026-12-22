import type {
  ApprovalAnswerCondition, ApprovalAnswerRule, ApprovalPolicyEvaluation, ApprovalPolicyInput, WeeklyTimeWindow,
} from './admin-types'
import { environmentLabel } from './environments'
import { describeLimits } from './entitlement-limits'
import type {
  CostCenter, EntitlementEnforcement, EntitlementResourceKind, EnvironmentCatalogView, RequestQuestion, RequestQuestionView,
} from './types'

/** Resource types people can request in the portal, in the words the portal uses. */
export const REQUESTABLE_KINDS: { key: EntitlementResourceKind; label: string; hint: string }[] = [
  { key: 'modelApi', label: 'Models', hint: 'A single AI model' },
  { key: 'poolModel', label: 'Pooled models', hint: 'A model several backends serve as one' },
  { key: 'mcpServer', label: 'MCP servers', hint: 'Tools an AI app or agent can call' },
]
const OTHER_KINDS: Partial<Record<EntitlementResourceKind, string>> = {
  modelDeployment: 'Model deployments', product: 'API products',
}
export const kindLabel = (kind: EntitlementResourceKind) =>
  REQUESTABLE_KINDS.find(item => item.key === kind)?.label ?? OTHER_KINDS[kind] ?? kind

type Question = RequestQuestion | RequestQuestionView
const CHECKS = { singleChoice: 'oneOf', multipleChoice: 'onlyFrom', acknowledgment: 'acknowledged' } as const
export const isCheckable = (question: Question) => Object.hasOwn(CHECKS, question.kind)
export const checkFor = (question: Question) => CHECKS[question.kind as keyof typeof CHECKS]
export const questionOptions = (question: Question) => 'options' in question ? question.options : []
/** An acknowledgment is a sentence, which reads badly before a colon or inside quotation marks. */
export const questionName = (question: Question) => question.label.replace(/[.:]\s*$/, '')
export const optionLabels = (question: Question | undefined, ids: string[]) =>
  ids.map(id => (question ? questionOptions(question) : []).find(option => option.id === id)?.label ?? 'Unavailable choice')

export const DAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const list = new Intl.ListFormat('en', { type: 'conjunction' })
const either = new Intl.ListFormat('en', { type: 'disjunction' })

export function zoneLabel(zone: string) {
  return zone.replaceAll('_', ' ')
}
function clock(value: string) {
  const [hour, minute] = value.split(':').map(Number)
  return new Date(2026, 0, 1, hour, minute).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
}
export function describeWindow(window: WeeklyTimeWindow) {
  const days = [...window.daysOfWeek].sort().join('')
  const names = days === '01234' ? 'Weekdays' : days === '0123456' ? 'Every day'
    : list.format(window.daysOfWeek.map(day => DAY_NAMES[day]))
  const end = window.endTime === '00:00' ? 'midnight' : `${clock(window.endTime)}${window.endTime < window.startTime ? ' the next day' : ''}`
  return `${names || 'No days'}, ${clock(window.startTime)} to ${end}`
}

export const WAIT_UNITS = [
  { key: 'days', seconds: 86400 }, { key: 'hours', seconds: 3600 }, { key: 'minutes', seconds: 60 }, { key: 'seconds', seconds: 1 },
] as const
export type WaitUnit = typeof WAIT_UNITS[number]['key']
export function splitWait(total: number): { amount: number; unit: WaitUnit } {
  if (!total) return { amount: 0, unit: 'hours' }
  const unit = WAIT_UNITS.find(item => total % item.seconds === 0) ?? WAIT_UNITS[3]
  return { amount: total / unit.seconds, unit: unit.key }
}
export function describeWait(total: number) {
  if (!total) return 'as soon as the request arrives'
  const { amount, unit } = splitWait(total)
  return `at least ${amount.toLocaleString()} ${amount === 1 ? unit.slice(0, -1) : unit} after the request`
}

export interface PolicyNames {
  catalog?: EnvironmentCatalogView
  centers?: CostCenter[]
  resources?: { id: string; label: string }[]
  questions?: RequestQuestion[]
}

export function describeScope(policy: Pick<ApprovalPolicyInput, 'scope'>, names: PolicyNames) {
  const { environments, resourceKinds, resourceIds, costCenterIds } = policy.scope
  if (!environments.length || !resourceKinds.length) return 'Not chosen yet'
  const items = resourceIds.length
    ? list.format(resourceIds.map(id => names.resources?.find(item => item.id === id)?.label ?? 'an unavailable item'))
    : list.format(resourceKinds.map((kind, index) => index ? kindLabel(kind).replace(/^[A-Z](?=[a-z])/, first => first.toLowerCase()) : kindLabel(kind)))
  const centers = costCenterIds.length
    ? list.format(costCenterIds.map(id => names.centers?.find(center => center.id === id)?.name ?? 'an unavailable cost center'))
    : 'any cost center'
  return `${items} in ${list.format(environments.map(key => environmentLabel(names.catalog, key)))}, charged to ${centers}`
}

export function describeAnswers(rule: ApprovalAnswerRule | null | undefined, questions: RequestQuestion[] | undefined) {
  if (!rule) return ['Only requests with no form answers. Requests with answers wait for a person.']
  if (!questions) return ['Loading the request form']
  return rule.conditions.map(condition => {
    const question = questions.find(item => item.id === condition.questionId)
    if (!question) return 'A question that is no longer available'
    if (condition.operator === 'acknowledged') return `“${questionName(question)}” is ticked`
    return `${questionName(question)}: ${condition.operator === 'onlyFrom' ? 'only ' : ''}${either.format(optionLabels(question, condition.optionIds))}`
  })
}

export function describeGrant(enforcement: EntitlementEnforcement | null | undefined, costCenterId: string | null | undefined, centers?: CostCenter[]) {
  const limits = enforcement ? describeLimits({ enforcement }) : []
  return [
    ...(limits.length ? limits : ['No limit chosen yet']),
    `Charged to ${costCenterId ? centers?.find(center => center.id === costCenterId)?.name ?? 'an unavailable cost center' : 'the cost center on the request'}.`,
  ]
}

export function describeTiming(policy: Pick<ApprovalPolicyInput, 'schedule' | 'minimumRequestAgeSeconds'>) {
  return [
    ...policy.schedule.windows.map(describeWindow),
    `${zoneLabel(policy.schedule.timeZone)} time, ${describeWait(policy.minimumRequestAgeSeconds)}`,
  ]
}

/**
 * Move a rule to a newer form, keeping only checks whose question and options still mean the same. Help text counts:
 * an acknowledgment often says there what the person is agreeing to.
 */
export function carryRule(rule: ApprovalAnswerRule, before: RequestQuestion[], after: RequestQuestion[]): ApprovalAnswerCondition[] {
  return rule.conditions.flatMap(condition => {
    const old = before.find(item => item.id === condition.questionId)
    const next = after.find(item => item.id === condition.questionId)
    if (!old || !next || old.kind !== next.kind || old.label !== next.label || (old.helpText ?? '') !== (next.helpText ?? '')) return []
    if (condition.operator === 'acknowledged') return [condition]
    const optionIds = condition.optionIds.filter(id => {
      const label = questionOptions(old).find(option => option.id === id)?.label
      return label !== undefined && questionOptions(next).find(option => option.id === id)?.label === label
    })
    return optionIds.length ? [{ ...condition, optionIds }] : []
  })
}

export function previewResult(evaluation: ApprovalPolicyEvaluation): { label: string; color: 'success' | 'warning' | 'informative' } {
  switch (evaluation.outcome) {
    case 'eligible': return { label: 'Approve', color: 'success' }
    case 'waiting': return { label: 'Approve later', color: 'success' }
    case 'notMatched': return evaluation.answers
      ? { label: 'Answer not OK', color: 'warning' } : { label: 'Not covered', color: 'informative' }
    default: return { label: 'A person decides', color: 'warning' }
  }
}

export function previewReason(evaluation: ApprovalPolicyEvaluation, questions: RequestQuestion[] | undefined) {
  const { answers, blockers, outcome } = evaluation
  const named = (status: string) => list.format((answers?.conditions ?? []).filter(item => item.status === status).map(item => {
    const question = questions?.find(value => value.id === item.questionId)
    return question ? `“${questionName(question)}”` : 'a question'
  }))
  if (outcome === 'eligible') return answers ? 'All the answers are OK.' : 'It meets every condition.'
  if (outcome === 'waiting') return evaluation.nextEligibleAt
    ? `It hasn't waited long enough. It can be approved after ${new Date(evaluation.nextEligibleAt).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}.`
    : 'It arrived outside the approval hours.'
  if (outcome === 'notMatched') return answers ? `They gave an answer you didn't mark OK for ${named('notMatched')}.` : 'This policy covers other requests.'
  switch (blockers[0]?.code) {
    case 'answerWriteIn': return `They typed their own answer for ${named('writeIn')}.`
    case 'answerEvidenceMissing': return answers?.recordedFormRevision ? `They weren't asked or didn't answer ${named('notAnswered')}.` : 'The request has no form answers.'
    case 'answerFormStale': return 'They answered a different version of the request form.'
    case 'gatewayPolicyLimitsRejected': return "Its gateway can't enforce this policy's limits yet."
    case 'manualGovernanceReviewRequired': return "The request has form answers, and this policy doesn't check any."
    default: return blockers[0]?.message ?? evaluation.explanation
  }
}
