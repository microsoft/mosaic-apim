import { Checkbox, Field, Radio, RadioGroup, Text, Title3 } from '@fluentui/react-components'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useId, type ReactNode } from 'react'
import { useMosaicApi, type MosaicApi } from '../api'
import { cannotSignIn, currentTicks, gatewaysIn, signInIdentity } from '../covered-gateways'
import type { AzureCloud, CoveredGateway, Gateway, ModelEndpoint } from '../types'
import { ErrorState, Loading } from './AsyncState'
import { CopyButton } from './CopyButton'
import styles from './ProviderFields.module.css'

/** What one provider's list of gateways is called, and what a tick in it means. */
export interface CoveredGatewaysWords {
  legend: string
  explanation: string
  /** What to do about a ticked gateway whose object ID is a new one. */
  identityChanged: string
}

export function useGateways() {
  const api = useMosaicApi()
  return useQuery({ queryKey: ['gateways'], queryFn: () => api.listGateways() })
}

/** How the gateway signs in to a provider, which decides what the rest of the tab asks. */
export function SignInChoice({ company, keyLabel, keyless, onChange }: {
  company: string
  keyLabel: string
  keyless: boolean
  onChange: (keyless: boolean) => void
}) {
  return (
    <Field label={`How the gateway signs in to ${company}`}>
      <RadioGroup
        value={keyless ? 'keyless' : 'key'}
        onChange={(_, data) => onChange(data.value === 'keyless')}
      >
        <Radio value="key" label={keyLabel} />
        <Radio value="keyless" label="Without a key, using the gateway’s Azure identity" />
      </RadioGroup>
    </Field>
  )
}

/**
 * Which gateways the administrator says their record at the provider covers. MOSAIC can't read that
 * record, so each gateway is shown with the object ID to put in it, and the review refuses any that
 * isn't ticked.
 */
export function CoveredGateways<Tick extends CoveredGateway>({
  words, ticked, azureCloud, disabled, toTick, rowContent, onChange,
}: {
  words: CoveredGatewaysWords
  ticked: Tick[]
  azureCloud: AzureCloud
  disabled?: boolean
  /** What to keep for a gateway that was just ticked, given an older tick of it, if there is one. */
  toTick: (tick: CoveredGateway, before: Tick | undefined) => Tick
  /** What else a ticked gateway's row holds. */
  rowContent?: (gateway: Gateway, tick: Tick, change: (tick: Tick) => void) => ReactNode
  onChange: (ticked: Tick[]) => void
}) {
  const id = useId()
  const gateways = useGateways()
  const choices = gatewaysIn(gateways.data ?? [], azureCloud)
  // Only ticks that still hold are kept, so changing one never saves another's old object ID.
  const current = currentTicks(ticked, choices)

  function hint(gateway: Gateway, before: Tick | undefined): string | null {
    const objectId = signInIdentity(gateway)
    if (!objectId) return cannotSignIn(gateway)
    return before && before.objectId.toLowerCase() !== objectId.toLowerCase()
      ? words.identityChanged
      : null
  }

  return (
    <fieldset className={styles.models}>
      <legend>{words.legend}</legend>
      <Text size={200} className={styles.muted}>{words.explanation}</Text>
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
          const objectId = signInIdentity(gateway)
          const before = ticked.find((item) => item.gatewayId === gateway.id)
          const note = hint(gateway, before)
          const described = `${id}-${gateway.id}`
          const tick = current.find((item) => item.gatewayId === gateway.id)
          return (
            <div key={gateway.id} className={styles.gatewayRow}>
              <Checkbox label={gateway.name} aria-describedby={described}
                disabled={disabled || !objectId}
                checked={tick !== undefined}
                onChange={(_, data) => onChange([
                  ...current.filter((item) => item.gatewayId !== gateway.id),
                  ...(data.checked === true && objectId
                    ? [toTick({ gatewayId: gateway.id, objectId }, before)] : []),
                ])} />
              <div id={described} className={styles.gatewayIdentity}>
                {objectId && <Text size={200} className={styles.objectId}>{objectId}</Text>}
                {note && <Text size={200}>{note}</Text>}
              </div>
              {objectId && <CopyButton value={objectId} label={`object ID of ${gateway.name}`} />}
              {tick && rowContent?.(gateway, tick, (changed) =>
                onChange(current.map((item) => item === tick ? changed : item)))}
            </div>
          )
        })}
      </div>
    </fieldset>
  )
}

/** Saves a registered endpoint's whole list of ticked gateways. */
export function useSaveTicks<Tick extends CoveredGateway>(
  endpoint: ModelEndpoint,
  toUpdate: (gateways: Tick[]) => Parameters<MosaicApi['updateModelEndpoint']>[1],
) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (gateways: Tick[]) => api.updateModelEndpoint(endpoint.id, toUpdate(gateways)),
    onSuccess: async (saved) => {
      queryClient.setQueryData<ModelEndpoint[]>(['model-endpoints'], (current) =>
        current?.map((item) => (item.id === saved.id ? saved : item)))
      await queryClient.invalidateQueries({ queryKey: ['model-endpoints'] })
    },
    // A refusal can mean a gateway's identity changed, so the list shows what it is now.
    onError: () => queryClient.invalidateQueries({ queryKey: ['gateways'] }),
  })
}

/** How a registered endpoint signs in without a key, around its list of gateways. */
export function SignInSection({ company, note, saveError, settings, toChange, children }: {
  company: string
  note: string
  /** Why the last change to the list wasn't saved, or null. */
  saveError: unknown
  /** What can't change on a registered endpoint, by label. */
  settings: [label: string, value: string][]
  toChange: string
  children: ReactNode
}) {
  return (
    <section className={styles.signIn} aria-label={`Signing in to ${company}`}>
      <Title3 as="h3">Signs in without a key</Title3>
      <Text size={200} className={styles.muted}>{note}</Text>
      {children}
      <Text size={200} className={styles.muted}>
        Unticking a gateway doesn’t stop models already published on it.
      </Text>
      {saveError != null && <ErrorState title="MOSAIC didn’t save this change" error={saveError} />}
      <details className={styles.technical}>
        <summary>Sign-in settings</summary>
        <dl>
          {settings.map(([label, value]) => <Fragment key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </Fragment>)}
          <dt>To change these</dt>
          <dd>{toChange}</dd>
        </dl>
      </details>
    </section>
  )
}
