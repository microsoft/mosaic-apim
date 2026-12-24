// What the console says about a Bedrock API key: one plain sentence, what to do, and five proofs.
// Every time comes from the API, and none of it is a key. The words here keep one rule: a step is
// never described as proof of the next. "Gateway read Key Vault" never becomes "is using the key",
// because API Management doesn't say which version it holds.

export type BedrockKeyStatus =
  | 'notRead' | 'needsLook' | 'current' | 'expiryUnknown' | 'waitingForGateway' | 'gatewayElsewhere' | 'gatewayLate'
  | 'renewNow' | 'renewing' | 'retrying' | 'atRisk' | 'refused' | 'expired'

export interface BedrockKeyFacts {
  origin: 'mosaic' | 'pasted' | 'vault'
  madeAt: string | null
  storedAt: string | null
  expiresAt: string | null
  expirySource: 'awsSession' | 'keyDates' | 'vaultDate' | null
}

export interface BedrockKeyGateway {
  gatewayId: string
  gatewayName: string
  requestedAt: string | null
  requestError: string | null
  lastReadAt: string | null
  readSinceStored: boolean
  readError: string | null
  observeError: string | null
  /** What's published there names another Key Vault secret, or none. */
  otherSecret: boolean
  /** What's published there still named one older version after another read, so no refresh brings a new key. */
  fixedVersion: boolean
  /** It needed attention when MOSAIC last saw its settings, too long ago to say that it still does. */
  needsLook: boolean
  /** While it owes a read: when its own refresh should have come, and when its old key ends. */
  refreshBy: string | null
  oldKeyEnds: string | null
}

export interface BedrockKeyFailure {
  step: 'signIn' | 'make' | 'check' | 'store'
  code: string | null
  message: string
  remedy: string | null
  since: string
  lastAttemptAt: string
  attempts: number
  /** Null when MOSAIC won't try again on its own. */
  nextAttemptAt: string | null
}

export interface BedrockKey {
  endpointId: string
  /**
   * When the endpoint was registered. One that's removed and registered again has the same ID.
   * Missing in an answer from the API release before this one.
   */
  registeredAt?: string
  /** When the key's record was made. Null until the first save. */
  recordedSince: string | null
  /** Which save of that record this shows. It only goes up. */
  revision: number
  /** Goes up with each other key in that record. Two keys can be stored in the same second. */
  keySerial: number
  status: BedrockKeyStatus
  /** The API's clock when it answered, which every "in 3 h" here is counted from. */
  checkedAt: string
  renewal: 'on' | 'off' | 'government' | 'ownSecret'
  roleArn: string | null
  /** Changes each time renewal is turned on. Null while it's off. */
  renewalId?: string | null
  key: BedrockKeyFacts | null
  renewAt: string | null
  safeUntil: string | null
  gateways: BedrockKeyGateway[]
  keyCheck: 'available' | 'host' | 'noModel' | 'government'
  check: { answer: 'accepted' | 'refused' | 'noAnswer'; checkedAt: string; statusCode: number | null } | null
  failure: BedrockKeyFailure | null
  observeError: string | null
}

/** The key after someone asked for a new one, and what came of that. */
export interface RenewedBedrockKey extends BedrockKey {
  outcome: 'stored' | 'failed' | 'overtaken'
}

export interface AwsRoleSetup {
  issuer: string
  audience: string
  subject: string
  trustPolicy: string
  permissionsPolicy: string
}

export type ProofStatus = 'done' | 'waiting' | 'failed' | 'unknown' | 'notYet'
export interface Proof { label: string; status: ProofStatus; detail: string }

export type KeyTone = 'success' | 'informative' | 'warning' | 'danger'
export type KeyAction = 'replace' | 'renew' | 'refresh' | 'check'

export interface KeyDescription {
  badge: string
  tone: KeyTone
  headline: string
  detail: string
  alert: { title: string; body: string; steps: string[] } | null
  proofs: Proof[]
  /** What can be done, the most useful first. */
  actions: { action: KeyAction; label: string }[]
}

const BADGES: Record<BedrockKeyStatus, [string, KeyTone]> = {
  notRead: ['Not read yet', 'informative'],
  needsLook: ['Needs a look', 'warning'],
  current: ['Current', 'success'],
  expiryUnknown: ['Expiry not known', 'informative'],
  waitingForGateway: ['Waiting for the gateway', 'informative'],
  gatewayElsewhere: ['Apply again', 'warning'],
  gatewayLate: ['Gateway is late', 'danger'],
  renewNow: ['Renew now', 'warning'],
  renewing: ['Renewing', 'informative'],
  retrying: ['Trying again', 'warning'],
  atRisk: ['At risk', 'danger'],
  refused: ['Refused by AWS', 'danger'],
  expired: ['Expired', 'danger'],
}

export function keyBadge(status: BedrockKeyStatus): { label: string; tone: KeyTone } {
  const [label, tone] = BADGES[status]
  return { label, tone }
}

/** A time beside the day it's on, such as "20:40 today", counted from the API's own clock. */
export function keyTime(value: string, now: string): string {
  const when = new Date(value)
  const time = when.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  const midnight = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
  const days = Math.round((midnight(when) - midnight(new Date(now))) / 86_400_000)
  if (days === 0) return `${time} today`
  if (days === 1) return `${time} tomorrow`
  if (days === -1) return `${time} yesterday`
  return `${time} on ${when.toLocaleDateString()}`
}

function timeLeft(until: string, now: string): string {
  const minutes = Math.max(0, Math.floor((new Date(until).getTime() - new Date(now).getTime()) / 60_000))
  const days = Math.floor(minutes / 1440)
  if (days > 1) return `${days} days`
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')} min`
}

function names(gateways: BedrockKeyGateway[]): string {
  const found = gateways.map((gateway) => gateway.gatewayName)
  if (found.length < 2) return found[0] ?? 'The gateway'
  return `${found.slice(0, -1).join(', ')} and ${found[found.length - 1]}`
}

/** Several gateways share one row, so the row shows the one furthest from done. */
const WORST: ProofStatus[] = ['failed', 'waiting', 'unknown', 'notYet', 'done']

function combined(label: string, rows: { status: ProofStatus; detail: string }[]): Proof {
  const status = WORST.find((candidate) => rows.some((row) => row.status === candidate)) ?? 'unknown'
  return { label, status, detail: rows.map((row) => row.detail).join(' ') }
}

function proofs(view: BedrockKey): Proof[] {
  const { key, failure, checkedAt: now, gateways } = view
  const at = (value: string | null) => (value ? keyTime(value, now) : 'an unknown time')
  const failed = failure
    ? `${failure.message.replace(/\.$/, '')}${failure.code ? ` (${failure.code})` : ''}. Last tried at ${at(failure.lastAttemptAt)}.`
    : ''
  const made = 'Key made'
  const stored = 'Stored in Key Vault'
  const asked = 'Gateway asked to read it'
  const read = 'Gateway read Key Vault'
  const accepted = 'AWS accepted the key'
  if (!key) {
    const detail = view.observeError ?? 'Not known yet.'
    return [made, stored, asked, read, accepted].map((label) => ({ label, status: 'unknown', detail }))
  }

  const until = key.expiresAt ? at(key.expiresAt) : null
  const rows: Proof[] = []
  if (failure && failure.step !== 'store') rows.push({ label: made, status: 'failed', detail: failed })
  else if (key.origin === 'mosaic') {
    rows.push({ label: made, status: 'done', detail: `${at(key.madeAt)}, by MOSAIC. AWS says it lasts until ${until}.` })
  } else {
    rows.push({
      label: made,
      status: 'unknown',
      detail: `Outside MOSAIC. ${
        !until ? "The key doesn't say when it ends."
          : key.expirySource === 'vaultDate' ? 'The expiry comes from the date set on the Key Vault secret.'
            : `The key's own dates say it lasts until ${until}. It stops sooner if the AWS session that made it ends.`
      }`,
    })
  }

  if (failure?.step === 'store') rows.push({ label: stored, status: 'failed', detail: failed })
  else if (failure) {
    rows.push({ label: stored, status: 'notYet', detail: `Nothing new to store. The key from ${at(key.storedAt)} is still the newest.` })
  } else {
    const how = key.origin === 'pasted' ? ', pasted in MOSAIC' : key.origin === 'vault' ? ', outside MOSAIC' : ''
    rows.push({ label: stored, status: 'done', detail: `${at(key.storedAt)}${how}.` })
  }

  if (gateways.length === 0) {
    const detail = 'No published model uses this key yet.'
    rows.push({ label: asked, status: 'notYet', detail }, { label: read, status: 'notYet', detail })
  } else {
    rows.push(combined(asked, gateways.map((gateway) =>
      gateway.otherSecret
        ? { status: 'notYet', detail: `${gateway.gatewayName} wasn't asked, because it doesn't read this endpoint's Key Vault secret.` }
      : gateway.fixedVersion
        ? { status: 'notYet', detail: `Asking ${gateway.gatewayName} doesn't help, because what's published there names one older version.` }
      : gateway.requestError ? { status: 'failed', detail: `${gateway.gatewayName}: ${gateway.requestError}` }
        : gateway.requestedAt ? { status: 'done', detail: `${gateway.gatewayName}, ${at(gateway.requestedAt)}.` }
          : gateway.readSinceStored ? { status: 'done', detail: `${gateway.gatewayName} read it without being asked.` }
            : { status: 'notYet', detail: `${gateway.gatewayName} hasn't been asked yet.` })))
    rows.push(combined(read, gateways.map((gateway) =>
      gateway.otherSecret
        ? { status: 'failed', detail: `${gateway.gatewayName} doesn't read this endpoint's Key Vault secret. Apply what's published there again.` }
      : gateway.fixedVersion
        ? { status: 'failed', detail: `What's published on ${gateway.gatewayName} still names one older version of the secret after another read. Apply it again.` }
      : gateway.readError
        ? { status: 'failed', detail: `${gateway.gatewayName} couldn't read Key Vault (${gateway.readError}).` }
        : gateway.readSinceStored
          ? { status: 'done', detail: `${gateway.gatewayName}, ${at(gateway.lastReadAt)}. This is after the key was stored.` }
          : gateway.observeError
            ? { status: 'unknown', detail: `${gateway.gatewayName}: ${gateway.observeError}` }
          : gateway.needsLook
            ? { status: 'unknown', detail: `MOSAIC hasn't seen ${gateway.gatewayName}'s settings lately.` }
          : !key.storedAt
            ? { status: 'unknown', detail: `MOSAIC doesn't know when this key was stored, so it can't tell whether ${gateway.gatewayName} read it since.` }
            : {
                status: 'waiting',
                detail: `${gateway.gatewayName} ${gateway.lastReadAt ? `last read it at ${at(gateway.lastReadAt)}. MOSAIC is waiting for a read after this key was stored` : "hasn't read it yet"}. ` +
                  `Its own refresh comes by ${at(gateway.refreshBy)}.`,
              })))
  }

  const check = view.check
  if (check?.answer === 'accepted') {
    rows.push({ label: accepted, status: 'done', detail: `${at(check.checkedAt)}. This shows that AWS takes the key, not that the gateway is sending it.` })
  } else if (check?.answer === 'refused') {
    rows.push({ label: accepted, status: 'failed', detail: `AWS refused it at ${at(check.checkedAt)}${check.statusCode ? ` (HTTP ${check.statusCode})` : ''}.` })
  } else {
    rows.push({
      label: accepted,
      status: 'unknown',
      detail: check ? `AWS gave no answer about the key at ${at(check.checkedAt)}.`
        : view.keyCheck === 'available' ? 'Not checked. Check key asks AWS once, without running a model.'
          : view.keyCheck === 'noModel' ? 'Not checked. Declare a model first, because the check names one.'
            : view.keyCheck === 'government' ? "MOSAIC never reads this key, so it can't ask AWS. A governed call is what shows it."
              : "MOSAIC can't check a key on this host without running a model. A governed call is what shows it.",
    })
  }
  return rows
}

/** Everything the key's card says. */
export function describeKey(view: BedrockKey): KeyDescription {
  const { status, key, failure, checkedAt: now, renewal } = view
  const at = (value: string | null | undefined) => (value ? keyTime(value, now) : 'an unknown time')
  const byHand = renewal === 'government' || renewal === 'ownSecret'
  const stops = `stops working ${key?.expirySource === 'keyDates' ? 'by' : 'at'} ${at(key?.expiresAt)}`
  const left = key?.expiresAt ? timeLeft(key.expiresAt, now) : ''
  const storeOne = byHand ? 'Store a new key in your Key Vault' : 'Paste a new key'
  const tries = failure
    ? `${failure.attempts} ${failure.attempts === 1 ? 'try' : 'tries'} since ${at(failure.since)}. ${failure.nextAttemptAt ? `The next is at ${at(failure.nextAttemptAt)}.` : "MOSAIC doesn't try again on its own."}`
    : ''
  const owing = view.gateways.filter((gateway) => !gateway.readSinceStored)
  const unseen = owing.filter((gateway) => gateway.needsLook)
  const late = owing.filter((gateway) => !gateway.needsLook)
  const asking = late.some((gateway) => gateway.requestedAt) ? 'Ask the gateway again' : 'Ask the gateway to read it'
  const soonest = (values: (string | null)[]) => values.filter((value) => value !== null).sort()[0] ?? null
  // The key a late gateway last read, which can be older than the one before this.
  const oldEnds = soonest(late.map((gateway) => gateway.oldKeyEnds))
  const before = oldEnds
    ? new Date(oldEnds) > new Date(now)
      ? ` The last key it read ends at ${at(oldEnds)}.`
      : ' The last key it read has stopped working, so calls through this gateway fail until it reads this one.'
    : ''
  const recover = [
    ...(failure?.remedy ? [failure.remedy] : []),
    byHand ? `${storeOne}, then choose Look for a new version.`
      : renewal === 'on' ? 'Or paste a key you made yourself with Replace API key.' : `${storeOne} with Replace API key.`,
  ]

  let headline = ''
  let detail = ''
  let alert: KeyDescription['alert'] = null
  switch (status) {
    case 'notRead':
      headline = view.observeError ? "MOSAIC couldn't see this key." : "MOSAIC hasn't looked at this key yet."
      detail = view.observeError ?? "It reads a key it doesn't renew only when someone opens this page."
      break
    case 'needsLook':
      if (unseen.length && !view.observeError) {
        headline = `MOSAIC can't tell whether ${names(unseen)} ${unseen.length > 1 ? 'have' : 'has'} read this key.`
        detail = `${unseen.length > 1 ? 'They' : 'It'} needed attention when MOSAIC last saw ${unseen.length > 1 ? 'their' : 'its'} settings. That may have changed since.`
        break
      }
      headline = view.observeError ? "MOSAIC can't see how this key is now." : "MOSAIC hasn't looked at this key lately."
      detail = 'It needed attention when MOSAIC last saw it. Someone may have dealt with that since.'
      break
    case 'current':
      headline = `This key ${key?.expirySource === 'keyDates' ? 'lasts at most until' : 'works until'} ${at(key?.expiresAt)} (${left}).`
      detail = renewal === 'on'
        ? `MOSAIC makes the next one at ${at(view.renewAt)}, when 6 h 05 min are left.`
        : `Nobody renews it automatically. ${storeOne} between ${at(view.renewAt)} and ${at(view.safeUntil)}.`
      break
    case 'expiryUnknown':
      headline = "MOSAIC can't tell when this key stops working."
      detail = renewal === 'on'
        ? "Automatic renewal doesn't replace a key like this on its own. Choose Make a new key to go back to keys MOSAIC renews."
        : byHand ? 'Set an expiry date on the Key Vault secret, and MOSAIC shows it here.'
          : "AWS's long-term keys don't carry a date. AWS recommends short-term keys for production."
      break
    case 'waitingForGateway':
      headline = `A new key is stored. ${names(late)} ${late.length > 1 ? "haven't" : "hasn't"} read Key Vault since.`
      detail = `API Management's own refresh comes by ${at(soonest(late.map((gateway) => gateway.refreshBy)))}.${before}`
      break
    case 'gatewayElsewhere': {
      const elsewhere = view.gateways.filter((gateway) => gateway.otherSecret)
      const fixed = view.gateways.filter((gateway) => gateway.fixedVersion)
      headline = elsewhere.length
        ? `${names(elsewhere)} ${elsewhere.length > 1 ? "don't" : "doesn't"} read this endpoint's Key Vault secret.`
        : `${names(fixed)} ${fixed.length > 1 ? 'read' : 'reads'} only an older version of this key.`
      detail = [
        elsewhere.length ? "What's published there names another secret, or none." : '',
        fixed.length ? `For ${names(fixed)}, what's published names one fixed version, so a new key never reaches it.` : '',
      ].filter(Boolean).join(' ')
      alert = {
        title: 'This key is not used until you apply again',
        body: "Until then, this key can't reach that gateway.",
        steps: ['Open each published model or pool that uses this endpoint, review it and apply it.', 'Then choose Look again.'],
      }
      break
    }
    case 'gatewayLate':
      headline = `${names(late)} should have read the new key by now.`
      detail = `The key was stored at ${at(key?.storedAt)}.${before}`
      alert = {
        title: 'Calls through this gateway may be using the old key',
        body: 'Nothing is unpublished and no access is removed.',
        steps: [
          "Check that the gateway's managed identity still has Key Vault Secrets User on the vault, and that the vault's firewall lets API Management in.",
          `Then choose ${asking}.`,
          "If it still doesn't read the key, apply what's published there again.",
        ],
      }
      break
    case 'renewNow':
      headline = `This key ${stops} (${left}).`
      detail = `Nobody renews it automatically. ${storeOne} before ${at(view.safeUntil)} so the gateway picks it up in time.`
      break
    case 'renewing':
      headline = 'MOSAIC is about to make the next key.'
      detail = `This one works until ${at(key?.expiresAt)}.`
      break
    case 'retrying':
      headline = `No new key is in place yet. This one works until ${at(key?.expiresAt)}.`
      detail = tries
      if (failure) alert = { title: failure.message, body: `There is no risk to calls until ${at(view.safeUntil)}.`, steps: recover }
      break
    case 'atRisk':
      headline = failure ? `No new key is in place yet. This one ${stops}.` : `This key ${stops} (${left}).`
      detail = tries
      alert = {
        title: `Calls to AWS will fail after ${at(key?.expiresAt)} unless a new key is stored`,
        body: `It is past ${at(view.safeUntil)}, so the gateway's own four-hour refresh may not pick a new key up in time. ` +
          (byHand ? 'Look for a new version also asks the gateway to read Key Vault. ' : 'MOSAIC asks the gateway to read Key Vault as soon as a key is stored. ') +
          'Nothing is unpublished and no access is removed.',
        steps: recover,
      }
      break
    case 'refused':
      headline = 'AWS refused this key.'
      detail = `Checked at ${at(view.check?.checkedAt)}.`
      alert = {
        title: 'Calls to AWS probably fail with this key',
        body: 'It may be wrong, turned off or not allowed to use this model. Nothing is unpublished and no access is removed.',
        steps: renewal === 'on' ? ['Choose Make a new key.', ...recover] : recover,
      }
      break
    case 'expired':
      headline = `This key stopped working at ${at(key?.expiresAt)}.`
      detail = tries
      alert = {
        title: 'Calls to AWS fail until a new key is stored',
        body: 'Nothing is unpublished and no access is removed, so calls work again once the gateway reads a new key.',
        steps: recover,
      }
  }
  // Someone asked for a new key and none is in place. The key in use isn't at risk because of that.
  if (failure && !alert) alert = { title: failure.message, body: `${tries} The key in use stays until another one is stored.`, steps: recover }
  if (view.observeError && key) detail = `${detail} ${view.observeError} This is what MOSAIC last saw.`.trim()

  const lookAgain = status === 'gatewayElsewhere' || (status === 'needsLook' && unseen.length > 0)
  const waiting = lookAgain || status === 'waitingForGateway' || status === 'gatewayLate'
  const replace = { action: 'replace', label: 'Replace API key' } as const
  const check = { action: 'check', label: 'Check key' } as const
  const refresh = {
    action: 'refresh',
    label: lookAgain ? 'Look again' : !waiting ? 'Look for a new version'
      : asking,
  } as const
  const renew = { action: 'renew', label: failure ? 'Try again now' : 'Make a new key' } as const
  const urgent = ['renewNow', 'atRisk', 'expired', 'refused', 'expiryUnknown'].includes(status)
  const canCheck = view.keyCheck === 'available' && key !== null
  const actions: KeyDescription['actions'] = byHand
    ? [refresh, ...(canCheck ? [check] : [])]
    : waiting ? [refresh, replace]
      : renewal === 'on' && (failure || urgent) ? [renew, replace]
        : urgent || !canCheck ? [replace, ...(canCheck ? [check] : [])]
          : [check, replace]

  const { label: badge, tone } = keyBadge(status)
  return { badge, tone, headline, detail, alert, proofs: proofs(view), actions }
}
