import {
  Field,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Select,
} from '@fluentui/react-components'
import {
  OPENAI_REGIONS,
  openAiRegion,
  regionLabel,
  regionNotice,
  type OpenAiDraft,
} from '../openai'
import { ProviderLeavesGovernmentNotice } from './GatewayChoice'
import { ModelIdFields, ProviderKeyFields, type ProviderKeyDraft } from './ProviderFields'
import styles from './ProviderFields.module.css'

/** What the OpenAI API tab asks for, above the name and environment every tab shares. */
export function OpenAiEndpointFields({
  draft,
  onChange,
  ...key
}: {
  draft: OpenAiDraft
  onChange: (draft: OpenAiDraft) => void
} & ProviderKeyDraft) {
  const region = openAiRegion(draft.host)
  return (
    <>
      {key.government ? <ProviderLeavesGovernmentNotice provider="openAi" /> : (
        <MessageBar intent="warning" layout="multiline">
          <MessageBarBody>
            <MessageBarTitle>Requests leave Azure</MessageBarTitle>
            Prompts and responses for these models go to OpenAI, which processes them.
          </MessageBarBody>
        </MessageBar>
      )}
      <Field label="OpenAI region" hint={regionNotice(region)}>
        <Select
          value={draft.host}
          onChange={(event) => onChange({ ...draft, host: event.target.value })}
        >
          {OPENAI_REGIONS.map((item) => (
            <option key={item.host} value={item.host}>
              {regionLabel(item)}
            </option>
          ))}
        </Select>
      </Field>
      <ProviderKeyFields
        label="OpenAI project key"
        missing="Paste the OpenAI project key."
        pasteHint="A project's API key, not an administrator key. MOSAIC stores it in Key Vault, never shows it again, and sends it to OpenAI only if you choose Check key later."
        vaultHint="The secret that holds a project's API key. MOSAIC keeps only this URI. MOSAIC and each gateway need Key Vault Secrets User on the vault."
        secretExample="https://my-vault.vault.azure.net/secrets/openai-key"
        draft={key}
      />
      <ModelIdFields
        provider="openAi"
        company="OpenAI"
        example="gpt-4.1"
        models={draft.models}
        nameFor={(modelId) => modelId}
        onChange={(models) => onChange({ ...draft, models })}
      />
      <details className={styles.technical}>
        <summary>Technical details</summary>
        <dl>
          <dt>Address</dt>
          <dd>https://{region.host}. MOSAIC accepts only OpenAI&apos;s own addresses.</dd>
          <dt>What callers use</dt>
          <dd>Chat Completions, at /v1/chat/completions on your gateway.</dd>
          <dt>How the gateway signs in</dt>
          <dd>With the key, read from Key Vault. Any key a caller sends is removed first.</dd>
          <dt>Streamed calls</dt>
          <dd>
            The gateway asks OpenAI for token counts, so a stream ends with one more chunk that has
            no choices.
          </dd>
        </dl>
      </details>
    </>
  )
}
