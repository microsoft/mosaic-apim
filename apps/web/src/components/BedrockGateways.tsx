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
import { bedrockRegion, isGovCloudRegion } from '../bedrock-cloud'
import { ErrorState } from './AsyncState'
import type { ConnectionSelection } from './AzureConnectionPicker'

/**
 * Which gateways will call a Bedrock endpoint. The answer decides which Azure cloud its key is
 * kept in, because a gateway reads the key from a vault in its own cloud.
 */
export function BedrockGatewayChoice({ value, onChange, checked }: {
  value: ConnectionSelection
  onChange: (selection: ConnectionSelection) => void
  /** Whether the form was submitted, so a missing connection is pointed out. */
  checked: boolean
}) {
  const api = useMosaicApi()
  const government = value.azureCloud === 'government'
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
          <Text size={200} block>
            Paste the key or point to a Key Vault. Token and call limits on v2 gateways.
          </Text>
        </>} />
        <Radio value="government" label={<>
          <Text weight="semibold" block>Azure Government gateways</Text>
          <Text size={200} block>
            Any Bedrock region works, and MOSAIC tells you when prompts would go to a commercial
            AWS region. The key stays in your Azure Government Key Vault. Call limits, not token
            limits.
          </Text>
        </>} />
      </RadioGroup>
    </Field>
    {government && <Field label="Azure Government connection" required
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
    {government && connections.isError && <ErrorState error={connections.error} />}
  </>
}

/**
 * Where a Government gateway's requests go, from the region in the endpoint's URL. That's where
 * they enter AWS. A cross-region model ID can have them processed in other regions.
 */
export function LeavesGovernmentNotice({ url }: { url: string }) {
  const region = bedrockRegion(url)
  const crossRegion = (prefixes: string) =>
    `With a cross-region model ID, such as one that starts with ${prefixes}, AWS may process them ` +
    'in other regions too. '
  const [title, body] = region === null
    ? [
      'Requests leave Azure Government',
      'Prompts for these models go to AWS, in the region the endpoint URL names: AWS GovCloud (US) ' +
        'for a us-gov region, commercial AWS for any other.',
    ]
    : isGovCloudRegion(region)
      ? [
        'Requests leave Azure Government for AWS GovCloud (US)',
        `Prompts for these models enter AWS in ${region}. ` + crossRegion('us-gov.') +
          'Check that both authorizations cover your data.',
      ]
      : [
        `Requests leave Azure Government for a commercial AWS region (${region})`,
        "It isn't AWS GovCloud. " + crossRegion('us. or global.') +
          'Check that this is allowed for your data.',
      ]
  return <MessageBar intent="warning" layout="multiline">
    <MessageBarBody>
      <MessageBarTitle>{title}</MessageBarTitle>
      {body}
    </MessageBarBody>
  </MessageBar>
}

/** What registering a Bedrock endpoint means for the prompts sent to it. */
export function BedrockNotice({ government, url }: { government: boolean; url: string }) {
  if (government) {
    return <>
      <LeavesGovernmentNotice url={url} />
      <Text size={200}>
        Save records this endpoint and its declarations only. It does not publish a model, apply a
        gateway policy or grant access. MOSAIC never reads the key or sends it to AWS. Sonnet 5.5
        on Mantle in us-gov-west-1 can be published independently; other supported declarations
        remain available through model pools.
      </Text>
    </>
  }
  return <MessageBar intent="warning" layout="multiline">
    <MessageBarBody>
      <MessageBarTitle>Requests leave Azure</MessageBarTitle>
      Prompts and responses for these models go to AWS, which processes them.
      Save records this endpoint and its declarations only. It does not publish
      a model, apply a gateway policy or grant access. MOSAIC reads the key
      only to confirm it&apos;s there: registration never sends it to AWS.
      Sonnet 5 on Mantle in us-east-1 can be published independently; other
      supported declarations remain available through model pools.
    </MessageBarBody>
  </MessageBar>
}
