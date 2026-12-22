import {
  Button,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Radio,
  RadioGroup,
  Switch,
  Text,
} from '@fluentui/react-components'
import { AddRegular, DismissRegular } from '@fluentui/react-icons'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useMosaicApi } from '../api'
import {
  ANTHROPIC_ADDRESS,
  anthropicModelName,
  US_PROCESSING_HINT,
  US_PROCESSING_LABEL,
  type AnthropicDraft,
} from '../anthropic'
import { blankDeclaration } from '../key-endpoint'
import type { ModelEndpoint } from '../types'
import styles from './AnthropicEndpoint.module.css'
import { ErrorState } from './AsyncState'

type KeySource = 'paste' | 'vault'

/** What the Anthropic API tab asks for, above the name and environment every tab shares. */
export function AnthropicEndpointFields({
  draft,
  onChange,
  keySource,
  onKeySource,
  apiKey,
  onApiKey,
  keyMissing,
  secretUri,
  onSecretUri,
}: {
  draft: AnthropicDraft
  onChange: (draft: AnthropicDraft) => void
  keySource: KeySource
  onKeySource: (source: KeySource) => void
  apiKey: string
  onApiKey: (key: string) => void
  keyMissing: boolean
  secretUri: string
  onSecretUri: (uri: string) => void
}) {
  return (
    <>
      <MessageBar intent="warning" layout="multiline">
        <MessageBarBody>
          <MessageBarTitle>Requests leave Azure</MessageBarTitle>
          Prompts and responses for these models go to Anthropic, which processes them.
        </MessageBarBody>
      </MessageBar>
      <Field label="How MOSAIC gets the key">
        <RadioGroup
          layout="horizontal"
          value={keySource}
          onChange={(_, data) => onKeySource(data.value as KeySource)}
        >
          <Radio value="paste" label="Paste the API key" />
          <Radio value="vault" label="Use a key already in Key Vault" />
        </RadioGroup>
      </Field>
      {keySource === 'paste' ? (
        <Field
          label="Anthropic API key"
          required
          hint="Use a key scoped to one workspace. MOSAIC stores it in Key Vault, never shows it again, and sends it to Anthropic only if you choose Check key later."
          validationMessage={keyMissing ? 'Paste the Anthropic API key.' : undefined}
        >
          <Input
            type="password"
            autoComplete="new-password"
            spellCheck={false}
            value={apiKey}
            onChange={(_, data) => onApiKey(data.value)}
          />
        </Field>
      ) : (
        <Field
          label="Key Vault secret URI"
          required
          hint="The secret that holds a key scoped to one workspace. MOSAIC keeps only this URI. MOSAIC and each gateway need Key Vault Secrets User on the vault."
        >
          <Input
            value={secretUri}
            onChange={(_, data) => onSecretUri(data.value)}
            placeholder="https://my-vault.vault.azure.net/secrets/anthropic-key"
          />
        </Field>
      )}
      <ModelIds draft={draft} onChange={onChange} />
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
          <dd>With the key, read from Key Vault. Any key a caller sends is removed first.</dd>
          <dt>Token limits</dt>
          <dd>Need a v2 API Management gateway. Other tiers limit calls only.</dd>
        </dl>
      </details>
    </>
  )
}

/** One Claude model ID a row. Its model name follows from the ID, so nobody types it twice. */
function ModelIds({
  draft,
  onChange,
}: {
  draft: AnthropicDraft
  onChange: (draft: AnthropicDraft) => void
}) {
  const { models } = draft
  return (
    <fieldset className={styles.models}>
      <legend>Models to serve</legend>
      <Text size={200} className={styles.muted}>
        Enter each model ID exactly as Anthropic writes it. You can declare more later.
      </Text>
      {models.map((model, index) => (
        <div key={model.key} className={styles.modelRow}>
          <Input
            aria-label={`Model ${index + 1} ID`}
            value={model.deploymentName}
            placeholder="claude-sonnet-5-6"
            spellCheck={false}
            onChange={(_, data) =>
              onChange({
                ...draft,
                models: models.map((item) =>
                  item.key === model.key
                    ? {
                        ...item,
                        deploymentName: data.value,
                        modelName: anthropicModelName(data.value),
                      }
                    : item,
                ),
              })
            }
          />
          <Button
            appearance="subtle"
            icon={<DismissRegular />}
            aria-label={`Remove model ${index + 1}`}
            title="Remove"
            onClick={() =>
              onChange({ ...draft, models: models.filter((item) => item.key !== model.key) })
            }
          />
        </div>
      ))}
      <div>
        <Button
          appearance="secondary"
          icon={<AddRegular />}
          onClick={() => onChange({ ...draft, models: [...models, blankDeclaration('anthropic')] })}
        >
          Add a model
        </Button>
      </div>
    </fieldset>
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
