import { describe, expect, it } from 'vitest'
import { isExternalModelProvider, shapesFor, suggestedShape, toDeclarations } from './key-endpoint'
import { OPENAI_REGIONS, blankOpenAiDraft, isOpenAiHost, openAiRegion, regionLabel, regionNotice } from './openai'
import { keyCheckCompany } from './provider-key-check'

describe('the OpenAI API', () => {
  it('is only its own hosts', () => {
    expect(isOpenAiHost(' https://API.openai.com/v1 ')).toBe(true)
    expect(isOpenAiHost('https://eu.api.openai.com./')).toBe(true)
    expect(isOpenAiHost('https://fr.api.openai.com/')).toBe(false)
    expect(isOpenAiHost('https://api.openai.com.example.com/')).toBe(false)
    expect(isOpenAiHost('https://contoso.openai.azure.com/')).toBe(false)
    expect(isOpenAiHost('api.openai.com')).toBe(false)
  })

  it('says beside each region what it does not promise', () => {
    const labels = OPENAI_REGIONS.map(regionLabel)
    expect(labels[0]).toBe('Global (no region promised)')
    expect(labels).toContain('Europe')
    expect(labels.filter((label) => label.endsWith('(storage only)'))).toEqual([
      'Canada (storage only)',
      'Singapore (storage only)',
      'South Korea (storage only)',
      'United Kingdom (storage only)',
    ])
    expect(regionNotice(openAiRegion('api.openai.com'))).toMatch(/doesn't promise a country/)
    expect(regionNotice(openAiRegion('eu.api.openai.com'))).toMatch(/stores and processes these requests in this region: Europe/)
    expect(regionNotice(openAiRegion('ca.api.openai.com'))).toMatch(/may process requests in other countries/)
  })

  it('takes Chat Completions and no other API', () => {
    expect(shapesFor('openAi')).toEqual(['openAiChat'])
    expect(suggestedShape('claude-sonnet-5-6', 'openAi')).toBe('openAiChat')
    expect(toDeclarations(blankOpenAiDraft().models, 'openAi')).toEqual([])
  })

  it('answers a key check, and is reviewed as a model outside Azure', () => {
    expect(keyCheckCompany('openAi')).toBe('OpenAI')
    expect(isExternalModelProvider('openAi')).toBe(true)
    expect(isExternalModelProvider('anthropic')).toBe(false)
  })
})
