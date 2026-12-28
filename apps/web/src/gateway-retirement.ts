import type { SelfHostedRetirement, SelfHostedRetirementPublication } from './types'

export const retirementQueryKey = (gatewayId: string, runtimeId: string) =>
  ['self-hosted-retirement', gatewayId, runtimeId] as const

/** Turn access off, say whether it still runs, wait, unpublish, forget. */
export type RetireStep = 1 | 2 | 3 | 4 | 5

/** What may still hold something in API Management. */
export const stillPublished = (value: SelfHostedRetirement) =>
  value.publications.filter((item) => item.state !== 'notPublished')

const blocked = (item: SelfHostedRetirementPublication) => !item.canUnpublish && item.state !== 'unpublishing'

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

/** When to look again without being asked: often while something runs, and as the wait ends. */
export function lookAgainIn(value: SelfHostedRetirement | undefined, now = Date.now()): number | false {
  if (!value) return false
  if (value.publications.some((item) => item.state === 'running' || item.state === 'unpublishing')) return 5000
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
