import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { blankAnthropicDraft } from '../anthropic'
import type { AzureCloud, Gateway, ModelEndpoint } from '../types'
import { AnthropicEndpointFields } from './AnthropicEndpoint'
import { AnthropicSignInSection } from './AnthropicSignIn'

const api = vi.hoisted(() => ({ listGateways: vi.fn(), updateModelEndpoint: vi.fn() }))
vi.mock('../api', () => ({ useMosaicApi: () => api }))

const IDENTITY = '11111111-aaaa-bbbb-cccc-111111111111'
const NEW_IDENTITY = '22222222-aaaa-bbbb-cccc-222222222222'

function gateway(name: string, principalId: string | null, azureCloud: AzureCloud = 'commercial') {
  return {
    id: name, name, azureCloud,
    capabilities: { principalId, principalSystemAssigned: principalId ? true : null, identityObserved: true },
  } as unknown as Gateway
}

/** Everything a view says, in order: its text, and the names and examples its controls carry. */
function said(node: Node): string[] {
  const own = node instanceof Element
    ? ['aria-label', 'placeholder'].flatMap((name) => node.getAttribute(name) ?? [])
    : []
  const children = [...node.childNodes]
  const text = children.every((child) => child.nodeType === Node.TEXT_NODE)
    ? [node.textContent ?? ''].filter((line) => line.trim())
    : children.flatMap((child) => child.nodeType === Node.TEXT_NODE
      ? [child.textContent ?? ''].filter((line) => line.trim())
      : said(child))
  return [...own, ...text]
}

function show(children: ReactNode) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={queryClient}>{children}</QueryClientProvider>).container
}

function tab({ keyless, government = false, checked = false }: {
  keyless: boolean; government?: boolean; checked?: boolean
}) {
  return show(<AnthropicEndpointFields draft={{ ...blankAnthropicDraft(), keyless }} signInChecked={checked}
    onChange={vi.fn()} keySource="paste" onKeySource={vi.fn()} apiKey="" onApiKey={vi.fn()}
    keyMissing={false} secretUri="" onSecretUri={vi.fn()} government={government} />)
}

// The OpenAI API's form shares its parts with this one, so a change made for one could reach the
// other. This is every word an administrator sees here.
describe('what the Anthropic API says about signing in', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    api.listGateways.mockResolvedValue([
      gateway('East gateway', IDENTITY), gateway('Bare gateway', null),
      gateway('Government gateway', IDENTITY, 'government'),
    ])
  })

  const WITHOUT_A_KEY = [
    'Requests leave Azure',
    'Prompts and responses for these models go to Anthropic, which processes them.',
    'How the gateway signs in to Anthropic',
    'With an API key',
    'Without a key, using the gateway’s Azure identity',
    'No key is stored. The gateway shows Anthropic its own Azure identity and gets a token that lasts a day at most.',
    'Anthropic organization ID',
    '*',
    '00000000-0000-0000-0000-000000000000',
    'Enter the organization ID, like 00000000-0000-0000-0000-000000000000.',
    'On the Organization page of the Claude Console.',
    'Sign-in rule ID',
    '*',
    'fdrl_…',
    'Enter the rule ID. It starts with fdrl_.',
    'The federation rule that lets your gateways sign in. It starts with fdrl_.',
    'Workspace ID',
    'wrkspc_…',
    'Required if the rule covers all workspaces, or more than one. It starts with wrkspc_.',
    'Microsoft Entra application ID URI',
    '*',
    'api://00000000-0000-0000-0000-000000000000',
    'Enter the application ID URI. It starts with api://.',
    'What the gateway asks Microsoft Entra for a token for. Your Anthropic rule must allow the same application.',
    'Gateways this rule covers',
    'Tick each gateway whose object ID is in the rule. The review refuses any other. MOSAIC can’t read the rule, so if the rule itself is wrong, the first call fails with a 502 error.',
    'East gateway',
    '11111111-aaaa-bbbb-cccc-111111111111',
    'Copy object ID of East gateway',
    'Copy',
    'Bare gateway',
    'It has no Azure identity. Turn on its system-assigned managed identity, then choose Check access on the gateway.',
    'Models to serve',
    'Enter each model ID exactly as Anthropic writes it. You can declare more later.',
    'Model 1 ID',
    'claude-sonnet-5-6',
    'Remove model 1',
    'Add a model',
    'Where Anthropic processes requests',
    'Require US processing',
    'Anthropic runs every message in the United States, whatever the caller asks for. It charges 10% more, which MOSAIC adds to the cost, and needs Claude 4.6 or later.',
    'Technical details',
    'Address',
    'https://api.anthropic.com. MOSAIC accepts no other.',
    'What callers use',
    'The Anthropic Messages API, at /anthropic/v1/messages on your gateway.',
    'How the gateway signs in',
    'With a short-lived token Anthropic gives it in return for its Azure identity. Any key a caller sends is removed first.',
    'In the Claude Console',
    'Edit the issuer for your Microsoft Entra tenant so it accepts tokens that last 24 hours. A gateway’s Azure token lasts that long and the Console sets less, so sign-in fails without this.',
    'Token limits',
    'Need a v2 API Management gateway. Other tiers limit calls only.',
  ]

  it('with a key', () => {
    expect(said(tab({ keyless: false }))).toEqual([
      'Requests leave Azure',
      'Prompts and responses for these models go to Anthropic, which processes them.',
      'How the gateway signs in to Anthropic',
      'With an API key',
      'Without a key, using the gateway’s Azure identity',
      'How MOSAIC gets the key',
      'Paste the API key',
      'Use a key already in Key Vault',
      'Anthropic API key',
      '*',
      'Use a key scoped to one workspace. MOSAIC stores it in Key Vault, never shows it again, and sends it to Anthropic only if you choose Check key later.',
      'Models to serve',
      'Enter each model ID exactly as Anthropic writes it. You can declare more later.',
      'Model 1 ID',
      'claude-sonnet-5-6',
      'Remove model 1',
      'Add a model',
      'Where Anthropic processes requests',
      'Require US processing',
      'Anthropic runs every message in the United States, whatever the caller asks for. It charges 10% more, which MOSAIC adds to the cost, and needs Claude 4.6 or later.',
      'Technical details',
      'Address',
      'https://api.anthropic.com. MOSAIC accepts no other.',
      'What callers use',
      'The Anthropic Messages API, at /anthropic/v1/messages on your gateway.',
      'How the gateway signs in',
      'With the key, read from Key Vault. Any key a caller sends is removed first.',
      'Token limits',
      'Need a v2 API Management gateway. Other tiers limit calls only.',
    ])
  })

  it('without a key', async () => {
    const container = tab({ keyless: true, checked: true })
    await screen.findByRole('checkbox', { name: 'East gateway' })
    expect(said(container)).toEqual(WITHOUT_A_KEY)
  })

  it('without a key, for Azure Government', async () => {
    const container = tab({ keyless: true, government: true })
    await screen.findByRole('checkbox', { name: 'Government gateway' })
    expect(said(container).filter((line) => !WITHOUT_A_KEY.includes(line))).toEqual([
      'Requests leave Azure Government for the Anthropic API',
      "Anthropic processes prompts and responses outside Azure, where Azure Government's authorizations don't cover them. ",
      'Check that this is allowed for your data.',
      ' Signing in without a key hasn’t been tested from an Azure Government gateway.',
      'Government gateway',
      'Copy object ID of Government gateway',
      'Azure Government gateways can’t limit tokens for Claude. Limit calls instead.',
    ])
  })

  it('on the endpoint’s page', async () => {
    const container = show(<AnthropicSignInSection endpoint={{
      id: 'endpoint_anthropic', provider: 'anthropic', authMode: 'managedIdentity',
      anthropic: {
        usProcessingOnly: false,
        federation: {
          organizationId: '00000000-1111-2222-3333-444444444444', ruleId: 'fdrl_01Fictional',
          workspaceId: 'wrkspc_01Fictional', entraAudience: 'api://fictional-anthropic',
          gateways: [{ gatewayId: 'East gateway', objectId: NEW_IDENTITY }],
        },
      },
    } as unknown as ModelEndpoint} />)
    await screen.findByRole('checkbox', { name: 'East gateway' })
    expect(said(container)).toEqual([
      'Signing in to Anthropic',
      'Signs in without a key',
      'No key is stored. The gateway shows Anthropic its own Azure identity and gets a token that lasts a day at most.',
      'Gateways this rule covers',
      'Tick each gateway whose object ID is in the rule. The review refuses any other. MOSAIC can’t read the rule, so if the rule itself is wrong, the first call fails with a 502 error.',
      'East gateway',
      '11111111-aaaa-bbbb-cccc-111111111111',
      'Its identity changed after it was ticked. Add this new object ID to the rule, then tick it again.',
      'Copy object ID of East gateway',
      'Copy',
      'Bare gateway',
      'It has no Azure identity. Turn on its system-assigned managed identity, then choose Check access on the gateway.',
      'Unticking a gateway doesn’t stop models already published on it.',
      'Sign-in settings',
      'Anthropic organization ID',
      '00000000-1111-2222-3333-444444444444',
      'Sign-in rule ID',
      'fdrl_01Fictional',
      'Workspace ID',
      'wrkspc_01Fictional',
      'Microsoft Entra application ID URI',
      'api://fictional-anthropic',
      'To change these',
      'Register the endpoint again with the new ones.',
    ])
  })
})
