import { describe, expect, it } from 'vitest'
import { describeKey, keyTime, type BedrockKey, type BedrockKeyStatus } from './bedrock-keys'
import { bedrockKey, KEY_NOW } from './test/bedrock-key-fixtures'

const at = (hours: number, minutes = 0) =>
  new Date(new Date(KEY_NOW).getTime() + (hours * 60 + minutes) * 60_000).toISOString()

/** Every word the card shows, without the structure around it. */
function text(view: BedrockKey): string {
  const { badge, headline, detail, alert, proofs, actions } = describeKey(view)
  return [
    badge, headline, detail, ...(alert ? [alert.title, alert.body, ...alert.steps] : []),
    ...proofs.flatMap((item) => [item.label, item.detail]), ...actions.map((item) => item.label),
  ].join('\n')
}
const labels = (view: BedrockKey) => describeKey(view).actions.map((action) => action.label)
const proof = (view: BedrockKey, label: string) =>
  describeKey(view).proofs.find((item) => item.label === label)

const failure = {
  step: 'signIn' as const, code: 'AccessDenied',
  message: "AWS refused MOSAIC's sign-in to role mosaic-bedrock-keys.",
  remedy: 'Check that the role exists.', since: at(-2), lastAttemptAt: at(0), attempts: 11,
  nextAttemptAt: at(0, 15),
}

describe('keyTime', () => {
  it('names the day beside the time', () => {
    const noon = new Date(2026, 11, 22, 12).toISOString()
    const on = (day: number) => keyTime(new Date(2026, 11, day, 9, 5).toISOString(), noon)
    expect(on(22)).toMatch(/ today$/)
    expect(on(23)).toMatch(/ tomorrow$/)
    expect(on(21)).toMatch(/ yesterday$/)
    expect(on(28)).toMatch(/ on /)
  })
})

describe('describeKey', () => {
  it('leads with when a healthy key ends and when MOSAIC makes the next', () => {
    const said = describeKey(bedrockKey())
    expect(said).toMatchObject({ badge: 'Current', tone: 'success', alert: null })
    expect(said.headline).toMatch(/^This key works until .* \(9 h 00 min\)\.$/)
    expect(said.detail).toMatch(/^MOSAIC makes the next one at .*, when 6 h 05 min are left\.$/)
    expect(said.proofs.map((item) => item.status)).toEqual(['done', 'done', 'done', 'done', 'done'])
  })

  it('never says a gateway is using, holding or sending the new key', () => {
    const statuses: BedrockKeyStatus[] = [
      'notRead', 'needsLook', 'current', 'expiryUnknown', 'waitingForGateway', 'gatewayElsewhere', 'gatewayLate', 'renewNow',
      'renewing',
      'retrying', 'atRisk', 'refused', 'expired',
    ]
    for (const status of statuses) {
      for (const renewal of ['on', 'off', 'government', 'ownSecret'] as const) {
        for (const failed of [null, failure]) {
          const said = text(bedrockKey({ status, renewal, failure: failed }))
          expect(said).not.toMatch(/gateway (is using|holds|has) (it|the (new )?key)/i)
          expect(said).not.toMatch(/undefined|null|NaN|Invalid Date/)
        }
      }
    }
  })

  it("keeps AWS's answer apart from the gateway's while the gateway is waited for", () => {
    const view = bedrockKey({
      status: 'waitingForGateway',
      gateways: [{
        ...bedrockKey().gateways[0], readSinceStored: false, lastReadAt: at(-6), refreshBy: at(3), oldKeyEnds: at(4),
      }],
    })
    expect(describeKey(view).headline).toBe(
      "A new key is stored. Contoso AI Gateway hasn't read Key Vault since.",
    )
    expect(describeKey(view).detail).toMatch(/The last key it read ends at/)
    expect(proof(view, 'Gateway read Key Vault')?.status).toBe('waiting')
    expect(proof(view, 'AWS accepted the key')).toMatchObject({
      status: 'done', detail: expect.stringMatching(/not that the gateway is sending it/),
    })
    expect(labels(view)).toEqual(['Ask the gateway again', 'Replace API key'])
  })

  it('says a failing renewal is safe until the gateway could miss it, then at risk', () => {
    const early = describeKey(bedrockKey({ status: 'retrying', failure }))
    expect(early.tone).toBe('warning')
    expect(early.alert?.body).toMatch(/^There is no risk to calls until/)
    expect(early.detail).toMatch(/^11 tries since .* The next is at/)

    const late = describeKey(bedrockKey({ status: 'atRisk', failure }))
    expect(late.tone).toBe('danger')
    expect(late.alert?.steps[0]).toBe('Check that the role exists.')
    expect(late.alert?.body).toMatch(/Nothing is unpublished and no access is removed/)
    expect(late.actions.map((action) => action.label)).toEqual(['Try again now', 'Replace API key'])
    expect(late.proofs.slice(0, 2).map((item) => item.status)).toEqual(['failed', 'notYet'])
    expect(late.proofs[0].detail).toMatch(/role mosaic-bedrock-keys \(AccessDenied\)\. Last tried at /)
  })

  it('says a new key that was asked for failed, without calling the one in use at risk', () => {
    const view = bedrockKey({
      status: 'expiryUnknown', failure: { ...failure, attempts: 1, nextAttemptAt: null }, check: null,
      key: { ...bedrockKey().key!, origin: 'pasted', expiresAt: null, expirySource: null },
    })
    const said = describeKey(view)
    expect(said.tone).toBe('informative')
    expect(said.alert?.title).toBe(failure.message)
    expect(said.alert?.body).toMatch(/^1 try since .* MOSAIC doesn't try again on its own\. The key in use stays until another one is stored\.$/)
  })

  it("doesn't call a read old when nobody knows when the key was stored", () => {
    const view = bedrockKey({
      key: { ...bedrockKey().key!, storedAt: null },
      gateways: [{ ...bedrockKey().gateways[0], readSinceStored: false }],
    })
    expect(proof(view, 'Gateway read Key Vault')).toMatchObject({
      status: 'unknown', detail: expect.stringMatching(/doesn't know when this key was stored/),
    })
  })

  it("never says a key couldn't be made when Key Vault may have stored it", () => {
    const unsure = { ...failure, step: 'store' as const, message: "MOSAIC couldn't tell whether Key Vault stored the new key." }
    for (const status of ['retrying', 'atRisk'] as const) {
      const said = describeKey(bedrockKey({ status, failure: unsure }))
      expect(said.headline).toMatch(/^No new key is in place yet\. This one /)
      expect(said.headline).not.toMatch(/couldn't make/)
    }
  })

  it('names the oldest key a late gateway may still be sending', () => {
    const [ready] = bedrockKey().gateways
    const view = bedrockKey({
      status: 'gatewayLate',
      gateways: [
        { ...ready, readSinceStored: false, refreshBy: at(-1), oldKeyEnds: at(5) },
        { ...ready, gatewayId: 'g2', gatewayName: 'West', readSinceStored: false, refreshBy: at(1), oldKeyEnds: at(-1) },
      ],
    })
    expect(describeKey(view).detail).toMatch(/The last key it read has stopped working/)
  })

  it('says to apply again when a gateway reads another secret or none, and claims no read', () => {
    const view = bedrockKey({
      status: 'gatewayElsewhere',
      gateways: [{ ...bedrockKey().gateways[0], readSinceStored: false, lastReadAt: null, otherSecret: true }],
    })
    expect(describeKey(view).headline).toBe("Contoso AI Gateway doesn't read this endpoint's Key Vault secret.")
    expect(describeKey(view).alert?.steps[0]).toMatch(/review it and apply it/)
    // It may name no secret at all, and then it sends no key.
    expect(text(view)).not.toMatch(/different|Calls go on/)
    expect(proof(view, 'Gateway read Key Vault')?.status).toBe('failed')
    expect(labels(view)[0]).toBe('Look again')
  })

  it('says to apply again when a gateway is fixed to an older version, and promises no refresh', () => {
    const view = bedrockKey({
      status: 'gatewayElsewhere',
      gateways: [{ ...bedrockKey().gateways[0], readSinceStored: false, lastReadAt: null, fixedVersion: true }],
    })
    const said = describeKey(view)
    expect(said.headline).toBe('Contoso AI Gateway reads only an older version of this key.')
    expect(said.alert?.steps[0]).toMatch(/review it and apply it/)
    expect(text(view)).not.toMatch(/refresh comes|unknown time|Ask the gateway again/)
  })

  it('claims nothing about a key that was not looked at lately, and offers to look', () => {
    const view = bedrockKey({ status: 'needsLook', renewal: 'ownSecret', roleArn: null })
    expect(describeKey(view).alert).toBeNull()
    expect(text(view)).toMatch(/may have dealt with that since/)
    expect(labels(view)[0]).toBe('Look for a new version')
    const unseen = describeKey({ ...view, observeError: "MOSAIC couldn't reach Key Vault." })
    expect(unseen.headline).toBe("MOSAIC can't see how this key is now.")
    expect(unseen.detail).toMatch(/couldn't reach Key Vault/)
  })

  it('says which gateway it cannot see, and still offers to look and ask again', () => {
    const [gateway] = bedrockKey().gateways
    const unseen = {
      ...gateway, readSinceStored: false, needsLook: true, observeError: "MOSAIC couldn't read this gateway's settings.",
    }
    const view = bedrockKey({ status: 'needsLook', gateways: [unseen] })
    const said = describeKey(view)
    // MOSAIC did look at the key. It's the gateway that didn't answer.
    expect(said.headline).toBe("MOSAIC can't tell whether Contoso AI Gateway has read this key.")
    expect(text(view)).not.toMatch(/hasn't looked|apply/i)
    expect(labels(view)).toEqual(['Look again', 'Replace API key'])
    expect(proof(view, 'Gateway read Key Vault')).toMatchObject({
      status: 'unknown', detail: expect.stringMatching(/couldn't read this gateway's settings/),
    })
    expect(proof({ ...view, gateways: [{ ...unseen, observeError: null }] }, 'Gateway read Key Vault')?.status).toBe('unknown')
  })

  it('names only the gateway that is late, not one it has not seen lately', () => {
    const [gateway] = bedrockKey().gateways
    const late = { ...gateway, readSinceStored: false }
    const view = bedrockKey({
      status: 'gatewayLate', gateways: [late, { ...late, gatewayId: 'gateway_2', gatewayName: 'Fabrikam AI Gateway', needsLook: true }],
    })
    expect(describeKey(view).headline).toBe('Contoso AI Gateway should have read the new key by now.')
  })

  it('says a pasted key may end sooner than its own date', () => {
    const pasted = { ...bedrockKey().key!, origin: 'pasted' as const, expirySource: 'keyDates' as const }
    const view = bedrockKey({ status: 'renewNow', renewal: 'off', key: pasted, check: null })
    expect(describeKey(view).headline).toMatch(/^This key stops working by /)
    expect(proof(view, 'Key made')).toMatchObject({
      status: 'unknown', detail: expect.stringMatching(/stops sooner if the AWS session/),
    })
    expect(labels(view)).toEqual(['Replace API key', 'Check key'])
  })

  it('offers only what can be done for a key in Azure Government', () => {
    const view = bedrockKey({
      renewal: 'government', keyCheck: 'government', check: null, status: 'renewNow',
      key: { ...bedrockKey().key!, origin: 'vault', expirySource: 'vaultDate' },
    })
    expect(labels(view)).toEqual(['Look for a new version'])
    expect(describeKey(view).detail).toMatch(/Store a new key in your Key Vault before/)
    expect(proof(view, 'AWS accepted the key')?.detail).toMatch(/never reads this key/)
  })

  it('shows the gateway furthest behind when there are several', () => {
    const [ready] = bedrockKey().gateways
    const view = bedrockKey({
      status: 'waitingForGateway',
      gateways: [ready, { ...ready, gatewayId: 'g2', gatewayName: 'West', readSinceStored: false, readError: 'Forbidden' }],
    })
    expect(proof(view, 'Gateway read Key Vault')).toMatchObject({
      status: 'failed', detail: expect.stringMatching(/West couldn't read Key Vault \(Forbidden\)/),
    })
    expect(describeKey(view).headline).toMatch(/West hasn't read/)
  })

  it('never calls checking a key free', () => {
    for (const keyCheck of ['available', 'host', 'noModel', 'government'] as const) {
      expect(text(bedrockKey({ keyCheck, check: null }))).not.toMatch(/\bfree\b|unbilled|no charge/i)
    }
  })
})
