import {
  Accordion,
  AccordionHeader,
  AccordionItem,
  AccordionPanel,
  Badge,
  Button,
  Dialog,
  DialogActions,
  DialogBody,
  DialogContent,
  DialogSurface,
  DialogTitle,
  Field,
  Input,
  MessageBar,
  MessageBarBody,
  MessageBarTitle,
  Switch,
  Text,
} from '@fluentui/react-components'
import {
  CheckmarkCircleFilled,
  ClockRegular,
  ErrorCircleFilled,
  QuestionCircleRegular,
  SubtractCircleRegular,
} from '@fluentui/react-icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useMosaicApi } from '../api'
import {
  describeKey, keyBadge, type BedrockKey, type KeyAction, type ProofStatus, type RenewedBedrockKey,
} from '../bedrock-keys'
import type { ModelEndpoint } from '../types'
import { ErrorState, Loading } from './AsyncState'
import styles from './BedrockKeyCard.module.css'
import { CopyButton } from './CopyButton'
import { StoredKeyActions } from './KeyEndpoint'
import { useDialogFocusReturn } from './useDialogFocusReturn'

const BEDROCK_KEYS = ['bedrock-keys'] as const

/**
 * What makes one answer newer than another, the most telling first: the endpoint registered later,
 * then the record made later (none yet is the oldest), then the later save of it. When an answer was
 * given comes last, because one can be put together long after its record was read.
 */
function age(key: BedrockKey): (number | null)[] {
  return [
    key.registeredAt ? Date.parse(key.registeredAt) : null,
    key.recordedSince ? Date.parse(key.recordedSince) : 0,
    key.revision,
    Date.parse(key.checkedAt),
  ]
}

/**
 * Answers can arrive in another order than they were given. They're compared only by what both say:
 * the API release before this one doesn't send `registeredAt`, and can answer before or after this one.
 */
function newer(had: BedrockKey | undefined, found: BedrockKey): BedrockKey {
  if (!had) return found
  const [before, after] = [age(had), age(found)]
  for (const [index, value] of before.entries()) {
    const other = after[index]
    if (value !== null && other !== null && value !== other) return value > other ? had : found
  }
  return found
}

/** Every Bedrock key's status, as MOSAIC last saw it. Asked for only where a Bedrock endpoint is shown. */
function useBedrockKeys() {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: BEDROCK_KEYS,
    queryFn: async () => {
      const found = await api.listBedrockKeys()
      const had = queryClient.getQueryData<BedrockKey[]>(BEDROCK_KEYS)
      return found.map((item) => newer(had?.find((key) => key.endpointId === item.endpointId), item))
    },
    // MOSAIC follows a key it renews once a minute, and a gateway usually answers sooner than that.
    refetchInterval: (query) =>
      query.state.data?.some((key) => key.status === 'waitingForGateway') ? 15_000 : 60_000,
  })
}

/** The key's status in the endpoint list, or `fallback` until MOSAIC has looked at the key. */
export function BedrockKeyBadge({ endpointId, fallback }: { endpointId: string; fallback: ReactNode }) {
  const key = useBedrockKeys().data?.find((item) => item.endpointId === endpointId)
  if (!key || key.status === 'notRead') return fallback
  const { label, tone } = keyBadge(key.status)
  return <Badge appearance="tint" color={tone}>{label}</Badge>
}

function ProofIcon({ status }: { status: ProofStatus }) {
  switch (status) {
    case 'done': return <CheckmarkCircleFilled className={styles.done} role="img" aria-label="Confirmed" />
    case 'waiting': return <ClockRegular className={styles.waiting} role="img" aria-label="Waiting" />
    case 'failed': return <ErrorCircleFilled className={styles.failed} role="img" aria-label="Failed" />
    case 'notYet': return <SubtractCircleRegular className={styles.unknown} role="img" aria-label="Not yet" />
    case 'unknown': return <QuestionCircleRegular className={styles.unknown} role="img" aria-label="Not known" />
  }
}

function switchHint(view: BedrockKey): string {
  switch (view.renewal) {
    case 'on': return `MOSAIC makes a new key from AWS role ${view.roleArn?.split('/').pop() ?? 'you named'}.`
    case 'off': return 'Off. Someone pastes each new key. Turning this on needs an AWS role.'
    case 'government': return 'Not available. MOSAIC never holds a key kept in Azure Government.'
    case 'ownSecret': return "Not available. This key is in a Key Vault secret you manage, and MOSAIC doesn't write to it."
  }
}

type CardAction = Exclude<KeyAction, 'replace'> | 'turnOff'

/** What an action came to, shown and announced beside the button that started it. */
function outcome(view: BedrockKey | RenewedBedrockKey, action: CardAction): string {
  if (action === 'turnOff') return 'Automatic renewal is off. The key in use stays.'
  if (action === 'check') {
    return view.check?.answer === 'accepted' ? 'AWS accepted the key.'
      : view.check?.answer === 'refused' ? 'AWS refused the key.'
        : 'AWS gave no answer about the key. Try again in a few minutes.'
  }
  if ('outcome' in view) {
    return view.outcome === 'stored' ? 'MOSAIC made and stored a new key.'
      : view.outcome === 'failed' ? 'No new key is in place yet. What went wrong is above.'
        : 'MOSAIC stopped, because someone may have changed this key or its renewal meanwhile. Check the status above.'
  }
  if (view.observeError) return "MOSAIC couldn't see the key in Key Vault."
  const unread = view.gateways.filter((gateway) => !gateway.readSinceStored)
  if (unread.length === 0) return 'MOSAIC looked at the key. There is nothing newer to pass on.'
  if (unread.some((gateway) => gateway.otherSecret || gateway.fixedVersion)) {
    return "MOSAIC looked at the key. It can't reach a gateway until what's published there is applied again."
  }
  return unread.every((gateway) => gateway.requestedAt && !gateway.requestError)
    ? 'MOSAIC looked at the key and asked the gateway to read it. No read is confirmed yet.'
    : "MOSAIC looked at the key, but couldn't ask every gateway to read it."
}

/** Whether what the card shows now still bears out what was said about an action's answer. */
function bearsOut(now: BedrockKey, answer: BedrockKey, action: CardAction): boolean {
  // What a refresh is judged by. Not when a gateway was asked, because MOSAIC may ask again.
  const seen = (key: BedrockKey) => JSON.stringify([key.observeError, key.gateways.map((gateway) => [
    gateway.gatewayId, gateway.readSinceStored, gateway.otherSecret, gateway.fixedVersion,
    gateway.requestedAt !== null, gateway.requestError,
  ])])
  switch (action) {
    case 'turnOff': return now.renewal !== 'on'
    case 'check': return now.check?.checkedAt === answer.check?.checkedAt
    case 'refresh': return seen(now) === seen(answer)
    case 'renew': return now.failure?.since === answer.failure?.since
  }
}

/** One Bedrock endpoint's API key: when it ends, what happens next, and how MOSAIC knows. */
export function BedrockKeyCard({
  endpoint,
  onMessage,
}: {
  endpoint: ModelEndpoint
  onMessage: (message: string) => void
}) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const keys = useBedrockKeys()
  const [settingUp, setSettingUp] = useState(false)
  // Said beside the buttons: the page's own message is out of sight from here, and so may the proofs be.
  const [result, setResult] = useState<{ text: string; holds: (now: BedrockKey) => boolean } | null>(null)
  const view = keys.data?.find((item) => item.endpointId === endpoint.id)

  function show(updated: BedrockKey) {
    queryClient.setQueryData<BedrockKey[]>(BEDROCK_KEYS, (current) =>
      current?.map((item) => (item.endpointId === updated.endpointId ? newer(item, updated) : item)))
  }

  // MOSAIC reads a key it doesn't renew only when someone is here to see it. So opening this looks at
  // the key, and goes on looking while it stays open.
  const look = useQuery({
    queryKey: ['bedrock-key-look', endpoint.id],
    queryFn: async () => {
      const seen = await api.lookAtBedrockKey(endpoint.id)
      show(seen)
      return seen.checkedAt
    },
    enabled: view !== undefined,
    staleTime: 0,
    gcTime: 0,
    refetchInterval: view?.status === 'waitingForGateway' ? 60_000 : 600_000,
  })

  /**
   * Said while what the card shows still bears it out: the same key of the same endpoint, and
   * whatever else the text is about. The card may already show something newer than this answer.
   */
  function say(text: string, about: BedrockKey | undefined, stands: (now: BedrockKey) => boolean = () => true) {
    setResult({
      text,
      holds: (now) => about !== undefined && now.registeredAt === about.registeredAt && now.recordedSince === about.recordedSince
        && now.keySerial === about.keySerial && stands(now),
    })
  }

  function sayAboutCurrent(text: string) {
    say(text, queryClient.getQueryData<BedrockKey[]>(BEDROCK_KEYS)?.find((item) => item.endpointId === endpoint.id))
  }

  const act = useMutation({
    mutationFn: (action: CardAction): Promise<BedrockKey | RenewedBedrockKey> =>
      action === 'renew' ? api.renewBedrockKey(endpoint.id)
        : action === 'refresh' ? api.refreshBedrockKey(endpoint.id)
          : action === 'check' ? api.checkBedrockKey(endpoint.id)
            : api.turnOffBedrockKeyRenewal(endpoint.id),
    onMutate: () => setResult(null),
    onSuccess: (updated, action) => {
      show(updated)
      say(outcome(updated, action), updated, (now) => bearsOut(now, updated, action))
    },
    // An answer can be lost after the change was made, so the card looks instead of assuming.
    onError: () => { void queryClient.invalidateQueries({ queryKey: BEDROCK_KEYS }) },
  })

  const said = view ? describeKey(view) : null
  // Replacing a key stays possible while its status is unknown, and from one place in the tree, so
  // its dialog survives the status arriving or changing while it's open.
  const actions = said?.actions
    ?? (endpoint.keyStoredByMosaic ? [{ action: 'replace' as const, label: 'Replace API key' }] : [])

  return (
    <section className={styles.section} aria-label="API key">
      <Text weight="semibold">API key</Text>
      {view && said ? <>
        <div className={styles.row}>
          <Switch
            label="Renew automatically"
            checked={view.renewal === 'on'}
            disabled={view.renewal === 'government' || view.renewal === 'ownSecret' || act.isPending}
            onChange={(_, data) => { if (data.checked) setSettingUp(true); else act.mutate('turnOff') }}
          />
          <Badge appearance="tint" color={said.tone} size="large">{said.badge}</Badge>
        </div>
        <Text size={200} className={styles.muted}>{switchHint(view)}</Text>
        {/* Not a live region: the time left changes every minute. An action's result is announced. */}
        {look.isFetching && (view.status === 'notRead' || view.status === 'needsLook')
          ? <Loading label="Looking at the key" />
          : <div>
            <Text size={400} weight="semibold" block>{said.headline}</Text>
            <Text block>{said.detail}</Text>
          </div>}
        {look.isError && <ErrorState title="MOSAIC couldn't look at this key now. This is what it last saw." error={look.error} />}
        {said.alert && (
          <MessageBar intent={said.tone === 'danger' ? 'error' : 'warning'} layout="multiline">
            <MessageBarBody>
              <MessageBarTitle>{said.alert.title}</MessageBarTitle>
              {said.alert.body}
              <ol className={styles.steps}>
                {said.alert.steps.map((step) => <li key={step}>{step}</li>)}
              </ol>
            </MessageBarBody>
          </MessageBar>
        )}
      </> : keys.isError
        ? <ErrorState title="MOSAIC couldn't load this key's status" error={keys.error} />
        : <Loading label="Loading the key's status" />}
      <div className={styles.actions}>
        {actions.map(({ action, label }, index) => {
          const appearance = index === 0 ? 'primary' : 'secondary'
          if (action === 'replace') {
            // Beside the buttons too, in place of whatever was said about the key before.
            return <StoredKeyActions key={action} endpoint={endpoint} appearance={appearance} onReplaced={view ? sayAboutCurrent : onMessage} />
          }
          const busy = act.isPending && act.variables === action
          return (
            <Button key={action} appearance={appearance} disabledFocusable={act.isPending} aria-busy={busy}
              onClick={() => { if (!act.isPending) act.mutate(action) }}>
              {busy ? 'Working…' : label}
            </Button>
          )
        })}
      </div>
      {view && <Text role="status" size={200} block>{result?.holds(view) ? result.text : ''}</Text>}
      {act.isError && <ErrorState context="action" title="MOSAIC couldn't confirm that this worked" error={act.error} announcementKey={act.submittedAt} />}
      {/* Opened again whenever something starts to need attention. */}
      {said && <Accordion key={said.tone === 'success' ? 'fine' : 'attention'} collapsible
        defaultOpenItems={said.tone === 'success' ? [] : ['proofs']}>
        <AccordionItem value="proofs">
          <AccordionHeader>How MOSAIC knows ({said.proofs.filter((proof) => proof.status === 'done').length} of {said.proofs.length} confirmed)</AccordionHeader>
          <AccordionPanel>
            <ol className={styles.proofs}>
              {said.proofs.map((proof) => (
                <li key={proof.label} className={styles.proof}>
                  <ProofIcon status={proof.status} />
                  <div>
                    <Text weight="semibold" block>{proof.label}</Text>
                    <Text size={200} className={styles.muted} block>{proof.detail}</Text>
                  </div>
                </li>
              ))}
            </ol>
          </AccordionPanel>
        </AccordionItem>
      </Accordion>}
      {view && <TurnOnDialog endpoint={endpoint} view={view} open={settingUp}
        onClose={() => setSettingUp(false)}
        onTurnedOn={(updated) => {
          show(updated)
          say('Automatic renewal is on, and MOSAIC stored a first key.', updated, (now) => now.renewal === 'on')
        }} />}
    </section>
  )
}

/** Which AWS role to use, what MOSAIC will do with it, and what misuse of it would mean. */
function TurnOnDialog({ endpoint, view, open, onClose, onTurnedOn }: {
  endpoint: ModelEndpoint
  view: BedrockKey
  open: boolean
  onClose: () => void
  onTurnedOn: (view: BedrockKey) => void
}) {
  const api = useMosaicApi()
  const queryClient = useQueryClient()
  const surfaceRef = useRef<HTMLDivElement>(null)
  const motion = useDialogFocusReturn({ open, surfaceRef })
  const [role, setRole] = useState('')
  const [touched, setTouched] = useState(false)
  const [policiesOpen, setPoliciesOpen] = useState(false)
  const arn = role.trim()
  const account = /^arn:[a-z-]+:iam::\d{12}:role\/\S+$/.test(arn) ? arn : undefined
  const setup = useQuery({
    queryKey: ['bedrock-key-role-setup', endpoint.id, account],
    queryFn: () => api.getBedrockKeyRoleSetup(endpoint.id, account),
    enabled: open && policiesOpen,
    retry: false,
  })
  const turnOn = useMutation({
    mutationFn: (value: string) => api.turnOnBedrockKeyRenewal(endpoint.id, value),
    onSuccess: (updated) => { onTurnedOn(updated); close() },
    // The first key may have been stored, or still may be. The message says what's known, and the
    // switch behind this shows what is.
    onError: () => { void queryClient.invalidateQueries({ queryKey: BEDROCK_KEYS }) },
  })

  function close() {
    setRole('')
    setTouched(false)
    setPoliciesOpen(false)
    turnOn.reset()
    onClose()
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    setTouched(true)
    if (!turnOn.isPending && account) turnOn.mutate(account)
  }

  return (
    <Dialog open={open} surfaceMotion={motion} onOpenChange={(_, data) => { if (!data.open && !turnOn.isPending) close() }}>
      <DialogSurface ref={surfaceRef}>
        {/* The field says what's wrong itself, more plainly than the browser would. */}
        <form onSubmit={submit} noValidate>
          <DialogBody>
            <DialogTitle>Renew the key for {endpoint.name} automatically</DialogTitle>
            <DialogContent className={styles.form}>
              {turnOn.isError && <ErrorState context="action" title="MOSAIC couldn't confirm that renewal is on" error={turnOn.error} announcementKey={turnOn.submittedAt} />}
              <Field label="AWS role" required
                hint="The ARN of a role you create in AWS for this endpoint only. It needs 12-hour sessions."
                validationMessage={touched && !account ? 'Enter a role ARN, such as arn:aws:iam::111122223333:role/mosaic-bedrock-keys.' : undefined}>
                <Input value={role} spellCheck={false} onChange={(_, data) => setRole(data.value)} />
              </Field>
              <div>
                <Text weight="semibold" block>What MOSAIC will do</Text>
                <ul className={styles.steps}>
                  <li>Sign in to this role with its own Azure identity. No AWS secret is stored.</li>
                  <li>Make a new key about four times a day, and store it in MOSAIC’s Key Vault.</li>
                  <li>Ask each gateway to read Key Vault again.</li>
                  <li>{view.keyCheck === 'available'
                    ? 'Send each new key to AWS once before storing it, to count the tokens in a fixed test message. No model runs. AWS doesn’t say whether that is free on this host.'
                    : view.keyCheck === 'noModel'
                      ? 'Send each new key to AWS once before storing it, after you declare a model here. No model runs.'
                      : 'Store each key without checking it with AWS, because there is no way to on this host without running a model.'}</li>
                </ul>
              </div>
              <div>
                <Text weight="semibold" block>If MOSAIC’s identity were misused</Text>
                <Text block>
                  Someone could call the models this role allows, on your AWS bill, until you remove
                  MOSAIC from the role. Limit the role to this endpoint’s region and models.
                </Text>
              </div>
              <Accordion collapsible openItems={policiesOpen ? ['policies'] : []}
                onToggle={(_, data) => setPoliciesOpen(data.openItems.includes('policies'))}>
                <AccordionItem value="policies">
                  <AccordionHeader>Policies to paste in AWS</AccordionHeader>
                  <AccordionPanel>
                    {setup.isPending && <Loading label="Loading the policies" />}
                    {setup.isError && <ErrorState title="MOSAIC couldn't write the policies" error={setup.error} />}
                    {setup.data && <>
                      <Text block className={styles.provider} size={200}>
                        First add an identity provider in AWS IAM for {setup.data.issuer} with
                        audience {setup.data.audience}.
                      </Text>
                      <Policy title="Trust policy" value={setup.data.trustPolicy} />
                      <Policy title="Permissions policy" value={setup.data.permissionsPolicy} />
                    </>}
                  </AccordionPanel>
                </AccordionItem>
              </Accordion>
              <MessageBar intent="warning" layout="multiline">
                <MessageBarBody>
                  <MessageBarTitle>Not yet proven with a live AWS account</MessageBarTitle>
                  Try it on a non-production endpoint first. Replace API key keeps working either way.
                </MessageBarBody>
              </MessageBar>
            </DialogContent>
            <DialogActions>
              <Button appearance="secondary" onClick={close} disabled={turnOn.isPending}>Cancel</Button>
              <Button appearance="primary" type="submit" disabledFocusable={turnOn.isPending}>
                {turnOn.isPending ? 'Making a key…' : 'Turn on and make a key'}
              </Button>
            </DialogActions>
          </DialogBody>
        </form>
      </DialogSurface>
    </Dialog>
  )
}

function Policy({ title, value }: { title: string; value: string }) {
  return (
    <div className={styles.policy}>
      <Text weight="semibold">{title}</Text>
      <pre className={styles.code} tabIndex={0} aria-label={title}>{value}</pre>
      <CopyButton value={value} label={title.toLowerCase()} />
    </div>
  )
}
