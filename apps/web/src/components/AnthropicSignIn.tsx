import {
  Checkbox,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Radio,
  RadioGroup,
  Text,
  Title3,
} from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId } from 'react'
import { useMosaicApi } from '../api'
import { currentTicks, signInProblems, type AnthropicSignInDraft } from '../anthropic'
import type { AzureCloud, CoveredGateway, Gateway, ModelEndpoint } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { CopyButton } from './CopyButton'
import styles from './ProviderFields.module.css'

const NO_KEY_NOTE =
  'No key is stored. The gateway shows Anthropic its own Azure identity and gets a token that ' +
  'lasts a day at most.'

function useGateways() {
  const api = useMosaicApi()
  return useQuery({ queryKey: ['gateways'], queryFn: () => api.listGateways() })
}

/** How the gateway signs in to Anthropic: the first thing the Anthropic API tab asks. */
export function SignInChoice({ keyless, onChange }: {
  keyless: boolean
  onChange: (keyless: boolean) => void
}) {
  return (
    <Field label="How the gateway signs in to Anthropic">
      <RadioGroup
        value={keyless ? 'keyless' : 'key'}
        onChange={(_, data) => onChange(data.value === 'keyless')}
      >
        <Radio value="key" label="With an API key" />
        <Radio value="keyless" label="Without a key, using the gateway’s Azure identity" />
      </RadioGroup>
    </Field>
  )
}

/** What a sign-in without a key needs, and which gateways the rule at Anthropic covers. */
export function SignInFields({ draft, checked, onChange }: {
  draft: AnthropicSignInDraft
  /** Whether the form was submitted, so what's missing or wrong is pointed out. */
  checked: boolean
  onChange: (draft: AnthropicSignInDraft) => void
}) {
  const gateways = useGateways()
  const problems = checked ? signInProblems(draft) : {}
  const clouds = new Set((gateways.data ?? []).map((gateway) => gateway.azureCloud ?? 'commercial'))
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
          hint="Only if the rule covers more than one workspace. It starts with wrkspc_."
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
      {(clouds.has('government') || draft.azureCloud === 'government') && (
        <Field label="Which gateways will call this endpoint?" required>
          <RadioGroup layout="horizontal" value={draft.azureCloud}
            // A gateway in one cloud can't use an endpoint registered for the other.
            onChange={(_, data) =>
              onChange({ ...draft, azureCloud: data.value as AzureCloud, gateways: [] })}>
            <Radio value="commercial" label="Azure Commercial gateways" />
            <Radio value="government" label="Azure Government gateways" />
          </RadioGroup>
        </Field>
      )}
      {draft.azureCloud === 'government' && (
        <MessageBar intent="warning" layout="multiline">
          <MessageBarBody>
            <MessageBarTitle>Requests leave Azure Government</MessageBarTitle>
            The Anthropic API isn’t part of Azure Government. Check that Anthropic’s own
            authorizations cover your data. Signing in without a key hasn’t been tested from an
            Azure Government gateway.
          </MessageBarBody>
        </MessageBar>
      )}
      <CoveredGateways ticked={draft.gateways} azureCloud={draft.azureCloud}
        onChange={(ticked) => onChange({ ...draft, gateways: ticked })} />
    </>
  )
}

function hint(gateway: Gateway, ticked: CoveredGateway | undefined): string | null {
  const { principalId, identityObserved } = gateway.capabilities
  if (!principalId) {
    return identityObserved
      ? 'It has no Azure identity. Turn on its system-assigned managed identity first.'
      : 'MOSAIC hasn’t read its identity yet. Open the gateway and choose Check access first.'
  }
  return ticked && ticked.objectId.toLowerCase() !== principalId.toLowerCase()
    ? 'Its identity changed after it was ticked. Add this new object ID to the rule, then tick it again.'
    : null
}

/**
 * What the administrator says their rule at Anthropic covers. MOSAIC can't read the rule, so each
 * gateway is shown with the object ID to put in it, and the review refuses any that isn't ticked.
 */
function CoveredGateways({ ticked, azureCloud, disabled, onChange }: {
  ticked: CoveredGateway[]
  azureCloud: AzureCloud
  disabled?: boolean
  onChange: (ticked: CoveredGateway[]) => void
}) {
  const id = useId()
  const gateways = useGateways()
  const choices = (gateways.data ?? []).filter((item) => (item.azureCloud ?? 'commercial') === azureCloud)
  // Only ticks that still hold are kept, so changing one never saves another's old object ID.
  const current = currentTicks(ticked, choices)
  return (
    <fieldset className={styles.models}>
      <legend>Gateways this rule covers</legend>
      <Text size={200} className={styles.muted}>
        Tick each gateway whose object ID is in the rule. The review refuses any other. MOSAIC can’t
        read the rule, so if the rule itself is wrong, the first call fails with a 502 error.
      </Text>
      {gateways.isPending && <Loading label="Loading gateways" />}
      {gateways.isError && <ErrorState title="MOSAIC couldn’t load your gateways" error={gateways.error} />}
      {gateways.isSuccess && choices.length === 0 && (
        <Text size={200}>
          No gateway is registered in this cloud yet. You can register the endpoint now and tick
          gateways on its page later.
        </Text>
      )}
      <div className={styles.gateways}>
        {choices.map((gateway) => {
          const objectId = gateway.capabilities.principalId
          const note = hint(gateway, ticked.find((item) => item.gatewayId === gateway.id))
          const described = `${id}-${gateway.id}`
          return (
            <div key={gateway.id} className={styles.gatewayRow}>
              <Checkbox label={gateway.name} aria-describedby={described}
                disabled={disabled || !objectId}
                checked={current.some((item) => item.gatewayId === gateway.id)}
                onChange={(_, data) => onChange([
                  ...current.filter((item) => item.gatewayId !== gateway.id),
                  ...(data.checked === true && objectId ? [{ gatewayId: gateway.id, objectId }] : []),
                ])} />
              <div id={described} className={styles.gatewayIdentity}>
                {objectId && <Text size={200} className={styles.objectId}>{objectId}</Text>}
                {note && <Text size={200}>{note}</Text>}
              </div>
              {objectId && <CopyButton value={objectId} label={`object ID of ${gateway.name}`} />}
            </div>
          )
        })}
      </div>
    </fieldset>
  )
}

/**
 * How a registered endpoint signs in without a key. The gateways its rule covers can change, and
 * each change is saved at once. The IDs can't: another rule is another endpoint.
 */
export function AnthropicSignInSection({ endpoint }: { endpoint: ModelEndpoint }) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const federation = endpoint.anthropic?.federation
  const save = useMutation({
    mutationFn: (gateways: CoveredGateway[]) =>
      api.updateModelEndpoint(endpoint.id, { anthropic: { gateways } }),
    onSuccess: async (saved) => {
      queryClient.setQueryData<ModelEndpoint[]>(['model-endpoints'], (current) =>
        current?.map((item) => (item.id === saved.id ? saved : item)))
      await queryClient.invalidateQueries({ queryKey: ['model-endpoints'] })
    },
    // A refusal can mean a gateway's identity changed, so the list shows what it is now.
    onError: () => queryClient.invalidateQueries({ queryKey: ['gateways'] }),
  })
  if (!federation) return null
  return (
    <section className={styles.signIn} aria-label="Signing in to Anthropic">
      <Title3 as="h3">Signs in without a key</Title3>
      <Text size={200} className={styles.muted}>{NO_KEY_NOTE}</Text>
      <CoveredGateways ticked={save.isPending ? save.variables : federation.gateways}
        azureCloud={endpoint.azureCloud ?? 'commercial'} disabled={save.isPending}
        onChange={(gateways) => save.mutate(gateways)} />
      <Text size={200} className={styles.muted}>
        Unticking a gateway doesn’t stop models already published on it.
      </Text>
      {save.isError && <ErrorState title="MOSAIC didn’t save this change" error={save.error} />}
      <details className={styles.technical}>
        <summary>Sign-in settings</summary>
        <dl>
          <dt>Anthropic organization ID</dt>
          <dd>{federation.organizationId}</dd>
          <dt>Sign-in rule ID</dt>
          <dd>{federation.ruleId}</dd>
          {federation.workspaceId && <>
            <dt>Workspace ID</dt>
            <dd>{federation.workspaceId}</dd>
          </>}
          <dt>Microsoft Entra application ID URI</dt>
          <dd>{federation.entraAudience}</dd>
          <dt>To change these</dt>
          <dd>Register the endpoint again with the new ones.</dd>
        </dl>
      </details>
    </section>
  )
}
