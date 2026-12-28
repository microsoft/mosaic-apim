import {
  Button, Field, Input, MessageBar, MessageBarBody, MessageBarTitle, Text,
} from '@fluentui/react-components'
import { useState } from 'react'
import { currentTicks, gatewaysIn } from '../covered-gateways'
import {
  openAiSignInProblems, serviceAccountProblem, sharedServiceAccounts, type OpenAiSignInDraft,
} from '../openai'
import type { AzureCloud, CoveredGateway, Gateway, ModelEndpoint, OpenAiCoveredGateway } from '../types'
import {
  CoveredGateways, SignInSection, useGateways, useSaveTicks, type CoveredGatewaysWords,
} from './CoveredGateways'
import styles from './ProviderFields.module.css'

const NO_KEY_NOTE =
  'No key is stored. The gateway shows OpenAI its own Azure identity and gets a token that lasts ' +
  'an hour at most.'
const WORDS: CoveredGatewaysWords = {
  legend: 'Gateways with a mapping at OpenAI',
  explanation:
    'Tick each gateway whose object ID has a mapping at OpenAI, and give the service account that ' +
    'mapping names. The review refuses any other. MOSAIC can’t read the mapping, so if the mapping ' +
    'itself is wrong, the first call fails with a 502 error.',
  identityChanged:
    'Its identity changed after it was ticked. Put this new object ID in its mapping at OpenAI, then tick it again.',
}
const list = new Intl.ListFormat('en', { type: 'conjunction' })

/** A new tick keeps the account an older one had, which a gateway's new identity doesn't change. */
const withAccount = (tick: CoveredGateway, before: OpenAiCoveredGateway | undefined) =>
  ({ ...tick, serviceAccountId: before?.serviceAccountId ?? '' })

function ServiceAccountField({ gateway, tick, checked, disabled, onChange }: {
  gateway: Gateway
  tick: OpenAiCoveredGateway
  checked: boolean
  disabled?: boolean
  onChange: (tick: OpenAiCoveredGateway) => void
}) {
  return (
    <Field label={`Service account ID for ${gateway.name}`} required className={styles.serviceAccountField}
      validationMessage={checked ? serviceAccountProblem(tick.serviceAccountId) : undefined}>
      <Input value={tick.serviceAccountId} spellCheck={false} placeholder="svc_acct_…" disabled={disabled}
        onChange={(_, data) => onChange({ ...tick, serviceAccountId: data.value })} />
    </Field>
  )
}

/** Said, and stops nothing: OpenAI's guide suggests this can't work, and doesn't say so outright. */
function SharedAccounts({ ticked, azureCloud }: { ticked: OpenAiCoveredGateway[]; azureCloud: AzureCloud }) {
  const choices = gatewaysIn(useGateways().data ?? [], azureCloud)
  return sharedServiceAccounts(currentTicks(ticked, choices)).map((shared) => (
    <MessageBar key={shared[0].serviceAccountId.trim()} intent="warning" layout="multiline">
      <MessageBarBody>
        <MessageBarTitle>
          {list.format(choices.filter((gateway) => shared.some((item) => item.gatewayId === gateway.id))
            .map((gateway) => gateway.name))} have the same service account
        </MessageBarTitle>
        OpenAI’s guide suggests a service account can have only one mapping under a provider, so
        check that each of them can sign in.
      </MessageBarBody>
    </MessageBar>
  ))
}

/** What a sign-in without a key needs, and which gateways have a mapping at OpenAI. */
export function OpenAiSignInFields({ draft, azureCloud, checked, onChange }: {
  draft: OpenAiSignInDraft
  /** The cloud of the gateways that will call the endpoint, which the form asks first. */
  azureCloud: AzureCloud
  /** Whether the form was submitted, so what's missing or wrong is pointed out. */
  checked: boolean
  onChange: (draft: OpenAiSignInDraft) => void
}) {
  const problems = checked ? openAiSignInProblems(draft) : {}
  return (
    <>
      <Text size={200} className={styles.muted}>{NO_KEY_NOTE}</Text>
      <div className={styles.signInFields}>
        <Field label="OpenAI identity provider ID" required
          hint="On the Workload Identity Provider page of OpenAI’s organization settings, under Security."
          validationMessage={problems.identityProviderId}>
          <Input value={draft.identityProviderId} spellCheck={false} placeholder="wip_…"
            onChange={(_, data) => onChange({ ...draft, identityProviderId: data.value })} />
        </Field>
        <Field label="Microsoft Entra application ID URI" required
          hint="What the gateway asks Microsoft Entra for a token for. Your provider at OpenAI must allow the same application."
          validationMessage={problems.entraAudience}>
          <Input value={draft.entraAudience} spellCheck={false}
            placeholder="api://00000000-0000-0000-0000-000000000000"
            onChange={(_, data) => onChange({ ...draft, entraAudience: data.value })} />
        </Field>
      </div>
      <CoveredGateways words={WORDS} ticked={draft.gateways} azureCloud={azureCloud} toTick={withAccount}
        rowContent={(gateway, tick, change) => (
          <div className={styles.serviceAccount}>
            <ServiceAccountField gateway={gateway} tick={tick} checked={checked} onChange={change} />
          </div>
        )}
        onChange={(ticked) => onChange({ ...draft, gateways: ticked })} />
      <SharedAccounts ticked={draft.gateways} azureCloud={azureCloud} />
    </>
  )
}

/**
 * How a registered endpoint signs in without a key. The gateways can change: unticking one is saved
 * at once, and ticking one is saved with its service account. The rest can't change.
 */
export function OpenAiSignInSection({ endpoint }: { endpoint: ModelEndpoint }) {
  const federation = endpoint.openAi?.federation
  const azureCloud = endpoint.azureCloud ?? 'commercial'
  const gateways = useGateways()
  const save = useSaveTicks<OpenAiCoveredGateway>(endpoint, (ticked) => ({ openAi: { gateways: ticked } }))
  // Ticked here, and not saved until their service account is given.
  const [unsaved, setUnsaved] = useState<OpenAiCoveredGateway[]>([])
  const [checked, setChecked] = useState<string[]>([])
  if (!federation) return null

  const isUnsaved = (item: CoveredGateway) => unsaved.some((other) => other.gatewayId === item.gatewayId)
  const saved = save.isPending ? save.variables : federation.gateways
  const ticked = [...unsaved, ...saved.filter((item) => !isUnsaved(item))]
  const held = currentTicks(saved, gatewaysIn(gateways.data ?? [], azureCloud))
    .filter((item) => !isUnsaved(item))

  function change(next: OpenAiCoveredGateway[]) {
    setUnsaved(next.filter((item) => !saved.includes(item)))
    setChecked((ids) => ids.filter((id) => next.some((item) => item.gatewayId === id)))
    const kept = held.filter((item) => next.includes(item))
    if (kept.length < held.length) save.mutate(kept)
  }

  function saveTick(tick: OpenAiCoveredGateway) {
    if (serviceAccountProblem(tick.serviceAccountId)) {
      setChecked((ids) => [...ids, tick.gatewayId])
      return
    }
    save.mutate([...held, { ...tick, serviceAccountId: tick.serviceAccountId.trim() }], {
      onSuccess: () => setUnsaved((items) => items.filter((item) => item.gatewayId !== tick.gatewayId)),
    })
  }

  return (
    <SignInSection company="OpenAI" note={NO_KEY_NOTE} saveError={save.error}
      settings={[
        ['OpenAI identity provider ID', federation.identityProviderId],
        ['Microsoft Entra application ID URI', federation.entraAudience],
      ]}
      toChange="Register the endpoint again with the new ones. To give a gateway another service account, untick it and tick it again, then review and apply its models again.">
      <CoveredGateways words={WORDS} ticked={ticked} azureCloud={azureCloud} disabled={save.isPending}
        toTick={withAccount}
        rowContent={(gateway, tick, changeTick) => isUnsaved(tick) ? (
          <form className={styles.serviceAccount} noValidate
            onSubmit={(event) => { event.preventDefault(); if (!save.isPending) saveTick(tick) }}>
            <ServiceAccountField gateway={gateway} tick={tick} checked={checked.includes(gateway.id)}
              disabled={save.isPending} onChange={changeTick} />
            <Button type="submit" disabledFocusable={save.isPending} aria-label={`Save ${gateway.name}`}>
              Save
            </Button>
          </form>
        ) : (
          <Text size={200} className={styles.serviceAccount}>Service account ID: {tick.serviceAccountId}</Text>
        )}
        onChange={change} />
      <SharedAccounts ticked={ticked} azureCloud={azureCloud} />
    </SignInSection>
  )
}
