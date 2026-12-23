import { MessageBar, MessageBarBody, MessageBarTitle, Text } from '@fluentui/react-components'
import { bedrockRegion, isGovCloudRegion } from '../bedrock-cloud'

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
