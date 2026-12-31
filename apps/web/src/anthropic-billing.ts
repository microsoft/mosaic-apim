import { signInProblems } from './anthropic'
import type {
  AnthropicBillingConnectionView, AnthropicBillingScheduleSettings, AnthropicBillingSignIn,
  BillingConnectionView,
} from './types'

/** Anthropic can correct a month's figures for about seven days after it ends. */
export const SCHEDULE_DAY = 8

export interface AnthropicBillingDraft {
  name: string
  organizationId: string
  workspaceId: string
  ruleId: string
  entraAudience: string
  scheduled: boolean
  dayOfMonth: string
  time: string
  timeZone: string
}

export function billingDraft(
  connection: AnthropicBillingConnectionView | null, name = '',
): AnthropicBillingDraft {
  const schedule = connection?.schedule
  return {
    name: connection?.name ?? name,
    organizationId: connection?.signIn.organizationId ?? '',
    workspaceId: connection?.signIn.workspaceId ?? '',
    ruleId: connection?.signIn.ruleId ?? '',
    entraAudience: connection?.signIn.entraAudience ?? '',
    scheduled: Boolean(schedule?.enabled),
    dayOfMonth: String(schedule?.dayOfMonth ?? SCHEDULE_DAY),
    time: schedule?.timeUtc ?? '04:00',
    timeZone: schedule?.timeZone ?? 'UTC',
  }
}

export function isAnthropicConnection(
  connection: BillingConnectionView | AnthropicBillingConnectionView,
): connection is AnthropicBillingConnectionView {
  return 'signIn' in connection
}

type DraftField = Exclude<keyof AnthropicBillingDraft, 'scheduled'>

/** What's wrong with each field, in words that say how a right one looks. */
export function billingDraftProblems(
  draft: AnthropicBillingDraft,
): Partial<Record<DraftField, string>> {
  const problems: Partial<Record<DraftField, string>> = signInProblems({ ...draft, gateways: [] })
  if (!draft.name.trim()) problems.name = 'Enter a name.'
  // Required here, because the figures are one workspace's.
  if (!/^wrkspc_[A-Za-z0-9]{1,64}$/.test(draft.workspaceId.trim())) {
    problems.workspaceId = 'Enter the workspace ID. It starts with wrkspc_.'
  }
  if (draft.scheduled) {
    if (!/^([1-9]|1\d|2[0-8])$/.test(draft.dayOfMonth.trim())) {
      problems.dayOfMonth = 'Enter a day from 1 to 28.'
    }
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.time.trim())) {
      problems.time = 'Enter a time like 04:00.'
    }
    if (!draft.timeZone.trim()) problems.timeZone = 'Enter a time zone, like UTC or Europe/Berlin.'
  }
  return problems
}

export function draftSignIn(draft: AnthropicBillingDraft): AnthropicBillingSignIn {
  return {
    organizationId: draft.organizationId.trim(),
    workspaceId: draft.workspaceId.trim(),
    ruleId: draft.ruleId.trim(),
    entraAudience: draft.entraAudience.trim(),
  }
}

/** The schedule as the API takes it. One that's off is sent without the times nobody checked. */
export function draftSchedule(draft: AnthropicBillingDraft): AnthropicBillingScheduleSettings {
  return draft.scheduled
    ? {
        enabled: true,
        dayOfMonth: Number(draft.dayOfMonth),
        timeUtc: draft.time.trim(),
        timeZone: draft.timeZone.trim(),
      }
    : { enabled: false }
}

export function sameSignIn(one: AnthropicBillingSignIn, other: AnthropicBillingSignIn): boolean {
  return one.organizationId === other.organizationId && one.workspaceId === other.workspaceId
    && one.ruleId === other.ruleId && one.entraAudience === other.entraAudience
}
