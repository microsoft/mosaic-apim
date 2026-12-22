import {
  Badge, Field, Input, MessageBar, MessageBarBody, MessageBarTitle, Select, Text, Title3,
} from '@fluentui/react-components'
import type { ModelEndpoint, PublishPlan, VertexConfiguration } from '../types'
import { ReadinessChecklist } from './ReadinessChecklist'
import styles from '../pages/ModelsPage.module.css'

export function VertexEndpointFields({ value, onChange }: {
  value: VertexConfiguration
  onChange: (value: VertexConfiguration) => void
}) {
  return <>
    <Field label="Google Cloud project ID" required>
      <Input required value={value.projectId} spellCheck={false}
        onChange={(_, data) => onChange({ ...value, projectId: data.value })} />
    </Field>
    <Field label="Location and API">
      <Text>U.S. multi-region (us), native v1. The host is fixed to aiplatform.us.rep.googleapis.com.
        No global or single-region fallback.</Text>
    </Field>
    <Field label="Google authentication">
      <Select className={styles.vertexAuthSelect} value={value.authMode} onChange={(event) => {
        const authMode = event.target.value as VertexConfiguration['authMode']
        onChange({ ...value, authMode, serviceAccount: undefined, workloadIdentityAudience: undefined })
      }}>
        <option value="workloadIdentityFederation">Keyless workload identity federation</option>
        <option value="serviceAccountKey">Key Vault-held service-account signing credential</option>
        <option value="apiKey">Google authorization key (conditional support)</option>
      </Select>
    </Field>
    {value.authMode !== 'apiKey' && <Field label="Google service account" required>
      <Input required value={value.serviceAccount ?? ''} spellCheck={false}
        onChange={(_, data) => onChange({ ...value, serviceAccount: data.value })} />
    </Field>}
    {value.authMode === 'workloadIdentityFederation' && <Field label="Google federation audience" required
      hint="The configured Google workload identity provider audience. This is not a token or a credential-source URL.">
      <Input required value={value.workloadIdentityAudience ?? ''} spellCheck={false}
        onChange={(_, data) => onChange({ ...value, workloadIdentityAudience: data.value })} />
    </Field>}
    <Field label="Declared native model">
      <Text>gemini-3.8-flash — generateContent and streamGenerateContent.
        Declaring this model does not prove availability or permission.</Text>
    </Field>
  </>
}

/** Said before anyone registers: where calls go is the customer's decision, made knowingly. */
export function BoundaryNotice({ vertex }: { vertex: boolean }) {
  return <MessageBar intent="warning" layout="multiline"><MessageBarBody>
    <MessageBarTitle>Your data leaves Azure</MessageBarTitle>
    Prompts, images and function messages go to {vertex ? 'Google Cloud' : 'the provider at this address'}.
    Azure’s regions and compliance commitments don’t cover them there, so check that provider’s own.
  </MessageBarBody></MessageBar>
}

/** The endpoint page's short answer. The review holds the checks themselves. */
export function ExternalEndpointReadiness({ endpoint }: { endpoint: ModelEndpoint }) {
  const waiting = endpoint.access.unprovenChecks?.length ?? 0
  return <section className={styles.detailSection}>
    <Title3 as="h3">Ready to publish?</Title3>
    <div className={styles.readinessLine}>
      <Badge appearance="tint" color="warning">
        {waiting > 0 ? `${waiting} gateway ${waiting === 1 ? 'check' : 'checks'} not proven` : 'Not ready'}
      </Badge>
      <Text>{waiting > 0
        ? 'The settings are saved. Open a publish review to see each check.'
        : endpoint.access.message}</Text>
    </div>
  </section>
}

/** Why Apply is off for a model outside Azure, in the review where someone would press it. */
export function ExecutionReadiness({ plan }: { plan: PublishPlan }) {
  const checks = plan.executionChecks ?? []
  const waiting = checks.filter((check) => check.state !== 'confirmed').length
  // A reason no check covers, such as a credential reference that is missing.
  const other = (plan.executionBlockedReasons ?? []).filter((reason) =>
    !checks.some((check) => reason.toLowerCase().includes(check.label.toLowerCase())))
  const reasons = checks.length === 0 && other.length === 0
    ? ['MOSAIC has no record of what this format needs. Request a fresh review.'] : other
  return <section className={styles.executionReadiness} aria-labelledby="execution-readiness">
    <Title3 as="h3" id="execution-readiness">{waiting > 0
      ? `Apply is waiting for ${waiting} gateway ${waiting === 1 ? 'check' : 'checks'}`
      : 'Apply is blocked'}</Title3>
    <Text block>{waiting > 0
      ? 'Apply turns on when each check has been proven on a real gateway. '
      : ''}This review changed nothing in API Management and gave nobody access.</Text>
    {reasons.map((reason) => <Text block key={reason}>{reason}</Text>)}
    {checks.length > 0 && <ReadinessChecklist label="Gateway checks" items={checks} />}
  </section>
}

export function ExternalEndpointGuidance({ vertex }: { vertex: boolean }) {
  return <>
    <h3>Save configuration, not access</h3>
    <Text block>Registration stores an endpoint, credential references and exact model declarations.
      It makes no provider calls, deploys nothing and grants nobody access.</Text>
    <h3>What callers can send</h3>
    <Text block>Text, inline PNG or JPEG images, and functions their own application runs. Remote
      images and tools the provider runs are refused.</Text>
    <h3>Evidence before publication</h3>
    <Text block>{vertex
      ? 'Federation, signing credentials and Google authorization keys are separate contracts. Gateway authentication, native streaming and accounting remain unverified; unsupported execution stays blocked.'
      : 'The gateway sends each call only to the address you register, checks that server’s certificate first, and never follows a redirect. Apply stays off until that has been proven on a real gateway.'}</Text>
    <h3>Grant and connect separately</h3>
    <Text block>Review and Apply publication are explicit later steps. An approved grant also needs
      reviewed and applied enforcement before its caller connection can be ready.
      Caller subscription keys never authenticate to Google or the custom backend.</Text>
  </>
}
