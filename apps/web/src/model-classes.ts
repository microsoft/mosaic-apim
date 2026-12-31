import { resourceKey } from './attribution'
import { sameName } from './tags'
import type { EntitlementResource } from './types'

export const MAX_CLASSES = 20
export const MAX_CLASS_NAME = 80
export const MAX_CLASS_DESCRIPTION = 300

export interface ModelClass { key: string; label: string; description?: string | null }

export interface ModelClassChoice {
  resource: EntitlementResource
  classKey: string
  /** The model API's `createdAt`, as the API wrote it. Never parse it: a Date drops its last digits. */
  modelCreatedAt?: string | null
}

export interface ModelClassAssignment extends ModelClassChoice { setBy: string; setAt: string }

export interface ModelClassSettings {
  revision: string | null
  classes: ModelClass[]
  assignments: ModelClassAssignment[]
}

export interface ModelClassSettingsUpdate {
  revision: string | null
  classes: ModelClass[]
  assignments: ModelClassChoice[]
}

/** One model that can have a class, as the page lists it. */
export interface ClassifiableModel {
  key: string
  resource: EntitlementResource
  /** Exactly as read. Models in pools have none. */
  createdAt: string | null
  name: string
  detail: string
  where: string
  state: string | null
  provider: string
  /** The most telling name MOSAIC has for the model, or null for an imported API. Name hints read it. */
  model: string | null
  /** The same for two entries only when they're certainly the same model, or null when MOSAIC can't tell. */
  sameAs: string | null
}

/** What an administrator changed and hasn't saved: a class, or null for none, for each model. */
export type ClassChanges = ReadonlyMap<string, string | null>

/**
 * Names one exact model. A model that's removed and published again has the ID it had before, so
 * its key includes when its record was made.
 */
export function modelKey(resource: EntitlementResource, createdAt?: string | null) {
  return `${resourceKey(resource)}@${createdAt ?? ''}`
}

export function savedClasses(settings: ModelClassSettings): Map<string, string> {
  return new Map(settings.assignments.map((item) => [modelKey(item.resource, item.modelCreatedAt), item.classKey]))
}

/** The changes that still say something new, on top of what's saved now. */
export function remainingChanges(changes: ClassChanges, settings: ModelClassSettings): ClassChanges {
  const saved = savedClasses(settings)
  const known = new Set(settings.classes.map((item) => item.key))
  return new Map([...changes].filter(([key, value]) =>
    value !== (saved.get(key) ?? null) && (value === null || known.has(value))))
}

/** The models whose chosen class is gone, so the choice can't be saved. */
export function choicesOfRemovedClasses(changes: ClassChanges, settings: ModelClassSettings): string[] {
  const known = new Set(settings.classes.map((item) => item.key))
  return [...changes].filter(([, value]) => value !== null && !known.has(value)).map(([key]) => key)
}

/**
 * Every assignment to save. The API replaces them all, so one for a model that isn't in the list
 * goes back as it was read. Leaving it out would take its class away without a word.
 */
export function assignmentsToSave(
  settings: ModelClassSettings, models: readonly ClassifiableModel[], changes: ClassChanges,
): ModelClassChoice[] {
  const choices = new Map<string, ModelClassChoice>(settings.assignments.map((item) => [resourceKey(item.resource), {
    resource: item.resource,
    classKey: item.classKey,
    ...(item.modelCreatedAt ? { modelCreatedAt: item.modelCreatedAt } : {}),
  }]))
  for (const model of models) {
    const classKey = changes.get(model.key)
    if (classKey === undefined) continue
    if (classKey === null) choices.delete(resourceKey(model.resource))
    else choices.set(resourceKey(model.resource), {
      resource: model.resource,
      classKey,
      ...(model.createdAt ? { modelCreatedAt: model.createdAt } : {}),
    })
  }
  return [...choices.values()]
}

export interface ClassSuggestion { classKey: string; because: string }

// Whole words only: "gemini" isn't "mini". The first that matches is the most specific one. A class
// keeps its key when it's renamed, so a hint also needs the name MOSAIC started it with.
const NAME_HINTS: { classKey: string; label: string; words: RegExp; because: string }[] = [
  { classKey: 'embedding', label: 'Embedding', words: /^embed(ding)?s?$/, because: 'its name says embeddings' },
  { classKey: 'image', label: 'Image', words: /^(images?|imagen|dalle)$/, because: 'its name says images' },
  { classKey: 'small', label: 'Small', words: /^(mini|nano|haiku|flash|small)$/, because: 'its name says a small model' },
]

/**
 * A class to offer for a model that has none: the one the same model has somewhere else, or one its
 * name plainly says. It offers nothing when the same model has different classes. Nothing is given a
 * class until someone chooses it.
 */
export function suggestClasses(
  models: readonly ClassifiableModel[], chosen: ReadonlyMap<string, string>, classes: readonly ModelClass[],
): Map<string, ClassSuggestion> {
  const known = new Map(classes.map((item) => [item.key, item.label]))
  const same = new Map<string, ClassifiableModel[]>()
  for (const model of models) {
    if (!model.sameAs || !chosen.has(model.key)) continue
    same.set(model.sameAs, [...(same.get(model.sameAs) ?? []), model])
  }
  const suggestions = new Map<string, ClassSuggestion>()
  for (const model of models) {
    if (chosen.has(model.key)) continue
    const others = (model.sameAs && same.get(model.sameAs)) || []
    const [other] = others
    if (other) {
      const classKey = chosen.get(other.key)!
      if (known.has(classKey) && others.every((item) => chosen.get(item.key) === classKey)) {
        suggestions.set(model.key, {
          classKey, because: other.name === model.name ? `like the one in ${other.where}` : `like ${other.name}`,
        })
      }
      continue
    }
    if (!model.model) continue
    const words = model.model.toLowerCase().replace('dall-e', 'dalle').split(/[^a-z0-9]+/)
    const hint = NAME_HINTS.find((item) => sameName(known.get(item.classKey) ?? '') === sameName(item.label)
      && words.some((word) => item.words.test(word)))
    if (hint) suggestions.set(model.key, { classKey: hint.classKey, because: hint.because })
  }
  return suggestions
}

/** A class while it's edited. One that was just added has no key yet. */
export interface ClassDraft { id: string; key: string | null; label: string; description: string }

/** Why these classes can't be saved, in words, or null when they can. */
export function classesProblem(drafts: readonly ClassDraft[]): string | null {
  if (drafts.some((item) => !item.label.trim())) return 'Give every class a name.'
  const names = new Set<string>()
  for (const item of drafts) {
    const name = sameName(item.label)
    if (names.has(name)) return `Two classes are named ${item.label.trim()}. Give each its own name.`
    names.add(name)
  }
  return null
}

/**
 * The classes to save. A new one gets a key made from its name, never one that was in use: a class
 * that's removed and a new one of the same name are different classes.
 */
export function classesToSave(drafts: readonly ClassDraft[], before: readonly ModelClass[]): ModelClass[] {
  const taken = new Set(before.map((item) => item.key))
  return drafts.map((item) => {
    let key = item.key
    if (key === null) {
      const base = item.label.normalize('NFKD').replace(/\p{M}+/gu, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^[^a-z]+|-+$/g, '')
        .slice(0, 28).replace(/-+$/, '') || 'class'
      key = base
      for (let number = 2; taken.has(key); number += 1) key = `${base}-${number}`
      taken.add(key)
    }
    return { key, label: item.label.trim(), description: item.description.trim() || null }
  })
}
