import type { SelfHostedRetirement, SelfHostedRetirementPublication } from './types'

export const retirementQueryKey = (gatewayId: string, runtimeId: string) =>
  ['self-hosted-retirement', gatewayId, runtimeId] as const

/** Turn access off, say whether it still runs, wait, unpublish, forget. */
export type RetireStep = 1 | 2 | 3 | 4 | 5

/** What callers could still reach, or MOSAIC still has to take out of API Management. */
export const stillPublished = (value: SelfHostedRetirement) =>
  value.publications.filter((item) => item.state !== 'notPublished')

const notTheGateway = ['parentReadOnly', 'grantsLeft']

/** Whether its gateway is still in the way, rather than nothing or something outside it. */
export const blocked = (item: SelfHostedRetirementPublication) => !item.canUnpublish && !item.canRemove
  && item.state !== 'unpublishing' && !notTheGateway.includes(item.blockedReason ?? '')

export const unfinished = (item: SelfHostedRetirementPublication) => item.state === 'running' || item.state === 'unpublishing'

const LONG_RUN = 10 * 60_000
const startedLately = (item: SelfHostedRetirementPublication, now: number) =>
  Boolean(item.runStartedAt) && now - Date.parse(item.runStartedAt!) < LONG_RUN

/** Whether a run has gone on for so long that it may have been cut off. MOSAIC can't tell. */
export const maybeCutOff = (item: SelfHostedRetirementPublication, now = Date.now()) =>
  unfinished(item) && !startedLately(item, now)

/** Whether something that may end by itself still holds its lock. Only an operator ends a run that was cut off. */
const mayLetGo = (item: SelfHostedRetirementPublication) =>
  unfinished(item) || (Boolean(item.runStartedAt) && item.state !== 'interrupted')

/** The step to take next. MOSAIC decides what may be unpublished; this only says where that leaves you. */
export function currentStep(value: SelfHostedRetirement): RetireStep {
  const left = stillPublished(value)
  if (left.some((item) => item.state === 'enabled' || item.state === 'running')) return 1
  if (left.length && (value.gone ? value.voided : left.some(blocked))) return 2
  if (left.some(blocked)) return 3
  return value.publications.length ? 4 : 5
}

/** Whether time is all that stands in the way. */
export const onlyWaiting = (value: SelfHostedRetirement) => {
  const left = stillPublished(value).filter(blocked)
  return left.length > 0 && left.every((item) => item.blockedReason === 'goneWaiting')
}

const LONGEST_TIMER = 2_147_483_647

/** When to look again without being asked: often while a lock is held, as the wait ends, and while a proof run counts. */
export function lookAgainIn(value: SelfHostedRetirement | undefined, now = Date.now()): number | false {
  if (!value) return false
  const held = value.publications.filter(mayLetGo)
  if (held.length) return held.some((item) => startedLately(item, now)) ? 5000 : 60_000
  // A proof run counts for an hour, so what it allows can stop being allowed while the page is open.
  const waited = value.gone && value.readyAt && Date.parse(value.readyAt) <= now
  if (!waited && stillPublished(value).some((item) => !blocked(item))) return 60_000
  if (!onlyWaiting(value) || !value.readyAt) return false
  const left = Date.parse(value.readyAt) - now
  return left > 0 ? Math.min(left + 1000, LONGEST_TIMER) : 30_000
}

export const moment = (value: string | number) =>
  new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })

/** "A", "A and B", "A, B and C", or "A, B and 3 more" once there are more than `most`. */
export function nameList(names: string[], most = Infinity): string {
  if (names.length <= 1) return names[0] ?? ''
  if (names.length > most) return `${names.slice(0, most - 1).join(', ')} and ${names.length - most + 1} more`
  return `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`
}

export const publicationNames = (items: SelfHostedRetirementPublication[]) => nameList(items.map((item) => item.displayName))

export const publicationPath = (item: SelfHostedRetirementPublication) =>
  `${item.target === 'mcp' ? '/mcps' : '/models'}?tab=published&selected=${encodeURIComponent(item.publicationId)}`

export const latest = (values: (string | null | undefined)[]) =>
  values.filter((value): value is string => Boolean(value)).sort((a, b) => Date.parse(a) - Date.parse(b)).at(-1)
