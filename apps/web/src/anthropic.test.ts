import { describe, expect, it } from 'vitest'
import { anthropicModelName, blankAnthropicDraft, isAnthropicHost } from './anthropic'
import { shapesFor, suggestedShape, toDeclarations } from './key-endpoint'
import { outsideAzureLabel } from './labels'
import { endpointKeyCheckCompany, keyCheckCompany } from './provider-key-check'
import type { ModelEndpoint } from './types'

describe('the Anthropic API', () => {
  it('is only its own host', () => {
    expect(isAnthropicHost(' https://API.anthropic.com/v1/messages ')).toBe(true)
    expect(isAnthropicHost('https://api.anthropic.com./')).toBe(true)
    expect(isAnthropicHost('https://api.anthropic.com.example.com/')).toBe(false)
    expect(isAnthropicHost('https://example.com/api.anthropic.com')).toBe(false)
    expect(isAnthropicHost('api.anthropic.com')).toBe(false)
  })

  it('names a dated model ID as Azure names the model, so the two pool together', () => {
    expect(anthropicModelName(' claude-opus-4-5-20251101 ')).toBe('claude-opus-4-5')
    expect(anthropicModelName('claude-sonnet-5-6')).toBe('claude-sonnet-5-6')
    expect(anthropicModelName('')).toBe('')
  })

  it('takes the Anthropic Messages API and no other', () => {
    expect(shapesFor('anthropic')).toEqual(['anthropicMessages'])
    expect(suggestedShape('gpt-4o', 'anthropic')).toBe('anthropicMessages')
    expect(toDeclarations(blankAnthropicDraft().models, 'anthropic')).toEqual([])
  })

  it('is outside Azure, and answers a key check, unlike AWS Bedrock', () => {
    expect(outsideAzureLabel('anthropic')).toBe('Anthropic API')
    expect(outsideAzureLabel('awsBedrock')).toBe('AWS Bedrock')
    expect(outsideAzureLabel('azureAiFoundry')).toBeNull()
    expect(outsideAzureLabel(null)).toBeNull()
    expect(keyCheckCompany('anthropic')).toBe('Anthropic')
    expect(keyCheckCompany('awsBedrock')).toBeNull()
  })

  it('answers no key check for Azure Government, where MOSAIC never reads the key', () => {
    const endpoint = { provider: 'anthropic', azureCloud: 'commercial' } as ModelEndpoint
    expect(endpointKeyCheckCompany(endpoint)).toBe('Anthropic')
    expect(endpointKeyCheckCompany({ ...endpoint, azureCloud: 'government' })).toBeNull()
  })
})
