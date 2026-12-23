import { describe, expect, it } from 'vitest'
import { cleanTag, newTag, placeKey, publicationLink, tagFilterGroups, tagFilterLabel, tagKey, tagProblem, tagStatus, tagsOn } from './tags'
import type { TagDefinition, TagSettings } from './types'

const tag = (value: Partial<TagDefinition>): TagDefinition => ({ ...newTag(), key: 'department', label: 'Department', claim: 'department', ...value })
const settings = (value: Partial<TagSettings>): TagSettings => ({
  revision: 'r1', enabled: true, personalClaimsAllowed: false, definitions: [], personalKeys: [], policyBytes: 0, policyLimitBytes: 32768, publications: [], ...value,
})
const publication = (appliedKeys: string[], waitingKeys: string[]) =>
  ({ kind: 'model' as const, id: 'pub', name: 'Chat', gatewayId: 'gw', appliedKeys, waitingKeys })

describe('tagKey', () => {
  it('makes a short, plain and unused name', () => {
    expect(tagKey('Department', new Set())).toBe('department')
    expect(tagKey('Coût / centre 2', new Set())).toBe('cout-centre-2')
    expect(tagKey('2026 Program', new Set())).toBe('program')
    expect(tagKey('営業部', new Set())).toBe('tag')
    expect(tagKey('A very long name for a tag indeed', new Set())).toMatch(/^[a-z][a-z0-9_-]{0,23}$/)
    expect(tagKey('Team', new Set(['team', 'team-2']))).toBe('team-3')
    expect(tagKey('abcdefghijklmnopqrstuvwxyz', new Set(['abcdefghijklmnopqrstuvwx']))).toBe('abcdefghijklmnopqrstuv-2')
  })
})

describe('tagProblem and cleanTag', () => {
  it('says what is missing for each kind of tag', () => {
    expect(tagProblem(tag({ label: ' ' }))).toMatch(/name/)
    expect(tagProblem(tag({ claim: ' ' }))).toMatch(/claim/)
    expect(tagProblem(tag({ everywhere: false }))).toMatch(/where/)
    expect(tagProblem(tag({ fallback: 'Not Set' }))).toMatch(/lowercase/)
    expect(tagProblem(tag({ values: [{ match: 'Sales', value: '' }] }))).toMatch(/allowed value/)
    expect(tagProblem(tag({}))).toBeNull()
    expect(tagProblem(tag({ source: 'static' }))).toMatch(/where/)
    expect(tagProblem(tag({ source: 'static', uses: [{ costCenterId: 'cc', value: '' }] }))).toMatch(/value/)
    expect(tagProblem(tag({ source: 'static', uses: [{ costCenterId: 'cc', value: 'apollo' }] }))).toBeNull()
  })

  it('keeps nothing from the other kind of value', () => {
    const uses = [{ costCenterId: 'cc', value: 'apollo' }]
    expect(cleanTag(tag({ source: 'static', uses, values: [{ match: 'a', value: 'a' }] }))).toMatchObject({ claim: null, everywhere: false, values: [], uses })
    expect(cleanTag(tag({ claim: ' department ', everywhere: false, uses })).uses).toEqual([{ costCenterId: 'cc', resource: undefined }])
    expect(cleanTag(tag({ uses })).uses).toEqual([])
  })
})

describe('tagStatus and tagsOn', () => {
  it('follows what the gateways record', () => {
    const department = tag({})
    expect(tagStatus(settings({}), department)).toBe('unused')
    expect(tagStatus(settings({ publications: [publication([], ['department'])] }), department)).toBe('waiting')
    expect(tagStatus(settings({ publications: [publication(['department'], ['other'])] }), department)).toBe('recording')
    expect(tagStatus(settings({ enabled: false }), department)).toBe('off')
    const byHand = tag({ source: 'static', uses: [{ costCenterId: 'cc', value: 'x' }] })
    expect(tagStatus(settings({}), byHand)).toBe('reports')
    expect(tagStatus(settings({ enabled: false }), byHand)).toBe('reports')
  })

  it('lists a place’s own tags and those on every call', () => {
    const model = { kind: 'modelApi' as const, id: 'm' }
    const value = settings({
      definitions: [
        tag({}),
        tag({ key: 'tier', label: 'Tier', source: 'static', everywhere: false, claim: null, uses: [{ resource: { ...model, scopeId: null }, value: 'premium' }] }),
      ],
    })
    expect(tagsOn(value, { resource: model }).map((item) => [item.key, item.value])).toEqual([['department', null], ['tier', 'premium']])
    expect(tagsOn(value, { resource: model }, false).map((item) => item.key)).toEqual(['tier'])
    expect(tagsOn(value, { costCenterId: 'cc' }).map((item) => item.key)).toEqual(['department'])
    expect(tagsOn({ ...value, enabled: false }, { resource: model }).map((item) => item.key)).toEqual(['tier'])
  })

  it('tells one model ID in two pools apart, and links each kind to its own page', () => {
    const inPool = (scopeId: string) => placeKey({ resource: { kind: 'poolModel', id: 'm', scopeId } })
    expect(inPool('first')).not.toBe(inPool('second'))
    expect(publicationLink({ kind: 'model', id: 'a/b' })).toBe('/models?tab=published&selected=a%2Fb')
    expect(publicationLink({ kind: 'mcp', id: 'x' })).toBe('/mcps?tab=published&selected=x')
    expect(publicationLink({ kind: 'pool', id: 'x' })).toBe('/pools/x')
  })
})

describe('tagFilterGroups', () => {
  const tags = [
    tag({}),
    tag({ key: 'app', label: 'Application', claim: 'azp', values: [{ match: 'id', value: 'cli' }] }),
    tag({ key: 'program', label: 'Program', source: 'static', uses: [{ costCenterId: 'a', value: 'helios' }, { costCenterId: 'b', value: 'apollo' }, { costCenterId: 'c', value: 'apollo' }] }),
  ]

  it('offers known values, and keeps the chosen one', () => {
    expect(tagFilterGroups(tags)).toEqual([
      { label: 'Department', values: ['department:unknown'] },
      { label: 'Application', values: ['app:cli', 'app:other', 'app:unknown'] },
      { label: 'Program', values: ['program:apollo', 'program:helios'] },
    ])
    expect(tagFilterGroups(tags, 'department:finance')[0].values).toEqual(['department:finance', 'department:unknown'])
    expect(tagFilterGroups(undefined, 'department:finance')).toEqual([])
  })

  it('names the filter as people know the tag', () => {
    expect(tagFilterLabel(tags, 'department:finance')).toBe('Department: finance')
    expect(tagFilterLabel(undefined, 'department:finance')).toBe('department: finance')
  })
})
