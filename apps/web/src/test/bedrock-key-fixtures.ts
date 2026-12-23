import type { BedrockKey } from '../bedrock-keys'

/** The API's clock in every fixture: three hours after the key was made. */
export const KEY_NOW = '2026-12-22T11:40:00Z'

/** A fictional key MOSAIC made, stored, passed on and checked. */
export function bedrockKey(changes: Partial<BedrockKey> = {}): BedrockKey {
  return {
    endpointId: 'endpoint_bedrock',
    status: 'current',
    registeredAt: '2026-12-20T08:00:00Z',
    recordedSince: '2026-12-20T09:00:00Z',
    revision: 1,
    keySerial: 1,
    checkedAt: KEY_NOW,
    renewal: 'on',
    roleArn: 'arn:aws:iam::111122223333:role/mosaic-bedrock-keys',
    key: {
      origin: 'mosaic',
      madeAt: '2026-12-22T08:40:00Z',
      storedAt: '2026-12-22T08:40:00Z',
      expiresAt: '2026-12-22T20:40:00Z',
      expirySource: 'awsSession',
    },
    renewAt: '2026-12-22T14:35:00Z',
    safeUntil: '2026-12-22T16:35:00Z',
    gateways: [{
      gatewayId: 'gateway_1',
      gatewayName: 'Contoso AI Gateway',
      requestedAt: '2026-12-22T08:40:00Z',
      requestError: null,
      lastReadAt: '2026-12-22T08:41:00Z',
      readSinceStored: true,
      readError: null,
      observeError: null,
      otherSecret: false,
      fixedVersion: false,
      needsLook: false,
      refreshBy: null,
      oldKeyEnds: null,
    }],
    keyCheck: 'available',
    check: { answer: 'accepted', checkedAt: '2026-12-22T08:40:00Z', statusCode: 200 },
    failure: null,
    observeError: null,
    ...changes,
  }
}
