import { describe, expect, it } from 'vitest'
import {
  type ClassifiableModel,
  type ModelClassSettings,
  assignmentsToSave,
  classesProblem,
  classesToSave,
  choicesOfRemovedClasses,
  modelKey,
  remainingChanges,
  suggestClasses,
} from './model-classes'

const classes = ['frontier', 'standard', 'small', 'embedding', 'image'].map((key) => ({ key, label: key }))
// Six digits after the second. A Date would keep three.
const MADE = '2026-12-01T09:30:00.123456Z'

function model(id: string, name: string | null, over: Partial<ClassifiableModel> = {}): ClassifiableModel {
  const resource = { kind: 'modelApi' as const, id }
  return {
    key: modelKey(resource, MADE), resource, createdAt: MADE, name: id, detail: '', where: 'Contoso', state: null, provider: '', model: name, sameAs: name && `model:${name.toLowerCase()}`, ...over,
  }
}
const settings = (assignments: ModelClassSettings['assignments']): ModelClassSettings => ({ revision: 'r1', classes, assignments })
const given = (id: string, classKey: string, modelCreatedAt = MADE) =>
  ({ resource: { kind: 'modelApi' as const, id }, classKey, modelCreatedAt, setBy: 'someone', setAt: MADE })

describe('suggestClasses', () => {
  const only = (name: string) => suggestClasses([model('a', name)], new Map(), classes).get(model('a', name).key)?.classKey

  it.each([
    ['gpt-4o-mini', 'small'], ['claude-haiku-4-5', 'small'], ['gemini-2.5-flash', 'small'],
    ['text-embedding-3-small', 'embedding'], ['cohere-embed-v4', 'embedding'],
    ['gpt-image-1-mini', 'image'], ['dall-e-3', 'image'], ['imagen-4', 'image'], ['gemini-2.5-flash-image', 'image'],
  ])('reads %s as %s', (name, classKey) => expect(only(name)).toBe(classKey))

  // "gemini" holds the letters of "mini".
  it.each(['gemini-2.5-pro', 'gpt-4o', 'phi-4', 'administrator-model'])('offers nothing for %s', (name) => expect(only(name)).toBeUndefined())

  it('offers the class the same model has elsewhere, before what its name says', () => {
    const models = [model('a', 'gpt-4o-mini', { name: 'Mini' }), model('b', 'GPT-4o-mini', { name: 'Mini (Government)' })]
    expect(suggestClasses(models, new Map([[models[0].key, 'standard']]), classes).get(models[1].key))
      .toEqual({ classKey: 'standard', because: 'like Mini' })
  })

  it('offers nothing when the same model has different classes', () => {
    const models = [model('a', 'gpt-4o-mini'), model('b', 'gpt-4o-mini'), model('c', 'gpt-4o-mini')]
    expect(suggestClasses(models, new Map([[models[0].key, 'small'], [models[1].key, 'standard']]), classes).size).toBe(0)
  })

  it('doesn’t take two deployments with one alias for the same model', () => {
    const models = [model('a', 'chat', { sameAs: 'deployment:one|chat' }), model('b', 'chat', { sameAs: 'deployment:two|chat' })]
    expect(suggestClasses(models, new Map([[models[0].key, 'frontier']]), classes).size).toBe(0)
  })

  it('stops reading names for a class that was renamed', () => {
    const renamed = classes.map((item) => item.key === 'small' ? { ...item, label: 'Approved for everyone' } : item)
    expect(suggestClasses([model('a', 'gpt-4o-mini')], new Map(), renamed).size).toBe(0)
  })

  it('never offers a class that was removed, or guesses about an imported API', () => {
    expect(suggestClasses([model('a', 'gpt-4o-mini')], new Map(), classes.filter((item) => item.key !== 'small')).size).toBe(0)
    expect(suggestClasses([model('mini', null)], new Map(), classes).size).toBe(0)
  })
})

describe('assignmentsToSave', () => {
  it('sends back what it read, to the last digit, and without who set it', () => {
    expect(assignmentsToSave(settings([given('a', 'small')]), [model('a', null)], new Map()))
      .toEqual([{ resource: { kind: 'modelApi', id: 'a' }, classKey: 'small', modelCreatedAt: MADE }])
  })

  it('keeps the class of a model the page doesn’t list', () => {
    const saved = assignmentsToSave(settings([given('hidden', 'small')]), [model('a', null)], new Map([[model('a', null).key, 'frontier']]))
    expect(saved.map((item) => [item.resource.id, item.classKey])).toEqual([['hidden', 'small'], ['a', 'frontier']])
  })

  it('takes a class off, and sends no time for a model in a pool', () => {
    const resource = { kind: 'poolModel' as const, id: 'p', scopeId: 'pool' }
    const pooled = { ...model('p', null), resource, createdAt: null, key: modelKey(resource) }
    expect(assignmentsToSave(settings([given('a', 'small')]), [model('a', null), pooled],
      new Map([[model('a', null).key, null], [pooled.key, 'small']]))).toEqual([{ resource, classKey: 'small' }])
  })
})

it('drops changes that are already saved or name a class that’s gone', () => {
  const [a, b, c] = [model('a', null), model('b', null), model('c', null)]
  const left = remainingChanges(new Map([[a.key, 'small'], [b.key, 'gone'], [c.key, 'small']]), settings([given('a', 'small')]))
  expect([...left]).toEqual([[c.key, 'small']])
})

it('names the choices whose class is gone', () => {
  const [a, b, c] = [model('a', null), model('b', null), model('c', null)]
  expect(choicesOfRemovedClasses(new Map([[a.key, 'small'], [b.key, 'gone'], [c.key, null]]), settings([]))).toEqual([b.key])
})

it('doesn’t carry a class over to a model that was published again', () => {
  const changes = new Map([[model('a', null).key, 'small']])
  expect(remainingChanges(changes, settings([given('a', 'small', '2026-12-30T00:00:00.000001Z')])).size).toBe(1)
})

describe('classes', () => {
  const draft = (key: string | null, label: string) => ({ id: key ?? label, key, label, description: '' })

  it('makes a key from a new name and never reuses one', () => {
    const before = [{ key: 'small', label: 'Small' }, { key: 'frontier', label: 'Frontier' }]
    const keys = classesToSave([draft('frontier', 'Best'), draft(null, 'Small'), draft(null, 'Código Rápido'), draft(null, '日本'), draft(null, '4 fun')], before)
      .map((item) => item.key)
    expect(keys).toEqual(['frontier', 'small-2', 'codigo-rapido', 'class', 'fun'])
    expect(classesToSave([draft(null, 'x'.repeat(80))], [])[0].key).toMatch(/^[a-z][a-z0-9-]{0,31}$/)
  })

  it('says what’s wrong with the names', () => {
    expect(classesProblem([draft('a', 'Small'), draft(null, ' ')])).toMatch(/Give every class a name/)
    expect(classesProblem([draft('a', 'Small'), draft(null, ' sMALL ')])).toMatch(/named sMALL/)
    // The API refuses these two as one name.
    expect(classesProblem([draft('a', 'Straße'), draft(null, 'STRASSE')])).toMatch(/named STRASSE/)
    expect(classesProblem([draft('a', 'Small'), draft(null, 'Tiny')])).toBeNull()
  })
})
