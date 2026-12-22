import { blankDeclaration, type DeclarationDraft } from './key-endpoint'

export const ANTHROPIC_ADDRESS = 'https://api.anthropic.com'

/** Whether a URL is on the Anthropic API's own host. */
export function isAnthropicHost(url: string): boolean {
  try {
    return new URL(url.trim()).hostname.toLowerCase().replace(/\.$/, '') === 'api.anthropic.com'
  } catch {
    return false
  }
}

/**
 * The model name Azure gives the Claude model an Anthropic model ID serves, such as
 * `claude-opus-4-5` for `claude-opus-4-5-20251101`. The two pool together when the names match.
 */
export function anthropicModelName(modelId: string): string {
  return modelId.trim().toLowerCase().replace(/-\d{8}$/, '')
}

/** What the Anthropic API tab holds beside the key and the fields every tab shares. */
export interface AnthropicDraft {
  models: DeclarationDraft[]
  usProcessingOnly: boolean
}

export function blankAnthropicDraft(): AnthropicDraft {
  return { models: [blankDeclaration('anthropic')], usProcessingOnly: false }
}

export const US_PROCESSING_LABEL = 'Require US processing'
export const US_PROCESSING_HINT =
  'Anthropic runs every message in the United States, whatever the caller asks for. It charges ' +
  '10% more, which MOSAIC adds to the cost, and needs Claude 4.6 or later.'
