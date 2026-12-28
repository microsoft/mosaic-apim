import {
  Field,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Radio,
  RadioGroup,
  Select,
  Text,
} from '@fluentui/react-components'
import { useQuery } from '@tanstack/react-query'
import { useMosaicApi } from '../api'
import { hostOf } from '../bedrock-cloud'
import type { ModelProvider } from '../types'
import { ErrorState } from './AsyncState'
import type { ConnectionSelection } from './AzureConnectionPicker'

const GOVERNMENT_KEY = 'The key stays in your Azure Government Key Vault, and MOSAIC never reads it.'

/** What each answer means for the providers outside Azure that a Government gateway can call. */
const ANSWERS = {
  awsBedrock: {
    commercial: 'Paste the key or point to a Key Vault. Token and call limits on v2 gateways.',
    government:
      'Any Bedrock region works, and MOSAIC tells you when prompts would go to a commercial AWS ' +
      'region. The key stays in your Azure Government Key Vault. Call limits, not token limits.',
  },
  anthropic: {
    commercial: 'Paste the key or point to a Key Vault.',
    government: `${GOVERNMENT_KEY} Call limits, not token limits.`,
  },
  anthropicKeyless: {
    commercial: 'Each gateway signs in with its own Azure identity.',
    government: 'Each gateway signs in with its own Azure identity. Call limits, not token limits.',
  },
  openAi: { commercial: 'Paste the key or point to a Key Vault.', government: GOVERNMENT_KEY },
  openAiKeyless: {
    commercial: 'Each gateway signs in with its own Azure identity.',
    government: 'Each gateway signs in with its own Azure identity.',
  },
  openAiCompatible: {
    commercial: 'The key is in a Key Vault in Azure Commercial.',
    government: GOVERNMENT_KEY,
  },
}

/**
 * Which gateways will call an endpoint outside Azure. The answer decides which Azure cloud its key
 * is kept in, because a gateway reads the key from a vault in its own cloud. Without a key there's
 * no vault for MOSAIC to check, so no connection is asked for.
 */
export function GatewayChoice({ provider, value, onChange, checked }: {
  provider: keyof typeof ANSWERS
  value: ConnectionSelection
  onChange: (selection: ConnectionSelection) => void
  /** Whether the form was submitted, so a missing connection is pointed out. */
  checked: boolean
}) {
  const api = useMosaicApi()
  const keyless = provider === 'anthropicKeyless' || provider === 'openAiKeyless'
  const needsConnection = value.azureCloud === 'government' && !keyless
  const connections = useQuery({
    queryKey: ['azure-connections'],
    queryFn: () => api.listAzureConnections(),
  })
  const choices = (connections.data ?? []).filter((item) => item.azureCloud === 'government')

  return <>
    <Field label="Which gateways will call this endpoint?" required>
      <RadioGroup value={value.azureCloud} onChange={(_, data) => onChange(data.value === 'government'
        // With one connection there's nothing to choose. With more, choosing is the user's.
        ? { azureCloud: 'government', azureConnectionId: choices.length === 1 ? choices[0].id : null }
        : { azureCloud: 'commercial', azureConnectionId: null })}>
        <Radio value="commercial" label={<>
          <Text weight="semibold" block>Azure Commercial gateways</Text>
          <Text size={200} block>{ANSWERS[provider].commercial}</Text>
        </>} />
        <Radio value="government" label={<>
          <Text weight="semibold" block>Azure Government gateways</Text>
          <Text size={200} block>{ANSWERS[provider].government}</Text>
        </>} />
      </RadioGroup>
    </Field>
    {needsConnection && <Field label="Azure Government connection" required
      hint="MOSAIC uses it to check that the vault and secret exist and that each gateway may read the key. It never reads the key."
      validationMessage={connections.isSuccess && choices.length === 0
        ? 'No Azure Government connection is configured. Add one in Settings first.'
        : checked && !value.azureConnectionId ? 'Choose an Azure Government connection.' : undefined}>
      <Select value={value.azureConnectionId ?? ''} disabled={!connections.isSuccess}
        onChange={(_, data) => onChange({
          azureCloud: 'government', azureConnectionId: data.value || null,
        })}>
        <option value="">Choose a connection</option>
        {choices.map((item) => <option key={item.id} value={item.id}>
          {item.name}{item.status === 'failed' ? ' · validation failed' : ''}
        </option>)}
      </Select>
    </Field>}
    {needsConnection && connections.isError && <ErrorState error={connections.error} />}
  </>
}

const COMPANIES: Partial<Record<ModelProvider, string>> = { anthropic: 'Anthropic', openAi: 'OpenAI' }

/** What else isn't known where the gateway signs in without a key. */
const KEYLESS_CAVEATS: Partial<Record<ModelProvider, string>> = {
  anthropic: 'Signing in without a key hasn’t been tested from an Azure Government gateway.',
  openAi:
    'The gateway’s identity token goes to OpenAI too. OpenAI’s pages don’t say whether it accepts ' +
    'one from Azure Government, and signing in without a key hasn’t been tested from an Azure ' +
    'Government gateway.',
}

/**
 * Where a Government gateway's requests go, for a provider other than AWS Bedrock. A compatible
 * server can be anywhere, Azure Government included, so MOSAIC says it can't tell. The review says
 * the same, from `provider_leaves_government_notice` in the API.
 */
export function ProviderLeavesGovernmentNotice({ provider, url = '', keyless = false }: {
  provider: ModelProvider
  url?: string
  /** Whether the gateway signs in to the provider without a key, which has its own caveats. */
  keyless?: boolean
}) {
  const company = COMPANIES[provider]
  return <MessageBar intent="warning" layout="multiline">
    <MessageBarBody>
      <MessageBarTitle>
        {company
          ? `Requests leave Azure Government for the ${company} API`
          : "MOSAIC can't tell where this server runs"}
      </MessageBarTitle>
      {company
        ? `${company} processes prompts and responses outside Azure, where Azure Government's ` +
          "authorizations don't cover them. "
        : `Requests go to ${hostOf(url) || 'the address you enter'}. Assume prompts and responses ` +
          'leave Azure Government unless you know otherwise. '}
      Check that this is allowed for your data.
      {keyless && ` ${KEYLESS_CAVEATS[provider] ?? ''}`}
    </MessageBarBody>
  </MessageBar>
}
