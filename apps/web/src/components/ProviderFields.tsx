import { Button, Field, Input, Radio, RadioGroup, Text } from '@fluentui/react-components'
import { AddRegular, DismissRegular } from '@fluentui/react-icons'
import { blankDeclaration, secretField, type DeclarationDraft } from '../key-endpoint'
import type { ModelProvider } from '../types'
import styles from './ProviderFields.module.css'

export type KeySource = 'paste' | 'vault'

/** The key, and where it comes from. Each provider's tab passes these on as they are. */
export interface ProviderKeyDraft {
  keySource: KeySource
  onKeySource: (source: KeySource) => void
  apiKey: string
  onApiKey: (key: string) => void
  keyMissing: boolean
  secretUri: string
  onSecretUri: (uri: string) => void
  /** Azure Government gateways call it, so the key is in their vault and is never pasted. */
  government: boolean
}

/** How MOSAIC gets a named provider's key: pasted once, or already in the customer's Key Vault. */
export function ProviderKeyFields({
  label,
  missing,
  pasteHint,
  vaultHint,
  secretExample,
  draft,
}: {
  label: string
  missing: string
  pasteHint: string
  vaultHint: string
  secretExample: string
  draft: ProviderKeyDraft
}) {
  const secret = secretField(draft.government, vaultHint, secretExample)
  return (
    <>
      {!draft.government && <Field label="How MOSAIC gets the key">
        <RadioGroup
          layout="horizontal"
          value={draft.keySource}
          onChange={(_, data) => draft.onKeySource(data.value as KeySource)}
        >
          <Radio value="paste" label="Paste the API key" />
          <Radio value="vault" label="Use a key already in Key Vault" />
        </RadioGroup>
      </Field>}
      {draft.keySource === 'paste' && !draft.government ? (
        <Field
          label={label}
          required
          hint={pasteHint}
          validationMessage={draft.keyMissing ? missing : undefined}
        >
          <Input
            type="password"
            autoComplete="new-password"
            spellCheck={false}
            value={draft.apiKey}
            onChange={(_, data) => draft.onApiKey(data.value)}
          />
        </Field>
      ) : (
        <Field label="Key Vault secret URI" required hint={secret.hint}>
          <Input
            value={draft.secretUri}
            onChange={(_, data) => draft.onSecretUri(data.value)}
            placeholder={secret.placeholder}
          />
        </Field>
      )}
    </>
  )
}

/** One model ID a row. Its model name follows from the ID, so nobody types it twice. */
export function ModelIdFields({
  provider,
  company,
  example,
  models,
  nameFor,
  onChange,
}: {
  provider: ModelProvider
  company: string
  example: string
  models: DeclarationDraft[]
  nameFor: (modelId: string) => string
  onChange: (models: DeclarationDraft[]) => void
}) {
  return (
    <fieldset className={styles.models}>
      <legend>Models to serve</legend>
      <Text size={200} className={styles.muted}>
        Enter each model ID exactly as {company} writes it. You can declare more later.
      </Text>
      {models.map((model, index) => (
        <div key={model.key} className={styles.modelRow}>
          <Input
            aria-label={`Model ${index + 1} ID`}
            value={model.deploymentName}
            placeholder={example}
            spellCheck={false}
            onChange={(_, data) =>
              onChange(
                models.map((item) =>
                  item.key === model.key
                    ? { ...item, deploymentName: data.value, modelName: nameFor(data.value) }
                    : item,
                ),
              )
            }
          />
          <Button
            appearance="subtle"
            icon={<DismissRegular />}
            aria-label={`Remove model ${index + 1}`}
            title="Remove"
            onClick={() => onChange(models.filter((item) => item.key !== model.key))}
          />
        </div>
      ))}
      <div>
        <Button
          appearance="secondary"
          icon={<AddRegular />}
          onClick={() => onChange([...models, blankDeclaration(provider)])}
        >
          Add a model
        </Button>
      </div>
    </fieldset>
  )
}
