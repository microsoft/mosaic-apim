import { resourceKey } from './attribution'
import type { EntitlementResource, TagDefinition, TagPublication, TagSettings, TagSettingsUpdate, TagUse } from './types'

export const MAX_TAGS = 20
export const MAX_TOKEN_TAGS = 8
export const MAX_ALLOWED_VALUES = 50

const KEY_LENGTH = 24
const VALUE = /^[a-z0-9._-]{1,64}$/

/** Somewhere a tag can be used: a cost center, or an exact model, pool model or MCP server. */
export type TagPlace = { costCenterId: string; resource?: null } | { costCenterId?: null; resource: EntitlementResource }

export function placeKey(place: Pick<TagUse, 'costCenterId' | 'resource'>) {
  return place.resource ? resourceKey(place.resource) : `costCenter::${place.costCenterId ?? ''}`
}

export function isTagValue(value: string | null | undefined) {
  return VALUE.test(value ?? '')
}

/** A tag's short name in a trace, from the name people read, different from every one in use. */
export function tagKey(label: string, taken: ReadonlySet<string>) {
  const plain = label.normalize('NFKD').toLowerCase()
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-z0-9_]+/g, '-')
    .replace(/^[^a-z]+/, '')
    .slice(0, KEY_LENGTH)
    .replace(/-+$/, '') || 'tag'
  if (!taken.has(plain)) return plain
  for (let number = 2; ; number += 1) {
    const suffix = `-${number}`
    const next = `${plain.slice(0, KEY_LENGTH - suffix.length)}${suffix}`
    if (!taken.has(next)) return next
  }
}

export function newTag(): TagDefinition {
  return { key: '', label: '', source: 'claim', everywhere: true, uses: [], claim: '', fallback: 'unknown', maxLength: 40, values: [] }
}

/** Only what the tag's own kind of value uses, so a switch between kinds leaves nothing behind. */
export function cleanTag(tag: TagDefinition): TagDefinition {
  if (tag.source === 'static') {
    return { ...newTag(), key: tag.key, label: tag.label.trim(), source: 'static', everywhere: false, claim: null, uses: tag.uses }
  }
  return {
    ...tag,
    label: tag.label.trim(),
    claim: tag.claim?.trim() ?? '',
    uses: tag.everywhere ? [] : tag.uses.map(({ costCenterId, resource }) => ({ costCenterId, resource })),
  }
}

// Upper case first, so that "straße" and "STRASSE" match here as they do in the API.
export const sameName = (label: string) => label.normalize('NFKC').trim().replace(/\s+/g, ' ').toUpperCase().toLowerCase()

/** The other tag with this name, if there is one. Reports, filters and exports show only the name. */
export function tagNamed(label: string, others: TagDefinition[]) {
  return label.trim() ? others.find((item) => sameName(item.label) === sameName(label)) : undefined
}

/** What stops a tag from being saved, or null. The API checks everything again. */
export function tagProblem(tag: TagDefinition) {
  if (!tag.label.trim()) return 'Give the tag a name.'
  if (tag.source === 'static') {
    if (tag.uses.length === 0) return 'Choose where the tag is used.'
    return tag.uses.every((use) => isTagValue(use.value)) ? null : 'Give each place a value.'
  }
  if (!tag.claim?.trim()) return 'Name the token claim to read.'
  if (!tag.everywhere && tag.uses.length === 0) return 'Choose where the tag is used.'
  if (!isTagValue(tag.fallback)) return 'Use lowercase letters, digits, dots and dashes when the token has no value.'
  return tag.values.every((item) => item.match.trim() && isTagValue(item.value)) ? null : 'Finish or remove each allowed value.'
}

export function tagsUpdate(settings: TagSettings, change: Partial<TagSettingsUpdate> = {}): TagSettingsUpdate {
  return {
    revision: settings.revision,
    enabled: settings.enabled,
    personalClaimsAllowed: settings.personalClaimsAllowed,
    definitions: settings.definitions,
    ...change,
  }
}

export type TagStatus = 'off' | 'waiting' | 'recording' | 'reports' | 'unused'

export function tagStatus(settings: TagSettings, tag: TagDefinition): TagStatus {
  // The gateway never sees a tag set by hand, so turning recording off doesn't change it.
  if (tag.source === 'static') return tag.uses.length > 0 ? 'reports' : 'unused'
  if (!settings.enabled) return 'off'
  if (settings.publications.some((item) => item.waitingKeys.includes(tag.key))) return 'waiting'
  return settings.publications.some((item) => item.appliedKeys.includes(tag.key)) ? 'recording' : 'unused'
}

/** Where an administrator reviews and applies a publication. */
export function publicationLink(publication: Pick<TagPublication, 'kind' | 'id'>) {
  const id = encodeURIComponent(publication.id)
  if (publication.kind === 'pool') return `/pools/${id}`
  return `/${publication.kind === 'mcp' ? 'mcps' : 'models'}?tab=published&selected=${id}`
}

/**
 * The tags on one place, with a static tag's value there. A tag from the token has none, and isn't
 * on a place whose gateway policy MOSAIC doesn't write, because nothing there reads the token.
 */
export function tagsOn(settings: TagSettings, place: TagPlace, governed = true) {
  const key = placeKey(place)
  return settings.definitions.flatMap((tag) => {
    if (tag.source === 'claim' && !settings.enabled) return []
    const use = tag.uses.find((item) => placeKey(item) === key)
    if ((!use && !tag.everywhere) || (tag.source === 'claim' && !governed)) return []
    return [{ key: tag.key, label: tag.label, value: tag.source === 'static' ? use?.value ?? null : null }]
  })
}

/**
 * The values Analytics can be filtered to: those set by hand, and those a tag from the token lists. A
 * value nobody listed is chosen from the Tags report, and stays here while it's the filter.
 */
export function tagFilterValues(tags: TagDefinition[] | undefined, chosen?: string) {
  return (tags ?? []).flatMap((tag) => {
    const known = tag.source === 'static'
      ? tag.uses.map((use) => use.value ?? '')
      : tag.values.length > 0 ? [...tag.values.map((item) => item.value), 'other', tag.fallback] : [tag.fallback]
    const values = new Set(known.filter(Boolean).map((value) => `${tag.key}:${value}`))
    if (chosen?.startsWith(`${tag.key}:`)) values.add(chosen)
    return [...values].sort()
  })
}

export function tagFilterLabel(tags: TagDefinition[] | undefined, chosen: string) {
  const key = chosen.slice(0, chosen.indexOf(':'))
  return `${tags?.find((tag) => tag.key === key)?.label ?? key}: ${chosen.slice(key.length + 1)}`
}
