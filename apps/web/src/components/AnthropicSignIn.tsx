import { Field, Input, Text } from '@fluentui/react-components'
import { signInProblems, type AnthropicSignInDraft } from '../anthropic'
import type { AzureCloud, CoveredGateway, ModelEndpoint } from '../types'
import {
  CoveredGateways, SignInSection, useSaveTicks, type CoveredGatewaysWords,
} from './CoveredGateways'
import styles from './ProviderFields.module.css'

const NO_KEY_NOTE =
  'No key is stored. The gateway shows Anthropic its own Azure identity and gets a token that ' +
  'lasts a day at most.'
const WORDS: CoveredGatewaysWords = {
  legend: 'Gateways this rule covers',
  explanation:
    'Tick each gateway whose object ID is in the rule. The review refuses any other. MOSAIC can’t ' +
    'read the rule, so if the rule itself is wrong, the first call fails with a 502 error.',
  identityChanged:
    'Its identity changed after it was ticked. Add this new object ID to the rule, then tick it again.',
}
const asTicked = (tick: CoveredGateway) => tick

/** What a sign-in without a key needs, and which gateways the rule at Anthropic covers. */
export function SignInFields({ draft, azureCloud, checked, onChange }: {
  draft: AnthropicSignInDraft
  /** The cloud of the gateways that will call the endpoint, which the form asks first. */
  azureCloud: AzureCloud
  /** Whether the form was submitted, so what's missing or wrong is pointed out. */
  checked: boolean
  onChange: (draft: AnthropicSignInDraft) => void
}) {
  const problems = checked ? signInProblems(draft) : {}
  return (
    <>
      <Text size={200} className={styles.muted}>{NO_KEY_NOTE}</Text>
      <div className={styles.signInFields}>
        <Field label="Anthropic organization ID" required
          hint="On the Organization page of the Claude Console."
          validationMessage={problems.organizationId}>
          <Input value={draft.organizationId} spellCheck={false}
            placeholder="00000000-0000-0000-0000-000000000000"
            onChange={(_, data) => onChange({ ...draft, organizationId: data.value })} />
        </Field>
        <Field label="Sign-in rule ID" required
          hint="The federation rule that lets your gateways sign in. It starts with fdrl_."
          validationMessage={problems.ruleId}>
          <Input value={draft.ruleId} spellCheck={false} placeholder="fdrl_…"
            onChange={(_, data) => onChange({ ...draft, ruleId: data.value })} />
        </Field>
        <Field label="Workspace ID"
          hint="Required if the rule covers all workspaces, or more than one. It starts with wrkspc_."
          validationMessage={problems.workspaceId}>
          <Input value={draft.workspaceId} spellCheck={false} placeholder="wrkspc_…"
            onChange={(_, data) => onChange({ ...draft, workspaceId: data.value })} />
        </Field>
        <Field label="Microsoft Entra application ID URI" required
          hint="What the gateway asks Microsoft Entra for a token for. Your Anthropic rule must allow the same application."
          validationMessage={problems.entraAudience}>
          <Input value={draft.entraAudience} spellCheck={false}
            placeholder="api://00000000-0000-0000-0000-000000000000"
            onChange={(_, data) => onChange({ ...draft, entraAudience: data.value })} />
        </Field>
      </div>
      <CoveredGateways words={WORDS} ticked={draft.gateways} azureCloud={azureCloud} toTick={asTicked}
        onChange={(ticked) => onChange({ ...draft, gateways: ticked })} />
    </>
  )
}

/**
 * How a registered endpoint signs in without a key. The gateways its rule covers can change, and
 * each change is saved at once. The IDs can't: another rule is another endpoint.
 */
export function AnthropicSignInSection({ endpoint }: { endpoint: ModelEndpoint }) {
  const federation = endpoint.anthropic?.federation
  const save = useSaveTicks<CoveredGateway>(endpoint, (gateways) => ({ anthropic: { gateways } }))
  if (!federation) return null
  return (
    <SignInSection company="Anthropic" note={NO_KEY_NOTE} saveError={save.error}
      settings={[
        ['Anthropic organization ID', federation.organizationId],
        ['Sign-in rule ID', federation.ruleId],
        ...(federation.workspaceId ? [['Workspace ID', federation.workspaceId] as [string, string]] : []),
        ['Microsoft Entra application ID URI', federation.entraAudience],
      ]}
      toChange="Register the endpoint again with the new ones.">
      <CoveredGateways words={WORDS} ticked={save.isPending ? save.variables : federation.gateways}
        azureCloud={endpoint.azureCloud ?? 'commercial'} disabled={save.isPending} toTick={asTicked}
        onChange={(gateways) => save.mutate(gateways)} />
    </SignInSection>
  )
}
