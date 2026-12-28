import {
  Field,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Switch,
  Text,
} from '@fluentui/react-components'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useMosaicApi } from '../api'
import {
  ANTHROPIC_ADDRESS,
  anthropicModelName,
  US_PROCESSING_HINT,
  US_PROCESSING_LABEL,
  type AnthropicDraft,
} from '../anthropic'
import type { ModelEndpoint } from '../types'
import { SignInFields } from './AnthropicSignIn'
import { ErrorState } from './AsyncState'
import { SignInChoice } from './CoveredGateways'
import { ProviderLeavesGovernmentNotice } from './GatewayChoice'
import { ModelIdFields, ProviderKeyFields, type ProviderKeyDraft } from './ProviderFields'
import styles from './ProviderFields.module.css'

/** What the Anthropic API tab asks for, above the name and environment every tab shares. */
export function AnthropicEndpointFields({
  draft,
  signInChecked,
  onChange,
  ...key
}: {
  draft: AnthropicDraft
  /** Whether the form was submitted, so a missing sign-in setting is pointed out. */
  signInChecked: boolean
  onChange: (draft: AnthropicDraft) => void
} & ProviderKeyDraft) {
  return (
    <>
      {key.government ? <ProviderLeavesGovernmentNotice provider="anthropic" keyless={draft.keyless} /> : (
        <MessageBar intent="warning" layout="multiline">
          <MessageBarBody>
            <MessageBarTitle>Requests leave Azure</MessageBarTitle>
            Prompts and responses for these models go to Anthropic, which processes them.
          </MessageBarBody>
        </MessageBar>
      )}
      <SignInChoice company="Anthropic" keyLabel="With an API key" keyless={draft.keyless}
        onChange={(keyless) => onChange({ ...draft, keyless })} />
      {draft.keyless ? (
        <SignInFields
          draft={draft.signIn}
          azureCloud={key.government ? 'government' : 'commercial'}
          checked={signInChecked}
          onChange={(signIn) => onChange({ ...draft, signIn })}
        />
      ) : (
        <ProviderKeyFields
          label="Anthropic API key"
          missing="Paste the Anthropic API key."
          pasteHint="Use a key scoped to one workspace. MOSAIC stores it in Key Vault, never shows it again, and sends it to Anthropic only if you choose Check key later."
          vaultHint="The secret that holds a key scoped to one workspace. MOSAIC keeps only this URI. MOSAIC and each gateway need Key Vault Secrets User on the vault."
          secretExample="https://my-vault.vault.azure.net/secrets/anthropic-key"
          draft={key}
        />
      )}
      <ModelIdFields
        provider="anthropic"
        company="Anthropic"
        example="claude-sonnet-5-6"
        models={draft.models}
        nameFor={anthropicModelName}
        onChange={(models) => onChange({ ...draft, models })}
      />
      <Field label="Where Anthropic processes requests" hint={US_PROCESSING_HINT}>
        <Switch
          checked={draft.usProcessingOnly}
          onChange={(_, data) => onChange({ ...draft, usProcessingOnly: data.checked })}
          label={US_PROCESSING_LABEL}
        />
      </Field>
      <details className={styles.technical}>
        <summary>Technical details</summary>
        <dl>
          <dt>Address</dt>
          <dd>{ANTHROPIC_ADDRESS}. MOSAIC accepts no other.</dd>
          <dt>What callers use</dt>
          <dd>The Anthropic Messages API, at /anthropic/v1/messages on your gateway.</dd>
          <dt>How the gateway signs in</dt>
          <dd>
            {draft.keyless
              ? 'With a short-lived token Anthropic gives it in return for its Azure identity.'
              : 'With the key, read from Key Vault.'}{' '}
            Any key a caller sends is removed first.
          </dd>
          {draft.keyless && (
            <>
              <dt>In the Claude Console</dt>
              <dd>
                Edit the issuer for your Microsoft Entra tenant so it accepts tokens that last 24
                hours. A gateway’s Azure token lasts that long and the Console sets less, so sign-in
                fails without this.
              </dd>
            </>
          )}
          <dt>Token limits</dt>
          <dd>
            {key.government
              ? 'Azure Government gateways can’t limit tokens for Claude. Limit calls instead.'
              : 'Need a v2 API Management gateway. Other tiers limit calls only.'}
          </dd>
        </dl>
      </details>
    </>
  )
}

/**
 * Whether this endpoint's messages must be processed in the United States. It's saved at once, and
 * reaches callers when each model and pool that uses the endpoint is reviewed and applied again.
 */
export function UsProcessingControl({ endpoint }: { endpoint: ModelEndpoint }) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const required = endpoint.anthropic?.usProcessingOnly === true
  const save = useMutation({
    mutationFn: (usProcessingOnly: boolean) =>
      api.updateModelEndpoint(endpoint.id, { anthropic: { usProcessingOnly } }),
    onSuccess: async (saved) => {
      queryClient.setQueryData<ModelEndpoint[]>(['model-endpoints'], (current) =>
        current?.map((item) => (item.id === saved.id ? saved : item)),
      )
      await queryClient.invalidateQueries({ queryKey: ['model-endpoints'] })
      await queryClient.invalidateQueries({ queryKey: ['model-pools'] })
      await queryClient.invalidateQueries({ queryKey: ['pricing'] })
    },
  })
  return (
    <section className={styles.usProcessing} aria-label="Where Anthropic processes requests">
      <Field hint={US_PROCESSING_HINT}>
        <Switch
          checked={save.isPending ? save.variables : required}
          disabled={save.isPending}
          onChange={(_, data) => save.mutate(data.checked)}
          label={US_PROCESSING_LABEL}
        />
      </Field>
      {save.isSuccess ? (
        <MessageBar intent="warning" layout="multiline">
          <MessageBarBody>
            <MessageBarTitle>Saved, but not in use yet</MessageBarTitle>
            Review and apply each published model and pool that uses this endpoint. Until then they
            keep the setting they were last applied with.
          </MessageBarBody>
        </MessageBar>
      ) : (
        <Text size={200} className={styles.muted}>
          A change takes effect when you review and apply each model and pool that uses this
          endpoint.
        </Text>
      )}
      {save.isError && <ErrorState title="MOSAIC didn't save this setting" error={save.error} />}
    </section>
  )
}
