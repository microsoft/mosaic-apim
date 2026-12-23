import { Badge, Text } from '@fluentui/react-components'
import { ArrowRightRegular } from '@fluentui/react-icons'
import type { PublishPlan } from '../types'
import { RuntimeEvidence } from './RuntimeEvidence'
import { PrivateServerReview } from './SelfHostedModels'
import styles from './GatewayAssociationReview.module.css'

export function GatewayAssociationReview({ plan, onEvidenceRecorded }: {
  plan: PublishPlan
  onEvidenceRecorded?: () => void
}) {
  const runtime = plan.runtimeReview
  if (!runtime) return null
  const association = plan.steps.find((step) => step.resourceId === runtime.associationId)
  const binding = plan.steps.find((step) => step.resourceId === runtime.bindingId)
  const blocked = runtime.blockers.length > 0
  const mcp = plan.target === 'mcp'
  const authEnabled = mcp ? plan.mcpAccessSnapshot?.settings?.entraEnabled : plan.accessSnapshot?.settings.entraEnabled
  const discovery = plan.steps.find((step) => step.resourceId === runtime.discoveryAssociationId)
  return <section className={styles.review} aria-label="Self-hosted publication review">
    <RuntimeEvidence gatewayId={plan.gatewayId} runtime={runtime} onRecorded={onEvidenceRecorded} />
    {runtime.privateBackend && <div className={styles.panel}>
      <h3>Your model server</h3>
      <PrivateServerReview runtime={runtime} />
    </div>}
    <div className={styles.panel}>
      <h3>Gateway–API association</h3>
      <Text block>These links describe APIM configuration, not the caller’s network route.</Text>
      <ol className={styles.map}>
        <li>
          <span>Parent APIM service</span>
          <strong>{runtime.parentName}</strong>
          <span>Developer (classic) · Manage</span>
          <span>Azure-managed ingress · not used</span>
          {runtime.parentIngress && <code>{runtime.parentIngress}</code>}
        </li>
        <li>
          <span className={styles.relation}><ArrowRightRegular aria-hidden /> Owns</span>
          <span>API in the parent service</span>
          <strong>{runtime.apiName}</strong>
          <span>{mcp ? 'Native MCP server and runtime guard' : 'Chat Completions operation and runtime guard'}</span>
        </li>
        <li>
          <span className={styles.relation}><ArrowRightRegular aria-hidden /> {association?.action === 'noChange' ? 'Retain link' : 'Attach'}</span>
          <span>Selected runtime</span>
          <strong>{runtime.gatewayName}</strong>
          <span>Self-hosted {runtime.imageVersion}</span>
          <code>{runtime.ingressOrigin}</code>
        </li>
      </ol>
      <dl className={styles.changes}>
        <div><dt>{association?.action === 'noChange' ? 'Retain association' : 'Add association'}</dt>
          <dd><code>{runtime.associationId}</code></dd></div>
        <div><dt>{binding?.action === 'noChange' ? 'Retain APIM binding' : 'Record APIM binding'}</dt>
          <dd><code>{runtime.bindingId}</code></dd></div>
        {runtime.discoveryAssociationId && <div>
          <dt>{discovery?.action === 'noChange' ? 'Retain OAuth discovery link' : 'Attach shared OAuth discovery'}</dt>
          <dd><code>{runtime.discoveryAssociationId}</code></dd>
        </div>}
      </dl>
      <Text block weight="semibold">Azure-managed ingress must deny this API. Existing managed publications stay unchanged.</Text>
    </div>
    <div className={`${styles.panel} ${styles.impact}`}>
      <div>
        <h3>Enforcement and usage</h3>
        <Text block>{blocked ? 'Documented policy support does not verify this runtime.' : runtime.stage === 'closed' ? 'Nobody can call this API yet. Its policy refuses every caller.' : 'The evidence this plan needs is current. Apply checks it again.'}</Text>
        <Text block>{mcp
          ? 'Tools inherit the server’s runtime. Grant, cost-center and call limits still apply; counters do not synchronize across gateways.'
          : 'Grant and cost-center checks still apply. Streaming tokens are estimated; counters do not synchronize across gateways.'}</Text>
        <Text block>MOSAIC counts calls here once usage reporting is set up on this gateway’s page under Gateways. Some can still go unreported.</Text>
      </div>
      <div>
        <h3>Caller connection <Badge appearance="tint">Preview only</Badge></h3>
        <code>{runtime.ingressOrigin}</code>
        <p><code>{mcp ? 'Streamable HTTP' : 'POST'} {runtime.operationPath}{runtime.apiVersion ? `?api-version=${runtime.apiVersion}` : ''}</code></p>
        {runtime.discoveryPath && <Text block>OAuth discovery: <code>{runtime.discoveryPath}</code></Text>}
        <Text block>{authEnabled
          ? `Entra bearer token · ${mcp ? 'Mcp.Invoke (people) or Mcp.Invoke.Application (apps)' : 'Models.Invoke'}. Callers need an applied direct grant and the correct cost-center context.`
          : 'This plan does not enable callers.'}</Text>
        <Text block>{runtime.stage === 'qualifying'
          ? 'Only you get this URL while the runtime is qualifying.'
          : 'Callers get the local URL only after every check is confirmed.'} No fallback to Azure ingress.</Text>
      </div>
    </div>
  </section>
}
