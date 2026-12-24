import { Badge, Card, Text } from '@fluentui/react-components'
import { AWS_LIST_POLICY, listedDay, notProof, whatIsKept } from '../provider-model-list'
import { formatTimestamp } from '../publication-state'
import type { ModelEndpoint, ModelProposalDetail } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { CopyButton } from './CopyButton'
import { DeclaredByYou, ListReadingSwitch } from './ProviderModelList'
import type { AwsListRole } from './useAwsListRole'
import bench from './ModelDiscoveryWorkbench.module.css'
import keyCard from './BedrockKeyCard.module.css'
import styles from './ProviderModelList.module.css'

function roleName(arn: string): string {
  return arn.split('/').pop() ?? arn
}

export function AwsListSetting({ endpoint, aws }: { endpoint: ModelEndpoint; aws: AwsListRole }) {
  if (aws.pending) return <Loading label="Loading this endpoint's AWS role" />
  if (aws.error) return <ErrorState title="MOSAIC couldn't load this endpoint's AWS role" error={aws.error} />
  if (!aws.role) {
    return <Card>
      <Text weight="semibold">This endpoint has no AWS role</Text>
      <Text>MOSAIC reads AWS&apos;s model list by signing in to an AWS role, and never with the API key. Turn on{' '}
        <strong>Renew automatically</strong> on the endpoint&apos;s API key first, which names the role. Until then, declare model
        IDs on the endpoint.</Text>
    </Card>
  }
  const role = roleName(aws.role)
  const before = endpoint.modelList?.enabled ? endpoint.modelList.roleArn : null
  const mantle = new URL(endpoint.endpoint).host.startsWith('bedrock-mantle.')
  // Another role closes the confirmation, so nobody agrees to one after reading about another.
  return <ListReadingSwitch key={aws.role} endpoint={endpoint} company="AWS" on={aws.reads} role={aws.role}
    hint={aws.reads
      ? `On since ${formatTimestamp(endpoint.modelList?.changedAt)}. MOSAIC signs in to AWS role ${role} for this only when you choose Discover changes. It sends no API key. ${notProof('awsBedrock')}`
      : before === aws.role ? 'Off. Key renewal was changed after this was turned on. Turn it on again to use the same AWS role.'
      : before ? `Off. It was turned on for AWS role ${before}, and ${aws.role} renews the key now. Turn it on again to use that one.`
        : 'Off. MOSAIC uses the AWS role only to renew the key. If you added the two list permissions to the role, you can remove them in AWS.'}
    terms={<>
      <li>When you choose <strong>Discover changes</strong>, MOSAIC signs in to the AWS role <strong className={styles.arn}>{aws.role}</strong> and reads
        AWS&apos;s list of Anthropic models and inference profiles for this region. It sends no API key, and it runs no model.</li>
      <li>{whatIsKept('awsBedrock')}</li>
      <li>{notProof('awsBedrock')}</li>
      <li>MOSAIC never reads it on a schedule. What it finds doesn&apos;t appear under New models, and no onboarding policy
        acts on it.</li>
    </>}>
    <div className={`${keyCard.policy} ${styles.extra}`}>
      <Text weight="semibold">Add to the role&apos;s permissions policy in AWS</Text>
      <pre className={keyCard.code} tabIndex={0} aria-label="Permissions to add">{AWS_LIST_POLICY}</pre>
      <CopyButton value={AWS_LIST_POLICY} label="permissions to add" />
      <Text size={200} block>Both only read. A key gets its role&apos;s permissions, so keys made from this role could read the
        list too.{mantle && " On this endpoint, they're the role's first permissions on AWS's main Bedrock service."}</Text>
    </div>
    <Text size={200} block>This hasn&apos;t been proven with a live AWS account.</Text>
  </ListReadingSwitch>
}

/** The IDs an administrator can declare to reach a model, and which of them they did. */
export function InferenceProfiles({ endpoint, proposal }: { endpoint: ModelEndpoint; proposal: ModelProposalDetail }) {
  const declared = new Set(endpoint.declaredDeployments?.map(item => item.deploymentName))
  if (!proposal.listed && proposal.change !== 'unlisted') {
    return <section>
      <h3>Not on AWS&apos;s list</h3>
      <p>You declared {proposal.model.modelName}. AWS&apos;s list has no model or inference profile with that ID. It may be
        mistyped, no longer offered, or not offered in this region.</p>
    </section>
  }
  return <section>
    <h3>Inference profiles for this model</h3>
    <p>{!proposal.listed
      ? "AWS doesn't list this model any more. These profiles routed to it when it last did, and no longer show on another model."
      : `${proposal.profiles?.length ? 'AWS says these route to this model.' : 'AWS lists none for this model in this region.'} You declare a profile's ID, or the model's own.`}</p>
    {proposal.profiles?.length ? <ul className={styles.profiles}>
      {proposal.profiles.map(id => <li key={id}><strong>{id}</strong> {declared.has(id) ? <DeclaredByYou />
        : proposal.listed && <Badge appearance="tint" color="brand">Listed by AWS</Badge>}
        {!proposal.listed && <> <Badge appearance="tint" color="danger">No longer listed</Badge></>}</li>)}
    </ul> : null}
    {declared.has(proposal.model.modelName) && <p>You declared the model&apos;s own ID, {proposal.model.modelName}.</p>}
  </section>
}

export function AwsEvidence({ proposal }: { proposal: ModelProposalDetail }) {
  const { source, catalogObservedAt } = proposal.evidence
  return <div className={bench.evidence}>
    <h4>Source and freshness</h4>
    <p>AWS&apos;s model catalog · {source.location}{source.readAs && <> · read with AWS role <span className={styles.arn}>{source.readAs}</span></>}</p>
    <p>Read {formatTimestamp(catalogObservedAt)}, when an administrator chose Discover changes.</p>
    {proposal.retiresOn && <p>AWS says this model&apos;s end of life is {listedDay(proposal.retiresOn)} (UTC). Requests to it can
      fail on or after that day.</p>}
    <p>{notProof('awsBedrock')} {whatIsKept('awsBedrock')}</p>
  </div>
}
